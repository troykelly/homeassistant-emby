"""Test per-viewer authorization at the Emby artwork proxy (#494)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from homeassistant.components.http.auth import STORAGE_KEY, async_setup_auth, async_sign_path
from homeassistant.components.http.const import KEY_HASS
from homeassistant.helpers.http import KEY_AUTHENTICATED, request_handler_factory

from custom_components.embymedia import artwork_authorization, image_proxy
from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import DOMAIN
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from homeassistant.auth.models import RefreshToken
    from homeassistant.core import HomeAssistant

SERVER = "emby-server"
PROFILE = "profile-1"
OTHER_PROFILE = "profile_2"
ITEM = "art-1"
PATH = f"/api/embymedia/image/{SERVER}/{ITEM}/Primary"
BASE = "https://emby.local:8920"
SECRET = "api-secret"
USER = {"Id": PROFILE, "Policy": {"IsDisabled": False}}
VISIBLE = {"Items": [{"Id": ITEM, "Type": "MusicAlbum"}]}
FIRST_PAGE = {"Items": [{"Id": f"other-{i}", "Type": "MusicAlbum"} for i in range(50)]}
NAME = "Álbum & The + Mix #1"
METADATA = {"Items": [{"Id": ITEM, "Type": "MusicAlbum", "Name": NAME}]}
PRIVATE = "private, no-store"


class Scenario:
    """Exercise the proxy through the actual Core auth middleware and view wrapper."""

    def __init__(self, hass: HomeAssistant, viewers: tuple[RefreshToken, RefreshToken]) -> None:
        self.hass = hass
        self.viewers = viewers
        self.app = web.Application()
        self.app[KEY_HASS] = hass
        self.view = image_proxy.EmbyImageProxyView()
        self.coordinator = SimpleNamespace(
            server_id=SERVER, client=EmbyClient("emby.local", 8920, SECRET, ssl=True)
        )
        self.configured = True
        self.policy = SimpleNamespace(
            profiles={viewers[0].user.id: PROFILE},
            allow_unmapped_users=True,
            allow_shared_urls=True,
        )
        self.lookup = MagicMock()
        self.images = MagicMock()

    async def get(
        self, viewer: int | None = None, *, path: str = PATH, bearer: str = "", server: str = SERVER
    ) -> web.StreamResponse:
        """Simulate an HTTP request with an optional bearer token and/or signature."""
        if viewer is not None:
            bearer = self.hass.auth.async_create_access_token(self.viewers[viewer])
        headers = {"Authorization": f"Bearer {bearer}", "X-Viewer": self.viewers[0].user.id}
        request = make_mocked_request("GET", path, headers=headers, app=self.app)
        # Model a regular HTTP connection, not a Supervisor Unix socket. Older
        # Core has no Supervisor socket middleware and ignores this cached flag.
        request["ha_supervisor_unix_socket"] = False
        request.match_info.update(server_id=server, item_id=ITEM, image_type="Primary")
        handler = request_handler_factory(self.hass, self.view, self.view.get)
        return await self.app.middlewares[-1](request, handler)

    def signed(self, signer: int | None = None) -> str:
        """Sign a URL either for a known user or the HA Content user."""
        if signer is not None:
            return async_sign_path(
                self.hass, PATH, timedelta(minutes=1), refresh_token_id=self.viewers[signer].id
            )
        return image_proxy.async_sign_image_path(self.hass, SERVER, ITEM, "Primary", {})


def _response(body: bytes, status: int = HTTPStatus.OK) -> MagicMock:
    response = MagicMock(status=status, headers={"Content-Type": "image/jpeg"})
    remaining = body

    async def read(size: int) -> bytes:
        nonlocal remaining
        chunk, remaining = remaining[:size], remaining[size:]
        return chunk

    response.content.read = AsyncMock(side_effect=read)

    async def iter_chunked(size: int) -> AsyncIterator[bytes]:
        for pos in range(0, len(body), size):
            yield body[pos : pos + size]

    response.content.iter_chunked = iter_chunked
    return response


def _reply(body: object, status: int = HTTPStatus.OK) -> MagicMock:
    return _response(json.dumps(body).encode(), status)


def _context(response: MagicMock) -> MagicMock:
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    return context


@pytest.fixture
async def scenario(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Scenario]:
    """Install real Core authentication and stub only the upstream HTTP calls."""
    first = await hass.auth.async_create_user("Viewer 1")
    second = await hass.auth.async_create_user("Viewer 2")
    viewers = (
        await hass.auth.async_create_refresh_token(first, client_id="https://client.example/"),
        await hass.auth.async_create_refresh_token(second, client_id="https://client.example/"),
    )
    instance = Scenario(hass, viewers)
    await async_setup_auth(hass, instance.app)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="legacy-alias")
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(session_coordinator=instance.coordinator)
    monkeypatch.setattr(
        image_proxy,
        "get_artwork_policy",
        lambda hass, server: instance.policy if instance.configured and server == SERVER else None,
    )

    def get(url: str, **kwargs: object) -> MagicMock:
        factory = (
            instance.lookup
            if url == f"{BASE}/Items" or url.startswith(f"{BASE}/Users/")
            else instance.images
        )
        return _context(factory(url, **kwargs))

    session = SimpleNamespace(get=get)

    def lookup(url: str, **kwargs: object) -> MagicMock:
        if url == f"{BASE}/Items":
            return _reply(METADATA)
        return _reply(VISIBLE if url.endswith("/Items") else USER)

    instance.lookup.side_effect = lookup
    instance.images.side_effect = lambda *_args, **_kwargs: _response(b"artwork")
    monkeypatch.setattr(image_proxy, "async_get_clientsession", lambda hass: session)
    yield instance


async def test_rechecks_mapped_visibility_before_cached_bytes(scenario: Scenario) -> None:
    """Successful authorization is repeated on cache hits, even after revocation."""
    assert (await scenario.get(0)).headers["Cache-Control"] == PRIVATE
    assert (await scenario.get(0)).status == HTTPStatus.OK
    assert scenario.images.call_count == 1
    assert scenario.lookup.call_count == 6
    metadata_call = scenario.lookup.call_args_list[-2]
    assert metadata_call.args == (f"{BASE}/Items",)
    assert metadata_call.kwargs["params"]["Ids"] == ITEM
    call = scenario.lookup.call_args
    assert call.args == (f"{BASE}/Users/{PROFILE}/Items",)
    params = call.kwargs["params"]
    assert params == {
        "Recursive": "true",
        "IncludeItemTypes": "MusicAlbum",
        "SearchTerm": NAME,
        "Limit": "50",
        "StartIndex": "0",
    }
    for lookup in scenario.lookup.call_args_list:
        assert lookup.kwargs["headers"] == {"X-Emby-Token": SECRET}
        assert lookup.kwargs["allow_redirects"] is False
        assert 0 < lookup.kwargs["timeout"].total <= 5
    scenario.lookup.side_effect = [_reply(USER), _reply(METADATA), _reply({"Items": []})]
    denied = await scenario.get(0)
    assert denied.status == HTTPStatus.FORBIDDEN
    assert denied.headers["Cache-Control"] == PRIVATE
    assert scenario.images.call_count == 1


async def test_visible_item_at_rank_51_rechecks_profile(scenario: Scenario) -> None:
    """Use Emby's zero-based StartIndex, also on a cached artwork request."""
    library = FIRST_PAGE["Items"] + VISIBLE["Items"]

    def lookup(url: str, *, params: dict[str, str] | None, **kwargs: object) -> MagicMock:
        if url == f"{BASE}/Items":
            return _reply(METADATA)
        if not url.endswith("/Items"):
            return _reply(USER)
        assert params is not None
        start = int(params.get("StartIndex", "0"))
        limit = int(params["Limit"])
        return _reply({"Items": library[start : start + limit], "TotalRecordCount": len(library)})

    scenario.lookup.side_effect = lookup
    for _ in range(2):
        assert (await scenario.get(0)).status == HTTPStatus.OK
    assert scenario.images.call_count == 1
    calls = scenario.lookup.call_args_list
    assert len(calls) == 8
    for index in (0, 4):
        assert calls[index].args == (f"{BASE}/Users/{PROFILE}",)
        assert calls[index + 1].args == (f"{BASE}/Items",)
        for offset, start in enumerate(("0", "50"), 2):
            call = calls[index + offset]
            assert call.args == (f"{BASE}/Users/{PROFILE}/Items",)
            assert call.kwargs["params"] == {
                "Recursive": "true",
                "IncludeItemTypes": "MusicAlbum",
                "SearchTerm": NAME,
                "Limit": "50",
                "StartIndex": start,
            }

    scenario.lookup.side_effect = [_reply({"Id": PROFILE, "Policy": {"IsDisabled": True}})]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 9
    assert scenario.images.call_count == 1


@pytest.mark.parametrize(
    "last_page",
    [
        {"Items": []},
        {"Items": [{"Id": ITEM, "Type": "Movie"}]},
        {"Items": [{"Id": ITEM.upper(), "Type": "MusicAlbum"}]},
        {"Items": {}},
        {"Items": VISIBLE["Items"] * 51},
    ],
)
async def test_later_page_must_prove_exact_membership(
    scenario: Scenario, last_page: object
) -> None:
    scenario.lookup.side_effect = [
        _reply(USER),
        _reply(METADATA),
        _reply(FIRST_PAGE),
        _reply(last_page),
    ]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 4
    scenario.images.assert_not_called()


async def test_repeated_page_ends_search(scenario: Scenario) -> None:
    """A server ignoring StartIndex must not be queried until the page bound."""
    scenario.lookup.side_effect = [
        _reply(USER),
        _reply(METADATA),
        _reply(FIRST_PAGE),
        _reply({"Items": list(reversed(FIRST_PAGE["Items"]))}),
        _reply(VISIBLE),
    ]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 4
    scenario.images.assert_not_called()


async def test_search_has_page_bound(scenario: Scenario) -> None:
    """Even unique full pages cannot continue indefinitely."""
    pages = [
        {"Items": [{"Id": f"other-{page}-{i}", "Type": "MusicAlbum"} for i in range(50)]}
        for page in range(10)
    ]
    scenario.lookup.side_effect = [
        _reply(USER),
        _reply(METADATA),
        *[_reply(page) for page in pages],
        _reply(VISIBLE),
    ]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 12
    scenario.images.assert_not_called()


async def test_search_has_aggregate_byte_bound(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies = [USER, METADATA, FIRST_PAGE, VISIBLE]
    limit = sum(len(json.dumps(body).encode()) for body in bodies) - 1
    monkeypatch.setattr(artwork_authorization, "_MAX_TOTAL_LOOKUP_BYTES", limit)
    scenario.lookup.side_effect = [_reply(body) for body in bodies]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 4
    scenario.images.assert_not_called()


async def test_deadline_applies_across_lookups(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two responses can each meet the deadline but exceed it in aggregate."""
    monkeypatch.setattr(artwork_authorization, "_AUTHORIZATION_DEADLINE_SECONDS", 0.3)

    def slow_reply(body: object) -> MagicMock:
        response = _reply(body)

        async def iter_chunked(size: int) -> AsyncIterator[bytes]:
            await asyncio.sleep(0.2)
            yield json.dumps(body).encode()

        response.content.iter_chunked = iter_chunked
        return response

    scenario.lookup.side_effect = [slow_reply(USER), slow_reply(METADATA), _reply(VISIBLE)]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 2
    scenario.images.assert_not_called()


async def test_direct_item_lookup_is_not_visibility(scenario: Scenario) -> None:
    """Emby can return a restricted item through the Ids shortcut but not search."""

    def lookup(url: str, **kwargs: object) -> MagicMock:
        if url == f"{BASE}/Items":
            return _reply(METADATA)
        if not url.endswith("/Items"):
            return _reply(USER)
        return _reply(VISIBLE if "Ids" in kwargs["params"] else {"Items": []})

    scenario.lookup.side_effect = lookup
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    scenario.images.assert_not_called()


@pytest.mark.parametrize(
    "profile_reply",
    [
        {"Id": PROFILE, "Policy": {"IsDisabled": True}},
        {"Id": PROFILE, "Policy": {}},
        {"Id": PROFILE, "Policy": []},
        {"Id": OTHER_PROFILE, "Policy": {"IsDisabled": False}},
        [],
    ],
)
async def test_cannot_verify_enabled_profile(scenario: Scenario, profile_reply: object) -> None:
    """Missing, disabled, mismatched, and malformed profiles fail closed."""
    scenario.lookup.side_effect = None
    scenario.lookup.return_value = _reply(profile_reply)
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 1
    scenario.images.assert_not_called()


@pytest.mark.parametrize(
    "item_reply",
    [
        [],
        {"Items": {}},
        {"Items": [None, {"Id": "ART-1", "Type": "MusicAlbum"}]},
        {"Items": [{"Id": ITEM, "Type": "Playlist"}]},
        {"Items": [{"Id": ITEM, "Type": "Movie"}]},
        {"Items": [{"Id": ITEM, "Type": []}]},
        {"Items": [{"Id": ITEM}]},
        {"Items": VISIBLE["Items"] * 51},
    ],
)
async def test_requires_exact_visible_item(scenario: Scenario, item_reply: object) -> None:
    """Require an exact item and a type with a supported visibility query."""
    scenario.lookup.side_effect = [_reply(USER), _reply(METADATA), _reply(item_reply)]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    scenario.images.assert_not_called()


@pytest.mark.parametrize(
    "metadata",
    [
        {"Items": []},
        {"Items": METADATA["Items"] * 2},
        {"Items": [None]},
        {"Items": [{"Id": "ART-1", "Type": "MusicAlbum", "Name": NAME}]},
        {"Items": [{"Id": ITEM, "Type": "Playlist", "Name": NAME}]},
        {"Items": [{"Id": ITEM, "Type": "MusicAlbum", "Name": 123}]},
        {"Items": [{"Id": ITEM, "Type": "MusicAlbum", "Name": " "}]},
        {"Items": [{"Id": ITEM, "Type": "MusicAlbum", "Name": "x" * 513}]},
    ],
)
async def test_requires_usable_item_metadata(scenario: Scenario, metadata: object) -> None:
    """Missing, ambiguous and unsupported metadata cannot authorize artwork."""
    scenario.lookup.side_effect = [_reply(USER), _reply(metadata)]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.lookup.call_count == 2
    scenario.images.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        _response(b"not-json"),
        _response(b" " * (256 * 1024 + 1)),
        _response(b"upstream secret", HTTPStatus.FOUND),
        _response(b"upstream secret", HTTPStatus.NOT_FOUND),
        aiohttp.ClientError("upstream secret"),
        TimeoutError(),
        OSError("upstream secret"),
    ],
)
async def test_lookup_errors_hide_upstream_details(
    scenario: Scenario, failure: MagicMock | Exception
) -> None:
    """Do not fetch artwork or relay upstream details on lookup failure."""
    scenario.lookup.side_effect = [failure]
    denied = await scenario.get(0)
    assert isinstance(denied, web.Response)
    assert denied.status == HTTPStatus.FORBIDDEN
    assert denied.text == "Artwork not permitted"
    assert "Location" not in denied.headers
    scenario.images.assert_not_called()


@pytest.mark.parametrize("profile", ["../other", "with%2Fslash", ""])
async def test_unsafe_profile_never_forms_url(scenario: Scenario, profile: str) -> None:
    scenario.policy.profiles[scenario.viewers[0].user.id] = profile
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    scenario.lookup.assert_not_called()
    scenario.images.assert_not_called()


async def test_cache_separates_profile_viewer_and_shared(scenario: Scenario) -> None:
    """Mapping changes and viewer changes cannot reuse the same buffered artwork."""
    assert (await scenario.get(0)).status == HTTPStatus.OK
    scenario.policy.profiles[scenario.viewers[1].user.id] = PROFILE
    assert (await scenario.get(1)).status == HTTPStatus.OK
    scenario.policy.profiles[scenario.viewers[0].user.id] = OTHER_PROFILE
    scenario.lookup.side_effect = [
        _reply({**USER, "Id": OTHER_PROFILE}),
        _reply(METADATA),
        _reply(VISIBLE),
    ]
    assert (await scenario.get(0)).status == HTTPStatus.OK
    assert (await scenario.get(path=scenario.signed())).status == HTTPStatus.OK
    del scenario.policy.profiles[scenario.viewers[0].user.id]
    assert (await scenario.get(0)).status == HTTPStatus.OK
    assert scenario.images.call_count == 5


async def test_independent_shared_and_unmapped_settings(scenario: Scenario) -> None:
    """Neither signature contents nor a spoofed ID tell us the actual viewer."""
    scenario.policy.allow_shared_urls = False
    assert (await scenario.get(1)).status == HTTPStatus.OK
    for path in (scenario.signed(), scenario.signed(0)):
        assert (await scenario.get(path=path, bearer="invalid")).status == HTTPStatus.FORBIDDEN
    # Core prioritizes a valid Bearer token over the signature.
    assert (await scenario.get(0, path=scenario.signed())).status == HTTPStatus.OK
    assert scenario.lookup.call_count == 3
    scenario.policy.allow_unmapped_users = False
    scenario.policy.allow_shared_urls = True
    assert (await scenario.get(1, path=scenario.signed(0))).status == HTTPStatus.FORBIDDEN
    assert (await scenario.get(path=scenario.signed())).status == HTTPStatus.OK
    assert (await scenario.get(path=scenario.signed(0))).status == HTTPStatus.OK
    with pytest.raises(web.HTTPUnauthorized):
        await scenario.get(path=f"{PATH}?user_id={scenario.viewers[0].user.id}")


async def test_configured_proxy_errors_are_private(scenario: Scenario) -> None:
    scenario.images.side_effect = None
    scenario.images.return_value = _response(b"upstream secret", HTTPStatus.NOT_FOUND)
    result = await scenario.get(0)
    assert isinstance(result, web.Response)
    assert result.status == HTTPStatus.NOT_FOUND
    assert result.headers["Cache-Control"] == PRIVATE
    assert result.text == "Image unavailable"


async def test_nonviewer_auth_cannot_use_unmapped_policy(scenario: Scenario) -> None:
    """System credentials and requests with no verifiable viewer are not unmapped people."""
    token = scenario.hass.auth.async_get_refresh_token(scenario.hass.data[STORAGE_KEY])
    assert token is not None
    bearer = scenario.hass.auth.async_create_access_token(token)
    assert (await scenario.get(bearer=bearer)).status == HTTPStatus.FORBIDDEN

    request = make_mocked_request("GET", PATH, app=scenario.app)
    request[KEY_AUTHENTICATED] = True  # Authenticated by an unknown middleware mechanism.
    request.match_info.update(server_id=SERVER, item_id=ITEM, image_type="Primary")
    handler = request_handler_factory(scenario.hass, scenario.view, scenario.view.get)
    assert (await handler(request)).status == HTTPStatus.FORBIDDEN
    scenario.lookup.assert_not_called()
    scenario.images.assert_not_called()


async def test_configured_policy_cannot_be_bypassed_by_legacy_alias(scenario: Scenario) -> None:
    """A coordinator's alternate entry identifier must use the same authorization."""
    scenario.policy.allow_unmapped_users = False
    denied = await scenario.get(1, path=PATH.replace(SERVER, "legacy-alias"), server="legacy-alias")
    assert denied.status == HTTPStatus.FORBIDDEN
    assert denied.headers["Cache-Control"] == PRIVATE
    scenario.images.assert_not_called()


@pytest.mark.parametrize("verify_ssl", [None, False])
async def test_oversized_artwork_still_authorized_and_private(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, verify_ssl: bool | None
) -> None:
    if verify_ssl is not None:
        scenario.coordinator.client = EmbyClient(
            "emby.local", 8920, SECRET, ssl=True, verify_ssl=verify_ssl
        )
    monkeypatch.setattr(image_proxy, "ARTWORK_CACHE_MAX_ENTRY_BYTES", 1)
    prepare, write, eof = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(web.StreamResponse, "prepare", prepare)
    monkeypatch.setattr(web.StreamResponse, "write", write)
    monkeypatch.setattr(web.StreamResponse, "write_eof", eof)
    result = await scenario.get(0)
    assert result.status == HTTPStatus.OK
    assert result.headers["Cache-Control"] == PRIVATE
    write.assert_awaited_once_with(b"artwork")
    scenario.lookup.side_effect = [_reply(USER), _reply(METADATA), _reply({"Items": []})]
    assert (await scenario.get(0)).status == HTTPStatus.FORBIDDEN
    assert scenario.images.call_count == 2
    prepare.assert_awaited_once()
    expected = verify_ssl is not False
    for request in scenario.lookup.call_args_list + scenario.images.call_args_list:
        assert request.kwargs.get("ssl", True) is expected


async def test_unconfigured_artwork_keeps_verified_tls(scenario: Scenario) -> None:
    """The legacy proxy behavior does not depend on the client override."""
    scenario.configured = False
    scenario.coordinator.client = EmbyClient("emby.local", 8920, SECRET, ssl=True, verify_ssl=False)
    assert (await scenario.get(0)).status == HTTPStatus.OK
    assert scenario.images.call_args.kwargs.get("ssl", True) is True
    scenario.lookup.assert_not_called()
