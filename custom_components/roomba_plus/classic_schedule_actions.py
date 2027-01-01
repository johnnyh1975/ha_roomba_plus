"""The schedule actions on a Classic robot.

Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
Why: docs/development/schedules.md#no-day-is-taken-silently
Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import commands, room_cleaning
from .classic_schedule_write import (
    LEGACY_KEY,
    MODERN_KEY,
    ScheduleFormatError,
    legacy_with_entry,
    legacy_without_day,
    schedule2_entry,
    schedule2_without_day,
    schedule_key,
    schedule_lock,
    SCHEDULE2_MAX_ENTRIES,
    SCHEDULE2_WEEKLY,
)
from .const import DOMAIN
from .reported_state import roomba_reported_state
from .schedule_parser import is_one_time, schedule2_command
from .schedules import (
    DAY_KEYS,
    SAME_DAY_GAP_H,
    classic_room_name,
    day_numbers,
    legacy_schedules,
    schedule2_index,
    schedule2_schedules,
)

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

# A missing roombapy must reach the repair notice, not fail this import.
try:
    from roombapy import RoombaConnectionError
except ImportError:  # pragma: no cover - environment

    class RoombaConnectionError(Exception):  # type: ignore[no-redef]
        """Never raised: without roombapy there is no robot."""

_LOGGER = logging.getLogger(__name__)

#: How long the robot has to report a schedule back. It usually takes a second or two.
CONFIRM_S: Final = 10.0
_POLL_S: Final = 0.25

#: The least a second clean on a day may be from another, in minutes: the app's three hours.
SCHEDULE2_MIN_GAP_MIN: Final = SAME_DAY_GAP_H * 60


def _reported(config_entry: RoombaConfigEntry) -> dict[str, Any]:
    return roomba_reported_state(config_entry.runtime_data.roomba)


def _state(config_entry: Any) -> tuple[str, Any]:
    reported = _reported(config_entry)
    key = schedule_key(reported)
    if key is None:
        raise ServiceValidationError(
            "This robot does not report a schedule, so there is nothing to write to.",
            translation_domain=DOMAIN, translation_key="no_robot_schedule",
        )
    current = copy.deepcopy(reported.get(key))
    if key == MODERN_KEY:
        return key, current if isinstance(current, list) else []
    return key, current if isinstance(current, dict) else {}


def _unsupported(field: str) -> ServiceValidationError:
    return ServiceValidationError(
        f"This robot's schedule has no field for {field}.",
        translation_domain=DOMAIN, translation_key="schedule_field_unsupported",
        translation_placeholders={"field": field},
    )


def _refuse_what_it_cannot_hold(
    key: str, call: dict[str, Any], *, enabled: bool, once: bool = False,
) -> None:
    """What the format cannot hold, each with its own message. `once`: the schedule to change
    is a one-time one and may stay so.
    """
    frequency = str(call.get("frequency") or "WEEKLY").upper()
    if frequency != "WEEKLY" and not (once and frequency == "ONCE"):
        raise ServiceValidationError(
            "This robot's schedule only repeats weekly.",
            translation_domain=DOMAIN, translation_key="schedule_only_weekly",
        )
    # Name and pad wetness have a field in neither format, rooms only in the modern one.
    unsupported = ["name", "pad_wetness"]
    if key != MODERN_KEY:
        unsupported.append("rooms")
    for field in unsupported:
        if call.get(field):
            raise _unsupported(field)
    if call.get("room_passes") and not call.get("rooms"):
        raise ServiceValidationError(
            "Rooms with their own settings (room_passes) need rooms too.",
            translation_domain=DOMAIN,
            translation_key="schedule_room_passes_without_rooms",
        )
    if key == LEGACY_KEY and not enabled:
        raise ServiceValidationError(
            "This robot's schedule cannot keep a cleaning that is off.",
            translation_domain=DOMAIN, translation_key="schedule_cannot_be_off",
        )


def _days(call: dict[str, Any]) -> list[int]:
    return sorted({DAY_KEYS.index(day) for day in call.get("days") or []})


def _day_names(days: set[int]) -> str:
    return ", ".join(DAY_KEYS[d] for d in day_numbers(list(days)))


def _day_taken(days: set[int]) -> ServiceValidationError:
    names = _day_names(days)
    return ServiceValidationError(
        f"Another schedule already cleans on these days: {names}.",
        translation_domain=DOMAIN, translation_key="schedule_day_taken",
        translation_placeholders={"days": names},
    )


def _entry_time(entry: Any) -> int | None:
    """An entry's start in minutes past midnight, None if the list hides it. Through the parser
    the list uses, so that a missing `min` is zero here too.
    """
    shown = schedule2_schedules([entry])
    if not shown:
        return None
    hour, minute = (int(x) for x in shown[0]["time"].split(":"))
    return hour * 60 + minute


def _too_close(entries: list[Any], days: set[int], hour: int, minute: int) -> set[int]:
    """The days in `days` with a clean nearer than the minimum gap to hour:minute."""
    want = hour * 60 + minute
    clash: set[int] = set()
    for entry in entries:
        shared = _entry_days(entry) & days
        when = _entry_time(entry)
        if shared and when is not None and abs(when - want) < SCHEDULE2_MIN_GAP_MIN:
            clash |= shared
    return clash


def _too_close_error(days: set[int]) -> ServiceValidationError:
    names = _day_names(days)
    hours = SCHEDULE2_MIN_GAP_MIN // 60
    return ServiceValidationError(
        f"Another clean is within {hours} h on these days: {names}. "
        "Same-day cleans must be at least that far apart.",
        translation_domain=DOMAIN, translation_key="schedule_too_close",
        translation_placeholders={"days": names, "hours": str(hours)},
    )


def _rejected(err: ScheduleFormatError) -> ServiceValidationError:
    return ServiceValidationError(
        str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected",
        translation_placeholders={"reason": str(err)},
    )


def _gone(schedule_id: str) -> ServiceValidationError:
    return ServiceValidationError(
        f"Schedule {schedule_id} no longer exists on the robot",
        translation_domain=DOMAIN, translation_key="schedule_id_gone",
        translation_placeholders={"schedule_id": schedule_id},
    )


def _schedule_id(call: dict[str, Any]) -> str:
    schedule_id = call.get("schedule_id")
    if not schedule_id:
        raise ServiceValidationError(
            "Name the schedule with schedule_id, as GET /schedules lists it.",
            translation_domain=DOMAIN, translation_key="schedule_id_required",
        )
    return str(schedule_id)


def _shown(key: str, schedule: Any, config_entry: Any = None) -> list[dict[str, Any]]:
    if key == MODERN_KEY:
        names = classic_room_name(config_entry) if config_entry is not None else None
        return schedule2_schedules(schedule, names)
    return legacy_schedules(schedule)


def _legacy_days(schedule: dict[str, Any]) -> set[int]:
    cycle = schedule.get("cycle")
    return {d for d in range(min(7, len(cycle))) if cycle[d] == "start"} if isinstance(cycle, list) else set()


def _entry_days(entry: Any) -> set[int]:
    """The days of an entry the list shows. A hidden one neither takes a day nor is changed."""
    if not schedule2_schedules([entry]):
        return set()
    days = entry["start"]["day"]
    return {d for d in days if isinstance(d, int)}


def _without_days(entries: list[Any], days: set[int]) -> list[Any]:
    """The entries without these days. Hidden ones stay as they are."""
    kept: list[Any] = []
    for entry in entries:
        if not _entry_days(entry):
            kept.append(entry)
            continue
        trimmed = [entry]
        for day in sorted(days):
            trimmed = schedule2_without_day(trimmed, day)
        kept.extend(trimmed)
    return kept


def _check_size(entries: list[Any]) -> None:
    if len(entries) > SCHEDULE2_MAX_ENTRIES:
        raise ServiceValidationError(
            f"This robot holds at most {SCHEDULE2_MAX_ENTRIES} schedules.",
            translation_domain=DOMAIN, translation_key="schedule_too_many",
            translation_placeholders={"max": str(SCHEDULE2_MAX_ENTRIES)},
        )


async def write_schedule(config_entry: RoombaConfigEntry, key: str, schedule: Any) -> bool:
    """Send the schedule; True once the robot reports it back."""
    roomba = config_entry.runtime_data.roomba
    if roomba is None:
        raise ServiceValidationError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        )
    before = copy.deepcopy(_reported(config_entry).get(key))
    try:
        await roomba.set_preference(key, schedule)
    except RoombaConnectionError as err:
        # The library's own message carries the robot's address.
        raise HomeAssistantError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        ) from err
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_S
    while True:
        now = _reported(config_entry).get(key)
        # A robot may store it in its own order or with its defaults.
        if now == schedule or now != before:
            return True
        if loop.time() >= deadline:
            _LOGGER.info(
                "roomba_plus: the robot has not reported the written schedule "
                "within %.0f s", CONFIRM_S,
            )
            return False
        await asyncio.sleep(_POLL_S)


def _answer(
    config_entry: Any, key: str, sent: Any, confirmed: bool, days: list[int], clock: str,
) -> dict[str, Any]:
    """The schedule with these days as stored, or as sent when nothing was reported, and all
    `ids` on them.

    Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
    """
    source = _reported(config_entry).get(key) if confirmed else sent
    wanted = {DAY_KEYS[d] for d in days}
    shown = _shown(key, source, config_entry)
    holding = [s for s in shown if wanted <= set(s["days"])]
    match = (
        next((s for s in holding if s["time"] == clock), None)
        or next(iter(holding), None)
        or next((s for s in shown if DAY_KEYS[day_numbers(days)[0]] in s["days"]), None)
    )
    if match is None and confirmed:
        # Not stored at all.
        return _answer(config_entry, key, sent, False, days, clock)
    # On `cleanSchedule` a call with three days makes three.
    ids = [s["id"] for s in shown if wanted & set(s["days"])]
    return {**(match or {"id": None}), "confirmed": confirmed, "ids": ids}


def _clock(call: dict[str, Any], fallback: str | None = None) -> tuple[int, int, str]:
    time = call.get("time")
    if time is not None:
        hour, minute = int(time.hour), int(time.minute)
    elif fallback:
        hour, minute = (int(x) for x in fallback.split(":"))
    else:  # pragma: no cover - the schema requires a time to create
        raise ServiceValidationError(
            "A time is required", translation_domain=DOMAIN,
            translation_key="schedule_time_required",
        )
    return hour, minute, f"{hour:02d}:{minute:02d}"


def _stored_regions(
    entry: Any,
) -> tuple[dict[tuple[str, str], dict[str, Any]], str | None]:
    """The whole `params` of the regions an entry holds, by `(type, id)`, and their map.

    Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
    """
    cmd = schedule2_command(entry)
    if not isinstance(cmd, dict):
        return {}, None
    stored: dict[tuple[str, str], dict[str, Any]] = {}
    for region in cmd.get("regions") or []:
        if not isinstance(region, dict):
            continue
        rid = region.get("region_id")
        kind = region.get("type")
        params = region.get("params")
        if isinstance(rid, str) and isinstance(kind, str) and isinstance(params, dict):
            stored[(kind, rid)] = copy.deepcopy(params)
    pmap = cmd.get("pmap_id")
    return stored, pmap if isinstance(pmap, str) else None


def _resolve_options(
    room_ids: list[str],
    lookup: dict[str, str],
    bare_map: str | None,
    room_passes: Any,
) -> dict[str, dict[str, Any]]:
    """Each `room_passes` option by the id of its room, through the same `match_room_names` as
    the rooms. One for a room that is not scheduled is refused.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for opt in room_passes or []:
        if not (isinstance(opt, dict) and opt.get("name")):
            continue
        name = str(opt["name"])
        matched, _unknown = room_cleaning.match_room_names(lookup, [name], bare_map)
        rid = matched[0] if matched else None
        if rid is None or rid not in room_ids:
            raise ServiceValidationError(
                f"A room with its own settings is not in the schedule: "
                f"{name}.",
                translation_domain=DOMAIN,
                translation_key="schedule_room_passes_unknown_room",
                translation_placeholders={"room": name},
            )
        by_id[rid] = opt
    return by_id


def _room_options(
    by_id: dict[str, dict[str, Any]], room_ids: list[str],
) -> tuple[list[bool | None] | None, list[bool | None] | None]:
    """Per-room `two_pass` and `gentle`, aligned to `room_ids`. None where the call says
    nothing.
    """
    two_pass: list[bool | None] = []
    gentle: list[bool | None] = []
    for rid in room_ids:
        opt = by_id.get(rid, {})
        two_pass.append(bool(opt["two_pass"]) if "two_pass" in opt else None)
        gentle.append(bool(opt["gentle"]) if "gentle" in opt else None)
    tp = two_pass if any(v is not None for v in two_pass) else None
    gm = gentle if any(v is not None for v in gentle) else None
    return (tp, gm)


def _carry_stored_params(
    cmd: dict[str, Any] | None,
    room_ids: list[str],
    by_id: dict[str, dict[str, Any]],
    inherit: dict[tuple[str, str], dict[str, Any]],
    inherit_pmap: str | None,
) -> None:
    """Put the stored `params` of the rooms that stay into the new command, in place, under
    the options the call names. The regions are in the order of `room_ids`.

    Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
    """
    if not (inherit and isinstance(cmd, dict)):
        return
    if inherit_pmap is not None and cmd.get("pmap_id") != inherit_pmap:
        return  # the map changed: the stored settings are not this room's
    gentle_key = commands.GENTLE_PARAM_KEY
    for region, rid in zip(cmd.get("regions") or [], room_ids):
        if not isinstance(region, dict):
            continue
        kind, region_id = region.get("type"), region.get("region_id")
        if not (isinstance(kind, str) and isinstance(region_id, str)):
            continue
        stored = inherit.get((kind, region_id))
        if stored is None:
            continue  # a new room: keep the params just built for it
        raw = region.get("params")
        built: dict[str, Any] = raw if isinstance(raw, dict) else {}
        merged = dict(stored)
        opt = by_id.get(rid, {})
        if "two_pass" in opt:
            for field in ("noAutoPasses", "twoPass"):
                if field in built:
                    merged[field] = built[field]
        if "gentle" in opt and gentle_key in built:
            merged[gentle_key] = built[gentle_key]
        region["params"] = merged


async def _room_cmd(
    hass: HomeAssistant, config_entry: Any, call: dict[str, Any],
    inherit: dict[tuple[str, str], dict[str, Any]] | None = None,
    inherit_pmap: str | None = None,
) -> dict[str, Any] | None:
    """The command for the rooms the call names, or None: the whole home.

    Built as `clean_room` builds it, so both send the same. `inherit` holds the stored params by
    `(type, id)`, `inherit_pmap` their map.
    """
    rooms = call.get("rooms")
    if not rooms:
        return None

    backend = room_cleaning.async_get_room_cleaning_backend(config_entry, hass)
    if backend is None:
        raise ServiceValidationError(
            "Roomba+ knows no rooms of this robot: add the iRobot account or "
            "name the rooms.", translation_domain=DOMAIN,
            translation_key="schedule_room_backend_unavailable",
        )
    available = await backend.available_rooms()
    if not available:
        raise ServiceValidationError(
            "No named rooms were found for this robot; name the rooms in the "
            "iRobot app, then schedule them.", translation_domain=DOMAIN,
            translation_key="schedule_no_rooms_configured",
        )
    bare_map = backend.bare_map
    bare_map = bare_map if isinstance(bare_map, str) else None
    names = [str(room) for room in rooms]
    # The options are resolved through the same table.
    lookup = available
    room_ids, unknown = room_cleaning.match_room_names(available, names, bare_map)
    if unknown:
        # The name may be that of a zone.
        zones = await backend.zones_by_name()
        if zones:
            lookup = {**zones, **available}
            room_ids, unknown = room_cleaning.match_room_names(
                lookup, names, bare_map
            )
    if unknown:
        raise ServiceValidationError(
            f"Unknown room(s): {', '.join(unknown)}. Known rooms: "
            f"{', '.join(sorted(available))}.", translation_domain=DOMAIN,
            translation_key="schedule_unknown_rooms",
            translation_placeholders={
                "rooms": ", ".join(unknown),
                "known": ", ".join(sorted(available)),
            },
        )
    if not room_ids:
        raise ServiceValidationError(
            "No rooms to clean -- name at least one room.",
            translation_domain=DOMAIN, translation_key="no_rooms_resolved",
        )
    by_id = _resolve_options(room_ids, lookup, bare_map, call.get("room_passes"))
    two_pass, gentle = _room_options(by_id, room_ids)
    cmd = await backend.clean_rooms(
        room_ids, ordered=True, two_pass=two_pass, gentle=gentle,
        build_only=True,
    )
    # Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
    _carry_stored_params(cmd, room_ids, by_id, inherit or {}, inherit_pmap)
    return cmd


def _set_command(entry: dict[str, Any], cmd: dict[str, Any] | None, *, cleared: bool) -> None:
    """New rooms, or back to the whole home (`cleared`), into a stored entry.

    An entry needs `cmd` or `cmdStr`, so a cleared one gets a plain start.
    A stored `cmdStr` goes: it would sit beside the new command.
    """
    if cmd is None and not cleared:
        return
    entry["cmd"] = {"command": "start", **(cmd or {})}
    entry.pop("cmdStr", None)


def make_weekly(entry: dict[str, Any]) -> None:
    """A one-time entry repeats from now on. Any other stays as it is."""
    if is_one_time(entry):
        entry["type"] = SCHEDULE2_WEEKLY


async def _create(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """A new schedule on these days at this time."""
    key, current = _state(config_entry)
    enabled = bool(call.get("enabled", True))
    _refuse_what_it_cannot_hold(key, call, enabled=enabled)
    days = _days(call)
    hour, minute, clock = _clock(call)
    # First, so that an unknown room is reported as one.
    cmd = await _room_cmd(hass, config_entry, call)
    try:
        if key == LEGACY_KEY:
            taken = _legacy_days(current) & set(days)
            if taken and not call.get("replace_day"):
                raise _day_taken(taken)
            schedule: Any = current
            for day in days:
                schedule = legacy_with_entry(schedule, weekday=day, hour=hour, minute=minute)
        else:
            taken = set().union(*(_entry_days(e) for e in current)) & set(days) if current else set()
            if call.get("replace_day"):
                kept = _without_days(current, set(days))
            elif taken and call.get("allow_same_day"):
                clash = _too_close(current, set(days), hour, minute)
                if clash:
                    raise _too_close_error(clash)
                kept = list(current)
            elif taken:
                raise _day_taken(taken)
            else:
                kept = list(current)
            schedule = [
                *kept,
                schedule2_entry(
                    weekdays=days, hour=hour, minute=minute, enabled=enabled, cmd=cmd
                ),
            ]
            _check_size(schedule)
    except ScheduleFormatError as err:
        raise _rejected(err) from err
    confirmed = await write_schedule(config_entry, key, schedule)
    return _answer(config_entry, key, schedule, confirmed, days, clock)


def _target(key: str, current: Any, schedule_id: str) -> dict[str, Any]:
    found = next((s for s in _shown(key, current) if s["id"] == schedule_id), None)
    if found is None:
        raise _gone(schedule_id)
    return found


async def _update(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """A schedule's days, time or on/off, the rest kept."""
    key, current = _state(config_entry)
    schedule_id = _schedule_id(call)
    target = _target(key, current, schedule_id)
    enabled = bool(call.get("enabled", target["enabled"]))
    _refuse_what_it_cannot_hold(
        key, call, enabled=enabled, once=target["frequency"] == "once"
    )
    old_days = {DAY_KEYS.index(d) for d in target["days"]}
    days = _days(call) if call.get("days") else sorted(old_days)
    hour, minute, clock = _clock(call, target["time"])
    # `rooms: []` clears them, left out they stay.
    rooms_cleared = "rooms" in call and not call.get("rooms")
    old_index = None if key == LEGACY_KEY else schedule2_index(current, schedule_id)
    old_entry = current[old_index] if old_index is not None else None
    inherit, inherit_pmap = _stored_regions(old_entry)
    cmd = await _room_cmd(hass, config_entry, call, inherit, inherit_pmap)
    try:
        if key == LEGACY_KEY:
            taken = (_legacy_days(current) - old_days) & set(days)
            if taken and not call.get("replace_day"):
                raise _day_taken(taken)
            schedule: Any = current
            for day in sorted(old_days - set(days)):
                schedule = legacy_without_day(schedule, day)
            for day in days:
                schedule = legacy_with_entry(schedule, weekday=day, hour=hour, minute=minute)
        else:
            index = schedule2_index(current, schedule_id)
            if index is None:  # pragma: no cover - _target found it
                raise _gone(schedule_id)
            before, after = current[:index], current[index + 1:]
            others = set().union(set(), *(_entry_days(e) for e in before + after))
            gained = set(days) - old_days
            shared = others & set(days)
            # Only what the call brings together is checked.
            # Why: docs/development/schedules.md#no-day-is-taken-silently
            moved = hour * 60 + minute != _entry_time(current[index])
            if call.get("replace_day"):
                # A day it already shares stays shared, and keeps the gap.
                clash = _too_close(
                    before + after, set(days) - gained if moved else set(), hour, minute
                )
                if clash:
                    raise _too_close_error(clash)
                same_day = False
            elif shared:
                if (gained & others) and not call.get("allow_same_day"):
                    raise _day_taken(gained & others)
                clash = _too_close(
                    before + after, set(days) if moved else gained, hour, minute
                )
                if clash:
                    raise _too_close_error(clash)
                same_day = True
            else:
                same_day = False
            entry = copy.deepcopy(current[index])
            start = entry.get("start") if isinstance(entry.get("start"), dict) else {}
            entry["start"] = {**start, "day": days, "hour": hour, "min": minute}
            entry["enabled"] = enabled
            if str(call.get("frequency") or "").upper() == "WEEKLY":
                make_weekly(entry)
            _set_command(entry, cmd, cleared=rooms_cleared)
            # A shared day keeps the other entries.
            strip = set() if same_day else gained
            schedule = [
                *_without_days(before, strip), entry, *_without_days(after, strip),
            ]
    except ScheduleFormatError as err:
        raise _rejected(err) from err
    confirmed = await write_schedule(config_entry, key, schedule)
    return _answer(config_entry, key, schedule, confirmed, days, clock)


async def _delete(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """The schedule removed: its days hold no cleaning any more."""
    key, current = _state(config_entry)
    schedule_id = _schedule_id(call)
    target = _target(key, current, schedule_id)
    try:
        if key == LEGACY_KEY:
            schedule: Any = current
            for day in target["days"]:
                schedule = legacy_without_day(schedule, DAY_KEYS.index(day))
        else:
            index = schedule2_index(current, schedule_id)
            schedule = [e for i, e in enumerate(current) if i != index]
    except ScheduleFormatError as err:  # pragma: no cover - days come from the robot
        raise _rejected(err) from err
    await write_schedule(config_entry, key, schedule)
    return {"deleted": schedule_id}


async def async_create(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`create_schedule` on a Classic robot, under its schedule lock."""
    async with schedule_lock(config_entry.entry_id):
        return await _create(hass, config_entry, call)


async def async_update(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`update_schedule` on a Classic robot, under its schedule lock."""
    async with schedule_lock(config_entry.entry_id):
        return await _update(hass, config_entry, call)


async def async_delete(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`delete_schedule` on a Classic robot, under its schedule lock."""
    async with schedule_lock(config_entry.entry_id):
        return await _delete(hass, config_entry, call)
