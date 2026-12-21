"""The Emby integration.

Supports both YAML configuration and UI-based config flow.

YAML Configuration Example:
    embymedia:
      host: emby.local
      api_key: !secret emby_api_key
      port: 8096
      ssl: false
      verify_ssl: true
      scan_interval: 10
      enable_websocket: true
      ignored_devices: "Device1,Device2"
      direct_play: true
      video_container: mp4
      max_video_bitrate: 10000
      max_audio_bitrate: 320
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Final, cast

import voluptuous as vol
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import EmbyClient
from .artwork_policy import ARTWORK_ACCESS_SCHEMA, CONF_ARTWORK_ACCESS, store_artwork_policies
from .async_helpers import async_join_tasks
from .const import (
    CONF_API_KEY,
    CONF_DIRECT_PLAY,
    CONF_DISCOVERY_SCAN_INTERVAL,
    CONF_ENABLE_DISCOVERY_SENSORS,
    CONF_ENABLE_WEBSOCKET,
    CONF_IGNORE_WEB_PLAYERS,
    CONF_IGNORED_DEVICES,
    CONF_LIBRARY_SCAN_INTERVAL,
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    CONF_SCAN_INTERVAL,
    CONF_SERVER_SCAN_INTERVAL,
    CONF_VERIFY_SSL,
    CONF_VIDEO_CONTAINER,
    DEFAULT_DIRECT_PLAY,
    DEFAULT_DISCOVERY_SCAN_INTERVAL,
    DEFAULT_ENABLE_DISCOVERY_SENSORS,
    DEFAULT_ENABLE_WEBSOCKET,
    DEFAULT_IGNORE_WEB_PLAYERS,
    DEFAULT_LIBRARY_SCAN_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SERVER_SCAN_INTERVAL,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DEFAULT_VIDEO_CONTAINER,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    PLATFORMS,
    VIDEO_CONTAINERS,
    EmbyConfigEntry,
    EmbyRuntimeData,
    EmbyUser,
    get_configured_user_id,
)
from .coordinator import EmbyDataUpdateCoordinator
from .coordinator_discovery import DISCOVERY_REQUEST_LIMIT, EmbyDiscoveryCoordinator
from .coordinator_sensors import EmbyLibraryCoordinator, EmbyServerCoordinator
from .exceptions import (
    EmbyAuthenticationError,
    EmbyConnectionError,
    EmbyError,
    EmbyServerError,
    EmbyWebSocketError,
)
from .families import (
    DiscoveryFamily,
    ServerFamily,
    enabled_discovery_families,
    enabled_server_families,
)
from .hls_proxy import async_setup_hls_proxy
from .image_proxy import async_setup_image_proxy
from .services import async_setup_services, async_unload_services
from .stream_proxy import async_setup_stream_proxy

if TYPE_CHECKING:
    from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Legacy connection settings may be imported alongside an optional artwork policy.
_IMPORT_SCHEMA: Final = vol.Schema(
    {
        vol.Required(CONF_HOST): cv.string,
        vol.Required(CONF_API_KEY): cv.string,
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
        vol.Optional(CONF_SSL, default=DEFAULT_SSL): cv.boolean,
        vol.Optional(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): cv.boolean,
        vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
            cv.positive_int,
            vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
        ),
        vol.Optional(CONF_ENABLE_WEBSOCKET, default=DEFAULT_ENABLE_WEBSOCKET): cv.boolean,
        vol.Optional(CONF_IGNORED_DEVICES, default=""): cv.string,
        vol.Optional(CONF_IGNORE_WEB_PLAYERS, default=DEFAULT_IGNORE_WEB_PLAYERS): cv.boolean,
        vol.Optional(CONF_DIRECT_PLAY, default=DEFAULT_DIRECT_PLAY): cv.boolean,
        vol.Optional(CONF_VIDEO_CONTAINER, default=DEFAULT_VIDEO_CONTAINER): vol.In(
            VIDEO_CONTAINERS
        ),
        vol.Optional(CONF_MAX_VIDEO_BITRATE): cv.positive_int,
        vol.Optional(CONF_MAX_AUDIO_BITRATE): cv.positive_int,
        vol.Optional(CONF_ARTWORK_ACCESS): ARTWORK_ACCESS_SCHEMA,
    },
)
_ARTWORK_ONLY_SCHEMA: Final = vol.Schema({vol.Required(CONF_ARTWORK_ACCESS): ARTWORK_ACCESS_SCHEMA})


def _validate_yaml_config(config: object) -> dict[str, object]:
    """Allow only artwork-only YAML to omit the required connection settings."""
    schema = (
        _ARTWORK_ONLY_SCHEMA
        if isinstance(config, dict) and config.keys() == {CONF_ARTWORK_ACCESS}
        else _IMPORT_SCHEMA
    )
    return cast("dict[str, object]", schema(config))


CONFIG_SCHEMA: Final = vol.Schema({DOMAIN: _validate_yaml_config}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Emby integration from YAML configuration.

    Store artwork policies separately and import any legacy connection
    settings into a config entry.

    Args:
        hass: Home Assistant instance.
        config: Full configuration dictionary.

    Returns:
        True to indicate setup was successful.

    Example YAML:
        embymedia:
          host: emby.local
          api_key: !secret emby_api_key
          ssl: true
          port: 443

    Related: Issue #316 - Add cleanup mechanism for orphaned entries
    """
    if DOMAIN not in config:
        return True

    conf = dict(config[DOMAIN])
    if CONF_ARTWORK_ACCESS in conf:
        store_artwork_policies(hass, conf.pop(CONF_ARTWORK_ACCESS))
        if not conf:
            return True

    _LOGGER.info(
        "Importing Emby configuration from YAML for host: %s",
        conf.get(CONF_HOST),
    )

    # Trigger the config flow import step
    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "import"},
            data=conf,
        )
    )

    return True


def _effective_int(entry: EmbyConfigEntry, key: str, default: int) -> int:
    """Return an integer setting, with options overriding data and a documented default.

    Precedence: ``entry.options[key]``, then ``entry.data[key]``, then ``default``.
    """
    return int(entry.options.get(key, entry.data.get(key, default)))


def _effective_bool(entry: EmbyConfigEntry, key: str, default: bool) -> bool:
    """Return a boolean setting, with options overriding data and a documented default.

    Precedence: ``entry.options[key]``, then ``entry.data[key]``, then ``default``.
    """
    return bool(entry.options.get(key, entry.data.get(key, default)))


_FamilySignature = tuple[frozenset[ServerFamily], dict[str, frozenset[DiscoveryFamily]]]


def _family_signature(
    server_id: str, user_ids: tuple[str, ...], disabled_unique_ids: frozenset[str]
) -> _FamilySignature:
    """Return the enabled server and per-user discovery families (#366).

    Args:
        server_id: Emby server identifier.
        user_ids: Users whose discovery families are included.
        disabled_unique_ids: Unique ids of disabled registry entries.

    Returns:
        Enabled server families and enabled discovery families per user.
    """
    return (
        enabled_server_families(server_id, disabled_unique_ids),
        {uid: enabled_discovery_families(server_id, uid, disabled_unique_ids) for uid in user_ids},
    )


def _disabled_unique_ids(hass: HomeAssistant, entry: EmbyConfigEntry) -> frozenset[str]:
    """Return unique ids of this entry's registry entities that are disabled (#366).

    An entity with no registry entry yet is not disabled, so a first install
    fetches every family until its consumers are registered.

    Args:
        hass: Home Assistant instance.
        entry: The config entry whose entities are inspected.

    Returns:
        Unique ids of entities disabled by the user or integration.
    """
    registry = er.async_get(hass)
    return frozenset(
        registry_entry.unique_id
        for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id)
        if registry_entry.disabled_by is not None
    )


@callback
def _async_listen_for_consumer_disable(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
    server_id: str,
    user_ids: tuple[str, ...],
    baseline: _FamilySignature,
) -> Callable[[], None]:
    """Reload the entry when a disable removes a family from the setup baseline (#366).

    Home Assistant reloads a config entry on entity enable but not on disable.
    Family selection happens at setup, so a disable that changes the enabled
    families must reload. A disable that keeps every family enabled does not.

    Args:
        hass: Home Assistant instance.
        entry: The config entry whose consumers are watched.
        server_id: Emby server identifier used to build unique ids.
        user_ids: Users whose discovery consumers are watched.
        baseline: Family signature computed at setup.

    Returns:
        Callable that removes the listener.
    """
    registry = er.async_get(hass)

    @callback
    def _on_registry_update(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Reload when a disable changes the enabled optional families."""
        if event.data["action"] != "update":
            return
        registry_entry = registry.async_get(event.data["entity_id"])
        if registry_entry is None or registry_entry.config_entry_id != entry.entry_id:
            return
        current = _family_signature(server_id, user_ids, _disabled_unique_ids(hass, entry))
        if current != baseline:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    unsubscribe: CALLBACK_TYPE = hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED, _on_registry_update
    )
    return unsubscribe


@callback
def _async_schedule_discovery_refreshes(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
    coordinators: dict[str, EmbyDiscoveryCoordinator],
) -> None:
    """Admit two initial user refreshes at a time in entry-managed tasks."""
    slots = asyncio.Semaphore(2)

    async def refresh(coordinator: EmbyDiscoveryCoordinator) -> None:
        async with slots:
            await coordinator.async_refresh()

    for coordinator in coordinators.values():
        entry.async_create_background_task(
            hass,
            refresh(coordinator),
            f"embymedia discovery refresh for {coordinator.user_id}",
        )


async def _async_get_discovery_users(client: EmbyClient) -> list[EmbyUser]:
    """Read profiles without making discovery permissions a setup requirement."""
    try:
        return await client.async_get_users()
    except EmbyError:
        _LOGGER.warning("Could not enumerate users for discovery sensors")
        return []


async def async_setup_entry(hass: HomeAssistant, entry: EmbyConfigEntry) -> bool:
    """Set up Emby from a config entry.

    Args:
        hass: Home Assistant instance.
        entry: Config entry to set up.

    Returns:
        True if setup was successful.

    Raises:
        ConfigEntryAuthFailed: If authentication fails.
        ConfigEntryNotReady: If server is temporarily unavailable.
    """
    session = async_get_clientsession(hass)

    client = EmbyClient(
        host=str(entry.data[CONF_HOST]),
        port=int(entry.data[CONF_PORT]),
        api_key=str(entry.data[CONF_API_KEY]),
        ssl=bool(entry.data.get(CONF_SSL, DEFAULT_SSL)),
        verify_ssl=bool(entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)),
        session=session,
    )
    entry.async_on_unload(client.close)

    try:
        # One authenticated /System/Info GET: validation stores it, identity reads it (#372).
        await client.async_validate_connection()
        server_info = await client.async_get_server_info()
    except EmbyAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            f"Invalid API key for Emby server at {entry.data[CONF_HOST]}"
        ) from err
    except (EmbyConnectionError, EmbyServerError) as err:
        raise ConfigEntryNotReady(
            f"Unable to connect to Emby server at {entry.data[CONF_HOST]}: {err}"
        ) from err

    server_id = str(server_info.get("Id", ""))
    server_name = str(server_info.get("ServerName", "Unknown"))
    # Effective settings: options override data, then documented defaults (#344).
    # The coordinators must receive these values explicitly; passing literal defaults
    # here previously bypassed the user's configured intervals.
    scan_interval = _effective_int(entry, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    server_scan_interval = _effective_int(
        entry, CONF_SERVER_SCAN_INTERVAL, DEFAULT_SERVER_SCAN_INTERVAL
    )
    library_scan_interval = _effective_int(
        entry, CONF_LIBRARY_SCAN_INTERVAL, DEFAULT_LIBRARY_SCAN_INTERVAL
    )
    enable_websocket = _effective_bool(entry, CONF_ENABLE_WEBSOCKET, DEFAULT_ENABLE_WEBSOCKET)

    # Create session coordinator (for media players)
    session_coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id=server_id,
        server_name=server_name,
        config_entry=entry,
        scan_interval=scan_interval,
    )

    # Disabled registry entries decide which optional families are fetched (#366).
    # Entity enable/disable reloads the entry, so families are fixed per setup.
    disabled_unique_ids = _disabled_unique_ids(hass, entry)

    # Create server coordinator (for server status sensors)
    server_coordinator = EmbyServerCoordinator(
        hass=hass,
        client=client,
        server_id=server_id,
        server_name=server_name,
        config_entry=entry,
        scan_interval=server_scan_interval,
        families=enabled_server_families(server_id, disabled_unique_ids),
    )

    # Fetch global counts here. The per-user discovery refresh fetches resumable totals.
    library_coordinator = EmbyLibraryCoordinator(
        hass=hass,
        client=client,
        server_id=server_id,
        config_entry=entry,
        scan_interval=library_scan_interval,
    )

    # Create discovery coordinators if enabled
    # When a specific user is selected: create coordinator for that user only
    # When admin context (no user_id): create coordinators for ALL users
    discovery_coordinators: dict[str, EmbyDiscoveryCoordinator] = {}
    user_id = get_configured_user_id(entry)
    enable_discovery = entry.options.get(
        CONF_ENABLE_DISCOVERY_SENSORS, DEFAULT_ENABLE_DISCOVERY_SENSORS
    )
    discovery_scan_interval = entry.options.get(
        CONF_DISCOVERY_SCAN_INTERVAL, DEFAULT_DISCOVERY_SCAN_INTERVAL
    )

    # Start only after identity validation. The fixed task set shares an HTTP
    # budget; no per-profile refresh runs until after platform forwarding.
    server_coordinator.seed_server_info(server_info)
    try:
        with client.limit_startup_requests():
            profiles: asyncio.Task[list[EmbyUser]] | None = None
            tasks: list[asyncio.Task[object]] = []
            if enable_discovery and not user_id:
                profiles = asyncio.create_task(_async_get_discovery_users(client))
                tasks.append(profiles)
            for refresh in (
                session_coordinator.async_config_entry_first_refresh,
                server_coordinator.async_config_entry_first_refresh,
                library_coordinator.async_config_entry_first_refresh,
            ):
                tasks.append(asyncio.create_task(refresh()))
            await async_join_tasks(*tasks)
            users = profiles.result() if profiles is not None else []
    finally:
        server_coordinator.release_server_info()

    if enable_discovery:
        request_slots = asyncio.Semaphore(DISCOVERY_REQUEST_LIMIT)
        if user_id:
            # Single user mode - create coordinator for selected user only
            discovery_coordinators[str(user_id)] = EmbyDiscoveryCoordinator(
                hass=hass,
                client=client,
                server_id=server_id,
                config_entry=entry,
                user_id=str(user_id),
                scan_interval=discovery_scan_interval,
                families=enabled_discovery_families(server_id, str(user_id), disabled_unique_ids),
                request_slots=request_slots,
            )
        else:
            # Admin context - create coordinators for ALL users
            for user in users:
                uid = str(user.get("Id", ""))
                uname = str(user.get("Name", "Unknown"))
                if uid:
                    discovery_coordinators[uid] = EmbyDiscoveryCoordinator(
                        hass=hass,
                        client=client,
                        server_id=server_id,
                        config_entry=entry,
                        user_id=uid,
                        scan_interval=discovery_scan_interval,
                        user_name=uname,
                        families=enabled_discovery_families(server_id, uid, disabled_unique_ids),
                        request_slots=request_slots,
                    )
            _LOGGER.debug(
                "Created discovery coordinators for %d users", len(discovery_coordinators)
            )

    # Register server device BEFORE forwarding to platforms: client devices
    # link to it, so it must already exist
    device_registry = dr.async_get(hass)
    server_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, server_id)},
        manufacturer="Emby",
        model="Emby Server",
        name=server_name,
        sw_version=str(server_info.get("Version", "Unknown")),
    )

    # Store runtime data with all coordinators. The lookup helper marks the HA
    # releases that accept via_device_id in DeviceInfo; older ones reject it (#352).
    entry.runtime_data = EmbyRuntimeData(
        session_coordinator=session_coordinator,
        server_coordinator=server_coordinator,
        library_coordinator=library_coordinator,
        discovery_coordinators=discovery_coordinators if discovery_coordinators else None,
        server_device_id=(
            server_device.id if hasattr(dr, "async_get_device_id_by_identifier") else None
        ),
    )

    # HTTP views live for the lifetime of Home Assistant, not the config entry.
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = {}
    if "image_proxy_registered" not in hass.data[DOMAIN]:
        await async_setup_image_proxy(hass)
        hass.data[DOMAIN]["image_proxy_registered"] = True
    if "stream_proxy_registered" not in hass.data[DOMAIN]:
        await async_setup_stream_proxy(hass)
        hass.data[DOMAIN]["stream_proxy_registered"] = True
    if "hls_proxy_registered" not in hass.data[DOMAIN]:
        async_setup_hls_proxy(hass)
        hass.data[DOMAIN]["hls_proxy_registered"] = True

    # Set up services (only once, for first config entry)
    await async_setup_services(hass)

    # Forward setup to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _async_schedule_discovery_refreshes(hass, entry, discovery_coordinators)

    # Start WebSocket for real-time updates only when enabled (#344).
    # When disabled, no connection, reconnect or retry task is created and the
    # session coordinator relies on polling at its configured scan interval.
    # Only fresh Sessions pushes suppress session polling. The library uses
    # its extended poll interval while the WebSocket subscription is active.
    if enable_websocket:
        try:
            await session_coordinator.async_setup_websocket(session)
        except (EmbyWebSocketError, OSError) as err:
            _LOGGER.warning(
                "Failed to set up WebSocket connection to Emby server %s: %s. "
                "Falling back to polling only.",
                server_name,
                err,
            )
    else:
        _LOGGER.debug("WebSocket disabled by configuration for %s", server_name)

    # Register cleanup callbacks
    entry.async_on_unload(session_coordinator.async_shutdown_websocket)
    # HA reloads on enable only. A disable must reload too so a family whose
    # last consumer is disabled stops polling (#366).
    entry.async_on_unload(
        _async_listen_for_consumer_disable(
            hass,
            entry,
            server_id,
            tuple(discovery_coordinators),
            _family_signature(server_id, tuple(discovery_coordinators), disabled_unique_ids),
        )
    )

    _LOGGER.info(
        "Connected to Emby server: %s (version %s)",
        server_name,
        server_info.get("Version", "Unknown"),
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: EmbyConfigEntry) -> bool:
    """Unload a config entry.

    Args:
        hass: Home Assistant instance.
        entry: Config entry to unload.

    Returns:
        True if unload was successful.
    """
    unload_ok: bool = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        # Drop any handed-off server metadata that no refresh consumed (#464).
        entry.runtime_data.server_coordinator.release_server_info()

        # Issue #347: stop and release only this entry's transcode sessions.
        await _async_cleanup_entry_transcode_sessions(hass, entry)

        # Unload services if this is the last config entry
        loaded_entries = [
            e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id
        ]
        if not loaded_entries:
            await async_unload_services(hass)
        _LOGGER.info("Unloaded Emby integration for entry %s", entry.entry_id)

    return unload_ok


async def _async_cleanup_entry_transcode_sessions(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
) -> None:
    """Stop and release one entry's transcode sessions (issue #347).

    The media source is created lazily by Home Assistant. If it was never
    created, no audio was resolved and there is nothing to clean up.

    Args:
        hass: Home Assistant instance.
        entry: Config entry being unloaded.
    """
    from .media_source import DATA_EMBY_MEDIA_SOURCE, EmbyMediaSource

    source = hass.data.get(DATA_EMBY_MEDIA_SOURCE)
    if not isinstance(source, EmbyMediaSource):
        return
    try:
        await source.async_cleanup_entry_sessions(
            entry.entry_id,
            entry.runtime_data.session_coordinator,
        )
    except EmbyError:
        # Cleanup is best effort: a stop failure must never leave the entry half-unloaded.
        _LOGGER.warning(
            "Transcode session cleanup failed for entry %s",
            entry.entry_id,
            exc_info=True,
        )
