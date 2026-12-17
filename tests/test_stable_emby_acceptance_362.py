"""Executable stable Emby acceptance matrix, replayed offline (#362).

Issue #362 asks for a *stable Emby acceptance matrix with sanitized fixtures*.
``tests/fixtures/emby_4_10_2_0`` already holds the sanitized responses captured
from stable Emby 4.10.2.0 (see ``tests/test_emby_fixtures_524.py``), and
``scripts/sanitize_emby_fixtures.py`` records which read-only request produced
each capture. This module turns that record into an executable matrix:

- every recorded read-only request becomes a row naming the integration surface
  that consumes it and the sanitized fixture that replays it;
- every row is replayed through :class:`EmbyClient` with only the aiohttp
  transport mocked, so the matrix asserts the client accepted the stable
  response shape and issued exactly the recorded request;
- the matrix is committed in ``manifest.json`` and must match what the sanitizer
  derives from the committed fixtures, so the recorded acceptance cannot drift
  from the fixtures it claims to describe.

The matrix covers read-only server/browse calls only. Playback, administrative
and WebSocket acceptance need an explicitly authorized target, which issue #362
does not record; nothing here contacts a server.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import TypedDict, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.embymedia.api import EmbyClient
from scripts import sanitize_emby_fixtures as sanitizer

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "emby_4_10_2_0"
KINDS = ("system_info", "users", "user_views", "items")
SOURCE_VERSION = "4.10.2.0"


class MatrixRow(TypedDict):
    """One declared offline acceptance case."""

    id: str
    fixture: str
    surface: str
    request: str
    expectations: dict[str, object]


def _fixture(kind: str) -> object:
    payload: object = json.loads((FIXTURE_DIR / f"{kind}.json").read_text(encoding="utf-8"))
    return payload


def _committed() -> dict[str, object]:
    data = _fixture("manifest")
    assert isinstance(data, dict)
    return cast(dict[str, object], data)


def _matrix() -> list[MatrixRow]:
    matrix = _committed()["acceptance_matrix"]
    assert isinstance(matrix, list)
    return cast(list[MatrixRow], matrix)


def _row(row_id: str) -> MatrixRow:
    for row in _matrix():
        if row.get("id") == row_id:
            return row
    raise AssertionError(f"acceptance matrix has no row {row_id!r}")


# ---------------------------------------------------------------------------
# Matrix completeness against the recorded capture set
# ---------------------------------------------------------------------------


def test_manifest_records_an_acceptance_matrix() -> None:
    matrix = _matrix()
    assert matrix, "manifest.json must record the stable Emby acceptance matrix"
    assert {row.get("id") for row in matrix} == set(KINDS)


@pytest.mark.parametrize("kind", KINDS)
def test_every_fixture_kind_has_a_matrix_row(kind: str) -> None:
    rows = [row for row in _matrix() if row.get("fixture") == kind]
    assert len(rows) == 1, f"{kind} must appear in exactly one matrix row"


@pytest.mark.parametrize("kind", KINDS)
def test_matrix_row_records_the_request_that_produced_the_fixture(kind: str) -> None:
    read_only = cast(dict[str, str], _committed()["read_only_requests"])
    row = _row(kind)
    assert row["request"] == read_only[kind]


def test_matrix_covers_every_recorded_read_only_request() -> None:
    recorded = set(cast(dict[str, str], _committed()["read_only_requests"]).values())
    assert {row["request"] for row in _matrix()} == recorded


def test_matrix_names_a_real_client_surface() -> None:
    for row in _matrix():
        surface = row["surface"]
        assert surface.startswith("EmbyClient."), surface
        method = getattr(EmbyClient, surface.removeprefix("EmbyClient."), None)
        assert callable(method), f"{surface} is not an EmbyClient method"
        assert inspect.iscoroutinefunction(method), f"{surface} must be awaited"


def test_matrix_records_the_stable_source_version() -> None:
    assert _committed()["emby_server_version"] == SOURCE_VERSION
    info = _row("system_info")["expectations"]
    assert isinstance(info, dict)
    assert info["server_version"] == SOURCE_VERSION


def test_matrix_derivation_matches_the_committed_record() -> None:
    """The committed matrix must be exactly what the sanitizer derives."""
    committed = {kind: _fixture(kind) for kind in KINDS}
    derived = sanitizer.acceptance_matrix(sanitizer.sanitize_all(committed))
    assert derived == _matrix()


# ---------------------------------------------------------------------------
# Matrix execution: replay each row through EmbyClient offline
# ---------------------------------------------------------------------------


def _session_returning(payloads: dict[str, object]) -> tuple[MagicMock, list[tuple[str, str]]]:
    """Mock aiohttp session serving fixtures by URL path; records the requests."""

    calls: list[tuple[str, str]] = []

    def _request(method: str, url: str, **_kwargs: object) -> MagicMock:
        assert method == "GET", "the matrix replays read-only GETs only"
        path = url.removeprefix("http://emby.invalid:8096")
        calls.append((method, path))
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
    return session, calls


async def _replay(row: MatrixRow) -> tuple[object, EmbyClient]:
    """Replay one matrix row through EmbyClient over the mocked transport."""
    users = _fixture("users")
    views = _fixture("user_views")
    assert isinstance(users, list) and isinstance(views, dict)
    user_id = str(cast(list[dict[str, object]], users)[0]["Id"])
    view_id = str(cast(list[dict[str, object]], views["Items"])[0]["Id"])

    selection = (row["fixture"], row["surface"])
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
    expected_request = row["request"]
    for placeholder, value in (("{UserId}", user_id), ("{ViewId}", view_id)):
        expected_request = expected_request.replace(placeholder, value)

    calls: list[tuple[str, str]]
    with patch("aiohttp.ClientSession") as session_class:
        session, calls = _session_returning(payloads)
        session_class.return_value = session
        client = EmbyClient(host="emby.invalid", port=8096, api_key="fixture-key")
        try:
            if selection == ("system_info", "EmbyClient.async_get_server_info"):
                result: object = await client.async_get_server_info()
            elif selection == ("users", "EmbyClient.async_get_users"):
                result = await client.async_get_users()
            elif selection == ("user_views", "EmbyClient.async_get_user_views"):
                result = await client.async_get_user_views(user_id)
            elif selection == ("items", "EmbyClient.async_get_items"):
                result = await client.async_get_items(
                    user_id,
                    parent_id=view_id,
                    include_item_types="Movie",
                    limit=1,
                    recursive=True,
                )
            else:
                raise AssertionError(
                    f"{row['id']}: unexpected surface {row['surface']!r} for {row['fixture']!r}"
                )
        finally:
            await client.close()

    method, _, path = expected_request.partition(" ")
    assert calls == [(method, path)], f"{row['id']} did not issue the recorded request: {calls}"
    return result, client


@pytest.mark.asyncio
async def test_matrix_row_system_info_replays() -> None:
    row = _row("system_info")
    result, client = await _replay(row)
    expected = row["expectations"]
    info = cast(dict[str, object], result)
    for row_key, field in (
        ("server_version", "Version"),
        ("server_name", "ServerName"),
        ("pending_restart", "HasPendingRestart"),
        ("update_available", "HasUpdateAvailable"),
        ("operating_system", "OperatingSystem"),
    ):
        assert info[field] == expected[row_key], (field, info[field], expected[row_key])
    assert client.server_id == expected["server_id"]


@pytest.mark.asyncio
async def test_matrix_row_users_replays() -> None:
    row = _row("users")
    result, _ = await _replay(row)
    expected = row["expectations"]
    users = cast(list[dict[str, object]], result)
    assert len(users) == expected["user_count"]
    assert [str(user["Id"]) for user in users] == cast(list[str], expected["user_ids"])
    assert [str(user["Name"]) for user in users] == cast(list[str], expected["user_names"])
    assert {str(user["ServerId"]) for user in users} == set(cast(list[str], expected["server_ids"]))


@pytest.mark.asyncio
async def test_matrix_row_user_views_replays() -> None:
    row = _row("user_views")
    result, _ = await _replay(row)
    expected = row["expectations"]
    views = cast(list[dict[str, object]], result)
    assert len(views) == expected["view_count"]
    assert [str(view["Id"]) for view in views] == cast(list[str], expected["view_ids"])
    assert [str(view["Name"]) for view in views] == cast(list[str], expected["view_names"])
    assert [str(view.get("CollectionType")) for view in views] == cast(
        list[str], expected["collection_types"]
    )


async def _assert_items_replay(row: MatrixRow) -> None:
    result, _ = await _replay(row)
    expected = row["expectations"]
    payload = cast(dict[str, object], result)
    items = cast(list[dict[str, object]], payload["Items"])
    assert payload["TotalRecordCount"] == expected["item_count"]
    assert len(items) == expected["item_count"]
    item_ids = [item["Id"] for item in items]
    assert item_ids == expected["item_ids"], (
        f"item_ids: got {item_ids!r}, expected {expected['item_ids']!r}"
    )
    assert [str(item["Name"]) for item in items] == cast(list[str], expected["item_names"])
    assert [str(item["Type"]) for item in items] == cast(list[str], expected["item_types"])
    assert [str(item["MediaType"]) for item in items] == cast(list[str], expected["media_types"])
    assert [int(cast(int, item["RunTimeTicks"])) for item in items] == cast(
        list[int], expected["runtime_ticks"]
    )
    user_data = cast(list[dict[str, object]], [item["UserData"] for item in items])
    assert [int(cast(int, entry["PlaybackPositionTicks"])) for entry in user_data] == cast(
        list[int], expected["playback_position_ticks"]
    )
    assert [int(cast(int, entry["PlayCount"])) for entry in user_data] == cast(
        list[int], expected["play_counts"]
    )


@pytest.mark.asyncio
async def test_matrix_row_items_replays() -> None:
    await _assert_items_replay(_row("items"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "wrong_surface"),
    [
        ("system_info", "EmbyClient.async_get_users"),
        ("users", "EmbyClient.async_get_server_info"),
        ("user_views", "EmbyClient.async_get_items"),
        ("items", "EmbyClient.async_get_user_views"),
    ],
)
async def test_replay_rejects_the_wrong_read_surface(kind: str, wrong_surface: str) -> None:
    row = _row(kind)
    row["surface"] = wrong_surface
    with pytest.raises(AssertionError, match=rf"{kind}.*surface"):
        await _replay(row)


@pytest.mark.asyncio
async def test_items_replay_rejects_wrong_expected_ids() -> None:
    row = _row("items")
    row["expectations"]["item_ids"] = ["9003"]
    with pytest.raises(AssertionError, match="item_ids"):
        await _assert_items_replay(row)


# ---------------------------------------------------------------------------
# Matrix integrity: the sanitizer must reject a broken matrix
# ---------------------------------------------------------------------------


def test_sanitizer_rejects_unknown_surface_in_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sanitizer.SURFACES, "system_info", "EmbyClient.async_get_not_a_method")
    with pytest.raises(ValueError, match="surface"):
        sanitizer.acceptance_matrix({kind: _fixture(kind) for kind in KINDS})


def test_sanitizer_rejects_unknown_fixture_in_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sanitizer.FIXTURE_FILES, "system_info", "sessions.json")
    with pytest.raises(ValueError, match="fixture"):
        sanitizer.acceptance_matrix({kind: _fixture(kind) for kind in KINDS})


# ---------------------------------------------------------------------------
# Oracle provenance: what each acceptance value is checked against
# ---------------------------------------------------------------------------
#
# The sanitizer derives every expectation from the committed captures, so a
# replay row can only prove that the integration accepts the captured shape:
# it cannot, by itself, prove the captured values are correct. Only one
# expectation has an independent oracle in scope - Emby 4.10.2.0 is a publicly
# released stable version, so the server version reported by the capture is
# checked against that documented release. Every other value (user names and
# ids, library counts, ticks) comes from the capture itself and has no
# independent source in this repository; an oracle for them would need an
# owner-approved reference capture or Emby REST API documentation for those
# fields. Until one exists, those legs are recorded on issue #362 as open
# acceptance evidence rather than claimed as independently verified.

DOCUMENTED_ORACLE = "documented-release"
DERIVED_ORACLE = "fixture-derived"
# Emby stable releases are four-part, e.g. 4.10.2.0.
RELEASED_VERSION = re.compile(r"^\d+\.\d+\.\d+\.\d+$")

# (matrix row id, expectation key) -> provenance. Any new acceptance value must
# be added here, declaring where its expected value comes from.
ORACLE_SOURCES: dict[tuple[str, str], str] = {
    ("system_info", "server_version"): DOCUMENTED_ORACLE,
    ("system_info", "server_name"): DERIVED_ORACLE,
    ("system_info", "server_id"): DERIVED_ORACLE,
    ("system_info", "operating_system"): DERIVED_ORACLE,
    ("system_info", "pending_restart"): DERIVED_ORACLE,
    ("system_info", "update_available"): DERIVED_ORACLE,
    ("users", "user_count"): DERIVED_ORACLE,
    ("users", "user_ids"): DERIVED_ORACLE,
    ("users", "user_names"): DERIVED_ORACLE,
    ("users", "server_ids"): DERIVED_ORACLE,
    ("user_views", "view_count"): DERIVED_ORACLE,
    ("user_views", "view_ids"): DERIVED_ORACLE,
    ("user_views", "view_names"): DERIVED_ORACLE,
    ("user_views", "collection_types"): DERIVED_ORACLE,
    ("items", "item_count"): DERIVED_ORACLE,
    ("items", "item_ids"): DERIVED_ORACLE,
    ("items", "item_names"): DERIVED_ORACLE,
    ("items", "item_types"): DERIVED_ORACLE,
    ("items", "media_types"): DERIVED_ORACLE,
    ("items", "runtime_ticks"): DERIVED_ORACLE,
    ("items", "playback_position_ticks"): DERIVED_ORACLE,
    ("items", "play_counts"): DERIVED_ORACLE,
}


def _expectation_keys() -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for row in _matrix():
        kind = row["id"]
        expectations = row["expectations"]
        keys.update((kind, key) for key in expectations)
    return keys


def test_every_expectation_declares_its_oracle_source() -> None:
    """A new acceptance value may not silently claim an oracle it does not have."""
    undeclared = _expectation_keys() - set(ORACLE_SOURCES)
    assert not undeclared, (
        f"acceptance expectations without a declared oracle source: "
        f"{sorted(undeclared)}; record each as a documented release value or as "
        "fixture-derived"
    )


def test_only_the_released_version_claims_an_independent_oracle() -> None:
    documented = {key for key, source in ORACLE_SOURCES.items() if source == DOCUMENTED_ORACLE}
    assert documented == {("system_info", "server_version")}, (
        "only the released Emby server version is independently documented; no "
        "other expectation may claim an independent oracle"
    )


def test_documented_oracle_is_a_released_version_pattern() -> None:
    assert RELEASED_VERSION.match(SOURCE_VERSION), SOURCE_VERSION


def test_documented_oracle_matches_the_capture() -> None:
    """The documented release is the oracle for the capture's server version."""
    expectations = _row("system_info")["expectations"]
    assert expectations["server_version"] == SOURCE_VERSION
