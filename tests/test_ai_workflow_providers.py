"""Structural checks for the LLAP-backed AI workflows."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import cast

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
PROVIDER_WORKFLOWS = ("pr-review.yml", "issue-triage.yml")
DIRECT_ACTION = "grll/claude-code-action"
LEGACY_CLAUDE_SECRETS = (
    "CLAUDE_ACCESS_TOKEN",
    "CLAUDE_REFRESH_TOKEN",
    "CLAUDE_EXPIRES_AT",
    "SECRETS_ADMIN_PAT",
)
LLAP_ACTION = "./.github/actions/llap-claude"
ACTION_FILE = WORKFLOWS.parent / "actions" / "llap-claude" / "action.yml"
LLAP_ORIGIN = "https://llap.sy1.ovh.aperim.net"
LLAP_CREDENTIALS = ("LLAP_API_URL", "LLAP_API_TOKEN")


def _load_workflow(name: str) -> dict[str, object]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[str, object], loaded)


def _walk_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [
            text for key, item in value.items() for text in _walk_strings(key) + _walk_strings(item)
        ]
    if isinstance(value, list):
        return [text for item in value for text in _walk_strings(item)]
    return []


def test_ai_workflows_use_llap_without_direct_provider_credentials() -> None:
    for name in PROVIDER_WORKFLOWS:
        workflow = _load_workflow(name)
        contents = "\n".join(_walk_strings(workflow))
        assert DIRECT_ACTION not in contents, f"{name} calls the direct Claude action"
        for secret in LEGACY_CLAUDE_SECRETS:
            assert secret not in contents, f"{name} uses legacy secret {secret}"

        assert LLAP_ACTION in contents, f"{name} does not use the LLAP composite action"
        for credential in LLAP_CREDENTIALS:
            assert credential in contents, f"{name} does not pass LLAP credential {credential}"


def test_claude_cli_name_is_allowed_when_action_uses_llap() -> None:
    workflow = _load_workflow("pr-review.yml")
    contents = "\n".join(_walk_strings(workflow))
    assert LLAP_ACTION in contents
    assert "Review with Claude (via LLAP, no tools)" in contents


def test_review_routes_join_at_the_existing_apply_step() -> None:
    jobs = cast(dict[str, dict[str, object]], _load_workflow("pr-review.yml")["jobs"])
    steps = cast(list[dict[str, object]], jobs["review"]["steps"])
    route = next(step for step in steps if step.get("id") == "review_route")
    claude = next(step for step in steps if step.get("uses") == LLAP_ACTION)
    post = next(step for step in steps if "review-apply" in str(step.get("run", "")))
    assert steps.index(route) < steps.index(claude) < steps.index(post)
    assert route["timeout-minutes"] == 4
    assert "continue-on-error" not in route and "continue-on-error" not in claude
    assert "env -i" in str(route["run"])
    assert "GH_TOKEN" not in str(route)
    assert "steps.review_route.outputs.model == 'claude-sonnet-5-5'" in str(claude["if"])
    assert "if" not in post  # Default success() gate must cover both routes.
    assert "steps.review_route.outputs.model" in str(post["env"])
    assert "llap_review" not in str(_load_workflow("issue-triage.yml"))


def test_non_model_project_automation_remains() -> None:
    issue_workflow = _load_workflow("issue-triage.yml")
    jobs = cast(dict[str, object], issue_workflow["jobs"])
    assert "add-to-project" in jobs


def _ai_steps(name: str) -> list[dict[str, object]]:
    workflow = _load_workflow(name)
    jobs = cast(dict[str, dict[str, object]], workflow["jobs"])
    return [
        step
        for job in jobs.values()
        for step in cast(list[dict[str, object]], job.get("steps", []))
        if str(step.get("uses", "")).endswith("llap-claude")
    ]


def test_llap_steps_are_bounded_and_review_skips_forks() -> None:
    for name in PROVIDER_WORKFLOWS:
        steps = _ai_steps(name)
        assert steps, f"{name} has no LLAP step"
        for step in steps:
            assert step["uses"] == LLAP_ACTION
            assert "timeout-minutes" in step, f"{name} LLAP step has no wall-clock limit"
    jobs = cast(dict[str, dict[str, object]], _load_workflow("pr-review.yml")["jobs"])
    condition = str(jobs["review"]["if"])
    assert "github.event.pull_request.head.repo.full_name == github.repository" in condition


def test_action_pins_llap_origin_and_isolates_environment() -> None:
    text = ACTION_FILE.read_text(encoding="utf-8")
    assert f"LLAP_TRUSTED_ORIGIN: {LLAP_ORIGIN}" in text
    assert '"$LLAP_API_URL" != "$LLAP_TRUSTED_ORIGIN"' in text
    assert "env -i" in text, "Claude must run with a clean environment"
    isolated = text.split("env -i", 1)[1]
    assert "ANTHROPIC_API_KEY" not in isolated
    assert "GH_TOKEN" not in text, "the model process must not hold a GitHub token"
    for flag in ('--tools ""', "--restricted", "--strict-mcp-config", '--setting-sources ""'):
        assert flag in isolated, f"Claude must run with {flag}"
    assert 'HOME="$jail/home"' in isolated, "Claude must run with an isolated home"
    assert ".result // empty" not in text, "free-form model text must not reach the log"


def test_only_trusted_steps_hold_the_github_token() -> None:
    for name in PROVIDER_WORKFLOWS:
        for step in _ai_steps(name):
            inputs = cast(dict[str, object], step.get("with", {}))
            assert "github-token" not in inputs, f"{name} gives the model a GitHub token"
            assert "allowed-tools" not in inputs, f"{name} gives the model tools"


def test_untrusted_event_text_is_not_interpolated_into_scripts() -> None:
    for name in PROVIDER_WORKFLOWS:
        workflow = _load_workflow(name)
        jobs = cast(dict[str, dict[str, object]], workflow["jobs"])
        for job in jobs.values():
            for step in cast(list[dict[str, object]], job.get("steps", [])):
                run = str(step.get("run", ""))
                assert "github.event" not in run, f"{name} interpolates event data into a script"


def test_each_workflow_wires_both_llap_credentials_to_the_action() -> None:
    """Each workflow must pass its URL and token to the LLAP composite action."""
    for name in PROVIDER_WORKFLOWS:
        steps = _ai_steps(name)
        assert steps, f"{name} has no LLAP step"
        for step in steps:
            inputs = cast(dict[str, object], step.get("with", {}))
            assert inputs.get("llap-api-url") == "${{ vars.LLAP_API_URL }}", name
            assert inputs.get("llap-api-token") == "${{ secrets.LLAP_API_TOKEN }}", name


def test_llap_action_fails_closed_without_credentials() -> None:
    """Issue #532: execute the guard script and require failure for missing credentials."""
    action = yaml.safe_load(ACTION_FILE.read_text(encoding="utf-8"))
    assert isinstance(action, dict)
    runs = cast(dict[str, object], action["runs"])
    steps = cast(list[dict[str, object]], cast(dict[str, object], runs)["steps"])
    guard = next(step for step in steps if step.get("name") == "Check LLAP configuration")
    script = str(guard["run"])
    trusted_environment = os.environ | {
        "LLAP_API_URL": LLAP_ORIGIN,
        "LLAP_API_TOKEN": "prx-test-token",
        "LLAP_TRUSTED_ORIGIN": LLAP_ORIGIN,
    }
    valid = subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=trusted_environment,
    )
    assert valid.returncode == 0, "valid LLAP credentials must pass the action guard"

    for missing in ("LLAP_API_URL", "LLAP_API_TOKEN"):
        environment = trusted_environment | {missing: ""}
        result = subprocess.run(
            ["bash", "-c", script],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        assert result.returncode != 0, f"the action must fail when {missing} is empty"


def test_llap_action_does_not_fall_back_to_vendor_credentials() -> None:
    """The executed model step must use LLAP credentials, never a vendor key."""
    action = yaml.safe_load(ACTION_FILE.read_text(encoding="utf-8"))
    assert isinstance(action, dict)
    runs = cast(dict[str, object], action["runs"])
    steps = cast(list[dict[str, object]], cast(dict[str, object], runs)["steps"])
    model_step = next(step for step in steps if step.get("name", "").startswith("Run Claude Code"))
    environment = cast(dict[str, object], model_step.get("env", {}))
    assert environment.get("LLAP_API_URL") == "${{ inputs.llap-api-url }}"
    assert environment.get("LLAP_API_TOKEN") == "${{ inputs.llap-api-token }}"
    script = str(model_step["run"])
    command = shlex.split(script.replace("\\\\\n", " "))
    env_index = command.index("env")
    assert command[env_index + 1] == "-i"
    claude_index = command.index("claude", env_index + 2)
    clean_environment = command[env_index + 2 : claude_index]
    assert "ANTHROPIC_BASE_URL=$LLAP_API_URL" in clean_environment
    assert "ANTHROPIC_AUTH_TOKEN=$LLAP_API_TOKEN" in clean_environment
    assert not any(entry.startswith("ANTHROPIC_API_KEY=") for entry in clean_environment)
