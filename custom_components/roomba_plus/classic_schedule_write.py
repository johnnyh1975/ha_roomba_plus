"""A Classic robot's schedule with one thing changed. Pure functions; the callers send it.

Why: docs/development/schedules.md#the-robot-picks-the-format
Why: docs/development/schedules.md#a-write-replaces-everything
"""

from __future__ import annotations

import asyncio
import weakref
from typing import Any

#: Sunday first.
_DAYS = 7

#: An object under the first, a list under the second.
LEGACY_KEY = "cleanSchedule"
MODERN_KEY = "cleanSchedule2"


#: One lock for each robot, held from reading to writing. By event loop, since a lock belongs
#: to the loop it first waited in.
#: Why: docs/development/schedules.md#a-write-replaces-everything
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_NO_LOOP: dict[str, asyncio.Lock] = {}


def schedule_lock(entry_id: str) -> asyncio.Lock:
    """The lock every writer of this robot's schedule holds."""
    try:
        locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
    except RuntimeError:
        locks = _NO_LOOP
    return locks.setdefault(entry_id, asyncio.Lock())


class ScheduleFormatError(ValueError):
    """The requested schedule cannot be expressed on this robot."""


def schedule_key(reported: dict[str, Any]) -> str | None:
    """The key this robot keeps its schedule under, or None. With both, the modern one."""
    for key in (MODERN_KEY, LEGACY_KEY):
        if isinstance(reported.get(key), (dict, list)):
            return key
    return None


def legacy_with_entry(
    current: dict[str, Any],
    *,
    weekday: int,
    hour: int,
    minute: int,
    enabled: bool = True,
) -> dict[str, Any]:
    """`cleanSchedule` with one weekday set, the others kept. A cleaning on that day is replaced.

    Missing or short arrays are filled up: a robot without a schedule may report empty ones.
    """
    if not 0 <= weekday < _DAYS:
        raise ScheduleFormatError(f"weekday {weekday} is outside 0-6")
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ScheduleFormatError(f"{hour:02d}:{minute:02d} is not a time of day")

    def _padded(values: Any, fill: Any) -> list[Any]:
        out = list(values) if isinstance(values, list) else []
        return (out + [fill] * _DAYS)[:_DAYS]

    cycle = _padded(current.get("cycle"), "none")
    hours = _padded(current.get("h"), 0)
    minutes = _padded(current.get("m"), 0)

    cycle[weekday] = "start" if enabled else "none"
    hours[weekday] = int(hour)
    minutes[weekday] = int(minute)
    return {"cycle": cycle, "h": hours, "m": minutes}


def legacy_without_day(current: dict[str, Any], weekday: int) -> dict[str, Any]:
    """`cleanSchedule` with one weekday off. Its time stays, for when it is switched on
    again.
    """
    if not 0 <= weekday < _DAYS:
        raise ScheduleFormatError(f"weekday {weekday} is outside 0-6")
    updated = legacy_with_entry(
        current,
        weekday=weekday,
        hour=int((current.get("h") or [0] * _DAYS)[weekday] or 0),
        minute=int((current.get("m") or [0] * _DAYS)[weekday] or 0),
        enabled=False,
    )
    return updated


#: Read from the firmware, which refuses a longer list as a whole.
SCHEDULE2_MAX_ENTRIES = 21

#: `type` of an entry. Roomba+ makes weekly ones only.
#: Why: docs/development/schedules.md#type-says-weekly-or-once
SCHEDULE2_WEEKLY = 0
SCHEDULE2_ONCE = 1


def schedule2_entry(
    *,
    weekdays: list[int],
    hour: int,
    minute: int,
    enabled: bool = True,
    cmd: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One `cleanSchedule2` entry. Every field is required, several days are allowed.

    Why: docs/development/schedules.md#what-cleanschedule2-demands
    """
    if not weekdays:
        raise ScheduleFormatError("A schedule entry needs at least one weekday.")
    for day in weekdays:
        if not 0 <= day < _DAYS:
            raise ScheduleFormatError(f"weekday {day} is outside 0-6")
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ScheduleFormatError(f"{hour:02d}:{minute:02d} is not a time of day")

    return {
        "enabled": bool(enabled),
        "type": SCHEDULE2_WEEKLY,
        "start": {
            "day": [int(d) for d in sorted(set(weekdays))],
            "hour": int(hour),
            "min": int(minute),
        },
        # `cmd` carries the regions of a clean of rooms, as `clean_room` sends them.
        "cmd": {"command": "start", **(cmd or {})},
    }


def schedule2_without_day(current: list[Any], weekday: int) -> list[Any]:
    """The whole list with one weekday removed. Not switched off: an event the user deleted
    must not come back.
    """
    if not 0 <= weekday < _DAYS:
        raise ScheduleFormatError(f"weekday {weekday} is outside 0-6")

    kept: list[Any] = []
    for existing in current if isinstance(current, list) else []:
        if not isinstance(existing, dict):
            kept.append(existing)
            continue
        days = ((existing.get("start") or {}).get("day")) or []
        if not isinstance(days, list) or weekday not in days:
            kept.append(existing)
            continue
        remaining = [d for d in days if d != weekday]
        if remaining:
            trimmed = dict(existing)
            trimmed["start"] = {**(existing.get("start") or {}), "day": remaining}
            kept.append(trimmed)
    return kept
