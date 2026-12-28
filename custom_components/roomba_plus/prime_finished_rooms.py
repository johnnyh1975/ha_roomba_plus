"""Which rooms a Prime robot has finished, from its own list (4.9.1).

The mission timeline a Prime robot sends carries `finEvents`: every event
of the mission that is over, repeated in full with each report. A room is
in it once per pass the robot closed there, with how it closed:

    0   the room is done
    1   a pass is done, the robot will be back (a pad wash in between)
    5   closed because the mission was stopped (@tmendo's Mini)
    7   skipped (@tmendo's Mini)

`roomba_plus_room_completed` announces a room that is done, once the robot
is somewhere else. BOTH ARE NEEDED:

- Leaving alone says nothing: a stopped, a skipped and a finished room are
  all left. The event fired for each of them until 4.9.1.
- Done alone comes twice for a room cleaned in two passes: each pass is an
  event of its own with status 0 (@NHastings2's Combo, @tmendo's Mini).

No Home Assistant in here: `update()` takes a report and says what to
announce.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

#: A room event's `status`: the room is done, and a pass is done.
_ROOM_DONE: Final = 0
_PASS_DONE: Final = 1
#: `reason` of the drive to the dock at the end of a mission that ran to
#: its end (@tar-gezed, @NHastings2, @LasseBSJ).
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


def _number(value: object) -> float | None:
    """A JSON number as float; None for anything else, booleans included."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


class FinishedRooms:
    """The finished rooms of the running mission, each announced once."""

    def __init__(self, since: float) -> None:
        """`since`: when this began to listen, as Unix time. The list
        repeats the whole mission, so after a restart of Home Assistant it
        starts with rooms finished before; those are not announced."""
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
        fin_events = getattr(report, "fin_events", None) or []
        for event in sorted(
            (e for e in fin_events if getattr(e, "room", None) is not None),
            key=lambda e: _number(e.start_time) or 0.0,
        ):
            if event.room.region_id is None:
                continue
            region_id = str(event.room.region_id)
            status = event.room.status
            start, end = _number(event.start_time), _number(event.end_time)
            if status is None and ended and _ran_to_its_end(fin_events):
                # LEFT OPEN: @LasseBSJ's robot cleaned room 12 for six
                # minutes, went on to 14 and never closed 12. At the end
                # of a mission it completed, that room is done too.
                status, closed_at = _ROOM_DONE, _number(getattr(newest, "start_time", None))
            else:
                closed_at = end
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


def _ran_to_its_end(fin_events: list[Any]) -> bool:
    """Whether the robot drove home because the mission was done."""
    return any(
        getattr(getattr(e, "travel", None), "reason", None) == _DOCK_MISSION_DONE
        for e in fin_events
    )
