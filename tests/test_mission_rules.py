"""Tests for mission_rules.py: the rules about room events, mission
scope and Prime start refusals."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st
import pytest
from custom_components.roomba_plus.mission_store import MissionStore
import ast
from custom_components.roomba_plus.mission_rules import (
    classify_mission_result,
    room_event_was_cleaned,
    visit_boundaries,
    visit_end,
)
from pathlib import Path
from tests.mission_records import record_of


def _room(rid, status, pass_area=None):
    room = {"rid": rid, "status": status, "passCount": 1, "area": 100}
    if pass_area is not None:
        room["passArea"] = pass_area
    return {"type": "room", "room": room}


class TestTheCleanedRule:

    @pytest.mark.parametrize("status", [0, 1])
    def test_a_completed_pass_counts_even_without_area(self, status):
        """0 = last pass done, 1 = a pass done with more to follow (firmware:
        CleanStatus 3, `get_remaining_sub_clean_zone_passes`). Either way
        the robot drove and cleaned the room."""
        assert room_event_was_cleaned({"rid": "1", "status": status}) is True

    @pytest.mark.parametrize("status", [3, 4, 5, 6])
    def test_any_other_status_counts_with_cleaned_floor(self, status):
        """@Thonno's Kitchen: the app showed it cleaned. 5 and 6 are rooms
        still open when the mission ended, 4 a robot picked up — cleaned as
        far as they got."""
        assert room_event_was_cleaned({"rid": "1", "status": status, "passArea": 58}) is True

    @pytest.mark.parametrize("status", [3, 4, 5, 6])
    def test_any_other_status_without_cleaned_floor_does_not(self, status):
        """No area means the firmware had no coverage data for the room —
        it was never driven. What keeps a skipped room out, and a room
        force-closed at mission end without having been reached.

        6 is here although it stays in ROOM_EVENT_DONE_STATUSES: the end
        gate asks whether the ROOM IS DONE, history asks whether FLOOR WAS
        CLEANED. A 6 without area can be the first and not the second."""
        assert room_event_was_cleaned({"rid": "1", "status": status}) is False
        assert room_event_was_cleaned({"rid": "1", "status": status, "passArea": 0}) is False

    def test_an_event_without_status_counts_by_its_area(self):
        """`status` is optional in the firmware schema."""
        assert room_event_was_cleaned({"rid": "1", "passArea": 12}) is True
        assert room_event_was_cleaned({"rid": "1"}) is False

    def test_nonsense_is_not_a_clean(self):
        assert room_event_was_cleaned(None) is False
        assert room_event_was_cleaned({"rid": "1", "passArea": True}) is False
        assert room_event_was_cleaned({"rid": "1", "passArea": "58"}) is False


class TestStuckRecoveryRule:
    """mission_rules.recovered_after_stuck(): the one rule for "did the robot work
    on after being stuck?", at mission end and when the cloud's record
    arrives later (4.4.0)."""

    STUCK = 1_000.0

    @staticmethod
    def _room(status, ets):
        return {"type": "room", "ts": ets - 60, "ets": ets, "room": {"rid": "1", "status": status}}

    @pytest.mark.parametrize("status", [0, 1])
    def test_a_pass_finished_after_the_stuck(self, status):
        from custom_components.roomba_plus.mission_rules import recovered_after_stuck

        assert recovered_after_stuck([self._room(status, 1_100)], self.STUCK) is True

    @pytest.mark.parametrize("status", [5, 6])
    def test_a_room_closed_at_mission_end_does_not_count(self, status):
        from custom_components.roomba_plus.mission_rules import recovered_after_stuck

        assert recovered_after_stuck([self._room(status, 1_100)], self.STUCK) is False

    def test_a_pass_before_the_stuck_does_not_count(self):
        from custom_components.roomba_plus.mission_rules import recovered_after_stuck

        assert recovered_after_stuck([self._room(0, 900)], self.STUCK) is False

    def test_driving_home_after_the_stuck(self):
        from custom_components.roomba_plus.mission_rules import recovered_after_stuck

        home = {"type": "travel", "ts": 1_200, "travel": {"dest": "dock"}}
        assert recovered_after_stuck([home], self.STUCK) is True
        assert recovered_after_stuck([{**home, "ts": 900}], self.STUCK) is False

    def test_no_stuck_time_or_no_events_is_no(self):
        from custom_components.roomba_plus.mission_rules import recovered_after_stuck

        home = [{"type": "travel", "ts": 1_200, "travel": {"dest": "dock"}}]
        for stuck in (None, 0, "x"):
            assert recovered_after_stuck(home, stuck) is False
        assert recovered_after_stuck(None, self.STUCK) is False

    def test_both_deciders_use_it(self):
        import inspect

        from custom_components.roomba_plus import callbacks

        assert "recovered_after_stuck(" in inspect.getsource(
            callbacks._mission_recovered_after_stuck
        )
        assert "recovered_after_stuck(" in inspect.getsource(
            MissionStore._merge_cloud_fields
        )


class TestARoomOnlyReachedIntoIsNotCleaned:
    """4.2.15, @FJSoninC's second closed-door test (door verified shut):
    the cloud reported the bathroom as finished with 4 of 106 sq ft,
    the doorway strip, and room history counted it as cleaned."""

    OFFICE = {"rid": "6", "status": 0, "area": 160, "passArea": 97}
    BATHROOM = {"rid": "3", "status": 0, "area": 106, "passArea": 4}

    def test_the_doorway_strip_is_not_a_cleaned_room(self):
        from custom_components.roomba_plus.mission_rules import room_event_was_cleaned

        assert room_event_was_cleaned(self.BATHROOM) is False

    def test_the_office_still_is(self):
        from custom_components.roomba_plus.mission_rules import room_event_was_cleaned

        assert room_event_was_cleaned(self.OFFICE) is True

    def test_the_line_itself_counts(self):
        from custom_components.roomba_plus.const import MIN_CLEANED_ROOM_SHARE
        from custom_components.roomba_plus.mission_rules import room_event_was_cleaned

        assert room_event_was_cleaned({"status": 0, "area": 100, "passArea": 100 * MIN_CLEANED_ROOM_SHARE})

    def test_the_union_of_passes_is_the_covered_floor(self):
        """totalArea exists only from the second pass on; it wins then."""
        from custom_components.roomba_plus.mission_rules import room_event_covered_share

        assert room_event_covered_share({"area": 100, "passArea": 5, "totalArea": 60}) == 0.6

    def test_without_area_figures_the_status_decides_as_before(self):
        from custom_components.roomba_plus.mission_rules import (
            room_event_covered_share,
            room_event_was_cleaned,
        )

        assert room_event_covered_share({"status": 0}) is None
        assert room_event_was_cleaned({"status": 0}) is True
        assert room_event_was_cleaned({"status": 5, "passArea": 3}) is True   # no room size known

    def test_nonsense_figures_are_no_share(self):
        from custom_components.roomba_plus.mission_rules import room_event_covered_share

        assert room_event_covered_share({"area": 0, "passArea": 4}) is None
        assert room_event_covered_share({"area": True, "passArea": 4}) is None
        assert room_event_covered_share({"area": 100, "passArea": "4"}) is None
        assert room_event_covered_share(None) is None

    def test_room_history_and_the_stored_list_leave_it_out(self):

        rec = record_of({
            "id": "m_1", "ended_at": "2026-09-26T08:00:00+00:00",
            "last_cleaned_rooms": ["Bathroom", "Office"],
            "timeline": {"finEvents": [
                {"type": "room", "room": self.OFFICE},
                {"type": "room", "room": self.BATHROOM},
            ]},
        })
        store = MissionStore()
        store._records = [rec]
        names = {"6": "Office", "3": "Bathroom"}
        assert store.store_rooms_from_timelines(names) == 1
        assert rec.last_cleaned_rooms == ["Office"]
        assert set(store.room_cleaning_history(names)) == {"Office"}

    def test_a_mission_to_the_closed_room_alone_cleaned_nothing(self):
        """Review: with only the closed room in the timeline, nothing
        counted -- and the tracker's "Bathroom" came back as the answer.
        Room events present means the cloud's answer stands, even empty."""

        rec = record_of({
            "id": "m_2", "ended_at": "2026-09-26T09:00:00+00:00",
            "last_cleaned_rooms": ["Bathroom"],
            "timeline": {"finEvents": [{"type": "room", "room": self.BATHROOM}]},
        })
        store = MissionStore()
        store._records = [rec]
        names = {"3": "Bathroom"}
        assert store.store_rooms_from_timelines(names) == 1
        assert rec.last_cleaned_rooms == []
        assert store.room_cleaning_history(names) == {}
        assert store.latest_cleaned_rooms(names) == []

    def test_a_whole_home_mission_keeps_the_tracked_rooms(self):

        rec = record_of({
            "id": "m_3", "ended_at": "2026-09-26T10:00:00+00:00",
            "last_cleaned_rooms": ["Office"],
            "timeline": {"finEvents": [{"type": "evac"}]},
        })
        store = MissionStore()
        store._records = [rec]
        assert store.store_rooms_from_timelines({"6": "Office"}) == 0
        assert rec.last_cleaned_rooms == ["Office"]


class TestMissionCommandRegions:
    """4.3.4, @Hardy-196: a run started with the robot's CLEAN button was
    recorded as his zone "Couch", the zone command Roomba+ had sent before
    it. A mission started at the robot takes no regions from lastCommand."""

    _COUCH = {"command": "start", "initiator": "localApp", "time": 100,
              "regions": [{"region_id": "21", "type": "zid"}]}

    def test_a_button_start_takes_none(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        assert mission_command_regions({"initiator": "manual"}, self._COUCH) == []
        assert mission_command_regions({"initiator": "dockBtn"}, self._COUCH) == []

    def test_every_other_start_reads_them_as_before(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        for initiator in ("localApp", "rmtApp", "schedule", "cloud", None):
            assert mission_command_regions(
                {"initiator": initiator}, self._COUCH
            ) == self._COUCH["regions"], initiator

    def test_junk_is_no_regions(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        assert mission_command_regions(None, None) == []
        assert mission_command_regions("x", {"regions": "x"}) == []
        assert mission_command_regions({}, {"regions": None}) == []

    def test_the_list_is_a_copy(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        regions = mission_command_regions({}, self._COUCH)
        regions.append("x")
        assert len(self._COUCH["regions"]) == 1


class TestMissionScope:
    """4.3.4: a mission without rooms is the whole home, said as such."""

    def test_a_robot_that_cannot_target_rooms_cleans_the_whole_home(self):
        from custom_components.roomba_plus.mission_rules import mission_scope

        assert mission_scope(False, {}, {"regions": [{"region_id": "1"}]}) == "whole_home"

    def test_regions_in_the_command_are_rooms(self):
        from custom_components.roomba_plus.mission_rules import mission_scope

        assert mission_scope(True, {"initiator": "localApp"}, {"regions": [{"rid": "1"}]}) == "rooms"
        assert mission_scope(True, {"cmd": {"regions": [{"rid": "1"}]}}, {}) == "rooms"

    def test_no_regions_or_a_button_start_is_the_whole_home(self):
        from custom_components.roomba_plus.mission_rules import mission_scope

        assert mission_scope(True, {"initiator": "localApp"}, {"regions": []}) == "whole_home"
        assert mission_scope(True, {"initiator": "manual"}, {"regions": [{"rid": "1"}]}) == "whole_home"
        assert mission_scope(True, None, None) == "whole_home"


class TestAPauseResumeOrSkipKeepsTheMissionsRooms:
    """4.3.5: an S9+ sent `skip` during a two-room mission. The robot
    reported `skip` as its last command, which names no rooms, and the
    planned rooms and destination were gone for the rest of the mission.
    The command that started the mission still describes it."""

    _START = {"command": "start", "initiator": "localApp",
              "regions": [{"region_id": "3", "type": "rid"},
                          {"region_id": "7", "type": "rid"}]}

    def test_after_a_skip_pause_or_resume_the_start_is_read(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        for command in ("skip", "pause", "resume"):
            last = {"command": command, "initiator": "localApp"}
            assert mission_command_regions(
                {"initiator": "localApp"}, last, self._START
            ) == self._START["regions"], command

    def test_without_the_start_the_last_command_is_read_as_it_is(self):
        """Home Assistant restarted since the start: nothing to fall back on."""
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        assert mission_command_regions(
            {"initiator": "localApp"}, {"command": "skip"}, None
        ) == []

    def test_a_new_start_is_never_replaced_by_the_one_before(self):
        """A whole-home start after a room mission takes no rooms: only
        commands given inside a mission are passed over."""
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        for command in ("start", "clean", "dock", "stop", None):
            assert mission_command_regions(
                {"initiator": "schedule"}, {"command": command}, self._START
            ) == [], command

    def test_a_button_start_still_takes_no_rooms(self):
        from custom_components.roomba_plus.mission_rules import mission_command_regions

        assert mission_command_regions(
            {"initiator": "manual"}, {"command": "skip"}, self._START
        ) == []

    def test_the_scope_stays_rooms(self):
        from custom_components.roomba_plus.mission_rules import mission_scope

        assert mission_scope(
            True, {"initiator": "localApp"}, {"command": "skip"}, self._START
        ) == "rooms"

    def test_every_caller_passes_the_held_command(self):
        """One caller without it is one place where a skip loses the
        rooms again."""

        import custom_components.roomba_plus as pkg

        wanted = {"mission_command_regions": 3, "mission_scope": 4}
        short: list[str] = []
        for path in sorted(Path(pkg.__file__).parent.glob("*.py")):
            if path.name == "const.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name in wanted and len(node.args) + len(node.keywords) < wanted[name]:
                    short.append(f"{path.name}:{node.lineno} {name}")
        assert short == []


class TestPrimeStartRefusal:
    """4.4.2: a Prime mission start is refused only for what the active
    fault rules out; the app refuses any start while one is active."""

    @staticmethod
    def _status(error=0, cond=()):
        from types import SimpleNamespace

        return SimpleNamespace(error=error, cond_not_ready=list(cond))

    @pytest.mark.parametrize(("fault", "modes", "refused"), [
        (290, [4], True),        # plate missing: no mopping
        (290, [2], False),       # ... but vacuuming
        (234, [6], True),        # no cloth: nothing with mopping
        (287, [2], True),        # plate fitted: no vacuuming
        (287, [4], False),
        (286, [None], True),     # off the floor: nothing
        (290, [None], False),    # a start naming no mode, something possible
        (0, [4], False),         # no fault
        (46, [4], False),        # a fault this does not know
    ])
    def test_only_what_the_fault_rules_out(self, fault, modes, refused):
        from custom_components.roomba_plus.mission_rules import prime_start_refusal

        assert bool(prime_start_refusal(self._status(error=fault), modes)) is refused

    def test_a_readiness_refusal_counts_too(self):
        from custom_components.roomba_plus.mission_rules import prime_start_refusal

        assert prime_start_refusal(self._status(cond=["290"]), [4]) == [290]
        assert prime_start_refusal(None, [4]) == []


class TestTheCloudsOutcome:
    """mission_rules.classify_mission_result(): one rule for the cloud
    coordinator, the archive and the store."""

    @pytest.mark.parametrize(("record", "result"), [
        ({"done": "done"}, "completed"),
        ({"done": "done", "done_raw": "done"}, "completed"),
        # An error code on a completed mission is irrelevant.
        ({"done": "done", "pauseId": 17}, "completed"),
        ({"done": "ok"}, "completed"),
        ({"done": "cncl", "done_raw": "usrEnd", "pauseId": 0}, "cancelled_by_user"),
        ({"done_raw": "usrEnd"}, "cancelled_by_user"),
        # Where the two copies disagreed (#352). In no recording.
        ({"done": "ok", "done_raw": "usrEnd"}, "cancelled_by_user"),
        ({"done": "cncl"}, "cancelled"),
        ({"done": "cncl", "done_raw": "cncl"}, "cancelled"),
        ({"done": "cncl", "done_raw": ""}, "cancelled"),
        ({"done": "full"}, "cancelled"),
        ({"done": "bat"}, "error_battery"),
        ({"done": "stuck", "pauseId": 17}, "error_17"),
        ({"done": "stuck"}, "stuck"),
        ({"done": "stuck", "pauseId": 0}, "stuck"),
        ({"done": "stuck", "pauseId": None}, "stuck"),
        ({"done": "schErr", "pauseId": 4}, "error_4"),
        ({"done": "schErr", "pauseId": 0}, "cancelled"),
        ({"done": "inc", "pauseId": 9}, "error_9"),
        ({"done": "inc"}, "cancelled"),
        ({}, "unknown"),
        ({"done": None}, "unknown"),
        ({"done": "newValue"}, "unknown"),
    ])
    def test_results(self, record, result):
        assert classify_mission_result(record) == result

    def test_error_code_has_a_text(self):
        """Every error_{code} result should have a text for a Classic
        robot (the Classic cloud's history; 4.5.0: the Classic app's)."""
        from custom_components.roomba_plus.const import get_localized_error_entry
        for code in (1, 2, 4, 5, 6, 9, 17, 18, 32, 36, 42, 224):
            assert classify_mission_result({"done": "stuck", "pauseId": code}) == f"error_{code}"
            assert get_localized_error_entry(code, "en", prime=False).get("label"), code


class TestVisitEnd:
    """When a visit to a room or zone is over, for every reader (4.9.3)."""

    @pytest.mark.parametrize(("own_end", "boundaries", "mission_end", "end"), [
        (154, [], 191, 154),          # stopped in the room, which it closed
        (900, [700], 900, 700),       # the mission's end on every event
        (359, [363], 900, 359),       # finds its position before it drives on
        (100, [315], 900, 315),       # closed in the second it began
        (None, [100, 315], 900, 315),  # the drive into the room
        (None, [], 900, 900),
        ("154", [], None, None),
        (float("inf"), [], None, None),
        (None, [], 50, None),
    ])
    def test_the_earliest_that_comes_after_the_start(self, own_end, boundaries, mission_end, end):
        assert visit_end(100, own_end, boundaries, mission_end) == end

    @given(
        events=st.lists(st.fixed_dictionaries({
            "type": st.sampled_from(["room", "zone", "travel", "charge", "evac", "pause", "disc"]),
            "ts": st.none() | st.integers(0, 500),
        })),
        start=st.integers(0, 500),
        own_end=st.none() | st.booleans() | st.text(max_size=3) | st.floats() | st.integers(0, 600),
        mission_end=st.none() | st.integers(0, 600),
    )
    def test_a_visit_lasts_and_never_reaches_past_the_next(self, events, start, own_end, mission_end):
        end = visit_end(start, own_end, visit_boundaries(events), mission_end)
        later = [
            ev["ts"] for ev in events
            if ev["type"] not in ("pause", "disc") and ev["ts"] is not None and ev["ts"] > start
        ]
        if end is None:
            assert not later
        else:
            assert end > start
            assert all(end <= ts for ts in later)
