"""The schedule actions on a Classic robot.

Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
Why: docs/development/schedules.md#no-day-is-taken-silently
Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import time as dt_time
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from roombapy_prime import CommandError, InvalidArgumentError, NotSupportedError, ShadowError
from roombapy_prime.models import Schedule, ScheduleFrequency

from . import commands, room_cleaning
from .const import DOMAIN
from .reported_state import roomba_reported_state
from .schedule_parser import LEGACY_KEY, MODERN_KEY, schedule2_command, schedule_key
from .schedules import (
    DAY_KEYS,
    SAME_DAY_GAP_H,
    classic_room_name,
    classic_schedules,
    legacy_schedules,
    schedule2_schedules,
    schedule_ids,
    weekday_names,
)

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Read from the firmware, which refuses a longer list as a whole.
SCHEDULE2_MAX_ENTRIES: Final = 21


def _stored(config_entry: RoombaConfigEntry) -> tuple[str, Any]:
    """The key of the robot's schedule, and what it has reported under it."""
    reported = roomba_reported_state(config_entry.runtime_data.roomba)
    key = schedule_key(reported)
    if key is None:
        raise ServiceValidationError(
            "This robot does not report a schedule, so there is nothing to write to.",
            translation_domain=DOMAIN, translation_key="no_robot_schedule",
        )
    return key, copy.deepcopy(reported[key])


def is_legacy(config_entry: RoombaConfigEntry) -> bool:
    """Whether the robot has one time for each weekday. Refused when it has no schedule."""
    return _stored(config_entry)[0] == LEGACY_KEY


def no_field_for(name: str) -> ServiceValidationError:
    return ServiceValidationError(
        f"This robot's schedule has no field for {name}.",
        translation_domain=DOMAIN, translation_key="schedule_field_unsupported",
        translation_placeholders={"field": name},
    )


def _refuse_frequency(call: dict[str, Any], *, once: bool = False) -> None:
    """`once`: the schedule to change is a one-time one and may stay so."""
    frequency = str(call.get("frequency") or "WEEKLY").upper()
    if frequency != "WEEKLY" and not (once and frequency == "ONCE"):
        raise ServiceValidationError(
            "This robot's schedule only repeats weekly.",
            translation_domain=DOMAIN, translation_key="schedule_only_weekly",
        )


def _refuse_what_it_cannot_hold(call: dict[str, Any], *, legacy: bool) -> None:
    """What the format cannot hold, each with its own message."""
    # Name and pad wetness have a field in neither format, rooms only in the modern one.
    unsupported = ["name", "pad_wetness"]
    if legacy:
        unsupported.append("rooms")
    for name in unsupported:
        if call.get(name):
            raise no_field_for(name)
    if call.get("room_passes") and not call.get("rooms"):
        raise ServiceValidationError(
            "Rooms with their own settings (room_passes) need rooms too.",
            translation_domain=DOMAIN,
            translation_key="schedule_room_passes_without_rooms",
        )
    if legacy and not call.get("enabled", True):
        raise ServiceValidationError(
            "This robot's schedule cannot keep a cleaning that is off.",
            translation_domain=DOMAIN, translation_key="schedule_cannot_be_off",
        )


def _days(call: dict[str, Any]) -> list[int]:
    """The days as roombapy-prime counts them, 0 is Monday."""
    return sorted({(DAY_KEYS.index(day) - 1) % 7 for day in call.get("days") or []})


def _start(call: dict[str, Any]) -> dt_time | None:
    time = call.get("time")
    return None if time is None else dt_time(int(time.hour), int(time.minute))


def day_taken(days: set[int]) -> ServiceValidationError:
    names = ", ".join(weekday_names(days))
    return ServiceValidationError(
        f"Another schedule already cleans on these days: {names}.",
        translation_domain=DOMAIN, translation_key="schedule_day_taken",
        translation_placeholders={"days": names},
    )


def days_held(schedules: list[Schedule]) -> set[int]:
    """Every weekday with a cleaning, on or off."""
    return {day for one in schedules for day in one.weekdays}


def without_days(schedules: list[Schedule], days: set[int]) -> list[Schedule]:
    """The schedules without these days. One that loses all of its days goes."""
    left = [
        replace(one, weekdays=[day for day in one.weekdays if day not in days])
        for one in schedules
    ]
    return [one for one in left if one.weekdays]


def _minutes(start: dt_time | None) -> int:
    return start.hour * 60 + start.minute if start is not None else 0


def refuse_too_close(others: list[Schedule], days: set[int], start: dt_time | None) -> None:
    """Refuse a cleaning nearer to another one of these days than the app's three hours."""
    clash = {
        day for one in others for day in one.weekdays
        if day in days and abs(_minutes(one.start) - _minutes(start)) < SAME_DAY_GAP_H * 60
    }
    if not clash:
        return
    names = ", ".join(weekday_names(clash))
    raise ServiceValidationError(
        f"Another clean is within {SAME_DAY_GAP_H} h on these days: {names}. "
        "Same-day cleans must be at least that far apart.",
        translation_domain=DOMAIN, translation_key="schedule_too_close",
        translation_placeholders={"days": names, "hours": str(SAME_DAY_GAP_H)},
    )


def _rejected(err: Exception) -> ServiceValidationError:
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


@dataclass(frozen=True)
class Written:
    """What became of a write, as the list shows it: as sent, and as the robot has reported it."""

    sent: list[dict[str, Any]]
    #: None: it has not reported the schedule.
    stored: list[dict[str, Any]] | None

    @property
    def confirmed(self) -> bool:
        return self.stored is not None


async def async_edit(
    config_entry: RoombaConfigEntry, edit: Callable[[list[Schedule]], list[Schedule]]
) -> Written:
    """Write what `edit` makes of all schedules, in the order the robot has them. Nothing else
    is written between its reading and its writing.

    Why: docs/development/schedules.md#a-write-replaces-everything
    """
    data = config_entry.runtime_data
    robot = data.classic_robot
    if robot is None:
        raise ServiceValidationError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        )
    if data.dock_sleep is not None:
        await data.dock_sleep.async_know_state()
    key, before = _stored(config_entry)
    wanted: list[Schedule] = []

    def checked(held: list[Schedule]) -> list[Schedule]:
        nonlocal before
        before = _stored(config_entry)[1]
        # roombapy-prime keeps the entries that it cannot read, and does not show them.
        unread = len(before) - len(held) if key == MODERN_KEY else 0
        wanted[:] = edit(held)
        if len(wanted) + unread > SCHEDULE2_MAX_ENTRIES:
            raise ServiceValidationError(
                f"This robot holds at most {SCHEDULE2_MAX_ENTRIES} schedules.",
                translation_domain=DOMAIN, translation_key="schedule_too_many",
                translation_placeholders={"max": str(SCHEDULE2_MAX_ENTRIES)},
            )
        return wanted

    reported = True
    try:
        await robot.edit_schedules(checked)
    except (InvalidArgumentError, NotSupportedError) as err:
        raise _rejected(err) from err
    except ShadowError as err:
        # The library's own message can carry the robot's address.
        raise HomeAssistantError(
            "Not connected to the robot.",
            translation_domain=DOMAIN, translation_key="robot_not_connected",
        ) from err
    except CommandError:
        _LOGGER.info("roomba_plus: the robot has not reported the schedule as it was sent")
        # It may have stored it in another way, for example with another time.
        reported = _stored(config_entry)[1] != before
    names = classic_room_name(config_entry)
    _key, now = _stored(config_entry)
    shown = schedule2_schedules(now, names) if key == MODERN_KEY else legacy_schedules(now)
    return Written(
        classic_schedules(wanted, names),
        shown if reported else None,
    )


def _answer(written: Written, one: Schedule) -> dict[str, Any]:
    """The schedule with the days of `one` as stored, or as sent when it was not, and all
    `ids` on these days.

    Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
    """
    days, clock = weekday_names(one.weekdays), f"{one.start:%H:%M}"
    for shown in (written.stored or [], written.sent):
        holding = [s for s in shown if set(days) <= set(s["days"])]
        match = (
            next((s for s in holding if s["time"] == clock), None)
            or next(iter(holding), None)
            # On `cleanSchedule` a call with three days makes three.
            or next((s for s in shown if days[0] in s["days"]), None)
        )
        if match is not None:
            return {
                **match, "confirmed": shown is written.stored,
                "ids": [s["id"] for s in shown if set(days) & set(s["days"])],
            }
    return {"id": None, "confirmed": False, "ids": []}  # pragma: no cover - what was sent is there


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


@dataclass(frozen=True)
class Rooms:
    """What a call says about rooms: the command as `clean_room` builds it, or the whole home."""

    command: dict[str, Any] = field(default_factory=dict)
    #: In the order of the regions of `command`.
    room_ids: list[str] = field(default_factory=list)
    #: What the call says about single rooms, by their id.
    options: dict[str, dict[str, Any]] = field(default_factory=dict)

    def put_into(self, schedule: Schedule) -> Schedule:
        """The schedule cleans these from now on. Everything else in it stays.

        A stored `cmdStr` goes: it would sit beside the new command.
        """
        stored: dict[str, Any] = schedule.stored if isinstance(schedule.stored, dict) else {}
        command = {"command": "start", **copy.deepcopy(self.command)}
        self._keep_settings(command, schedule2_command(stored) or {})
        kept = {key: value for key, value in stored.items() if key != "cmdStr"}
        return replace(schedule, rooms=None, cleans_all=None, stored={**kept, "cmd": command})

    def _keep_settings(self, command: dict[str, Any], old: dict[str, Any]) -> None:
        """A room that stays keeps its stored `params`, under the options the call names.

        Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
        """
        if old.get("pmap_id") is not None and command.get("pmap_id") != old["pmap_id"]:
            return  # the map changed: the stored settings are not this room's
        stored = {
            (region.get("type"), region.get("region_id")): region["params"]
            for region in old.get("regions") or []
            if isinstance(region, dict) and isinstance(region.get("params"), dict)
        }
        for region, room_id in zip(command.get("regions") or [], self.room_ids):
            settings = stored.get((region.get("type"), region.get("region_id")))
            if settings is None:
                continue  # a new room: keep the params just built for it
            built, named = region.get("params") or {}, self.options.get(room_id, {})
            said = [
                *(("noAutoPasses", "twoPass") if "two_pass" in named else ()),
                *((commands.GENTLE_PARAM_KEY,) if "gentle" in named else ()),
            ]
            region["params"] = {**settings, **{key: built[key] for key in said if key in built}}


async def async_rooms(
    hass: HomeAssistant, config_entry: Any, call: dict[str, Any],
) -> Rooms | None:
    """The rooms the call names; with an empty list the whole home, and None without one."""
    rooms = call.get("rooms")
    if rooms is None:
        return None
    if not rooms:
        return Rooms()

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
    return Rooms(cmd or {}, room_ids, by_id)


def each_day_apart(schedule: Schedule, *, legacy: bool) -> list[Schedule]:
    """On `cleanSchedule` every day is a schedule of its own."""
    if not legacy:
        return [schedule]
    return [replace(schedule, weekdays=[day]) for day in schedule.weekdays]


async def async_create(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`create_schedule` on a Classic robot: a new schedule on these days at this time."""
    legacy = is_legacy(config_entry)
    _refuse_frequency(call)
    _refuse_what_it_cannot_hold(call, legacy=legacy)
    new = Schedule(weekdays=_days(call), start=_start(call), enabled=bool(call.get("enabled", True)))
    days = set(new.weekdays)
    # First, so that an unknown room is reported as one.
    if (rooms := await async_rooms(hass, config_entry, call)) is not None:
        new = rooms.put_into(new)

    def edit(held: list[Schedule]) -> list[Schedule]:
        taken = days_held(held) & days
        if call.get("replace_day"):
            held = without_days(held, days)
        elif taken and (legacy or not call.get("allow_same_day")):
            raise day_taken(taken)
        else:
            refuse_too_close(held, days, new.start)
        return [*held, *each_day_apart(new, legacy=legacy)]

    return _answer(await async_edit(config_entry, edit), new)


def _place(held: list[Schedule], schedule_id: str) -> int:
    ids = schedule_ids(held)
    if schedule_id not in ids:
        raise _gone(schedule_id)
    return ids.index(schedule_id)


async def async_update(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`update_schedule` on a Classic robot: days, time, rooms or on/off, the rest kept."""
    legacy = is_legacy(config_entry)
    schedule_id = _schedule_id(call)
    _refuse_what_it_cannot_hold(call, legacy=legacy)
    rooms = await async_rooms(hass, config_entry, call)
    changed = Schedule()

    def edit(held: list[Schedule]) -> list[Schedule]:
        nonlocal changed
        at = _place(held, schedule_id)
        old, before, after = held[at], held[:at], held[at + 1:]
        _refuse_frequency(call, once=old.frequency == ScheduleFrequency.ONCE)
        changed = replace(
            old, weekdays=_days(call) or old.weekdays, start=_start(call) or old.start,
        )
        if call.get("enabled") is not None:
            changed = replace(changed, enabled=bool(call["enabled"]))
        if str(call.get("frequency") or "").upper() == "WEEKLY":
            changed = replace(changed, frequency=ScheduleFrequency.WEEKLY)
        if rooms is not None:
            changed = rooms.put_into(changed)
        # Only what the call brings together is checked.
        # Why: docs/development/schedules.md#no-day-is-taken-silently
        days = set(changed.weekdays)
        gained = days - set(old.weekdays)
        new = days if changed.start != old.start else gained
        taken = days_held(before + after) & gained
        if call.get("replace_day"):
            # A day it already shares stays shared, and keeps the gap.
            before, after, new = without_days(before, gained), without_days(after, gained), new - gained
        elif taken and (legacy or not call.get("allow_same_day")):
            raise day_taken(taken)
        refuse_too_close(before + after, new, changed.start)
        return [*before, *each_day_apart(changed, legacy=legacy), *after]

    return _answer(await async_edit(config_entry, edit), changed)


async def async_delete(hass: HomeAssistant, config_entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """`delete_schedule` on a Classic robot: its days hold no cleaning any more."""
    schedule_id = _schedule_id(call)

    def edit(held: list[Schedule]) -> list[Schedule]:
        at = _place(held, schedule_id)
        return [*held[:at], *held[at + 1:]]

    await async_edit(config_entry, edit)
    return {"deleted": schedule_id}
