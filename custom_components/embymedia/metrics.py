"""API call metrics for Emby integration.

This module provides metrics collection for API calls, WebSocket connections,
and coordinator updates to help diagnose performance issues.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from typing import Protocol

# Fixed Emby route words (collection names, actions and sub-resources) that the
# client emits in static path positions. These are the only segments exported
# verbatim; everything else is masked (fail closed, see normalize_route).
_FIXED_ROUTE_WORDS: frozenset[str] = frozenset(
    {
        "ActiveEncodings",
        "ActivityLog",
        "Artists",
        "Channels",
        "Collections",
        "Counts",
        "Defaults",
        "Devices",
        "Entries",
        "FavoriteItems",
        "Genres",
        "InstantMix",
        "Info",
        "Items",
        "LiveTv",
        "Library",
        "MusicGenres",
        "NextUp",
        "PlayedItems",
        "Persons",
        "Playing",
        "Playlists",
        "Plugins",
        "Programs",
        "Public",
        "Recommended",
        "Recordings",
        "Refresh",
        "Restart",
        "Running",
        "ScheduledTasks",
        "SeriesTimers",
        "Sessions",
        "Shows",
        "Shutdown",
        "Studios",
        "System",
        "Tags",
        "Timers",
        "Users",
        "Videos",
        "VirtualFolders",
        "Years",
        "Command",
        "Message",
        "Seasons",
        "Episodes",
        "Latest",
        "Similar",
        "PlaybackInfo",
        "Suggestions",
        "Views",
        "Stop",
    }
)


def _segment_to_route(segment: str) -> str:
    """Map one raw path segment to its exported form (fail closed).

    A segment is kept verbatim only when it is a known fixed Emby route word.
    Any other segment (a numeric or GUID-like id, a user name, an unknown
    word) is replaced with ``{id}``. An empty segment (from ``//`` or a
    leading slash) stays empty.

    Args:
        segment: One raw path segment.

    Returns:
        The segment itself if it is fixed, ``""`` if empty, else ``{id}``.
    """
    if not segment or segment in _FIXED_ROUTE_WORDS:
        return segment
    return "{id}"


def normalize_route(endpoint: str) -> str:
    """Return a bounded route template for an API endpoint (issue #351).

    Rule (fail closed): the query string is dropped, a trailing slash is
    ignored, and every path segment is exported as-is only if it is a known
    fixed Emby route word. Every other segment, including any id, GUID, user
    name, session id or unknown word in any position, is replaced with
    ``{id}``. Unknown shapes are therefore masked by default rather than
    exported raw.

    The decision for each segment depends only on that segment, never on its
    neighbours. The rule therefore does not need the previous segment, so
    there is no positional state to get out of step with the masked output.

    Utility trade-off: a non-Emby word in a static position is masked too, so
    a fixed word missing from ``_FIXED_ROUTE_WORDS`` appears as ``{id}`` until
    the list is extended.

    Args:
        endpoint: Raw endpoint, possibly including a query string.

    Returns:
        Normalized route template, e.g. ``/Users/{id}/Items``.
    """
    path = endpoint.split("?", 1)[0].rstrip("/")
    return "/".join(_segment_to_route(segment) for segment in path.split("/")) or "/"


@dataclass
class ApiMetrics:
    """Metrics for a single API endpoint.

    Tracks call count, total response time, and error count for an endpoint.

    Attributes:
        endpoint: The bounded route template (see ``normalize_route``).
        call_count: Total number of calls to this route.
        total_time_ms: Total response time in milliseconds.
        error_count: Number of calls that resulted in errors.
        last_call: Timestamp of the last call.
    """

    endpoint: str
    call_count: int = 0
    total_time_ms: float = 0.0
    error_count: int = 0
    last_call: datetime | None = None

    @property
    def avg_response_time(self) -> float:
        """Calculate average response time in milliseconds.

        Returns:
            Average response time or 0 if no calls have been made.
        """
        if self.call_count == 0:
            return 0.0
        return self.total_time_ms / self.call_count


@dataclass
class WebSocketStats:
    """Statistics for WebSocket connection.

    Tracks messages received, connection uptime, and error counts.

    Attributes:
        messages_received: Total number of messages received.
        reconnection_count: Number of failed connect attempts that the
            reconnect loop retried.
        error_count: Number of WebSocket errors (failed connects, error
            frames and malformed JSON frames).
        connected_since: Timestamp when the current live connection was
            established, or None when no connection is live. Cancelling the
            reader alone does not clear it while the socket stays open.
    """

    messages_received: int = 0
    reconnection_count: int = 0
    error_count: int = 0
    connected_since: float | None = None

    @property
    def uptime_hours(self) -> float:
        """Calculate connection uptime in hours.

        Returns:
            Hours since the current live connection was established, or 0
            when no connection is live (including after a failed reconnect).
        """
        if self.connected_since is None:
            return 0.0
        elapsed_seconds = datetime.now().timestamp() - self.connected_since
        return elapsed_seconds / 3600.0

    def to_dict(self) -> dict[str, int | float]:
        """Convert to dictionary for diagnostics.

        Returns:
            Dictionary with stats for diagnostics output.
        """
        return {
            "messages_received": self.messages_received,
            "reconnection_count": self.reconnection_count,
            "error_count": self.error_count,
            "uptime_hours": round(self.uptime_hours, 2),
        }


@dataclass
class CoordinatorStats:
    """Statistics for a DataUpdateCoordinator.

    Tracks update counts, failures, and timing for coordinators.

    Attributes:
        name: Name of the coordinator.
        update_count: Total number of update attempts.
        failure_count: Number of failed updates.
        total_duration_ms: Total time spent in updates.
    """

    name: str
    update_count: int = 0
    failure_count: int = 0
    total_duration_ms: float = 0.0

    @property
    def avg_duration_ms(self) -> float:
        """Calculate average update duration in milliseconds.

        Returns:
            Average duration or 0 if no updates have occurred.
        """
        if self.update_count == 0:
            return 0.0
        return self.total_duration_ms / self.update_count


@dataclass
class MetricsCollector:
    """Collects metrics for API calls, WebSocket, and coordinators.

    This collector is attached to the EmbyClient and provides a central
    place to track all efficiency-related metrics.

    Example:
        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 150.0)
        collector.record_websocket_message()
        diagnostics = collector.to_diagnostics()
    """

    _api_metrics: dict[str, ApiMetrics] = field(default_factory=dict)
    _websocket_stats: WebSocketStats = field(default_factory=WebSocketStats)
    _coordinator_stats: dict[str, CoordinatorStats] = field(default_factory=dict)

    def record_api_call(
        self,
        endpoint: str,
        duration_ms: float,
        error: bool = False,
    ) -> None:
        """Record an API call under its bounded route template (issue #351).

        Args:
            endpoint: The API endpoint that was called. It is normalized to a
                route template before being stored, so user IDs, item IDs,
                search terms and query strings never become metric keys.
            duration_ms: Response time in milliseconds.
            error: Whether the call resulted in an error.
        """
        route = normalize_route(endpoint)
        if route not in self._api_metrics:
            self._api_metrics[route] = ApiMetrics(endpoint=route)

        metrics = self._api_metrics[route]
        metrics.call_count += 1
        metrics.total_time_ms += duration_ms
        metrics.last_call = datetime.now()
        if error:
            metrics.error_count += 1

    def get_api_metrics(self, endpoint: str) -> ApiMetrics | None:
        """Get metrics for a specific endpoint.

        Args:
            endpoint: The API endpoint to get metrics for.

        Returns:
            ApiMetrics for the endpoint or None if not tracked.
        """
        return self._api_metrics.get(normalize_route(endpoint))

    def record_websocket_message(self) -> None:
        """Count one received WebSocket message.

        Only the total is kept. The message type and content are not
        recorded, so the export cannot grow with server-sent names or carry
        message data.
        """
        self._websocket_stats.messages_received += 1

    def record_websocket_connect(self) -> None:
        """Record that a WebSocket connection was established.

        Restarts uptime: ``uptime_hours`` measures the current connection only.
        """
        self._websocket_stats.connected_since = datetime.now().timestamp()

    def record_websocket_disconnect(self) -> None:
        """Record that no WebSocket connection is live.

        Called on an explicit disconnect, when the receive loop ends because
        the connection ended, and when a connect attempt fails. Uptime then
        reads 0 until the next successful connect. Idempotent.
        """
        self._websocket_stats.connected_since = None

    def record_websocket_reconnect(self) -> None:
        """Record WebSocket reconnection attempt."""
        self._websocket_stats.reconnection_count += 1

    def record_websocket_error(self) -> None:
        """Record WebSocket error."""
        self._websocket_stats.error_count += 1

    def get_websocket_stats(self) -> WebSocketStats:
        """Get WebSocket statistics.

        Returns:
            Current WebSocket statistics.
        """
        return self._websocket_stats

    def record_coordinator_update(
        self,
        name: str,
        duration_ms: float,
        success: bool = True,
    ) -> None:
        """Record a coordinator update.

        Args:
            name: Name of the coordinator.
            duration_ms: Update duration in milliseconds.
            success: Whether the update succeeded.
        """
        if name not in self._coordinator_stats:
            self._coordinator_stats[name] = CoordinatorStats(name=name)

        stats = self._coordinator_stats[name]
        stats.update_count += 1
        stats.total_duration_ms += duration_ms
        if not success:
            stats.failure_count += 1

    def get_coordinator_stats(self, name: str) -> CoordinatorStats | None:
        """Get statistics for a specific coordinator.

        Args:
            name: Name of the coordinator.

        Returns:
            CoordinatorStats for the coordinator or None if not tracked.
        """
        return self._coordinator_stats.get(name)

    def reset_api_metrics(self) -> None:
        """Reset all API metrics."""
        self._api_metrics.clear()

    def to_diagnostics(self) -> dict[str, object]:
        """Convert all metrics to diagnostics format.

        Returns:
            Dictionary suitable for diagnostics output.
        """
        return {
            "api_calls": {
                endpoint: {
                    "count": metrics.call_count,
                    "avg_ms": round(metrics.avg_response_time, 2),
                    "errors": metrics.error_count,
                }
                for endpoint, metrics in self._api_metrics.items()
            },
            "websocket": self._websocket_stats.to_dict(),
            "coordinators": {
                name: {
                    "updates": stats.update_count,
                    "failures": stats.failure_count,
                    "avg_duration_ms": round(stats.avg_duration_ms, 2),
                }
                for name, stats in self._coordinator_stats.items()
            },
        }


class _HasClient(Protocol):
    """A coordinator whose client may carry a MetricsCollector."""

    @property
    def client(self) -> object:
        """Return the Emby API client."""


def record_update[S: _HasClient, T](
    kind: str,
) -> Callable[
    [Callable[[S], Coroutine[object, object, T]]], Callable[[S], Coroutine[object, object, T]]
]:
    """Record each coordinator refresh in the client metrics (#523).

    Args:
        kind: Fixed coordinator kind used as the diagnostics key. It must not
            carry a server ID, user ID or user name.

    Returns:
        A decorator for a coordinator's ``_async_update_data``.
    """

    def decorator(
        func: Callable[[S], Coroutine[object, object, T]],
    ) -> Callable[[S], Coroutine[object, object, T]]:
        @wraps(func)
        async def wrapper(self: S) -> T:
            metrics = getattr(self.client, "metrics", None)
            if not isinstance(metrics, MetricsCollector):
                return await func(self)
            start = time.monotonic()
            try:
                result = await func(self)
            except Exception:
                duration_ms = (time.monotonic() - start) * 1000
                metrics.record_coordinator_update(kind, duration_ms, success=False)
                raise
            duration_ms = (time.monotonic() - start) * 1000
            metrics.record_coordinator_update(kind, duration_ms)
            return result

        return wrapper

    return decorator


__all__ = [
    "ApiMetrics",
    "CoordinatorStats",
    "MetricsCollector",
    "WebSocketStats",
    "normalize_route",
    "record_update",
]
