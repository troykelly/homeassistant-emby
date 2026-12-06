"""Structural checks for issue forms: no stale fixed-list version dropdowns (issue #443).

The Integration Version and Emby Server Version fields must be free-text inputs
so that new releases (for example 0.9.10 or 4.10.x) can be reported without a
template change. The YAML is parsed with yaml.safe_load and asserted structurally.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
FORMS_DIR = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
VERSION_IDS = ("integration_version", "emby_version")


def _form_paths() -> list[Path]:
    return sorted(path for path in FORMS_DIR.glob("*.yml") if path.name != "config.yml")


def _load(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{path.name}: form must be a mapping"
    return cast(dict[str, object], loaded)


def _fields_with_id(path: Path, field_id: str) -> list[dict[str, object]]:
    body = cast(list[dict[str, object]], _load(path)["body"])
    return [item for item in body if item.get("id") == field_id]


def test_version_fields_exist_in_forms() -> None:
    found = 0
    for path in _form_paths():
        for field_id in VERSION_IDS:
            found += len(_fields_with_id(path, field_id))
    assert found >= 1, "expected at least one version field across the forms"


def test_no_version_field_is_a_fixed_dropdown() -> None:
    for path in _form_paths():
        for field_id in VERSION_IDS:
            for field in _fields_with_id(path, field_id):
                assert field["type"] == "input", (
                    f"{path.name}: {field_id} must be a text input, not {field['type']}"
                )
                attributes = cast(dict[str, object], field["attributes"])
                assert "options" not in attributes, (
                    f"{path.name}: {field_id} must not carry fixed options"
                )


def test_version_text_inputs_have_exact_version_placeholder() -> None:
    for path in _form_paths():
        for field_id in VERSION_IDS:
            for field in _fields_with_id(path, field_id):
                attributes = cast(dict[str, object], field["attributes"])
                placeholder = str(attributes.get("placeholder", ""))
                assert placeholder, f"{path.name}: {field_id} needs an exact-version placeholder"
