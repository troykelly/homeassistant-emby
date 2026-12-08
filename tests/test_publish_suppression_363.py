"""Publication suppression for unchanged session state (Issue #363).

Identical healthy Sessions frames must not re-publish coordinator data, so
no listener (media_player, remote, notify, sensors) re-runs its work. Real
state changes, the first snapshot, offline-to-healthy transitions and the
playback events (Issue #285) must keep working.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


LISTENER_COUNT = 63
FRAME_REPLAYS = 100


def _frame(**overrides: Any) -> dict[str, Any]:
    """Build a raw Emby session frame for a healthy, remote-controllable client."""
    frame: dict[str, Any] = {
        "Id": "sess-1",
        "DeviceId": "device-1",
        "DeviceName": "Living Room",
        "Client": "Emby Theater",
        "ApplicationVersion": "4.8.0",
        "SupportsRemoteControl": True,
        "UserId": "user-1",
        "UserName": "alice",
        "SupportedCommands": ["SetVolume", "Mute"],
        "LastActivityDate": "2026-12-05T10:00:00.000Z",
    }
    frame.update(overrides)
    return frame


def _playing_frame(play_state: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """Build a frame with an active item; PlayState and top-level fields may be overridden."""
    state: dict[str, Any] = {"PositionTicks": 600_000_000, "IsPaused": False, "CanSeek": True}
    state.update(play_state or {})
    frame: dict[str, Any] = {
        "NowPlayingItem": {"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
        "PlayState": state,
    }
    frame.update(overrides)
    return _frame(**frame)


def _make_coordinator(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
) -> EmbyDataUpdateCoordinator:
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    mock_emby_client.async_get_sessions = AsyncMock(return_value=[])
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-363",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )


def _count_listener_calls(coordinator: EmbyDataUpdateCoordinator) -> MagicMock:
    """Register a listener that counts every publication to listeners."""
    listener = MagicMock()
    coordinator.async_add_listener(listener)
    return listener


class TestUnchangedSnapshotSuppression:
    """Acceptance 1: identical healthy snapshots do not re-publish."""

    @pytest.mark.asyncio
    async def test_100_identical_websocket_frames_publish_once(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """100 identical Sessions frames after setup invoke the 63 listeners zero times.

        Issue #363 scale: 63 synthetic listeners x 100 identical frames gave
        6,300 callback invocations before this change.
        """
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        listeners = [MagicMock() for _ in range(LISTENER_COUNT)]
        for listener in listeners:
            coordinator.async_add_listener(listener)

        # Setup publication: the first snapshot is always published.
        coordinator._process_sessions_data([_playing_frame()])
        assert sum(listener.call_count for listener in listeners) == LISTENER_COUNT

        for listener in listeners:
            listener.reset_mock()
        for _ in range(FRAME_REPLAYS):
            coordinator._process_sessions_data([_playing_frame()])

        assert sum(listener.call_count for listener in listeners) == 0

    @pytest.mark.asyncio
    async def test_change_for_one_client_only_notifies_that_client(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A changed session notifies only listeners registered for that device."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data(
            [_frame(), _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen")],
        )
        first_listener = MagicMock()
        second_listener = MagicMock()
        coordinator.async_add_listener(first_listener, frozenset({"device-1"}))
        coordinator.async_add_listener(second_listener, frozenset({"device-2"}))
        first_listener.reset_mock()
        second_listener.reset_mock()

        coordinator._process_sessions_data(
            [
                _frame(DeviceName="Den"),
                _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen"),
            ],
        )

        assert first_listener.call_count == 1
        assert second_listener.call_count == 0

    @pytest.mark.asyncio
    async def test_last_activity_change_does_not_notify_other_device(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Metadata-only activity does not notify a stable device listener."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data(
            [_frame(), _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen")]
        )
        listener = MagicMock()
        coordinator.async_add_listener(listener, frozenset({"device-2"}))
        coordinator._process_sessions_data(
            [
                _frame(DeviceName="Den"),
                _frame(
                    Id="sess-2",
                    DeviceId="device-2",
                    DeviceName="Kitchen",
                    LastActivityDate="2026-12-05T11:00:00.000Z",
                ),
            ]
        )
        assert listener.call_count == 0

    @pytest.mark.asyncio
    async def test_poll_change_notifies_only_changed_device(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Poll updates use the same device-scoped fan-out as pushed frames."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[_frame(), _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen")]
        )
        await coordinator.async_refresh()
        first = MagicMock()
        second = MagicMock()
        coordinator.async_add_listener(first, frozenset({"device-1"}))
        coordinator.async_add_listener(second, frozenset({"device-2"}))
        mock_emby_client.async_get_sessions.return_value = [
            _frame(DeviceName="Den"),
            _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen"),
        ]
        await coordinator.async_refresh()
        assert first.call_count == 1
        assert second.call_count == 0

    @pytest.mark.asyncio
    async def test_identical_frames_do_not_replace_coordinator_data(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Suppressed frames keep the already-published data object."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        published = coordinator.data

        coordinator._process_sessions_data([_frame()])

        assert coordinator.data is published

    @pytest.mark.asyncio
    async def test_last_activity_only_change_does_not_publish(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A changing LastActivityDate alone is not exposed state, so no publish."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data(
            [_frame(LastActivityDate="2026-12-05T10:05:00.000Z")],
        )

        assert listener.call_count == 0

    @pytest.mark.asyncio
    async def test_identical_polling_refresh_does_not_notify_listeners(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """The poll path keeps the already-published dict for unchanged data."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[copy.deepcopy(_frame())],
        )
        await coordinator.async_refresh()
        published = coordinator.data
        listener = _count_listener_calls(coordinator)

        for _ in range(100):
            await coordinator.async_refresh()

        assert listener.call_count == 0
        assert coordinator.data is published


class TestPublicationPreserved:
    """Acceptance 2 and preservation: first, offline-to-healthy and real changes publish."""

    @pytest.mark.asyncio
    async def test_first_snapshot_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """The first snapshot publishes even when it is empty."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([])

        assert listener.call_count == 1
        assert coordinator.data == {}

    @pytest.mark.asyncio
    async def test_offline_to_healthy_with_equal_data_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A recovering coordinator publishes equal data so entities leave unavailable."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        coordinator.last_update_success = False
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([_frame()])

        assert listener.call_count == 1
        assert coordinator.last_update_success is True

    @pytest.mark.asyncio
    async def test_poll_recovery_notifies_unchanged_device_listener(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Unchanged device entities leave unavailable after poll recovery."""
        from custom_components.embymedia.exceptions import EmbyConnectionError

        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        frames = [_frame(), _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen")]
        mock_emby_client.async_get_sessions = AsyncMock(return_value=frames)
        await coordinator.async_refresh()
        first = MagicMock()
        second = MagicMock()
        coordinator.async_add_listener(first, frozenset({"device-1"}))
        coordinator.async_add_listener(second, frozenset({"device-2"}))
        mock_emby_client.async_get_sessions.side_effect = EmbyConnectionError("offline")
        await coordinator.async_refresh()
        assert coordinator.last_update_success is False
        first.reset_mock()
        second.reset_mock()
        mock_emby_client.async_get_sessions.side_effect = None
        await coordinator.async_refresh()
        assert coordinator.last_update_success is True
        assert first.call_count == 1
        assert second.call_count == 1

    @pytest.mark.asyncio
    async def test_device_added_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A new device changes the device set and publishes."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data(
            [_frame(), _frame(Id="sess-2", DeviceId="device-2", DeviceName="Kitchen")],
        )

        assert listener.call_count == 1
        assert set(coordinator.data or {}) == {"device-1", "device-2"}

    @pytest.mark.asyncio
    async def test_position_timestamp_tracks_pause_and_session_identity(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A pause and a fresh session reset equal-position timestamps."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_playing_frame()])
        first = coordinator.position_updated_at("device-1", 60.0)
        assert coordinator.position_updated_at("device-1", 60.0) == first
        coordinator._process_sessions_data([_playing_frame({"IsPaused": True})])
        paused = coordinator.position_updated_at("device-1", 60.0)
        assert paused > first
        assert coordinator.position_updated_at("device-1", 60.0) == paused
        coordinator._process_sessions_data([_playing_frame({"IsPaused": False})])
        resumed = coordinator.position_updated_at("device-1", 60.0)
        assert resumed > paused
        coordinator._process_sessions_data([_playing_frame(Id="sess-new")])
        assert coordinator.position_updated_at("device-1", 60.0) > resumed

    @pytest.mark.asyncio
    async def test_position_timestamp_resets_after_stop_and_device_removal(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Stopped and removed devices cannot retain a previous playback timestamp."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_playing_frame()])
        initial = coordinator.position_updated_at("device-1", 60.0)
        coordinator._process_sessions_data([_frame()])
        coordinator._process_sessions_data([_playing_frame()])
        restarted = coordinator.position_updated_at("device-1", 60.0)
        assert restarted > initial
        coordinator._process_sessions_data([])
        coordinator._process_sessions_data([_playing_frame()])
        assert coordinator.position_updated_at("device-1", 60.0) > restarted

    @pytest.mark.asyncio
    async def test_device_removed_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A removed device changes the device set and publishes."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([])

        assert listener.call_count == 1
        assert coordinator.data == {}

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(
                lambda: _playing_frame({"PositionTicks": 900_000_000}),
                id="position-seek",
            ),
            pytest.param(lambda: _playing_frame({"IsPaused": True}), id="pause"),
            pytest.param(lambda: _playing_frame({"VolumeLevel": 40}), id="volume"),
            pytest.param(
                lambda: _playing_frame(
                    NowPlayingItem={"Id": "item-2", "Name": "Next", "Type": "Movie"},
                ),
                id="item-change",
            ),
            pytest.param(lambda: _playing_frame(DeviceName="Den"), id="device-name"),
            pytest.param(
                lambda: _playing_frame(ApplicationVersion="4.9.0"),
                id="app-version",
            ),
            pytest.param(
                lambda: _playing_frame(SupportedCommands=["Mute"]),
                id="commands",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_real_state_change_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
        change: Callable[[], dict[str, Any]],
    ) -> None:
        """Position, seek, pause, volume, item, name, version and command changes publish."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_playing_frame()])
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([change()])

        assert listener.call_count == 1


class TestPlaybackEventsPreserved:
    """Playback events (Issue #285) keep firing with suppression in place."""

    @pytest.mark.asyncio
    async def test_playback_started_fires_and_publishes(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Starting playback fires playback_started and publishes."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN

        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_frame()])
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create("media_player", DOMAIN, "server-363_device-1")
        events: list[dict[str, Any]] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([_playing_frame()])
        await hass.async_block_till_done()

        assert [e["type"] for e in events] == ["playback_started"]
        assert listener.call_count == 1

    @pytest.mark.asyncio
    async def test_identical_frames_fire_no_playback_events(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Replaying identical playing frames fires no events and publishes nothing."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN

        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        coordinator._process_sessions_data([_playing_frame()])
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create("media_player", DOMAIN, "server-363_device-1")
        events: list[dict[str, Any]] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))
        listener = _count_listener_calls(coordinator)

        for _ in range(10):
            coordinator._process_sessions_data([_playing_frame()])
        await hass.async_block_till_done()

        assert events == []
        assert listener.call_count == 0
