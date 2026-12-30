"""How much battery a mission used (4.6.0, B12).

THE BATTERY AT THE START AND AT THE END, nothing more. The robots report
the level as a percentage (`batPct`) on both generations; neither reports
an energy figure per mission. So the use of a mission is the drop in
percent, and per m² that drop over the area the mission reports.

A MISSION THAT RECHARGED: ITS LEGS (4.9.0rc4). Its end level alone says
nothing about what it used: a robot that went home at 15 %, charged to
80 % and finished at 60 % used far more than 20 points. So the use is
added up leg by leg: the start to the level it docked at, and the level
it went back out at to the end. Classic only, and only where the battery
clock carries the level forward through the charge (battery_estimate.py):
it reports every 12 minutes, and the level it docked and left at falls
between reports. Without that, and on Prime (which knows a recharge from
the level rising), `battery_used_pct` is None with `battery_recharged:
true`, rather than a number that looks measured. Without the legs,
`min_battery: auto` never learned a room that needs a recharge: the one
room it most needs (@msva17, #286).

ACROSS A RESTART ON CLASSIC. The start level is kept with the running
mission (mission_flow.MissionFlow.keep, 4.9-1), so a Classic mission
Home Assistant restarted in keeps it. On Prime, and for a mission that
began while Home Assistant was not running, there is no start level and
no figure.

Fields on the stored mission: `battery_start_pct`, `battery_end_pct`,
`battery_used_pct`, `battery_recharged`, `battery_used_pct_per_m2`.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from .battery_estimate import estimated_level
from .battery_wait import robot_rate
from .const import SQFT_TO_M2
from .mission_record import MissionRecord

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry, RoombaData

#: How many finished Prime missions keep their figures until the history
#: sync stores them. The sync runs after every mission end.
_PRIME_DONE_KEEP = 20


def _level(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    level = int(value)
    return level if 0 <= level <= 100 else None


def note_start(data: RoombaData, level: Any, number: Any = None) -> None:
    """A mission began at this battery level."""
    start = _level(level)
    data.mission_battery = (
        None if start is None
        else {"number": number, "start": start, "last": start, "recharged": False,
              "used_before": 0, "leg_start": start, "dock": None, "legs": 0,
              "legs_known": True}
    )


def note_dock(data: RoombaData, level: Any) -> None:
    """Classic docked to recharge in the mission at this level."""
    state = data.mission_battery
    if isinstance(state, dict):
        state["dock"] = _level(level)


def note_resume(data: RoombaData, level: Any) -> None:
    """Classic went back out after a recharge at this level; None where
    it is not known (the module text)."""
    state = data.mission_battery
    if not isinstance(state, dict):
        return
    out = _level(level)
    dock = state.get("dock")
    leg_start = state.get("leg_start")
    state["legs"] = int(state.get("legs") or 0) + 1
    if out is None or dock is None or leg_start is None or dock > leg_start:
        state["legs_known"] = False
    else:
        state["used_before"] = int(state.get("used_before") or 0) + leg_start - dock
    state["leg_start"] = out
    state["dock"] = None


def note_level(data: RoombaData, level: Any) -> None:
    """A level seen during the mission. A rise is a recharge (Prime)."""
    state = data.mission_battery
    now = _level(level)
    if not isinstance(state, dict) or now is None:
        return
    if now > state["last"]:
        state["recharged"] = True
    state["last"] = now


def finish(data: RoombaData, level: Any, *, recharged: bool = False) -> dict[str, Any]:
    """The battery fields of the mission ending now, and forget its start.

    Every field is there; the figures are None where they are not known.
    """
    state = data.mission_battery
    data.mission_battery = None
    end = _level(level)
    start = state.get("start") if isinstance(state, dict) else None
    charged = bool(recharged or (isinstance(state, dict) and state.get("recharged")))
    used = (
        start - end
        if start is not None and end is not None and not charged and start >= end
        else None
    )
    if (
        charged and isinstance(state, dict) and state.get("legs")
        and state.get("legs_known") and end is not None
        and isinstance(state.get("leg_start"), int) and state["leg_start"] >= end
    ):
        used = int(state.get("used_before") or 0) + state["leg_start"] - end
    return {
        "battery_start_pct": start,
        "battery_end_pct": end,
        "battery_used_pct": used,
        "battery_recharged": charged if start is not None else None,
    }


def per_m2(record: MissionRecord) -> float | None:
    """Percentage points per m² of the area the mission reports, or None."""
    used = record.battery_used_pct
    sqft = record.area_sqft
    if (
        not isinstance(used, (int, float)) or isinstance(used, bool)
        or not isinstance(sqft, (int, float)) or isinstance(sqft, bool) or sqft <= 0
    ):
        return None
    return round(float(used) / (float(sqft) * SQFT_TO_M2), 3)


def apply(record: MissionRecord, fields: dict[str, Any]) -> None:
    """Put the battery fields on a mission record, with the per-m² figure."""
    for key, value in fields.items():
        if value is not None:
            record.take(key, value)
    record.battery_used_pct_per_m2 = per_m2(record)


def keep_prime(data: RoombaData, number: Any, fields: dict[str, Any]) -> None:
    """Hold a finished Prime mission's figures for the history sync,
    which stores the mission later and matches it by its number.

    The battery fields, and whatever else only the running mission knew
    (`estimated_duration_min`, estimate_quality.py): the record is built
    from the cloud's history, minutes later, when that is gone."""
    if number is None:
        return
    done = data.prime_mission_end_figures
    done[str(number)] = dict(fields)
    while len(done) > _PRIME_DONE_KEEP:
        done.pop(next(iter(done)))


def take_prime(data: RoombaData, record: MissionRecord) -> None:
    """Put the held figures on a Prime record of the same mission number."""
    done = data.prime_mission_end_figures
    number = record.number
    if not isinstance(done, dict) or number is None:
        return
    fields = done.pop(str(number), None)
    if isinstance(fields, dict):
        apply(record, fields)


def level_now(entry: RoombaConfigEntry, reported: dict[str, Any]) -> Any:
    """The battery now, for a mission's start and end level (B12).

    CARRIED FORWARD FROM THE LAST REPORT (4.9.0, battery_estimate.py):
    Classic reports the level about every 12 minutes, and a mission that
    started or ended between two reports took one up to 12 minutes old.
    @msva17's room 0 started on a reported 42 % that had been 33 % for
    minutes (#286). Else `batPct` of this message, else the robot's last
    known one.
    """
    data = entry.runtime_data
    store: MissionStore | None = data.mission_store
    estimate = estimated_level(
        data, time.time(), robot_rate(store.records if store is not None else []),
    )
    if estimate is not None:
        return estimate
    value = reported.get("batPct")
    if value is not None:
        return value
    roomba = entry.runtime_data.roomba
    master = getattr(roomba, "master_state", None) or {}
    if not isinstance(master, dict):
        return None
    return ((master.get("state") or {}).get("reported") or {}).get("batPct")


def level_after_recharge(entry: RoombaConfigEntry) -> int | None:
    """The level a Classic robot leaves a recharge at, or None.

    Only from the battery clock with a charging rate: the last report
    during a charge is up to 12 minutes old, and that much charge
    uncounted would make the second leg of a mission look cheap
    (mission_battery.py)."""
    data = entry.runtime_data
    clock = data.battery_clock
    if not clock.regular or not clock.charge_per_min:
        return None
    store: MissionStore | None = data.mission_store
    return estimated_level(
        data, time.time(), robot_rate(store.records if store is not None else []),
    )
