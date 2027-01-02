"""A robot's schedules as data, Classic and Prime (4.9.0, Card I27)."""

from __future__ import annotations

from tests.config_entries import make_entry
from tests.runtime_data import runtime_data
import datetime as dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant.helpers import entity_registry as er
from roombapy_prime.models import Schedule

from custom_components.roomba_plus import schedules as sch
from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
from custom_components.roomba_plus.models import ConnectionType, RoombaData
from custom_components.roomba_plus.prime_coordinator import PrimeScheduleCoordinator


def _prime(schedule_id: str, **options: Any) -> Any:
    from roombapy_prime.models.schedules_dnd import HouseholdSchedule

    base: dict[str, Any] = {
        "name": "Kitchen mornings", "enabled": True, "frequency": "WEEKLY",
        "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
        "commands": [{"command": {
            "command": "start", "p2map_id": "map1",
            "regions": [
                {"type": "rid", "region_id": "12", "params": {
                    "operatingMode": 32, "padWetness": {"padPlate": 2}}},
                {"type": "zid", "region_id": "3", "params": {
                    "operatingMode": 32, "padWetness": {"padPlate": 2}}},
            ],
        }}],
    }
    base.update(options)
    return HouseholdSchedule.from_json({"schedule_id": schedule_id, "options": base})


def _classic_entry(reported: dict[str, Any], **data: Any) -> Any:
    roomba = SimpleNamespace(master_state={"state": {"reported": reported}})
    runtime = SimpleNamespace(
        connection_type=ConnectionType.LOCAL_PUSH, roomba=roomba, blid="0123456789ABCDEF",
        presence_manager=None, cloud_coordinator=None, **data,
    )
    return make_entry(entry_id="e1", options={}, runtime_data=runtime)


@pytest.fixture
def monday_8am(monkeypatch: pytest.MonkeyPatch) -> dt.datetime:
    """Monday 30 November 2026, 08:00 local."""
    now = dt.datetime(2026, 11, 30, 8, 0, tzinfo=dt.UTC)
    monkeypatch.setattr(sch.dt_util, "now", lambda: now)
    return now


class TestTheLegacyFormat:
    """`cleanSchedule`: one start time per weekday, Sunday first."""

    SCHEDULE = {
        "cycle": ["none", "start", "none", "start", "none", "start", "start"],
        "h": [0, 9, 0, 9, 0, 9, 10],
        "m": [0, 30, 0, 30, 0, 30, 15],
    }

    def test_one_schedule_per_weekday(self, monday_8am: dt.datetime) -> None:
        """Reviews K7, U3: grouped by time, one day's change merged it
        into another and that one's id vanished."""
        shown = sch.legacy_schedules(self.SCHEDULE)
        assert [(s["id"], s["days"], s["time"]) for s in shown] == [
            ("mon", ["mon"], "09:30"), ("wed", ["wed"], "09:30"),
            ("fri", ["fri"], "09:30"), ("sat", ["sat"], "10:15"),
        ]
        assert shown[0]["next_run"] == "2026-11-30T09:30:00+00:00"
        assert shown[0]["enabled"] is True
        assert shown[0]["frequency"] == "weekly"
        assert (shown[0]["rooms"], shown[0]["switch"], shown[0]["name"]) == ([], None, None)

    def test_a_day_switched_off_holds_no_cleaning_whatever_its_time(self) -> None:
        schedule = {"cycle": ["none"] * 7, "h": [9] * 7, "m": [0] * 7}
        assert sch.legacy_schedules(schedule) == []

    def test_no_schedule_and_a_broken_one(self) -> None:
        assert sch.legacy_schedules(None) == []
        assert sch.legacy_schedules({"cycle": "start"}) == []
        assert sch.legacy_schedules({"cycle": ["start"], "h": ["x"]}) == []


class TestTheRoomsFormat:
    """`cleanSchedule2`: entries with their own days, on/off and command."""

    ENTRIES = [
        {"enabled": True, "type": 0, "start": {"day": [1, 3, 5], "hour": 7, "min": 5},
         "cmd": {"command": "start", "pmap_id": "map1",
                 "regions": [{"region_id": "12", "type": "rid"}, {"region_id": "3", "type": "zid"}]}},
        {"enabled": False, "type": 0, "start": {"day": [6], "hour": 10, "min": 0},
         "cmd": {"command": "start"}},
        {"enabled": True, "start": {"day": [6], "hour": 18, "min": 0}},
        {"enabled": True, "start": {"day": [], "hour": 18, "min": 0}},
        "junk",
    ]

    def test_a_one_time_entry_says_so(self, monday_8am: dt.datetime) -> None:
        """Listed as weekly before. At eight its 07:30 start may still be running, so no next
        run is named, and not the one a week later."""
        def entry(hour: int) -> dict:
            return {"enabled": True, "type": 1, "start": {"day": [1], "hour": hour, "min": 30}}

        shown = sch.schedule2_schedules([entry(9), entry(7)])
        assert [s["frequency"] for s in shown] == ["once", "once"]
        assert [s["next_run"] for s in shown] == [
            monday_8am.replace(hour=9, minute=30).isoformat(), None]

    def test_one_schedule_per_entry_with_its_rooms(self, monday_8am: dt.datetime) -> None:
        shown = sch.schedule2_schedules(
            self.ENTRIES,
            lambda rid, kind="room", _pmap=None: {"12": "Kitchen"}.get(rid) if kind == "room" else f"Zone {rid}",
        )
        assert [(s["id"], s["enabled"], s["time"]) for s in shown] == [
            ("mon-wed-fri", True, "07:05"),
            ("sat", False, "10:00"),
            ("sat~2", True, "18:00"),
        ]
        assert shown[0]["rooms"] == [
            {"id": "map1/12", "name": "Kitchen", "kind": "room", "two_pass": None, "gentle": None},
            {"id": "map1/zid_3", "name": "Zone 3", "kind": "zone", "two_pass": None, "gentle": None},
        ]
        assert shown[1]["next_run"] is None, "an entry that is off does not run"
        assert shown[2]["next_run"] == "2026-12-05T18:00:00+00:00"

    def test_a_command_written_as_text_has_its_rooms(self) -> None:
        """#296: the iRobot app writes some robots' command as `cmdStr`;
        the card showed those schedules as the whole home."""
        entry = {"enabled": True, "start": {"day": [1], "hour": 8, "min": 0},
                 "cmdStr": "{'command': 'start', 'pmap_id': 'map1', "
                           "'regions': [{'region_id': '23', 'type': 'rid'}]}"}

        shown = sch.schedule2_schedules([entry], lambda rid, *_a: {"23": "Kitchen"}.get(rid))

        assert shown[0]["rooms"] == [
            {"id": "map1/23", "name": "Kitchen", "kind": "room", "two_pass": None, "gentle": None}
        ]

    def test_rooms_carry_their_passes_and_gentle_mode(self) -> None:
        """A region's stored twoPass / gentle mode (gentleMode) round-trips,
        so a card can show and re-edit the per-room choice."""
        entry = {"enabled": True, "start": {"day": [1], "hour": 8, "min": 0},
                 "cmd": {"command": "start", "pmap_id": "map1", "regions": [
                     {"region_id": "12", "type": "rid",
                      "params": {"twoPass": True, "noAutoPasses": True, "gentleMode": 1}},
                     {"region_id": "5", "type": "rid",
                      "params": {"twoPass": False, "noAutoPasses": True, "gentleMode": 0}},
                     {"region_id": "7", "type": "rid"},
                 ]}}
        rooms = sch.schedule2_schedules([entry], lambda rid, *_a: None)[0]["rooms"]
        assert [(r["two_pass"], r["gentle"]) for r in rooms] == [
            (True, True), (False, False), (None, None),
        ]

    def test_what_is_sent_looks_like_what_is_stored(self) -> None:
        """The answer of an action shows one or the other."""
        entries = [self.ENTRIES[0], self.ENTRIES[1], {**self.ENTRIES[2], "type": 1}]
        sent = [
            Schedule(weekdays=[0, 2, 4], start=dt.time(7, 5), enabled=True, stored=entries[0]),
            Schedule(weekdays=[5], start=dt.time(10), enabled=False, stored=entries[1]),
            Schedule(weekdays=[5], start=dt.time(18), enabled=True, stored=entries[2], frequency="ONCE"),
        ]
        assert sch.classic_schedules(sent) == sch.schedule2_schedules(entries)


class TestPrime:

    def test_rooms_zones_mode_and_wetness(self, monday_8am: dt.datetime) -> None:
        shown = sch.prime_schedule(_prime("S1"), {"12": "Kitchen"}, "switch.robo_schedule_s1")
        assert shown is not None
        assert shown["rooms"] == [
            {"id": "map1/12", "name": "Kitchen", "kind": "room"},
            {"id": "map1/zid_3", "name": None, "kind": "zone"},
        ]
        assert (shown["mode"], shown["pad_wetness"]) == ("vacuum_and_mop", 2)
        assert shown["days"] == ["mon", "tue", "wed", "thu", "fri"]
        assert (shown["time"], shown["frequency"], shown["name"]) == ("09:00", "weekly", "Kitchen mornings")
        assert shown["switch"] == "switch.robo_schedule_s1"
        assert shown["next_run"] == "2026-11-30T09:00:00+00:00"

    def test_mixed_settings_are_no_single_value(self) -> None:
        schedule = _prime("S1", commands=[{"command": {"regions": [
            {"type": "rid", "region_id": "1", "params": {"operatingMode": 2}},
            {"type": "rid", "region_id": "2", "params": {"operatingMode": 4}},
            {"type": "tid", "region_id": "9"},
        ]}}])
        shown = sch.prime_schedule(schedule, {}, None)
        assert shown is not None
        assert [r["id"] for r in shown["rooms"]] == ["1", "2"], "no map id, no temporary area"
        assert (shown["mode"], shown["pad_wetness"]) == (None, None)

    def test_a_room_without_a_mode_makes_no_single_mode(self) -> None:
        """Review round 2 (C2): one room's mode stood for all."""
        schedule = _prime("S1", commands=[{"command": {"regions": [
            {"type": "rid", "region_id": "1", "params": {"operatingMode": 2}},
            {"type": "rid", "region_id": "2"},
        ]}}])
        shown = sch.prime_schedule(schedule, {}, None)
        assert shown is not None and shown["mode"] is None

    def test_a_zone_is_not_named_like_the_room_of_its_number(self) -> None:
        """Review S3: the room names hold rooms only, by their number."""
        shown = sch.prime_schedule(_prime("S1"), {"3": "Kitchen"}, None)
        assert shown is not None
        assert shown["rooms"][1] == {"id": "map1/zid_3", "name": None, "kind": "zone"}
        named = sch.prime_schedule(_prime("S1"), {"3": "Kitchen"}, None, {"3": "Litter"})
        assert named is not None and named["rooms"][1]["name"] == "Litter"

    def test_zone_names_come_from_the_last_command(self) -> None:
        data = RoombaData(blid="0123456789ABCDEF")
        data.prime_status_coordinator = SimpleNamespace(data={"rw-software": {"lastCommand": {"regions": [
            {"type": "zid", "region_id": "3", "region_name": "Litter"},
            {"type": "rid", "region_id": "4", "region_name": "Hall"},
        ]}}})
        assert sch.prime_zone_names(data) == {"3": "Litter"}

    def test_not_weekly_has_no_next_run_and_off_none_either(self) -> None:
        monthly = sch.prime_schedule(_prime("S1", frequency="MONTHLY"), {}, None)
        off = sch.prime_schedule(_prime("S2", enabled=False), {}, None)
        assert monthly is not None and off is not None
        assert (monthly["frequency"], monthly["next_run"]) == ("monthly", None)
        assert (off["enabled"], off["next_run"]) == (False, None)

    @pytest.mark.parametrize("options", [
        {"deleted": True},
        {"end": {"day": [1], "hour": 7, "min": 0}},
        {"enabled": None},
    ])
    def test_what_is_no_cleaning_schedule_is_left_out(self, options: dict[str, Any]) -> None:
        assert sch.prime_schedule(_prime("S1", **options), {}, None) is None


class TestThePayload:

    def test_a_legacy_robot(self, hass: Any) -> None:
        entry = _classic_entry({"cleanSchedule": TestTheLegacyFormat.SCHEDULE, "schedHold": False})
        body = sch.schedules_payload(hass, entry)
        assert body["format"] == "classic_legacy"
        assert (body["can_create"], body["cannot_create_reason"]) == (True, None)
        assert body["limits"]["one_per_day"] is True
        assert body["limits"]["enabled"] is False
        assert body["limits"]["same_day_gap_h"] is None
        assert body["hold"] == {"on": False, "source": None, "entity_id": None}
        assert body["quiet_hours"] == []
        assert [s["id"] for s in body["schedules"]] == ["mon", "wed", "fri", "sat"]

    def test_a_rooms_robot_on_hold_names_its_rooms(self, hass: Any) -> None:
        entry = _classic_entry({"cleanSchedule2": TestTheRoomsFormat.ENTRIES, "schedHold": True})
        entry.options = {"smart_zone_aliases": {"12": "Kitchen"}}
        manager = SimpleNamespace(is_managed_hold=True)
        entry.runtime_data.presence_manager = manager
        er.async_get(hass).async_get_or_create(
            "switch", "roomba_plus", "roomba_plus_0123456789ABCDEF_schedule_hold",
            suggested_object_id="robo_schedule_hold",
        )
        body = sch.schedules_payload(hass, entry)
        assert body["format"] == "classic_rooms"
        assert body["limits"]["rooms"] is True, "classic room schedules are supported"
        assert body["limits"]["same_day_gap_h"] == 3
        assert body["limits"]["one_per_day"] is True, "older cards read it"
        assert body["hold"] == {
            "on": True, "source": "presence_manager", "entity_id": "switch.robo_schedule_hold",
        }
        assert body["schedules"][0]["rooms"][0]["name"] == "Kitchen"

    def test_a_cloud_name_names_a_room(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        entry = _classic_entry({"cleanSchedule2": TestTheRoomsFormat.ENTRIES})
        entry.runtime_data.cloud_coordinator = SimpleNamespace(region_names_by_type={})
        monkeypatch.setattr(sch, "region_names_across_maps", lambda _c: {"12": "Küche"})
        body = sch.schedules_payload(hass, entry)
        assert body["schedules"][0]["rooms"][0]["name"] == "Küche"

    def test_a_classic_zone_has_its_own_name(self, hass: Any) -> None:
        """Review R4: zone 3 was called like room 3."""
        entry = _classic_entry({"cleanSchedule2": TestTheRoomsFormat.ENTRIES})
        cloud = IrobotCloudCoordinator(
            hass, MagicMock(), "0123456789ABCDEF", "user@example.com", "placeholder",
        )
        cloud.data = {"pmaps": [{"active_pmapv_details": {
            "active_pmapv": {"pmap_id": "map1"},
            "regions": [{"id": "3", "name": "Kitchen"}],
            "zones": [{"id": "3", "name": "Rug"}],
        }}]}
        entry.runtime_data.cloud_coordinator = cloud
        rooms = sch.schedules_payload(hass, entry)["schedules"][0]["rooms"]
        assert {r["id"]: r["name"] for r in rooms}["map1/zid_3"] == "Rug"

    def test_a_robot_that_has_not_reported_is_not_loaded(self, hass: Any) -> None:
        """Review W4: before its first state a Classic robot was answered
        with `format: none`, which reads as "no schedule"."""
        with pytest.raises(sch.SchedulesNotLoaded):
            sch.schedules_payload(hass, _classic_entry({}))

    def test_a_robot_without_a_schedule(self, hass: Any) -> None:
        body = sch.schedules_payload(hass, _classic_entry({"name": "Robbie"}))
        assert body["format"] == "none"
        assert (body["can_create"], body["cannot_create_reason"]) == (False, "no_robot_schedule")
        assert body["schedules"] == []

    def _prime_entry(self, hass: Any, containers: Any) -> Any:
        coordinator = MagicMock(spec=PrimeScheduleCoordinator)
        coordinator.data = containers
        coordinator.room_names = {"12": "Kitchen"}
        coordinator.room_names_by_map = {}
        coordinator.weekday_names = {}
        coordinator.quiet_hours = SimpleNamespace(daily_start=22 * 60, daily_end=7 * 60)
        runtime = runtime_data(
            connection_type=ConnectionType.CLOUD_ONLY, roomba=None, blid="0123456789ABCDEF",
            presence_manager=None, prime_schedule_coordinator=coordinator,
        )
        return make_entry(entry_id="e1", options={}, runtime_data=runtime)

    def test_a_prime_schedules_rooms_are_named_by_its_own_map(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Card I33: room numbers repeat across maps, and the flat table
        keeps the newest map's name for 12; a schedule on map1 shows
        map1's."""
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        entry = self._prime_entry(hass, [("C1", [_prime("S1")])])
        coordinator = entry.runtime_data.prime_schedule_coordinator
        coordinator.room_names = {"12": "Bedroom"}
        coordinator.room_names_by_map = {"map1": {"12": "Kitchen"}, "map2": {"12": "Bedroom"}}
        rooms = sch.schedules_payload(hass, entry)["schedules"][0]["rooms"]
        assert {r["id"]: r["name"] for r in rooms}["map1/12"] == "Kitchen"

    def test_a_prime_robot(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        er.async_get(hass).async_get_or_create(
            "switch", "roomba_plus", "0123456789ABCDEF_schedule_S1",
            suggested_object_id="robo_schedule_s1",
        )
        entry = self._prime_entry(hass, [("C1", [_prime("S1"), _prime("Q", end={"day": [1], "hour": 7, "min": 0})])])
        body = sch.schedules_payload(hass, entry)
        assert body["format"] == "prime"
        assert (body["can_create"], body["limits"]["one_per_day"]) == (True, False)
        assert body["limits"]["same_day_gap_h"] is None
        assert [s["id"] for s in body["schedules"]] == ["S1"]
        assert body["schedules"][0]["switch"] == "switch.robo_schedule_s1"
        assert body["quiet_hours"] == [
            {"start": "22:00", "end": "07:00", "enabled": None, "frequency": None, "schedule_id": None},
        ]

    def test_quiet_hours_without_an_id_say_null(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Review round 2 (C9): an empty id reached the card as ""."""
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        monkeypatch.setattr(sch, "prime_quiet_hours_windows", lambda _e: [
            {"start": "22:00", "end": "07:00", "enabled": True, "frequency": "WEEKLY", "schedule_id": ""},
        ])
        body = sch.schedules_payload(hass, self._prime_entry(hass, [("C1", [_prime("S1")])]))
        assert body["quiet_hours"][0]["schedule_id"] is None

    def test_prime_hold_is_the_presence_pause(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Review U8: Prime ignores `schedHold`; presence pauses by
        switching the schedules off, and that is the hold shown."""
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {"schedHold": True})
        entry = self._prime_entry(hass, [("C1", [_prime("S1")])])
        assert sch.schedules_payload(hass, entry)["hold"] == {"on": False, "source": None, "entity_id": None}
        entry.runtime_data.presence_manager = SimpleNamespace(is_managed_hold=True)
        assert sch.schedules_payload(hass, entry)["hold"] == {
            "on": True, "source": "presence_manager", "entity_id": None,
        }

    def test_a_real_schedule_names_its_rooms_by_their_map(self, hass: Any) -> None:
        """The cloud stores the map as `p2map_id` (the field round-trip
        of schedule_create_confirmed.json)."""
        import json
        import pathlib

        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        sent = json.loads(pathlib.Path("tests/fixtures/schedule_create_confirmed.json").read_text())["sent"]
        shown = sch.prime_schedule(
            HouseholdSchedule.from_json({"schedule_id": "S1", "options": sent}), {}, None,
        )
        assert shown is not None
        assert shown["rooms"][0]["id"] == "BLID-1752720067/11"
        assert (shown["mode"], shown["pad_wetness"]) == ("vacuum", 1)

    def test_quiet_hours_are_no_template(self) -> None:
        """Review K11: a schedule derived from quiet hours carries their
        end and is no cleaning schedule."""
        quiet = _prime("Q", end={"day": [1], "hour": 7, "min": 0})
        assert sch.schedule_templates([("C1", [quiet])], "B") == []
        gone = _prime("D", deleted=True)
        assert sch.schedule_templates([("C1", [gone])], "B") == [], "review V10"

    def test_another_robot_s_schedule_is_no_template_beside_its_own(self) -> None:
        """Review V3: a create with rooms fell through to a Braava's
        schedule and made the new one the Braava's."""
        mine, other, shared = _prime("S1", robot_id="b"), _prime("S2", robot_id="X"), _prime("S3")
        found = sch.schedule_templates([("C1", [other, shared, mine])], "B")
        assert [one.options.asset_id for _cid, one in found] == ["b", None]
        # One robot's id, not this one's: a household of one whose ids may
        # not compare; all stay.
        assert [one.options.asset_id for _cid, one in sch.schedule_templates([("C1", [other])], "B")] == ["X"]
        # Review R3: two robots, none of them this one: only the household's.
        third = _prime("S4", robot_id="Y")
        found = sch.schedule_templates([("C1", [other, third, shared])], "B")
        assert [one.options.asset_id for _cid, one in found] == [None]

    def test_every_schedule_says_whose_it_is(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Card I30: the card of robot A could change or delete robot B's
        schedules, and locked editing whenever two Prime robots were set up."""
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        MockConfigEntry(domain="roomba_plus", data={"blid": "FEDCBA9876543210"}).add_to_hass(hass)
        er.async_get(hass).async_get_or_create(
            "vacuum", "roomba_plus", "roomba_plus_FEDCBA9876543210", suggested_object_id="upstairs",
        )
        entry = self._prime_entry(hass, [("C1", [
            _prime("S1", robot_id="0123456789abcdef"), _prime("S2"),
            _prime("S3", robot_id="FEDCBA9876543210"), _prime("S4", robot_id="ABCDEF1234567890"),
        ])])
        shown = {
            s["id"]: (s["robot"], s["robot_entity"])
            for s in sch.schedules_payload(hass, entry)["schedules"]
        }
        assert shown == {
            "S1": ("own", None), "S2": ("household", None),
            "S3": ("other", "vacuum.upstairs"), "S4": ("other", None),
        }

    def test_ids_that_do_not_compare_say_null(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """One robot's id that is not this robot's may be this robot under
        another id (Card I31): unknown, and editable as before."""
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        entry = self._prime_entry(hass, [("C1", [_prime("S1", robot_id="ABCDEF1234567890"), _prime("S2")])])
        assert [s["robot"] for s in sch.schedules_payload(hass, entry)["schedules"]] == [None, None]

    def test_two_robots_ids_without_this_one_s_say_null(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Independent review 8.12., finding 1: the switches and the
        calendar show these as this robot's; `other` here locked the card
        on schedules this robot shows."""
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        entry = self._prime_entry(hass, [("C1", [
            _prime("S1", robot_id="ABCDEF1234567890"), _prime("S2", robot_id="FEDCBA9876543210"), _prime("S3"),
        ])])
        assert [s["robot"] for s in sch.schedules_payload(hass, entry)["schedules"]] == [None, None, "household"]

    def test_a_classic_robot_s_schedules_are_its_own(self, hass: Any) -> None:
        entry = _classic_entry({"cleanSchedule2": TestTheRoomsFormat.ENTRIES})
        schedules = sch.schedules_payload(hass, entry)["schedules"]
        assert schedules and all(
            (s["robot"], s["robot_entity"]) == ("own", None) for s in schedules
        )

    def test_prime_without_a_template_cannot_create(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        body = sch.schedules_payload(hass, self._prime_entry(hass, []))
        assert (body["can_create"], body["cannot_create_reason"]) == (False, "no_template")

    def test_prime_not_read_yet(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sch, "prime_reported_state", lambda _d: {})
        with pytest.raises(sch.SchedulesNotLoaded):
            sch.schedules_payload(hass, self._prime_entry(hass, None))


class TestTheTemplatesAskTheRule:
    """Card I30: the templates decide whose a schedule is by the one rule."""

    def test_the_templates_ask_the_same_rule(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[Any] = []
        real = sch.schedule_owner

        def spy(schedules: Any, blid: Any) -> Any:
            calls.append(blid)
            return real(schedules, blid)

        monkeypatch.setattr(sch, "schedule_owner", spy)
        sch.schedule_templates([("C1", [_prime("S1")])], "0123456789ABCDEF")
        assert calls == ["0123456789ABCDEF"]
