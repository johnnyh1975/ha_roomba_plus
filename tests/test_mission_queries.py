"""Answers for scripts and Assist (4.6.0, B6, B8)."""
from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roomba_plus import mission_queries as mq
from custom_components.roomba_plus.models import ConnectionType
from custom_components.roomba_plus.room_times import remember
from tests.mission_records import iso, record_of, records_of
from tests.runtime_data import runtime_data
from tests.robot_maps import rooms_of

NOW = datetime.datetime(2026, 11, 13, 20, 0, tzinfo=datetime.timezone.utc)


def _data(prime=False, records=(), **extra):
    cache: dict[str, float] = {}
    for value in (600.0, 610.0, 590.0):
        remember(cache, "Kitchen", value, None)
    data = runtime_data(
        connection_type=ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH,
        prime_room_names={},
        prime_room_map_ids={},
        cloud_coordinator=None,
        mission_store=SimpleNamespace(records=records_of(list(records))),
        robot_profile_store=SimpleNamespace(
            room_estimate_cache=cache, mission_duration_mean_sec=3600,
            mission_overhead_sec=None, whole_home_mean_sec=None,
        ),
        reported={},
    )
    for key, value in extra.items():
        setattr(data, key, value)
    return data


def _entry(data):
    return SimpleNamespace(entry_id="e1", runtime_data=data)


@pytest.fixture(autouse=True)
def _no_registry(monkeypatch):
    monkeypatch.setattr(mq, "async_room_area_fields", lambda *_a, **_k: {"area_id": None, "area_name": None})
    monkeypatch.setattr(dt_util, "utcnow", lambda: NOW)


def _estimates(mapping):
    return patch(
        "custom_components.roomba_plus.sensor_rooms._compute_room_time_estimates",
        side_effect=lambda _e, rooms: [mapping.get(r) for r in rooms],
    )


class TestRooms:
    def test_classic_rooms_from_the_active_map(self):
        cloud = SimpleNamespace(regions=rooms_of([
            {"id": "1", "name": "Kitchen", "pmap_id": "P1", "region_type": "kitchen"},
            {"id": "2", "name": "", "pmap_id": "P1"},
        ]))
        with _estimates({"Kitchen": 600}):
            rooms = mq.rooms_of(MagicMock(), _entry(_data(cloud_coordinator=cloud)))
        assert rooms[0] == {
            "id": "1", "name": "Kitchen", "map_id": "P1", "type": "kitchen",
            "area_id": None, "area_name": None, "estimate_sec": 600,
            "estimate_quality": {"runs": 3, "spread_sec": 10.0, "rating": "medium"},
        }
        # Unnamed, as the room select lists it (#292).
        assert (rooms[1]["id"], rooms[1]["name"]) == ("2", "Zone 2")

    def test_a_docked_vacuum_rates_the_times_it_learned(self):
        """#286 (@msva17, j7+ and j9+): every room showed `runs: 0` and
        rating "none". Learned times are kept under the robot's mode
        ("vacuum"); docked, the robot reports `operatingMode` 0, and the
        rating looked them up under no mode."""
        cache: dict[str, float] = {}
        for value in (600.0, 610.0, 590.0):
            remember(cache, "Kitchen", value, "vacuum")
        data = _data(cloud_coordinator=SimpleNamespace(regions=rooms_of([
            {"id": "1", "name": "Kitchen", "pmap_id": "P1"},
        ])))
        data.robot_profile_store.room_estimate_cache = cache
        data.roomba_reported_state = lambda: {
            "sku": "j855020",
            "cleanMissionStatus": {"cycle": "none", "phase": "charge", "operatingMode": 0},
        }
        with _estimates({"Kitchen": 600}):
            rooms = mq.rooms_of(MagicMock(), _entry(data))
        assert rooms[0]["estimate_quality"]["runs"] == 3

    def test_classic_rooms_by_the_room_selects_names(self):
        """#292 (@travisboss, i8+): the account names 3, 6 and 7; 1 and 2
        are named in Roomba+, 6 carries the alias "TV", 8 is hidden. The
        account's names alone listed "Living Room" as 6 and left out Bar
        and TV."""
        cloud = SimpleNamespace(regions=rooms_of([
            {"id": rid, "name": name, "pmap_id": "P1"}
            for rid, name in (("1", ""), ("2", ""), ("3", "Bedroom"), ("6", "Living Room"),
                              ("7", "Bathroom"), ("8", ""))
        ]))
        entry = _entry(_data(cloud_coordinator=cloud))
        entry.options = {
            "smart_zone_data": {"1": {"name": "Living Room"}, "2": {"name": "Bar"}},
            "smart_zone_aliases": {"6": "TV"}, "smart_zone_hidden": ["8"],
        }
        with _estimates({}):
            rooms = mq.rooms_of(MagicMock(), entry)
        assert [(r["id"], r["name"]) for r in rooms] == [
            ("1", "Living Room"), ("2", "Bar"), ("3", "Bedroom"), ("6", "TV"), ("7", "Bathroom"),
        ]

    def test_classic_rooms_keep_their_own_estimate_and_area(self, monkeypatch):
        """Shown by the select's names (#292), looked up by the account's:
        "Living Room" (region 1, named in Roomba+) took region 6's
        estimate and area, and "TV" (region 6) had none (review, B1)."""
        cloud = SimpleNamespace(regions=rooms_of([
            {"id": "1", "name": "", "pmap_id": "P1"},
            {"id": "6", "name": "Living Room", "pmap_id": "P1"},
        ]))
        entry = _entry(_data(cloud_coordinator=cloud))
        entry.options = {
            "smart_zone_data": {"1": {"name": "Living Room"}},
            "smart_zone_aliases": {"6": "TV"},
        }
        monkeypatch.setattr(mq, "async_room_area_fields", lambda _h, _e, room, _rid, **_k: {
            "area_id": {"Living Room": "living_room"}.get(room), "area_name": None,
        })
        with _estimates({"Living Room": 2000}):
            rooms = mq.rooms_of(MagicMock(), entry)
        assert [(r["id"], r["name"], r["estimate_sec"], r["area_id"]) for r in rooms] == [
            ("1", "Living Room", None, None), ("6", "TV", 2000, "living_room"),
        ]

    def test_prime_rooms_from_the_names_of_its_maps(self):
        data = _data(prime=True, prime_room_names={"7": "Flur", "8": None},
                     prime_room_map_ids={"7": "M1"})
        with _estimates({}):
            rooms = mq.rooms_of(MagicMock(), _entry(data))
        assert [(r["id"], r["name"], r["map_id"], r["type"], r["estimate_sec"]) for r in rooms] == [
            ("7", "Flur", "M1", None, None),
        ]
        assert rooms[0]["estimate_quality"]["rating"] == "none"

    def test_an_estimate_that_fails_is_none(self):
        cloud = SimpleNamespace(regions=rooms_of([{"id": "1", "name": "Kitchen", "pmap_id": "P1"}]))
        with patch(
            "custom_components.roomba_plus.sensor_rooms._compute_room_time_estimates",
            side_effect=RuntimeError,
        ):
            rooms = mq.rooms_of(MagicMock(), _entry(_data(cloud_coordinator=cloud)))
        assert rooms[0]["estimate_sec"] is None


_CLASSIC = record_of({
    "id": "m_1", "started_at": "2026-11-13T09:00:00+00:00",
    "ended_at": "2026-11-13T10:00:00+00:00", "duration_min": 60,
    "result": "completed", "initiator": "schedule", "scope": "rooms",
    "zones": ["Kitchen", "Hall"], "last_cleaned_rooms": ["Kitchen"],
    "skipped_rooms": [], "rooms_source": "observed", "area_sqft": 200,
    "battery_used_pct": 20, "estimated_duration_min": 50.0,
    "room_learning": [{"room": "Kitchen", "seconds": 600.0, "accepted": True, "reason": None}],
})
_PRIME = record_of({
    "id": "p_1", "ended_at": "2026-11-12T10:00:00+00:00", "result": "completed",
    "scope": "rooms", "requested_region_ids": ["7", "8"], "rooms_cleaned": ["7"],
    "room_learning": [{"room_id": "7", "seconds": 300.0, "accepted": True, "reason": None}],
    "nMssn": 42,
})


class TestMissions:
    def test_a_classic_summary(self):
        out = mq.mission_summary(_data(), _CLASSIC)
        assert out["type"] == "completed_with_skips"
        assert out["requested_rooms"] == ["Kitchen", "Hall"]
        assert out["missed_rooms"] == ["Hall"]
        assert out["cleaned_rooms"] == ["Kitchen"]
        assert out["battery_used_pct"] == 20
        assert out["estimated_duration_min"] == 50.0

    def test_a_prime_summary_names_its_rooms(self):
        data = _data(prime=True, prime_room_names={"7": "Flur", "8": "Bad"})
        out = mq.mission_summary(data, _PRIME)
        assert out["requested_rooms"] == ["Flur", "Bad"]
        assert out["cleaned_rooms"] == ["Flur"]
        assert out["missed_rooms"] == ["Bad"]

    def test_a_room_merged_away_keeps_its_name_in_the_past(self):
        """#300: and is not among the rooms there are."""
        data = _data(prime=True, prime_room_names={"7": "Flur"},
                     prime_former_room_names={"8": "Bad"})
        assert mq.mission_summary(data, _PRIME)["missed_rooms"] == ["Bad"]

    def test_the_detail_carries_the_learning(self):
        data = _data(prime=True, prime_room_names={"7": "Flur"})
        out = mq.mission_detail(data, _PRIME)
        assert out["room_learning"] == [
            {"room_id": "7", "seconds": 300.0, "accepted": True, "reason": None, "room": "Flur"},
        ]
        assert out["room_learning_source"] == "timeline"
        assert out["nMssn"] == 42

    def test_room_tracking_learning(self):
        out = mq.mission_detail(_data(), _CLASSIC)
        assert out["room_learning_source"] == "room_tracking"

    def test_a_cloud_timeline_is_read_for_its_learning(self):
        record = {"id": "m_2", "result": "completed", "ended_at": iso(2000), "timeline": {"finEvents": [
            {"type": "room", "ts": 100, "room": {"rid": "1", "status": 0, "area": 10, "passArea": 9}},
            {"type": "travel", "ts": 700},
        ]}}
        cloud = SimpleNamespace(regions=[], regions_by_pmap={"P1": {"1": "Kitchen"}})
        out = mq.mission_detail(_data(cloud_coordinator=cloud), record_of(record))
        assert out["room_learning"][0]["room"] == "Kitchen"
        assert out["room_learning_source"] == "timeline"

    def test_no_learning(self):
        out = mq.mission_detail(_data(), record_of({"id": "m_3", "result": "completed"}))
        assert (out["room_learning"], out["room_learning_source"]) == ([], None)

    def test_newest_first_with_limit_and_days(self):
        records = [
            record_of({"id": "old", "ended_at": "2026-10-01T10:00:00+00:00", "result": "completed"}),
            record_of({"id": "a", "ended_at": "2026-11-12T10:00:00+00:00", "result": "completed"}),
            record_of({"id": "b", "ended_at": "2026-11-13T10:00:00+00:00", "result": "completed"}),
        ]
        data = _data(records=records)
        assert [m["id"] for m in mq.missions_of(data)] == ["b", "a", "old"]
        assert [m["id"] for m in mq.missions_of(data, limit=1)] == ["b"]
        assert [m["id"] for m in mq.missions_of(data, days=7)] == ["b", "a"]

    def test_find(self):
        data = _data(records=records_of([{"id": "a"}, {"id": "b"}]))
        assert mq.find_mission(data, None).id == "b"
        assert mq.find_mission(data, "a").id == "a"
        assert mq.find_mission(data, "z") is None
        assert mq.find_mission(_data(), None) is None


class TestPlanClean:
    def _plan(self, rooms, estimates, **kw):
        cloud = SimpleNamespace(regions=rooms_of([
            {"id": "1", "name": "Kitchen", "pmap_id": "P1"},
            {"id": "2", "name": "Hall", "pmap_id": "P1"},
        ]))
        data = _data(cloud_coordinator=cloud, records=[
            {"estimated_duration_min": 50, "duration_min": 55},
        ])
        with _estimates(estimates):
            return mq.plan_clean(MagicMock(), _entry(data), rooms, **kw)

    def test_rooms_in_order_with_the_total(self):
        plan = self._plan(["hall", "Kitchen", "Attic"], {"Kitchen": 600, "Hall": 300},
                          end_by=NOW + datetime.timedelta(minutes=20))
        assert [r["room"] for r in plan["rooms"]] == ["Hall", "Kitchen"]
        assert plan["unknown_rooms"] == ["Attic"]
        # The rooms and the fixed time per mission (4.9.0, three minutes
        # until the robot's own is learned).
        assert plan["total_sec"] == 900 + 180
        assert plan["end"] == (NOW + datetime.timedelta(seconds=1080)).isoformat(timespec="seconds")
        assert plan["fits"] is True
        assert plan["past_error"] == {"missions": 1, "median_error_pct": 10.0}

    def test_a_room_without_an_estimate_leaves_the_total_open(self):
        plan = self._plan(["Kitchen", "Hall"], {"Kitchen": 600}, end_by=NOW)
        assert plan["total_sec"] is None
        assert plan["rooms_without_estimate"] == ["Hall"]
        assert plan["end"] is None and plan["fits"] is None

    def test_whole_home_is_the_homes_rooms_and_the_fixed_time(self):
        """Not the mean of every mission, which one-room runs pull down
        (@djdelorie, #286)."""
        plan = self._plan(None, {"Kitchen": 600, "Hall": 300})
        assert (plan["scope"], plan["total_sec"]) == ("whole_home", 900 + 180)

    def test_whole_home_without_room_figures_is_the_mean_mission(self):
        plan = self._plan(None, {}, end_by=datetime.datetime(2026, 11, 13, 20, 30))
        assert (plan["scope"], plan["total_sec"]) == ("whole_home", 3600)
        assert plan["fits"] is False

    def test_no_known_room_no_total(self):
        plan = self._plan(["Attic"], {})
        assert plan["total_sec"] is None and plan["rooms"] == []
        assert plan["battery_needed"] is None

    def _battery(self, rooms, estimates, records, names=None):
        cloud = SimpleNamespace(regions=rooms_of([
            {"id": "1", "name": "Kitchen", "pmap_id": "P1"},
            {"id": "2", "name": "Hall", "pmap_id": "P1"},
        ]))
        entry = _entry(_data(cloud_coordinator=cloud, records=records))
        entry.options = {"smart_zone_aliases": names or {}}
        with _estimates(estimates):
            return mq.plan_clean(MagicMock(), entry, rooms)["battery_needed"]

    @staticmethod
    def _mission(room, minutes, used):
        return record_of({
            "scope": "rooms", "zones": [room], "duration_min": minutes,
            "battery_used_pct": used, "battery_recharged": False,
            "recharge_min": None, "skipped_rooms": [], "result": "completed",
        })

    def test_it_says_what_min_battery_auto_would_wait_for(self):
        """Card I34: the dialog names the battery before the start, by
        the rule of `min_battery: auto` -- Kitchen used 37 %: 15 + 37 ×
        1.15 = 57.55, so 58 %. A room shown by its alias is found by
        the name its missions carry."""
        records = [self._mission("Kitchen", 40, 37)]
        assert self._battery(["Kitchen"], {}, records) == 58
        assert self._battery(["Cooking"], {}, records, names={"1": "Cooking"}) == 58

    def test_a_room_never_cleaned_alone_uses_its_estimate(self):
        # Hall: 30 min at Kitchen's 37 % in 40 min, × 1.15 + 15 = 46.9.
        records = [self._mission("Kitchen", 40, 37)]
        assert self._battery(["Hall"], {"Hall": 1800}, records) == 47

    def test_a_prime_room_is_found_by_its_region(self):
        """Prime records list region ids (review of I34, C3)."""
        records = [record_of({
            "scope": "rooms", "requested_region_ids": ["7"], "duration_min": 30,
            "battery_used_pct": 20, "battery_recharged": False, "recharge_min": None,
            "skipped_rooms": [], "result": "completed",
        })]
        data = _data(prime=True, prime_room_names={"7": "Flur"}, records=records)
        with _estimates({}):
            plan = mq.plan_clean(MagicMock(), _entry(data), ["Flur"])
        # 15 + 20 × 1.15 = 38
        assert plan["battery_needed"] == 38

    def test_it_knows_nothing_without_missions_or_with_an_unknown_room(self):
        records = [self._mission("Kitchen", 40, 37)]
        assert self._battery(["Hall"], {}, []) is None
        assert self._battery(["Kitchen", "Attic"], {}, records) is None


def test_a_number_on_two_maps_is_two_rooms(monkeypatch):
    """#321: listed once, with one floor's map and the other's name."""
    asked = []
    monkeypatch.setattr(mq, "async_room_area_fields", lambda *a, map_id=None: asked.append(
        (a[3], map_id)) or {"area_id": None, "area_name": None})
    data = _data(
        prime=True, prime_room_names={"10": "Dining Room", "14": "Office", "9": "Rug"},
        prime_room_map_ids={"10": "M1", "14": "M2"},
        prime_room_names_by_map={
            "M1": {"10": "Dining Room"}, "M2": {"10": "Master Bedroom", "14": "Office"}},
    )
    with _estimates({}):
        rooms = mq.rooms_of(MagicMock(), _entry(data))
    assert [(r["id"], r["name"], r["map_id"]) for r in rooms] == [
        ("10", "Dining Room", "M1"), ("10", "Master Bedroom", "M2"),
        ("14", "Office", "M2"), ("9", "Rug", None)]
    assert asked == [("10", "M1"), ("10", "M2"), ("14", "M2"), ("9", None)]


def test_a_missions_rooms_are_named_by_its_own_map():
    """4.9.1: region 10 is the kitchen downstairs and the bath upstairs."""
    from custom_components.roomba_plus.mission_queries import mission_detail
    from custom_components.roomba_plus.models import RoombaData

    data = RoombaData(blid="0123456789ABCDEF")
    data.prime_room_names = {"10": "Kitchen", "11": "Office"}
    data.prime_room_map_ids = {"10": "M1", "11": "M2"}
    data.prime_room_names_by_map = {
        "M1": {"10": "Kitchen"}, "M2": {"10": "Bath", "11": "Office"}}
    detail = mission_detail(data, record_of({
        "result": "completed", "scope": "rooms", "requested_map_id": "M2",
        "requested_region_ids": ["10", "11"], "rooms_cleaned": ["10"],
        "room_learning": [{"room_id": "10"}]}))
    assert (detail["cleaned_rooms"], detail["missed_rooms"]) == (["Bath"], ["Office"])
    assert detail["room_learning"][0]["room"] == "Bath"
