"""Setup, reload and removal of an entry, for both kinds of robot.

Why: docs/development/home-assistant.md
"""
from __future__ import annotations

import time
from pathlib import Path

from collections.abc import Mapping

import asyncio
import contextlib
import dataclasses
import functools
from datetime import timedelta
import logging
from typing import Any, Final

# An ImportError here would only show in a traceback. Setup raises the repair that names
# the conflict instead.
try:
    from roombapy import RoombaAuthError, RoombaClient, RoombaConnectionError

    ROOMBAPY_IMPORT_ERROR: str | None = None
except ImportError as _roombapy_exc:  # pragma: no cover - environment
    RoombaClient = None  # type: ignore[assignment,misc]
    RoombaAuthError = Exception  # type: ignore[assignment,misc]
    RoombaConnectionError = Exception  # type: ignore[assignment,misc]
    ROOMBAPY_IMPORT_ERROR = str(_roombapy_exc)

from homeassistant import exceptions
from homeassistant.const import (
    CONF_DELAY,
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
import homeassistant.helpers.config_validation as cv
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .expected_errors import CLOUD_ERRORS, RESTORE_ERRORS, STORE_ERRORS, log_unexpected
from .mission_status import tells_mission
from .classic_home import async_add_robot
from .cloud_catch_up import make_mission_complete_callback
from .cloud_refresh import (
    async_align,
    backfill_and_reassess,
    entry_created_ts,
    make_cloud_refresh_callback,
)
from .callbacks import (
    make_map_changed_callback,
    make_map_retrain_callback,
    make_map_updating_callback,
    make_mission_callback,
)
from .room_cleaning import region_names_across_maps
from .prime_room_map import async_restore_prime_room_names
from .room_dirt import RoomDirt
from .room_times import learn_into, robot_default_mode
from .const import (
    model_number,
    CARE_ENTITY_KEYS,
    CONF_CARE_REMINDERS,
    DEFAULT_CARE_REMINDERS,
    care_reminders_enabled,
    maintenance_changed_signal,
    map_options_changed_signal,
    ISSUE_TRACKER_URL,
    CONF_BLID,
    CONF_BLOCKING_SENSORS,
    CONF_CONNECTION_TYPE,
    CONF_CONTINUOUS,
    CONF_ENABLE_MAINTENANCE_LIST,
    CONF_MAINTENANCE_CALENDAR,
    DEFAULT_MAINTENANCE_CALENDAR,
    CONF_REGION_SENSORS,
    CONF_ENABLE_SCHEDULE_CALENDAR,
    CONF_FLOOR,
    CONF_IROBOT_PASSWORD,
    CONF_IROBOT_USERNAME,
    CONF_LIVE_POSITION_REQUESTS,
    CONF_OBSTACLE_REVIEW,
    CONF_CORRELATION_ENTITIES,
    DEFAULT_OBSTACLE_REVIEW,
    CONF_MAP_ENABLED,
    CONF_MAP_ROTATION,
    CONF_MAP_SCALE,
    door_width_mm,
    CONF_MAP_SIZE_PX,
    CONF_PRESENCE_SCHEDULING_ENABLED,
    CONF_DEMAND_CLEANING_ENABLED,
    CONF_SMART_ZONE_DATA,
    CONF_SLEEP_IN_DOCK,
    DEFAULT_SLEEP_IN_DOCK,
    DEFAULT_CONTINUOUS,
    DEFAULT_DELAY,
    DEFAULT_ENABLE_MAINTENANCE_LIST,
    DEFAULT_ENABLE_SCHEDULE_CALENDAR,
    DEFAULT_REGION_SENSORS,
    DEFAULT_LIVE_POSITION_REQUESTS,
    DEFAULT_MAP_ENABLED,
    DEFAULT_MAP_ROTATION,
    DEFAULT_MAP_SCALE,
    DEFAULT_MAP_SIZE_PX,
    DOMAIN,
    LOCAL_PLATFORMS,
    ROOMBA_SESSION,
    get_robot_profile,
    maintenance_profile_hours,
)
from .api_views import DailyDigestView, MaintenanceView, SchedulesView, MissionHistoryView, HouseholdSummaryView, MissionHistoryImportView, ExplainMissionView, MissionPathView, MissionMapJsonView, MissionMapPngView
from .naming_map import NamingMapView
from .parts_catalog import async_load_into as _load_parts_catalogue
from .grid_store import GridStore
from .room_seg_store import RoomSegStore
from .obstacle_review import ObstacleReviewChecker, enabled as obstacle_review_enabled
from .mission_flow import MissionFlow
from .mission_record import ERROR_RESULTS
from .mission_store import MissionStore
from .mission_result import async_setup_mission_result, note_last_error
from .pause_timeout import async_setup_pause_timeout
from .blueprint_install import async_install_blueprints
from .prime_mission_archive import PrimeMissionArchive
from .mission_archive import MissionArchive
from .presence_manager import PresenceManager
from .cloud_coordinator import IrobotCloudCoordinator
from .blocking_manager import BlockingManager
from .dirt_threshold_manager import DirtThresholdManager
from .prime_favorites import async_favorites_attribute
from .prime_rest import PrimeRest, prime_rest
from .outline_store import OutlineStore
from .mission_trajectory_store import MissionTrajectoryStore
from .freeze_snapshot_store import FreezeSnapshotStore
from .care_guides import async_setup_care_guides
from .maintenance_model import MaintenanceTracker
from .maintenance_store import MaintenanceStore
from .robot_profile_store import RobotProfileStore
from .mission_timer_store import MissionTimerStore
from .single_cleanings import SingleCleanings
from .map_renderer import (
    MapRenderer,
    RendererConfig,
    ROBOT_DIAMETER_MM_900_SERIES,
    ROBOT_DIAMETER_MM_ISJ_SERIES,
    ROBOT_DIAMETER_MM_DEFAULT,
    find_fallback_fonts,
    quarter_turns,
    set_fallback_fonts,
)
from .migrations import async_migrate_entry  # noqa: F401 -- re-exported for HA's own lookup
from .structural_failures import record_failure, record_success
from .live_position import LivePositionStream
from .models import ConnectionType, MapCapability, RoombaConfigEntry, RoombaData
from .services import async_register_services
from .setup_hints import (
    async_check_room_names,
    async_watch_for_a_map,
    make_refused_room_clean_callback,
    no_map_issue_id,
    refused_issue_id,
    room_names_issue_id,
)
from .geometry_store import GeometryStore
from .prime_coordinator import (
    PrimeCoordinator,
    PrimePartsCoordinator,
    PrimeScheduleCoordinator,
    PrimeStatusCoordinator,
    note_prime_firmware,
)
from . import (
    capabilities, cloud_errors, cloud_map_store, last_mission, local_password, log_ring,
    mission_recorder, mqtt_session,
)
from .reported_state import loaded_data, roomba_reported_state
from .cloud_account import async_acquire, async_release
from .robot_counters import lifetime_hours
from .robot_log import robot_logger
from .robot_parts import Abilities

from roombapy_prime import (
    AuthCredentialsError,
    CloudError,
)

_LOGGER = logging.getLogger(__name__)


async def _async_seed_l5_from_archive(
    hass: Any,
    entry_id: str,
    mission_archive: "MissionArchive",
    robot_profile_store: "RobotProfileStore",
    cloud_coordinator: IrobotCloudCoordinator | None,
) -> None:
    """Learn how dirty the rooms get from the archive's whole history, once.

    Every refresh then adds its missions. Not before the archive is loaded and the number of
    maps is known. Replaces what was learned until then: the archive has it too.
    """
    if robot_profile_store.room_dirt_from_archive or not mission_archive.initial_load_done:
        return
    if cloud_coordinator is not None and not cloud_coordinator.map_count:
        return
    learned = RoomDirt()
    if learned.learn(
        mission_archive.records,
        cloud_coordinator.map_id_of if cloud_coordinator is not None
        else lambda record: record.map_id or "",
    ):
        robot_profile_store.room_dirt = learned
        robot_profile_store.room_dirt_from_archive = True
        await robot_profile_store.async_save(hass, entry_id)
        _LOGGER.info(
            "Learned how dirty the rooms get from %d missions of the archive",
            mission_archive.record_count,
        )


async def _async_seed_l3_from_archive(
    mission_archive: "MissionArchive",
    mission_store: "MissionStore",
) -> None:
    """The usual duration, area and dirt of a mission, from the cloud's whole history.

    So an unusual mission is noticed before 20 are stored here. Not saved, but calculated anew
    at each start; nothing without 20 completed missions in the archive.
    """
    if not mission_archive.initial_load_done:
        return
    if mission_archive.record_count < 20:
        return

    from .mission_store import MissionStore

    baseline = MissionStore.compute_archive_stats(mission_archive.records)
    if baseline is not None:
        mission_store.archive_baseline = baseline
        _LOGGER.info(
            "L3-ARC: archive baseline set from %d record(s) — "
            "duration_mean=%.1f std=%.1f area_mean=%s dirt_p75=%s",
            mission_archive.record_count,
            baseline["duration_mean"],
            baseline["duration_std"],
            f"{baseline['area_mean']:.1f}" if baseline["area_mean"] else "n/a",
            f"{baseline['dirt_p75']:.1f}" if baseline["dirt_p75"] else "n/a",
        )


def _connection_type(config_entry: RoombaConfigEntry) -> ConnectionType:
    """Local for an entry from before the cloud-only robots, which has no such field."""
    raw = config_entry.data.get(CONF_CONNECTION_TYPE, ConnectionType.LOCAL_PUSH.value)
    return ConnectionType(raw)


@dataclasses.dataclass
class _SetupContext:
    """What the phases of a local robot's setup hand on. Each fills its fields and reads
    those of the phases before it.
    """

    hass: HomeAssistant
    config_entry: RoombaConfigEntry
    # Phase 1: connection
    roomba: Any = None
    state: dict[str, Any] = dataclasses.field(default_factory=dict)
    # Phase 2: spatial stores
    map_capability: MapCapability = dataclasses.field(
        default_factory=lambda: MapCapability.NONE
    )
    capabilities: capabilities.RobotCapabilities | None = None
    renderer: MapRenderer | None = None
    geometry_store: GeometryStore | None = None
    grid_store: GridStore | None = None
    room_seg_store: RoomSegStore | None = None
    # Phase 3: data stores
    maintenance_store: MaintenanceStore | None = None
    mission_store: MissionStore | None = None
    mission_archive: MissionArchive | None = None
    last_error_code: int | None = None
    last_error_at: str | None = None
    last_error_zone: str | None = None
    blocking_manager: BlockingManager | None = None
    presence_manager: PresenceManager | None = None
    # Phase 4: cloud + dependent stores
    cloud_coordinator: IrobotCloudCoordinator | None = None
    umf_aligner: Any = None
    outline_store: OutlineStore | None = None
    trajectory_store: MissionTrajectoryStore | None = None
    freeze_snapshot_store: FreezeSnapshotStore | None = None
    dirt_threshold_manager: DirtThresholdManager | None = None
    robot_profile_store: RobotProfileStore | None = None
    mission_timer_store: MissionTimerStore | None = None


def _warm_tls_context() -> None:
    """Fill roombapy's cache of the TLS context, in a thread.

    A failure is not fatal: the client then makes it itself, in the event loop.
    Why: docs/development/home-assistant.md#nothing-slow-in-the-event-loop
    """
    try:
        from roombapy.tls import generate_tls_context  # noqa: PLC0415

        generate_tls_context()
    except (ImportError, OSError):
        _LOGGER.debug(
            "roomba_plus: could not pre-build the TLS context; the client "
            "will build it on construction",
            exc_info=True,
        )

async def _async_connect_client(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> RoombaClient | None:
    """A client connected to the robot; None when it reported nothing.

    Raises CannotConnect; its cause is a RoombaAuthError when the robot rejected the password.
    Why: docs/development/account.md#a-new-local-password-comes-from-the-account
    """
    def _client(password: str) -> RoombaClient:
        from . import dock_sleep  # noqa: PLC0415

        client = dock_sleep.WakingClient if dock_sleep.enabled(config_entry) else RoombaClient
        return client(
            config_entry.data[CONF_HOST], config_entry.data[CONF_BLID], password,
        )

    stored = password = config_entry.data[CONF_PASSWORD]
    refused: set[str] = set()

    def _keep() -> None:
        if password == stored:
            return
        robot_logger(_LOGGER, config_entry).info(
            "the robot has a new password; took it from the iRobot account"
        )
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, CONF_PASSWORD: password},
        )

    while True:
        roomba = _client(password)
        try:
            connected = await async_connect_or_timeout(hass, roomba)
        except CannotConnect as err:
            if not isinstance(err.__cause__, RoombaAuthError):
                _keep()
                raise
            refused.add(password)
            other = await local_password.async_password_from_account(
                hass, config_entry, refused
            )
            if other is None:
                raise
            password = other
            continue
        if password == stored:
            local_password.async_forget(hass, config_entry.entry_id)
        _keep()
        return roomba if connected else None


async def _phase_connect(ctx: _SetupContext) -> bool:
    """Phase 1: options, client, connection.

    False when the robot reported nothing, ConfigEntryNotReady when it cannot be reached.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry

    # A fresh entry has its options in `data`.
    if not config_entry.options:
        hass.config_entries.async_update_entry(
            config_entry,
            options={
                CONF_CONTINUOUS: config_entry.data.get(CONF_CONTINUOUS, DEFAULT_CONTINUOUS),
                CONF_DELAY: config_entry.data.get(CONF_DELAY, DEFAULT_DELAY),
            },
        )

    _opts = config_entry.options
    _zone_data_keys = set(_opts.get(CONF_SMART_ZONE_DATA, {}).keys())
    _discovered = set(_opts.get("discovered_zone_ids", []))
    if _zone_data_keys and not _zone_data_keys.issubset(_discovered):
        _new_discovered = sorted(_discovered | _zone_data_keys)
        hass.config_entries.async_update_entry(
            config_entry,
            options={**_opts, "discovered_zone_ids": _new_discovered},
        )
        _LOGGER.info(
            "Roomba+: backfilled discovered_zone_ids with %s from smart_zone_data",
            sorted(_zone_data_keys - _discovered),
        )

    await hass.async_add_executor_job(_warm_tls_context)
    # An attempt that does not complete must not hold the robot's one local connection.
    mqtt_session.ensure_installed()

    # roombapy always keeps the connection now. The keys of the old options stay in the entry,
    # where nothing reads them.
    if config_entry.options.get(CONF_CONTINUOUS) is False:
        _LOGGER.info(
            "Roomba+: this entry had the persistent connection turned off. That option "
            "is gone. To let the robot sleep in its dock, turn on \"Let the robot sleep "
            "in its dock\" under Configure -> Behavior"
        )

    try:
        roomba = await _async_connect_client(hass, config_entry)
    except CannotConnect as err:
        host = str(config_entry.data[CONF_HOST])
        if isinstance(err.__cause__, RoombaAuthError):
            raise exceptions.ConfigEntryNotReady(
                f"The robot at {host} rejected its password",
                translation_domain=DOMAIN,
                translation_key="local_password_rejected",
                translation_placeholders={"host": host},
            ) from err
        raise exceptions.ConfigEntryNotReady(
            f"Cannot connect to Roomba at {host}",
            translation_domain=DOMAIN,
            translation_key="cannot_connect_local",
            translation_placeholders={"host": host},
        ) from err
    if roomba is None:
        return False

    async def _async_disconnect_on_stop(event: Any) -> None:
        await async_disconnect_or_timeout(hass, roomba)

    config_entry.async_on_unload(
        hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _async_disconnect_on_stop
        )
    )

    ctx.roomba = roomba
    ctx.state = roomba_reported_state(roomba)
    return True


async def _phase_spatial(ctx: _SetupContext) -> None:
    """Phase 2: what kind of map the robot has, and the stores of positions, grid and rooms."""
    hass = ctx.hass
    config_entry = ctx.config_entry
    state = ctx.state

    renderer: MapRenderer | None = None
    geometry_store: GeometryStore | None = None

    map_enabled = config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)
    ctx.capabilities = capabilities.compute(
        ConnectionType.LOCAL_PUSH, state,
        cloud=bool(config_entry.data.get(CONF_IROBOT_USERNAME)),
    )
    map_capability = capabilities.local_map_tier(ctx.capabilities, map_enabled=map_enabled)

    if map_capability != MapCapability.NONE:
        _LOGGER.debug("Roomba+ map: %s", map_capability.value.upper())

        if map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
            geometry_store = GeometryStore()
            await geometry_store.async_load(hass, config_entry.entry_id)

        if map_capability == MapCapability.EPHEMERAL:
            _robot_diameter_mm = ROBOT_DIAMETER_MM_900_SERIES
        elif map_capability == MapCapability.SMART:
            _robot_diameter_mm = ROBOT_DIAMETER_MM_ISJ_SERIES
        else:
            _robot_diameter_mm = ROBOT_DIAMETER_MM_DEFAULT

        renderer = MapRenderer(
            RendererConfig(
                size_px=config_entry.options.get(CONF_MAP_SIZE_PX, DEFAULT_MAP_SIZE_PX),
                scale=config_entry.options.get(CONF_MAP_SCALE, DEFAULT_MAP_SCALE),
                robot_diameter_mm=_robot_diameter_mm,
                # Why: docs/development/positions.md#the-robots-axes-are-swapped-once
                mirror_x=map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART),
                quarter_turns=quarter_turns(
                    config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
                ),
            ),
            geometry_store=geometry_store,
        )
    else:
        _LOGGER.debug(
            "Roomba+ map: NONE (cap.pose=%s, pmaps=%s, map_enabled=%s)",
            Abilities.of(state).position, state.get("pmaps"), map_enabled,
        )

    grid_store: GridStore | None = None
    if map_capability != MapCapability.NONE and map_enabled:
        grid_store = GridStore()
        # Only a grid filled from the robot's own positions is mirrored. A Smart Map robot's
        # comes from the cloud, whose map never was.
        grid_store.mirror_x = map_capability == MapCapability.EPHEMERAL
        grid_store.quarter_turns = quarter_turns(
            config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        await grid_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ GridStore: loaded %d cell(s) for %s",
            grid_store.cell_count, config_entry.data[CONF_BLID],
        )

    room_seg_store: RoomSegStore | None = None
    if map_capability == MapCapability.EPHEMERAL and map_enabled:
        room_seg_store = RoomSegStore()
        await room_seg_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ RoomSegStore: loaded %d room(s) for %s",
            len(room_seg_store.rooms), config_entry.data[CONF_BLID],
        )

        if not room_seg_store.migrated_from_zonestore:
            if grid_store is not None and grid_store.cell_count > 0 and not room_seg_store.rooms:
                # Without `missions_seen`: the mission store is not loaded yet, and this grid, from an older
                # version, is more than one mission.
                await room_seg_store.async_maybe_recompute(hass, grid_store.cells)
            from .legacy_zone_migration import async_load_legacy_zones
            legacy_zones = await async_load_legacy_zones(hass, config_entry.entry_id)
            if legacy_zones:
                _n_migrated = room_seg_store.migrate_from_zone_store(legacy_zones)
                _LOGGER.debug(
                    "Roomba+ RoomSegStore: migrated %d room name(s) from "
                    "legacy ZoneStore data for %s",
                    _n_migrated, config_entry.data[CONF_BLID],
                )
            else:
                room_seg_store.migrated_from_zonestore = True
            await room_seg_store.async_save(hass, config_entry.entry_id)

        if renderer is not None:
            renderer._room_seg_store = room_seg_store

    ctx.map_capability = map_capability
    ctx.renderer = renderer
    ctx.geometry_store = geometry_store
    ctx.grid_store = grid_store
    ctx.room_seg_store = room_seg_store


async def _phase_data(ctx: _SetupContext) -> None:
    """Phase 3: maintenance, missions, last error, blocking sensors, presence."""
    hass = ctx.hass
    config_entry = ctx.config_entry

    maintenance_store = MaintenanceStore()
    await maintenance_store.async_load(hass, config_entry.entry_id)

    _state_for_bbrun = roomba_reported_state(ctx.roomba)
    _current_hr = lifetime_hours(_state_for_bbrun)
    # A 980 may send its SKU only later; the callback in _phase_finalize sets them then.
    maintenance_store.profile_hours = maintenance_profile_hours(model_number(_state_for_bbrun))

    # The history is asked as well as the flag, which entries from before it do not have. The
    # start is not entered in the history, or the learned interval would count it.
    # Why: docs/development/maintenance.md#counting-starts-today
    _seeded_this_load = False
    if (_current_hr > 0 and not maintenance_store.filter_baseline_seeded
            and not maintenance_store.filter_reset_history):
        maintenance_store.filter_reset_hr = _current_hr
        maintenance_store.filter_baseline_seeded = True
        _seeded_this_load = True
        _LOGGER.debug(
            "Roomba+ MaintenanceStore: seeded filter_reset_hr=%dh on first "
            "load (no prior reset history, robot already has runtime)",
            _current_hr,
        )
    if (_current_hr > 0 and not maintenance_store.brush_baseline_seeded
            and not maintenance_store.brush_reset_history):
        maintenance_store.brush_reset_hr = _current_hr
        maintenance_store.brush_baseline_seeded = True
        _seeded_this_load = True
        _LOGGER.debug(
            "Roomba+ MaintenanceStore: seeded brush_reset_hr=%dh on first "
            "load (no prior reset history, robot already has runtime)",
            _current_hr,
        )
    for _slot in ("side_brush", "clean_base_bag"):
        if (
            _current_hr > 0
            and not getattr(maintenance_store, f"{_slot}_baseline_seeded")
            and not getattr(maintenance_store, f"{_slot}_reset_history")
        ):
            setattr(maintenance_store, f"{_slot}_reset_hr", _current_hr)
            setattr(maintenance_store, f"{_slot}_baseline_seeded", True)
            _seeded_this_load = True
            _LOGGER.debug(
                "Roomba+ MaintenanceStore: seeded %s_reset_hr=%dh on first "
                "load (no prior reset history, robot already has runtime)",
                _slot, _current_hr,
            )
    if maintenance_store.seed_care(care_reminders_enabled(config_entry.options)):
        _seeded_this_load = True
    # For when the robot does not send it again after a reconnect.
    if maintenance_store.note_hours(_current_hr):
        _seeded_this_load = True
    if _seeded_this_load:
        await maintenance_store.async_save(hass, config_entry.entry_id)

    if _current_hr > 0:
        from .repairs import async_check_bbrun_reset
        await async_check_bbrun_reset(hass, config_entry, maintenance_store, _current_hr)

    # The ImportError this conflict causes says nothing about two integrations.
    from .repairs import async_check_core_roomba_conflict

    await async_check_core_roomba_conflict(hass)

    mission_store = MissionStore()
    await mission_store.async_load(hass, config_entry.entry_id)

    robot_name = config_entry.title or "Roomba"
    config_entry.async_create_task(
        hass, mission_store.async_backfill_statistics(hass, config_entry.entry_id, robot_name), name='roomba_plus_statistics_backfill'
    )

    last_error_code: int | None = None
    last_error_at: str | None = None
    last_error_zone: str | None = None
    for _rec in reversed(mission_store.records):
        _res = _rec.result
        if _res in ERROR_RESULTS and _rec.error_code:
            last_error_code = _rec.error_code
            last_error_at   = _rec.ended_at
            last_error_zone = next(iter(_rec.zones or []), None)
            break
        elif _res in MissionStore.STUCK_RESULTS:
            last_error_code = None
            last_error_at   = _rec.ended_at
            last_error_zone = next(iter(_rec.zones or []), None)
            break

    mission_archive: MissionArchive | None = None
    if (ctx.map_capability != MapCapability.NONE
            and config_entry.data.get(CONF_IROBOT_USERNAME)
            and config_entry.data.get(CONF_IROBOT_PASSWORD)):
        mission_archive = MissionArchive()
        await mission_archive.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "MissionArchive: loaded %d record(s) for %s",
            mission_archive.record_count, config_entry.data[CONF_BLID],
        )

    blocking_manager: BlockingManager | None = None
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        blocking_manager = BlockingManager(hass, config_entry)
        _LOGGER.debug(
            "Roomba+ blocking manager active — sensors: %s",
            config_entry.options[CONF_BLOCKING_SENSORS],
        )

    presence_manager: PresenceManager | None = None
    if config_entry.options.get(CONF_PRESENCE_SCHEDULING_ENABLED):
        presence_manager = PresenceManager(hass, config_entry)
        await presence_manager.async_load()
        _LOGGER.debug("Roomba+ presence manager active")

    ctx.maintenance_store = maintenance_store
    ctx.mission_store = mission_store
    ctx.mission_archive = mission_archive
    ctx.last_error_code = last_error_code
    ctx.last_error_at = last_error_at
    ctx.last_error_zone = last_error_zone
    ctx.blocking_manager = blocking_manager
    ctx.presence_manager = presence_manager


@callback
def _reload_once_the_cloud_answers(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    cloud_coordinator: IrobotCloudCoordinator,
) -> None:
    """Set the entry up again when the cloud first answers after a failed start.

    The listener is removed once: a second time raises KeyError.
    Why: docs/development/account.md#a-local-robot-runs-without-its-account
    """
    removed = False

    def _remove_once() -> None:
        nonlocal removed
        if not removed:
            removed = True
            remove_listener()

    def _on_refresh() -> None:
        if not cloud_coordinator.last_update_success or cloud_coordinator.data is None:
            return
        _remove_once()
        _LOGGER.info(
            "Roomba+ cloud: reached for %s after a failed start; reloading the "
            "entry so rooms and zones come from the account",
            config_entry.data[CONF_BLID],
        )
        hass.config_entries.async_schedule_reload(config_entry.entry_id)

    remove_listener = cloud_coordinator.async_add_listener(_on_refresh)
    config_entry.async_on_unload(_remove_once)


def _stored_rooms_note(cloud_coordinator: IrobotCloudCoordinator) -> str:
    """How the entry goes on without the cloud, for the log line."""
    read_at = cloud_coordinator.maps_read_at
    if read_at is None:
        return (
            ", but room and zone features need the account's data; the entry "
            "is set up again once the cloud answers"
        )
    return f" with the rooms and maps stored on {dt_util.as_local(read_at):%Y-%m-%d %H:%M}"


async def _phase_cloud(ctx: _SetupContext) -> None:
    """Phase 4: the cloud coordinator, and the stores that depend on it."""
    hass = ctx.hass
    config_entry = ctx.config_entry
    map_capability = ctx.map_capability

    irobot_username = config_entry.data.get(CONF_IROBOT_USERNAME)
    irobot_password = config_entry.data.get(CONF_IROBOT_PASSWORD)

    cloud: IrobotCloudCoordinator | None = None
    if map_capability != MapCapability.NONE and irobot_username and irobot_password:
        cloud = IrobotCloudCoordinator(
            hass=hass,
            config_entry=config_entry,
            blid=config_entry.data[CONF_BLID],
            username=irobot_username,
            password=irobot_password,
            has_pmaps=map_capability == MapCapability.SMART,
            mission_store=ctx.mission_store,
            mission_archive=ctx.mission_archive,
        )
        cloud.seed_pmap_id_from_local(ctx.state)
        await _first_cloud_refresh(ctx, cloud)
    elif not irobot_username or not irobot_password:
        await cloud_map_store.async_remove(hass, config_entry.entry_id)
    ctx.cloud_coordinator = cloud

    if (map_capability == MapCapability.EPHEMERAL
            and config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)):
        await _load_drawn_map_stores(ctx)

    if (map_capability == MapCapability.SMART
            and cloud is not None
            and config_entry.options.get(CONF_DEMAND_CLEANING_ENABLED, False)):
        ctx.dirt_threshold_manager = DirtThresholdManager(hass, config_entry)
        await ctx.dirt_threshold_manager.async_load(config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ DirtThresholdManager: active for %s", config_entry.data[CONF_BLID]
        )

    ctx.robot_profile_store = RobotProfileStore()
    await ctx.robot_profile_store.async_load(hass, config_entry.entry_id)
    _LOGGER.debug("RobotProfileStore: loaded for %s", config_entry.data[CONF_BLID])
    await _learn_from_history(ctx, cloud, ctx.robot_profile_store)

    if map_capability == MapCapability.SMART and cloud is not None:
        ctx.mission_timer_store = MissionTimerStore()
        await ctx.mission_timer_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug("MissionTimerStore: loaded for %s", config_entry.data[CONF_BLID])

    if cloud is not None and ctx.geometry_store is not None:
        await _align_rooms(ctx, cloud, ctx.geometry_store)


async def _first_cloud_refresh(ctx: _SetupContext, cloud: IrobotCloudCoordinator) -> None:
    """The first answer of the cloud. Without one the robot runs locally, with the stored maps."""
    hass, config_entry = ctx.hass, ctx.config_entry
    _from_storage = await cloud.async_load_stored_maps()
    try:
        await cloud.async_config_entry_first_refresh()
        _LOGGER.info(
            "Roomba+ cloud: coordinator active for %s (%d pmap(s), mode=%s)",
            config_entry.data[CONF_BLID],
            len(cloud.data.get("pmaps", [])),
            ctx.map_capability.value,
        )
        await _take_from_cloud(ctx, cloud)
    except exceptions.ConfigEntryAuthFailed:
        # Why: docs/development/account.md#a-local-robot-runs-without-its-account
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ cloud: iRobot rejected the credentials for %s — "
            "Home Assistant asks for new ones. Local operation "
            "continues%s",
            config_entry.data[CONF_BLID],
            _stored_rooms_note(cloud),
        )
        config_entry.async_start_reauth(hass)
        if not _from_storage:
            _reload_once_the_cloud_answers(hass, config_entry, cloud)
    except Exception as exc:  # noqa: BLE001
        # The cause: Home Assistant's own error around it is empty on 2025.5.
        cause = exc.__cause__ or exc
        retry = cloud.update_interval
        _LOGGER.warning(
            "Roomba+ cloud: initial fetch failed for %s: %s: %s — "
            "local operation continues%s. Next attempt in %d minutes",
            config_entry.data[CONF_BLID],
            type(cause).__name__,
            cause,
            _stored_rooms_note(cloud),
            retry.total_seconds() // 60 if retry else 0,
        )
        _LOGGER.debug(
            "Roomba+ cloud: initial fetch traceback for %s",
            config_entry.data[CONF_BLID],
            exc_info=True,
        )
        if not _from_storage:
            _reload_once_the_cloud_answers(hass, config_entry, cloud)


async def _take_from_cloud(ctx: _SetupContext, cloud: IrobotCloudCoordinator) -> None:
    """What the first answer adds to the stores: missions, rooms, stuck places, parts."""
    hass, config_entry = ctx.hass, ctx.config_entry
    if cloud.cloud_missions and ctx.mission_store is not None:
        # The cloud's numbers for a mission that ended before a restart.
        _bf = backfill_and_reassess(
            hass, config_entry, ctx.mission_store,
            cloud.cloud_missions,
        )
        # Why: docs/development/missions.md#missions-nobody-saw-are-taken-from-the-cloud
        _adopted = ctx.mission_store.adopt_missing_from_cloud(
            cloud.cloud_missions,
            since_ts=entry_created_ts(config_entry),
        )
        _names = region_names_across_maps(cloud)
        _rooms = ctx.mission_store.store_rooms_from_timelines(
            _names, cloud.regions_by_pmap,
        )
        if _bf.corrected or _bf.enriched or _adopted or _rooms:
            await ctx.mission_store.async_save(hass, config_entry.entry_id)
        # Room times from the timelines are learned on the first
        # cloud refresh after setup, once the robot profile store
        # exists (callbacks.learn_room_times_from_store).

        if ctx.grid_store is not None:
            centroids = cloud.observed_zone_centroids
            if centroids:
                seeded = ctx.grid_store.seed_from_observed_zones(centroids)
                if seeded:
                    await ctx.grid_store.async_save(hass, config_entry.entry_id)
                    _LOGGER.debug(
                        "Roomba+: seeded %d GridStore cell(s) from UMF "
                        "observed_zones for %s",
                        seeded, config_entry.data[CONF_BLID],
                    )

    # After the start in _phase_data, which it replaces.
    # Why: docs/development/maintenance.md#counting-starts-today
    if ctx.maintenance_store is not None:
        _parts = cloud.parts
        _hr = lifetime_hours(ctx.state)
        if _parts and ctx.maintenance_store.hydrate_from_cloud_parts(
            _parts, _hr
        ):
            await ctx.maintenance_store.async_save(
                hass, config_entry.entry_id
            )


async def _load_drawn_map_stores(ctx: _SetupContext) -> None:
    """The stores of a robot whose map is drawn from its positions."""
    hass, config_entry = ctx.hass, ctx.config_entry
    outline_store = OutlineStore()
    await outline_store.async_load(hass, config_entry.entry_id)
    _LOGGER.debug(
        "Roomba+ OutlineStore: loaded %d points for %s",
        outline_store.contour_point_count, config_entry.data[CONF_BLID],
    )
    ctx.outline_store = outline_store

    trajectory_store = MissionTrajectoryStore()
    await trajectory_store.async_load(hass, config_entry.entry_id)
    _LOGGER.debug(
        "Roomba+ MissionTrajectoryStore: loaded %d mission(s) for %s",
        trajectory_store.mission_count, config_entry.data[CONF_BLID],
    )
    ctx.trajectory_store = trajectory_store

    freeze_snapshot_store = FreezeSnapshotStore()
    await freeze_snapshot_store.async_load(hass, config_entry.entry_id)
    _LOGGER.debug(
        "Roomba+ FreezeSnapshotStore: loaded snapshot from %s for %s",
        freeze_snapshot_store.snapshotted_at or "(none yet)",
        config_entry.data[CONF_BLID],
    )
    ctx.freeze_snapshot_store = freeze_snapshot_store


async def _learn_from_history(
    ctx: _SetupContext, cloud: IrobotCloudCoordinator | None, profile: RobotProfileStore,
) -> None:
    """Fill the robot's profile from the missions already stored."""
    hass, config_entry = ctx.hass, ctx.config_entry
    # For the history already stored: the next refresh may be a mission away.
    if cloud is not None and ctx.mission_store is not None:
        _learned, _added = learn_into(
            ctx.mission_store,
            profile,
            region_names_across_maps(cloud),
            cloud.regions_by_pmap,
            robot_default_mode(ctx.state if isinstance(ctx.state, dict) else {}),
        )
        if _learned or _added:
            # One save for the figures and the missions they came from.
            await profile.async_save(hass, config_entry.entry_id)

    if ctx.mission_archive is not None and ctx.mission_archive.initial_load_done:
        try:
            await _async_seed_l5_from_archive(
                hass, config_entry.entry_id, ctx.mission_archive, profile,
                cloud,
            )
            if ctx.mission_store is not None:
                await _async_seed_l3_from_archive(
                    ctx.mission_archive, ctx.mission_store
                )
        except Exception:  # noqa: BLE001
            robot_logger(_LOGGER, config_entry).warning(
                "L5-ARC/L3-ARC: archive seeding failed — continuing setup "
                "without archive-based baselines (will retry next restart)",
                exc_info=True,
            )


async def _align_rooms(
    ctx: _SetupContext, cloud: IrobotCloudCoordinator, geometry_store: GeometryStore,
) -> None:
    """Lay the cloud's map over the robot's own coordinates."""
    hass, config_entry = ctx.hass, ctx.config_entry
    _points2d    = cloud.umf_data.get("points2d")
    _umf_regions = cloud.umf_data.get("regions") or []
    _regions     = _umf_regions or cloud.regions
    if not _points2d:
        _LOGGER.debug(
            "Roomba+ UmfAligner: skipped for %s — no points2d in UMF data "
            "(umf_data keys: %s). rooms_map will show fallback until UMF "
            "geometry is available from the cloud.",
            config_entry.data[CONF_BLID],
            list(cloud.umf_data.keys()),
        )
    elif not _regions:
        _LOGGER.debug(
            "Roomba+ UmfAligner: skipped for %s — no regions from cloud coordinator.",
            config_entry.data[CONF_BLID],
        )
    else:
        from .umf_aligner import aligner_from_umf
        _aligner = aligner_from_umf(
            cloud.umf_data,
            cloud.regions,
            geometry_store,
            door_mm=door_width_mm(config_entry.options),
        )
        assert _aligner is not None  # noqa: S101 -- inputs checked above
        _conf = await async_align(hass, _aligner, cloud)
        ctx.umf_aligner = _aligner
        _LOGGER.info(
            "Roomba+ UmfAligner: confidence=%.2f aligned=%s for %s",
            _conf, _aligner.aligned, config_entry.data[CONF_BLID],
        )


def _build_runtime_data(ctx: _SetupContext) -> RoombaData:
    """The runtime data from what the phases found."""
    return RoombaData(
        roomba=ctx.roomba,
        setup_ts=time.time(),
        blid=ctx.config_entry.data[CONF_BLID],
        map_capability=ctx.map_capability,
        capabilities=ctx.capabilities,
        capabilities_at_setup=ctx.capabilities,
        renderer=ctx.renderer,
        geometry_store=ctx.geometry_store,
        maintenance_store=ctx.maintenance_store,
        cloud_coordinator=ctx.cloud_coordinator,
        blocking_manager=ctx.blocking_manager,
        mission_store=ctx.mission_store,
        last_error_code=ctx.last_error_code,
        last_error_at=ctx.last_error_at,
        last_error_zone=ctx.last_error_zone,
        grid_store=ctx.grid_store,
        room_seg_store=ctx.room_seg_store,
        floor_label=ctx.config_entry.options.get(CONF_FLOOR, ""),
        umf_aligner=ctx.umf_aligner,
        dirt_threshold_manager=ctx.dirt_threshold_manager,
        outline_store=ctx.outline_store,
        trajectory_store=ctx.trajectory_store,
        freeze_snapshot_store=ctx.freeze_snapshot_store,
        robot_profile=get_robot_profile(
            model_number(ctx.state),
            battery_type=ctx.state.get("batteryType"),
        ),
        robot_profile_store=ctx.robot_profile_store,
        mission_timer_store=ctx.mission_timer_store,
        mission_archive=ctx.mission_archive,
        hass_ref=ctx.hass,
    )


async def _phase_finalize(ctx: _SetupContext) -> None:
    """Phase 5: listeners, platforms, views and background tasks.

    Why: docs/development/home-assistant.md#what-entities-read-comes-before-the-entities
    """
    hass = ctx.hass
    config_entry = ctx.config_entry
    roomba = ctx.roomba
    cloud_coordinator = ctx.cloud_coordinator

    async def _cleanup_removed_repairs() -> None:
        from .repairs import async_cleanup_removed_repairs
        removed = await async_cleanup_removed_repairs(hass)
        if removed:
            _LOGGER.debug(
                "Roomba+: cleaned up %d stale Repair Issue(s) from a "
                "pre-v3.5.0 install for %s",
                removed, config_entry.entry_id,
            )
    config_entry.async_create_task(
        hass, _cleanup_removed_repairs(), name=f'roomba_plus_cleanup_removed_repairs_{config_entry.entry_id}'
    )

    # Not without a login: the first page would fail and end it. It then runs at the next start.
    if (ctx.mission_archive is not None
            and cloud_coordinator is not None
            and cloud_coordinator.logged_in
            and ctx.mission_archive.needs_cloud_load):
        config_entry.async_create_task(
            hass, ctx.mission_archive.async_initial_load(cloud_coordinator.api, config_entry.data[CONF_BLID], hass, config_entry.entry_id), name=f'roomba_plus_arc1_initial_load_{config_entry.entry_id}'
        )

    # A 980 may not send its SKU with the first message.
    if config_entry.runtime_data.robot_profile is None:
        def _set_robot_profile_on_sku(json_data: dict[str, Any]) -> None:
            if config_entry.runtime_data.robot_profile is not None:
                return
            reported = json_data.get("state", {}).get("reported", {})
            sku = model_number(reported)
            if sku:
                store = config_entry.runtime_data.maintenance_store
                if store is not None and not store.profile_hours:
                    store.profile_hours = maintenance_profile_hours(sku)
                profile = get_robot_profile(sku, reported.get("batteryType"))
                if profile is not None:
                    config_entry.runtime_data.robot_profile = profile
                    _LOGGER.debug(
                        "RobotProfile resolved late for SKU %s → %s mAh %s",
                        sku, profile.battery_mah, profile.battery_chemistry,
                    )
        roomba.register_on_message_callback(_set_robot_profile_on_sku)

    if ctx.presence_manager is not None:
        config_entry.runtime_data.presence_manager = ctx.presence_manager
        ctx.presence_manager.start()

    platforms = list(LOCAL_PLATFORMS)
    if ctx.map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
        if Platform.IMAGE not in platforms:
            platforms.append(Platform.IMAGE)
    if ctx.map_capability == MapCapability.SMART:
        from .const import CLOUD_PLATFORMS
        platforms.extend(p for p in CLOUD_PLATFORMS if p not in platforms)
    platforms.extend(p for p in _optional_platforms(config_entry) if p not in platforms)
    _remove_switched_off_optional_entities(hass, config_entry)

    # First of all: an entity that ends a silence must see that it is over.
    from .callbacks import make_mqtt_stamp_callback
    roomba.register_on_message_callback(make_mqtt_stamp_callback(config_entry))
    roomba.register_on_message_callback(capabilities.make_classic_listener(config_entry, hass))
    from .command_watch import make_classic_state_callback
    roomba.register_on_message_callback(make_classic_state_callback(hass, config_entry))

    from .availability import LocalAvailabilityWatcher
    _watcher = LocalAvailabilityWatcher(hass, roomba, config_entry.data[CONF_BLID])
    _watcher.start()
    config_entry.async_on_unload(_watcher.stop)
    # Why: docs/development/account.md#a-new-local-password-comes-from-the-account
    local_password.async_watch(hass, config_entry, roomba)
    from .dock_sleep import DockSleep, WakingClient
    if isinstance(roomba, WakingClient):
        config_entry.runtime_data.dock_sleep = DockSleep(hass, config_entry, roomba)
        config_entry.runtime_data.dock_sleep.start()

    # Made before the platforms, which look for it, and started after them: the first position
    # needs somewhere to go.
    _live_position = None
    if config_entry.runtime_data.renderer is not None:
        _live_position = LivePositionStream(
            hass,
            roomba,
            enabled=lambda: bool(
                config_entry.options.get(
                    CONF_LIVE_POSITION_REQUESTS, DEFAULT_LIVE_POSITION_REQUESTS
                )
            ),
        )
        config_entry.runtime_data.live_position = _live_position
        config_entry.async_on_unload(_live_position.stop)


    if obstacle_review_enabled(config_entry) and config_entry.runtime_data.has_cloud:
        _obstacle_review = ObstacleReviewChecker(hass, config_entry)
        config_entry.runtime_data.obstacle_review = _obstacle_review
        _obstacle_review.start()
        config_entry.async_on_unload(_obstacle_review.stop)

    config_entry.runtime_data.loaded_platforms = list(platforms)
    await async_setup_care_guides(hass)
    await _async_setup_map_fonts(hass)
    if _live_position is not None:
        # Before the map draws the first requested position.
        await config_entry.runtime_data.path_turn.async_load(hass, config_entry.entry_id)
    _attach_maintenance(hass, config_entry)
    # The map subscribes to it while its platform is set up, and must hear a message after it.
    config_entry.runtime_data.mission_flow = MissionFlow()
    await config_entry.runtime_data.mission_flow.async_load(hass, config_entry)
    _mission_cb = make_mission_callback(hass, config_entry)
    roomba.register_on_message_callback(_mission_cb)
    await last_mission.async_setup(hass, config_entry)
    single_cleanings = SingleCleanings(hass, config_entry)
    await single_cleanings.async_load()
    config_entry.runtime_data.single_cleanings = single_cleanings
    await hass.config_entries.async_forward_entry_setups(config_entry, platforms)
    single_cleanings.start()
    config_entry.async_on_unload(single_cleanings.stop)
    _start_maintenance(config_entry)

    if _live_position is not None:
        _live_position.start()

    _async_register_views(hass)

    # In the background: a failed read costs the links to the guides only.
    config_entry.async_create_background_task(
        hass,
        _load_parts_catalogue(
            hass, config_entry.runtime_data,
            model_number(roomba_reported_state(roomba)),
        ),
        name=f"roomba_plus_parts_catalogue_{config_entry.entry_id}",
    )

    if cloud_coordinator is not None and ctx.grid_store is not None:
        from .repairs import async_check_observed_zones
        config_entry.async_create_task(
            hass, async_check_observed_zones(hass, config_entry), name=f'roomba_plus_observed_zones_check_{config_entry.entry_id}'
        )

    async_watch_for_a_map(hass, config_entry, roomba)

    if ctx.map_capability == MapCapability.SMART:
        roomba.register_on_message_callback(
            make_map_updating_callback(hass, config_entry)
        )
        roomba.register_on_message_callback(
            make_refused_room_clean_callback(hass, config_entry)
        )
        async_check_room_names(hass, config_entry)

    if cloud_coordinator is not None:
        roomba.register_on_message_callback(
            make_map_retrain_callback(hass, cloud_coordinator, config_entry)
        )
        make_mission_complete_callback(hass, cloud_coordinator, config_entry)
        config_entry.async_on_unload(
            cloud_coordinator.async_add_listener(
                make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
            )
        )
        config_entry.async_on_unload(
            cloud_coordinator.async_add_listener(
                make_map_changed_callback(hass, cloud_coordinator, config_entry)
            )
        )

    config_entry.async_on_unload(
        async_track_time_interval(
            hass,
            _mission_cb.recheck_stuck_end_state,
            timedelta(seconds=30),
        )
    )

    # Last: the automations on its events listen only once Home Assistant has started.
    @callback
    def _resume_kept_mission(_hass: HomeAssistant) -> None:
        _mission_cb.resume_from_cached_state()

    config_entry.async_on_unload(async_at_started(hass, _resume_kept_mission))

    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_reload_on_options_change)
    )


async def _async_setup_map_fonts(hass: HomeAssistant) -> None:
    """The fonts for characters DejaVu Sans lacks, such as Japanese room names: the files in
    `<config>/roomba_plus/fonts/`, then the system's. Read once per start.
    """
    if hass.data.get("_roomba_plus_map_fonts"):
        return
    hass.data["_roomba_plus_map_fonts"] = True
    try:
        paths = await hass.async_add_executor_job(
            find_fallback_fonts, Path(hass.config.path("roomba_plus", "fonts")),
        )
    except OSError:  # fonts only draw labels; never stop the setup
        _LOGGER.debug("Roomba+: no fallback fonts read", exc_info=True)
        return
    set_fallback_fonts(paths)


def _attach_maintenance(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """The maintenance entries, before the platforms read them. `_start_maintenance` then
    keeps them current.
    """
    data = config_entry.runtime_data
    if data.maintenance_store is None:
        return
    tracker = MaintenanceTracker(hass, config_entry)
    try:
        tracker.prime_items_now()
    except Exception:  # noqa: BLE001 -- the entries fill on the first refresh
        log_unexpected(_LOGGER, "Roomba+: maintenance entries not ready at setup")
    data.maintenance = tracker


def _start_maintenance(config_entry: RoombaConfigEntry) -> None:
    tracker = config_entry.runtime_data.maintenance
    if tracker is None:
        return
    from .repairs import async_remove_maintenance_due_issue  # noqa: PLC0415

    async_remove_maintenance_due_issue(tracker.hass, config_entry)
    tracker.async_start()
    config_entry.async_on_unload(tracker.async_stop)


def _optional_platforms(config_entry: RoombaConfigEntry) -> list[Platform]:
    """The platforms the user has asked for: calendar and to-do list."""
    """Returns [Platform.CALENDAR] unless the user has opted out via
    CONF_ENABLE_SCHEDULE_CALENDAR (default True -- see that constant's
    own docstring in const.py for why an opt-OUT, not opt-in).

    Deliberately reads ONLY config_entry.options -- unambiguous at
    every one of the four call sites this is used from (Classic
    setup/unload, Prime setup/unload), unlike map_capability, which
    setup's own transient `ctx` vs config_entry.runtime_data may or
    may not already agree on at the exact point each platforms list is
    built. Called identically from all four sites on purpose: this
    project has hit the exact bug of "conditional platform logic
    duplicated in multiple places, one of them never updated" more
    than once before (see PRIME_PLATFORMS's own docstring, const.py,
    for two real examples -- CLOUD_ONLY entities and then Platform.IMAGE
    itself were each, separately, missing from one spot). One small
    function, called from everywhere platforms lists are built, makes
    that whole bug class structurally impossible here."""
    platforms: list[Platform] = []
    # Two calendars share the platform.
    if config_entry.options.get(
        CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
    ) or config_entry.options.get(CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR):
        platforms.append(Platform.CALENDAR)
    # A to-do list takes a place in Home Assistant's navigation, so it is asked for.
    if config_entry.options.get(
        CONF_ENABLE_MAINTENANCE_LIST, DEFAULT_ENABLE_MAINTENANCE_LIST
    ):
        platforms.append(Platform.TODO)
    return platforms


def _platforms_to_unload(
    config_entry: RoombaConfigEntry, from_options: list[Platform]
) -> list[Platform]:
    """The platforms setup loaded. `from_options` is for an entry set up before they were recorded.

    Why: docs/development/home-assistant.md#an-unload-names-the-platforms-that-were-loaded
    """
    data = loaded_data(config_entry)
    loaded = data.loaded_platforms if data is not None else None
    if isinstance(loaded, list) and loaded:
        return list(loaded)
    return from_options


def _remove_switched_off_optional_entities(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """Take the entities of switched off options out of the registry.

    Why: docs/development/home-assistant.md#an-entity-switched-off-is-taken-out-of-the-registry
    """
    from homeassistant.helpers import entity_registry as er

    switched_off: set[str] = set()
    # Two calendars share the platform, each on its own option.
    calendar_suffixes: list[str] = []
    if not config_entry.options.get(CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR):
        calendar_suffixes += ["_schedule", "_prime_schedule"]
    if not config_entry.options.get(CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR):
        calendar_suffixes.append("_maintenance")
    if not config_entry.options.get(CONF_ENABLE_MAINTENANCE_LIST, DEFAULT_ENABLE_MAINTENANCE_LIST):
        switched_off.add("todo")
    # Their platforms stay, so they are found by the end of their unique id.
    care_suffixes = (
        () if care_reminders_enabled(config_entry.options)
        else tuple(f"_{key}" for key in CARE_ENTITY_KEYS)
    )
    if not switched_off and not care_suffixes and not calendar_suffixes:
        return
    entity_reg = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(entity_reg, config_entry.entry_id):
        unique_id = entry.unique_id if isinstance(entry.unique_id, str) else ""
        if (
            entry.domain in switched_off
            or (care_suffixes and unique_id.endswith(care_suffixes))
            or (entry.domain == "calendar" and unique_id.endswith(tuple(calendar_suffixes)))
        ):
            entity_reg.async_remove(entry.entity_id)


#: Home Assistant asks for it as soon as there is an `async_setup`.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once, for the whole run.

    So an automation can be checked while no entry is loaded. A call for a robot whose entry is
    not loaded is refused in service_guard.py.
    """
    # First, so that whatever goes wrong from here on is in the diagnostics.
    log_ring.async_install()
    async_register_services(hass)
    # In the background: a slow disk must not hold up the start.
    hass.async_create_background_task(
        async_install_blueprints(hass), name="roomba_plus_install_blueprints",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> bool:
    """Set up a robot from its entry.

    The phases of a local robot; one reached through the cloud has its own in
    _async_setup_entry_prime.
    Why: docs/development/home-assistant.md#two-setups
    """
    # Else the cause would only be in a traceback.
    if ROOMBAPY_IMPORT_ERROR is not None:
        from .repairs import async_check_core_roomba_conflict  # noqa: PLC0415

        await async_check_core_roomba_conflict(hass)
        raise exceptions.ConfigEntryNotReady(
            f"Roomba+ needs the asynchronous roombapy 2.x and an older "
            f"one is installed ({ROOMBAPY_IMPORT_ERROR}). Restart Home "
            f"Assistant; if it persists on Home Assistant 2026.10 or "
            f"earlier, the built-in Roomba integration is reinstalling "
            f"the old library and needs removing (from 2026.11 it uses "
            f"the same version).", translation_domain=DOMAIN, translation_key="roombapy_too_old", translation_placeholders={"error": str(ROOMBAPY_IMPORT_ERROR)}
        )

    _seed_reload_baseline(hass, config_entry)
    # Events already fired stay fired over a restart.
    from .repairs import async_load_event_latches  # noqa: PLC0415

    await async_load_event_latches(hass, config_entry.entry_id)

    # Before the paths part: both kinds of robot need it.
    async_setup_mission_result(hass, config_entry)
    async_setup_pause_timeout(hass, config_entry)

    if _connection_type(config_entry) == ConnectionType.CLOUD_ONLY:
        return await _async_setup_entry_prime(hass, config_entry)

    from .repairs import async_clear_classic_on_cloud  # noqa: PLC0415

    async_clear_classic_on_cloud(hass, config_entry.entry_id)

    ctx = _SetupContext(hass=hass, config_entry=config_entry)

    if not await _phase_connect(ctx):
        return False
    # Why: docs/development/classic-robots.md#a-clean-base-is-known-by-its-firmware-or-part-number
    await capabilities.async_recall_clean_base(hass, config_entry.entry_id, ctx.state)

    await _phase_spatial(ctx)
    await _phase_data(ctx)
    await _phase_cloud(ctx)

    config_entry.runtime_data = _build_runtime_data(ctx)
    await async_add_robot(config_entry.runtime_data, ctx.roomba, config_entry.title)
    if ctx.robot_profile_store is not None:
        config_entry.runtime_data.battery_clock.restore(
            ctx.robot_profile_store.battery_clock
        )
    await capabilities.async_check_classification(hass, config_entry)

    await _phase_finalize(ctx)

    _LOGGER.info(
        "Roomba+ connected to %s (blid=%s)",
        config_entry.data[CONF_HOST],
        config_entry.data[CONF_BLID],
    )
    return True


def _seed_reload_baseline(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """Copy the options that became reload triggers later into `.data`.

    Before the update listener exists, so that this reloads nothing.
    Why: docs/development/home-assistant.md#what-is-read-at-setup-needs-a-reload
    """
    seed = {
        key: config_entry.options[key]
        for key in (CONF_PRESENCE_SCHEDULING_ENABLED, CONF_DEMAND_CLEANING_ENABLED)
        if key in config_entry.options and key not in config_entry.data
    }
    if seed:
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, **seed}
        )


def _async_note_unknown_sku(sku: str | None, blid: str) -> None:
    """Ask for a report about a robot whose SKU is unknown, once its setup has succeeded.

    Only then is there a diagnostics download, which says what the model can do. The robot need
    not be Prime: a Classic one with an unknown SKU is set up over the cloud too, and the message
    says how it gets its local connection.
    """
    from roombapy_prime.auth import sku_generation  # noqa: PLC0415

    if sku_generation(sku) == "prime":
        return

    _LOGGER.warning(
        "roomba_plus: robot %s set up successfully with SKU %r, which this version does "
        "not recognise as a known model. It works over the iRobot cloud. If it is a "
        "Classic robot (600, 900, e, i, j, s series, Braava jet m6), it can use its "
        "local connection instead: Reconfigure the entry with the robot's IP address. "
        "The SKU table tells robot generations apart, so an unknown one is worth adding. "
        "If you are willing: %s -- please attach a diagnostics download "
        "(Settings > Devices & Services > Roomba+ > three dots > Download diagnostics), "
        "which carries the capability data that makes a new model useful. It contains no "
        "credentials; the integration redacts those.",
        blid, sku or "not reported", _unknown_sku_issue_url(sku),
    )


def _unknown_sku_issue_url(sku: str | None) -> str:
    """A prefilled GitHub issue for an unknown SKU.

    The SKU names a product. The robot's id names one robot, so it stays out.
    """
    from urllib.parse import quote  # noqa: PLC0415

    body = (
        f"Roomba+ set up a robot with SKU `{sku or 'not reported'}` successfully via the "
        "iRobot account flow, but does not recognise that SKU as a known model.\n\n"
        "**What model is this robot?** (the name on the box or in the iRobot app)\n\n"
        "**Diagnostics download attached?** Settings > Devices & Services > Roomba+ > "
        "the three dots next to the robot > Download diagnostics. This carries the "
        "capability flags and shadow structure, which is what makes a new model useful "
        "to support properly. It contains no credentials.\n\n"
        "---\n"
        "_Reported from Roomba+. An SKU identifies a product model, not a person._\n"
    )
    title = f"Unrecognised SKU: {sku or 'not reported'}"
    return (
        f"{ISSUE_TRACKER_URL}/new"
        f"?title={quote(title)}&body={quote(body)}&labels={quote('sku-table')}"
    )


async def _async_fetch_prime_time_estimates(config_entry: RoombaConfigEntry) -> None:
    """The robot's own estimates for its rooms and missions, once at setup.

    The calendar takes from them how long a schedule lasts, `mission_progress` what is left. They
    come from the robot's history and change over weeks. Both do without when it fails.
    """
    from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

    rest = prime_rest(config_entry.runtime_data) if config_entry.runtime_data else None
    if rest is None:
        return
    try:
        raw = await rest.get_time_estimates()
        record_success("time estimates")
        config_entry.runtime_data.prime_time_estimates = TimeEstimates.from_json(raw)

        # Kept over a restart. A late import, although there is no cycle: the module is loaded by
        # then (scripts/check_late_imports.py).
        from .sensor_rooms import (  # noqa: PLC0415
            remember_confident_estimates,
        )

        _stored = remember_confident_estimates(config_entry)
        if _stored:
            _LOGGER.debug(
                "Prime time estimates: remembered %d confident estimate(s) "
                "for use when the cloud offers none", _stored,
            )
    except CLOUD_ERRORS:
        record_failure("time estimates", "reading per-room estimates")
        _LOGGER.debug(
            "roomba_plus: no time estimates for this robot -- the calendar keeps "
            "its flat one-hour window and mission progress stays unavailable, "
            "which is where both were before", exc_info=True,
        )


#: One reload per entry in this time. Logins renew about once an hour, so a second signal
#: means login data that changes back and forth, not a second move.
PRIME_PREFIX_RELOAD_INTERVAL_SEC = 4 * 3600

#: When the last such reload was, by entry id. In hass.data, since it must outlive the
#: entry's unload. A restart clears it, and builds the robot from a fresh login anyway.
_PRIME_PREFIX_RELOADS = "_roomba_plus_prime_prefix_reloads"


@callback
def _reload_on_prime_prefix_change(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, robot: Any,
) -> None:
    """Reload once when the robot has moved to another part of iRobot's cloud.

    A change noticed during setup waits until the entry is loaded. No command is sent again.
    """
    from homeassistant.config_entries import ConfigEntryState

    register = robot.set_topic_prefix_changed_callback
    scheduled = False

    @callback
    def _schedule_reload() -> None:
        if (
            config_entry.state is not ConfigEntryState.LOADED
            or config_entry.runtime_data is None
            or config_entry.runtime_data.prime_robot is not robot
        ):
            return
        reloads: dict[str, float] = hass.data.setdefault(_PRIME_PREFIX_RELOADS, {})
        now = time.monotonic()
        last = reloads.get(config_entry.entry_id)
        if last is not None and now - last < PRIME_PREFIX_RELOAD_INTERVAL_SEC:
            _LOGGER.warning(
                "%s: the robot's MQTT topic prefix changed again %d min after "
                "the last automatic reload; not reloading again within %d h. "
                "It keeps its current prefix until the entry is reloaded or "
                "Home Assistant restarts.",
                config_entry.title, (now - last) // 60,
                PRIME_PREFIX_RELOAD_INTERVAL_SEC // 3600,
            )
            return
        reloads[config_entry.entry_id] = now
        _LOGGER.info(
            "%s: the robot's MQTT topic prefix changed; reloading the entry "
            "to rebuild it (no command is sent again).", config_entry.title,
        )
        hass.config_entries.async_schedule_reload(config_entry.entry_id)

    @callback
    def _on_change() -> None:
        nonlocal scheduled
        if (
            scheduled
            or robot.topic_prefix_changed is not True
            or config_entry.state is not ConfigEntryState.LOADED
            or config_entry.runtime_data is None
            or config_entry.runtime_data.prime_robot is not robot
        ):
            return
        scheduled = True
        # Later, as this runs inside the login's own task, which the unload ends.
        handle = hass.loop.call_soon(_schedule_reload)
        config_entry.async_on_unload(handle.cancel)

    config_entry.async_on_unload(functools.partial(register, None))
    config_entry.async_on_unload(config_entry.async_on_state_change(_on_change))
    register(_on_change)  # Replays a signal raised before setup finished.


async def _async_setup_entry_prime(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> bool:
    """Set up a robot reached through the cloud, in phases as a local one.

    Why: docs/development/home-assistant.md#two-setups
    """
    ctx = _PrimeSetupContext(hass=hass, config_entry=config_entry)
    await _prime_phase_connect(ctx)
    await _prime_phase_cloud(ctx)
    await _prime_phase_data(ctx)
    config_entry.runtime_data = _build_prime_runtime_data(ctx)
    await _prime_phase_finalize(ctx)
    return True


@dataclasses.dataclass
class _PrimeSetupContext:
    """What the phases hand on. A field without a default is set before it is read."""

    hass: HomeAssistant
    config_entry: RoombaConfigEntry
    # Phase 1: connection
    blid: str = ""
    prime_robot: Any = None
    prime_rest: Any = None
    coordinator: PrimeCoordinator = dataclasses.field(init=False)
    status_coordinator: PrimeStatusCoordinator = dataclasses.field(init=False)
    # Phase 2: cloud
    schedule_coordinator: PrimeScheduleCoordinator = dataclasses.field(init=False)
    parts_coordinator: PrimePartsCoordinator = dataclasses.field(init=False)
    household_id: str | None = None
    serial_info: Any = None
    # Phase 3: data
    blocking_manager: BlockingManager | None = None
    maintenance_store: MaintenanceStore = dataclasses.field(init=False)
    favorites: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    profile_store: RobotProfileStore = dataclasses.field(init=False)
    timer_store: MissionTimerStore = dataclasses.field(init=False)
    mission_store: MissionStore = dataclasses.field(init=False)


async def _prime_phase_connect(ctx: _PrimeSetupContext) -> None:
    """Log in through the account and start the two push coordinators.

    The account stays in the AuthCredentialsError branch when it is locked: that one tries no more.
    Why: docs/development/account.md#as-few-logins-as-possible
    """
    hass, config_entry = ctx.hass, ctx.config_entry
    blid = config_entry.data[CONF_BLID]
    username = config_entry.data[CONF_IROBOT_USERNAME]
    password = config_entry.data[CONF_IROBOT_PASSWORD]
    config_entry.async_on_unload(
        functools.partial(async_release, hass, config_entry.entry_id)
    )
    try:
        account = await async_acquire(
            hass, config_entry.entry_id, username, password, mqtt_blid=blid
        )
        # A Classic robot that was set up over the cloud goes on that way. A repair notice says how
        # to move it to its local connection.
        classic_on_cloud = account.generation(blid) == "classic"
        prime_robot = await account.prime_robot(
            blid, auto_refresh=True, allow_classic=classic_on_cloud
        )
    except AuthCredentialsError as exc:
        raise exceptions.ConfigEntryAuthFailed(
            f"V4/Prime cloud login rejected for {blid}: {exc}",
            translation_domain=DOMAIN,
            translation_key=cloud_errors.translation_key(exc),
            translation_placeholders=cloud_errors.translation_placeholders(exc),
        ) from exc
    except CloudError as exc:
        raise exceptions.ConfigEntryNotReady(
            f"Could not log in to V4/Prime cloud for {blid}: {exc}",
            translation_domain=DOMAIN,
            translation_key=cloud_errors.translation_key(exc),
            translation_placeholders=cloud_errors.translation_placeholders(exc),
        ) from exc

    coordinator = PrimeCoordinator(hass, config_entry, blid, prime_robot)
    await coordinator.async_start()

    from . import repairs  # noqa: PLC0415

    if classic_on_cloud:
        repairs.async_note_classic_on_cloud(hass, config_entry)
    else:
        repairs.async_clear_classic_on_cloud(hass, config_entry.entry_id)
    status_coordinator = PrimeStatusCoordinator(
        hass, config_entry, blid, prime_robot, classic_on_cloud=classic_on_cloud
    )
    await status_coordinator.async_start()

    ctx.blid = blid
    ctx.prime_robot = prime_robot
    ctx.prime_rest = PrimeRest(account.prime_rest(), blid)
    ctx.coordinator, ctx.status_coordinator = coordinator, status_coordinator


async def _prime_phase_cloud(ctx: _PrimeSetupContext) -> None:
    """Schedules, parts, household and serial number. None of them stops the setup.

    Why: docs/development/home-assistant.md#extras-never-stop-the-setup
    """
    hass, config_entry = ctx.hass, ctx.config_entry
    blid, prime_robot = ctx.blid, ctx.prime_robot
    schedule_coordinator = PrimeScheduleCoordinator(
        hass, ctx.prime_rest, blid, config_entry
    )

    parts_coordinator = PrimePartsCoordinator(hass, ctx.prime_rest, blid, config_entry)
    try:
        await parts_coordinator.async_config_entry_first_refresh()
    except HomeAssistantError as exc:
        _LOGGER.warning(
            "roomba_plus: could not fetch consumable parts for %s: %s: %s "
            "-- continuing without them; the sensors will appear once a "
            "later refresh succeeds",
            blid, type(exc).__name__, exc,
        )
        _LOGGER.debug(
            "roomba_plus: consumable parts traceback for %s", blid,
            exc_info=True,
        )

    try:
        household_id = await prime_robot.get_household_id()
    except CLOUD_ERRORS:
        _LOGGER.warning(
            "roomba_plus: could not resolve household_id for %s -- schedule "
            "calendar will show no data until this succeeds", blid, exc_info=True,
        )
        household_id = None

    try:
        serial_info = await ctx.prime_rest.get_serial_number_data()
    except CLOUD_ERRORS:
        _LOGGER.warning(
            "roomba_plus: could not resolve serial/model info for %s -- device "
            "page will show no model/serial until this succeeds", blid, exc_info=True,
        )
        serial_info = None

    _async_note_unknown_sku(getattr(serial_info, "sku", None), blid)

    ctx.schedule_coordinator, ctx.parts_coordinator = schedule_coordinator, parts_coordinator
    ctx.household_id, ctx.serial_info = household_id, serial_info


async def _prime_phase_data(ctx: _PrimeSetupContext) -> None:
    """The blocking manager and the stores Prime has."""
    hass, config_entry = ctx.hass, ctx.config_entry
    blocking_manager: BlockingManager | None = None
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        blocking_manager = BlockingManager(hass, config_entry)
        _LOGGER.debug(
            "Roomba+ (Prime) blocking manager active — sensors: %s",
            config_entry.options[CONF_BLOCKING_SENSORS],
        )

    prime_maintenance_store = MaintenanceStore()
    try:
        await prime_maintenance_store.async_load(hass, config_entry.entry_id)
        if prime_maintenance_store.seed_care(care_reminders_enabled(config_entry.options)):
            await prime_maintenance_store.async_save(hass, config_entry.entry_id)
    except RESTORE_ERRORS:
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load maintenance store; maintenance dates "
            "will start empty",
            exc_info=True,
        )

    prime_favorites: list[dict[str, Any]] = []

    prime_profile_store = RobotProfileStore()
    try:
        await prime_profile_store.async_load(hass, config_entry.entry_id)
    except RESTORE_ERRORS:
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load robot profile store; mission "
            "statistics will start empty",
            exc_info=True,
        )

    prime_timer_store = MissionTimerStore()
    try:
        await prime_timer_store.async_load(hass, config_entry.entry_id)
    except RESTORE_ERRORS:
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load mission timer store; progress will "
            "start empty",
            exc_info=True,
        )

    prime_mission_store = MissionStore()
    try:
        await prime_mission_store.async_load(hass, config_entry.entry_id)
        # A task, as it walks the whole history. Repeating it at each start is harmless.
        config_entry.async_create_task(
            hass, prime_mission_store.async_backfill_statistics(hass, config_entry.entry_id, config_entry.title or 'Roomba'), name='roomba_plus_prime_statistics_backfill'
        )
    except RESTORE_ERRORS:
        # Why: docs/development/home-assistant.md#extras-never-stop-the-setup
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load mission history store; statistics "
            "sensors will start empty",
            exc_info=True,
        )

    ctx.blocking_manager = blocking_manager
    ctx.maintenance_store = prime_maintenance_store
    ctx.favorites = prime_favorites
    ctx.profile_store = prime_profile_store
    ctx.timer_store = prime_timer_store
    ctx.mission_store = prime_mission_store


def _build_prime_runtime_data(ctx: _PrimeSetupContext) -> RoombaData:
    """The runtime data from what the phases found."""
    hass = ctx.hass
    blid, prime_robot = ctx.blid, ctx.prime_robot
    coordinator, status_coordinator = ctx.coordinator, ctx.status_coordinator
    parts_coordinator = ctx.parts_coordinator
    schedule_coordinator = ctx.schedule_coordinator
    household_id, serial_info = ctx.household_id, ctx.serial_info
    blocking_manager = ctx.blocking_manager
    prime_mission_store, prime_maintenance_store = ctx.mission_store, ctx.maintenance_store
    prime_timer_store, prime_profile_store = ctx.timer_store, ctx.profile_store
    prime_favorites = ctx.favorites
    return RoombaData(
        blid=blid,
        roomba=None,
        setup_ts=time.time(),
        connection_type=ConnectionType.CLOUD_ONLY,
        prime_robot=prime_robot,
        prime_rest=ctx.prime_rest,
        prime_coordinator=coordinator,
        mission_store=prime_mission_store,
        maintenance_store=prime_maintenance_store,
        mission_timer_store=prime_timer_store,
        robot_profile_store=prime_profile_store,
        prime_favorites=prime_favorites,
        prime_status_coordinator=status_coordinator,
        prime_parts_coordinator=parts_coordinator,
        prime_schedule_coordinator=schedule_coordinator,
        prime_household_id=household_id,
        prime_serial_info=serial_info,
        blocking_manager=blocking_manager,
        hass_ref=hass,
    )


async def _prime_phase_finalize(ctx: _PrimeSetupContext) -> None:
    """Capabilities, restored state, listeners, platforms, first sync."""
    hass, config_entry = ctx.hass, ctx.config_entry
    blid, prime_robot = ctx.blid, ctx.prime_robot
    coordinator, status_coordinator = ctx.coordinator, ctx.status_coordinator
    prime_mission_store, serial_info = ctx.mission_store, ctx.serial_info
    prime_favorites = ctx.favorites
    capabilities.note_prime(config_entry.runtime_data)
    await capabilities.async_check_classification(hass, config_entry)
    config_entry.async_on_unload(
        status_coordinator.async_add_listener(
            lambda: capabilities.note_prime(config_entry.runtime_data)
        )
    )

    note_last_error(config_entry.runtime_data)

    # The version now, and every change after.
    note_prime_firmware(config_entry.runtime_data)
    config_entry.async_on_unload(
        status_coordinator.async_add_listener(
            lambda: note_prime_firmware(config_entry.runtime_data)
        )
    )

    # Filled from the mission store the first time, by each history sync after.
    _archive = PrimeMissionArchive()
    try:
        await _archive.async_load(hass, config_entry.entry_id)
        if not _archive.record_count and _archive.add(prime_mission_store.records):
            await _archive.async_save(hass, config_entry.entry_id)
        config_entry.runtime_data.prime_mission_archive = _archive
    except RESTORE_ERRORS:  # the archive is history, not a reason to fail setup
        _LOGGER.debug("Roomba+ Prime: mission archive not available", exc_info=True)

    await async_restore_prime_room_names(hass, config_entry)

    _async_register_views(hass)

    config_entry.async_create_background_task(
        hass,
        _load_parts_catalogue(
            hass, config_entry.runtime_data, getattr(serial_info, "sku", None)
        ),
        name=f"roomba_plus_parts_catalogue_{config_entry.entry_id}",
    )

    async def _async_disconnect_on_stop(event: Any) -> None:
        await prime_robot.disconnect()

    config_entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_disconnect_on_stop)
    )

    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_reload_on_options_change)
    )

    # Before the platforms: the buttons read this list.
    try:

        prime_favorites.extend(await async_favorites_attribute(config_entry))

        record_success("favourite list (setup)")
    except CLOUD_ERRORS:
        record_failure("favourite list (setup)", "reading favourites at setup")
        _LOGGER.debug("Roomba+ Prime: could not read favorites", exc_info=True)

    await _async_fetch_prime_time_estimates(config_entry)

    presence = PresenceManager(hass, config_entry)
    await presence.async_load()
    if config_entry.options.get(CONF_PRESENCE_SCHEDULING_ENABLED):
        config_entry.runtime_data.presence_manager = presence
        presence.start()
        config_entry.async_on_unload(presence.cancel)
        _LOGGER.debug("Roomba+ Prime: presence manager active")
    if presence.holds_paused_schedules and not presence.will_resume:
        # A pause nobody will end: switched off, no person left to watch, or asking instead of
        # resuming. The schedules are switched on again once.
        config_entry.async_create_background_task(
            hass, presence.async_release(), name="roomba_plus_presence_release"
        )

    # Asked after each mission, by the history sync.
    if config_entry.options.get(CONF_DEMAND_CLEANING_ENABLED, False):
        _dtm = DirtThresholdManager(hass, config_entry)
        await _dtm.async_load(config_entry.entry_id)
        config_entry.runtime_data.dirt_threshold_manager = _dtm
        _LOGGER.debug("Roomba+ Prime: demand cleaning active")

    from .availability import PrimeAvailabilityWatcher
    _prime_watcher = PrimeAvailabilityWatcher(
        hass, blid, coordinator, status_coordinator
    )
    _prime_watcher.start()
    config_entry.async_on_unload(_prime_watcher.stop)

    from .const import PRIME_PLATFORMS
    platforms = list(PRIME_PLATFORMS)
    platforms.extend(p for p in _optional_platforms(config_entry) if p not in platforms)
    _remove_switched_off_optional_entities(hass, config_entry)
    config_entry.runtime_data.loaded_platforms = list(platforms)
    await async_setup_care_guides(hass)
    await _async_setup_map_fonts(hass)
    _attach_maintenance(hass, config_entry)
    await hass.config_entries.async_forward_entry_setups(config_entry, platforms)
    _start_maintenance(config_entry)

    await last_mission.async_setup(hass, config_entry)

    # A task, as it is a trip to the cloud.
    # Why: docs/development/prime-robots.md#the-first-reading-comes-before-the-entry-is-ready
    async def _first_mission_sync() -> None:
        from .prime_mission_sync import async_sync_prime_missions  # noqa: PLC0415

        try:
            count = await async_sync_prime_missions(config_entry)
            record_success("first mission sync")
            _LOGGER.debug(
                "roomba_plus: first mission history sync imported %s missions",
                count,
            )
        except Exception:  # noqa: BLE001
            record_failure("first mission sync", "the post-setup import")
            log_unexpected(
                _LOGGER,
                "roomba_plus: first mission history sync failed -- the mission-based sensors stay empty until the next scheduled sync, which is where they were before this ran",
            )

    config_entry.async_create_task(
        hass, _first_mission_sync(), name='roomba_plus_prime_first_mission_sync'
    )


    _LOGGER.info(
        "Roomba+ (V4/Prime) connected to the cloud (blid=%s)", blid
    )
    _reload_on_prime_prefix_change(hass, config_entry, prime_robot)


@callback
def _async_clear_repair_issues(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Delete every repair notice this entry can raise, also those under the ids from before
    they had the entry's id in them.

    Why: docs/development/home-assistant.md#what-setup-starts-unload-ends
    """
    from homeassistant.helpers import issue_registry as ir  # noqa: PLC0415

    from .repairs import furniture_issue_prefix  # noqa: PLC0415

    entry_id = config_entry.entry_id
    for issue_id in (
        f"smart_zones_need_naming_{entry_id}",
        f"zones_need_naming_{entry_id}",
        f"mqtt_watchdog_{entry_id}",
        f"segments_changed_{entry_id}",
        f"classic_robot_on_cloud_{entry_id}",
        refused_issue_id(entry_id),
        room_names_issue_id(entry_id),
        no_map_issue_id(entry_id),
        f"dock_contact_health_{entry_id}",
        f"battery_contact_suspect_{entry_id}",
        f"map_retrain_workflow_{entry_id}",
        f"maintenance_baselines_reset_{entry_id}",
        f"observed_zones_detected_{entry_id}",
        "smart_zones_need_naming",
        "zones_need_naming",
        "maintenance_baselines_reset",
        "observed_zones_detected",
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    prefix = furniture_issue_prefix(entry_id)
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(prefix):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> bool:
    """Unload the entry and disconnect from the robot.

    Why: docs/development/home-assistant.md#what-setup-starts-unload-ends
    """
    _async_clear_repair_issues(hass, config_entry)
    mission_recorder.async_stop_for_entry(hass, config_entry.entry_id)
    from .repairs import async_flush_event_latches  # noqa: PLC0415

    await async_flush_event_latches(config_entry.entry_id)

    if config_entry.runtime_data.connection_type == ConnectionType.CLOUD_ONLY:
        from .const import PRIME_PLATFORMS
        platforms = list(PRIME_PLATFORMS)
        platforms.extend(p for p in _optional_platforms(config_entry) if p not in platforms)
        unload_ok = await hass.config_entries.async_unload_platforms(
            config_entry, _platforms_to_unload(config_entry, platforms)
        )
        if unload_ok:
            _remove_switched_off_optional_entities(hass, config_entry)
            bm = config_entry.runtime_data.blocking_manager
            if bm is not None:
                bm.cancel_queue()
            bw = config_entry.runtime_data.battery_wait
            if bw is not None:
                bw.cancel()
            prime_robot = config_entry.runtime_data.prime_robot
            if prime_robot is not None:
                await prime_robot.disconnect()

        try:
            await config_entry.runtime_data.path_turn.async_flush()
        except STORE_ERRORS:  # unload must never fail on this
            _LOGGER.debug("Path turn unload flush failed", exc_info=True)
        mts = config_entry.runtime_data.mission_timer_store
        if mts is not None:
            try:
                await mts.async_save(hass, config_entry.entry_id)
            except STORE_ERRORS:
                _LOGGER.debug(
                    # Not counted by record_failure: at an unload there is no next attempt.
                    "Roomba+ Prime: mission timer flush on unload failed",
                    exc_info=True,
                )

        return unload_ok

    data = config_entry.runtime_data
    platforms = list(LOCAL_PLATFORMS)
    if data.map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
        if Platform.IMAGE not in platforms:
            platforms.append(Platform.IMAGE)
    if data.map_capability == MapCapability.SMART:
        from .const import CLOUD_PLATFORMS
        platforms.extend(p for p in CLOUD_PLATFORMS if p not in platforms)
    platforms.extend(p for p in _optional_platforms(config_entry) if p not in platforms)

    unload_ok = await hass.config_entries.async_unload_platforms(
        config_entry, _platforms_to_unload(config_entry, platforms)
    )
    if unload_ok:
        _remove_switched_off_optional_entities(hass, config_entry)
        bm = config_entry.runtime_data.blocking_manager
        if bm is not None:
            bm.cancel_queue()
        bw = config_entry.runtime_data.battery_wait
        if bw is not None:
            bw.cancel()

        pm = config_entry.runtime_data.presence_manager
        if pm is not None:
            pm.cancel()

        mts = config_entry.runtime_data.mission_timer_store
        if mts is not None:
            try:
                await mts.async_save(hass, config_entry.entry_id)
            except STORE_ERRORS:  # unload must never fail on this
                _LOGGER.debug("MTS unload flush failed", exc_info=True)
        try:
            await config_entry.runtime_data.path_turn.async_flush()
        except STORE_ERRORS:  # unload must never fail on this
            _LOGGER.debug("Path turn unload flush failed", exc_info=True)

        if config_entry.runtime_data.dock_sleep is not None:
            config_entry.runtime_data.dock_sleep.stop()
        if config_entry.runtime_data.home is not None:
            await config_entry.runtime_data.home.close()
        _roomba = config_entry.runtime_data.roomba
        if _roomba is not None:
            await async_disconnect_or_timeout(hass, roomba=_roomba)

    return unload_ok


async def _async_reload_on_options_change(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Reload when an option changed that is read at setup only.

    `.data` holds the values in force. It is written first, so the next change starts from them.
    Why: docs/development/home-assistant.md#what-is-read-at-setup-needs-a-reload
    """
    # The test is "read at setup only", not "changes what the user sees". Turn, size and scale of
    # the map are read at setup too, but a reload would cost the path: they go by signal, below.
    _RELOAD_TRIGGER_KEYS = {
        CONF_ENABLE_SCHEDULE_CALENDAR,
        CONF_ENABLE_MAINTENANCE_LIST,
        CONF_MAINTENANCE_CALENDAR,
        CONF_CARE_REMINDERS,
        CONF_REGION_SENSORS,
        CONF_BLOCKING_SENSORS,
        CONF_PRESENCE_SCHEDULING_ENABLED,
        CONF_DEMAND_CLEANING_ENABLED,
        CONF_OBSTACLE_REVIEW,
        CONF_CORRELATION_ENTITIES,
        CONF_SLEEP_IN_DOCK,
    }
    # A key missing in `.data` must count as its default, on both sides.
    _DEFAULTS: dict[str, Any] = {
        CONF_ENABLE_SCHEDULE_CALENDAR: DEFAULT_ENABLE_SCHEDULE_CALENDAR,
        CONF_ENABLE_MAINTENANCE_LIST: DEFAULT_ENABLE_MAINTENANCE_LIST,
        CONF_MAINTENANCE_CALENDAR: DEFAULT_MAINTENANCE_CALENDAR,
        CONF_CARE_REMINDERS: DEFAULT_CARE_REMINDERS,
        CONF_REGION_SENSORS: DEFAULT_REGION_SENSORS,
        CONF_PRESENCE_SCHEDULING_ENABLED: False,
        CONF_DEMAND_CLEANING_ENABLED: False,
        CONF_OBSTACLE_REVIEW: DEFAULT_OBSTACLE_REVIEW,
        CONF_SLEEP_IN_DOCK: DEFAULT_SLEEP_IN_DOCK,
    }

    def _get(source: Mapping[str, Any], key: str) -> Any:
        if key in (CONF_BLOCKING_SENSORS, CONF_CORRELATION_ENTITIES):
            return list(source.get(key) or [])
        return source.get(key, _DEFAULTS.get(key))

    old_vals = {k: _get(config_entry.data, k) for k in _RELOAD_TRIGGER_KEYS}
    new_vals = {k: _get(config_entry.options, k) for k in _RELOAD_TRIGGER_KEYS}
    if old_vals != new_vals:
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data, **new_vals},
        )
        await hass.config_entries.async_reload(config_entry.entry_id)
        return
    # Options read live: nothing else tells the entities before the next message.
    data = loaded_data(config_entry)
    blid = data.blid if data is not None else None
    if blid is not None:
        async_dispatcher_send(hass, maintenance_changed_signal(blid))
        async_dispatcher_send(hass, map_options_changed_signal(blid))


#: Seconds from the connect to the name and maps.
#: Why: docs/development/home-assistant.md#a-robot-gets-50-seconds
_CONNECT_TIMEOUT = 50
_NAME_WAIT = 40
_FALLBACK_NAME = "Roomba"


async def async_connect_or_timeout(
    hass: HomeAssistant, roomba: RoombaClient
) -> dict[str, Any]:
    """Connect, and wait for the first state.

    Why: docs/development/home-assistant.md#a-robot-gets-50-seconds
    """
    started = asyncio.get_running_loop().time()
    try:
        name: str | None = None
        async with asyncio.timeout(_CONNECT_TIMEOUT):
            _LOGGER.debug("Connecting to the robot")
            await roomba.connect()
            try:
                async with asyncio.timeout_at(started + _NAME_WAIT):
                    while not roomba.connected or name is None:
                        name = roomba_reported_state(roomba).get("name")
                        if name:
                            break
                        await asyncio.sleep(1)
            except TimeoutError:
                if not (roomba.connected
                        and tells_mission(roomba_reported_state(roomba))):
                    raise
                name = _FALLBACK_NAME
                _LOGGER.debug(
                    "The robot reported no name within %s s; going on as %r",
                    _NAME_WAIT, name,
                )
            await asyncio.sleep(2)
            if Abilities.of(roomba_reported_state(roomba)).keeps_maps:
                for _ in range(6):
                    if capabilities.of_state(roomba_reported_state(roomba)).has_smart_map:
                        break
                    await asyncio.sleep(1)
    except RoombaConnectionError as err:
        _LOGGER.debug("Connection error: %s", err)
        raise CannotConnect from err
    except TimeoutError as err:
        await async_disconnect_or_timeout(hass, roomba)
        _LOGGER.debug("Connection timed out: %s", err)
        raise CannotConnect from err

    return {ROOMBA_SESSION: roomba, CONF_NAME: name}


async def async_disconnect_or_timeout(
    hass: HomeAssistant, roomba: RoombaClient
) -> None:
    """Disconnect from the vacuum with a 3 s safety timeout."""
    _LOGGER.debug("Disconnecting from the robot")
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(3):
            await roomba.disconnect()


def _async_register_views(hass: HomeAssistant) -> None:
    """The REST API, once per Home Assistant, by whichever entry comes first.

    What a Prime robot lacks is empty or 404 there.
    """
    if hass.data.get("_roomba_plus_view_registered"):
        return
    hass.http.register_view(MissionHistoryView())
    hass.http.register_view(HouseholdSummaryView())
    hass.http.register_view(MissionHistoryImportView())
    hass.http.register_view(DailyDigestView())
    hass.http.register_view(MaintenanceView())
    hass.http.register_view(SchedulesView())
    hass.http.register_view(ExplainMissionView())
    hass.http.register_view(MissionPathView())
    hass.http.register_view(MissionMapJsonView())
    hass.http.register_view(MissionMapPngView())
    hass.http.register_view(NamingMapView())
    hass.http.register_view(last_mission.LastMissionView())
    hass.data["_roomba_plus_view_registered"] = True


class CannotConnect(exceptions.HomeAssistantError):
    """Raised when a connection to the robot cannot be established."""


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, device_entry: Any
) -> bool:
    """Whether this device of the entry may be deleted.

    Why: docs/development/home-assistant.md#the-robots-own-device-stays
    """
    data = loaded_data(config_entry)
    blid = config_entry.data.get(CONF_BLID) or (data.blid if data is not None else None)
    if not blid:
        return True  # no current robot to protect
    return (DOMAIN, f"roomba_plus_{blid}") not in device_entry.identifiers


# (label, key). A file that was never made is no error.
# Why: docs/development/home-assistant.md#a-deleted-entry-leaves-no-file
_STORAGE_KEYS_TO_REMOVE: Final[list[tuple[str, str]]] = [
    ("dirt_threshold_manager", "roomba_plus_dirt_threshold_{entry_id}"),
    ("cloud_map_store", "roomba_plus_cloud_maps_{entry_id}"),
    ("freeze_snapshot_store", "roomba_plus_freeze_{entry_id}"),
    ("geometry_store", "roomba_plus_geometry_{entry_id}"),
    ("grid_store", "roomba_plus_grid_{entry_id}"),
    ("legacy_zone_migration", "roomba_plus_zones_{entry_id}"),
    ("maintenance_store", "roomba_plus_maintenance_{entry_id}"),
    ("mission_archive", "roomba_plus_mission_archive_{entry_id}"),
    ("prime mission archive", "roomba_plus_prime_mission_archive_{entry_id}"),
    ("mission_store", "roomba_plus_missions_{entry_id}"),
    ("mission_timer_store", "roomba_plus_mission_timer_{entry_id}"),
    ("single cleanings", "roomba_plus_single_cleanings_{entry_id}"),
    ("mission_trajectory_store", "roomba_plus_trajectories_{entry_id}"),
    ("outline_store", "roomba_plus_outline_{entry_id}"),
    ("robot_profile_store", "roomba_plus_robot_profile_{entry_id}"),
    ("room_seg_store", "roomba_plus_roomseg_{entry_id}"),
    ("image (map render state)", "roomba_plus_map_{entry_id}"),
    ("event latches", "roomba_plus_event_latch_{entry_id}"),
    ("capabilities", "roomba_plus_capabilities_{entry_id}"),
    ("image (mission checkpoint)", "roomba_plus_map_checkpoint_{entry_id}"),
    ("image (prime map)", "roomba_plus_prime_map_{entry_id}"),
    ("image (prime live bundle)", "roomba_plus_prime_live_bundle_{entry_id}"),
    ("prime room names", "roomba_plus_prime_room_names_{entry_id}"),
    ("path turn", "roomba_plus_path_turn_{entry_id}"),
    ("presence pause", "roomba_plus_presence_{entry_id}"),
    ("mission flow", "roomba_plus_mission_flow_{entry_id}"),
    ("last mission", "roomba_plus_last_mission_{entry_id}"),
]


async def async_remove_entry(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Delete every stored file of this entry. One that fails does not stop the others."""
    from homeassistant.helpers.storage import Store

    entry_id = config_entry.entry_id
    hass.data.get(_PRIME_PREFIX_RELOADS, {}).pop(entry_id, None)
    local_password.async_forget(hass, entry_id)
    removed = 0
    for label, key_template in _STORAGE_KEYS_TO_REMOVE:
        key = key_template.format(entry_id=entry_id)
        try:
            await Store(hass, 1, key).async_remove()
            removed += 1
        except STORE_ERRORS:  # one failure must not block the rest
            robot_logger(_LOGGER, config_entry).warning(
                "Roomba+ removal: failed to delete storage for %s (key=%s)",
                label, key, exc_info=True,
            )

    _LOGGER.info(
        "Roomba+ removal: cleaned up %d/%d storage file(s) for entry %s",
        removed, len(_STORAGE_KEYS_TO_REMOVE), entry_id,
    )
