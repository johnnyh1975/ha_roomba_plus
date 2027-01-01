"""The events of a mission in one form, whichever robot: rooms, drives, recharges, errors.

`read_timeline()` makes `TimelineEvent`s, oldest first. roombapy-prime knows the names of the fields; what they
mean is decided here.
Why: docs/development/classic-robots.md#a-room-event-says-how-a-room-ended
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
import math
from typing import Final

from roombapy_prime.models.mission_history import MissionTimelineEvent, RoomEvent, ZoneEvent

from .const import (
    MIN_CLEANED_ROOM_SHARE,
    ROOM_EVENT_CLOSED_AT_END_STATUSES,
    ROOM_EVENT_DONE_STATUSES,
    ROOM_EVENT_PASS_DONE_STATUSES,
    ROOM_EVENT_SKIPPED_STATUSES,
)

ROOM: Final = "room"
ZONE: Final = "zone"
#: The robot stands still: stuck, lifted or paused by someone.
PAUSE: Final = "pause"

#: Events that end the visit to a room or zone before them: the next room
#: or zone, or a drive (to the next one, to the dock, to recharge or to
#: empty the bin).
_ENDS_A_VISIT: Final = frozenset({ROOM, ZONE, "travel", "charge", "evac"})


def _number(value: object) -> float | None:
    """A finite JSON number as float; None for anything else, a truth value
    included."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _whole(value: object) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


@dataclass(frozen=True, slots=True)
class RegionReport:
    """What a room or zone event says about the room or zone. Areas are in
    square feet."""

    region_id: str
    #: How the robot closed it (const.ROOM_EVENT_*); None while it is open.
    status: int | None = None
    #: The size of the room, whatever was cleaned of it.
    size: float | None = None
    #: The floor cleaned in this pass, and over all passes. The second is
    #: only there from the second pass on.
    pass_area: float | None = None
    total_area: float | None = None
    passes: int | None = None

    @property
    def finished(self) -> bool:
        """The room is done. The rule for what is learned or measured."""
        return self.status in ROOM_EVENT_DONE_STATUSES

    @property
    def pass_done(self) -> bool:
        """The robot completed a pass, here or before it came back."""
        return self.status in ROOM_EVENT_PASS_DONE_STATUSES

    @property
    def closed(self) -> bool:
        """Nothing more happens here: done, skipped, or closed when the
        mission ended. The rule for whether a mission is over."""
        return self.status in ROOM_EVENT_CLOSED_AT_END_STATUSES

    @property
    def skipped(self) -> bool:
        """The robot was told to leave it out."""
        return self.status in ROOM_EVENT_SKIPPED_STATUSES

    @property
    def share(self) -> float | None:
        """The share of the room that was cleaned, 0.0 to 1.0; None without
        both areas."""
        covered = self.pass_area if self.total_area is None else self.total_area
        if covered is None or self.size is None or self.size <= 0:
            return None
        return min(1.0, max(0.0, covered / self.size))

    @property
    def only_reached_into(self) -> bool:
        """The robot cleaned no more than a strip at the door. The cloud
        reports a room behind a closed door as finished."""
        return self.share is not None and self.share < MIN_CLEANED_ROOM_SHARE

    @property
    def cleaned(self) -> bool:
        """Whether the robot cleaned here: a completed pass, or any floor cleaned, as in the app.

        A room it only reached into does not count.
        Why: docs/development/classic-robots.md#a-room-event-says-how-a-room-ended
        """
        if self.only_reached_into:
            return False
        return self.pass_done or (self.pass_area or 0.0) > 0


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    """One event of a mission. Times are Unix seconds."""

    #: "room", "zone", "travel", "charge", "evac", "error", "pause", ...
    kind: str | None
    start: float | None = None
    end: float | None = None
    #: Of a room or a zone event.
    region: RegionReport | None = None
    #: Of a drive: "room", "zone" or "dock", and for the dock why.
    destination: str | None = None
    reason: int | None = None
    #: Of an error: its code.
    error: int | None = None


@dataclass(frozen=True, slots=True)
class Visit:
    """The time from entering a room or zone until the robot was done there."""

    kind: str
    report: RegionReport
    start: float
    end: float | None
    #: Seconds of it in which the robot stood still: stuck, lifted or paused.
    paused: float = 0.0

    @property
    def region_id(self) -> str:
        """The id of the room or zone."""
        return self.report.region_id

    @property
    def seconds(self) -> float | None:
        """How long the robot worked there, without the pauses; None when nothing says
        when it was over.
        Why: docs/development/rooms.md#standing-still-is-not-cleaning"""
        return None if self.end is None else self.end - self.start - self.paused


def read_timeline(timeline: object) -> tuple[TimelineEvent, ...]:
    """The events of a mission, oldest first.

    `timeline`: the cloud's object as a Classic mission stores it, or
    roombapy-prime's events. The cloud sends the newest first and not
    strictly in order. Events without a time come last, in the order they
    had."""
    if isinstance(timeline, dict):
        timeline = timeline.get("finEvents")
    if not isinstance(timeline, (list, tuple)):
        return ()
    events = [
        _event(raw if isinstance(raw, MissionTimelineEvent) else MissionTimelineEvent.from_json(raw))
        for raw in timeline if isinstance(raw, (dict, MissionTimelineEvent))
    ]
    return tuple(sorted(events, key=lambda ev: math.inf if ev.start is None else ev.start))


def _event(event: MissionTimelineEvent) -> TimelineEvent:
    kind = event.event_type or (ROOM if event.room else ZONE if event.zone else None)
    travel, error = event.travel, event.error
    return TimelineEvent(
        kind=kind,
        start=_number(event.start_time),
        end=_number(event.end_time),
        region=_region(event, kind),
        destination=str(travel.destination) if travel and travel.destination else None,
        reason=_whole(travel.reason) if travel else None,
        error=_whole(error.value) if error else None,
    )


def _region(event: MissionTimelineEvent, kind: str | None) -> RegionReport | None:
    reported: RoomEvent | ZoneEvent
    if kind == ROOM and event.room is not None:
        reported, region_id = event.room, event.room.region_id
    elif kind == ZONE and event.zone is not None:
        reported, region_id = event.zone, event.zone.zone_id
    else:
        return None
    if region_id is None or region_id == "":
        return None
    return RegionReport(
        region_id=str(region_id),
        status=_whole(reported.status),
        size=_number(reported.area),
        pass_area=_number(reported.pass_area),
        total_area=_number(reported.total_area),
        passes=_whole(reported.pass_count),
    )


def reports(events: Iterable[TimelineEvent], *kinds: str) -> list[RegionReport]:
    """What the events of `kinds` say about their rooms and zones."""
    return [ev.region for ev in events if ev.region is not None and ev.kind in kinds]


def visits(
    events: Iterable[TimelineEvent], mission_end: float | None, *kinds: str
) -> list[Visit]:
    """The visits to the rooms, the zones or both, oldest first.

    Classic keeps the ids of rooms and zones apart, so its rooms are read
    alone; Prime has one set of ids for both. Either ends a visit."""
    timed = [(ev.start, ev) for ev in events if ev.start is not None]
    boundaries = sorted(start for start, ev in timed if ev.kind in _ENDS_A_VISIT)
    pauses = sorted(
        (start, ev.end) for start, ev in timed if ev.kind == PAUSE and ev.end is not None
    )
    found: list[Visit] = []
    for start, ev in timed:
        if ev.region is None or ev.kind not in kinds:
            continue
        end = visit_end(start, ev.end, boundaries, mission_end)
        paused = 0.0 if end is None else _paused(pauses, start, end)
        found.append(Visit(ev.kind or "", ev.region, start, end, paused))
    return found


def _paused(pauses: list[tuple[float, float]], start: float, end: float) -> float:
    """The seconds of `pauses`, oldest first, between `start` and `end`; overlapping ones once."""
    seconds, counted_to = 0.0, start
    for begun, over in pauses:
        begun, over = max(begun, counted_to), min(over, end)
        if over > begun:
            seconds += over - begun
            counted_to = over
    return seconds


def visit_end(
    start: float, own_end: float | None, boundaries: list[float], mission_end: float | None
) -> float | None:
    """When the visit that began at `start` was over: the earliest of its own end, the next of `boundaries`
    and the end of the mission.

    None does alone: an old recording repeats the end of the mission on every event. An end equal to the start does not
    count, which Prime sends for a pass that took minutes.
    """
    position = bisect_right(boundaries, start)
    ends = [*boundaries[position:position + 1], own_end, mission_end]
    return min((end for end in ends if end is not None and end > start), default=None)


def recovered_after_stuck(events: Iterable[TimelineEvent], stuck_at: float | None) -> bool:
    """Whether the mission carried on after the robot got stuck at `stuck_at`.

    Either says so: a pass it finished later, or a later drive to the dock,
    which is how a mission ends when the robot drove home by itself. A room
    closed at the mission's end does not: that says that the mission
    stopped."""
    if not stuck_at:
        return False
    for ev in events:
        when = ev.end or ev.start
        if when is None or when <= stuck_at:
            continue
        if ev.region is not None and ev.kind == ROOM and ev.region.pass_done:
            return True
        if ev.kind == "travel" and ev.destination == "dock":
            return True
    return False


def room_changes(events: Iterable[TimelineEvent]) -> int | None:
    """How often the robot moved on to another room; None without rooms."""
    rooms = [ev.region.region_id for ev in events
             if ev.region is not None and ev.kind == ROOM and ev.start is not None]
    if not rooms:
        return None
    return sum(1 for left, entered in zip(rooms, rooms[1:], strict=False) if left != entered)
