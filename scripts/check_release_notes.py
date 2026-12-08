#!/usr/bin/env python3
"""Fail when a release's CHANGELOG section lacks supported versions or known issues (issue #487).

The ``## [X.Y.Z]`` section of CHANGELOG.md for the published release must contain:

* a non-empty ``### Supported versions`` subsection. It must disclose a Home
  Assistant version and mark every named ``Emby Server`` version ``tested`` or
  ``not tested``. A beta/preview version marked ``not tested`` must be explicitly
  identified as beta-only or preview-only.
* a non-empty ``### Known issues`` subsection.

Usage: ``python scripts/check_release_notes.py VERSION [REPO_ROOT]``.
A leading ``v`` on VERSION is ignored. Exit status is 0 when the section is
complete and 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_HEADING = re.compile(r"^## \[([^\]]+)\]", re.MULTILINE)
_SUBHEADING = re.compile(r"^### (.+?)\s*$", re.MULTILINE)
_EMBY_VERSION_LINE = re.compile(r"Emby Server\s+\d")
_BETA_MARKER = re.compile(r"\b(?:beta|previews?)\b", re.IGNORECASE)
_EMBY_NUMBERED_VERSION = re.compile(r"\bEmby Server\s+(4\.10\.0|4\.11\.0)\.(\d+)\b", re.IGNORECASE)
# Issue #362 inventories these vendor preview builds; do not classify unknown builds.
_KNOWN_PREVIEW_BUILDS = {
    "4.10.0": range(1, 32),
    "4.11.0": {1, *range(3, 14), *range(18, 23)},
}
_PREVIEW_LIMIT = re.compile(r"\b(?:beta-only|preview-only)\b", re.IGNORECASE)
_HA_VERSION = re.compile(
    r"\bHome Assistant(?: Core)?\b[^\n]*?\b\d{4}\.(?:\d+(?:\.\d+|\.x)?|x)\b", re.IGNORECASE
)
_TESTED_MARKER = re.compile(r"\b(?:not tested|tested)\b", re.IGNORECASE)
_REQUIRED_SECTIONS = ("Supported versions", "Known issues")


def _release_body(changelog: str, version: str) -> str | None:
    headings = list(_HEADING.finditer(changelog))
    for index, heading in enumerate(headings):
        if heading.group(1) != version:
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(changelog)
        return changelog[heading.end() : end]
    return None


def _subsection(body: str, name: str) -> str | None:
    headings = list(_SUBHEADING.finditer(body))
    for index, heading in enumerate(headings):
        if heading.group(1).strip() != name:
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        return body[heading.end() : end]
    return None


def check_release_notes(root: Path, version: str) -> list[str]:
    """Return a list of human-readable problems; an empty list means the notes are complete."""
    wanted = version.removeprefix("v")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    body = _release_body(changelog, wanted)
    if body is None:
        return [f"CHANGELOG.md has no ## [{wanted}] release section"]

    problems: list[str] = []
    for name in _REQUIRED_SECTIONS:
        section = _subsection(body, name)
        if section is None:
            problems.append(f"release {wanted} is missing the {name} section")
        elif not section.strip():
            problems.append(f"release {wanted} has an empty {name} section")

    supported = _subsection(body, "Supported versions") or ""
    supported_lines = supported.splitlines()
    ha_lines = [
        line for line in supported_lines if re.search(r"\bHome Assistant\b", line, re.IGNORECASE)
    ]
    if not any(_HA_VERSION.search(line) and _TESTED_MARKER.search(line) for line in ha_lines):
        problems.append(
            f"release {wanted}: Supported versions must disclose a Home Assistant version "
            "and its tested or not tested status"
        )
    for line in supported_lines:
        if not _EMBY_VERSION_LINE.search(line):
            continue
        if not _TESTED_MARKER.search(line):
            problems.append(
                f"release {wanted}: Emby Server version is not marked tested or not tested: "
                f"{line.strip()!r}"
            )
        # A known preview build is a preview even when the line omits that word.
        numbered = _EMBY_NUMBERED_VERSION.search(line)
        is_preview = bool(
            _BETA_MARKER.search(line)
            or (numbered and int(numbered.group(2)) in _KNOWN_PREVIEW_BUILDS[numbered.group(1)])
        )
        if (
            re.search(r"\bnot tested\b", line, re.IGNORECASE)
            and is_preview
            and not _PREVIEW_LIMIT.search(line)
        ):
            problems.append(
                f"release {wanted}: untested beta/preview Emby version must be marked beta-only "
                f"or preview-only: {line.strip()!r}"
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: check_release_notes.py VERSION [REPO_ROOT]", file=sys.stderr)
        return 2
    root = Path(args[1]) if len(args) > 1 else Path(__file__).resolve().parent.parent
    problems = check_release_notes(root, args[0])
    for problem in problems:
        print(f"release notes incomplete: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("release notes include supported versions and known issues")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
