"""Create, change and delete a robot's schedules, for the actions and for the calendar.

One way for every robot: roombapy-prime knows how each of them keeps a schedule.
Why: docs/development/schedules.md#writing
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Awaitable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Any, TypeVar, cast

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util
from roombapy_prime import (
    CommandError, ErrorReason, InvalidArgumentError, NotSupportedError, Robot,
    ShadowError,
)
from roombapy_prime.models import CleaningOptions, Room, Schedule, ScheduleFrequency

from .classic_home import async_classic_robot
from .const import DOMAIN
from .models import ConnectionType, RoombaConfigEntry
from .prime_rest import as_sent, household_lock
from .prime_schedule_switch import async_read_schedule_containers
from .reported_state import roomba_reported_state
from .schedule_parser import region_ids_of_entry, schedule_key
from .schedule_rooms import async_find
from .schedules import (
    DAY_KEYS,
    FORMAT_NONE,
    SAME_DAY_GAP_H,
    SchedulesNotLoaded,
    classic_room_name,
    classic_schedules,
    prime_schedule,
    schedule_format,
    schedule_limits,
    schedules_payload,
    weekday_names,
)
from .single_cleanings import SingleCleaning, SingleCleanings
from .service_guard import ONE_ROBOT, register as register_guarded

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

SERVICE_CREATE_SCHEDULE = "create_schedule"
SERVICE_UPDATE_SCHEDULE = "update_schedule"
SERVICE_DELETE_SCHEDULE = "delete_schedule"

#: How many schedules an i, s or j series robot holds.
SCHEDULES_MAX = 21
#: The levels 1 to 3, as roombapy-prime calls them.
_WETNESS = ("damp", "moderate", "wet")
#: The days ahead for which a robot that keeps no date knows which one is meant.
_NO_DATE_DAYS = 6

#: A name, an id (`map1/12`, `map1/zid_3`), or the `{"id": ...}` GET /schedules lists.
_ROOM_REF = vol.Any(
    vol.All(vol.Schema({vol.Required("id"): cv.string}, extra=vol.ALLOW_EXTRA),
            lambda room: room["id"]),
    cv.string,
)

#: What both actions take.
_FIELDS = {
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Optional("name"): cv.string,
    vol.Optional("rooms"): vol.All(cv.ensure_list, [_ROOM_REF]),
    #: As in `clean_room`.
    vol.Optional("room_passes"): vol.All(cv.ensure_list, [vol.Schema({
        vol.Required("name"): cv.string,
        vol.Optional("two_pass"): cv.boolean,
        vol.Optional("gentle"): cv.boolean,
    })]),
    vol.Optional("pad_wetness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
    vol.Optional("replace_day", default=False): cv.boolean,
    vol.Optional("allow_same_day", default=False): cv.boolean,
}
_DAYS = vol.All(cv.ensure_list, [vol.In(DAY_KEYS)], vol.Length(min=1))
#: Lower case in the action editor, since option keys must be. Upper case works in older
#: automations.
_FREQUENCY = vol.All(cv.string, vol.Upper, vol.In([str(one) for one in ScheduleFrequency]))

_CREATE_SCHEMA = vol.Schema({
    **_FIELDS,
    vol.Required("days"): _DAYS,
    vol.Required("time"): cv.time,
    vol.Optional("frequency", default="WEEKLY"): _FREQUENCY,
    vol.Optional("enabled", default=True): cv.boolean,
})
_UPDATE_SCHEMA = vol.Schema({
    **_FIELDS,
    vol.Optional("schedule_id"): cv.string,
    vol.Optional("days"): _DAYS,
    vol.Optional("time"): cv.time,
    vol.Optional("frequency"): _FREQUENCY,
    vol.Optional("enabled"): cv.boolean,
})
_DELETE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Optional("schedule_id"): cv.string,
})


def _error(key: str, text: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        text, translation_domain=DOMAIN, translation_key=key,
        translation_placeholders=placeholders or None)


def _not_connected() -> HomeAssistantError:
    # The library's own message can carry the robot's address.
    return HomeAssistantError(
        "Not connected to the robot.",
        translation_domain=DOMAIN, translation_key="robot_not_connected")


def _without_rooms() -> ServiceValidationError:
    return _error(
        "schedule_room_passes_without_rooms", "Settings for rooms (room_passes, pad_wetness) need rooms too.")


def _no_field_for(name: str) -> ServiceValidationError:
    return _error(
        "schedule_field_unsupported", f"This robot's schedule has no field for {name}.", field=name)


def _refused(err: Exception, schedule_id: str) -> ServiceValidationError:
    """Why roombapy-prime sent nothing, in the words of Roomba+."""
    reason = getattr(err, "reason", None)
    if reason is ErrorReason.SCHEDULE_UNKNOWN:
        return _error(
            "schedule_changed_meanwhile", f"Schedule {schedule_id} vanished before the write",
            schedule_id=schedule_id)
    if reason is ErrorReason.SCHEDULE_TOO_CLOSE:
        return _error(
            "schedule_too_close", f"Same-day cleans must be at least {SAME_DAY_GAP_H} h apart.",
            hours=str(SAME_DAY_GAP_H))
    if reason is ErrorReason.SCHEDULES_FULL:
        return _error(
            "schedule_too_many", f"This robot holds at most {SCHEDULES_MAX} schedules.",
            max=str(SCHEDULES_MAX))
    return _error("schedule_change_rejected", str(err), reason=str(err))


async def _robot_of(entry: RoombaConfigEntry) -> Robot:
    """The robot as roombapy-prime knows it, awake and with the account."""
    data = entry.runtime_data
    robot = data.prime_robot or await async_classic_robot(data)
    if robot is None:
        raise _not_connected()
    if data.dock_sleep is not None:
        await data.dock_sleep.async_know_state()
    return robot


def _is_prime(entry: RoombaConfigEntry) -> bool:
    return entry.runtime_data.connection_type is ConnectionType.CLOUD_ONLY


def _limits_of(entry: RoombaConfigEntry) -> dict[str, Any]:
    """What this robot can store. Refused when it reports no schedule at all."""
    if schedule_format(entry.runtime_data) == FORMAT_NONE:
        raise _error(
            "no_robot_schedule",
            "This robot does not report a schedule, so there is nothing to write to.")
    return schedule_limits(entry.runtime_data)


def _refuse_what_it_cannot_hold(call: dict[str, Any], limits: dict[str, Any]) -> None:
    """Each with its own message.

    Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
    """
    for name in ("name", "pad_wetness", "rooms"):
        if call.get(name) and not limits[name]:
            raise _no_field_for(name)
    if call.get("room_passes") and not call.get("rooms"):
        raise _without_rooms()
    if str(call.get("frequency") or "WEEKLY").lower() not in limits["frequency"]:
        raise _error("schedule_only_weekly", "This robot's schedule only repeats weekly. "
                     "For a single clean, add an event without a repeat to its calendar.")
    if call.get("enabled") is False and not limits["enabled"]:
        raise _error(
            "schedule_cannot_be_off", "This robot's schedule cannot keep a cleaning that is off.")


def _days_of(call: dict[str, Any]) -> list[int] | None:
    """As roombapy-prime counts them, 0 is Monday."""
    days = call.get("days")
    return sorted({(DAY_KEYS.index(day) - 1) % 7 for day in days}) if days else None


def _refuse_a_taken_day(
    call: dict[str, Any], limits: dict[str, Any], others: Iterable[Schedule], days: set[int],
) -> None:
    """Why: docs/development/schedules.md#no-day-is-taken-silently"""
    taken = days & {day for one in others for day in one.weekdays}
    beside = call.get("allow_same_day") and limits["same_day_gap_h"]
    if taken and limits["one_per_day"] and not call.get("replace_day") and not beside:
        names = ", ".join(weekday_names(taken))
        raise _error(
            "schedule_day_taken", f"Another schedule already cleans on these days: {names}.",
            days=names)


async def _cleaning(
    hass: HomeAssistant, entry: RoombaConfigEntry, call: dict[str, Any],
    limits: dict[str, Any], schedule: Schedule | None, held: Iterable[Schedule] = (),
) -> dict[str, Any]:
    """What a call says about rooms and how to clean them, as arguments of roombapy-prime.
    `held`: a new schedule cleans a room as the robot's others do."""
    asked = [str(room).strip() for room in call.get("rooms") or []]
    every: dict[str, Any] = {}
    if call.get("mode") is not None:
        every["mode"] = call["mode"]
    if call.get("pad_wetness") is not None:
        every["mop_wetness"] = _WETNESS[call["pad_wetness"] - 1]
    if not asked:
        whole = call.get("rooms") is not None
        if every and (whole or schedule is None or not schedule.rooms):
            raise _without_rooms()
        return {**({"rooms": "all"} if whole and limits["rooms"] else {}),
                **({"options": CleaningOptions(**every)} if every else {})}

    passes = call.get("room_passes") or []
    found = await async_find(
        hass, entry, [*asked, *(str(one["name"]) for one in passes)], schedule)
    rooms = list(dict.fromkeys(found[one] for one in asked))
    options = {room: _as_elsewhere(room, held) for room in rooms}
    for one in passes:
        room = found[str(one["name"]).strip()]
        if room not in options:
            raise _error(
                "schedule_room_passes_unknown_room",
                f"A room with its own settings is not in the schedule: {one['name']}.",
                room=str(one["name"]))
        if "two_pass" in one:
            options[room] = replace(options[room], passes="two" if one["two_pass"] else "one")
        if "gentle" in one:
            if _is_prime(entry):
                raise _error(
                    "schedule_gentle_classic_only", "Only a Classic robot has a gentle mode for a room.")
            options[room] = replace(options[room], gentle_mode=bool(one["gentle"]))
    return {"rooms": rooms, "ordered": True,
            "options": [replace(options[room], **every) for room in rooms]}


def _as_elsewhere(room: Room, held: Iterable[Schedule]) -> CleaningOptions:
    """How the robot's other schedules clean this room."""
    place = (room.map_id, room.room_id, room.is_zone)
    return next(
        (how for one in held for its, how in zip(one.rooms or [], one.options, strict=False)
         if (its.map_id, its.room_id, its.is_zone) == place), CleaningOptions())


async def _sent(
    entry: RoombaConfigEntry, sending: Awaitable[_T], schedule_id: str = ""
) -> tuple[_T | None, bool]:
    """The answer, and whether the schedule has changed: a Classic robot may not report what it
    was sent, or report something else."""
    before = _reported(entry)
    try:
        return await sending, True
    except (InvalidArgumentError, NotSupportedError) as err:
        raise _refused(err, schedule_id) from err
    except ShadowError as err:
        raise _not_connected() from err
    except CommandError:
        _LOGGER.info("roomba_plus: the robot has not reported the schedule as it was sent")
        return None, _reported(entry) != before


def _reported(entry: RoombaConfigEntry) -> Any:
    """The schedule as a Classic robot has it. None for Prime."""
    state = roomba_reported_state(entry.runtime_data.roomba) if entry.runtime_data.roomba else {}
    return copy.deepcopy(state.get(schedule_key(state) or ""))


async def _shown(hass: HomeAssistant, entry: RoombaConfigEntry) -> list[dict[str, Any]]:
    """The schedules as the list shows them after a write, for which a Prime robot's are read
    again. Empty when the read failed: the write stands.

    Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
    """
    data = entry.runtime_data
    if _is_prime(entry):
        containers = await async_read_schedule_containers(entry)
        if containers is None or data.prime_schedule_coordinator is None:
            return []
        data.prime_schedule_coordinator.async_set_updated_data(containers)
    try:
        return list(schedules_payload(hass, entry)["schedules"])
    except SchedulesNotLoaded:
        return []


async def _answer(
    hass: HomeAssistant, entry: RoombaConfigEntry, sent: Schedule, *, stored: bool,
) -> dict[str, Any]:
    """The schedule as stored, or as sent when nobody reports it, and the ids of all on its days."""
    shown = await _shown(hass, entry) if stored else []
    if _is_prime(entry):
        same = [one for one in shown if one["id"] == sent.schedule_id]
        listed = prime_schedule(as_sent(sent), {}, None) or {"id": sent.schedule_id}
        match = next(iter(same), None)
    else:
        days, clock = weekday_names(sent.weekdays), f"{sent.start:%H:%M}"
        same = [one for one in shown if set(days) & set(one["days"])]
        holding = [one for one in same if set(days) <= set(one["days"])]
        (listed,) = classic_schedules([sent], classic_room_name(entry))
        match = (
            next((one for one in holding if one["time"] == clock), None)
            # It may have stored another time, and on a 900 series each day is one of its own.
            or next(iter(holding), None) or next((one for one in same if days[0] in one["days"]), None)
        )
    return {
        **(match or listed), "confirmed": match is not None,
        "ids": [one["id"] for one in same] if match else [listed["id"]],
    }


async def async_create(
    hass: HomeAssistant, entry: RoombaConfigEntry, call: dict[str, Any]
) -> dict[str, Any]:
    """`on` is the day of a calendar event that cleans once; `mode` comes from there too."""
    robot = await _robot_of(entry)
    limits = _limits_of(entry)
    _refuse_what_it_cannot_hold(call, limits)
    days, start = _days_of(call) or [], call["time"].replace(second=0, microsecond=0)
    async with household_lock(entry.runtime_data):
        held = await robot.list_schedules()
        cleaning = await _cleaning(hass, entry, call, limits, None, held)
        _refuse_a_taken_day(call, limits, held, set(days))
        sent = Schedule(
            weekdays=days, start=start, enabled=bool(call.get("enabled", True)),
            frequency=ScheduleFrequency(call.get("frequency") or "WEEKLY"))
        made, stored = await _sent(entry, _added(entry, robot, call, sent, cleaning))
    return {
        **await _answer(hass, entry, made or sent, stored=stored),
        **({"household_schedule_id": made.household_schedule_id} if made and _is_prime(entry) else {}),
    }


def _there(call: dict[str, Any], start: time) -> time:
    """For a single day with Home Assistant's time zone: the computer may run in another."""
    return start.replace(tzinfo=dt_util.get_default_time_zone()) if call.get("on") else start


async def _added(
    entry: RoombaConfigEntry, robot: Robot, call: dict[str, Any], new: Schedule,
    cleaning: dict[str, Any],
) -> Schedule:
    assert new.start is not None  # noqa: S101
    try:
        return await robot.add_schedule(
            call.get("on") or new.weekdays, _there(call, new.start), frequency=str(new.frequency).lower(),
            name=call.get("name") or None, enabled=bool(new.enabled),
            replace_days=bool(call.get("replace_day")), **cleaning)
    except NotSupportedError as err:
        if _is_prime(entry) and cleaning.get("rooms", "all") == "all":
            raise _no_pattern() from err
        raise


def _no_pattern() -> ServiceValidationError:
    return _error(
        "no_schedule_template",
        "How a Prime robot keeps a schedule for the whole home is known only from another one: "
        "create one in the iRobot app first, or name the rooms.")


async def _target(
    hass: HomeAssistant, entry: RoombaConfigEntry, robot: Robot, schedule_id: str
) -> tuple[Schedule, list[Schedule]]:
    """The schedule to change and the robot's others. Refused when it is gone or another robot's."""
    held = await robot.list_schedules()
    if _is_prime(entry):
        found = next((one for one in held if one.schedule_id == schedule_id), None)
    else:
        # The id that Roomba+ gives a Classic schedule is made of its days.
        listed = next((one for one in schedules_payload(hass, entry)["schedules"]
                       if one["id"] == schedule_id), None)
        found = next((one for one in held if listed is not None and (
            weekday_names(one.weekdays), f"{one.start:%H:%M}") == (listed["days"], listed["time"])), None)
    if found is not None:
        return found, [one for one in held if one is not found]
    containers = await async_read_schedule_containers(entry) if _is_prime(entry) else []
    if any(one.schedule_id == schedule_id for _cid, items in containers or [] for one in items):
        raise _error(
            "schedule_other_robot", f"Schedule {schedule_id} belongs to another robot",
            schedule_id=schedule_id)
    raise _error(
        "schedule_id_gone", f"Schedule {schedule_id} no longer exists on the robot",
        schedule_id=schedule_id)


async def _change(
    hass: HomeAssistant, entry: RoombaConfigEntry, robot: Robot, target: Schedule,
    others: list[Schedule], call: dict[str, Any], schedule_id: str,
) -> dict[str, Any]:
    """Only what the call names."""
    limits = _limits_of(entry)
    _refuse_what_it_cannot_hold(call, limits)
    days, start = _days_of(call), call.get("time")
    cleaning = await _cleaning(hass, entry, call, limits, target)
    _refuse_a_taken_day(call, limits, others, set(days or []) - set(target.weekdays))
    often = str(call["frequency"]).lower() if call.get("frequency") else None
    try:
        changed, stored = await _sent(entry, robot.change_schedule(
            target, weekdays=call.get("on") or days,
            start=_there(call, start.replace(second=0, microsecond=0)) if start else None,
            frequency=often, name=call.get("name"), enabled=call.get("enabled"),
            replace_days=bool(call.get("replace_day")), **cleaning), schedule_id)
    except ServiceValidationError as err:
        if _is_prime(entry) and cleaning.get("rooms") == "all" and isinstance(
                err.__cause__, NotSupportedError):
            raise _no_pattern() from err
        raise
    sent = changed or replace(target, weekdays=days or target.weekdays, start=start or target.start)
    return {**await _answer(hass, entry, sent, stored=stored), "updated": schedule_id}


async def async_update(
    hass: HomeAssistant, entry: RoombaConfigEntry, call: dict[str, Any], schedule_id: str
) -> dict[str, Any]:
    robot = await _robot_of(entry)
    async with household_lock(entry.runtime_data):
        target, others = await _target(hass, entry, robot, schedule_id)
        return await _change(hass, entry, robot, target, others, call, schedule_id)


async def async_delete(
    hass: HomeAssistant, entry: RoombaConfigEntry, schedule_id: str
) -> dict[str, Any]:
    robot = await _robot_of(entry)
    async with household_lock(entry.runtime_data):
        target, _others = await _target(hass, entry, robot, schedule_id)
        await _sent(entry, robot.remove_schedule(target), schedule_id)
    await _shown(hass, entry)
    return {"deleted": schedule_id}


# -- the calendar ---------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class Event:
    """What an event of the calendar says about a cleaning."""

    on: date
    start: time
    #: The days and the frequency of its rule, 0 is Monday. None when it says nothing.
    days: list[int] | None = None
    frequency: str | None = None
    #: The names of its rooms, [] for the whole home. None when it says nothing.
    rooms: list[str] | None = None
    name: str | None = None
    mode: str | None = None

    def call(self, days: list[int] | None, limits: dict[str, Any], *, once: bool) -> dict[str, Any]:
        """The same as the actions take it."""
        return {
            "days": weekday_names(days) if days else None, "on": self.on if once else None,
            "time": self.start, "frequency": self.frequency, "rooms": self.rooms, "mode": self.mode,
            "name": self.name if limits["name"] else None,
            # The calendar has no place to ask.
            "allow_same_day": True,
        }

    def robot_keeps_date(self, limits: dict[str, Any]) -> bool:
        """Whether a single cleaning on this day can be stored on the robot. Without a date of
        its own it would clean in the coming week."""
        ahead = self.on - dt_util.now().date()
        return "once" in limits["frequency"] and (
            "monthly" in limits["frequency"] or ahead <= timedelta(days=_NO_DATE_DAYS))


def event_uid(weekday: int, start: time, region_ids: list[str]) -> str:
    """An event's identity on a Classic robot: its weekday, time and rooms.

    By content, not by position: the robot's list may change between reading an event and
    changing it.
    """
    return f"weekday-{weekday}-{start:%H%M}-{','.join(region_ids)}"


async def async_create_event(hass: HomeAssistant, entry: RoombaConfigEntry, event: Event) -> bool:
    """A new cleaning beside those already there. True once it is known to be stored.

    Without a rule it cleans once, and Home Assistant starts what the robot cannot keep.
    Why: docs/development/schedules.md#what-the-robot-cannot-keep-home-assistant-starts
    """
    limits = _limits_of(entry)
    often = event.frequency or "ONCE"
    if often == "ONCE" and not event.robot_keeps_date(limits):
        await _single_cleanings(entry).async_add(_single(event, limits))
        return True
    event = replace(
        event, frequency=often, rooms=event.rooms or [], mode=event.mode if event.rooms else None)
    call = event.call(event.days or [event.on.weekday()], limits, once=often == "ONCE")
    return bool((await async_create(hass, entry, call))["confirmed"])


def _single_cleanings(entry: RoombaConfigEntry) -> SingleCleanings:
    held = entry.runtime_data.single_cleanings
    assert held is not None  # noqa: S101 - made with every Classic robot
    return held


def _single(event: Event, limits: dict[str, Any]) -> SingleCleaning:
    """What Home Assistant starts at the event's time."""
    _refuse_what_it_cannot_hold({"rooms": event.rooms}, limits)
    at = datetime.combine(event.on, event.start, dt_util.get_default_time_zone())
    if at <= dt_util.now():
        raise _error("schedule_date_over", "This time is over. Choose a later one.")
    return SingleCleaning(at=at, rooms=event.rooms or [], mode=event.mode if event.rooms else None)


async def async_change_single(
    hass: HomeAssistant, entry: RoombaConfigEntry, uid: str, event: Event
) -> bool:
    """One that Home Assistant starts. With a rule, or a day the robot can keep, it goes to the robot."""
    held = _single_cleanings(entry)
    if (old := held.get(uid)) is None:
        raise _unknown_event()
    stored = await async_create_event(hass, entry, replace(
        event, rooms=old.rooms if event.rooms is None else event.rooms, mode=event.mode or old.mode))
    await held.async_remove(uid)
    return stored


async def async_change_event(
    hass: HomeAssistant, entry: RoombaConfigEntry, schedule_id: str, event: Event
) -> bool:
    """An event that stands for a whole schedule.

    Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
    """
    robot = await _robot_of(entry)
    async with household_lock(entry.runtime_data):
        target, others = await _target(hass, entry, robot, schedule_id)
        once = (event.frequency or target.frequency) == ScheduleFrequency.ONCE
        days = event.days
        if once:
            days = None
        elif days is None and len(target.weekdays) == 1:
            days = [event.on.weekday()]
        call = event.call(days, _limits_of(entry), once=once and event.on != target.once_on)
        if not (target.rooms if event.rooms is None else event.rooms):
            call["mode"] = None  # Only a room has one.
        answer = await _change(hass, entry, robot, target, others, call, schedule_id)
    return bool(answer["confirmed"])


async def async_move_day(
    hass: HomeAssistant, entry: RoombaConfigEntry, uid: str, event: Event
) -> bool:
    """An event that stands for one day of a schedule: the others keep theirs.

    Why: docs/development/schedules.md#an-event-is-one-day-of-one-entry
    """
    robot = await _robot_of(entry)
    limits = _limits_of(entry)
    days = event.days or [event.on.weekday()]
    _refuse_what_it_cannot_hold({"rooms": event.rooms, "frequency": event.frequency}, limits)
    async with household_lock(entry.runtime_data):
        moved: list[Schedule] = []
        single: list[SingleCleaning] = []

        def edit(held: list[Schedule]) -> list[Schedule]:
            place, day = _day_of(held, uid)
            old, others = held[place], [*held[:place], *held[place + 1:]]
            left = replace(old, weekdays=[one for one in old.weekdays if one != day])
            kept = [*others, left] if left.weekdays else others
            _refuse_a_taken_day({"allow_same_day": True}, limits, kept, set(days))
            if old.frequency == ScheduleFrequency.ONCE and not (
                    event.frequency or event.robot_keeps_date(limits)):
                name = classic_room_name(entry)
                rooms = [name(rid) or rid for rid in region_ids_of_entry(
                    old.stored if isinstance(old.stored, dict) else {})]
                single[:] = [_single(
                    replace(event, rooms=rooms) if event.rooms is None else event, limits)]
                return [*held[:place], *([left] if left.weekdays else []), *held[place + 1:]]
            new = replace(old, weekdays=days, start=event.start)
            if event.frequency:
                new = replace(new, frequency=ScheduleFrequency(event.frequency))
            moved[:] = [new]
            # In the old one's place, or right after what is left of it.
            return [*held[:place], *([left] if left.weekdays else []), new, *held[place + 1:]]

        now, stored = await _sent(entry, robot.edit_schedules(edit))
        if single:
            await _single_cleanings(entry).async_add(single[0])
            return stored
        new = next((one for one in now or [] if (one.weekdays, one.start) == (
            moved[0].weekdays, moved[0].start)), None)
        call = {"rooms": event.rooms, "mode": event.mode}
        if new is not None and not (new.rooms if event.rooms is None else event.rooms):
            call["mode"] = None  # Only a room has one.
        if limits["rooms"] and new is not None and call != {"rooms": None, "mode": None}:
            cleaning = await _cleaning(hass, entry, call, limits, new)
            _changed, stored = await _sent(entry, robot.change_schedule(new, **cleaning))
    return stored


async def async_remove_event(
    hass: HomeAssistant, entry: RoombaConfigEntry, uid: str, *, whole: bool
) -> bool:
    """The schedule behind an event, or with `whole=False` its day alone."""
    if whole:
        await async_delete(hass, entry, uid)
        return True
    robot = await _robot_of(entry)

    def edit(held: list[Schedule]) -> list[Schedule]:
        place, day = _day_of(held, uid)
        left = replace(held[place], weekdays=[one for one in held[place].weekdays if one != day])
        return [*held[:place], *([left] if left.weekdays else []), *held[place + 1:]]

    async with household_lock(entry.runtime_data):
        _now, stored = await _sent(entry, robot.edit_schedules(edit))
    return stored


def _day_of(held: list[Schedule], uid: str) -> tuple[int, int]:
    """Where the schedule behind an event is, and its day in it. Refused when it is gone."""
    for place, one in enumerate(held):
        if one.start is None or not one.enabled or not isinstance(one.stored, dict):
            continue
        rooms = region_ids_of_entry(one.stored)
        for day in one.weekdays:
            if event_uid(day, one.start, rooms) == uid:
                return place, day
    raise _unknown_event()


def _unknown_event() -> ServiceValidationError:
    return _error("schedule_entry_unknown", "That schedule entry cannot be identified on the robot.")


# -- the actions ----------------------------------------------------------------------------


def _target_of(hass: HomeAssistant, call: ServiceCall) -> tuple[RoombaConfigEntry, er.RegistryEntry]:
    """What the action is for. `service_guard` has refused what is not ours."""
    entity = er.async_get(hass).async_get(call.data["entity_id"])
    assert entity is not None and entity.config_entry_id is not None  # noqa: S101
    return cast("RoombaConfigEntry", hass.config_entries.async_get_known_entry(
        entity.config_entry_id)), entity


def _schedule_id(call: ServiceCall, entity: er.RegistryEntry, blid: str | None) -> str:
    """The schedule named by `schedule_id`, else by its switch. With the robot as the target,
    the id is asked for."""
    if given := call.data.get("schedule_id"):
        return str(given)
    if entity.domain != "switch":
        raise _error("schedule_id_required", "Name the schedule with schedule_id.")
    before, mark, schedule_id = entity.unique_id.partition(f"{blid}_schedule_")
    if before or not mark:
        raise _error(
            "not_a_schedule_switch",
            f"{entity.entity_id} is not a schedule switch — target the schedule's own switch entity",
            entity_id=entity.entity_id)
    return schedule_id


def async_register_schedule_services(hass: HomeAssistant) -> None:
    """Register the three actions."""

    async def handle_create(call: ServiceCall) -> dict[str, Any]:
        entry, _entity = _target_of(hass, call)
        return await async_create(hass, entry, dict(call.data))

    async def handle_update(call: ServiceCall) -> dict[str, Any]:
        entry, entity = _target_of(hass, call)
        return await async_update(
            hass, entry, dict(call.data), _schedule_id(call, entity, entry.runtime_data.blid))

    async def handle_delete(call: ServiceCall) -> dict[str, Any]:
        entry, entity = _target_of(hass, call)
        return await async_delete(hass, entry, _schedule_id(call, entity, entry.runtime_data.blid))

    for name, handler, schema in (
        (SERVICE_CREATE_SCHEDULE, handle_create, _CREATE_SCHEMA),
        (SERVICE_UPDATE_SCHEDULE, handle_update, _UPDATE_SCHEMA),
        (SERVICE_DELETE_SCHEDULE, handle_delete, _DELETE_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, name):
            register_guarded(
                hass, DOMAIN, name, handler, schema=schema,
                supports_response=SupportsResponse.OPTIONAL)
