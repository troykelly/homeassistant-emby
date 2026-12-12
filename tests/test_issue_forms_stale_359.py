"""Structural checks for issue forms and the stale workflow (issue #359).

The YAML is parsed with yaml.safe_load and asserted structurally: the Home
Assistant version fields must accept free-text exact versions (so current and
prerelease versions such as 2026.12.0b1 work without choosing Other), and the
stale workflow must keep its announced interval and exempt triaged Backlog work.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
FORMS_DIR = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
STALE = REPO_ROOT / ".github" / "workflows" / "stale.yml"
LABELS = REPO_ROOT / ".github" / "labels.yml"

HA_VERSION_FORMS = (
    "1_bug_report.yml",
    "3_connection_issue.yml",
    "4_help_question.yml",
    "5_compatibility_issue.yml",
)


def _load(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[str, object], loaded)


def _stale_step() -> dict[str, object]:
    jobs = cast(dict[str, dict[str, object]], _load(STALE)["jobs"])
    steps = cast(list[dict[str, object]], jobs["stale"]["steps"])
    return steps[0]


def _ha_version_field(form: str) -> dict[str, object]:
    body = cast(list[dict[str, object]], _load(FORMS_DIR / form)["body"])
    matches = [item for item in body if item.get("id") == "ha_version"]
    assert len(matches) == 1, f"{form}: expected one ha_version field"
    return matches[0]


def test_ha_version_forms_are_exact_version_text_fields() -> None:
    for form in HA_VERSION_FORMS:
        field = _ha_version_field(form)
        assert field["type"] == "input", f"{form}: ha_version must be a text input"
        attributes = cast(dict[str, object], field["attributes"])
        assert "options" not in attributes, f"{form}: no fixed dropdown options"
        assert "Other" not in str(attributes.get("description", ""))


def test_ha_version_text_accepts_prerelease_and_current_versions() -> None:
    attributes = cast(dict[str, object], _ha_version_field("1_bug_report.yml")["attributes"])
    placeholder = str(attributes.get("placeholder", ""))
    assert placeholder, "bug report ha_version needs a placeholder showing the exact format"
    assert "2026." in placeholder


def test_bug_report_ha_version_remains_required() -> None:
    validations = cast(dict[str, object], _ha_version_field("1_bug_report.yml")["validations"])
    assert validations == {"required": True}


def test_stale_interval_is_stated_in_message() -> None:
    with_block = cast(dict[str, object], _stale_step()["with"])
    days_before_close = with_block["days-before-close"]
    message = str(with_block["stale-issue-message"])
    assert f"closed in {days_before_close} days" in message


def test_stale_exempts_backlog_and_confirmed_work() -> None:
    with_block = cast(dict[str, object], _stale_step()["with"])
    exempt = str(with_block["exempt-issue-labels"]).split(",")
    names = {label.strip() for label in exempt if label.strip()}
    assert "Backlog" in names
    assert "confirmed" in names


def test_backlog_label_is_defined() -> None:
    assert '- name: "Backlog"' in LABELS.read_text(encoding="utf-8")
