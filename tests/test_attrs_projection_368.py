"""Tests for #368: discovery attribute projection, image writes and recorder exclusion."""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.image import Image
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.embymedia.coordinator_discovery import (
    EmbyDiscoveryCoordinator,
    EmbyDiscoveryData,
)
from custom_components.embymedia.image_discovery import EmbyNextUpImage
from custom_components.embymedia.sensor import (
    EmbyConnectedDevicesSensor,
    EmbyPluginCountSensor,
)
from custom_components.embymedia.sensor_discovery import (
    EmbyContinueWatchingSensor,
    EmbyNextUpSensor,
    EmbyRecentlyAddedSensor,
    EmbySuggestionsSensor,
)


def _url(
    item_id: str,
    image_type: str = "Primary",
    max_width: int | None = None,
    max_height: int | None = None,
    tag: str | None = None,
) -> str:
    """Stand-in for the signed image URL helper (counted by tests)."""
    return f"https://ha.local/emby/{item_id}/{image_type}?tag={tag}&w={max_width}&h={max_height}"


def _item(index: int, *, tag: str | None = None) -> dict[str, object]:
    """Build one continue-watching style item."""
    tags: dict[str, str] = {"Primary": tag or f"tag{index}", "Backdrop": f"bd{index}"}
    return {
        "Id": f"item{index}",
        "Name": f"Movie {index}",
        "Type": "Movie",
        "SeriesName": "",
        "SeriesId": None,
        "UserData": {"PlayedPercentage": 25.0},
        "ImageTags": tags,
    }


def _twenty_items() -> list[dict[str, object]]:
    return [_item(i) for i in range(20)]


@pytest.fixture
def url_counter() -> MagicMock:
    """Count signed image URL constructions on the coordinator."""
    return MagicMock(side_effect=_url)


@pytest.fixture
def coordinator(url_counter: MagicMock) -> MagicMock:
    """Discovery coordinator whose data is replaced per test."""
    coord = MagicMock(spec=EmbyDiscoveryCoordinator)
    coord.server_id = "server123"
    coord.server_name = "Emby Server"
    coord.user_id = "user456"
    coord.user_name = "testuser"
    coord.last_update_success = True
    coord.client = MagicMock()
    coord.get_image_url = url_counter
    coord.data = EmbyDiscoveryData(
        next_up=[],
        continue_watching=_twenty_items(),
        recently_added=[],
        suggestions=[],
    )
    return coord


# ---------------------------------------------------------------------------
# (a) Stable category: list and URLs are not rebuilt per read
# ---------------------------------------------------------------------------


class TestStableCategoryProjection:
    """A stable 20-item category is projected once, not on every read."""

    def test_repeated_reads_do_not_construct_urls(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """Reading a stable 20-item category repeatedly builds URLs only once."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")

        _ = sensor.extra_state_attributes  # first read builds the projection
        built = url_counter.call_count
        assert built > 0

        for _ in range(5):
            _ = sensor.extra_state_attributes

        assert url_counter.call_count == built

    def test_unrelated_update_does_not_rebuild_list(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """An unrelated coordinator update (same category data) reuses the projection."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        first = sensor.extra_state_attributes
        built = url_counter.call_count

        # Unrelated category changes; continue_watching list stays the same object.
        coordinator.data = EmbyDiscoveryData(
            next_up=[],
            continue_watching=coordinator.data["continue_watching"],
            recently_added=[{"Id": "new", "Name": "New", "Type": "Movie", "ImageTags": {}}],
            suggestions=[],
        )
        second = sensor.extra_state_attributes

        assert url_counter.call_count == built
        assert second is first

    def test_equal_content_new_list_object_reuses_projection(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """A new list object with identical content does not rebuild URLs."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        _ = sensor.extra_state_attributes
        built = url_counter.call_count

        coordinator.data = EmbyDiscoveryData(
            next_up=[],
            continue_watching=_twenty_items(),
            recently_added=[],
            suggestions=[],
        )
        _ = sensor.extra_state_attributes

        assert url_counter.call_count == built

    def test_tag_change_rebuilds_projection(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """A real source change (artwork tag) rebuilds and yields the new URL."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        _ = sensor.extra_state_attributes
        built = url_counter.call_count

        changed = _twenty_items()
        changed[0] = _item(0, tag="new-tag")
        coordinator.data = EmbyDiscoveryData(
            next_up=[],
            continue_watching=changed,
            recently_added=[],
            suggestions=[],
        )
        attrs = sensor.extra_state_attributes

        assert url_counter.call_count > built
        items = attrs["items"]
        assert "tag=new-tag" in items[0]["image_url"]


@pytest.mark.parametrize(
    ("sensor_cls", "category"),
    [
        (EmbyNextUpSensor, "next_up"),
        (EmbyContinueWatchingSensor, "continue_watching"),
        (EmbyRecentlyAddedSensor, "recently_added"),
        (EmbySuggestionsSensor, "suggestions"),
    ],
)
def test_every_discovery_category_projects_once(
    sensor_cls: type[EmbyNextUpSensor],
    category: str,
    coordinator: MagicMock,
    url_counter: MagicMock,
) -> None:
    """Each discovery category caches its projection across repeated reads."""
    items = _twenty_items()
    if category == "next_up":
        data = EmbyDiscoveryData(
            next_up=items, continue_watching=[], recently_added=[], suggestions=[]
        )
    elif category == "continue_watching":
        data = EmbyDiscoveryData(
            next_up=[], continue_watching=items, recently_added=[], suggestions=[]
        )
    elif category == "recently_added":
        data = EmbyDiscoveryData(
            next_up=[], continue_watching=[], recently_added=items, suggestions=[]
        )
    else:
        data = EmbyDiscoveryData(
            next_up=[], continue_watching=[], recently_added=[], suggestions=items
        )
    coordinator.data = data
    sensor = sensor_cls(coordinator, "Emby Server")
    _ = sensor.extra_state_attributes
    built = url_counter.call_count
    for _ in range(3):
        _ = sensor.extra_state_attributes
    assert url_counter.call_count == built


class TestProjectionSignedUrlExpiry:
    """A reused projection is rebuilt before its signed image URLs expire."""

    def test_projection_rebuilt_after_safety_margin(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """An unchanged source rebuilds once the projection passes its max age."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        clock = "custom_components.embymedia.sensor_discovery.time.monotonic"
        with patch(clock, return_value=1000.0):
            _ = sensor.extra_state_attributes
        built = url_counter.call_count

        with patch(clock, return_value=1000.0 + 49 * 60):
            _ = sensor.extra_state_attributes
        assert url_counter.call_count == built  # still fresh: reused

        with patch(clock, return_value=1000.0 + 51 * 60):
            _ = sensor.extra_state_attributes
        assert url_counter.call_count > built  # past safety margin: rebuilt


# ---------------------------------------------------------------------------
# (b) Unrelated coordinator update does not write the image state
# ---------------------------------------------------------------------------


class TestImageWritesOnUnrelatedUpdate:
    """Image entities write state only when their item, tag or availability changes."""

    @pytest.fixture
    def image(self, coordinator: MagicMock) -> EmbyNextUpImage:
        hass = MagicMock()
        hass.data = {}
        coordinator.data = EmbyDiscoveryData(
            next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t1"}}],
            continue_watching=[],
            recently_added=[],
            suggestions=[],
        )
        return EmbyNextUpImage(hass, coordinator, "Emby Server")

    def test_unrelated_update_does_not_write_state(
        self, image: EmbyNextUpImage, coordinator: MagicMock
    ) -> None:
        """Coordinator update with the same first item and tag writes no image state."""
        with patch.object(CoordinatorEntity, "_handle_coordinator_update") as base:
            # Unrelated coordinator change: another category changes, next_up unchanged.
            coordinator.data = EmbyDiscoveryData(
                next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t1"}}],
                continue_watching=[{"Id": "x", "Type": "Movie", "ImageTags": {}}],
                recently_added=[],
                suggestions=[],
            )
            image._handle_coordinator_update()

        assert base.call_count == 0

    def test_tag_only_change_refreshes_artwork_once(
        self, image: EmbyNextUpImage, coordinator: MagicMock
    ) -> None:
        """A tag-only change on the first item invalidates and writes exactly once."""
        old_timestamp = image._attr_image_last_updated
        image._cached_image = Image(content_type="image/jpeg", content=b"old")

        with patch.object(CoordinatorEntity, "_handle_coordinator_update") as base:
            coordinator.data = EmbyDiscoveryData(
                next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t2"}}],
                continue_watching=[],
                recently_added=[],
                suggestions=[],
            )
            image._handle_coordinator_update()
            # Second update, same item and tag: no invalidation and no write.
            image._handle_coordinator_update()

        assert base.call_count == 1
        assert image._cached_image is None
        assert image._attr_image_last_updated != old_timestamp


# ---------------------------------------------------------------------------
# (d) Bulky volatile attributes are excluded from recorder history
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_cls", "bulky"),
    [
        (EmbyNextUpSensor, {"items"}),
        (EmbyContinueWatchingSensor, {"items"}),
        (EmbyRecentlyAddedSensor, {"items"}),
        (EmbySuggestionsSensor, {"items"}),
        (EmbyConnectedDevicesSensor, {"devices"}),
        (EmbyPluginCountSensor, {"plugins"}),
    ],
)
def test_bulky_attributes_are_unrecorded(
    entity_cls: Callable[..., object], bulky: set[str]
) -> None:
    """Large display-only list attributes are listed in _unrecorded_attributes."""
    unrecorded = getattr(entity_cls, "_unrecorded_attributes", frozenset())
    assert bulky <= set(unrecorded)


# ---------------------------------------------------------------------------
# (e) Live scalar state and recorded attributes are unchanged
# ---------------------------------------------------------------------------


def test_scalar_state_and_user_id_remain_recorded(
    coordinator: MagicMock,
) -> None:
    """Scalar state and user_id are not excluded from recorder history."""
    sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
    unrecorded = set(EmbyContinueWatchingSensor._unrecorded_attributes)

    assert sensor.native_value == 20
    assert "user_id" not in unrecorded
    assert "items" in sensor.extra_state_attributes
    assert sensor.extra_state_attributes["user_id"] == "user456"


# ---------------------------------------------------------------------------
# Review blocker 1: availability transitions must publish state
# ---------------------------------------------------------------------------


class TestImageAvailabilityTransitions:
    """An availability flip with an unchanged item and tag still publishes state."""

    @pytest.fixture
    def image(self, coordinator: MagicMock) -> EmbyNextUpImage:
        hass = MagicMock()
        hass.data = {}
        coordinator.data = EmbyDiscoveryData(
            next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t1"}}],
            continue_watching=[],
            recently_added=[],
            suggestions=[],
        )
        return EmbyNextUpImage(hass, coordinator, "Emby Server")

    def test_outage_and_recovery_publish_state(
        self, image: EmbyNextUpImage, coordinator: MagicMock
    ) -> None:
        """Unsuccessful then successful update with the same item and tag writes each time."""
        with patch.object(CoordinatorEntity, "_handle_coordinator_update") as base:
            coordinator.last_update_success = False
            image._handle_coordinator_update()  # outage: availability flips to False
            coordinator.last_update_success = True
            image._handle_coordinator_update()  # recovery: availability flips to True

        assert base.call_count == 2

    def test_tag_only_change_still_refreshes_once(
        self, image: EmbyNextUpImage, coordinator: MagicMock
    ) -> None:
        """A tag-only change still invalidates and publishes exactly once."""
        image._cached_image = Image(content_type="image/jpeg", content=b"old")
        with patch.object(CoordinatorEntity, "_handle_coordinator_update") as base:
            coordinator.data = EmbyDiscoveryData(
                next_up=[{"Id": "ep1", "Type": "Movie", "ImageTags": {"Primary": "t9"}}],
                continue_watching=[],
                recently_added=[],
                suggestions=[],
            )
            image._handle_coordinator_update()

        assert base.call_count == 1
        assert image._cached_image is None


# ---------------------------------------------------------------------------
# Review blocker 2: expiry uses a monotonic clock, not wall-clock time
# ---------------------------------------------------------------------------


class TestProjectionMonotonicExpiry:
    """Projection age is measured with a monotonic clock."""

    def test_backward_wall_clock_jump_does_not_extend_cache(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """Stepping the wall clock backwards must not keep an aged projection alive."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        with patch(
            "custom_components.embymedia.sensor_discovery.time.monotonic", return_value=1000.0
        ):
            _ = sensor.extra_state_attributes
        built = url_counter.call_count

        # Wall clock jumps far back; monotonic time has advanced past the margin.
        with patch(
            "custom_components.embymedia.sensor_discovery.time.monotonic",
            return_value=1000.0 + 51 * 60,
        ):
            _ = sensor.extra_state_attributes

        assert url_counter.call_count > built

    def test_negative_age_is_treated_as_expired(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """A projection stamped in the future (negative age) is rebuilt, not reused."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        clock = "custom_components.embymedia.sensor_discovery.time.monotonic"
        with patch(clock, return_value=5000.0):
            _ = sensor.extra_state_attributes
        built = url_counter.call_count

        # Clock reads earlier than the build time: age is negative.
        with patch(clock, return_value=4000.0):
            _ = sensor.extra_state_attributes

        assert url_counter.call_count > built

    def test_projection_age_reads_monotonic_clock_once_per_access(
        self, coordinator: MagicMock, url_counter: MagicMock
    ) -> None:
        """Projection age is read from the monotonic clock, once per access."""
        sensor = EmbyContinueWatchingSensor(coordinator, "Emby Server")
        with patch(
            "custom_components.embymedia.sensor_discovery.time.monotonic",
            side_effect=[1000.0, 1000.0],
        ) as clock:
            _ = sensor.extra_state_attributes
            _ = sensor.extra_state_attributes
        assert clock.call_count == 2
