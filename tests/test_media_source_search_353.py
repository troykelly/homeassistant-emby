"""Tests for issue #353: expose Emby in the media-source search interface.

Acceptance criteria:
1. Search from the media-source interface with no active clients: a result
   opens or resolves on the selected server.
2. Two entries with identical titles and a restricted user: no cross-entry
   resolution and no restricted results; an older supported HA still loads.

Guard: pinned HA 2026.2.3 predates MediaSource.async_search_media. The
integration must import and browse there, so search is only advertised when
the contract is present (feature detection), never by raising the minimum.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_player.browse_media import (
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_source import (
    MediaSource,
    MediaSourceItem,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError
from tests.ha_test_support import MockConfigEntry

SERVER_A = "server-a"
SERVER_B = "server-b"
USER_A = "user-a"  # restricted user on entry A
USER_B = "user-b"  # unrestricted user on entry B
SAME_TITLE = "Same Title"


def _make_entry(hass: HomeAssistant, server_id: str, data: dict[str, str]) -> MockConfigEntry:
    """Create and register a config entry for one server."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Emby {server_id}",
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            **data,
        },
        unique_id=server_id,
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


def _make_coordinator(
    entry: MockConfigEntry,
    server_id: str,
    users: list[dict[str, str]],
    search_hits: dict[str, list[dict[str, str]]],
) -> MagicMock:
    """Coordinator stub whose client serves search hits per user id."""
    client = MagicMock()
    client.async_get_users = AsyncMock(
        return_value=[{**user, "Policy": {"IsDisabled": False}} for user in users]
    )

    async def _search(
        user_id: str,
        search_term: str,
        include_item_types: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, str]]:
        return search_hits.get(user_id, [])

    client.async_search_items = AsyncMock(side_effect=_search)
    client.async_get_user_views = AsyncMock(return_value=[])

    coordinator = MagicMock()
    coordinator.server_id = server_id
    coordinator.server_name = f"Server {server_id}"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


def _hit(item_id: str, item_type: str = "Movie") -> dict[str, str]:
    """One Emby search hit with the shared title."""
    return {"Id": item_id, "Name": SAME_TITLE, "Type": item_type}


def _query(term: str = SAME_TITLE) -> SearchMediaQuery:
    return SearchMediaQuery(search_query=term)


class TestSearchNoActiveClients:
    """AC1: search works with no active Emby clients and stays on the server."""

    @pytest.mark.asyncio
    async def test_search_returns_results_from_selected_entry(self, hass: HomeAssistant) -> None:
        """A search on the server with no sessions returns that entry's hits."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={USER_A: [_hit("item-a")]},
        )
        # No active sessions anywhere: the coordinator carries no session data.
        coordinator.data = {}

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
        )

        assert isinstance(result, SearchMedia)
        assert len(result.result) == 1
        hit = result.result[0]
        assert hit.identifier == f"{SERVER_A}/movie/item-a"
        assert hit.can_play is True
        coordinator.client.async_search_items.assert_awaited_once()
        assert coordinator.client.async_search_items.call_args.kwargs["user_id"] == USER_A

    @pytest.mark.asyncio
    async def test_search_result_identifier_resolves_on_selected_server(
        self, hass: HomeAssistant
    ) -> None:
        """Each hit's identifier starts with the selected server id (opens there)."""
        from custom_components.embymedia.media_source import (
            EmbyMediaSource,
            parse_identifier,
        )

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={USER_A: [_hit("item-a"), _hit("series-a", "Series")]},
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
        )

        for hit in result.result:
            server_id, content_type, item_id = parse_identifier(hit.identifier or "")
            assert server_id == SERVER_A
            assert content_type is not None
            assert item_id is not None


class TestSearchRestrictedUserAndIdenticalTitles:
    """AC2: two entries, identical titles, restricted user: no cross-entry results."""

    @pytest.mark.asyncio
    async def test_search_returns_only_selected_entrys_results(self, hass: HomeAssistant) -> None:
        """Searching entry A never returns B's identically titled item."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry_a = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        entry_b = _make_entry(hass, SERVER_B, {CONF_USER_ID: USER_B})
        users = [{"Id": USER_A, "Name": "Restricted"}, {"Id": USER_B, "Name": "Admin"}]
        coord_a = _make_coordinator(
            entry_a, SERVER_A, users=users, search_hits={USER_A: [_hit("item-a")]}
        )
        coord_b = _make_coordinator(
            entry_b, SERVER_B, users=users, search_hits={USER_B: [_hit("item-b")]}
        )

        media_source = EmbyMediaSource(hass)
        result_a = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
        )
        result_b = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_B, None), _query()
        )

        assert [h.identifier for h in result_a.result] == [f"{SERVER_A}/movie/item-a"]
        assert [h.identifier for h in result_b.result] == [f"{SERVER_B}/movie/item-b"]
        # The restricted user's search went only to A's client, with A's user id.
        coord_a.client.async_search_items.assert_awaited_once()
        assert coord_a.client.async_search_items.call_args.kwargs["user_id"] == USER_A
        coord_b.client.async_search_items.assert_awaited_once()
        assert coord_b.client.async_search_items.call_args.kwargs["user_id"] == USER_B

    @pytest.mark.asyncio
    async def test_restricted_user_removed_from_server_fails_closed(
        self, hass: HomeAssistant
    ) -> None:
        """A configured user no longer on the server gets no search at all."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry_a = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry_a,
            SERVER_A,
            users=[{"Id": USER_B, "Name": "Other"}],
            search_hits={USER_A: [_hit("item-a")]},
        )

        media_source = EmbyMediaSource(hass)
        with pytest.raises(Unresolvable):
            await media_source.async_search_media(
                MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
            )

        coordinator.client.async_search_items.assert_not_called()

    @pytest.mark.asyncio
    async def test_unscoped_entry_search_returns_no_results(self, hass: HomeAssistant) -> None:
        """An entry with no configured user has no identity, so no results."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, SERVER_A, {})
        coordinator = _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_B, "Name": "Admin"}],
            search_hits={USER_B: [_hit("item-b")]},
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
        )

        assert result.result == []
        coordinator.client.async_search_items.assert_not_called()


class TestSearchNoResultAndUnavailable:
    """(d) A no-result search is empty, not an error; failures are clean."""

    @pytest.mark.asyncio
    async def test_no_result_search_returns_empty(self, hass: HomeAssistant) -> None:
        """A search with no matches returns an empty SearchMedia, not an error."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={USER_A: []},
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query("nothing matches")
        )

        assert isinstance(result, SearchMedia)
        assert result.result == []

    @pytest.mark.asyncio
    async def test_blank_query_returns_empty_without_calling_server(
        self, hass: HomeAssistant
    ) -> None:
        """A blank search term is a no-result search and never reaches Emby."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={USER_A: [_hit("item-a")]},
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query("   ")
        )

        assert result.result == []
        coordinator.client.async_search_items.assert_not_called()

    @pytest.mark.asyncio
    async def test_root_search_returns_empty(self, hass: HomeAssistant) -> None:
        """Searching the aggregate root is not supported and returns no results."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, None, None), _query()
        )

        assert result.result == []

    @pytest.mark.asyncio
    async def test_unknown_server_is_unresolvable(self, hass: HomeAssistant) -> None:
        """A search against a server that is not configured is unavailable."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        media_source = EmbyMediaSource(hass)
        with pytest.raises(Unresolvable):
            await media_source.async_search_media(
                MediaSourceItem(hass, DOMAIN, "missing-server", None), _query()
            )

    @pytest.mark.asyncio
    async def test_connection_failure_is_unresolvable(self, hass: HomeAssistant) -> None:
        """A failed Emby search surfaces as Unresolvable, not a raw Emby error."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={},
        )
        coordinator.client.async_search_items = AsyncMock(side_effect=EmbyConnectionError("boom"))

        media_source = EmbyMediaSource(hass)
        with pytest.raises(Unresolvable):
            await media_source.async_search_media(
                MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
            )


class TestOlderHomeAssistantGuard:
    """(c) Without the search contract the media source still loads and browses."""

    def test_detection_flag_matches_real_contract(self) -> None:
        """The module flag reflects whether this HA defines the search contract."""
        from custom_components.embymedia import media_source as ms

        assert ms.SEARCH_CONTRACT_AVAILABLE is hasattr(MediaSource, "async_search_media")

    @pytest.mark.asyncio
    async def test_browse_still_works_without_search_contract(self, hass: HomeAssistant) -> None:
        """With the contract absent, server browse loads and nodes are not searchable."""
        from custom_components.embymedia import media_source as ms

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={},
        )
        coordinator.client.async_get_user_views = AsyncMock(
            return_value=[{"Id": "lib-1", "Name": "Films", "CollectionType": "movies"}]
        )

        with patch.object(ms, "SEARCH_CONTRACT_AVAILABLE", False):
            media_source = ms.EmbyMediaSource(hass)
            root = await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, None, None))
            server = await media_source.async_browse_media(
                MediaSourceItem(hass, DOMAIN, SERVER_A, None)
            )

        assert [child.title for child in root.children or []] == [f"Server {SERVER_A}"]
        assert [child.title for child in server.children or []] == [
            "Films",
            "Continue Watching",
            "Favorites",
            "Audio & subtitles",
        ]
        assert server.can_search is False
        assert (root.children or [])[0].can_search is False

    @pytest.mark.asyncio
    async def test_browse_marks_server_searchable_when_contract_present(
        self, hass: HomeAssistant
    ) -> None:
        """With the contract present, the server node and its root entry are searchable."""
        from custom_components.embymedia import media_source as ms

        entry = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        _make_coordinator(
            entry,
            SERVER_A,
            users=[{"Id": USER_A, "Name": "Alice"}],
            search_hits={},
        )

        with patch.object(ms, "SEARCH_CONTRACT_AVAILABLE", True):
            media_source = ms.EmbyMediaSource(hass)
            root = await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, None, None))
            server = await media_source.async_browse_media(
                MediaSourceItem(hass, DOMAIN, SERVER_A, None)
            )

        assert (root.children or [])[0].can_search is True
        assert server.can_search is True


class TestResolveStaysOnSelectedServer:
    """AC2: a hit from entry A resolves on A and never reaches entry B."""

    @pytest.mark.asyncio
    async def test_identical_title_hit_resolves_on_its_own_server(
        self, hass: HomeAssistant
    ) -> None:
        """A's identically titled hit resolves via A's client and user, not B's."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry_a = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        entry_b = _make_entry(hass, SERVER_B, {CONF_USER_ID: USER_B})
        users = [{"Id": USER_A, "Name": "Restricted"}, {"Id": USER_B, "Name": "Admin"}]
        coord_a = _make_coordinator(entry_a, SERVER_A, users=users, search_hits={})
        coord_b = _make_coordinator(entry_b, SERVER_B, users=users, search_hits={})
        coord_a.get_stream_url = MagicMock(return_value="http://a/stream")
        coord_b.get_stream_url = MagicMock(return_value="http://b/stream")

        media_source = EmbyMediaSource(hass)
        await media_source.async_resolve_media(
            MediaSourceItem(hass, DOMAIN, f"{SERVER_A}/audio/item-a", None)
        )

        coord_a.get_stream_url.assert_called_once()
        coord_b.get_stream_url.assert_not_called()


class TestIdenticalTitleCrossEntryIsolation:
    """AC2 (identical titles): entry A's search never returns or resolves entry B's item."""

    @pytest.mark.asyncio
    async def test_search_from_entry_a_never_returns_entry_b_item(
        self, hass: HomeAssistant
    ) -> None:
        """Three entries share a title; A's search uses only A's user and returns only A's item.

        Registration order is B, A, C, so neither the first nor the last registered
        coordinator is entry A. An unscoped first or last pick therefore fails.
        """
        from custom_components.embymedia.media_source import EmbyMediaSource

        server_c = "server-c"
        user_c = "user-c"
        entry_b = _make_entry(hass, SERVER_B, {CONF_USER_ID: USER_B})
        entry_a = _make_entry(hass, SERVER_A, {CONF_USER_ID: USER_A})
        entry_c = _make_entry(hass, server_c, {CONF_USER_ID: user_c})
        users = [
            {"Id": USER_A, "Name": "Restricted"},
            {"Id": USER_B, "Name": "Admin"},
            {"Id": user_c, "Name": "Other"},
        ]
        coord_b = _make_coordinator(
            entry_b, SERVER_B, users=users, search_hits={USER_B: [_hit("same")]}
        )
        coord_a = _make_coordinator(
            entry_a, SERVER_A, users=users, search_hits={USER_A: [_hit("same")]}
        )
        coord_c = _make_coordinator(
            entry_c, server_c, users=users, search_hits={user_c: [_hit("same")]}
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), _query()
        )

        identifiers = [hit.identifier for hit in result.result]
        assert identifiers == [f"{SERVER_A}/movie/same"]
        assert not any(identifier.startswith(f"{SERVER_B}/") for identifier in identifiers)
        assert all(hit.title == SAME_TITLE for hit in result.result)
        coord_a.client.async_search_items.assert_awaited_once()
        assert coord_a.client.async_search_items.call_args.kwargs["user_id"] == USER_A
        coord_b.client.async_search_items.assert_not_called()
        coord_c.client.async_search_items.assert_not_called()
