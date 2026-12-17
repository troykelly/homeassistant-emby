"""Structural checks for .github/workflows/test.yml (issue #343).

These tests parse the workflow file and assert that every required quality gate
is present exactly once, is not marked continue-on-error, runs independently of
earlier gate failures, and that the job prints resolved tool versions.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import cast

import yaml

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "test.yml"
ROOT = WORKFLOW.parents[2]
MINIMUM_LANE_CONDITION = "matrix.lane.name == 'minimum'"

# Gate command prefixes: each must appear as exactly one run line.
REQUIRED_GATES: dict[str, str] = {
    "ruff_check": "ruff check custom_components/embymedia tests",
    "ruff_format": "ruff format --check custom_components/embymedia tests",
    "mypy": "mypy custom_components/embymedia",
    "pytest": (
        "pytest tests/ --cov=custom_components.embymedia --cov-report=xml --cov-fail-under=100"
    ),
}
PYTEST_THRESHOLD = "--cov-fail-under=100"


def _load() -> dict[str, object]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[str, object], loaded)


def _job(name: str) -> dict[str, object]:
    jobs = cast(dict[str, dict[str, object]], _load()["jobs"])
    job = jobs[name]
    assert isinstance(job, dict)
    return job


def _steps(job: str = "test") -> list[dict[str, object]]:
    steps = cast(list[dict[str, object]], _job(job)["steps"])
    return steps


def _run_lines(step: dict[str, object]) -> list[str]:
    run = step.get("run")
    if not isinstance(run, str):
        return []
    return [line.strip() for line in run.splitlines() if line.strip()]


def _gate_matches(steps: list[dict[str, object]], command: str) -> list[str]:
    return [line for step in steps for line in _run_lines(step) if line == command]


def _gate_steps(command: str, job: str) -> list[dict[str, object]]:
    return [s for s in _steps(job) if _gate_matches([s], command)]


def _gate_job(name: str) -> str:
    return "test" if name == "pytest" else "core-lanes"


def test_workflow_parses_as_yaml() -> None:
    assert "jobs" in _load()


def test_each_required_gate_appears_exactly_once() -> None:
    for name, command in REQUIRED_GATES.items():
        matches = _gate_matches(_steps(_gate_job(name)), command)
        assert len(matches) == 1, f"{name}: expected 1 run line for {command!r}, got {matches}"


def test_lint_and_mypy_gates_run_on_the_minimum_not_legacy_lane() -> None:
    for name, command in REQUIRED_GATES.items():
        if name == "pytest":
            continue
        assert not _gate_steps(command, "test")
        (step,) = _gate_steps(command, "core-lanes")
        assert MINIMUM_LANE_CONDITION in str(step.get("if", ""))


def test_mypy_ruff_and_pre_commit_use_supported_core_tooling() -> None:
    tools = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    assert tools["mypy"]["python_version"] == "3.14"
    assert tools["ruff"]["target-version"] == "py314"
    hooks = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    (mypy,) = [h for repo in hooks["repos"] for h in repo["hooks"] if h["id"] == "mypy"]
    assert mypy["language_version"] == "python3.14"
    assert "homeassistant-stubs==2026.8.0" in mypy["additional_dependencies"]


def test_gate_matching_rejects_suffixed_command() -> None:
    """A gate with extra flags (e.g. --ignore) must not satisfy the exact match."""
    steps: list[dict[str, object]] = [
        {
            "name": "Run ruff check",
            "if": "always()",
            "run": "ruff check custom_components/embymedia tests --ignore E501",
        }
    ]
    assert _gate_matches(steps, REQUIRED_GATES["ruff_check"]) == []


def test_yaml_dependency_declared_in_requirements_test() -> None:
    root = WORKFLOW.parent.parent.parent
    shared_name = "requirements_test_base.txt"
    pinned_requirements = (root / "requirements_test.txt").read_text(encoding="utf-8")
    assert f"-r {shared_name}" in pinned_requirements.splitlines()
    requirements = (root / shared_name).read_text(encoding="utf-8")
    names = {
        line.split("==")[0].split(">=")[0].split("<")[0].strip().lower()
        for line in requirements.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "pyyaml" in names, "shared test requirements must declare PyYAML explicitly"


def test_pytest_keeps_coverage_threshold() -> None:
    gate = _gate_steps(REQUIRED_GATES["pytest"], "test")
    assert len(gate) == 1
    assert any(PYTEST_THRESHOLD in line for line in _run_lines(gate[0]))


def test_no_gate_is_continue_on_error() -> None:
    for name, command in REQUIRED_GATES.items():
        job = _gate_job(name)
        assert not _job(job).get("continue-on-error"), f"{job} is continue-on-error"
        for step in _gate_steps(command, job):
            assert not step.get("continue-on-error"), f"{name} is continue-on-error"


def test_each_gate_runs_even_after_earlier_failure() -> None:
    for name, command in REQUIRED_GATES.items():
        for step in _gate_steps(command, _gate_job(name)):
            condition = str(step.get("if", ""))
            assert "always()" in condition, (
                f"{name} must use an always() condition so an earlier failure "
                f"does not skip it; got if={condition!r}"
            )


def test_job_prints_resolved_versions() -> None:
    version_steps = [
        s
        for s in _steps()
        if "python" in str(s.get("run", "")).lower()
        and "homeassistant" in str(s.get("run", "")).lower()
        and "pytest-homeassistant-custom-component" in str(s.get("run", "")).lower()
    ]
    assert version_steps, "no step prints Python, HA and pytest-homeassistant versions"
