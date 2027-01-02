"""The rooms that a schedule is given, by the action or in the text of a calendar event.

Why: docs/development/schedules.md#what-a-room-in-a-schedule-can-be-called
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from roombapy_prime.models import Room, Schedule

from . import room_cleaning
from .calendar_rooms import AmbiguousRoomError, match_rooms
from .commands import ZID_PREFIX
from .const import DOMAIN

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

#: A room or zone as GET /schedules lists it: `map/12`, `map/zid_3`. The map can be missing.
_ID = re.compile(r"^(?:(?P<map>[^/]+)/)?(?P<local>(?:zid_)?\d+)$")


def _room(ref: str, on_map: str | None) -> Room | None:
    """The room of an id, None where nobody says on which map."""
    named, _, local = ref.rpartition("/")
    map_id = named or on_map
    if not map_id:
        return None
    return Room(local.removeprefix(ZID_PREFIX), None, local.startswith(ZID_PREFIX), map_id, None)


def _by_id(schedule: Schedule | None) -> dict[str, Room]:
    """The rooms that the schedule has, by every id they can be given by. A bare number is the
    room where it has a zone of that number too."""
    held: dict[str, Room] = {}
    rooms = (schedule.rooms or []) if schedule is not None else []
    for room in sorted(rooms, key=lambda one: one.is_zone):
        local = f"{ZID_PREFIX}{room.room_id}" if room.is_zone else room.room_id
        for ref in (f"{room.map_id}/{local}", local, room.room_id):
            held.setdefault(ref, replace(room, name=None, map_name=None))
    return held


def _map_of(asked: Iterable[str], schedule: Schedule | None) -> str | None:
    """The map that the ids name, else the one of the schedule. Refused when they name two."""
    maps = {found["map"] for one in asked if (found := _ID.match(one)) and found["map"]}
    if len(maps) > 1:
        raise ServiceValidationError(
            "A schedule cleans the rooms of one map.",
            translation_domain=DOMAIN, translation_key="schedule_rooms_two_maps",
        )
    held = (schedule.rooms or []) if schedule is not None else []
    return next(iter(maps), None) or next((room.map_id for room in held), None)


async def async_find(
    hass: HomeAssistant, entry: RoombaConfigEntry, asked: list[str], schedule: Schedule | None
) -> dict[str, Room]:
    """The room for each name or id. `schedule` is the one that is to get them."""
    backend = room_cleaning.async_get_room_cleaning_backend(entry, hass)
    if backend is None:
        raise ServiceValidationError(
            "Roomba+ knows no rooms of this robot: add the iRobot account or "
            "name the rooms.", translation_domain=DOMAIN,
            translation_key="schedule_room_backend_unavailable",
        )
    asked = [one.strip() for one in asked]
    on_map = _map_of(asked, schedule)
    known = await backend.available_rooms(on_map)
    names = {name.casefold() for name in known}
    held, lookup = _by_id(schedule), known
    found: dict[str, Room] = {}
    unknown: list[str] = []
    for one in asked:
        room = held.get(one) if one.casefold() not in names else None
        if room is None:
            ids, missing = room_cleaning.match_room_names(lookup, [one], backend.bare_map)
            if missing and lookup is known:
                # It can be a zone, or a room whose name another map has too.
                lookup = {**await backend.zones_by_name(), **known}
                ids, missing = room_cleaning.match_room_names(lookup, [one], backend.bare_map)
            # One without a name goes by its number; roombapy-prime refuses it if the map has none.
            ref = one if missing and _ID.match(one) else next(iter(ids), None)
            room = _room(ref, backend.bare_map or on_map) if ref else None
        if room is None:
            unknown.append(one)
        else:
            found[one] = room
    if unknown and not known:
        raise ServiceValidationError(
            "No named rooms were found for this robot; name the rooms in the "
            "iRobot app, then schedule them.", translation_domain=DOMAIN,
            translation_key="schedule_no_rooms_configured",
        )
    if unknown:
        raise ServiceValidationError(
            f"Unknown room(s): {', '.join(unknown)}. Known rooms: "
            f"{', '.join(sorted(known))}.", translation_domain=DOMAIN,
            translation_key="schedule_unknown_rooms",
            translation_placeholders={
                "rooms": ", ".join(unknown), "known": ", ".join(sorted(known)),
            },
        )
    return found


async def async_named_in(
    hass: HomeAssistant, entry: RoombaConfigEntry, summary: str, text: str,
    on_map: str | None = None,
) -> list[str] | None:
    """The names of the rooms in an event's text, or None when it names none.

    An ordinary title such as "Morning" names none. What follows a colon, as in our own
    "Cleaning: Kitchen", has to be a room.
    """
    backend = room_cleaning.async_get_room_cleaning_backend(entry, hass)
    names = {**await backend.zones_by_name(), **await backend.available_rooms(on_map)} if backend else {}
    try:
        found = match_rooms(text, {name: name for name in names})
        for one in found:
            # Two rooms of one name on a map are offered as "Bathroom" and "Bathroom (12)".
            if twins := [name for name in names if name.startswith(f"{one} (")]:
                raise AmbiguousRoomError(one, [one, *twins])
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
