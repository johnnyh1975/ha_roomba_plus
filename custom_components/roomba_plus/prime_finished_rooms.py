"""Which rooms a Prime robot has finished, from the `finEvents` of its timeline.

Every report repeats the whole list, one event per pass closed: status 0 the
room is done, 1 a pass is done and the robot comes back, 5 closed by a stop,
7 skipped.

`roomba_plus_room_completed` needs both, done and the robot somewhere else:
stopped and skipped rooms are left as well, and a room cleaned in two passes
can be done twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from .mission_timeline import ROOM, TimelineEvent, read_timeline

#: A room event's `status`: the room is done, and a pass is done.
_ROOM_DONE: Final = 0
_PASS_DONE: Final = 1
#: `reason` of the drive home after a mission that ran to its end.
_DOCK_MISSION_DONE: Final = 1
#: Longer than any pass in one room: no figure rather than a wrong one.
_MAX_PASS_SEC: Final = 4 * 3600


@dataclass(frozen=True)
class FinishedRoom:
    """A room to announce."""

    region_id: str
    mission_id: str | None
    #: The time in the room over all its passes, from the robot's own
    #: times; None when one of them is missing.
    duration_sec: int | None


class FinishedRooms:
    """The finished rooms of the running mission, each announced once."""

    def __init__(self, since: float) -> None:
        """`since`: when this began to listen, as Unix time. Rooms finished before are
        in the list too and are not announced.
        """
        self._since = since
        self._mission_id: str | None = None
        #: Passes already read, by mission: a report may come late, after
        #: the next mission has begun.
        self._read: dict[str | None, set[tuple[str, float | None]]] = {}
        #: Per room not announced yet: the seconds of each pass.
        self._passes: dict[str, list[int | None]] = {}
        #: Rooms that are done and wait for the robot to leave.
        self._done: list[str] = []
        self._last_announced: str | None = None

    def update(self, report: Any, robot_in: str | None) -> list[FinishedRoom]:
        """Read one report. `robot_in`: the region the robot is in or on
        its way to, None for none."""
        finished: list[FinishedRoom] = []
        mission_id = getattr(report, "mission_id", None)
        if mission_id is not None and mission_id != self._mission_id:
            # The mission before is over, whether its end was seen or not.
            finished += self._leave(None)
            self._mission_id = mission_id
            self._passes.clear()
            self._last_announced = None
            for old in [m for m in self._read if m != mission_id][:-1]:
                del self._read[old]
        read = self._read.setdefault(self._mission_id, set())

        newest = next(iter(getattr(report, "event", None) or []), None)
        ended = getattr(newest, "event_type", None) == "fin"
        events = read_timeline(getattr(report, "fin_events", None))
        for event in events:
            if event.kind != ROOM or event.region is None:
                continue
            region_id, status = event.region.region_id, event.region.status
            start, end = event.start, event.end
            closed_at = end
            if status is None and ended and _ran_to_its_end(events):
                # A room the robot never closed is done when the mission ran to its end.
                status, closed_at = _ROOM_DONE, getattr(newest, "start_time", None)
            if status not in (_ROOM_DONE, _PASS_DONE) or (region_id, start) in read:
                continue
            read.add((region_id, start))
            seconds = round(end - start) if start is not None and end is not None else None
            if seconds is not None and not 0 < seconds <= _MAX_PASS_SEC:
                seconds = None
            self._passes.setdefault(region_id, []).append(seconds)
            if (
                status == _ROOM_DONE
                and closed_at is not None and closed_at >= self._since
                and region_id not in self._done
            ):
                self._done.append(region_id)
        return finished + self._leave(None if ended else robot_in)

    def _leave(self, robot_in: str | None) -> list[FinishedRoom]:
        """The rooms that are done and not `robot_in`."""
        finished: list[FinishedRoom] = []
        for region_id in [r for r in self._done if r != robot_in]:
            self._done.remove(region_id)
            passes = self._passes.pop(region_id, [])
            if region_id == self._last_announced:
                # Back in the same room with no other in between: another
                # pass of the visit already announced.
                continue
            self._last_announced = region_id
            finished.append(FinishedRoom(
                region_id, self._mission_id,
                None if not passes or None in passes else sum(p or 0 for p in passes),
            ))
        return finished


def _ran_to_its_end(events: tuple[TimelineEvent, ...]) -> bool:
    """Whether the robot drove home because the mission was done."""
    return any(ev.reason == _DOCK_MISSION_DONE for ev in events)
