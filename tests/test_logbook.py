"""v2.9.0 LOGBOOK — logbook.py describer function tests.

No prior tests existed (the file is new in v2.9.0). Tests call the
describe_* closures directly by capturing them via a fake
async_describe_event collector, rather than spinning up the real
homeassistant.components.logbook integration (consistent with this test
suite's general avoidance of the full real-hass machinery).
"""
from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.roomba_plus.const import DOMAIN, EVENT_MAINTENANCE_RESET, EVENT_MISSION_COMPLETED, EVENT_STUCK
from custom_components.roomba_plus.logbook import async_describe_events
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest


def _collect_describers() -> dict[str, callable]:
    """Call async_describe_events() and capture the registered describers,
    keyed by event_type, instead of by relying on the real logbook
    integration's registration plumbing."""
    described: dict[str, callable] = {}

    def _capture(domain: str, event_type: str, describer) -> None:
        assert domain == DOMAIN
        described[event_type] = describer

    async_describe_events(MagicMock(), _capture)
    return described


def _event(data: dict) -> MagicMock:
    e = MagicMock()
    e.data = data
    return e


class TestDescribeMissionCompleted:
    def setup_method(self):
        self.describe = _collect_describers()[EVENT_MISSION_COMPLETED]

    def test_completed_no_extras(self):
        result = self.describe(_event({"name": "Roomba 980", "result": "completed"}))
        assert result["name"] == "Roomba 980"
        assert result["message"] == "finished cleaning"

    def test_completed_with_rooms_and_area(self):
        result = self.describe(_event({
            "name": "Roomba 980", "result": "completed",
            "rooms_cleaned": 2, "area_sqft": 250,
        }))
        assert result["message"] == "finished cleaning (2 rooms, 250 sqft)"

    def test_singular_room(self):
        result = self.describe(_event({
            "name": "Roomba 980", "result": "completed", "rooms_cleaned": 1,
        }))
        assert "1 room" in result["message"]
        assert "1 rooms" not in result["message"]

    def test_stuck_result(self):
        result = self.describe(_event({
            "name": "Roomba 980", "result": "stuck", "stuck_count": 1,
        }))
        assert "got stuck while cleaning" in result["message"]
        assert "1 stuck event" in result["message"]

    def test_unknown_result_falls_back_gracefully(self):
        result = self.describe(_event({"name": "Roomba 980", "result": "something_new"}))
        assert "something_new" in result["message"]

    def test_missing_name_falls_back(self):
        result = self.describe(_event({"result": "completed"}))
        assert result["name"] == "Roomba+"

    def test_zero_rooms_cleaned_not_mentioned(self):
        """rooms_cleaned=0 (NONE-tier robot, no zone data) shouldn't render
        as a nonsensical '0 rooms' detail."""
        result = self.describe(_event({
            "name": "Roomba 980", "result": "completed", "rooms_cleaned": 0,
        }))
        assert "room" not in result["message"]


class TestDescribeMaintenanceReset:
    def setup_method(self):
        self.describe = _collect_describers()[EVENT_MAINTENANCE_RESET]

    def test_with_hours(self):
        result = self.describe(_event({
            "name": "Roomba 980", "component": "filter", "hours": 142,
        }))
        assert result["name"] == "Roomba 980"
        assert result["message"] == "filter reset at 142h"

    def test_without_hours(self):
        result = self.describe(_event({
            "name": "Roomba 980", "component": "wheel", "hours": None,
        }))
        assert result["message"] == "wheel cleaning reset"

    def test_pad_label(self):
        result = self.describe(_event({
            "name": "Braava M6", "component": "pad", "hours": 30,
        }))
        assert "mop pad" in result["message"]

    def test_unknown_component_falls_back_to_raw_value(self):
        result = self.describe(_event({
            "name": "Roomba 980", "component": "something_new", "hours": None,
        }))
        assert "something_new" in result["message"]


class TestDescribeStuck:
    """v3.2.0 STUCK-CONTEXT — describe_stuck shares wording with the
    push-notification-facing EVENT_STUCK payload, same dual-use pattern
    as EVENT_MISSION_COMPLETED."""

    def setup_method(self):
        self.describe = _collect_describers()[EVENT_STUCK]

    def test_basic_message(self):
        result = self.describe(_event({"name": "Roomba 980"}))
        assert result["name"] == "Roomba 980"
        assert result["message"] == "got stuck"

    def test_includes_room_when_known(self):
        result = self.describe(_event({
            "name": "Roomba 980", "last_room": "Kitchen",
        }))
        assert "Kitchen" in result["message"]

    def test_includes_minutes_when_known(self):
        result = self.describe(_event({
            "name": "Roomba 980", "last_room": "Kitchen", "minutes_stuck": 5,
        }))
        assert result["message"] == "got stuck — Kitchen, 5 min"

    def test_no_room_no_dash(self):
        result = self.describe(_event({
            "name": "Roomba 980", "minutes_stuck": 5,
        }))
        assert "—" not in result["message"]

    def test_falls_back_to_roomba_plus_name(self):
        result = self.describe(_event({}))
        assert result["name"] == "Roomba+"


class TestRegistersAllEvents:
    def test_all_event_types_registered(self):
        from custom_components.roomba_plus.const import (
            EVENT_CANCELLATION_RECURRENCE,
            EVENT_CLOUD_STALE,
            EVENT_ERROR_RECURRENCE,
            EVENT_MAP_DRIFT_DETECTED,
            EVENT_MAP_RETRAIN_IN_PROGRESS,
            EVENT_MISSION_ANOMALY,
            EVENT_MISSION_REASSESSED,
            EVENT_MIXED_SCHEDULE,
            EVENT_SCHEDULE_SUBOPTIMAL,
            EVENT_STUCK_PATTERN,
        )
        described = _collect_describers()
        assert EVENT_MISSION_COMPLETED in described
        assert EVENT_MAINTENANCE_RESET in described
        assert EVENT_STUCK in described
        # v3.5.0 Repairs redesign — signals demoted from Repair Issue to event
        assert EVENT_ERROR_RECURRENCE in described
        assert EVENT_CANCELLATION_RECURRENCE in described
        assert EVENT_STUCK_PATTERN in described
        assert EVENT_MISSION_ANOMALY in described
        assert EVENT_MIXED_SCHEDULE in described
        assert EVENT_SCHEDULE_SUBOPTIMAL in described
        assert EVENT_MAP_DRIFT_DETECTED in described
        assert EVENT_MAP_RETRAIN_IN_PROGRESS in described
        assert EVENT_CLOUD_STALE in described
        # 4.5.0 -- a Classic mission's second verdict from the cloud's numbers
        assert EVENT_MISSION_REASSESSED in described
        assert len(described) == 13


# ── formerly tests/test_coverage_mid_gaps.py ────────────────────────────────────
#
# Mid-sized coverage gaps — quality scale, test-coverage (Silver).
#
# Error branches and fallbacks: bad cloud values, missing fields, foreign
# entities. Each test pins what the branch protects against.

def _describers_by_name():
    from tests.test_logbook import _collect_describers

    return {fn.__name__: fn for fn in _collect_describers().values()}


def _ev(data):
    return SimpleNamespace(data=data)


class TestLogbookDescribers:
    """Nine event types had no test. Each entry must name the robot (or
    fall back to 'Roomba+') and carry the detail that makes it useful."""

    CASES = {
        "describe_error_recurrence": ({"label": "Wheel stuck", "count": 4, "room": "Kitchen"},
                                      ["Wheel stuck", "4", "Kitchen"]),
        "describe_cancellation_recurrence": ({"count": 3}, ["3"]),
        "describe_stuck_pattern": ({"room": "Hall", "count": 5}, ["Hall"]),
        "describe_mission_anomaly": ({"kind": "duration"}, []),
        "describe_mission_reassessed": ({"recommended_action": "Check for a spill."},
                                        ["Check for a spill."]),
        "describe_mixed_schedule": ({}, []),
        "describe_schedule_suboptimal": ({"days": ["Mon", "Thu"]}, ["Mon"]),
        "describe_map_drift_detected": ({}, []),
        "describe_map_retrain_in_progress": ({}, []),
        "describe_cloud_stale": ({"hours": 30}, []),
    }

    @pytest.mark.parametrize("name", sorted(CASES))
    def test_a_named_robot_is_named(self, name):
        data, fragments = self.CASES[name]
        entry = _describers_by_name()[name](_ev({**data, "name": "Robbie"}))
        assert entry["name"] == "Robbie"
        assert isinstance(entry["message"], str) and entry["message"]
        for frag in fragments:
            assert frag in entry["message"], (name, entry["message"])

    @pytest.mark.parametrize("name", sorted(CASES))
    def test_an_unnamed_robot_falls_back(self, name):
        entry = _describers_by_name()[name](_ev(dict(self.CASES[name][0])))
        assert entry["name"] == "Roomba+"

    def test_a_mission_ended_on_its_battery_says_so(self):
        """Not "cancelled the mission": the user did not (review of
        4.9.0b5, C2)."""
        entry = _describers_by_name()["describe_mission_completed"](
            _ev({"name": "Robbie", "result": "cancelled", "ended_by": "low_battery"}))
        assert "low battery" in entry["message"]
        assert "cancelled" not in entry["message"]

    def test_an_unknown_location_is_not_appended(self):
        entry = _describers_by_name()["describe_error_recurrence"](
            _ev({"label": "Cliff", "count": 2, "room": "unknown location"}))
        assert "unknown location" not in entry["message"]
