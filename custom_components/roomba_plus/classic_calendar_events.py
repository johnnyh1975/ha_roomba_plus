"""What the calendar of a Classic robot does to its schedule.

One event of the calendar is one weekday of one stored schedule: an entry
for Monday, Wednesday and Friday shows as three. A change to an event
touches that day of that entry only, and keeps its rooms and settings.
"""

from __future__ import annotations

import copy
from datetime import time as dt_time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import room_cleaning
from .calendar_rooms import AmbiguousRoomError, match_rooms
from .classic_schedule_actions import (
    _check_size,
    _create,
    _day_taken,
    _entry_days,
    _entry_time,
    _legacy_days,
    _rejected,
    _room_cmd,
    _set_command,
    _state,
    _stored_regions,
    _too_close,
    _too_close_error,
    make_weekly,
    write_schedule,
)
from .classic_schedule_write import (
    LEGACY_KEY,
    ScheduleFormatError,
    legacy_with_entry,
    legacy_without_day,
    schedule2_without_day,
    schedule_lock,
)
from .const import DOMAIN
from .schedule_parser import region_ids_of_entry
from .schedules import DAY_KEYS


def event_uid(weekday: int, hour: int, minute: int, region_ids: list[str]) -> str:
    """An event's identity: its weekday (Sunday first), time and rooms.

    By content, not by position: the robot's list may change between
    reading an event and changing it.
    """
    return f"weekday-{weekday}-{hour:02d}{minute:02d}-{','.join(region_ids)}"


def _day_of(uid: str | None) -> int | None:
    parts = str(uid or "").split("-")
    if len(parts) < 2 or parts[0] != "weekday" or parts[1] not in {str(d) for d in range(7)}:
        return None
    return int(parts[1])


def _unknown() -> ServiceValidationError:
    return ServiceValidationError(
        "That schedule entry cannot be identified on the robot.",
        translation_domain=DOMAIN, translation_key="schedule_entry_unknown",
    )


def _find(entries: list[Any], uid: str, day: int) -> int:
    """Where the entry behind this event is; refused when it is gone."""
    for index, entry in enumerate(entries):
        clock = _entry_time(entry)
        if clock is None or day not in _entry_days(entry) or not entry.get("enabled", False):
            continue
        if event_uid(day, *divmod(clock, 60), region_ids_of_entry(entry)) == uid:
            return index
    raise _unknown()


async def rooms_in(
    hass: HomeAssistant, config_entry: Any, summary: str, text: str
) -> list[str] | None:
    """The rooms an event names, or None for the whole home.

    An ordinary title such as "Morning" is the whole home. What follows a
    colon, as in our own "Cleaning: Kitchen", has to be a room.
    """
    backend = room_cleaning.async_get_room_cleaning_backend(config_entry, hass)
    names = {**await backend.zones_by_name(), **await backend.available_rooms()} if backend else {}
    try:
        found = match_rooms(text, {name: name for name in names})
    except AmbiguousRoomError as err:
        raise ServiceValidationError(
            str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected",
            translation_placeholders={"reason": str(err)},
        ) from err
    if not found and summary.partition(":")[2].strip():
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="calendar_room_not_found",
            translation_placeholders={
                "text": summary.strip()[:80], "known": ", ".join(sorted(names))[:200] or "none",
            },
        )
    return found or None


async def async_create(
    hass: HomeAssistant, config_entry: Any, *,
    days: list[int], hour: int, minute: int, rooms: list[str] | None,
) -> bool:
    """A new weekly cleaning, beside the ones already there."""
    async with schedule_lock(config_entry.entry_id):
        answer = await _create(hass, config_entry, {
            "days": [DAY_KEYS[d] for d in days], "time": dt_time(hour, minute),
            "rooms": rooms, "allow_same_day": True,
        })
    return bool(answer["confirmed"])


async def async_move(
    hass: HomeAssistant, config_entry: Any, uid: str, *,
    days: list[int], hour: int, minute: int, rooms: list[str] | None, weekly: bool,
) -> bool:
    """The event's day, time or rooms changed. `rooms` None keeps them, [] is the whole home.
    `weekly` makes a one-time cleaning repeat.
    """
    async with schedule_lock(config_entry.entry_id):
        key, current = _state(config_entry)
        day = _day_of(uid)
        if day is None:
            raise _unknown()
        try:
            if key == LEGACY_KEY:
                taken = (_legacy_days(current) - {day}) & set(days)
                if taken:
                    raise _day_taken(taken)
                if rooms:
                    raise ScheduleFormatError("This robot's schedule has no rooms.")
                schedule: Any = legacy_without_day(current, day)
                for new in days:
                    schedule = legacy_with_entry(schedule, weekday=new, hour=hour, minute=minute)
            else:
                index = _find(current, uid, day)
                old = current[index]
                others = [
                    *current[:index], *schedule2_without_day([old], day), *current[index + 1:],
                ]
                if days != [day] or hour * 60 + minute != _entry_time(old):
                    clash = _too_close(others, set(days), hour, minute)
                    if clash:
                        raise _too_close_error(clash)
                entry = copy.deepcopy(old)
                entry["start"] = {**entry["start"], "day": sorted(days), "hour": hour, "min": minute}
                if weekly:
                    make_weekly(entry)
                if rooms is not None:
                    cmd = await _room_cmd(hass, config_entry, {"rooms": rooms}, *_stored_regions(old))
                    _set_command(entry, cmd, cleared=not rooms)
                # In the old entry's place, or right after what is left of it.
                at = index + len(others) - len(current) + 1
                schedule = [*others[:at], entry, *others[at:]]
                _check_size(schedule)
        except ScheduleFormatError as err:
            raise _rejected(err) from err
        return await write_schedule(config_entry, key, schedule)


async def async_remove(config_entry: Any, uid: str) -> bool:
    """The event's day taken out of its entry; the other days and entries stay."""
    async with schedule_lock(config_entry.entry_id):
        key, current = _state(config_entry)
        day = _day_of(uid)
        if day is None:
            raise _unknown()
        schedule: Any
        if key == LEGACY_KEY:
            schedule = legacy_without_day(current, day)
        else:
            index = _find(current, uid, day)
            schedule = [
                *current[:index], *schedule2_without_day([current[index]], day), *current[index + 1:],
            ]
        return await write_schedule(config_entry, key, schedule)
