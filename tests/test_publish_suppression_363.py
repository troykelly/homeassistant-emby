"""Publication suppression for unchanged session state (Issue #363).

Identical healthy Sessions frames must not re-publish coordinator data, so
no listener (media_player, remote, notify, sensors) re-runs its work. Real
state changes, the first snapshot, offline-to-healthy transitions and the
playback events (Issue #285) must keep working.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Unpack
from unittest.mock import AsyncMock, MagicMock

import pytest
from typing_extensions import TypedDict

from custom_components.embymedia.const import EmbyNowPlayingItem, EmbyPlayState, EmbySessionResponse
from custom_components.embymedia.media_player import EmbyMediaPlayer
from tests.ha_test_support import MockEntityPlatform

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from homeassistant.core import HomeAssistant

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


LISTENER_COUNT = 63
FRAME_REPLAYS = 100


class SessionFramePatch(TypedDict, total=False, closed=True):
    """Fields that this test suite overrides in a valid session response."""

    Id: str
    DeviceId: str
    DeviceName: str
    ApplicationVersion: str
    SupportedCommands: list[str]
    LastActivityDate: str
    NowPlayingItem: EmbyNowPlayingItem
    PlayState: EmbyPlayState


def _frame(**overrides: Unpack[SessionFramePatch]) -> EmbySessionResponse:
    """Build a raw Emby session frame for a healthy, remote-controllable client."""
    return {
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
        **overrides,
    }


def _playing_frame(
    play_state: EmbyPlayState | None = None, **overrides: Unpack[SessionFramePatch]
) -> EmbySessionResponse:
    """Build a frame with an active item; PlayState and top-level fields may be overridden."""
    state: EmbyPlayState = {"PositionTicks": 600_000_000, "IsPaused": False, "CanSeek": True}
    state.update(play_state or {})
    frame: SessionFramePatch = {
        "NowPlayingItem": {"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
        "PlayState": state,
    }
    frame.update(overrides)
    return _frame(**frame)


@pytest.fixture
async def coordinator(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
) -> AsyncIterator[EmbyDataUpdateCoordinator]:
    """Stop real coordinator timers before the event loop closes."""
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    mock_emby_client.async_get_sessions = AsyncMock(return_value=[])
    instance = EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-363",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )
    try:
        yield instance
    finally:
        await instance.async_shutdown()


def _count_listener_calls(coordinator: EmbyDataUpdateCoordinator) -> MagicMock:
    """Register a listener that counts every publication to listeners."""
    listener = MagicMock()
    coordinator.async_add_listener(listener)
    return listener


def _audio_frame(play_state: EmbyPlayState | None) -> EmbySessionResponse:
    """Build a session with non-positional source audio indices."""
    frame = _playing_frame(
        play_state,
        NowPlayingItem={
            "Id": "item-1",
            "Name": "Test Movie",
            "Type": "Movie",
            "MediaStreams": [
                {"Type": "Video", "Index": 3, "Codec": "hevc"},
                {
                    "Type": "Audio",
                    "Index": 8,
                    "Codec": "truehd",
                    "ChannelLayout": "7.1",
                    "DisplayTitle": "Primary",
                },
                {"Type": "Subtitle", "Index": 5},
                {
                    "Type": "Audio",
                    "Index": 0,
                    "Codec": "aac",
                    "ChannelLayout": "stereo",
                    "DisplayTitle": "Commentary",
                },
                {"Type": "Audio", "Index": 17, "Codec": "flac"},
                {"Type": "Audio", "Index": False, "Codec": "bad-index"},
                {"Type": "Audio", "Index": "0", "Codec": "bad-index"},
            ],
        },
    )
    frame["TranscodingInfo"] = {"AudioCodec": "opus"}
    return frame


async def test_audio_selection_updates_ha_state_on_same_item(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    mock_emby_client: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pushed track change updates attributes without fetching session or item data."""
    coordinator.config_entry.runtime_data = MagicMock(server_device_id=None)
    monkeypatch.setattr(coordinator, "get_image_url", MagicMock(return_value="/test-artwork"))
    coordinator._process_sessions_data([_audio_frame({"AudioStreamIndex": 8})])
    platform = MockEntityPlatform(hass, domain="media_player", platform_name="embymedia")
    player = EmbyMediaPlayer(coordinator, "device-1")
    await platform.async_add_entities([player])

    initial = hass.states.get(player.entity_id)
    assert initial is not None
    assert initial.attributes["audio_codec"] == "truehd"

    coordinator._process_sessions_data([_audio_frame({"AudioStreamIndex": 0})])
    await hass.async_block_till_done()
    selected = hass.states.get(player.entity_id)
    assert selected is not None
    assert selected.attributes["media_content_id"] == initial.attributes["media_content_id"]
    assert selected.attributes["audio_codec"] == "aac"
    assert selected.attributes["audio_channel_layout"] == "stereo"
    assert selected.attributes["audio_display_title"] == "Commentary"
    assert selected.attributes["video_codec"] == "hevc"
    mock_emby_client.async_get_sessions.assert_not_awaited()
    mock_emby_client.async_get_items.assert_not_awaited()
    mock_emby_client.async_get_similar_items.assert_not_awaited()


@pytest.mark.parametrize("reported", [None, 5, 42, -1, False, "0", 0.0])
async def test_audio_selection_falls_back_when_index_is_unusable(
    coordinator: EmbyDataUpdateCoordinator, reported: object
) -> None:
    """Do not treat a subtitle, missing index, or non-integer as a selected track."""
    frame = _audio_frame(None) if reported is None else _audio_frame({"AudioStreamIndex": reported})  # type: ignore[typeddict-item]
    coordinator._process_sessions_data([frame])
    player = EmbyMediaPlayer(coordinator, "device-1")
    assert player.audio_codec == "truehd"
    assert player.audio_channel_layout == "7.1"
    assert player.audio_display_title == "Primary"


async def test_selected_audio_missing_metadata_does_not_borrow_first_audio_fields(
    coordinator: EmbyDataUpdateCoordinator,
) -> None:
    """A selected stream may legitimately omit individual fields."""
    coordinator._process_sessions_data([_audio_frame({"AudioStreamIndex": 17})])
    player = EmbyMediaPlayer(coordinator, "device-1")
    assert player.audio_codec == "flac"
    assert player.audio_channel_layout is None
    assert player.audio_display_title is None


class TestUnchangedSnapshotSuppression:
    """Acceptance 1: identical healthy snapshots do not re-publish."""

    @pytest.mark.asyncio
    async def test_100_identical_websocket_frames_publish_once(
        self,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """100 identical Sessions frames after setup invoke the 63 listeners zero times.

        Issue #363 scale: 63 synthetic listeners x 100 identical frames gave
        6,300 callback invocations before this change.
        """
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A changed session notifies only listeners registered for that device."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Metadata-only activity does not notify a stable device listener."""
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
        mock_emby_client: MagicMock,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Poll updates use the same device-scoped fan-out as pushed frames."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Suppressed frames keep the already-published data object."""
        coordinator._process_sessions_data([_frame()])
        published = coordinator.data

        coordinator._process_sessions_data([_frame()])

        assert coordinator.data is published

    @pytest.mark.asyncio
    async def test_last_activity_only_change_does_not_publish(
        self,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A changing LastActivityDate alone is not exposed state, so no publish."""
        coordinator._process_sessions_data([_frame()])
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data(
            [_frame(LastActivityDate="2026-12-05T10:05:00.000Z")],
        )

        assert listener.call_count == 0

    @pytest.mark.asyncio
    async def test_identical_polling_refresh_does_not_notify_listeners(
        self,
        mock_emby_client: MagicMock,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """The poll path keeps the already-published dict for unchanged data."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """The first snapshot publishes even when it is empty."""
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([])

        assert listener.call_count == 1
        assert coordinator.data == {}

    @pytest.mark.asyncio
    async def test_offline_to_healthy_with_equal_data_publishes(
        self,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A recovering coordinator publishes equal data so entities leave unavailable."""
        coordinator._process_sessions_data([_frame()])
        coordinator.last_update_success = False
        listener = _count_listener_calls(coordinator)

        coordinator._process_sessions_data([_frame()])

        assert listener.call_count == 1
        assert coordinator.last_update_success is True

    @pytest.mark.asyncio
    async def test_poll_recovery_notifies_unchanged_device_listener(
        self,
        mock_emby_client: MagicMock,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Unchanged device entities leave unavailable after poll recovery."""
        from custom_components.embymedia.exceptions import EmbyConnectionError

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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A new device changes the device set and publishes."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A pause and a fresh session reset equal-position timestamps."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Stopped and removed devices cannot retain a previous playback timestamp."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """A removed device changes the device set and publishes."""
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
        coordinator: EmbyDataUpdateCoordinator,
        change: Callable[[], EmbySessionResponse],
    ) -> None:
        """Position, seek, pause, volume, item, name, version and command changes publish."""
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Starting playback fires playback_started and publishes."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN

        coordinator._process_sessions_data([_frame()])
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create("media_player", DOMAIN, "server-363_device-1")
        events: list[dict[str, object]] = []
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
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Replaying identical playing frames fires no events and publishes nothing."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN

        coordinator._process_sessions_data([_playing_frame()])
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create("media_player", DOMAIN, "server-363_device-1")
        events: list[dict[str, object]] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))
        listener = _count_listener_calls(coordinator)

        for _ in range(10):
            coordinator._process_sessions_data([_playing_frame()])
        await hass.async_block_till_done()

        assert events == []
        assert listener.call_count == 0
