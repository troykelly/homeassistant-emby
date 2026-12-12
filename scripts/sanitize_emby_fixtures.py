"""Build deterministic, allow-listed offline Emby fixtures (#524).

Raw captures are intentionally kept outside the repository. This module copies
only the response fields required by the offline API contract tests and replaces
all identifiers and names with synthetic values before writing anything.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Final

KINDS: Final = ("system_info", "users", "user_views", "items")
SOURCE_VERSION: Final = "4.10.2.0"
SYNTHETIC_ADDRESS: Final = "http://emby.invalid:8096"
SERVER_ID: Final = "00000000000000000000000000000001"
USER_ID: Final = "00000000000000000000000000000002"

ALLOWED_FIELDS: Final[dict[str, frozenset[str]]] = {
    "system_info": frozenset(
        {
            "Id",
            "ServerName",
            "Version",
            "OperatingSystem",
            "HasPendingRestart",
            "IsShuttingDown",
            "HasUpdateAvailable",
            "LocalAddress",
        }
    ),
    "users": frozenset({"Id", "Name", "ServerId", "HasPassword", "HasConfiguredPassword"}),
    "user_views": frozenset(
        {
            "Items",
            "TotalRecordCount",
            "Id",
            "Name",
            "ServerId",
            "Type",
            "CollectionType",
            "IsFolder",
        }
    ),
    "items": frozenset(
        {
            "Items",
            "TotalRecordCount",
            "Id",
            "Name",
            "ServerId",
            "Type",
            "IsFolder",
            "MediaType",
            "RunTimeTicks",
            "UserData",
            "Played",
            "PlayCount",
            "PlaybackPositionTicks",
        }
    ),
}


def disallowed_paths(kind: str, value: object) -> list[str]:
    """Return sorted response field paths not explicitly allow-listed."""
    if kind not in ALLOWED_FIELDS:
        raise KeyError(kind)
    found: set[str] = set()

    def visit(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                child_path = f"{path}.{key}" if path else str(key)
                if key not in ALLOWED_FIELDS[kind]:
                    found.add(child_path)
                else:
                    visit(child, child_path)
        elif isinstance(node, list):
            for child in node:
                visit(child, f"{path}[]")

    visit(value, "")
    return sorted(found)


def _require_scalar(value: object, path: str, expected: type) -> object:
    if not isinstance(value, expected):
        raise ValueError(f"{path} must be {expected.__name__}")
    return value


def _one(raw: dict[str, object], fields: tuple[str, ...], kind: str) -> dict[str, object]:
    """Project one captured object onto the requested safe fields."""
    result: dict[str, object] = {}
    for field in fields:
        if field not in raw:
            continue
        value = raw[field]
        if field == "ServerId":
            result[field] = SERVER_ID
        elif field == "Id":
            result[field] = USER_ID if kind == "users" else "00000000000000000000000000000003"
        elif field == "Name":
            _require_scalar(value, f"{kind}.Name", str)
            result[field] = (
                "Fixture User"
                if kind == "users"
                else ("Fixture Movies" if kind == "user_views" else "Fixture Film")
            )
        elif field == "ServerName":
            _require_scalar(value, f"{kind}.ServerName", str)
            result[field] = "Fixture Server"
        elif field == "LocalAddress":
            _require_scalar(value, f"{kind}.LocalAddress", str)
            result[field] = SYNTHETIC_ADDRESS
        elif field in {"Type", "MediaType", "CollectionType", "OperatingSystem"}:
            value = _require_scalar(value, f"{kind}.{field}", str)
            allowed_values = {
                "Type": {"Movie", "CollectionFolder"},
                "MediaType": {"Video", "Audio"},
                "CollectionType": {
                    "movies",
                    "tvshows",
                    "music",
                    "musicvideos",
                    "homevideos",
                    "boxsets",
                    "books",
                    "photos",
                    "livetv",
                    "playlists",
                },
                "OperatingSystem": {
                    "Linux",
                    "Windows",
                    "Mac OS X",
                    "Unix",
                    "FreeBSD",
                    "Android",
                },
            }
            if value not in allowed_values[field]:
                if field == "Type":
                    raise ValueError("Items[].Type has unexpected enum value")
                raise ValueError(f"{kind}.{field} has unexpected value")
            result[field] = value
        elif field == "UserData":
            if not isinstance(value, dict):
                raise ValueError(f"{kind}.UserData must be an object")
            result[field] = {
                key: _require_scalar(value[key], f"{kind}.UserData.{key}", typ)
                for key, typ in (
                    ("Played", bool),
                    ("PlayCount", int),
                    ("PlaybackPositionTicks", int),
                )
                if key in value
            }
        else:
            expected_types = {
                "HasPassword": bool,
                "HasConfiguredPassword": bool,
                "IsFolder": bool,
                "HasPendingRestart": bool,
                "IsShuttingDown": bool,
                "HasUpdateAvailable": bool,
                "RunTimeTicks": int,
                "MediaType": str,
                "CollectionType": str,
                "OperatingSystem": str,
                "Version": str,
            }
            expected = expected_types.get(field, str)
            result[field] = _require_scalar(value, f"{kind}.{field}", expected)
    return result


def _sanitize_one_kind(kind: str, payload: object) -> object:
    """Sanitize one response for focused validation tests."""
    if kind not in ALLOWED_FIELDS:
        raise KeyError(kind)
    if kind == "users":
        if (
            not isinstance(payload, list)
            or not payload
            or not all(isinstance(user, dict) for user in payload)
        ):
            raise ValueError("users must be a non-empty list of objects")
        return [
            _one(user, ("Id", "Name", "ServerId", "HasPassword", "HasConfiguredPassword"), kind)
            for user in payload
        ]
    if not isinstance(payload, dict):
        raise ValueError(f"{kind} must be an object")
    if kind == "system_info":
        if payload.get("Version") != SOURCE_VERSION:
            raise ValueError("system_info.Version does not match expected source version")
        system_fields = (
            "Id",
            "ServerName",
            "Version",
            "OperatingSystem",
            "HasPendingRestart",
            "IsShuttingDown",
            "HasUpdateAvailable",
            "LocalAddress",
        )
        sanitized = _one(payload, system_fields, kind)
        if "Id" in sanitized:
            sanitized["Id"] = SERVER_ID
        if "LocalAddress" in payload:
            sanitized["LocalAddress"] = SYNTHETIC_ADDRESS
        return sanitized
    entries = payload.get("Items", [])
    if not isinstance(entries, list):
        raise ValueError(f"{kind}.Items must be a list")
    fields: tuple[str, ...] = (
        ("Id", "Name", "ServerId", "Type", "CollectionType", "IsFolder")
        if kind == "user_views"
        else ("Id", "Name", "ServerId", "Type", "IsFolder", "MediaType", "RunTimeTicks", "UserData")
    )
    safe_items: list[dict[str, object]] = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError(f"{kind}.Items must contain objects")
        safe_items.append(_one(item, fields, kind))
    return {"Items": safe_items, "TotalRecordCount": len(safe_items)}


def sanitize_all(raw: dict[str, object]) -> dict[str, object]:
    """Return all four canonical fixtures, rejecting invalid values."""
    if set(raw) != set(KINDS):
        raise ValueError("capture must contain exactly the supported response kinds")
    result: dict[str, object] = {}
    info = raw["system_info"]
    if not isinstance(info, dict):
        raise ValueError("system_info must be an object")
    if info.get("Version") != SOURCE_VERSION:
        raise ValueError("system_info.Version does not match expected source version")
    result["system_info"] = _one(
        info,
        (
            "Id",
            "ServerName",
            "Version",
            "OperatingSystem",
            "HasPendingRestart",
            "IsShuttingDown",
            "HasUpdateAvailable",
        ),
        "system_info",
    )
    result["system_info"]["Id"] = SERVER_ID  # type: ignore[index]
    result["system_info"]["LocalAddress"] = SYNTHETIC_ADDRESS  # type: ignore[index]
    required_system_fields = (
        "Id",
        "ServerName",
        "OperatingSystem",
        "HasPendingRestart",
        "IsShuttingDown",
        "HasUpdateAvailable",
    )
    if any(field not in info for field in required_system_fields):
        raise ValueError("system_info is missing required fields")
    if "LocalAddress" not in info:
        raise ValueError("system_info.LocalAddress is required")

    users = raw["users"]
    if (
        not isinstance(users, list)
        or not users
        or not all(isinstance(user, dict) for user in users)
    ):
        raise ValueError("users must be a non-empty list of objects")
    user_fields = ("Id", "Name", "ServerId", "HasPassword", "HasConfiguredPassword")
    if any(any(field not in user for field in user_fields) for user in users):
        raise ValueError("users contain an object with missing required fields")
    result["users"] = [
        _one(user, ("Id", "Name", "ServerId", "HasPassword", "HasConfiguredPassword"), "users")
        for user in users
    ]

    for kind in ("user_views", "items"):
        payload = raw[kind]
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("Items"), list)
            or not payload["Items"]
            or not all(isinstance(entry, dict) for entry in payload["Items"])
        ):
            raise ValueError(f"{kind}.Items must be a non-empty list of objects")
        item = payload["Items"][0]
        if not isinstance(item, dict):
            raise ValueError(f"{kind}.Items[0] must be an object")
        fields = (
            ("Id", "Name", "ServerId", "Type", "CollectionType", "IsFolder")
            if kind == "user_views"
            else (
                "Id",
                "Name",
                "ServerId",
                "Type",
                "IsFolder",
                "MediaType",
                "RunTimeTicks",
                "UserData",
            )
        )
        safe_item = _one(item, fields, kind)
        if kind == "user_views":
            safe_item["Id"] = "9001"
            safe_item["CollectionType"] = "movies"
            result[kind] = {"Items": [safe_item], "TotalRecordCount": 1}
        else:
            safe_item["Id"] = "9002"
            result[kind] = {"Items": [safe_item], "TotalRecordCount": 1}
    # Preserve source version separately in the canonical manifest.
    return result


def manifest() -> dict[str, object]:
    """Return the stable source and read-only request record."""
    return {
        "emby_server_version": SOURCE_VERSION,
        "read_only_requests": {
            "system_info": "GET /System/Info",
            "users": "GET /Users",
            "user_views": "GET /Users/{UserId}/Views",
            "items": (
                "GET /Users/{UserId}/Items?SortBy=SortName&SortOrder=Ascending&Limit=1"
                "&StartIndex=0&ParentId={ViewId}&IncludeItemTypes=Movie&Recursive=true"
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    """Read captures and write sanitized JSON fixtures to an output directory."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise ValueError("usage: sanitize_emby_fixtures.py RAW_DIR OUTPUT_DIR")
    raw_dir, output_dir = map(Path, args)
    capture_kinds = {path.stem for path in raw_dir.glob("*.json")}
    if capture_kinds != set(KINDS):
        raise KeyError("raw directory contains a missing or unlisted response kind")
    raw: dict[str, object] = {}
    for kind in KINDS:
        raw[kind] = json.loads((raw_dir / f"{kind}.json").read_text(encoding="utf-8"))
    sanitized = sanitize_all(raw)
    output_dir.mkdir(parents=True, exist_ok=True)
    for kind, value in sanitized.items():
        (output_dir / f"{kind}.json").write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8"
        )
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest(), indent=2) + "\n", encoding="utf-8"
    )
    print(f"Sanitized Emby fixtures from {SOURCE_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
