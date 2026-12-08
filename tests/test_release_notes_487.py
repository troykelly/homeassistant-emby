"""Release notes must publish supported versions and known issues (issue #487).

The release workflow runs scripts/check_release_notes.py for the tag being
published. The check fails when the matching CHANGELOG.md release section lacks
a non-empty "Supported versions" or "Known issues" subsection, or when a listed
Emby Server version is not marked as tested or not tested.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_release_notes.py"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"


def _load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_notes", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_COMPLETE_SECTION = """## [1.0.0] - 2026-12-06

### Supported versions
- Home Assistant Core 2025.x: tested.
- Emby Server 4.10.2.0: tested.
- Emby Server 4.11 previews (beta-only): not tested.

### Known issues
- Ignored devices do not apply to remote control. Open in #999.

### Fixed
- Something.
"""


def _write_changelog(root: Path, body: str) -> Path:
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n" + body + "\n## [0.9.0] - 2026-01-01\n",
        encoding="utf-8",
    )
    return root


def test_missing_section_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = "## [1.0.0] - 2026-12-06\n\n### Fixed\n- Something.\n"
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("Supported versions" in p for p in problems)
    assert any("Known issues" in p for p in problems)
    assert checker.main(["1.0.0", str(root)]) == 1


def test_empty_known_issues_section_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Ignored devices do not apply to remote control. Open in #999.\n", ""
    )
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("Known issues" in p and "empty" in p for p in problems)


def test_emby_version_without_tested_marker_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace("Emby Server 4.10.2.0: tested.", "Emby Server 4.10.2.0.")
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("4.10.2.0" in p for p in problems)


def test_missing_home_assistant_test_disclosure_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace("- Home Assistant Core 2025.x: tested.", "")
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("Home Assistant" in problem for problem in problems)
    assert checker.check_release_notes(REPO_ROOT, "0.9.14") == []


def test_home_assistant_name_without_version_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "Home Assistant Core 2025.x: tested.", "Home Assistant: tested."
    )
    root = _write_changelog(tmp_path, body)
    assert any("Home Assistant" in p for p in checker.check_release_notes(root, "1.0.0"))


def test_home_assistant_version_without_test_status_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "Home Assistant Core 2025.x: tested.", "Home Assistant Core 2025.11.3."
    )
    root = _write_changelog(tmp_path, body)
    assert any("Home Assistant" in p for p in checker.check_release_notes(root, "1.0.0"))


def test_beta_emby_without_beta_limit_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(" (beta-only): not tested", ": not tested")
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("beta" in problem.lower() for problem in problems)


def test_numbered_preview_without_beta_limit_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.11 previews (beta-only): not tested.",
        "- Emby Server 4.11.0.22: not tested.",
    )
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("4.11.0.22" in problem and "beta-only" in problem for problem in problems)


def test_410_numbered_preview_without_beta_limit_is_reported(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.11 previews (beta-only): not tested.",
        "- Emby Server 4.10.0.31: not tested.",
    )
    root = _write_changelog(tmp_path, body)
    problems = checker.check_release_notes(root, "1.0.0")
    assert any("4.10.0.31" in problem and "beta-only" in problem for problem in problems)


@pytest.mark.parametrize("build", [1, 15, 31])
def test_410_inventory_preview_requires_limit(tmp_path: Path, build: int) -> None:
    checker = _load_checker()
    version = f"4.10.0.{build}"
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.11 previews (beta-only): not tested.",
        f"- Emby Server {version}: not tested.",
    )
    root = _write_changelog(tmp_path, body)
    assert any(
        version in problem and "preview-only" in problem
        for problem in checker.check_release_notes(root, "1.0.0")
    )


def test_410_stable_40_needs_no_preview_limit(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.11 previews (beta-only): not tested.",
        "- Emby Server 4.10.0.40: not tested.",
    )
    root = _write_changelog(tmp_path, body)
    assert checker.check_release_notes(root, "1.0.0") == []


def test_numbered_preview_with_beta_limit_passes(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.11 previews (beta-only): not tested.",
        "- Emby Server 4.11.0.22 (preview-only): not tested.",
    )
    root = _write_changelog(tmp_path, body)
    assert checker.check_release_notes(root, "1.0.0") == []


def test_untested_stable_emby_version_needs_no_preview_limit(tmp_path: Path) -> None:
    checker = _load_checker()
    body = _COMPLETE_SECTION.replace(
        "- Emby Server 4.10.2.0: tested.", "- Emby Server 4.10.2.0: not tested."
    )
    root = _write_changelog(tmp_path, body)
    assert checker.check_release_notes(root, "1.0.0") == []


def test_section_for_other_version_does_not_satisfy_release(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_changelog(tmp_path, _COMPLETE_SECTION.replace("1.0.0", "0.9.5"))
    problems = checker.check_release_notes(root, "1.0.0")
    assert problems, "a complete section for another version must not pass"


def test_complete_section_passes(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_changelog(tmp_path, _COMPLETE_SECTION)
    assert checker.check_release_notes(root, "1.0.0") == []
    assert checker.main(["1.0.0", str(root)]) == 0


def test_tag_prefix_is_stripped(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_changelog(tmp_path, _COMPLETE_SECTION)
    assert checker.check_release_notes(root, "v1.0.0") == []


def test_release_workflow_runs_check_before_upload() -> None:
    loaded = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    steps = loaded["jobs"]["release"]["steps"]
    names = [str(s.get("name", "")) for s in steps]
    assert "Check release notes" in names
    check_index = names.index("Check release notes")
    upload_index = names.index("Upload release asset")
    assert check_index < upload_index
    run = steps[check_index]["run"]
    assert "scripts/check_release_notes.py" in run
    assert "github.event.release.tag_name" in run
