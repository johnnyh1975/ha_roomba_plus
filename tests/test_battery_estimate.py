"""The battery between two reports (4.9.0, #286)."""

from __future__ import annotations

from types import SimpleNamespace

from hypothesis import given, strategies as st
import pytest

from custom_components.roomba_plus import battery_estimate as be
from tests.runtime_data import runtime_data


def _regular(clock, level=50, *, phase="charge", start=0.0):
    """Three reports 12 minutes apart, the last at `start` + 1440 s."""
    for i, value in enumerate((level - 2, level - 1, level)):
        clock.note(start + i * 720, level=value, phase=phase)
    return start + 1440


class TestCarriedForward:
    def test_cleaning_takes_the_robots_use_per_minute(self):
        clock = be.BatteryClock()
        last = _regular(clock, 42, phase="run")
        assert clock.estimate(last + 600, 1.2) == 30.0

    def test_charging_adds_the_rate_of_the_last_two_reports_on_the_dock(self):
        clock = be.BatteryClock()
        last = _regular(clock, 42)          # one point per 12 minutes
        assert clock.estimate(last + 720, 1.0) == 43.0

    def test_no_charging_rate_no_credit(self):
        clock = be.BatteryClock()
        last = _regular(clock, 42, phase="run")
        clock.note(last + 60, phase="charge")
        assert clock.estimate(last + 660, 1.0) == 41.0   # only the minute of cleaning

    def test_a_report_starts_again(self):
        clock = be.BatteryClock()
        last = _regular(clock, 42, phase="run")
        clock.note(last + 720, level=33)
        assert clock.estimate(last + 720, 1.2) == 33.0

    def test_each_stretch_by_its_own_length(self):
        """Ten minutes of cleaning, home to charge for ten, ten more of
        cleaning: a stretch ends where the next begins, not elsewhere."""
        clock = be.BatteryClock()
        last = _regular(clock, 42)           # charging: a point per 12 min
        clock.note(last, phase="run")
        clock.note(last + 600, phase="charge")
        clock.note(last + 1200, phase="run")
        assert round(clock.estimate(last + 1800, 1.0), 2) == round(42 - 10 + 10 / 12 - 10, 2)

    def test_the_robots_own_use_per_minute(self):
        """@msva17's j9+ uses 0.75 % a minute, not the default."""
        clock = be.BatteryClock()
        last = _regular(clock, 42, phase="run")
        data = runtime_data(battery_clock=clock)
        assert be.estimated_level(data, last + 1200, 0.75) == 27

    @pytest.mark.parametrize("level", [0, 100])
    def test_an_empty_and_a_full_battery_are_reports(self, level):
        clock = be.BatteryClock()
        last = _regular(clock, 50)
        clock.note(last + 720, level=level, phase="charge")
        assert clock.level == level

    def test_within_bounds(self):
        clock = be.BatteryClock()
        last = _regular(clock, 3, phase="run")
        assert clock.estimate(last + 600, 1.2) == 0.0
        clock = be.BatteryClock()
        last = _regular(clock, 99)            # charging
        assert clock.estimate(last + 25 * 60, 1.0) == 99.0

    def test_a_report_seconds_after_another_teaches_no_charging_rate(self):
        """One point in ten seconds would read as six points a minute."""
        clock = be.BatteryClock()
        last = _regular(clock, 42)
        for i in (1, 2, 3):
            clock.note(last + i * 10, level=42 + i)
        assert clock.charge_per_min == pytest.approx(1 / 12)


class TestOnlyOnAClock:
    def test_a_robot_reporting_each_point_is_not_carried(self):
        """The Combo Essential: a point every three minutes."""
        clock = be.BatteryClock()
        for i, value in enumerate((16, 15, 14, 13)):
            clock.note(i * 180.0, level=value, phase="hmMidMsn")
        assert clock.estimate(540 + 170, 1.0) == 13.0

    def test_not_before_two_regular_intervals(self):
        clock = be.BatteryClock()
        clock.note(0.0, level=82, phase="run")
        clock.note(720.0, level=67)
        assert clock.estimate(1200.0, 1.2) == 67.0

    def test_once_on_a_clock_a_long_gap_keeps_it(self):
        """4.9.0rc4: a night on the dock, or Home Assistant away, is no
        sign the robot stopped reporting on a clock."""
        clock = be.BatteryClock()
        last = _regular(clock, 60, phase="run")
        clock.note(last + 3 * 3600, level=100, phase="charge")
        clock.note(last + 3 * 3600 + 60, phase="run")
        assert clock.regular
        assert clock.estimate(last + 3 * 3600 + 660, 1.2) == pytest.approx(88.0)

    def test_two_short_intervals_end_it(self):
        clock = be.BatteryClock()
        last = _regular(clock, 60, phase="run")
        for i, value in enumerate((59, 58), start=1):
            clock.note(last + i * 180, level=value)
        assert not clock.regular

    def test_the_same_level_resent_is_no_report(self):
        """The whole state after a reconnect: not an interval of its own."""
        clock = be.BatteryClock()
        last = _regular(clock, 60, phase="run")
        clock.note(last + 30, level=60)
        clock.note(last + 60, level=60)
        assert clock.regular
        assert clock.at == last

    def test_a_resend_that_brings_a_new_phase_starts_its_stretch(self):
        """After a reconnect the phase may have changed with the same level."""
        clock = be.BatteryClock()
        last = _regular(clock, 60, phase="run")
        clock.note(last + 60, level=60, phase="stop")
        assert clock.segments == [(last, "drain"), (last + 60, "idle")]

    def test_what_it_learned_is_kept(self):
        clock = be.BatteryClock()
        _regular(clock, 60)
        kept = clock.learned()
        assert kept == {
            "on_clock": True, "charge_per_min": pytest.approx(1 / 12, abs=0.01),
            "charge_rates": [0.08, 0.08],
        }
        again = be.BatteryClock()
        again.restore(kept)
        assert again.regular and again.charge_per_min == kept["charge_per_min"]
        assert again.learned() == kept  # the list, not only its median

    def test_a_clock_without_a_charge_yet_is_kept_too(self):
        clock = be.BatteryClock()
        _regular(clock, 60, phase="run")
        assert clock.learned() == {"on_clock": True, "charge_per_min": None, "charge_rates": []}

    @pytest.mark.parametrize("kept", [None, [], {"on_clock": "yes"}, {"charge_per_min": -1},
                                      {"charge_per_min": True}])
    def test_nothing_else_is_restored(self, kept):
        clock = be.BatteryClock()
        clock.restore(kept)
        assert not clock.regular and clock.charge_per_min is None

    def test_the_one_rate_of_a_4_9_0_store_is_the_first_of_the_list(self):
        clock = be.BatteryClock()
        clock.restore({"on_clock": True, "charge_per_min": 0.82})
        assert clock.charge_per_min == 0.82

    def test_not_past_half_an_hour(self):
        clock = be.BatteryClock()
        last = _regular(clock, 42, phase="run")
        assert clock.estimate(last + 31 * 60, 1.2) == 42.0


class TestTheChargingRate:
    """4.9.1 (@msva17, #286): the end of each full charge left a low rate
    behind, and the next waiting start waited longer than it had to."""

    @staticmethod
    def _charge(levels):
        clock = be.BatteryClock()
        for i, level in enumerate(levels):
            clock.note(i * 740.0, level=level, phase="charge")
        return clock, (len(levels) - 1) * 740.0

    def test_the_slow_end_of_a_charge_teaches_nothing(self):
        clock, _last = self._charge([15, 28, 41, 54])
        rate = clock.charge_per_min
        assert rate == pytest.approx(1.05, abs=0.01)
        clock, _last = self._charge([15, 28, 41, 54, 67, 80, 92, 97, 99, 100])
        assert clock.charge_per_min == pytest.approx(rate)

    def test_one_odd_interval_does_not_move_it(self):
        """A battery reads a few points low after a long run."""
        clock, _last = self._charge([15, 28, 41, 44, 57, 70])
        assert clock.charge_per_min == pytest.approx(1.05, abs=0.01)

    def test_a_level_that_stood_still_teaches_nothing(self):
        """A robot resting on the dock for a while: zeros among the rates
        would pull the median down."""
        clock, _last = self._charge([15, 28, 28, 28, 28, 41])
        assert clock.charge_per_min == pytest.approx(1.05, abs=0.01)

    def test_a_new_battery_takes_over_within_five_reports(self):
        clock, _last = self._charge([10, 16, 22, 28, 34, 40, 53, 66, 79])
        assert clock.charge_per_min == pytest.approx(1.05, abs=0.01)

    def test_above_the_steady_part_the_reports_decide(self):
        clock, last = self._charge([41, 54, 67, 80])
        assert clock.estimate(last + 600, 1.0) == pytest.approx(90.0)
        assert clock.estimate(last + 1500, 1.0) == 90.0
        clock.note(last + 740, level=93)
        assert clock.estimate(last + 1400, 1.0) == 93.0


def test_the_level_of_a_robot_without_a_clock_is_unknown():
    assert be.estimated_level(SimpleNamespace(), 0.0, 1.0) is None
    assert be.estimated_level(SimpleNamespace(battery_clock=be.BatteryClock()), 0.0, 1.0) is None


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

_STEP = st.tuples(st.floats(min_value=1, max_value=900),
                  st.sampled_from(["run", "charge", "hmPostMsn", "evac", "stop", None]),
                  st.one_of(st.none(), st.integers(min_value=0, max_value=100)))


@given(steps=st.lists(_STEP, max_size=30), later=st.floats(min_value=0, max_value=3600),
       drain=st.one_of(st.none(), st.floats(min_value=0.05, max_value=3)))
def test_never_outside_the_battery_and_only_down_without_charging(steps, later, drain):
    clock = be.BatteryClock()
    now = 0.0
    for gap, phase, level in steps:
        now += gap
        clock.note(now, level=level, phase=phase)

    value = clock.estimate(now + later, drain)

    if clock.level is None:
        assert value is None
        return
    assert 0.0 <= value <= 100.0
    if all(mode != "charge" for _t, mode in clock.segments):
        assert value <= clock.level


@given(start=st.integers(min_value=0, max_value=60),
       steps=st.lists(st.tuples(st.floats(min_value=600, max_value=900),
                                st.integers(min_value=1, max_value=20)), min_size=1, max_size=20))
def test_the_rate_lies_between_the_steady_intervals(start, steps):
    clock = be.BatteryClock()
    now, level = 0.0, start
    clock.note(now, level=level, phase="charge")
    steady = []
    for gap, points in steps:
        after = min(100, level + points)
        now += gap
        if level < after <= be.STEADY_LEVEL:
            steady.append((after - level) / (gap / 60))
        clock.note(now, level=after)
        level = after
    if not steady:
        assert clock.charge_per_min is None
        return
    newest = steady[-be.RATES_KEPT:]
    assert min(newest) - 1e-9 <= clock.charge_per_min <= max(newest) + 1e-9
