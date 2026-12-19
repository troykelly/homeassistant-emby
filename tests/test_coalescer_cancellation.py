"""Regression tests for #369: single-flight GET cancellation isolation.

Acceptance covered here:
- Ten consumers of one GET: cancelling the producer, a follower or the final
  waiter cannot hang or cancel independent consumers (each mode tested alone).
- Success, response errors and unload leave zero pending tasks/futures and zero
  unhandled exceptions; a retry after failure succeeds.
- Different user/query/entry keys and side-effecting commands never share results.
"""

from __future__ import annotations

import asyncio
import gc
from collections.abc import AsyncGenerator, Awaitable, Callable
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.coalescer import RequestCoalescer

CONSUMERS = 10
WAIT_SECONDS = 2.0
RESULT: dict[str, object] = {"ok": True}


def _pending_tasks() -> set[asyncio.Task[object]]:
    """Return every not-yet-done task except the running test task."""
    current = asyncio.current_task()
    return {t for t in asyncio.all_tasks() if t is not current and not t.done()}


class GatedFetch:
    """Fetch that blocks until released, counting how often it ran."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self._error = error

    async def __call__(self) -> object:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        if self._error is not None:
            raise self._error
        return RESULT


def _spawn(
    coalescer: RequestCoalescer,
    key: str,
    fetch: Callable[[], Awaitable[object]],
    count: int = CONSUMERS,
) -> list[asyncio.Task[object]]:
    return [asyncio.create_task(coalescer.coalesce(key, fetch)) for _ in range(count)]


@pytest.fixture
async def loop_errors() -> AsyncGenerator[list[dict[str, object]]]:
    """Capture loop exception-handler reports (unobserved exceptions, etc.)."""
    loop = asyncio.get_running_loop()
    errors: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    yield errors
    loop.set_exception_handler(None)


async def _settle() -> None:
    """Let callbacks run and collect garbage so unobserved futures report."""
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    gc.collect()
    await asyncio.sleep(0)


class TestTenConsumerCancellation:
    """Ten consumers of one GET: each cancellation mode tested separately."""

    @pytest.mark.asyncio
    async def test_producer_cancel_does_not_strand_followers(self) -> None:
        """Cancelling the producer must still settle followers with the result."""
        coalescer = RequestCoalescer()
        fetch = GatedFetch()
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()

        tasks[0].cancel()  # the first task is the producer
        fetch.release.set()

        results = await asyncio.wait_for(asyncio.gather(*tasks[1:]), WAIT_SECONDS)
        assert all(r == RESULT for r in results)
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        assert fetch.calls == 1
        assert coalescer.get_stats()["in_flight"] == 0

    @pytest.mark.asyncio
    async def test_follower_cancel_does_not_cancel_shared_request(self) -> None:
        """Cancelling one follower must not break the producer or other consumers."""
        coalescer = RequestCoalescer()
        fetch = GatedFetch()
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()

        tasks[5].cancel()  # a follower
        fetch.release.set()

        survivors = [t for i, t in enumerate(tasks) if i != 5]
        results = await asyncio.wait_for(asyncio.gather(*survivors), WAIT_SECONDS)
        assert all(r == RESULT for r in results)
        with pytest.raises(asyncio.CancelledError):
            await tasks[5]
        assert fetch.calls == 1
        assert coalescer.get_stats()["in_flight"] == 0

    @pytest.mark.asyncio
    async def test_final_waiter_cancel_cancels_request_and_retry_succeeds(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        """When every waiter cancels, the request stops and nothing is left pending."""
        coalescer = RequestCoalescer()
        fetch = GatedFetch()
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()

        for task in tasks:
            task.cancel()
        outcomes = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), WAIT_SECONDS
        )
        assert all(isinstance(o, asyncio.CancelledError) for o in outcomes)
        await _settle()

        assert _pending_tasks() == set()
        assert coalescer.get_stats()["in_flight"] == 0
        assert loop_errors == []

        async def ok() -> object:
            return RESULT

        assert await coalescer.coalesce("sessions", ok) == RESULT


class TestSettlementAndCleanup:
    """Success, response errors and unload leave nothing pending or unobserved."""

    async def test_completed_task_is_not_shared_before_done_callback(self) -> None:
        """A caller queued just before completion must get a fresh response."""
        coalescer = RequestCoalescer()
        following: list[asyncio.Task[object]] = []

        async def fresh() -> object:
            return "fresh"

        async def first() -> object:
            following.append(asyncio.create_task(coalescer.coalesce("users", fresh)))
            return "old"

        assert await coalescer.coalesce("users", first) == "old"
        assert await following[0] == "fresh"
        assert coalescer.get_stats()["in_flight"] == 0

    @pytest.mark.asyncio
    async def test_success_leaves_no_pending_tasks_or_futures(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        coalescer = RequestCoalescer()
        fetch = GatedFetch()
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()
        fetch.release.set()

        results = await asyncio.wait_for(asyncio.gather(*tasks), WAIT_SECONDS)
        await _settle()

        assert all(r == RESULT for r in results)
        assert _pending_tasks() == set()
        assert coalescer.get_stats()["in_flight"] == 0
        assert loop_errors == []

    @pytest.mark.asyncio
    async def test_error_settles_all_consumers_and_retry_succeeds(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        coalescer = RequestCoalescer()
        fetch = GatedFetch(error=RuntimeError("server 500"))
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()
        fetch.release.set()

        outcomes = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), WAIT_SECONDS
        )
        assert all(isinstance(o, RuntimeError) for o in outcomes)
        await _settle()

        assert _pending_tasks() == set()
        assert coalescer.get_stats()["in_flight"] == 0
        assert loop_errors == []

        async def ok() -> object:
            return RESULT

        assert await coalescer.coalesce("sessions", ok) == RESULT

    @pytest.mark.asyncio
    async def test_lone_failure_leaves_no_unobserved_exception(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        """A single failed request with no followers must not leak a Future exception."""
        coalescer = RequestCoalescer()

        async def boom() -> object:
            raise RuntimeError("lone failure")

        with pytest.raises(RuntimeError):
            await coalescer.coalesce("solo", boom)
        await _settle()

        assert _pending_tasks() == set()
        assert loop_errors == []

    @pytest.mark.asyncio
    async def test_unload_drains_in_flight_requests(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        """Draining on unload settles every consumer and leaves nothing pending."""
        coalescer = RequestCoalescer()
        fetch = GatedFetch()
        tasks = _spawn(coalescer, "sessions", fetch)
        await fetch.started.wait()

        await asyncio.wait_for(coalescer.drain(), WAIT_SECONDS)
        outcomes = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), WAIT_SECONDS
        )
        await _settle()

        assert all(isinstance(o, asyncio.CancelledError) for o in outcomes)
        assert _pending_tasks() == set()
        assert coalescer.get_stats()["in_flight"] == 0
        assert loop_errors == []


class TestKeyIsolationAndCommands:
    """Keys are scoped; side-effecting commands are never coalesced."""

    @pytest.mark.asyncio
    async def test_different_users_and_queries_not_shared(self) -> None:
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        endpoints: list[str] = []

        async def fake_request(method: str, endpoint: str, include_auth: bool = True) -> object:
            endpoints.append(endpoint)
            await asyncio.sleep(0)
            return {}

        with patch.object(client, "_request", side_effect=fake_request):
            await asyncio.gather(
                client._coalesced_request("GET", "/Users/alice/Items?Limit=1"),
                client._coalesced_request("GET", "/Users/bob/Items?Limit=1"),
                client._coalesced_request("GET", "/Users/alice/Items?Limit=2"),
            )
        assert len(endpoints) == 3

    @pytest.mark.asyncio
    async def test_auth_and_entry_scopes_not_shared(self) -> None:
        """Authenticated and unauthenticated GETs, and separate entries, never share."""
        first = EmbyClient(host="emby.local", port=8096, api_key="key-one")
        second = EmbyClient(host="emby.local", port=8096, api_key="key-two")
        calls: list[str] = []

        async def fake_request(method: str, endpoint: str, include_auth: bool = True) -> object:
            calls.append(f"{id(self)}:{endpoint}:{include_auth}")
            await asyncio.sleep(0)
            return {}

        with (
            patch.object(first, "_request", side_effect=fake_request),
            patch.object(second, "_request", side_effect=fake_request),
        ):
            await asyncio.gather(
                first._coalesced_request("GET", "/System/Info", True),
                first._coalesced_request("GET", "/System/Info", False),
                second._coalesced_request("GET", "/System/Info", True),
            )
        assert len(calls) == 3

    @pytest.mark.asyncio
    async def test_side_effecting_commands_are_not_coalesced(self) -> None:
        """Concurrent identical POST commands each execute; none is shared."""
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        post = AsyncMock(return_value=None)

        with patch.object(client, "_request_post", post):
            await asyncio.gather(
                client.async_send_command("session-1", "Mute"),
                client.async_send_command("session-1", "Mute"),
            )
        assert post.await_count == 2
        assert client.get_coalescer_stats()["total_requests"] == 0

    @pytest.mark.asyncio
    async def test_close_drains_outstanding_gets(
        self, loop_errors: list[dict[str, object]]
    ) -> None:
        """Closing the client drains coalesced GETs so unload leaves nothing pending."""
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        fetch = GatedFetch()

        async def gated(method: str, endpoint: str, include_auth: bool = True) -> object:
            return await fetch()

        with patch.object(client, "_request", side_effect=gated):
            tasks = [
                asyncio.create_task(client._coalesced_request("GET", "/Sessions")) for _ in range(3)
            ]
            await fetch.started.wait()
            await asyncio.wait_for(client.close(), WAIT_SECONDS)
            outcomes = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), WAIT_SECONDS
            )
        await _settle()

        assert all(isinstance(o, asyncio.CancelledError) for o in outcomes)
        assert _pending_tasks() == set()
        assert client.get_coalescer_stats()["in_flight"] == 0
        assert loop_errors == []
