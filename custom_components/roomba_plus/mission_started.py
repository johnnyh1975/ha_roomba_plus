"""A mission began, as the event `roomba_plus_mission_started`: once per
mission, unlike the vacuum's `cleaning`, which also comes after a recharge.

`initiator` is who started it, `scope` is `rooms` or `whole_home`, `rooms`
are names with their Home Assistant `areas` in the same order, and
`mission_number` is the robot's counter. What is not known is None.

Not for the first update after setup: that mission began earlier.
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
    from .prime_coordinator import prime_last_command  # noqa: PLC0415

    command = prime_last_command(data) or {}
    sent = command.get("time")
    now = time.time() if now is None else now
    if (
        not isinstance(sent, (int, float)) or isinstance(sent, bool)
        or not 0 <= now - float(sent) <= PRIME_COMMAND_MAX_AGE_SEC
    ):
        return None, None, []
    regions = [
        r for r in command.get("regions") or [] if isinstance(r, dict)
    ]
    names = prime_names_here(data, command.get("p2map_id") or command.get("pmap_id"))
    rooms: list[str] = []
    for region in regions:
        region_id = str(region.get("region_id") or region.get("id") or "")
        label = region.get("region_name") or names.get(region_id) or region_id
        if label:
            rooms.append(str(label))
    initiator = command.get("initiator")
    return (
        str(initiator) if initiator else None,
        "rooms" if rooms else "whole_home",
        rooms,
    )
