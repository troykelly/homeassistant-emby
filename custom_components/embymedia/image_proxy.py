"""Emby image proxy view.

Clients never receive the Emby server API key. Image URLs handed to clients
are HA-signed paths to this view (see ``async_sign_image_path``). The view
requires HA authentication and fetches the image from Emby server-side,
sending the key in the ``X-Emby-Token`` header.

Successful, fully buffered artwork is reused from a byte-bounded cache keyed by
server, user, item, variant and tag (see ``image_cache``). Error replies are
small, carry no upstream body and are never cached.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import KEY_HASS

from .artwork_authorization import async_get_artwork_scope
from .artwork_policy import get_artwork_policy
from .const import DOMAIN, HEADER_AUTHORIZATION
from .image_body import async_read_image_body
from .image_cache import (
    ARTWORK_CACHE_MAX_ENTRY_BYTES,
    ArtworkKey,
    ArtworkOutcome,
    get_artwork_cache,
)
from .proxy_stream import abort_committed_response

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Cache time in seconds when image tag is provided (1 year)
CACHE_TIME_WITH_TAG = 31536000

# Cache time in seconds when no tag is provided (5 minutes)
CACHE_TIME_WITHOUT_TAG = 300

# Chunk size for streaming images (64KB)
STREAM_CHUNK_SIZE = 65536

# Timeout for image fetch requests (seconds)
IMAGE_FETCH_TIMEOUT = 10

# Largest prefix of an upstream error body that is ever read. The body is never
# relayed; the cap only bounds the work done for a failing upstream.
ERROR_BODY_READ_LIMIT: Final = 4096

# Named thumbnail bounds for browse tiles (#374). Browse and discovery artwork
# asks Emby for these dimensions instead of the original image.
BROWSE_THUMBNAIL_MAX_WIDTH: Final = 300
BROWSE_THUMBNAIL_MAX_HEIGHT: Final = 450

# Lifetime of a signed image URL handed to clients.
IMAGE_SIGN_EXPIRY: Final = timedelta(hours=1)

# Image types and item ids are restricted to a strict allowlist so that a
# crafted path cannot alter the upstream Emby request (no '?', '/', '&', '#',
# '..', whitespace).
_IMAGE_TYPE_RE: Final = re.compile(r"^[A-Za-z]{1,32}$")
_ITEM_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Query parameters forwarded from a client request to Emby.
_FORWARDED_PARAMS: Final = ("maxWidth", "maxHeight", "quality", "tag")

_PROXY_URL_TEMPLATE: Final = "/api/embymedia/image/{server_id}/{item_id}/{image_type}"

# Error replies: a fixed, body-free status text. Never the upstream bytes.
_ERROR_HEADERS: Final = {"Cache-Control": "no-store"}
_PRIVATE_NO_STORE: Final = "private, no-store"


def async_sign_image_path(
    hass: HomeAssistant,
    server_id: str,
    item_id: str,
    image_type: str,
    params: dict[str, str],
) -> str:
    """Return an HA-signed relative path to the image proxy for one item.

    The signature binds the path (item id and image type) and the query
    parameters, and expires after ``IMAGE_SIGN_EXPIRY``. No server key is
    included.

    Args:
        hass: Home Assistant instance.
        server_id: The Emby server ID.
        item_id: The item ID.
        image_type: The image type (Primary, Backdrop, Thumb, etc.).
        params: Query parameters to forward (only allowlisted keys are kept).

    Returns:
        A relative path with an ``authSig`` query parameter.
    """
    query = {key: value for key, value in params.items() if key in _FORWARDED_PARAMS}
    path = _PROXY_URL_TEMPLATE.format(server_id=server_id, item_id=item_id, image_type=image_type)
    if query:
        path = f"{path}?{urlencode(query)}"
    return async_sign_path(hass, path, IMAGE_SIGN_EXPIRY, use_content_user=True)


async def async_setup_image_proxy(hass: HomeAssistant) -> None:
    """Set up the Emby image proxy view.

    Args:
        hass: Home Assistant instance.
    """
    hass.http.register_view(EmbyImageProxyView())
    _LOGGER.debug("Emby image proxy view registered")


def _error_response(status: int, text: str, *, configured: bool = False) -> web.Response:
    """Return a small, uncached, body-free error reply."""
    headers = {"Cache-Control": _PRIVATE_NO_STORE} if configured else _ERROR_HEADERS
    return web.Response(status=status, text=text, headers=headers)


class EmbyImageProxyView(HomeAssistantView):
    """Proxy view for Emby images.

    Requests must be authenticated by HA (e.g. by Bearer token or a valid
    signature). The Emby server key is sent to Emby
    in the ``X-Emby-Token`` header and is never placed in a URL.

    URL pattern: /api/embymedia/image/{server_id}/{item_id}/{image_type}
    """

    url = _PROXY_URL_TEMPLATE
    name = "api:embymedia:image"
    requires_auth = True

    async def get(
        self,
        request: web.Request,
        server_id: str,
        item_id: str,
        image_type: str,
    ) -> web.StreamResponse:
        """Handle GET request for an image.

        Successful buffered artwork is served from the shared cache. Large
        successful bodies stream as before. Errors are small and uncached.

        Args:
            request: The aiohttp request.
            server_id: The Emby server ID.
            item_id: The item ID to get the image for.
            image_type: The image type (Primary, Backdrop, Thumb, etc.).

        Returns:
            A response with the image data or a small error reply.
        """
        hass: HomeAssistant = getattr(self, "hass", None) or request.app[KEY_HASS]
        coordinator = self._find_coordinator(hass, server_id)
        # Resolve legacy entry-id URLs to the actual server's policy, too.
        canonical_id = getattr(coordinator, "server_id", None)
        entry = getattr(coordinator, "config_entry", None)
        policy = get_artwork_policy(
            hass,
            canonical_id if isinstance(canonical_id, str) else server_id,
            entry.options if isinstance(entry, ConfigEntry) else None,
        )
        configured = policy is not None

        if not _IMAGE_TYPE_RE.fullmatch(image_type) or not _ITEM_ID_RE.fullmatch(item_id):
            return _error_response(
                HTTPStatus.BAD_REQUEST, "Invalid image request", configured=configured
            )

        if coordinator is None:
            return _error_response(
                HTTPStatus.NOT_FOUND, f"Server {server_id} not found", configured=configured
            )

        if policy is not None:
            policy_scope = await async_get_artwork_scope(
                hass,
                request,
                policy,
                async_get_clientsession(hass),
                coordinator.client,
                item_id,
            )
            if policy_scope is None:
                return _error_response(
                    HTTPStatus.FORBIDDEN, "Artwork not permitted", configured=True
                )
            scope = policy_scope
        else:
            scope = _requesting_user_scope(request)

        emby_url = self._build_emby_url(
            coordinator.client.base_url,
            item_id,
            image_type,
            dict(request.query),
        )
        has_tag = "tag" in request.query
        verify_ssl = coordinator.client.verify_ssl if configured else True
        key = ArtworkKey(
            server_id=server_id,
            user_id=scope,
            item_id=item_id,
            image_type=image_type,
            variant=_variant(request.query),
            tag=request.query.get("tag") or None,
        )

        async def _fetch() -> ArtworkOutcome:
            return await self._async_fetch_upstream(
                hass, coordinator, emby_url, verify_ssl=verify_ssl
            )

        try:
            outcome = await get_artwork_cache(hass).get_or_fetch(key, _fetch)
            if outcome.status == HTTPStatus.OK:
                headers = self._build_response_headers(outcome.content_type, has_tag)
                if configured:
                    headers["Cache-Control"] = _PRIVATE_NO_STORE
                if outcome.body is not None:
                    return web.Response(status=HTTPStatus.OK, body=outcome.body, headers=headers)
                # Oversized success: stream it through uncached, as before (#374).
                return await self._async_stream_oversized(
                    hass, coordinator, emby_url, request, headers, verify_ssl=verify_ssl
                )
        except TimeoutError:
            _LOGGER.warning("Timeout fetching image from Emby")
            return _error_response(
                HTTPStatus.GATEWAY_TIMEOUT,
                "Timeout fetching image from Emby server",
                configured=configured,
            )
        except (aiohttp.ClientError, OSError) as err:
            _LOGGER.warning("Error fetching image from Emby: %s", type(err).__name__)
            return _error_response(
                HTTPStatus.BAD_GATEWAY,
                (
                    "Network error fetching image from Emby server"
                    if isinstance(err, aiohttp.ClientError)
                    else "Error fetching image from Emby server"
                ),
                configured=configured,
            )

        if outcome.status == HTTPStatus.BAD_GATEWAY:
            return _error_response(
                HTTPStatus.BAD_GATEWAY,
                "Unexpected redirect from Emby server",
                configured=configured,
            )
        return _error_response(outcome.status, "Image unavailable", configured=configured)

    async def _async_stream_oversized(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDataUpdateCoordinator,
        emby_url: str,
        request: web.Request,
        headers: dict[str, str],
        *,
        verify_ssl: bool,
    ) -> web.StreamResponse:
        """Stream an oversized 200 body to the client without buffering or caching."""
        session = async_get_clientsession(hass)
        upstream_headers = {HEADER_AUTHORIZATION: coordinator.client.api_key}
        timeout = aiohttp.ClientTimeout(total=IMAGE_FETCH_TIMEOUT)
        stream_response: web.StreamResponse | None = None
        try:
            async with session.get(
                emby_url,
                headers=upstream_headers,
                timeout=timeout,
                allow_redirects=False,
                ssl=verify_ssl,
            ) as response:
                # Only a 200 may be streamed. Any other status (error or redirect) gets a
                # small, body-free reply; the upstream body is never relayed (#374 c).
                if response.status != HTTPStatus.OK:
                    configured = headers["Cache-Control"] == _PRIVATE_NO_STORE
                    if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
                        return _error_response(
                            HTTPStatus.BAD_GATEWAY,
                            "Unexpected redirect from Emby server",
                            configured=configured,
                        )
                    return _error_response(
                        response.status, "Image unavailable", configured=configured
                    )
                stream_response = web.StreamResponse(status=HTTPStatus.OK, headers=headers)
                await stream_response.prepare(request)
                async for chunk in response.content.iter_chunked(STREAM_CHUNK_SIZE):
                    await stream_response.write(chunk)
            await stream_response.write_eof()
            return stream_response
        except asyncio.CancelledError:
            abort_committed_response(request, stream_response)
            raise
        except (aiohttp.ClientError, OSError) as err:
            if stream_response is not None and abort_committed_response(request, stream_response):
                _LOGGER.warning("Emby image stream interrupted: %s", type(err).__name__)
                return stream_response
            raise

    async def _async_fetch_upstream(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDataUpdateCoordinator,
        emby_url: str,
        *,
        verify_ssl: bool,
    ) -> ArtworkOutcome:
        """Fetch one artwork variant from Emby, reading a bounded body only.

        A 200 is buffered when it fits the cache entry limit; otherwise it is
        marked oversized and not buffered. Any non-200 reads at most
        ``ERROR_BODY_READ_LIMIT`` bytes and returns an outcome without a body.
        """
        session = async_get_clientsession(hass)
        headers = {HEADER_AUTHORIZATION: coordinator.client.api_key}
        timeout = aiohttp.ClientTimeout(total=IMAGE_FETCH_TIMEOUT)
        async with session.get(
            emby_url,
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
            ssl=verify_ssl,
        ) as response:
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            if response.status == HTTPStatus.OK:
                return await self._async_read_success(response, content_type)

            if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
                _LOGGER.warning(
                    "Emby image request returned redirect %s; not relayed",
                    response.status,
                )
                return ArtworkOutcome(status=HTTPStatus.BAD_GATEWAY, content_type=content_type)

            # Bounded prefix only; the upstream error body is never relayed.
            await response.content.read(ERROR_BODY_READ_LIMIT)
            return ArtworkOutcome(status=response.status, content_type=content_type)

    async def _async_read_success(
        self,
        response: aiohttp.ClientResponse,
        content_type: str,
    ) -> ArtworkOutcome:
        """Buffer a 200 body if it is within the cache entry limit."""
        declared = response.headers.get("Content-Length")
        if (
            declared is not None
            and declared.isdigit()
            and int(declared) > ARTWORK_CACHE_MAX_ENTRY_BYTES
        ):
            return ArtworkOutcome(status=HTTPStatus.OK, content_type=content_type, oversized=True)
        body = await async_read_image_body(response.content, ARTWORK_CACHE_MAX_ENTRY_BYTES)
        if body is None:
            return ArtworkOutcome(status=HTTPStatus.OK, content_type=content_type, oversized=True)
        return ArtworkOutcome(
            status=HTTPStatus.OK,
            content_type=content_type,
            body=body,
        )

    def _find_coordinator(
        self,
        hass: HomeAssistant,
        server_id: str,
    ) -> EmbyDataUpdateCoordinator | None:
        """Find the coordinator for a server ID.

        Args:
            hass: Home Assistant instance.
            server_id: The server ID to find.

        Returns:
            The coordinator if found, None otherwise.
        """
        for entry in hass.config_entries.async_entries(DOMAIN):
            if hasattr(entry, "runtime_data") and entry.runtime_data is not None:
                coordinator: EmbyDataUpdateCoordinator = entry.runtime_data.session_coordinator
                if hasattr(coordinator, "server_id") and coordinator.server_id == server_id:
                    return coordinator
                if entry.unique_id == server_id:
                    return coordinator
        return None

    def _build_emby_url(
        self,
        base_url: str,
        item_id: str,
        image_type: str,
        query_params: dict[str, str],
    ) -> str:
        """Build the upstream Emby image URL. Contains no credentials.

        Args:
            base_url: The Emby server base URL.
            item_id: The item ID (already validated).
            image_type: The image type (already validated).
            query_params: Additional query parameters from the request.

        Returns:
            The full URL to fetch the image from Emby.
        """
        url = f"{base_url}/Items/{item_id}/Images/{image_type}"
        forwarded = {k: v for k, v in query_params.items() if k in _FORWARDED_PARAMS}
        if not forwarded:
            return url
        return f"{url}?{urlencode(forwarded)}"

    def _build_response_headers(
        self,
        content_type: str,
        has_tag: bool,
    ) -> dict[str, str]:
        """Build response headers with caching information.

        Args:
            content_type: The Content-Type of the image.
            has_tag: Whether an image tag was provided.

        Returns:
            Dictionary of response headers.
        """
        cache_time = CACHE_TIME_WITH_TAG if has_tag else CACHE_TIME_WITHOUT_TAG
        return {
            "Content-Type": content_type,
            "Cache-Control": f"private, max-age={cache_time}",
        }


_VARIANT_PARAMS: Final = ("maxWidth", "maxHeight", "quality")


def _variant(query: Mapping[str, str]) -> str:
    """Return the image variant (requested size and quality) for a cache key."""
    return "&".join(f"{name}={query[name]}" for name in _VARIANT_PARAMS if name in query)


def _requesting_user_scope(request: web.Request) -> str:
    """Return the authorized HA user that owns this request's artwork scope (#342).

    Artwork is private to the user the signature was issued for, so cached bytes
    are scoped to that user and never shared across users. An unauthenticated
    request never reaches the view (``requires_auth``); the empty scope is a
    fail-closed fallback that only isolates from user-scoped entries.
    """
    user = request.get("hass_user")
    user_id = getattr(user, "id", None)
    return user_id if isinstance(user_id, str) else ""
