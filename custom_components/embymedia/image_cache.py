"""Byte-bounded, scope-aware artwork cache with single-flight fills (#374).

Successful artwork is keyed by the owning server/config entry, the configured
user, the item id, the image variant (type and requested size) and the image
tag. Concurrent identical requests share one upstream fetch (single-flight).
Only a successful, fully buffered 200 is stored: error replies and bodies over
the per-entry limit are never cached. An unknown or missing tag is kept only
for a short TTL so it expires conservatively.

The shared fetch runs as its own task, so cancelling one waiter never cancels
the fetch that other waiters are still awaiting.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from homeassistant.core import HomeAssistant

# Total bytes held across every server, user and variant.
ARTWORK_CACHE_MAX_BYTES: Final = 32 * 1024 * 1024

# Largest single payload admitted to the cache. Larger bodies are not buffered
# or stored; the proxy streams them to the client as before.
ARTWORK_CACHE_MAX_ENTRY_BYTES: Final = 2 * 1024 * 1024

# Lifetime of an entry whose tag is known (a tag change produces a new key).
ARTWORK_TTL_WITH_TAG_SECONDS: Final = 3600

# Lifetime when the request carries no tag, so an unknown tag expires quickly.
ARTWORK_TTL_WITHOUT_TAG_SECONDS: Final = 60


@dataclass(frozen=True)
class ArtworkKey:
    """Identity of one artwork variant for one configured user on one server."""

    server_id: str
    user_id: str
    item_id: str
    image_type: str
    variant: str
    tag: str | None


@dataclass(frozen=True)
class ArtworkOutcome:
    """Result of one upstream artwork fetch.

    ``body`` is set only for a fully buffered 200 response. ``oversized`` marks a
    200 whose body exceeds the entry limit (not buffered). Everything else is an
    error and carries no body.
    """

    status: int
    content_type: str
    body: bytes | None = None
    oversized: bool = False

    @property
    def cacheable(self) -> bool:
        """True only for a buffered, successful response."""
        return self.status == 200 and self.body is not None


@dataclass
class _Slot:
    outcome: ArtworkOutcome
    expires_at: float
    size: int


def artwork_ttl(tag: str | None) -> float:
    """Return the cache lifetime for an artwork key with the given tag."""
    return ARTWORK_TTL_WITHOUT_TAG_SECONDS if not tag else ARTWORK_TTL_WITH_TAG_SECONDS


class ArtworkCache:
    """Byte-bounded LRU of successful artwork with single-flight fills."""

    def __init__(
        self,
        *,
        max_bytes: int = ARTWORK_CACHE_MAX_BYTES,
        max_entry_bytes: int = ARTWORK_CACHE_MAX_ENTRY_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create an empty cache with the given byte limits."""
        self._max_bytes = max_bytes
        self._max_entry_bytes = max_entry_bytes
        self._clock = clock
        self._slots: OrderedDict[ArtworkKey, _Slot] = OrderedDict()
        self._bytes = 0
        self._inflight: dict[ArtworkKey, asyncio.Future[ArtworkOutcome]] = {}

    @property
    def total_bytes(self) -> int:
        """Bytes currently held."""
        return self._bytes

    def __len__(self) -> int:
        """Number of cached payloads."""
        return len(self._slots)

    def clear(self) -> None:
        """Drop every cached payload."""
        self._slots.clear()
        self._bytes = 0

    def drop_server(self, server_id: str) -> None:
        """Drop every cached payload belonging to one server (entry scope)."""
        for key in [k for k in self._slots if k.server_id == server_id]:
            self._drop(key)

    def _get_fresh(self, key: ArtworkKey) -> ArtworkOutcome | None:
        slot = self._slots.get(key)
        if slot is None:
            return None
        if slot.expires_at <= self._clock():
            self._drop(key)
            return None
        self._slots.move_to_end(key)
        return slot.outcome

    def _drop(self, key: ArtworkKey) -> None:
        slot = self._slots.pop(key, None)
        if slot is not None:
            self._bytes -= slot.size

    def _store(self, key: ArtworkKey, outcome: ArtworkOutcome) -> None:
        if not outcome.cacheable or outcome.body is None:
            return
        size = len(outcome.body)
        if size > self._max_entry_bytes or size > self._max_bytes:
            return
        self._drop(key)
        self._slots[key] = _Slot(outcome, self._clock() + artwork_ttl(key.tag), size)
        self._bytes += size
        while self._bytes > self._max_bytes:
            self._drop(next(iter(self._slots)))

    async def get_or_fetch(
        self,
        key: ArtworkKey,
        fetch: Callable[[], Awaitable[ArtworkOutcome]],
    ) -> ArtworkOutcome:
        """Return cached artwork, or run one shared fetch for concurrent callers.

        Only a cacheable outcome is stored. The fetch runs as its own task and
        is shielded, so a cancelled waiter does not cancel the shared fetch.
        """
        cached = self._get_fresh(key)
        if cached is not None:
            return cached

        pending = self._inflight.get(key)
        if pending is None:
            pending = asyncio.ensure_future(self._run_fetch(key, fetch))
            self._inflight[key] = pending
        return await asyncio.shield(pending)

    async def _run_fetch(
        self,
        key: ArtworkKey,
        fetch: Callable[[], Awaitable[ArtworkOutcome]],
    ) -> ArtworkOutcome:
        try:
            outcome = await fetch()
            self._store(key, outcome)
            return outcome
        finally:
            self._inflight.pop(key, None)


_ARTWORK_CACHE_DATA_KEY: Final = "embymedia_artwork_cache"


def get_artwork_cache(hass: HomeAssistant) -> ArtworkCache:
    """Return the artwork cache owned by this Home Assistant instance (#374).

    Stored in ``hass.data`` so each Home Assistant instance has its own cache.
    Two instances (for example two tests, or a reload) never share bytes, and a
    cache cannot outlive the instance that created it.
    """
    cache: ArtworkCache | None = hass.data.get(_ARTWORK_CACHE_DATA_KEY)
    if cache is None:
        cache = ArtworkCache()
        hass.data[_ARTWORK_CACHE_DATA_KEY] = cache
    return cache
