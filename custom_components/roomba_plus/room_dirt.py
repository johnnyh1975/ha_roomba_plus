"""How dirty each room gets, learned from its cleans, for each map.

iRobot's cloud reports no dirt for a room. What stands in for it is how
often the robot went over the room, per square metre: with automatic
passes, a dirty room gets more. The time since the clean before turns
that into how fast the room gets dirty again.

Room ids are per map, so every figure is kept under its map.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
import statistics
from typing import Any, Final

from .const import SQFT_TO_M2
from .mission_record import MissionRecord
from .mission_timeline import ROOM, reports

#: The weight of the newest clean; the figures settle after about ten.
_WEIGHT: Final = 0.2
#: Closer together than this, two cleans say nothing about how fast the
#: room gets dirty.
_MIN_GAP_DAYS: Final = 0.25
#: The archive and the mission store date the end of one mission differently,
#: mostly by up to two minutes. Closer than this it is the same clean.
_SAME_MISSION_SEC: Final = 600
#: What suggested_days() stays within.
_SUGGESTED_DAYS: Final = (1.0, 14.0)


@dataclass(slots=True)
class _Room:
    """What is known of one room."""

    index: float                    # passes per m², smoothed
    counted_until: float            # the end of the last mission counted
    per_day: float | None = None    # how much of it comes back in a day


def _smoothed(old: float | None, new: float) -> float:
    return new if old is None else _WEIGHT * new + (1 - _WEIGHT) * old


def _passes_per_m2(record: MissionRecord) -> dict[str, float]:
    """The passes per m² of each room the mission finished. Missions of older
    versions have no timeline, but the same figures.
    """
    rooms = {
        room.region_id: (room.passes, room.size)
        for room in reports(record.events, ROOM) if room.finished
    } or {
        rid: (kept.get("passes"), kept.get("area"))
        for rid, kept in (record.rooms_completed or {}).items() if isinstance(kept, dict)
    }
    return {
        rid: passes / (size * SQFT_TO_M2)
        for rid, (passes, size) in rooms.items()
        if passes and size and passes > 0 and size > 0
    }


class RoomDirt:
    """The dirt figures of the rooms, by map and region id."""

    def __init__(self) -> None:
        self._maps: dict[str, dict[str, _Room]] = {}

    def __bool__(self) -> bool:
        """Whether anything was learned yet."""
        return bool(self._maps)

    def learn(
        self, records: Iterable[MissionRecord], map_of: Callable[[MissionRecord], str | None]
    ) -> bool:
        """Count the missions that are new, given oldest first. `map_of` says
        which map a mission ran on, None where that is not known.

        A mission counts once for a room, however often it is given.
        Returns whether anything was new."""
        learned = False
        for record in records:
            ended, map_id = record.end_ts or record.start_ts, map_of(record)
            if ended is None or map_id is None:
                continue
            started = record.start_ts or ended
            for rid, passes in _passes_per_m2(record).items():
                rooms = self._maps.setdefault(map_id, {})
                room = rooms.get(rid)
                if room is None:
                    rooms[rid] = _Room(passes, ended)
                elif (
                    # Begun before the last one counted was over: the same
                    # mission, or an older one.
                    started < room.counted_until
                    or ended - room.counted_until < _SAME_MISSION_SEC
                ):
                    continue
                else:
                    days = (ended - room.counted_until) / 86400
                    if days >= _MIN_GAP_DAYS:
                        room.per_day = _smoothed(room.per_day, passes / days)
                    room.index = _smoothed(room.index, passes)
                    room.counted_until = ended
                learned = True
        return learned

    def relative(self, map_id: str | None) -> dict[str, float]:
        """How dirty each room of the map is beside its average room, which
        is 1.0; empty with fewer than two rooms."""
        rooms = self._maps.get(map_id or "", {})
        if len(rooms) < 2:
            return {}
        average = statistics.mean(room.index for room in rooms.values())
        return {rid: room.index / average for rid, room in rooms.items()}

    def suggested_days(self) -> dict[str, dict[str, float]]:
        """After how many days each room is as dirty as the rooms of its map
        usually are when they are cleaned: `{map: {region id: days}}`.

        A suggestion, never used as the interval itself: an interval that
        follows the cleans would follow a habit that gets worse."""
        shortest, longest = _SUGGESTED_DAYS
        suggested: dict[str, dict[str, float]] = {}
        for map_id, rooms in self._maps.items():
            if len(rooms) < 2:
                continue
            usual = statistics.median(room.index for room in rooms.values())
            days = {
                rid: round(min(longest, max(shortest, usual / room.per_day)), 1)
                for rid, room in rooms.items() if room.per_day
            }
            if days:
                suggested[map_id] = days
        return suggested

    def clear(self) -> None:
        """Forget everything."""
        self._maps = {}

    def to_dict(self) -> dict[str, dict[str, dict[str, Any]]]:
        """The stored form."""
        return {
            map_id: {rid: asdict(room) for rid, room in rooms.items()}
            for map_id, rooms in self._maps.items()
        }

    @classmethod
    def from_dict(cls, stored: Any) -> RoomDirt:
        """From the stored form; a room that does not fit it is left out."""
        dirt = cls()
        for map_id, rooms in (stored.items() if isinstance(stored, dict) else ()):
            for rid, kept in (rooms.items() if isinstance(rooms, dict) else ()):
                try:
                    room = _Room(
                        float(kept["index"]), float(kept["counted_until"]),
                        None if kept.get("per_day") is None else float(kept["per_day"]),
                    )
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
                if room.index > 0:
                    dirt._maps.setdefault(str(map_id), {})[str(rid)] = room
        return dirt
