"""Emby image proxy view.

Clients never receive the Emby server API key. Image URLs handed to clients
are HA-signed paths to this view (see ``async_sign_image_path``). The view
requires a valid HA signature and fetches the image from Emby server-side,
sending the key in the ``X-Emby-Token`` header.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, HEADER_AUTHORIZATION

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


class EmbyImageProxyView(HomeAssistantView):
    """Proxy view for Emby images.

    Requests must carry a valid HA signature (``requires_auth`` makes HA
    reject unsigned requests with 401). The Emby server key is sent to Emby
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
        """Handle GET request for an image with streaming response.

        Args:
            request: The aiohttp request.
            server_id: The Emby server ID.
            item_id: The item ID to get the image for.
            image_type: The image type (Primary, Backdrop, Thumb, etc.).

        Returns:
            A streaming response with the image data.
        """
        if not _IMAGE_TYPE_RE.fullmatch(image_type) or not _ITEM_ID_RE.fullmatch(item_id):
            return web.Response(status=HTTPStatus.BAD_REQUEST, text="Invalid image request")

        hass: HomeAssistant = getattr(self, "hass", None) or request.app["hass"]

        coordinator = self._find_coordinator(hass, server_id)
        if coordinator is None:
            return web.Response(
                status=HTTPStatus.NOT_FOUND,
                text=f"Server {server_id} not found",
            )

        emby_url = self._build_emby_url(
            coordinator.client.base_url,
            item_id,
            image_type,
            dict(request.query),
        )
        headers = {HEADER_AUTHORIZATION: coordinator.client.api_key}

        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(total=IMAGE_FETCH_TIMEOUT)
        try:
            async with session.get(
                emby_url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                # Never relay a redirect (or any non-200) to the client.
                if response.status == HTTPStatus.OK:
                    stream_headers = self._build_response_headers(
                        response.headers.get("Content-Type", "application/octet-stream"),
                        "tag" in request.query,
                    )
                    stream_response = web.StreamResponse(
                        status=HTTPStatus.OK,
                        headers=stream_headers,
                    )
                    await stream_response.prepare(request)
                    async for chunk in response.content.iter_chunked(STREAM_CHUNK_SIZE):
                        await stream_response.write(chunk)
                    await stream_response.write_eof()
                    return stream_response

                if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
                    _LOGGER.warning(
                        "Emby image request returned redirect %s; not relayed",
                        response.status,
                    )
                    return web.Response(
                        status=HTTPStatus.BAD_GATEWAY,
                        text="Unexpected redirect from Emby server",
                    )

                return web.Response(
                    status=response.status,
                    text="Image unavailable",
                )

        except aiohttp.ClientError as err:
            _LOGGER.warning("Network error fetching image from Emby: %s", err)
            return web.Response(
                status=HTTPStatus.BAD_GATEWAY,
                text="Network error fetching image from Emby server",
            )
        except TimeoutError:
            _LOGGER.warning("Timeout fetching image from Emby")
            return web.Response(
                status=HTTPStatus.GATEWAY_TIMEOUT,
                text="Timeout fetching image from Emby server",
            )
        except OSError as err:
            _LOGGER.warning("OS error fetching image from Emby: %s", err)
            return web.Response(
                status=HTTPStatus.BAD_GATEWAY,
                text="Error fetching image from Emby server",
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
