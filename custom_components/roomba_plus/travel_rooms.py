"""Whether a robot's travel signal marks a room change (#257).

Room tracking has two routes from one room to the next: the phase route
(a `charge` or `hmPostMsn` between rooms) and the travel route (a drive,
`operatingMode` bit 1, that ends where the robot cleans again). On an
i7+ the travel signal is the room change. On @willfanguy's i4 it also
fires for a drive inside a room, so the display ran one room ahead from
the first minute of a mission.

Drive length cannot tell the two apart: his drives inside the kitchen
took as long as his drives between rooms. What can is the cloud's
mission timeline, which arrives minutes after the mission and lists the
rooms the robot actually entered. Each mission records how often the
travel route moved the room (`travel_room_changes`, also counted while
the route is switched off), and once the timeline is there the two are
compared. Two missions in a row with clearly more travel changes than
the timeline has switch the route off for that robot; two in a row that
agree switch it back on. A mission whose timeline has a single room can
show that the drives are wrong, not that they are right, so it counts only
when it disagrees. Without a cloud account nothing is compared and the
route stays as it is.
"""

from __future__ import annotations

from typing import Any

from .mission_record import MissionRecord

#: Travel changes beyond the timeline's that still count as agreeing: a
#: room re-entered after a recharge, or one the timeline merged.
TOLERANCE = 1
#: Missions in a row that switch the route off, or back on.
STREAK = 2
#: Checks kept per robot.
KEPT = 6


def room_changes_in_timeline(rec: MissionRecord) -> int | None:
    """How often the robot moved to another room, by the cloud's
    timeline; None without room events."""
    timeline = rec.timeline
    if not isinstance(timeline, dict):
        return None
    rooms: list[tuple[float, str]] = []
    for ev in timeline.get("finEvents") or []:
        if not isinstance(ev, dict) or ev.get("type") != "room":
            continue
        ts = ev.get("ts")
        room = ev.get("room")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not isinstance(room, dict):
            continue
        rid = str(room.get("rid", "") or "")
        if rid:
            rooms.append((float(ts), rid))
    if not rooms:
        return None
    rooms.sort()
    return sum(1 for (_, a), (_, b) in zip(rooms, rooms[1:], strict=False) if a != b)


def _agrees(travel: int, cloud: int) -> bool | None:
    """Whether the drives match the timeline; None when the mission cannot
    tell: with no room change in the timeline, one drive is within the
    tolerance whatever the robot does (#257, a run cut short in its first
    room)."""
    agrees = travel <= cloud + TOLERANCE
    return None if agrees and cloud == 0 else agrees


def _key(rec: MissionRecord) -> str | None:
    key = rec.id
    return str(key) if key else None


def check(records: list[MissionRecord], checks: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """`checks` with every mission not checked yet whose record has both
    counts and can tell; None when there is none."""
    seen = {c["mission"] for c in checks}
    added: list[dict[str, Any]] = []
    for rec in records:
        travel = rec.travel_room_changes
        key = _key(rec)
        if key is None or key in seen or isinstance(travel, bool) or not isinstance(travel, int):
            continue
        cloud = room_changes_in_timeline(rec)
        if cloud is None:
            continue
        agrees = _agrees(travel, cloud)
        if agrees is None:
            continue
        added.append({"mission": key, "travel": travel, "cloud": cloud, "agrees": agrees})
        seen.add(key)
    if not added:
        return None
    return [*checks, *added][-KEPT:]


def trusted(checks: list[dict[str, Any]]) -> bool:
    """Whether the travel route counts as a room change on this robot."""
    state = True
    streak = 0
    last: bool | None = None
    for c in checks:
        agrees = c["agrees"]
        streak = streak + 1 if agrees == last else 1
        last = agrees
        if streak >= STREAK:
            state = agrees
    return state


def valid_checks(raw: Any) -> list[dict[str, Any]]:
    """The stored checks, each entry checked; anything odd is dropped, and so
    is a mission that cannot tell (stored before 4.9.3)."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        mission, travel, cloud = item.get("mission"), item.get("travel"), item.get("cloud")
        if (
            isinstance(mission, str)
            and isinstance(travel, int) and not isinstance(travel, bool)
            and isinstance(cloud, int) and not isinstance(cloud, bool)
        ):
            agrees = _agrees(travel, cloud)
            if agrees is not None:
                out.append({"mission": mission, "travel": travel, "cloud": cloud, "agrees": agrees})
    return out[-KEPT:]
