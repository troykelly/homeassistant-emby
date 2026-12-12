#!/usr/bin/env python3
"""Mirror the project-board Backlog status to the ``Backlog`` label (issue #442).

actions/stale exempts issues by label only. GitHub Actions has no Projects v2
event trigger, so .github/workflows/backlog-label-sync.yml runs this script on a
schedule. Each run reconciles all open issues, so the first run is the backfill.

Open issues with board status Backlog get the label. Open issues that the board
shows with a different status lose it. Issues that are not on the board, or that
have no status, do not change.

Usage: ``python scripts/sync_backlog_labels.py [--dry-run]``.

Environment: ``GITHUB_REPOSITORY``; ``PROJECT_TOKEN`` (reads the project);
``GH_TOKEN`` (reads and labels issues); ``DRY_RUN=true`` is ``--dry-run``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import TypedDict, cast

LABEL = "Backlog"
STATUS = "Backlog"
PROJECT_OWNER = "troykelly"
PROJECT_NUMBER = 3
ISSUE_LIMIT = 1000

QUERY = """
query($owner: String!, $number: Int!, $cursor: String) {
  user(login: $owner) {
    projectV2(number: $number) {
      items(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          fieldValueByName(name: "Status") {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
          content { ... on Issue { number repository { nameWithOwner } } }
        }
      }
    }
  }
}
"""

# Runs ``gh`` with the given arguments and token, and returns stdout.
Gh = Callable[[list[str], str], str]


class _Status(TypedDict):
    name: str


class _Repository(TypedDict):
    nameWithOwner: str


class _Content(TypedDict, total=False):
    """Missing or null fields for draft issues and pull requests."""

    number: int | None
    repository: _Repository | None


class _Item(TypedDict):
    fieldValueByName: _Status | None
    content: _Content | None


class _PageInfo(TypedDict):
    hasNextPage: bool
    endCursor: str | None


class _Items(TypedDict):
    pageInfo: _PageInfo
    nodes: list[_Item]


class _Project(TypedDict):
    items: _Items


class _User(TypedDict):
    projectV2: _Project | None


class _Data(TypedDict):
    user: _User | None


class _Response(TypedDict):
    data: _Data


class _Label(TypedDict):
    name: str


class _Issue(TypedDict):
    number: int
    labels: list[_Label]


def gh_cli(args: list[str], token: str) -> str:
    """Run the GitHub CLI with ``token``."""
    result = subprocess.run(
        ["gh", *args],
        env={**os.environ, "GH_TOKEN": token},
        check=True,
        stdout=subprocess.PIPE,  # stderr stays in the workflow log
        text=True,
    )
    return result.stdout


def board_statuses(repo: str, token: str, gh: Gh) -> dict[int, str]:
    """Return the board status of each issue of ``repo`` that has one."""
    statuses: dict[int, str] = {}
    cursor: str | None = None
    while True:
        args = [
            "api",
            "graphql",
            "-f",
            f"query={QUERY}",
            "-f",
            f"owner={PROJECT_OWNER}",
            "-F",
            f"number={PROJECT_NUMBER}",
        ]
        if cursor is not None:
            args += ["-f", f"cursor={cursor}"]
        response = cast(_Response, json.loads(gh(args, token)))
        user = response["data"]["user"]
        project = user["projectV2"] if user else None
        if project is None:
            msg = f"Cannot read Project {PROJECT_NUMBER} of {PROJECT_OWNER}"
            raise RuntimeError(msg)
        items = project["items"]
        for item in items["nodes"]:
            content, status = item["content"], item["fieldValueByName"]
            if not content or not status:
                continue
            number, repository = content.get("number"), content.get("repository")
            if number is None or repository is None or repository["nameWithOwner"] != repo:
                continue
            statuses[number] = status["name"]
        if not items["pageInfo"]["hasNextPage"]:
            return statuses
        cursor = items["pageInfo"]["endCursor"]


def open_issues(repo: str, token: str, gh: Gh) -> dict[int, set[str]]:
    """Return the label names of each open issue of ``repo``."""
    args = ["issue", "list", "--repo", repo, "--state", "open"]
    args += ["--limit", str(ISSUE_LIMIT), "--json", "number,labels"]
    issues = cast(list[_Issue], json.loads(gh(args, token)))
    if len(issues) >= ISSUE_LIMIT:
        msg = f"Open issue list is truncated at {ISSUE_LIMIT}"
        raise RuntimeError(msg)
    return {issue["number"]: {label["name"] for label in issue["labels"]} for issue in issues}


def plan(statuses: Mapping[int, str], issues: Mapping[int, set[str]]) -> list[tuple[int, str]]:
    """Return ``(issue number, "add" or "remove")`` for each label to change."""
    changes: list[tuple[int, str]] = []
    for number, labels in sorted(issues.items()):
        status = statuses.get(number)
        if status is None:
            continue
        wanted = status == STATUS
        if wanted != (LABEL in labels):
            changes.append((number, "add" if wanted else "remove"))
    return changes


def main(argv: Sequence[str], env: Mapping[str, str], gh: Gh = gh_cli) -> int:
    """Reconcile the label; return 1 if configuration or an edit failed."""
    missing = [n for n in ("GITHUB_REPOSITORY", "PROJECT_TOKEN", "GH_TOKEN") if not env.get(n)]
    if missing:
        print(f"Missing environment: {', '.join(missing)}", file=sys.stderr)
        return 1
    repo, token = env["GITHUB_REPOSITORY"], env["GH_TOKEN"]
    dry_run = "--dry-run" in argv or env.get("DRY_RUN") == "true"

    changes = plan(board_statuses(repo, env["PROJECT_TOKEN"], gh), open_issues(repo, token, gh))
    failed = 0
    for number, action in changes:
        change = f"{action} {LABEL} {'to' if action == 'add' else 'from'} #{number}"
        if dry_run:
            print(f"would {change}")
            continue
        try:
            gh(["issue", "edit", str(number), "--repo", repo, f"--{action}-label", LABEL], token)
        except subprocess.CalledProcessError:
            print(f"failed to {change}", file=sys.stderr)
            failed += 1
        else:
            print(change)
    print(f"{len(changes)} label change(s), {failed} failure(s), dry run: {dry_run}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
