"""Verify native recovery of an existing Emby config entry (#588)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import DOMAIN, get_configured_user_id
from custom_components.embymedia.exceptions import (
    EmbyAuthenticationError,
    EmbyConnectionError,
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
    {"Id": "", "Name": "Missing ID"},
    {"Id": "unnamed", "Name": ""},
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
    mock_emby_client.async_get_users.return_value = _PROFILES if chosen == "family" else []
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
    attempted = {**_CONNECTION, "host": "https://cinema.local/", "api_key": "typed-secret"}
    with patch("custom_components.embymedia.config_flow.EmbyClient", autospec=True) as cls:
        client = cls.return_value
        client.async_get_server_info.side_effect = [
            {**mock_server_info, "Id": "wrong-id"},
            EmbyAuthenticationError("server rejected key"),
            mock_server_info,
        ]
        client.async_get_users.return_value = _PROFILES
        for errors in ({"base": "wrong_server"}, {"api_key": "invalid_auth"}):
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
            assert result["step_id"] == "reconfigure"
            assert result["errors"] == errors
            client.async_get_users.assert_not_awaited()
            _check_password(result)
            assert entry.data["api_key"] == "saved-secret"
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], attempted)
        assert cls.call_args.kwargs["host"] == "cinema.local"
        assert cls.call_args.kwargs["api_key"] == "typed-secret"
    field = next(iter(result["data_schema"].schema))
    assert field.default() == "family"
    assert result["description_placeholders"]["profile_status"] == ""
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "family"}
        )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "cinema.local"
    assert entry.data["api_key"] == "typed-secret"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EmbyConnectionError("offline"), "cannot_connect"),
        (EmbyTimeoutError("timeout"), "timeout"),
        (EmbySSLError("certificate"), "ssl_error"),
        (EmbyServerError("bad response"), "cannot_connect"),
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
    mock_emby_client.async_get_users.assert_not_awaited()


async def test_profile_lookup_failure_then_retry(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock
) -> None:
    """Do not treat a failed or malformed lookup as an empty profile list."""
    hass.config_entries.async_update_entry(entry, options={"scan_interval": 30})
    mock_emby_client.async_get_users.side_effect = [
        EmbyConnectionError("lookup failed"),
        {},
        [None],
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


@pytest.mark.parametrize("info", [{"Id": ""}, {"Id": None}, {}, []])
async def test_unverified_server_blocks_profile_selection(
    hass: HomeAssistant, entry: MockConfigEntry, mock_emby_client: MagicMock, info: object
) -> None:
    """Reject an invalid identity response before loading profiles."""
    mock_emby_client.async_get_server_info.return_value = info
    flow = await _start(hass, entry)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], _CONNECTION)
    assert result["errors"] == {"base": "wrong_server"}
    mock_emby_client.async_get_users.assert_not_awaited()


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
    mock_emby_client.async_get_users.side_effect = EmbyAuthenticationError("lookup denied")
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
    with pytest.raises(EmbyConnectionError, match="redirect"):
        if method == "request":
            await client.async_validate_connection()
        else:
            await getattr(client, f"_request_{method}")("/endpoint")
    assert http.call_args.kwargs["allow_redirects"] is False
    response.json.assert_not_awaited()


async def test_api_rejects_non_object_server_info() -> None:
    """A valid JSON document of the wrong shape cannot verify the Emby server."""
    session = MagicMock(closed=False)
    response = MagicMock(status=200)
    response.json = AsyncMock(return_value=[])
    session.request.return_value.__aenter__.return_value = response
    client = EmbyClient("emby.local", 443, "dummy", ssl=True, session=session)
    with pytest.raises(EmbyServerError, match="server information"):
        await client.async_get_server_info()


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
        for error in ("replacement_key_required", "wrong_server", "profiles_unavailable"):
            assert config["error"][error]
        assert config["abort"]["reconfigure_successful"]
        assert translations["selector"]["browsing_profile"]["options"]["browsing_off"]
        for key in ("missing", "off"):
            assert translations["selector"]["browsing_profile_status"]["options"][key]
