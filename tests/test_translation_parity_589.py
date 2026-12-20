"""Check native settings labels and full translation key parity (#589)."""

from __future__ import annotations

import json
from pathlib import Path
from string import Formatter

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from custom_components.embymedia.config_flow import EmbyConfigFlow
from custom_components.embymedia.const import (
    DEFAULT_DISCOVERY_SCAN_INTERVAL,
    DEFAULT_LIBRARY_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SERVER_SCAN_INTERVAL,
    DEFAULT_WEBSOCKET_INTERVAL,
    DOMAIN,
    MAX_LIBRARY_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
    MAX_SERVER_SCAN_INTERVAL,
    MAX_WEBSOCKET_INTERVAL,
    MIN_LIBRARY_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MIN_SERVER_SCAN_INTERVAL,
    MIN_WEBSOCKET_INTERVAL,
)
from custom_components.embymedia.playback_tracks import async_track_labels

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
CATALOGS = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda path: path.stem)
def test_common_catalog_is_flat(catalog: Path) -> None:
    """Hassfest's common schema accepts string values, not nested dictionaries."""
    common = json.loads(catalog.read_text(encoding="utf-8"))["common"]
    assert all(isinstance(value, str) for value in common.values())


@pytest.mark.parametrize("catalog", CATALOGS[1:], ids=lambda path: path.stem)
async def test_playback_labels_from_native_flat_catalog(hass: HomeAssistant, catalog: Path) -> None:
    """Verify the production HA translation lookup reads each flat key verbatim."""
    hass.config.language = catalog.stem
    common = json.loads(catalog.read_text(encoding="utf-8"))["common"]
    expected = {
        key.removeprefix("playback_tracks_"): value
        for key, value in common.items()
        if key.startswith("playback_tracks_")
    }
    assert len(expected) == 8
    assert await async_track_labels(hass) == expected


def _flatten(catalog: dict[str, object], prefix: str = "") -> dict[str, str]:
    """Return leaf keys and require nonempty text."""
    fields = {}
    for key, value in catalog.items():
        full_key = f"{prefix}{key}"
        if isinstance(value, dict):
            fields.update(_flatten(value, f"{full_key}."))
        else:
            assert isinstance(value, str) and value.strip(), full_key
            fields[full_key] = value
    return fields


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda path: path.stem)
def test_complete_catalog_parity(catalog: Path) -> None:
    """All labels, descriptions and placeholder fields match the base catalog."""
    base = _flatten(json.loads(CATALOGS[0].read_text(encoding="utf-8")))
    actual = _flatten(json.loads(catalog.read_text(encoding="utf-8")))
    assert actual.keys() == base.keys()
    if catalog.stem in {"en", "en-AU"}:
        assert actual == base
    formatter = Formatter()
    for key, text in actual.items():
        assert {field for _, field, _, _ in formatter.parse(text) if field is not None} == {
            field for _, field, _, _ in formatter.parse(base[key]) if field is not None
        }, key


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda path: path.stem)
def test_interval_labels_have_units_and_actual_ranges(catalog: Path) -> None:
    """Every interval carries the real bounds and default, not a raw key or English leak."""
    options = json.loads(catalog.read_text(encoding="utf-8"))["options"]["step"]["general"]
    unit = {
        "strings": "seconds",
        "en": "seconds",
        "en-AU": "seconds",
        "de": "Sekunden",
        "es": "segundos",
        "fr": "secondes",
        "it": "secondi",
        "nl": "seconden",
        "pt": "segundos",
        "ru": "секундах",
        "zh-Hans": "秒",
    }[catalog.stem]
    for key, minimum, maximum, default in [
        ("scan_interval", MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        (
            "discovery_scan_interval",
            300,
            3600,
            DEFAULT_DISCOVERY_SCAN_INTERVAL,
        ),
        (
            "library_scan_interval",
            MIN_LIBRARY_SCAN_INTERVAL,
            MAX_LIBRARY_SCAN_INTERVAL,
            DEFAULT_LIBRARY_SCAN_INTERVAL,
        ),
        (
            "server_scan_interval",
            MIN_SERVER_SCAN_INTERVAL,
            MAX_SERVER_SCAN_INTERVAL,
            DEFAULT_SERVER_SCAN_INTERVAL,
        ),
    ]:
        assert unit in options["data"][key]
        description = options["data_description"][key]
        for value in (minimum, maximum, default):
            assert str(value) in description

    ws = options["data_description"]["websocket_interval"]
    ms_unit = {"zh-Hans": "毫秒", "ru": "мс"}.get(catalog.stem, "ms")
    assert ms_unit in options["data"]["websocket_interval"]
    for value in (MIN_WEBSOCKET_INTERVAL, MAX_WEBSOCKET_INTERVAL, DEFAULT_WEBSOCKET_INTERVAL):
        assert str(value) in ws


@pytest.mark.parametrize("catalog", CATALOGS, ids=lambda path: path.stem)
def test_interval_labels_are_compact_and_localized(catalog: Path) -> None:
    """Guard against long float labels wrapping over values on narrow native dialogs."""
    options = json.loads(catalog.read_text(encoding="utf-8"))["options"]["step"]["general"]
    english = json.loads(CATALOGS[0].read_text(encoding="utf-8"))["options"]["step"]["general"]
    for key, label in options["data"].items():
        if "interval" not in key:
            continue
        assert len(label) <= 45, (catalog.stem, key, label)
        if catalog.stem not in {"strings", "en", "en-AU"}:
            assert label != english["data"][key]
            assert options["data_description"][key] != english["data_description"][key]
    if catalog.stem == "de":
        assert options["data"]["discovery_scan_interval"] == "Erkennungsintervall (Sekunden)"


@pytest.mark.parametrize("language", ["de", "en", "xx"])
async def test_initial_profile_choice_uses_native_translated_label(
    hass: HomeAssistant, language: str
) -> None:
    """Keep the stable no-user value and user names while explaining browsing off."""
    hass.config.language = language
    flow = EmbyConfigFlow()
    flow.hass = hass
    flow._users = [{"Id": "user", "Name": "No browsing profile"}]
    result = await flow.async_step_user_select()
    schema = result["data_schema"]
    assert schema is not None
    [validator] = schema.schema.values()
    assert isinstance(validator, vol.In)
    assert validator.container == {
        "__none__": "Kein Profil zum Durchsuchen" if language == "de" else "No browsing profile",
        "user": "No browsing profile",
    }
    assert schema({}) == {"user_id": "__none__"}
    assert schema({"user_id": "user"}) == {"user_id": "user"}


@pytest.mark.parametrize("language", ["en", "de"])
async def test_runtime_options_and_profile_discovery_scope(
    hass: HomeAssistant, language: str
) -> None:
    """The native forms read the corrected copy from the current locale."""
    options = await async_get_translations(hass, language, "options", {DOMAIN})
    prefix = f"component.{DOMAIN}.options.step.general."
    description = options[f"{prefix}data_description.enable_discovery_sensors"]
    if language == "en":
        for phrase in (
            "selected Emby profile",
            "all Emby users",
            "does not enable media browsing",
            "which sensors are available",
        ):
            assert phrase in description
    else:
        for phrase in ("alle Emby-Benutzer", "Mediennavigation", "Profil"):
            assert phrase in description
    config = await async_get_translations(hass, language, "config", {DOMAIN})
    for step in ("user_select", "reconfigure_profile"):
        text = config[f"component.{DOMAIN}.config.step.{step}.data_description.user_id"]
        assert ("all Emby users" if language == "en" else "alle Emby-Benutzer") in text
