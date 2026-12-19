"""Exercise the native artwork access options transaction."""

import json
from pathlib import Path
from string import Formatter
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.api import EmbyBrowsingProfile
from custom_components.embymedia.artwork_policy import (
    ARTWORK_ACCESS_SCHEMA,
    ArtworkPolicy,
    get_artwork_policy,
    store_artwork_policies,
)
from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError


@pytest.fixture
def artwork_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="server-test",
        data={"host": "emby.test", "port": 8096, "api_key": "secret-demo"},
        options={"unrelated": True},
    )
    entry.add_to_hass(hass)
    return entry


async def _choose(hass: HomeAssistant, result: ConfigFlowResult, step: str) -> ConfigFlowResult:
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _open(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await _choose(hass, result, "artwork")


async def test_saving_general_preserves_strict_artwork_policy(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    """Saving general settings must not reset artwork permissions or mappings."""
    adult = await hass.auth.async_create_user("Adult")
    child = await hass.auth.async_create_user("Child")
    mappings = {adult.id: "adult-profile", child.id: "child-profile"}
    hass.config_entries.async_update_entry(
        artwork_entry,
        options={
            "scan_interval": 10,
            "artwork_access": {
                "enabled": True,
                "allow_unmapped_users": False,
                "allow_shared_urls": False,
                "profiles": dict(mappings),
            },
        },
    )
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        menu = await hass.config_entries.options.async_init(artwork_entry.entry_id)
        assert menu["type"] is FlowResultType.MENU
        general = await _choose(hass, menu, "general")
        assert general["step_id"] == "general"
        result = await hass.config_entries.options.async_configure(
            general["flow_id"], {"scan_interval": 20}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(artwork_entry.entry_id)

    assert artwork_entry.options["scan_interval"] == 20
    assert artwork_entry.options["artwork_access"] == {
        "enabled": True,
        "allow_unmapped_users": False,
        "allow_shared_urls": False,
        "profiles": mappings,
    }
    assert get_artwork_policy(hass, "server-test", artwork_entry.options) == ArtworkPolicy(
        allow_unmapped_users=False, allow_shared_urls=False, profiles=mappings
    )


async def test_artwork_native_defaults_and_disable(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_enable")
        assert result["data_schema"]({}) == {
            "allow_unmapped_users": True,
            "allow_shared_urls": True,
        }
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"allow_shared_urls": False}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(artwork_entry.entry_id)
        assert artwork_entry.options["unrelated"] is True
        assert artwork_entry.options["artwork_access"] == {
            "enabled": True,
            "allow_unmapped_users": True,
            "allow_shared_urls": False,
            "profiles": {},
        }
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_disable")
        assert artwork_entry.options["artwork_access"]["enabled"] is True
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"confirm": True}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_enable")
        assert result["data_schema"]({})["allow_shared_urls"] is False


async def test_artwork_yaml_read_only(hass: HomeAssistant, artwork_entry: MockConfigEntry) -> None:
    store_artwork_policies(
        hass, ARTWORK_ACCESS_SCHEMA({"server-test": {"allow_shared_urls": False}})
    )
    result = await _open(hass, artwork_entry)
    assert result["step_id"] == "artwork_yaml"
    assert result["description_placeholders"]["server_id"] == "server-test"
    assert "secret-demo" not in str(result["description_placeholders"])
    assert artwork_entry.options == {"unrelated": True}


async def test_artwork_add_checks_fresh_profiles(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    ha_user = await hass.auth.async_create_user("Viewer")
    hass.config_entries.async_update_entry(
        artwork_entry, options={"artwork_access": {"enabled": True}}
    )
    with patch("custom_components.embymedia.artwork_options.EmbyClient", autospec=True) as ctor:
        client = ctor.return_value
        client.async_get_server_info.return_value = {"Id": "server-test"}
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("profile-a", "Profile A")
        ]
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")
        client.async_get_browsing_profiles.side_effect = EmbyConnectionError("private endpoint")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": ha_user.id, "emby_profile": "profile-a"}
        )
        assert result["errors"] == {"base": "artwork_lookup_failed"}
        assert artwork_entry.options["artwork_access"] == {"enabled": True}
        assert "private endpoint" not in str(result)


async def test_effective_policy_precedence(hass: HomeAssistant) -> None:
    native = {
        "artwork_access": {
            "enabled": True,
            "allow_unmapped_users": False,
            "profiles": {"one": "two"},
        }
    }
    assert get_artwork_policy(hass, "server", native) == ArtworkPolicy(False, True, {"one": "two"})
    assert get_artwork_policy(hass, "server", {"artwork_access": {"enabled": False}}) is None
    assert get_artwork_policy(hass, "server", {"artwork_access": "malformed"}) == ArtworkPolicy(
        False, False
    )
    store_artwork_policies(hass, ARTWORK_ACCESS_SCHEMA({"server": {"allow_shared_urls": False}}))
    assert get_artwork_policy(hass, "server", native) == ArtworkPolicy(True, False)
    store_artwork_policies(hass, {})
    assert get_artwork_policy(hass, "server", native) == ArtworkPolicy(False, True, {"one": "two"})


async def test_mapping_crud_and_stale_selection(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    first = await hass.auth.async_create_user("Viewer")
    second = await hass.auth.async_create_user("Viewer")
    hass.config_entries.async_update_entry(
        artwork_entry, options={"artwork_access": {"enabled": True, "allow_unmapped_users": False}}
    )
    with (
        patch.object(hass.config_entries, "async_reload", AsyncMock()),
        patch("custom_components.embymedia.artwork_options.EmbyClient", autospec=True) as ctor,
    ):
        client = ctor.return_value
        client.async_get_server_info.return_value = {"Id": "server-test"}
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("profile-a", "Profile A"),
            EmbyBrowsingProfile("profile-b", "Profile B"),
        ]
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": first.id, "emby_profile": "profile-a"}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert artwork_entry.options["artwork_access"]["profiles"] == {first.id: "profile-a"}
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": second.id, "emby_profile": "profile-a"}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        result = await _open(hass, artwork_entry)
        assert "Profile A" in result["description_placeholders"]["mappings"]
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("profile-b", "Profile B")
        ]
        result = await _choose(hass, result, "artwork_edit")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": first.id}
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": first.id, "emby_profile": "profile-b", "confirm": False}
        )
        assert result["errors"]["confirm"] == "artwork_confirm_required"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": first.id, "emby_profile": "profile-b", "confirm": True}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_remove")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": second.id, "confirm": False}
        )
        assert result["errors"]["confirm"] == "artwork_confirm_required"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": second.id, "confirm": True}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert artwork_entry.options["artwork_access"]["profiles"] == {first.id: "profile-b"}


async def test_relax_defaults_requires_confirmation_and_detects_concurrent_change(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(
        artwork_entry,
        options={
            "artwork_access": {
                "enabled": True,
                "allow_unmapped_users": False,
                "allow_shared_urls": False,
            }
        },
    )
    result = await _choose(hass, await _open(hass, artwork_entry), "artwork_defaults")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"allow_unmapped_users": True, "allow_shared_urls": False}
    )
    assert result["errors"]["confirm"] == "artwork_confirm_required"
    store_artwork_policies(hass, ARTWORK_ACCESS_SCHEMA({"server-test": {}}))
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"allow_unmapped_users": True, "allow_shared_urls": False, "confirm": True},
    )
    assert result["reason"] == "artwork_yaml_read_only"


async def test_yaml_close_and_changed_entry(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    store_artwork_policies(hass, ARTWORK_ACCESS_SCHEMA({"server-test": {}}))
    result = await _open(hass, artwork_entry)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["reason"] == "artwork_yaml_read_only"
    store_artwork_policies(hass, {})
    result = await _open(hass, artwork_entry)
    hass.config_entries.async_update_entry(
        artwork_entry, options={"artwork_access": {"enabled": True}}
    )
    result = await _choose(hass, result, "artwork_enable")
    assert result["reason"] == "artwork_options_changed"


@pytest.mark.parametrize(
    "step", ["artwork_edit", "artwork_remove", "artwork_add", "artwork_disable"]
)
async def test_changed_policy_invalidates_action(
    hass: HomeAssistant, artwork_entry: MockConfigEntry, step: str
) -> None:
    hass.config_entries.async_update_entry(
        artwork_entry,
        options={
            "artwork_access": {"enabled": True, "profiles": {"former-user": "former-profile"}}
        },
    )
    with patch("custom_components.embymedia.artwork_options.EmbyClient", autospec=True) as ctor:
        ctor.return_value.async_get_server_info.return_value = {"Id": "wrong-server"}
        result = await _open(hass, artwork_entry)
        assert result["step_id"] == "artwork_unavailable"
        hass.config_entries.async_update_entry(
            artwork_entry, options={"artwork_access": {"enabled": False}}
        )
        result = await _choose(hass, result, step)
        assert result["reason"] == "artwork_options_changed"


async def test_reenable_and_remove_when_lookup_unavailable(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(
        artwork_entry,
        options={"artwork_access": {"enabled": False, "profiles": {"old-user": "old-profile"}}},
        data={},
    )
    result = await _choose(hass, await _open(hass, artwork_entry), "artwork_enable")
    assert result["errors"]["base"] == "artwork_lookup_failed"
    hass.config_entries.async_update_entry(
        artwork_entry,
        options={"artwork_access": {"enabled": True, "profiles": {"old-user": "old-profile"}}},
    )
    result = await _choose(hass, await _open(hass, artwork_entry), "artwork_remove")
    assert result["errors"]["base"] == "artwork_lookup_failed"


async def test_mapping_stale_profile_after_display_and_no_choices(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    user = await hass.auth.async_create_user("Viewer")
    hass.config_entries.async_update_entry(
        artwork_entry, options={"artwork_access": {"enabled": True}}
    )
    with patch("custom_components.embymedia.artwork_options.EmbyClient", autospec=True) as ctor:
        client = ctor.return_value
        client.async_get_server_info.return_value = {"Id": "server-test"}
        client.async_get_browsing_profiles.return_value = []
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")
        assert result["errors"]["base"] == "artwork_no_choices"
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("profile-a", "Profile A")
        ]
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")
        client.async_get_browsing_profiles.return_value = [
            EmbyBrowsingProfile("profile-b", "Profile B")
        ]
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": user.id, "emby_profile": "profile-a"}
        )
        assert result["errors"]["base"] == "artwork_choice_stale"


async def test_mapping_policy_changes_during_fresh_lookup(
    hass: HomeAssistant, artwork_entry: MockConfigEntry
) -> None:
    user = await hass.auth.async_create_user("Viewer")
    hass.config_entries.async_update_entry(
        artwork_entry, options={"artwork_access": {"enabled": True}}
    )
    profiles = [EmbyBrowsingProfile("profile-a", "Profile A")]
    with patch("custom_components.embymedia.artwork_options.EmbyClient", autospec=True) as ctor:
        client = ctor.return_value
        client.async_get_server_info.return_value = {"Id": "server-test"}
        client.async_get_browsing_profiles.return_value = profiles
        result = await _choose(hass, await _open(hass, artwork_entry), "artwork_add")

        async def change_policy() -> list[EmbyBrowsingProfile]:
            store_artwork_policies(hass, ARTWORK_ACCESS_SCHEMA({"server-test": {}}))
            return profiles

        client.async_get_browsing_profiles.side_effect = change_policy
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"ha_user": user.id, "emby_profile": "profile-a"}
        )
        assert result["reason"] == "artwork_yaml_read_only"
        assert artwork_entry.options["artwork_access"] == {"enabled": True}


def test_options_translation_parity() -> None:
    component = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN

    def shape(value: object) -> object:
        if isinstance(value, dict):
            return {key: shape(child) for key, child in value.items()}
        assert isinstance(value, str) and value.strip()
        return {field for _, field, _, _ in Formatter().parse(value) if field is not None}

    expected = shape(json.loads((component / "strings.json").read_text())["options"])
    for locale in (component / "translations").glob("*.json"):
        assert shape(json.loads(locale.read_text())["options"]) == expected, locale.name
