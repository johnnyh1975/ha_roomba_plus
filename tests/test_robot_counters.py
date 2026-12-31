"""robot_counters.py: what the robot has counted in its life."""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.robot_counters import (
    BatteryCounters,
    ContactCounters,
    MissionCounts,
    MissionTracking,
    NavigationCounters,
    RestartCounters,
    RunCounters,
    lifetime_hours,
)

#: A j-series: the hours stand in the second block only. The filter's reset read the first
#: and stored 0 hours, so the filter was due at once (@msva17).
_J_SERIES_STATE = {
    "bbrun": {"nStuck": 12, "nPanics": 3},
    "runtimeStats": {"hr": 512, "min": 7, "sqft": 1400},
}


class TestLifetimeHours:
    def test_j_series_reads_runtime_stats(self) -> None:
        assert lifetime_hours(_J_SERIES_STATE) == 512

    def test_900_series_reads_bbrun(self) -> None:
        assert lifetime_hours({"bbrun": {"hr": 2252}}) == 2252

    def test_runtime_stats_wins_as_in_run_stats(self) -> None:
        """The same priority the sensors use, so the two cannot disagree."""
        assert lifetime_hours({"bbrun": {"hr": 9}, "runtimeStats": {"hr": 512}}) == 512

    def test_a_zero_falls_through_to_the_other_meter(self) -> None:
        assert lifetime_hours({"runtimeStats": {"hr": 0}, "bbrun": {"hr": 40}}) == 40

    @pytest.mark.parametrize(
        "state",
        [
            {},
            {"bbrun": None, "runtimeStats": None},
            {"bbrun": {"hr": None}},
            {"runtimeStats": {"hr": "n/a"}},
            {"runtimeStats": {"hr": True}},
            {"bbrun": []},
        ],
    )
    def test_unusable_values_read_as_zero(self, state: dict) -> None:
        assert lifetime_hours(state) == 0

    def test_the_other_figures_come_from_both_blocks(self) -> None:
        run = RunCounters.of(_J_SERIES_STATE)
        assert (run.stuck, run.panics, run.area, run.lifted) == (12, 3, 1400, None)


class TestTheCounters:
    @pytest.mark.parametrize("counters, charges", [
        # A NiMH battery after the first one, whose old count stays.
        ({"nNimhChrg": 12, "nLithChrg": 87}, 12),
        ({"nNimhChrg": 0, "nLithChrg": 87}, 87),
        ({"nLithChrg": 10}, 10),
        ({"nAvail": 55}, 55),
        ({}, None),
    ])
    def test_the_charges_of_the_battery_in_the_robot(self, counters, charges):
        assert BatteryCounters.of({"bbchg3": counters}).active_charges == charges

    def test_some_firmware_sends_text(self):
        contacts = ContactCounters.of({"bbchg": {"smberr": "45", "nChatters": "high", "nAborts": None}})
        assert contacts == ContactCounters(bus_errors=45)

    def test_a_message_has_only_what_changed(self):
        before = MissionCounts.of({"bbmssn": {"nMssn": 943, "nMssnOk": 785}})
        assert before.updated(MissionCounts(total=944)) == MissionCounts(total=944, done=785)
        assert before.updated(MissionCounts.of({})) == before

    def test_a_report_of_zeros_is_none(self):
        """Some i7+ and i8+ send every figure as 0 at all times."""
        assert not MissionTracking.of({"mssnNavStats": {"gLmk": 0, "lmk": 0, "reLc": 0}}).real
        assert MissionTracking.of({"mssnNavStats": {"gLmk": 9, "reLc": 0}}).real

    @given(st.recursive(
        st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=3),
        lambda inner: st.lists(inner, max_size=2) | st.dictionaries(st.sampled_from([
            "bbrun", "runtimeStats", "bbmssn", "bbchg3", "bbchg", "bbrstinfo", "bbnav", "mssnNavStats",
            "hr", "nStuck", "nMssn", "estCap", "nNimhChrg", "smberr", "nSafRst", "aMtrack", "reLc",
        ]), inner, max_size=5),
        max_leaves=15,
    ))
    def test_whatever_the_robot_sends_is_read(self, state):
        for counters in (RunCounters, MissionCounts, BatteryCounters, ContactCounters,
                         RestartCounters, NavigationCounters, MissionTracking):
            assert isinstance(counters.of(state), counters)
        assert lifetime_hours(state) >= 0
