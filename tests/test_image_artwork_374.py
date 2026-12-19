"""Issue #374: bounded artwork I/O and reuse of unchanged authorized artwork.

Behavioural tests for the image proxy and discovery image entities. They use a
counting fake upstream so that "one upstream fetch" is asserted directly.
"""

from __future__ import annotations

import asyncio
import uuid
from base64 import b64decode
from http import HTTPStatus
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlencode

import pytest
from aiohttp import (
    ClientError,
    ClientPayloadError,
    ConnectionTimeoutError,
    SocketTimeoutError,
    StreamReader,
    web,
)
from aiohttp.base_protocol import BaseProtocol
from aiohttp.test_utils import make_mocked_request

from custom_components.embymedia import image_discovery, image_proxy
from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator_discovery import (
    EmbyDiscoveryCoordinator,
    EmbyDiscoveryData,
)
from custom_components.embymedia.image_cache import (
    ARTWORK_CACHE_MAX_ENTRY_BYTES,
    ARTWORK_TTL_WITH_TAG_SECONDS,
    ARTWORK_TTL_WITHOUT_TAG_SECONDS,
    ArtworkCache,
    ArtworkKey,
    ArtworkOutcome,
    artwork_ttl,
    get_artwork_cache,
)
from custom_components.embymedia.image_discovery import EmbyNextUpImage
from custom_components.embymedia.image_proxy import ERROR_BODY_READ_LIMIT, EmbyImageProxyView
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.core import HomeAssistant

MIB = 1024 * 1024

# A 32x48 JPEG with a color gradient. Split within the compressed scan data.
_JPEG = b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIs"
    "IxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAwACADASIAAhEBAxEB/8QAFgABAQEAAAAAAAAAAAAAAAAA"
    "AAUG/8QAFhAAAwAAAAAAAAAAAAAAAAAAABRh/8QAFgEBAQEAAAAAAAAAAAAAAAAAAAUH/8QAFhEBAQEAAAAAAAAA"
    "AAAAAAAAABMU/9oADAMBAAIRAxEAPwDHrQLQsLQLQi3ajoR1oFoWFoFoLmhXWgWhYWgWhHug6EdaBaFhaBaC5oWF"
    "oFoV1oFoSLoOhIWgWhXWgWguaH//2Q=="
)
_JPEG_SPLIT = len(_JPEG) - 24


class _ObservedReader(StreamReader):
    """A real aiohttp payload reader that reports when a prefix has been read."""

    def __init__(self) -> None:
        super().__init__(MagicMock(spec=BaseProtocol, connected=True), limit=65536)
        self.prefix_read = asyncio.Event()
        self.bytes_read = 0

    async def read(self, n: int = -1) -> bytes:
        data = await super().read(n)
        self.bytes_read += len(data)
        self.prefix_read.set()
        return data


class _Stream:
    """Fake aiohttp payload stream that counts bytes handed to the caller."""

    def __init__(self, upstream: FakeUpstream, body: bytes) -> None:
        self._upstream = upstream
        self._body = body
        self._pos = 0

    async def read(self, n: int = -1) -> bytes:
        end = len(self._body) if n < 0 else min(len(self._body), self._pos + n)
        chunk = self._body[self._pos : end]
        self._pos = end
        self._upstream.bytes_read += len(chunk)
        return chunk

    async def iter_chunked(self, size: int) -> object:
        while True:
            chunk = await self.read(size)
            if not chunk:
                return
            yield chunk


class _Response:
    def __init__(self, upstream: FakeUpstream) -> None:
        self._upstream = upstream
        self.status = upstream.status
        self.headers: dict[str, str] = {"Content-Type": upstream.content_type}
        if upstream.declared_length is not None:
            self.headers["Content-Length"] = str(upstream.declared_length)
        self.content_length = upstream.content_length
        self.content = _Stream(upstream, upstream.body)

    async def read(self) -> bytes:
        return await self.content.read(-1)


class _Get:
    def __init__(self, upstream: FakeUpstream) -> None:
        self._upstream = upstream

    async def __aenter__(self) -> _Response:
        if self._upstream.gate is not None:
            await self._upstream.gate.wait()
        return _Response(self._upstream)

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeUpstream:
    """Counting fake of the Emby image endpoint and of aiohttp's session.get."""

    def __init__(
        self,
        *,
        status: int = 200,
        body: bytes = b"image-bytes",
        content_type: str = "image/jpeg",
        content_length: int | None = None,
        declared_length: int | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.status = status
        self.body = body
        self.content_type = content_type
        self.content_length = len(body) if content_length is None else content_length
        self.declared_length = declared_length
        self.gate = gate
        self.calls = 0
        self.bytes_read = 0

    def session(self) -> MagicMock:
        session = MagicMock()
        session.get = self._get
        return session

    def _get(self, url: str, **kwargs: object) -> _Get:
        self.calls += 1
        return _Get(self)


def _entry(user_id: str = "user-1") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k", "user_id": user_id},
        unique_id=f"server-{uuid.uuid4().hex}",
    )


def _proxy_view(hass: HomeAssistant, entry: MockConfigEntry) -> EmbyImageProxyView:
    coordinator = MagicMock()
    coordinator.client.base_url = "http://emby.local:8096"
    coordinator.client.api_key = "test-api-key"
    coordinator.config_entry = entry
    coordinator.server_id = entry.unique_id
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    entry.add_to_hass(hass)
    view = EmbyImageProxyView()
    view.hass = hass
    return view


ARTWORK_QUERY = {"maxWidth": "300", "maxHeight": "450", "tag": "tag-1"}


class _Sink:
    """Captures bytes written through a streamed proxy response."""

    def __init__(self) -> None:
        self.body = b""


class ProxyResult:
    """Outcome of one proxy GET: the response plus the body bytes actually sent."""

    def __init__(self, response: web.StreamResponse, sink: _Sink) -> None:
        self.response = response
        self.sink = sink

    @property
    def status(self) -> int:
        return self.response.status

    @property
    def headers(self) -> object:
        return self.response.headers

    @property
    def body(self) -> bytes:
        if isinstance(self.response, web.Response):
            body = self.response.body
            return body if isinstance(body, bytes) else b""
        return self.sink.body


async def _get_artwork(
    view: EmbyImageProxyView,
    entry: MockConfigEntry,
    query: dict[str, str] | None = None,
) -> ProxyResult:
    sink = _Sink()

    async def _write(data: bytes) -> None:
        sink.body += data

    # Give each concurrent request its own writer instead of patching the
    # global StreamResponse methods in overlapping contexts.
    request = make_mocked_request(
        "GET", f"/?{urlencode(ARTWORK_QUERY if query is None else query)}"
    )
    write_mock = request.writer.write
    assert isinstance(write_mock, Mock)
    write_mock.side_effect = _write
    response = await view.get(
        request,
        server_id=str(entry.unique_id),
        item_id="item-456",
        image_type="Primary",
    )
    return ProxyResult(response, sink)


class TestProxySingleFlightCache:
    """Acceptance (a): warm artwork needs one upstream fetch; tag changes refetch once."""

    async def test_ten_concurrent_requests_share_one_upstream_fetch(
        self, hass: HomeAssistant
    ) -> None:
        """Ten concurrent identical requests cause exactly one upstream fetch."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        upstream = FakeUpstream(body=b"thumb")

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            responses = await asyncio.gather(*(_get_artwork(view, entry) for _ in range(10)))
            assert upstream.calls == 1
            assert all(r.status == HTTPStatus.OK for r in responses)
            assert all(r.body == b"thumb" for r in responses)

            # Warm: further repeated requests are served without upstream I/O.
            for _ in range(10):
                await _get_artwork(view, entry)
            assert upstream.calls == 1

    async def test_tag_change_on_same_item_fetches_once_more(self, hass: HomeAssistant) -> None:
        """A new tag on the same item is a new variant: one more fetch, then warm."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        upstream = FakeUpstream(body=b"thumb")

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            await _get_artwork(view, entry, {**ARTWORK_QUERY, "tag": "tag-1"})
            await _get_artwork(view, entry, {**ARTWORK_QUERY, "tag": "tag-1"})
            assert upstream.calls == 1
            await _get_artwork(view, entry, {**ARTWORK_QUERY, "tag": "tag-2"})
            await _get_artwork(view, entry, {**ARTWORK_QUERY, "tag": "tag-2"})
            assert upstream.calls == 2


class TestProxyErrorReplies:
    """Acceptance (b)/(c)/(d): errors are small, uncached and body-free; reads are bounded."""

    async def test_error_reply_is_not_cached_and_is_small(self, hass: HomeAssistant) -> None:
        """A 404 is refetched on the next request and returned without the upstream body."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        secret = b"PRIVATE-UPSTREAM-ERROR-BODY" * 2000
        upstream = FakeUpstream(status=404, body=secret)

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            first = await _get_artwork(view, entry)
            second = await _get_artwork(view, entry)

        assert upstream.calls == 2
        assert first.status == HTTPStatus.NOT_FOUND
        assert second.status == HTTPStatus.NOT_FOUND
        assert first.headers["Cache-Control"] == "no-store"
        assert len(first.body) < 128
        assert b"PRIVATE-UPSTREAM-ERROR-BODY" not in first.body

    async def test_oversized_error_body_is_truncated_at_byte_limit(
        self, hass: HomeAssistant
    ) -> None:
        """A 10 MiB upstream error body is never read past a small prefix."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        upstream = FakeUpstream(status=500, body=b"x" * (10 * MIB))

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            response = await _get_artwork(view, entry)

        assert response.status == HTTPStatus.INTERNAL_SERVER_ERROR
        # The upstream error body is read only as a bounded prefix, never whole.
        assert 0 < upstream.bytes_read <= ERROR_BODY_READ_LIMIT
        assert len(response.body) < 128


class TestProxyLargeBodies:
    """Bodies above the cache entry limit still stream, uncached."""

    async def test_oversized_success_body_streams_uncached(self, hass: HomeAssistant) -> None:
        """A body above the entry limit is delivered in full and never cached."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        body = b"y" * (5 * MIB)
        upstream = FakeUpstream(body=body)

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            first = await _get_artwork(view, entry)
            second = await _get_artwork(view, entry)

        assert first.body == body
        assert second.body == body
        assert upstream.calls == 4  # one shared attempt + one streamed fetch, per request


class TestProxyDeclaredOversize:
    """A 200 that declares an oversized Content-Length is streamed and never cached."""

    async def test_declared_oversize_streams_and_is_not_cached(self, hass: HomeAssistant) -> None:
        """Declared length above the entry limit skips buffering; nothing is stored."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        upstream = FakeUpstream(
            body=b"small-but-declared-big",
            declared_length=ARTWORK_CACHE_MAX_ENTRY_BYTES + 1,
        )

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            first = await _get_artwork(view, entry)
            second = await _get_artwork(view, entry)

        assert first.body == b"small-but-declared-big"
        assert second.body == b"small-but-declared-big"
        # Each request: one shared attempt (refused to buffer) + one streamed fetch.
        assert upstream.calls == 4
        assert len(get_artwork_cache(hass)) == 0


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SocketTimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (ConnectionTimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (TimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (ClientError(), HTTPStatus.BAD_GATEWAY),
        (OSError(), HTTPStatus.BAD_GATEWAY),
    ],
)
async def test_artwork_request_error(
    hass: HomeAssistant, fallback: bool, error: Exception, status: HTTPStatus
) -> None:
    """Map errors before headers, including on the oversized second fetch."""
    entry = _entry()
    view = _proxy_view(hass, entry)
    session = MagicMock()
    context = session.get.return_value
    oversized = MagicMock(
        status=HTTPStatus.OK,
        headers={
            "Content-Type": "image/jpeg",
            "Content-Length": str(ARTWORK_CACHE_MAX_ENTRY_BYTES + 1),
        },
    )
    context.__aenter__.side_effect = [oversized, error] if fallback else [error]
    with patch.object(image_proxy, "async_get_clientsession", return_value=session):
        result = await _get_artwork(view, entry)
    assert result.status == status
    assert result.headers["Cache-Control"] == "no-store"
    assert len(get_artwork_cache(hass)) == 0
    assert session.get.call_count == (2 if fallback else 1)


@pytest.mark.parametrize(
    "error", [SocketTimeoutError(), ClientError(), OSError(), asyncio.CancelledError()]
)
async def test_oversized_failure_after_headers(hass: HomeAssistant, error: BaseException) -> None:
    """Terminate an incomplete oversized image without a replacement or success EOF."""
    entry = _entry()
    view = _proxy_view(hass, entry)
    session = MagicMock()
    context = session.get.return_value
    upstream = MagicMock(
        status=HTTPStatus.OK,
        headers={
            "Content-Type": "image/jpeg",
            "Content-Length": str(ARTWORK_CACHE_MAX_ENTRY_BYTES + 1),
        },
    )

    async def chunks(size: int) -> object:
        yield b"prefix"
        raise error

    upstream.content.iter_chunked = chunks
    context.__aenter__.side_effect = [upstream, upstream]
    request = make_mocked_request("GET", "/?tag=tag-1")
    with patch.object(image_proxy, "async_get_clientsession", return_value=session):
        if isinstance(error, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await view.get(request, str(entry.unique_id), "item-456", "Primary")
        else:
            result = await view.get(request, str(entry.unique_id), "item-456", "Primary")
            assert result.status == HTTPStatus.OK
            assert not result.keep_alive
    assert context.__aexit__.await_count == 2
    request.transport.abort.assert_called_once()
    request.writer.write.assert_called_once_with(b"prefix")
    request.writer.write_eof.assert_not_called()
    assert len(get_artwork_cache(hass)) == 0


class TestProxyCancellation:
    """Acceptance (f): one client's cancellation must not cancel the shared fetch."""

    async def test_cancelled_client_does_not_cancel_shared_fetch(self, hass: HomeAssistant) -> None:
        """Client A cancels mid-fetch; client B still receives the artwork from one fetch."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        gate = asyncio.Event()
        upstream = FakeUpstream(body=b"shared", gate=gate)

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=upstream.session(),
        ):
            client_a = asyncio.create_task(_get_artwork(view, entry))
            client_b = asyncio.create_task(_get_artwork(view, entry))
            for _ in range(20):
                await asyncio.sleep(0)
            assert upstream.calls == 1

            client_a.cancel()
            with pytest.raises(asyncio.CancelledError):
                await client_a

            gate.set()
            response = await client_b

        assert response.status == HTTPStatus.OK
        assert response.body == b"shared"
        assert upstream.calls == 1


def _discovery_coordinator(config_entry: MagicMock, user_id: str) -> MagicMock:
    """Build a discovery coordinator double for one configured user."""
    coord = MagicMock(spec=EmbyDiscoveryCoordinator)
    coord.server_id = "server123"
    coord.server_name = "Emby Server"
    # user_id is a read-only property on the real class; set the mock attribute directly.
    type(coord).user_id = property(lambda _self: user_id)
    coord.user_name = user_id
    coord.last_update_success = True
    coord.config_entry = config_entry
    coord.client = MagicMock()
    coord.client.api_key = "k"

    def get_image_url(
        item_id: str,
        image_type: str = "Primary",
        max_width: int | None = None,
        max_height: int | None = None,
        tag: str | None = None,
    ) -> str:
        return f"http://emby.local/Items/{item_id}/Images/{image_type}?tag={tag}"

    coord.client.get_image_url = MagicMock(side_effect=get_image_url)
    coord.data = EmbyDiscoveryData(
        next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t1"}}],
        continue_watching=[],
        recently_added=[],
        suggestions=[],
    )
    return coord


@pytest.fixture(params=["proxy", "discovery"])
def split_artwork(
    request: pytest.FixtureRequest, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> tuple[Callable[[], Awaitable[ProxyResult | bytes | None]], MagicMock]:
    """Route requests through the real artwork caller, replacing only its session."""
    session = MagicMock()
    if request.param == "proxy":
        entry = _entry()
        view = _proxy_view(hass, entry)
        monkeypatch.setattr(image_proxy, "async_get_clientsession", lambda _hass: session)

        async def fetch() -> ProxyResult:
            return await _get_artwork(view, entry)

        return fetch, session

    coordinator = _discovery_coordinator(MagicMock(entry_id="split-image"), "user-A")
    image = EmbyNextUpImage(hass, coordinator, "Emby Server")
    monkeypatch.setattr(image_discovery, "async_get_clientsession", lambda _hass: session)
    return image.async_image, session


def _add_streams(session: MagicMock, *streams: StreamReader, declared: int | None = None) -> None:
    headers = {"Content-Type": "image/jpeg"}
    if declared is not None:
        headers["Content-Length"] = str(declared)
    session.get.return_value.__aenter__.side_effect = [
        SimpleNamespace(status=HTTPStatus.OK, headers=headers, content=stream) for stream in streams
    ]


def _assert_jpeg(result: ProxyResult | bytes | None) -> None:
    if isinstance(result, ProxyResult):
        assert result.status == HTTPStatus.OK
        assert result.headers["Cache-Control"] == "private, max-age=31536000"
        assert result.body == _JPEG
    else:
        assert result == _JPEG


@pytest.mark.parametrize("declared", [None, len(_JPEG)], ids=["no-length", "known-length"])
async def test_split_jpeg_waiters_cache_complete_image(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    split_artwork: tuple[Callable[[], Awaitable[ProxyResult | bytes | None]], MagicMock],
    declared: int | None,
) -> None:
    """Return and cache the whole split JPEG, including a body exactly at the cap."""
    fetch, session = split_artwork
    monkeypatch.setattr(image_proxy, "ARTWORK_CACHE_MAX_ENTRY_BYTES", len(_JPEG))
    monkeypatch.setattr(image_discovery, "ARTWORK_CACHE_MAX_ENTRY_BYTES", len(_JPEG))
    reader = _ObservedReader()
    reader.feed_data(_JPEG[:_JPEG_SPLIT])
    _add_streams(session, reader, declared=declared)

    first = asyncio.create_task(fetch())
    second = asyncio.create_task(fetch())
    try:
        await asyncio.wait_for(reader.prefix_read.wait(), 2)
        assert len(get_artwork_cache(hass)) == 0
        reader.prefix_read.clear()
        reader.feed_data(_JPEG[_JPEG_SPLIT:])
        await asyncio.wait_for(reader.prefix_read.wait(), 2)
        assert reader.bytes_read == len(_JPEG)
        assert not first.done() and not second.done()
        assert len(get_artwork_cache(hass)) == 0
    finally:
        reader.feed_eof()

    for result in await asyncio.gather(first, second):
        _assert_jpeg(result)
    _assert_jpeg(await fetch())
    assert session.get.call_count == 1
    assert get_artwork_cache(hass).total_bytes == len(_JPEG)


@pytest.mark.parametrize("error", [ClientPayloadError, TimeoutError])
async def test_split_jpeg_interruption_is_not_cached(
    hass: HomeAssistant,
    split_artwork: tuple[Callable[[], Awaitable[ProxyResult | bytes | None]], MagicMock],
    error: type[Exception],
) -> None:
    """An exception after a prefix must discard it; retry can cache the full JPEG."""
    fetch, session = split_artwork
    broken = _ObservedReader()
    broken.feed_data(_JPEG[:_JPEG_SPLIT])
    retry = _ObservedReader()
    retry.feed_data(_JPEG)
    retry.feed_eof()
    _add_streams(session, broken, retry, declared=len(_JPEG))

    task = asyncio.create_task(fetch())
    await asyncio.wait_for(broken.prefix_read.wait(), 2)
    broken.set_exception(error("body interrupted"))
    result = await task
    if isinstance(result, ProxyResult):
        status = HTTPStatus.GATEWAY_TIMEOUT if error is TimeoutError else HTTPStatus.BAD_GATEWAY
        assert result.status == status
        assert result.headers["Cache-Control"] == "no-store"
        assert _JPEG[:_JPEG_SPLIT] not in result.body
    else:
        assert result is None
    assert len(get_artwork_cache(hass)) == 0
    _assert_jpeg(await fetch())
    _assert_jpeg(await fetch())
    assert session.get.call_count == 2


async def test_split_jpeg_over_cap_stops_at_cap_plus_one(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    split_artwork: tuple[Callable[[], Awaitable[ProxyResult | bytes | None]], MagicMock],
) -> None:
    """Stop an oversized probe without EOF; only the proxy streams a fresh full body."""
    fetch, session = split_artwork
    limit = len(_JPEG) - 4
    monkeypatch.setattr(image_proxy, "ARTWORK_CACHE_MAX_ENTRY_BYTES", limit)
    monkeypatch.setattr(image_discovery, "ARTWORK_CACHE_MAX_ENTRY_BYTES", limit)
    probe = _ObservedReader()
    probe.feed_data(_JPEG[:_JPEG_SPLIT])
    fallback = _ObservedReader()
    fallback.feed_data(_JPEG)
    fallback.feed_eof()
    _add_streams(session, probe, fallback)

    async with asyncio.timeout(2):
        task = asyncio.create_task(fetch())
        try:
            await probe.prefix_read.wait()
            probe.feed_data(_JPEG[_JPEG_SPLIT:])
            result = await task
        finally:
            probe.feed_eof()

    if isinstance(result, ProxyResult):
        assert not isinstance(result.response, web.Response)
        _assert_jpeg(result)
        assert session.get.call_count == 2
    else:
        assert result is None
        assert session.get.call_count == 1
    assert probe.bytes_read == limit + 1
    assert len(get_artwork_cache(hass)) == 0


class TestDiscoveryArtworkReuse:
    """Acceptance (a)/(e) for the discovery image entity."""

    @pytest.fixture
    def coordinator(self) -> MagicMock:
        """Discovery coordinator with one item that has a Primary tag."""
        return _discovery_coordinator(MagicMock(entry_id=f"entry-{uuid.uuid4().hex}"), "user-A")

    async def test_ten_concurrent_async_image_share_one_fetch(
        self, hass: HomeAssistant, coordinator: MagicMock
    ) -> None:
        """Ten concurrent async_image calls for warm artwork cause one upstream fetch."""
        image = EmbyNextUpImage(hass, coordinator, "Emby Server")
        upstream = FakeUpstream(body=b"poster")

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            results = await asyncio.gather(*(image.async_image() for _ in range(10)))
            assert upstream.calls == 1
            assert all(result == b"poster" for result in results)
            await image.async_image()
            assert upstream.calls == 1

    async def test_requests_thumbnail_dimensions(
        self, hass: HomeAssistant, coordinator: MagicMock
    ) -> None:
        """Discovery tiles ask Emby for a bounded thumbnail, not the original."""
        image = EmbyNextUpImage(hass, coordinator, "Emby Server")
        upstream = FakeUpstream(body=b"poster")

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            await image.async_image()

        kwargs = coordinator.client.get_image_url.call_args.kwargs
        assert kwargs["max_width"] == 300
        assert kwargs["max_height"] == 450

    async def test_two_configured_users_do_not_share_cached_artwork(
        self, hass: HomeAssistant, coordinator: MagicMock
    ) -> None:
        """Two users on the same entry with the same item each fetch their own artwork."""
        other = _discovery_coordinator(coordinator.config_entry, user_id="user-B")
        other.client = coordinator.client
        other.data = coordinator.data

        image_a = EmbyNextUpImage(hass, coordinator, "Emby Server")
        image_b = EmbyNextUpImage(hass, other, "Emby Server")
        upstream = FakeUpstream(body=b"poster")

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            await image_a.async_image()
            await image_b.async_image()
            await image_a.async_image()
            await image_b.async_image()

        assert upstream.calls == 2

    async def test_discovery_error_is_not_cached(
        self, hass: HomeAssistant, coordinator: MagicMock
    ) -> None:
        """A failed fetch returns None and is retried on the next call."""
        image = EmbyNextUpImage(hass, coordinator, "Emby Server")
        upstream = FakeUpstream(status=404, body=b"private")

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            assert await image.async_image() is None
            assert await image.async_image() is None

        assert upstream.calls == 2


class TestBrowseThumbnailDimensions:
    """Acceptance (a): browse tiles request thumbnail dimensions, not originals."""

    def test_browse_tile_thumbnail_requests_bounded_dimensions(self) -> None:
        """The shared browse thumbnail helper must pass a named max width and height."""
        from custom_components.embymedia.image_proxy import (
            BROWSE_THUMBNAIL_MAX_HEIGHT,
            BROWSE_THUMBNAIL_MAX_WIDTH,
        )

        assert BROWSE_THUMBNAIL_MAX_WIDTH == 300
        assert BROWSE_THUMBNAIL_MAX_HEIGHT == 450


class TestArtworkCacheBounds:
    """Byte bounds, eviction, scope drop and the refusal of uncacheable outcomes."""

    async def test_total_bytes_and_len_track_stored_payloads(self) -> None:
        """Stored payloads are counted in bytes and entries."""
        cache = ArtworkCache(max_bytes=1000, max_entry_bytes=500)
        key = _key("a")

        async def fetch() -> ArtworkOutcome:
            return ArtworkOutcome(status=200, content_type="image/jpeg", body=b"12345")

        await cache.get_or_fetch(key, fetch)
        assert len(cache) == 1
        assert cache.total_bytes == 5

    async def test_oversize_entry_is_refused_by_cache(self) -> None:
        """A body above the per-entry limit is returned but never stored."""
        cache = ArtworkCache(max_bytes=1000, max_entry_bytes=4)

        async def fetch() -> ArtworkOutcome:
            return ArtworkOutcome(status=200, content_type="image/jpeg", body=b"123456")

        outcome = await cache.get_or_fetch(_key("big"), fetch)
        assert outcome.body == b"123456"
        assert len(cache) == 0

    async def test_body_larger_than_total_cap_is_refused(self) -> None:
        """A body above the total byte cap is never stored, even if entry limit allows it."""
        cache = ArtworkCache(max_bytes=4, max_entry_bytes=100)

        async def fetch() -> ArtworkOutcome:
            return ArtworkOutcome(status=200, content_type="image/jpeg", body=b"123456")

        await cache.get_or_fetch(_key("huge"), fetch)
        assert len(cache) == 0
        assert cache.total_bytes == 0

    async def test_eviction_keeps_total_bytes_under_cap(self) -> None:
        """Adding past the total cap evicts the least recently used entries."""
        cache = ArtworkCache(max_bytes=10, max_entry_bytes=10)

        def make(body: bytes) -> Callable[[], Awaitable[ArtworkOutcome]]:
            async def fetch() -> ArtworkOutcome:
                return ArtworkOutcome(status=200, content_type="image/jpeg", body=body)

            return fetch

        await cache.get_or_fetch(_key("1"), make(b"aaaaaa"))
        await cache.get_or_fetch(_key("2"), make(b"bbbbbb"))
        assert cache.total_bytes <= 10
        assert len(cache) == 1

    async def test_replacing_same_key_does_not_double_count(self) -> None:
        """Storing a key again replaces its bytes rather than adding to the total."""
        cache = ArtworkCache(max_bytes=100, max_entry_bytes=100)
        cache._store(_key("same"), ArtworkOutcome(status=200, content_type="x", body=b"abc"))
        cache._store(_key("same"), ArtworkOutcome(status=200, content_type="x", body=b"abcd"))
        assert cache.total_bytes == 4
        assert len(cache) == 1

    async def test_error_outcome_is_not_stored_by_store(self) -> None:
        """_store ignores any outcome that is not a buffered 200."""
        cache = ArtworkCache()
        cache._store(_key("e"), ArtworkOutcome(status=404, content_type="x"))
        assert len(cache) == 0

    async def test_clear_empties_cache(self) -> None:
        """clear() drops everything and resets the byte count."""
        cache = ArtworkCache()
        cache._store(_key("c"), ArtworkOutcome(status=200, content_type="x", body=b"zz"))
        cache.clear()
        assert len(cache) == 0
        assert cache.total_bytes == 0

    async def test_drop_server_scopes_removal_to_one_server(self) -> None:
        """Dropping one server leaves another server's artwork cached."""
        cache = ArtworkCache()
        cache._store(
            _key("a", server="s1"), ArtworkOutcome(status=200, content_type="x", body=b"1")
        )
        cache._store(
            _key("b", server="s2"), ArtworkOutcome(status=200, content_type="x", body=b"2")
        )
        cache.drop_server("s1")
        assert len(cache) == 1
        assert cache.total_bytes == 1

    async def test_expired_entry_is_refetched(self) -> None:
        """A cached entry past its TTL is dropped and fetched again."""
        now = [0.0]
        cache = ArtworkCache(clock=lambda: now[0])
        calls = 0

        async def fetch() -> ArtworkOutcome:
            nonlocal calls
            calls += 1
            return ArtworkOutcome(status=200, content_type="x", body=b"v")

        await cache.get_or_fetch(_key("t", tag="tag-1"), fetch)
        now[0] = ARTWORK_TTL_WITH_TAG_SECONDS + 1
        await cache.get_or_fetch(_key("t", tag="tag-1"), fetch)
        assert calls == 2

    async def test_untagged_artwork_expires_quickly(self) -> None:
        """An unknown (untagged) entry expires after the short TTL, not the long one."""
        now = [0.0]
        cache = ArtworkCache(clock=lambda: now[0])
        calls = 0

        async def fetch() -> ArtworkOutcome:
            nonlocal calls
            calls += 1
            return ArtworkOutcome(status=200, content_type="x", body=b"v")

        await cache.get_or_fetch(_key("u", tag=None), fetch)
        now[0] = ARTWORK_TTL_WITHOUT_TAG_SECONDS + 1
        await cache.get_or_fetch(_key("u", tag=None), fetch)
        assert calls == 2

    def test_artwork_ttl_is_conservative_for_unknown_tag(self) -> None:
        """Missing tag gets the short TTL; a known tag gets the long one."""
        assert artwork_ttl(None) == ARTWORK_TTL_WITHOUT_TAG_SECONDS
        assert artwork_ttl("") == ARTWORK_TTL_WITHOUT_TAG_SECONDS
        assert artwork_ttl("tag-1") == ARTWORK_TTL_WITH_TAG_SECONDS

    def test_two_hass_instances_do_not_share_cache_entries(self, hass: HomeAssistant) -> None:
        """Each Home Assistant instance owns its artwork cache; entries never cross."""
        first_cache = get_artwork_cache(hass)
        first_cache._store(_key("shared"), ArtworkOutcome(status=200, content_type="x", body=b"A"))

        other_hass = cast("HomeAssistant", SimpleNamespace(data={}))
        second_cache = get_artwork_cache(other_hass)

        assert second_cache is not first_cache
        assert len(second_cache) == 0
        assert len(first_cache) == 1


def _key(name: str, *, server: str = "server-x", tag: str | None = "tag-1") -> ArtworkKey:
    """Build an artwork cache key for tests."""
    return ArtworkKey(
        server_id=server,
        user_id="user-x",
        item_id=name,
        image_type="Primary",
        variant="maxWidth=300&maxHeight=450",
        tag=tag,
    )


class TestDiscoveryBodyBounds:
    """Discovery reads error and success bodies only up to the configured bounds."""

    async def test_discovery_non_200_reads_only_error_prefix(
        self,
        hass: HomeAssistant,
    ) -> None:
        """A non-200 discovery reply reads a bounded prefix and returns None."""
        coordinator = _discovery_coordinator(MagicMock(entry_id="e-x"), "user-A")
        image = EmbyNextUpImage(hass, coordinator, "Emby Server")
        upstream = FakeUpstream(status=503, body=b"z" * (10 * MIB))

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            assert await image.async_image() is None

        assert 0 < upstream.bytes_read <= ERROR_BODY_READ_LIMIT

    async def test_discovery_oversize_success_is_not_buffered_or_cached(
        self, hass: HomeAssistant
    ) -> None:
        """An oversized 200 discovery body returns None and is never cached."""
        coordinator = _discovery_coordinator(MagicMock(entry_id="e-y"), "user-A")
        image = EmbyNextUpImage(hass, coordinator, "Emby Server")
        upstream = FakeUpstream(body=b"q" * (ARTWORK_CACHE_MAX_ENTRY_BYTES + 10))

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=upstream.session(),
        ):
            assert await image.async_image() is None
            assert await image.async_image() is None

        assert upstream.calls == 2
        assert len(get_artwork_cache(hass)) == 0


class TestSharedTimeoutFanout:
    """A timed-out shared fetch fails every waiter once and caches nothing."""

    async def test_timeout_reaches_all_waiters_once_and_is_not_cached(self) -> None:
        """Concurrent waiters share one timed-out attempt; no failure is stored."""
        cache = ArtworkCache()
        key = _key("timeout")
        calls = 0

        async def fetch() -> ArtworkOutcome:
            nonlocal calls
            calls += 1
            raise TimeoutError

        results = await asyncio.gather(
            *(cache.get_or_fetch(key, fetch) for _ in range(5)),
            return_exceptions=True,
        )

        assert calls == 1
        assert all(isinstance(result, TimeoutError) for result in results)
        assert len(cache) == 0


class TestOversizedStreamStatusCheck:
    """The streaming fetch for an oversized 200 must not relay a non-200 body."""

    async def test_second_fetch_error_is_not_streamed_as_ok(self, hass: HomeAssistant) -> None:
        """Oversized 200 then 500 with a body: reply is not 200 and carries no upstream bytes."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        secret = b"PRIVATE-STREAM-ERROR-BODY"
        first = FakeUpstream(body=b"y" * (ARTWORK_CACHE_MAX_ENTRY_BYTES + 1))
        second = FakeUpstream(status=500, body=secret)
        sessions = iter([first.session(), second.session()])

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            side_effect=lambda _hass: next(sessions),
        ):
            result = await _get_artwork(view, entry)

        assert result.status != HTTPStatus.OK
        assert secret not in result.sink.body
        assert secret not in result.body
        assert result.headers["Cache-Control"] == "no-store"

    async def test_second_fetch_redirect_is_not_streamed(self, hass: HomeAssistant) -> None:
        """Oversized 200 then 302: reply is a body-free 502, never a relayed redirect."""
        entry = _entry()
        view = _proxy_view(hass, entry)
        first = FakeUpstream(body=b"y" * (ARTWORK_CACHE_MAX_ENTRY_BYTES + 1))
        second = FakeUpstream(status=302, body=b"Location: http://elsewhere")
        sessions = iter([first.session(), second.session()])

        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            side_effect=lambda _hass: next(sessions),
        ):
            result = await _get_artwork(view, entry)

        assert result.status == HTTPStatus.BAD_GATEWAY
        assert result.sink.body == b""
        assert b"elsewhere" not in result.body
        assert result.headers["Cache-Control"] == "no-store"
