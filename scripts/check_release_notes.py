#!/usr/bin/env python3
"""Fail when a release's CHANGELOG section lacks supported versions or known issues (issue #487).

The ``## [X.Y.Z]`` section of CHANGELOG.md for the published release must contain:

* a non-empty ``### Supported versions`` subsection. Every line that names an
  ``Emby Server`` version must say ``tested`` or ``not tested``.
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
_TESTED_MARKER = re.compile(r"\b(?:not tested|tested)\b")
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
    for line in supported.splitlines():
        if _EMBY_VERSION_LINE.search(line) and not _TESTED_MARKER.search(line):
            problems.append(
                f"release {wanted}: Emby Server version is not marked tested or not tested: "
                f"{line.strip()!r}"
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
