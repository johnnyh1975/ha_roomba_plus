"""The schedule actions on a Classic robot (4.9.0, Card I28).

`create_schedule`, `update_schedule` and `delete_schedule` were Prime
only; a Classic schedule could be changed through its calendar alone. A
Classic robot is the action's target itself, and a schedule is named by
its id from GET /schedules (schedules.py): its days, Monday first.

WHAT THE FORMAT CANNOT HOLD IS REFUSED, never approximated
(classic_schedule_write.py): another frequency than weekly, a name, pad
wetness, and on the legacy format a schedule that is off. Rooms go on the
modern `cleanSchedule2` format -- a room-targeted scheduled clean, the
regions a `clean_room` start sends -- so they are refused only on the
legacy format, which has no room field.

ONE CLEANING PER DAY, AND NEVER REPLACED SILENTLY. A day that another
schedule already holds is refused unless the call says `replace_day`;
then that day leaves the other schedule.

A SECOND CLEANING ON A DAY, when the call says `allow_same_day`. On the
`cleanSchedule2` format the robot keeps several cleans a day, as the
iRobot app does; this adds one beside the others instead of refusing the
day, provided it is at least `SCHEDULE2_MIN_GAP_MIN` from the day's other
cleans, as the firmware wants. The legacy format holds one a day, so the
flag does nothing there. `replace_day` still wins when both are set: it
takes over the days gained. On a day the schedule already shares, a new
time keeps the gap under either flag.

THE ANSWER IS THE SCHEDULE AS THE ROBOT REPORTS IT BACK (Card I29),
waited for up to CONFIRM_S. A robot that has not reported it by then
gets the schedule as sent, marked `confirmed: false`.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any, Final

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
)
from .const import DOMAIN
from .reported_state import roomba_reported_state
from .schedule_parser import schedule2_command
from .schedules import (
    DAY_KEYS,
    SAME_DAY_GAP_H,
    classic_room_name,
    day_numbers,
    legacy_schedules,
    schedule2_index,
    schedule2_schedules,
)

# GUARDED, as in __init__.py: a missing roombapy must reach the repair
# that names the conflict rather than fail the import here.
try:
    from roombapy import RoombaConnectionError
except ImportError:  # pragma: no cover - environment

    class RoombaConnectionError(Exception):  # type: ignore[no-redef]
        """Never raised: without roombapy there is no robot."""

_LOGGER = logging.getLogger(__name__)

#: How long the robot has to report a written schedule back. Over the
#: local connection it answers within a second or two.
CONFIRM_S: Final = 10.0
_POLL_S: Final = 0.25

#: The least a same-day clean may be from another, in minutes: the iRobot
#: app's three-hour gap. A `cleanSchedule2` entry closer than this to
#: another on a day they share is refused, as the firmware would refuse
#: it.
SCHEDULE2_MIN_GAP_MIN: Final = SAME_DAY_GAP_H * 60


def _reported(config_entry: Any) -> dict[str, Any]:
    return roomba_reported_state(getattr(config_entry.runtime_data, "roomba", None))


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


def _refuse_what_it_cannot_hold(key: str, call: dict[str, Any], *, enabled: bool) -> None:
    """What the format cannot hold, each with its own message (review U5):
    "cannot store frequency" was not true -- it stores weekly."""
    frequency = str(call.get("frequency") or "WEEKLY").upper()
    if frequency != "WEEKLY":
        raise ServiceValidationError(
            "This robot's schedule only repeats weekly.",
            translation_domain=DOMAIN, translation_key="schedule_only_weekly",
        )
    # Rooms CAN go on the modern `cleanSchedule2` format: a room-targeted
    # scheduled clean, the very regions a `clean_room` start sends, built
    # through that one tested path (room_cleaning.clean_rooms). The legacy
    # format has no room field, so it still refuses them; `name` and
    # `pad_wetness` have a field in neither.
    unsupported = ["name", "pad_wetness"]
    if key != MODERN_KEY:
        unsupported.append("rooms")
    for field in unsupported:
        if call.get(field):
            raise _unsupported(field)
    if call.get("room_passes") and not call.get("rooms"):
        raise ServiceValidationError(
            "Per-room options need the rooms they apply to; name the rooms too.",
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
    # Monday first, as the ids and GET /schedules count (review W10).
    return ", ".join(DAY_KEYS[d] for d in day_numbers(list(days)))


def _day_taken(days: set[int]) -> ServiceValidationError:
    names = _day_names(days)
    return ServiceValidationError(
        f"Another schedule already cleans on these days: {names}.",
        translation_domain=DOMAIN, translation_key="schedule_day_taken",
        translation_placeholders={"days": names},
    )


def _entry_time(entry: Any) -> int | None:
    """An entry's start as minutes past midnight, or None for one GET
    /schedules hides. Read through schedule2_schedules, the same parser
    the action and the card show the time with, so a `min` the robot
    leaves out is the zero they already read it as (review S6)."""
    shown = schedule2_schedules([entry])
    if not shown:
        return None
    hour, minute = (int(x) for x in shown[0]["time"].split(":"))
    return hour * 60 + minute


def _too_close(entries: list[Any], days: set[int], hour: int, minute: int) -> set[int]:
    """The days in `days` whose existing clean is nearer than the minimum
    gap to hour:minute -- the days a second clean cannot share yet."""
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
        # Room names as GET /schedules gives them (review W9).
        names = classic_room_name(config_entry) if config_entry is not None else None
        return schedule2_schedules(schedule, names)
    return legacy_schedules(schedule)


# ── Days held by other schedules ─────────────────────────────────────────


def _legacy_days(schedule: dict[str, Any]) -> set[int]:
    cycle = schedule.get("cycle")
    return {d for d in range(min(7, len(cycle))) if cycle[d] == "start"} if isinstance(cycle, list) else set()


def _entry_days(entry: Any) -> set[int]:
    """The days of an entry GET /schedules shows; none for one it does not
    (review S6): a hidden entry neither takes a day nor is changed."""
    if not schedule2_schedules([entry]):
        return set()
    days = entry["start"]["day"]
    return {d for d in days if isinstance(d, int)}


def _without_days(entries: list[Any], days: set[int]) -> list[Any]:
    """The entries with these days removed from those GET shows."""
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
        # Its own text (review W10): `schedule_change_rejected` carries
        # an English reason into every language.
        raise ServiceValidationError(
            f"This robot holds at most {SCHEDULE2_MAX_ENTRIES} schedules.",
            translation_domain=DOMAIN, translation_key="schedule_too_many",
            translation_placeholders={"max": str(SCHEDULE2_MAX_ENTRIES)},
        )


# ── Writing, and reading back ────────────────────────────────────────────


async def write_schedule(config_entry: Any, key: str, schedule: Any) -> bool:
    """Send the schedule; True once the robot reports it back."""
    roomba = getattr(config_entry.runtime_data, "roomba", None)
    if roomba is None:
        raise ServiceValidationError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        )
    before = copy.deepcopy(_reported(config_entry).get(key))
    try:
        await roomba.set_preference(key, schedule)
    except RoombaConnectionError as err:
        # THE ROBOT IS OFFLINE (review K6): said in the user's language,
        # and without the library's message, which carries its address.
        raise HomeAssistantError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        ) from err
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_S
    while True:
        now = _reported(config_entry).get(key)
        # Reported as sent, or changed at all: the robot may store a
        # schedule in its own way (order, defaults), and the answer is
        # what it stored.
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
    """The schedule holding these days, as stored, or as sent when the
    robot has not reported it, and the ids of all of them (`ids`).

    A robot that stored a different time is answered with its time: the
    card compares and shows what was stored (Card I29). Days split over
    two schedules answer with the one holding the first day.
    """
    source = _reported(config_entry).get(key) if confirmed else sent
    wanted = {DAY_KEYS[d] for d in days}
    shown = _shown(key, source, config_entry)
    holding = [s for s in shown if wanted <= set(s["days"])]
    match = (
        next((s for s in holding if s["time"] == clock), None)
        or next(iter(holding), None)
        # The first day Monday first, as the ids count (review S15).
        or next((s for s in shown if DAY_KEYS[day_numbers(days)[0]] in s["days"]), None)
    )
    if match is None and confirmed:
        # Not stored at all: say what was sent, unconfirmed.
        return _answer(config_entry, key, sent, False, days, clock)
    # EVERY SCHEDULE THE WRITE LEFT ON THESE DAYS (4.9.0, review K7): on
    # `cleanSchedule` one per day, so a call with three days makes three.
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


# ── Room-targeted schedules (modern cleanSchedule2) ──────────────────────


def _careful_requested(call: dict[str, Any]) -> bool:
    """True when any room's options ask for Careful Drive."""
    return any(
        isinstance(opt, dict) and opt.get("careful")
        for opt in (call.get("room_passes") or [])
    )


def _stored_regions(
    entry: Any,
) -> tuple[dict[tuple[str, str], dict[str, Any]], str | None]:
    """The whole region `params` a schedule entry already holds, keyed by
    `(type, id)`, with the entry's map (`pmap_id`).

    Updating the rooms carries a staying room's settings over as a whole
    (review U2.2): not only its passes and Careful Drive but `noAutoPasses`
    -- so a one-pass room does not fall back to automatic -- and
    `operatingMode`, `swScrub` and whatever else the app put there. The key
    is the type and id together, and the carry is gated on the same map
    (the `pmap_id` returned here), so a zone and a room that share a number,
    or the same number on another map, do not pass their settings to each
    other.

    Read through `schedule2_command`, so an entry that keeps its command as
    `cmdStr` text, as an S9+ does, is read too (review U2.3, #296).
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
    """Each `room_passes` option resolved to the scheduled room id it is
    for, THROUGH THE SAME `match_room_names` that resolved the rooms
    (review S1): matching by the typed name let a duplicate name, an id or
    a slug land an option on the wrong room, or drop it without a word. An
    option whose room is not one of the scheduled rooms is refused.

    `room_passes` is the `clean_room` shape -- a list of
    `{"name", "two_pass", "careful"}`.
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
                f"Per-room options name a room that is not in the schedule: "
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
    """Per-room `two_pass` and `careful` from the resolved options, aligned
    to `room_ids`, or None for an option no room sets (the robot, or a
    kept region's stored params, keeps what it had)."""
    two_pass: list[bool | None] = []
    careful: list[bool | None] = []
    for rid in room_ids:
        opt = by_id.get(rid, {})
        two_pass.append(bool(opt["two_pass"]) if "two_pass" in opt else None)
        careful.append(bool(opt["careful"]) if "careful" in opt else None)
    tp = two_pass if any(v is not None for v in two_pass) else None
    cf = careful if any(v is not None for v in careful) else None
    return (tp, cf)


def _carry_stored_params(
    cmd: dict[str, Any] | None,
    room_ids: list[str],
    by_id: dict[str, dict[str, Any]],
    inherit: dict[tuple[str, str], dict[str, Any]],
    inherit_pmap: str | None,
) -> None:
    """Carry a staying room's whole stored `params` into the freshly built
    command, in place, overlaying only the passes or Careful Drive the call
    named for it (review U2.2).

    Matched by `(type, id)` within the same map, so `operatingMode`,
    `swScrub` and a one-pass `noAutoPasses` are kept, while a new room keeps
    what was just built and a zone or another map's room with the same
    number does not leak its settings in. The regions are built in
    `room_ids` order, so they line up with the ids one to one.
    """
    if not (inherit and isinstance(cmd, dict)):
        return
    if inherit_pmap is not None and cmd.get("pmap_id") != inherit_pmap:
        return  # the map changed: the stored settings are not this room's
    care_key = commands.CAREFUL_PARAM_KEY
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
        if "careful" in opt and care_key and care_key in built:
            merged[care_key] = built[care_key]
        region["params"] = merged


async def _room_cmd(
    hass: HomeAssistant, config_entry: Any, call: dict[str, Any],
    inherit: dict[tuple[str, str], dict[str, Any]] | None = None,
    inherit_pmap: str | None = None,
) -> dict[str, Any] | None:
    """The region command for a room-targeted schedule, or None when the
    call names no rooms (a whole-home clean).

    Resolution and command-building go through the one tested path the
    `clean_room` action uses -- `available_rooms()` for the names,
    `match_room_names()` to resolve them, and `clean_rooms(build_only=True)`
    for the command -- so a scheduled room clean and an immediate one send
    the robot exactly the same thing.

    `inherit` (an update only) holds the whole stored `params` of the
    schedule's regions, keyed by `(type, id)`, with `inherit_pmap` their
    map; a room that stays carries them over, bar the options the call
    names anew (review U2.2).
    """
    rooms = call.get("rooms")
    if not rooms:
        return None
    if _careful_requested(call) and commands.CAREFUL_PARAM_KEY is None:
        # Careful Drive is a per-room param whose robot field name is not
        # confirmed yet (commands.CAREFUL_PARAM_KEY). Refusing beats
        # writing a schedule that silently drops what the user asked for.
        raise ServiceValidationError(
            "Careful Drive in a schedule is not supported yet on this "
            "integration: the robot's field for it still has to be "
            "confirmed. Schedule the rooms without it for now.",
            translation_domain=DOMAIN,
            translation_key="schedule_careful_unverified",
        )

    backend = room_cleaning.async_get_room_cleaning_backend(config_entry, hass)
    if backend is None:
        raise ServiceValidationError(
            "This robot cannot target rooms, so a room schedule cannot be "
            "built.", translation_domain=DOMAIN,
            translation_key="schedule_room_backend_unavailable",
        )
    available = await backend.available_rooms()
    if not available:
        raise ServiceValidationError(
            "No named rooms were found for this robot; name the rooms in the "
            "iRobot app, then schedule them.", translation_domain=DOMAIN,
            translation_key="schedule_no_rooms_configured",
        )
    bare_map = getattr(backend, "bare_map", None)
    bare_map = bare_map if isinstance(bare_map, str) else None
    names = [str(room) for room in rooms]
    # The name->id table the rooms resolved through; per-room options
    # resolve through this same table so they match the scheduled rooms.
    lookup = available
    room_ids, unknown = room_cleaning.match_room_names(available, names, bare_map)
    if unknown:
        # A scheduled room may be a clean zone; type it as one, as
        # clean_room does (zones_by_name()).
        try:
            zones = await backend.zones_by_name()
        except Exception:  # noqa: BLE001
            zones = {}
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
    two_pass, careful = _room_options(by_id, room_ids)
    cmd = await backend.clean_rooms(
        room_ids, ordered=True, two_pass=two_pass, careful=careful,
        build_only=True,
    )
    # A staying room keeps its whole stored settings, the call's options on
    # top (review U2.2); a new room keeps what was just built.
    _carry_stored_params(cmd, room_ids, by_id, inherit or {}, inherit_pmap)
    return cmd


# ── The three actions ────────────────────────────────────────────────────


async def _create(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """A new schedule on these days at this time."""
    key, current = _state(config_entry)
    enabled = bool(call.get("enabled", True))
    _refuse_what_it_cannot_hold(key, call, enabled=enabled)
    days = _days(call)
    hour, minute, clock = _clock(call)
    # The region command for a room-targeted schedule (None = whole home),
    # built before the format work so a room-resolution error is reported
    # as itself, not as a schedule-format rejection. Legacy robots never
    # reach here with rooms (refused above), so this is None for them.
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
    _refuse_what_it_cannot_hold(key, call, enabled=enabled)
    old_days = {DAY_KEYS.index(d) for d in target["days"]}
    days = _days(call) if call.get("days") else sorted(old_days)
    hour, minute, clock = _clock(call, target["time"])
    # Rooms only when the call names them; otherwise the entry keeps the
    # rooms (or whole-home start) it already had. `rooms: []` is a named,
    # empty list -- it clears the rooms back to a whole-home clean (review
    # S3); `rooms` left out is None, which keeps what was there.
    rooms_cleared = "rooms" in call and not call.get("rooms")
    # The whole stored params of the rooms that stay, with their map, so
    # updating the room list does not reset a kept room (review S2, U2.2).
    # Read in either command form, so a `cmdStr` entry is handled (U2.3).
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
            # ONLY WHAT THE CALL BRINGS TOGETHER is guarded: every shared
            # day when the time changes, else the days it gains. Two cleans
            # the app put close together can still be switched, and a day
            # taken out of one of them (review S7, Card I36).
            moved = hour * 60 + minute != _entry_time(current[index])
            if call.get("replace_day"):
                # It takes over the days gained. A day the entry already
                # shares stays shared, so a new time keeps the gap there
                # as it does without the flag (4.9.2).
                clash = _too_close(
                    before + after, set(days) - gained if moved else set(), hour, minute
                )
                if clash:
                    raise _too_close_error(clash)
                same_day = False
            elif shared:
                # Gaining a day another holds needs allow_same_day; a day the
                # entry already had stays shared without it.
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
            if cmd is not None:
                # The call named rooms: replace the entry's command with the
                # new region clean, "command": start kept in front. Any old
                # `cmdStr` text goes, so the new rooms do not sit beside a
                # stale command (review U2.3).
                entry["cmd"] = {"command": "start", **cmd}
                entry.pop("cmdStr", None)
            elif rooms_cleared:
                # `rooms: []` -- back to a whole-home clean. The firmware
                # refuses an entry with neither `cmd` nor `cmdStr`
                # (schedule2_entry), so write a plain start rather than drop
                # the command, and clear any `cmdStr` form too (review U2.1).
                entry["cmd"] = {"command": "start"}
                entry.pop("cmdStr", None)
            # A shared day (with allow_same_day, or one already shared) keeps
            # the other entries; the default and `replace_day` take the gained
            # days out of them.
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
