"""An outstanding REST request must not undo an accepted Sessions push (#601)."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_websocket_recovery_592 import _coordinator, _session

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _playing(device: str, item: str) -> dict[str, object]:
    return {
        **_session(device),
        "UserId": "user",
        "NowPlayingItem": {"Id": item, "Name": item, "Type": "Movie"},
        "PlayState": {"PositionTicks": 10000000, "IsPaused": False},
        "TranscodingInfo": {"IsVideoDirect": False, "VideoCodec": "h264"},
    }


@pytest.mark.parametrize("push_kind", ["new", "empty", "identical", "malformed", "loss"])
async def test_late_rest_preserves_atomic_push(hass: HomeAssistant, push_kind: str) -> None:
    """Guard before events, device bookkeeping and telemetry, not only HA publication."""
    coordinator = _coordinator(hass)
    coordinator._handle_websocket_connection(True)
    initial = [_playing("device", "old"), _playing("removed", "old")]
    stale = [_playing("device", "stale"), _playing("removed", "stale")]
    coordinator._handle_websocket_message("Sessions", initial)
    if push_kind == "identical":
        assert coordinator.data is not None
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, object]]:
        started.set()
        await release.wait()
        return stale

    coordinator.client.async_get_sessions = AsyncMock(side_effect=delayed_sessions)
    try:
        refresh = hass.async_create_task(coordinator.async_refresh())
        await started.wait()
        with patch.object(coordinator, "_fire_event") as fire_event:
            push = (
                initial
                if push_kind == "identical"
                else []
                if push_kind == "empty"
                else [{"DeviceId": "malformed"}]
                if push_kind == "malformed"
                else [_playing("device", "new"), _playing("added", "new")]
            )
            coordinator._handle_websocket_message("Sessions", push)
            if push_kind == "loss":
                coordinator._handle_websocket_connection(False)
            data = coordinator.data
            telemetry = coordinator.transcoding_sessions
            playback = deepcopy(coordinator.playback_sessions)
            index = deepcopy(coordinator._device_index)
            events = fire_event.call_args_list.copy()
            release.set()
            await refresh
            if push_kind == "malformed":
                assert coordinator.get_session("device").now_playing.item_id == "stale"
            else:
                assert coordinator.data is data
                assert coordinator.transcoding_sessions is telemetry
                assert coordinator.playback_sessions == playback
                assert coordinator._device_index == index
                assert fire_event.call_args_list == events
            # A subsequent REST request begun after the push is authoritative.
            coordinator._handle_websocket_connection(False)
            coordinator.client.async_get_sessions = AsyncMock(return_value=stale)
            await coordinator.async_refresh()
            assert coordinator.get_session("device").now_playing.item_id == "stale"
            assert set(coordinator.data) == {"device", "removed"}
    finally:
        release.set()
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


async def test_late_rest_after_shutdown_does_not_mutate(hass: HomeAssistant) -> None:
    """A REST response crossing unload cannot repopulate state or fire events."""
    coordinator = _coordinator(hass)
    coordinator._handle_websocket_message("Sessions", [_playing("device", "old")])
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, object]]:
        started.set()
        await release.wait()
        return [_playing("late", "late")]

    coordinator.client.async_get_sessions = AsyncMock(side_effect=delayed_sessions)
    refresh = hass.async_create_task(coordinator.async_refresh())
    await started.wait()
    await coordinator.async_shutdown_websocket()
    await coordinator.async_shutdown()
    data = coordinator.data
    telemetry = coordinator.transcoding_sessions
    with patch.object(coordinator, "_fire_event") as fire_event:
        release.set()
        await refresh
        assert coordinator.data is data
        assert coordinator.transcoding_sessions is telemetry
        assert coordinator.playback_sessions == {}
        assert coordinator._device_index == {}
        fire_event.assert_not_called()
