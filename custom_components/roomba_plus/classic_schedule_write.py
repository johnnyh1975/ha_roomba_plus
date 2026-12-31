"""Writing a Classic robot's own cleaning schedule.

FIELD-CONFIRMED on a 900-series: the schedule was read, written back
unchanged, read again identical, and the iRobot app still showed it
afterwards. That last step is the one that matters -- this project has a
setting which accepts a write, reads back changed, and is ignored
entirely, so "the robot took it" is not the same as "it works".

TWO KEYS, AND THE ROBOT PICKS. Older firmware uses `cleanSchedule`;
anything with room support uses `cleanSchedule2`. Writing under the
wrong one would not replace the schedule, it would create a second,
competing one -- so the key the robot reported is the key it gets back.

WHAT THE LEGACY FORMAT CANNOT DO, and therefore what a caller must
refuse rather than quietly approximate:

    one entry per weekday    no second cleaning on the same day
    no frequency             no ONCE, no fortnightly, no monthly
    no rooms                 whole house only
    no name                  the schedule has no label at all

Prime's format carries all four. Approximating any of them here would
mean storing something the user did not ask for, on a robot that will
then act on it.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import Any

#: Sunday first, as the robot indexes it.
_DAYS = 7

#: PUBLIC, because callers have to branch on which one a robot uses --
#: the two keys hold different TYPES (object vs array), and treating
#: them alike is what made the modern path unwritable.
LEGACY_KEY = "cleanSchedule"
MODERN_KEY = "cleanSchedule2"


#: One lock per robot entry around every read-change-write of its schedule
#: (4.9.0, review K2): the calendar and the schedule actions write the
#: whole schedule, and two writes from one stale read lose one of them.
#: PER EVENT LOOP: a lock belongs to the loop it first waited in, and a
#: second loop (a test, a restarted core) got "bound to a different event
#: loop" from a lock kept since the first.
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
    """Which key this robot keeps its schedule under, or None.

    Order matters: a robot reporting both should be written under the
    modern one, because that is the one its app maintains.
    """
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
    """The legacy schedule with one weekday set, everything else kept.

    A REPLACEMENT FOR THAT DAY, not an addition. The format holds one
    entry per weekday and has nowhere to put a second, so setting a day
    that already has a cleaning overwrites it. A caller that means to
    add rather than replace has to check first -- there is no way to
    express both.

    Missing or short arrays are padded rather than rejected: a robot
    that has never had a schedule may report empty ones, and refusing
    would make the first schedule the one case that cannot be created.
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
    """The legacy schedule with one weekday switched off.

    The hour and minute are LEFT AS THEY WERE rather than zeroed. A day
    with `cycle` set to "none" does not run whatever the time says, and
    keeping the time means someone re-enabling that day gets their old
    setting back instead of midnight.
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


#: The scheduler refuses an array longer than this outright, with
#: `'cleanSchedule2' array size > %u` -- the immediate `mov ip, #0x15`
#: puts %u at 21. The refusal sits in the validation path before the
#: schedule is taken, so the whole write is very likely rejected rather
#: than the surplus entry dropped. "Very likely": read from the string
#: layout, not proven from the control flow, which is why the guard
#: below raises instead of trimming.
SCHEDULE2_MAX_ENTRIES = 21

#: `type` is not "one-off vs repeating" -- it selects the command
#: FORMAT. 0 is the `cmd` object form; the parallel `cmdStr` branch
#: exists and answers `cmdStr is not supported`, and a third value gets
#: `Cannot format JSON object. Unknown schedule type`. So 0 is not a
#: default here, it is the only value that works.
_SCHEDULE2_CMD_FORMAT = 0


def schedule2_entry(
    *,
    weekdays: list[int],
    hour: int,
    minute: int,
    enabled: bool = True,
    cmd: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One `cleanSchedule2` entry, in the shape the scheduler validates.

    EVERY FIELD HERE IS REQUIRED, each with its own rejection message in
    the firmware: `Missing 'type' field`, `Missing 'enabled' field`,
    `Missing 'cmd' and 'cmdStr' field`, and for the start object
    `Expected 'day' attribute`, `'hour' must be an integer [0-23]`,
    `'min' must be an integer [0-59]`. An entry missing any of them
    fails validation with a device log line and nothing on the wire --
    which is how this format went unnoticed as unwritable.

    `cmd.command` is the one optional part: the scheduler fills in
    `start` itself when it is absent (`No command attribute, defaulting
    to {"command":"start"}`). It is written explicitly anyway, because
    a payload that says what it means outlives the default.

    SEVERAL DAYS PER ENTRY ARE ALLOWED. `day` is an array and the only
    constraints are that it exists and is not empty, so a weekly
    cleaning on three days is one entry rather than three.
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
        "type": _SCHEDULE2_CMD_FORMAT,
        "start": {
            "day": [int(d) for d in sorted(set(weekdays))],
            "hour": int(hour),
            "min": int(minute),
        },
        # `cmd` is a whole-home start by default. `cmd` (the argument)
        # carries a region payload -- pmap_id, ordered, regions, each with
        # its per-room params -- built by commands.classic_region_start,
        # so a scheduled clean can target rooms the way a `clean_room`
        # start does. `command: start` is kept in front either way.
        "cmd": {"command": "start", **(cmd or {})},
    }


def schedule2_without_day(current: list[Any], weekday: int) -> list[Any]:
    """The whole schedule with one weekday removed.

    Removed rather than disabled. `enabled: false` does keep an entry
    and skip it (`Scheduled entry exists but is disabled...continuing
    search`), which is a real and useful state -- but the calendar above
    this deletes events, and an event the user deleted should not come
    back as a disabled one nobody can see.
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
