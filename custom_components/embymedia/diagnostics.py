"""Privacy-safe diagnostics from the integration's existing runtime snapshots."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from .artwork_policy import get_artwork_policy
from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.device_registry import DeviceEntry
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from .const import EmbyRuntimeData


def _coordinator_health[T](coordinator: DataUpdateCoordinator[T]) -> dict[str, object]:
    """Summarize health without serializing data or exception messages."""
    interval = coordinator.update_interval
    return {
        "last_update_success": coordinator.last_update_success,
        "update_interval_seconds": interval.total_seconds() if interval is not None else None,
        "has_data": coordinator.data is not None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry[EmbyRuntimeData],
) -> dict[str, object]:
    """Return server health and aggregate metrics without configuration or IDs."""
    runtime = cast("EmbyRuntimeData | None", getattr(entry, "runtime_data", None))
    if runtime is None:
        return {"status": "unavailable"}

    sessions = runtime.session_coordinator
    server = runtime.server_coordinator
    server_info = server.data or {}
    policy = get_artwork_policy(hass, sessions.server_id, entry.options)
    policy_info: dict[str, object] = {"configured": policy is not None}
    if policy is not None:
        policy_info.update(
            allow_unmapped_users=policy.allow_unmapped_users,
            allow_shared_urls=policy.allow_shared_urls,
            mapped_user_count=len(policy.profiles),
        )
    active_count: int | None = None
    playing_count: int | None = None
    if sessions.last_update_success and sessions.data is not None:
        active_count = len(sessions.data)
        playing_count = sum(session.now_playing is not None for session in sessions.data.values())

    return {
        "status": "online"
        if server.last_update_success and server.data is not None
        else "unavailable",
        "server_info": {
            key: server_info[key]
            for key in (
                "has_pending_restart",
                "has_update_available",
                "running_tasks_count",
                "library_scan_active",
            )
            if key in server_info
        },
        "connection_status": {
            "websocket_enabled": sessions.websocket_enabled,
            "websocket_connected": sessions.websocket is not None and sessions.websocket.connected,
            "sessions": _coordinator_health(sessions),
            "server": _coordinator_health(server),
            "library": _coordinator_health(runtime.library_coordinator),
        },
        "sessions": {"active_count": active_count, "playing_count": playing_count},
        "cache_stats": sessions.client.browse_cache.get_stats(),
        "coalescing_stats": sessions.client.get_coalescer_stats(),
        "efficiency_metrics": sessions.client.metrics.to_aggregate_diagnostics(),
        "artwork_policy": policy_info,
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry[EmbyRuntimeData],
    device: DeviceEntry,
) -> dict[str, object]:
    """Distinguish server health from the selected client device's availability."""
    runtime = cast("EmbyRuntimeData | None", getattr(entry, "runtime_data", None))
    if runtime is None:
        return {"status": "unavailable"}

    coordinator = runtime.session_coordinator
    if (DOMAIN, coordinator.server_id) in device.identifiers:
        return {"device_type": "server", **await async_get_config_entry_diagnostics(hass, entry)}

    device_id = next(
        (identifier[1] for identifier in device.identifiers if identifier[0] == DOMAIN), None
    )
    if device_id is None:
        return {"error": "Device not found"}
    if not coordinator.last_update_success or coordinator.data is None:
        return {"device_type": "client", "status": "unavailable"}
    session = coordinator.data.get(device_id)
    if session is None:
        return {"device_type": "client", "status": "offline"}

    return {
        "device_type": "client",
        "status": "online",
        "supports_remote_control": session.supports_remote_control,
        "is_playing": session.now_playing is not None,
        "playback_state": {
            "is_paused": session.play_state.is_paused,
            "is_muted": session.play_state.is_muted,
        }
        if session.play_state
        else None,
    }
