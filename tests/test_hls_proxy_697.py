"""Exercise authenticated and bounded Emby HLS VOD playback."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from homeassistant.components.http.auth import async_sign_path
from homeassistant.setup import async_setup_component

from custom_components.embymedia.hls_proxy import (
    MAX_PLAYLIST_BYTES,
    MAX_SEGMENTS,
    EmbyHlsProxyView,
    async_get_hls_url,
)
from tests.test_stream_signed import (  # noqa: F401
    _request,
    _seed_content_token,
    _session_returning,
    _upstream,
    coordinator,
    entry,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohttp import web
    from aiohttp.test_utils import TestClient
    from homeassistant.core import HomeAssistant

SESSION = "0123456789abcdef" * 2
PATH = "/api/embymedia/hls/server-123/movie"
SEGMENT = f"hls1/main/0.ts?PlaySessionId={SESSION}"
HEADER = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n"
PLAYLIST = f"{HEADER}#EXTINF:2.0000, nodesc\n{SEGMENT}\n#EXT-X-ENDLIST\n"


@pytest.fixture
async def client(
    hass: HomeAssistant,
    hass_client_no_auth: Callable[[], Awaitable[TestClient[web.Request, web.Application]]],
    entry: object,  # noqa: F811
) -> TestClient[web.Request, web.Application]:
    from custom_components.embymedia.hls_proxy import async_setup_hls_proxy

    assert await async_setup_component(hass, "http", {})
    async_setup_hls_proxy(hass)
    if "hass" in hass.http.app:
        del hass.http.app["hass"]
    return await hass_client_no_auth()


async def test_signed_vod_and_segments(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application]
) -> None:
    url = async_get_hls_url(
        hass,
        "server-123",
        "movie",
        {
            "PlaySessionId": SESSION,
            "UserId": "user",
            "DeviceId": "device",
            "MediaSourceId": "source",
            "VideoBitrate": "3000000",
            "AudioBitrate": "96000",
            "AudioStreamIndex": "2",
            "SubtitleStreamIndex": "3",
            "SubtitleMethod": "Encode",
            "RunTimeTicks": "20210000",
            "api_key": "not-for-emby",
        },
    )
    playlist = PLAYLIST.replace(
        "#EXT-X-ENDLIST",
        f"#EXTINF:2.0, title\nhls1/main/1.ts?PlaySessionId={SESSION}\n#EXT-X-ENDLIST",
    )
    upstream, calls = _session_returning(
        _upstream(chunks=[playlist[:20].encode(), playlist[20:].encode()])
    )
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url) as response:
            assert response.status == 200
            assert response.headers["Content-Type"].startswith("application/x-mpegURL")
            text = await response.text()
        async with client.get(url.replace(SESSION, "a" * 32)) as response:
            assert response.status == 401
    assert "nodesc" not in text and "emby.local" not in text and "not-for-emby" not in url
    assert "#EXTINF:0.021," in text
    segments = [line for line in text.splitlines() if not line.startswith("#")]
    assert [urlsplit(segment).path for segment in segments] == [f"{PATH}/0.ts", f"{PATH}/1.ts"]
    [(emby_url, kwargs)] = calls
    assert urlsplit(emby_url).path == "/Videos/movie/main.m3u8"
    assert parse_qs(urlsplit(emby_url).query) == {
        "PlaySessionId": [SESSION],
        "UserId": ["user"],
        "DeviceId": ["device"],
        "MediaSourceId": ["source"],
        "VideoBitrate": ["3000000"],
        "AudioBitrate": ["96000"],
        "AudioStreamIndex": ["2"],
        "SubtitleStreamIndex": ["3"],
        "SubtitleMethod": ["Encode"],
        "VideoCodec": ["h264"],
        "AudioCodec": ["aac"],
        "SegmentContainer": ["ts"],
        "SegmentLength": ["2"],
        "MinSegments": ["1"],
        "AllowVideoStreamCopy": ["false"],
        "AllowAudioStreamCopy": ["false"],
    }
    assert kwargs["headers"] == {"X-Emby-Token": "super-secret-key"}
    assert kwargs["allow_redirects"] is False

    upstream, calls = _session_returning(
        _upstream(chunks=[b"fragment"], headers={"Content-Length": "8"})
    )
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        for segment in reversed(segments):
            async with client.get(segment) as response:
                assert response.status == 200
                assert response.headers["Content-Type"] == "video/mp2t"
                assert await response.read() == b"fragment"
        for tampered in (
            segments[0].replace("0.ts", "3.ts"),
            segments[0].replace("movie", "other"),
            segments[0].replace("server-123", "other"),
            segments[0].split("?")[0],
        ):
            async with client.get(tampered) as response:
                assert response.status == 401
    assert [urlsplit(url).path for url, _ in calls] == [
        "/Videos/movie/hls1/main/1.ts",
        "/Videos/movie/hls1/main/0.ts",
    ]
    assert all(parse_qs(urlsplit(url).query) == {"PlaySessionId": [SESSION]} for url, _ in calls)


@pytest.mark.parametrize(
    "playlist",
    [
        pytest.param(PLAYLIST.replace(SEGMENT, "https://foreign.invalid/0.ts"), id="external-url"),
        pytest.param(
            PLAYLIST.replace(SEGMENT, f"hls1/main/0.ts?PlaySessionId={SESSION}&api_key=key"),
            id="unexpected-query",
        ),
        pytest.param(PLAYLIST.replace(SESSION, "f" * 32), id="session-mismatch"),
        pytest.param(PLAYLIST.replace("0.ts", "1.ts"), id="segment-index-mismatch"),
        pytest.param(PLAYLIST.replace("#EXT-X-ENDLIST", ""), id="missing-endlist"),
        pytest.param(
            PLAYLIST.replace("#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-PLAYLIST-TYPE:EVENT"),
            id="event-playlist",
        ),
        pytest.param(
            PLAYLIST.replace("#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-MEDIA-SEQUENCE:1"),
            id="nonzero-sequence",
        ),
        pytest.param(
            PLAYLIST.replace(
                "#EXTINF:2.0000, nodesc", '#EXT-X-KEY:METHOD=AES-128,URI="https://foreign.invalid"'
            ),
            id="unexpected-key-tag",
        ),
        pytest.param(PLAYLIST.replace("2.0000", "NaN"), id="nonfinite-duration"),
        pytest.param(PLAYLIST.replace("2.0000", "0"), id="zero-duration"),
        pytest.param(PLAYLIST.replace("2.0000", "2.5"), id="duration-exceeds-target"),
        pytest.param(PLAYLIST.replace("TARGETDURATION:2", "TARGETDURATION:x"), id="invalid-target"),
        pytest.param(PLAYLIST.replace("#EXT-X-ENDLIST", "extra\n#EXT-X-ENDLIST"), id="extra-line"),
        pytest.param("#EXTM3U\n", id="truncated"),
        pytest.param(PLAYLIST.replace("nodesc", "\u0100"), id="non-ascii"),
        pytest.param(
            HEADER + "x\nx\n" * (MAX_SEGMENTS + 1) + "#EXT-X-ENDLIST\n", id="too-many-segments"
        ),
        pytest.param("x" * (MAX_PLAYLIST_BYTES + 1), id="too-many-bytes"),
    ],
)
async def test_reject_unsupported_or_unsafe_playlist(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application], playlist: str
) -> None:
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    upstream, _ = _session_returning(_upstream(chunks=[playlist.encode()]))
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url) as response:
            assert response.status == 502
            assert "foreign.invalid" not in await response.text()


async def test_never_relays_upstream_redirect(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application]
) -> None:
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    upstream, _ = _session_returning(
        _upstream(status=302, headers={"Location": "https://foreign.invalid"})
    )
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url, allow_redirects=False) as response:
            assert response.status == 502
            assert "Location" not in response.headers


async def test_fractional_duration_can_round_down_to_hls_target(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application]
) -> None:
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    playlist = PLAYLIST.replace("2.0000", "2.1")
    upstream, _ = _session_returning(_upstream(chunks=[playlist.encode()]))
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url) as response:
            assert response.status == 200
            assert "#EXTINF:2.1," in await response.text()


@pytest.mark.parametrize(
    "content_type", ["text/html; charset=utf-8", "application/json", "Application/Problem+JSON"]
)
async def test_segment_rejects_nonmedia_content_type(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application], content_type: str
) -> None:
    segment = async_sign_path(
        hass, f"{PATH}/0.ts?PlaySessionId={SESSION}", timedelta(minutes=5), use_content_user=True
    )
    upstream, _ = _session_returning(_upstream(headers={"Content-Type": content_type}))
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(segment) as response:
            assert response.status == 502
            assert response.headers.get("Content-Type") != "video/mp2t"


async def test_playlist_total_deadline_includes_rewrite(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application]
) -> None:
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    upstream, _ = _session_returning(_upstream(chunks=[PLAYLIST.encode()]))

    async def stalled_rewrite(*args: object) -> str:
        await asyncio.sleep(10)
        pytest.fail("The playlist deadline must interrupt the rewrite")

    with (
        patch(
            "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
        ),
        patch("custom_components.embymedia.hls_proxy._rewrite_playlist", stalled_rewrite),
        patch("custom_components.embymedia.hls_proxy.PLAYLIST_TIMEOUT", 0.01, create=True),
    ):
        async with asyncio.timeout(2), client.get(url) as response:
            assert response.status == 504


async def test_failure_debug_diagnostic_is_sanitized(
    hass: HomeAssistant,
    client: TestClient[web.Request, web.Application],
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    upstream = MagicMock()
    upstream.get.side_effect = aiohttp.ClientError("https://private.invalid/?secret=sensitive")
    logger = "custom_components.embymedia.hls_proxy"
    with (
        caplog.at_level("DEBUG", logger=logger),
        patch(
            "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
        ),
    ):
        async with client.get(url) as response:
            assert response.status == 502
    messages = [record.getMessage() for record in caplog.records if record.name == logger]
    assert messages == ["Emby HLS playlist request failed: ClientError"]
    assert not any(record.exc_info for record in caplog.records if record.name == logger)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PlaySessionId", "xyz"),
        ("UserId", "bad/key"),
        ("VideoBitrate", "0"),
        ("AudioStreamIndex", "-1"),
        ("SubtitleStreamIndex", "-2"),
        ("SubtitleMethod", "copy"),
        ("RunTimeTicks", "0"),
    ],
)
def test_reject_invalid_signing_params(hass: HomeAssistant, key: str, value: str) -> None:
    params = {"PlaySessionId": SESSION, key: value}
    with pytest.raises(ValueError, match="Invalid HLS stream parameters"):
        async_get_hls_url(hass, "server-123", "movie", params)


@pytest.mark.parametrize(
    ("path", "query", "status"),
    [
        (f"{PATH}/movie.ts", SESSION, 400),
        (f"{PATH}/{MAX_SEGMENTS}.ts", SESSION, 400),
        ("/api/embymedia/hls/server-123/invalid.dot/main.m3u8", SESSION, 400),
        (f"{PATH}/main.m3u8", "wrong", 400),
        ("/api/embymedia/hls/wrong/movie/main.m3u8", SESSION, 404),
    ],
)
async def test_reject_invalid_signed_routes(
    hass: HomeAssistant,
    client: TestClient[web.Request, web.Application],
    path: str,
    query: str,
    status: int,
) -> None:
    signed = async_sign_path(
        hass, f"{path}?PlaySessionId={query}", timedelta(minutes=5), use_content_user=True
    )
    async with client.get(signed) as response:
        assert response.status == status


async def test_refuses_even_valid_bearer_auth(hass: HomeAssistant, entry: object) -> None:  # noqa: F811
    request = _request(hass)
    request.headers["Authorization"] = "Bearer test"
    response = await EmbyHlsProxyView().get(request, "server-123", "movie", "main.m3u8")
    assert response.status == 401


async def test_batch_signing_and_runtime_outside_last_segment(
    hass: HomeAssistant, client: TestClient[web.Request, web.Application]
) -> None:
    url = async_get_hls_url(
        hass,
        "server-123",
        "movie",
        {"PlaySessionId": SESSION, "RunTimeTicks": "4000000", "SubtitleStreamIndex": "4"},
    )
    playlist = (
        HEADER
        + "".join(
            f"#EXTINF:2.0, title\nhls1/main/{index}.ts?PlaySessionId={SESSION}\n"
            for index in range(64)
        )
        + "#EXT-X-ENDLIST\n"
    )
    upstream, calls = _session_returning(_upstream(chunks=[playlist.encode()]))
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url) as response:
            assert response.status == 200
            assert (await response.text()).count("#EXTINF:2,") == 64
    assert parse_qs(urlsplit(calls[0][0]).query)["SubtitleMethod"] == ["Encode"]


@pytest.mark.parametrize(
    ("problem", "status"), [(TimeoutError(), 504), (aiohttp.ClientError(), 502), (404, 404)]
)
async def test_upstream_failures(
    hass: HomeAssistant,
    client: TestClient[web.Request, web.Application],
    problem: Exception | int,
    status: int,
) -> None:
    upstream = MagicMock()
    if isinstance(problem, int):
        upstream, _ = _session_returning(_upstream(status=problem))
    else:
        upstream.get.side_effect = problem
    url = async_get_hls_url(hass, "server-123", "movie", {"PlaySessionId": SESSION})
    with patch(
        "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
    ):
        async with client.get(url) as response:
            assert response.status == status


@pytest.mark.parametrize("error", [asyncio.CancelledError(), aiohttp.ClientPayloadError()])
async def test_interrupted_segments_abort_committed_response(
    hass: HomeAssistant,
    entry: object,  # noqa: F811
    error: BaseException,
) -> None:
    upstream, _ = _session_returning(_upstream())
    request = _request(hass, {"PlaySessionId": SESSION})
    with (
        patch(
            "custom_components.embymedia.hls_proxy.async_get_clientsession", return_value=upstream
        ),
        patch("custom_components.embymedia.hls_proxy.web.StreamResponse") as response,
        patch(
            "custom_components.embymedia.hls_proxy.abort_committed_response", return_value=True
        ) as abort,
    ):
        from unittest.mock import AsyncMock

        stream = response.return_value
        stream.prepare = AsyncMock()
        stream.write = AsyncMock(side_effect=error)
        request_task = EmbyHlsProxyView().get(request, "server-123", "movie", "0.ts")
        if isinstance(error, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await request_task
        else:
            assert await request_task is stream
        abort.assert_called_once_with(request, stream)
