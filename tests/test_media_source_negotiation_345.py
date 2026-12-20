"""Issue #345: resolver negotiates playback from the configured stream settings.

Every test goes through the public ``async_resolve_media`` entry point. The
Emby PlaybackInfo response is faked on the coordinator client; the assertions
check the PlaybackInfo request, the signed stream request, and the MIME type.

Acceptance criteria:
1. Direct-play-capable and transcode-only fixtures resolve through the resolver.
2. Disabling direct play and lowering the bitrate changes the negotiation; the
   returned MIME type matches the stream; unsupported media raises an error that
   names the item.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_source import MediaSourceItem, Unresolvable

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError
from custom_components.embymedia.media_source import EmbyMediaSource

SERVER_ID = "server-345"
ITEM_ID = "movie-345"
USER_A = "user-a"
USER_B = "user-b"
PLAY_SESSION = "play-session-345"

# Direct-play capable: an MP4 the client can play as-is (8 Mbps total).
DIRECT_SOURCE: dict[str, Any] = {
    "Id": "src-direct",
    "Container": "mp4",
    "Bitrate": 8_000_000,
    "SupportsDirectPlay": True,
    "SupportsDirectStream": True,
    "SupportsTranscoding": True,
}

# Transcode-only: an MKV that the client cannot direct play.
TRANSCODE_SOURCE: dict[str, Any] = {
    "Id": "src-transcode",
    "Container": "mkv",
    "Bitrate": 20_000_000,
    "SupportsDirectPlay": False,
    "SupportsDirectStream": False,
    "SupportsTranscoding": True,
}

# Cannot be played in any way the settings allow.
UNPLAYABLE_SOURCE: dict[str, Any] = {
    "Id": "src-dead",
    "Container": "mkv",
    "Bitrate": 20_000_000,
    "SupportsDirectPlay": False,
    "SupportsDirectStream": False,
    "SupportsTranscoding": False,
}


def _playback_info(*sources: dict[str, Any]) -> dict[str, Any]:
    """Return a PlaybackInfo response carrying the given media sources."""
    return {"MediaSources": list(sources), "PlaySessionId": PLAY_SESSION}


def _coordinator(
    options: dict[str, Any],
    playback_info: dict[str, Any] | Exception,
    *,
    data: dict[str, Any] | None = None,
) -> MagicMock:
    """Build a coordinator stub whose client answers PlaybackInfo as given."""
    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.config_entry.options = options
    coordinator.config_entry.data = data or {}
    coordinator.config_entry.entry_id = "entry-345"
    coordinator.client.async_get_users = AsyncMock(
        return_value=[{"Id": USER_A, "Name": "A"}, {"Id": USER_B, "Name": "B"}]
    )
    if isinstance(playback_info, Exception):
        coordinator.client.async_get_playback_info = AsyncMock(side_effect=playback_info)
    else:
        coordinator.client.async_get_playback_info = AsyncMock(return_value=playback_info)
    coordinator.get_stream_url = MagicMock(
        side_effect=lambda kind, item_id, params: (
            f"/api/embymedia/stream/{SERVER_ID}/{kind}/{item_id}?authSig=signed"
        )
    )
    return coordinator


def _resolver(coordinator: MagicMock) -> EmbyMediaSource:
    """Build a resolver whose server lookup returns the given coordinator."""
    media_source = EmbyMediaSource.__new__(EmbyMediaSource)
    media_source.hass = MagicMock()
    media_source.hass.data = {"core.uuid": "test-uuid"}
    media_source._active_sessions = {}
    media_source._get_coordinator = MagicMock(return_value=coordinator)
    return media_source


def _video_item() -> MediaSourceItem:
    """Return the media source item for the test movie."""
    return MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/movie/{ITEM_ID}", None)


async def _resolve_video(coordinator: MagicMock) -> Any:
    """Resolve the test movie through the public resolver and return PlayMedia."""
    return await _resolver(coordinator).async_resolve_media(_video_item())


def _stream_params(coordinator: MagicMock) -> dict[str, str]:
    """Return the query parameters handed to the signed stream helper."""
    kind, item_id, params = coordinator.get_stream_url.call_args.args
    assert kind == "video"
    assert item_id == ITEM_ID
    result: dict[str, str] = params
    return result


def _pinfo_kwargs(coordinator: MagicMock) -> dict[str, Any]:
    """Return the PlaybackInfo request as one mapping (positionals by name)."""
    call = coordinator.client.async_get_playback_info.call_args
    return {"item_id": call.args[0], "user_id": call.args[1], **call.kwargs}


class TestDirectPlayCapableFixture:
    """Acceptance 1: a direct-play-capable item resolves to a direct stream."""

    @pytest.mark.asyncio
    async def test_default_settings_direct_stream_the_mp4(self) -> None:
        """Defaults (direct play on) serve the MP4 unchanged with its MIME type."""
        coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE))

        result = await _resolve_video(coordinator)

        params = _stream_params(coordinator)
        assert params["Static"] == "true"
        assert params["Container"] == "mp4"
        assert "VideoCodec" not in params
        assert "AudioCodec" not in params
        assert "MaxStreamingBitrate" not in params
        assert result.mime_type == "video/mp4"
        assert result.url.startswith(f"/api/embymedia/stream/{SERVER_ID}/video/{ITEM_ID}")

    @pytest.mark.asyncio
    async def test_playback_info_asks_for_direct_play_and_stream(self) -> None:
        """The PlaybackInfo request allows direct play, direct stream and transcoding."""
        coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE))

        await _resolve_video(coordinator)

        kwargs = _pinfo_kwargs(coordinator)
        assert kwargs["item_id"] == ITEM_ID
        assert kwargs["enable_direct_play"] is True
        assert kwargs["enable_direct_stream"] is True
        assert kwargs["enable_transcoding"] is True
        assert kwargs["max_streaming_bitrate"] is None


class TestTranscodeOnlyFixture:
    """Acceptance 1: a transcode-only item resolves to a transcoded stream."""

    @pytest.mark.asyncio
    async def test_transcode_only_item_uses_configured_container_and_mime(self) -> None:
        """Request browser-compatible codecs for the default MP4 transcode (#679)."""
        coordinator = _coordinator({}, _playback_info(TRANSCODE_SOURCE))

        result = await _resolve_video(coordinator)

        params = _stream_params(coordinator)
        assert params["Static"] == "false"
        assert params["Container"] == "mp4"
        assert params["VideoCodec"] == "h264"
        assert params["AudioCodec"] == "aac"
        assert result.mime_type == "video/mp4"

    @pytest.mark.asyncio
    async def test_transcode_only_with_webm_container_matches_mime(self) -> None:
        """A configured WebM container is requested and returned as video/webm."""
        source = {**TRANSCODE_SOURCE, "RunTimeTicks": 80000000}
        coordinator = _coordinator({"video_container": "webm"}, _playback_info(source))

        result = await _resolve_video(coordinator)

        params = _stream_params(coordinator)
        assert params["Container"] == "webm"
        assert "VideoCodec" not in params
        assert "AudioCodec" not in params
        assert "EmbyDurationTicks" not in params
        assert result.mime_type == "video/webm"

    @pytest.mark.parametrize("runtime", [True, "80000000", 80000000.0, 0, -1, 10**15])
    async def test_transcode_omits_invalid_runtime(self, runtime: object) -> None:
        coordinator = _coordinator(
            {}, _playback_info({**TRANSCODE_SOURCE, "RunTimeTicks": runtime})
        )
        await _resolve_video(coordinator)
        assert "EmbyDurationTicks" not in _stream_params(coordinator)


class TestNegotiationChangesWithSettings:
    """Acceptance 2: disabling direct play and lowering the bitrate changes the request."""

    @pytest.mark.asyncio
    async def test_disabling_direct_play_and_lowering_bitrate_changes_request_and_mime(
        self,
    ) -> None:
        """Direct on (defaults) and direct off + 2 Mbps + webm differ in request and MIME."""
        default_coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE))
        default_result = await _resolve_video(default_coordinator)

        tuned_coordinator = _coordinator(
            {
                "direct_play": False,
                "max_video_bitrate": 2000,
                "video_container": "webm",
            },
            _playback_info(DIRECT_SOURCE),
        )
        tuned_result = await _resolve_video(tuned_coordinator)

        default_params = _stream_params(default_coordinator)
        tuned_params = _stream_params(tuned_coordinator)

        assert default_params["Static"] == "true"
        assert tuned_params["Static"] == "false"
        assert tuned_params["Container"] == "webm"
        assert tuned_params["MaxStreamingBitrate"] == "2000000"
        assert default_result.mime_type == "video/mp4"
        assert tuned_result.mime_type == "video/webm"

        tuned_kwargs = _pinfo_kwargs(tuned_coordinator)
        assert tuned_kwargs["enable_direct_play"] is False
        assert tuned_kwargs["enable_direct_stream"] is False
        assert tuned_kwargs["enable_transcoding"] is True
        assert tuned_kwargs["max_streaming_bitrate"] == 2_000_000

    @pytest.mark.asyncio
    async def test_lower_bitrate_forces_transcode_of_direct_capable_item(self) -> None:
        """Direct play is on, but the 8 Mbps source exceeds a 4 Mbps cap, so it transcodes."""
        coordinator = _coordinator({"max_video_bitrate": 4000}, _playback_info(DIRECT_SOURCE))

        result = await _resolve_video(coordinator)

        params = _stream_params(coordinator)
        assert params["Static"] == "false"
        assert params["MaxStreamingBitrate"] == "4000000"
        assert params["VideoCodec"] == "h264"
        assert params["AudioCodec"] == "aac"
        assert result.mime_type == "video/mp4"

    @pytest.mark.asyncio
    async def test_transcode_registers_play_session_for_cleanup(self) -> None:
        """A transcoded stream is tracked under its PlaySessionId for cleanup (#347)."""
        coordinator = _coordinator({"direct_play": False}, _playback_info(TRANSCODE_SOURCE))
        media_source = _resolver(coordinator)

        await media_source.async_resolve_media(_video_item())

        assert PLAY_SESSION in media_source.get_active_sessions("entry-345")


class TestUnsupportedMediaErrors:
    """Acceptance 2: an item that cannot be played with the settings errors clearly."""

    @pytest.mark.asyncio
    async def test_direct_play_off_and_no_transcode_names_the_item(self) -> None:
        """No transcodable source with direct play off raises a media-specific error."""
        coordinator = _coordinator({"direct_play": False}, _playback_info(UNPLAYABLE_SOURCE))

        with pytest.raises(Unresolvable) as excinfo:
            await _resolve_video(coordinator)

        message = str(excinfo.value)
        assert ITEM_ID in message
        assert "unsupported" in message.lower()
        assert "transcod" in message.lower()
        coordinator.get_stream_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_direct_play_on_but_source_too_large_and_no_transcode(self) -> None:
        """A too-large direct source with no transcode path names the item and bitrate."""
        coordinator = _coordinator(
            {"max_video_bitrate": 1000},
            _playback_info({**DIRECT_SOURCE, "SupportsTranscoding": False}),
        )

        with pytest.raises(Unresolvable) as excinfo:
            await _resolve_video(coordinator)

        message = str(excinfo.value)
        assert ITEM_ID in message
        assert "unsupported" in message.lower()
        assert "bitrate" in message.lower()

    @pytest.mark.asyncio
    async def test_empty_media_sources_raises_unsupported_media(self) -> None:
        """PlaybackInfo with no sources is reported as unsupported media for the item."""
        coordinator = _coordinator({}, {"MediaSources": [], "ErrorCode": "NotAllowed"})

        with pytest.raises(Unresolvable) as excinfo:
            await _resolve_video(coordinator)

        message = str(excinfo.value)
        assert ITEM_ID in message
        assert "unsupported" in message.lower()
        assert "NotAllowed" in message

    @pytest.mark.asyncio
    async def test_playback_info_connection_error_is_unresolvable_with_item(self) -> None:
        """A PlaybackInfo transport failure becomes an Unresolvable naming the item."""
        coordinator = _coordinator({}, EmbyConnectionError("boom"))

        with pytest.raises(Unresolvable) as excinfo:
            await _resolve_video(coordinator)

        assert ITEM_ID in str(excinfo.value)
        assert "boom" in str(excinfo.value)


class TestUserScopingUnchanged:
    """The #340/#401 scoping still applies to the negotiation request."""

    @pytest.mark.asyncio
    async def test_configured_user_is_sent_to_playback_info_and_stream(self) -> None:
        """Configured user A is used for PlaybackInfo and the stream, never session user B."""
        coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE), data={"user_id": USER_A})

        await _resolve_video(coordinator)

        assert _pinfo_kwargs(coordinator)["user_id"] == USER_A
        assert _stream_params(coordinator)["UserId"] == USER_A
        assert USER_B not in _stream_params(coordinator).values()

    @pytest.mark.asyncio
    async def test_unscoped_entry_sends_no_user_in_stream(self) -> None:
        """Unscoped entry: PlaybackInfo has an empty user, the stream carries no UserId."""
        coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE))

        await _resolve_video(coordinator)

        assert _pinfo_kwargs(coordinator)["user_id"] == ""
        assert "UserId" not in _stream_params(coordinator)


class TestAudioBitrateSetting:
    """The configured audio bitrate reaches the universal audio request."""

    @pytest.mark.asyncio
    async def test_max_audio_bitrate_is_sent_in_bits_per_second(self) -> None:
        """A 256 kbps setting becomes MaxAudioBitRate=256000 on the audio stream."""
        coordinator = _coordinator(
            {"max_audio_bitrate": 256}, _playback_info(), data={"user_id": USER_A}
        )
        coordinator.client.async_get_users = AsyncMock(
            return_value=[{"Id": USER_A, "Policy": {"IsDisabled": False}}]
        )
        media_source = _resolver(coordinator)
        item = MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/track/track-1", None)

        await media_source.async_resolve_media(item)

        params = coordinator.get_stream_url.call_args.args[2]
        assert params["MaxAudioBitRate"] == "256000"

    @pytest.mark.asyncio
    async def test_audio_has_no_bitrate_cap_when_unset(self) -> None:
        """Without the setting the audio request carries no MaxAudioBitRate."""
        coordinator = _coordinator({}, _playback_info(), data={"user_id": USER_A})
        coordinator.client.async_get_users = AsyncMock(
            return_value=[{"Id": USER_A, "Policy": {"IsDisabled": False}}]
        )
        media_source = _resolver(coordinator)
        item = MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/track/track-1", None)

        await media_source.async_resolve_media(item)

        params = coordinator.get_stream_url.call_args.args[2]
        assert "MaxAudioBitRate" not in params


MKV_DIRECT_SOURCE: dict[str, Any] = {
    "Id": "src-mkv-direct",
    "Container": "mkv",
    "Bitrate": 6_000_000,
    "SupportsDirectPlay": True,
    "SupportsDirectStream": True,
    "SupportsTranscoding": True,
}

WEBM_DIRECT_SOURCE: dict[str, Any] = {
    "Id": "src-webm-direct",
    "Container": "webm",
    "Bitrate": 3_000_000,
    "SupportsDirectPlay": True,
    "SupportsDirectStream": True,
    "SupportsTranscoding": True,
}


class TestMimeMatchesServedStream:
    """REQUIRED 1 (#345 review): the MIME must match the stream actually served."""

    @pytest.mark.asyncio
    async def test_direct_mkv_source_returns_matroska_mime(self) -> None:
        """Direct-played mkv source (Static=true, direct play on) is video/x-matroska."""
        coordinator = _coordinator({}, _playback_info(MKV_DIRECT_SOURCE))

        result = await _resolve_video(coordinator)

        assert _stream_params(coordinator)["Static"] == "true"
        assert result.mime_type == "video/x-matroska"

    @pytest.mark.asyncio
    async def test_direct_webm_source_returns_webm_mime(self) -> None:
        """Direct-played webm source (Static=true, direct play on) is video/webm."""
        coordinator = _coordinator({}, _playback_info(WEBM_DIRECT_SOURCE))

        result = await _resolve_video(coordinator)

        assert _stream_params(coordinator)["Static"] == "true"
        assert result.mime_type == "video/webm"

    @pytest.mark.asyncio
    async def test_transcode_to_mkv_container_returns_matroska_mime(self) -> None:
        """A configured mkv transcode of a transcode-only source is video/x-matroska."""
        coordinator = _coordinator({"video_container": "mkv"}, _playback_info(TRANSCODE_SOURCE))

        result = await _resolve_video(coordinator)

        assert _stream_params(coordinator)["Static"] == "false"
        assert _stream_params(coordinator)["Container"] == "mkv"
        assert result.mime_type == "video/x-matroska"


class TestUnscopedUserIdOmitted:
    """REQUIRED 2 (#345 review): an unscoped entry must not send an empty UserId."""

    @pytest.mark.asyncio
    async def test_unscoped_resolve_still_negotiates_via_playback_info(self) -> None:
        """Unscoped entry still calls PlaybackInfo and resolves the direct stream."""
        coordinator = _coordinator({}, _playback_info(DIRECT_SOURCE))

        result = await _resolve_video(coordinator)

        coordinator.client.async_get_playback_info.assert_awaited_once()
        assert result.mime_type == "video/mp4"
        assert "UserId" not in _stream_params(coordinator)

    @pytest.mark.asyncio
    async def test_empty_user_id_is_omitted_from_playback_info_body(self) -> None:
        """The API layer never sends an empty UserId in the PlaybackInfo body."""
        from custom_components.embymedia.api import EmbyClient

        client = EmbyClient.__new__(EmbyClient)
        posted: dict[str, Any] = {}

        async def _fake_post(endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
            posted["body"] = body
            return {"MediaSources": []}

        client._request_post_json = AsyncMock(side_effect=_fake_post)  # type: ignore[method-assign]

        await client.async_get_playback_info("movie-345", "")

        assert "UserId" not in posted["body"]

    @pytest.mark.asyncio
    async def test_configured_user_id_is_sent_in_playback_info_body(self) -> None:
        """A configured user is still sent in the PlaybackInfo body."""
        from custom_components.embymedia.api import EmbyClient

        client = EmbyClient.__new__(EmbyClient)
        posted: dict[str, Any] = {}

        async def _fake_post(endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
            posted["body"] = body
            return {"MediaSources": []}

        client._request_post_json = AsyncMock(side_effect=_fake_post)  # type: ignore[method-assign]

        await client.async_get_playback_info("movie-345", USER_A)

        assert posted["body"]["UserId"] == USER_A


AVI_DIRECT_SOURCE: dict[str, Any] = {
    "Id": "src-avi-direct",
    "Container": "avi",
    "Bitrate": 4_000_000,
    "SupportsDirectPlay": True,
    "SupportsDirectStream": True,
    "SupportsTranscoding": True,
}


@pytest.mark.parametrize("source_id", ["", 17, "../bad", "a/b", None])
async def test_unusable_source_id_is_not_forwarded(source_id: object) -> None:
    """Keep compatible fallback when PlaybackInfo has no usable identifier."""
    source = {**DIRECT_SOURCE, "Id": source_id}
    coordinator = _coordinator({}, _playback_info(source))

    await _resolve_video(coordinator)

    assert "MediaSourceId" not in _stream_params(coordinator)
    coordinator.client.async_get_playback_info.assert_awaited_once()


class TestContainerFallbackLogged:
    """Review note (#345): an unrecognised container falls back, and says so in the log."""

    @pytest.mark.asyncio
    async def test_unknown_source_container_logs_warning_and_falls_back_to_mp4(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An avi direct source returns the documented video/mp4 fallback and warns."""
        coordinator = _coordinator({}, _playback_info(AVI_DIRECT_SOURCE))

        with caplog.at_level("WARNING", logger="custom_components.embymedia.media_source"):
            result = await _resolve_video(coordinator)

        assert result.mime_type == "video/mp4"
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert ITEM_ID in message
        assert "avi" in message
        assert "video/mp4" in message
        assert "http" not in message.lower()
        assert "api_key" not in message.lower()

    @pytest.mark.asyncio
    async def test_missing_source_container_logs_warning_and_uses_configured(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A direct source with no Container falls back to the configured container and warns."""
        source = {k: v for k, v in DIRECT_SOURCE.items() if k != "Container"}
        coordinator = _coordinator({"video_container": "webm"}, _playback_info(source))

        with caplog.at_level("WARNING", logger="custom_components.embymedia.media_source"):
            result = await _resolve_video(coordinator)

        assert result.mime_type == "video/webm"
        messages = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(messages) == 1
        assert ITEM_ID in messages[0]

    @pytest.mark.asyncio
    async def test_known_container_does_not_warn(self, caplog: pytest.LogCaptureFixture) -> None:
        """A recognised direct mkv source logs no fallback warning."""
        coordinator = _coordinator({}, _playback_info(MKV_DIRECT_SOURCE))

        with caplog.at_level("WARNING", logger="custom_components.embymedia.media_source"):
            result = await _resolve_video(coordinator)

        assert result.mime_type == "video/x-matroska"
        assert [r for r in caplog.records if r.levelname == "WARNING"] == []
