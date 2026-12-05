"""Optional sensor families fetched only for enabled consumers (#366)."""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class ServerFamily(StrEnum):
    """Optional server-refresh endpoint families."""

    TASKS = "tasks"
    LIVE_TV = "live_tv"
    ACTIVITY = "activity"
    DEVICES = "devices"
    PLUGINS = "plugins"


class DiscoveryFamily(StrEnum):
    """Optional per-user discovery endpoint families."""

    NEXT_UP = "next_up"
    CONTINUE_WATCHING = "continue_watching"
    RECENTLY_ADDED = "recently_added"
    SUGGESTIONS = "suggestions"
    USER_COUNTS = "user_counts"


SERVER_CONSUMER_SUFFIXES: Final[dict[str, ServerFamily]] = {
    "running_tasks": ServerFamily.TASKS,
    "library_scan_active": ServerFamily.TASKS,
    "recording_count": ServerFamily.LIVE_TV,
    "active_recordings": ServerFamily.LIVE_TV,
    "scheduled_timer_count": ServerFamily.LIVE_TV,
    "series_timer_count": ServerFamily.LIVE_TV,
    "live_tv_enabled": ServerFamily.LIVE_TV,
    "last_activity": ServerFamily.ACTIVITY,
    "connected_devices": ServerFamily.DEVICES,
    "plugins": ServerFamily.PLUGINS,
}

DISCOVERY_CONSUMER_SUFFIXES: Final[dict[str, DiscoveryFamily]] = {
    "next_up": DiscoveryFamily.NEXT_UP,
    "next_up_image": DiscoveryFamily.NEXT_UP,
    "continue_watching": DiscoveryFamily.CONTINUE_WATCHING,
    "continue_watching_image": DiscoveryFamily.CONTINUE_WATCHING,
    "recently_added": DiscoveryFamily.RECENTLY_ADDED,
    "recently_added_image": DiscoveryFamily.RECENTLY_ADDED,
    "suggestions": DiscoveryFamily.SUGGESTIONS,
    "suggestions_image": DiscoveryFamily.SUGGESTIONS,
    "favorites_count": DiscoveryFamily.USER_COUNTS,
    "played_count": DiscoveryFamily.USER_COUNTS,
    "in_progress_count": DiscoveryFamily.USER_COUNTS,
    "playlist_count": DiscoveryFamily.USER_COUNTS,
}


def enabled_server_families(
    server_id: str, disabled_unique_ids: frozenset[str]
) -> frozenset[ServerFamily]:
    """Return server families with at least one enabled consumer.

    A consumer is a sensor or binary sensor whose unique id is
    ``{server_id}_{suffix}``. Disabled consumers are the entries in
    ``disabled_unique_ids``. A family with no enabled consumer is skipped.

    Args:
        server_id: The Emby server identifier.
        disabled_unique_ids: Unique ids of registry entries that are disabled.

    Returns:
        The families whose endpoints should be fetched on a server refresh.
    """
    enabled: set[ServerFamily] = set()
    for suffix, family in SERVER_CONSUMER_SUFFIXES.items():
        if f"{server_id}_{suffix}" not in disabled_unique_ids:
            enabled.add(family)
    return frozenset(enabled)


def enabled_discovery_families(
    server_id: str, user_id: str, disabled_unique_ids: frozenset[str]
) -> frozenset[DiscoveryFamily]:
    """Return discovery families with at least one enabled consumer for one user.

    Args:
        server_id: The Emby server identifier.
        user_id: The user whose discovery consumers are considered.
        disabled_unique_ids: Unique ids of registry entries that are disabled.

    Returns:
        The families whose endpoints should be fetched for this user.
    """
    enabled: set[DiscoveryFamily] = set()
    for suffix, family in DISCOVERY_CONSUMER_SUFFIXES.items():
        if f"{server_id}_{user_id}_{suffix}" not in disabled_unique_ids:
            enabled.add(family)
    return frozenset(enabled)
