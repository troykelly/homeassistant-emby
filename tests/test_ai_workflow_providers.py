"""Structural checks for the LLAP-backed AI workflows."""

from __future__ import annotations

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
    assert "Review with Claude (via LLAP)" in contents


def test_non_model_project_automation_remains() -> None:
    issue_workflow = _load_workflow("issue-triage.yml")
    jobs = cast(dict[str, object], issue_workflow["jobs"])
    assert "add-to-project" in jobs
