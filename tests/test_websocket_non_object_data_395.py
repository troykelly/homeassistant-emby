"""Issue #395: non-object Data must not leave the WebSocket receive loop.

Acceptance:
1. Every WebSocket message type that reaches a coordinator handler accepts a
   non-object Data payload without raising.
2. A non-object Data frame is logged and skipped, and the receive loop keeps
   processing the frames that follow it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

# Every message type the coordinator dispatches on.
MESSAGE_TYPES: tuple[str, ...] = (
    "Sessions",
    "PlaybackProgress",
    "PlaybackStarted",
    "PlaybackStopped",
    "SessionEnded",
    "LibraryChanged",
    "UserDataChanged",
    "NotificationAdded",
    "UserUpdated",
    "UserDeleted",
)

# Object-Data types: a non-object payload is skipped. UserDeleted is not listed
# because its documented Data is a bare user-id string and must still be handled.

# Valid JSON values that are not an object (a list, null, a number, a string).
NON_OBJECT_DATA: tuple[object, ...] = ([], None, 42, "not-an-object")


@pytest.fixture
def coord(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> EmbyDataUpdateCoordinator:
    """Return a coordinator wired to the mock client."""
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    mock_emby_client.async_get_sessions = AsyncMock(return_value=[])
    mock_config_entry.add_to_hass(hass)
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-395",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )


class TestHandlersAcceptNonObjectData:
    """Acceptance 1: no handler raises on a non-object Data payload."""

    @pytest.mark.parametrize("message_type", MESSAGE_TYPES)
    @pytest.mark.parametrize("data", NON_OBJECT_DATA, ids=repr)
    def test_handler_does_not_raise(
        self,
        coord: EmbyDataUpdateCoordinator,
        message_type: str,
        data: object,
    ) -> None:
        """A non-object Data value is skipped without an exception."""
        coord._handle_websocket_message(message_type, data)


class TestReceiveLoopSurvivesNonObjectData:
    """Acceptance 2: the socket keeps reading after a non-object Data frame."""

    @pytest.mark.parametrize("message_type", ("PlaybackStopped", "SessionEnded", "Sessions"))
    def test_frame_is_skipped_and_loop_continues(
        self,
        coord: EmbyDataUpdateCoordinator,
        message_type: str,
    ) -> None:
        """A non-object frame returns True (keep reading), not an exception."""
        from custom_components.embymedia.websocket import EmbyWebSocket

        ws = EmbyWebSocket(
            host="emby.local",
            port=8096,
            api_key="test-key",
            ssl=False,
            device_id="device-395",
            session=MagicMock(),
        )
        ws.set_message_callback(coord._handle_websocket_message)

        frame: dict[str, object] = {"MessageType": message_type, "Data": []}
        msg = MagicMock()
        msg.type = aiohttp.WSMsgType.TEXT
        msg.data = json.dumps(frame)

        assert ws._process_message(msg) is True


class TestHandlerGuardsDirectly:
    """Handler-level guards: a non-dict payload returns early with no side effects.

    The dispatcher skips these payloads before a handler runs, so each handler's
    own guard is exercised here by calling the handler directly. The side effect
    is observed on the real Home Assistant event bus, not on a mock.
    """

    @pytest.mark.parametrize("data", NON_OBJECT_DATA, ids=repr)
    def test_library_changed_guard_fires_no_event(
        self,
        hass: HomeAssistant,
        coord: EmbyDataUpdateCoordinator,
        data: object,
    ) -> None:
        """LibraryChanged with a non-dict payload returns None and fires no event."""
        fired: list[object] = []
        hass.bus.async_listen("embymedia_library_updated", lambda event: fired.append(event))

        assert coord._handle_library_changed(data) is None
        assert fired == []

    @pytest.mark.parametrize("data", NON_OBJECT_DATA, ids=repr)
    def test_user_data_changed_guard_fires_no_event(
        self,
        hass: HomeAssistant,
        coord: EmbyDataUpdateCoordinator,
        data: object,
    ) -> None:
        """UserDataChanged with a non-dict payload returns None and fires no event."""
        fired: list[object] = []
        hass.bus.async_listen("embymedia_user_data_changed", lambda event: fired.append(event))

        assert coord._handle_user_data_changed(data) is None
        assert fired == []

    @pytest.mark.parametrize("data", NON_OBJECT_DATA, ids=repr)
    def test_notification_added_guard_fires_no_event(
        self,
        hass: HomeAssistant,
        coord: EmbyDataUpdateCoordinator,
        data: object,
    ) -> None:
        """NotificationAdded with a non-dict payload returns None and fires no event."""
        fired: list[object] = []
        hass.bus.async_listen("embymedia_notification", lambda event: fired.append(event))

        assert coord._handle_notification_added(data) is None
        assert fired == []

    @pytest.mark.parametrize("data", NON_OBJECT_DATA, ids=repr)
    def test_user_updated_guard_fires_no_event(
        self,
        hass: HomeAssistant,
        coord: EmbyDataUpdateCoordinator,
        data: object,
    ) -> None:
        """UserUpdated with a non-dict payload returns None and fires no event."""
        fired: list[object] = []
        hass.bus.async_listen("embymedia_user_changed", lambda event: fired.append(event))

        assert coord._handle_user_changed("UserUpdated", data) is None
        assert fired == []
