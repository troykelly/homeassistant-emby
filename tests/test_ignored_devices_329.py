"""Regression tests for issue #329: the Ignored devices option must hide devices."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import CONF_IGNORED_DEVICES, DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


def _session(session_id: str, device_id: str, device_name: str) -> dict[str, object]:
    return {
        "Id": session_id,
        "Client": "Emby Theater",
        "DeviceId": device_id,
        "DeviceName": device_name,
        "SupportsRemoteControl": True,
    }


@pytest.mark.asyncio
async def test_ignored_devices_two_comma_separated_names_with_spaces_are_hidden(
    hass: HomeAssistant,
) -> None:
    """Reproduce #329: 'Living Room TV, Kitchen Fire' must hide both devices."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: "Living Room TV, Kitchen Fire"},
        unique_id="server-329",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[
            _session("s1", "dev-living", "Living Room TV"),
            _session("s2", "dev-kitchen", "Kitchen Fire"),
            _session("s3", "dev-den", "Den TV"),
        ]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" not in data
    assert "dev-kitchen" not in data
    assert "dev-den" in data


@pytest.mark.asyncio
async def test_ignored_devices_match_is_case_insensitive(hass: HomeAssistant) -> None:
    """Device-name matching ignores case so 'living room tv' still hides the device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: "living room tv"},
        unique_id="server-329b",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[_session("s1", "dev-living", "Living Room TV")]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329b",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" not in data


@pytest.mark.asyncio
async def test_empty_ignored_devices_hides_nothing(hass: HomeAssistant) -> None:
    """With the default empty option, every remote-controllable device is kept."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: ""},
        unique_id="server-329c",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[_session("s1", "dev-living", "Living Room TV")]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329c",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" in data


def _coordinator_for(
    hass: HomeAssistant, options: dict[str, str], unique_id: str
) -> tuple[EmbyDataUpdateCoordinator, MagicMock]:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: options},
        unique_id=unique_id,
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[
            _session("s1", "dev-living", "Living Room TV"),
            _session("s2", "dev-kitchen", "Kitchen Fire"),
            _session("s3", "dev-den", "Den TV"),
        ]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id=unique_id,
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )
    return coordinator, client


@pytest.mark.asyncio
async def test_websocket_sessions_push_skips_ignored_devices(hass: HomeAssistant) -> None:
    """WebSocket Sessions frames must honour the Ignored devices option (#329)."""
    coordinator, _client = _coordinator_for(hass, "Living Room TV, Kitchen Fire", "srv-push")

    # Drive the real WebSocket push handler with a Sessions frame.
    coordinator._process_sessions_data(
        [
            _session("s1", "dev-living", "Living Room TV"),
            _session("s2", "dev-kitchen", "Kitchen Fire"),
            _session("s3", "dev-den", "Den TV"),
        ]  # type: ignore[list-item]
    )

    assert coordinator.data is not None
    assert "dev-living" not in coordinator.data
    assert "dev-kitchen" not in coordinator.data
    assert "dev-den" in coordinator.data


@pytest.mark.asyncio
async def test_ignored_device_stays_absent_after_push_then_poll(hass: HomeAssistant) -> None:
    """A push followed by a REST poll must both keep ignored devices hidden (#329)."""
    coordinator, _client = _coordinator_for(hass, "Living Room TV", "srv-both")

    coordinator._process_sessions_data(
        [
            _session("s1", "dev-living", "Living Room TV"),
            _session("s3", "dev-den", "Den TV"),
        ]  # type: ignore[list-item]
    )
    assert coordinator.data is not None
    assert "dev-living" not in coordinator.data

    polled = await coordinator._async_update_data()

    assert "dev-living" not in polled
    assert "dev-den" in polled


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [",", "", "   ", " , , "])
async def test_degenerate_ignored_value_hides_nothing(hass: HomeAssistant, value: str) -> None:
    """A comma-only, empty, or whitespace-only option hides no device (#329)."""
    coordinator, _client = _coordinator_for(hass, value, f"srv-deg-{len(value)}")

    data = await coordinator._async_update_data()

    assert "dev-living" in data
    assert "dev-kitchen" in data
    assert "dev-den" in data


@pytest.mark.asyncio
async def test_config_entry_without_options_mapping_hides_nothing(hass: HomeAssistant) -> None:
    """A coordinator whose config entry has no options mapping ignores nothing (#329).

    The push path must not raise, and every remote-controllable device is kept.
    """
    from types import SimpleNamespace

    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329-noopts",
        server_name="Test Server",
        config_entry=SimpleNamespace(),  # type: ignore[arg-type]
    )

    assert coordinator.ignored_devices == frozenset()
    coordinator._process_sessions_data(
        [
            _session("s1", "dev-living", "Living Room TV"),
            _session("s2", "dev-den", "Den TV"),
        ]  # type: ignore[list-item]
    )

    assert coordinator.data is not None
    assert "dev-living" in coordinator.data
    assert "dev-den" in coordinator.data


@pytest.mark.asyncio
async def test_real_entry_ignored_devices_unchanged(hass: HomeAssistant) -> None:
    """With a real entry the parsed set is unchanged: trimmed, lowercased, empties dropped."""
    coordinator, _client = _coordinator_for(hass, " Living Room TV ,, Den TV ", "srv-real")

    assert coordinator.ignored_devices == frozenset({"living room tv", "den tv"})


def _playing_session(
    session_id: str, device_id: str, device_name: str, user_id: str
) -> dict[str, object]:
    return {
        "Id": session_id,
        "Client": "Emby Theater",
        "DeviceId": device_id,
        "DeviceName": device_name,
        "SupportsRemoteControl": True,
        "UserId": user_id,
        "UserName": "viewer",
        "PlaySessionId": f"play-{device_id}",
        "NowPlayingItem": {
            "Id": "item-1",
            "Name": "Film",
            "Type": "Movie",
            "RunTimeTicks": 72_000_000_000,
        },
        "PlayState": {"PositionTicks": 30_000_000, "IsPaused": False},
    }


def test_websocket_push_does_not_track_watch_time_for_ignored_device(
    hass: HomeAssistant,
) -> None:
    """An ignored device pushed over WebSocket must not accrue watch time (#329).

    Watch-time tracking must match the poll path: ignored devices produce no
    playback tracking, while a kept device still does.
    """
    coordinator, _client = _coordinator_for(hass, "Living Room TV", "srv-watch")

    def _frame(position_ticks: int) -> list[object]:
        frames = [
            _playing_session("s1", "dev-living", "Living Room TV", "user-a"),
            _playing_session("s2", "dev-den", "Den TV", "user-b"),
        ]
        for frame in frames:
            assert isinstance(frame, dict)
            frame["PlayState"] = {"PositionTicks": position_ticks, "IsPaused": False}
        return frames

    # Baseline frame records a position; the second frame advances it.
    coordinator._process_sessions_data(_frame(30_000_000))  # type: ignore[arg-type]
    coordinator._process_sessions_data(_frame(120_000_000))  # type: ignore[arg-type]

    assert "user-a" not in coordinator._user_watch_times
    assert coordinator._user_watch_times.get("user-b", 0.0) > 0
