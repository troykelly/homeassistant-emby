"""Verify HA playback state and actions at the Emby HTTP boundary (#686)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature as Feature
from homeassistant.exceptions import ServiceNotSupported
from homeassistant.helpers import entity_registry as er

from custom_components.embymedia.api import EmbyClient

from .conftest import setup_mock_emby_client

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from homeassistant.core import HomeAssistant

    from custom_components.embymedia.const import EmbySessionResponse
    from tests.ha_test_support import MockConfigEntry


@pytest.fixture
def frame() -> EmbySessionResponse:
    """Return a device with explicit controls and reported state."""
    return {
        "Id": "playback-session",
        "DeviceId": "playback-device",
        "DeviceName": "Playback Device",
        "Client": "Emby Test Client",
        "SupportsRemoteControl": True,
        "SupportedCommands": ["SetVolume", "Mute", "Unmute", "SetRepeatMode", "Stop"],
        "NowPlayingItem": {"Id": "second", "Name": "Movie", "Type": "Movie"},
        "NowPlayingQueue": [{"Id": "first"}, {"Id": "second"}],
        "PlayState": {
            "CanSeek": True,
            "PositionTicks": 80_000_000,
            "VolumeLevel": 25,
            "IsMuted": False,
            "RepeatMode": "RepeatNone",
        },
    }


@pytest.fixture
async def loaded_player(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, frame: EmbySessionResponse
) -> AsyncIterator[tuple[str, MagicMock]]:
    """Load a real HA entity with real command methods and no network access."""
    http = MagicMock(closed=False)
    http.post.return_value.__aenter__.return_value.status = 204
    api = EmbyClient(host="mock-emby.invalid", port=8096, api_key="mock-key", session=http)
    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.embymedia.EmbyClient", autospec=True) as client_class,
        patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ),
    ):
        client = setup_mock_emby_client(client_class.return_value)
        client.async_get_sessions.return_value = [frame]
        client.async_send_command = api.async_send_command
        client.async_send_general_command = api.async_send_general_command
        client.async_send_seek = api.async_send_seek
        client.async_play_items = api.async_play_items
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = er.async_get(hass).async_get_entity_id(
            "media_player", "embymedia", "test-server-id_playback-device"
        )
        assert entity_id is not None
        yield entity_id, http.post


async def test_actions_send_wire_commands_and_state_follows_session(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    loaded_player: tuple[str, MagicMock],
    frame: EmbySessionResponse,
) -> None:
    """Use native HA actions, then inject a fresh Emby session for feedback."""
    entity_id, post = loaded_player
    initial = hass.states.get(entity_id)
    assert initial is not None
    assert initial.attributes["volume_level"] == 0.25
    assert initial.attributes["is_volume_muted"] is False
    assert initial.attributes["repeat"] == "off"
    assert initial.attributes["media_position"] == 8

    for action, data, endpoint, body, query in (
        (
            "volume_set",
            {"volume_level": 0.45},
            "Command",
            {"Name": "SetVolume", "Arguments": {"Volume": "45"}},
            None,
        ),
        ("volume_up", {}, "Command", {"Name": "SetVolume", "Arguments": {"Volume": "35"}}, None),
        ("volume_down", {}, "Command", {"Name": "SetVolume", "Arguments": {"Volume": "15"}}, None),
        ("volume_mute", {"is_volume_muted": True}, "Command", {"Name": "Mute"}, None),
        ("volume_mute", {"is_volume_muted": False}, "Command", {"Name": "Unmute"}, None),
        (
            "repeat_set",
            {"repeat": "one"},
            "Command",
            {"Name": "SetRepeatMode", "Arguments": {"RepeatMode": "RepeatOne"}},
            None,
        ),
        (
            "media_seek",
            {"seek_position": 12.5},
            "Playing/Seek",
            None,
            {"SeekPositionTicks": "125000000"},
        ),
    ):
        post.reset_mock()
        await hass.services.async_call(
            "media_player", action, {"entity_id": entity_id, **data}, blocking=True
        )
        assert post.call_count == 1
        assert post.call_args.args == (
            f"http://mock-emby.invalid:8096/Sessions/playback-session/{endpoint}",
        )
        assert post.call_args.kwargs["json"] == body
        assert post.call_args.kwargs["params"] == query

    assert hass.states.get(entity_id) == initial
    frame["PlayState"].update(
        VolumeLevel=45,
        IsMuted=True,
        RepeatMode="RepeatOne",
        PositionTicks=125_000_000,
        CanSeek=False,
    )
    await mock_config_entry.runtime_data.session_coordinator.async_refresh()
    updated = hass.states.get(entity_id)
    assert updated is not None
    assert updated.attributes["volume_level"] == 0.45
    assert updated.attributes["is_volume_muted"] is True
    assert updated.attributes["repeat"] == "one"
    assert updated.attributes["media_position"] == 12
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            "media_player",
            "media_seek",
            {"entity_id": entity_id, "seek_position": 10},
            blocking=True,
        )
    assert post.call_count == 1


@pytest.mark.parametrize(("mode", "expected"), [("add", "PlayLast"), ("next", "PlayNext")])
async def test_ha_enqueue_requests_session_queue_change(
    hass: HomeAssistant, loaded_player: tuple[str, MagicMock], mode: str, expected: str
) -> None:
    """Enqueue sends a query to the real session endpoint, not a local queue update."""
    entity_id, post = loaded_player
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": entity_id,
            "media_content_type": "movie",
            "media_content_id": "third",
            "enqueue": mode,
        },
        blocking=True,
    )
    assert post.call_count == 1
    assert post.call_args.args == (
        "http://mock-emby.invalid:8096/Sessions/playback-session/Playing",
    )
    assert post.call_args.kwargs["json"] is None
    assert post.call_args.kwargs["params"] == {
        "ItemIds": "third",
        "PlayCommand": expected,
        "StartPositionTicks": "0",
    }
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["queue_size"] == 2
    assert state.attributes["queue_position"] == 2


@pytest.mark.parametrize("commands", [["Mute"], ["Unmute"], ["ToggleMute"]])
async def test_ha_withholds_partial_mute_control(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    loaded_player: tuple[str, MagicMock],
    frame: EmbySessionResponse,
    commands: list[str],
) -> None:
    """HA cannot dispatch a two-way mute control with only one direction or toggle."""
    entity_id, post = loaded_player
    frame["SupportedCommands"] = commands
    await mock_config_entry.runtime_data.session_coordinator.async_refresh()
    state = hass.states.get(entity_id)
    assert state is not None
    assert not state.attributes["supported_features"] & Feature.VOLUME_MUTE
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            "media_player",
            "volume_mute",
            {"entity_id": entity_id, "is_volume_muted": False},
            blocking=True,
        )
    post.assert_not_called()


@pytest.mark.parametrize(
    ("current_id", "queue", "position"),
    [
        ("first", ["first", "second"], 1),
        ("second", ["first", "second"], 2),
        (None, ["first", "second"], None),
        ("unknown", ["first", "second"], None),
        ("second", ["second", "first", "second"], None),
        ("", ["", "first"], None),
    ],
)
async def test_ha_reports_queue_position_only_for_unique_match(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    loaded_player: tuple[str, MagicMock],
    frame: EmbySessionResponse,
    current_id: str | None,
    queue: list[str],
    position: int | None,
) -> None:
    """Keep the reported queue, but remove stale or ambiguous position attributes."""
    entity_id, post = loaded_player
    if current_id is None:
        del frame["NowPlayingItem"]
    else:
        frame["NowPlayingItem"]["Id"] = current_id
    frame["NowPlayingQueue"] = [{"Id": item_id} for item_id in queue]
    await mock_config_entry.runtime_data.session_coordinator.async_refresh()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["queue_size"] == len(queue)
    if position is None:
        assert "queue_position" not in state.attributes
    else:
        assert state.attributes["queue_position"] == position
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            "media_player", "clear_playlist", {"entity_id": entity_id}, blocking=True
        )
    post.assert_not_called()
