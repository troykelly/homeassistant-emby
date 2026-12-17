"""Structural checks for the declared Home Assistant Core lanes in CI (#362).

Issue #362 asks for the *declared minimum* and *current* Core lanes to be run as
release acceptance evidence. These tests parse ``.github/workflows/test.yml``
and assert that:

- a dedicated Core-lane job exists and is a required gate (not continue-on-error);
- the lane named ``minimum`` tests the Home Assistant version the repository
  declares as its floor in ``hacs.json``;
- every lane runs the same full test gate as the pinned lane, against the
  Home Assistant test plugin version pinned for that lane;
- every lane's extra requirement specifiers reach pip as separate, quote-free
  arguments, so the lane installs the versions it declares;
- the workflow records why the legacy plugin cannot test current stable Core
  and points to the separate official-plugin acceptance procedure.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import cast

import pytest
import yaml
from packaging.requirements import InvalidRequirement, Requirement

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
HACS = REPO_ROOT / "hacs.json"

LANE_JOB = "core-lanes"
MINIMUM_LANE = "minimum"
PYTEST_GATE = (
    "pytest tests/ --cov=custom_components.embymedia --cov-report=xml --cov-fail-under=100"
)
HA_VERSION = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}$")
# The lane environment the test install-script run provides, mirroring the
# `env:` block of the core-lanes job.
LANE_ENV = {"HA_VERSION": "2026.8.0", "PLUGIN_VERSION": "0.13.354"}


def _extra_deps(lane: dict[str, object]) -> str:
    """The lane's extra pip specifiers, exactly as the workflow stores them."""
    extra = lane.get("extra-deps", "")
    assert isinstance(extra, str), f"lane {lane.get('name')!r} must declare extra-deps as a string"
    return extra


def _install_scripts() -> list[str]:
    """Every ``run`` script of the core-lanes job that installs packages."""
    outs: list[str] = []
    for step in _steps(_job(LANE_JOB)):
        run = step.get("run")
        if isinstance(run, str) and "pip install" in run:
            outs.append(run)
    return outs


def _shim(directory: Path, name: str, log: Path) -> Path:
    """A ``python``/``pip`` stand-in that records its arguments and succeeds."""
    path = directory / name
    path.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>' + f' "{log}"' + "\nexit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _run_install_script(script: str, extra_deps: str) -> list[list[str]]:
    """Run one lane install script against pip/python shims.

    Returns the argument lists of every ``pip install`` invocation the script
    made, so tests can assert exactly what pip would have been asked to
    install.
    """
    bash = shutil.which("bash")
    if bash is None:  # pragma: no cover - bash exists on every CI runner
        pytest.skip("bash is required to run the workflow install script")

    with tempfile.TemporaryDirectory(prefix="embymedia-lane-") as tmp:
        root = Path(tmp)
        log = root / "pip-args.log"
        _shim(root, "python", log)
        _shim(root, "pip", log)

        env = dict(os.environ)
        env["PATH"] = f"{root}{os.pathsep}{env['PATH']}"
        env.update(LANE_ENV)
        env["EXTRA_DEPS"] = extra_deps

        completed = subprocess.run(
            [bash, "-e", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert completed.returncode == 0, (
            f"lane install script failed:\n{completed.stdout}\n{completed.stderr}"
        )

        invocations = [
            line.split() for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        # The shims record "$*": the arguments only, without the program name.
        return [args for args in invocations if args and args[0] == "install"]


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


def test_declared_floor_has_per_entry_device_registry() -> None:
    """The supported floor must split shared Emby client devices (#352)."""
    assert _declared_floor() == LANE_ENV["HA_VERSION"]
    assert _lane(MINIMUM_LANE)["plugin"] == LANE_ENV["PLUGIN_VERSION"]


def test_python_package_metadata_matches_the_core_floor() -> None:
    """Core 2026.8.0 requires Python 3.14.2, even though legacy tests run on 3.13."""
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["requires-python"] == ">=3.14.2"
    assert "Programming Language :: Python :: 3.13" not in project["classifiers"]


def test_minimum_lane_tests_the_declared_floor() -> None:
    lane = _lane(MINIMUM_LANE)
    assert lane["homeassistant"] == _declared_floor(), (
        "the minimum Core lane must test the floor declared in hacs.json"
    )
    assert isinstance(lane["plugin"], str) and lane["plugin"].count(".") == 2, (
        "the minimum Core lane must pin an exact test plugin version"
    )


def test_minimum_lane_uses_python_3142() -> None:
    assert _lane(MINIMUM_LANE)["python-version"] == "3.14.2", (
        "the minimum Core lane must run on the oldest patch version Core 2026.8 supports"
    )


def test_core_lanes_use_a_runner_with_python_3142() -> None:
    assert _job(LANE_JOB)["runs-on"] == "ubuntu-24.04", (
        "setup-python publishes Python 3.14.2 for Ubuntu 24.04, not Ubuntu 26.04"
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
        assert "requirements_test_base.txt" in script, "lane must install the shared test deps"
        assert "requirements_test.txt" not in script, "lane must not install pinned Core deps"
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
# The separate current-stable Core procedure stays recorded next to the lanes
# ---------------------------------------------------------------------------


def test_workflow_records_how_to_test_current_stable_core() -> None:
    comments = [
        line.strip().lstrip("#").strip()
        for line in WORKFLOW.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("#")
    ]
    text = " ".join(comments).lower()
    for needle in (
        "current",
        "sqlalchemy",
        "pytest-homeassistant-custom-component",
        "contributing.md",
        "official",
    ):
        assert needle in text, f"workflow comments must record the test procedure ({needle!r})"


# ---------------------------------------------------------------------------
# The lane install and version-print steps really run, and are not suppressed
# ---------------------------------------------------------------------------

VERSION_TOOLS = ("python", "homeassistant", "pytest-homeassistant-custom-component")
SUPPRESSION_MARKERS = ("|| true", "|| :", "|| exit 0", "||exit 0")


def _version_print_steps() -> list[dict[str, object]]:
    """Lane steps that print the resolved Python, HA and plugin versions."""
    return [
        step
        for step in _steps(_job(LANE_JOB))
        if all(tool in str(step.get("run", "")).lower() for tool in VERSION_TOOLS)
    ]


def _unsuppressible_steps() -> list[dict[str, object]]:
    """The lane's install and version-print steps: they must always run."""
    installs = [
        step for step in _steps(_job(LANE_JOB)) if "pip install" in str(step.get("run", ""))
    ]
    return installs + _version_print_steps()


def test_lane_job_prints_resolved_versions() -> None:
    """The lane evidence must show which versions were actually installed."""
    version_steps = _version_print_steps()
    assert version_steps, (
        "no core-lanes step prints Python, Home Assistant and "
        "pytest-homeassistant-custom-component versions"
    )


def test_lane_install_and_version_steps_are_not_suppressed() -> None:
    """A lane install or version-print step may not swallow its own failure.

    The lane pins are release-acceptance evidence: if the pinned versions are
    not installed, or the installed versions are not printed, the lane went red
    for nothing and the evidence is empty.
    """
    steps = _unsuppressible_steps()
    assert steps, "the lane must install its dependencies and print their versions"
    for step in steps:
        name = str(step.get("name", "<unnamed>"))
        assert not step.get("continue-on-error"), f"{name} is continue-on-error"
        script = str(step.get("run", ""))
        for marker in SUPPRESSION_MARKERS:
            assert marker not in script, f"{name} suppresses failures with {marker!r}"
        condition = str(step.get("if", ""))
        assert condition in ("", "always()"), (
            f"{name} must run unconditionally (if: always() at most), got if={condition!r}"
        )


# ---------------------------------------------------------------------------
# Lane extra-deps reach pip as usable specifiers
# ---------------------------------------------------------------------------


def test_lane_extra_deps_are_pip_parseable_specifiers() -> None:
    """Regression: ``extra-deps: '"pycares<5"'`` made the literal quotes part of
    the environment value, so ``pip install ... ${EXTRA_DEPS}`` failed with
    ``ERROR: Invalid requirement: '"pycares<5"'`` and the minimum lane install
    step (and so the whole minimum lane) went red, although its tests passed."""
    lanes = _lanes()
    assert len(lanes) >= 2, "both declared lanes must be exercised"
    for lane in lanes:
        extra = _extra_deps(lane)
        for specifier in extra.split():
            assert '"' not in specifier and "'" not in specifier, (
                f"lane {lane.get('name')!r} extra-deps {specifier!r} embeds quote "
                "characters; the workflow must store the bare specifier"
            )
            try:
                Requirement(specifier)
            except InvalidRequirement as err:  # pragma: no cover - message only
                raise AssertionError(
                    f"lane {lane.get('name')!r} extra-deps {specifier!r} is not a "
                    f"valid pip requirement: {err}"
                ) from err


def test_minimum_lane_installs_matching_stubs_without_constraining_pycares() -> None:
    """Check types against the supported floor, not the legacy regression Core."""
    assert _extra_deps(_lane(MINIMUM_LANE)).split() == [f"homeassistant-stubs=={_declared_floor()}"]


@pytest.mark.parametrize("extra_deps", ["", "pycares<5", "pycares<5 lru-dict==1.4.1"])
def test_install_script_passes_every_declared_specifier_to_pip(extra_deps: str) -> None:
    """Each declared extra specifier must reach pip as its own, valid argument.

    Regression evidence: with ``extra-deps: '"pycares<5"'`` the install step
    handed pip the single argument ``"pycares<5"`` (quote characters included),
    which pip rejects with ``Invalid requirement``.
    """
    scripts = _install_scripts()
    assert scripts, "the core-lanes job must install its lane dependencies"

    pins = [
        f"homeassistant=={LANE_ENV['HA_VERSION']}",
        f"pytest-homeassistant-custom-component=={LANE_ENV['PLUGIN_VERSION']}",
    ]
    for specifiers in [extra_deps, *(_extra_deps(lane) for lane in _lanes())]:
        declared = specifiers.split()
        for script in scripts:
            invocations = _run_install_script(script, specifiers)
            lane_installs = [args for args in invocations if pins[0] in args]
            assert lane_installs, (
                f"install script never installed its pinned Core and plugin; "
                f"pip was called with {invocations!r}"
            )
            for args in lane_installs:
                for pin in pins:
                    assert pin in args, f"pip was called without {pin!r}: {args!r}"
                extra_args = args[args.index(pins[1]) + 1 :]
                assert extra_args == declared, (
                    f"declared {declared!r} but pip received {extra_args!r} as extra arguments"
                )
                for specifier in extra_args:
                    try:
                        Requirement(specifier)
                    except InvalidRequirement as err:
                        raise AssertionError(
                            f"lane passed an invalid requirement {specifier!r} to pip: {err}"
                        ) from err


def test_install_script_does_not_quote_extra_deps_into_one_argument() -> None:
    """``"${EXTRA_DEPS}"`` would hand pip a single (possibly empty) argument."""
    for script in _install_scripts():
        assert '"${EXTRA_DEPS}"' not in script and "'${EXTRA_DEPS}'" not in script, (
            "the lane extra specifiers must be expanded as separate words, not as "
            "one quoted argument"
        )


def test_install_script_leaves_lane_pins_readable() -> None:
    """The lane pins stay matrix-driven even when the script uses continuations."""
    for script in _install_scripts():
        joined = "".join(script.splitlines())
        assert "${HA_VERSION}" in joined and "${PLUGIN_VERSION}" in joined, (
            "lane pins must come from the matrix values"
        )
