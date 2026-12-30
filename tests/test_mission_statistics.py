"""mission_statistics.py: the figures worked out over many missions."""

from __future__ import annotations

from typing import Any

from homeassistant.util import dt as dt_util
from hypothesis import given
from hypothesis import strategies as st
import pytest

from custom_components.roomba_plus import mission_statistics as stats
from tests.mission_records import cloud_missions, iso, record_of

DAY = 86400
NEWEST = 2_000_000_000


def missions(*raw: dict[str, Any]) -> list[Any]:
    """Missions of the cloud's history, newest first."""
    return cloud_missions(raw)


def failed(code: int, days_ago: float) -> dict[str, Any]:
    return {"done": "stuck", "pauseId": code, "timestamp": int(dt_util.utcnow().timestamp() - days_ago * DAY)}


# ── How missions went ────────────────────────────────────────────────────────


def test_the_completion_rate_counts_a_robot_that_carried_on():
    records = [record_of({"result": r}) for r in ("completed", "stuck_and_resumed", "stuck")]
    assert stats.completion_rate(records) == 66.7
    assert stats.completion_rate(records[2:]) == 0.0
    assert stats.completion_rate([]) is None


def test_the_last_error_is_the_newest_failed_mission():
    done, cancelled = {"done": "ok"}, {"done": "cncl", "done_raw": "usrEnd"}
    records = missions(done, cancelled, failed(17, 1), failed(18, 2))
    assert stats.last_error(records) is records[2] and records[2].error_code == 17
    assert stats.last_error(missions(done, cancelled)) is None


def test_a_failure_without_a_code_does_not_hide_the_last_error():
    """The sensor showed when it was and no error."""
    assert stats.last_error(missions(failed(0, 1), failed(17, 2))).error_code == 17


def test_an_error_of_last_month_is_no_recent_one():
    """The cloud sends a number of missions, not 30 days of them."""
    assert stats.last_error(missions({"done": "ok"}, failed(17, 31))) is None
    assert stats.last_error(missions(failed(17, 29))).error_code == 17


def test_when_a_mission_ended():
    assert stats.ended_at_utc(missions({"timestamp": NEWEST})[0]) == iso(NEWEST)
    assert stats.ended_at_utc(missions({})[0]) is None


# ── What missions counted ────────────────────────────────────────────────────


@pytest.mark.parametrize(("total", "key"), [
    (stats.recharges, "chrgs"), (stats.evacuations, "evacs"), (stats.dirt_events, "dirt"),
])
def test_the_totals(total, key):
    assert total(missions({key: 5}, {key: 10}, {key: 0}, {})) == 15
    assert total(missions({}, {key: 0})) == 0
    assert total(missions({}, {})) is None, "nothing known is not 0"
    assert total([]) is None


def test_missions_per_charge():
    figures = stats.per_charge(missions({"chrgs": 2}, {"chrgs": 0}, {"chrgs": 0}))
    assert (figures.missions, figures.recharges) == (3, 2)
    assert (figures.missions_per_charge, figures.without_recharge_pct) == (1.0, 66.7)
    assert stats.per_charge([]) is None
    assert stats.per_charge(missions({}, {})) is None, "no mission says whether it recharged"


def test_a_prime_mission_with_recharge_minutes_recharged_once():
    records = [record_of({"recharge_min": 30}), record_of({"recharge_min": 0}), record_of({})]
    assert stats.recharges(records) == 1
    assert stats.per_charge(records).missions_per_charge == 1.5


def test_the_share_of_recharging():
    assert stats.recharge_share(missions({"chrgM": 10, "durationM": 50})) == 20.0
    assert stats.recharge_share([record_of({"recharge_min": 10, "duration_min": 50})]) == 20.0
    assert stats.recharge_share(missions({"chrgM": 5, "durationM": 0}, {"durationM": 9})) is None
    # 0 minutes were taken for missing (#343).
    assert stats.recharge_share(missions({"chrgM": 0, "durationM": 11})) == 0.0


# ── Speed and dirt ───────────────────────────────────────────────────────────


def test_the_cleaning_speed():
    clean = {"sqft": 200, "runM": 40, "durationM": 90}
    # Paused all the time, no area, no time: none has a speed.
    others = [{"runM": 0, "durationM": 90, "sqft": 0}, {"runM": 40}, {"sqft": 9}]
    assert stats.cleaning_speed(missions(clean, *others)) == 0.46
    assert stats.cleaning_speed(missions({"sqft": 100, "durationM": 50})) == 0.19
    assert stats.cleaning_speed(missions(*others)) is None


def test_the_dirt_density():
    assert stats.dirt_density(missions({"sqft": 200, "dirt": 20}, {"sqft": 200}, {"sqft": 0, "dirt": 1})) == 1.076
    assert stats.dirt_density([]) is None


#: Each trend, the field that moves it, its words for more and for less.
TRENDS = [
    (stats.dirt_trend, "dirt", "rising", "falling"),
    (stats.cleaning_speed_trend, "sqft", "improving", "declining"),
]


def series(key: str, *values: float, breaks: dict[int, int] | None = None) -> list[Any]:
    """One mission a day, newest first; `breaks` adds days before the i-th."""
    ts, raw = NEWEST, []
    for i, value in enumerate(values):
        ts -= DAY * (1 + (breaks or {}).get(i, 0))
        raw.append({"startTime": ts, "dirt": 5, "sqft": 100, "runM": 30, key: value})
    return missions(*raw)


@pytest.mark.parametrize(("trend", "key", "more", "less"), TRENDS)
def test_a_trend_sets_the_newest_five_against_the_ten_before(trend, key, more, less):
    assert trend(series(key, *[90] * 5, *[50] * 10, *[900] * 9)) == more
    assert trend(series(key, *[50] * 5, *[90] * 10, *[1] * 9)) == less
    assert trend(series(key, *[100] * 5, *[105] * 10)) == "stable"
    assert trend(series(key, *[90] * 5)) == "unknown"
    assert trend(series(key, *[90] * 5, *[0] * 10)) == "unknown"


@pytest.mark.parametrize(("trend", "key", "more", "less"), TRENDS)
def test_the_first_three_cleans_after_a_long_break_are_left_out(trend, key, more, less):
    """The floor is dirtier than usual then, which is no trend."""
    values = [*[500] * 3, *[50] * 12]
    assert trend(series(key, *values, breaks={3: 8})) == "stable"
    assert trend(series(key, *values, breaks={3: 6})) == more


def test_the_cleans_before_a_long_break_count():
    records = series("dirt", *range(9), breaks={5: 14})
    kept = stats._without_catch_up_cleans(records)
    assert kept == records[:2] + records[5:]
    no_time = missions({})[0]
    assert stats._without_catch_up_cleans([no_time, *records]) == [no_time, *kept]


@pytest.mark.parametrize(("dirt", "speed", "cause"), [
    ("rising", "declining", "brush_wear"), ("rising", "stable", "floor_dirty"),
    ("rising", "unknown", "floor_dirty"), ("falling", "declining", None),
])
def test_why_there_is_more_dirt(dirt, speed, cause):
    assert stats.dirt_cause(dirt, speed) == cause


@given(st.lists(st.integers(1, 500), max_size=30), st.integers(2, 9))
def test_a_trend_is_the_same_for_a_dirtier_home(values: list[int], factor: int):
    """Only the direction counts, not how much dirt there is. The bounds
    themselves are left out, where rounding decides."""
    records = series("dirt", *values)
    known = [r.dirt for r in records]
    trend = stats.dirt_trend(records)
    assert trend in {"rising", "falling", "stable", "unknown"}
    assert (trend == "unknown") == (len(known) < 6)
    if len(known) >= 6:
        import statistics
        change = statistics.median(known[:5]) / statistics.median(known[5:15]) - 1
        if abs(abs(change) - 0.1) > 1e-6:
            assert stats.dirt_trend(series("dirt", *[v * factor for v in values])) == trend


# ── What is usual ────────────────────────────────────────────────────────────


def test_a_usual_mission_needs_twenty():
    assert stats.usual_mission([50] * 19, [], [], []) is None
    usual = stats.usual_mission([40] * 10 + [60] * 10, [0, 100, 300], [], [1, 2, 3, 4])
    assert usual["duration_mean"] == 50 and usual["duration_std"] == pytest.approx(10.26, abs=0.01)
    assert usual["area_mean"] == 200, "a mission without an area says nothing about it"
    assert usual["recharge_mean"] == 0.0 and usual["dirt_p75"] == 4


def test_usual_dirt_needs_five_days():
    days = {f"2026-01-0{n}": float(n) for n in range(1, 6)}
    assert stats.usual_daily_dirt(days) == 3.0
    days.popitem()
    assert stats.usual_daily_dirt(days) is None
