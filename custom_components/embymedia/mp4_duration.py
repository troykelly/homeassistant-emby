"""Fill missing track durations in a bounded fragmented MP4 initialization segment."""

from __future__ import annotations

from struct import Struct
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterable, Iterator

MP4_DURATION_PARAM: Final = "EmbyDurationTicks"
MAX_INIT_BYTES: Final = 64 * 1024
_TICKS_PER_SECOND: Final = 10_000_000
MAX_RUNTIME_TICKS: Final = 7 * 24 * 3600 * _TICKS_PER_SECOND
_BOX_HEADER = Struct(">I4s")
_U32 = Struct(">I")
_U64 = Struct(">Q")
_BEFORE_MOOV: Final = frozenset({b"free", b"skip", b"wide", b"pdin"})


def parse_runtime_ticks(value: str | None) -> int | None:
    """Read a positive, bounded integer from a signed proxy-only parameter."""
    if not value or len(value) > len(str(MAX_RUNTIME_TICKS)) or not value.isascii():
        return None
    if not value.isdecimal():
        return None
    ticks = int(value)
    return ticks if 0 < ticks <= MAX_RUNTIME_TICKS else None


class _Box(NamedTuple):
    kind: bytes
    start: int
    end: int


class _UnrecognizedInit(ValueError):
    """The init cannot be safely rewritten."""


def _boxes(data: bytearray, start: int, end: int) -> Iterator[_Box]:
    """Walk explicitly sized children inside a fully buffered parent."""
    while start < end:
        if end - start < _BOX_HEADER.size:
            raise _UnrecognizedInit
        size, kind = _BOX_HEADER.unpack_from(data, start)
        if not _BOX_HEADER.size <= size <= end - start:
            raise _UnrecognizedInit
        yield _Box(kind, start + _BOX_HEADER.size, start + size)
        start += size


def _one(data: bytearray, parent: _Box, kind: bytes) -> _Box:
    found = [box for box in _boxes(data, parent.start, parent.end) if box.kind == kind]
    if len(found) != 1:
        raise _UnrecognizedInit
    return found[0]


def _track_duration(
    data: bytearray, track: _Box, runtime_ticks: int
) -> tuple[Struct, int, int] | None:
    """Find and validate a track's exact duration field without changing the buffer."""
    header = _one(data, _one(data, track, b"mdia"), b"mdhd")
    size = header.end - header.start
    if size < 4:
        raise _UnrecognizedInit
    version_flags = _U32.unpack_from(data, header.start)[0]
    if version_flags == 0 and size == 24:
        timescale_offset, fmt = header.start + 12, _U32
    elif version_flags == 1 << 24 and size == 36:
        timescale_offset, fmt = header.start + 20, _U64
    else:
        raise _UnrecognizedInit
    timescale = _U32.unpack_from(data, timescale_offset)[0]
    if timescale == 0:
        raise _UnrecognizedInit
    offset = timescale_offset + _U32.size
    if fmt.unpack_from(data, offset)[0] != 0:
        return None
    duration = (runtime_ticks * timescale) // _TICKS_PER_SECOND
    # The all-ones value is reserved for an unknown duration.
    if not 0 < duration < (1 << (fmt.size * 8)) - 1:
        raise _UnrecognizedInit
    return fmt, offset, duration


def _patch_movie(data: bytearray, start: int, runtime_ticks: int) -> None:
    """Patch only after validating all tracks and a single movie-extends box."""
    try:
        movie = _Box(b"moov", start, len(data))
        extends = _one(data, movie, b"mvex")
        if not list(_boxes(data, extends.start, extends.end)):
            return
        patches = [
            _track_duration(data, track, runtime_ticks)
            for track in _boxes(data, movie.start, movie.end)
            if track.kind == b"trak"
        ]
    except _UnrecognizedInit:
        return
    for patch in patches:
        if patch is not None:
            fmt, offset, duration = patch
            fmt.pack_into(data, offset, duration)


async def iter_with_mp4_duration(
    chunks: AsyncIterable[bytes], runtime_ticks: int
) -> AsyncGenerator[bytes]:
    """Buffer at most the initialization boxes; pass the media body through immediately."""
    prefix = bytearray()
    box_start = 0
    box_end = 0
    kind = b""
    collecting = True
    async for chunk in chunks:
        if not collecting:
            yield chunk
            continue
        offset = 0
        while offset < len(chunk) and collecting:
            target = box_end or box_start + _BOX_HEADER.size
            amount = min(target - len(prefix), len(chunk) - offset)
            prefix.extend(memoryview(chunk)[offset : offset + amount])
            offset += amount
            if len(prefix) < target:
                break
            if box_end:
                if kind == b"moov":
                    _patch_movie(prefix, box_start + _BOX_HEADER.size, runtime_ticks)
                    collecting = False
                else:
                    box_start, box_end = box_end, 0
                continue
            size, kind = _BOX_HEADER.unpack_from(prefix, box_start)
            if (
                size < _BOX_HEADER.size
                or box_start + size > MAX_INIT_BYTES
                or (box_start == 0 and (kind != b"ftyp" or size < 16 or size % 4))
                or (box_start != 0 and kind not in _BEFORE_MOOV and kind != b"moov")
                or (kind != b"moov" and box_start + size + _BOX_HEADER.size > MAX_INIT_BYTES)
            ):
                collecting = False
            else:
                box_end = box_start + size
                # A header-only padding box is complete immediately.
                if size == _BOX_HEADER.size:
                    box_start, box_end = box_end, 0
                    if kind == b"moov":
                        collecting = False
        if not collecting:
            yield bytes(prefix)
            prefix.clear()
            if offset < len(chunk):
                yield chunk[offset:]
    if prefix:
        yield bytes(prefix)
