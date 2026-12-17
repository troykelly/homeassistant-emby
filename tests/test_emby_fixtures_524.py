"""Offline contract tests against sanitized stable Emby fixtures (#524).

The fixtures in ``tests/fixtures/emby_4_10_2_0`` were captured from read-only
GETs against a throwaway Emby Server 4.10.2.0 instance with a synthetic
library, then rebuilt by ``scripts/sanitize_emby_fixtures.py`` from an
allow-list of fields with synthetic ids and names. These tests:

- reject any committed fixture field outside the allow-list;
- reject values that look like addresses, paths or non-synthetic ids;
- record and check the server version the fixtures came from;
- feed every fixture through ``EmbyClient`` with only the aiohttp transport
  mocked, so the client's parsing contract is exercised offline.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NotRequired, TypedDict, cast, get_type_hints
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    EmbyBrowseItem,
    EmbyItemsResponse,
    EmbyLibraryItem,
    EmbyServerInfo,
    EmbyUser,
)
from scripts import sanitize_emby_fixtures as sanitizer

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "emby_4_10_2_0"
SOURCE_VERSION = "4.10.2.0"
KINDS = ("system_info", "users", "user_views", "items")


def _fixture(kind: str) -> object:
    payload: object = json.loads((FIXTURE_DIR / f"{kind}.json").read_text(encoding="utf-8"))
    return payload


def _object(payload: object) -> dict[str, object]:
    assert isinstance(payload, dict)
    return cast(dict[str, object], payload)


def _array(payload: object) -> list[object]:
    assert isinstance(payload, list)
    return cast(list[object], payload)


def _first_item(payload: object) -> dict[str, object]:
    return _object(_array(_object(payload)["Items"])[0])


def _string(payload: object) -> str:
    assert isinstance(payload, str)
    return payload


def _manifest() -> dict[str, object]:
    return _object(_fixture("manifest"))


# ---------------------------------------------------------------------------
# Allow-list enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_committed_fixture_has_only_allow_listed_fields(kind: str) -> None:
    assert sanitizer.disallowed_paths(kind, _fixture(kind)) == []


def test_allow_list_check_rejects_an_extra_field() -> None:
    tampered = _array(_fixture("users"))
    user = _object(tampered[0])
    user["LastLoginDate"] = "2026-01-01T00:00:00Z"
    user["Policy"] = {"IsAdministrator": True}
    assert sanitizer.disallowed_paths("users", tampered) == [
        "[].LastLoginDate",
        "[].Policy",
    ]


def test_allow_list_check_rejects_extra_nested_field() -> None:
    tampered = _fixture("items")
    item = _first_item(tampered)
    _object(item["UserData"])["LastPlayedDate"] = "2026-01-01T00:00:00Z"
    item["Path"] = "/srv/media/x.mkv"
    assert sanitizer.disallowed_paths("items", tampered) == [
        "Items[].Path",
        "Items[].UserData.LastPlayedDate",
    ]


def test_allow_list_check_rejects_unknown_kind() -> None:
    with pytest.raises(KeyError):
        sanitizer.disallowed_paths("sessions", {})


# ---------------------------------------------------------------------------
# Value hygiene
# ---------------------------------------------------------------------------

_SYNTHETIC_HEX_ID = re.compile(r"^0{24}[0-9a-f]{8}$")
_SYNTHETIC_NUMERIC_ID = re.compile(r"^9\d{3}$")
_FORBIDDEN = re.compile(
    r"(https?://(?!emby\.invalid[:/]))|(\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b)|(^/)|(\\\\)|(@)",
)


def _strings(node: object, path: str = "") -> list[tuple[str, str]]:
    if isinstance(node, dict):
        out: list[tuple[str, str]] = []
        for key, value in _object(node).items():
            out.extend(_strings(value, f"{path}.{key}" if path else key))
        return out
    if isinstance(node, list):
        out = []
        for value in _array(node):
            out.extend(_strings(value, f"{path}[]"))
        return out
    if isinstance(node, str):
        return [(path, node)]
    return []


@pytest.mark.parametrize("kind", KINDS)
def test_fixture_ids_are_synthetic(kind: str) -> None:
    for path, value in _strings(_fixture(kind)):
        if path.rsplit(".", 1)[-1] in ("Id", "ServerId"):
            assert _SYNTHETIC_HEX_ID.match(value) or _SYNTHETIC_NUMERIC_ID.match(value), (
                path,
                value,
            )


@pytest.mark.parametrize("kind", KINDS)
def test_fixture_names_are_synthetic(kind: str) -> None:
    for path, value in _strings(_fixture(kind)):
        if path.rsplit(".", 1)[-1] in ("Name", "ServerName"):
            assert value.startswith("Fixture "), (path, value)


@pytest.mark.parametrize("kind", KINDS)
def test_fixture_has_no_address_path_or_account_value(kind: str) -> None:
    for path, value in _strings(_fixture(kind)):
        if path == "Version":
            continue
        assert not _FORBIDDEN.search(value), (path, value)


def test_sanitizer_drops_unlisted_fields_and_replaces_ids_and_names() -> None:
    raw: dict[str, object] = {
        "system_info": {
            "Id": "abcdefabcdefabcdefabcdefabcdef12",
            "ServerName": "private-host",
            "Version": SOURCE_VERSION,
            "OperatingSystem": "Linux",
            "HasPendingRestart": False,
            "IsShuttingDown": False,
            "HasUpdateAvailable": True,
            "LocalAddress": "http://10.0.0.5:8096",
            "ProgramDataPath": "/var/lib/emby",
            "WakeOnLanInfo": [{"MacAddress": "AABBCCDDEEFF"}],
        },
        "users": [
            {
                "Id": "1234567890abcdef1234567890abcdef",
                "Name": "Real Person",
                "ServerId": "abcdefabcdefabcdefabcdefabcdef12",
                "HasPassword": True,
                "HasConfiguredPassword": True,
                "LastLoginDate": "2026-12-09T00:17:42Z",
                "Policy": {"IsAdministrator": True},
            }
        ],
        "user_views": {
            "Items": [
                {
                    "Id": "3",
                    "Name": "Home Videos of Real Person",
                    "ServerId": "abcdefabcdefabcdefabcdefabcdef12",
                    "Type": "CollectionFolder",
                    "CollectionType": "movies",
                    "IsFolder": True,
                    "Guid": "053642288c2c473190a22aa47648bf58",
                }
            ],
            "TotalRecordCount": 1,
        },
        "items": {
            "Items": [
                {
                    "Id": "6",
                    "Name": "A Real Film Title",
                    "ServerId": "abcdefabcdefabcdefabcdefabcdef12",
                    "Type": "Movie",
                    "IsFolder": False,
                    "MediaType": "Video",
                    "RunTimeTicks": 50_000_000,
                    "Path": "/srv/media/real.mkv",
                    "UserData": {"Played": False, "LastPlayedDate": "2026-12-01"},
                }
            ],
            "TotalRecordCount": 1,
        },
    }
    result = sanitizer.sanitize_all(raw)
    dumped = json.dumps(result)
    for secret in (
        "private-host",
        "10.0.0.5",
        "/var/lib/emby",
        "AABBCCDDEEFF",
        "Real Person",
        "A Real Film Title",
        "/srv/media",
        "abcdefabcdef",
        "1234567890abcdef",
        "053642288c2c",
        "LastLoginDate",
        "LastPlayedDate",
        "2026-12",
    ):
        assert secret not in dumped, secret
    for kind in KINDS:
        assert sanitizer.disallowed_paths(kind, result[kind]) == []
    # Cross-file references stay consistent after replacement.
    info = _object(result["system_info"])
    user = _object(_array(result["users"])[0])
    item = _first_item(result["items"])
    server_id = info["Id"]
    assert user["ServerId"] == server_id
    assert item["ServerId"] == server_id
    assert info["Version"] == SOURCE_VERSION
    assert info["LocalAddress"] == sanitizer.SYNTHETIC_ADDRESS
    # Id shape is preserved: 32-hex stays 32-hex, numeric stays numeric.
    assert _SYNTHETIC_HEX_ID.match(_string(user["Id"]))
    assert _SYNTHETIC_NUMERIC_ID.match(_string(item["Id"]))


@pytest.mark.parametrize("present_kinds", [(), ("system_info",), KINDS[:-1]])
def test_sanitizer_rejects_missing_kinds(present_kinds: tuple[str, ...]) -> None:
    raw = {kind: _fixture(kind) for kind in present_kinds}
    with pytest.raises(ValueError, match="exactly"):
        sanitizer.sanitize_all(raw)


def test_sanitizer_rejects_extra_kind() -> None:
    raw = {kind: _fixture(kind) for kind in KINDS}
    raw["extra"] = {}
    with pytest.raises(ValueError, match="exactly"):
        sanitizer.sanitize_all(raw)


@pytest.mark.parametrize("users", [[], [None]])
def test_sanitizer_rejects_empty_or_malformed_users(users: list[object]) -> None:
    raw = {kind: _fixture(kind) for kind in KINDS}
    raw["users"] = users
    with pytest.raises(ValueError, match="users"):
        sanitizer.sanitize_all(raw)


@pytest.mark.parametrize("kind", ["user_views", "items"])
@pytest.mark.parametrize("items", [[], [None]])
def test_sanitizer_rejects_empty_or_malformed_items(kind: str, items: list[object]) -> None:
    raw = {fixture_kind: _fixture(fixture_kind) for fixture_kind in KINDS}
    raw[kind] = {"Items": items}
    with pytest.raises(ValueError, match=f"{kind}.Items"):
        sanitizer.sanitize_all(raw)


@pytest.mark.parametrize("local_address", [None, {}, [], ""])
def test_sanitizer_rejects_non_string_local_address(local_address: object) -> None:
    raw = {fixture_kind: _fixture(fixture_kind) for fixture_kind in KINDS}
    _object(raw["system_info"])["LocalAddress"] = local_address
    with pytest.raises(ValueError, match=r"system_info.LocalAddress"):
        sanitizer.sanitize_all(raw)


def test_sanitizer_rejects_incomplete_system_info() -> None:
    raw = {fixture_kind: _fixture(fixture_kind) for fixture_kind in KINDS}
    del _object(raw["system_info"])["OperatingSystem"]
    with pytest.raises(ValueError, match="system_info is missing required fields"):
        sanitizer.sanitize_all(raw)


def test_sanitizer_does_not_drop_valid_users() -> None:
    raw = {fixture_kind: _fixture(fixture_kind) for fixture_kind in KINDS}
    users = _array(raw["users"])
    users.append(dict(_object(users[0]), Id="another-user"))
    assert len(_array(sanitizer.sanitize_all(raw)["users"])) == 2


@pytest.mark.parametrize(
    "version", ["9.9.9.9", "https://private.example/?key=secret", "private-host"]
)
def test_sanitizer_rejects_wrong_or_secret_like_version(version: str) -> None:
    raw_all = {kind: _fixture(kind) for kind in KINDS}
    _object(raw_all["system_info"])["Version"] = version
    with pytest.raises(ValueError, match=r"system_info\.Version"):
        sanitizer.sanitize_all(raw_all)


def test_sanitizer_rejects_unexpected_enum_value() -> None:
    raw_all = {kind: _fixture(kind) for kind in KINDS}
    _first_item(raw_all["items"])["Type"] = "Something Private"
    with pytest.raises(ValueError, match="Items\\[\\]\\.Type"):
        sanitizer.sanitize_all(raw_all)


@pytest.mark.parametrize(
    ("kind", "path", "field", "unsafe_value"),
    [
        ("items", ("Items", 0), "MediaType", "https://private.example/api?api_key=secret"),
        ("user_views", ("Items", 0), "CollectionType", "https://private.example/api?token=secret"),
        ("system_info", (), "OperatingSystem", "https://private.example/api?key=secret"),
    ],
)
def test_sanitizer_rejects_secret_like_allowed_string_values(
    kind: str, path: tuple[str | int, ...], field: str, unsafe_value: str
) -> None:
    raw = {fixture_kind: _fixture(fixture_kind) for fixture_kind in KINDS}
    payload: object = raw[kind]
    for part in path:
        payload = _array(payload)[part] if isinstance(part, int) else _object(payload)[part]
    _object(payload)[field] = unsafe_value
    with pytest.raises(ValueError):
        sanitizer.sanitize_all(raw)


def test_sanitizer_rejects_non_scalar_in_copied_field() -> None:
    with pytest.raises(ValueError, match="HasPendingRestart"):
        sanitizer.sanitize_all(
            {
                "system_info": {
                    **_object(_fixture("system_info")),
                    "HasPendingRestart": "private text",
                },
                "users": _fixture("users"),
                "user_views": _fixture("user_views"),
                "items": _fixture("items"),
            }
        )


def test_committed_fixtures_are_a_fixed_point_of_the_sanitizer() -> None:
    committed = {kind: _fixture(kind) for kind in KINDS}
    assert sanitizer.sanitize_all(committed) == committed


# ---------------------------------------------------------------------------
# Source version record
# ---------------------------------------------------------------------------


def test_manifest_records_stable_source_version() -> None:
    manifest = _manifest()
    assert manifest["emby_server_version"] == SOURCE_VERSION
    assert manifest["read_only_requests"] == {
        "system_info": "GET /System/Info",
        "users": "GET /Users",
        "user_views": "GET /Users/{UserId}/Views",
        "items": (
            "GET /Users/{UserId}/Items?SortBy=SortName&SortOrder=Ascending"
            "&Limit=1&StartIndex=0&ParentId={ViewId}&IncludeItemTypes=Movie"
            "&Recursive=true"
        ),
    }


def test_fixture_version_matches_manifest() -> None:
    info = _fixture("system_info")
    assert isinstance(info, dict)
    assert info["Version"] == _manifest()["emby_server_version"]


# ---------------------------------------------------------------------------
# EmbyClient contract (transport mocked, nothing leaves the process)
# ---------------------------------------------------------------------------


def _session_returning(payloads: dict[str, object]) -> MagicMock:
    """Mock aiohttp session whose request() serves fixtures by URL path."""

    def _request(method: str, url: str, **_kwargs: object) -> MagicMock:
        assert method == "GET", "fixtures cover read-only GETs only"
        path = url.removeprefix("http://emby.invalid:8096")
        response = MagicMock()
        response.status = 200
        response.reason = "OK"
        response.json = AsyncMock(return_value=payloads[path])
        response.raise_for_status = MagicMock()
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=None)
        return response

    session = MagicMock()
    session.request = MagicMock(side_effect=_request)
    session.closed = False
    session.close = AsyncMock()
    return session


class FixtureResults(TypedDict):
    """Responses returned by the four fixture-backed reads."""

    system_info: EmbyServerInfo
    users: list[EmbyUser]
    user_views: list[EmbyLibraryItem]
    items: EmbyItemsResponse


async def _run_client() -> tuple[EmbyClient, MagicMock, FixtureResults]:
    users = _fixture("users")
    views = _fixture("user_views")
    user_id = _string(_object(_array(users)[0])["Id"])
    view_id = _string(_first_item(views)["Id"])
    items_path = (
        f"/Users/{user_id}/Items?SortBy=SortName&SortOrder=Ascending&Limit=1"
        f"&StartIndex=0&ParentId={view_id}&IncludeItemTypes=Movie&Recursive=true"
    )
    payloads: dict[str, object] = {
        "/System/Info": _fixture("system_info"),
        "/Users": users,
        f"/Users/{user_id}/Views": views,
        items_path: _fixture("items"),
    }
    with patch("aiohttp.ClientSession") as session_class:
        session = _session_returning(payloads)
        session_class.return_value = session
        client = EmbyClient(host="emby.invalid", port=8096, api_key="fixture-key")
        try:
            results: FixtureResults = {
                "system_info": await client.async_get_server_info(),
                "users": await client.async_get_users(),
                "user_views": await client.async_get_user_views(user_id),
                "items": await client.async_get_items(
                    user_id,
                    parent_id=view_id,
                    include_item_types="Movie",
                    limit=1,
                    recursive=True,
                ),
            }
        finally:
            await client.close()
    return client, session, results


@pytest.mark.asyncio
async def test_client_parses_system_info_fixture() -> None:
    client, _, results = await _run_client()
    info = results["system_info"]
    assert isinstance(info, dict)
    assert info["Version"] == SOURCE_VERSION
    assert client.server_id == info["Id"]
    assert info["ServerName"] == "Fixture Server"
    assert info["HasPendingRestart"] is True
    assert _object(info)["HasUpdateAvailable"] is True


@pytest.mark.asyncio
async def test_client_parses_users_views_and_items_fixtures() -> None:
    _, session, results = await _run_client()
    users = results["users"]
    assert isinstance(users, list)
    assert [u["Name"] for u in users] == ["Fixture User"]
    views = results["user_views"]
    assert isinstance(views, list)
    assert [(v["Name"], v.get("CollectionType")) for v in views] == [("Fixture Movies", "movies")]
    items = results["items"]
    assert isinstance(items, dict)
    assert items["TotalRecordCount"] == 1
    assert [(i["Name"], i["Type"]) for i in items["Items"]] == [("Fixture Film", "Movie")]
    # Every call went over the mocked transport as a GET; no real network.
    assert session.request.call_count == 4
    assert {c.args[0] for c in session.request.call_args_list} == {"GET"}


def _required(typed_dict: type) -> set[str]:
    """Resolve required keys from annotations, including postponed NotRequired."""
    hints = get_type_hints(typed_dict, include_extras=True)
    keys = {
        name
        for name, annotation in hints.items()
        if getattr(annotation, "__origin__", None) is not NotRequired
    }
    assert keys <= set(hints)
    return keys


def test_typed_dict_required_keys_are_present_in_stable_fixtures() -> None:
    """The client's response types must not require fields 4.10.2.0 omits."""
    info = _object(_fixture("system_info"))
    users = _array(_fixture("users"))
    views = _fixture("user_views")
    items = _object(_fixture("items"))
    assert _required(EmbyServerInfo) <= set(info)
    assert _required(EmbyUser) <= set(_object(users[0]))
    assert _required(EmbyLibraryItem) <= set(_first_item(views))
    assert _required(EmbyItemsResponse) <= set(items)
    assert _required(EmbyBrowseItem) <= set(_first_item(items))


def test_cli_rebuilds_committed_fixtures_and_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    for kind in KINDS:
        (raw_dir / f"{kind}.json").write_text(json.dumps(_fixture(kind)), encoding="utf-8")
    out_dir = tmp_path / "out"
    assert sanitizer.main([str(raw_dir), str(out_dir)]) == 0
    for name in (*KINDS, "manifest"):
        assert json.loads((out_dir / f"{name}.json").read_text(encoding="utf-8")) == json.loads(
            (FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8")
        )
    printed = capsys.readouterr().out
    assert "Fixture" not in printed
    assert SOURCE_VERSION in printed


def test_cli_refuses_raw_capture_with_unlisted_kind(tmp_path: Path) -> None:
    (tmp_path / "sessions.json").write_text("[]", encoding="utf-8")
    with pytest.raises(KeyError):
        sanitizer.main([str(tmp_path), str(tmp_path / "out")])
