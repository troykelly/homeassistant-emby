"""Check byte-preserving duration repair for a bounded MP4 init segment."""

from __future__ import annotations

from struct import pack
from typing import TYPE_CHECKING

import pytest

from custom_components.embymedia.mp4_duration import (
    MAX_INIT_BYTES,
    MAX_RUNTIME_TICKS,
    iter_with_mp4_duration,
    parse_runtime_ticks,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


def _box(kind: bytes, payload: bytes) -> bytes:
    return pack(">I4s", len(payload) + 8, kind) + payload


def _mdhd(scale: int, duration: int, version: int = 0) -> bytes:
    if version == 1:
        payload = pack(">IQQIQI", 1 << 24, 0, 0, scale, duration, 0)
    else:
        payload = pack(">6I", version << 24, 0, 0, scale, duration, 0)
    return _box(b"mdhd", payload)


def _track(*headers: bytes) -> bytes:
    return _box(b"trak", _box(b"mdia", b"".join(headers)))


FTYP = _box(b"ftyp", b"isom\x00\x00\x00\x00isom")
MVEX = _box(b"mvex", _box(b"trex", bytes(24)))
FRAGMENT = _box(b"moof", b"fragment") + _box(b"mdat", b"media" * 100)


def _movie(*tracks: bytes, mvex: bytes = MVEX) -> bytes:
    return FTYP + _box(b"moov", _box(b"mvhd", bytes(100)) + b"".join(tracks) + mvex)


async def _chunks(data: bytes, size: int) -> AsyncIterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


@pytest.mark.parametrize("chunk_size", [1, 7, 16, 65536])
async def test_patch_each_track_in_its_own_timescale(chunk_size: int) -> None:
    """Patch only zero durations, supporting version zero and one."""
    padding = _box(b"free", b"padding") + _box(b"skip", b"")
    source = _movie(_track(_mdhd(90000, 0)), _track(_mdhd(48000, 0, 1)), _track(_mdhd(1000, 5)))
    expected = _movie(
        _track(_mdhd(90000, 720000)), _track(_mdhd(48000, 384000, 1)), _track(_mdhd(1000, 5))
    )
    source = FTYP + padding + source[len(FTYP) :] + FRAGMENT
    expected = FTYP + padding + expected[len(FTYP) :] + FRAGMENT
    actual = b"".join(
        [chunk async for chunk in iter_with_mp4_duration(_chunks(source, chunk_size), 80000000)]
    )
    assert actual == expected
    assert len(actual) == len(source)


async def test_emit_corrected_init_before_reading_fragment() -> None:
    source = _movie(_track(_mdhd(1000, 0)))

    async def source_chunks() -> AsyncIterator[bytes]:
        yield source
        pytest.fail("The fragment must not be read before the init is emitted")

    stream = iter_with_mp4_duration(source_chunks(), 80000000)
    assert await anext(stream) == _movie(_track(_mdhd(1000, 8000)))
    await stream.aclose()


@pytest.mark.parametrize(
    "source",
    [
        b"",
        FTYP[:7],
        FTYP[:-1],
        FRAGMENT,
        FTYP + FRAGMENT,
        FTYP + pack(">I4s", 1, b"moov") + bytes(8),
        FTYP + pack(">I4s", 7, b"moov"),
        FTYP + pack(">I4s", 0, b"moov"),
        FTYP + pack(">I4s", MAX_INIT_BYTES, b"moov"),
        FTYP + _box(b"moov", b""),
        FTYP + _box(b"free", bytes(MAX_INIT_BYTES - len(FTYP) - 8)) + FRAGMENT,
        _movie(_track(_mdhd(1000, 0)))[:-1],
        _movie(_track(_mdhd(1000, 0)), mvex=b"") + FRAGMENT,
        _movie(_track(_mdhd(1000, 0)), mvex=MVEX * 2),
        _movie(_track(_mdhd(1000, 0)), mvex=_box(b"mvex", b"")),
        _movie(_track(_mdhd(1000, 0)), mvex=_box(b"mvex", b"short")),
        _movie(_track(_mdhd(1000, 0)), mvex=_box(b"mvex", pack(">I4s", 32, b"trex"))),
        _movie(),
        _movie(_track()),
        _movie(_track(_mdhd(1000, 0), _mdhd(1000, 0))),
        _movie(_track(_mdhd(1000, 0)) + _box(b"trak", b"")),
        _movie(_track(_mdhd(1000, 0)), _track(_mdhd(0, 0))),
        _movie(_track(_mdhd(1000, 0, 2))),
        _movie(_track(_box(b"mdhd", bytes(20)))),
        _movie(_track(_box(b"mdhd", bytes(2)))),
        _movie(_track(_box(b"mdhd", pack(">6I", 1, 0, 0, 1000, 0, 0)))),
        _movie(_track(_mdhd(2**32 - 1, 0))),
        _movie(_track(_mdhd(1, 0))),
        _movie(_track(_mdhd(1000, 100))),
    ],
)
async def test_unrecognized_init_passes_through(source: bytes) -> None:
    """Never partially mutate a malformed, ambiguous or oversized init."""
    actual = b"".join(
        [
            chunk
            async for chunk in iter_with_mp4_duration(
                _chunks(source, 4096), 80000000 if source != _movie(_track(_mdhd(1, 0))) else 1
            )
        ]
    )
    assert actual == source


@pytest.mark.parametrize(
    "value", [None, "", "0", "-1", "1.0", "\uff18", "1" * 100, str(MAX_RUNTIME_TICKS + 1)]
)
def test_invalid_runtime(value: str | None) -> None:
    assert parse_runtime_ticks(value) is None


def test_valid_runtime() -> None:
    assert parse_runtime_ticks(str(MAX_RUNTIME_TICKS)) == MAX_RUNTIME_TICKS
