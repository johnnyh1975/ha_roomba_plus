"""The figures worked out over many missions, each in one place.

Classic reads its missions from the cloud's history, Prime from the
mission store. Both hand them to the functions here, so a figure means
the same on every robot, in the sensors and over the REST API.

`records` are newest first, as the cloud sends them, unless a function
says that the order does not matter. A figure that the missions do not
give is None, never 0.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import statistics
from typing import Any, Final

from homeassistant.util import dt as dt_util

from .const import SQFT_TO_M2
from .mission_record import MissionRecord

#: What a baseline of single missions needs at least.
MIN_BASELINE_MISSIONS: Final = 20
#: What a baseline of days needs at least.
_MIN_BASELINE_DAYS: Final = 5
#: A trend sets the median of the newest missions against the ones before,
#: and calls a change of more than a tenth a direction.
_TREND_NEWEST: Final = 5
_TREND_WINDOW: Final = 15
_TREND_CHANGE: Final = 0.10
#: A break this long, and how many cleans after it, the trends leave out.
_LONG_BREAK_SEC: Final = 7 * 86400
_CATCH_UP_CLEANS: Final = 3


# ── How missions went ─────────────────────────────────────────────────────────


def completion_rate(records: Sequence[MissionRecord]) -> float | None:
    """The share of the missions that finished, in percent, in any order."""
    if not records:
        return None
    return round(sum(r.finished for r in records) / len(records) * 100, 1)


def last_error(records: Iterable[MissionRecord], days: int = 30) -> MissionRecord | None:
    """The newest mission of the last `days` that ended with an error code.
    The cloud's history is a number of missions and may reach further back."""
    cutoff = (dt_util.utcnow() - timedelta(days=days)).timestamp()
    for r in records:
        failed = (r.result or "").startswith(("error", "stuck"))
        if failed and r.error_code and (r.end_ts or cutoff) >= cutoff:
            return r
    return None


def ended_at_utc(record: MissionRecord) -> str | None:
    """When the mission ended, in ISO form and UTC."""
    return datetime.fromtimestamp(record.end_ts, tz=UTC).isoformat() if record.end_ts else None


# ── What missions counted ─────────────────────────────────────────────────────


def evacuations(records: Sequence[MissionRecord]) -> int | None:
    """How often the Clean Base emptied the bin, in any order."""
    return _total(r.evac_count for r in records)


def dirt_events(records: Sequence[MissionRecord]) -> int | None:
    """How often the robot found dirt, in any order."""
    return _total(r.dirt for r in records)


def recharges(records: Sequence[MissionRecord]) -> int | None:
    """How often missions recharged on the way, in any order.

    Prime reports how long a mission recharged, not how often: a mission
    with recharge minutes counts as one recharge."""
    return _total(_recharges_of(r) for r in records)


def _recharges_of(record: MissionRecord) -> int | None:
    if record.recharge_count is not None:
        return record.recharge_count
    return None if record.recharge_min is None else int(record.recharge_min > 0)


def _total(counts: Iterable[int | None]) -> int | None:
    """The sum of the counts that are known; None where none is."""
    known = [count for count in counts if count is not None]
    return sum(known) if known else None


@dataclass(frozen=True, slots=True)
class PerCharge:
    """How far the battery gets."""

    missions: int
    recharges: int
    without_recharge: int

    @property
    def missions_per_charge(self) -> float:
        """Every mission starts charged, every recharge is one more charge."""
        return round(self.missions / (1 + self.recharges), 2)

    @property
    def without_recharge_pct(self) -> float:
        """The share of the missions that one charge was enough for."""
        return round(self.without_recharge / self.missions * 100, 1)


def per_charge(records: Sequence[MissionRecord]) -> PerCharge | None:
    """The missions beside their recharges, in any order; None where no
    mission says whether it recharged. One that does not, beside others
    that do, counts as one without."""
    counts = [_recharges_of(r) for r in records]
    total = _total(counts)
    if total is None:
        return None
    return PerCharge(len(counts), total, sum(not count for count in counts))


def recharge_share(records: Iterable[MissionRecord]) -> float | None:
    """The median share of a mission spent recharging, in percent, in any
    order.

    The recharge minutes the cloud gives; those counted here where it gave
    none, as on Prime. A mission without a recharge says 0, which counts
    (#343). It rises with a weak battery or a home too large for one charge.
    """
    shares = [
        recharged / r.duration_min * 100
        for r in records
        if (recharged := r.recharge_min if r.cloud_recharge_min is None
            else r.cloud_recharge_min) is not None
        and r.duration_min and r.duration_min > 0
    ]
    return round(statistics.median(shares), 1) if shares else None


# ── Speed and dirt ────────────────────────────────────────────────────────────


def _speed(record: MissionRecord) -> float | None:
    """Square metres per minute of cleaning, without recharging where that
    is known."""
    if record.sqft is None or not record.cleaning_min or record.cleaning_min <= 0:
        return None
    return record.sqft * SQFT_TO_M2 / record.cleaning_min


def _dirt(record: MissionRecord) -> float | None:
    return record.dirt_per_m2


def _known(
    records: Iterable[MissionRecord], figure: Callable[[MissionRecord], float | None]
) -> list[float]:
    return [value for r in records if (value := figure(r)) is not None]


def cleaning_speed(records: Iterable[MissionRecord]) -> float | None:
    """The median cleaning speed in m² per minute, in any order."""
    speeds = _known(records, _speed)
    return round(statistics.median(speeds), 2) if speeds else None


def dirt_density(records: Iterable[MissionRecord]) -> float | None:
    """The median dirt events per m², in any order."""
    densities = _known(records, _dirt)
    return round(statistics.median(densities), 3) if densities else None


def _without_catch_up_cleans(records: Sequence[MissionRecord]) -> list[MissionRecord]:
    """`records` without the first cleans after a long break: they clear an
    abnormally dirty floor, which is no trend.

    Newest first, the cleans after a break stand before it in the list.
    A record without a time is kept and ends no break.
    """
    left_out: set[int] = set()
    newer_ts: int | None = None
    for i, record in enumerate(records):
        ts = record.start_ts or record.end_ts
        if not ts:
            continue
        if newer_ts is not None and newer_ts - ts > _LONG_BREAK_SEC:
            left_out.update(range(max(0, i - _CATCH_UP_CLEANS), i))
        newer_ts = ts
    return [r for i, r in enumerate(records) if i not in left_out]


def _trend(
    records: Sequence[MissionRecord], figure: Callable[[MissionRecord], float | None],
    up: str, down: str,
) -> str:
    """Whether the figure goes `up`, `down`, stays "stable" or is "unknown".

    One rule for every trend: they are compared with each other, so they
    have to look at the same missions."""
    values = _known(_without_catch_up_cleans(records), figure)
    if len(values) <= _TREND_NEWEST:
        return "unknown"
    before = statistics.median(values[_TREND_NEWEST:_TREND_WINDOW])
    if before == 0:
        return "unknown"
    change = (statistics.median(values[:_TREND_NEWEST]) - before) / before
    if change > _TREND_CHANGE:
        return up
    return down if change < -_TREND_CHANGE else "stable"


def cleaning_speed_trend(records: Sequence[MissionRecord]) -> str:
    """improving, stable, declining or unknown."""
    return _trend(records, _speed, "improving", "declining")


def dirt_trend(records: Sequence[MissionRecord]) -> str:
    """rising, stable, falling or unknown."""
    return _trend(records, _dirt, "rising", "falling")


def dirt_cause(dirt: str, speed: str) -> str | None:
    """Why more dirt is found, from the two trends; None where it is not.

    A robot that also gets slower does not pick the dirt up and finds it
    again: worn brushes. One that keeps its speed is on a dirtier floor."""
    if dirt != "rising":
        return None
    return "brush_wear" if speed == "declining" else "floor_dirty"


# ── What is usual ─────────────────────────────────────────────────────────────


def upper_quartile(values: Iterable[float]) -> float | None:
    """The value a quarter of `values` is above of."""
    ordered = sorted(values)
    return ordered[int(len(ordered) * 0.75)] if ordered else None


def usual_mission(
    durations: Sequence[float], areas: Sequence[float],
    recharged: Sequence[float], dirt: Sequence[float],
) -> dict[str, Any] | None:
    """What a mission usually takes, in any order; None with fewer than
    MIN_BASELINE_MISSIONS durations. An area of 0 is none."""
    if len(durations) < MIN_BASELINE_MISSIONS:
        return None
    areas = [area for area in areas if area > 0]
    return {
        "duration_mean": statistics.mean(durations),
        "duration_std": statistics.stdev(durations),
        "area_mean": statistics.mean(areas) if areas else None,
        "area_std": statistics.stdev(areas) if len(areas) > 1 else 0.0,
        "recharge_mean": statistics.mean(recharged) if recharged else 0.0,
        "dirt_p75": upper_quartile(dirt),
    }


def usual_daily_dirt(by_day: dict[str, float]) -> float | None:
    """The median of the daily dirt densities; None with too few days."""
    return statistics.median(by_day.values()) if len(by_day) >= _MIN_BASELINE_DAYS else None
