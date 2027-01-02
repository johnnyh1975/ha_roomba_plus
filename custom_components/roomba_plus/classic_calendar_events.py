"""What the calendar of a Classic robot does to its schedule.

One event of the calendar is one weekday of one stored schedule: an entry
for Monday, Wednesday and Friday shows as three. A change to an event
touches that day of that entry only, and keeps its rooms and settings.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import time as dt_time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from roombapy_prime.models import Schedule, ScheduleFrequency

from . import classic_schedule_actions as actions, room_cleaning
from .calendar_rooms import AmbiguousRoomError, match_rooms
from .const import DOMAIN
from .schedule_parser import region_ids_of_entry
from .schedules import DAY_KEYS


def event_uid(weekday: int, hour: int, minute: int, region_ids: list[str]) -> str:
    """An event's identity: its weekday (Sunday first), time and rooms.

    By content, not by position: the robot's list may change between
    reading an event and changing it.
    """
    return f"weekday-{weekday}-{hour:02d}{minute:02d}-{','.join(region_ids)}"


def _unknown() -> ServiceValidationError:
    return ServiceValidationError(
        "That schedule entry cannot be identified on the robot.",
        translation_domain=DOMAIN, translation_key="schedule_entry_unknown",
    )


def _find(held: list[Schedule], uid: str) -> tuple[int, int]:
    """Where the schedule behind this event is, and the event's day in it; refused when it is
    gone.
    """
    for place, one in enumerate(held):
        if one.start is None or not one.enabled or not isinstance(one.stored, dict):
            continue
        rooms = region_ids_of_entry(one.stored)
        for day in one.weekdays:
            if event_uid((day + 1) % 7, one.start.hour, one.start.minute, rooms) == uid:
                return place, day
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
    """A new weekly cleaning, beside the ones already there. True once the robot reports it."""
    answer = await actions.async_create(hass, config_entry, {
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
    legacy = actions.is_legacy(config_entry)
    if legacy and rooms:
        raise actions.no_field_for("rooms")
    found = await actions.async_rooms(hass, config_entry, {"rooms": None if legacy else rooms})
    weekdays, start = sorted((day - 1) % 7 for day in days), dt_time(hour, minute)

    def edit(held: list[Schedule]) -> list[Schedule]:
        place, day = _find(held, uid)
        old = held[place]
        moved = replace(old, weekdays=weekdays, start=start)
        if weekly:
            moved = replace(moved, frequency=ScheduleFrequency.WEEKLY)
        if found is not None:
            moved = found.put_into(moved)
        before = [*held[:place], *actions.without_days([old], {day})]
        others = [*before, *held[place + 1:]]
        if legacy and (taken := actions.days_held(others) & set(weekdays)):
            raise actions.day_taken(taken)
        if (weekdays, start) != ([day], old.start):
            actions.refuse_too_close(others, set(weekdays), start)
        # In the old entry's place, or right after what is left of it.
        return [*before, *actions.each_day_apart(moved, legacy=legacy), *held[place + 1:]]

    return (await actions.async_edit(config_entry, edit)).confirmed


async def async_remove(config_entry: Any, uid: str) -> bool:
    """The event's day taken out of its entry; the other days and entries stay."""

    def edit(held: list[Schedule]) -> list[Schedule]:
        place, day = _find(held, uid)
        return [
            *held[:place], *actions.without_days([held[place]], {day}), *held[place + 1:],
        ]

    return (await actions.async_edit(config_entry, edit)).confirmed
