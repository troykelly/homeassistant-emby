"""Tests for the single configured-user resolution (issue #340)."""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.embymedia.const import CONF_USER_ID, get_configured_user_id


def _entry(data: dict[str, str], options: dict[str, str]) -> MagicMock:
    entry = MagicMock()
    entry.data = data
    entry.options = options
    return entry


def test_user_from_data() -> None:
    assert get_configured_user_id(_entry({CONF_USER_ID: "a"}, {})) == "a"


def test_user_from_options_when_data_missing() -> None:
    assert get_configured_user_id(_entry({}, {CONF_USER_ID: "a"})) == "a"


def test_data_wins_over_options() -> None:
    assert get_configured_user_id(_entry({CONF_USER_ID: "a"}, {CONF_USER_ID: "b"})) == "a"


def test_unscoped_returns_none() -> None:
    assert get_configured_user_id(_entry({}, {})) is None


def test_empty_string_is_unscoped() -> None:
    assert get_configured_user_id(_entry({CONF_USER_ID: ""}, {})) is None


def test_empty_data_is_unscoped_even_if_options_set() -> None:
    """F5: a present-but-empty data value means unscoped; options do not override it."""
    assert get_configured_user_id(_entry({CONF_USER_ID: ""}, {CONF_USER_ID: "b"})) is None
