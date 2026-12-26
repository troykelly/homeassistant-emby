"""Verify native action metadata and translated library descriptions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from homeassistant.helpers.service import _SERVICES_SCHEMA
from homeassistant.util.yaml import load_yaml

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "embymedia"
VIEWS = [
    "libraries",
    "children",
    "genres",
    "recent",
    "continue_watching",
    "continue_listening",
    "recommendations",
    "artists",
]
MODES = ["start", "resume", "chapter"]
FIELDS = {
    "library_query": {
        "device_id",
        "view",
        "library_id",
        "parent_id",
        "genre_id",
        "offset",
        "limit",
    },
    "library_item": {"device_id", "library_id", "item_id"},
    "play_audiobook": {
        "device_id",
        "library_id",
        "item_id",
        "player_entity_id",
        "mode",
        "chapter_index",
    },
}
LOCALES = ["de", "en", "en-AU", "es", "fr", "it", "nl", "pt", "ru", "zh-Hans"]


def test_library_action_selectors() -> None:
    """Use a required Emby server device field, not an unsupported target filter."""
    actions = load_yaml(str(COMPONENT / "services.yaml"))
    _SERVICES_SCHEMA(actions)
    for name, fields in FIELDS.items():
        assert "target" not in actions[name]
        assert actions[name]["fields"].keys() == fields
        device = actions[name]["fields"]["device_id"]
        assert device["required"] is True
        assert device["selector"] == {
            "device": {"filter": {"integration": "embymedia", "model": "Emby Server"}}
        }
    query = actions["library_query"]["fields"]
    assert query["view"]["selector"]["select"]["options"] == VIEWS
    for key, default, minimum, maximum in [("offset", 0, 0, 100000), ("limit", 25, 1, 50)]:
        assert query[key]["default"] == default
        assert query[key]["selector"]["number"] == {
            "mode": "box",
            "min": minimum,
            "max": maximum,
            "step": 1,
        }
    assert {key for key, field in query.items() if field.get("required")} == {"device_id", "view"}
    assert all(field["required"] for field in actions["library_item"]["fields"].values())
    play = actions["play_audiobook"]["fields"]
    assert {key for key, field in play.items() if field.get("required")} == play.keys() - {
        "chapter_index"
    }
    assert play["player_entity_id"]["selector"] == {
        "entity": {"filter": {"integration": "embymedia", "domain": "media_player"}}
    }
    assert play["mode"]["selector"]["select"]["options"] == MODES
    assert play["chapter_index"]["selector"]["number"]["min"] == 0


@pytest.mark.parametrize(
    "filename", ["strings.json", *(f"translations/{locale}.json" for locale in LOCALES)]
)
def test_library_action_translations(filename: str) -> None:
    """Every description and selector option has a localized label."""
    catalog = json.loads((COMPONENT / filename).read_text())
    base = json.loads((COMPONENT / "strings.json").read_text())
    actions = load_yaml(str(COMPONENT / "services.yaml"))
    for name, fields in FIELDS.items():
        service = catalog["services"][name]
        assert service["fields"].keys() == fields
        for entry in (service, *service["fields"].values()):
            assert all(
                isinstance(entry[key], str) and entry[key].strip()
                for key in ("name", "description")
            )
        if filename in {"strings.json", "translations/en.json"}:
            action = actions[name]
            assert all(service[key] == action[key] for key in ("name", "description"))
            for field in fields:
                assert all(
                    service["fields"][field][key] == action["fields"][field][key]
                    for key in ("name", "description")
                )
        elif filename != "translations/en-AU.json":
            assert service["description"] != base["services"][name]["description"]
    for name, field, options in [
        ("library_query", "view", VIEWS),
        ("play_audiobook", "mode", MODES),
    ]:
        key = actions[name]["fields"][field]["selector"]["select"]["translation_key"]
        labels = catalog["selector"][key]["options"]
        assert labels.keys() == set(options)
        assert all(isinstance(label, str) and label.strip() for label in labels.values())
