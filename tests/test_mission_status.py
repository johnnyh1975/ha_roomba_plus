"""mission_status.py: what the robot does now, in one form for both generations."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.mission_status import (
    MissionStatus,
    as_reported,
    tells_mission,
    without_a_mission,
)
from custom_components.roomba_plus.robot_command import Region
from tests.config_entries import make_entry
from tests.mission_statuses import status_of
from tests.runtime_data import let_robot_report, prime_data, runtime_data

#: The names and kinds of value of every field, as in the recordings.
_FULL = {
    "cycle": "clean", "phase": "charge", "error": 0, "notReady": 16, "initiator": "schedule",
    "nMssn": 667, "missionId": "01ABC", "operatingMode": 2, "p2mapId": "map1",
    "cmd": {"regions": [{"region_id": "3"}]}, "mssnStrtTm": 1_780_000_000, "mssnM": 12, "sqft": 140,
    "rechrgTm": 1_780_000_900, "rechrgM": 15, "expireTm": 1_780_009_000, "expireM": 90,
}


def test_every_field_is_read():
    assert MissionStatus.of({"cleanMissionStatus": _FULL, "batPct": 41}) == MissionStatus(
        phase="charge", cycle="clean", error=0, not_ready=16, initiator="schedule",
        number=667, mission_id="01ABC", operating_mode=2, map_id="map1",
        regions=(Region(id="3"),), started_ts=1_780_000_000, minutes=12, sqft=140,
        recharge_ts=1_780_000_900, recharge_minutes=15, expire_ts=1_780_009_000,
        expire_minutes=90, battery=41,
    )


@pytest.mark.parametrize("raw", [None, "x", [], {}, {"error": "x", "cycle": None, "cmd": None}])
def test_what_the_robot_does_not_say_is_unknown_not_zero(raw):
    assert status_of(raw) == MissionStatus()


@given(st.dictionaries(
    st.sampled_from([*_FULL, "p2map_id"]),
    st.none() | st.booleans() | st.integers() | st.text() | st.lists(st.integers())
    | st.dictionaries(st.sampled_from(["regions"]), st.none() | st.lists(st.integers())),
))
def test_no_message_breaks_it(raw):
    status = status_of(raw)
    assert isinstance(status.phase, str) and isinstance(status.cycle, str)
    assert not (status.in_progress and not status.is_open)
    assert status.active_error is None or status.active_error == status.error


@pytest.mark.parametrize(("raw", "expected"), [
    ({"cycle": "clean", "phase": "run"}, True),
    ({"cycle": "clean", "phase": "charge"}, True),  # charging in between
    ({"cycle": "clean", "phase": "stuck"}, True),
    ({"cycle": "none", "phase": "charge", "mssnStrtTm": 1_700_000_000}, False),
    ({"cycle": "clean", "phase": "stop"}, False),
    ({"cycle": "clean", "phase": "cancelled"}, False),
    ({"cycle": "none", "phase": "run"}, False),
    ({}, False),
])
def test_cycle_and_phase_decide_not_the_start_time(raw, expected):
    assert status_of(raw).in_progress is expected


@pytest.mark.parametrize(("cycle", "open_"), [("clean", True), ("none", False), ("", False), (None, False)])
def test_an_open_mission(cycle, open_):
    assert status_of({"cycle": cycle}).is_open is open_


def test_the_error_of_a_mission_that_is_over_does_not_count():
    assert status_of({"cycle": "clean", "phase": "stuck", "error": 2}).active_error == 2
    assert status_of({"cycle": "none", "phase": "charge", "error": 2}).active_error is None
    assert status_of({"cycle": "clean", "phase": "run", "error": 0}).active_error is None
    # A robot that has not named its cycle: nobody knows that the mission is over.
    assert status_of({"phase": "charge", "error": 2}).active_error == 2


class TestNow:
    def test_a_classic_robot_says_it_itself(self):
        data = runtime_data()
        let_robot_report(data, {"cleanMissionStatus": {"phase": "run", "cycle": "quick"}})
        data.prime_status_coordinator = None
        assert (MissionStatus.now(data).phase, MissionStatus.now(data).cycle) == ("run", "quick")

    @pytest.mark.parametrize(("shadows", "phase"), [
        ({"ro-currentstate": {"cleanMissionStatus": {"phase": "run"}}}, "run"),
        ({"ro-currentstate": None}, ""),
        (None, ""),
    ])
    def test_a_prime_robot_in_its_shadow(self, shadows, phase):
        data = prime_data()
        data.prime_status_coordinator = SimpleNamespace(data=shadows)
        assert MissionStatus.now(data).phase == phase
        data.prime_status_coordinator = None
        assert MissionStatus.now(data).phase == ""


def test_a_message_without_the_mission_leaves_the_last_one():
    entry = make_entry()
    let_robot_report(entry.runtime_data, {"cleanMissionStatus": {"nMssn": 7}})
    assert MissionStatus.merged(entry, {"batPct": 50}).number == 7
    assert MissionStatus.merged(entry, {"cleanMissionStatus": {"nMssn": 8}}).number == 8


def test_a_state_without_its_mission():
    state = {"cleanMissionStatus": {"cycle": "dock", "phase": "hmUsrDock"}, "batPct": 9}
    assert as_reported(without_a_mission(state)) == {"cycle": "none", "phase": "hmUsrDock"}
    assert state["cleanMissionStatus"]["cycle"] == "dock"
    assert tells_mission(state) and not tells_mission({"batPct": 9})
    assert without_a_mission({"batPct": 9}) == {"batPct": 9}
