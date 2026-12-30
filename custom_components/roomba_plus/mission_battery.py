"""How much battery a mission used, in percentage points: `battery_start_pct`,
`battery_end_pct`, `battery_used_pct`, `battery_recharged` and
`battery_used_pct_per_m2` of the record. No robot reports energy.

Unknown for a mission that began while Home Assistant was not running, and
on Prime also after a restart during it.

Why: docs/development/waiting-starts.md#a-mission-with-a-recharge-is-added-up-in-parts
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

#: How many Prime missions keep their figures until the history has them.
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
    """Classic went back out after a recharge at this level, None if unknown."""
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
    """Hold what only the running mission knew until the history, minutes later,
    makes its record.
    """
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
    """The level for a mission's start and end: carried forward, else `batPct` of
    this message, else the last known one.

    Why: docs/development/waiting-starts.md#the-level-is-carried-forward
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
    """The level a Classic robot leaves a recharge at. None without a measured
    charging rate: the last report can be 12 minutes of charging old.
    """
    data = entry.runtime_data
    clock = data.battery_clock
    if not clock.regular or not clock.charge_per_min:
        return None
    store: MissionStore | None = data.mission_store
    return estimated_level(
        data, time.time(), robot_rate(store.records if store is not None else []),
    )
