"""Native, administrator-only artwork policy options steps."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from html import escape
from typing import TYPE_CHECKING, cast

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectOptionDict, SelectSelector, SelectSelectorMode

from .api import EmbyClient
from .artwork_policy import (
    CONF_ARTWORK_ACCESS,
    ArtworkPolicy,
    get_yaml_artwork_policy,
    is_artwork_id,
    read_native_artwork_policy,
)
from .const import CONF_API_KEY, CONF_VERIFY_SSL, DEFAULT_PORT, DEFAULT_SSL, DEFAULT_VERIFY_SSL
from .exceptions import EmbyError

if TYPE_CHECKING:
    from .const import EmbyRuntimeData

_UNMAPPED = "allow_unmapped_users"
_SHARED = "allow_shared_urls"
_CONNECTION_KEYS = (CONF_HOST, CONF_PORT, CONF_SSL, CONF_VERIFY_SSL, CONF_API_KEY)


@dataclass(frozen=True, slots=True)
class _Directory:
    """Fresh display labels indexed by stable identifiers, never stored in options."""

    users: dict[str, str]
    profiles: dict[str, str]


def _unique_labels(values: dict[str, str]) -> dict[str, str]:
    """Disambiguate equal or missing display names without showing account IDs."""
    counts = Counter(name.casefold() for name in values.values())
    return {
        key: f"{name} (#{index})" if not name or counts[name.casefold()] > 1 else name
        for index, (key, name) in enumerate(
            sorted(values.items(), key=lambda p: (p[1].casefold(), p[0])), 1
        )
    }


def _select(labels: dict[str, str]) -> SelectSelector:
    options: list[SelectOptionDict] = [
        {"value": key, "label": label} for key, label in labels.items()
    ]
    return SelectSelector({"options": options, "mode": SelectSelectorMode.DROPDOWN})


def _markdown_label(label: str) -> str:
    """Render untrusted display names as text, not Markdown or HTML."""
    return "".join(
        f"\\{char}" if char in r"\`*_{}[]()#!|~" else char
        for char in escape(" ".join(label.split()), quote=False)
    )


class ArtworkOptionsFlow(OptionsFlowWithReload):
    """Artwork flow steps shared with the main integration options handler."""

    _artwork_snapshot: tuple[object, ...] | None = None
    _edit_user: str | None = None

    def _server_id(self) -> str:
        runtime = cast("EmbyRuntimeData | None", getattr(self.config_entry, "runtime_data", None))
        return (
            runtime.session_coordinator.server_id if runtime else self.config_entry.unique_id or ""
        )

    def _snapshot(self) -> tuple[object, ...]:
        return (
            self._server_id(),
            *(self.config_entry.data.get(key) for key in _CONNECTION_KEYS),
            self.config_entry.options.get(CONF_ARTWORK_ACCESS),
        )

    def _native(self) -> tuple[bool, ArtworkPolicy]:
        return read_native_artwork_policy(self.config_entry.options.get(CONF_ARTWORK_ACCESS))

    async def _async_directory(self) -> _Directory | None:
        entry = self.config_entry
        server_id = self._server_id()
        host = entry.data.get(CONF_HOST)
        key = entry.data.get(CONF_API_KEY)
        if not server_id or not host or not key:
            return None
        client = EmbyClient(
            host=host,
            port=entry.data.get(CONF_PORT, DEFAULT_PORT),
            api_key=key,
            ssl=entry.data.get(CONF_SSL, DEFAULT_SSL),
            verify_ssl=entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
            session=async_get_clientsession(self.hass),
        )
        try:
            if (await client.async_get_server_info())["Id"] != server_id:
                return None
            profiles = await client.async_get_browsing_profiles()
        except EmbyError:
            return None
        users = await self.hass.auth.async_get_users()
        return _Directory(
            _unique_labels(
                {
                    u.id: u.name or ""
                    for u in users
                    if u.is_active and not u.system_generated and is_artwork_id(u.id)
                }
            ),
            _unique_labels({p.user_id: p.name for p in profiles if is_artwork_id(p.user_id)}),
        )

    @staticmethod
    def _mapping_labels(policy: ArtworkPolicy, directory: _Directory | None) -> dict[str, str]:
        return {
            user: f"#{index}: {directory.users.get(user, '—')} → {directory.profiles.get(profile, '—')}"
            if directory
            else f"#{index}"
            for index, (user, profile) in enumerate(sorted(policy.profiles.items()), 1)
        }

    def _summary(self, policy: ArtworkPolicy, directory: _Directory | None) -> dict[str, str]:
        labels = self._mapping_labels(policy, directory)
        return {
            "server_id": server_id if is_artwork_id(server_id := self._server_id()) else "—",
            "allow_unmapped_users": "✓" if policy.allow_unmapped_users else "✗",
            "allow_shared_urls": "✓" if policy.allow_shared_urls else "✗",
            "mappings": " · ".join(_markdown_label(label) for label in labels.values()) or "0",
        }

    async def async_step_artwork(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Show the effective policy and the actions available for its source."""
        enabled, native = self._native()
        snapshot = self._snapshot()
        yaml = get_yaml_artwork_policy(self.hass, self._server_id())
        policy = native if yaml is None else yaml
        directory = await self._async_directory() if policy.profiles else None
        summary = self._summary(policy, directory)
        if yaml is not None:
            if user_input is not None:
                return self.async_abort(reason="artwork_yaml_read_only")
            return self.async_show_form(
                step_id="artwork_yaml",
                description_placeholders=summary,
                errors={"base": "artwork_lookup_failed"}
                if policy.profiles and directory is None
                else {},
                last_step=True,
            )

        self._artwork_snapshot = snapshot
        self._edit_user = None
        if enabled:
            menu = ["artwork_defaults", "artwork_add"]
            if policy.profiles:
                menu += ["artwork_edit", "artwork_remove"]
            menu.append("artwork_disable")
            step = "artwork_unavailable" if policy.profiles and directory is None else "artwork"
        else:
            menu = ["artwork_enable"]
            step = "artwork_off"
        return self.async_show_menu(
            step_id=step, menu_options=menu, description_placeholders=summary
        )

    async def async_step_artwork_yaml(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Close the read-only screen without modifying options."""
        return await self.async_step_artwork(user_input)

    async_step_artwork_off = async_step_artwork
    async_step_artwork_unavailable = async_step_artwork

    def _guard(self, *, enabled: bool) -> ConfigFlowResult | None:
        if get_yaml_artwork_policy(self.hass, self._server_id()) is not None:
            return self.async_abort(reason="artwork_yaml_read_only")
        if self._artwork_snapshot != self._snapshot() or self._native()[0] != enabled:
            return self.async_abort(reason="artwork_options_changed")
        return None

    def _save(
        self, policy: ArtworkPolicy, *, enabled: bool, previously_enabled: bool
    ) -> ConfigFlowResult:
        if (conflict := self._guard(enabled=previously_enabled)) is not None:
            return conflict
        return self.async_create_entry(
            title="",
            data={
                **self.config_entry.options,
                CONF_ARTWORK_ACCESS: {
                    "enabled": enabled,
                    _UNMAPPED: policy.allow_unmapped_users,
                    _SHARED: policy.allow_shared_urls,
                    "profiles": dict(policy.profiles),
                },
            },
        )

    async def async_step_artwork_enable(
        self, user_input: dict[str, bool] | None = None
    ) -> ConfigFlowResult:
        """Review saved mappings and defaults before applying the policy."""
        return await self._async_defaults(user_input, enabling=True)

    async def async_step_artwork_defaults(
        self, user_input: dict[str, bool] | None = None
    ) -> ConfigFlowResult:
        """Change the two independent allowances."""
        return await self._async_defaults(user_input, enabling=False)

    async def _async_defaults(
        self, user_input: dict[str, bool] | None, *, enabling: bool
    ) -> ConfigFlowResult:
        if (conflict := self._guard(enabled=not enabling)) is not None:
            return conflict
        policy = self._native()[1]
        directory = await self._async_directory() if policy.profiles else None
        errors: dict[str, str] = {}
        if policy.profiles and directory is None:
            errors["base"] = "artwork_lookup_failed"
        if user_input is not None and not errors:
            updated = replace(
                policy,
                allow_unmapped_users=user_input[_UNMAPPED],
                allow_shared_urls=user_input[_SHARED],
            )
            relaxes = (updated.allow_unmapped_users and not policy.allow_unmapped_users) or (
                updated.allow_shared_urls and not policy.allow_shared_urls
            )
            if not enabling and relaxes and not user_input.get("confirm"):
                errors["confirm"] = "artwork_confirm_required"
            else:
                return self._save(updated, enabled=True, previously_enabled=not enabling)
        fields: dict[vol.Marker, object] = {
            vol.Required(_UNMAPPED, default=policy.allow_unmapped_users): bool,
            vol.Required(_SHARED, default=policy.allow_shared_urls): bool,
        }
        if not enabling:
            fields[vol.Optional("confirm", default=False)] = bool
        summary = self._summary(policy, directory)
        return self.async_show_form(
            step_id="artwork_enable" if enabling else "artwork_defaults",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders=summary,
            last_step=True,
        )

    async def async_step_artwork_disable(
        self, user_input: dict[str, bool] | None = None
    ) -> ConfigFlowResult:
        """Disable enforcement without deleting the settings."""
        if (conflict := self._guard(enabled=True)) is not None:
            return conflict
        if user_input and user_input["confirm"]:
            return self._save(self._native()[1], enabled=False, previously_enabled=True)
        return self.async_show_form(
            step_id="artwork_disable",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            errors={"confirm": "artwork_confirm_required"} if user_input else {},
            last_step=True,
        )

    async def async_step_artwork_edit(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Choose the mapping to replace, including stale mappings."""
        if (conflict := self._guard(enabled=True)) is not None:
            return conflict
        policy = self._native()[1]
        if user_input is not None:
            self._edit_user = user_input["ha_user"]
            return await self.async_step_artwork_replace()
        directory = await self._async_directory()
        return self.async_show_form(
            step_id="artwork_edit",
            data_schema=vol.Schema(
                {vol.Required("ha_user"): _select(self._mapping_labels(policy, directory))}
            ),
            errors={"base": "artwork_lookup_failed"} if directory is None else {},
            last_step=False,
        )

    async def async_step_artwork_add(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Add an unambiguous association between active accounts."""
        return await self._async_mapping(user_input, replacing=False)

    async def async_step_artwork_replace(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Replace an association without dropping it if validation fails."""
        return await self._async_mapping(user_input, replacing=True)

    async def _async_mapping(
        self, user_input: dict[str, object] | None, *, replacing: bool
    ) -> ConfigFlowResult:
        if (conflict := self._guard(enabled=True)) is not None:
            return conflict
        policy = self._native()[1]
        directory = await self._async_directory()
        errors: dict[str, str] = {}
        form: _Directory | None = None
        if directory is None:
            errors["base"] = "artwork_lookup_failed"
        else:
            choices = {
                k: v
                for k, v in directory.users.items()
                if (k == self._edit_user if replacing else k not in policy.profiles)
            }
            if not choices or not directory.profiles:
                errors["base"] = "artwork_no_choices"
            elif user_input and (
                user_input["ha_user"] not in choices
                or user_input["emby_profile"] not in directory.profiles
            ):
                errors["base"] = "artwork_choice_stale"
            elif user_input and replacing and not user_input.get("confirm"):
                errors["confirm"] = "artwork_confirm_required"
            elif user_input:
                profiles = dict(policy.profiles)
                if replacing:
                    profiles.pop(cast("str", self._edit_user))
                profiles[cast("str", user_input["ha_user"])] = cast(
                    "str", user_input["emby_profile"]
                )
                return self._save(
                    replace(policy, profiles=profiles), enabled=True, previously_enabled=True
                )
            if choices and directory.profiles:
                form = _Directory(choices, directory.profiles)
        # With no selectable options, a fieldless submit retries the fresh lookup.
        fields: dict[vol.Marker, object] = {}
        if form is not None:
            fields = {
                vol.Required("ha_user"): _select(form.users),
                vol.Required("emby_profile"): _select(form.profiles),
            }
            if replacing:
                fields[vol.Required("confirm", default=False)] = bool
        return self.async_show_form(
            step_id="artwork_replace" if replacing else "artwork_add",
            data_schema=vol.Schema(fields),
            errors=errors,
            last_step=True,
        )

    async def async_step_artwork_remove(
        self, user_input: dict[str, object] | None = None
    ) -> ConfigFlowResult:
        """Remove a mapping after showing the effect of the unmapped allowance."""
        if (conflict := self._guard(enabled=True)) is not None:
            return conflict
        policy = self._native()[1]
        directory = await self._async_directory()
        errors: dict[str, str] = {}
        if directory is None:
            errors["base"] = "artwork_lookup_failed"
        elif user_input:
            if user_input["confirm"]:
                profiles = dict(policy.profiles)
                profiles.pop(cast("str", user_input["ha_user"]))
                return self._save(
                    replace(policy, profiles=profiles), enabled=True, previously_enabled=True
                )
            errors["confirm"] = "artwork_confirm_required"
        return self.async_show_form(
            step_id="artwork_remove",
            data_schema=vol.Schema(
                {
                    vol.Required("ha_user"): _select(self._mapping_labels(policy, directory)),
                    vol.Required("confirm", default=False): bool,
                }
            ),
            errors=errors,
            description_placeholders=self._summary(policy, directory),
            last_step=True,
        )
