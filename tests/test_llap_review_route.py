"""Offline tests for bounded LLAP PR review routing and response handling."""

from __future__ import annotations

import http.client
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
ORIGIN = "https://llap.sy1.ovh.aperim.net"
SONNET = "claude-sonnet-5-5"
SOL = "gpt-6.2-sol"
CAPACITY = {"error": {"code": "SUBSCRIPTION_ONLY_ROUTING_EXHAUSTED"}}
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "verdict": {"type": "string", "enum": ["approve", "comment", "request_changes"]},
    },
    "required": ["summary", "verdict"],
    "additionalProperties": False,
}
PROMPT = "Harmless review prompt\n<<<UNTRUSTED DIFF>>>\n+text\n"
REVIEW = {"summary": "Please fix the example", "verdict": "request_changes"}


class FakeResponse:
    def __init__(self, status: int, body: object) -> None:
        self.status = status
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self, amount: int) -> bytes:
        return self.body[:amount]


class FakeGateway:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object], dict[str, str]]] = []
        self.responses: list[FakeResponse] = []

    def connect(self, host: str, *, timeout: int) -> FakeGateway:
        assert host == "llap.sy1.ovh.aperim.net"
        assert 0 < timeout <= 120
        return self

    def request(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> None:
        assert method == "POST"
        self.requests.append((path, cast(dict[str, object], json.loads(body)), headers))

    def getresponse(self) -> FakeResponse:
        return self.responses.pop(0)

    def close(self) -> None:
        pass


@pytest.fixture
def script_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    yield
    sys.modules.pop("llap_review", None)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> FakeGateway:
    gateway = FakeGateway()
    monkeypatch.setenv("LLAP_API_URL", ORIGIN)
    monkeypatch.setenv("LLAP_API_TOKEN", "prx-test")
    monkeypatch.setattr(http.client, "HTTPSConnection", gateway.connect)
    return gateway


def completion(content: str = json.dumps(REVIEW)) -> dict[str, object]:
    return {
        "model": SOL,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
    }


def test_healthy_sonnet_keeps_claude_route(
    script_dir: None, gateway: FakeGateway, tmp_path: Path
) -> None:
    import llap_review

    gateway.responses.append(FakeResponse(200, {"model": SONNET, "type": "message"}))
    assert llap_review.run(tmp_path / "unused", tmp_path / "unused", tmp_path / "result") == SONNET
    [(path, body, headers)] = gateway.requests
    assert path == "/v1/messages"
    assert body["model"] == SONNET
    assert PROMPT not in json.dumps(body)
    assert "tools" not in body
    assert headers["Authorization"] == "Bearer prx-test"
    assert not (tmp_path / "result").exists()


def test_only_confirmed_sonnet_exhaustion_routes_same_review_to_sol(
    script_dir: None, gateway: FakeGateway, tmp_path: Path
) -> None:
    import llap_review

    gateway.responses.extend([FakeResponse(503, CAPACITY), FakeResponse(200, completion())])
    prompt, schema, result = tmp_path / "prompt", tmp_path / "schema", tmp_path / "result"
    prompt.write_bytes(PROMPT.encode())
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    assert llap_review.run(prompt, schema, result) == SOL
    assert [path for path, _, _ in gateway.requests] == ["/v1/messages", "/v1/chat/completions"]
    _, body, headers = gateway.requests[1]
    assert body == {
        "model": SOL,
        "messages": [{"role": "user", "content": PROMPT}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "pr_review", "strict": True, "schema": SCHEMA},
        },
        "max_completion_tokens": 16384,
    }
    assert headers["Authorization"] == "Bearer prx-test"
    assert json.loads(result.read_text(encoding="utf-8")) == {
        "is_error": False,
        "structured_output": REVIEW,
    }


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, CAPACITY),
        (403, CAPACITY),
        (429, CAPACITY),
        (500, CAPACITY),
        (302, CAPACITY),
        (503, {"error": {"message": "SUBSCRIPTION_ONLY_ROUTING_EXHAUSTED"}}),
        (503, b"not JSON"),
        (200, CAPACITY),
        (200, {"model": "other", "type": "message"}),
    ],
)
def test_other_probe_failures_never_route_to_sol(
    script_dir: None, gateway: FakeGateway, tmp_path: Path, status: int, body: object
) -> None:
    import llap_review

    gateway.responses.append(FakeResponse(status, body))
    with pytest.raises(llap_review.RouteError):
        llap_review.run(tmp_path / "unused", tmp_path / "unused", tmp_path / "result")
    assert len(gateway.requests) == 1
    assert not (tmp_path / "result").exists()


@pytest.mark.parametrize(
    ("key", "value"),
    [("LLAP_API_URL", ORIGIN + "/"), ("LLAP_API_TOKEN", ""), ("LLAP_API_TOKEN", "vendor-key")],
)
def test_credentials_fail_before_network(
    script_dir: None,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    key: str,
    value: str,
) -> None:
    import llap_review

    monkeypatch.setenv(key, value)
    with pytest.raises(llap_review.RouteError):
        llap_review.run(tmp_path / "unused", tmp_path / "unused", tmp_path / "result")
    assert not gateway.requests


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (503, CAPACITY),
        (200, {**completion(), "model": "gpt-other"}),
        (200, {**completion(), "choices": []}),
        (200, {**completion(), "choices": [{"finish_reason": "length"}]}),
        (200, completion("```json\n{}\n```")),
        (200, completion('{"summary":"x","verdict":"request_changes","verdict":"approve"}')),
        (
            200,
            {
                "model": SOL,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(REVIEW),
                            "refusal": "refused",
                        },
                    }
                ],
            },
        ),
        (
            200,
            {
                "model": SOL,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(REVIEW),
                            "tool_calls": [{"id": "tool"}],
                        },
                    }
                ],
            },
        ),
    ],
)
def test_bad_fallback_never_retries_or_writes(
    script_dir: None, gateway: FakeGateway, tmp_path: Path, status: int, body: object
) -> None:
    import llap_review

    gateway.responses.extend([FakeResponse(503, CAPACITY), FakeResponse(status, body)])
    prompt, schema, result = tmp_path / "prompt", tmp_path / "schema", tmp_path / "result"
    prompt.write_text(PROMPT, encoding="utf-8")
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    with pytest.raises(llap_review.RouteError):
        llap_review.run(prompt, schema, result)
    assert len(gateway.requests) == 2
    assert not result.exists()
