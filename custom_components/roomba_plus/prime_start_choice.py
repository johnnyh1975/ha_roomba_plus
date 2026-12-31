"""The suction and the wetness a Prime start takes along.

Only what was picked is sent. The select also shows the last start's, which would replace each room's own.
Why: docs/development/controls.md#what-a-start-takes-along-is-not-a-setting
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import capabilities
from .prime_coordinator import get_prime_capability_flags
from .reported_state import loaded_data
from .robot_command import RobotCommand

if TYPE_CHECKING:
    from roombapy_prime.models.robot_settings import CapabilityFlags
    from .models import RoombaConfigEntry

__all__ = [
    "SIGNAL_SUCTION_PICK",
    "SIGNAL_WETNESS_PICK",
    "prime_wetness_choice",
    "prime_wetness_pick_level",
    "set_prime_wetness_pick",
    "wetness_from_last_start",
    "prime_suction_pick_level",
    "last_start_command",
    "prime_suction_choice",
    "set_prime_suction_pick",
    "start_marker",
    "suction_from_last_start",
]

#: Sent with the robot's blid when the pick changes, so the select and
#: the vacuum's fan speed show it at once.
SIGNAL_SUCTION_PICK = "roomba_plus_suction_pick_{}"
#: The same for the pad wetness pick.
SIGNAL_WETNESS_PICK = "roomba_plus_wetness_pick_{}"


def last_start_command(config_entry: RoombaConfigEntry) -> RobotCommand | None:
    """The robot's last command when it was a `start`, else None.

    Only a `start` counts: `drypad` and `washpad` carry regions and a mode too,
    and neither is a cleaning choice.
    """
    data = loaded_data(config_entry)
    last = RobotCommand.last(data) if data is not None else None
    return last if last is not None and last.command == "start" else None


def start_marker(config_entry: Any) -> Any:
    """What tells one start from the next: its `time`, or the whole
    command when it has none. JSON-safe, for the restore data."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    if last.time is not None:
        return last.time
    return json.dumps(last.sent, sort_keys=True, default=str)


def suction_from_last_start(config_entry: Any) -> int | None:
    """The suction level of the robot's last start: at the top of its
    params, else the first region's."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    return last.settings.suction or (last.regions[0].settings.suction if last.regions else None)


#: The words stay until 5.0, for automations. The app says light 1, normal 2, deep 4.
PRIME_SUCTION_LEVELS: dict[int, str] = {1: "low", 2: "light", 3: "normal", 4: "deep"}


def suction_levels(config_entry: Any) -> dict[int, str]:
    """The levels this robot offers: 1 up to `cap.suctionLvl`, a count:
    up to 1 none, 2 two, 4 and up four.
    All four while the robot has not said."""
    try:
        cap, _dock = get_prime_capability_flags(config_entry)
    except (AttributeError, KeyError, TypeError, ValueError):
        cap = None
    return suction_levels_of(cap)


def suction_levels_of(cap: CapabilityFlags | None) -> dict[int, str]:
    """`suction_levels` from a capability object already read."""
    count = cap.suction_lvl if cap is not None else None
    if not isinstance(count, int) or isinstance(count, bool):
        return dict(PRIME_SUCTION_LEVELS)
    if count <= 1:
        return {}
    return {level: name for level, name in PRIME_SUCTION_LEVELS.items() if level <= count}


def _has_suction_levels(config_entry: Any) -> bool:
    """False when the robot says it has no choice (`cap.suctionLvl` 1 or
    less); unknown counts as having
    them, as for the select."""
    return bool(suction_levels(config_entry))


def _standing_pick(config_entry: RoombaConfigEntry, attr: str) -> int | None:
    """The pick in `attr` while no start has followed it, else None."""
    pick = getattr(loaded_data(config_entry), attr, None)
    if not isinstance(pick, tuple) or not isinstance(pick[0], int):
        return None
    marker = start_marker(config_entry)
    if marker is not None and pick[1] != marker:
        return None
    return int(pick[0])


def prime_suction_pick_level(config_entry: Any) -> int | None:
    """The level picked in Home Assistant that the next start carries,
    or None. A start since the pick ends it; a robot without suction
    levels never carries one."""
    level = _standing_pick(config_entry, "prime_suction_pick")
    if level is None or not _has_suction_levels(config_entry):
        return None
    return level


def prime_suction_choice(config_entry: Any) -> int | None:
    """The level the select shows: the pick, else the last start's."""
    picked = prime_suction_pick_level(config_entry)
    if picked is not None:
        return picked
    return suction_from_last_start(config_entry)


def set_prime_suction_pick(
    hass: HomeAssistant | None, config_entry: RoombaConfigEntry, level: int, base: Any = ...,
) -> None:
    """Pick `level`, tied to the robot's last start (or to `base`, when
    a restored pick names the start it was made after)."""
    data = config_entry.runtime_data
    data.prime_suction_pick = (level, start_marker(config_entry) if base is ... else base)
    if hass is not None:
        async_dispatcher_send(hass, SIGNAL_SUCTION_PICK.format(data.blid))


def wetness_from_last_start(config_entry: Any) -> int | None:
    """The pad wetness of the robot's last start: at the top of its
    params, else the first region that carries one (a room that only
    vacuums carries none)."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    levels = (last.settings.pad_wetness, *(r.settings.pad_wetness for r in last.regions))
    return next((level for level in levels if level is not None), None)


def prime_wetness_pick_level(config_entry: Any) -> int | None:
    """The pad wetness picked in Home Assistant that the next start
    carries, or None: also while the robot has not said how many levels
    it has, and for a level it does not have."""
    level = _standing_pick(config_entry, "prime_wetness_pick")
    if level is None:
        return None
    levels = capabilities.pad_wetness_levels(config_entry)
    if not levels or not 1 <= level <= levels:
        return None
    return level


def prime_wetness_choice(config_entry: Any) -> int | None:
    """The wetness the select shows: the pick, else the last start's."""
    picked = _standing_pick(config_entry, "prime_wetness_pick")
    if picked is not None:
        return picked
    return wetness_from_last_start(config_entry)


def set_prime_wetness_pick(
    hass: HomeAssistant | None, config_entry: RoombaConfigEntry, level: int, base: Any = ...,
) -> None:
    """Pick the pad wetness `level`, tied as the suction pick is."""
    data = config_entry.runtime_data
    data.prime_wetness_pick = (level, start_marker(config_entry) if base is ... else base)
    if hass is not None:
        async_dispatcher_send(hass, SIGNAL_WETNESS_PICK.format(data.blid))
