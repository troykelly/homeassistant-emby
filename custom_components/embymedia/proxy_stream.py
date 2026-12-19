"""Shared cleanup for incomplete streaming proxy responses."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aiohttp import web


def abort_committed_response(request: web.Request, response: web.StreamResponse | None) -> bool:
    """Abort an incomplete response if preparation has already started.

    A normal EOF (including aiohttp's automatic EOF on handler return) would
    mark a truncated chunked response as complete. Abort the transport first
    so no new HTTP response or terminating chunk can be sent on this connection.
    """
    if response is None or not response.prepared:
        return False
    response.force_close()
    if (transport := request.transport) is not None:
        transport.abort()
    return True
