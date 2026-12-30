"""What a mission takes beyond its rooms, and what a whole-home run takes
(4.9.0, #286).

THE FIXED TIME. Leaving the dock, driving to the first room, between the
rooms and back home is time no room estimate holds. It is about the same
for every mission of a robot, so it weighs most on a short one: @msva17's
two-minute rooms took five and six (#286), and the mission estimates were
off by more than the rooms' own figures could explain. Learned per robot
from the cloud's room timeline: the time a mission took, without the
recharge, less the time its rooms took. The median of the newest
missions, held between 0 and MAX_OVERHEAD_SEC; DEFAULT_OVERHEAD_SEC
until a mission has taught it.

THE WHOLE HOME. A run that names no rooms was measured against the mean
of every mission of the last 30 days, one-room runs and recharges mixed
in, so @djdelorie's whole-home run was a third done by that measure when
it had hardly started. The whole home is now its rooms (sensor_rooms),
else the mean of the whole-home runs alone, recharges left out.
"""

from __future__ import annotations

from statistics import mean, median
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

from .mission_record import MissionRecord
from .room_times import REASON_PASSAGE, REASON_TOO_SHORT, _teaches_nothing, _timeline_rooms

if TYPE_CHECKING:
    from .models import RoombaData

#: Until a mission has taught the robot's own figure: about what
#: @msva17's j7+ took to leave the dock, reach the room and come back.
DEFAULT_OVERHEAD_SEC: Final = 180.0
#: More is not the fixed time of a mission but something that went wrong.
MAX_OVERHEAD_SEC: Final = 600.0
#: How many recent missions the fixed time is the median of.
OVERHEAD_WINDOW: Final = 10
#: Whole-home runs needed before their mean counts.
MIN_WHOLE_HOME_RUNS: Final = 3

#: Room reasons whose time was still spent in the room. A room not
#: finished or skipped means the mission did not go as planned, and its
#: time would teach a wrong fixed time.
_ROOM_TIME_COUNTS: Final = frozenset({None, REASON_PASSAGE, REASON_TOO_SHORT})


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def cleaning_minutes(record: MissionRecord) -> float | None:
    """What the mission took without its recharges, in minutes."""
    took = _number(record.duration_min)
    if took is None or took <= 0:
        return None
    recharge = _number(record.recharge_min) or 0.0
    left = took - max(0.0, recharge)
    return left if left > 0 else None


def overhead_sample_sec(record: MissionRecord) -> float | None:
    """One mission's time outside its rooms, or None where its timeline
    cannot say: no timeline, a mission that went wrong, or a room it did
    not finish."""
    if record.timeline is None:
        return None
    if _teaches_nothing(record):
        return None
    rooms = _timeline_rooms(record)
    if not rooms or any(reason not in _ROOM_TIME_COUNTS for _rid, _sec, reason in rooms):
        return None
    took = cleaning_minutes(record)
    if took is None:
        return None
    outside = took * 60 - sum(seconds for _rid, seconds, _reason in rooms)
    return min(MAX_OVERHEAD_SEC, max(0.0, outside))


def learned_overhead_sec(records: Iterable[MissionRecord]) -> float | None:
    """The median fixed time of the newest OVERHEAD_WINDOW missions that
    can say, None without any."""
    samples: list[float] = []
    for record in reversed(list(records or [])):
        sample = overhead_sample_sec(record)
        if sample is not None:
            samples.append(sample)
            if len(samples) >= OVERHEAD_WINDOW:
                break
    return median(samples) if samples else None


def overhead_sec(data: RoombaData) -> float:
    """This robot's fixed time per mission, learned or the default."""
    profile = data.robot_profile_store
    learned = _number(profile.mission_overhead_sec if profile is not None else None)
    return learned if learned is not None else DEFAULT_OVERHEAD_SEC


def whole_home_mean_sec(records: Iterable[MissionRecord]) -> float | None:
    """The mean of the completed whole-home runs, recharges left out, in
    seconds; None below MIN_WHOLE_HOME_RUNS of them."""
    minutes = [
        took for record in records or []
        if record.scope == "whole_home"
        and record.result == "completed"
        and (took := cleaning_minutes(record)) is not None
    ]
    if len(minutes) < MIN_WHOLE_HOME_RUNS:
        return None
    return mean(minutes) * 60
