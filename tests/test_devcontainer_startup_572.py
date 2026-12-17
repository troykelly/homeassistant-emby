"""Exercise the devcontainer lifecycle without starting Home Assistant (#572)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


class Startup:
    """Temporary checkout, config and fake command runner."""

    def __init__(self, root: Path) -> None:
        self.repo = root / "checkout"
        self.config = self.repo / "config"
        self.fallback = root / "volume"
        self.runtime = root / "runtime"
        self.bin = root / "bin"
        self.calls = root / "calls"
        self.listener = root / "listener"
        self.version = root / "runtime-version"
        self.python_version = root / "python-version"
        self.python_version.write_text("3.14.2")
        self.bin.mkdir()
        for directory in ("scripts", ".devcontainer", "custom_components/embymedia"):
            (self.repo / directory).mkdir(parents=True)
        shutil.copy(ROOT / "scripts/develop", self.repo / "scripts/develop")
        shutil.copy(ROOT / ".devcontainer/postStartCommand.sh", self.repo / ".devcontainer")
        home = root / "home"
        home.mkdir()
        self.env = {
            **os.environ,
            "HOME": str(home),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HA_FALLBACK_CONFIG_DIR": str(self.fallback),
            "HA_RUNTIME_VENV": str(self.runtime),
            "HA_START_TIMEOUT": "3",
            "CALLS": str(self.calls),
            "LISTENER": str(self.listener),
            "VERSION": str(self.version),
            "PYTHON_VERSION": str(self.python_version),
        }
        self.env.pop("HA_CONFIG_DIR", None)
        self.env.pop("BASH_ENV", None)
        self.executable(self.bin / "sudo", "#!/bin/bash\nexit 99\n")
        self.executable(self.bin / "pip", "#!/bin/bash\nexit 99\n")
        # Prevent even a regression to a bare hass invocation from starting HA.
        self.executable(self.bin / "hass", "#!/bin/bash\nexit 99\n")
        self.executable(
            self.bin / "ss",
            """#!/bin/bash
if [[ "${FAIL_SS:-}" == 1 ]]; then exit 1; fi
if [[ -f "$LISTENER" ]]; then echo listen; fi
""",
        )
        self.executable(
            self.bin / "uv",
            """#!/bin/bash
set -eu
printf 'uv %s\\n' "$*" >> "$CALLS"
case "$1" in
  venv)
    mkdir -p "$HA_RUNTIME_VENV/bin"
    touch "$HA_RUNTIME_VENV/pyvenv.cfg"
    cp "$FAKE_PYTHON" "$HA_RUNTIME_VENV/bin/python"
    cp "$FAKE_HASS" "$HA_RUNTIME_VENV/bin/hass"
    ;;
  pip)
    printf '2026.12.2' > "$VERSION"
    ;;
  *) exit 1 ;;
esac
""",
        )
        fake_python = self.bin / "fake-python"
        self.executable(
            fake_python,
            """#!/bin/bash
if [[ "$*" == *version_info* ]]; then
  cat "$PYTHON_VERSION"
elif [[ -f "$VERSION" ]]; then
  cat "$VERSION"
fi
""",
        )
        fake_hass = self.bin / "fake-hass"
        self.executable(
            fake_hass,
            """#!/bin/bash
printf 'hass %s\\n' "$*" >> "$CALLS"
if [[ "${FAIL_HASS:-}" == 1 ]]; then exit 1; fi
if [[ "${SLOW_HASS:-}" == 1 ]]; then sleep 5; fi
printf 'secret-not-for-terminal\\n'
touch "$LISTENER"
sleep 1
""",
        )
        self.env.update(FAKE_PYTHON=str(fake_python), FAKE_HASS=str(fake_hass))

    @staticmethod
    def executable(path: Path, text: str) -> None:
        path.write_text(text)
        path.chmod(0o755)

    def onboard(self, config: Path, *, done: list[str] | None = None) -> None:
        """Create fake onboarding state and config, with no credentials."""
        storage = config / ".storage"
        storage.mkdir(parents=True)
        (storage / "core.config_entries").write_text('{"data":{"entries":[]}}')
        (storage / "onboarding").write_text(
            json.dumps(
                {
                    "data": {
                        "done": done
                        if done is not None
                        else ["user", "core_config", "integration", "analytics"]
                    }
                }
            )
        )
        (config / "configuration.yaml").write_text("default_config:\n")

    def start(self) -> subprocess.CompletedProcess[str]:
        """Run the actual post-start hook against the isolated runner."""
        return subprocess.run(
            ["bash", str(self.repo / ".devcontainer/postStartCommand.sh")],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def history(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    @property
    def component(self) -> Path:
        return self.config / "custom_components/embymedia"

    def provision(self, version: str) -> None:
        """Simulate a runtime prepared during an earlier start."""
        (self.runtime / "bin").mkdir(parents=True)
        (self.runtime / "pyvenv.cfg").touch()
        shutil.copy(self.bin / "fake-python", self.runtime / "bin/python")
        shutil.copy(self.bin / "fake-hass", self.runtime / "bin/hass")
        self.version.write_text(version)


@pytest.fixture
def startup(tmp_path: Path) -> Startup:
    return Startup(tmp_path)


def test_cold_start_and_repeat(startup: Startup, tmp_path: Path) -> None:
    startup.onboard(startup.config)
    startup.onboard(startup.fallback)
    startup.component.parent.mkdir()
    stale = tmp_path / "old-worktree"
    stale.mkdir()
    (stale / "marker").touch()
    startup.component.symlink_to(stale, target_is_directory=True)

    first = startup.start()
    assert first.returncode == 0, first.stderr
    assert "secret-not-for-terminal" not in first.stdout + first.stderr
    assert startup.component.resolve() == startup.repo / "custom_components/embymedia"
    assert list(stale.iterdir()) == [stale / "marker"]
    assert not (startup.fallback / "custom_components").exists()
    assert startup.history() == [
        f"uv venv --no-project --python >=3.14.2,<3.15 {startup.runtime}",
        f"uv pip install --python {startup.runtime}/bin/python homeassistant==2026.12.2",
        f"hass -c {startup.config}",
    ]
    history = startup.history()
    repeat = startup.start()
    assert repeat.returncode == 0, repeat.stderr
    assert startup.history() == history
    # A later cold start reuses the same runtime, with no new installation.
    subprocess.run(
        ["flock", str(Path(startup.env["HOME"]) / ".cache/homeassistant-emby/start.lock"), "true"],
        check=True,
        timeout=5,
    )
    startup.listener.unlink()
    assert startup.start().returncode == 0
    assert startup.history() == [*history, f"hass -c {startup.config}"]


def test_existing_listener_has_no_side_effects(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.listener.touch()
    assert startup.start().returncode == 0
    assert startup.history() == []
    assert not startup.component.exists()


def test_failed_listener_check_does_not_start_core(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.env["FAIL_SS"] = "1"
    result = startup.start()
    assert result.returncode != 0
    assert "cannot check TCP port 8123" in result.stderr
    assert startup.history() == []


def test_unonboarded_config_is_not_started(startup: Startup) -> None:
    startup.onboard(startup.config, done=["user"])
    startup.onboard(startup.fallback, done=[])
    assert startup.start().returncode == 0
    assert startup.history() == []
    assert not startup.component.exists()


def test_fallback_only_if_onboarded(startup: Startup) -> None:
    startup.onboard(startup.fallback)
    assert startup.start().returncode == 0
    assert startup.history()[-1] == f"hass -c {startup.fallback}"
    assert not startup.config.exists()


def test_explicit_config_takes_precedence(startup: Startup, tmp_path: Path) -> None:
    explicit = tmp_path / "explicit config"
    startup.onboard(explicit)
    startup.onboard(startup.config)
    startup.env["HA_CONFIG_DIR"] = str(explicit)
    assert startup.start().returncode == 0
    assert startup.history()[-1] == f"hass -c {explicit}"
    assert not startup.component.exists()


def test_explicit_config_never_falls_back(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.fallback.mkdir()
    startup.env["HA_CONFIG_DIR"] = str(startup.fallback)
    assert startup.start().returncode == 0
    assert startup.history() == []


@pytest.mark.parametrize("kind", ["directory", "file", "parent-symlink"])
def test_real_directories_and_files_are_preserved(
    startup: Startup, tmp_path: Path, kind: str
) -> None:
    startup.onboard(startup.config)
    if kind == "parent-symlink":
        target = tmp_path / "other-components"
        target.mkdir()
        startup.component.parent.symlink_to(target, target_is_directory=True)
    else:
        startup.component.parent.mkdir()
        if kind == "directory":
            startup.component.mkdir()
            target = startup.component / "marker"
        else:
            target = startup.component
        target.write_text("keep")
    assert startup.start().returncode != 0
    assert startup.history() == []
    if kind == "parent-symlink":
        assert startup.component.parent.is_symlink()
        assert not list(target.iterdir())
    else:
        assert not startup.component.is_symlink()
        assert target.read_text() == "keep"


def test_broken_link_is_replaced(startup: Startup, tmp_path: Path) -> None:
    startup.onboard(startup.config)
    startup.component.parent.mkdir()
    startup.component.symlink_to(tmp_path / "missing", target_is_directory=True)
    assert startup.start().returncode == 0
    assert startup.component.resolve() == startup.repo / "custom_components/embymedia"


def test_newer_runtime_is_not_downgraded(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.provision("2027.1.0")
    assert startup.start().returncode == 0
    assert startup.history() == [f"hass -c {startup.config}"]


def test_newer_config_is_not_downgraded(startup: Startup) -> None:
    startup.onboard(startup.config)
    (startup.config / ".HA_VERSION").write_text("2027.1.0")
    startup.provision("2026.12.2")
    assert startup.start().returncode != 0
    assert startup.history() == []


def test_older_runtime_is_updated(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.provision("2026.2.3")
    assert startup.start().returncode == 0
    assert startup.history()[0] == (
        f"uv pip install --python {startup.runtime}/bin/python homeassistant==2026.12.2"
    )


def test_unsupported_python_is_not_modified(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.provision("2026.12.2")
    startup.python_version.write_text("3.14.1")
    assert startup.start().returncode != 0
    assert startup.history() == []


def test_failed_process_reports_failure_without_output(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.env["FAIL_HASS"] = "1"
    first = startup.start()
    assert first.returncode != 0
    del startup.env["FAIL_HASS"]
    assert startup.start().returncode == 0


def test_start_timeout_does_not_allow_duplicate_process(startup: Startup) -> None:
    startup.onboard(startup.config)
    startup.env["SLOW_HASS"] = "1"
    startup.env["HA_START_TIMEOUT"] = "1"
    assert startup.start().returncode != 0
    assert startup.start().returncode == 0
    assert sum(line.startswith("hass ") for line in startup.history()) == 1


def test_container_dependencies_are_separate() -> None:
    dockerfile = (ROOT / ".devcontainer/Dockerfile").read_text()
    create = (ROOT / ".devcontainer/postCreateCommand.sh").read_text()
    start = (ROOT / ".devcontainer/postStartCommand.sh").read_text()
    settings = json.loads((ROOT / ".devcontainer/devcontainer.json").read_text())
    assert "pytest-homeassistant-custom-component" not in dockerfile
    assert "ha-venv/bin" not in dockerfile
    assert "scripts/develop" in create and "scripts/develop" in start
    assert (
        "requirements_test.txt" in create
        and 'uv pip install --python "$DEV_VENV/bin/python"' in create
    )
    assert "pip install" not in start
    assert (
        "ha-dev-venv/bin/python"
        in settings["customizations"]["vscode"]["settings"]["python.defaultInterpreterPath"]
    )
