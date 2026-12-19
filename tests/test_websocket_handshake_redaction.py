"""A failed WebSocket handshake must not leak the API key into any log (#342 N1)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import aiohttp
import pytest
from yarl import URL

from tests.test_websocket_recovery_592 import _coordinator

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

KEY = "k&ey/+=?#x"
ENCODED = quote(KEY, safe="")


def _handshake_error() -> aiohttp.WSServerHandshakeError:
    """Build the error aiohttp raises on a non-101 handshake (e.g. bad key).

    Its __str__ includes request_info.real_url, which carries the keyed URL.
    """
    real_url = URL(f"ws://emby.local:8096/embywebsocket?api_key={ENCODED}&deviceId=dev-1")
    request_info = MagicMock()
    request_info.real_url = real_url
    request_info.url = real_url
    return aiohttp.WSServerHandshakeError(
        request_info=request_info,
        history=(),
        status=401,
        message="Unauthorized",
    )


async def test_handshake_failure_log_has_no_key(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The coordinator WARNING for a 401 handshake contains neither key form."""
    caplog.set_level(logging.DEBUG)
    session = MagicMock()
    session.ws_connect = AsyncMock(side_effect=_handshake_error())

    coord = _coordinator(hass)
    coord.client.api_key = KEY
    try:
        await coord.async_setup_websocket(session)
    finally:
        await coord.async_shutdown_websocket()
        await coord.async_shutdown()

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Failed to connect WebSocket" in logged
    assert KEY not in logged
    assert ENCODED not in logged
    assert "api_key" not in logged
