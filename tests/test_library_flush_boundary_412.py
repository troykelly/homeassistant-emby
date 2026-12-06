"""Timer-boundary test for the library flush (Issue #412).

A dirty library mark must not flush before LIBRARY_FLUSH_MAX_LATENCY_SECONDS and
must flush exactly once at that boundary. This test uses HA's real loop timer
(armed by async_call_later), not a direct call to the flush callback, so it
catches a scheduling regression: an early flush or a second flush fails here.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _library_frame(index: int) -> dict[str, list[str]]:
    """Build one LibraryChanged payload with a single added item."""
    return {
        "ItemsAdded": [f"item-{index}"],
        "ItemsUpdated": [],
        "ItemsRemoved": [],
        "FoldersAddedTo": [],
        "FoldersRemovedFrom": [],
    }


async def _settle() -> None:
    """Yield to the loop so ready callbacks and tasks run."""
    import asyncio

    for _ in range(10):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_library_flush_fires_once_at_max_latency_boundary(hass: HomeAssistant) -> None:
    """A dirty mark flushes once at LIBRARY_FLUSH_MAX_LATENCY_SECONDS, not before.

    Advance 4.9 s: no clear. Advance 0.2 s more (past 5 s): exactly one clear.
    Advance further with nothing dirty: still exactly one clear.
    """
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed_exact,
    )

    from custom_components.embymedia.const import DOMAIN
    from custom_components.embymedia.coordinator import (
        LIBRARY_FLUSH_MAX_LATENCY_SECONDS,
        EmbyDataUpdateCoordinator,
    )

    assert LIBRARY_FLUSH_MAX_LATENCY_SECONDS == 5.0

    server_id = "server-412"
    library = MagicMock()
    library.async_request_refresh = AsyncMock()
    runtime = MagicMock()
    runtime.library_coordinator = library
    runtime.discovery_coordinators = {}

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Server {server_id}",
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        unique_id=server_id,
    )
    entry.add_to_hass(hass)
    entry.runtime_data = runtime

    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    client.async_get_server_info = AsyncMock(return_value={"Id": server_id})
    client.clear_browse_cache = MagicMock()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test"
    client.ssl = False

    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id=server_id,
        server_name=f"Server {server_id}",
        config_entry=entry,
    )

    # Dirty mark at t0 arms the real HA timer for t0 + 5 s. The exact helper is
    # used because async_fire_time_changed adds up to 0.5 s of jitter, which would
    # make a 4.9 s advance fire the timer early.
    t0 = dt_util.utcnow()
    coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
    await _settle()
    assert coordinator._library_flush_unsub is not None

    # Just before the boundary: no flush yet.
    async_fire_time_changed_exact(hass, t0 + timedelta(seconds=4.9))
    await _settle()
    assert client.clear_browse_cache.call_count == 0, "flush fired before 5 s"

    # Past the boundary: exactly one flush.
    async_fire_time_changed_exact(hass, t0 + timedelta(seconds=5.1))
    await _settle()
    assert client.clear_browse_cache.call_count == 1, "flush did not fire once at 5 s"

    # Nothing dirty since: no second flush.
    async_fire_time_changed_exact(hass, t0 + timedelta(seconds=30.0))
    await _settle()
    assert client.clear_browse_cache.call_count == 1, "flush fired twice"

    await hass.async_block_till_done()
