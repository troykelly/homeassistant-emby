"""Release metadata agreement check (issue #359).

The declared release version in pyproject.toml, the integration manifest and
the latest released CHANGELOG heading must agree. These tests drive the check
script in scripts/check_release_versions.py, which is also run by the existing
pytest step in .github/workflows/test.yml.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_release_versions.py"


def _load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_versions", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_repo(root: Path, pyproject: str, manifest: str, changelog: str) -> Path:
    (root / "custom_components" / "embymedia").mkdir(parents=True)
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (root / "custom_components" / "embymedia" / "manifest.json").write_text(
        manifest, encoding="utf-8"
    )
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return root


_CHANGELOG = """# Changelog

## [Unreleased]

## [0.9.3] - 2026-12-06

### Fixed
- Something.

## [0.9.2] - 2026-12-05
"""


def _pyproject(version: str) -> str:
    return f'[project]\nname = "homeassistant-emby"\nversion = "{version}"\n'


def _manifest(version: str) -> str:
    return f'{{\n  "domain": "embymedia",\n  "version": "{version}"\n}}\n'


def test_mismatched_pyproject_version_fails(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_repo(tmp_path, _pyproject("0.4.1"), _manifest("0.9.3"), _CHANGELOG)
    problems = checker.check_release_versions(root)
    assert problems, "pyproject 0.4.1 vs manifest 0.9.3 must be reported"
    assert checker.main([str(root)]) == 1


def test_mismatched_changelog_heading_fails(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_repo(
        tmp_path,
        _pyproject("0.9.2"),
        _manifest("0.9.3"),
        _CHANGELOG,
    )
    problems = checker.check_release_versions(root)
    assert any("CHANGELOG" in p for p in problems)
    assert checker.main([str(root)]) == 1


def test_manifest_disagreeing_with_pyproject_fails(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_repo(tmp_path, _pyproject("0.9.3"), _manifest("0.9.2"), _CHANGELOG)
    assert checker.check_release_versions(root)


def test_all_three_agreeing_passes(tmp_path: Path) -> None:
    checker = _load_checker()
    root = _write_repo(tmp_path, _pyproject("0.9.3"), _manifest("0.9.3"), _CHANGELOG)
    assert checker.check_release_versions(root) == []
    assert checker.main([str(root)]) == 0


def test_changelog_latest_release_skips_unreleased(tmp_path: Path) -> None:
    checker = _load_checker()
    changelog = "## [Unreleased]\n\n## [1.2.3] - 2026-01-01\n"
    root = _write_repo(tmp_path, _pyproject("1.2.3"), _manifest("1.2.3"), changelog)
    assert checker.check_release_versions(root) == []


def test_repository_release_metadata_agrees() -> None:
    checker = _load_checker()
    assert checker.check_release_versions(REPO_ROOT) == []
