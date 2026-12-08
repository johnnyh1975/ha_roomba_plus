"""Whose a Prime schedule is (Card I30).

A Prime robot sees every schedule of its iRobot household, its own and
those of another robot in it. One rule decides whose each is, for every
place that reads them: the presence pause, the templates of a new
schedule, GET /schedules, the schedule actions, and -- where another
robot's schedule must not show as this robot's -- the switches, the
calendar and `next_clean`.

It imports nothing of this package's but `const`, so any of those can
import it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .const import SCHEDULE_OWNER_HOUSEHOLD, SCHEDULE_OWNER_OTHER, SCHEDULE_OWNER_OWN


def _asset(item: Any) -> str | None:
    """The robot a schedule (or its options) names, compared casefolded."""
    options = getattr(item, "options", item)
    value = getattr(options, "asset_id", None)
    return value.casefold() if isinstance(value, str) and value else None


def schedule_owner(schedules: Iterable[Any], blid: Any) -> Callable[[Any], str | None]:
    """Whose each of a household's Prime schedules is (Card I30).

    The rule behind the presence pause and the templates of a new
    schedule, which leave alone what may be another robot's. What shows,
    or is refused, as another robot's -- the switches, the calendar,
    `next_clean`, the `robot` of GET /schedules and the actions' refusal
    -- takes the stricter `of_another_robot`, so a schedule this robot
    shows is one it may change.

    A schedule names its robot by `asset_id`. Whether that is the BLID
    is not confirmed for every household (Card I31), so the ids only
    COMPARE once a schedule carries this robot's id, or schedules carry
    two robots' ids: then a schedule is `own`, `household` (no id) or
    `other`. With one id that is not this robot's, or none, they may not
    compare (a household of one robot whose id reads differently), and
    every schedule is None: unknown, handled as before.

    The evidence is every schedule that is not deleted, quiet hours
    included: they name their robots too. A deleted one does not count,
    since it may name a robot that left the household long ago.
    """
    own = str(blid).casefold() if blid else None
    assets = _evidence(schedules)
    comparable = (own is not None and own in assets) or len(assets) > 1

    def owner(item: Any) -> str | None:
        if not comparable:
            return None
        asset = _asset(item)
        if asset is None:
            return SCHEDULE_OWNER_HOUSEHOLD
        return SCHEDULE_OWNER_OWN if asset == own else SCHEDULE_OWNER_OTHER

    return owner


def _evidence(schedules: Iterable[Any]) -> set[str]:
    return {
        a for item in schedules
        if getattr(getattr(item, "options", item), "deleted", None) is not True
        and (a := _asset(item))
    }


def of_another_robot(schedules: Iterable[Any], blid: Any) -> Callable[[Any], bool]:
    """Whether a schedule is, provably, another robot's (decided 8.12.).

    Stricter than `schedule_owner`, because what follows is stronger:
    the schedule is left out of this robot's switches, calendar and
    `next_clean`, where `schedule_owner`'s `other` only refuses a write.
    Only when a schedule in the household names THIS robot are the ids
    known to be robot ids (Card I31); two ids alone may be this robot
    under an id that reads differently, and leaving out its own
    schedules would be far worse than showing another's.
    """
    own = str(blid).casefold() if blid else None
    proven = own is not None and own in _evidence(schedules)

    def other(item: Any) -> bool:
        asset = _asset(item)
        return proven and asset is not None and asset != own

    return other


def this_robots(schedules: Iterable[Any], blid: Any) -> list[Any]:
    """The household's schedules without those provably another robot's."""
    items = list(schedules)
    other = of_another_robot(items, blid)
    return [item for item in items if not other(item)]
