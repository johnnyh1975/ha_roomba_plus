"""What a mission was asked to clean (mission_request.py)."""
from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.roomba_plus.mission_request import (
    hold_command,
    note_next_command,
    note_start_command,
    requested_room_names,
    requested_scope,
)
from custom_components.roomba_plus.robot_command import RobotCommand
from custom_components.roomba_plus.models import MapCapability
from tests.clients import classic_client
from tests.conftest import entry_mock
from tests.robot_maps import rooms_of


def _set_master_state(entry, **top_level_keys) -> None:
    """Configure entry.runtime_data.roomba.master_state with real dict
    values for the given top-level keys (e.g. bbrun=..., lastCommand=...),
    as if a PRIOR message had already populated the merged robot state."""
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.roomba.master_state = {
        "state": {"reported": dict(top_level_keys)}
    }


class TestCaptureZoneNamesSurvivesPartialStartMessage:
    """requested_room_names() must not return [] for a room-selected
    mission just because lastCommand was absent from the exact message
    that triggered mission-start detection (Thonno's zones=[] log line)."""

    def test_zones_resolved_from_master_state_when_absent_from_message(self):
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.regions = rooms_of([
            {"id": "1", "name": "Kitchen"},
            {"id": "2", "name": "Hallway"},
        ])
        _set_master_state(
            entry,
            lastCommand={"regions": [{"region_id": "1"}, {"region_id": "2"}]},
        )
        reported = {"cleanMissionStatus": {"phase": "run"}}  # no lastCommand here

        zones = requested_room_names(entry, reported)
        assert zones == ["Kitchen", "Hallway"]

    def test_uses_message_lastcommand_when_present(self):
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.regions = rooms_of([{"id": "1", "name": "Kitchen"}])
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"lastCommand": {"regions": [{"region_id": "999"}]}}}
        }
        reported = {
            "cleanMissionStatus": {"phase": "run"},
            "lastCommand": {"regions": [{"region_id": "1"}]},
        }
        assert requested_room_names(entry, reported) == ["Kitchen"]

    def test_a_zone_and_a_second_maps_room_keep_their_names(self):
        """4.5.0: the mission is named by the command's map and each
        region's type -- zone 21 is not room 21, and room 1 of the map
        the command named is not room 1 of the active one."""
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.mission_command = None
        cc = entry.runtime_data.cloud_coordinator = MagicMock()
        cc.active_pmap_id = "MAP_A"
        cc.region_names_by_type = {
            "MAP_A": {"rid": {"21": "Kitchen", "1": "Primary Bathroom"}, "zid": {"21": "Couch"}},
            "MAP_B": {"rid": {"1": "Master Bedroom"}, "zid": {}},
        }
        reported = {"cleanMissionStatus": {"phase": "run"}, "lastCommand": {
            "command": "start", "pmap_id": "MAP_A",
            "regions": [{"region_id": "21", "type": "zid"}]}}
        assert requested_room_names(entry, reported) == ["Couch"]

        reported["lastCommand"] = {"command": "start", "pmap_id": "MAP_B",
                                   "regions": [{"region_id": "1", "type": "rid"}]}
        assert requested_room_names(entry, reported) == ["Master Bedroom"]

    def test_ephemeral_returns_confirmed_room_seg_store_names(self):
        """ROOM-SEG Stage 6 — EPHEMERAL branch now reads RoomSegStore,
        not the deleted ZoneStore."""
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {
            "room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True),
            "room_2": SegRoom(id="room_2", name="", confirmed=False),
        }
        entry = entry_mock()
        entry.runtime_data.room_seg_store = rss
        reported = {"cleanMissionStatus": {"phase": "run"}}

        assert requested_room_names(entry, reported) == ["Kitchen"]


class TestEphemeralZoneNamesHiddenAndShared:
    """A tester's 980: area 7 lies outside the house (a mission that started
    off the dock), and his kitchen is four areas. A hidden area is not a
    cleaned room, and four areas named "Kitchen" are one."""

    def _entry(self, rooms):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        for rid, name, hidden in rooms:
            rss.rooms[rid] = SegRoom(id=rid, name=name, confirmed=True, hidden=hidden)
        entry = entry_mock()
        entry.runtime_data.room_seg_store = rss
        return entry

    def test_a_hidden_area_is_not_recorded(self):
        entry = self._entry([("room_1", "Dining", False), ("room_7", "Nowhere", True)])
        assert requested_room_names(entry, {}) == ["Dining"]

    def test_areas_sharing_a_name_are_one_room(self):
        entry = self._entry([
            ("room_9", "Kitchen", False), ("room_3", "Dining", False),
            ("room_2", "Kitchen", False), ("room_5", "Kitchen", False),
        ])
        assert requested_room_names(entry, {}) == ["Kitchen", "Dining"]


class TestAButtonStartNamesNoZones:
    """4.3.4, @Hardy-196: a 44-minute run from the robot's CLEAN button was
    recorded with zones ["Couch"], the zone command Roomba+ had sent before.
    The mission said who started it: initiator "manual"."""

    def _entry(self):
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.regions = rooms_of([{"id": "21", "name": "Couch"}])
        _set_master_state(
            entry,
            lastCommand={"command": "start", "initiator": "localApp",
                         "regions": [{"region_id": "21", "type": "zid"}]},
        )
        return entry

    def test_a_button_start_takes_no_names(self):
        reported = {"cleanMissionStatus": {"phase": "run", "initiator": "manual"}}
        assert requested_room_names(self._entry(), reported) == []

    def test_a_start_from_home_assistant_still_does(self):
        reported = {"cleanMissionStatus": {"phase": "run", "initiator": "localApp"}}
        assert requested_room_names(self._entry(), reported) == ["Couch"]

    def test_the_initiator_from_the_cached_state_counts_too(self):
        """A delta without cleanMissionStatus.initiator reads the cached one."""
        entry = self._entry()
        state = entry.runtime_data.roomba.master_state["state"]["reported"]
        state["cleanMissionStatus"] = {"phase": "run", "initiator": "manual"}
        assert requested_room_names(entry, {"lastCommand": state["lastCommand"]}) == []


class TestRoomsOrTheWholeHome:
    """What a mission starting now was asked to clean (4.3.4)."""

    def _entry(self, initiator, regions):
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        _set_master_state(
            entry,
            cleanMissionStatus={"phase": "run", "initiator": initiator},
            lastCommand={"regions": regions},
        )
        return entry

    def test_a_room_mission(self):
        assert requested_scope(self._entry("localApp", [{"region_id": "1"}]), {}) == "rooms"

    def test_a_button_start(self):
        assert requested_scope(self._entry("manual", [{"region_id": "1"}]), {}) == "whole_home"

    def test_a_900_series_always_cleans_the_whole_home(self):
        entry = self._entry("localApp", [{"region_id": "1"}])
        entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        assert requested_scope(entry, {}) == "whole_home"


class TestTheMissionsOwnCommandIsHeld:
    """4.3.5: an S9+ reported `skip` as its last command mid-mission, and
    the mission's rooms were read from it: none. The last command that
    was not a pause, resume or skip is kept beside it."""

    _START = {"command": "start", "initiator": "localApp",
              "regions": [{"region_id": "21", "type": "rid"}]}

    def test_a_start_is_held_and_a_skip_is_not(self):
        entry = entry_mock()
        entry.runtime_data.mission_command = None
        hold_command(entry, RobotCommand.read(self._START))
        for command in ("skip", "pause", "resume"):
            hold_command(entry, RobotCommand.read({"command": command, "initiator": "localApp"}))
        assert entry.runtime_data.mission_command == RobotCommand.read(self._START)

        hold_command(entry, RobotCommand.read({"command": "start", "initiator": "schedule"}))
        assert entry.runtime_data.mission_command.initiator == "schedule"

    def test_the_rooms_named_at_the_end_survive_a_skip(self):
        entry = entry_mock()
        entry.runtime_data.room_seg_store = None
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.regions = rooms_of([{"id": "21", "name": "Foyer"}])
        entry.runtime_data.mission_command = RobotCommand.read(self._START)
        _set_master_state(entry, lastCommand={"command": "skip", "initiator": "localApp"})
        reported = {"cleanMissionStatus": {"phase": "run", "initiator": "localApp"}}
        assert requested_room_names(entry, reported) == ["Foyer"]


class TestWhichCommandAStartingMissionFound:
    """4.3.4: whether a robot reports the running mission before its new
    last command is unknown; each start keeps what it found, and the
    next command reported after it."""

    def _entry(self):
        from collections import deque

        entry = entry_mock()
        entry.runtime_data.mission_start_commands = deque(maxlen=10)
        _set_master_state(
            entry,
            cleanMissionStatus={"phase": "run", "cycle": "clean", "initiator": "manual",
                                "mssnStrtTm": 1_000_300, "nMssn": 963},
            lastCommand={"command": "start", "initiator": "localApp", "time": 1_000_000,
                         "regions": [{"region_id": "21", "type": "zid"}]},
        )
        return entry

    def test_the_start_keeps_what_it_found(self):
        entry = self._entry()
        # The robot sends cleanMissionStatus whole; lastCommand stays cached.
        full = entry.runtime_data.roomba.master_state["state"]["reported"]["cleanMissionStatus"]
        note_start_command(entry, {"cleanMissionStatus": dict(full)}, "whole_home")
        (entry_,) = entry.runtime_data.mission_start_commands
        assert entry_["mission"]["initiator"] == "manual"
        assert entry_["last_command"] == {
            "command": "start", "initiator": "localApp", "time": 1_000_000,
            "regions": 1, "region_types": ["zid"],
        }
        assert entry_["command_age_sec"] == 300
        assert entry_["in_this_message"] is False
        assert entry_["scope"] == "whole_home"
        # Not the clock: "at" holds the time of day, and 17:21 has a 21.
        without_clock = {k: v for k, v in entry_.items() if k != "at"}
        assert "21" not in str(without_clock), "counts, not region ids"

    def test_the_next_command_is_kept_once(self):
        entry = self._entry()
        note_start_command(entry, {}, "whole_home")
        same = RobotCommand.read({"command": "start", "initiator": "localApp", "time": 1_000_000,
                                  "regions": [{"region_id": "21", "type": "zid"}]})
        note_next_command(entry, same)
        assert entry.runtime_data.mission_start_commands[-1]["next_command"] is None

        note_next_command(entry, RobotCommand(command="clean", initiator="manual", time=1_000_301))
        note_next_command(entry, RobotCommand(command="dock", initiator="manual", time=1_002_000))
        nxt = entry.runtime_data.mission_start_commands[-1]["next_command"]
        assert (nxt["command"], nxt["initiator"], nxt["regions"]) == ("clean", "manual", 0)
        assert isinstance(nxt["seconds_after_start"], int)
