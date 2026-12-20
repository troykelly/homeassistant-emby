"""Verify the native Media browser's browse responses without a player (#596)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.components.media_source.http import websocket_browse_media
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.test_media_source_profile_340 import USER_A, USER_B, _make_entry

PRIVATE = "private credential and upstream URL"
VIEWS = [{"Id": "movies", "Name": "Movies", "CollectionType": "movies"}]
PROFILE = {"Id": USER_A, "Policy": {"IsDisabled": False}}
OTHER = {"Id": USER_B, "Policy": {"IsDisabled": False}}
MALFORMED = [None, {"Id": ""}, {"Id": USER_B, "Policy": {"IsDisabled": "false"}}]


@pytest.fixture
def coordinator(hass: HomeAssistant) -> MagicMock:
    """Set up a Media Source entry with no sessions or media players."""
    entry = _make_entry(hass, {CONF_USER_ID: USER_A})
    coordinator = MagicMock()
    coordinator.hass = hass
    coordinator.config_entry = entry
    coordinator.server_id = "fixture-server"
    coordinator.server_name = "Fixture"
    coordinator.data = {}
    coordinator.get_session.return_value = None
    coordinator.client.async_get_users = AsyncMock(return_value=[PROFILE, OTHER])
    coordinator.client.async_get_user_views = AsyncMock(return_value=VIEWS)
    coordinator.client.async_get_items = AsyncMock(return_value={"Items": []})
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


async def _browse_ws(hass: HomeAssistant, identifier: str = "") -> MagicMock:
    """Exercise the actual HA Media Source browse command and its error mapping."""
    hass.config.components.add(DOMAIN)
    assert await async_setup_component(hass, "media_source", {})
    await hass.async_block_till_done()
    connection = MagicMock()
    await websocket_browse_media.__wrapped__(
        hass, connection, {"id": 1, "media_content_id": f"media-source://{DOMAIN}{identifier}"}
    )
    return connection


@pytest.mark.parametrize("path", ["", "/movielibrary/movies", "/movieazletter/movies/A"])
@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("absent", "No Emby browsing profile"),
        ("missing", "profile is missing or disabled"),
        ("disabled", "profile is missing or disabled"),
        ("unreachable", "Could not verify the Emby browsing profile"),
        ("invalid", "Could not verify the Emby browsing profile"),
        ("invalid_list", "Could not verify the Emby browsing profile"),
        ("invalid_record", "Could not verify the Emby browsing profile"),
    ],
)
async def test_profile_errors_reach_native_media_browser(
    hass: HomeAssistant, coordinator: MagicMock, state: str, expected: str, path: str
) -> None:
    """Render a safe browse error for direct entry, category, and nested URLs."""
    if state == "absent":
        hass.config_entries.async_update_entry(coordinator.config_entry, data={})
    elif state == "missing":
        coordinator.client.async_get_users.return_value = [OTHER]
    elif state == "disabled":
        coordinator.client.async_get_users.return_value = [
            {"Id": USER_A, "Policy": {"IsDisabled": True}},
            OTHER,
        ]
    elif state == "unreachable":
        coordinator.client.async_get_users.side_effect = EmbyConnectionError(PRIVATE)
    elif state == "invalid":
        coordinator.client.async_get_users.return_value = [{"Id": USER_A}]
    elif state == "invalid_list":
        coordinator.client.async_get_users.return_value = {"Items": []}
    elif state == "invalid_record":
        coordinator.client.async_get_users.return_value = [None]

    connection = await _browse_ws(hass, f"/{coordinator.server_id}{path}")

    connection.send_result.assert_not_called()
    request_id, code, message = connection.send_error.call_args.args
    assert (request_id, code) == (1, "browse_media_failed")
    assert expected in message
    assert all(value not in message for value in (PRIVATE, USER_A, USER_B, coordinator.server_id))
    if state in {"absent", "missing", "disabled"}:
        assert "Settings → Devices & services → Emby Media" in message
        assert "entry menu" in message
        assert "Reconfigure" in message
        assert "integration settings, not Media" in message
    else:
        assert "Go back and open this Emby server again." in message
        assert "Reconfigure" not in message
    if state == "absent":
        coordinator.client.async_get_users.assert_not_called()
    else:
        coordinator.client.async_get_users.assert_awaited_once()
    coordinator.client.async_get_user_views.assert_not_called()
    coordinator.client.async_get_items.assert_not_called()
    coordinator.get_session.assert_not_called()


async def test_headless_browse_through_category_to_playable_or_empty(
    hass: HomeAssistant, coordinator: MagicMock
) -> None:
    """List the entry, traverse scoped folders, and allow a genuinely empty result."""
    root = await _browse_ws(hass)
    root.send_error.assert_not_called()
    [server] = root.send_result.call_args.args[1]["children"]
    coordinator.client.async_get_users.assert_not_called()

    library = await _browse_ws(hass, f"/{coordinator.server_id}")
    movies, resume, favorites, tracks = library.send_result.call_args.args[1]["children"]
    assert movies["title"] == "Movies"
    assert resume["title"] == "Continue Watching"
    assert favorites["title"] == "Favorites"
    assert tracks["title"] == "Audio & subtitles"
    assert server["title"] == "Fixture"
    coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)

    category = await _browse_ws(hass, f"/{coordinator.server_id}/movielibrary/movies")
    assert "A-Z" in [child["title"] for child in category.send_result.call_args.args[1]["children"]]

    coordinator.client.async_get_items.side_effect = [
        {"Items": [{"Id": "movie-1", "Name": "A Film", "Type": "Movie"}]},
        {"Items": []},
    ]
    results = await _browse_ws(hass, f"/{coordinator.server_id}/movieazletter/movies/A")
    [movie] = results.send_result.call_args.args[1]["children"]
    assert movie["title"] == "A Film"
    assert movie["can_play"] is True

    empty = await _browse_ws(hass, f"/{coordinator.server_id}/movieazletter/movies/B")
    assert empty.send_result.call_args.args[1]["children"] == []
    assert [call.args for call in coordinator.client.async_get_items.await_args_list] == [
        (USER_A,),
        (USER_A,),
    ]
    assert coordinator.client.async_get_users.await_count == 4
    coordinator.get_session.assert_not_called()


@pytest.mark.parametrize("profiles", [[*MALFORMED, PROFILE], [PROFILE, *MALFORMED]])
async def test_browse_accepts_exact_enabled_profile_regardless_of_other_rows(
    hass: HomeAssistant, coordinator: MagicMock, profiles: list[object]
) -> None:
    """Only the verified configured profile can provide library contents."""
    coordinator.client.async_get_users.return_value = profiles
    response = await _browse_ws(hass, f"/{coordinator.server_id}")
    response.send_error.assert_not_called()
    assert [child["title"] for child in response.send_result.call_args.args[1]["children"]] == [
        "Movies",
        "Continue Watching",
        "Favorites",
        "Audio & subtitles",
    ]
    coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)


@pytest.mark.parametrize(
    "profiles",
    [
        [OTHER, None],
        [OTHER, {"Id": "", "Policy": {"IsDisabled": False}}],
        [{"Id": USER_B, "Policy": {"IsDisabled": "false"}}],
        [PROFILE, {"Id": USER_A}],
        [{"Id": USER_A}, PROFILE],
        [PROFILE, {"Id": USER_A, "Policy": {"IsDisabled": True}}],
        [{"Id": USER_A, "Policy": {"IsDisabled": True}}, PROFILE],
    ],
)
async def test_browse_fails_closed_when_malformed_data_leaves_profile_unverified(
    hass: HomeAssistant, coordinator: MagicMock, profiles: list[object]
) -> None:
    """Do not infer deletion or browse with a corrupt or conflicting exact match."""
    coordinator.client.async_get_users.return_value = profiles
    response = await _browse_ws(hass, f"/{coordinator.server_id}")
    response.send_result.assert_not_called()
    _, code, message = response.send_error.call_args.args
    assert code == "browse_media_failed"
    assert "Could not verify the Emby browsing profile" in message
    coordinator.client.async_get_user_views.assert_not_called()


async def test_disabled_profile_is_also_rejected_by_player_browse(
    coordinator: MagicMock,
) -> None:
    """Entity browsing checks the same profile without relying on an active player."""
    from homeassistant.components.media_player.errors import BrowseError

    coordinator.client.async_get_users.return_value = [
        {"Id": USER_A, "Policy": {"IsDisabled": True}},
        OTHER,
    ]
    player = EmbyMediaPlayer(coordinator, "test-device")
    with pytest.raises(BrowseError, match=r"profile is missing or disabled.*Reconfigure"):
        await player.async_browse_media()
    coordinator.client.async_get_user_views.assert_not_called()


@pytest.mark.parametrize("path", ["", "/movieyear/movies", "/movieazletter/movies/A"])
async def test_failed_library_request_is_not_an_empty_folder(
    hass: HomeAssistant, coordinator: MagicMock, path: str
) -> None:
    """A content request can fail after the profile lookup succeeds."""
    coordinator.client.async_get_user_views.side_effect = EmbyConnectionError(PRIVATE)
    coordinator.client.async_get_items.side_effect = EmbyConnectionError(PRIVATE)
    coordinator.client.async_get_years = AsyncMock(side_effect=EmbyConnectionError(PRIVATE))
    response = await _browse_ws(hass, f"/{coordinator.server_id}{path}")
    response.send_result.assert_not_called()
    _, code, message = response.send_error.call_args.args
    assert code == "browse_media_failed"
    assert "Could not browse Emby media" in message
    assert PRIVATE not in message


async def test_player_failed_library_request_is_not_an_empty_folder(
    coordinator: MagicMock,
) -> None:
    """The entity also surfaces failures from browse branches that formerly hid them."""
    from homeassistant.components.media_player.errors import BrowseError

    coordinator.client.async_get_years = AsyncMock(side_effect=EmbyConnectionError(PRIVATE))
    player = EmbyMediaPlayer(coordinator, "test-device")
    with pytest.raises(BrowseError, match="Could not browse Emby media") as error:
        await player.async_browse_media(media_content_id="movieyear:movies")
    assert PRIVATE not in str(error.value)


@pytest.mark.parametrize(
    "path",
    [
        "/library",
        "/folder/",
        "/movieazletter/movies",
        "/tvgenreitems/tv/",
        "/movieyearitems/movies/2024/extra",
        "/moviedecadeitems/movies/bad",
        "/tvdecadeitems/tv/1990x",
        "/madeup/id",
        "/livetv/extra",
    ],
)
async def test_invalid_source_folder_is_not_an_empty_directory(
    hass: HomeAssistant, coordinator: MagicMock, path: str
) -> None:
    coordinator.client.async_get_items.reset_mock()
    response = await _browse_ws(hass, f"/{coordinator.server_id}{path}")
    response.send_result.assert_not_called()
    _, code, message = response.send_error.call_args.args
    assert code == "browse_media_failed"
    assert "Unknown Emby media folder" in message
    coordinator.client.async_get_items.assert_not_called()


@pytest.mark.parametrize("path", ["/folder/123", "/musicalbum/456", "/track/789"])
async def test_legacy_item_identifiers_remain_browsable(
    hass: HomeAssistant, coordinator: MagicMock, path: str
) -> None:
    response = await _browse_ws(hass, f"/{coordinator.server_id}{path}")
    response.send_error.assert_not_called()
    assert response.send_result.call_args.args[1]["children"] == []
    assert (
        coordinator.client.async_get_items.call_args.kwargs["parent_id"] == path.rsplit("/", 1)[1]
    )


@pytest.mark.parametrize(
    "content_id",
    [
        "moviedecadeitems:movies:bad",
        "tvdecadeitems:tv:1991",
        "library:",
        "moviegenreitems:movies::extra",
    ],
)
async def test_invalid_player_folder_is_not_an_empty_directory(
    coordinator: MagicMock, content_id: str
) -> None:
    from homeassistant.components.media_player.errors import BrowseError

    with pytest.raises(BrowseError, match="Unknown Emby media folder"):
        await EmbyMediaPlayer(coordinator, "test-device").async_browse_media(
            media_content_id=content_id
        )
    coordinator.client.async_get_items.assert_not_called()


@pytest.mark.parametrize(
    "body", [{}, {"Items": None}, {"Items": {}}, [], {"Items": [None]}, {"Items": []}]
)
@pytest.mark.parametrize("path", ["", "/movieyearitems/movies/2024", "/moviegenre/movies"])
async def test_source_browse_validates_real_client_items_response(
    hass: HomeAssistant, coordinator: MagicMock, body: object, path: str
) -> None:
    from custom_components.embymedia.api import EmbyClient

    http_response = MagicMock(status=200, reason="OK")
    http_response.json = AsyncMock(side_effect=[[PROFILE], body])
    request = MagicMock()
    request.__aenter__.return_value = http_response
    session = MagicMock(closed=False)
    session.request.return_value = request
    coordinator.client = EmbyClient(
        host="emby.invalid", port=8096, api_key="fixture", session=session
    )
    response = await _browse_ws(hass, f"/{coordinator.server_id}{path}")
    if body == {"Items": []}:
        response.send_error.assert_not_called()
        children = response.send_result.call_args.args[1]["children"]
        assert [child["title"] for child in children] == (
            ["Continue Watching", "Favorites"] if not path else []
        )
    else:
        response.send_result.assert_not_called()
        _, code, message = response.send_error.call_args.args
        assert code == "browse_media_failed"
        assert "Could not browse Emby media" in message


async def test_profile_error_is_translated_before_websocket_send(
    hass: HomeAssistant, coordinator: MagicMock
) -> None:
    """HA sends the guidance itself, not a translation key the UI cannot resolve."""
    hass.config.language = "fr"
    hass.config_entries.async_update_entry(coordinator.config_entry, data={})
    response = await _browse_ws(hass, f"/{coordinator.server_id}")
    _, code, message = response.send_error.call_args.args
    assert code == "browse_media_failed"
    assert "Aucun profil Emby" in message
    assert "Paramètres → Appareils et services → Emby Media" in message
    assert "paramètres de l'intégration, pas dans Médias," in message.replace("\u2019", "'")


async def test_transient_profile_error_gives_native_retry_action_in_french(
    hass: HomeAssistant, coordinator: MagicMock
) -> None:
    """Transient errors explain how to retry within the media browser."""
    hass.config.language = "fr"
    coordinator.client.async_get_users.side_effect = EmbyConnectionError(PRIVATE)
    response = await _browse_ws(hass, f"/{coordinator.server_id}")
    _, code, message = response.send_error.call_args.args
    assert code == "browse_media_failed"
    assert "Revenez en arrière et ouvrez à nouveau ce serveur Emby." in message
    assert "Reconfigurer" not in message


async def test_non_browse_profile_lookup_contract_is_unchanged(
    hass: HomeAssistant, coordinator: MagicMock
) -> None:
    """Search and playback retain their existing exception types and behavior."""
    from homeassistant.components.media_player.errors import BrowseError
    from homeassistant.components.media_source import Unresolvable

    coordinator.client.async_get_users.side_effect = EmbyConnectionError("offline")
    with pytest.raises(Unresolvable, match="Could not verify"):
        await EmbyMediaSource(hass)._async_get_user_id(coordinator)
    with pytest.raises(BrowseError, match="Could not verify"):
        await EmbyMediaPlayer(coordinator, "test-device")._async_ensure_user_exists(USER_A)


def test_browse_translation_key_parity() -> None:
    """Every supported locale provides all browse messages."""
    import json
    from pathlib import Path

    directory = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    source = json.loads((directory / "strings.json").read_text())
    keys = {key for key in source["exceptions"] if key.startswith("browse_")}
    assert len(keys) == 6
    for path in (directory / "translations").glob("*.json"):
        translated = json.loads(path.read_text())["exceptions"]
        assert {key for key in translated if key.startswith("browse_")} == keys
        assert all(translated[key]["message"] for key in keys)


@pytest.mark.parametrize(
    "outcome", ["enabled", "disabled", "unreachable", "cancel_one", "cancel_all", "close"]
)
async def test_overlapping_browse_profile_verifications(
    hass: HomeAssistant, coordinator: MagicMock, outcome: str
) -> None:
    """Both browse paths join only the same active verification, then check again."""
    client = EmbyClient(host="emby.invalid", port=8096, api_key="fixture")
    coordinator.client = client
    player = EmbyMediaPlayer(coordinator, "test-device")
    source = EmbyMediaSource(hass)
    item = MediaSourceItem(hass, DOMAIN, coordinator.server_id, None)
    started = asyncio.Event()
    release = asyncio.Event()
    stopped = asyncio.Event()

    async def fetch(method: str, endpoint: str, include_auth: bool = True) -> object:
        assert (method, endpoint, include_auth) == ("GET", "/Users", True)
        started.set()
        try:
            await release.wait()
            if outcome == "unreachable":
                raise EmbyConnectionError(PRIVATE)
            return (
                [{"Id": USER_A, "Policy": {"IsDisabled": True}}]
                if outcome == "disabled"
                else [PROFILE]
            )
        finally:
            stopped.set()

    with (
        patch.object(client, "_request", side_effect=fetch) as request,
        patch.object(client, "async_get_user_views", return_value=VIEWS) as views,
    ):
        tasks = [
            asyncio.create_task(player.async_browse_media()),
            asyncio.create_task(source.async_browse_media(item)),
        ]
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert request.await_count == 1
            if outcome in {"cancel_one", "cancel_all"}:
                tasks[0].cancel()
                if outcome == "cancel_all":
                    tasks[1].cancel()
            if outcome == "close":
                await client.close()
            elif outcome != "cancel_all":
                release.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
            await asyncio.wait_for(stopped.wait(), 2)
            if outcome in {"disabled", "unreachable"}:
                message = "missing or disabled" if outcome == "disabled" else "Could not verify"
                assert all(isinstance(result, BrowseError) for result in results)
                assert all(message in str(result) for result in results)
                assert all(PRIVATE not in str(result) for result in results)
                views.assert_not_called()
            elif outcome in {"cancel_all", "close"}:
                assert all(isinstance(result, asyncio.CancelledError) for result in results)
                views.assert_not_called()
            elif outcome == "cancel_one":
                assert isinstance(results[0], asyncio.CancelledError)
                assert not isinstance(results[1], BaseException)
                views.assert_awaited_once_with(USER_A)
            else:
                assert all(not isinstance(result, BaseException) for result in results)
                assert views.await_count == 2
            assert client.get_coalescer_stats()["in_flight"] == 0
            request.side_effect = None
            request.return_value = [OTHER]
            with pytest.raises(BrowseError, match="missing or disabled"):
                await source.async_browse_media(item)
            assert request.await_count == 2
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await client.close()


async def test_overlapping_profile_reads_are_browse_only_and_per_client() -> None:
    """The same upstream host does not cause different clients to share verification."""
    first = EmbyClient(host="emby.invalid", port=8096, api_key="fixture")
    second = EmbyClient(host="emby.invalid", port=8096, api_key="fixture")
    started = asyncio.Event()
    release = asyncio.Event()

    async def fetch(*_args: object) -> object:
        started.set()
        await release.wait()
        return [PROFILE]

    with (
        patch.object(first, "_request", side_effect=fetch) as request,
        patch.object(second, "_request", return_value=[OTHER]) as other_request,
    ):
        browse = asyncio.create_task(first.async_get_users(coalesce=True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            plain = asyncio.create_task(first.async_get_users())
            try:
                assert await asyncio.wait_for(second.async_get_users(coalesce=True), 2) == [OTHER]
                assert request.await_count == 2
                other_request.assert_awaited_once_with("GET", "/Users", True)
            finally:
                release.set()
                assert await plain == [PROFILE]
        finally:
            release.set()
            assert await browse == [PROFILE]
