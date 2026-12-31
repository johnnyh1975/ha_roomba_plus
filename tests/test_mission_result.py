"""How a mission ended, as a type, with the rooms it left out (4.6.0)."""
from __future__ import annotations

from tests.config_entries import make_entry
from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from custom_components.roomba_plus.mission_result import (
    RESULT_TYPES,
    async_setup_mission_result,
    mission_outcome,
    rooms_left_out,
    rooms_to_retry,
)
from tests.mission_records import record_of, records_of
from tests.runtime_data import runtime_data


def _record(**fields):
    base = {
        "id": "m_1", "result": "completed", "scope": "rooms",
        "zones": ["Kitchen", "Hall", "Bath"],
        "last_cleaned_rooms": ["Kitchen", "Hall", "Bath"],
        "skipped_rooms": [],
    }
    base.update(fields)
    return record_of(base)


class TestTheType:
    @pytest.mark.parametrize(("fields", "kind"), [
        ({}, "completed"),
        ({"result": "stuck_and_resumed"}, "completed"),
        ({"skipped_rooms": ["Hall"], "last_cleaned_rooms": ["Kitchen", "Bath"]},
         "completed_with_skips"),
        ({"last_cleaned_rooms": ["Kitchen"]}, "completed_with_skips"),
        ({"result": "cancelled"}, "cancelled"),
        ({"result": "blocked_timeout"}, "cancelled"),
        ({"result": "stuck"}, "stuck_abandoned"),
        ({"result": "stuck_and_abandoned"}, "stuck_abandoned"),
        ({"result": "error", "error_code": 48}, "error"),
        # Prime: a done code the table does not know, with an error.
        ({"result": "unknown", "error_code": 48}, "error"),
    ])
    def test_each_result(self, fields, kind):
        assert mission_outcome(_record(**fields))["type"] == kind

    @pytest.mark.parametrize("fields", [
        {"result": "in_progress"},
        {"result": "unknown"},
        {"result": None},
    ])
    def test_an_unsettled_or_unknown_result_has_no_type(self, fields):
        assert mission_outcome(_record(**fields)) is None

    def test_not_a_record(self):
        assert mission_outcome(None) is None

    def test_why_it_ended_goes_with_it(self):
        """A cancel by the robot's battery is not the user's (review of
        4.9.0b5, C2)."""
        outcome = mission_outcome(_record(result="cancelled", ended_by="low_battery"))
        assert (outcome["type"], outcome["ended_by"]) == ("cancelled", "low_battery")
        assert mission_outcome(_record(result="cancelled"))["ended_by"] is None

    def test_every_type_is_listed(self):
        assert set(RESULT_TYPES) == {
            "completed", "completed_with_skips", "cancelled", "stuck_abandoned", "error",
        }


class TestRoomsNotReached:
    """Claimed only where the rooms the robot cleaned were observed."""

    def test_an_observed_run_names_the_room_it_missed(self):
        out = mission_outcome(_record(last_cleaned_rooms=["Kitchen", "Bath"]))
        assert out["missed_rooms"] == ["Hall"]

    @pytest.mark.parametrize("source", ["requested", "awaiting_cloud"])
    def test_a_guess_claims_nothing(self, source):
        out = mission_outcome(_record(rooms_source=source, last_cleaned_rooms=["Kitchen"]))
        assert out["missed_rooms"] == []
        assert out["type"] == "completed"

    def test_a_whole_home_run_has_no_requested_rooms_to_miss(self):
        out = mission_outcome(_record(scope="whole_home", last_cleaned_rooms=["Kitchen"]))
        assert out["missed_rooms"] == []

    def test_a_skipped_room_is_not_also_missed(self):
        out = mission_outcome(_record(skipped_rooms=["Hall"], last_cleaned_rooms=["Kitchen", "Bath"]))
        assert out["skipped_rooms"] == ["Hall"]
        assert out["missed_rooms"] == []


class TestRoomsToRetry:
    def test_in_the_order_the_mission_asked(self):
        record = _record(skipped_rooms=["Bath"], last_cleaned_rooms=["Hall"])
        assert rooms_to_retry(record) == ["Kitchen", "Bath"]

    def test_a_skipped_room_outside_the_request_comes_last(self):
        record = _record(scope="whole_home", zones=[], skipped_rooms=["Hall"])
        assert rooms_to_retry(record) == ["Hall"]

    def test_nothing_left_out(self):
        assert rooms_to_retry(_record()) == []
        assert rooms_to_retry(None) == []


class TestRoomsLeftOut:
    """4.9.1, Card I35: what the retry would clean, `[]` for nothing
    missing, None for not known."""

    @pytest.mark.parametrize(("fields", "rooms"), [
        ({}, []),
        ({"result": "stuck_and_resumed"}, []),
        ({"last_cleaned_rooms": ["Kitchen"]}, ["Hall", "Bath"]),
        ({"result": "cancelled", "last_cleaned_rooms": ["Kitchen"]}, ["Hall", "Bath"]),
        # Stopped in the last room: it counts as cleaned as far as it got,
        # so "all rooms cleaned" would be wrong.
        ({"result": "cancelled"}, None),
        ({"result": "stuck"}, None),
        ({"rooms_source": "awaiting_cloud"}, None),
        ({"rooms_source": "requested"}, None),
        # Skipped by command is known even while the cloud is awaited.
        ({"rooms_source": "awaiting_cloud", "skipped_rooms": ["Hall"]}, ["Hall"]),
        ({"scope": "whole_home", "zones": []}, None),
        ({"scope": "whole_home", "zones": [], "skipped_rooms": ["Hall"]}, ["Hall"]),
        ({"result": "in_progress"}, None),
        # Nothing cleaned: an answer from the cloud, none without it.
        ({"last_cleaned_rooms": [], "rooms_source": "cloud"}, ["Kitchen", "Hall", "Bath"]),
        ({"last_cleaned_rooms": []}, None),
    ])
    def test_each_case(self, fields, rooms):
        assert rooms_left_out(None, _record(**fields)) == rooms

    def test_no_mission(self):
        assert rooms_left_out(None, None) is None


class TestTheEventFollowsTheMissionEnd:
    """With Home Assistant's own bus."""

    @staticmethod
    def _entry(hass, record):
        entry = make_entry()
        entry.entry_id = "E1"
        entry.title = "Robo"
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.find_by_id = (
            lambda mid: record if mid == record.id else None
        )
        unloads = []
        entry.async_on_unload = unloads.append
        async_setup_mission_result(hass, entry)
        return entry, unloads

    @staticmethod
    def _collect(hass):
        seen = []
        hass.bus.async_listen("roomba_plus_mission_result", lambda e: seen.append(e.data))
        return seen

    async def test_it_fires_with_the_rooms(self, hass):
        _, unloads = self._entry(hass, _record(skipped_rooms=["Hall"], last_cleaned_rooms=["Kitchen"]))
        seen = self._collect(hass)
        hass.bus.async_fire("roomba_plus_mission_completed", {
            "entry_id": "E1", "mission_id": "m_1", "missions_added": 1,
        })
        await hass.async_block_till_done()
        (data,) = seen
        assert data["type"] == "completed_with_skips"
        assert data["skipped_rooms"] == ["Hall"]
        assert data["missed_rooms"] == ["Bath"]
        assert data["mission_id"] == "m_1"
        assert data["name"] == "Robo"
        unloads[0]()

    @pytest.mark.parametrize("payload", [
        {"entry_id": "OTHER", "mission_id": "m_1", "missions_added": 1},
        # A Prime backfill adds the whole history at once.
        {"entry_id": "E1", "mission_id": "m_1", "missions_added": 40},
        {"entry_id": "E1", "mission_id": "m_unknown", "missions_added": 1},
        {"entry_id": "E1", "missions_added": 1},
    ])
    async def test_nothing_for_another_robot_a_backfill_or_an_unknown_mission(self, hass, payload):
        _, unloads = self._entry(hass, _record())
        seen = self._collect(hass)
        hass.bus.async_fire("roomba_plus_mission_completed", payload)
        await hass.async_block_till_done()
        assert seen == []
        unloads[0]()


class TestLastError:
    """4.6.0: `last_error_code`/`last_error_at` on Prime, from the records."""

    def test_the_newest_mission_that_ended_in_error(self):
        from custom_components.roomba_plus.mission_result import last_error

        records = [
            record_of({"result": "unknown", "error_code": 48, "ended_at": "2026-11-01T10:00:00+00:00"}),
            record_of({"result": "completed", "error_code": 17, "ended_at": "2026-11-02T10:00:00+00:00"}),
            record_of({"result": "cancelled", "ended_at": "2026-11-03T10:00:00+00:00"}),
        ]
        assert last_error(records) == (48, "2026-11-01T10:00:00+00:00")
        assert last_error(records_of([{"result": "completed"}])) is None
        assert last_error(None) is None

    def test_noted_on_the_runtime_data_and_kept_without_a_newer_one(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.mission_result import note_last_error

        data = runtime_data(
            mission_store=SimpleNamespace(records=[
                record_of({"result": "error", "error_code": 3, "ended_at": "2026-06-01T10:00:00+00:00"}),
            ]),
            last_error_code=None, last_error_at=None, last_error_zone=None,
        )
        note_last_error(data)
        assert (data.last_error_code, data.last_error_at) == (3, "2026-06-01T10:00:00+00:00")
        data.mission_store.records = records_of([{"result": "completed"}])
        note_last_error(data)
        assert (data.last_error_code, data.last_error_at) == (3, "2026-06-01T10:00:00+00:00")


class TestPrimeRoomsLeftOut:
    """4.6.0, A5 on Prime: the requested region ids against the regions the
    timeline cleaned, named from the maps for the event and the retry."""

    RECORD = record_of({
        "id": "p_m1", "result": "completed", "scope": "rooms",
        "requested_region_ids": ["10", "11", "12"], "rooms_cleaned": ["10"],
    })

    def test_missed_regions(self):
        from custom_components.roomba_plus.mission_result import mission_outcome, rooms_to_retry

        outcome = mission_outcome(self.RECORD)
        assert outcome["type"] == "completed_with_skips"
        assert outcome["missed_rooms"] == ["11", "12"]
        assert rooms_to_retry(self.RECORD) == ["11", "12"]

    def test_named_from_the_maps(self):

        from custom_components.roomba_plus.mission_result import named_rooms

        data = runtime_data(prime_room_names={"11": "Hall"})
        assert named_rooms(data, self.RECORD, ["11", "12"]) == ["Hall", "12"]
        classic = record_of({"zones": ["Kitchen"], "result": "completed"})
        assert named_rooms(data, classic, ["Kitchen"]) == ["Kitchen"]

    def test_a_skip_in_a_whole_home_mission_is_named(self):
        """4.9.1: it asked for no room, and the skipped one was an id."""

        data = runtime_data(prime_room_names={"11": "Hall"})
        record = record_of({"result": "completed", "scope": "whole_home",
                  "rooms_cleaned": ["10"], "skipped_rooms": ["11"]})
        assert mission_outcome(record)["type"] == "completed_with_skips"
        assert rooms_left_out(data, record) == ["Hall"]

    def test_stopped_in_the_first_room_leaves_all_out(self):
        record = replace(self.RECORD, result="cancelled", rooms_cleaned=[])
        assert rooms_to_retry(record) == ["10", "11", "12"]

    def test_whole_home_prime_has_nothing_missed(self):
        from custom_components.roomba_plus.mission_result import mission_outcome

        outcome = mission_outcome(record_of({"result": "completed", "scope": "whole_home", "rooms_cleaned": ["10"]}))
        assert outcome["type"] == "completed"

    def test_the_room_only_for_a_mission_sent_to_one(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.mission_result import note_last_error

        one = record_of({"result": "unknown", "error_code": 48, "ended_at": "2026-06-01T10:00:00+00:00",
               "requested_region_ids": ["10"]})
        data = runtime_data(
            mission_store=SimpleNamespace(records=[one]),
            prime_room_names={"10": "Kitchen"},
            last_error_code=None, last_error_at=None, last_error_zone="old",
        )
        note_last_error(data)
        assert data.last_error_zone == "Kitchen"
        one.requested_region_ids = ["10", "11"]
        note_last_error(data)
        assert data.last_error_zone is None
