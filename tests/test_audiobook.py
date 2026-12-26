"""Exact-target, profile-bound audiobook playback (#704)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.media_player import DATA_COMPONENT
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.embymedia.audiobook import async_play_audiobook
from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.exceptions import EmbyError
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.models import EmbySession

PLAYER = "media_player.reader"
USER = "profile"
CONTEXT = Context(user_id="caller")
DATA: dict[str, object] = {
    "library_id": "library",
    "item_id": "book",
    "mode": "start",
    "player_entity_id": PLAYER,
}
SESSION: dict[str, object] = {
    "Id": "session",
    "DeviceId": "player_one",
    "UserId": USER,
    "IsActive": True,
    "SupportsRemoteControl": True,
    "PlayableMediaTypes": ["Video", "Audio"],
    "AdditionalUsers": [],
}


@pytest.fixture
def lab() -> Iterator[MagicMock]:
    """Use no server, no real profiles, and no player commands."""
    lab = MagicMock()
    lab.user.is_active = True
    lab.user.system_generated = False
    lab.user.permissions.check_entity.return_value = True
    lab.hass.auth.async_get_user = AsyncMock(return_value=lab.user)
    lab.hass.data = {DATA_COMPONENT: lab.component}
    lab.coordinator.config_entry.entry_id = "entry"
    lab.coordinator.server_id = "server_with_underscore"
    lab.coordinator.last_update_success = True
    lab.coordinator.client.async_get_sessions = AsyncMock(return_value=[dict(SESSION)])
    lab.coordinator.client.async_play_items = AsyncMock()
    lab.player = MagicMock(spec=EmbyMediaPlayer)
    lab.player.coordinator = lab.coordinator
    lab.player.entity_id = PLAYER
    lab.player.unique_id = "server_with_underscore_player_one"
    lab.player.available = True
    lab.player.session = EmbySession(
        session_id="session",
        device_id="player_one",
        device_name="Reader",
        client_name="Test",
        user_id=USER,
        supports_remote_control=True,
        playable_media_types=("Audio",),
    )
    lab.component.get_entity.return_value = lab.player
    lab.entry.platform = DOMAIN
    lab.entry.config_entry_id = "entry"
    lab.entry.unique_id = lab.player.unique_id
    lab.entry.disabled = False
    lab.registry.async_get.return_value = lab.entry
    lab.book = {
        "Id": "book",
        "Type": "AudioBook",
        "RunTimeTicks": 90_000_000,
        "UserData": {"PlaybackPositionTicks": 15_000_001, "Played": False},
        "Chapters": [{"StartPositionTicks": 0}, {"StartPositionTicks": 23_000_003}],
    }
    with (
        patch("custom_components.embymedia.audiobook.er.async_get", return_value=lab.registry),
        patch(
            "custom_components.embymedia.audiobook.get_configured_user_id", return_value=USER
        ) as profile,
        patch(
            "custom_components.embymedia.audiobook.async_library_detail",
            return_value=(lab.book, "audiobooks"),
        ) as detail,
        patch("custom_components.embymedia.library_actions.async_require_library_access") as access,
    ):
        lab.profile = profile
        lab.detail = detail
        lab.access = access
        yield lab


async def play(
    lab: MagicMock, data: dict[str, object] = DATA, context: Context = CONTEXT
) -> dict[str, object]:
    """Call the player action after mocked schema and library preflight."""
    return await async_play_audiobook(lab.hass, lab.coordinator, USER, data, context)


@pytest.mark.parametrize(
    ("options", "ticks"),
    [
        ({}, 0),
        ({"mode": "resume"}, 15_000_001),
        ({"mode": "chapter", "chapter_index": 1}, 23_000_003),
    ],
)
async def test_play_exact_session(lab: MagicMock, options: dict[str, object], ticks: int) -> None:
    """Send one PlayNow with exact Emby ticks; do not claim playback succeeded."""
    assert await play(lab, {**DATA, **options}) == {
        "requested": True,
        "position_seconds": ticks / 10_000_000,
    }
    lab.detail.assert_awaited_once_with(lab.coordinator, USER, "library", "book")
    lab.access.assert_awaited_once_with(lab.hass, lab.coordinator, USER, CONTEXT)
    lab.user.permissions.check_entity.assert_called_with(PLAYER, POLICY_CONTROL)
    lab.coordinator.client.async_play_items.assert_awaited_once_with(
        "session", ["book"], start_position_ticks=ticks, play_command="PlayNow"
    )


@pytest.mark.parametrize(
    "issue",
    [
        "anonymous",
        "missing_user",
        "inactive",
        "system",
        "denied",
        "missing_registry",
        "wrong_entry",
        "other_platform",
        "disabled",
        "different_unique_id",
        "missing_component",
        "other_player",
        "other_coordinator",
        "unavailable",
        "offline",
        "wrong_user",
        "unsafe_session",
        "lost_profile",
    ],
)
async def test_no_fallback(lab: MagicMock, issue: str) -> None:
    """Reject foreign, unloaded, inactive and unauthorized HA targets."""
    context = CONTEXT
    if issue == "anonymous":
        context = Context()
    elif issue == "missing_user":
        lab.hass.auth.async_get_user.return_value = None
    elif issue == "inactive":
        lab.user.is_active = False
    elif issue == "system":
        lab.user.system_generated = True
    elif issue == "denied":
        lab.user.permissions.check_entity.return_value = False
    elif issue == "missing_registry":
        lab.registry.async_get.return_value = None
    elif issue == "wrong_entry":
        lab.entry.config_entry_id = "other"
    elif issue == "other_platform":
        lab.entry.platform = "other"
    elif issue == "disabled":
        lab.entry.disabled = True
    elif issue == "different_unique_id":
        lab.entry.unique_id = "another_device"
    elif issue == "missing_component":
        lab.hass.data = {}
    elif issue == "other_player":
        lab.component.get_entity.return_value = MagicMock()
    elif issue == "other_coordinator":
        lab.player.coordinator = MagicMock()
    elif issue == "unavailable":
        lab.player.available = False
    elif issue == "offline":
        lab.player.session = None
    elif issue == "wrong_user":
        lab.player.session = replace(lab.player.session, user_id="other")
    elif issue == "unsafe_session":
        lab.player.session = replace(lab.player.session, session_id="../other")
    else:
        lab.profile.return_value = "other"
    with pytest.raises(ServiceValidationError):
        await play(lab, context=context)
    lab.coordinator.client.async_play_items.assert_not_awaited()


@pytest.mark.parametrize(
    "sessions",
    [
        None,
        [],
        [None],
        [SESSION, SESSION],
        [SESSION, {**SESSION, "Id": "other"}],
        [SESSION, {**SESSION, "DeviceId": "other"}],
        *[
            [{**SESSION, **delta}]
            for delta in (
                {"IsActive": False},
                {"IsActive": 1},
                {"SupportsRemoteControl": False},
                {"UserId": "other"},
                {"UserId": None},
                {"AdditionalUsers": [{"UserId": "other"}]},
                {"AdditionalUsers": None},
                {"PlayableMediaTypes": "Audio"},
                {"PlayableMediaTypes": ["Video"]},
                {"Id": "other"},
                {"DeviceId": "other"},
            )
        ],
    ],
)
async def test_ambiguous_or_ineligible(lab: MagicMock, sessions: object) -> None:
    """Check the raw, uncollapsed session list; never fall back to the cached device."""
    lab.coordinator.client.async_get_sessions.return_value = sessions
    with pytest.raises(ServiceValidationError):
        await play(lab)
    lab.coordinator.client.async_play_items.assert_not_awaited()


@pytest.mark.parametrize(
    "change", ["profile", "user", "permission", "session", "player", "live", "access", "client"]
)
async def test_revalidate(lab: MagicMock, change: str) -> None:
    """Reject a target or authority change while metadata or sessions are in flight."""
    client = lab.coordinator.client

    def refresh() -> list[dict[str, object]]:
        if client.async_get_sessions.await_count == 2:
            if change == "profile":
                lab.profile.return_value = "other"
            elif change == "user":
                lab.user.is_active = False
            elif change == "permission":
                lab.user.permissions.check_entity.return_value = False
            elif change == "session":
                lab.player.session = replace(lab.player.session, session_id="new")
            elif change == "player":
                lab.component.get_entity.return_value = MagicMock(spec=EmbyMediaPlayer)
            elif change == "live":
                return [{**SESSION, "UserId": "other"}]
            elif change == "client":
                lab.coordinator.client = MagicMock()
        return [dict(SESSION)]

    client.async_get_sessions.side_effect = refresh
    if change == "access":
        lab.access.side_effect = ServiceValidationError("Profile disabled")
    with pytest.raises(ServiceValidationError):
        await play(lab)
    client.async_play_items.assert_not_awaited()
    lab.coordinator.client.async_play_items.assert_not_called()


@pytest.mark.parametrize("attribute", ["async_get_sessions", "async_play_items"])
async def test_sanitized_error(lab: MagicMock, attribute: str) -> None:
    """Suppress any upstream address or credential in the answer."""
    getattr(lab.coordinator.client, attribute).side_effect = EmbyError(
        "private-server/api_key=secret"
    )
    with pytest.raises(HomeAssistantError) as err:
        await play(lab)
    assert "private-server" not in str(err.value)
    assert err.value.__cause__ is None


async def test_invalid_chapter(lab: MagicMock) -> None:
    """Missing chapter cannot degrade to start."""
    with pytest.raises(ServiceValidationError):
        await play(lab, {**DATA, "mode": "chapter", "chapter_index": 2})
    lab.coordinator.client.async_play_items.assert_not_awaited()


@pytest.mark.parametrize(
    "overrides",
    [
        {"player_entity_id": "switch.reader"},
        {"item_id": "book,other"},
        {"mode": "start", "chapter_index": None},
        {"mode": "chapter", "chapter_index": True},
    ],
)
async def test_invalid_request(lab: MagicMock, overrides: dict[str, object]) -> None:
    """Reject malformed targets or offsets before the first async operation."""
    with pytest.raises(ServiceValidationError, match="Invalid audiobook playback selection"):
        await play(lab, {**DATA, **overrides})
    lab.hass.auth.async_get_user.assert_not_awaited()


async def test_detail_item_mismatch(lab: MagicMock) -> None:
    """Never play when the upstream detail represents another item."""
    lab.book["Id"] = "another_book"
    with pytest.raises(ServiceValidationError, match="requested audiobook is unavailable"):
        await play(lab)
    lab.coordinator.client.async_play_items.assert_not_awaited()


@pytest.mark.parametrize("offset", [None, 30, 301, -30, "invalid", "naive"])
async def test_activity_without_is_active(lab: MagicMock, offset: int | str | None) -> None:
    """Emby 4.x REST supplies LastActivityDate, not necessarily IsActive."""
    row = dict(SESSION)
    del row["IsActive"]
    if isinstance(offset, int):
        row["LastActivityDate"] = (datetime.now(UTC) - timedelta(seconds=offset)).isoformat()
    elif offset == "naive":
        row["LastActivityDate"] = datetime.now(UTC).replace(tzinfo=None).isoformat()
    else:
        row["LastActivityDate"] = offset
    lab.coordinator.client.async_get_sessions.return_value = [row]
    if offset == 30:
        assert await play(lab) == {"requested": True, "position_seconds": 0}
    else:
        with pytest.raises(ServiceValidationError, match="no unique eligible session"):
            await play(lab)
        lab.coordinator.client.async_play_items.assert_not_awaited()
