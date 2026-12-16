"""Structural checks for the declared Home Assistant Core lanes in CI (#362).

Issue #362 asks for the *declared minimum* and *current* Core lanes to be run as
release acceptance evidence. These tests parse ``.github/workflows/test.yml``
and assert that:

- a dedicated Core-lane job exists and is a required gate (not continue-on-error);
- the lane named ``minimum`` tests the Home Assistant version the repository
  declares as its floor in ``hacs.json``;
- every lane runs the same full test gate as the pinned lane, against the
  Home Assistant test plugin version pinned for that lane;
- the workflow records why a current-stable Core lane is not a passing gate yet
  (the test plugin pins an older SQLAlchemy than current Core requires), so the
  tracked blocker stays visible next to the lanes that do run.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
HACS = REPO_ROOT / "hacs.json"

LANE_JOB = "core-lanes"
MINIMUM_LANE = "minimum"
PYTEST_GATE = (
    "pytest tests/ --cov=custom_components.embymedia --cov-report=xml --cov-fail-under=100"
)
HA_VERSION = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}$")


def _load() -> dict[str, object]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[str, object], loaded)


def _job(name: str) -> dict[str, object]:
    jobs = cast(dict[str, dict[str, object]], _load()["jobs"])
    assert name in jobs, f"workflow has no {name!r} job"
    job = jobs[name]
    assert isinstance(job, dict)
    return job


def _steps(job: dict[str, object]) -> list[dict[str, object]]:
    steps = cast(list[dict[str, object]], job["steps"])
    return steps


def _run_lines(step: dict[str, object]) -> list[str]:
    run = step.get("run")
    if not isinstance(run, str):
        return []
    return [line.strip() for line in run.splitlines() if line.strip()]


def _declared_floor() -> str:
    hacs = yaml.safe_load(HACS.read_text(encoding="utf-8"))
    assert isinstance(hacs, dict)
    floor = hacs["homeassistant"]
    assert isinstance(floor, str)
    return floor


def _lanes() -> list[dict[str, object]]:
    matrix = cast(dict[str, object], _job(LANE_JOB)["strategy"])["matrix"]
    assert isinstance(matrix, dict), f"{LANE_JOB} must declare a matrix"
    lanes = cast(list[dict[str, object]], matrix["lane"])
    assert isinstance(lanes, list) and lanes, f"{LANE_JOB} must declare at least one lane"
    return lanes


def _lane(name: str) -> dict[str, object]:
    for lane in _lanes():
        if lane.get("name") == name:
            assert isinstance(lane, dict)
            return lane
    raise AssertionError(f"{LANE_JOB} has no lane named {name!r}")


def _gate_steps(job: dict[str, object]) -> list[dict[str, object]]:
    return [step for step in _steps(job) if any(line == PYTEST_GATE for line in _run_lines(step))]


# ---------------------------------------------------------------------------
# Lane job shape
# ---------------------------------------------------------------------------


def test_workflow_declares_core_lane_job() -> None:
    assert LANE_JOB in cast(dict[str, object], _load()["jobs"])


def test_lane_job_runs_on_every_push_and_pull_request() -> None:
    triggers = cast(dict[str, object], _load()[True])  # PyYAML parses `on` as True
    push = cast(dict[str, object], triggers["push"])
    pull = cast(dict[str, object], triggers["pull_request"])
    assert "main" in cast(list[str], push["branches"])
    assert "main" in cast(list[str], pull["branches"])


def test_lane_job_is_a_required_gate() -> None:
    job = _job(LANE_JOB)
    assert not job.get("continue-on-error"), "Core lanes must not be continue-on-error"
    assert not cast(dict[str, object], cast(dict[str, object], job["strategy"])).get("fail-fast"), (
        "a failing Core lane must not cancel the other lanes"
    )


def test_every_lane_runs_the_same_test_gate() -> None:
    """One gate step, expanded once per matrix lane, so no lane can skip it."""
    gates = _gate_steps(_job(LANE_JOB))
    assert len(gates) == 1, f"expected a single pytest gate step, found {len(gates)}"
    assert _lanes(), "the gate must run for at least one lane"


def test_lane_gate_fails_the_job_on_a_regression() -> None:
    for gate in _gate_steps(_job(LANE_JOB)):
        assert not gate.get("continue-on-error"), "the lane test gate is continue-on-error"
        assert "--cov-fail-under=100" in "".join(_run_lines(gate))


# ---------------------------------------------------------------------------
# Declared minimum floor
# ---------------------------------------------------------------------------


def test_declared_floor_is_a_release_version() -> None:
    assert HA_VERSION.match(_declared_floor()), _declared_floor()


def test_minimum_lane_tests_the_declared_floor() -> None:
    lane = _lane(MINIMUM_LANE)
    assert lane["homeassistant"] == _declared_floor(), (
        "the minimum Core lane must test the floor declared in hacs.json"
    )
    assert isinstance(lane["plugin"], str) and lane["plugin"].count(".") == 2, (
        "the minimum Core lane must pin an exact test plugin version"
    )


def test_minimum_lane_uses_python_313() -> None:
    assert _lane(MINIMUM_LANE)["python-version"] == "3.13", (
        "the minimum Core lane must test the Python version the pinned lane uses"
    )


def test_every_lane_declares_its_supported_python_version() -> None:
    for lane in _lanes():
        assert lane.get("python-version"), f"lane {lane.get('name')!r} must pin Python"
        setup = next(
            step
            for step in _steps(_job(LANE_JOB))
            if str(step.get("uses", "")).startswith("actions/setup-python@")
        )
        version = cast(dict[str, object], setup["with"])["python-version"]
        assert str(version) == "${{ matrix.lane.python-version }}", (
            f"lane Python must come from the matrix, got {version!r}"
        )


def test_lane_installs_its_own_home_assistant_and_plugin_pins() -> None:
    """Each lane must install the versions it declares, not the repo-wide pins."""
    installs = [
        "".join(_run_lines(step))
        for step in _steps(_job(LANE_JOB))
        if "pip install" in "".join(_run_lines(step))
    ]
    assert installs, "Core lanes must install their own dependencies"
    for script in installs:
        assert "requirements_test.txt" in script, "lane must install the shared test deps"
        assert "homeassistant==" in script, "lane must pin its Home Assistant version"
        assert "pytest-homeassistant-custom-component==" in script, (
            "lane must pin its test plugin version"
        )
        # The pins must come from the matrix, not be hard-coded per lane.
        assert "${HA_VERSION}" in script and "${PLUGIN_VERSION}" in script, (
            "lane pins must come from the matrix values"
        )


def test_lane_pins_are_not_the_repo_pinned_plugin_unless_declared() -> None:
    """A lane may not silently re-test the already-pinned dependency set."""
    repo_pins = (REPO_ROOT / "requirements_test.txt").read_text(encoding="utf-8")
    pinned_plugin = next(
        line.split("==")[1].strip()
        for line in repo_pins.splitlines()
        if line.startswith("pytest-homeassistant-custom-component==")
    )
    for lane in _lanes():
        if lane.get("name") == MINIMUM_LANE:
            assert lane["plugin"] != pinned_plugin, (
                "the minimum lane must not reuse the repo's pinned test plugin"
            )


# ---------------------------------------------------------------------------
# The current-stable Core blocker stays recorded next to the lanes
# ---------------------------------------------------------------------------


def test_workflow_records_the_current_stable_core_blocker() -> None:
    comments = [
        line.strip().lstrip("#").strip()
        for line in WORKFLOW.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("#")
    ]
    text = " ".join(comments).lower()
    for needle in ("current", "sqlalchemy", "pytest-homeassistant-custom-component"):
        assert needle in text, f"workflow comments must record the blocker ({needle!r})"
