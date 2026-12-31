"""A command of the robot, read the same way wherever it is kept."""

from __future__ import annotations

from types import SimpleNamespace

from hypothesis import given, strategies as st

from custom_components.roomba_plus.robot_command import (
    CleanSettings,
    Region,
    RobotCommand,
    command_with_map,
    map_in_use,
    region_ids_in,
)
from tests.runtime_data import runtime_data

_ROOMS = {
    "command": "start", "initiator": "localApp", "time": 1791645031, "ordered": 1,
    "pmap_id": "M1", "user_pmapv_id": "V7",
    "params": {"noAutoPasses": True, "twoPass": True, "team": {"team_id": "T1"}},
    "regions": [
        {"region_id": "21", "type": "rid", "region_name": "Foyer", "params": {"operatingMode": 2}},
        {"rid": "3", "type": "zid"},
        {"id": "9"},
        "5",
    ],
}


def _prime(shadow):
    data = runtime_data()
    data.prime_status_coordinator = SimpleNamespace(data={"rw-software": shadow})
    return data


class TestReading:
    def test_every_field_has_its_value(self):
        command = RobotCommand.read(_ROOMS)
        assert (command.command, command.initiator, command.time) == ("start", "localApp", 1791645031)
        assert (command.map_id, command.map_version, command.ordered) == ("M1", "V7", True)
        assert command.settings.no_auto_passes and command.settings.two_passes
        assert command.settings.team_id == "T1"
        assert command.sent == _ROOMS

    def test_a_region_is_known_by_each_of_its_three_keys_or_bare(self):
        regions = RobotCommand.read(_ROOMS).regions
        assert [(r.id, r.type, r.name) for r in regions] == [
            ("21", "rid", "Foyer"), ("3", "zid", None), ("9", None, None), ("5", None, None)]
        assert regions[0].settings.operating_mode == 2

    def test_a_prime_robot_names_its_map_otherwise(self):
        assert RobotCommand.read({"p2map_id": "P"}).map_id == "P"

    def test_the_pad_that_is_on_gives_the_wetness(self):
        assert CleanSettings.read({"padWetness": {"padPlate": 0, "reusable": 2}}).pad_wetness == 2
        assert CleanSettings.read({"padWetness": 3}).pad_wetness == 3

    def test_a_time_that_is_none_is_not_known(self):
        assert RobotCommand.read({"time": True}).time is None

    @given(st.recursive(
        st.none() | st.booleans() | st.integers() | st.text(max_size=3),
        lambda inner: st.lists(inner, max_size=3) | st.dictionaries(
            st.sampled_from([
                "command", "initiator", "time", "pmap_id", "p2map_id", "user_pmapv_id", "ordered",
                "regions", "params", "region_id", "rid", "id", "type", "region_name", "operatingMode",
                "suctionLevel", "padWetness", "padPlate", "team", "team_id",
            ]), inner, max_size=5),
        max_leaves=20,
    ))
    def test_whatever_a_robot_sends_is_read(self, raw):
        command = RobotCommand.read(raw)
        assert command.sent == (raw if isinstance(raw, dict) else {})
        assert all(isinstance(region.id, str) for region in command.regions)


class TestWhereItIsKept:
    def test_prime_keeps_it_in_a_shadow_of_its_own(self):
        last = {"command": "stoppaddry", "initiator": "rmtApp"}
        assert RobotCommand.last(_prime({"lastCommand": last})).command == "stoppaddry"
        whole = {"state": {"reported": {"lastCommand": last}}}
        assert RobotCommand.last(_prime(whole)).command == "stoppaddry"

    def test_a_robot_that_has_said_nothing(self):
        assert RobotCommand.last(runtime_data()) == RobotCommand()
        assert RobotCommand.last(_prime(None)) == RobotCommand()

    def test_rooms_come_from_the_schedules_too(self):
        state = {
            "lastCommand": {"regions": [{"region_id": "1"}, {}]},
            "cleanSchedule2": [{"cmd": {"regions": [{"rid": "2"}]}}, "junk", {"cmd": None}],
        }
        assert region_ids_in(state) == {"1", "2"}
        assert region_ids_in({"cleanSchedule2": None}) == set()


class TestTheMapInUse:
    _SCHEDULE = [{"cmd": {}}, {"cmd": {"pmap_id": "scheduled", "user_pmapv_id": "V1"}}]
    _MAPS = [{"stored": "V0"}]

    def test_the_last_command_counts_first(self):
        state = {"lastCommand": {"pmap_id": "last"}, "cleanSchedule2": self._SCHEDULE, "pmaps": self._MAPS}
        assert map_in_use(state) == "last"

    def test_then_a_schedule_and_then_the_first_map_stored(self):
        state = {"lastCommand": {}, "cleanSchedule2": self._SCHEDULE, "pmaps": self._MAPS}
        assert map_in_use(state) == "scheduled"
        assert command_with_map(state).map_version == "V1"
        assert map_in_use({"pmaps": self._MAPS}) == "stored"
        assert map_in_use({}) == ""
        assert command_with_map({"pmaps": self._MAPS}) is None


def test_a_region_without_settings_has_none_of_its_own():
    assert Region.read({"region_id": "1", "params": None}).settings == CleanSettings()
