"""How good a time estimate is.

`rating`: `high` from five runs with a spread within 15 % of the mean,
`medium` from three within 30 %, else `low`; `none` without runs of our
own.

The past error compares what missions were estimated to take with what
they took. Per mission, since no robot says exactly when it enters a room.
"""
from __future__ import annotations

from statistics import median
from collections.abc import Iterable
from typing import Any

from .mission_record import MissionRecord
from .room_times import measured_room_seconds, room_spread

#: How many recent missions the past error is taken from.
ERROR_WINDOW = 20


def room_quality(cache: dict[str, float], room: str, mode: str | None) -> dict[str, Any]:
    """`{"runs", "spread_sec", "rating"}` for one room in one mode."""
    runs, spread = room_spread(cache, room, mode)
    mean = measured_room_seconds(cache, room, mode)
    if not runs or not mean:
        return {"runs": 0, "spread_sec": None, "rating": "none"}
    share = spread / mean if spread is not None and mean else None
    if runs >= 5 and share is not None and share <= 0.15:
        rating = "high"
    elif runs >= 3 and share is not None and share <= 0.30:
        rating = "medium"
    else:
        rating = "low"
    return {
        "runs": runs,
        "spread_sec": round(spread, 1) if spread is not None else None,
        "rating": rating,
    }


def mission_estimate_error(records: Iterable[MissionRecord], window: int = ERROR_WINDOW) -> dict[str, Any]:
    """How far the recent missions' estimates were off, without their recharges:
    the estimate is cleaning time.

    `{"missions": n, "median_error_pct": x}`; the median is of the absolute
    errors, None without a mission that has both figures.
    """
    errors: list[float] = []
    for record in reversed(list(records or [])):
        estimate = record.estimated_duration_min
        took = record.duration_min
        recharge = record.recharge_min
        if (
            isinstance(took, (int, float)) and not isinstance(took, bool)
            and isinstance(recharge, (int, float)) and not isinstance(recharge, bool)
            and recharge > 0
        ):
            took = took - recharge
        if (
            isinstance(estimate, (int, float)) and not isinstance(estimate, bool) and estimate > 0
            and isinstance(took, (int, float)) and not isinstance(took, bool) and took > 0
        ):
            errors.append((float(took) - float(estimate)) / float(estimate) * 100.0)
        if len(errors) >= window:
            break
    return {
        "missions": len(errors),
        "median_error_pct": round(median(abs(e) for e in errors), 1) if errors else None,
    }
