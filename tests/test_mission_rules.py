"""Tests for mission_rules.py: the rules about the outcome, mission
scope and Prime start refusals."""

from __future__ import annotations

import pytest
from custom_components.roomba_plus.mission_store import MissionStore
import ast
from custom_components.roomba_plus.mission_rules import classify_mission_result
from pathlib import Path
from tests.mission_records import record_of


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
