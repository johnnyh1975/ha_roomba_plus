"""The handlers of the actions, and their registration.

Why: docs/development/actions.md
"""
from __future__ import annotations

import json
import contextlib
import functools
import logging
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.util import dt as dt_util

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration

from .mission_status import MissionStatus
from .mission_record import MissionRecord
from .command_record import record_command
from .favorites import async_run_classic_favorite, async_run_favorite
from .prime_commands import raise_if_not_delivered, start_verb
from .service_guard import ONE_ROBOT, for_admins, register as register_guarded
from .dirt_threshold_manager import async_read_prime_clean_scores, qualified_room_id
from .prime_dirt import dirty_rooms
from .battery_wait import AFTER_START, BatteryWait, Room, needed_battery
from .const import (
    prime_runtime_hours,
    SERVICE_DEBUG_CAPTURE_GET,
    SERVICE_DEBUG_CAPTURE_START,
    SERVICE_DEBUG_CAPTURE_STOP,
    SERVICE_MISSION_RECORDING_GET,
    SERVICE_MISSION_RECORDING_START,
    SERVICE_MISSION_RECORDING_STOP,
    SERVICE_RETRY_MISSED_ROOMS,
    SERVICE_GET_ROOMS,
    SERVICE_GET_MISSIONS,
    SERVICE_GET_MISSION,
    SERVICE_PLAN_CLEAN,
    CONF_RESEND_SWALLOWED,
    DEFAULT_RESEND_SWALLOWED,
    CONF_SMART_ZONE_DATA,
    CONF_SMART_ZONE_HIDDEN,
    maintenance_changed_signal,
    error_label,
    not_ready_entry,
    cleaning_modes_for,
    ATTR_ORDERED,
    IROBOT_PART_ROLE_FILTER,
    IROBOT_PART_ROLE_MAIN_BRUSH,
    IROBOT_PART_ROLE_SIDE_BRUSH,
    IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    ATTR_OVERRIDE_BLOCKING,
    ATTR_MIN_BATTERY,
    ATTR_MAX_WAIT,
    ATTR_AFTER_MAX_WAIT,
    MIN_BATTERY_AUTO,
    DEFAULT_MAX_WAIT_MIN,
    ATTR_ROOM_NAME,
    ATTR_ROOM_PASSES,
    ATTR_ROOMS,
    ATTR_CLEANING_MODE,
    ATTR_RUN_PAD_WETNESS,
    ATTR_RUN_SUCTION_LEVEL,
    ATTR_GENTLE,
    ATTR_SMART_SCRUB,
    ATTR_TWO_PASS,
    DOMAIN,
    EVENT_MAINTENANCE_RESET,
    SERVICE_CLEAN_ROOM,
    SERVICE_CLEAN_ZONE,
    SERVICE_CLEAN_OVERDUE_ROOMS,
    SERVICE_AUTO_CLEAN_DIRTY_ROOMS,
    CONF_ROOM_SCHEDULE,
    SERVICE_CLEAN_SEQUENCE,
    SERVICE_EXCLUDE_MISSION_FROM_LEARNING,
    SERVICE_EXPLAIN_MISSION,
    SERVICE_SET_QUIET_HOURS,
    SERVICE_SMART_START,
    SERVICE_CANCEL_WAITING_START,
    SERVICE_CREATE_BACKUP,
    SERVICE_RESTORE_BACKUP,
)
from .prime_coordinator import prime_region_names_from_command
from .commands import ZID_PREFIX
from .prime_start_choice import suction_levels
from .room_cleaning import (
    CommandRegionNames,
    PrimeRoomCleaning,
    async_get_room_cleaning_backend,
    region_maps_for,
    regions_by_pmap_for,
)
from .zone_naming import classic_zone_name
from . import command_watch, mission_queries, mission_recorder
from .debug_capture import DEFAULT_MINUTES as DEBUG_DEFAULT_MINUTES
from .debug_capture import MAX_MINUTES as DEBUG_MAX_MINUTES
from .debug_capture import get_capture as get_debug_capture
from .mission_result import rooms_left_out, rooms_to_retry
from .mission_store import MissionStore
from .room_times import mission_keys, set_excluded
from .models import (
    ConnectionType,
    RoombaConfigEntry,
    RoombaData,
    prime_map_here,
    prime_names_by_map,
    prime_names_on_map,
    prime_rooms_gone,
)
from .robot_log import robot_logger
from .reported_state import loaded_data, roomba_reported_state
from .prime_rest import prime_rest
from .robot_command import COMMAND_KEY, Region, RobotCommand
from .robot_counters import lifetime_hours

if TYPE_CHECKING:
    from .maintenance_store import MaintenanceStore
    from .cloud_coordinator import IrobotCloudCoordinator
    pass

_LOGGER = logging.getLogger(__name__)

#: A start for rooms showed after about 10 s.
_SWALLOWED_COMMAND_GRACE_SEC = 20

#: Longer, as the state comes through the cloud. Nobody has measured it.
_PRIME_SWALLOWED_COMMAND_GRACE_SEC = 60

_SWALLOW_POLL_SEC = 2.0

#: After the report: a late start is still noted.
_LATE_WATCH_SEC = 300.0


# Of every store below.
_BACKUP_STORE_VERSION = 1
#: (attribute of the runtime data, storage key).
#: Why: docs/development/actions.md#a-backup-holds-history-not-the-present
_BACKUP_STORES: tuple[tuple[str, str], ...] = (
    ("mission_store", "roomba_plus_missions"),
    ("geometry_store", "roomba_plus_geometry"),
    ("grid_store", "roomba_plus_grid"),
    ("room_seg_store", "roomba_plus_roomseg"),
    ("outline_store", "roomba_plus_outline"),
    ("robot_profile_store", "roomba_plus_robot_profile"),
    ("maintenance_store", "roomba_plus_maintenance"),
    ("trajectory_store", "roomba_plus_trajectories"),
    ("freeze_snapshot_store", "roomba_plus_freeze"),
    ("mission_archive", "roomba_plus_mission_archive"),
    ("prime_mission_archive", "roomba_plus_prime_mission_archive"),
    ("path_turn", "roomba_plus_path_turn"),
)

#: What is only true now, or read again. A test wants every store on one list.
_NOT_BACKED_UP: frozenset[str] = frozenset({
    "roomba_plus_mission_timer",
    "roomba_plus_dirt_threshold",
    "roomba_plus_map",
    "roomba_plus_map_checkpoint",
    "roomba_plus_prime_map",
    "roomba_plus_prime_live_bundle",
    "roomba_plus_prime_room_names",
    "roomba_plus_cloud_maps",
    "roomba_plus_zones",  # legacy, migrated into the room segmentation
    # Would hold back events elsewhere.
    "roomba_plus_event_latch",
    "roomba_plus_capabilities",
    # Would switch on schedules the user has switched off since.
    "roomba_plus_presence",
    "roomba_plus_mission_flow",
})


def _async_signal_maintenance_changed(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """Tell every entity of the robot that the maintenance has changed."""
    async_dispatcher_send(hass, maintenance_changed_signal(config_entry.runtime_data.blid))


def _fire_maintenance_reset_event(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    component: str,
    hours: int | None,
) -> None:
    """`roomba_plus_maintenance_reset`, for the actions and the buttons. `hours` is None for
    cleaning tasks: they go by the calendar.
    """
    hass.bus.async_fire(
        EVENT_MAINTENANCE_RESET,
        {
            "entry_id": config_entry.entry_id,
            "name": config_entry.title,
            "component": component,
            "hours": hours,
        },
    )


def _modes_for_backend(backend: Any) -> dict[str, int]:
    """The numbers of the cleaning modes on this generation.

    Why: docs/development/actions.md#a-setting-per-room-else-one-for-all-else-the-robots-own
    """
    data = getattr(backend, "_data", None)
    return cleaning_modes_for(
        data is not None and data.connection_type is ConnectionType.CLOUD_ONLY
    )


def _mission_snapshot(entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """The robot's mission state and, on Classic, its last command; or None."""
    status = command_watch.mission_status(entry)
    if status is None:
        return None
    # No position.
    snapshot: dict[str, Any] = {
        "cycle": status.cycle or None, "phase": status.phase or None,
        "nMssn": status.number, "notReady": status.not_ready, "error": status.error,
        "mssnM": status.minutes, "sqft": status.sqft, "rechrgM": status.recharge_minutes,
        "initiator": status.initiator,
    }
    data = loaded_data(entry)
    roomba = data.roomba if data is not None else None
    if roomba is not None:
        try:
            last = RobotCommand.of(roomba_reported_state(roomba))
        except Exception:  # noqa: BLE001
            last = RobotCommand()
        snapshot[COMMAND_KEY] = {
            "command": last.command, "initiator": last.initiator, "time": last.time,
        }
    return snapshot


def _in_open_cycle(snapshot: dict[str, Any] | None) -> bool:
    if not snapshot:
        return False
    return (snapshot.get("cycle") or "none") != "none"


async def _async_warn_if_swallowed(
    hass: HomeAssistant, entry: RoombaConfigEntry, what: str,
    before: dict[str, Any] | None = None,
    resend: Callable[[], Awaitable[Any]] | None = None,
    *,
    resent: bool = False,
) -> None:
    """Report when a command was taken and no mission opened. `resend` sends it once more,
    if the robot gave no reason.

    Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
    """
    data = loaded_data(entry)
    prime = data is not None and data.connection_type is ConnectionType.CLOUD_ONLY
    if (data is None or data.roomba is None) and not prime:
        return
    grace = _PRIME_SWALLOWED_COMMAND_GRACE_SEC if prime else _SWALLOWED_COMMAND_GRACE_SEC

    waited = 0.0
    halts = data.halts if data is not None else 0
    last_command = command_watch.last_command(entry)
    status: MissionStatus | None = None
    log = data.command_watches if data is not None else None

    def _record(outcome: str) -> None:
        if log is not None:
            log.append({
                "at": dt_util.utcnow().isoformat(timespec="seconds"),
                "command": what,
                "generation": "prime" if prime else "classic",
                "outcome": outcome,
                "waited_sec": round(waited, 1),
                "resent": resent,
                "phase": status.phase or None if status is not None else None,
                "not_ready": status.not_ready if status is not None else None,
                "error": status.error if status is not None else None,
            })

    while True:
        step = min(_SWALLOW_POLL_SEC, max(grace - waited, 0.0))
        await command_watch.sleep(step)
        waited += step
        status = command_watch.mission_status(entry)
        if status is None:
            if prime and command_watch.topic_prefix_changed(entry):
                # No verdict: the robot may have taken it or not.
                _record("prefix_changed")
                _LOGGER.info(
                    "%s: the robot's MQTT topic prefix changed while this command "
                    "was watched; not sending it again. Whether it arrived is "
                    "unknown; the entry reloads.", what,
                )
            return
        if (data is not None and data.halts != halts) or command_watch.halted_since(entry, last_command):
            # Stopped or sent home since: sending the start again would undo that.
            _record("halted")
            return
        if status.is_open or waited >= grace:
            break

    if status.is_open:
        if _in_open_cycle(before):
            _record("open_mission")
            _record_open_cycle_start(entry, what, before)
        else:
            _record("started")
        return

    # Why: docs/development/actions.md#in-an-open-mission-nobody-can-tell

    not_ready = status.not_ready
    err = status.error

    if (
        resend is not None
        and not resent
        and not not_ready
        and not err
        and not command_watch.frozen(entry)
    ):
        _record("resent")
        _LOGGER.info(
            "%s was accepted by the robot but no mission started within %ds; "
            "sending it once more.", what, round(waited),
        )
        try:
            await resend()
        except Exception as exc:  # noqa: BLE001 - background task
            robot_logger(_LOGGER, entry).warning("%s: sending it again failed: %s", what, exc)
            return
        await _async_warn_if_swallowed(hass, entry, what, before, None, resent=True)
        return

    _record("not_delivered")

    # In words, as the sensors show them.
    _detail = ""
    with contextlib.suppress(Exception):
        label = error_label(err, prime=prime) if err else None
        if label:
            _detail += f" Error {err} is {label!r}."
        refusal = not_ready_entry(not_ready, "en").get("label") if not_ready else None
        if refusal:
            _detail += f" notReady {not_ready} is {refusal!r}."

    # No reason is said as such, not as a diagnosis.
    if not_ready or err:
        _advice = (
            " The robot's reason is in notReady and error; the readiness "
            "and error sensors show it too."
        )
    else:
        _advice = (
            " The robot gave no reason. It ignores a command without one "
            "when a region-targeted start is sent while it is away from "
            "its dock or the map version is stale. If neither applies and "
            "the iRobot app cannot start it either, the robot has stopped "
            "acting on commands; pressing CLEAN on the robot, or restarting "
            "it, clears that."
        )
    robot_logger(_LOGGER, entry).warning(
        "%s was accepted by the robot but no mission started within %ds%s "
        "(phase=%r, notReady=%r, error=%r).%s%s",
        what,
        round(waited),
        ", also after sending it again" if resent else "",
        status.phase or None,
        not_ready,
        err,
        _detail,
        _advice,
    )
    command_watch.fire_not_delivered(
        hass, entry, what, status, waited_sec=waited, resent=resent,
    )

    # Only noted: nothing more is sent or fired.
    while waited < _LATE_WATCH_SEC:
        await command_watch.sleep(_SWALLOW_POLL_SEC * 5)
        waited += _SWALLOW_POLL_SEC * 5
        late = command_watch.mission_status(entry)
        if late is None:
            return
        if late.is_open:
            status = late
            _record("started_late")
            _LOGGER.info(
                "%s: the mission began %ds after the command after all.",
                what, round(waited),
            )
            return


def watch_for_swallowed_command(
    hass: HomeAssistant, entry: Any, what: str,
    before: dict[str, Any] | None = None,
    resend: Callable[[], Awaitable[Any]] | None = None,
) -> None:
    """Report later if `what` was taken and nothing started. The caller does not wait.

    Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
    """
    if entry is None or not hasattr(entry, "async_create_background_task"):
        return
    options = getattr(entry, "options", None)
    if not (
        options.get(CONF_RESEND_SWALLOWED, DEFAULT_RESEND_SWALLOWED)
        if isinstance(options, Mapping) else DEFAULT_RESEND_SWALLOWED
    ):
        resend = None
    entry.async_create_background_task(
        hass,
        _async_warn_if_swallowed(hass, entry, what, before, resend),
        name=f"roomba_plus_swallow_watch_{entry.entry_id}",
    )


async def async_send_watched(
    hass: HomeAssistant, entry: Any, what: str, send: Callable[[], Awaitable[Any]],
) -> Any:
    """Send a command that should start a mission, and watch that it does. Returns what
    `send` returns.

    Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
    """
    before = _mission_snapshot(entry) if entry is not None else None
    result = await send()
    if before is not None and not _in_open_cycle(before) and result is not False:
        watch_for_swallowed_command(hass, entry, what, before, send)
    return result


def _record_open_cycle_start(
    entry: RoombaConfigEntry, what: str, before: dict[str, Any] | None
) -> None:
    """Keep a start sent into an open mission, with the state before and after.

    Why: docs/development/actions.md#in-an-open-mission-nobody-can-tell
    """
    after = _mission_snapshot(entry)
    data = loaded_data(entry)
    log = data.region_starts_in_open_cycle if data is not None else None
    record = {
        "at": dt_util.utcnow().isoformat(timespec="seconds"),
        "what": what,
        "grace_sec": _SWALLOWED_COMMAND_GRACE_SEC,
        "before": before,
        "after": after,
    }
    if log is not None:
        log.append(record)
    _LOGGER.info(
        "%s was sent while a mission was open (phase %r -> %r). Whether "
        "the robot took it cannot be told from the state yet; recorded "
        "in the diagnostics under region_starts_in_open_cycle.",
        what,
        (before or {}).get("phase"),
        (after or {}).get("phase"),
    )


def _unwrap_stringified_list(
    names: list[str], known: set[str] | None = None
) -> list[str]:
    """A list that arrived as its own printed form, restored. Only when it is clearly one: a
    room called "[Attic]" stays a room.

    Why: docs/development/actions.md#names-are-taken-as-people-write-them
    """
    import ast as _ast  # noqa: PLC0415

    known = known or set()

    if len(names) != 1:
        return names
    only = names[0].strip()

    # The whole text first: a room can have a comma in its name.
    if "," in only and only not in known:
        parts = [part.strip() for part in only.split(",")]
        if all(parts) and all(part in known for part in parts):
            _LOGGER.debug(
                "clean_room: room_name was comma-separated, split into "
                "%d name(s)", len(parts),
            )
            return parts

    if not (only.startswith("[") and only.endswith("]")):
        return names
    try:
        parsed = _ast.literal_eval(only)
    except (ValueError, SyntaxError):
        return names
    if isinstance(parsed, (list, tuple)) and all(
        isinstance(x, str) for x in parsed
    ):
        _LOGGER.debug(
            "clean_room: room_name arrived as a rendered list, unwrapped "
            "to %d name(s)", len(parsed),
        )
        return [str(x) for x in parsed]
    return names


def _run_suction_level(backend: Any, config_entry: Any, raw: Any) -> int | None:
    """The suction level of this start, by name or number. Refused when the robot has no such
    level. The select stays as it is.
    """
    if raw in (None, ""):
        return None
    if not isinstance(backend, PrimeRoomCleaning):
        raise ServiceValidationError(
            "Only Prime robots take a suction level per run",
            translation_domain=DOMAIN, translation_key="suction_level_prime_only",
        )
    levels = suction_levels(config_entry)
    text = str(raw).strip()
    level = next((value for value, name in levels.items() if name == text), None)
    if level is None and text.isdigit() and int(text) in levels:
        level = int(text)
    if level is None:
        raise ServiceValidationError(
            f"{raw} is not one of this robot's suction levels",
            translation_domain=DOMAIN, translation_key="not_a_suction_level",
            translation_placeholders={"fan_speed": str(raw)},
        )
    return level


_MIN_BATTERY = vol.Any(
    vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
    vol.All(cv.string, vol.Lower, vol.In([MIN_BATTERY_AUTO])),
)


def _battery_needed(
    config_entry: RoombaConfigEntry, entity_id: str, value: Any, rooms: list[Room] | None,
) -> int:
    """The battery to wait for: a percentage, or `auto` from the robot's own missions."""
    if value != MIN_BATTERY_AUTO:
        return int(value)
    from .sensor_rooms import _compute_room_time_estimates  # noqa: PLC0415

    def _minutes(room: Room) -> float | None:
        try:
            values = _compute_room_time_estimates(config_entry, [room.name])
        except Exception:  # noqa: BLE001 -- no estimate, no rate
            robot_logger(_LOGGER, config_entry).debug(
                "min_battery auto: no estimate for %s", room.name, exc_info=True,
            )
            return None
        sec = values[0] if values else None
        return sec / 60 if isinstance(sec, (int, float)) and sec else None

    store: MissionStore | None = config_entry.runtime_data.mission_store
    needed = needed_battery(list(store.records) if store is not None else [], rooms, _minutes)
    if needed is None:
        raise ServiceValidationError(
            f"{entity_id} has no finished missions that tell what these rooms "
            "need, and no time estimate for them; give min_battery as a percentage.",
            translation_domain=DOMAIN,
            translation_key="min_battery_unknown",
            translation_placeholders={"entity_id": entity_id},
        )
    return needed


async def _async_start_or_wait(
    config_entry: RoombaConfigEntry, entity_id: str, call: ServiceCall,
    rooms: tuple[list[str], list[Room]] | None, start: Callable[[], Awaitable[None]],
) -> None:
    """Start now, or once the battery covers `rooms`, given as shown and as the missions know
    them. None is the whole home.
    """
    value = call.data.get(ATTR_MIN_BATTERY)
    if value is None:
        await start()
        return
    needed = _battery_needed(config_entry, entity_id, value, rooms[1] if rooms else None)
    data = config_entry.runtime_data
    if data.battery_wait is None:
        data.battery_wait = BatteryWait(call.hass, config_entry)
    await data.battery_wait.async_start_when_charged(
        needed,
        call.data.get(ATTR_MAX_WAIT, DEFAULT_MAX_WAIT_MIN),
        call.data.get(ATTR_AFTER_MAX_WAIT, AFTER_START),
        rooms[0] if rooms else None,
        start,
    )


def _room_as_recorded(config_entry: RoombaConfigEntry, backend: Any, room_id: str, shown: str) -> Room:
    """A room id as the mission records know it: Prime keeps the id, Classic the account's
    name, not one given in Roomba+.
    """
    pmap, _, unqualified = room_id.rpartition("/")
    kind = "zid" if unqualified.startswith(ZID_PREFIX) else "rid"
    bare = unqualified.removeprefix(ZID_PREFIX)
    if isinstance(backend, PrimeRoomCleaning):
        return Room(bare, shown)
    cloud = config_entry.runtime_data.cloud_coordinator
    name = CommandRegionNames(cloud, pmap or None).name(Region(id=bare, type=kind))
    if not name:
        stored = (config_entry.options.get(CONF_SMART_ZONE_DATA) or {}).get(bare) or {}
        name = stored.get("name") if isinstance(stored, dict) else None
    return Room(bare, str(name or shown))


async def _rooms_to_wait_for(
    config_entry: Any, backend: Any, entity_id: str, room_names: list[str],
) -> tuple[list[str], list[Room]]:
    """The rooms as the robot names them and as its missions know them. Checked now.

    Why: docs/development/actions.md#what-can-be-refused-is-refused-at-once
    """
    _, room_ids, available = await _matched_rooms(backend, entity_id, room_names)
    by_id: dict[str, str] = {}
    for name, room_id in available.items():
        by_id.setdefault(room_id, name)
    shown = [by_id.get(room_id, room_id) for room_id in room_ids]
    return shown, [
        _room_as_recorded(config_entry, backend, room_id, name)
        for room_id, name in zip(room_ids, shown, strict=True)
    ]


async def _matched_rooms(
    backend: Any, entity_id: str, room_names: list[str],
) -> tuple[list[str], list[str], dict[str, str]]:
    """The names as asked, their ids and the robot's rooms by name, or a refusal.

    Why: docs/development/actions.md#names-are-taken-as-people-write-them
    """
    from .room_cleaning import match_room_names  # noqa: PLC0415

    available = await backend.available_rooms()
    if not available:
        raise ServiceValidationError(
            # No cause is given: Roomba+ does not know it.
            f"No rooms with names could be found for {entity_id}. If the "
            "rooms are named in the iRobot app, a diagnostics download "
            "shows what Roomba+ can see; otherwise finish a mapping run "
            "and name the rooms in the app first.",
            translation_domain=DOMAIN,
            translation_key="no_rooms_configured",
            translation_placeholders={"entity_id": entity_id},
        )

    room_names = _unwrap_stringified_list(room_names, set(available))
    # The map of ids that name none.
    bare_map = getattr(backend, "bare_map", None)
    bare_map = bare_map if isinstance(bare_map, str) else None
    room_ids, unknown = match_room_names(available, room_names, bare_map)
    if not room_ids and not unknown:
        # An empty list would send a command that cleans nowhere.
        raise ServiceValidationError(
            "No rooms to clean — provide at least one room name.",
            translation_domain=DOMAIN,
            translation_key="no_rooms_resolved",
        )
    if unknown:
        # Why: docs/development/room-commands.md#a-zone-goes-out-as-a-zone
        try:
            zones = await backend.zones_by_name()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("clean_room: no zones for %s", entity_id, exc_info=True)
            zones = {}
        if zones:
            available = {**zones, **available}
            room_ids, unknown = match_room_names(available, room_names, bare_map)

    if unknown:
        raise ServiceValidationError(
            f"Unknown room(s) for {entity_id}: {', '.join(unknown)}. "
            f"Known rooms: {', '.join(sorted(available))}.",
            translation_domain=DOMAIN,
            translation_key="unknown_rooms",
            translation_placeholders={
                "entity_id": entity_id,
                "rooms": ", ".join(unknown),
                "known": ", ".join(sorted(available)),
            },
        )

    return room_names, room_ids, available


async def _async_clean_rooms_via_backend(
    backend: Any,
    entity_id: str,
    room_names: list[str],
    ordered: bool,
    per_room_two_pass: list[bool | None],
    call: ServiceCall,
    per_room_extras: dict[str, list[Any]] | None = None,
) -> None:
    """Send a start for rooms, on either generation, and watch it.

    Why: docs/development/actions.md#a-setting-per-room-else-one-for-all-else-the-robots-own
    """
    room_names, room_ids, _available = await _matched_rooms(backend, entity_id, room_names)

    caller_two_pass: bool | None = call.data.get(ATTR_TWO_PASS)

    caller_mode_name: str | None = call.data.get(ATTR_CLEANING_MODE)
    _mode_table = _modes_for_backend(backend)
    caller_mode: int | None = (
        _mode_table.get(caller_mode_name) if caller_mode_name else None
    )
    def _two_pass_for(index: int) -> bool | None:
        """The room's own value, else that of the call. Not by `or`: a `False` for the room
        counts.
        """
        if index < len(per_room_two_pass) and per_room_two_pass[index] is not None:
            return per_room_two_pass[index]
        return caller_two_pass

    two_pass = [_two_pass_for(i) for i in range(len(room_ids))]

    _LOGGER.info(
        "clean_room: %s → rooms=%s (via %s)",
        entity_id, room_ids, type(backend).__name__,
    )
    _extras = dict(per_room_extras or {})
    # An unknown name leaves the robot its own setting.
    if ATTR_CLEANING_MODE in _extras:
        _extras[ATTR_CLEANING_MODE] = [
            _mode_table.get(name) if name else None
            for name in _extras[ATTR_CLEANING_MODE]
        ]

    def _per_room_or_global(key: str, fallback: Any) -> list[Any] | None:
        """The rooms' own values, else that of the call for every room."""
        values = _extras.get(key) or []
        resolved = [
            values[i] if i < len(values) and values[i] is not None else fallback
            for i in range(len(room_ids))
        ]
        return resolved if any(v is not None for v in resolved) else None

    _scrub = call.data.get(ATTR_SMART_SCRUB)
    _wetness_raw = call.data.get(ATTR_RUN_PAD_WETNESS)
    _wetness = int(_wetness_raw) if _wetness_raw not in (None, "") else None

    _entry = getattr(backend, "_config_entry", None) or getattr(
        backend, "_data", None
    )
    _suction = _run_suction_level(
        backend, getattr(backend, "_config_entry", None), call.data.get(ATTR_RUN_SUCTION_LEVEL),
    )
    _before = _mission_snapshot(_entry) if _entry is not None else None

    # One entry for each room: a short list is not filled up.
    _modes = _per_room_or_global(ATTR_CLEANING_MODE, caller_mode)
    _scrubs = _per_room_or_global(ATTR_SMART_SCRUB, _scrub)
    _wetnesses = _per_room_or_global(ATTR_RUN_PAD_WETNESS, _wetness)

    async def _send() -> None:
        await backend.clean_rooms(
            room_ids, ordered=ordered, two_pass=two_pass,
            operating_mode=_modes,
            smart_scrub=_scrubs,
            pad_wetness=_wetnesses,
            gentle=_per_room_or_global(ATTR_GENTLE, None),
            suction_level=[_suction] * len(room_ids) if _suction is not None else None,
        )

    await _send()

    watch_for_swallowed_command(call.hass, _entry, "clean_room", _before, _send)


def _classic_zone_ids(config_entry: RoombaConfigEntry, names: list[str]) -> list[str]:
    """Zone ids for names on a Classic robot, or a refusal. The names are those of the zone
    select, matched as `clean_room` matches rooms.
    """
    from .room_cleaning import match_room_names  # noqa: PLC0415

    coordinator = config_entry.runtime_data.cloud_coordinator
    available: dict[str, str] = {}
    if coordinator is not None and coordinator.data is not None:
        regions = coordinator.regions
        rooms = [r.id for r in regions] if isinstance(regions, list) else []
        reachable = {
            k: v for k, v in config_entry.options.items() if k != CONF_SMART_ZONE_HIDDEN}
        for zone in coordinator.zones or []:
            zid = zone.id
            if not zid:
                continue
            # A hidden zone is not in the select but can be cleaned.
            shown = classic_zone_name(zid, zone.name, reachable, rooms)
            if shown is not None:
                available.setdefault(shown, zid)
            # The old name still works after a rename.
            if zone.name:
                available.setdefault(zone.name, zid)
    zone_ids, missing = match_room_names(available, names)
    if missing:
        known = ", ".join(sorted(available)) or "(none on this map)"
        raise ServiceValidationError(
            f"Zone name(s) not found: {missing}. Known zones: {known}.",
            translation_domain=DOMAIN,
            translation_key="zone_name_not_found",
        )
    return zone_ids


async def async_handle_clean_zone(call: ServiceCall) -> None:
    """Clean zones, by their names or their ids, not both.

    Why: docs/development/room-commands.md#a-zone-goes-out-as-a-zone
    """
    hass = call.hass
    entity_ids: list[str] = call.data["entity_id"]

    raw_names: list[str] | None = call.data.get("zone_name")
    if isinstance(raw_names, list):
        raw_names = _unwrap_stringified_list(raw_names)
    raw_ids: list[str] | None = call.data.get("zone_id")

    if raw_names and raw_ids:
        raise ServiceValidationError(
            "Provide either zone_name or zone_id, not both.",
            translation_domain=DOMAIN,
            translation_key="zone_name_and_zone_id_conflict",
        )
    if not raw_names and not raw_ids:
        raise ServiceValidationError(
            "Provide either zone_name or zone_id.",
            translation_domain=DOMAIN,
            translation_key="zone_name_or_zone_id_required",
        )

    ent_reg = er.async_get(hass)
    for entity_id in entity_ids:
        entry = ent_reg.async_get(entity_id)
        if entry is None:
            raise ServiceValidationError(
                f"Entity {entity_id} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        config_entry: RoombaConfigEntry | None = hass.config_entries.async_get_entry(
            entry.config_entry_id or ""
        )
        if config_entry is None or config_entry.runtime_data is None:
            continue

        if raw_ids:
            zone_ids = [str(z) for z in raw_ids]
        elif config_entry.runtime_data.connection_type != ConnectionType.CLOUD_ONLY:
            zone_ids = _classic_zone_ids(config_entry, list(raw_names or []))
        else:
            # The map's names win. The last command fills gaps: it knows only what was cleaned.
            names_by_id: dict[str, str] = {}
            with contextlib.suppress(Exception):
                names_by_id.update(
                    prime_region_names_from_command(config_entry.runtime_data)
                )
            names_by_id.update(config_entry.runtime_data.prime_room_names or {})
            # A number is something else on another map. The map the robot is on comes last and wins.
            by_map = prime_names_by_map(config_entry.runtime_data)
            if len(by_map) > 1:
                here = prime_map_here(config_entry.runtime_data)
                on_a_map = {rid for names in by_map.values() for rid in names}
                names_by_id = {
                    (f"{here}/{rid}" if here else rid): name
                    for rid, name in names_by_id.items() if rid not in on_a_map
                }
                for map_id in sorted(by_map, key=lambda m: m == here):
                    names_by_id.update({
                        f"{map_id}/{rid}": name for rid, name in by_map[map_id].items()
                    })

            # The names hold rooms too: a room sent as a zone cleans nothing. Without known zones
            # all names are taken.
            _zone_only = {
                str(z)
                for z in (getattr(config_entry, "options", None) or {}).get(
                    "discovered_zone_ids", ()
                )
            }
            if _zone_only:
                names_by_id = {
                    zid: name
                    for zid, name in names_by_id.items()
                    if str(zid).rsplit("/", 1)[-1] in _zone_only
                }

            names_to_ids = {name: zid for zid, name in names_by_id.items()}
            zone_ids = []
            missing = []
            for name in raw_names or []:
                zid = names_to_ids.get(name)
                if zid is None:
                    missing.append(name)
                else:
                    zone_ids.append(zid)
            if missing:
                known = ", ".join(sorted(names_to_ids)) or "(none on this map)"
                raise ServiceValidationError(
                    f"Zone name(s) not found: {missing}. Known zones: {known}.",
                    translation_domain=DOMAIN,
                    translation_key="zone_name_not_found",
                )

        backend = async_get_room_cleaning_backend(config_entry, hass)
        if backend is None:
            continue

        if any("/" in zid for zid in zone_ids) and not all("/" in zid for zid in zone_ids):
            # `clean_rooms` finds the map, or refuses.
            zone_ids = [zid.rsplit("/", 1)[-1] for zid in zone_ids]
        prefixed = [
            "/".join([*zid.split("/")[:-1], f"{ZID_PREFIX}{zid.split('/')[-1]}"])
            for zid in zone_ids
        ]


        mode_name: str | None = call.data.get(ATTR_CLEANING_MODE)
        caller_mode: int | None = (
            _modes_for_backend(backend).get(mode_name) if mode_name else None
        )

        _LOGGER.info(
            "clean_zone: %s -> zones=%s mode=%s (via %s)",
            entity_id, zone_ids, mode_name or "unset", type(backend).__name__,
        )
        # Left out when not given: they would override the settings of the robot.
        scrub = call.data.get(ATTR_SMART_SCRUB)
        # A select in a dialog gives text, the robot wants a number.
        _wetness_raw = call.data.get(ATTR_RUN_PAD_WETNESS)
        wetness = int(_wetness_raw) if _wetness_raw not in (None, "") else None
        suction = _run_suction_level(
            backend, config_entry, call.data.get(ATTR_RUN_SUCTION_LEVEL),
        )

        _two_pass_raw = call.data.get(ATTR_TWO_PASS)
        # One value for each zone: lists go by position.
        def _each(value: Any, count: int = len(prefixed)) -> list[Any] | None:
            return [value] * count if value is not None else None

        # Why: docs/development/actions.md#what-can-be-refused-is-refused-at-once
        _send_zones = functools.partial(
            backend.clean_rooms,
            list(prefixed),
            operating_mode=_each(caller_mode),
            smart_scrub=_each(scrub),
            pad_wetness=_each(wetness),
            two_pass=_each(bool(_two_pass_raw) if _two_pass_raw is not None else None),
            suction_level=_each(suction),
        )
        _start = functools.partial(_async_send_zones_watched, hass, config_entry, _send_zones)

        waiting = None
        if call.data.get(ATTR_MIN_BATTERY) is not None:
            shown = (
                [str(n) for n in raw_names]
                if raw_names and len(raw_names) == len(zone_ids) else list(zone_ids)
            )
            waiting = (shown, [
                _room_as_recorded(config_entry, backend, zone, name)
                for zone, name in zip(prefixed, shown, strict=True)
            ])
        await _async_start_or_wait(config_entry, entity_id, call, waiting, _start)


async def _async_send_zones_watched(
    hass: HomeAssistant, config_entry: Any, send: Callable[[], Awaitable[Any]],
) -> None:
    """Send the start for zones and watch it. The state before is taken here, when it goes
    out.
    """
    before = _mission_snapshot(config_entry)
    await send()
    watch_for_swallowed_command(hass, config_entry, "clean_zone", before, send)


async def async_handle_clean_room(call: ServiceCall) -> None:
    """Clean rooms by name, with settings for all or for each.

    Why: docs/development/actions.md#what-an-action-takes
    """
    hass = call.hass
    entity_ids: list[str] = call.data["entity_id"]

    raw_room_name = call.data.get(ATTR_ROOM_NAME)
    if isinstance(raw_room_name, list):
        raw_room_name = _unwrap_stringified_list(raw_room_name)
    raw_room_passes: list[dict[str, Any]] | None = call.data.get(ATTR_ROOM_PASSES)

    if raw_room_name is not None and raw_room_passes is not None:
        raise ServiceValidationError(
            "Provide either room_name or room_passes, not both.",
            translation_domain=DOMAIN,
            translation_key="room_name_and_room_passes_conflict",
        )
    if raw_room_name is None and raw_room_passes is None:
        raise ServiceValidationError(
            "Provide either room_name or room_passes.",
            translation_domain=DOMAIN,
            translation_key="room_name_or_room_passes_required",
        )

    if raw_room_passes is not None:
        room_names: list[str] = [r["name"] for r in raw_room_passes]
        # By position, None where the room has none of its own.
        per_room_two_pass: list[bool | None] = [
            r.get(ATTR_TWO_PASS) for r in raw_room_passes
        ]
        per_room_extras: dict[str, list[Any]] = {
            key: [r.get(key) for r in raw_room_passes]
            for key in (
                ATTR_CLEANING_MODE, ATTR_SMART_SCRUB, ATTR_RUN_PAD_WETNESS,
                ATTR_GENTLE,
            )
        }
    else:
        room_names = (
            [raw_room_name]
            if isinstance(raw_room_name, str)
            else list(raw_room_name or [])
        )
        per_room_two_pass = [None] * len(room_names)
        per_room_extras = {}

    ordered: bool = call.data[ATTR_ORDERED]

    ent_reg = er.async_get(hass)

    for entity_id in entity_ids:
        entry = ent_reg.async_get(entity_id)
        if entry is None:
            raise ServiceValidationError(
                f"Entity {entity_id} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        config_entry: RoombaConfigEntry | None = hass.config_entries.async_get_entry(entry.config_entry_id or "")
        if config_entry is None:
            raise ServiceValidationError(
                f"No config entry for {entity_id}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        # Why: docs/development/actions.md#whether-a-robot-can-clean-rooms-is-asked-of-its-backend
        backend = async_get_room_cleaning_backend(config_entry, hass)
        if backend is None:
            raise ServiceValidationError(
                f"{entity_id} does not support room cleaning. Classic robots need a "
                "finalized Smart Map (i7, s9, j-series or Braava jet m6) with cloud "
                "credentials configured; Prime robots need a saved map. Check that "
                "the map is saved in the iRobot app.",
                translation_domain=DOMAIN,
                translation_key="not_smart_map",
            )

        # Why: docs/development/actions.md#what-can-be-refused-is-refused-at-once
        if isinstance(backend, PrimeRoomCleaning) and any(
            value is not None for value in per_room_extras.get(ATTR_GENTLE, [])
        ):
            raise ServiceValidationError(
                "Only Classic robots take gentle mode per room",
                translation_domain=DOMAIN, translation_key="gentle_classic_only",
            )

        start = functools.partial(
            _async_clean_rooms_via_backend,
            backend, entity_id, room_names, ordered, per_room_two_pass, call,
            per_room_extras,
        )
        waiting_rooms = None
        if call.data.get(ATTR_MIN_BATTERY) is not None:
            _run_suction_level(
                backend, getattr(backend, "_config_entry", None),
                call.data.get(ATTR_RUN_SUCTION_LEVEL),
            )
            waiting_rooms = await _rooms_to_wait_for(config_entry, backend, entity_id, room_names)
        await _async_start_or_wait(config_entry, entity_id, call, waiting_rooms, start)


async def async_handle_cancel_waiting_start(call: ServiceCall) -> None:
    """Drop a start that waits for the battery or for sensors: `start_timeout` with `reason:
    cancelled`. Nothing waiting is no error, it may just have gone. `vacuum.stop` leaves it
    alone.
    """
    hass = call.hass
    entity_ids: list[str] = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    ent_reg = er.async_get(hass)
    for eid in entity_ids:
        entry_reg = ent_reg.async_get(eid)
        if entry_reg is None:
            raise ServiceValidationError(
                f"Entity {eid} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": str(eid)},
            )
        config_entry = hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
        data = loaded_data(config_entry)
        if data is None:
            continue
        wait = data.battery_wait
        if wait is not None and wait.cancel_by_request():
            continue
        blocking = data.blocking_manager
        if blocking is not None:
            blocking.cancel_by_request()


async def async_handle_smart_start(call: ServiceCall) -> None:
    """Start once the blocking sensors allow it."""
    hass = call.hass
    entity_ids: list[str] = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    rooms: list[str] | None = call.data.get(ATTR_ROOMS)
    override: bool = call.data.get(ATTR_OVERRIDE_BLOCKING, False)

    ent_reg = er.async_get(hass)

    for eid in entity_ids:
        entry_reg = ent_reg.async_get(eid)
        if entry_reg is None:
            raise ServiceValidationError(
                f"Entity {eid} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",translation_placeholders={"entity_id": str(eid)}
            )
        config_entry = hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
        if config_entry is None:
            raise ServiceValidationError(
                f"No config entry for {eid}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": eid},
            )

        if rooms and async_get_room_cleaning_backend(config_entry) is None:
            raise ServiceValidationError(
                f"{eid} does not support room targeting. Classic robots need a "
                "finalized Smart Map (i7, s9, j-series or Braava jet m6); Prime "
                "robots need a saved map.",
                translation_domain=DOMAIN,
                translation_key="not_smart_map",
            )
        await _async_start_or_wait(
            config_entry, eid, call,
            await _rooms_to_wait_for(
                config_entry, async_get_room_cleaning_backend(config_entry), eid, rooms,
            ) if rooms and call.data.get(ATTR_MIN_BATTERY) is not None else None,
            functools.partial(_async_smart_start_now, hass, config_entry, eid, rooms, override),
        )


async def _async_smart_start_now(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, eid: str,
    rooms: list[str] | None, override: bool,
) -> None:
    """The start itself: through the blocking sensors where there are some."""
    data: RoombaData = config_entry.runtime_data
    if data.blocking_manager is not None:
        if rooms and not override and data.blocking_manager.blocking_entities:
            # Checked now: a start that waits must not fail on a name later.
            await _matched_rooms(
                async_get_room_cleaning_backend(config_entry), eid, rooms,
            )
        await data.blocking_manager.check_and_start(rooms, override)
    elif rooms:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CLEAN_ROOM,
            {"entity_id": eid, ATTR_ROOM_NAME: rooms},
            blocking=True,
        )
    elif data.connection_type == ConnectionType.CLOUD_ONLY:
        # A paused mission is carried on.
        assert data.prime_robot is not None  # noqa: S101
        _prime = data.prime_robot
        verb = start_verb(config_entry)
        _ok = await async_send_watched(
            hass, config_entry, "smart_start",
            lambda: _prime.send_simple_command(verb),
        )
        record_command(config_entry, verb, {"command": verb}, ok=bool(_ok))
        raise_if_not_delivered(_ok, verb)
    elif data.roomba is not None:
        _roomba = data.roomba
        await async_send_watched(
            hass, config_entry, "smart_start",
            lambda: _roomba.send_command("start"),
        )


async def async_handle_clean_overdue_rooms(call: ServiceCall) -> None:
    """Clean the overdue rooms, the most overdue first. None overdue: does nothing.

    Why: docs/development/actions.md#overdue-and-dirty-rooms-go-through-clean_room
    """
    hass = call.hass
    entity_ids: list[str] = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    max_rooms: int | None = call.data.get("max_rooms")

    ent_reg = er.async_get(hass)
    for eid in entity_ids:
        entry_reg = ent_reg.async_get(eid)
        if entry_reg is None:
            raise ServiceValidationError(
                f"Entity {eid} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",translation_placeholders={"entity_id": str(eid)}
            )
        config_entry = hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
        if config_entry is None:
            raise ServiceValidationError(
                f"No config entry for {eid}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": eid},
            )
        data: RoombaData = config_entry.runtime_data
        if async_get_room_cleaning_backend(config_entry) is None:
            raise ServiceValidationError(
                f"{eid} does not support room targeting. Classic robots need a "
                "finalized Smart Map -- EPHEMERAL-tier robots (900-series) cannot "
                "clean individual rooms; Prime robots need a saved map.",
                translation_domain=DOMAIN,
                translation_key="not_smart_map",
            )
        ms = data.mission_store
        if ms is None:
            continue

        # The same names as the sensor for overdue rooms.
        region_map, umf_regions = region_maps_for(data)
        config = config_entry.options.get(CONF_ROOM_SCHEDULE) or {}
        merged = ms.rooms_overdue_merged(
            config, dt_util.now().isoformat(),
            region_map=region_map, umf_regions=umf_regions,
            gone=prime_rooms_gone(data),
        )
        overdue = sorted(
            (n for n, i in merged.items() if i["status"] == "overdue"),
            key=lambda n: merged[n]["overdue_factor"] or 0,
            reverse=True,
        )
        if max_rooms:
            overdue = overdue[: int(max_rooms)]
        if not overdue:
            _LOGGER.info(
                "clean_overdue_rooms: nothing overdue for %s — no-op", eid
            )
            continue
        overdue = _route_optimize_order(data, overdue, region_map)
        _LOGGER.info(
            "clean_overdue_rooms: starting %s for %s "
            "(overdue-selected, route-ordered)",
            overdue, eid,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CLEAN_ROOM,
            {"entity_id": eid, ATTR_ROOM_NAME: overdue},
            blocking=True,
        )


def _route_optimize_order(
    data: "RoombaData",
    room_names: list[str],
    region_map: dict[str, str],
) -> list[str]:
    """The rooms in the order of the way: from the dock to the nearest, and on from there.
    Rooms without a known place come last. As given when the map is not aligned.

    Why: docs/development/actions.md#overdue-and-dirty-rooms-go-through-clean_room
    """
    if len(room_names) < 2:
        return room_names
    aligner = data.umf_aligner
    if aligner is None or not aligner.aligned:
        return room_names
    try:
        centroids_by_rid = aligner.room_centroids_umf()
        dock = aligner.pose_to_umf(0.0, 0.0)
    except Exception:  # noqa: BLE001 — routing is a bonus, never a blocker
        return room_names
    if not centroids_by_rid or dock is None:
        return room_names

    name_to_rid = {name: rid for rid, name in region_map.items()}
    positioned = [
        (n, centroids_by_rid[name_to_rid[n]])
        for n in room_names
        if name_to_rid.get(n) in centroids_by_rid
    ]
    unpositioned = [n for n in room_names if n not in {p[0] for p in positioned}]
    if len(positioned) < 2:
        return room_names

    ordered: list[str] = []
    cx, cy = dock
    remaining = positioned[:]
    while remaining:
        i = min(
            range(len(remaining)),
            key=lambda k: (remaining[k][1][0] - cx) ** 2
            + (remaining[k][1][1] - cy) ** 2,
        )
        name, (cx, cy) = remaining.pop(i)
        ordered.append(name)
    return ordered + unpositioned


_SMART_ORDER_MIN_MISSIONS = 10


async def _send_simple(robot: Any, verb: str) -> Any:
    return await robot.send_simple_command(verb)


async def async_handle_auto_clean_dirty_rooms(call: ServiceCall) -> None:
    """Clean the dirty rooms, the dirtiest first. None known to be dirty: the whole home.

    Why: docs/development/actions.md#overdue-and-dirty-rooms-go-through-clean_room
    """
    hass = call.hass
    entity_ids: list[str] = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    max_rooms: int | None = call.data.get("max_rooms")

    ent_reg = er.async_get(hass)
    for eid in entity_ids:
        entry_reg = ent_reg.async_get(eid)
        if entry_reg is None:
            raise ServiceValidationError(
                f"Entity {eid} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",translation_placeholders={"entity_id": str(eid)}
            )
        config_entry = hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
        if config_entry is None:
            raise ServiceValidationError(
                f"No config entry for {eid}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": eid},
            )
        data: RoombaData = config_entry.runtime_data
        if async_get_room_cleaning_backend(config_entry) is None:
            raise ServiceValidationError(
                f"{eid} does not support room targeting. Classic robots need a "
                "finalized Smart Map -- EPHEMERAL-tier robots (900-series) cannot "
                "clean individual rooms; Prime robots need a saved map.",
                translation_domain=DOMAIN,
                translation_key="not_smart_map",
            )
        # The robot rates its rooms itself and sends the threshold.
        if data.prime_robot is not None:
            backend = async_get_room_cleaning_backend(config_entry, hass)
            scores = await async_read_prime_clean_scores(hass, config_entry, backend)
            room_ids = [
                qualified_room_id(data, rid) for rid, _score in dirty_rooms(scores)
            ]
            if max_rooms:
                room_ids = room_ids[: int(max_rooms)]
            if room_ids and backend is not None:
                _LOGGER.info(
                    "auto_clean_dirty_rooms: starting rooms %s for %s "
                    "(the robot's own scores)", room_ids, eid,
                )
                await async_send_watched(
                    hass, config_entry, "auto_clean_dirty_rooms",
                    functools.partial(backend.clean_rooms, room_ids),
                )
                continue

        ms = data.mission_store
        rps = data.robot_profile_store

        _rm, _umf = region_maps_for(data)
        region_map: dict[str, str] = _rm or (_umf or {})

        candidates: list[str] = []
        if ms is not None and rps is not None:
            # By map, else a room cleaned on another one counts as never cleaned. Late import:
            # sensor_rooms leads back here through the package.

            visit_counts = ms.room_visit_counts(
                region_map, None, regions_by_pmap_for(data)
            )
            cloud = data.cloud_coordinator
            relative = rps.room_dirt.relative(cloud.active_pmap_id if cloud else None)
            qualifying = []
            for rid, rel in relative.items():
                name = region_map.get(rid, rid)
                if rel < 1.0:
                    continue
                if visit_counts.get(name, 0) < _SMART_ORDER_MIN_MISSIONS:
                    continue
                qualifying.append((rel, name))
            qualifying.sort(reverse=True)                # dirtiest first
            candidates = [name for _, name in qualifying]

        if max_rooms:
            candidates = candidates[: int(max_rooms)]

        if not candidates:
            _LOGGER.info(
                "auto_clean_dirty_rooms: no room passes the dirt-index "
                "trust gate for %s — whole-house fallback", eid,
            )
            if data.prime_robot is not None:
                verb = start_verb(config_entry)
                _ok = await async_send_watched(
                    hass, config_entry, "auto_clean_dirty_rooms",
                    functools.partial(_send_simple, data.prime_robot, verb),
                )
                record_command(config_entry, verb, {"command": verb}, ok=bool(_ok))
                raise_if_not_delivered(_ok, verb)
            elif data.roomba is not None:
                await async_send_watched(
                    hass, config_entry, "auto_clean_dirty_rooms",
                    functools.partial(data.roomba.send_command, "start"),
                )
            continue

        candidates = _route_optimize_order(data, candidates, region_map)
        _LOGGER.info(
            "auto_clean_dirty_rooms: starting %s for %s "
            "(dirt-selected, route-ordered)",
            candidates, eid,
        )
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CLEAN_ROOM,
            {"entity_id": eid, ATTR_ROOM_NAME: candidates},
            blocking=True,
        )


# What iRobot counts too. It has no counter for the battery and the Braava pads.
_RESET_PART_TO_CLOUD_ROLE: dict[str, str] = {
    "filter":         IROBOT_PART_ROLE_FILTER,
    "brush":          IROBOT_PART_ROLE_MAIN_BRUSH,
    "side_brush":     IROBOT_PART_ROLE_SIDE_BRUSH,
    "clean_base_bag": IROBOT_PART_ROLE_CLEAN_BASE_BAG,
}


def _unknown_replacement_parts(store: MaintenanceStore) -> list[str]:
    """Ids the cloud counts like a part to replace, with no role known."""
    return sorted(
        str(part_id)
        for part_id, record in (store.cloud_parts or {}).items()
        if not record.get("role")
        and record.get("count_type") == "minutes"
        and record.get("counter_category") == "replacement"
    )


async def _async_push_part_reset_to_cloud(
    config_entry: Any, data: "RoombaData", part: str
) -> None:
    """Tell iRobot's cloud of a replacement too; `counter` 0 means new. The reset here is
    already stored, so a failure is only logged.
    """
    role = _RESET_PART_TO_CLOUD_ROLE.get(part)
    if role is None:
        return
    cc = data.cloud_coordinator
    store = data.maintenance_store
    if cc is None or store is None:
        return
    record = store.cloud_part_by_role(role)
    part_id = record.get("part_id") if record is not None else None
    if not part_id:
        if unknown := _unknown_replacement_parts(store):
            _LOGGER.warning(
                "The %s reset is saved in Home Assistant but not sent to iRobot: "
                "its cloud counts parts Roomba+ does not know (ids %s). Reset the "
                "part in the iRobot app too, and please report the ids",
                part, ", ".join(unknown),
            )
        return
    try:
        result = await cc.api.set_robot_part_counter(data.blid, str(part_id), 0)
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "The %s reset is saved in Home Assistant but did not reach iRobot "
            "(part %s). Reset the part in the iRobot app too",
            part, part_id,
        )
        _LOGGER.debug("reset_%s: the cloud call failed", part, exc_info=True)
        return
    # 0 means accepted, but nothing changed.
    if not result.get("num_parts"):
        _LOGGER.warning(
            "The %s reset is saved in Home Assistant, but iRobot applied it to "
            "no part (part %s). Reset the part in the iRobot app too",
            part, part_id,
        )
        return
    _LOGGER.info(
        "reset_%s: recorded in iRobot cloud (part_id=%s)", part, part_id
    )
    await cc.async_request_refresh()


async def async_forget_old_battery(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
    """Forget what was learned about the old battery's capacity."""
    data = loaded_data(config_entry)
    profile = data.robot_profile_store if data is not None else None
    if profile is not None:
        profile.forget_battery_readings()
        await profile.async_save(hass, config_entry.entry_id)


#: The actions are other names for `maintenance_done`.
_RESET_ITEM: dict[str, str] = {
    "filter": f"replace.{IROBOT_PART_ROLE_FILTER}",
    "brush": f"replace.{IROBOT_PART_ROLE_MAIN_BRUSH}",
    "battery": "replace.battery",
    "pad": "replace.pad",
    "wheel": "clean.wheel",
    "contact": "clean.contact",
    "bin": "clean.bin",
}


async def _handle_reset_service(
    hass: HomeAssistant, call: ServiceCall, part: str
) -> None:
    """`reset_…`: `maintenance_done` for that entry. One the list does not show, such as the
    bin, goes to the store.
    """
    for tracker in _maintenance_trackers(call):
        item_id = _RESET_ITEM[part]
        item = tracker.item(item_id)
        if item is None and item_id.startswith("replace."):
            # Two parts of one role: which one was changed is not known.
            role = item_id.split(".", 1)[1]
            same = [i for i in tracker.items if i.action == "replace" and i.part == role]
            if len(same) > 1:
                raise ServiceValidationError(
                    f"{call.service}: the robot has {len(same)} parts of this kind; "
                    "mark the one changed with maintenance_done",
                    translation_domain=DOMAIN,
                    translation_key="reset_ambiguous",
                    translation_placeholders={"items": ", ".join(i.id for i in same)},
                )
            item = same[0] if same else None
        if item is not None:
            await tracker.async_done(item.id, via="action")
        else:
            await _async_reset_in_store(hass, tracker.config_entry, part)


def reset_hours(data: RoombaData) -> int | None:
    """The robot's running time at a reset; on Prime None unless it can be trusted."""
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        coordinator = data.prime_status_coordinator
        meter, why = prime_runtime_hours(coordinator.data if coordinator is not None else None)
        return meter if meter is not None and why is None else None
    return lifetime_hours(data.roomba_reported_state())


async def _async_reset_in_store(hass: HomeAssistant, config_entry: RoombaConfigEntry, part: str) -> None:
    """A reset the list does not show: store, event, signal."""
    data: RoombaData = config_entry.runtime_data
    store = data.maintenance_store
    if store is None:
        raise ServiceValidationError(
            f"Maintenance store not available for {config_entry.title}",
            translation_domain=DOMAIN,
            translation_key="maintenance_store_unavailable",
            translation_placeholders={"entity_id": str(config_entry.title)},
        )
    if part in ("wheel", "contact", "bin"):
        getattr(store, f"reset_{part}_cleaning")()
        hours: int | None = None
    else:
        hours = reset_hours(data)
        getattr(store, f"reset_{part}")(hours or 0)
    await store.async_save(hass, config_entry.entry_id)
    if part == "battery":
        await async_forget_old_battery(hass, config_entry)
    _fire_maintenance_reset_event(hass, config_entry, part, hours)
    _async_signal_maintenance_changed(hass, config_entry)


async def _handle_inspect_reset_service(
    hass: HomeAssistant, call: ServiceCall, component: str
) -> None:
    """`reset_…_cleaning`: see `_handle_reset_service`."""
    await _handle_reset_service(hass, call, component)


async def async_handle_reset_robot_profile(call: ServiceCall) -> None:
    """Forget all that was learned about the robot, after a move for example. The missions
    stay.
    """
    entity_ids: list[str] = call.data.get("entity_id", [])
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]

    ent_reg = er.async_get(call.hass)

    for eid in entity_ids:
        entry_reg = ent_reg.async_get(eid)
        if entry_reg is None:
            _LOGGER.warning("reset_robot_profile: entity not found: %s", eid)
            continue
        config_entry = call.hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
        if config_entry is None:
            _LOGGER.warning("reset_robot_profile: config entry not found for %s", eid)
            continue

        data: RoombaData = config_entry.runtime_data
        rps = data.robot_profile_store
        if rps is None:
            robot_logger(_LOGGER, config_entry).warning("reset_robot_profile: RobotProfileStore not available for %s", eid)
            continue

        await rps.async_reset(call.hass, config_entry.entry_id)
        _LOGGER.info("reset_robot_profile: executed for %s", eid)


async def async_handle_debug_capture_start(call: ServiceCall) -> None:
    """Begin to keep debug lines (debug_capture.py)."""
    minutes = int(call.data.get("minutes", DEBUG_DEFAULT_MINUTES))
    get_debug_capture(call.hass).start(call.hass, minutes)
    _LOGGER.info(
        "Roomba+ debug capture started for %d minutes; the lines are kept in "
        "memory, redacted, until roomba_plus.debug_capture_get.", minutes,
    )


async def async_handle_debug_capture_stop(call: ServiceCall) -> dict[str, Any]:
    """Stop, and return what was kept."""
    capture = get_debug_capture(call.hass)
    capture.stop()
    return capture.report()


async def async_handle_debug_capture_get(call: ServiceCall) -> dict[str, Any]:
    """The lines kept so far."""
    return get_debug_capture(call.hass).report()


def _recording_entries(call: ServiceCall) -> list[tuple[str, Any]]:
    """(entity id, loaded entry) for every robot the call targets."""
    found: list[tuple[str, Any]] = []
    for entity_id in call.data["entity_id"]:
        entry = _resolve_config_entry_from_entity(call.hass, entity_id, call.service)
        if entry.domain != DOMAIN:
            raise ServiceValidationError(
                f"{call.service}: {entity_id} is not a Roomba+ vacuum",
                translation_domain=DOMAIN, translation_key="not_a_roomba_plus_vacuum",
                translation_placeholders={"entity_id": str(entity_id)},
            )
        if loaded_data(entry) is None:
            raise ServiceValidationError(
                f"{call.service}: {entity_id} is not loaded",
                translation_domain=DOMAIN, translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": str(entity_id)},
            )
        if all(entry is not other for _, other in found):
            found.append((entity_id, entry))
    return found


def _recordings_of(call: ServiceCall) -> list[tuple[str, mission_recorder.MissionRecording]]:
    """Each targeted robot's recording, or an error naming the first without one."""
    kept = mission_recorder.recordings(call.hass)
    found = []
    for entity_id, entry in _recording_entries(call):
        recording = kept.get(entry.entry_id)
        if recording is None:
            raise ServiceValidationError(
                f"{call.service}: nothing recorded for {entity_id}",
                translation_domain=DOMAIN, translation_key="no_mission_recording",
                translation_placeholders={"entity_id": str(entity_id)},
            )
        found.append((entity_id, recording))
    return found


async def async_handle_mission_recording_start(call: ServiceCall) -> None:
    """Record what each robot reports. All are checked first, so either all start or none."""
    targets = _recording_entries(call)
    minutes = int(call.data.get("minutes", mission_recorder.DEFAULT_MINUTES))
    integration = await async_get_integration(call.hass, DOMAIN)
    version = str(integration.version or "") or None
    for _entity_id, entry in targets:
        mission_recorder.async_start(call.hass, entry, minutes, version)
        robot_logger(_LOGGER, entry).info(
            "Mission recording started for %d minutes; kept in memory until "
            "roomba_plus.mission_recording_get.", minutes,
        )


async def async_handle_mission_recording_stop(call: ServiceCall) -> dict[str, Any]:
    """Stop, and return what was recorded, by vacuum entity."""
    found = _recordings_of(call)
    for _entity_id, recording in found:
        recording.stop()
    return {entity_id: recording.report() for entity_id, recording in found}


async def async_handle_mission_recording_get(call: ServiceCall) -> dict[str, Any]:
    """What was recorded so far, by vacuum entity."""
    return {entity_id: recording.report() for entity_id, recording in _recordings_of(call)}


def _on_the_missions_map(
    config_entry: RoombaConfigEntry, entity_id: str, record: MissionRecord, rooms: list[str],
) -> list[str]:
    """The rooms as `clean_room` takes them, on the map of their mission: a name alone means
    the active map. Refused when the record does not tell the map.
    """
    data = config_entry.runtime_data
    on_map = record.requested_map_id or MissionStore.record_pmap_id(record)
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        ids = rooms_to_retry(record)
        by_map = prime_names_by_map(data)
        if not on_map:
            # A clean of the whole home names no map; its rooms often do.
            seen = {*ids, *map(str, record.rooms_cleaned or [])}
            homes = [mid for mid, names in by_map.items() if seen <= set(names)]
            if len(homes) == 1:
                on_map = homes[0]
            elif len(by_map) > 1:
                raise _retry_not_here(entity_id, rooms)
            else:
                return rooms
        zones = set(record.requested_zone_ids or [])
        named = list(prime_names_on_map(data, on_map).values())
        # By name only with one map and no two rooms of that name.
        by_id = len(by_map) > 1 or any(named.count(room) > 1 for room in rooms)
        return [
            f"{on_map}/{'zid_' if rid in zones else ''}{rid}" for rid in ids
        ] if by_id else rooms
    seen = {*rooms, *(record.zones or []), *(record.last_cleaned_rooms or [])}
    return _classic_rooms_on_map(data.cloud_coordinator, entity_id, on_map, rooms, seen)


def _retry_not_here(entity_id: str, rooms: list[str]) -> ServiceValidationError:
    return ServiceValidationError(
        f"retry_missed_rooms: {', '.join(rooms)} not on the current map ({entity_id})",
        translation_domain=DOMAIN, translation_key="retry_other_map",
        translation_placeholders={"rooms": ", ".join(rooms)},
    )


def _classic_rooms_on_map(
    cloud: IrobotCloudCoordinator | None, entity_id: str, on_map: str | None, rooms: list[str], seen: set[str],
) -> list[str]:
    """A Classic mission's rooms, stored by name, as ids. `seen`: all rooms it names."""
    maps = cloud.region_names_by_type if cloud is not None else None
    if not isinstance(maps, dict) or len(maps) < 2:
        return rooms
    if not on_map:
        homes = [
            mid for mid, kinds in maps.items()
            if seen <= {name for names in kinds.values() for name in names.values()}
        ]
        if len(homes) != 1:
            raise _retry_not_here(entity_id, rooms)
        on_map = homes[0]
    if on_map == (cloud.active_pmap_id if cloud is not None else None):
        return rooms
    by_name: dict[str, str] = {}
    for kind, prefix in (("rid", ""), ("zid", "zid_")):
        for rid, name in maps.get(on_map, {}).get(kind, {}).items():
            by_name.setdefault(name, f"{on_map}/{prefix}{rid}")
    if unknown := [room for room in rooms if room not in by_name]:
        raise ServiceValidationError(
            f"retry_missed_rooms: not on the mission's map: {', '.join(unknown)}",
            translation_domain=DOMAIN, translation_key="unknown_rooms",
            translation_placeholders={
                "entity_id": entity_id, "rooms": ", ".join(unknown),
                "known": ", ".join(sorted(by_name)) or "-",
            },
        )
    return [by_name[room] for room in rooms]


async def async_handle_retry_missed_rooms(call: ServiceCall) -> None:
    """Clean the rooms a mission left out, in its order: the last one unless `mission_id`
    names another. None left out is an error.
    """
    entity_id: str = call.data["entity_id"]
    mission_id: str | None = call.data.get("mission_id")

    entry_reg = er.async_get(call.hass).async_get(entity_id)
    if entry_reg is None:
        raise ServiceValidationError(
            f"retry_missed_rooms: entity not found: {entity_id}",
            translation_domain=DOMAIN, translation_key="entity_not_found",
            translation_placeholders={"entity_id": str(entity_id)},
        )
    config_entry = call.hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
    data = loaded_data(config_entry)
    store: MissionStore | None = data.mission_store if data is not None else None
    if config_entry is None or store is None:
        raise ServiceValidationError(
            f"retry_missed_rooms: no mission history for {entity_id}",
            translation_domain=DOMAIN, translation_key="no_mission_history",
            translation_placeholders={"entity_id": str(entity_id)},
        )
    record = store.find_by_id(mission_id) if mission_id else store.latest()
    if record is None:
        raise ServiceValidationError(
            f"retry_missed_rooms: mission not found for {entity_id}",
            translation_domain=DOMAIN, translation_key="mission_not_found",
            translation_placeholders={
                "entity_id": str(entity_id), "mission_id": str(mission_id or "-"),
            },
        )
    rooms = rooms_left_out(data, record)
    if not rooms:
        raise ServiceValidationError(
            f"retry_missed_rooms: the mission left no room out ({entity_id})",
            translation_domain=DOMAIN, translation_key="nothing_to_retry",
            translation_placeholders={"entity_id": str(entity_id)},
        )
    wanted = _on_the_missions_map(config_entry, entity_id, record, rooms)
    try:
        await call.hass.services.async_call(
            DOMAIN, SERVICE_CLEAN_ROOM,
            {"entity_id": entity_id, ATTR_ROOM_NAME: wanted, ATTR_ORDERED: True},
            blocking=True,
        )
    except ServiceValidationError as err:
        if wanted == rooms or err.translation_key != "unknown_rooms":
            raise
        raise _retry_not_here(entity_id, rooms) from err


async def async_handle_exclude_mission_from_learning(call: ServiceCall) -> dict[str, Any]:
    """Take a mission's room times out of the learned ones, or put them back. The mission
    stays. Answers with the time of each room before and after.
    """
    entity_id: str = call.data["entity_id"]
    mission_id: str = call.data["mission_id"]
    excluded: bool = call.data.get("excluded", True)

    ent_reg = er.async_get(call.hass)
    entry_reg = ent_reg.async_get(entity_id)
    if entry_reg is None:
        raise ServiceValidationError(f"exclude_mission_from_learning: entity not found: {entity_id}", translation_domain=DOMAIN, translation_key="entity_not_found", translation_placeholders={"entity_id": str(entity_id)})
    config_entry = call.hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
    if config_entry is None:
        raise ServiceValidationError(
            f"exclude_mission_from_learning: config entry not found for {entity_id}", translation_domain=DOMAIN, translation_key="config_entry_not_found", translation_placeholders={"entity_id": str(entity_id)}
        )
    data: RoombaData = config_entry.runtime_data
    profile = data.robot_profile_store
    cache = profile.room_estimate_cache if profile is not None else None
    runs = profile.room_runs if profile is not None else None
    store: MissionStore | None = data.mission_store
    record = store.find_by_id(mission_id) if store is not None else None
    keys = mission_keys(record) if record is not None else set()
    keys.add(f"id:{mission_id}")
    rooms = (
        set_excluded(cache, runs, keys, excluded)
        if isinstance(cache, dict) and isinstance(runs, list) else None
    )
    if rooms is None:
        raise ServiceValidationError(
            f"exclude_mission_from_learning: no learned room times for mission {mission_id}",
            translation_domain=DOMAIN, translation_key="mission_not_in_learning",
            translation_placeholders={"mission_id": str(mission_id)},
        )
    if any(r["changed"] for r in rooms) and profile is not None:
        await profile.async_save(call.hass, config_entry.entry_id)
    return {"mission_id": mission_id, "excluded": excluded, "rooms": rooms}


async def async_handle_explain_mission(call: ServiceCall) -> dict[str, Any]:
    """Why a mission was unusual, the last one unless `mission_id` is given. Reason, lifted
    robot and error are apart: all three can be true.
    """
    entity_id: str = call.data["entity_id"]
    mission_id: str | None = call.data.get("mission_id")

    ent_reg = er.async_get(call.hass)
    entry_reg = ent_reg.async_get(entity_id)
    if entry_reg is None:
        raise ServiceValidationError(f"explain_mission: entity not found: {entity_id}", translation_domain=DOMAIN, translation_key="entity_not_found", translation_placeholders={"entity_id": str(entity_id)})
    config_entry = call.hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
    if config_entry is None:
        raise ServiceValidationError(
            f"explain_mission: config entry not found for {entity_id}", translation_domain=DOMAIN, translation_key="config_entry_not_found", translation_placeholders={"entity_id": str(entity_id)}
        )

    data: RoombaData = config_entry.runtime_data
    mission_store: MissionStore | None = data.mission_store
    if mission_store is None:
        raise ServiceValidationError(f"explain_mission: no mission history for {entity_id}", translation_domain=DOMAIN, translation_key="no_mission_history", translation_placeholders={"entity_id": str(entity_id)})

    # "c_…" is a mission only the cloud has, as in the REST view.
    record_override = None
    if mission_id is not None and mission_id.startswith("c_"):
        from .api_views import _cloud_mission
        record_override = _cloud_mission(data, mission_id)
        if record_override is None:
            raise ServiceValidationError(
                f"explain_mission: mission not found for {entity_id} (id={mission_id})", translation_domain=DOMAIN, translation_key="mission_not_found", translation_placeholders={"entity_id": str(entity_id), "mission_id": str(mission_id)}
            )

    result = mission_store.explain_mission(
        None if record_override is not None else mission_id,
        record_override=record_override,
    )
    if result is None:
        raise ServiceValidationError(
            f"explain_mission: mission not found for {entity_id}"
            + (f" (id={mission_id})" if mission_id is not None else ""), translation_domain=DOMAIN, translation_key="mission_not_found", translation_placeholders={"entity_id": str(entity_id), "mission_id": str(mission_id) if mission_id is not None else "-"}
        )
    return dict(result)


def _query_entry(call: ServiceCall, service: str) -> Any:
    """The robot's config entry, loaded, or a validation error."""
    entry = _resolve_config_entry_from_entity(call.hass, call.data["entity_id"], service)
    if loaded_data(entry) is None:
        raise ServiceValidationError(
            f"{service}: {call.data['entity_id']} is not loaded",
            translation_domain=DOMAIN, translation_key="config_entry_not_found",
            translation_placeholders={"entity_id": str(call.data["entity_id"])},
        )
    return entry


async def async_handle_get_rooms(call: ServiceCall) -> dict[str, Any]:
    """The rooms the robot knows, and when the account's were read."""
    entry = _query_entry(call, SERVICE_GET_ROOMS)
    return {
        "rooms": mission_queries.rooms_of(call.hass, entry),
        "read_at": mission_queries.rooms_read_at(entry.runtime_data),
    }


async def async_handle_get_missions(call: ServiceCall) -> dict[str, Any]:
    """The newest stored missions."""
    entry = _query_entry(call, SERVICE_GET_MISSIONS)
    return {"missions": mission_queries.missions_of(
        entry.runtime_data, limit=call.data["limit"], days=call.data.get("days"),
    )}


async def async_handle_get_mission(call: ServiceCall) -> dict[str, Any]:
    """One stored mission in full."""
    entry = _query_entry(call, SERVICE_GET_MISSION)
    mission_id = call.data.get("mission_id")
    record = mission_queries.find_mission(entry.runtime_data, mission_id)
    if record is None:
        raise ServiceValidationError(
            f"get_mission: mission not found for {call.data['entity_id']}",
            translation_domain=DOMAIN, translation_key="mission_not_found",
            translation_placeholders={
                "entity_id": str(call.data["entity_id"]),
                "mission_id": str(mission_id) if mission_id is not None else "-",
            },
        )
    return mission_queries.mission_detail(entry.runtime_data, record)


async def async_handle_plan_clean(call: ServiceCall) -> dict[str, Any]:
    """What a clean would take, without starting it."""
    entry = _query_entry(call, SERVICE_PLAN_CLEAN)
    rooms = call.data.get(ATTR_ROOM_NAME)
    if isinstance(rooms, str):
        rooms = [rooms]
    return mission_queries.plan_clean(
        call.hass, entry, list(rooms) if rooms else None,
        end_by=call.data.get("end_by"),
    )


_CLEAN_SEQUENCE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Required("target_entity_id"): cv.entity_id,
    vol.Optional("require_completed", default=True): bool,
    vol.Optional("delay_minutes", default=0): vol.All(int, vol.Range(min=0, max=60)),
})


#: Running sequences of each entry, ended when it is unloaded.
_SEQUENCE_ENDS: dict[str, set[Callable[[], None]]] = {}


def _sequence_ends(entry: Any) -> set[Callable[[], None]]:
    ends = _SEQUENCE_ENDS.get(entry.entry_id)
    if ends is None:
        ends = _SEQUENCE_ENDS[entry.entry_id] = set()

        @callback
        def _on_unload() -> None:
            for end in list(_SEQUENCE_ENDS.pop(entry.entry_id, set())):
                end()

        entry.async_on_unload(_on_unload)
    return ends


#: States of a vacuum that is not, or not yet, on a mission.
_NOT_ON_A_MISSION = frozenset({"docked", "idle", "unavailable", "unknown"})


def _entries_of(hass: HomeAssistant, entity_ids: tuple[str, ...]) -> list[RoombaConfigEntry]:
    """The config entries of these entities, without those that have none."""
    registry = er.async_get(hass)
    found = (registry.async_get(entity_id) for entity_id in entity_ids)
    entries = (hass.config_entries.async_get_entry(e.config_entry_id or "") for e in found if e)
    return [entry for entry in entries if entry is not None]


async def async_handle_clean_sequence(
    call: ServiceCall
) -> None:
    """Start a second robot when the first has finished, once, after `delay_minutes`.
    `require_completed` false: also when it did not reach its dock.
    """
    hass = call.hass
    from homeassistant.helpers import entity_registry as er

    trigger_entity = call.data["entity_id"]
    target_entity  = call.data["target_entity_id"]
    require_completed = call.data.get("require_completed", True)
    delay_minutes     = int(call.data.get("delay_minutes", 0))

    reg = er.async_get(hass)
    for eid in (trigger_entity, target_entity):
        entry = reg.async_get(eid)
        if entry is None or entry.platform != DOMAIN or entry.domain != "vacuum":
            raise ServiceValidationError(
                f"Entity {eid} is not a roomba_plus vacuum entity", translation_domain=DOMAIN, translation_key="not_a_roomba_plus_vacuum", translation_placeholders={"entity_id": str(eid)}
            )

    _LOGGER.debug(
        "clean_sequence: registered — trigger=%s target=%s "
        "require_completed=%s delay=%dmin",
        trigger_entity, target_entity, require_completed, delay_minutes,
    )

    unsub_ref: list[Any] = []
    pending: list[Any] = []

    # Unloading either robot ends the sequence and a start that waits.
    entries = _entries_of(hass, (trigger_entity, target_entity))

    unique_entries = list({id(e): e for e in entries}.values())

    @callback
    def _end_sequence() -> None:
        while unsub_ref:
            unsub_ref.pop()()
        for task in pending:
            if not task.done():
                task.cancel()
        pending.clear()
        _forget()

    @callback
    def _forget() -> None:
        for _entry in unique_entries:
            _SEQUENCE_ENDS.get(_entry.entry_id, set()).discard(_end_sequence)

    for _entry in unique_entries:
        _sequence_ends(_entry).add(_end_sequence)

    async def _then_forget(coro: Any) -> None:
        try:
            await coro
        finally:
            _forget()

    def _start_task(coro: Any, name: str) -> None:
        if entries:
            pending.append(
                entries[0].async_create_background_task(hass, _then_forget(coro), name)
            )
        else:
            hass.async_create_task(coro, name=name)

    # A robot still at its dock has not finished anything yet: first it has to leave.
    current = hass.states.get(trigger_entity)
    left = current is not None and current.state not in _NOT_ON_A_MISSION

    @callback
    def _on_trigger_state_change(event: Any) -> None:
        nonlocal left
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        state_str = new_state.state
        if not left:
            left = state_str not in _NOT_ON_A_MISSION
            return
        should_fire = (
            state_str == "docked"
            or (state_str in ("idle", "error") and not require_completed)
        )
        if should_fire:
            while unsub_ref:
                unsub_ref.pop()()
            if delay_minutes > 0:
                _start_task(
                    _delayed_start(delay_minutes),
                    f"roomba_plus_clean_sequence_{target_entity}",
                )
            else:
                _start_task(
                    hass.services.async_call(
                        "vacuum", "start", {"entity_id": target_entity}
                    ),
                    f"roomba_plus_clean_sequence_imm_{target_entity}",
                )

    async def _delayed_start(delay_min: int) -> None:
        import asyncio as _asyncio
        await _asyncio.sleep(delay_min * 60)
        await hass.services.async_call(
            "vacuum", "start", {"entity_id": target_entity}
        )
        _LOGGER.info(
            "clean_sequence: started %s after %dmin delay (trigger: %s)",
            target_entity, delay_min, trigger_entity,
        )

    from homeassistant.helpers.event import async_track_state_change_event
    unsub = async_track_state_change_event(hass, [trigger_entity], _on_trigger_state_change)
    unsub_ref.append(unsub)


async def async_handle_set_quiet_hours(call: ServiceCall) -> None:
    """Set the quiet hours of the household: `start` and `end` for each day, or `ends_at`.

    Why: docs/development/actions.md#quiet-hours-belong-to-the-household
    """
    hass = call.hass
    entity_ids = call.data["entity_id"]
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    start, end = call.data.get("start"), call.data.get("end")
    ends_at = call.data.get("ends_at")

    if (start is None) != (end is None):
        raise ServiceValidationError(
            "Quiet hours need both a start and an end, or neither.",
            translation_domain=DOMAIN,
            translation_key="quiet_hours_incomplete",
        )
    if (start is None) == (ends_at is None):
        raise ServiceValidationError(
            "Give either a daily window (start and end) or a one-off "
            "ends_at -- the robot accepts exactly one of the two.",
            translation_domain=DOMAIN,
            translation_key="quiet_hours_ambiguous",
        )

    ent_reg = er.async_get(hass)
    for entity_id in entity_ids:
        entry_reg = ent_reg.async_get(entity_id)
        entry = (
            hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
            if entry_reg is not None else None
        )
        if entry is None:
            raise ServiceValidationError(
                f"Entity {entity_id} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",translation_placeholders={"entity_id": str(entity_id)}
            )
        data: RoombaData = entry.runtime_data
        rest = prime_rest(data)
        household = data.prime_household_id
        if rest is None or household is None:
            raise ServiceValidationError(
                f"{entity_id} is not a V4/Prime robot with a household.",
                translation_domain=DOMAIN,
                translation_key="quiet_hours_not_prime",translation_placeholders={"entity": str(entity_id)}
            )

        if ends_at is not None:
            from roombapy_prime.models.schedules_dnd import DNDEndsAt

            # In Home Assistant's time zone, not the computer's.
            when = ends_at if ends_at.tzinfo else dt_util.as_local(ends_at)
            body = DNDEndsAt(
                ends_at=int(dt_util.as_utc(when).timestamp() * 1000)
            ).to_json()
        else:
            from roombapy_prime.models.schedules_dnd import DNDDailySchedule

            # For mypy: checked above.
            assert start is not None and end is not None  # noqa: S101
            body = DNDDailySchedule(
                daily_start=start.hour * 60 + start.minute,
                daily_end=end.hour * 60 + end.minute,
            ).to_json()

        await rest.set_dnd_settings(household, body)
        robot_logger(_LOGGER, entry).warning(
            "Roomba+: wrote quiet hours %s for household %s. The robot "
            "accepting this setting is not the same as honouring it -- one "
            "Prime robot has been seen cleaning inside its own window. Keep "
            "any automation that depends on quiet hours in Home Assistant.",
            body, household,
        )


def async_register_services(hass: HomeAssistant) -> None:
    """Register all actions, once for all entries.

    Why: docs/development/actions.md#a-field-stands-in-three-places
    """
    # Late import: it leads back here through the package.
    from .prime_schedule_services import (  # noqa: PLC0415
        async_register_schedule_services,
    )

    async_register_schedule_services(hass)

    _RESET_SCHEMA = vol.Schema({vol.Required("entity_id"): cv.entity_ids})

    if not hass.services.has_service(DOMAIN, SERVICE_CLEAN_ROOM):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_CLEAN_ROOM,
            async_handle_clean_room,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                # The list first: `cv.string` would turn a list from a template into text.
                # Why: docs/development/actions.md#names-are-taken-as-people-write-them
                vol.Optional(ATTR_ROOM_NAME): vol.Any(
                    vol.All(cv.ensure_list, [cv.string]),
                    cv.string,
                ),
                vol.Optional(ATTR_TWO_PASS): cv.boolean,
                vol.Optional(ATTR_CLEANING_MODE): cv.string,
                vol.Optional(ATTR_SMART_SCRUB): cv.boolean,
                vol.Optional(ATTR_RUN_PAD_WETNESS): vol.Coerce(int),
                vol.Optional(ATTR_RUN_SUCTION_LEVEL): cv.string,
                vol.Optional(ATTR_ORDERED, default=True): cv.boolean,
                vol.Optional(ATTR_MIN_BATTERY): _MIN_BATTERY,
                vol.Optional(ATTR_MAX_WAIT, default=DEFAULT_MAX_WAIT_MIN): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=1440),
                ),
                vol.Optional(ATTR_AFTER_MAX_WAIT, default="start"): vol.In(["start", "cancel"]),
                # For example [{name: Kitchen, two_pass: true}, {name: Hall}].
                vol.Optional(ATTR_ROOM_PASSES): vol.All(cv.ensure_list, [
                    vol.Schema({
                        vol.Required("name"): cv.string,
                        vol.Optional(ATTR_TWO_PASS): cv.boolean,
                        vol.Optional(ATTR_CLEANING_MODE): cv.string,
                        vol.Optional(ATTR_SMART_SCRUB): cv.boolean,
                        vol.Optional(ATTR_RUN_PAD_WETNESS): vol.Coerce(int),
                        # For the whole robot there is a switch.
                        vol.Optional(ATTR_GENTLE): cv.boolean,
                    })
                ]),
            }),
            supports_response=SupportsResponse.NONE,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_CLEAN_ROOM)

    if not hass.services.has_service(DOMAIN, SERVICE_CLEAN_ZONE):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_CLEAN_ZONE,
            async_handle_clean_zone,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                # Exactly one: checked in the handler, which can say what is wrong.
                vol.Optional("zone_name"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("zone_id"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional(ATTR_CLEANING_MODE): cv.string,
                vol.Optional(ATTR_SMART_SCRUB): cv.boolean,
                vol.Optional(ATTR_RUN_PAD_WETNESS): vol.Coerce(int),
                vol.Optional(ATTR_RUN_SUCTION_LEVEL): cv.string,
                vol.Optional(ATTR_MIN_BATTERY): _MIN_BATTERY,
                vol.Optional(ATTR_MAX_WAIT, default=DEFAULT_MAX_WAIT_MIN): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=1440),
                ),
                vol.Optional(ATTR_AFTER_MAX_WAIT, default="start"): vol.In(["start", "cancel"]),
                vol.Optional(ATTR_TWO_PASS): cv.boolean,
            }),
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_CLEAN_ZONE)

    if not hass.services.has_service(DOMAIN, SERVICE_SET_QUIET_HOURS):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_SET_QUIET_HOURS,
            async_handle_set_quiet_hours,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                # Checked in the handler, which can say what is wrong.
                vol.Optional("start"): cv.time,
                vol.Optional("end"): cv.time,
                vol.Optional("ends_at"): cv.datetime,
            }),
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_SET_QUIET_HOURS)

    if not hass.services.has_service(DOMAIN, SERVICE_SMART_START):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_SMART_START,
            async_handle_smart_start,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Optional(ATTR_ROOMS): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional(ATTR_OVERRIDE_BLOCKING, default=False): cv.boolean,
                vol.Optional(ATTR_MIN_BATTERY): _MIN_BATTERY,
                vol.Optional(ATTR_MAX_WAIT, default=DEFAULT_MAX_WAIT_MIN): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=1440),
                ),
                vol.Optional(ATTR_AFTER_MAX_WAIT, default="start"): vol.In(["start", "cancel"]),
            }),
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_SMART_START)
    if not hass.services.has_service(DOMAIN, SERVICE_CANCEL_WAITING_START):
        register_guarded(hass,
            DOMAIN,
            SERVICE_CANCEL_WAITING_START,
            async_handle_cancel_waiting_start,
            schema=vol.Schema({vol.Required("entity_id"): cv.entity_ids}),
        )

    if not hass.services.has_service(DOMAIN, SERVICE_CLEAN_OVERDUE_ROOMS):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_CLEAN_OVERDUE_ROOMS,
            async_handle_clean_overdue_rooms,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Optional("max_rooms"): vol.All(
                    vol.Coerce(int), vol.Range(min=1)
                ),
            }),
        )
        _LOGGER.debug(
            "Registered %s.%s action", DOMAIN, SERVICE_CLEAN_OVERDUE_ROOMS
        )

    if not hass.services.has_service(DOMAIN, SERVICE_AUTO_CLEAN_DIRTY_ROOMS):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_AUTO_CLEAN_DIRTY_ROOMS,
            async_handle_auto_clean_dirty_rooms,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Optional("max_rooms"): vol.All(
                    vol.Coerce(int), vol.Range(min=1)
                ),
            }),
        )
        _LOGGER.debug(
            "Registered %s.%s action", DOMAIN, SERVICE_AUTO_CLEAN_DIRTY_ROOMS
        )

    for _part in ("filter", "brush", "battery", "pad"):
        svc = f"reset_{_part}"
        if not hass.services.has_service(DOMAIN, svc):
            _p = _part

            async def _make_reset_handler(
                call: ServiceCall, p: str = _p
            ) -> None:
                await _handle_reset_service(call.hass, call, p)

            register_guarded(hass, 
                DOMAIN,
                svc,
                _make_reset_handler,
                schema=_RESET_SCHEMA,
            )

    for _component in ("wheel", "contact", "bin"):
        svc = f"reset_{_component}_cleaning"
        if not hass.services.has_service(DOMAIN, svc):
            _c = _component

            async def _make_inspect_handler(
                call: ServiceCall, c: str = _c
            ) -> None:
                await _handle_inspect_reset_service(call.hass, call, c)

            register_guarded(hass, 
                DOMAIN,
                svc,
                _make_inspect_handler,
                schema=_RESET_SCHEMA,
            )

    if not hass.services.has_service(DOMAIN, "reset_robot_profile"):
        register_guarded(hass, 
            DOMAIN,
            "reset_robot_profile",
            async_handle_reset_robot_profile,
            schema=_RESET_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_CLEAN_SEQUENCE):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_CLEAN_SEQUENCE,
            async_handle_clean_sequence,
            schema=_CLEAN_SEQUENCE_SCHEMA,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_CLEAN_SEQUENCE)

    if not hass.services.has_service(DOMAIN, SERVICE_EXPLAIN_MISSION):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_EXPLAIN_MISSION,
            async_handle_explain_mission,
            schema=vol.Schema({
                vol.Required("entity_id"): ONE_ROBOT,
                vol.Optional("mission_id"): cv.string,
            }),
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_EXPLAIN_MISSION)

    if not hass.services.has_service(DOMAIN, SERVICE_EXCLUDE_MISSION_FROM_LEARNING):
        register_guarded(hass,
            DOMAIN,
            SERVICE_EXCLUDE_MISSION_FROM_LEARNING,
            async_handle_exclude_mission_from_learning,
            schema=vol.Schema({
                vol.Required("entity_id"): ONE_ROBOT,
                vol.Required("mission_id"): cv.string,
                vol.Optional("excluded", default=True): cv.boolean,
            }),
            supports_response=SupportsResponse.OPTIONAL,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_EXCLUDE_MISSION_FROM_LEARNING)

    if not hass.services.has_service(DOMAIN, SERVICE_DEBUG_CAPTURE_START):
        register_guarded(hass,
            DOMAIN,
            SERVICE_DEBUG_CAPTURE_START,
            async_handle_debug_capture_start,
            schema=vol.Schema({
                vol.Optional("minutes", default=DEBUG_DEFAULT_MINUTES): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=DEBUG_MAX_MINUTES),
                ),
            }),
        )
    if not hass.services.has_service(DOMAIN, SERVICE_DEBUG_CAPTURE_STOP):
        register_guarded(hass,
            DOMAIN,
            SERVICE_DEBUG_CAPTURE_STOP,
            async_handle_debug_capture_stop,
            schema=vol.Schema({}),
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_DEBUG_CAPTURE_GET):
        register_guarded(hass,
            DOMAIN,
            SERVICE_DEBUG_CAPTURE_GET,
            async_handle_debug_capture_get,
            schema=vol.Schema({}),
            supports_response=SupportsResponse.ONLY,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_MISSION_RECORDING_START):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MISSION_RECORDING_START,
            async_handle_mission_recording_start,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Optional("minutes", default=mission_recorder.DEFAULT_MINUTES): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=mission_recorder.MAX_MINUTES),
                ),
            }),
        )
    if not hass.services.has_service(DOMAIN, SERVICE_MISSION_RECORDING_STOP):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MISSION_RECORDING_STOP,
            async_handle_mission_recording_stop,
            schema=vol.Schema({vol.Required("entity_id"): cv.entity_ids}),
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_MISSION_RECORDING_GET):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MISSION_RECORDING_GET,
            async_handle_mission_recording_get,
            schema=vol.Schema({vol.Required("entity_id"): cv.entity_ids}),
            supports_response=SupportsResponse.ONLY,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_RETRY_MISSED_ROOMS):
        register_guarded(hass,
            DOMAIN,
            SERVICE_RETRY_MISSED_ROOMS,
            async_handle_retry_missed_rooms,
            schema=vol.Schema({
                vol.Required("entity_id"): ONE_ROBOT,
                vol.Optional("mission_id"): cv.string,
            }),
        )

    for _name, _handler, _schema in (
        (SERVICE_GET_ROOMS, async_handle_get_rooms, vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT,
        })),
        (SERVICE_GET_MISSIONS, async_handle_get_missions, vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT,
            vol.Optional("limit", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=200)),
            vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3650)),
        })),
        (SERVICE_GET_MISSION, async_handle_get_mission, vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT,
            vol.Optional("mission_id"): cv.string,
        })),
        (SERVICE_PLAN_CLEAN, async_handle_plan_clean, vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT,
            vol.Optional(ATTR_ROOM_NAME): vol.Any(cv.string, [cv.string]),
            vol.Optional("end_by"): cv.datetime,
        })),
    ):
        if not hass.services.has_service(DOMAIN, _name):
            register_guarded(hass,
                DOMAIN,
                _name,
                _handler,
                schema=_schema,
                supports_response=SupportsResponse.ONLY,
            )

    if not hass.services.has_service(DOMAIN, SERVICE_CREATE_BACKUP):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_CREATE_BACKUP,
            for_admins(async_handle_create_backup),
            schema=vol.Schema({vol.Required("entity_id"): ONE_ROBOT}),
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_CREATE_BACKUP)

    if not hass.services.has_service(DOMAIN, SERVICE_RESTORE_BACKUP):
        register_guarded(hass, 
            DOMAIN,
            SERVICE_RESTORE_BACKUP,
            for_admins(async_handle_restore_backup),
            schema=vol.Schema({
                vol.Required("entity_id"): ONE_ROBOT,
                vol.Required("path"): cv.string,
            }),
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug("Registered %s.%s action", DOMAIN, SERVICE_RESTORE_BACKUP)

    if not hass.services.has_service(DOMAIN, "advance_room"):
        register_guarded(hass, 
            DOMAIN,
            "advance_room",
            async_handle_advance_room,
            schema=vol.Schema({vol.Required("entity_id"): cv.entity_ids}),
        )
        _LOGGER.debug("Registered %s.advance_room action", DOMAIN)

    if not hass.services.has_service(DOMAIN, SERVICE_MAINTENANCE_DONE):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MAINTENANCE_DONE,
            async_handle_maintenance_done,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Required("item"): cv.string,
                vol.Optional("action"): vol.In(["replace", "clean"]),
            }),
        )
    if not hass.services.has_service(DOMAIN, SERVICE_MAINTENANCE_SNOOZE):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MAINTENANCE_SNOOZE,
            async_handle_maintenance_snooze,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Required("item"): cv.string,
                vol.Optional("days", default=1): vol.All(
                    vol.Coerce(float), vol.Range(min=0.04, max=90)
                ),
            }),
        )

    if not hass.services.has_service(DOMAIN, SERVICE_MAINTENANCE_FORGET_LEARNED):
        register_guarded(hass,
            DOMAIN,
            SERVICE_MAINTENANCE_FORGET_LEARNED,
            async_handle_maintenance_forget_learned,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Optional("item", default=[]): vol.All(cv.ensure_list, [cv.string]),
            }),
        )

    if not hass.services.has_service(DOMAIN, "run_favorite"):
        register_guarded(hass, 
            DOMAIN,
            "run_favorite",
            async_handle_run_favorite,
            schema=vol.Schema({
                vol.Required("entity_id"): cv.entity_ids,
                vol.Required("favorite_id"): cv.string,
            }),
        )
        _LOGGER.debug("Registered %s.run_favorite action", DOMAIN)


SERVICE_MAINTENANCE_DONE = "maintenance_done"
SERVICE_MAINTENANCE_SNOOZE = "maintenance_snooze"
SERVICE_MAINTENANCE_FORGET_LEARNED = "maintenance_forget_learned"


def _maintenance_trackers(call: ServiceCall) -> list[Any]:
    """The maintenance of every robot the call names, or a refusal."""
    trackers: list[Any] = []
    entity_ids = call.data["entity_id"]
    for entity_id in [entity_ids] if isinstance(entity_ids, str) else entity_ids:
        config_entry = _resolve_config_entry_from_entity(call.hass, entity_id, call.service)
        data = loaded_data(config_entry)
        tracker = data.maintenance if data is not None else None
        if config_entry.domain != DOMAIN or tracker is None:
            raise ServiceValidationError(
                f"{call.service}: no maintenance entries for {entity_id}",
                translation_domain=DOMAIN,
                translation_key="maintenance_store_unavailable",
                translation_placeholders={"entity_id": str(entity_id)},
            )
        if tracker not in trackers:
            trackers.append(tracker)
    return trackers


async def async_handle_maintenance_done(call: ServiceCall) -> None:
    """An entry was replaced or cleaned, as by its button; on Prime iRobot is told too.
    `action` says cleaned for a part, or replaced for a task.
    """
    for tracker in _maintenance_trackers(call):
        await tracker.async_done(call.data["item"], call.data.get("action"), via="action")


async def async_handle_maintenance_snooze(call: ServiceCall) -> None:
    """No reminder for an entry for some days."""
    for tracker in _maintenance_trackers(call):
        await tracker.async_snooze(call.data["item"], float(call.data["days"]))


async def async_handle_maintenance_forget_learned(call: ServiceCall) -> None:
    """Forget a part's learned interval, or all: undoes a reset made by mistake."""
    for tracker in _maintenance_trackers(call):
        await tracker.async_forget_learned(call.data.get("item") or ())


async def async_handle_run_favorite(call: ServiceCall) -> None:
    """Run a favorite by its id, on either generation.

    Why: docs/development/actions.md#a-favorite-is-called-by-its-id
    """
    hass = call.hass
    ent_reg = er.async_get(hass)
    favorite_id = call.data["favorite_id"]

    for entity_id in call.data["entity_id"]:
        entry = ent_reg.async_get(entity_id)
        if entry is None or entry.config_entry_id is None:
            continue
        config_entry = hass.config_entries.async_get_entry(entry.config_entry_id or "")
        if config_entry is None:
            continue
        if config_entry.runtime_data.connection_type is ConnectionType.CLOUD_ONLY:

            sent = await async_send_watched(
                hass, config_entry, "run_favorite",
                functools.partial(async_run_favorite, config_entry, favorite_id),
            )
        else:
            if not config_entry.runtime_data.has_cloud:
                raise ServiceValidationError(
                    "Favourites are stored in your iRobot account, so this "
                    "needs cloud credentials. Add them in the integration "
                    "options and the favourites will appear.",
                    translation_domain=DOMAIN,
                    translation_key="favorite_needs_cloud",
                )

            sent = await async_send_watched(
                hass, config_entry, "run_favorite",
                functools.partial(
                    async_run_classic_favorite, hass, config_entry, favorite_id
                ),
            )

        if not sent:
            # Deleted meanwhile, or empty.
            raise ServiceValidationError(
                f"No runnable favorite with id {favorite_id}",
                translation_domain=DOMAIN,
                translation_key="favorite_not_found",
                translation_placeholders={"favorite_id": str(favorite_id)},
            )


async def async_handle_advance_room(call: ServiceCall) -> None:
    """Move the room display on by one, when it is stuck. Only during a mission with a plan,
    and not while the robot cleans.
    """
    hass = call.hass
    ent_reg = er.async_get(hass)

    for entity_id in call.data["entity_id"]:
        entry = ent_reg.async_get(entity_id)
        if entry is None:
            raise ServiceValidationError(
                f"Entity {entity_id} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        config_entry: RoombaConfigEntry | None = hass.config_entries.async_get_entry(entry.config_entry_id or "")
        if config_entry is None:
            raise ServiceValidationError(
                f"No config entry for {entity_id}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": entity_id},
            )

        data: RoombaData = config_entry.runtime_data
        mts = data.mission_timer_store

        if mts is None:
            raise ServiceValidationError(
                f"{entity_id}: advance_room requires a SMART map robot with "
                "cloud credentials (i7/s9/j-series + iRobot account).",
                translation_domain=DOMAIN,
                translation_key="not_smart_map",
            )

        if mts.mission_id is None:
            _LOGGER.debug(
                "advance_room: no active mission for %s — ignored", entity_id
            )
            continue

        # Why: docs/development/prime-robots.md#shared-entities-read-one-translated-state
        if MissionStatus.now(data).phase == "run":
            _LOGGER.debug(
                "advance_room: robot in phase=run for %s — ignored (advance "
                "during transition phase only)",
                entity_id,
            )
            continue

        advanced = mts.advance_room(hass, config_entry.entry_id)
        if advanced:
            _LOGGER.info(
                "advance_room: advanced to room %d/%d (%s) for %s",
                mts.current_room_idx + 1,
                len(mts.planned_rooms),
                mts.current_room,
                entity_id,
            )
        else:
            _LOGGER.debug(
                "advance_room: already at last room for %s — ignored", entity_id
            )


def _resolve_config_entry_from_entity(
    hass: HomeAssistant, entity_id: str, service_name: str
) -> Any:
    """The entry of an entity, or a refusal that says why."""
    ent_reg = er.async_get(hass)
    entry_reg = ent_reg.async_get(entity_id)
    if entry_reg is None or entry_reg.config_entry_id is None:
        raise ServiceValidationError(
            f"{service_name}: entity not found or not a Roomba+ entity: {entity_id}",
            translation_domain=DOMAIN,
            translation_key="backup_entity_not_found",
            translation_placeholders={"entity_id": entity_id},
        )
    config_entry = hass.config_entries.async_get_entry(entry_reg.config_entry_id or "")
    if config_entry is None:
        raise ServiceValidationError(
            f"{service_name}: config entry not found for {entity_id}",
            translation_domain=DOMAIN,
            translation_key="backup_entity_not_found",
            translation_placeholders={"entity_id": entity_id},
        )
    return config_entry


def _write_backup_zip(
    backup_dir: str, filename: str, manifest: dict[str, Any], payloads: dict[str, dict[str, Any]]
) -> str:
    """A manifest and a file for each store, as ZIP. Blocks: run it in the executor."""
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    zip_path = str(Path(backup_dir) / filename)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        for prefix, data in payloads.items():
            zf.writestr(f"{prefix}.json", json.dumps(data, indent=2))
    return zip_path


def _read_backup_zip(zip_path: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Manifest and stores out of a ZIP. Blocks: run it in the executor."""
    if not Path(zip_path).is_file():
        raise HomeAssistantError(f"Backup file not found: {zip_path}", translation_domain=DOMAIN, translation_key="backup_not_found", translation_placeholders={"path": str(zip_path)})
    payloads: dict[str, dict[str, Any]] = {}
    manifest: dict[str, Any] = {}
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise HomeAssistantError(
                    f"Not a valid Roomba+ backup (missing manifest.json): {zip_path}", translation_domain=DOMAIN, translation_key="backup_invalid", translation_placeholders={"path": str(zip_path)}
                )
            manifest = json.loads(zf.read("manifest.json"))
            for _attr, prefix in _BACKUP_STORES:
                member = f"{prefix}.json"
                if member in names:
                    payloads[prefix] = json.loads(zf.read(member))
        if not all(isinstance(part, dict) for part in (manifest, *payloads.values())):
            raise ValueError("a part is not an object")
    except (zipfile.BadZipFile, ValueError) as exc:
        raise HomeAssistantError(
            f"Backup file is corrupt or not a ZIP: {zip_path}", translation_domain=DOMAIN, translation_key="backup_corrupt", translation_placeholders={"path": str(zip_path)}
        ) from exc
    return manifest, payloads


async def _async_prime_snapshot(config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """What the cloud holds of a Prime robot now. Each part on its own: one that fails is named
    and does not cost the others.

    Why: docs/development/actions.md#a-backup-holds-history-not-the-present
    """
    data = loaded_data(config_entry)
    rest = prime_rest(data)
    if rest is None:
        return {}

    snapshot: dict[str, Any] = {}
    failed: list[str] = []

    async def _capture(name: str, coro: Any) -> None:
        try:
            snapshot[name] = await coro
        except Exception:  # noqa: BLE001
            failed.append(name)
            _LOGGER.debug("roomba_plus: backup could not read %s", name, exc_info=True)

    await _capture("map_versions", rest.get_active_map_versions())
    await _capture("favorites", rest.get_favorites_raw())
    household = data.prime_household_id if data is not None else None
    if household:
        await _capture("schedules", rest.get_schedules(household))

    if failed:
        snapshot["incomplete"] = failed
    return snapshot


async def async_handle_create_backup(
    call: ServiceCall
) -> dict[str, Any]:
    """Write all that was stored for this robot into a ZIP, to move Home Assistant to another
    computer.

    Why: docs/development/actions.md#a-backup-holds-history-not-the-present
    """
    hass = call.hass
    entity_id: str = call.data["entity_id"]
    config_entry = _resolve_config_entry_from_entity(hass, entity_id, "create_backup")
    data: RoombaData = config_entry.runtime_data
    entry_id = config_entry.entry_id

    payloads: dict[str, dict[str, Any]] = {}
    included: list[str] = []
    excluded: list[str] = []
    for attr, prefix in _BACKUP_STORES:
        store: Store[dict[str, Any]] = Store(hass, _BACKUP_STORE_VERSION, f"{prefix}_{entry_id}")
        raw = await store.async_load()
        if raw is None:
            excluded.append(attr)
            continue
        payloads[prefix] = raw
        included.append(attr)

    prime_snapshot = await _async_prime_snapshot(config_entry)
    if prime_snapshot:
        payloads["prime_cloud"] = prime_snapshot
        included.append("prime_cloud")

    manifest = {
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "robot": {
            "blid": data.blid,
            "entry_id": entry_id,
            "map_capability": (
                data.map_capability.value
                if data.map_capability is not None
                else None
            ),
        },
        "included_stores": included,
        "excluded_stores_no_data": excluded,
    }

    backup_dir = hass.config.path("roomba_plus_backups")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"roomba_plus_backup_{entry_id}_{ts}.zip"

    zip_path = await hass.async_add_executor_job(
        _write_backup_zip, backup_dir, filename, manifest, payloads
    )
    _LOGGER.info(
        "create_backup: wrote %s (%d stores included, %d had no data)",
        zip_path, len(included), len(excluded),
    )
    return {
        "path": zip_path,
        "included_stores": included,
        "excluded_stores_no_data": excluded,
    }


async def async_handle_restore_backup(
    call: ServiceCall
) -> dict[str, Any]:
    """Write the stores back and load them again, without a restart."""
    hass = call.hass
    entity_id: str = call.data["entity_id"]
    path: str = call.data["path"]
    config_entry = _resolve_config_entry_from_entity(hass, entity_id, "restore_backup")
    data: RoombaData = config_entry.runtime_data
    entry_id = config_entry.entry_id

    manifest, payloads = await hass.async_add_executor_job(_read_backup_zip, path)
    made_from = (manifest.get("robot") or {}).get("blid")
    if made_from and made_from != data.blid:
        raise ServiceValidationError(
            "This backup is from another robot",
            translation_domain=DOMAIN, translation_key="backup_other_robot",
            translation_placeholders={"path": path},
        )

    restored: list[str] = []
    for attr, prefix in _BACKUP_STORES:
        if prefix not in payloads:
            continue
        store: Store[dict[str, Any]] = Store(hass, _BACKUP_STORE_VERSION, f"{prefix}_{entry_id}")
        await store.async_save(payloads[prefix])
        live_store = getattr(data, attr, None)
        if live_store is not None:
            await live_store.async_load(hass, entry_id)
        restored.append(attr)

    _LOGGER.info(
        "restore_backup: restored %d/%d stores from %s (exported_at=%s)",
        len(restored), len(_BACKUP_STORES), path,
        manifest.get("exported_at", "unknown"),
    )
    return {
        "restored_stores": restored,
        "manifest": manifest,
    }


