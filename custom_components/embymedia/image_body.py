"""Bounded reads of upstream artwork bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from aiohttp import StreamReader

_READ_CHUNK_BYTES: Final = 64 * 1024


async def async_read_image_body(content: StreamReader, limit: int) -> bytes | None:
    """Return the complete body at EOF, or None after reading limit + 1 bytes.

    A short read is not EOF. Let payload errors and timeouts propagate so an
    interrupted read cannot be returned as a successful prefix.
    """
    body = bytearray()
    while len(body) <= limit:
        chunk = await content.read(min(_READ_CHUNK_BYTES, limit + 1 - len(body)))
        if not chunk:
            return bytes(body)
        body.extend(chunk)
    return None
