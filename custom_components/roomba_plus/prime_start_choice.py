"""The suction level and pad wetness a Prime clean started from Home
Assistant carries.

SENT WITH THE START, AS THE APP DOES (4.8-13, #279). The suction select
and the vacuum's fan speed used to write `rw-settings.suctionLevel`, a
stored setting the iRobot app never writes: it sends the suction with
each clean, at the top of the start command and per region
(claude/APK_SAUGSTUFE_RECHERCHE.md, F1 and F4). On @rafgirao's Max 600
a lowered level written there came back one step higher, from the robot
itself, more often than not.

So the level is now a pick of ours, and goes out with every region
start Home Assistant sends (`commands.region_suction`).

ONLY A PICK IS SENT (review before 4.8.0, F1/F2). The select SHOWS the
level of the robot's last start when nothing was picked since, but that
level is not sent: the last start's first room's level would override
each room's own level in the app, and turn a vacuum-only robot's bare
start into a room start without anyone asking. What it shows:

  1. the level picked in Home Assistant since the robot's last start
     (`prime_suction_pick_level`: the one that is sent);
  2. else the level of the robot's last start, from wherever it came;
  3. else nothing.

A pick is tied to the robot's last start at that moment, as the
cleaning mode's is (4.5.3): a start after it, from the app or from here,
ends it. A last command that is not a start (dock, pause) hides the
last start; the pick then stands, as the cleaning mode's does. A robot
that reports no suction levels (`cap.suctionLvl` 0) gets no level: the
app sends none there either. The pick lives in the runtime data; the
select restores it after a restart.

THE PAD WETNESS THE SAME WAY (4.9.0b3). Its select wrote
`rw-settings.padWetness.padPlate`, which the app never writes either:
it sends the wetness with each start, under the key `cap.ppWetLvl`
decides (APK_WISCHNAESSE_RECHERCHE). The select was also never created
once the settings had arrived, its dotted key matching none of their
top-level keys (independent review 8.12.). A wetness pick is sent only
where the robot has said how many levels it has and the pick is one of
them: the key depends on that count.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import capabilities
from .prime_coordinator import get_prime_capability_flags
from .reported_state import loaded_data, roomba_reported_state

if TYPE_CHECKING:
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


def last_start_command(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """The robot's last command when it was a `start`, else None.

    Prime keeps it in the `rw-software` named shadow, Classic in its
    ordinary state. Only a `start` counts: `drypad` and `washpad` carry
    regions and a mode too, and neither is a cleaning choice.
    """
    data = loaded_data(config_entry)
    coordinator = data.prime_status_coordinator if data is not None else None
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        roomba = data.roomba if data is not None else None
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


#: The Prime suction levels by their number, keyed for the select and the
#: fan speed. 1 is the app's Light preset and its lowest level ("low",
#: 4.9); 2-4 keep their option keys until 5.0, for automations that name
#: them, though the app's presets are light 1, normal 2, deep 4
#: (APK_SAUGSTUFE_RECHERCHE, corrected 8.12.).
PRIME_SUCTION_LEVELS: dict[int, str] = {1: "low", 2: "light", 3: "normal", 4: "deep"}


def suction_levels(config_entry: Any) -> dict[int, str]:
    """The levels this robot offers: 1 up to `cap.suctionLvl`, a count
    (APK_SAUGSTUFE_RECHERCHE F5): up to 1 none, 2 two, 4 and up four.
    All four while the robot has not said."""
    try:
        cap, _dock = get_prime_capability_flags(config_entry)
    except (AttributeError, KeyError, TypeError, ValueError):
        cap = None
    return suction_levels_of(cap)


def suction_levels_of(cap: Any) -> dict[int, str]:
    """`suction_levels` from a capability object already read."""
    count = getattr(cap, "suction_lvl", None) if cap is not None else None
    if not isinstance(count, int) or isinstance(count, bool):
        return dict(PRIME_SUCTION_LEVELS)
    if count <= 1:
        return {}
    return {level: name for level, name in PRIME_SUCTION_LEVELS.items() if level <= count}


def _has_suction_levels(config_entry: Any) -> bool:
    """False when the robot says it has no choice (`cap.suctionLvl` 1 or
    less, independent review 8.12., finding 2); unknown counts as having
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


def _wetness(value: Any) -> int | None:
    """A level from a start's `padWetness`: one of its keys, or a bare
    number."""
    if isinstance(value, dict):
        for key in ("padPlate", "reusable", "disposable"):
            if (level := _level(value.get(key))) is not None:
                return level
        return None
    return _level(value)


def wetness_from_last_start(config_entry: Any) -> int | None:
    """The pad wetness of the robot's last start: at the top of its
    params, else the first region that carries one (a room that only
    vacuums carries none)."""
    last = last_start_command(config_entry)
    if last is None:
        return None
    params = last.get("params")
    if isinstance(params, dict) and (level := _wetness(params.get("padWetness"))) is not None:
        return level
    for region in last.get("regions") or []:
        if isinstance(region, dict):
            level = _wetness((region.get("params") or {}).get("padWetness"))
            if level is not None:
                return level
    return None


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
