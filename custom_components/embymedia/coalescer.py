"""Request coalescing for concurrent identical API requests.

This module implements request coalescing to reduce redundant API calls
when multiple callers request the same data simultaneously. Instead of
making N identical requests, only one request is made and all callers
receive the same result.

Example usage:
    coalescer = RequestCoalescer()

    # Multiple concurrent calls with same key will only trigger one fetch
    result1 = await coalescer.coalesce("sessions", fetch_sessions)
    result2 = await coalescer.coalesce("sessions", fetch_sessions)  # shares result1's request
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar, cast

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass(eq=False)
class _Flight:
    """One shared request: the producer task plus the callers awaiting it.

    The coalescer owns ``task``. Callers never await it directly; each caller
    awaits ``asyncio.shield(task)`` so cancelling one caller cannot cancel the
    shared request or any other caller. ``waiters`` counts callers still
    attached; when the last one leaves before completion, the task is cancelled.
    """

    key: str
    task: asyncio.Task[object]
    waiters: int = 0


def _consume_outcome(task: asyncio.Task[object]) -> None:
    """Mark a finished shared task's exception as retrieved.

    Prevents "Future exception was never retrieved" reports when no caller
    remains to observe the outcome (for example after every caller cancelled).
    """
    if not task.cancelled():
        task.exception()


class RequestCoalescer:
    """Coalesces concurrent identical requests into a single API call.

    When multiple callers request the same data (identified by a key)
    concurrently, only the first request actually executes. Subsequent
    requests wait for and receive the same result.

    Ownership and cancellation (#369):
    - The coalescer owns a producer task per key; it runs the request to
      completion and always settles with a result or an exception.
    - Each caller awaits the task through ``asyncio.shield``. Cancelling a
      caller only detaches that caller.
    - If every caller detaches before completion, the producer task is
      cancelled and removed from tracking, so a retry starts a fresh request.
    - ``drain`` cancels and awaits every outstanding request (used on unload).

    Scope: a coalescer instance is held per client, so keys are scoped to a
    single config entry and its credentials. Only safe reads should be routed
    through ``coalesce``; side-effecting commands must bypass it.

    This is particularly useful for:
    - Multiple entities refreshing simultaneously
    - Parallel coordinator updates requesting same endpoint
    - User actions triggering overlapping fetches

    Attributes:
        _in_flight: Dictionary mapping keys to shared in-flight requests.
        _total_requests: Total number of requests received.
        _coalesced_requests: Number of requests that were coalesced.
    """

    def __init__(self) -> None:
        """Initialize the request coalescer."""
        self._in_flight: dict[str, _Flight] = {}
        self._total_requests: int = 0
        self._coalesced_requests: int = 0

    async def coalesce(
        self,
        key: str,
        fetch_func: Callable[[], Awaitable[T]],
    ) -> T:
        """Execute a request with coalescing.

        If an identical request (same key) is already in flight, wait for
        its result instead of making a new request. Otherwise, execute the
        request and share the result with any concurrent callers.

        Args:
            key: Unique identifier for this request (e.g., endpoint + params).
            fetch_func: Async function to execute if no request is in flight.

        Returns:
            The result from fetch_func (may be from a coalesced request).

        Raises:
            Exception: Any exception raised by fetch_func is propagated to
                       all callers waiting on this request.
            asyncio.CancelledError: If this caller is cancelled, or the
                       request was drained or cancelled by its last caller.
        """
        self._total_requests += 1

        flight = self._in_flight.get(key)
        # A completed producer's cleanup callback may not have run yet.
        if flight is None or flight.task.done():
            flight = self._start(key, fetch_func)
        else:
            self._coalesced_requests += 1
            _LOGGER.debug(
                "Coalescing request for key '%s' (waiting for in-flight request)",
                key,
            )

        flight.waiters += 1
        try:
            return cast("T", await asyncio.shield(flight.task))
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.task.done():
                # Last caller detached before completion: stop the request and
                # forget it so a retry starts fresh instead of joining it.
                self._forget(flight)
                flight.task.cancel()

    def _start(self, key: str, fetch_func: Callable[[], Awaitable[T]]) -> _Flight:
        """Start the producer task for a key and track it as in flight."""

        async def run() -> object:
            _LOGGER.debug("Executing request for key '%s'", key)
            return await fetch_func()

        task: asyncio.Task[object] = asyncio.get_running_loop().create_task(run())
        flight = _Flight(key=key, task=task)
        self._in_flight[key] = flight
        task.add_done_callback(_consume_outcome)
        task.add_done_callback(lambda _task: self._forget(flight))
        return flight

    def _forget(self, flight: _Flight) -> None:
        """Stop tracking a flight, unless the key already maps to a newer one."""
        if self._in_flight.get(flight.key) is flight:
            del self._in_flight[flight.key]

    async def drain(self) -> None:
        """Cancel and await every outstanding shared request.

        Used on unload so no producer task outlives its client. Callers still
        attached receive ``CancelledError``.
        """
        flights = list(self._in_flight.values())
        for flight in flights:
            self._forget(flight)
            flight.task.cancel()
        if flights:
            await asyncio.gather(*(f.task for f in flights), return_exceptions=True)

    def get_stats(self) -> dict[str, int]:
        """Get coalescing statistics.

        Returns:
            Dictionary with:
            - total_requests: Total number of coalesce() calls
            - coalesced_requests: Number of requests that waited on existing
            - in_flight: Current number of in-flight requests
        """
        return {
            "total_requests": self._total_requests,
            "coalesced_requests": self._coalesced_requests,
            "in_flight": len(self._in_flight),
        }

    def reset_stats(self) -> None:
        """Reset statistics counters.

        Clears total_requests and coalesced_requests. Does not affect
        in-flight requests.
        """
        self._total_requests = 0
        self._coalesced_requests = 0


__all__ = ["RequestCoalescer"]
