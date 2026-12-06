"""Guard the one-item-per-call invariant behind service dedupe (issue #459).

Service dedupe keys user item actions by (server, user) without item_id, and
timer, series timer, library, playlist and collection actions by server only.
Dedupe is correct only because each of those calls takes exactly one target
value. If a schema accepted a list for such a field, dedupe would silently drop
operations.

services.DEDUPE_SINGLE_TARGET_SCHEMAS declares every dedupe-keyed service with
its schema and its single-target field. These tests bind that declaration to the
real hass.services.async_register calls in async_setup_services, so a change to a
registration or to a schema fails the suite.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
import voluptuous as vol

from custom_components.embymedia import services

EXPECTED_SERVICES: frozenset[str] = frozenset(
    {
        "mark_played",
        "mark_unplayed",
        "add_favorite",
        "remove_favorite",
        "play_instant_mix",
        "play_similar",
        "refresh_library",
        "cancel_recording",
        "cancel_series_timer",
        "add_to_playlist",
        "remove_from_playlist",
        "add_to_collection",
        "remove_from_collection",
    }
)


def _registered_schemas() -> dict[str, vol.Schema | None]:
    """Run async_setup_services against a recording hass and return schema per service."""
    registered: dict[str, vol.Schema | None] = {}

    def record(
        domain: str,
        service: str,
        service_func: object,
        schema: vol.Schema | None = None,
        supports_response: object = None,
        job_type: object = None,
        *,
        description_placeholders: object = None,
    ) -> None:
        registered[service] = schema

    hass = MagicMock()
    hass.services.has_service.return_value = False
    hass.services.async_register.side_effect = record

    asyncio.run(services.async_setup_services(hass))
    return registered


def test_declaration_covers_every_dedupe_keyed_service() -> None:
    """The declaration lists every item, timer, series timer and library service."""
    assert frozenset(services.DEDUPE_SINGLE_TARGET_SCHEMAS) == EXPECTED_SERVICES


def test_declaration_matches_real_registrations() -> None:
    """Each declared schema is the same object that async_setup_services registers."""
    registered = _registered_schemas()
    for service_name, (schema, _field) in services.DEDUPE_SINGLE_TARGET_SCHEMAS.items():
        assert service_name in registered, f"{service_name} is not registered"
        assert registered[service_name] is schema, f"{service_name} schema differs from declaration"


def test_declared_field_is_a_schema_key() -> None:
    """Each declared single-target field is a key of its registered schema."""
    for service_name, (schema, field) in services.DEDUPE_SINGLE_TARGET_SCHEMAS.items():
        keys = {getattr(key, "schema", key) for key in schema.schema}
        assert field in keys, f"{service_name} schema has no {field} key"


_FILLER_VALUES: dict[str, object] = {
    "user_id": "user-1",
    "name": "playlist-1",
    "media_type": "Audio",
    "item_ids": ["item-1"],
    "playlist_item_ids": ["entry-1"],
    "collection_name": "collection-1",
}


def _payload(schema: vol.Schema, field: str, value: object) -> dict[str, object]:
    """Build a call payload: the target field plus a valid value for every other required key."""
    payload: dict[str, object] = {field: value}
    for key in schema.schema:
        name = getattr(key, "schema", key)
        if isinstance(key, vol.Required) and name != field:
            payload[name] = _FILLER_VALUES[name]
    return payload


def test_declared_schemas_accept_one_target_value() -> None:
    """Every declared schema accepts one target value for its single-target field."""
    for service_name, (schema, field) in services.DEDUPE_SINGLE_TARGET_SCHEMAS.items():
        schema(_payload(schema, field, "value-1"))
        assert service_name in EXPECTED_SERVICES


@pytest.mark.parametrize(
    "service_name",
    sorted(EXPECTED_SERVICES),
)
def test_declared_schemas_reject_multiple_target_values(service_name: str) -> None:
    """Each declared schema rejects two target values, at the exact field path."""
    schema, field = services.DEDUPE_SINGLE_TARGET_SCHEMAS[service_name]
    with pytest.raises(vol.MultipleInvalid) as excinfo:
        schema(_payload(schema, field, ["value-1", "value-2"]))
    assert excinfo.value.errors[0].path == [field]
