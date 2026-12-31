"""robot_parts.py: the parts of the robot and its dock, as it describes them."""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.robot_parts import (
    NO_DOCK_STATE,
    Abilities,
    Battery,
    Bin,
    MopTank,
    PadWetness,
    RobotDock,
    WifiSignal,
    operating_modes,
)


class TestWhatItCanDo:
    def test_a_missing_answer_is_no_no(self):
        assert Abilities.of({}) == Abilities.of({"cap": None}) == Abilities()
        assert Abilities.of({"cap": {"oMode": 4}}) == Abilities(told=True, operating_modes=4)

    def test_null_and_true_are_no_numbers(self):
        """An i3 sends `"evac": null`."""
        assert Abilities.of({"cap": {"pose": None, "maps": True}}) == Abilities(told=True)

    @pytest.mark.parametrize("cap, keeps", [
        ({"pmaps": 1}, True), ({"maps": 2}, True), ({"maps": 1}, False), ({"pmaps": None}, False),
    ])
    def test_which_robot_keeps_maps(self, cap, keeps):
        assert Abilities.of({"cap": cap}).keeps_maps is keeps

    def test_the_modes_come_from_the_state_before_the_shadows(self):
        shadows = {"ro-status": {"cap": {"pose": 1}}, "classic": {"cap": {"oMode": 36}}, "junk": None}
        assert operating_modes({"cap": {"oMode": 4}}, shadows) == 4
        assert operating_modes(None, shadows) == 36
        assert operating_modes({}, None) is None


class TestTheDock:
    def test_a_silent_dock_is_there_and_says_nothing(self):
        dock = RobotDock.of({"dock": {"known": True, "fwVer": None, "cap": {"evac": None}}})
        assert (dock.told, dock.silent, dock.answers_as_clean_base) == (True, True, False)
        assert not RobotDock.of({}).silent

    def test_a_part_number_is_the_answer_of_a_clean_base(self):
        dock = RobotDock.of({"dock": {"pn": "4640320", "cap": {"evac": 0}}})
        assert dock.answers_as_clean_base and not dock.silent
        assert dock.abilities == {"evac": 0}

    def test_no_state_is_not_an_unknown_one(self):
        """The Clean Base sensor shows "not available" for the one, "unknown" for the other."""
        assert RobotDock.of({"dock": {}}).state == NO_DOCK_STATE
        assert RobotDock.of({"dock": {"state": None}}).state is None


class TestTheParts:
    def test_what_is_not_said_counts_as_fine(self):
        tank = MopTank.of({"mopReady": {}})
        assert not tank.missing and not tank.lid_open and not tank.fill_required
        assert MopTank.of({"mopReady": {"tankPresent": False}}).missing
        assert MopTank.of({"mopReady": {"lidClosed": False}}).lid_open

    def test_a_robot_without_the_part_has_none(self):
        assert MopTank.of({}) is None and Battery.of({}) is None
        assert Bin.of({"bin": None}) == Bin(full=None, present=None)
        assert PadWetness.of({"padWetness": None}) == PadWetness()
        assert PadWetness.of({"padWetness": 2}) == PadWetness(disposable=2, reusable=2)

    @given(st.recursive(
        st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=3),
        lambda inner: st.lists(inner, max_size=2) | st.dictionaries(st.sampled_from([
            "cap", "dock", "bin", "mopReady", "padWetness", "batInfo", "signal", "pose", "known", "state",
            "tankLvl", "fwVer", "full", "present", "tankPresent", "disposable", "mDate", "rssi",
        ]), inner, max_size=5),
        max_leaves=15,
    ))
    def test_whatever_the_robot_sends_is_read(self, state):
        for part in (Abilities, RobotDock, Bin, MopTank, PadWetness, Battery, WifiSignal):
            assert part.of(state) is None or isinstance(part.of(state), part)
