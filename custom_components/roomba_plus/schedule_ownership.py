"""Whose a Prime schedule is: one rule for every place that reads them.

Imports only `const`, so that any of them can import it.
Why: docs/development/schedules.md#whose-a-schedule-is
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
    """Each schedule as `own`, `household` (names no robot) or `other`, or None: unknown.

    The ids compare once a schedule names this robot, or two robots are named. Quiet hours count,
    deleted schedules do not.
    Why: docs/development/schedules.md#whose-a-schedule-is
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
    """Whether a schedule is, provably, another robot's: only when one names this robot.

    Why: docs/development/schedules.md#whose-a-schedule-is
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
