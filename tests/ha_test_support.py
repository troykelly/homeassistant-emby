"""Use the test helpers supplied by the installed Home Assistant pytest plugin."""

from __future__ import annotations

from importlib.util import find_spec

if find_spec("pytest_homeassistant") is not None:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        MockEntityPlatform,
        MockUser,
        async_capture_events,
        async_fire_time_changed,
        async_fire_time_changed_exact,
    )
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockEntityPlatform,
        MockUser,
        async_capture_events,
        async_fire_time_changed,
        async_fire_time_changed_exact,
    )

__all__ = [
    "MockConfigEntry",
    "MockEntityPlatform",
    "MockUser",
    "async_capture_events",
    "async_fire_time_changed",
    "async_fire_time_changed_exact",
]
