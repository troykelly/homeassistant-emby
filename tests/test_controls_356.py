"""Advertise only supported playback controls; separate stop from clear (Issue #356).

Feature flags are derived from the session's reported SupportedCommands, so
a client advertises shuffle and repeat only when it lists the general command
the integration sends. Emby has no verified queue-clear command, so clear is
never advertised and calling it must neither send Stop as a clear nor touch
the queue. Reported repeat and shuffle state is exposed on the entity.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player import (
    MediaPlayerEntityFeature,
    RepeatMode,
)
from homeassistant.exceptions import HomeAssistantError

from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.models import parse_session

if TYPE_CHECKING:
    from custom_components.embymedia.const import EmbyPlayState, EmbySessionResponse

DEVICE_ID = "device-356"
SESSION_ID = "session-356"

# A client exposing the broad command set (SetShuffleQueue and SetRepeatMode included).
FULL_COMMANDS = [
    "SetVolume",
    "Mute",
    "Unmute",
    "SetShuffleQueue",
    "SetRepeatMode",
    "Stop",
    "Seek",
]
# A minimal client: volume only, no shuffle/repeat commands.
REDUCED_COMMANDS = ["SetVolume", "Mute"]


def _frame(
    commands: list[str],
    play_state: EmbyPlayState | None = None,
    queue_ids: list[str] | None = None,
) -> EmbySessionResponse:
    """Build a raw Emby session frame for a remote-controllable client."""
    frame: EmbySessionResponse = {
        "Id": SESSION_ID,
        "DeviceId": DEVICE_ID,
        "DeviceName": "Living Room",
        "Client": "Emby Theater",
        "SupportsRemoteControl": True,
        "SupportedCommands": commands,
        "LastActivityDate": "2026-12-05T10:00:00.000Z",
    }
    if play_state is not None:
        frame["PlayState"] = play_state
    if queue_ids is not None:
        frame["NowPlayingQueue"] = [{"Id": item_id} for item_id in queue_ids]
    return frame


def _player(
    frame: EmbySessionResponse,
) -> tuple[EmbyMediaPlayer, MagicMock]:
    """Return an entity bound to a parsed session plus its mocked client."""
    coordinator = MagicMock()
    coordinator.get_session.return_value = parse_session(frame)
    client = MagicMock()
    client.async_stop_playback = AsyncMock()
    client.async_send_playback_command = AsyncMock()
    client.async_send_general_command = AsyncMock()
    coordinator.client = client
    return EmbyMediaPlayer(coordinator, DEVICE_ID), client


class TestFeaturesFromSupportedCommands:
    """Shuffle, repeat and clear are advertised only when the client supports them."""

    def test_reduced_commands_do_not_advertise_shuffle_repeat_or_clear(self) -> None:
        """A volume-only client advertises none of shuffle, repeat or clear."""
        player, _ = _player(_frame(REDUCED_COMMANDS, queue_ids=["a", "b", "c"]))

        features = player.supported_features

        assert not features & MediaPlayerEntityFeature.SHUFFLE_SET
        assert not features & MediaPlayerEntityFeature.REPEAT_SET
        assert not features & MediaPlayerEntityFeature.CLEAR_PLAYLIST

    # REGRESSION ANCHOR: passes on pre-change code too (guards behaviour that already held).
    def test_full_commands_advertise_shuffle_and_repeat(self) -> None:
        """A client listing SetShuffleQueue and SetRepeatMode advertises both."""
        player, _ = _player(_frame(FULL_COMMANDS, queue_ids=["a", "b", "c"]))

        features = player.supported_features

        assert features & MediaPlayerEntityFeature.SHUFFLE_SET
        assert features & MediaPlayerEntityFeature.REPEAT_SET

    def test_full_commands_still_do_not_advertise_clear(self) -> None:
        """Clear is withheld even for a full-command client: no verified queue-clear contract."""
        player, _ = _player(_frame(FULL_COMMANDS, queue_ids=["a", "b", "c"]))

        assert not player.supported_features & MediaPlayerEntityFeature.CLEAR_PLAYLIST

    @pytest.mark.parametrize(
        ("commands", "shuffle", "repeat"),
        [
            (["SetShuffleQueue"], True, False),
            (["SetRepeatMode"], False, True),
            ([], False, False),
        ],
    )
    def test_each_control_gated_on_its_own_command(
        self,
        commands: list[str],
        shuffle: bool,
        repeat: bool,
    ) -> None:
        """Shuffle and repeat are advertised independently of one another."""
        player, _ = _player(_frame(commands))

        features = player.supported_features

        assert bool(features & MediaPlayerEntityFeature.SHUFFLE_SET) is shuffle
        assert bool(features & MediaPlayerEntityFeature.REPEAT_SET) is repeat


class TestTransportControlsGate:
    """Transport flags follow SupportedCommands when the client reports it (issue #356)."""

    TRANSPORT_FLAGS = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
    )

    def test_missing_next_track_command_hides_next_track(self) -> None:
        """A non-empty list without NextTrack does not advertise NEXT_TRACK."""
        player, _ = _player(_frame(["Unpause", "Pause", "Stop", "PreviousTrack"]))

        features = player.supported_features

        assert not features & MediaPlayerEntityFeature.NEXT_TRACK
        assert features & MediaPlayerEntityFeature.PREVIOUS_TRACK

    def test_empty_command_list_keeps_all_transport_flags(self) -> None:
        """An empty SupportedCommands list keeps all five transport flags advertised."""
        player, _ = _player(_frame([]))

        assert player.supported_features & self.TRANSPORT_FLAGS == self.TRANSPORT_FLAGS


class TestReportedRepeatAndShuffleState:
    """The repeat and shuffle state reported by the session is exposed on the entity."""

    def test_reported_shuffle_on_and_repeat_all(self) -> None:
        """Shuffle true and RepeatAll reported by the client appear on the entity."""
        play_state: EmbyPlayState = {
            "IsPaused": False,
            "RepeatMode": "RepeatAll",
            "Shuffle": True,
        }
        player, _ = _player(_frame(FULL_COMMANDS, play_state=play_state))

        assert player.shuffle is True
        assert player.repeat == RepeatMode.ALL

    @pytest.mark.parametrize(
        ("emby_mode", "ha_mode"),
        [
            ("RepeatNone", RepeatMode.OFF),
            ("RepeatOne", RepeatMode.ONE),
            ("RepeatAll", RepeatMode.ALL),
        ],
    )
    def test_repeat_mode_maps_to_home_assistant(self, emby_mode: str, ha_mode: RepeatMode) -> None:
        """Each Emby repeat mode maps to the matching Home Assistant mode."""
        play_state: EmbyPlayState = {"RepeatMode": emby_mode}
        player, _ = _player(_frame(FULL_COMMANDS, play_state=play_state))

        assert player.repeat == ha_mode

    # REGRESSION ANCHOR: passes on pre-change code too (guards behaviour that already held).
    def test_unknown_repeat_mode_is_unreported(self) -> None:
        """An unrecognised repeat string is reported as unknown, not guessed."""
        play_state = cast("EmbyPlayState", {"RepeatMode": "RepeatSomethingNew"})
        player, _ = _player(_frame(FULL_COMMANDS, play_state=play_state))

        assert player.repeat is None

    # REGRESSION ANCHOR: passes on pre-change code too (guards behaviour that already held).
    def test_no_play_state_reports_unknown_shuffle_and_repeat(self) -> None:
        """With no PlayState, shuffle and repeat are unknown."""
        player, _ = _player(_frame(FULL_COMMANDS))

        assert player.shuffle is None
        assert player.repeat is None

    # REGRESSION ANCHOR: passes on pre-change code too (guards behaviour that already held).
    def test_play_state_without_repeat_reports_unknown_repeat(self) -> None:
        """PlayState lacking RepeatMode leaves repeat unknown."""
        player, _ = _player(_frame(FULL_COMMANDS, play_state={"IsPaused": False}))

        assert player.repeat is None

    # REGRESSION ANCHOR: passes on pre-change code too (guards behaviour that already held).
    def test_no_session_reports_unknown_shuffle_and_repeat(self) -> None:
        """With no session at all, shuffle and repeat are unknown."""
        coordinator = MagicMock()
        coordinator.get_session.return_value = None
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        assert player.shuffle is None
        assert player.repeat is None


class TestClearWithoutVerifiedContract:
    """Clear never sends Stop as a stand-in and never touches the queue."""

    @pytest.mark.asyncio
    async def test_clear_raises_and_preserves_queue(self) -> None:
        """Clearing a queue on an unverified client raises and sends no command."""
        player, client = _player(_frame(FULL_COMMANDS, queue_ids=["a", "b", "c"]))

        with pytest.raises(HomeAssistantError, match="not supported"):
            await player.async_clear_playlist()

        client.async_stop_playback.assert_not_called()
        client.async_send_playback_command.assert_not_called()
        client.async_send_general_command.assert_not_called()

    @pytest.mark.asyncio
    async def test_clear_without_session_raises_and_sends_nothing(self) -> None:
        """No session still raises: clear is unsupported regardless of session state."""
        coordinator = MagicMock()
        coordinator.get_session.return_value = None
        client = MagicMock()
        client.async_stop_playback = AsyncMock()
        coordinator.client = client
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        with pytest.raises(HomeAssistantError, match="not supported"):
            await player.async_clear_playlist()

        client.async_stop_playback.assert_not_called()


class TestDefensiveShuffleParse:
    """Shuffle passes through only when it is a real bool (issue #356)."""

    @pytest.mark.parametrize("bad_value", ["true", 1, 0, "false"])
    def test_non_bool_shuffle_parses_to_none(self, bad_value: object) -> None:
        """A string or number Shuffle value is unreported (None), not coerced or raised."""
        from custom_components.embymedia.models import parse_play_state

        state = parse_play_state(cast("EmbyPlayState", {"Shuffle": bad_value}))

        assert state.shuffle is None

    def test_bool_shuffle_passes_through(self) -> None:
        """A real bool Shuffle is kept as-is."""
        from custom_components.embymedia.models import parse_play_state

        assert parse_play_state({"Shuffle": True}).shuffle is True
        assert parse_play_state({"Shuffle": False}).shuffle is False
