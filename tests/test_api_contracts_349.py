"""HTTP-boundary contract tests for Emby playback and command requests (#349).

These tests mock ``aiohttp.ClientSession`` (the real transport boundary) rather
than the client's own request helpers. The assertions read the exact method,
URL path, ``params`` (query string) and ``json`` body the client hands to
``ClientSession.post``, which is what aiohttp serializes onto the wire.

Documented placement (Emby REST API):
- POST /Sessions/{Id}/Playing takes ItemIds, StartPositionTicks and PlayCommand
  as QUERY parameters.
  https://dev.emby.media/reference/RestAPI/SessionsService/postSessionsByIdPlaying.html
- POST /Sessions/{Id}/Command takes a GeneralCommand body with Name,
  ControllingUserId and Arguments. Volume is SetVolume with Arguments.
  https://dev.emby.media/reference/RestAPI/SessionsService/postSessionsByIdCommand.html
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.embymedia.api import EmbyClient

SESSION_ID = "dummy-session-0001"
ITEM_ID = "dummy-item-0002"
ITEM_ID_2 = "dummy-item-0003"
TICKS_PER_SECOND = 10_000_000

BASE_PATH = f"/Sessions/{SESSION_ID}"


def _make_mock_session() -> MagicMock:
    """Build a mock aiohttp ClientSession whose post() returns a 204 response."""
    response = MagicMock()
    response.status = 204
    response.reason = "No Content"
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)

    session = MagicMock()
    session.post = MagicMock(return_value=response)
    session.closed = False
    session.close = AsyncMock()
    return session


async def _capture(
    action: Callable[[EmbyClient], Awaitable[None]],
) -> tuple[str, dict[str, str], object]:
    """Run one client call and return the single outbound POST.

    Returns:
        (path, query_params, json_body) as handed to aiohttp ClientSession.post.
        The URL itself must carry no query string: query params go via params=.
    """
    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = _make_mock_session()
        mock_session_class.return_value = mock_session
        client = EmbyClient(host="emby.local", port=8096, api_key="test-key")
        try:
            await action(client)
        finally:
            await client.close()

    mock_session.post.assert_called_once()
    call = mock_session.post.call_args
    url: str = call.args[0]
    assert "?" not in url, "query parameters must not be embedded in the URL"
    path = url.removeprefix("http://emby.local:8096")
    params: dict[str, str] = dict(call.kwargs.get("params") or {})
    return path, params, call.kwargs.get("json")


class TestPlayItemsHttpBoundary:
    """POST /Sessions/{Id}/Playing carries play parameters in the query string."""

    @pytest.mark.asyncio
    async def test_play_now_immediate_uses_query_parameters(self) -> None:
        """Immediate play: ItemIds/StartPositionTicks/PlayCommand in the query."""

        async def action(client: EmbyClient) -> None:
            await client.async_play_items(
                SESSION_ID,
                [ITEM_ID],
                start_position_ticks=0,
                play_command="PlayNow",
            )

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Playing"
        assert params == {
            "ItemIds": ITEM_ID,
            "StartPositionTicks": "0",
            "PlayCommand": "PlayNow",
        }
        assert body is None

    @pytest.mark.asyncio
    async def test_play_last_queued_append_uses_query_parameters(self) -> None:
        """Queued append (PlayLast): comma-delimited ItemIds in the query."""

        async def action(client: EmbyClient) -> None:
            await client.async_play_items(
                SESSION_ID,
                [ITEM_ID, ITEM_ID_2],
                start_position_ticks=0,
                play_command="PlayLast",
            )

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Playing"
        assert params == {
            "ItemIds": f"{ITEM_ID},{ITEM_ID_2}",
            "StartPositionTicks": "0",
            "PlayCommand": "PlayLast",
        }
        assert body is None

    @pytest.mark.asyncio
    async def test_resume_at_position_offset_uses_ticks_in_query(self) -> None:
        """Resume at 90s: StartPositionTicks is the tick count in the query."""
        position_ticks = 90 * TICKS_PER_SECOND

        async def action(client: EmbyClient) -> None:
            await client.async_play_items(
                SESSION_ID,
                [ITEM_ID],
                start_position_ticks=position_ticks,
                play_command="PlayNow",
            )

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Playing"
        assert params == {
            "ItemIds": ITEM_ID,
            "StartPositionTicks": str(position_ticks),
            "PlayCommand": "PlayNow",
        }
        assert body is None


class TestSetVolumeHttpBoundary:
    """SetVolume uses the generic POST /Sessions/{Id}/Command envelope."""

    @pytest.mark.asyncio
    async def test_set_volume_zero_uses_generic_command_envelope(self) -> None:
        """SetVolume 0: Name + Arguments.Volume on the generic command route."""

        async def action(client: EmbyClient) -> None:
            await client.async_send_command(
                SESSION_ID,
                "SetVolume",
                {"Volume": "0"},
            )

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Command"
        assert params == {}
        assert body == {"Name": "SetVolume", "Arguments": {"Volume": "0"}}

    @pytest.mark.asyncio
    async def test_set_volume_hundred_uses_generic_command_envelope(self) -> None:
        """SetVolume 100: Name + Arguments.Volume on the generic command route."""

        async def action(client: EmbyClient) -> None:
            await client.async_send_command(
                SESSION_ID,
                "SetVolume",
                {"Volume": "100"},
            )

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Command"
        assert params == {}
        assert body == {"Name": "SetVolume", "Arguments": {"Volume": "100"}}


class TestNamedCommandEnvelope:
    """Other named commands sharing the builder also use the envelope."""

    @pytest.mark.asyncio
    async def test_mute_uses_generic_command_envelope(self) -> None:
        """Mute is Name=Mute on the generic route, with no Arguments key."""

        async def action(client: EmbyClient) -> None:
            await client.async_send_command(SESSION_ID, "Mute")

        path, params, body = await _capture(action)

        assert path == f"{BASE_PATH}/Command"
        assert params == {}
        assert body == {"Name": "Mute"}


async def _set_volume_via_media_player(volume: float) -> tuple[str, str, dict[str, str], object]:
    """Drive EmbyMediaPlayer.async_set_volume_level through a real EmbyClient.

    Only aiohttp.ClientSession is mocked, so the body captured is what the
    integration hands to the HTTP layer for the HA volume value.
    """
    from custom_components.embymedia.media_player import EmbyMediaPlayer

    coordinator = MagicMock()
    coordinator.get_session.return_value = MagicMock(session_id=SESSION_ID)
    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = _make_mock_session()
        mock_session_class.return_value = mock_session
        client = EmbyClient(host="emby.local", port=8096, api_key="test-key")
        coordinator.client = client
        player = EmbyMediaPlayer(coordinator, "device-abc")
        try:
            await player.async_set_volume_level(volume)
        finally:
            await client.close()

    mock_session.post.assert_called_once()
    call = mock_session.post.call_args
    url: str = call.args[0]
    path = url.removeprefix("http://emby.local:8096")
    params: dict[str, str] = dict(call.kwargs.get("params") or {})
    return "POST", path, params, call.kwargs.get("json")


class TestVolumeArgumentsAreStrings:
    """GeneralCommand.Arguments is Dictionary<string,string> (SDK), so volume is a string."""

    @pytest.mark.asyncio
    async def test_media_player_set_volume_zero_sends_string_argument(self) -> None:
        """HA volume 0.0 reaches the wire as Arguments.Volume == "0" (string)."""
        method, path, params, body = await _set_volume_via_media_player(0.0)

        assert method == "POST"
        assert path == f"{BASE_PATH}/Command"
        assert params == {}
        assert body == {"Name": "SetVolume", "Arguments": {"Volume": "0"}}

    @pytest.mark.asyncio
    async def test_media_player_set_volume_hundred_sends_string_argument(self) -> None:
        """HA volume 1.0 reaches the wire as Arguments.Volume == "100" (string)."""
        method, path, params, body = await _set_volume_via_media_player(1.0)

        assert method == "POST"
        assert path == f"{BASE_PATH}/Command"
        assert params == {}
        assert body == {"Name": "SetVolume", "Arguments": {"Volume": "100"}}
