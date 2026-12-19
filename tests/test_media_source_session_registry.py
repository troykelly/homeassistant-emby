"""Issue #347: transcode/audio session registry keyed by config entry.

Sessions are tracked per owning config entry, retired on expiry (monotonic
clock) and bounded per entry, and cleanup on unload only touches the unloading
entry's records and uses that entry's own client.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia import async_unload_entry
from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError
from custom_components.embymedia.media_source import (
    DATA_EMBY_MEDIA_SOURCE,
    MAX_TRACKED_SESSIONS_PER_ENTRY,
    SESSION_TTL_SECONDS,
    EmbyMediaSource,
    async_get_media_source,
)

SERVER_ID = "server-1"
ENTRY_A = "entry-a"
ENTRY_B = "entry-b"


def _coordinator(server_id: str = SERVER_ID) -> MagicMock:
    """Return a coordinator whose client records stop requests."""
    coordinator = MagicMock()
    coordinator.server_id = server_id
    coordinator.client.async_stop_transcoding = AsyncMock()
    return coordinator


def _source(hass: HomeAssistant) -> EmbyMediaSource:
    """Return a real media source bound to the test hass instance."""
    return EmbyMediaSource(hass)


class TestBoundedRegistry:
    """Repeated resolves must not grow state without bound."""

    def test_repeated_registers_are_capped_per_entry(self, hass: HomeAssistant) -> None:
        """AC: 500 resolves of the same item keep at most the per-entry cap."""
        source = _source(hass)

        for i in range(500):
            source.register_session(ENTRY_A, f"play-{i}", "device-x")

        assert len(source.get_active_sessions(ENTRY_A)) <= MAX_TRACKED_SESSIONS_PER_ENTRY

    def test_cap_evicts_oldest_and_keeps_newest(self, hass: HomeAssistant) -> None:
        """The newest session survives eviction; the oldest is dropped first."""
        source = _source(hass)

        for i in range(MAX_TRACKED_SESSIONS_PER_ENTRY + 5):
            source.register_session(ENTRY_A, f"play-{i}", "device-x")

        sessions = source.get_active_sessions(ENTRY_A)
        assert f"play-{MAX_TRACKED_SESSIONS_PER_ENTRY + 4}" in sessions
        assert "play-0" not in sessions

    @pytest.mark.asyncio
    async def test_repeated_audio_resolves_stay_bounded(self, hass: HomeAssistant) -> None:
        """AC: repeated real resolves of one track do not grow the registry."""
        source = _source(hass)
        coordinator = _coordinator()
        coordinator.config_entry.options = {}
        coordinator.config_entry.data = {"user_id": "user-123"}
        coordinator.get_stream_url = MagicMock(return_value="/stream")
        coordinator.client.async_get_users = AsyncMock(
            return_value=[{"Id": "user-123", "Policy": {"IsDisabled": False}}]
        )
        source._get_coordinator = MagicMock(return_value=coordinator)  # type: ignore[method-assign]
        item = MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/track/track-1", None)

        for _ in range(200):
            await source.async_resolve_media(item)

        assert coordinator.client.async_get_users.await_count == 200
        assert len(source.get_active_sessions(ENTRY_A)) <= MAX_TRACKED_SESSIONS_PER_ENTRY


class TestEntryIsolation:
    """Cleaning one entry must never touch another entry's sessions."""

    @pytest.mark.asyncio
    async def test_cleanup_entry_a_leaves_entry_b_untouched(self, hass: HomeAssistant) -> None:
        """AC: unload A while B is active issues no B stop and keeps B's records."""
        source = _source(hass)
        coord_a = _coordinator("server-a")
        coord_b = _coordinator("server-b")
        source.register_session(ENTRY_A, "a-1", "device-x")
        source.register_session(ENTRY_B, "b-1", "device-x")

        await source.async_cleanup_entry_sessions(ENTRY_A, coord_a)

        coord_a.client.async_stop_transcoding.assert_awaited_once_with(
            device_id="device-x", play_session_id="a-1"
        )
        coord_b.client.async_stop_transcoding.assert_not_called()
        assert source.get_active_sessions(ENTRY_A) == {}
        assert source.get_active_sessions(ENTRY_B) == {"b-1": "device-x"}

    @pytest.mark.asyncio
    async def test_mixed_servers_use_the_owning_coordinator(self, hass: HomeAssistant) -> None:
        """Mixed-server cleanup: A's stop goes to A's client, never B's."""
        source = _source(hass)
        coord_a = _coordinator("server-a")
        coord_b = _coordinator("server-b")
        source.register_session(ENTRY_A, "a-1", "device-x")
        source.register_session(ENTRY_B, "b-1", "device-x")

        await source.async_cleanup_entry_sessions(ENTRY_B, coord_b)

        coord_b.client.async_stop_transcoding.assert_awaited_once_with(
            device_id="device-x", play_session_id="b-1"
        )
        coord_a.client.async_stop_transcoding.assert_not_called()
        assert source.get_active_sessions(ENTRY_A) == {"a-1": "device-x"}

    @pytest.mark.asyncio
    async def test_stop_failure_still_releases_records(self, hass: HomeAssistant) -> None:
        """A failed stop is logged and the entry's records are still released."""
        source = _source(hass)
        coordinator = _coordinator()
        coordinator.client.async_stop_transcoding = AsyncMock(side_effect=RuntimeError("down"))
        source.register_session(ENTRY_A, "a-1", "device-x")

        await source.async_cleanup_entry_sessions(ENTRY_A, coordinator)

        assert source.get_active_sessions(ENTRY_A) == {}


class TestUnload:
    """Unload invokes per-entry cleanup and leaves zero records for the entry."""

    @pytest.mark.asyncio
    async def test_unload_runs_per_entry_cleanup_and_leaves_zero_records(
        self, hass: HomeAssistant
    ) -> None:
        """AC: unloading entry A stops only A's sessions and clears A to zero."""
        source = _source(hass)
        hass.data[DATA_EMBY_MEDIA_SOURCE] = source
        coord_a = _coordinator("server-a")
        coord_b = _coordinator("server-b")
        source.register_session(ENTRY_A, "a-1", "device-x")
        source.register_session(ENTRY_A, "a-2", "device-x")
        source.register_session(ENTRY_B, "b-1", "device-x")

        entry_a = MagicMock()
        entry_a.entry_id = ENTRY_A
        entry_a.runtime_data.session_coordinator = coord_a

        with (
            patch.object(
                hass.config_entries,
                "async_unload_platforms",
                AsyncMock(return_value=True),
            ),
            patch(
                "custom_components.embymedia.async_unload_services",
                AsyncMock(),
            ),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry_a) is True

        assert coord_a.client.async_stop_transcoding.await_count == 2
        coord_b.client.async_stop_transcoding.assert_not_called()
        assert source.get_active_sessions(ENTRY_A) == {}
        assert source.get_active_sessions(ENTRY_B) == {"b-1": "device-x"}

    @pytest.mark.asyncio
    async def test_unload_without_media_source_is_noop(self, hass: HomeAssistant) -> None:
        """Unload before any audio resolve has created the source does nothing extra."""
        hass.data.pop(DATA_EMBY_MEDIA_SOURCE, None)
        entry = MagicMock()
        entry.entry_id = ENTRY_A
        entry.runtime_data.session_coordinator = _coordinator()

        with (
            patch.object(
                hass.config_entries,
                "async_unload_platforms",
                AsyncMock(return_value=True),
            ),
            patch(
                "custom_components.embymedia.async_unload_services",
                AsyncMock(),
            ),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry) is True

        entry.runtime_data.session_coordinator.client.async_stop_transcoding.assert_not_called()


class TestExpiry:
    """Sessions are retired after a bounded monotonic expiry."""

    def test_expired_session_is_retired(self, hass: HomeAssistant) -> None:
        """AC: a session older than the TTL is removed from the registry."""
        source = _source(hass)
        with patch("custom_components.embymedia.media_source.monotonic", return_value=1000.0):
            source.register_session(ENTRY_A, "old", "device-x")
        later = 1000.0 + SESSION_TTL_SECONDS + 1
        with patch("custom_components.embymedia.media_source.monotonic", return_value=later):
            source.register_session(ENTRY_A, "new", "device-x")
            sessions = source.get_active_sessions(ENTRY_A)

        assert "old" not in sessions
        assert "new" in sessions

    def test_unexpired_session_is_kept(self, hass: HomeAssistant) -> None:
        """A session within the TTL is still tracked."""
        source = _source(hass)
        with patch("custom_components.embymedia.media_source.monotonic", return_value=1000.0):
            source.register_session(ENTRY_A, "fresh", "device-x")
        with patch(
            "custom_components.embymedia.media_source.monotonic",
            return_value=1000.0 + SESSION_TTL_SECONDS - 1,
        ):
            assert "fresh" in source.get_active_sessions(ENTRY_A)

    @pytest.mark.asyncio
    async def test_expired_session_is_not_stopped_on_cleanup(self, hass: HomeAssistant) -> None:
        """An expired session is already retired, so cleanup does not stop it."""
        source = _source(hass)
        coordinator = _coordinator()
        with patch("custom_components.embymedia.media_source.monotonic", return_value=0.0):
            source.register_session(ENTRY_A, "old", "device-x")
        with patch(
            "custom_components.embymedia.media_source.monotonic",
            return_value=float(SESSION_TTL_SECONDS + 1),
        ):
            await source.async_cleanup_entry_sessions(ENTRY_A, coordinator)

        coordinator.client.async_stop_transcoding.assert_not_called()


class TestUnloadSafety:
    """Issue #347 review blocker: unload must never fail because of session cleanup."""

    async def test_workers_drain_all_sessions_when_time_allows(self, hass: HomeAssistant) -> None:
        """Failure of one stop does not prevent the workers from draining the queue."""
        source = _source(hass)
        coordinator = _coordinator()
        for index in range(MAX_TRACKED_SESSIONS_PER_ENTRY):
            source.register_session(ENTRY_A, f"play-{index}", "device-a")

        peak = active = 0
        attempted: set[str] = set()

        async def stop(*, device_id: str, play_session_id: str) -> None:
            nonlocal peak, active
            assert device_id == "device-a"
            attempted.add(play_session_id)
            active += 1
            peak = max(active, peak)
            try:
                await asyncio.sleep(0)
                if play_session_id == "play-0":
                    raise RuntimeError("down")
            finally:
                active -= 1

        coordinator.client.async_stop_transcoding.side_effect = stop
        await source.async_cleanup_entry_sessions(ENTRY_A, coordinator)
        assert peak == 4
        assert active == 0
        assert attempted == {f"play-{i}" for i in range(MAX_TRACKED_SESSIONS_PER_ENTRY)}
        assert (
            coordinator.client.async_stop_transcoding.await_count == MAX_TRACKED_SESSIONS_PER_ENTRY
        )
        assert source.get_active_sessions(ENTRY_A) == {}

    @pytest.mark.parametrize("cancel", [False, True])
    async def test_hung_stops_are_bounded_and_drained(
        self,
        hass: HomeAssistant,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        cancel: bool,
    ) -> None:
        """Hung requests neither block unload indefinitely nor survive its return."""
        source = _source(hass)
        hass.data[DATA_EMBY_MEDIA_SOURCE] = source
        # Exercise the actual deadline with a short budget in the test.
        monkeypatch.setattr(
            "custom_components.embymedia.media_source.TRANSCODE_CLEANUP_TIMEOUT",
            5 if cancel else 0.1,
        )
        for index in range(MAX_TRACKED_SESSIONS_PER_ENTRY):
            source.register_session(ENTRY_A, f"play-{index}", "device-a")
        source.register_session(ENTRY_B, "play-0", "device-b")
        entry = MagicMock()
        entry.entry_id = ENTRY_A
        coordinator = _coordinator()
        entry.runtime_data.session_coordinator = coordinator

        ready = asyncio.Event()
        never = asyncio.Event()
        started: set[str] = set()
        finished: set[str] = set()
        workers: set[asyncio.Task[object]] = set()

        async def stop(*, device_id: str, play_session_id: str) -> None:
            assert device_id == "device-a"
            worker = asyncio.current_task()
            assert worker is not None
            workers.add(worker)
            started.add(play_session_id)
            if len(started) == 4:
                ready.set()
            try:
                await never.wait()
            finally:
                # Cancellation must be joined, not just requested.
                await asyncio.sleep(0)
                finished.add(play_session_id)

        coordinator.client.async_stop_transcoding.side_effect = stop
        unload_services = AsyncMock()
        with (
            patch.object(
                hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
            ),
            patch("custom_components.embymedia.async_unload_services", unload_services),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            task = asyncio.create_task(async_unload_entry(hass, entry))
            try:
                if cancel:
                    await asyncio.wait_for(ready.wait(), timeout=1)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(task, timeout=1)
                    unload_services.assert_not_awaited()
                else:
                    assert await asyncio.wait_for(task, timeout=1) is True
                    unload_services.assert_awaited_once_with(hass)
                    assert "transcode cleanup deadline" in caplog.text
                assert started == finished == {f"play-{i}" for i in range(4)}
                assert all(worker.done() for worker in workers)
            finally:
                never.set()
                await asyncio.gather(task, return_exceptions=True)

        assert coordinator.client.async_stop_transcoding.await_count == 4
        assert source.get_active_sessions(ENTRY_A) == {}
        assert source.get_active_sessions(ENTRY_B) == {"play-0": "device-b"}

    @pytest.mark.asyncio
    async def test_unload_returns_true_when_cleanup_raises(self, hass: HomeAssistant) -> None:
        """A cleanup EmbyError is logged; unload still returns True and unloads platforms."""
        source = _source(hass)
        hass.data[DATA_EMBY_MEDIA_SOURCE] = source
        source.async_cleanup_entry_sessions = AsyncMock(  # type: ignore[method-assign]
            side_effect=EmbyConnectionError("server unreachable")
        )

        entry = MagicMock()
        entry.entry_id = ENTRY_A
        entry.runtime_data.session_coordinator = _coordinator()
        unload_platforms = AsyncMock(return_value=True)

        with (
            patch.object(hass.config_entries, "async_unload_platforms", unload_platforms),
            patch("custom_components.embymedia.async_unload_services", AsyncMock()),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry) is True

        unload_platforms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unload_survives_stop_failure_of_any_type(self, hass: HomeAssistant) -> None:
        """A stop that raises a non-Emby error is isolated; unload still returns True."""
        source = _source(hass)
        hass.data[DATA_EMBY_MEDIA_SOURCE] = source
        coordinator = _coordinator()
        coordinator.client.async_stop_transcoding = AsyncMock(side_effect=RuntimeError("boom"))
        source.register_session(ENTRY_A, "a-1", "device-x")

        entry = MagicMock()
        entry.entry_id = ENTRY_A
        entry.runtime_data.session_coordinator = coordinator
        unload_platforms = AsyncMock(return_value=True)

        with (
            patch.object(hass.config_entries, "async_unload_platforms", unload_platforms),
            patch("custom_components.embymedia.async_unload_services", AsyncMock()),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry) is True

        unload_platforms.assert_awaited_once()
        assert source.get_active_sessions(ENTRY_A) == {}

    @pytest.mark.asyncio
    async def test_unload_works_without_media_source_key(self, hass: HomeAssistant) -> None:
        """With no media_source data in hass.data, unload succeeds without cleanup."""
        hass.data.pop(DATA_EMBY_MEDIA_SOURCE, None)
        entry = MagicMock()
        entry.entry_id = ENTRY_A
        entry.runtime_data.session_coordinator = _coordinator()

        with (
            patch.object(
                hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
            ),
            patch("custom_components.embymedia.async_unload_services", AsyncMock()),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry) is True

    def test_module_does_not_import_private_media_source_symbol(self) -> None:
        """The integration must not import HA's private MEDIA_SOURCE_DATA (removed in HA 2026.10)."""
        import pathlib

        source = pathlib.Path("custom_components/embymedia/__init__.py").read_text()
        assert "import MEDIA_SOURCE_DATA" not in source
        assert "homeassistant.components.media_source.const" not in source
        assert "components.media_source import" not in source


class TestMediaSourceInstanceIsDiscoverable:
    """Issue #522: unload finds the media source HA created, on every HA version.

    HA 2026.10 removed the shared ``hass.data["media_source"]`` map. The integration
    keeps its own reference, set by the platform factory that HA calls.
    """

    @pytest.mark.asyncio
    async def test_factory_registers_the_instance_it_returns(self, hass: HomeAssistant) -> None:
        """The platform factory stores the instance under the integration's own key."""
        source = await async_get_media_source(hass)

        assert hass.data[DATA_EMBY_MEDIA_SOURCE] is source

    @pytest.mark.asyncio
    async def test_unload_stops_sessions_of_the_source_ha_created(
        self, hass: HomeAssistant
    ) -> None:
        """End to end: HA creates the source through its public API; unload stops its sessions."""
        from homeassistant.components import media_source
        from homeassistant.setup import async_setup_component

        hass.config.components.add(DOMAIN)
        assert await async_setup_component(hass, "media_source", {})
        await hass.async_block_till_done()

        await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
        source = hass.data[DATA_EMBY_MEDIA_SOURCE]
        assert isinstance(source, EmbyMediaSource)
        source.register_session(ENTRY_A, "a-1", "device-x")

        entry = MagicMock()
        entry.entry_id = ENTRY_A
        entry.runtime_data.session_coordinator = _coordinator()

        with (
            patch.object(
                hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
            ),
            patch("custom_components.embymedia.async_unload_services", AsyncMock()),
            patch.object(hass.config_entries, "async_entries", return_value=[]),
        ):
            assert await async_unload_entry(hass, entry) is True

        entry.runtime_data.session_coordinator.client.async_stop_transcoding.assert_awaited_once_with(
            device_id="device-x", play_session_id="a-1"
        )
        assert source.get_active_sessions(ENTRY_A) == {}
