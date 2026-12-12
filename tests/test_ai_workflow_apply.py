"""Tests for the trusted half of the LLAP AI workflows (.github/scripts/ai_workflow.py).

The model runs with no tools and no GitHub token. It returns JSON only. These
tests prove that the trusted script builds prompts from the event file and
applies only validated changes to the triggering issue or pull request.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "ai_workflow.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ai_workflow", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ai_workflow"] = module
    spec.loader.exec_module(module)
    return module


ai = _load()

ALLOWED = ["bug", "needs-info", "priority: high", "component: api", "ai-triaged", "needs-triage"]


def test_triage_prompt_reads_event_text_as_data(tmp_path: Path) -> None:
    hostile = "$(touch /tmp/pwned) `id` ${HOME} ::error::x\n" + "é" * 200_000
    event = {
        "issue": {
            "number": 7,
            "title": "Crash $(id)",
            "body": hostile,
            "user": {"login": "someone"},
            "labels": [{"name": "needs-triage"}],
        }
    }
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event), encoding="utf-8")

    prompt = ai.triage_prompt(json.loads(path.read_text(encoding="utf-8")), ALLOWED, [])

    assert "Crash $(id)" in prompt
    assert "$(touch /tmp/pwned)" in prompt
    assert "priority: high" in prompt
    assert len(prompt) < 120_000, "very long bodies must be truncated"


def test_triage_plan_keeps_only_allowed_labels_and_triggering_issue() -> None:
    raw = {
        "add_labels": ["bug", "priority: high", "admin", "ai-triaged"],
        "remove_labels": ["needs-triage", "not-a-label"],
        "comment": "Please add debug logs.",
    }
    plan = ai.triage_plan(raw, ALLOWED, issue_number=7)

    assert plan.issue_number == 7
    assert plan.add_labels == ["bug", "priority: high", "ai-triaged"]
    assert plan.remove_labels == ["needs-triage"]
    assert plan.comment == "Please add debug logs."


def test_triage_plan_always_marks_ai_triaged_and_bounds_comment() -> None:
    plan = ai.triage_plan(
        {"add_labels": [], "remove_labels": [], "comment": "x" * 10_000}, ALLOWED, 3
    )
    assert "ai-triaged" in plan.add_labels
    assert plan.comment is not None and len(plan.comment) <= ai.MAX_COMMENT


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"add_labels": "bug", "remove_labels": [], "comment": None},
        {"add_labels": [1], "remove_labels": [], "comment": None},
        {"add_labels": [], "remove_labels": [], "comment": 5},
    ],
)
def test_triage_plan_rejects_malformed_output(raw: object) -> None:
    with pytest.raises(ai.InvalidModelOutput):
        ai.triage_plan(raw, ALLOWED, 1)


def test_review_plan_never_approves_or_requests_changes() -> None:
    plan = ai.review_plan({"summary": "Looks fine.", "verdict": "approve"}, pr_number=9)
    assert plan.pr_number == 9
    assert plan.body.startswith("Looks fine.")
    assert plan.verdict_note == "approve"


def test_review_plan_rejects_unknown_verdict_and_bounds_body() -> None:
    with pytest.raises(ai.InvalidModelOutput):
        ai.review_plan({"summary": "x", "verdict": "merge"}, 1)
    plan = ai.review_plan({"summary": "y" * 100_000, "verdict": "comment"}, 1)
    assert len(plan.body) <= ai.MAX_REVIEW


def test_review_prompt_contains_diff_as_data_and_truncates() -> None:
    event = {
        "pull_request": {
            "number": 9,
            "title": "feat $(id)",
            "body": "body",
            "user": {"login": "dev"},
            "base": {"ref": "main"},
            "head": {"ref": "issue-1"},
        }
    }
    prompt = ai.review_prompt(event, "diff --git a/x b/x\n+print(1)\n" * 50_000)
    assert "feat $(id)" in prompt
    assert "diff --git a/x b/x" in prompt
    assert len(prompt) < 400_000


def test_structured_output_is_taken_from_cli_result() -> None:
    result = {"is_error": False, "structured_output": {"summary": "ok", "verdict": "comment"}}
    assert ai.structured_output(result) == {"summary": "ok", "verdict": "comment"}
    with pytest.raises(ai.InvalidModelOutput):
        ai.structured_output({"is_error": True, "subtype": "error_max_turns"})
