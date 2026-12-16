"""Structural checks for the merge gate in ``.github/workflows/pr-review.yml`` (#362).

Issue #362 declares the Home Assistant Core lanes a required release acceptance
gate. ``test.yml`` runs them as the ``core-lanes`` job, but a pull request could
still merge while a lane was red unless ``pr-review.yml`` waits for that job's
check runs: on PR #559 the live state at head ``e3e5df4`` was
``core-lanes (minimum, ...) | failure`` next to ``Wait for CI | success``.

These tests parse the wait-for-ci script and assert that:

- every job ``test.yml`` declares is waited for by name, so no declared gate can
  be skipped by the merge gate;
- the wait collects *every* check run of a matrix job (not only the last match)
  and requires each of them to complete and pass;
- matching is by job name (exact, or the ``<job> (<matrix values>)`` prefix) and
  never by loose substring: the lane name ``latest-plugin-support`` contains
  ``test``, so a substring match lets a lane stand in for the test job.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PR_REVIEW = REPO_ROOT / ".github" / "workflows" / "pr-review.yml"
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
WAIT_JOB = "wait-for-ci"
REQUIRED_CHECKS = re.compile(r"const requiredChecks = \[([^\]]*)\]")


def _load(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[str, object], loaded)


def _wait_script() -> str:
    jobs = cast(dict[str, dict[str, object]], _load(PR_REVIEW)["jobs"])
    assert WAIT_JOB in jobs, f"pr-review.yml has no {WAIT_JOB!r} job"
    steps = cast(list[dict[str, object]], jobs[WAIT_JOB]["steps"])
    script = steps[0]["with"]["script"]
    assert isinstance(script, str)
    return script


def _required_names() -> list[str]:
    match = REQUIRED_CHECKS.search(_wait_script())
    assert match, "the wait-for-ci script must declare its requiredChecks"
    return [name.strip().strip("'\"") for name in match.group(1).split(",") if name.strip()]


def _test_jobs() -> set[str]:
    return set(cast(dict[str, object], _load(TEST_WORKFLOW)["jobs"]))


def test_workflow_parses_as_yaml() -> None:
    assert "jobs" in _load(PR_REVIEW)


def test_wait_for_ci_waits_for_every_declared_gate_job() -> None:
    """test.yml's jobs are the declared gates; the merge wait must cover them all."""
    waited = set(_required_names())
    missing = _test_jobs() - waited
    assert not missing, (
        f"pr-review.yml waits for {sorted(waited)} but test.yml declares "
        f"{sorted(missing)}: a red job could merge (issue #362)"
    )


def test_required_checks_include_the_core_lanes() -> None:
    """Regression: PR #559 had a failed core-lanes lane behind a green Wait for CI."""
    required = _required_names()
    assert "core-lanes" in required, "the Core lanes must gate the merge"
    assert "test" in required, "the default lane must gate the merge"


def test_wait_collects_every_check_run_of_a_matrix_job() -> None:
    """A matrix job produces one check run per value; only the last hides the rest."""
    script = _wait_script()
    assert not re.search(r"found\[required\]\s*=\s*check\b", script), (
        "assigning found[required] = check keeps only the last matching run, "
        "so a red lane can hide behind a green one"
    )
    assert re.search(r"found\[required\]\.push\(check\)", script), (
        "the wait must collect every matching check run per required check"
    )


def test_wait_requires_every_collected_run_to_complete_and_pass() -> None:
    script = _wait_script()
    assert "completedChecks.length === allRuns.length" in script, (
        "completion must be checked over every collected run"
    )
    assert "allRuns.every(" in script, "the pass evaluation must cover every collected run"


def test_wait_matches_job_names_not_loose_substrings() -> None:
    """'latest-plugin-support' contains 'test'; substring matching is a false gate."""
    script = _wait_script()
    assert "check.name === required" in script, "match the job name exactly"
    assert "startsWith(`${required} (`)" in script, (
        "match the matrix prefix '<job> (<values>)' explicitly"
    )
    assert ".includes(required.toLowerCase())" not in script, (
        "loose substring matching lets 'latest-plugin-support' stand in for 'test'"
    )
