"""Per-server access policies for the integration's artwork proxy."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, TypedDict, cast

import voluptuous as vol
from homeassistant.core import callback
from homeassistant.helpers.start import async_at_started
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant

    from .const import EmbyRuntimeData

_LOGGER = logging.getLogger(__name__)

CONF_ARTWORK_ACCESS: Final = "artwork_access"
_ID_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass(frozen=True, slots=True)
class ArtworkPolicy:
    """Artwork permissions and HA-to-Emby profile mappings for one server."""

    allow_unmapped_users: bool = True
    allow_shared_urls: bool = True
    profiles: Mapping[str, str] = field(default_factory=dict)


class _PolicyConfig(TypedDict):
    """A server policy after validation and insertion of defaults."""

    allow_unmapped_users: bool
    allow_shared_urls: bool
    profiles: dict[str, str]


def _validate_id(value: object) -> str:
    """Accept only nonempty safe path segments without normalizing IDs."""
    if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
        msg = "expected a string ID of 1-128 ASCII letters, digits, underscores or hyphens"
        raise vol.Invalid(msg)
    return value


ARTWORK_ACCESS_SCHEMA: Final = vol.Schema(
    {
        _validate_id: {
            vol.Optional("allow_unmapped_users", default=True): bool,
            vol.Optional("allow_shared_urls", default=True): bool,
            vol.Optional("profiles", default=dict): {_validate_id: _validate_id},
        }
    }
)

_DATA_ARTWORK_POLICIES: Final[HassKey[dict[str, ArtworkPolicy]]] = HassKey(
    f"{DOMAIN}_artwork_access"
)


@callback
def store_artwork_policies(hass: HomeAssistant, config: Mapping[str, _PolicyConfig]) -> None:
    """Store a snapshot of the validated YAML, separate from config entries."""
    hass.data[_DATA_ARTWORK_POLICIES] = {
        server_id: ArtworkPolicy(
            allow_unmapped_users=policy["allow_unmapped_users"],
            allow_shared_urls=policy["allow_shared_urls"],
            profiles=MappingProxyType(dict(policy["profiles"])),
        )
        for server_id, policy in config.items()
    }
    if config:
        async_at_started(hass, _warn_unmatched_artwork_policies)


@callback
def _warn_unmatched_artwork_policies(hass: HomeAssistant) -> None:
    """Check for unmatched YAML keys once entries have had a chance to load."""
    known_ids: set[str | None] = set()
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        # Prefer the ID used by the proxy; fall back to the stored ID when offline.
        runtime = cast("EmbyRuntimeData | None", getattr(entry, "runtime_data", None))
        known_ids.add(entry.unique_id if runtime is None else runtime.session_coordinator.server_id)

    if unmatched := hass.data[_DATA_ARTWORK_POLICIES].keys() - known_ids:
        _LOGGER.warning(
            "%d artwork_access server ID(s) do not match any Emby Media entry; "
            "these policies are not in effect for any known server. Check the server IDs "
            "against your integration diagnostics, update the YAML, and restart Home Assistant.",
            len(unmatched),
        )


@callback
def get_artwork_policy(hass: HomeAssistant, server_id: str) -> ArtworkPolicy | None:
    """Return the YAML policy for this server, or None if it is not configured."""
    policies = hass.data.get(_DATA_ARTWORK_POLICIES)
    return policies.get(server_id) if policies is not None else None
