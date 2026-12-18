"""Verify native recovery of an existing Emby config entry (#588)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.embymedia.api import EmbyBrowsingProfile, EmbyClient
from custom_components.embymedia.const import DOMAIN, get_configured_user_id
from custom_components.embymedia.exceptions import (
    EmbyAuthenticationError,
    EmbyConnectionError,
    EmbyInvalidServerInfoError,
    EmbyServerError,
    EmbySSLError,
    EmbyTimeoutError,
)
from tests.ha_test_support import MockConfigEntry

_CONNECTION = {"host": "emby.local", "port": 443, "ssl": True, "verify_ssl": True}
_PROFILES = [
    {"Id": "family", "Name": "Family library", "Policy": {"IsDisabled": False}},
    {"Id": "disabled", "Name": "Disabled profile", "Policy": {"IsDisabled": True}},
    {"Id": "system", "Name": "System profile", "Policy": {"IsSystemUser": True}},
    {"Id": "legacy", "Name": "Legacy active profile"},
]


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Register an existing entry with unrelated data and a legacy options profile."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="My cinema",
        data={**_CONNECTION, "api_key": "saved-secret", "other_data": True},
        options={"user_id": "deleted", "scan_interval": 30, "artwork": {"strict": True}},
        unique_id="test-server-id-12345",
    )
    entry.add_to_hass(hass)
    return entry


async def _start(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    _check_password(result)
    return result


def _check_password(result: ConfigFlowResult) -> None:
    schema = result["data_schema"].schema
    key = next(key for key in schema if key == "api_key")
    assert isinstance(key, vol.Optional)
    assert key.default is vol.UNDEFINED
    assert schema[key].config["type"] == "password"
    assert "secret" not in str(result)


@pytest.mark.parametrize("chosen", ["family", "browsing_off"])
async def test_preserve_entry_and_legacy_options(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock, chosen: str
) -> None:
    """Replace a stale legacy profile or explicitly turn browsing off in place."""
    mock_emby_client.async_get_browsing_profiles.return_value = (
        [
            EmbyBrowsingProfile("family", "Family library"),
            EmbyBrowsingProfile("legacy", "Legacy active profile"),
        ]
        if chosen == "family"
        else []
    )
    original_options = dict(entry.options)
    original_id = entry.entry_id
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["step_id"] == "reconfigure_profile"
    assert get_configured_user_id(entry) == "deleted"
    field, selector = next(iter(result["data_schema"].schema.items()))
    assert field.default is vol.UNDEFINED
    assert selector.config["options"] == [
        {"value": "browsing_off", "label": "No browsing profile"},
        *(
            [
                {"value": "family", "label": "Family library"},
                {"value": "legacy", "label": "Legacy active profile"},
            ]
            if chosen == "family"
            else []
        ),
    ]
    assert "deleted" not in str(result)
    assert "no longer available" in result["description_placeholders"]["profile_status"]
    with pytest.raises(vol.Invalid):
        await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    with pytest.raises(vol.Invalid):
        await hass.config_entries.flow.async_configure(flow["flow_id"], {"user_id": "deleted"})
    with patch.object(hass.config_entries, "async_schedule_reload") as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": chosen}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    reload_entry.assert_called_once_with(original_id)
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.entry_id == original_id
    assert entry.unique_id == "test-server-id-12345"
    assert entry.title == "My cinema"
    assert entry.options == original_options
    assert entry.data["other_data"] is True
    assert entry.data["api_key"] == "saved-secret"
    assert get_configured_user_id(entry) == ("family" if chosen == "family" else None)


@pytest.mark.parametrize(
    ("change", "field", "error"),
    [
        ({"host": "other.local"}, "api_key", "replacement_key_required"),
        ({"port": 8920}, "api_key", "replacement_key_required"),
        ({"ssl": False}, "api_key", "replacement_key_required"),
        ({"verify_ssl": False}, "api_key", "replacement_key_required"),
        ({"host": "emby.local@other.local", "api_key": "typed-secret"}, "host", "invalid_host"),
        ({"host": "emby.local/other", "api_key": "typed-secret"}, "host", "invalid_host"),
        ({"host": "emby.local:443", "api_key": "typed-secret"}, "host", "invalid_host"),
        ({"host": "[not-ipv6]", "api_key": "typed-secret"}, "host", "invalid_host"),
    ],
)
async def test_no_network_before_safe_input(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    change: dict[str, object],
    field: str,
    error: str,
) -> None:
    """Do not send saved credentials to another origin or weaker TLS settings."""
    flow = await _start(hass, entry)
    with patch("custom_components.embymedia.config_flow.EmbyClient") as client:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {**_CONNECTION, **change}
        )
    client.assert_not_called()
    assert result["errors"] == {field: error}
    _check_password(result)
    assert entry.data["host"] == "emby.local"


async def test_wrong_server_can_correct_address_and_key(
    hass: HomeAssistant, entry: MockConfigEntry, mock_server_info: dict[str, object]
) -> None:
    """Keep the entry unchanged until a same-server connection and profile are confirmed."""
    hass.config_entries.async_update_entry(entry, data={**entry.data, "user_id": "family"})
    flow = await _start(hass, entry)
    attempted = {**_CONNECTION, "host": " cinema.local ", "api_key": "typed-secret"}
    with patch("custom_components.embymedia.config_flow.EmbyClient", autospec=True) as cls:
        client = cls.return_value
        client.async_get_server_info.side_effect = [
            {**mock_server_info, "Id": "wrong-id"},
            EmbyAuthenticationError("server rejected key"),
            mock_server_info,
            mock_server_info,
        ]
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("family", "Family library")
        ]
        for errors in ({"base": "wrong_server"}, {"api_key": "invalid_auth"}):
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
            assert result["step_id"] == "reconfigure"
            assert result["errors"] == errors
            client.async_get_browsing_profiles.assert_not_awaited()
            _check_password(result)
            assert entry.data["api_key"] == "saved-secret"
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
        assert cls.call_args.kwargs["host"] == "cinema.local"
        assert cls.call_args.kwargs["api_key"] == "typed-secret"
    field = next(iter(result["data_schema"].schema))
    assert field.default() == "family"
    assert result["description_placeholders"]["profile_status"] == ""
    with (
        patch("custom_components.embymedia.config_flow.EmbyClient", return_value=client),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "family"}
        )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "cinema.local"
    assert entry.data["api_key"] == "typed-secret"


async def test_pasted_https_url_with_http_enabled_is_not_contacted(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Never send a replacement key to HTTP after stripping a pasted HTTPS scheme."""
    flow = await _start(hass, entry)
    with patch("custom_components.embymedia.config_flow.EmbyClient") as client:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {**_CONNECTION, "host": "https://cinema.local/", "ssl": False, "api_key": "new"},
        )
    client.assert_not_called()
    assert result["errors"] == {"host": "invalid_host"}


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EmbyConnectionError("offline"), "cannot_connect"),
        (EmbyTimeoutError("timeout"), "timeout"),
        (EmbySSLError("certificate"), "ssl_error"),
        (EmbyServerError("bad response"), "cannot_connect"),
        (EmbyInvalidServerInfoError("bad identity"), "invalid_server_info"),
    ],
)
async def test_connection_failure_keeps_saved_entry(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_emby_client: MagicMock,
    error: Exception,
    reason: str,
) -> None:
    """Keep a failed connection editable without saving any fields."""
    mock_emby_client.async_get_server_info.side_effect = error
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["errors"] == {"base": reason}
    assert entry.data["api_key"] == "saved-secret"
    mock_emby_client.async_get_browsing_profiles.assert_not_awaited()


async def test_profile_lookup_failure_then_retry(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock
) -> None:
    """Do not treat a failed or malformed lookup as an empty profile list."""
    hass.config_entries.async_update_entry(entry, options={"scan_interval": 30})
    mock_emby_client.async_get_browsing_profiles.side_effect = [
        EmbyConnectionError("lookup failed"),
        EmbyServerError("malformed profiles"),
        [EmbyBrowsingProfile("browsing_off", "Reserved ID")],
        [],
    ]
    flow = await _start(hass, entry)
    for _ in range(3):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "profiles_unavailable"}
        assert "user_id" not in entry.data
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["step_id"] == "reconfigure_profile"
    assert "off" in result["description_placeholders"]["profile_status"]
    assert next(iter(result["data_schema"].schema)).default is vol.UNDEFINED


async def test_unverified_server_blocks_profile_selection(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock
) -> None:
    """Reject an entry whose original server identity cannot be established."""
    hass.config_entries.async_update_entry(entry, unique_id=None)
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["errors"] == {"base": "wrong_server"}
    mock_emby_client.async_get_browsing_profiles.assert_not_awaited()


async def test_ipv6_connection_still_checks_version_and_profile_access(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_emby_client: MagicMock,
    mock_server_info: dict[str, object],
) -> None:
    """Allow bracketed IPv6 and recover from an old server or a rejected profile lookup."""
    mock_emby_client.async_get_server_info.side_effect = [
        {**mock_server_info, "Version": "4.8.0.0"},
        mock_server_info,
    ]
    mock_emby_client.async_get_browsing_profiles.side_effect = EmbyAuthenticationError(
        "lookup denied"
    )
    flow = await _start(hass, entry)
    attempted = {**_CONNECTION, "host": "[2001:db8::10]", "api_key": "typed-secret"}
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
    assert result["errors"] == {"base": "unsupported_version"}
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
    assert result["errors"] == {"api_key": "invalid_auth"}


@pytest.mark.parametrize("method", ["request", "post", "post_json", "delete"])
async def test_api_refuses_redirect_even_with_success_payload(method: str) -> None:
    """Never forward an API key and never accept a redirect as success."""
    session = MagicMock()
    session.closed = False
    response = MagicMock(status=302)
    response.json = AsyncMock(return_value={"Id": "test-id"})
    http = getattr(session, "post" if method == "post_json" else method)
    http.return_value.__aenter__.return_value = response
    client = EmbyClient("emby.local", 443, "dummy", ssl=True, session=session)
    with pytest.raises(EmbyConnectionError, match="redirect refused; use the final Emby endpoint"):
        if method == "request":
            await client.async_validate_connection()
        else:
            await getattr(client, f"_request_{method}")("/endpoint")
    assert http.call_args.kwargs["allow_redirects"] is False
    response.json.assert_not_awaited()


def _client_for_response(payload: object) -> tuple[EmbyClient, MagicMock]:
    session = MagicMock(closed=False)
    response = MagicMock(status=200)
    response.json = AsyncMock(return_value=payload)
    session.request.return_value.__aenter__.return_value = response
    return EmbyClient("emby.local", 443, "dummy", ssl=True, session=session), session


@pytest.mark.parametrize("through_validation", [False, True])
@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"Id": 123, "Version": "4.10"},
        {"Id": " ", "Version": "4.10"},
        {"Id": " server", "Version": "4.10"},
        {"Id": "server\t", "Version": "4.10"},
        {"Id": "server", "Version": " 4.10"},
        {"Id": "server", "Version": "4.10\n"},
        {"Id": "server", "Version": False},
        {"Id": None, "Version": "4.10"},
        {"Id": "server", "Version": None},
        {"Id": "server", "Version": "4.10", "HasPendingRestart": "false"},
    ],
)
async def test_api_rejects_malformed_server_info(payload: object, through_validation: bool) -> None:
    """Reject malformed identity both before cache insertion and on a direct read."""
    client, _ = _client_for_response(payload)
    with pytest.raises(EmbyServerError, match="server information"):
        if through_validation:
            await client.async_validate_connection()
        else:
            await client.async_get_server_info()
    assert client.server_id is None


async def test_api_preserves_server_metadata() -> None:
    """Keep optional and future metadata without requiring all server fields."""
    payload = {"Id": "server", "Version": "4.10", "HasUpdateAvailable": True, "FutureField": [1, 2]}
    client, session = _client_for_response(payload)
    await client.async_validate_connection()
    assert await client.async_get_server_info() == payload
    session.request.assert_called_once()
    assert client.server_id == "server"


@pytest.mark.parametrize("through_validation", [False, True])
async def test_optional_null_server_metadata_is_absent(through_validation: bool) -> None:
    """Accept optional nulls without mutating the response or losing valid fields."""
    expected = {"Id": "server", "Version": "4.10", "HasPendingRestart": False, "Extra": None}
    payload = {
        **expected,
        "WanAddress": None,
        "LocalAddress": None,
        "HasUpdateAvailable": None,
        "ServerName": None,
        "OperatingSystem": None,
        "IsShuttingDown": None,
    }
    client, session = _client_for_response(payload)
    if through_validation:
        await client.async_validate_connection()
    assert await client.async_get_server_info() == expected
    assert "WanAddress" in payload
    session.request.assert_called_once()


async def test_rejected_validation_discards_handoff_and_retry_fetches_again() -> None:
    """Do not return a stale validated response or cache a malformed retry."""
    client, session = _client_for_response(None)
    response = session.request.return_value.__aenter__.return_value
    response.json.side_effect = [
        {"Id": "original", "Version": "4.10"},
        {"Id": "original ", "Version": "4.10"},
        {"Id": "retried", "Version": "4.10", "WanAddress": None},
    ]
    await client.async_validate_connection()
    with pytest.raises(EmbyServerError, match=r"server information.*Id"):
        await client.async_validate_connection()
    assert client.server_id is None
    assert await client.async_get_server_info() == {"Id": "retried", "Version": "4.10"}
    assert client.server_id == "retried"
    assert session.request.call_count == 3


async def test_initial_setup_reports_malformed_identity(hass: HomeAssistant) -> None:
    """Explain the invalid server response rather than report an unknown error."""
    client, session = _client_for_response({"Version": "4.10"})
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.embymedia.config_flow.EmbyClient", return_value=client):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {**_CONNECTION, "api_key": "dummy"}
        )
    assert result["errors"] == {"base": "invalid_server_info"}
    session.request.assert_called_once()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [None],
        [{}],
        [{"Id": "", "Name": "Empty"}],
        [{"Id": " user", "Name": "User"}],
        [{"Id": "user\t", "Name": "User"}],
        [_PROFILES[0], {"Id": "family ", "Name": "Same identity"}],
        [{"Id": "user", "Name": 4}],
        [{"Id": "user", "Name": " "}],
        [{"Id": "user", "Name": "User", "Policy": []}],
        [{"Id": "user", "Name": "User", "Policy": {"IsDisabled": "false"}}],
        [{"Id": "user", "Name": "User", "Policy": {"IsSystemUser": 1}}],
        [_PROFILES[0], {}],
        [_PROFILES[0], _PROFILES[0]],
    ],
)
async def test_api_rejects_incomplete_profile_lists(payload: object) -> None:
    """Fail closed on any malformed or duplicate record; never show a partial list."""
    client, _ = _client_for_response(payload)
    with pytest.raises(EmbyServerError, match="browsing profiles"):
        await client.async_get_browsing_profiles()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ([], []),
        (_PROFILES[1:3], []),
        ([{"Id": "user", "Name": "  User Name  "}], [("user", "  User Name  ")]),
        (_PROFILES, [("family", "Family library"), ("legacy", "Legacy active profile")]),
    ],
)
async def test_api_returns_valid_profiles(payload: object, expected: list[tuple[str, str]]) -> None:
    """Filter valid disabled/system records without changing the general users API."""
    client, _ = _client_for_response(payload)
    assert [
        (record.user_id, record.name) for record in await client.async_get_browsing_profiles()
    ] == expected
    assert await client.async_get_users() == payload


async def test_concurrent_key_rotation_requires_revalidation(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock
) -> None:
    """Do not overwrite a concurrent reauth when the profile choice is submitted."""
    mock_emby_client.async_get_browsing_profiles.return_value = []
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["step_id"] == "reconfigure_profile"
    hass.config_entries.async_update_entry(entry, data={**entry.data, "api_key": "rotated-secret"})
    with patch.object(hass.config_entries, "async_schedule_reload") as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "browsing_off"}
        )
    reload_entry.assert_not_called()
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "configuration_changed"}
    _check_password(result)
    assert entry.data["api_key"] == "rotated-secret"
    assert get_configured_user_id(entry) == "deleted"


@pytest.mark.parametrize("server_changed", [False, True])
async def test_browsing_off_requires_current_same_server_authentication(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_emby_client: MagicMock,
    mock_server_info: dict[str, object],
    server_changed: bool,
) -> None:
    """Do not save even an explicit browsing-off choice after a connection change."""
    mock_emby_client.async_get_browsing_profiles.return_value = []
    flow = await _start(hass, entry)
    await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    if server_changed:
        mock_emby_client.async_get_server_info.return_value = {**mock_server_info, "Id": "other"}
    else:
        mock_emby_client.async_get_server_info.side_effect = EmbyAuthenticationError("revoked")
    with patch.object(hass.config_entries, "async_schedule_reload") as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "browsing_off"}
        )
    reload_entry.assert_not_called()
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == (
        {"base": "wrong_server"} if server_changed else {"api_key": "invalid_auth"}
    )
    mock_emby_client.async_get_browsing_profiles.assert_awaited_once()
    assert get_configured_user_id(entry) == "deleted"


@pytest.mark.parametrize("event", ["removed", "lookup_failed", "concurrent_reauth"])
async def test_profile_submit_rechecks_availability_and_entry(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock, event: str
) -> None:
    """Reject a stale selection and keep any concurrent credential update."""
    profile = EmbyBrowsingProfile("family", "Family library")
    mock_emby_client.async_get_browsing_profiles.return_value = [profile]
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["step_id"] == "reconfigure_profile"

    async def refresh() -> list[EmbyBrowsingProfile]:
        if event == "concurrent_reauth":
            hass.config_entries.async_update_entry(entry, data={**entry.data, "api_key": "new-key"})
            return [profile]
        if event == "lookup_failed":
            raise EmbyServerError("bad user response")
        return [EmbyBrowsingProfile("guest", "Guest library")]

    mock_emby_client.async_get_browsing_profiles.side_effect = refresh
    with patch.object(hass.config_entries, "async_schedule_reload") as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "family"}
        )
    reload_entry.assert_not_called()
    assert mock_emby_client.async_get_browsing_profiles.await_count == 2
    assert get_configured_user_id(entry) == "deleted"
    if event == "concurrent_reauth":
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "configuration_changed"}
        assert entry.data["api_key"] == "new-key"
    elif event == "lookup_failed":
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "profiles_unavailable"}
    else:
        assert result["step_id"] == "reconfigure_profile"
        assert result["errors"] == {"user_id": "profile_no_longer_available"}
        selector = next(iter(result["data_schema"].schema.values()))
        assert [option["value"] for option in selector.config["options"]] == [
            "browsing_off",
            "guest",
        ]


@pytest.mark.parametrize(
    ("language", "translations_missing"), [("en", True), ("unsupported", False)]
)
async def test_profile_copy_has_english_fallback(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_emby_client: MagicMock,
    language: str,
    translations_missing: bool,
) -> None:
    """Render readable profile labels if HA has no requested translation."""
    hass.config.language = language
    mock_emby_client.async_get_browsing_profiles.return_value = []
    flow = await _start(hass, entry)
    if translations_missing:
        with patch(
            "custom_components.embymedia.config_flow.async_get_translations", return_value={}
        ):
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    else:
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    selector = next(iter(result["data_schema"].schema.values()))
    assert selector.config["options"][0]["label"] == "No browsing profile"
    assert "no longer available" in result["description_placeholders"]["profile_status"]


def test_reconfigure_translations_have_matching_keys() -> None:
    """Every locale carries the connection, profile and error copy."""
    component = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    for path in [component / "strings.json", *(component / "translations").glob("*.json")]:
        translations = json.loads(path.read_text(encoding="utf-8"))
        config = translations["config"]
        for step in ("reconfigure", "reconfigure_profile"):
            text = config["step"][step]
            assert "{server_name}" in text["description"]
            assert text["title"] and text["data"] and text["data_description"]
        assert "{profile_status}" in config["step"]["reconfigure_profile"]["description"]
        for error in (
            "replacement_key_required",
            "wrong_server",
            "profiles_unavailable",
            "configuration_changed",
            "invalid_server_info",
            "profile_no_longer_available",
        ):
            assert config["error"][error]
        assert config["abort"]["reconfigure_successful"]
        assert translations["selector"]["browsing_profile"]["options"]["browsing_off"]
        for key in ("missing", "off"):
            assert translations["selector"]["browsing_profile_status"]["options"][key]
