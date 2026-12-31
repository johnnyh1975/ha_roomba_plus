"""When a schedule runs: every cleaning start between two times. Pure functions.

Shared by the calendar and "Next clean".
"""
from __future__ import annotations

import datetime
import json
from typing import Any

from roombapy_prime.models.schedules_dnd import ScheduleFrequency

# A schedule has a start and no length.
# Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
DEFAULT_EVENT_DURATION = datetime.timedelta(minutes=60)


def _weekly_occurrences(
    roomba_day: Any,
    hour: Any,
    minute: Any,
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[datetime.datetime]:
    """Every start of one weekly slot in [start, end). The robot counts from Sunday.

    The values come from the robot: one that is no valid time gives no start and does not harm the
    other entries.
    """
    try:
        roomba_day = int(roomba_day)
        hour = int(hour)
        minute = int(minute)
    except (TypeError, ValueError):
        return []

    py_wd = (roomba_day - 1) % 7
    days_ahead = (py_wd - start.weekday()) % 7
    try:
        first = start.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        ) + datetime.timedelta(days=days_ahead)
    except ValueError:
        # e.g. hour=25 or minute=90 — a valid int but out of range.
        return []
    if first < start:
        first += datetime.timedelta(days=7)

    occurrences: list[datetime.datetime] = []
    current = first
    while current < end:
        occurrences.append(current)
        current += datetime.timedelta(days=7)
    return occurrences


def occurrences_from_schedule2(
    entries: list[Any], start: datetime.datetime, end: datetime.datetime,
) -> list[datetime.datetime]:
    """cleanSchedule2 (i/s/j-series): a list of {"enabled": bool,
    "start": {"hour": int, "min": int, "day": [0..6, ...]}} entries."""
    occurrences: list[datetime.datetime] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("enabled", False):
            continue
        entry_start = entry.get("start") or {}
        hour = entry_start.get("hour", 0)
        minute = entry_start.get("min", 0)
        for roomba_day in entry_start.get("day") or []:
            occurrences.extend(
                _weekly_occurrences(roomba_day, hour, minute, start, end)
            )
    return occurrences


def schedule2_command(entry: Any) -> dict[str, Any] | None:
    """The command of one `cleanSchedule2` entry, from `cmd` or the text form `cmdStr`.

    Why: docs/development/schedules.md#what-cleanschedule2-demands
    """
    if not isinstance(entry, dict):
        return None
    cmd = entry.get("cmd")
    if isinstance(cmd, dict):
        return cmd
    text = entry.get("cmdStr")
    if not isinstance(text, str):
        return None
    try:
        parsed = json.loads(text.replace("'", '"'))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _region_ids_from_schedule2_entry(entry: dict[str, Any]) -> list[str]:
    """The rooms and zones an entry names. Empty means the whole home."""
    from .const import extract_region_id

    cmd = schedule2_command(entry) or {}
    regions = cmd.get("regions")
    if not isinstance(regions, list):
        return []
    return [rid for r in regions if (rid := extract_region_id(r))]


def occurrences_from_schedule2_with_regions(
    entries: list[Any], start: datetime.datetime, end: datetime.datetime,
) -> list[tuple[datetime.datetime, list[str]]]:
    """Like occurrences_from_schedule2(), each start with the regions of its entry."""
    occurrences: list[tuple[datetime.datetime, list[str]]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("enabled", False):
            continue
        entry_start = entry.get("start") or {}
        hour = entry_start.get("hour", 0)
        minute = entry_start.get("min", 0)
        region_ids = _region_ids_from_schedule2_entry(entry)
        for roomba_day in entry_start.get("day") or []:
            for occurrence in _weekly_occurrences(roomba_day, hour, minute, start, end):
                occurrences.append((occurrence, region_ids))
    return occurrences


def occurrences_from_schedule_v1(
    schedule: dict[str, Any], start: datetime.datetime, end: datetime.datetime,
) -> list[datetime.datetime]:
    """Legacy cleanSchedule (900/600-series): three parallel 7-element
    arrays, {"cycle": ["none"|"start", ...], "h": [...], "m": [...]},
    index 0 = Sunday."""
    cycle = schedule.get("cycle") or []
    hours = schedule.get("h") or []
    mins = schedule.get("m") or []
    occurrences: list[datetime.datetime] = []
    for roomba_day, (cyc, h, m) in enumerate(zip(cycle, hours, mins)):
        if cyc != "start":
            continue
        occurrences.extend(_weekly_occurrences(roomba_day, h, m, start, end))
    return occurrences


def parse_schedule_occurrences(
    state: dict[str, Any],
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Every cleaning in [start, end) of a Classic robot, as sorted (start, end).

    `cleanSchedule2` before `cleanSchedule`. The end is DEFAULT_EVENT_DURATION later.
    """
    schedule2 = state.get("cleanSchedule2") or []
    if schedule2:
        starts = occurrences_from_schedule2(schedule2, start, end)
    else:
        schedule_v1 = state.get("cleanSchedule") or {}
        starts = (
            occurrences_from_schedule_v1(schedule_v1, start, end)
            if schedule_v1 else []
        )

    starts.sort()
    return [(s, s + DEFAULT_EVENT_DURATION) for s in starts]


def parse_schedule_occurrences_with_regions(
    state: dict[str, Any],
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime, list[str]]]:
    """Like parse_schedule_occurrences(), each with the regions of its entry.

    Empty means the whole home. `cleanSchedule` knows no regions.
    """
    schedule2 = state.get("cleanSchedule2") or []
    if schedule2:
        with_regions = occurrences_from_schedule2_with_regions(schedule2, start, end)
    else:
        schedule_v1 = state.get("cleanSchedule") or {}
        with_regions = (
            [(s, []) for s in occurrences_from_schedule_v1(schedule_v1, start, end)]
            if schedule_v1 else []
        )

    with_regions.sort(key=lambda item: item[0])
    return [(s, s + DEFAULT_EVENT_DURATION, region_ids) for s, region_ids in with_regions]


def parse_prime_schedule_occurrences(
    schedules: list[Any],
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[
    tuple[
        datetime.datetime, datetime.datetime, list[str],
        str | None, str | None, int | None,
    ]
]:
    """Every cleaning in [start, end) of Prime schedules, as sorted (start, end, regions, name,
    schedule id, operating mode).

    Why: docs/development/schedules.md#only-weekly-and-once-are-shown
    """
    from .const import extract_region_id

    results: list[
        tuple[
            datetime.datetime, datetime.datetime, list[str],
            str | None, str | None, int | None,
        ]
    ] = []
    for schedule in schedules:
        options = getattr(schedule, "options", None)
        if options is None or not options.enabled or options.deleted:
            continue
        # Why: docs/development/schedules.md#only-weekly-and-once-are-shown
        if options.frequency not in (
            ScheduleFrequency.WEEKLY,
            ScheduleFrequency.ONCE,
        ):
            continue
        schedule_start = options.start
        if schedule_start is None:
            continue
        hour = schedule_start.hour or 0
        minute = schedule_start.min or 0

        region_ids: list[str] = []
        operating_mode: int | None = None
        if options.commands:
            first_command = options.commands[0]
            if isinstance(first_command, dict):
                # The first region's mode stands for all: the app shows one for each mission too.
                for _region in (first_command.get("regions") or []):
                    if isinstance(_region, dict):
                        operating_mode = (
                            _region.get("params") or {}
                        ).get("operatingMode")
                        break
                region_ids = [
                    rid for r in (first_command.get("regions") or []) if (rid := extract_region_id(r))
                ]

        # Placed by its date, not by the first weekday in the window.
        once = options.frequency == ScheduleFrequency.ONCE
        once_anchor = None
        if once:
            after = getattr(options, "after", None)
            year = getattr(after, "year", None)
            month = getattr(after, "month", None)
            day = getattr(after, "day_of_month", None)
            # Compared one by one, so that mypy knows the ints below.
            if year is not None and month is not None and day is not None:
                try:
                    once_anchor = datetime.date(int(year), int(month), int(day))
                except ValueError:
                    # No place is better than a wrong one.
                    once_anchor = None
        for roomba_day in schedule_start.day or []:
            if not once:
                generated = _weekly_occurrences(roomba_day, hour, minute, start, end)
            elif once_anchor is None:
                generated = []
            else:
                # The one run is in the week from its date on, wherever [start, end) lies.
                week = datetime.datetime.combine(once_anchor, datetime.time(), start.tzinfo)
                generated = [
                    o for o in _weekly_occurrences(
                        roomba_day, hour, minute, week, week + datetime.timedelta(days=7)
                    )
                    if start <= o < end
                ]
            for occurrence in generated:
                # Why: docs/development/schedules.md#an-event-needs-an-id-and-a-rule
                results.append((
                    occurrence, occurrence + DEFAULT_EVENT_DURATION,
                    region_ids, options.name,
                    getattr(schedule, "schedule_id", None),
                    operating_mode,
                ))

    results.sort(key=lambda item: item[0])
    return results
