#!/usr/bin/env python3
"""Select the PR review route, and finish the review only on the fallback route."""

from __future__ import annotations

import http.client
import json
import os
import sys
from pathlib import Path
from typing import cast

LLAP_HOST = "llap.sy1.ovh.aperim.net"
SONNET = "claude-sonnet-5-5"
SOL = "gpt-6.2-sol"
EXHAUSTED = "SUBSCRIPTION_ONLY_ROUTING_EXHAUSTED"
MAX_RESPONSE_BYTES = 1_048_576
JsonObject = dict[str, object]


class RouteError(ValueError):
    """An unusable route or response; do not attempt another review."""


def _unique_object(pairs: list[tuple[str, object]]) -> JsonObject:
    data: JsonObject = {}
    for key, value in pairs:
        if key in data:
            raise RouteError("LLAP JSON contains duplicate keys")
        data[key] = value
    return data


def _json_object(raw: str | bytes) -> JsonObject:
    data: object = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise RouteError("Expected a JSON object")
    return cast(JsonObject, data)


def _post(path: str, payload: JsonObject, token: str, *, timeout: int) -> tuple[int, JsonObject]:
    # HTTPSConnection does not follow redirects or honour ambient proxy settings.
    conn = http.client.HTTPSConnection(LLAP_HOST, timeout=timeout)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if path == "/v1/messages":
        headers["anthropic-version"] = "2023-06-01"
    try:
        conn.request("POST", path, json.dumps(payload).encode(), headers)
        response = conn.getresponse()
        body = response.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, http.client.HTTPException):
        raise RouteError("LLAP transport failed") from None
    finally:
        conn.close()
    if len(body) > MAX_RESPONSE_BYTES:
        raise RouteError("LLAP response exceeded the size limit")
    try:
        return response.status, _json_object(body)
    except (ValueError, RecursionError):
        raise RouteError(f"Invalid LLAP response (HTTP {response.status})") from None


def _structured_review(response: JsonObject) -> JsonObject:
    choices = response.get("choices")
    if (
        "error" in response
        or response.get("model") != SOL
        or not isinstance(choices, list)
        or len(choices) != 1
    ):
        raise RouteError("LLAP did not return exactly one completion from the fallback model")
    choice: object = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise RouteError("LLAP fallback did not finish normally")
    message: object = choice.get("message")
    if (
        not isinstance(message, dict)
        or message.get("role") != "assistant"
        or message.get("refusal") is not None
        or "tool_calls" in message
        or "function_call" in message
    ):
        raise RouteError("LLAP fallback did not return an assistant answer without tools")
    content = message.get("content")
    if not isinstance(content, str):
        raise RouteError("LLAP fallback did not return JSON text")
    try:
        return _json_object(content)
    except (ValueError, RecursionError):
        raise RouteError("LLAP fallback did not return a valid JSON object") from None


def run(prompt_file: Path, schema_file: Path, result_file: Path) -> str:
    """Keep Claude on a healthy probe; allow one alternate request on exhaustion."""
    token = os.environ.get("LLAP_API_TOKEN", "")
    if os.environ.get("LLAP_API_URL") != f"https://{LLAP_HOST}" or not token.startswith("prx-"):
        raise RouteError("A trusted LLAP origin and dedicated proxy key are required")

    # Ask the same Messages route as Claude Code without sending any PR data.
    # Do not infer exhaustion from CLI exit status, stderr, or model text.
    status, probe = _post(
        "/v1/messages",
        {"model": SONNET, "max_tokens": 16, "messages": [{"role": "user", "content": "Say OK."}]},
        token,
        timeout=25,
    )
    if (
        status == 200
        and probe.get("type") == "message"
        and probe.get("model") == SONNET
        and "error" not in probe
    ):
        return SONNET
    error = probe.get("error")
    if status != 503 or not isinstance(error, dict) or error.get("code") != EXHAUSTED:
        raise RouteError(f"LLAP Sonnet probe failed (HTTP {status}); fallback not permitted")

    print(f"LLAP confirmed {EXHAUSTED} for {SONNET}; trying {SOL} once.", file=sys.stderr)
    status, completion = _post(
        "/v1/chat/completions",
        {
            "model": SOL,
            "messages": [{"role": "user", "content": prompt_file.read_bytes().decode("utf-8")}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "pr_review",
                    "strict": True,
                    "schema": _json_object(schema_file.read_bytes()),
                },
            },
            "max_completion_tokens": 16384,
        },
        token,
        timeout=120,
    )
    if status != 200:
        raise RouteError(f"LLAP fallback failed (HTTP {status})")
    # Use the identical result contract and trusted review-apply validator.
    output = _structured_review(completion)
    result_file.write_text(json.dumps({"is_error": False, "structured_output": output}), "utf-8")
    return SOL


def main(prompt_file: Path, schema_file: Path, result_file: Path) -> int:
    """Print only the successful model ID to stdout, never the response."""
    try:
        print(run(prompt_file, schema_file, result_file))
    except RouteError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ValueError, OSError, RecursionError):
        print("Could not read review inputs or write the LLAP result", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
