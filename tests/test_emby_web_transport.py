"""Regression tests for Emby Web and AndroidTv transport (issues #568, #625)."""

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


@pytest.mark.parametrize("profile", ["web", "android_tv"])
async def test_ha_dispatches_transport_services(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    web_frame: EmbySessionResponse,
    android_tv_frame: EmbySessionResponse,
    profile: str,
) -> None:
    """HA accepts all five services and sends their existing Playstate commands."""
    frame = web_frame if profile == "web" else android_tv_frame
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
def test_web_profile_requires_exact_client(web_frame: EmbySessionResponse, client: str) -> None:
    """The same capabilities do not qualify a different client for the exception."""
    web_frame["Client"] = client
    assert not _features(web_frame) & _TRANSPORT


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


def test_android_tv_profile_does_not_borrow_web_exception(
    android_tv_frame: EmbySessionResponse,
) -> None:
    """The Web general-command signature alone does not qualify an AndroidTv."""
    android_tv_frame["SupportedCommands"] = list(_WEB_COMMANDS)
    android_tv_frame["PlayableMediaTypes"] = ["Audio", "Video"]
    assert _features(android_tv_frame) == (
        _BASE_REMOTE_FEATURES | Feature.VOLUME_SET | Feature.REPEAT_SET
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
