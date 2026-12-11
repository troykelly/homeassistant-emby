"""Regression tests for discovery sensor image URLs on a real coordinator (#526).

The discovery sensors call ``self.coordinator.get_image_url``. Their coordinator
is ``EmbyDiscoveryCoordinator``; these tests use the real class (not a mock that
already has ``get_image_url``) so a missing method fails here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.http.auth import SIGN_QUERY_PARAM
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator_discovery import (
    EmbyDiscoveryCoordinator,
    EmbyDiscoveryData,
)
from custom_components.embymedia.sensor_discovery import (
    EmbyContinueWatchingSensor,
    EmbyNextUpSensor,
    EmbyRecentlyAddedSensor,
    EmbySuggestionsSensor,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SERVER_ID = "server-526"
API_KEY = "super-secret-key"


@pytest.fixture
def coordinator(hass: HomeAssistant) -> EmbyDiscoveryCoordinator:
    """Return a real discovery coordinator with recently added and suggestions data."""
    hass.data["http.auth"] = "content-refresh-token-id"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": API_KEY},
        unique_id=SERVER_ID,
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.base_url = "http://emby.local:8096"
    client.api_key = API_KEY
    coord = EmbyDiscoveryCoordinator(
        hass=hass,
        client=client,
        server_id=SERVER_ID,
        config_entry=entry,
        user_id="user-1",
        user_name="Viewer",
    )
    coord.data = EmbyDiscoveryData(
        next_up=[
            {
                "Id": "episode1",
                "Name": "Next Episode",
                "Type": "Episode",
                "SeriesId": "series1",
                "SeriesPrimaryImageTag": "seriestag1",
                "ImageTags": {"Primary": "episodetag1"},
            },
        ],
        continue_watching=[
            {
                "Id": "watch1",
                "Name": "Continue Movie",
                "Type": "Movie",
                "ImageTags": {"Primary": "watchtag1"},
                "UserData": {"PlayedPercentage": 50},
            },
        ],
        recently_added=[
            {
                "Id": "new1",
                "Name": "New Movie",
                "Type": "Movie",
                "ImageTags": {"Primary": "newtag1"},
            },
        ],
        suggestions=[
            {
                "Id": "suggest1",
                "Name": "Suggested Movie",
                "Type": "Movie",
                "ImageTags": {"Primary": "suggesttag1"},
            },
        ],
    )
    coord.last_update_success = True
    return coord


def _assert_signed_proxy_path(url: str | None, item_id: str, image_type: str) -> None:
    """Assert url is a HA-signed image proxy path with no server key."""
    assert url is not None
    parts = urlsplit(url)
    assert parts.scheme == ""
    assert parts.netloc == ""
    assert f"/{SERVER_ID}/{item_id}/{image_type}" in parts.path
    assert SIGN_QUERY_PARAM in parse_qs(parts.query)
    assert API_KEY not in url
    assert "api_key" not in url


def test_get_image_url_uses_signed_proxy(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """_get_image_url on a real coordinator returns a signed proxy path."""
    sensor = EmbyRecentlyAddedSensor(coordinator, "Emby Server")

    url = sensor._get_image_url("new1", {"Primary": "newtag1"})

    _assert_signed_proxy_path(url, "new1", "Primary")
    query = parse_qs(urlsplit(url or "").query)
    assert query["tag"] == ["newtag1"]
    assert query["maxWidth"] == ["300"]
    assert query["maxHeight"] == ["450"]


def test_get_series_image_url_uses_signed_proxy(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """_get_series_image_url on a real coordinator returns a signed proxy path."""
    sensor = EmbySuggestionsSensor(coordinator, "Emby Server")

    url = sensor._get_series_image_url("series1", "seriestag")

    _assert_signed_proxy_path(url, "series1", "Primary")


def test_recently_added_attributes_have_signed_image_urls(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """Recently added sensor builds attributes without an exception."""
    sensor = EmbyRecentlyAddedSensor(coordinator, "Emby Server")

    attrs = sensor.extra_state_attributes

    assert attrs is not None
    item = attrs["items"][0]
    _assert_signed_proxy_path(item["image_url"], "new1", "Primary")
    _assert_signed_proxy_path(item["backdrop_url"], "new1", "Backdrop")


def test_suggestions_attributes_have_signed_image_urls(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """Suggestions sensor builds attributes without an exception."""
    sensor = EmbySuggestionsSensor(coordinator, "Emby Server")

    attrs = sensor.extra_state_attributes

    assert attrs is not None
    item = attrs["items"][0]
    _assert_signed_proxy_path(item["image_url"], "suggest1", "Primary")


def test_next_up_attributes_have_signed_series_image_urls(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """Next-up attributes use a signed series image with the real coordinator."""
    sensor = EmbyNextUpSensor(coordinator, "Emby Server")

    attrs = sensor.extra_state_attributes

    assert attrs is not None
    item = attrs["items"][0]
    _assert_signed_proxy_path(item["image_url"], "series1", "Primary")
    assert parse_qs(urlsplit(item["image_url"]).query)["tag"] == ["seriestag1"]
    _assert_signed_proxy_path(item["backdrop_url"], "episode1", "Backdrop")


def test_continue_watching_attributes_have_signed_image_urls(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """Continue-watching attributes use a signed item image with the real coordinator."""
    sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")

    attrs = sensor.extra_state_attributes

    assert attrs is not None
    item = attrs["items"][0]
    _assert_signed_proxy_path(item["image_url"], "watch1", "Primary")
    assert parse_qs(urlsplit(item["image_url"]).query)["tag"] == ["watchtag1"]
    _assert_signed_proxy_path(item["backdrop_url"], "watch1", "Backdrop")


def test_coordinator_get_image_url_without_optional_params(
    hass: HomeAssistant, coordinator: EmbyDiscoveryCoordinator
) -> None:
    """get_image_url with only an item id forwards no size or tag params."""
    url = coordinator.get_image_url("item-9")

    _assert_signed_proxy_path(url, "item-9", "Primary")
    query = parse_qs(urlsplit(url).query)
    assert set(query) == {SIGN_QUERY_PARAM}
