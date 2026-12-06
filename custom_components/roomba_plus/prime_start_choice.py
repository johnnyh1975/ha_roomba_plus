"""The suction level a Prime clean started from Home Assistant carries.

SENT WITH THE START, AS THE APP DOES (4.8-13, #279). The suction select
and the vacuum's fan speed used to write `rw-settings.suctionLevel`, a
stored setting the iRobot app never writes: it sends the suction with
each clean, at the top of the start command and per region
(claude/APK_SAUGSTUFE_RECHERCHE.md, F1 and F4). On @rafgirao's Max 600
a lowered level written there came back one step higher, from the robot
itself, more often than not.

So the level is now a choice of ours, like the cleaning mode, and goes
out with every region start Home Assistant sends (`commands.
region_suction`). What it shows, in this order:

  1. the level picked in Home Assistant since the robot's last start;
  2. the level of the robot's last start, from wherever it came;
  3. nothing: the start then carries no level, and the robot uses its
     own.

A pick is tied to the robot's last start at that moment, as the
cleaning mode's is (4.5.3): a start after it, from the app or from here,
is what the robot did and shows instead. The pick lives in the runtime
data; the select restores it after a restart.
"""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .reported_state import roomba_reported_state

__all__ = [
    "SIGNAL_SUCTION_PICK",
    "last_start_command",
    "prime_suction_choice",
    "set_prime_suction_pick",
    "start_marker",
    "suction_from_last_start",
]

#: Sent with the robot's blid when the pick changes, so the select and
#: the vacuum's fan speed show it at once.
SIGNAL_SUCTION_PICK = "roomba_plus_suction_pick_{}"


def last_start_command(config_entry: Any) -> dict[str, Any] | None:
    """The robot's last command when it was a `start`, else None.

    Prime keeps it in the `rw-software` named shadow, Classic in its
    ordinary state. Only a `start` counts: `drypad` and `washpad` carry
    regions and a mode too, and neither is a cleaning choice.
    """
    data = getattr(config_entry, "runtime_data", None)
    coordinator = getattr(data, "prime_status_coordinator", None)
    shadows = getattr(coordinator, "data", None)
    if not isinstance(shadows, dict):
        roomba = getattr(data, "roomba", None)
        state = roomba_reported_state(roomba) if roomba is not None else None
        if isinstance(state, dict):
            shadows = {"rw-software": {"lastCommand": state.get("lastCommand")}}
    if not isinstance(shadows, dict):
        return None
    software = shadows.get("rw-software")
    last = software.get("lastCommand") if isinstance(software, dict) else None
    if not isinstance(last, dict) or last.get("command") != "start":
        return None
    return last


def start_marker(config_entry: Any) -> Any:
    """What tells one start from the next: its `time`, or the whole
    command when it has none. JSON-safe, for the restore data."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    if last.get("time") is not None:
        return last.get("time")
    return json.dumps(last, sort_keys=True, default=str)


def _level(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def suction_from_last_start(config_entry: Any) -> int | None:
    """The suction level of the robot's last start: at the top of its
    params, else the first region's."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    params = last.get("params")
    if isinstance(params, dict) and _level(params.get("suctionLevel")) is not None:
        return _level(params.get("suctionLevel"))
    for region in last.get("regions") or []:
        if isinstance(region, dict):
            return _level((region.get("params") or {}).get("suctionLevel"))
    return None


def prime_suction_choice(config_entry: Any) -> int | None:
    """The level a start from Home Assistant carries: the pick since the
    robot's last start, else that start's level, else None."""
    pick = getattr(getattr(config_entry, "runtime_data", None), "prime_suction_pick", None)
    if pick is not None and pick[1] == start_marker(config_entry):
        return int(pick[0])
    return suction_from_last_start(config_entry)


def set_prime_suction_pick(
    hass: HomeAssistant | None, config_entry: Any, level: int, base: Any = ...,
) -> None:
    """Pick `level`, tied to the robot's last start (or to `base`, when
    a restored pick names the start it was made after)."""
    data = config_entry.runtime_data
    data.prime_suction_pick = (level, start_marker(config_entry) if base is ... else base)
    if hass is not None:
        async_dispatcher_send(hass, SIGNAL_SUCTION_PICK.format(data.blid))
