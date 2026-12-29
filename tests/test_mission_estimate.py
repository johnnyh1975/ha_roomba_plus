"""The fixed time per mission and the whole-home run (4.9.0, #286)."""

from __future__ import annotations

from statistics import median

from hypothesis import given, strategies as st

from custom_components.roomba_plus import mission_estimate as me
from tests.mission_records import iso, record_of, records_of


def _room(rid, ts, status=0, pass_area=80):
    return {"type": "room", "ts": ts, "ets": 99999,
            "room": {"rid": rid, "status": status, "area": 100, "passArea": pass_area}}


def _travel(ts):
    return {"type": "travel", "ts": ts, "ets": 99999, "travel": {"dest": "room"}}


def _mission(minutes=50, *events, **extra):
    """Two rooms, 600 s and 2240 s, in a mission of `minutes`."""
    events = events or (_room("1", 100), _travel(700), _room("2", 760))
    return {"ended_at": iso(3000), "duration_min": minutes, "result": "completed",
            "timeline": {"finEvents": list(events)}, **extra}


class TestOneMission:
    def test_the_time_outside_its_rooms(self):
        # 50 minutes, 2840 s of it in the rooms.
        assert me.overhead_sample_sec(record_of(_mission(50))) == 160.0

    def test_without_its_recharge(self):
        assert me.overhead_sample_sec(record_of(_mission(95, recharge_min=45))) == 160.0

    def test_a_mission_that_went_wrong_says_nothing(self):
        assert me.overhead_sample_sec(record_of(_mission(50, result="stuck"))) is None

    def test_a_room_not_finished_says_nothing(self):
        record = _mission(50, _room("1", 100), _travel(700), _room("2", 760, status=3))
        assert me.overhead_sample_sec(record_of(record)) is None

    def test_a_room_only_passed_through_still_counts_as_room_time(self):
        record = _mission(50, _room("1", 100), _travel(700), _room("2", 760, pass_area=5))
        assert me.overhead_sample_sec(record_of(record)) == 160.0

    def test_without_a_timeline_nothing(self):
        assert me.overhead_sample_sec(record_of({"duration_min": 50})) is None

    def test_held_between_nothing_and_ten_minutes(self):
        assert me.overhead_sample_sec(record_of(_mission(40))) == 0.0          # shorter than its rooms
        assert me.overhead_sample_sec(record_of(_mission(90))) == me.MAX_OVERHEAD_SEC


class TestLearned:
    def test_the_median_of_the_newest(self):
        # 600 (held), 0 (held), 100, 160, 280 s
        records = [_mission(m) for m in (90, 40, 49, 50)] + [_mission(52)]
        assert me.learned_overhead_sec(records_of(records)) == 160.0

    def test_the_window(self):
        records = [_mission(52)] * 3 + [_mission(50)] * me.OVERHEAD_WINDOW
        assert me.learned_overhead_sec(records_of(records)) == 160.0

    def test_the_default_until_learned(self):
        from types import SimpleNamespace

        assert me.learned_overhead_sec(records_of([{"duration_min": 50}])) is None
        assert me.overhead_sec(SimpleNamespace(robot_profile_store=None)) == me.DEFAULT_OVERHEAD_SEC
        learned = SimpleNamespace(robot_profile_store=SimpleNamespace(mission_overhead_sec=95.0))
        assert me.overhead_sec(learned) == 95.0


class TestWholeHome:
    @staticmethod
    def _run(minutes, recharge=None, scope="whole_home", result="completed"):
        return record_of({"scope": scope, "result": result, "duration_min": minutes, "recharge_min": recharge})

    def test_the_whole_home_runs_alone_without_their_recharges(self):
        # @djdelorie's runs: one-room runs do not pull the whole home down.
        records = [self._run(134), self._run(219, recharge=85), self._run(140),
                   self._run(12, scope="rooms"), self._run(30, result="cancelled"),
                   # No duration, or all of it recharging: they say nothing.
                   self._run(None), self._run(90, recharge=90)]
        assert me.whole_home_mean_sec(records) == 136 * 60

    def test_three_runs_before_it_counts(self):
        assert me.whole_home_mean_sec([self._run(134), self._run(140)]) is None


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

_MINUTES = st.one_of(st.none(), st.integers(min_value=-5, max_value=400))


@given(minutes=st.lists(_MINUTES, max_size=25), recharge=st.lists(_MINUTES, max_size=25))
def test_the_learned_time_is_the_median_of_the_newest_samples_in_bounds(minutes, recharge):
    records = [
        _mission(m, recharge_min=r) if m is not None else {"duration_min": None}
        for m, r in zip(minutes, recharge + [None] * len(minutes))
    ]

    learned = me.learned_overhead_sec(records_of(records))

    samples = [s for r in reversed(records) if (s := me.overhead_sample_sec(record_of(r))) is not None]
    if not samples:
        assert learned is None
    else:
        assert 0.0 <= learned <= me.MAX_OVERHEAD_SEC
        assert learned == median(samples[:me.OVERHEAD_WINDOW])
