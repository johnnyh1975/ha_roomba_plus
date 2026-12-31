"""A mission began, as the event `roomba_plus_mission_started`. Once, not again after a recharge.

Not for a mission that runs at the setup: that one began before.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .area_resolver import async_area_for_room
from .const import EVENT_MISSION_STARTED
from .models import prime_names_here
from .robot_command import RobotCommand

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

#: How old a Prime command may be to describe the start. The cloud can take a
#: minute to report it, and a schedule sends none, so an old one says nothing.
PRIME_COMMAND_MAX_AGE_SEC = 300


@callback
def fire_mission_started(
    hass: HomeAssistant,
    entry: Any,
    *,
    initiator: Any,
    scope: Any,
    rooms: list[str] | None,
    mission_number: Any = None,
) -> None:
    """Fire `roomba_plus_mission_started` for this robot."""
    names = [str(r) for r in rooms or [] if r]
    hass.bus.async_fire(EVENT_MISSION_STARTED, {
        "entry_id": entry.entry_id,
        "name": getattr(entry, "title", None),
        "initiator": str(initiator) if initiator else None,
        "scope": str(scope) if scope else None,
        "rooms": names,
        "areas": [async_area_for_room(hass, entry, room) for room in names],
        "mission_number": mission_number,
        "started_at": dt_util.utcnow().isoformat(timespec="seconds"),
    })


def prime_start_details(
    data: RoombaData, now: float | None = None
) -> tuple[str | None, str | None, list[str]]:
    """(initiator, scope, rooms) of a Prime mission starting now, from the last
    command; nothing when that is old or without a time.
    """
    command = RobotCommand.last(data)
    sent = command.time
    now = time.time() if now is None else now
    if (
        sent is None or not 0 <= now - float(sent) <= PRIME_COMMAND_MAX_AGE_SEC
    ):
        return None, None, []
    names = prime_names_here(data, command.map_id)
    rooms = [
        label for r in command.regions if (label := r.name or names.get(r.id) or r.id)
    ]
    return (
        command.initiator,
        "rooms" if rooms else "whole_home",
        rooms,
    )
