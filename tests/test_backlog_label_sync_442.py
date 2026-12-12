"""Project-board Backlog status to ``Backlog`` label sync (issue #442).

actions/stale exempts by label only. GitHub Actions has no Projects v2 trigger,
so scripts/sync_backlog_labels.py polls the board from a scheduled workflow.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "sync_backlog_labels.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
REPO = "troykelly/homeassistant-emby"
ENV = {"GITHUB_REPOSITORY": REPO, "GH_TOKEN": "repo-token", "PROJECT_TOKEN": "project-token"}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_backlog_labels", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _item(number: int, status: str | None, repo: str = REPO) -> dict[str, object]:
    return {
        "fieldValueByName": None if status is None else {"name": status},
        "content": {"number": number, "repository": {"nameWithOwner": repo}},
    }


def _page(nodes: list[dict[str, object]], cursor: str | None = None) -> str:
    items = {"pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}, "nodes": nodes}
    return json.dumps({"data": {"user": {"projectV2": {"items": items}}}})


class FakeGh:
    """Stand-in for the ``gh`` CLI that records each call and its token."""

    def __init__(
        self,
        pages: list[str],
        issues: dict[int, list[str]],
        failing: frozenset[int] = frozenset(),
    ) -> None:
        self.pages = list(pages)
        self.issues = issues
        self.failing = failing
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, args: list[str], token: str) -> str:
        self.calls.append((args, token))
        if args[:2] == ["api", "graphql"]:
            return self.pages.pop(0)
        if args[:2] == ["issue", "list"]:
            return json.dumps(
                [
                    {"number": number, "labels": [{"name": name} for name in names]}
                    for number, names in self.issues.items()
                ]
            )
        if int(args[2]) in self.failing:
            raise subprocess.CalledProcessError(1, args)
        return ""

    def edits(self) -> list[tuple[str, int, str]]:
        return [
            (args[5], int(args[2]), token)
            for args, token in self.calls
            if args[:2] == ["issue", "edit"]
        ]


def test_adds_label_to_open_backlog_issues_across_pages() -> None:
    gh = FakeGh(
        [_page([_item(1, "Backlog")], cursor="next"), _page([_item(2, "Backlog")])],
        {1: [], 2: ["bug"]},
    )

    assert _load().main([], ENV, gh) == 0

    assert gh.edits() == [("--add-label", 1, "repo-token"), ("--add-label", 2, "repo-token")]
    graphql = [(args, token) for args, token in gh.calls if args[:2] == ["api", "graphql"]]
    assert [token for _, token in graphql] == ["project-token", "project-token"]
    assert "cursor=next" in graphql[1][0]
    assert "owner=troykelly" in graphql[0][0]
    assert "number=3" in graphql[0][0]


def test_removes_label_when_status_leaves_backlog() -> None:
    gh = FakeGh([_page([_item(1, "In progress")])], {1: ["Backlog"]})

    assert _load().main([], ENV, gh) == 0

    assert gh.edits() == [("--remove-label", 1, "repo-token")]


def test_leaves_unrelated_issues_alone() -> None:
    nodes = [
        _item(1, "Backlog"),  # already labelled
        _item(2, "Backlog"),  # closed
        _item(3, None),  # no status yet
        _item(4, "Backlog", repo="troykelly/other"),
        {"fieldValueByName": {"name": "Backlog"}, "content": {}},  # draft item
        {"fieldValueByName": {"name": "Backlog"}, "content": None},  # redacted item
    ]
    gh = FakeGh(
        [_page(nodes)],
        {1: ["Backlog"], 3: ["Backlog"], 4: [], 5: ["Backlog"]},  # 5 is not on the board
    )

    assert _load().main([], ENV, gh) == 0

    assert gh.edits() == []


def test_pull_request_item_with_null_fields_does_not_stop_issue_edits() -> None:
    pull_request: dict[str, object] = {
        "fieldValueByName": {"name": "Backlog"},
        "content": {"number": None, "repository": None},
    }
    gh = FakeGh([_page([pull_request, _item(1, "Backlog")])], {1: []})

    assert _load().main([], ENV, gh) == 0

    assert gh.edits() == [("--add-label", 1, "repo-token")]


def test_dry_run_reports_changes_without_editing(capsys: pytest.CaptureFixture[str]) -> None:
    gh = FakeGh([_page([_item(1, "Backlog")])], {1: []})

    assert _load().main(["--dry-run"], ENV, gh) == 0

    assert gh.edits() == []
    assert "would add Backlog to #1" in capsys.readouterr().out


def test_dry_run_environment_input_prevents_edits() -> None:
    gh = FakeGh([_page([_item(1, "Backlog")])], {1: []})

    assert _load().main([], {**ENV, "DRY_RUN": "true"}, gh) == 0

    assert gh.edits() == []


def test_gh_runner_passes_the_token_and_returns_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\necho "$GH_TOKEN $*"\n', encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert _load().gh_cli(["api", "graphql"], "the-token") == "the-token api graphql\n"


def test_one_failed_edit_does_not_stop_the_rest() -> None:
    gh = FakeGh(
        [_page([_item(1, "Backlog"), _item(2, "Backlog")])],
        {1: [], 2: []},
        failing=frozenset({1}),
    )

    assert _load().main([], ENV, gh) == 1

    assert [number for _, number, _ in gh.edits()] == [1, 2]


@pytest.mark.parametrize("missing", sorted(ENV))
def test_missing_environment_fails(missing: str, capsys: pytest.CaptureFixture[str]) -> None:
    gh = FakeGh([], {})
    env = {**ENV, missing: ""}

    assert _load().main([], env, gh) == 1

    assert gh.calls == []
    assert missing in capsys.readouterr().err


def test_unreadable_project_fails_without_editing() -> None:
    gh = FakeGh([json.dumps({"data": {"user": {"projectV2": None}}})], {1: ["Backlog"]})

    with pytest.raises(RuntimeError, match="Project 3"):
        _load().main([], ENV, gh)

    assert gh.edits() == []


def test_truncated_issue_list_fails_without_editing() -> None:
    module = _load()
    gh = FakeGh([_page([_item(1, "Backlog")])], {n: [] for n in range(1, module.ISSUE_LIMIT + 1)})

    with pytest.raises(RuntimeError, match="truncated"):
        module.main([], ENV, gh)

    assert gh.edits() == []


def _workflow(name: str) -> dict[object, object]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[object, object], loaded)


def test_workflow_polls_on_a_schedule_and_by_hand() -> None:
    # YAML 1.1 reads the bare key ``on`` as the boolean True.
    events = cast(dict[str, object], _workflow("backlog-label-sync.yml")[True])

    assert set(events) == {"schedule", "workflow_dispatch"}


def test_workflow_runs_the_script_with_separate_least_privilege_tokens() -> None:
    workflow = _workflow("backlog-label-sync.yml")
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    jobs = cast(dict[str, dict[str, object]], workflow["jobs"])
    steps = cast(list[dict[str, object]], jobs["sync"]["steps"])
    step = next(s for s in steps if "sync_backlog_labels.py" in str(s.get("run", "")))

    assert step["env"] == {
        "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}",
        "PROJECT_TOKEN": "${{ secrets.PROJECT_PAT }}",
        "DRY_RUN": "${{ inputs.dry_run }}",
    }


def test_synced_label_is_exempt_from_stale_closure() -> None:
    jobs = cast(dict[str, dict[str, object]], _workflow("stale.yml")["jobs"])
    steps = cast(list[dict[str, dict[str, str]]], jobs["stale"]["steps"])

    assert _load().LABEL in {
        label.strip()
        for label in steps[0]["with"]["exempt-issue-labels"].split(",")
        if label.strip()
    }
