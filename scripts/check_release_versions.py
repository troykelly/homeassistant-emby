#!/usr/bin/env python3
"""Fail when declared release versions disagree (issue #359).

Compares three values that must describe the same release:

* ``pyproject.toml`` ``[project] version``
* ``custom_components/embymedia/manifest.json`` ``version``
* the latest released ``## [X.Y.Z]`` heading in ``CHANGELOG.md``
  (``## [Unreleased]`` is skipped).

Usage: ``python scripts/check_release_versions.py [REPO_ROOT]``.
Exit status is 0 when all three agree and 1 otherwise.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

_CHANGELOG_HEADING = re.compile(r"^## \[(?!Unreleased\])([^\]]+)\]", re.MULTILINE)


def _pyproject_version(root: Path) -> str:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    if not isinstance(version, str):
        msg = "pyproject.toml [project] version is not a string"
        raise TypeError(msg)
    return version


def _manifest_version(root: Path) -> str:
    manifest = root / "custom_components" / "embymedia" / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    version = data["version"]
    if not isinstance(version, str):
        msg = "manifest.json version is not a string"
        raise TypeError(msg)
    return version


def _changelog_version(root: Path) -> str | None:
    match = _CHANGELOG_HEADING.search((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    return match.group(1) if match else None


def check_release_versions(root: Path) -> list[str]:
    """Return a list of human-readable problems; an empty list means agreement."""
    pyproject = _pyproject_version(root)
    manifest = _manifest_version(root)
    changelog = _changelog_version(root)

    problems: list[str] = []
    if pyproject != manifest:
        problems.append(
            f"pyproject.toml version {pyproject!r} != manifest.json version {manifest!r}"
        )
    if changelog is None:
        problems.append("CHANGELOG.md has no released version heading")
    elif changelog != pyproject:
        problems.append(
            f"pyproject.toml version {pyproject!r} != latest CHANGELOG release {changelog!r}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path(__file__).resolve().parent.parent
    problems = check_release_versions(root)
    for problem in problems:
        print(f"release version mismatch: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("release versions agree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
