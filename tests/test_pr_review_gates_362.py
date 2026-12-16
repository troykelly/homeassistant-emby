"""Structural and behavioural checks for the merge gate in ``pr-review.yml`` (#362).

Issue #362 declares the Home Assistant Core lanes a required release acceptance
gate. ``test.yml`` runs them as the ``core-lanes`` job, but a pull request could
still merge while a lane was red unless ``pr-review.yml`` waits for that job's
check runs: on PR #559 the live state at head ``e3e5df4`` was
``core-lanes (minimum, ...) | failure`` next to ``Wait for CI | success``.

An independent reviewer then executed the first repair and found it still
accepting a **missing or skipped** lane: it counted check runs per required
family, so ``core-lanes`` appearing once (the green
``latest-plugin-support`` leg) was enough, and ``skipped`` counted as a pass.

These tests therefore parse the wait-for-ci script and assert that:

- the gate declares the exact matrix legs it expects (``minimum`` and
  ``latest-plugin-support``), and those legs are exactly the lanes ``test.yml``
  declares;
- a leg must appear exactly once and must conclude ``success``: missing,
  duplicated, failed and skipped legs all fail the gate;
- the *executed* script decides every scenario that way - the behavioural tests
  run the real check-run wait logic against simulated GitHub check runs
  (both lanes green, absent minimum, skipped minimum, red minimum, missing test
  check, duplicate test check, and a lane still running past the deadline);
- a rejected head fails the job itself (``core.setFailed``), so the check run is
  red exactly when the gate rejected the head - a decision that only sets the
  output leaves the check run green on a red head, which is how a failed lane
  once passed the merge gate.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import cast

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PR_REVIEW = REPO_ROOT / ".github" / "workflows" / "pr-review.yml"
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
WAIT_JOB = "wait-for-ci"
REQUIRED_CHECKS = re.compile(r"const requiredChecks = \[([^\]]*)\]")
EXPECTED_LEGS = re.compile(r"const expectedLegs = \{([^}]*)\}")
LANE_JOB = "core-lanes"

# The check runs the live PR #559 head produced (GitHub renders a matrix job's
# runs as "<job> (<first matrix value>, ...)"). The lane names drive the gate's
# per-leg matching, so the simulations use the real names.
TEST_RUN = {"name": "test (3.13)", "status": "completed", "conclusion": "success"}
MINIMUM_RUN = {
    "name": "core-lanes (minimum, 2025.11.3, 0.13.297, 3.13, pycares<5)",
    "status": "completed",
    "conclusion": "success",
}
LATEST_RUN = {
    "name": "core-lanes (latest-plugin-support, 2026.10.4, 0.13.375, 3.14)",
    "status": "completed",
    "conclusion": "success",
}
HACS_RUN = {"name": "HACS Action", "status": "completed", "conclusion": "success"}
HASSFEST_RUN = {"name": "Hassfest", "status": "completed", "conclusion": "success"}
GREEN_HEAD = [TEST_RUN, MINIMUM_RUN, LATEST_RUN, HACS_RUN, HASSFEST_RUN]

# The gate runs the real wait-for-ci script under node against simulated check
# runs. The substitutions keep the test fast: one poll attempt and no 10-second
# wait; the outcome logic is untouched, so the deadline path is exercised too.
_HARNESS = """
const fs = require('fs');
const runs = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const outputs = {};
global.github = { rest: { checks: { listForRef: async () => ({ data: { check_runs: runs } }) } } };
global.core = {
  setOutput: (k, v) => { outputs[k] = v; },
  setFailed: (message) => { outputs.failed = message; process.exitCode = 1; },
};
global.context = { payload: { pull_request: { number: 559, head: { sha: 'test' } } }, repo: { owner: 'troykelly', repo: 'homeassistant-emby' } };
(async () => {
__SCRIPT__
})().then(() => console.log('gate-output=' + JSON.stringify(outputs)));
"""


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


def _declared_legs() -> dict[str, list[str]]:
    """The expected legs per required check, as the gate script declares them."""
    match = EXPECTED_LEGS.search(_wait_script())
    assert match, "the wait-for-ci script must declare its expectedLegs"
    legs: dict[str, list[str]] = {}
    for entry in match.group(1).split("],"):
        name, _, values = entry.partition(":")
        key = name.strip().strip("'\"")
        if not key:
            continue
        values = values.replace("[", "").replace("]", "").replace("'", "").replace('"', "")
        legs[key] = [value.strip() for value in values.split(",") if value.strip()]
    return legs


def _declared_lanes() -> list[str]:
    jobs = cast(dict[str, dict[str, object]], _load(TEST_WORKFLOW)["jobs"])
    matrix = cast(dict[str, object], cast(dict[str, object], jobs[LANE_JOB]["strategy"])["matrix"])
    lanes = cast(list[dict[str, object]], matrix["lane"])
    return [str(cast(dict[str, object], lane)["name"]) for lane in lanes]


def _run_gate(runs: list[dict[str, object]]) -> dict[str, str]:
    """Execute the real wait-for-ci script against simulated check runs.

    Returns the outputs the script set. ``core.setFailed`` records the failure
    message and exits the process with code 1, so the return code is the job
    outcome: the check run is red only when the gate itself rejected the head.
    """
    node = shutil.which("node")
    if node is None:  # pragma: no cover - node exists on every CI runner
        pytest.skip("node is required to execute the wait-for-ci script")

    script = _wait_script()
    assert "attempt < 60" in script, "the gate must poll until its deadline"
    patched = script.replace("attempt < 60", "attempt < 1").replace(
        "await new Promise(r => setTimeout(r, 10000));", "await null;"
    )
    harness = _HARNESS.replace("__SCRIPT__", patched)

    with tempfile.TemporaryDirectory(prefix="embymedia-gate-") as tmp:
        root = Path(tmp)
        scenarios = root / "runs.json"
        scenarios.write_text(json.dumps(runs), encoding="utf-8")
        gate = root / "gate.js"
        gate.write_text(harness + "\n", encoding="utf-8")
        completed = subprocess.run(
            [node, str(gate), str(scenarios)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert completed.returncode in (0, 1), f"gate script crashed:\n{completed.stderr}"
    line = [ln for ln in completed.stdout.splitlines() if ln.startswith("gate-output=")]
    assert line, f"the gate printed no decision:\n{completed.stdout}"
    outputs = cast(dict[str, str], json.loads(line[-1].split("=", 1)[1]))
    assert (completed.returncode == 1) == ("failed" in outputs), (
        f"exit code {completed.returncode} disagrees with setFailed: {outputs}"
    )
    return outputs


def _green(mutate: object = None) -> list[dict[str, object]]:
    runs = [dict(run) for run in GREEN_HEAD]
    if mutate is not None:
        cast("object", mutate)(runs)
    return runs


# ---------------------------------------------------------------------------
# Structural: what the gate declares
# ---------------------------------------------------------------------------


def test_workflow_parses_as_yaml() -> None:
    assert "jobs" in _load(PR_REVIEW)


def test_wait_for_ci_waits_for_every_declared_gate_job() -> None:
    """test.yml's jobs are the declared gates; the merge wait must cover them all."""
    waited = set(_required_names())
    missing = set(cast(dict[str, object], _load(TEST_WORKFLOW)["jobs"])) - waited
    assert not missing, (
        f"pr-review.yml waits for {sorted(waited)} but test.yml declares "
        f"{sorted(missing)}: a red job could merge (issue #362)"
    )


def test_required_checks_include_the_core_lanes() -> None:
    """Regression: PR #559 had a failed core-lanes lane behind a green Wait for CI."""
    required = _required_names()
    assert "core-lanes" in required, "the Core lanes must gate the merge"
    assert "test" in required, "the default lane must gate the merge"


def test_gate_declares_the_expected_core_lanes() -> None:
    """Regression: the first repair counted runs per family, so a missing or
    skipped lane passed: ``core-lanes`` showing once (the green
    ``latest-plugin-support`` leg) was enough and ``skipped`` counted as pass."""
    legs = _declared_legs()
    assert set(legs["core-lanes"]) == {"minimum", "latest-plugin-support"}, (
        "the gate must name the exact matrix legs of the Core lanes"
    )


def test_expected_legs_match_the_declared_matrix() -> None:
    """A lane added to test.yml must be waited for before it can merge green."""
    assert _declared_legs()["core-lanes"] == _declared_lanes(), (
        "the gate's expected Core-lane legs must equal the lanes test.yml declares"
    )


def test_every_required_check_declares_its_legs() -> None:
    assert set(_declared_legs()) == set(_required_names()), (
        "every required check must declare the legs it expects"
    )


def test_gate_requires_success_not_skipped() -> None:
    script = _wait_script()
    assert "conclusion !== 'success'" in script, (
        "a leg must conclude success; 'skipped' is not a pass"
    )
    assert "=== 'skipped'" not in script, "skipped must not satisfy the gate"


def test_gate_requires_exactly_one_run_per_leg() -> None:
    script = _wait_script()
    assert "runs.length > 1" in script, "a duplicated leg is ambiguous and must fail"
    assert (
        "runs.length === 0" in script
        or "runs.length === 0;" in script
        or ("length === 0" in script)
    ), "a missing leg must be detected instead of counted as present"


def test_gate_keeps_polling_for_a_missing_leg() -> None:
    """A missing leg waits for the deadline; a failed leg fails immediately."""
    script = _wait_script()
    assert "Still waiting for" in script, (
        "a leg that has not been reported keeps the gate polling until the deadline"
    )
    assert "setOutput('passed', 'false')" in script, "the gate must be able to fail"


def test_gate_fails_its_own_job_when_it_rejects_the_head() -> None:
    """Regression: a decision alone left the check run green on a red head."""
    script = _wait_script()
    assert script.count("core.setFailed(") >= 2, (
        "both rejection paths - a bad leg and the 10-minute deadline - must "
        "fail the Wait for CI job itself, not only set the output"
    )


# ---------------------------------------------------------------------------
# Behavioural: the executed gate decides every scenario
# ---------------------------------------------------------------------------


def _assert_rejected(runs: list[dict[str, object]]) -> None:
    """The gate must reject the head AND fail its own job: a green check run on
    a rejected head is what let a red lane through in the first place."""
    outputs = _run_gate(runs)
    assert outputs["passed"] == "false", outputs
    assert outputs.get("failed"), f"the Wait for CI job must fail itself: {outputs}"


def test_gate_passes_when_both_lanes_are_green() -> None:
    outputs = _run_gate(_green())
    assert outputs["passed"] == "true"
    assert "failed" not in outputs, "a green head must not fail the job"


def test_gate_fails_when_the_minimum_lane_is_absent() -> None:
    """Reviewer regression: one reported core-lanes leg (the green latest one)
    used to pass the gate while the minimum lane never ran."""
    _assert_rejected(_green(lambda r: r.pop(1)))


def test_gate_fails_when_the_minimum_lane_is_skipped() -> None:
    _assert_rejected(_green(lambda r: r[1].update({"conclusion": "skipped"})))


def test_gate_fails_when_the_minimum_lane_is_red() -> None:
    _assert_rejected(_green(lambda r: r[1].update({"conclusion": "failure"})))


def test_gate_fails_when_the_test_check_is_missing() -> None:
    _assert_rejected(_green(lambda r: r.pop(0)))


def test_gate_fails_when_a_check_is_duplicated() -> None:
    _assert_rejected(_green(lambda r: r.append(dict(r[0]))))


def test_gate_fails_when_a_lane_has_not_finished_by_the_deadline() -> None:
    _assert_rejected(_green(lambda r: r[1].update({"status": "in_progress", "conclusion": None})))
