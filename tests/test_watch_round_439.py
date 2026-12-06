"""Tests for issue #439: round watch-time presentation and listener-level idle reset.

1. Presented watch seconds were truncated with int(). Ten 1.1 s samples sum to
   10.999999999999998 s, which presented as 10 instead of 11.
2. The idle midnight reset must reach the real watch-time sensor entity through
   the coordinator listener path, not only the coordinator internals (#355).
"""

from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant

from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.sensor import (
    EmbyUserWatchStatisticsSensor,
    EmbyWatchStatisticsSensor,
)

TICKS_PER_1_1_S = 11_000_000  # 1.1 seconds in Emby ticks
USER_ID = "user-439"


def _create_task_side_effect(coro: object, *args: object, **kwargs: object) -> MagicMock:
    """Close coroutines handed to async_create_task to avoid warnings."""
    close = getattr(coro, "close", None)
    if callable(close):
        close()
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
    entry.entry_id = "test_entry_id_439"
    entry.data = {}
    entry.options = {}
    return entry


def _coordinator(hass: MagicMock, client: MagicMock, entry: MagicMock) -> EmbyDataUpdateCoordinator:
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="test-server-439",
        server_name="Test Server",
        config_entry=entry,
    )


def _progress(position_ticks: int) -> dict[str, object]:
    return {
        "PlaySessionId": "session-439",
        "UserId": USER_ID,
        "PositionTicks": position_ticks,
        "ItemId": "item-439",
    }


def _play_ten_samples_of_one_point_one_seconds(coordinator: EmbyDataUpdateCoordinator) -> None:
    position = 0
    coordinator._track_playback_progress(_progress(position))  # baseline
    for _ in range(10):
        position += TICKS_PER_1_1_S
        coordinator._track_playback_progress(_progress(position))


class TestWatchTimePresentationRounding:
    """Presented whole seconds truncate after absorbing sub-microsecond float error."""

    def test_ten_one_point_one_second_samples_present_as_eleven(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Ten 1.1 s samples total 11 s; the presented value must not truncate to 10."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        _play_ten_samples_of_one_point_one_seconds(coordinator)

        assert coordinator.get_user_watch_time(USER_ID) == 11
        assert coordinator.daily_watch_time == 11
        assert coordinator.user_watch_times == {USER_ID: 11}

    def test_sensor_seconds_attribute_uses_rounded_presentation(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """The daily and per-user seconds attributes present the rounded total."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        _play_ten_samples_of_one_point_one_seconds(coordinator)

        daily = EmbyWatchStatisticsSensor(coordinator)
        user = EmbyUserWatchStatisticsSensor(coordinator, USER_ID, "Tester")

        assert daily.extra_state_attributes["daily_watch_time_seconds"] == 11
        assert user.extra_state_attributes["daily_watch_time_seconds"] == 11

    def test_fraction_below_half_rounds_down(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A 10.4 s total presents as 10 s; it truncates after absorbing sub-microsecond float error."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times[USER_ID] = 10.4

        assert coordinator.get_user_watch_time(USER_ID) == 10
        assert coordinator.daily_watch_time == 10


class TestIdleMidnightResetThroughSensor:
    """Listener-level: an idle refresh past local midnight resets the real sensor."""

    @pytest.mark.asyncio
    async def test_idle_refresh_past_midnight_resets_sensor_and_notifies_it(
        self,
        mock_hass: MagicMock,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A registered watch-time sensor is notified and reads zero after an idle refresh."""
        coordinator = _coordinator(mock_hass, mock_client, mock_config_entry)
        coordinator._user_watch_times[USER_ID] = 3600.0
        coordinator._last_reset_date = date(2026, 12, 5)

        daily = EmbyWatchStatisticsSensor(coordinator)
        user = EmbyUserWatchStatisticsSensor(coordinator, USER_ID, "Tester")
        assert daily.native_value == 60
        assert user.native_value == 60

        daily_write = MagicMock()
        user_write = MagicMock()
        daily._handle_coordinator_update = MagicMock(side_effect=lambda: daily_write())  # type: ignore[method-assign]
        user._handle_coordinator_update = MagicMock(side_effect=lambda: user_write())  # type: ignore[method-assign]
        unsub_daily = coordinator.async_add_listener(daily._handle_coordinator_update)
        unsub_user = coordinator.async_add_listener(user._handle_coordinator_update)

        local_now = datetime(2026, 12, 6, 0, 0, 5, tzinfo=ZoneInfo("UTC"))
        with patch("custom_components.embymedia.coordinator.dt_util.now", return_value=local_now):
            await coordinator._async_update_data()

        daily_write.assert_called_once()
        user_write.assert_called_once()
        assert daily.native_value == 0
        assert user.native_value == 0
        assert daily.extra_state_attributes["daily_watch_time_seconds"] == 0
        assert user.extra_state_attributes["daily_watch_time_seconds"] == 0
        assert coordinator._last_reset_date == date(2026, 12, 6)

        unsub_daily()
        unsub_user()
