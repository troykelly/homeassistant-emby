"""Regression tests for issue #360: replacing an existing cache key must not evict.

Insertion previously checked capacity before checking whether the key already
existed, so replacing the most recent member of a full cache evicted another
entry. Replacement must update value and recency only; eviction happens only
when a distinct new key is inserted into a full cache.
"""

from __future__ import annotations

from unittest.mock import patch

from custom_components.embymedia.cache import BrowseCache


class TestReplaceExistingKeyNoEviction:
    """Replacing an existing key must never evict unrelated entries."""

    def test_capacity_two_update_newest_keeps_both_then_insert_evicts_lru(self) -> None:
        """Insert A, insert B, update B: both remain. Insert C: only A is evicted."""
        cache = BrowseCache(ttl_seconds=60, max_entries=2)

        cache.set("A", "a1")
        cache.set("B", "b1")
        cache.set("B", "b2")  # replacement of the most recent entry

        assert cache.get_stats()["entries"] == 2
        assert cache.get("A") == "a1"
        assert cache.get("B") == "b2"

        cache.set("C", "c1")  # distinct new key into a full cache

        assert cache.get("A") is None
        assert cache.get("B") == "b2"
        assert cache.get("C") == "c1"

    def test_replacing_oldest_entry_moves_it_to_most_recent(self) -> None:
        """Updating the LRU entry keeps both and makes it most recent (B is evicted next)."""
        cache = BrowseCache(ttl_seconds=60, max_entries=2)

        cache.set("A", "a1")
        cache.set("B", "b1")
        cache.set("A", "a2")  # replacement of the least recent entry

        assert cache.get_stats()["entries"] == 2

        cache.set("C", "c1")  # distinct new key: LRU is now B

        assert cache.get("A") == "a2"
        assert cache.get("B") is None
        assert cache.get("C") == "c1"

    def test_replacing_most_recent_in_full_cache_keeps_size_and_entries(self) -> None:
        """Replacing the most recent entry of a full cache keeps the other entry."""
        cache = BrowseCache(ttl_seconds=60, max_entries=3)

        cache.set("A", 1)
        cache.set("B", 2)
        cache.set("C", 3)
        cache.set("C", 30)  # most recent member of a full cache

        assert cache.get_stats()["entries"] == 3
        assert cache.get("A") == 1
        assert cache.get("B") == 2
        assert cache.get("C") == 30

    def test_replacing_expired_entry_is_fresh_insert_without_evicting_others(self) -> None:
        """Replacing an expired key refreshes it; a non-expired, more recent entry survives.

        Timeline (ttl 10s): set A at t=0, set B at t=1, read A at t=2 (A becomes most
        recent), then at t=10.5 A has expired while B (age 9.5s) has not. Replacing
        the expired A must not evict B.
        """
        with patch("custom_components.embymedia.cache.time") as mock_time:
            cache = BrowseCache(ttl_seconds=10, max_entries=2)

            mock_time.time.return_value = 0.0
            cache.set("A", "a-old")
            mock_time.time.return_value = 1.0
            cache.set("B", "b1")
            mock_time.time.return_value = 2.0
            assert cache.get("A") == "a-old"  # hit; A is now most recent

            mock_time.time.return_value = 10.5
            cache.set("A", "a-new")  # replacement of an expired entry

            assert cache.get_stats()["entries"] == 2
            assert cache.get("B") == "b1"  # not evicted by the replacement
            assert cache.get("A") == "a-new"  # fresh timestamp: not expired

    def test_replacing_expired_entry_gets_fresh_expiry(self) -> None:
        """After replacement the entry expires ttl seconds after the replacement, not the original set."""
        with patch("custom_components.embymedia.cache.time") as mock_time:
            cache = BrowseCache(ttl_seconds=10, max_entries=2)

            mock_time.time.return_value = 0.0
            cache.set("A", "a-old")
            mock_time.time.return_value = 20.0
            cache.set("A", "a-new")  # expired entry replaced at t=20

            mock_time.time.return_value = 25.0  # 5s after replacement
            assert cache.get("A") == "a-new"

            mock_time.time.return_value = 31.0  # 11s after replacement
            assert cache.get("A") is None


class TestReplaceExistingKeyMetrics:
    """Hit, miss and entry metrics across replacement and eviction."""

    def test_replacement_metrics_hit_miss_entries(self) -> None:
        """Replacement neither counts as a hit or miss; evicted keys then miss."""
        cache = BrowseCache(ttl_seconds=60, max_entries=2)

        cache.set("A", "a1")
        cache.set("B", "b1")
        cache.set("B", "b2")  # replacement: no eviction, no stat change

        stats = cache.get_stats()
        assert stats == {"hits": 0, "misses": 0, "entries": 2}

        assert cache.get("A") == "a1"  # hit
        assert cache.get("B") == "b2"  # hit
        assert cache.get("missing") is None  # miss

        stats = cache.get_stats()
        assert stats == {"hits": 2, "misses": 1, "entries": 2}

        cache.set("C", "c1")  # distinct insert into full cache evicts LRU (A)

        assert cache.get("A") is None  # miss: evicted
        assert cache.get("C") == "c1"  # hit

        stats = cache.get_stats()
        assert stats == {"hits": 3, "misses": 2, "entries": 2}

    def test_replacement_of_expired_entry_counts_as_insert_not_hit(self) -> None:
        """Expired-entry replacement does not register a hit or miss by itself."""
        with patch("custom_components.embymedia.cache.time") as mock_time:
            cache = BrowseCache(ttl_seconds=10, max_entries=2)

            mock_time.time.return_value = 0.0
            cache.set("A", "a-old")
            mock_time.time.return_value = 1.0
            cache.set("B", "b1")
            mock_time.time.return_value = 2.0
            assert cache.get("A") == "a-old"  # hit 1

            mock_time.time.return_value = 10.5
            cache.set("A", "a-new")
            assert cache.get_stats() == {"hits": 1, "misses": 0, "entries": 2}

            assert cache.get("B") == "b1"  # hit 2 (B not expired)
            assert cache.get("A") == "a-new"  # hit 3
            assert cache.get_stats() == {"hits": 3, "misses": 0, "entries": 2}
