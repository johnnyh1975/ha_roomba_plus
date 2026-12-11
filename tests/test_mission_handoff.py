"""Ready for the next mission, against the robots' own messages (C10)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.roomba_plus.mission_handoff import (
    READY_HOLD_SEC,
    SETTLE_MAX_SEC,
    WAITING_MAP,
    WAITING_MISSION,
    WAITING_ROBOT,
    WAITING_SETTLE,
    ReadyForMission,
)

RECORDINGS = Path(__file__).parent / "fixtures" / "recordings"


def _ready_after_each_mission(name: str, smart_map: bool = True) -> list[tuple[float, float]]:
    """(mission end, first moment ready after it) for each mission of a
    recording, checked at every message and at every second between."""
    recording = json.loads((RECORDINGS / name).read_text())
    ready = ReadyForMission(smart_map, 0.0)
    ready.message(recording["initial"], 0.0)
    found: list[tuple[float, float]] = []
    ended: float | None = None
    previous = 0.0
    for message in recording["messages"]:
        t = float(message["t"])
        second = previous + 1
        while ended is not None and second < t:
            if ready.waiting_for(second) is None:
                found.append((ended, second))
                ended = None
            second += 1
        status = message["reported"].get("cleanMissionStatus") or {}
        was_on_a_mission = ready.waiting_for(t) == WAITING_MISSION
        ready.message(message["reported"], t)
        if was_on_a_mission and status.get("cycle") == "none":
            ended = t
        if ended is not None and ready.waiting_for(t) is None:
            found.append((ended, t))
            ended = None
        previous = t
    return found


class TestAfterAMission:

    def test_the_j9_after_its_map_is_loaded_again(self):
        """@msva17's J9+: `notReady` 0 for 30 s after the dock, then 39,
        then 68 with a new map, then 0. Ready only 15 s after that."""
        found = _ready_after_each_mission("classic_j9_rooms_one_by_one_with_a_braava.json")
        assert [ready - end for end, ready in found] == pytest.approx([121, 95, 127, 121], abs=2)

    def test_the_braava_not_at_its_flash_of_ready(self):
        """The m6 reports 0 for a moment between saving and loading its
        map (4940.17 s): not ready then, but 15 s after the last 0."""
        found = _ready_after_each_mission("classic_braava_m6_rooms_one_by_one.json")
        (end, ready), *_ = found
        assert ready == pytest.approx(4949.487 + READY_HOLD_SEC, abs=1)
        assert len(found) == 3

    def test_an_i7_that_loads_its_map_twice(self):
        """@azeiop's i7 loaded its map at 34 s and again at 67 s after the
        dock, with `notReady` 0 for 14 s between: ready after the second."""
        (end, ready), = _ready_after_each_mission("classic_i7_plain_dock_recharge_bin_full.json")
        assert ready - end == pytest.approx(86 + READY_HOLD_SEC, abs=2)


class TestTheRule:

    def test_before_the_map_work_it_waits_for_the_map(self):
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "clean", "phase": "run"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 100.0)
        assert ready.waiting_for(200.0) == WAITING_MAP
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 39}}, 210.0)
        assert ready.waiting_for(211.0) == WAITING_MAP

    @pytest.mark.parametrize("not_ready", [39, 68])
    def test_saving_or_loading_the_map_is_map_work_not_the_robot(self, not_ready):
        """The card shows `map` as map work and `robot` in warning colour;
        39 and 68 are the map, also without a mission before them."""
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": not_ready}}, 0.0)
        assert ready.waiting_for(1.0) == WAITING_MAP

    def test_any_other_reason_is_the_robot(self):
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 15}}, 0.0)
        assert ready.waiting_for(1.0) == WAITING_ROBOT

    def test_a_map_work_that_does_not_show_is_not_waited_for(self):
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "clean", "phase": "run"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 100.0)
        assert ready.next_change(110.0) == 100.0 + SETTLE_MAX_SEC
        assert ready.waiting_for(100.0 + SETTLE_MAX_SEC) is None

    def test_a_new_map_counts_as_loaded(self):
        ready = ReadyForMission(True, 0.0)
        ready.message({"pmaps": [{"map-1": "a"}],
                       "cleanMissionStatus": {"cycle": "clean", "phase": "run"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 100.0)
        assert ready.waiting_for(139.0) == WAITING_MAP
        ready.message({"pmaps": [{"map-1": "b"}]}, 140.0)
        assert ready.waiting_for(140.0) is None

    def test_a_flash_of_zero_waits_out_the_hold(self):
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "clean", "phase": "run"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 68}}, 100.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 110.0)
        assert ready.waiting_for(110.0 + READY_HOLD_SEC - 1) == WAITING_SETTLE
        assert ready.next_change(111.0) == 110.0 + READY_HOLD_SEC
        assert ready.waiting_for(110.0 + READY_HOLD_SEC) is None

    def test_emptying_the_bin_leaves_no_map_work(self):
        """An `evac` cycle from the dock does not clean: no map is saved
        after it, and waiting five minutes for one held a start back for
        nothing (review, C5)."""
        ready = ReadyForMission(True, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "evac", "phase": "evac"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 30.0)
        assert ready.waiting_for(30.0 + READY_HOLD_SEC) is None

    def test_a_robot_without_a_smart_map_needs_the_hold_only(self):
        """A 600 has no map to save."""
        ready = ReadyForMission(False, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "clean", "phase": "run"}}, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 100.0)
        assert ready.waiting_for(100.0 + READY_HOLD_SEC) is None

    def test_off_the_dock_it_is_not_ready(self):
        ready = ReadyForMission(False, 0.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "stop", "notReady": 0}}, 0.0)
        assert ready.waiting_for(100.0) == "dock"

    def test_docked_and_idle_at_the_start_it_is_ready(self):
        ready = ReadyForMission(True, 1000.0)
        ready.message({"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0}}, 1000.0)
        assert ready.waiting_for(1000.0) is None
