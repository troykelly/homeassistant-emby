"""Tests for issue #355: fractional watch time and local-midnight rollover.

Two defects are covered:

1. Each playback delta was truncated to whole seconds before the baseline
   advanced, so repeated sub-second-remainder deltas (e.g. a 1.5 s push
   interval) lost time: twenty 1.5 s intervals contributed 20 s, not 30 s.
2. Daily rollover was evaluated only on playback progress, so an idle server
   kept yesterday's total after local midnight.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.embymedia.const import EMBY_TICKS_PER_SECOND
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

TICKS_PER_1_5_S = 15_000_000  # 1.5 seconds in Emby ticks


def _create_task_side_effect(coro: Any, *args: Any, **kwargs: Any) -> MagicMock:
    """Close coroutines handed to async_create_task to avoid warnings."""
    if hasattr(coro, "close"):
        coro.close()
    return MagicMock()


@pytest.fixture
def mock_hass() -> MagicMock:
    """Create a mock HomeAssistant instance."""
    hass = MagicMock(spec=HomeAssistant)
    hass.async_create_task = MagicMock(side_effect=_create_task_side_effect)
    return hass


@pytest.fixture
def mock_client() -> MagicMock:
    """Create a mock EmbyClient."""
    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    return client


@pytest.fixture
def mock_config_entry() -> MagicMock:
    """Create a mock config entry."""
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    entry.data = {}
    entry.options = {}
    return entry


def _coordinator(hass: MagicMock, client: MagicMock, entry: MagicMock) -> EmbyDataUpdateCoordinator:
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="test-server-id",
        server_name="Test Server",
        config_entry=entry,
    )


def _progress(position_ticks: int) -> dict[str, Any]:
    return {
        "PlaySessionId": "session-355",
        "UserId": "user-355",
        "PositionTicks": position_ticks,
        "ItemId": "item-355",
    }


class TestFractionalWatchTime:
    """Acceptance 1: fractional push intervals must not drop time."""

    def test_twenty_one_and_a_half_second_samples_yield_thirty_seconds(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Baseline plus 20 samples 1.5 s apart must total 30 s, not 20 s."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)

        position = 0
        coordinator._track_playback_progress(_progress(position))  # baseline
        for _ in range(20):
            position += TICKS_PER_1_5_S
            coordinator._track_playback_progress(_progress(position))

        assert coordinator.get_user_watch_time("user-355") == 30
        assert coordinator.daily_watch_time == 30

    def test_fractional_total_is_kept_until_presentation(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Internal accumulator keeps the fraction; the presented value is whole seconds."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)

        coordinator._track_playback_progress(_progress(0))
        coordinator._track_playback_progress(_progress(TICKS_PER_1_5_S))

        assert coordinator._user_watch_times["user-355"] == pytest.approx(1.5)
        assert coordinator.get_user_watch_time("user-355") == 1
        assert isinstance(coordinator.daily_watch_time, int)

    def test_seek_forward_does_not_inflate_total(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A large forward position jump adds no watch time and rebases the baseline."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)

        coordinator._track_playback_progress(_progress(0))
        coordinator._track_playback_progress(_progress(TICKS_PER_1_5_S))  # 1.5 s
        # Seek 10 minutes forward: not real playback.
        coordinator._track_playback_progress(_progress(600 * EMBY_TICKS_PER_SECOND))
        assert coordinator.daily_watch_time == 1

        # Normal progress resumes from the new position and is counted.
        coordinator._track_playback_progress(
            _progress(600 * EMBY_TICKS_PER_SECOND + TICKS_PER_1_5_S)
        )
        assert coordinator.daily_watch_time == 3
        assert coordinator._user_watch_times["user-355"] == pytest.approx(3.0)

    def test_seek_then_twenty_samples_counts_only_progress(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Baseline, one seek of several minutes, then 20 x 1.5 s counts 30 s total."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)

        position = 0
        coordinator._track_playback_progress(_progress(position))
        position = 900 * EMBY_TICKS_PER_SECOND  # seek 15 min, no time added
        coordinator._track_playback_progress(_progress(position))
        for _ in range(20):
            position += TICKS_PER_1_5_S
            coordinator._track_playback_progress(_progress(position))

        assert coordinator.get_user_watch_time("user-355") == 30


class TestMidnightRolloverWhileIdle:
    """Acceptance 2: rollover happens on refresh, independent of playback."""

    @pytest.mark.asyncio
    async def test_refresh_after_local_midnight_resets_without_playback(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """An idle refresh after local midnight clears yesterday's total."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times["user-355"] = 3600.0
        coordinator._last_reset_date = date(2026, 12, 5)

        local_now = datetime(2026, 12, 6, 0, 0, 5, tzinfo=ZoneInfo("UTC"))
        with patch("custom_components.embymedia.coordinator.dt_util.now", return_value=local_now):
            await coordinator._async_update_data()

        assert coordinator.daily_watch_time == 0
        assert coordinator._last_reset_date == date(2026, 12, 6)

    @pytest.mark.asyncio
    async def test_rollover_uses_home_assistant_local_date(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """The day boundary follows the HA time zone, not the process zone."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times["user-355"] = 120.0
        coordinator._last_reset_date = date(2026, 12, 5)

        # 23:30 on 5 Dec in New York is still 5 Dec: no reset yet.
        new_york = ZoneInfo("America/New_York")
        before = datetime(2026, 12, 5, 23, 30, tzinfo=new_york)
        with patch("custom_components.embymedia.coordinator.dt_util.now", return_value=before):
            await coordinator._async_update_data()
        assert coordinator.daily_watch_time == 120

        # 00:10 on 6 Dec in New York resets, even though UTC is still 5 Dec.
        after = datetime(2026, 12, 6, 0, 10, tzinfo=new_york)
        with patch("custom_components.embymedia.coordinator.dt_util.now", return_value=after):
            await coordinator._async_update_data()
        assert coordinator.daily_watch_time == 0

    def test_rollover_helper_forces_listener_update_when_total_cleared(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Clearing a non-zero total notifies listeners so the sensor refreshes."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times["user-355"] = 600.0
        coordinator._last_reset_date = date(2026, 12, 5)

        now = datetime(2026, 12, 6, 0, 0, 1, tzinfo=dt_util.DEFAULT_TIME_ZONE)
        with (
            patch("custom_components.embymedia.coordinator.dt_util.now", return_value=now),
            patch.object(coordinator, "async_update_listeners") as notify,
        ):
            coordinator._roll_over_if_new_day()

        notify.assert_called_once()
        assert coordinator.daily_watch_time == 0

    def test_no_listener_update_when_same_day(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """No reset and no notification within the same local day."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times["user-355"] = 60.0
        today = date(2026, 12, 6)
        coordinator._last_reset_date = today

        now = datetime(2026, 12, 6, 12, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE)
        with (
            patch("custom_components.embymedia.coordinator.dt_util.now", return_value=now),
            patch.object(coordinator, "async_update_listeners") as notify,
        ):
            coordinator._roll_over_if_new_day()

        notify.assert_not_called()
        assert coordinator.daily_watch_time == 60
