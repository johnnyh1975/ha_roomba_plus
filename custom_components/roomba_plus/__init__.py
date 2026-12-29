"""The Roomba+ integration — extends the HA Core Roomba integration.

Connects to Wi-Fi enabled iRobot Roomba vacuums via local MQTT (push-based,
no polling). Cloud features are optional.

v2.0: __init__.py is now the thin setup/teardown shell. Business logic lives in:
  callbacks.py  — MQTT message handlers and mission recording
  services.py   — all service/action handlers and registration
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

# GUARDED, SO AN EXISTING INSTALL FAILS WITH A REASON.
#
# An ImportError here stops the whole integration loading, and Home
# Assistant reports it as a setup failure with the cause only in a
# traceback. Guarding it lets setup below say what is wrong and raise
# the repair that names the conflict.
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
from homeassistant.util import dt as dt_util

from .callbacks import (
    async_align,
    backfill_and_reassess,
    entry_created_ts,
    make_map_changed_callback,
    make_map_retrain_callback,
    make_map_updating_callback,
    make_mission_callback,
    make_mission_complete_callback,
    make_cloud_refresh_callback,
)
from .room_cleaning import region_names_across_maps
from .prime_room_map import async_restore_prime_room_names
from .room_times import learn_into, robot_default_mode
from .const import (
    CARE_ENTITY_KEYS,
    CONF_CARE_REMINDERS,
    DEFAULT_CARE_REMINDERS,
    care_reminders_enabled,
    maintenance_changed_signal,
    map_options_changed_signal,
    lifetime_hours,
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
from .mission_store import MissionStore
from .mission_result import async_setup_mission_result, note_last_error
from .pause_timeout import async_setup_pause_timeout
from .blueprint_install import async_install_blueprints
from .prime_mission_archive import PrimeMissionArchive
from .mission_archive import MissionArchive  # v2.8.0 ARC1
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
from .robot_profile_store import RobotProfileStore  # v2.6 L4
from .mission_timer_store import MissionTimerStore  # v2.6 MP1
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
from .position_room import PathTurnLearner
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
from . import capabilities, cloud_errors, cloud_map_store, local_password, log_ring, mission_recorder, mqtt_session
from .reported_state import roomba_reported_state  # re-exported, see the module
from .cloud_account import async_acquire, async_release
from .robot_log import robot_logger

from roombapy_prime import (
    AuthCredentialsError,
    CloudError,
)

_LOGGER = logging.getLogger(__name__)




# v2.3.0 F8 — UmfAligner re-alignment helpers ─────────────────────────────────

async def _async_seed_l5_from_archive(
    hass: Any,
    entry_id: str,
    mission_archive: "MissionArchive",
    robot_profile_store: "RobotProfileStore",
    cloud_coordinator: IrobotCloudCoordinator | None,
) -> None:
    """Seed per-room dirt index (L5) from full ARC1 archive history.

    L5-ARC (v2.8.0) — One-time bootstrap of room_dirt_index EMA over the
    complete cloud mission history, replacing the cold-start behaviour where
    L5 converges slowly from zero after a fresh install.

    Processes records oldest-to-newest so the EMA weights recent missions most
    heavily (same update rule as the incremental path).

    Guards:
      - Skips when room_dirt_index is already populated (avoid re-seeding).
      - Skips when archive initial load is not yet complete.
      - Skips when archive is empty.
    """
    if robot_profile_store.room_dirt_index:
        return  # already seeded — incremental path handles new missions
    if not mission_archive.initial_load_done:
        return  # archive back-fill still running; will be seeded next restart
    if mission_archive.record_count == 0:
        return

    from .const import SQFT_TO_M2

    seeded_count = 0
    for record in mission_archive.records:
        # The index has one figure per region id, read with the active
        # map's room names.
        if cloud_coordinator is not None and not cloud_coordinator.ran_on_map(record):
            continue
        for rid, data in (record.rooms_completed or {}).items():
            # Bug-hunt (v2.8.0): this function is awaited directly inside
            # async_setup_entry (not via hass.async_create_task) — an
            # uncaught exception here fails integration setup entirely,
            # not just this one feature. A corrupted/hand-edited persisted
            # archive record could have a non-dict value for a room entry
            # even though mission_archive.py's own writer always produces
            # dicts; defend at the read boundary rather than trusting the
            # storage file's shape forever.
            if not isinstance(data, dict):
                continue
            passes = int(data.get("passes") or 0)
            area_sqft = float(data.get("area") or 0)   # 'or 0' handles area=None
            area_m2 = area_sqft * SQFT_TO_M2
            if rid and passes > 0 and area_m2 > 0:
                robot_profile_store.update_room_dirt_index(rid, passes, area_m2)
                seeded_count += 1

    if robot_profile_store.room_dirt_index:
        await robot_profile_store.async_save(hass, entry_id)
        _LOGGER.info(
            "L5-ARC: seeded room_dirt_index for %d room(s) from %d archive "
            "mission(s) for entry %s",
            len(robot_profile_store.room_dirt_index),
            mission_archive.record_count,
            entry_id,
        )


async def _async_seed_l3_from_archive(
    mission_archive: "MissionArchive",
    mission_store: "MissionStore",
) -> None:
    """Seed MissionStore.archive_baseline from ARC1 full history.

    L3-ARC (v2.8.0) — Computes the statistical anomaly-detection baseline
    (duration mean/std, area mean/std, dirt p75) from the complete cloud
    mission history and injects it into MissionStore.archive_baseline.

    This allows consecutive_anomalous to detect anomalies even during the
    first weeks of use when the local MQTT store has < 20 missions.

    Guards:
      - Skips when archive initial load is not complete.
      - Skips when archive has < 20 completed missions (compute_archive_stats
        returns None).

    Not persisted — recomputed at each startup to reflect latest archive.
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


# ── SETUP-SPLIT Teil A (v3.0.0) ──────────────────────────────────────────────
# _SetupContext collects all local variables that span multiple phases of
# async_setup_entry so they can be passed cleanly between named phase functions.


def _connection_type(config_entry: RoombaConfigEntry) -> ConnectionType:
    """Reads ConnectionType from config_entry.data.

    Defaults to LOCAL_PUSH for every entry that predates this field --
    which, until V4/Prime onboarding exists in config_flow.py, is every
    entry that currently exists. No migration needed: additive field
    with a backward-compatible default, not a breaking schema change."""
    raw = config_entry.data.get(CONF_CONNECTION_TYPE, ConnectionType.LOCAL_PUSH.value)
    return ConnectionType(raw)


@dataclasses.dataclass
class _SetupContext:
    """Mutable accumulator for async_setup_entry phase functions.

    Each _phase_* function populates its subset of fields and reads from fields
    that prior phases have already set.  Prefer explicit field assignment over
    long parameter lists.
    """

    hass: HomeAssistant
    config_entry: RoombaConfigEntry
    # ── Phase 1: connection ───────────────────────────────────────────────────
    roomba: Any = None
    state: dict[str, Any] = dataclasses.field(default_factory=dict)
    # ── Phase 2: spatial stores ───────────────────────────────────────────────
    map_capability: MapCapability = dataclasses.field(
        default_factory=lambda: MapCapability.NONE
    )
    capabilities: capabilities.RobotCapabilities | None = None
    renderer: MapRenderer | None = None
    geometry_store: GeometryStore | None = None
    grid_store: GridStore | None = None
    room_seg_store: RoomSegStore | None = None
    # ── Phase 3: data stores ──────────────────────────────────────────────────
    maintenance_store: MaintenanceStore | None = None
    mission_store: MissionStore | None = None
    mission_archive: MissionArchive | None = None
    last_error_code: int | None = None
    last_error_at: str | None = None
    last_error_zone: str | None = None
    blocking_manager: BlockingManager | None = None
    presence_manager: PresenceManager | None = None
    # ── Phase 4: cloud + dependent stores ────────────────────────────────────
    cloud_coordinator: IrobotCloudCoordinator | None = None
    umf_aligner: Any = None
    outline_store: OutlineStore | None = None
    trajectory_store: MissionTrajectoryStore | None = None
    freeze_snapshot_store: FreezeSnapshotStore | None = None
    dirt_threshold_manager: DirtThresholdManager | None = None
    robot_profile_store: RobotProfileStore | None = None
    mission_timer_store: MissionTimerStore | None = None



def _warm_tls_context() -> None:
    """Populate roombapy's cached TLS context, off the event loop.

    Called before the first `RoombaClient(...)`. `generate_tls_context()`
    is `@cache`d in the library, so this fills the cache once and every
    later construction is free -- which is what makes constructing the
    client in the loop safe rather than merely quiet.

    Failing here is not fatal: the constructor would then build the
    context itself and Home Assistant would log the blocking call again.
    That is a warning, not a broken robot, and raising during setup for
    it would be the worse outcome.
    """
    try:
        from roombapy.tls import generate_tls_context  # noqa: PLC0415

        generate_tls_context()
    except Exception:  # noqa: BLE001
        _LOGGER.debug(
            "roomba_plus: could not pre-build the TLS context; the client "
            "will build it on construction",
            exc_info=True,
        )

async def _async_connect_client(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> RoombaClient | None:
    """A client connected to the robot; None when it reported nothing.

    A PASSWORD THE ROBOT REJECTS IS REPLACED by the one the iRobot
    account names (4.9.2, local_password.py), and once more when that
    came from an older login and is rejected too. It is stored unless the
    robot rejects it: the old one is known to be wrong.

    Raises CannotConnect; its cause is a RoombaAuthError when the robot
    rejected the password."""
    def _client(password: str) -> RoombaClient:
        return RoombaClient(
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
    """Phase 1 — Migrate options, create the client, connect, register stop listener.

    Returns False when connection fails without raising.
    Raises ConfigEntryNotReady on persistent connectivity issues.
    Sets ctx.roomba and ctx.state.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry

    # Migrate options from data if this is a fresh entry
    if not config_entry.options:
        hass.config_entries.async_update_entry(
            config_entry,
            options={
                CONF_CONTINUOUS: config_entry.data.get(CONF_CONTINUOUS, DEFAULT_CONTINUOUS),
                CONF_DELAY: config_entry.data.get(CONF_DELAY, DEFAULT_DELAY),
            },
        )

    # ── Data migration: backfill discovered_zone_ids ───────────────────────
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

    # THE CONSTRUCTOR DOES DO I/O, contrary to what this comment said
    # when the executor call was removed in 4.2. `RoombaClient.__init__`
    # builds a TLS context, and `ssl.SSLContext.load_default_certs()`
    # reads the system trust store from disk. Home Assistant caught it
    # and said so:
    #
    #     Detected blocking call to load_default_certs ... inside the
    #     event loop by custom integration 'roomba_plus'
    #
    # roombapy's `generate_tls_context()` is `@cache`d, so the cost is
    # paid once per process -- but that once was landing in the loop, on
    # every fresh start. Warming the cache in the executor first leaves
    # the constructor with nothing left to read.
    await hass.async_add_executor_job(_warm_tls_context)
    # A connect attempt that does not complete must not keep holding the
    # robot's one local connection (#265); see `mqtt_session`.
    mqtt_session.ensure_installed()

    # Constructed directly after that: roombapy 2.x dropped
    # `RoombaFactory`, and with the context cached this is pure
    # attribute assignment.
    #
    # `continuous` AND `delay` ARE GONE from the library. 2.x keeps one
    # supervised connection and reconnects on its own -- the behaviour
    # `continuous: true` used to select, which is what the option's own
    # description already recommended. There is no polling mode left to
    # ask for, so passing the option would mean passing something
    # nothing reads.
    #
    # The option keys stay in the config entry rather than being
    # migrated away: a stored key that nothing reads is harmless, and
    # removing them would mean a migration whose only effect is to
    # delete two values. What they must NOT do is keep appearing in the
    # options flow as though they still decided something -- that is
    # handled where the flow is built.
    # SAID ONCE, TO THE PEOPLE IT ACTUALLY AFFECTS. The default was
    # always `true`, so this only fires for someone who deliberately
    # turned the persistent connection OFF -- and whose robot now keeps
    # one anyway. That is a silent behaviour change on a setting they
    # chose, which is worth a line in their log even though the new
    # behaviour is the one the option's own description recommended.
    if config_entry.options.get(CONF_CONTINUOUS) is False:
        _LOGGER.info(
            "Roomba+: this entry had the persistent connection turned off. "
            "roombapy 2.x has no polling mode -- the connection is now "
            "always kept open and reconnects on its own, and the option "
            "has been removed from the settings form"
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
    """Phase 2 — Detect map capability; load spatial stores.

    Populates: map_capability, renderer, geometry_store, grid_store, room_seg_store.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry
    state = ctx.state

    renderer: MapRenderer | None = None
    geometry_store: GeometryStore | None = None

    map_enabled = config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)
    # ONE PLACE DECIDES (4.7-4): the tier comes from capabilities.compute,
    # with the rule this phase applied until 4.7 -- persistent maps make
    # it SMART, a pose claim alone EPHEMERAL (v3.4.1: either signal enters,
    # @mdarocha's i3+ has pmaps and no cap.pose), the map option off NONE.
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
                # A robot's positions are in the pose frame, a mirror image
                # of the floor; the picture turns them back. 900-series
                # since 4.3.1 (two 980s); every Classic robot since 4.3.2.
                # The swap that makes the mirror is ours
                # (raw_pose_mm_to_map) and the same for every Classic
                # robot. Positions REQUESTED from a Smart Map robot are in
                # the cloud map's frame instead and are handed over
                # pre-mirrored (RoombaMapImage._handle_live_position,
                # 4.3.3); a Smart Map robot that publishes its own pose
                # has not been checked against its floor yet.
                mirror_x=map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART),
                # The turn the user chose (4.3.2): the map has no north.
                quarter_turns=quarter_turns(
                    config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
                ),
            ),
            geometry_store=geometry_store,
        )
    else:
        _LOGGER.debug(
            "Roomba+ map: NONE (cap.pose=%s, pmaps=%s, map_enabled=%s)",
            state.get("cap", {}).get("pose"), state.get("pmaps"), map_enabled,
        )

    # F9 — GridStore
    grid_store: GridStore | None = None
    if map_capability != MapCapability.NONE and map_enabled:
        grid_store = GridStore()
        # MIRRORED ON THE 900-SERIES ONLY. Their grid is filled from the
        # robot's own positions, the frame the cleaning path is mirrored
        # back from. A Smart Map robot that publishes no position fills
        # it from the cloud's coverage, in the cloud map's frame, which
        # was never mirrored: 4.3.2 mirrored it with the path, and
        # @frnchfrgg's coverage map came out flipped where 4.3.1 had it
        # right (4.3.3).
        grid_store.mirror_x = map_capability == MapCapability.EPHEMERAL
        grid_store.quarter_turns = quarter_turns(
            config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        await grid_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ GridStore: loaded %d cell(s) for %s",
            grid_store.cell_count, config_entry.data[CONF_BLID],
        )

    # ROOM-SEG — RoomSegStore (EPHEMERAL only)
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
                # missions_seen deliberately omitted: `ctx.mission_store`
                # is only populated later in setup (see _phase_history),
                # so it is None here and passing it would gate on a
                # count of zero and block this path forever.
                #
                # Harmless in practice -- this branch only runs for an
                # install that already has grid cells and no rooms yet,
                # i.e. one migrating from a version that predates room
                # segmentation. Such a grid is accumulated, not the
                # single-mission mask the gate exists to reject. The
                # live path in image.py, which runs after every mission,
                # does pass the count.
                # In the executor (4.5.0), like the one after each mission.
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

        # ROOM-SEG Stage 5 — late-attach to renderer.
        #
        # `renderer` is Optional: a robot with no map has none, and then
        # there is nothing to attach the store to.
        if renderer is not None:
            renderer._room_seg_store = room_seg_store

    ctx.map_capability = map_capability
    ctx.renderer = renderer
    ctx.geometry_store = geometry_store
    ctx.grid_store = grid_store
    ctx.room_seg_store = room_seg_store


async def _phase_data(ctx: _SetupContext) -> None:
    """Phase 3 — Load maintenance/mission stores, restore L3 state, create managers.

    Populates: maintenance_store, mission_store, mission_archive,
               last_error_code/at/zone, blocking_manager, presence_manager.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry

    maintenance_store = MaintenanceStore()
    await maintenance_store.async_load(hass, config_entry.entry_id)

    # F4d — detect bbrun.hr firmware reset
    _state_for_bbrun = roomba_reported_state(ctx.roomba)
    _current_hr = lifetime_hours(_state_for_bbrun)
    # The series' replacement intervals (4.3.2). A 980 may send its SKU
    # only later; the late-SKU callback in _phase_finalize sets them then.
    maintenance_store.profile_hours = maintenance_profile_hours(_state_for_bbrun.get("sku"))

    # v3.4.1 MAINTENANCE-COLD-START: field-confirmed (mdarocha, i3+, 412
    # missions / 294h prior runtime, no reset ever recorded in this
    # integration). filter_reset_hr/brush_reset_hr default to 0 for a
    # brand-new store — correct for a genuinely new robot (current_hr
    # also ≈0), but wrong for one with substantial pre-existing runtime:
    # hours_since_reset then comes out as the robot's ENTIRE prior
    # lifetime, immediately exceeding any sane threshold and clamping to
    # a confidently-displayed "0h remaining" — reading as "urgently
    # overdue" for maintenance that, for all this integration actually
    # knows, may have been done yesterday via the official app it has no
    # visibility into. On first-ever load with the robot already
    # reporting real hours, seed both baselines to "now" — assume
    # maintenance is current as of whenever this integration starts
    # watching, not as of hour zero.
    #
    # Gated on BOTH the dedicated *_baseline_seeded flag AND an empty
    # *_reset_history — the flag alone is not enough, since it defaults
    # to False for every install that predates v3.4.1 (the flag did not
    # exist before), which would otherwise overwrite an EXISTING user's
    # genuine, real reset_hr from a real past reset with today's
    # current_hr. reset_history is the authoritative "has a real reset
    # ever happened" signal; the flag exists only to stop this block
    # from re-seeding reset_hr to the latest current_hr on every single
    # restart once seeding has legitimately happened (auto-seeding
    # deliberately does not add a reset_history entry, to avoid
    # polluting the self-calibrating wear-rate learning with a
    # synthetic, non-user-confirmed event) — reset_history staying empty
    # forever after a pure auto-seed would otherwise look identical, on
    # every subsequent load, to "never seeded yet".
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
    # SIDE BRUSH AND BAG TOO, and the reason they were left out was
    # wrong.
    #
    # The store called these "cloud-only roles ... never auto-seeded (no
    # CONF_*_HOURS default exists to seed against)". Both defaults do
    # exist -- 150 h and 30 h -- and `threshold_hours()` already uses
    # them as the local fallback. The comment justified the omission
    # with a premise that was not true.
    #
    # WHAT IT COST: on a robot whose account does not serve parts, the
    # hydration leg never fires, so the baseline stays 0 for the life of
    # the install and `maintenance_due` reports the robot's ENTIRE
    # lifetime as overdue -- 2102 h on a 980 with 2252 h and a side
    # brush in good order (@azrael-129). There is no way out from inside
    # Home Assistant: no reset service for these two roles, and the
    # reset button is only created when the cloud serves the part.
    #
    # SAFE AGAINST THE CLOUD. `hydrate_from_cloud_parts()` writes
    # `reset_hr` from `count_used` unconditionally whenever the cloud
    # answers, so a local seed yields to cloud truth the moment there is
    # any -- exactly what filter and brush already rely on. It appends
    # nothing to `*_reset_history`, so the learned-lifespan median is
    # untouched.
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
    # Care reminders count from the setup that switched them on (4.3.2).
    if maintenance_store.seed_care(care_reminders_enabled(config_entry.options)):
        _seeded_this_load = True
    # The meter as last seen, for when the robot does not send it again
    # after this reconnect (4.5.4, MaintenanceStore.hours).
    if maintenance_store.note_hours(_current_hr):
        _seeded_this_load = True
    if _seeded_this_load:
        await maintenance_store.async_save(hass, config_entry.entry_id)

    if _current_hr > 0:
        from .repairs import async_check_bbrun_reset
        await async_check_bbrun_reset(hass, config_entry, maintenance_store, _current_hr)

    # TWO INTEGRATIONS, ONE SHARED LIBRARY. Checked at setup because
    # that is when the other one being present starts to matter, and
    # because the failure it causes -- an `ImportError` in the log --
    # says nothing about having two integrations for the same robots.
    with contextlib.suppress(Exception):
        from .repairs import async_check_core_roomba_conflict

        await async_check_core_roomba_conflict(hass)

    # Mission store
    mission_store = MissionStore()
    await mission_store.async_load(hass, config_entry.entry_id)

    robot_name = config_entry.title or "Roomba"
    config_entry.async_create_task(
        hass, mission_store.async_backfill_statistics(hass, config_entry.entry_id, robot_name), name='roomba_plus_statistics_backfill'
    )

    # Restore L3 last-error state from mission history
    last_error_code: int | None = None
    last_error_at: str | None = None
    last_error_zone: str | None = None
    _ERROR_RESULTS = frozenset({
        "error", "stuck", "stuck_and_resumed", "stuck_and_abandoned"
    })
    for _rec in reversed(mission_store.records):
        _res = _rec.result
        if _res in _ERROR_RESULTS and _rec.error_code:
            last_error_code = _rec.error_code
            last_error_at   = _rec.ended_at
            last_error_zone = next(iter(_rec.zones or []), None)
            break
        elif _res in MissionStore.STUCK_RESULTS:
            last_error_code = None
            last_error_at   = _rec.ended_at
            last_error_zone = next(iter(_rec.zones or []), None)
            break

    # MissionArchive (same cloud-credentials gate as coordinator)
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

    # BlockingManager
    blocking_manager: BlockingManager | None = None
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        blocking_manager = BlockingManager(hass, config_entry)
        _LOGGER.debug(
            "Roomba+ blocking manager active — sensors: %s",
            config_entry.options[CONF_BLOCKING_SENSORS],
        )

    # PresenceManager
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

    WHAT IS BUILT AT SETUP STAYS AS BUILT. With no cloud data at setup the
    entry gets the local zone select and its naming notice instead of the
    account's rooms; the login retry ten minutes later brings the data
    and changed none of that. @liblit restarted Home Assistant and was
    asked to name seven zones the account had long named -- the
    notice from a start whose first fetch had failed. One reload, on the
    first refresh that succeeds, sets the entry up as it would have been.

    THE LISTENER IS REMOVED ONCE, NOT TWICE (4.3.5). It removed itself
    when the cloud answered, and the reload's unload removed it again:
    the coordinator's removal is not idempotent, so the unload failed
    with `KeyError` and the entry was left half unloaded instead of set
    up again (the maintainer's 980, after discovery had answered 429).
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
    """Phase 4 — Create cloud coordinator; load all cloud-dependent stores.

    Populates: cloud_coordinator, umf_aligner, outline_store, trajectory_store,
               freeze_snapshot_store, dirt_threshold_manager, robot_profile_store,
               mission_timer_store.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry
    map_capability = ctx.map_capability

    irobot_username = config_entry.data.get(CONF_IROBOT_USERNAME)
    irobot_password = config_entry.data.get(CONF_IROBOT_PASSWORD)

    cloud_coordinator: IrobotCloudCoordinator | None = None
    if map_capability != MapCapability.NONE and irobot_username and irobot_password:
        has_pmaps = map_capability == MapCapability.SMART
        cloud_coordinator = IrobotCloudCoordinator(
            hass=hass,
            config_entry=config_entry,
            blid=config_entry.data[CONF_BLID],
            username=irobot_username,
            password=irobot_password,
            has_pmaps=has_pmaps,
            mission_store=ctx.mission_store,
            mission_archive=ctx.mission_archive,
        )
        cloud_coordinator.seed_pmap_id_from_local(ctx.state)
        _from_storage = await cloud_coordinator.async_load_stored_maps()
        try:
            await cloud_coordinator.async_config_entry_first_refresh()
            _LOGGER.info(
                "Roomba+ cloud: coordinator active for %s (%d pmap(s), mode=%s)",
                config_entry.data[CONF_BLID],
                len(cloud_coordinator.data.get("pmaps", [])),
                map_capability.value,
            )
            if cloud_coordinator.cloud_missions and ctx.mission_store is not None:
                # A mission that ended before a restart and the cloud's
                # numbers for it after: its second verdict comes here.
                _bf = backfill_and_reassess(
                    hass, config_entry, ctx.mission_store,
                    cloud_coordinator.cloud_missions,
                )
                # And the missions that were never recorded here (4.2.13).
                _adopted = ctx.mission_store.adopt_missing_from_cloud(
                    cloud_coordinator.cloud_missions,
                    since_ts=entry_created_ts(config_entry),
                )
                # The cloud's rooms into the stored field (4.2.14).
                _names = region_names_across_maps(cloud_coordinator)
                _rooms = ctx.mission_store.store_rooms_from_timelines(
                    _names, cloud_coordinator.regions_by_pmap,
                )
                if _bf.corrected or _bf.enriched or _adopted or _rooms:
                    await ctx.mission_store.async_save(hass, config_entry.entry_id)
                # Room times from the timelines are learned on the first
                # cloud refresh after setup, once the robot profile store
                # exists (callbacks.learn_room_times_from_store).

                if ctx.grid_store is not None:
                    centroids = cloud_coordinator.observed_zone_centroids
                    if centroids:
                        seeded = ctx.grid_store.seed_from_observed_zones(centroids)
                        if seeded:
                            await ctx.grid_store.async_save(hass, config_entry.entry_id)
                            _LOGGER.debug(
                                "Roomba+: seeded %d GridStore cell(s) from UMF "
                                "observed_zones for %s",
                                seeded, config_entry.data[CONF_BLID],
                            )

            # Adopt iRobot's own consumable counters as the maintenance
            # baseline. This runs AFTER the cold-start seed in _phase_data(),
            # and is meant to: that seed can only assume every part is fresh
            # as of install time, which is wrong for any robot that saw
            # service before this integration existed. Hydration replaces
            # the assumption with the real per-part usage iRobot's own app
            # recorded, so a migrating user starts out correct instead of
            # drifting for a full replacement cycle.
            if ctx.maintenance_store is not None:
                _parts = cloud_coordinator.parts
                _hr = lifetime_hours(ctx.state)
                if _parts and ctx.maintenance_store.hydrate_from_cloud_parts(
                    _parts, _hr
                ):
                    await ctx.maintenance_store.async_save(
                        hass, config_entry.entry_id
                    )
        except exceptions.ConfigEntryAuthFailed:
            # THE ROBOT IS LOCAL, THE ACCOUNT IS AN EXTRA (4.9.2). Until
            # then this stopped the whole entry: a changed iRobot password
            # took away a robot that answered on the network. Home
            # Assistant asks for the new credentials all the same; they
            # reload the entry. A locked account comes below instead.
            robot_logger(_LOGGER, config_entry).warning(
                "Roomba+ cloud: iRobot rejected the credentials for %s — "
                "Home Assistant asks for new ones. Local operation "
                "continues%s",
                config_entry.data[CONF_BLID],
                _stored_rooms_note(cloud_coordinator),
            )
            config_entry.async_start_reauth(hass)
            if not _from_storage:
                _reload_once_the_cloud_answers(hass, config_entry, cloud_coordinator)
        except Exception as exc:  # noqa: BLE001
            # THE REASON, NOT JUST THE FACT.
            #
            # This caught every exception and logged a sentence without
            # one, so two separate incidents of a failed startup fetch
            # have now been argued about without anybody knowing what
            # actually failed. A rate limit, a DNS failure during boot
            # and a rejected credential all produced the same line.
            #
            # @ScenicSystemsLLC lost the room list on all three of his
            # robots at once and could not start a room clean until he
            # reloaded each entry by hand. Whether that was the cloud
            # refusing three near-simultaneous logins or something else
            # entirely is exactly what this line was throwing away.
            #
            # AND "UNTIL RETRY" WAS MISLEADING. The cloud coordinator
            # polls every 24 hours, so the retry it promised was a day
            # away -- he rechecked after ten minutes and reasonably
            # concluded it never retried at all.
            #
            # THE CAUSE, where Home Assistant raises its own error around
            # it: that one is empty on 2025.5.
            cause = exc.__cause__ or exc
            retry = cloud_coordinator.update_interval
            _LOGGER.warning(
                "Roomba+ cloud: initial fetch failed for %s: %s: %s — "
                "local operation continues%s. Next attempt in %d minutes",
                config_entry.data[CONF_BLID],
                type(cause).__name__,
                cause,
                _stored_rooms_note(cloud_coordinator),
                retry.total_seconds() // 60 if retry else 0,
            )
            _LOGGER.debug(
                "Roomba+ cloud: initial fetch traceback for %s",
                config_entry.data[CONF_BLID],
                exc_info=True,
            )
            if not _from_storage:
                _reload_once_the_cloud_answers(hass, config_entry, cloud_coordinator)
    elif not irobot_username or not irobot_password:
        # No account any more: what it said about the home goes too.
        await cloud_map_store.async_remove(hass, config_entry.entry_id)

    # OutlineStore (EPHEMERAL + map enabled)
    outline_store: OutlineStore | None = None
    if (map_capability == MapCapability.EPHEMERAL
            and config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)):
        outline_store = OutlineStore()
        await outline_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ OutlineStore: loaded %d points for %s",
            outline_store.contour_point_count, config_entry.data[CONF_BLID],
        )

    # v3.2.1 — MissionTrajectoryStore (EPHEMERAL + map enabled, same gate
    # as OutlineStore): bounded last-N-missions raw pose history. Data-
    # collection scaffolding, see mission_trajectory_store.py docstring.
    trajectory_store: MissionTrajectoryStore | None = None
    if (map_capability == MapCapability.EPHEMERAL
            and config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)):
        trajectory_store = MissionTrajectoryStore()
        await trajectory_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ MissionTrajectoryStore: loaded %d mission(s) for %s",
            trajectory_store.mission_count, config_entry.data[CONF_BLID],
        )

    # v3.2.1 — FreezeSnapshotStore (EPHEMERAL + map enabled, same gate):
    # periodic immutable RoomSeg+Outline backup, insurance against the
    # firmware pose-cutoff risk. See freeze_snapshot_store.py docstring.
    freeze_snapshot_store: FreezeSnapshotStore | None = None
    if (map_capability == MapCapability.EPHEMERAL
            and config_entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)):
        freeze_snapshot_store = FreezeSnapshotStore()
        await freeze_snapshot_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ FreezeSnapshotStore: loaded snapshot from %s for %s",
            freeze_snapshot_store.snapshotted_at or "(none yet)",
            config_entry.data[CONF_BLID],
        )

    # DirtThresholdManager (SMART + cloud + demand enabled)
    dirt_threshold_manager: DirtThresholdManager | None = None
    if (map_capability == MapCapability.SMART
            and cloud_coordinator is not None
            and config_entry.options.get(CONF_DEMAND_CLEANING_ENABLED, False)):
        dirt_threshold_manager = DirtThresholdManager(hass, config_entry)
        await dirt_threshold_manager.async_load(config_entry.entry_id)
        _LOGGER.debug(
            "Roomba+ DirtThresholdManager: active for %s", config_entry.data[CONF_BLID]
        )

    # RobotProfileStore (all tiers)
    robot_profile_store = RobotProfileStore()
    await robot_profile_store.async_load(hass, config_entry.entry_id)
    _LOGGER.debug("RobotProfileStore: loaded for %s", config_entry.data[CONF_BLID])

    # ROOM TIMES FROM THE CLOUD'S ROOM EVENTS (4.2.15), for the history
    # already stored -- the next cloud refresh may be a mission away.
    if cloud_coordinator is not None and ctx.mission_store is not None:
        _learned, _added = learn_into(
            ctx.mission_store,
            robot_profile_store,
            region_names_across_maps(cloud_coordinator),
            cloud_coordinator.regions_by_pmap,
            robot_default_mode(ctx.state if isinstance(ctx.state, dict) else {}),
        )
        if _learned or _added:
            # ONE SAVE for the figures and the missions they came from.
            await robot_profile_store.async_save(hass, config_entry.entry_id)

    # L5-ARC/L3-ARC archive seeding
    if ctx.mission_archive is not None and ctx.mission_archive.initial_load_done:
        try:
            await _async_seed_l5_from_archive(
                hass, config_entry.entry_id, ctx.mission_archive, robot_profile_store,
                cloud_coordinator,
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

    # MissionTimerStore (SMART + cloud only)
    mission_timer_store: MissionTimerStore | None = None
    if map_capability == MapCapability.SMART and cloud_coordinator is not None:
        mission_timer_store = MissionTimerStore()
        await mission_timer_store.async_load(hass, config_entry.entry_id)
        _LOGGER.debug("MissionTimerStore: loaded for %s", config_entry.data[CONF_BLID])

    # UMF spatial fusion aligner
    umf_aligner: Any = None
    if cloud_coordinator is not None and ctx.geometry_store is not None:
        _points2d    = cloud_coordinator.umf_data.get("points2d")
        _umf_regions = cloud_coordinator.umf_data.get("regions") or []
        _regions     = _umf_regions or cloud_coordinator.regions
        if not _points2d:
            _LOGGER.debug(
                "Roomba+ UmfAligner: skipped for %s — no points2d in UMF data "
                "(umf_data keys: %s). rooms_map will show fallback until UMF "
                "geometry is available from the cloud.",
                config_entry.data[CONF_BLID],
                list(cloud_coordinator.umf_data.keys()),
            )
        elif not _regions:
            _LOGGER.debug(
                "Roomba+ UmfAligner: skipped for %s — no regions from cloud coordinator.",
                config_entry.data[CONF_BLID],
            )
        else:
            from .umf_aligner import aligner_from_umf
            # The door width the user set (4.5.0) bounds the door gaps the
            # alignment matches. One builder for setup, rebuild and
            # bootstrap (4.5.4): see aligner_from_umf().
            _aligner = aligner_from_umf(
                cloud_coordinator.umf_data,
                cloud_coordinator.regions,
                ctx.geometry_store,
                door_mm=door_width_mm(config_entry.options),
            )
            assert _aligner is not None  # noqa: S101 -- inputs checked above
            _conf = await async_align(hass, _aligner, cloud_coordinator)
            umf_aligner = _aligner
            _LOGGER.info(
                "Roomba+ UmfAligner: confidence=%.2f aligned=%s for %s",
                _conf, _aligner.aligned, config_entry.data[CONF_BLID],
            )

    ctx.cloud_coordinator = cloud_coordinator
    ctx.umf_aligner = umf_aligner
    ctx.outline_store = outline_store
    ctx.trajectory_store = trajectory_store
    ctx.freeze_snapshot_store = freeze_snapshot_store
    ctx.dirt_threshold_manager = dirt_threshold_manager
    ctx.robot_profile_store = robot_profile_store
    ctx.mission_timer_store = mission_timer_store


def _build_runtime_data(ctx: _SetupContext) -> RoombaData:
    """Assemble RoombaData from the fully populated _SetupContext."""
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
            ctx.state.get("sku"),
            battery_type=ctx.state.get("batteryType"),
        ),
        robot_profile_store=ctx.robot_profile_store,
        mission_timer_store=ctx.mission_timer_store,
        mission_archive=ctx.mission_archive,
        hass_ref=ctx.hass,
    )


async def _phase_finalize(ctx: _SetupContext) -> None:
    """Phase 5 — Background tasks, platform setup, REST views, services, MQTT callbacks.

    Called after config_entry.runtime_data is set so platform entities can
    access it during setup.
    """
    hass = ctx.hass
    config_entry = ctx.config_entry
    roomba = ctx.roomba
    cloud_coordinator = ctx.cloud_coordinator

    # v3.5.0 Repairs redesign bug-hunt fix — clean up any Repair Issues left
    # permanently stuck from a pre-v3.5.0 install (see
    # async_cleanup_removed_repairs's docstring for the full rationale).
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

    # ARC1 — one-time paginated back-fill as background task
    # Only with a login: without one the first page would fail and the
    # back-fill end there. It stays pending and runs on the next start.
    if (ctx.mission_archive is not None
            and cloud_coordinator is not None
            and cloud_coordinator.logged_in
            and ctx.mission_archive.needs_cloud_load):
        config_entry.async_create_task(
            hass, ctx.mission_archive.async_initial_load(cloud_coordinator.api, config_entry.data[CONF_BLID], hass, config_entry.entry_id), name=f'roomba_plus_arc1_initial_load_{config_entry.entry_id}'
        )

    # B9 — late SKU resolve (980 may not send sku in first MQTT dump)
    if config_entry.runtime_data.robot_profile is None:
        def _set_robot_profile_on_sku(json_data: dict[str, Any]) -> None:
            if config_entry.runtime_data.robot_profile is not None:
                return
            reported = json_data.get("state", {}).get("reported", {})
            sku = reported.get("sku")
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

    # Platform setup
    platforms = list(LOCAL_PLATFORMS)
    if ctx.map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
        if Platform.IMAGE not in platforms:
            platforms.append(Platform.IMAGE)
    if ctx.map_capability == MapCapability.SMART:
        from .const import CLOUD_PLATFORMS
        platforms.extend(p for p in CLOUD_PLATFORMS if p not in platforms)
    platforms.extend(p for p in _optional_platforms(config_entry) if p not in platforms)
    _remove_switched_off_optional_entities(hass, config_entry)

    # v3.2.1 — MQTT-watchdog stamp callback MUST be registered before the
    # platforms: entities register their on_message callbacks during setup,
    # and roombapy calls callbacks in registration order.  Registering this
    # first guarantees last_mqtt_message_ts is fresh before RoombaMqttStale
    # (or any other entity) evaluates the message that ended a silence.
    from .callbacks import make_mqtt_stamp_callback
    roomba.register_on_message_callback(make_mqtt_stamp_callback(config_entry))
    # Capabilities follow the messages (4.7-4), before any entity reads them.
    roomba.register_on_message_callback(capabilities.make_classic_listener(config_entry, hass))
    # "Running" while the battery charges (4.6.0, command_watch.py).
    from .command_watch import make_classic_state_callback
    roomba.register_on_message_callback(make_classic_state_callback(hass, config_entry))

    # LIVE STATE FOLLOWS THE LOCAL CONNECTION (@mdarocha). Started before
    # the platforms so the availability registry exists when the first
    # live entity is added; stopped on unload so a reload does not leave a
    # timer or a stale "unavailable" behind for the next setup.
    from .availability import LocalAvailabilityWatcher
    _watcher = LocalAvailabilityWatcher(hass, roomba, config_entry.data[CONF_BLID])
    _watcher.start()
    config_entry.async_on_unload(_watcher.stop)
    # And a password the robot rejects while running (4.9.2).
    local_password.async_watch(hass, config_entry, roomba)

    # LIVE POSITION FOR ROBOTS THAT DO NOT PUBLISH ONE (4.3). Created
    # before the platforms so the map image and the tracker find it when
    # they are added; started after them so the first position of a
    # mission already running has somewhere to go.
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

    # THE OBSTACLE REVIEW (4.7.0b15, #271): fetched after each mission
    # when its option is on and the account is there to ask. Before the
    # platforms, so the sensor finds it.

    if obstacle_review_enabled(config_entry) and config_entry.runtime_data.has_cloud:
        _obstacle_review = ObstacleReviewChecker(hass, config_entry)
        config_entry.runtime_data.obstacle_review = _obstacle_review
        _obstacle_review.start()
        config_entry.async_on_unload(_obstacle_review.stop)

    config_entry.runtime_data.loaded_platforms = list(platforms)
    await async_setup_care_guides(hass)
    await _async_setup_map_fonts(hass)
    _path_turn = getattr(config_entry.runtime_data, "path_turn", None)
    if _live_position is not None and isinstance(_path_turn, PathTurnLearner):
        # The turns this robot's path showed per map (4.5.0b3), before
        # the map entity draws the first requested position.
        await _path_turn.async_load(hass, config_entry.entry_id)
    _attach_maintenance(hass, config_entry)
    # ONE MISSIONFLOW PER ENTRY (4.9-1), made before anything listens to
    # it: the map subscribes while its platform is set up, the cloud
    # catch-up below. The mission callback that feeds it hears each
    # message before the platforms' entities do, so the map reads a
    # message only after MissionFlow has decided what it means.
    config_entry.runtime_data.mission_flow = MissionFlow()
    # A mission Home Assistant restarted in carries on (4.9-1).
    await config_entry.runtime_data.mission_flow.async_load(hass, config_entry)
    _mission_cb = make_mission_callback(hass, config_entry)
    roomba.register_on_message_callback(_mission_cb)
    await hass.config_entries.async_forward_entry_setups(config_entry, platforms)
    _start_maintenance(config_entry)

    if _live_position is not None:
        _live_position.start()

    # REST API views (registered once per HA instance)
    _async_register_views(hass)

    # THE PARTS CATALOGUE, for the guide link on each consumable (I4).
    # In the background: a slow or failed read costs the links only.
    config_entry.async_create_background_task(
        hass,
        _load_parts_catalogue(
            hass, config_entry.runtime_data,
            roomba_reported_state(roomba).get("sku"),
        ),
        name=f"roomba_plus_parts_catalogue_{config_entry.entry_id}",
    )

    # F22a — check for cloud-detected obstacle zones
    if cloud_coordinator is not None and ctx.grid_store is not None:
        from .repairs import async_check_observed_zones
        config_entry.async_create_task(
            hass, async_check_observed_zones(hass, config_entry), name=f'roomba_plus_observed_zones_check_{config_entry.entry_id}'
        )

    async_watch_for_a_map(hass, config_entry, roomba)

    # MQTT callbacks
    if ctx.map_capability == MapCapability.SMART:
        roomba.register_on_message_callback(
            make_map_updating_callback(hass, config_entry)
        )
        roomba.register_on_message_callback(
            make_refused_room_clean_callback(hass, config_entry)
        )
        # What a start restored or fetched; later ones follow a refresh.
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

    # A MISSION KEPT BEFORE THE RESTART, against the state the robot sent
    # when it connected (review of 4.9.0b5, S1). Last, once the cloud
    # catch-up and the recheck listen, and once Home Assistant has
    # started: the automations on its events listen only then (fixes
    # review, C1).
    @callback
    def _resume_kept_mission(_hass: HomeAssistant) -> None:
        _mission_cb.resume_from_cached_state()

    config_entry.async_on_unload(async_at_started(hass, _resume_kept_mission))

    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_reload_on_options_change)
    )


async def _async_setup_map_fonts(hass: HomeAssistant) -> None:
    """The fonts the maps fall back on for characters DejaVu Sans lacks
    -- Japanese, Chinese, Korean room names (4.5.0, @kyoheimukaida): the
    files in `<config>/roomba_plus/fonts/`, then the system's CJK fonts.
    Once per start; a font added later needs a restart."""
    if hass.data.get("_roomba_plus_map_fonts"):
        return
    hass.data["_roomba_plus_map_fonts"] = True
    try:
        paths = await hass.async_add_executor_job(
            find_fallback_fonts, Path(hass.config.path("roomba_plus", "fonts")),
        )
    except Exception:  # noqa: BLE001 -- fonts only draw labels; never stop the setup
        _LOGGER.debug("Roomba+: no fallback fonts read", exc_info=True)
        return
    set_fallback_fonts(paths)


def _attach_maintenance(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """The maintenance entries, before the platforms read them (4.5.0).

    Computed once here without side effects, so every entity starts
    with them; `_start_maintenance` then keeps them current."""
    data = config_entry.runtime_data
    if data.maintenance_store is None:
        return
    tracker = MaintenanceTracker(hass, config_entry)
    try:
        tracker.prime_items_now()
    except Exception:  # noqa: BLE001 -- the entries fill on the first refresh
        _LOGGER.debug("Roomba+: maintenance entries not ready at setup", exc_info=True)
    data.maintenance = tracker


def _start_maintenance(config_entry: RoombaConfigEntry) -> None:
    tracker = getattr(config_entry.runtime_data, "maintenance", None)
    if tracker is None:
        return
    from .repairs import async_remove_maintenance_due_issue  # noqa: PLC0415

    async_remove_maintenance_due_issue(tracker.hass, config_entry)
    tracker.async_start()
    config_entry.async_on_unload(tracker.async_stop)


def _optional_platforms(config_entry: RoombaConfigEntry) -> list[Platform]:
    """The platforms the user has asked for, calendar and to-do list.

    Renamed from `_calendar_platform_if_enabled` when the second one
    arrived: a name that promises one thing and returns two is how a
    caller ends up adding only half of them.
    """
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
    # The maintenance calendar (4.5.0) shares the platform.
    if config_entry.options.get(
        CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
    ) or config_entry.options.get(CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR):
        platforms.append(Platform.CALENDAR)
    # THE SAME GATE FOR THE MAINTENANCE LIST, and for the same reason a
    # todo list takes a place in Home Assistant's navigation. That is the
    # user's space; an integration should be asked into it.
    if config_entry.options.get(
        CONF_ENABLE_MAINTENANCE_LIST, DEFAULT_ENABLE_MAINTENANCE_LIST
    ):
        platforms.append(Platform.TODO)
    return platforms


def _platforms_to_unload(
    config_entry: RoombaConfigEntry, from_options: list[Platform]
) -> list[Platform]:
    """The platforms setup actually forwarded, if it recorded them.

    NOT THE LIST THE OPTIONS GIVE NOW. An option saved since the last
    setup changes that list: switching the maintenance list on added
    Platform.TODO, the reload then unloaded a platform that had never
    been loaded, and Home Assistant refused the whole unload with
    "Config entry was never loaded!" -- the entry stuck, the list never
    appeared, and only a restart helped (@ScenicSystemsLLC, 4.2.17).
    `from_options` is the fallback for an entry set up before this was
    recorded."""
    loaded = getattr(getattr(config_entry, "runtime_data", None), "loaded_platforms", None)
    if isinstance(loaded, list) and loaded:
        return list(loaded)
    return from_options


def _remove_switched_off_optional_entities(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """Explicit entity-registry cleanup for the optional platforms that
    are switched off: the calendar (CONF_ENABLE_SCHEDULE_CALENDAR) and
    the maintenance to-do list (CONF_ENABLE_MAINTENANCE_LIST).

    Unloading a platform (because it's no longer in the platforms list)
    only stops the entity from being live -- it does NOT remove the
    entity registry's own record, which would otherwise linger forever
    as "unavailable" (never re-created, since setup no longer forwards
    this platform for this entry). Idempotent and safe to call on every
    setup and unload -- a no-op if there's nothing to remove.

    THE TO-DO LIST WAS MISSING HERE. It became opt-in in 4.0.0a30, and
    every Classic list from before stayed behind as an "unavailable",
    "restored" entity -- @ScenicSystemsLLC's two untouched robots still
    had one, the re-added third had none, which read like the re-add had
    lost it. Called at setup too, so those left-overs go on the next
    start rather than on some future unload."""
    from homeassistant.helpers import entity_registry as er

    switched_off: set[str] = set()
    # Calendars by unique id (4.5.0): two share the platform, each on its
    # own option.
    calendar_suffixes: list[str] = []
    if not config_entry.options.get(CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR):
        calendar_suffixes += ["_schedule", "_prime_schedule"]
    if not config_entry.options.get(CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR):
        calendar_suffixes.append("_maintenance")
    if not config_entry.options.get(CONF_ENABLE_MAINTENANCE_LIST, DEFAULT_ENABLE_MAINTENANCE_LIST):
        switched_off.add("todo")
    # Care reminders (4.3.2) are entities on platforms that stay: matched
    # by unique-id suffix rather than by domain.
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


#: Config entries only — no YAML. Required by Home Assistant as soon as an
#: integration defines `async_setup`.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the service actions once, for the whole run.

    QUALITY SCALE, action-setup. They used to be registered when an entry
    loaded and removed when the last one unloaded, so an automation using
    one could not be validated while the integration was down. A call for
    a robot whose entry is not loaded is refused in service_guard.py,
    with a translated message, before any handler runs.
    """
    # The last log lines for the diagnostics download (4.9.2). First, so
    # that whatever goes wrong from here on is in it.
    log_ring.async_install()
    async_register_services(hass)
    # The shipped blueprints, copied once, never overwritten (4.6.0, B18).
    # In the background: a slow disk must not hold up the start, and the
    # installer catches what it can expect itself.
    hass.async_create_background_task(
        async_install_blueprints(hass), name="roomba_plus_install_blueprints",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> bool:
    """Set up Roomba+ from a config entry.

    SETUP-SPLIT Teil A (v3.0.0) — pure orchestrator: delegates all work to
    named phase functions that each populate a shared _SetupContext.

    NEW (V4/Prime): CLOUD_ONLY entries take an entirely separate path
    (_async_setup_entry_prime()), not the phase pipeline below -- see
    ROOMBA_PLUS_VERSION_PLAN_v4_onwards.md for why (the phase functions
    have deep assumptions about a real, disconnectable local roomba
    object at many points beyond just RoombaData).

    Phase summary (LOCAL_PUSH only):
        1. _phase_connect    — options migration, Roomba creation, MQTT connection
        2. _phase_spatial    — map capability detection, spatial stores
        3. _phase_data       — mission/maintenance stores, L3 state, managers
        4. _phase_cloud      — cloud coordinator, UMF aligner, cloud-dependent stores
        5. _build_runtime_data — assemble and assign RoombaData
        6. _phase_finalize   — background tasks, platforms, REST views, callbacks
    """
    # THE LIBRARY, BEFORE ANYTHING ELSE.
    #
    # Without this the integration simply fails to load and Home
    # Assistant shows a setup error whose cause lives in a traceback.
    # @bandit254 spent three version downgrades on that, and the
    # versions were identical.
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
    # Events already fired stay fired over a restart (@liblit).
    from .repairs import async_load_event_latches  # noqa: PLC0415

    await async_load_event_latches(hass, config_entry.entry_id)

    # HOW A MISSION ENDED, as a type (4.6.0): both generations fire the
    # mission-completed event this listens to; one place, before the paths
    # part, so neither can miss it.
    async_setup_mission_result(hass, config_entry)
    # A pause that lasts sends the robot home, when set (4.6.0, B15).
    async_setup_pause_timeout(hass, config_entry)

    if _connection_type(config_entry) == ConnectionType.CLOUD_ONLY:
        return await _async_setup_entry_prime(hass, config_entry)

    # Moved to the local connection: the advice to move is done with.
    from .repairs import async_clear_classic_on_cloud  # noqa: PLC0415

    async_clear_classic_on_cloud(hass, config_entry.entry_id)

    ctx = _SetupContext(hass=hass, config_entry=config_entry)

    if not await _phase_connect(ctx):
        return False
    # A silent Clean Base is still one (#285 follow-up), before the
    # first reading of the dock.
    await capabilities.async_recall_clean_base(hass, config_entry.entry_id, ctx.state)

    await _phase_spatial(ctx)
    await _phase_data(ctx)
    await _phase_cloud(ctx)

    config_entry.runtime_data = _build_runtime_data(ctx)
    # What the battery clock learned of this robot before (4.9.0rc4).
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
    """Copy the switches that became reload triggers in 4.5.0 into `.data`.

    `_async_reload_on_options_change` compares `.data` with `.options`.
    An entry from before 4.5.0 with presence scheduling or demand
    cleaning already on has the key in `.options` only, so the first
    options write of ANY kind -- including the zone ids the room select
    saves during a mission -- read as a change and reloaded the entry
    mid-mission, losing its path (review, 4.5.0). Done here, before the
    update listener exists, so the write itself reloads nothing.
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
    """Asks for a report about a robot whose SKU we do not recognise --
    once setup has actually succeeded.

    DELIBERATELY HERE AND NOT IN THE CONFIG FLOW. At discovery time all
    that exists is an SKU string. By this point the account-based setup
    has worked, so a diagnostics download exists.

    IT DOES NOT PROVE THE ROBOT IS PRIME. This said it did. A Classic
    robot whose SKU the table lacks takes the same path and is set up
    cloud-only: the Combo j7+/j9+, the 600 series and the j8+ all did
    (4.5.4, j855020). So the message says it works over the cloud, and
    how a Classic robot gets its local connection back.

    That changes what the report is worth. A diagnostics download now
    exists and contains the capability flags, the dock capability flags
    and the shadow structure -- which is what actually makes a new model
    interesting. Every capability gap this project has found so far came
    from exactly that data, and each one surfaced only because a tester
    pasted raw output nobody had thought to ask for.

    Asking at the earlier moment would also have asked more people: an
    unrecognised SKU at discovery is sometimes just a Classic robot the
    table missed. Asking here means only genuinely new Prime models
    generate a request.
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
    """A prefilled GitHub issue for an unrecognised SKU.

    Prefilled because "please open an issue" is a request most people
    decline, and those who accept still have to work out what to
    include -- so the reports that do arrive usually omit the one field
    that matters.

    The SKU identifies a product model, not a person or a household, so
    nothing here needs redacting. The BLID is deliberately absent: it
    identifies one specific robot, contributes nothing to classifying a
    model, and belongs to the user rather than in a public issue.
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
    """Fetches the robot's own per-room and whole-mission estimates.

    Two things read them. The schedule calendar gives every occurrence a
    flat hour because a schedule says when it starts and never how long
    it takes -- a tester watched a scheduled mission finish in minutes
    while the entity stayed "On" for the rest of the hour. And
    `mission_progress` computes a percentage from elapsed time against
    per-room estimates, which on Prime it has never had.

    ONCE AT SETUP. These are predictions from the robot's own cleaning
    history; they shift over weeks. A request per refresh would be a
    cloud call for something that barely moves.

    Failures are swallowed. Both callers already work without estimates,
    just less well, and a setup that failed over a prediction would be a
    poor trade.
    """
    from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

    rest = prime_rest(config_entry.runtime_data) if config_entry.runtime_data else None
    if rest is None:
        return
    try:
        raw = await rest.get_time_estimates()
        record_success("time estimates")
        config_entry.runtime_data.prime_time_estimates = TimeEstimates.from_json(raw)

        # REMEMBER THEM. This response is fetched once and held in
        # memory; nothing survived a restart or a day where the cloud
        # returned less than it had before.
        # LATE: no cycle since 4.6.13 (see scripts/check_late_imports.py);
        # the sensor helpers are loaded when this runs, not at import.
        from .sensor_rooms import (  # noqa: PLC0415
            remember_confident_estimates,
        )

        _stored = remember_confident_estimates(config_entry)
        if _stored:
            _LOGGER.debug(
                "Prime time estimates: remembered %d confident estimate(s) "
                "for use when the cloud offers none", _stored,
            )
    except Exception:  # noqa: BLE001
        record_failure("time estimates", "reading per-room estimates")
        _LOGGER.debug(
            "roomba_plus: no time estimates for this robot -- the calendar keeps "
            "its flat one-hour window and mission progress stays unavailable, "
            "which is where both were before", exc_info=True,
        )


#: At most one automatic reload per entry for a changed topic prefix in
#: this window (the maintainer's condition on roombapy-prime#101). Logins
#: renew about once an hour, so a second signal within it would come
#: from login data that changes back and forth, not from a second move,
#: and another reload would only follow it.
PRIME_PREFIX_RELOAD_INTERVAL_SEC = 4 * 3600

#: hass.data key: entry_id -> time.monotonic() of the last automatic
#: prefix reload. In hass.data because it has to outlive the entry's own
#: unload/reload (runtime_data and the closures below do not). A restart
#: clears it, and a restart builds the robot from a fresh login anyway.
_PRIME_PREFIX_RELOADS = "_roomba_plus_prime_prefix_reloads"


@callback
def _reload_on_prime_prefix_change(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, robot: Any,
) -> None:
    """Rebuild once when roombapy-prime (0.9.2) signals a prefix change.

    A change noticed during setup waits for LOADED; renewal only schedules
    recovery, never awaits unload from its own task. At most one such
    reload per entry in PRIME_PREFIX_RELOAD_INTERVAL_SEC. No command is
    sent or replayed.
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
        # HA starts reload tasks eagerly. Leave authentication's callback
        # first, rather than unloading its task from inside itself.
        handle = hass.loop.call_soon(_schedule_reload)
        config_entry.async_on_unload(handle.cancel)

    config_entry.async_on_unload(functools.partial(register, None))
    config_entry.async_on_unload(config_entry.async_on_state_change(_on_change))
    register(_on_change)  # Replays a signal raised before setup finished.


async def _async_setup_entry_prime(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> bool:
    """Set up a CLOUD_ONLY (Prime) entry, in phases like the Classic setup.

        1. _prime_phase_connect   -- the account's login, the robot, the
                                     mission and status coordinators
        2. _prime_phase_cloud     -- schedules, parts, household, serial
        3. _prime_phase_data      -- blocking manager and the stores
        4. _build_prime_runtime_data
        5. _prime_phase_finalize  -- capabilities, restored state,
                                     listeners, platforms, first sync

    THE LOGIN BELONGS TO THE ACCOUNT (4.3): cloud_account.async_acquire()
    hands out the one every entry on the same account shares, or the one
    the config flow has just made for this entry. See the comment at the
    login in _prime_phase_connect.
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
    """What the Prime setup phases hand on, as _SetupContext for Classic.

    A field without a default is set by its phase before any later phase
    reads it."""

    hass: HomeAssistant
    config_entry: RoombaConfigEntry
    # ── Phase 1: connection ───────────────────────────────────────────────────
    blid: str = ""
    username: str = ""
    prime_robot: Any = None
    prime_rest: Any = None
    coordinator: PrimeCoordinator = dataclasses.field(init=False)
    status_coordinator: PrimeStatusCoordinator = dataclasses.field(init=False)
    # ── Phase 2: cloud ────────────────────────────────────────────────────────
    schedule_coordinator: PrimeScheduleCoordinator = dataclasses.field(init=False)
    parts_coordinator: PrimePartsCoordinator = dataclasses.field(init=False)
    household_id: str | None = None
    serial_info: Any = None
    # ── Phase 3: data ─────────────────────────────────────────────────────────
    blocking_manager: BlockingManager | None = None
    maintenance_store: MaintenanceStore = dataclasses.field(init=False)
    favorites: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    profile_store: RobotProfileStore = dataclasses.field(init=False)
    timer_store: MissionTimerStore = dataclasses.field(init=False)
    mission_store: MissionStore = dataclasses.field(init=False)


async def _prime_phase_connect(ctx: _PrimeSetupContext) -> None:
    """Log in through the account and start the two push coordinators."""
    hass, config_entry = ctx.hass, ctx.config_entry
    blid = config_entry.data[CONF_BLID]
    username = config_entry.data[CONF_IROBOT_USERNAME]
    password = config_entry.data[CONF_IROBOT_PASSWORD]
    # ONE LOGIN PER ACCOUNT (4.3), NOT PER ENTRY.
    #
    # Until 4.2 each entry ran the full Gigya + iRobot chain on its own,
    # and a Home Assistant restart fired them within a second of each
    # other. The only thing shared was a single-use bridge from the
    # config flow to the robot just added. @jpatchMC's account locked
    # when he added a second Combo 105 (the cause there was a retry loop
    # in the live map, fixed in roombapy-prime 0.3.3, but the reloads
    # that followed were logins too).
    #
    # Now the entries of one account share one login: the first entry to
    # start logs in, the others wait for it and take it, and a login the
    # config flow has just made is taken by the entry it created. A
    # failed login answers the others for half a minute instead of each
    # trying again -- against a locked account, every attempt extends
    # the lock. See cloud_account.py.
    #
    # PRIME RENEWS THROUGH THE ACCOUNT TOO (4.3.0b6, roombapy-prime
    # 0.5.0b2). Until b5 only the first login was shared: each Prime robot
    # then renewed its MQTT token with a login of its own, so robots from
    # one login logged in once each about an hour later. The robot now
    # takes the account's login when another robot has just made a fresh
    # one, and otherwise logs in once for all of them. The token handed
    # over here has at least ten minutes left, or the account logs in
    # again first.
    #
    # AND A LOCKOUT DELIBERATELY STAYS IN THE AuthCredentialsError
    # BRANCH BELOW, which looks backwards and is not.
    #
    # ConfigEntryNotReady retries on `2 ** min(tries, 4) * 5` seconds:
    # 11 attempts per entry in ten minutes against an account locked
    # *because of* too many attempts. The AuthCredentialsError branch
    # produces zero automatic attempts -- Home Assistant stops and asks.
    # Against a lockout, stopping is the correct behaviour. What the
    # user reads comes from the error's reason (cloud_errors.py), and
    # for a lockout it says first not to re-enter the password.
    config_entry.async_on_unload(
        functools.partial(async_release, hass, config_entry.entry_id)
    )
    try:
        account = await async_acquire(
            hass, config_entry.entry_id, username, password, mqtt_blid=blid
        )
        # A CLASSIC ROBOT SET UP OVER THE CLOUD RUNS AS IT DID. Up to 4.6.5
        # the Vac and Combo Essential were set up as Prime robots, cloud
        # only; roombapy-prime 0.9.3 moved them to Classic, and 4.6.6 and
        # 4.6.7 refused such an entry outright -- a user lost an Essential
        # that had worked that way. roombapy-prime 0.9.4 builds the robot
        # when asked; a repair issue says the local connection is the
        # better one and how to move (#265).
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
    # async_start() itself raises ConfigEntryNotReady on a connect-level
    # failure (ShadowSSLError/ShadowConnectionError/ShadowError) -- login
    # already succeeded above, so only connection-level issues remain
    # possible here. See PrimeCoordinator.async_start()'s own docstring.
    await coordinator.async_start()

    # NEW: battery/dock/bin/tank/pad status, from the eight named
    # shadows (a SEPARATE coordinator from the mission-timeline one
    # above -- see PrimeStatusCoordinator's own docstring for why).
    # Reuses the same, already-connected prime_robot -- does not open
    # a second MQTT connection.
    from . import repairs  # noqa: PLC0415

    if classic_on_cloud:
        repairs.async_note_classic_on_cloud(hass, config_entry)
    else:
        repairs.async_clear_classic_on_cloud(hass, config_entry.entry_id)
    status_coordinator = PrimeStatusCoordinator(
        hass, config_entry, blid, prime_robot, classic_on_cloud=classic_on_cloud
    )
    await status_coordinator.async_start()

    ctx.blid, ctx.username = blid, username
    ctx.prime_robot = prime_robot
    ctx.prime_rest = PrimeRest(account.prime_rest(), blid)
    ctx.coordinator, ctx.status_coordinator = coordinator, status_coordinator


async def _prime_phase_cloud(ctx: _PrimeSetupContext) -> None:
    """Schedules, parts, household and serial: each best-effort."""
    hass, config_entry = ctx.hass, ctx.config_entry
    blid, prime_robot = ctx.blid, ctx.prime_robot
    # Consumable parts. Best-effort on purpose: this is enrichment, and
    # a robot whose parts endpoint is unreachable should still finish
    # setting up with everything else working. Same reasoning as the
    # household lookup below.
    schedule_coordinator = PrimeScheduleCoordinator(
        hass, ctx.prime_rest, blid, config_entry
    )

    parts_coordinator = PrimePartsCoordinator(hass, ctx.prime_rest, blid, config_entry)
    try:
        await parts_coordinator.async_config_entry_first_refresh()
    except Exception as exc:  # noqa: BLE001
        # THE REASON, as above. A warning that names no cause turns
        # every future report of it into guesswork -- which is what the
        # startup room-list fetch next door cost us across two separate
        # incidents.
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

    # NEW: household_id, needed for get_schedules()/PrimeScheduleCalendar
    # (calendar.py). Best-effort deliberately -- get_household_id()'s own
    # response-shape handling is defensive but not yet confirmed against
    # every real account shape, and a schedule calendar showing "no data
    # yet" is a far better failure mode here than blocking the entire
    # V4/Prime setup (battery/vacuum/etc., all already working) over a
    # single optional feature.
    try:
        household_id = await prime_robot.get_household_id()
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "roomba_plus: could not resolve household_id for %s -- schedule "
            "calendar will show no data until this succeeds", blid, exc_info=True,
        )
        household_id = None

    # NEW: model/serial info for a correct DeviceInfo -- see
    # IRobotEntity.__init__'s own docstring for the bug this fixes (every
    # Prime entity's device page previously showed no model/serial/firmware
    # at all). Best-effort, same reasoning as household_id above -- a device
    # page missing model/serial is a far better failure mode than blocking
    # the entire V4/Prime setup over it.
    try:
        serial_info = await ctx.prime_rest.get_serial_number_data()
    except Exception:  # noqa: BLE001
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
    # NEW (this session): BlockingManager was never instantiated for
    # Prime entries at all -- roomba_plus.smart_start's blocking-sensor
    # gate simply didn't exist for Prime, on top of the separate crash
    # this session also fixed (services.py's own data.roomba.start
    # fallback when no blocking sensors are configured). Same
    # conditional-creation rule as Classic: only when the user has
    # actually configured CONF_BLOCKING_SENSORS.
    blocking_manager: BlockingManager | None = None
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        blocking_manager = BlockingManager(hass, config_entry)
        _LOGGER.debug(
            "Roomba+ (Prime) blocking manager active — sensors: %s",
            config_entry.options[CONF_BLOCKING_SENSORS],
        )

    # MISSION STORE FOR PRIME (this session).
    #
    # Every store was left at None since v4.0.0a0, so around 30 sensor
    # lookups that read MissionStore -- mission statistics, dirt-spike
    # and excessive-recharge detection, rolling means, cleaning
    # intervals -- have been empty for Prime robots while the underlying
    # data sat available over REST the whole time.
    #
    # Only this one store is created. grid_store, outline_store,
    # trajectory_store and geometry_store all derive from pose data,
    # and how many pose samples a Prime robot actually delivers is still
    # unmeasured -- creating them would be building on an unknown.
    # MAINTENANCE STORE FOR PRIME (this session).
    #
    # Unlike every other store, this one holds NOTHING the robot
    # reports: it records when the USER last changed a filter, brush,
    # pad or battery. So it is generation-independent by nature, and the
    # reset service handler was already written without any Classic
    # assumption -- it only checked whether the store existed, and for
    # Prime it never did.
    prime_maintenance_store = MaintenanceStore()
    try:
        await prime_maintenance_store.async_load(hass, config_entry.entry_id)
        # CARE REMINDERS ON PRIME TOO (4.5.0), counted from when they
        # were switched on, as on Classic.
        if prime_maintenance_store.seed_care(care_reminders_enabled(config_entry.options)):
            await prime_maintenance_store.async_save(hass, config_entry.entry_id)
    except Exception:  # noqa: BLE001
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load maintenance store; maintenance dates "
            "will start empty",
            exc_info=True,
        )

    # MISSION TIMER FOR PRIME (this session).
    #
    # Tracks a RUNNING mission -- elapsed time, time in the current
    # room, remaining estimate -- and everything it needs Prime reports:
    # a mission id, phase transitions, and get_time_estimates() for the
    # planned durations.
    #
    # This is the last store worth wiring. The remaining five
    # (geometry, grid, room_seg, outline, trajectory) all derive from
    # pose data, and freeze_snapshot_store exists solely to back THOSE
    # up against a firmware change that stops pose delivery -- so for a
    # robot that never delivered poses it has nothing to protect.
    # robot_profile_store is left out too: its useful half needs
    # per-room dirt and zone data Prime has no equivalent for.
    # ROBOT PROFILE STORE FOR PRIME (this session).
    #
    # Reversal of an earlier decision in the same session, worth
    # recording rather than quietly changing. It was skipped because half
    # of what it does -- coverage baselines and per-room dirt indices --
    # needs zone data Prime has no equivalent for.
    #
    # But the OTHER half, update_mission_stats(), works on plain mission
    # records: rolling means and standard deviations over a 30-day
    # window. Those records now exist for Prime, and the statistics were
    # verified to compute from them.
    #
    # It surfaced from a bug hunt: the sync path was already calling an
    # update function for this store, which returned immediately because
    # the store was None. Dead code that read as working functionality --
    # anyone reading its docstring would have believed profile
    # statistics were live.
    # SAVED FAVOURITES, read once at setup.
    #
    # They change only when somebody creates one in the iRobot app, so
    # re-reading on every coordinator update would be a cloud call per
    # battery percent. Exposed as a vacuum attribute and used by the
    # run_favorite service; the buttons read the same list.
    prime_favorites: list[dict[str, Any]] = []

    prime_profile_store = RobotProfileStore()
    try:
        await prime_profile_store.async_load(hass, config_entry.entry_id)
    except Exception:  # noqa: BLE001
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load robot profile store; mission "
            "statistics will start empty",
            exc_info=True,
        )

    prime_timer_store = MissionTimerStore()
    try:
        await prime_timer_store.async_load(hass, config_entry.entry_id)
    except Exception:  # noqa: BLE001
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: could not load mission timer store; progress will "
            "start empty",
            exc_info=True,
        )

    prime_mission_store = MissionStore()
    try:
        await prime_mission_store.async_load(hass, config_entry.entry_id)
        # HA LONG-TERM STATISTICS, same as the Classic path does.
        #
        # Injects three external statistic series -- daily cleaned area,
        # daily mission duration, completion count -- so a statistics
        # graph card shows history rather than starting from today.
        #
        # Applies to Prime unmodified: the store's own docstring notes
        # that duration and completion count work for all robots, and
        # the area series needs `area_sqft`, which the Prime translation
        # maps from square_feet_covered.
        #
        # Fire-and-forget on purpose: it walks the whole history, and
        # setup must not wait for it. async_add_external_statistics is
        # idempotent, so a repeat on every restart is harmless.
        # SETUP CODE, so the config entry is the right owner: this runs
        # inside `async def _async_setup_entry_prime`, on the event loop.
        #
        # PRIME CALLBACKS ARE DIFFERENT. roombapy-prime uses paho and its
        # `_on_message` runs on a network thread; `async_create_task` is
        # not thread-safe. Nothing here is reached from there -- the Prime
        # coordinators consume async generators, so the library bridges
        # the thread before our code sees anything -- but a future Prime
        # callback that schedules work must not copy this line.
        config_entry.async_create_task(
            hass, prime_mission_store.async_backfill_statistics(hass, config_entry.entry_id, config_entry.title or 'Roomba'), name='roomba_plus_prime_statistics_backfill'
        )
    except Exception:  # noqa: BLE001
        # Mission history is enrichment, not a dependency. A corrupt or
        # unreadable store must not stop the robot from being set up --
        # an empty store degrades some sensors, a raised exception costs
        # the user their whole integration.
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
    """The entry's runtime data from what the phases found."""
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
    blid, username, prime_robot = ctx.blid, ctx.username, ctx.prime_robot
    coordinator, status_coordinator = ctx.coordinator, ctx.status_coordinator
    prime_mission_store, serial_info = ctx.mission_store, ctx.serial_info
    prime_favorites = ctx.favorites
    # WHAT IT CAN DO (4.7-4), from the status shadow, kept current.
    capabilities.note_prime(config_entry.runtime_data)
    await capabilities.async_check_classification(hass, config_entry)
    config_entry.async_on_unload(
        status_coordinator.async_add_listener(
            lambda: capabilities.note_prime(config_entry.runtime_data)
        )
    )

    # THE LAST ERROR, for `last_error_code`/`last_error_at` on Prime
    # (4.6.0), from the stored missions as Classic restores its own.
    note_last_error(config_entry.runtime_data)

    # THE FIRMWARE VERSION, for `firmware_updated` on Prime (4.6.0):
    # the baseline now, every change from the status coordinator after.
    note_prime_firmware(config_entry.runtime_data)
    config_entry.async_on_unload(
        status_coordinator.async_add_listener(
            lambda: note_prime_firmware(config_entry.runtime_data)
        )
    )

    # THE MISSION ARCHIVE FOR PRIME (4.6.0, A4): seeded from the mission
    # store the first time, filled by each history sync after.
    _archive = PrimeMissionArchive()
    try:
        await _archive.async_load(hass, config_entry.entry_id)
        if not _archive.record_count and _archive.add(prime_mission_store.records):
            await _archive.async_save(hass, config_entry.entry_id)
        config_entry.runtime_data.prime_mission_archive = _archive
    except Exception:  # noqa: BLE001 -- the archive is history, not a reason to fail setup
        _LOGGER.debug("Roomba+ Prime: mission archive not available", exc_info=True)

    # THE ROOM NAMES FROM THE LAST RUN, before any platform reads them
    # (4.2.22). Without them the history showed region numbers and the
    # per-room sensors waited for the map to be read (@mrsnyds).
    await async_restore_prime_room_names(hass, config_entry)

    # THE REST API FOR PRIME TOO (I1). Registered here, not only in the
    # Classic setup: a household with only Prime robots had none.
    _async_register_views(hass)

    # THE PARTS CATALOGUE, for the guide link on each part sensor (I4).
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

    # NEW (this session): Prime entries had NO options-change listener at
    # all -- changing ANY option (including CONF_ENABLE_SCHEDULE_CALENDAR)
    # silently did nothing until a manual reload. Classic has had this
    # since v2.x (see _async_reload_on_options_change() itself); Prime's
    # own setup path was simply never given the equivalent call.
    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_reload_on_options_change)
    )

    # FAVOURITES, read once now that runtime_data exists.
    #
    # Before the platforms load, because the button platform reads the
    # same list -- and after runtime_data is set, because the read needs
    # the robot object from it.
    try:

        prime_favorites.extend(await async_favorites_attribute(config_entry))

        # AFTER the call, so a failure is not recorded as a success.
        record_success("favourite list (setup)")
    except Exception:  # noqa: BLE001
        record_failure("favourite list (setup)", "reading favourites at setup")
        _LOGGER.debug("Roomba+ Prime: could not read favorites", exc_info=True)

    # NOTHING CALLED THIS, AND TWO THINGS READ WHAT IT WRITES.
    #
    # `_async_fetch_prime_time_estimates` fills
    # `runtime_data.prime_time_estimates`; the calendar reads it to give
    # occurrences a real duration, and `mission_progress` needs it for a
    # denominator. Both got None for the whole life of the feature.
    #
    # @utkjmitch traced `mission_progress` reading `unknown` on a robot
    # with 50 imported missions and found the profile-store half of it
    # (`hass_ref`). This is the other half: the estimates the fallback
    # sits in front of were never fetched at all.
    #
    # Found by checking which private functions appear exactly once in
    # the source -- the same shape as `hass_ref` (read twice, written
    # never) and `_readable_part_name` (written, never called).
    await _async_fetch_prime_time_estimates(config_entry)

    # PRESENCE SCHEDULING FOR PRIME TOO.
    #
    # Six options -- the enable switch, the mode, the person entities and
    # two delays -- were offered in the dialog, stored, and read by
    # nobody on this path: `async_setup_entry` branches for CLOUD_ONLY
    # and the manager was built in the Classic function.
    #
    # A user could switch presence scheduling on, pick their household
    # and set two delays, and nothing would happen. No error, no message.
    # **They did not merely not get the feature; they believed they had
    # it**, and an automation built on it was silently inert.
    #
    # The manager itself is generation-aware now: Classic holds
    # `schedHold`, Prime disables the schedules, because Prime accepts a
    # write to `schedHold` and runs anyway (APK research 10: the field
    # has no consumer in the Prime app at all).
    #
    # AND STARTED (4.8.2). It was built here and never started, so it
    # listened to nobody: presence scheduling on Prime did nothing.
    presence = PresenceManager(hass, config_entry)
    await presence.async_load()
    if config_entry.options.get(CONF_PRESENCE_SCHEDULING_ENABLED):
        config_entry.runtime_data.presence_manager = presence
        presence.start()
        # STOPPED WITH THE ENTRY (4.8.3, review P1): the unload below
        # does not reach it, and after each reload the old manager went
        # on pausing, beside the new one, and overwrote its stored pause.
        config_entry.async_on_unload(presence.cancel)
        _LOGGER.debug("Roomba+ Prime: presence manager active")
    if presence.holds_paused_schedules and not presence.will_resume:
        # A PAUSE NOBODY WILL END: switched off, no person left to watch,
        # or asking instead of resuming (4.8.3, review P6). The schedules
        # it paused would stay off for good, so they are switched back on
        # once.
        config_entry.async_create_background_task(
            hass, presence.async_release(), name="roomba_plus_presence_release"
        )

    # DEMAND CLEANING FOR PRIME TOO (4.5.0). The Prime branch of the
    # manager -- the robot's own per-room score and threshold -- was
    # written and tested and never built here, so nothing called it:
    # `prime_clean_scores` stayed empty, and with it the mission
    # sensor's `unfinished_rooms`. Evaluated after each mission end, by
    # the mission-end history sync (prime_coordinator).
    if config_entry.options.get(CONF_DEMAND_CLEANING_ENABLED, False):
        _dtm = DirtThresholdManager(hass, config_entry)
        await _dtm.async_load(config_entry.entry_id)
        config_entry.runtime_data.dirt_threshold_manager = _dtm
        _LOGGER.debug("Roomba+ Prime: demand cleaning active")

    # LIVE STATE FOLLOWS THE CONNECTION — Prime's counterpart to the
    # Classic watcher above, fed from our own connection and the robot's
    # rw-constatus. Before the platforms, stopped on unload.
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

    # THE FIRST MISSION-HISTORY SYNC BELONGS HERE, not on the parts
    # coordinator's first refresh.
    #
    # That refresh is awaited BEFORE runtime_data is assigned above, so
    # its sync attempt raised AttributeError every single time and was
    # filed at DEBUG by a best-effort except. The next attempt was that
    # coordinator's own interval -- SIX HOURS -- which is why clean
    # streak, last mission, last duration and area cleaned today read
    # "unknown" after every restart, and why they were reported as
    # permanently unknown: nobody watches a sensor for six hours
    # (@utkjmitch, who found it in a debug log and named the ordering).
    #
    # A task rather than an await: the history is a cloud round trip,
    # and a robot with no history is a perfectly normal answer. Neither
    # is worth delaying setup for.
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
            _LOGGER.debug(
                "roomba_plus: first mission history sync failed -- the "
                "mission-based sensors stay empty until the next scheduled "
                "sync, which is where they were before this ran",
                exc_info=True,
            )

    # SETUP CODE, so the config entry is the right owner: this runs
    # inside `async def _async_setup_entry_prime`, on the event loop.
    #
    # PRIME CALLBACKS ARE DIFFERENT. roombapy-prime uses paho and its
    # `_on_message` runs on a network thread; `async_create_task` is
    # not thread-safe. Nothing here is reached from there -- the Prime
    # coordinators consume async generators, so the library bridges
    # the thread before our code sees anything -- but a future Prime
    # callback that schedules work must not copy this line.
    config_entry.async_create_task(
        hass, _first_mission_sync(), name='roomba_plus_prime_first_mission_sync'
    )

    # DOMAIN ACTIONS ARE SHARED BY BOTH GENERATIONS, and Prime never
    # reached the line that registers them (PR #76, @jouwdan).
    #
    # The Classic path calls this in its final phase; the Prime path
    # returns 500 lines earlier and skipped it entirely. Every
    # `roomba_plus.*` service was therefore missing on a Prime-only
    # installation -- the services existed, the entities existed, and
    # nothing connected them.
    #

    _LOGGER.info(
        "Roomba+ (V4/Prime) connected to cloud for %s (blid=%s)", username, blid
    )
    _reload_on_prime_prefix_change(hass, config_entry, prime_robot)


@callback
def _async_clear_repair_issues(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Remove every repair issue this entry can raise.

    See the note in `async_unload_entry`. Both forms are covered: the
    per-entry ids that carry `entry_id`, and the singletons from before
    they did (`smart_zones_need_naming`, `zones_need_naming`).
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
        with contextlib.suppress(Exception):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    prefix = furniture_issue_prefix(entry_id)
    with contextlib.suppress(Exception):
        for domain, issue_id in list(ir.async_get(hass).issues):
            if domain == DOMAIN and issue_id.startswith(prefix):
                ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> bool:
    """Unload a config entry and disconnect from the robot.

    NEW (V4/Prime): CLOUD_ONLY entries take a short, separate path --
    no local platforms list gating on map_capability, no mission-timer/
    presence-manager cleanup (a CLOUD_ONLY entry stops its presence manager
    through async_on_unload; it has no blocking queue of its own) --
    just unloading PRIME_PLATFORMS and disconnecting the PrimeRobot.

    CORRECTED (this session): blocking_manager cleanup was missing from
    this list entirely -- BlockingManager itself is now instantiated
    for Prime too (see _async_setup_entry_prime()), so its queue must
    be cancelled here the same way Classic's own unload path already
    does, or a pending queued start (waiting for blocking sensors to
    clear) would keep running against a config entry that's mid-unload.
    """
    # REPAIR ISSUES OUTLIVE THE ENTRY THAT RAISED THEM.
    #
    # @ScenicSystemsLLC: after rolling back from a38 and reinstalling,
    # a `smart_zones_need_naming` issue was still showing, timestamped
    # from the failed attempt -- for zones that were already named. He
    # had to dismiss it by hand.
    #
    # Home Assistant keeps issues in its own registry, so nothing about
    # unloading or removing an integration clears them. An issue raised
    # by a condition that no longer exists is worse than no issue: it
    # sends someone to check something that is already fine.
    #
    # Cleared on unload rather than on remove, because a reload is the
    # common case and the conditions are re-evaluated on setup anyway.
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

        # FLUSH THE DEBOUNCED TIMER WRITE, same as the Classic path does.
        #
        # MissionTimerStore saves via async_delay_save, and Store's own
        # async_save cancels any pending delayed write. Without this a
        # RELOAD can have the OLD instance's delayed write land after the
        # NEW instance already loaded -- overwriting fresh state with
        # stale, which is worse than losing the update.
        #
        # Classic has done this since v3.3.0, found in its own bug hunt.
        # The Prime path was written later and did not inherit it: the
        # short CLOUD_ONLY branch returns before that code is reached.
        path_turn = getattr(config_entry.runtime_data, "path_turn", None)
        if isinstance(path_turn, PathTurnLearner):
            try:
                await path_turn.async_flush()
            except Exception:  # noqa: BLE001 — unload must never fail on this
                _LOGGER.debug("Path turn unload flush failed", exc_info=True)
        mts = config_entry.runtime_data.mission_timer_store
        if mts is not None:
            try:
                await mts.async_save(hass, config_entry.entry_id)
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    # NOT INSTRUMENTED: runs once at teardown, where a
                    # failure has nowhere to be seen and no next attempt
                    # to compare against.
                    "Roomba+ Prime: mission timer flush on unload failed",
                    exc_info=True,
                )

        # No service teardown here, on either path: the actions are
        # registered once in `async_setup` and stay (quality scale rule
        # `action-setup`).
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

        # v3.3.0 DELAY-SAVE (bug-hunt round 2) — flush the debounced
        # MissionTimerStore write on unload: Store.async_save also
        # cancels a pending async_delay_save timer, so a reload can no
        # longer have the OLD instance's stale delayed write land after
        # the NEW instance already loaded.
        mts = config_entry.runtime_data.mission_timer_store
        if mts is not None:
            try:
                await mts.async_save(hass, config_entry.entry_id)
            except Exception:  # noqa: BLE001 — unload must never fail on this
                _LOGGER.debug("MTS unload flush failed", exc_info=True)
        path_turn = getattr(config_entry.runtime_data, "path_turn", None)
        if isinstance(path_turn, PathTurnLearner):
            try:
                await path_turn.async_flush()
            except Exception:  # noqa: BLE001 — unload must never fail on this
                _LOGGER.debug("Path turn unload flush failed", exc_info=True)

        # `roomba` IS SET FROM HERE DOWN. The CLOUD_ONLY branch above
        # returns before reaching this code, so a Prime entry -- which
        # has no local robot -- never gets here. mypy cannot follow the
        # early return across a hundred lines.
        _roomba = config_entry.runtime_data.roomba
        if _roomba is not None:
            await async_disconnect_or_timeout(hass, roomba=_roomba)

    return unload_ok


async def _async_reload_on_options_change(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Reload when connection-relevant options change, OR when an
    option that affects the platforms list itself changes.

    Compares current data against current options for the tracked keys.
    When they differ, syncs data first so subsequent option changes do NOT
    re-trigger a reload (prevents false reconnect/reload on every options
    edit after the first tracked change).

    CONF_ENABLE_SCHEDULE_CALENDAR (this session) is tracked here for a
    DIFFERENT reason than CONF_CONTINUOUS/CONF_DELAY: it doesn't affect
    the actual Roomba/cloud connection, only which platforms
    _optional_platforms() returns -- but that list is only
    (re-)read at setup/unload time, so without a reload here, saving
    the option would silently do nothing until the user manually
    reloaded the integration. The data/options sync mechanism below is
    generic (just "did a tracked value change since the last reload"),
    so reusing it needs no new machinery -- only a bigger tracked-key
    set. Renamed from _CONNECTION_KEYS to _RELOAD_TRIGGER_KEYS to
    reflect that this set is no longer only about the connection."""
    # CONF_CONTINUOUS and CONF_DELAY were tracked here until 4.2, when
    # roombapy 2.x stopped having either. Reloading an integration
    # because a value nothing reads has changed is work for no effect --
    # and the option is no longer offered, so the value cannot change.
    # EVERY OPTION THAT DECIDES WHETHER AN ENTITY EXISTS.
    #
    # These are read once, when the platform sets up, so changing one
    # and saving does nothing at all until the integration happens to
    # reload for some other reason. The user ticks a box and waits.
    #
    # @chairstacker enabled "Separate sensor per room and zone" and the
    # entities never appeared. The option was saved correctly; nothing
    # asked for them to be built.
    #
    # The map options are deliberately NOT here: most are read on every
    # render, so they take effect on the next frame without a reload.
    # The test for membership is "read at setup time", not "affects what
    # the user sees".
    #
    # MAP ROTATION, SIZE AND SCALE build the cleaning map's renderer and
    # the coverage grid at setup, while the rooms map reads the rotation
    # on every frame: saved, the rooms map turned and the path did not
    # (@frnchfrgg, 4.4.1). They are still not reload triggers -- a reload
    # during a mission would cost its path -- the cleaning map applies
    # them when map_options_changed_signal below arrives
    # (RoombaMapImage._handle_map_options_changed).
    _RELOAD_TRIGGER_KEYS = {
        CONF_ENABLE_SCHEDULE_CALENDAR,
        CONF_ENABLE_MAINTENANCE_LIST,
        CONF_MAINTENANCE_CALENDAR,
        CONF_CARE_REMINDERS,
        CONF_REGION_SENSORS,
        CONF_BLOCKING_SENSORS,
        # BUILT AT SETUP ONLY (4.5.0): the presence manager and the demand
        # cleaning manager exist when their switch was on at setup.
        # Switching either on in Configure did nothing until a restart,
        # and switching it off left the manager running.
        CONF_PRESENCE_SCHEDULING_ENABLED,
        CONF_DEMAND_CLEANING_ENABLED,
        # 4.7.0b17: the obstacle review checker and its sensor exist when
        # the option was on at setup (@Jamd-PT, #271: saved, nothing
        # appeared until a manual reload).
        CONF_OBSTACLE_REVIEW,
        # The dirt correlation sensor exists when sensors are chosen at
        # setup; new on Prime in 4.8 (review 4.8, U7).
        CONF_CORRELATION_ENTITIES,
    }
    # EVERY KEY WITH ITS DEFAULT, on both sides. The maintenance list was
    # missing above, so switching it on reloaded only by accident: the
    # form also saves "Separate sensor per room and zone", absent from
    # .data and False in .options, and that difference triggered it.
    _DEFAULTS: dict[str, Any] = {
        CONF_ENABLE_SCHEDULE_CALENDAR: DEFAULT_ENABLE_SCHEDULE_CALENDAR,
        CONF_ENABLE_MAINTENANCE_LIST: DEFAULT_ENABLE_MAINTENANCE_LIST,
        CONF_MAINTENANCE_CALENDAR: DEFAULT_MAINTENANCE_CALENDAR,
        CONF_CARE_REMINDERS: DEFAULT_CARE_REMINDERS,
        CONF_REGION_SENSORS: DEFAULT_REGION_SENSORS,
        CONF_PRESENCE_SCHEDULING_ENABLED: False,
        CONF_DEMAND_CLEANING_ENABLED: False,
        CONF_OBSTACLE_REVIEW: DEFAULT_OBSTACLE_REVIEW,
    }

    def _get(source: Mapping[str, Any], key: str) -> Any:
        # CONF_ENABLE_SCHEDULE_CALENDAR needs its default applied on BOTH
        # sides of the comparison -- unlike CONF_CONTINUOUS/CONF_DELAY
        # (always seeded into config_entry.data at initial entry
        # creation), this option has no such seeding, so an existing
        # entry's .data genuinely has no key for it at all yet. Reading
        # None from .data but the real default from .options would make
        # EVERY existing installation's first-ever options save (even an
        # unrelated one) look like a change and trigger a spurious extra
        # reload -- harmless, but avoidable.
        if key in (CONF_BLOCKING_SENSORS, CONF_CORRELATION_ENTITIES):
            return list(source.get(key) or [])
        return source.get(key, _DEFAULTS.get(key))

    old_vals = {k: _get(config_entry.data, k) for k in _RELOAD_TRIGGER_KEYS}
    new_vals = {k: _get(config_entry.options, k) for k in _RELOAD_TRIGGER_KEYS}
    if old_vals != new_vals:
        # Sync data to match new options so the next options change starts from
        # a clean baseline and does not re-trigger an unintended reload.
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data, **new_vals},
        )
        await hass.config_entries.async_reload(config_entry.entry_id)
        return
    # NO RELOAD, BUT A RE-RENDER. Options read live -- the pets option,
    # the maintenance thresholds -- change what the sensors show, and
    # nothing else tells them before the robot's next message.
    blid = getattr(getattr(config_entry, "runtime_data", None), "blid", None)
    if isinstance(blid, str):
        async_dispatcher_send(hass, maintenance_changed_signal(blid))
        # The cleaning map (4.4.1): rotation, size and scale move it and
        # the coverage grid, "Turn of the live path" turns a path already
        # drawn, and options read at render show at once.
        async_dispatcher_send(hass, map_options_changed_signal(blid))


# ── Connection helpers ────────────────────────────────────────────────────────

#: How long a connection may take, from the connect to the robot's name
#: and maps (seconds).
_CONNECT_TIMEOUT = 50
#: How long the name is waited for, from the connect (seconds): 16 s for
#: the connect and the name together left @jakeb1221's 980 (firmware
#: 2.4.17) unable to set up, and an entry that never loaded: it reports
#: its name 20 to 22 s after the connect starts (#295).
_NAME_WAIT = 40
#: The name of a robot that reports its state but not its name in time.
#: The entry's title only; it can be renamed.
_FALLBACK_NAME = "Roomba"


async def async_connect_or_timeout(
    hass: HomeAssistant, roomba: RoombaClient
) -> dict[str, Any]:
    """Connect to the vacuum and wait for first state report.

    A ROBOT THAT REPORTS BUT NOT ITS NAME IS STILL A ROBOT. Once the
    name wait is over, a connected robot that has reported its mission
    status goes on under `_FALLBACK_NAME`; only one that has reported
    nothing is a failed connection."""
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
                        and roomba_reported_state(roomba).get("cleanMissionStatus")):
                    raise
                name = _FALLBACK_NAME
                _LOGGER.debug(
                    "The robot reported no name within %s s; going on as %r",
                    _NAME_WAIT, name,
                )
            await asyncio.sleep(2)
            cap = roomba_reported_state(roomba).get("cap")
            if capabilities.keeps_persistent_maps(cap):
                for _ in range(6):
                    if roomba_reported_state(roomba).get("pmaps"):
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


# ── State helpers (used across all platforms) ─────────────────────────────────

def _async_register_views(hass: HomeAssistant) -> None:
    """The REST API, registered once per Home Assistant instance.

    BY WHICHEVER ENTRY SETS UP FIRST, OF EITHER GENERATION. This lived in
    the Classic setup alone, so a household with only Prime robots had
    no `/api/roomba_plus/*` routes at all -- while API.md says "Both
    generations", and the card's history, household and digest views
    depend on them (I1 of the card plan). Every view reads the mission
    store, which Prime entries have; the Classic-only parts (cloud
    coordinator, grid store, archive) are guarded per view and answer
    empty or 404 on a Prime entry.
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
    # v3.3.0 MISSION-MAP
    hass.http.register_view(MissionMapJsonView())
    hass.http.register_view(MissionMapPngView())
    # 4.2.19 -- the map the naming forms show
    hass.http.register_view(NamingMapView())
    hass.data["_roomba_plus_view_registered"] = True


# ── Exceptions ────────────────────────────────────────────────────────────────

class CannotConnect(exceptions.HomeAssistantError):
    """Raised when a connection to the robot cannot be established."""


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, device_entry: Any
) -> bool:
    """Return whether a device may be removed from the device registry.

    THE NAME AND THE SIGNATURE WERE BOTH WRONG once, and the symptom was the
    familiar one: nothing failed, the hook simply never ran. Home Assistant
    looks for `async_remove_config_entry_device` -- singular -- and passes
    ONE device entry. Ours was plural and took a list, so every removal was
    refused with "rejected by integration".

    AND THEN IT ANSWERED YES TO EVERYTHING. The reasoning was that Home
    Assistant only offers devices with no entities left. It does not: once
    this hook exists, every device of the entry shows "Delete", and the
    click lands here. Returning True let a user delete the device of the
    robot that is still configured, cutting its entities loose until the
    next reload.

    One config entry is one robot, identified as `roomba_plus_<BLID>`. That
    device is refused; any other device of the entry -- a replaced robot, an
    identifier from an older release -- is stale and may go.
    """
    blid = config_entry.data.get(CONF_BLID) or getattr(
        getattr(config_entry, "runtime_data", None), "blid", None
    )
    if not blid:
        return True  # no current robot to protect
    return (DOMAIN, f"roomba_plus_{blid}") not in device_entry.identifiers


# v3.4.0 bug-hunt finding (README/docs review) — Roomba+ persists 15 distinct
# hass.storage files across its stores (mission history, coverage grid,
# maintenance timers, robot profile, room segmentation, map render state,
# etc. — see each module's own STORAGE_KEY_PREFIX). Before this addition,
# only async_unload_entry existed: it tears down runtime state but a config
# entry's unload happens on every reload too, so it was never the right place
# to touch persisted files anyway. There was no async_remove_entry at all —
# HA's ONLY hook that fires specifically on permanent deletion (never on a
# reload) — meaning every one of these 15 files silently outlived the config
# entry that created them, contradicting the README/TROUBLESHOOTING claim
# that deletion "removes the config entry and all associated entities
# cleanly." This makes that claim actually true.
#
# (label, key_template) — key_template gets .format(entry_id=...). Version is
# always 1 for every store in this integration (confirmed against source);
# Store.async_remove() doesn't use the version for removal anyway, and
# already suppresses FileNotFoundError internally for a file that was never
# created (e.g. a 600-series robot has no GridStore data to begin with).
_STORAGE_KEYS_TO_REMOVE: Final[list[tuple[str, str]]] = [
    ("dirt_threshold_manager", "roomba_plus_dirt_threshold_{entry_id}"),
    # The account's rooms, maps and floor plan (4.9.2).
    ("cloud_map_store", "roomba_plus_cloud_maps_{entry_id}"),
    ("freeze_snapshot_store", "roomba_plus_freeze_{entry_id}"),
    ("geometry_store", "roomba_plus_geometry_{entry_id}"),
    ("grid_store", "roomba_plus_grid_{entry_id}"),
    # legacy pre-migration zone data (LEGACY-ZONE-MIGRATION) — may not exist
    # on any install that was never on the old ZoneStore in the first place.
    ("legacy_zone_migration", "roomba_plus_zones_{entry_id}"),
    ("maintenance_store", "roomba_plus_maintenance_{entry_id}"),
    ("mission_archive", "roomba_plus_mission_archive_{entry_id}"),
    # The Prime mission archive (4.6.0).
    ("prime mission archive", "roomba_plus_prime_mission_archive_{entry_id}"),
    ("mission_store", "roomba_plus_missions_{entry_id}"),
    ("mission_timer_store", "roomba_plus_mission_timer_{entry_id}"),
    ("mission_trajectory_store", "roomba_plus_trajectories_{entry_id}"),
    ("outline_store", "roomba_plus_outline_{entry_id}"),
    ("robot_profile_store", "roomba_plus_robot_profile_{entry_id}"),
    ("room_seg_store", "roomba_plus_roomseg_{entry_id}"),
    ("image (map render state)", "roomba_plus_map_{entry_id}"),
    # Events already fired, so a restart does not repeat them (@liblit).
    ("event latches", "roomba_plus_event_latch_{entry_id}"),
    # The capability decisions with their migrations (4.7.0b3). Missing
    # here until 4.7.0b8, so a removed entry left its file behind.
    ("capabilities", "roomba_plus_capabilities_{entry_id}"),
    ("image (mission checkpoint)", "roomba_plus_map_checkpoint_{entry_id}"),
    # Prime map PNG, added this session with the map persistence.
    # Found by a bug hunt rather than a test: a new Store was created
    # without a matching entry here, so uninstalling would have left a
    # file behind containing a picture of someone's home.
    ("image (prime map)", "roomba_plus_prime_map_{entry_id}"),
    # The Prime live-map bundle: the floor plan of someone's home. Its
    # Store was added without an entry here, the same miss as the map
    # PNG above; found while adding the room names below.
    ("image (prime live bundle)", "roomba_plus_prime_live_bundle_{entry_id}"),
    # Prime room names kept across restarts (4.2.22).
    ("prime room names", "roomba_plus_prime_room_names_{entry_id}"),
    # The turn of requested positions, learned per map (4.5.0b3).
    ("path turn", "roomba_plus_path_turn_{entry_id}"),
    # What presence scheduling paused, across restarts (4.8.2).
    ("presence pause", "roomba_plus_presence_{entry_id}"),
    ("mission flow", "roomba_plus_mission_flow_{entry_id}"),
]


async def async_remove_entry(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> None:
    """Delete every persisted hass.storage file for this config entry.

    Runs after async_unload_entry, only on permanent deletion (HA never
    calls this on a reload). Each removal is independently guarded — one
    file failing to delete (permissions, unexpected I/O error; a missing
    file is already a safe no-op inside Store.async_remove() itself) must
    never prevent the remaining ones from being attempted.
    """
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
        except Exception:  # noqa: BLE001 — one failure must not block the rest
            robot_logger(_LOGGER, config_entry).warning(
                "Roomba+ removal: failed to delete storage for %s (key=%s)",
                label, key, exc_info=True,
            )

    _LOGGER.info(
        "Roomba+ removal: cleaned up %d/%d storage file(s) for entry %s",
        removed, len(_STORAGE_KEYS_TO_REMOVE), entry_id,
    )
