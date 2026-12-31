"""robot_map.py: the maps of a robot, as the cloud and the robot itself describe them."""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.robot_map import (
    CloudMap,
    MapRegion,
    PrimeMap,
    cloud_map_of,
    cloud_maps,
    newest_map,
    prime_maps,
    robot_maps,
    user_map_versions,
    version_report,
)


def _record(map_id="map1", **details):
    current = {"pmap_id": map_id, **details.pop("current", {})}
    return {"active_pmapv_details": {"active_pmapv": current, **details}}


class TestReading:
    def test_the_rooms_and_zones_with_the_id_the_account_uses(self):
        cloud_map = CloudMap.read(_record(
            map_header={"name": "Upstairs", "learning_percentage": "87"},
            regions=[{"region_id": "1", "name": "Hall", "region_type": "hallway"}, {"id": 2}, "junk"],
            zones=[{"zone_id": "3", "id": "x", "name": "Rug"}, {"region_id": "4"}],
        ))
        assert (cloud_map.id, cloud_map.name, cloud_map.learned_percent) == ("map1", "Upstairs", 87)
        assert [(r.id, r.name, r.kind) for r in cloud_map.regions] == [
            ("1", "Hall", "hallway"), ("2", "", "default")]
        assert [z.id for z in cloud_map.zones] == ["3", "4"]

    def test_a_room_knows_its_map_and_the_times_the_cloud_is_sure_of(self):
        def estimate(seconds, two_pass, confidence="GOOD_CONFIDENCE"):
            return {"unit": "seconds", "estimate": seconds, "confidence": confidence,
                    "params": {"noAutoPasses": True, "twoPass": two_pass}}

        rooms = CloudMap.read(_record(regions=[
            {"id": "1", "time_estimates": [estimate(2639, True), estimate(1319, False)]},
            {"id": "2", "time_estimates": [estimate(2639, True), estimate(999, False, "LOW_CONFIDENCE")]},
            {"id": "3", "time_estimates": []},
            {"id": "4", "time_estimates": "junk"},
        ])).regions
        assert {room.map_id for room in rooms} == {"map1"}
        assert [(room.one_pass_sec, room.two_pass_sec) for room in rooms] == [
            (1319, 2639), (None, 2639), (None, None), (None, None)]

    def test_a_version_the_user_made_is_known_as_such(self):
        assert CloudMap.read(_record(current={"pmapv_id": "v", "creator": "user"})).made_by_user
        assert CloudMap.read(_record(current={"pmapv_id": "v", "last_user_pmapv_id": "v"})).made_by_user
        assert not CloudMap.read(_record(current={"pmapv_id": "v", "creator": "cloud"})).made_by_user
        assert not CloudMap.read(_record()).made_by_user

    def test_each_map_once_and_none_without_an_id(self):
        data = {"pmaps": [_record("a"), None, {}, _record("b"), _record("a")]}
        assert [cloud_map.id for cloud_map in cloud_maps(data)] == ["a", "b"]
        assert cloud_maps(None) == cloud_maps({"pmaps": None}) == []

    def test_the_newest_is_the_one_changed_last(self):
        old, new = (CloudMap(id=i, changed=v) for i, v in (("old", "260101"), ("new", "260601")))
        assert newest_map([old, new, CloudMap(id="undated")]) is new
        assert newest_map([CloudMap(id="undated")]) is None

    @given(st.recursive(
        st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=3),
        lambda inner: st.lists(inner, max_size=3) | st.dictionaries(
            st.sampled_from([
                "active_pmapv_details", "active_pmapv", "map_header", "regions", "zones", "pmap_id",
                "pmapv_id", "active_pmapv_id", "user_pmapv_id", "robot_pmapv_id", "last_user_pmapv_id",
                "creator", "name", "learning_percentage", "region_id", "zone_id", "id", "time_estimates",
                "params", "estimate", "confidence",
            ]), inner, max_size=5),
        max_leaves=20,
    ))
    def test_whatever_the_cloud_sends_is_read(self, raw):
        cloud_map = CloudMap.read(raw)
        assert isinstance(cloud_map.id, str)
        assert all(isinstance(region, MapRegion) for region in cloud_map.regions + cloud_map.zones)
        assert cloud_map.made_by_user <= (cloud_map.version is not None)


class TestTheRobotsOwnLists:
    def test_a_classic_robot_names_a_map_by_its_key(self):
        assert robot_maps({"pmaps": [{"a": "v1"}, {}, "junk", {"b": None}]}) == {"a": "v1", "b": ""}
        assert robot_maps(None) == robot_maps({"pmaps": None}) == {}

    def test_a_prime_robot_and_its_cloud_write_the_version_differently(self):
        listed = prime_maps({"p2maps": [
            {"p2map_id": "a", "p2mapv_id": "v1"}, {"p2map_id": "b", "active_p2mapv_id": "v2"},
            {"p2map_id": "c", "last_p2mapv_ts": "v3"}, "junk",
        ]})
        assert listed == [
            PrimeMap(id="a", version="v1"), PrimeMap(id="b", active_version="v2"),
            PrimeMap(id="c", active_version="v3"),
        ]

    def test_no_list_is_not_an_empty_one(self):
        assert prime_maps({}) is None
        assert prime_maps({"p2maps": []}) == []


class TestTheCommittedVersionIsTheActiveOne:
    """#183. A room command must carry the version of the map the robot
    localises against. The cloud record holds several: the active one
    (`active_pmapv.pmapv_id`, and the root `active_pmapv_id`) and the last
    one the user made (`last_user_pmapv_id`).

    The order read was "Variant A, B, C" -- `active_pmapv.active_pmapv_id`,
    a key no record we hold contains, then `last_user_pmapv_id`. So the
    intended "active first" fell through to the last user version every
    time, and when the two differed the robot got a version it could not
    localise against: error 224, never left the dock, on every room clean.
    """

    _MAP = "ejhUEjqiTK2h2KedgFwzqQ"

    def _record(self, **pmapv):
        return {"active_pmapv_details": {"active_pmapv": {"pmap_id": self._MAP, **pmapv}}}

    def test_the_active_version_wins_over_the_last_user_version(self):
        record = self._record(pmapv_id="250610T143229", last_user_pmapv_id="260913T011853")
        assert CloudMap.read(record).version == "250610T143229"

    def test_the_root_active_version_also_wins_over_the_last_user_version(self):
        record = self._record(last_user_pmapv_id="260913T011853")
        record["active_pmapv_id"] = "250610T143229"
        assert CloudMap.read(record).version == "250610T143229"

    def test_the_last_user_version_is_the_last_resort(self):
        """Every record the field has shown carries it, so it must still
        answer where nothing else does."""
        assert CloudMap.read(self._record(last_user_pmapv_id="v")).version == "v"
        assert CloudMap.read(self._record()).version is None
        assert CloudMap.read({"active_pmapv_details": None}).version is None
        assert CloudMap.read(
            {"active_pmapv_details": {"active_pmapv": "junk"}, "active_pmapv_id": "r"}
        ).version == "r"

    def test_the_real_i3_record_is_unchanged(self):
        """Where the fields agree -- every record held before #183 --
        nothing changes."""
        import json

        from pathlib import Path

        fixture = Path(__file__).parent / "fixtures" / "irobot_pmaps_i3plus.json"
        (record,) = json.loads(fixture.read_text())
        pmapv = record["active_pmapv_details"]["active_pmapv"]
        assert CloudMap.read(record).version == pmapv["last_user_pmapv_id"] == "251229T165154"

    def test_any_map_is_looked_up_not_only_the_active_one(self):
        data = {"pmaps": [
            {"active_pmapv_details": {"active_pmapv": {"pmap_id": "A", "pmapv_id": "vA"}}},
            {"pmap_id": "B", "active_pmapv_id": "vB"},
            "junk",
        ]}
        assert cloud_map_of(data, "A").version == "vA"
        assert cloud_map_of(data, "B").version == "vB"
        assert cloud_map_of(data, "C") is None
        assert cloud_map_of(None, "A") is None
        assert cloud_map_of(data, None) is None

    def test_the_version_report_survives_junk(self):
        assert version_report(None) == []
        assert version_report({"pmaps": ["junk", {"active_pmapv_details": {"active_pmapv": 1}}]}) == [{
            "pmap_id": None, "state": None,
            "root": {"active_pmapv_id": None, "user_pmapv_id": None,
                     "robot_pmapv_id": None, "last_pmapv_ts": None},
            "active_pmapv": {k: None for k in (
                "pmapv_id", "active_pmapv_id", "last_user_pmapv_id",
                "last_user_ts", "proc_state", "creator", "create_time")},
            "committed_version_used": None,
            "orientation_rad": None,
        }]

    def test_the_report_carries_the_maps_turn(self):
        """4.3.2, @frnchfrgg: the app turns a Smart Map by the user's angle;
        the diagnostics now say which angles the map carries."""
        import json
        from pathlib import Path

        pmaps = json.loads(Path("tests/fixtures/irobot_pmaps_i3plus.json").read_text())
        report = version_report({"pmaps": pmaps if isinstance(pmaps, list) else [pmaps]})
        assert report[0]["orientation_rad"] == {
            "user_orientation_rad": 3.2012, "robot_orientation_rad": 3.2012,
        }


def _field_pmap(pmap_id, *, active, creator, user, last_user, robot=None):
    return {
        "pmap_id": pmap_id,
        "state": "active",
        "active_pmapv_id": active,
        "user_pmapv_id": user,
        "robot_pmapv_id": robot or active,
        "active_pmapv_details": {"active_pmapv": {
            "pmap_id": pmap_id, "pmapv_id": active, "last_user_pmapv_id": last_user,
            "proc_state": "OK_Processed", "creator": creator,
        }},
    }


class TestARobotMadeVersionIsNotSent:
    """@FJSoninC's j7+ and @ScenicSystemsLLC's two S9+: the cloud made
    the robot's own end-of-mission version the active one, and a room
    command carrying it failed with error 224 every time. The app, the
    favourites and every command that worked carried the root
    `user_pmapv_id`."""

    @pytest.mark.parametrize("record,working", [
        # @FJSoninC, j7+, one map
        (_field_pmap("j7map", active="260926T064058", creator="robot",
                     user="260925T175356", last_user="260925T175356"), "260925T175356"),
        # @ScenicSystemsLLC, Walle (S9+)
        (_field_pmap("9HqCcpz", active="260918T205534", creator="robot",
                     user="260901T160723", last_user="260901T160723"), "260901T160723"),
        # @ScenicSystemsLLC, Robby (S9+), both maps -- the first has no favourite
        (_field_pmap("4jlhiuj", active="260909T163820", creator="robot",
                     user="260816T105241", last_user="260816T105241"), "260816T105241"),
        (_field_pmap("R-xavAh", active="260106T141943", creator="robot",
                     user="251217T181058", last_user="251217T181058"), "251217T181058"),
    ], ids=["j7+", "walle", "robby_map1", "robby_map2"])
    def test_the_committed_user_version_is_used(self, record, working):
        assert CloudMap.read(record).version == working

    def test_a_user_made_active_version_is_still_first(self):
        """#183: the active version was the app's, `last_user_pmapv_id`
        an edit that never became active."""
        record = _field_pmap("p", active="250610T143229", creator="user",
                             user="250610T143229", last_user="260913T011853")
        assert CloudMap.read(record).version == "250610T143229"

    def test_a_record_without_creator_keeps_the_4_2_13_answer(self):
        record = _field_pmap("p", active="250610T143229", creator=None,
                             user=None, last_user="260913T011853")
        del record["active_pmapv_details"]["active_pmapv"]["creator"]
        assert CloudMap.read(record).version == "250610T143229"

    def test_the_clouds_processing_of_the_robots_upload_is_not_used(self):
        """4.5.0, @pk-1966 (i7+): the active version after a mission was
        the cloud's processing of the robot's upload -- `creator: "cloud"`,
        the same id as the root `robot_pmapv_id` -- and its map had no
        rooms. His rooms, his schedule and the room commands are on the
        user version."""
        record = _field_pmap("DJkG17m", active="261022T082426", creator="cloud",
                             user="261006T122751", last_user="261006T122751")
        assert CloudMap.read(record).version == "261006T122751"

    def test_a_cloud_version_that_is_not_the_robots_upload_stays_first(self):
        record = _field_pmap("p", active="261022T082426", creator="cloud",
                             user="261006T122751", last_user="261006T122751",
                             robot="261021T191500")
        assert CloudMap.read(record).version == "261022T082426"

    def test_with_nothing_else_the_robots_version_is_sent_rather_than_none(self):
        record = _field_pmap("p", active="260918T205534", creator="robot",
                             user=None, last_user=None)
        assert CloudMap.read(record).version == "260918T205534"


class TestUserMapVersions:
    """The version the USER made last (#286): the retrain events follow it."""

    def test_the_record_s_own_else_the_one_the_active_version_names(self):
        """Never the active version itself: after a mission it is the
        robot's (`creator: robot`), and each would read as a changed map."""
        def _pmap(pmap_id, **root):
            return {"pmap_id": pmap_id, **root, "active_pmapv_details": {"active_pmapv": {
                "pmap_id": pmap_id, "pmapv_id": "260106T090000", "creator": "robot",
                "last_user_pmapv_id": "251229T165154",
            }}}

        only_robot = _pmap("robot-only")
        del only_robot["active_pmapv_details"]["active_pmapv"]["last_user_pmapv_id"]
        assert user_map_versions({"pmaps": [
            None, only_robot, _pmap("root", user_pmapv_id="260106T100000"), _pmap("nested"),
        ]}) == {"root": "260106T100000", "nested": "251229T165154"}

    @pytest.mark.parametrize("data", [None, {}, {"pmaps": None}])
    def test_no_cloud_data_is_no_version(self, data):
        assert user_map_versions(data) == {}
