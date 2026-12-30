"""Whether the drives of a robot count as room changes.

`travel_room_changes` of each mission, counted while they are switched off too,
is compared with the rooms in the cloud's timeline.

Why: docs/development/rooms.md#a-robot-whose-drives-do-not-match-the-cloud-loses-them
"""

from __future__ import annotations

from typing import Any

from .mission_record import MissionRecord
from .mission_timeline import room_changes

#: Travel changes beyond the timeline's that still count as agreeing: a
#: room re-entered after a recharge, or one the timeline merged.
TOLERANCE = 1
#: Missions in a row that switch the route off, or back on.
STREAK = 2
#: Checks kept per robot.
KEPT = 6


def _agrees(travel: int, cloud: int) -> bool | None:
    """Whether the drives match the timeline; None when the mission cannot tell:
    with one room in it, a single drive is within the tolerance on any robot.
    """
    agrees = travel <= cloud + TOLERANCE
    return None if agrees and cloud == 0 else agrees


def _key(rec: MissionRecord) -> str | None:
    key = rec.id
    return str(key) if key else None


def check(records: list[MissionRecord], checks: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The checks of the newest KEPT missions that have both counts and can tell,
    oldest first; None when nothing is new. `records`: all, oldest first.
    """
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in reversed(records):
        if len(found) == KEPT:
            break
        travel = rec.travel_room_changes
        key = _key(rec)
        if key is None or key in seen or isinstance(travel, bool) or not isinstance(travel, int):
            continue
        cloud = room_changes(rec.events)
        if cloud is None:
            continue
        agrees = _agrees(travel, cloud)
        if agrees is None:
            continue
        found.append({"mission": key, "travel": travel, "cloud": cloud, "agrees": agrees})
        seen.add(key)
    # A check whose mission the store no longer has is older than all of them.
    stored = {_key(rec) for rec in records}
    gone = [c for c in checks if c["mission"] not in stored]
    newest = [*gone, *reversed(found)][-KEPT:]
    return newest if newest != checks else None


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
    """The stored checks without odd entries and missions that cannot tell."""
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
