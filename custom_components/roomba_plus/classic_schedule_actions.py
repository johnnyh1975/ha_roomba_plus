"""The schedule actions on a Classic robot (4.9.0, Card I28).

`create_schedule`, `update_schedule` and `delete_schedule` were Prime
only; a Classic schedule could be changed through its calendar alone. A
Classic robot is the action's target itself, and a schedule is named by
its id from GET /schedules (schedules.py): its days, Monday first.

WHAT THE FORMAT CANNOT HOLD IS REFUSED, never approximated
(classic_schedule_write.py): another frequency than weekly, rooms, a
name, pad wetness, and on the legacy format a schedule that is off. Rooms
are refused on `cleanSchedule2` too, although entries made in the app
carry them: writing them has not been tried on a robot.

ONE CLEANING PER DAY, AND NEVER REPLACED SILENTLY. A day that another
schedule already holds is refused unless the call says `replace_day`;
then that day leaves the other schedule.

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
from .schedules import (
    DAY_KEYS,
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
    for field in ("rooms", "name", "pad_wetness"):
        if call.get(field):
            raise _unsupported(field)
    if key == LEGACY_KEY and not enabled:
        raise ServiceValidationError(
            "This robot's schedule cannot keep a cleaning that is off.",
            translation_domain=DOMAIN, translation_key="schedule_cannot_be_off",
        )


def _days(call: dict[str, Any]) -> list[int]:
    return sorted({DAY_KEYS.index(day) for day in call.get("days") or []})


def _day_taken(days: set[int]) -> ServiceValidationError:
    # Monday first, as the ids and GET /schedules count (review W10).
    names = ", ".join(DAY_KEYS[d] for d in day_numbers(list(days)))
    return ServiceValidationError(
        f"Another schedule already cleans on these days: {names}.",
        translation_domain=DOMAIN, translation_key="schedule_day_taken",
        translation_placeholders={"days": names},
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


# ── The three actions ────────────────────────────────────────────────────


async def _create(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """A new schedule on these days at this time."""
    key, current = _state(config_entry)
    enabled = bool(call.get("enabled", True))
    _refuse_what_it_cannot_hold(key, call, enabled=enabled)
    days = _days(call)
    hour, minute, clock = _clock(call)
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
            if taken and not call.get("replace_day"):
                raise _day_taken(taken)
            schedule = [
                *_without_days(current, set(days)),
                schedule2_entry(weekdays=days, hour=hour, minute=minute, enabled=enabled),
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
            # ONLY THE DAYS IT GAINS (review S7): two entries the app put
            # on one day could otherwise not be switched or moved.
            gained = set(days) - old_days
            taken = others & gained
            if taken and not call.get("replace_day"):
                raise _day_taken(taken)
            entry = copy.deepcopy(current[index])
            start = entry.get("start") if isinstance(entry.get("start"), dict) else {}
            entry["start"] = {**start, "day": days, "hour": hour, "min": minute}
            entry["enabled"] = enabled
            schedule = [
                *_without_days(before, gained), entry, *_without_days(after, gained),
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
