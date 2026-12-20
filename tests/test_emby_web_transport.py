"""Regression tests for general-command transport (issues #568, #625, #683)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature as Feature
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.helpers import entity_registry as er

from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.models import parse_session

from .conftest import setup_mock_emby_client

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from custom_components.embymedia.const import EmbySessionResponse
    from tests.ha_test_support import MockConfigEntry

_DEVICE_ID = "web-device"
_WEB_COMMANDS = ("SetVolume", "ToggleMute", "SetRepeatMode", "SetShuffle")
_ANDROID_TV_COMMANDS = (
    "DisplayContent",
    "Mute",
    "Unmute",
    "ToggleMute",
    "DisplayMessage",
    "PlayMediaSource",
)
_TRANSPORT = (
    Feature.PLAY | Feature.PAUSE | Feature.STOP | Feature.NEXT_TRACK | Feature.PREVIOUS_TRACK
)
_BASE_REMOTE_FEATURES = (
    Feature.PLAY_MEDIA | Feature.BROWSE_MEDIA | Feature.MEDIA_ENQUEUE | Feature.SEARCH_MEDIA
)
_WINDOWS_GENERAL_FEATURES = (
    _BASE_REMOTE_FEATURES | Feature.VOLUME_SET | Feature.VOLUME_MUTE | Feature.REPEAT_SET
)


@pytest.fixture
def web_frame() -> EmbySessionResponse:
    """Return the capability profile observed on Emby Web 4.10.2.0."""
    return {
        "Id": "web-session",
        "DeviceId": _DEVICE_ID,
        "DeviceName": "Browser",
        "Client": "Emby Web",
        "ApplicationVersion": "4.10.2.0",
        "SupportsRemoteControl": True,
        "PlayableMediaTypes": ["Audio", "Video"],
        "SupportedCommands": list(_WEB_COMMANDS),
        "PlayState": {"CanSeek": False},
    }


@pytest.fixture
def android_tv_frame() -> EmbySessionResponse:
    """Return the capability profile reported in the Shield diagnostics (#625)."""
    return {
        "Id": "shield-session",
        "DeviceId": _DEVICE_ID,
        "DeviceName": "Living Room Shield",
        "Client": "AndroidTv",
        "ApplicationVersion": "2.5.14g",
        "SupportsRemoteControl": True,
        "SupportedCommands": list(_ANDROID_TV_COMMANDS),
        "PlayState": {"CanSeek": False, "IsPaused": False},
        "NowPlayingItem": {"Id": "movie", "Name": "Movie", "Type": "Movie"},
    }


@pytest.fixture
def windows_frame() -> EmbySessionResponse:
    """Reproduce the general-command signature observed on Emby Windows 2.330.2.0."""
    return {
        "Id": "windows-session",
        "DeviceId": _DEVICE_ID,
        "DeviceName": "Desktop",
        "Client": "Emby Windows",
        "ApplicationVersion": "2.330.2.0",
        "SupportsRemoteControl": True,
        "PlayableMediaTypes": ["Audio", "Video"],
        "SupportedCommands": [
            *_WEB_COMMANDS,
            "MoveUp",
            "MoveDown",
            "MoveLeft",
            "MoveRight",
            "Mute",
            "Unmute",
            "SetAudioStreamIndex",
            "SetSubtitleStreamIndex",
            "PlayMediaSource",
        ],
        "PlayState": {"CanSeek": False},
    }


@pytest.mark.parametrize(
    ("state", "can_seek"),
    [
        (MediaPlayerState.IDLE, False),
        (MediaPlayerState.PLAYING, False),
        (MediaPlayerState.PLAYING, True),
        (MediaPlayerState.PAUSED, False),
        (MediaPlayerState.PAUSED, True),
    ],
)
def test_windows_profile_restores_transport(
    windows_frame: EmbySessionResponse, state: MediaPlayerState, can_seek: bool
) -> None:
    """Add transport without inferring seek, shuffle or queue-clear support."""
    if state != MediaPlayerState.IDLE:
        windows_frame["NowPlayingItem"] = {"Id": "movie", "Name": "Movie", "Type": "Movie"}
        windows_frame["PlayState"] = {
            "CanSeek": can_seek,
            "IsPaused": state == MediaPlayerState.PAUSED,
        }
    player = _player(windows_frame)
    assert player.state == state
    expected = _WINDOWS_GENERAL_FEATURES | _TRANSPORT
    if can_seek:
        expected |= Feature.SEEK
    assert player.supported_features == expected


def test_windows_profile_requires_remote_control(windows_frame: EmbySessionResponse) -> None:
    """Keep all feature flags disabled when the session disables remote control."""
    windows_frame["SupportsRemoteControl"] = False
    assert _features(windows_frame) == Feature(0)


@pytest.mark.parametrize("missing_command", _WEB_COMMANDS)
def test_windows_partial_general_profile(
    windows_frame: EmbySessionResponse, missing_command: str
) -> None:
    """A partial signature does not justify transport support."""
    windows_frame["SupportedCommands"].remove(missing_command)
    expected = _WINDOWS_GENERAL_FEATURES
    if missing_command == "SetVolume":
        expected &= ~Feature.VOLUME_SET
    if missing_command == "SetRepeatMode":
        expected &= ~Feature.REPEAT_SET
    assert _features(windows_frame) == expected


@pytest.mark.parametrize("missing_type", ["Audio", "Video"])
def test_windows_partial_media_types(windows_frame: EmbySessionResponse, missing_type: str) -> None:
    """The signature requires both playable media types."""
    windows_frame["PlayableMediaTypes"].remove(missing_type)
    assert _features(windows_frame) == _WINDOWS_GENERAL_FEATURES


def test_navigation_only_client_does_not_gain_transport(windows_frame: EmbySessionResponse) -> None:
    """Navigation and media selection commands alone do not imply Playstate support."""
    windows_frame["SupportedCommands"] = [
        "MoveUp",
        "MoveDown",
        "MoveLeft",
        "MoveRight",
        "PlayMediaSource",
    ]
    assert _features(windows_frame) == _BASE_REMOTE_FEATURES


@pytest.mark.parametrize("command, feature", [("Pause", Feature.PAUSE), ("Seek", Feature(0))])
def test_windows_explicit_playstate(
    windows_frame: EmbySessionResponse, command: str, feature: Feature
) -> None:
    """Explicit Playstate commands have priority over the general-command signature."""
    windows_frame["SupportedCommands"].append(command)
    assert _features(windows_frame) == _WINDOWS_GENERAL_FEATURES | feature


def _player(frame: EmbySessionResponse) -> EmbyMediaPlayer:
    """Construct a player for the parsed session."""
    coordinator = MagicMock()
    coordinator.get_session.return_value = parse_session(frame)
    return EmbyMediaPlayer(coordinator, _DEVICE_ID)


def _features(frame: EmbySessionResponse) -> Feature:
    """Return the features Home Assistant sees for the parsed session."""
    return _player(frame).supported_features


def test_web_profile_restores_only_verified_transport(web_frame: EmbySessionResponse) -> None:
    """Enable five transport flags without inferring mute, shuffle, seek or clear."""
    assert _features(web_frame) == (
        _BASE_REMOTE_FEATURES | Feature.VOLUME_SET | Feature.REPEAT_SET | _TRANSPORT
    )


def test_web_profile_retains_other_explicit_features(web_frame: EmbySessionResponse) -> None:
    """Extra general commands and CanSeek retain their own feature gates."""
    web_frame["SupportedCommands"].extend(["Mute", "Unmute", "SetShuffleQueue"])
    web_frame["PlayState"] = {"CanSeek": True}
    assert _features(web_frame) == (
        _BASE_REMOTE_FEATURES
        | _TRANSPORT
        | Feature.VOLUME_SET
        | Feature.VOLUME_MUTE
        | Feature.REPEAT_SET
        | Feature.SHUFFLE_SET
        | Feature.SEEK
    )


def test_web_profile_with_empty_commands_keeps_original_fallback(
    web_frame: EmbySessionResponse,
) -> None:
    """An empty list still means unreported capabilities, per issue #356."""
    web_frame["SupportedCommands"] = []
    assert _features(web_frame) == _BASE_REMOTE_FEATURES | _TRANSPORT


@pytest.mark.parametrize("profile", ["web", "android_tv", "windows"])
async def test_ha_dispatches_transport_services(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    web_frame: EmbySessionResponse,
    android_tv_frame: EmbySessionResponse,
    windows_frame: EmbySessionResponse,
    profile: str,
) -> None:
    """HA accepts all five services and sends their existing Playstate commands."""
    frame = {"web": web_frame, "android_tv": android_tv_frame, "windows": windows_frame}[profile]
    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
        patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ),
    ):
        client = setup_mock_emby_client(mock_client_class.return_value)
        client.async_get_sessions.return_value = [frame]
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        entity_id = er.async_get(hass).async_get_entity_id(
            "media_player", "embymedia", f"test-server-id_{_DEVICE_ID}"
        )
        assert entity_id is not None
        if profile == "windows":
            state = hass.states.get(entity_id)
            assert state is not None
            assert state.attributes["supported_features"] == _WINDOWS_GENERAL_FEATURES | _TRANSPORT
        for service, command in (
            ("media_pause", "Pause"),
            ("media_play", "Unpause"),
            ("media_next_track", "NextTrack"),
            ("media_previous_track", "PreviousTrack"),
            ("media_stop", "Stop"),
        ):
            client.async_send_playback_command.reset_mock()
            await hass.services.async_call(
                "media_player", service, {"entity_id": entity_id}, blocking=True
            )
            client.async_send_playback_command.assert_awaited_once_with(frame["Id"], command)


@pytest.mark.parametrize("client", ["Unknown", "emby web", "Emby Web Wrapper"])
def test_general_profile_is_client_independent(web_frame: EmbySessionResponse, client: str) -> None:
    """The strong signature does not depend on the client name."""
    web_frame["Client"] = client
    assert _features(web_frame) == (
        _BASE_REMOTE_FEATURES | Feature.VOLUME_SET | Feature.REPEAT_SET | _TRANSPORT
    )


def test_web_profile_requires_remote_control(web_frame: EmbySessionResponse) -> None:
    """The exception does not bypass the remote-control gate."""
    web_frame["SupportsRemoteControl"] = False
    assert _features(web_frame) == Feature(0)


@pytest.mark.parametrize("missing_type", ["Audio", "Video"])
def test_web_profile_requires_both_media_types(
    web_frame: EmbySessionResponse, missing_type: str
) -> None:
    """The exception only applies to clients that advertise both playable types."""
    web_frame["PlayableMediaTypes"].remove(missing_type)
    assert not _features(web_frame) & _TRANSPORT


@pytest.mark.parametrize("missing_command", _WEB_COMMANDS)
def test_web_profile_requires_general_commands(
    web_frame: EmbySessionResponse, missing_command: str
) -> None:
    """A partial general-command profile does not qualify for the exception."""
    web_frame["SupportedCommands"].remove(missing_command)
    assert not _features(web_frame) & _TRANSPORT


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("Pause", Feature.PAUSE),
        ("Unpause", Feature.PLAY),
        ("Stop", Feature.STOP),
        ("NextTrack", Feature.NEXT_TRACK),
        ("PreviousTrack", Feature.PREVIOUS_TRACK),
        ("Seek", Feature(0)),
        ("PlayPause", Feature(0)),
        ("SeekRelative", Feature(0)),
        ("FastForward", Feature(0)),
        ("Rewind", Feature(0)),
    ],
)
def test_web_profile_defers_to_reported_playstate_commands(
    web_frame: EmbySessionResponse, command: str, expected: Feature
) -> None:
    """Keep the normal gates if the client explicitly reports a Playstate command."""
    web_frame["SupportedCommands"].append(command)
    assert _features(web_frame) & (_TRANSPORT | Feature.SEEK) == expected


@pytest.mark.parametrize("paused", [False, True])
def test_android_tv_profile_restores_transport(
    android_tv_frame: EmbySessionResponse, paused: bool
) -> None:
    """Expose transport for a playing or paused Shield without inferring seek."""
    android_tv_frame["PlayState"]["IsPaused"] = paused
    player = _player(android_tv_frame)
    assert player.state == (MediaPlayerState.PAUSED if paused else MediaPlayerState.PLAYING)
    assert player.supported_features == _BASE_REMOTE_FEATURES | _TRANSPORT | Feature.VOLUME_MUTE


def test_android_tv_profile_retains_other_explicit_features(
    android_tv_frame: EmbySessionResponse,
) -> None:
    """Extra general commands and CanSeek retain their own gates."""
    android_tv_frame["SupportedCommands"].extend(["SetVolume", "SetRepeatMode", "SetShuffleQueue"])
    android_tv_frame["PlayState"]["CanSeek"] = True
    assert _features(android_tv_frame) == (
        _BASE_REMOTE_FEATURES
        | _TRANSPORT
        | Feature.VOLUME_MUTE
        | Feature.VOLUME_SET
        | Feature.REPEAT_SET
        | Feature.SHUFFLE_SET
        | Feature.SEEK
    )


@pytest.mark.parametrize("client", ["Unknown", "Android", "androidtv", "AndroidTv Wrapper"])
def test_android_tv_profile_requires_exact_client(
    android_tv_frame: EmbySessionResponse, client: str
) -> None:
    """Do not infer transport for a different client with these general commands."""
    android_tv_frame["Client"] = client
    assert _features(android_tv_frame) == _BASE_REMOTE_FEATURES | Feature.VOLUME_MUTE


def test_android_tv_profile_requires_remote_control(android_tv_frame: EmbySessionResponse) -> None:
    """Disabled remote access still suppresses all features."""
    android_tv_frame["SupportsRemoteControl"] = False
    assert _features(android_tv_frame) == Feature(0)


def test_android_tv_profile_with_empty_commands_keeps_original_fallback(
    android_tv_frame: EmbySessionResponse,
) -> None:
    """An empty list still means unreported capabilities (issue #356)."""
    android_tv_frame["SupportedCommands"] = []
    assert _features(android_tv_frame) == _BASE_REMOTE_FEATURES | _TRANSPORT


def test_android_tv_accepts_strong_general_signature(
    android_tv_frame: EmbySessionResponse,
) -> None:
    """The strong general-command signature applies independently of the client."""
    android_tv_frame["SupportedCommands"] = list(_WEB_COMMANDS)
    android_tv_frame["PlayableMediaTypes"] = ["Audio", "Video"]
    assert _features(android_tv_frame) == (
        _BASE_REMOTE_FEATURES | Feature.VOLUME_SET | Feature.REPEAT_SET | _TRANSPORT
    )


@pytest.mark.parametrize("missing_command", _ANDROID_TV_COMMANDS)
def test_android_tv_profile_requires_general_commands(
    android_tv_frame: EmbySessionResponse, missing_command: str
) -> None:
    """Do not extend the fallback to an unverified partial profile."""
    android_tv_frame["SupportedCommands"].remove(missing_command)
    assert not _features(android_tv_frame) & _TRANSPORT


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("Pause", Feature.PAUSE),
        ("Unpause", Feature.PLAY),
        ("Stop", Feature.STOP),
        ("NextTrack", Feature.NEXT_TRACK),
        ("PreviousTrack", Feature.PREVIOUS_TRACK),
        ("Seek", Feature(0)),
        ("PlayPause", Feature(0)),
        ("SeekRelative", Feature(0)),
        ("FastForward", Feature(0)),
        ("Rewind", Feature(0)),
    ],
)
@pytest.mark.parametrize("paused", [False, True])
def test_android_tv_profile_defers_to_reported_playstate_commands(
    android_tv_frame: EmbySessionResponse, command: str, expected: Feature, paused: bool
) -> None:
    """Explicit Playstate capabilities take precedence, even when paused."""
    android_tv_frame["PlayState"]["IsPaused"] = paused
    android_tv_frame["SupportedCommands"].append(command)
    assert _features(android_tv_frame) == _BASE_REMOTE_FEATURES | Feature.VOLUME_MUTE | expected
