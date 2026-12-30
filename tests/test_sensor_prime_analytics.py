"""Mission analytics on Prime from the mission store (4.8-7)."""
from __future__ import annotations

from tests.config_entries import make_entry
import datetime
from unittest.mock import MagicMock

import pytest

from custom_components.roomba_plus.mission_store import MissionStore
from custom_components.roomba_plus.sensor_prime_analytics import (
    PrimeCleaningAnalytics30dSensor,
    PrimeCleaningPerformanceSensor,
    PrimeEventCounts30dSensor,
    PrimeMissionsPerChargeSensor,
    as_measured,
    window_records,
)
from tests.mission_records import record_of


def _record(n: int, days_ago: float, result: str = "completed", **fields) -> dict:
    end = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days_ago)
    return record_of({
        "id": f"p_{n}",
        "started_at": (end - datetime.timedelta(minutes=60)).isoformat(),
        "ended_at": end.isoformat(),
        "result": result,
        "duration_min": 60,
        **fields,
    })


PRIME_ANALYTICS_SENSORS = (
    PrimeCleaningPerformanceSensor,
    PrimeCleaningAnalytics30dSensor,
    PrimeEventCounts30dSensor,
    PrimeMissionsPerChargeSensor,
)


def _entry(*records: dict) -> MagicMock:
    store = MissionStore()
    for record in records:
        assert store.append_validated(record)
    entry = make_entry()
    entry.runtime_data.mission_store = store
    return entry


class TestAsMeasured:
    def test_the_figures_prime_does_not_report_are_worked_out(self):
        record = _record(1, 1, area_sqft=500, recharge_min=20, paused_min=5)
        measured = as_measured(record)
        assert measured.sqft == 500 and measured.run_min == 35
        assert record.sqft is None and record.run_min is None, "the store's own stays"

    def test_more_pauses_than_minutes_leave_the_time_unknown(self):
        assert as_measured(_record(1, 1, paused_min=90)).run_min is None

    @pytest.mark.parametrize(("result", "expected"), [
        ("completed", "completed"), ("stuck_and_resumed", "completed"),
        ("stuck", "stuck"), ("stuck_and_abandoned", "stuck"), ("cancelled", "cancelled"),
    ])
    def test_results_read_as_the_cloud_history_reads_them(self, result, expected):
        assert as_measured(_record(1, 1, result)).result == expected

    def test_the_window_is_30_days_newest_first(self):
        entry = _entry(_record(1, 40), _record(2, 5), _record(3, 1))
        store = entry.runtime_data.mission_store
        stamps = [r.end_ts for r in window_records(store)]
        assert len(stamps) == 2 and stamps[0] > stamps[1]


class TestTheSensors:
    def test_each_keeps_the_classic_key_and_id(self):
        entry = _entry()
        for cls in PRIME_ANALYTICS_SENSORS:
            sensor = cls("0123456789ABCDEF", entry)
            key = cls.entity_description.key
            assert sensor.unique_id == f"roomba_plus_0123456789ABCDEF_{key}"
            assert sensor.translation_key == key

    def test_an_empty_store_gives_no_values(self):
        entry = _entry()
        for cls in PRIME_ANALYTICS_SENSORS:
            sensor = cls("B", entry)
            assert sensor.native_value is None
            assert sensor.extra_state_attributes == {}

    def test_performance(self):
        entry = _entry(
            _record(1, 3, area_sqft=400),
            _record(2, 2, "stuck", area_sqft=200),
            _record(3, 1, area_sqft=400),
        )
        sensor = PrimeCleaningPerformanceSensor("B", entry)
        assert sensor.native_value == pytest.approx(66.7)
        attrs = sensor.extra_state_attributes
        assert attrs["speed_m2_per_min"] == pytest.approx(round(400 * 0.09290304 / 60, 2))
        assert "clean_streak" in attrs

    def test_analytics(self):
        entry = _entry(
            _record(1, 2, area_sqft=1000, dirt=10, recharge_min=6),
            _record(2, 1, area_sqft=1000, dirt=30),
        )
        sensor = PrimeCleaningAnalytics30dSensor("B", entry)
        assert sensor.native_value == pytest.approx(185.8)
        attrs = sensor.extra_state_attributes
        assert attrs["time_h"] == 1.9, "without the 6 minutes of recharging, as on Classic"
        assert attrs["recharge_pct"] == 10.0
        assert "dirt_density" in attrs

    def test_event_counts_name_the_last_stuck_error(self):
        entry = _entry(
            _record(1, 3, "stuck", error_code=17, evacuations=1, dirt=2),
            _record(2, 2, "stuck", error_code=48, evacuations=0, dirt=3),
            _record(3, 1, "completed", evacuations=1),
        )
        sensor = PrimeEventCounts30dSensor("B", entry)
        assert sensor.native_value == 48
        attrs = sensor.extra_state_attributes
        assert attrs["evacuations"] == 2 and attrs["dirt_events"] == 5
        assert "error_time" in attrs
        assert "recharges" not in attrs  # Prime says how long, not how often

    def test_a_failed_mission_is_an_error_even_if_it_was_not_stuck(self):
        sensor = PrimeEventCounts30dSensor("B", _entry(
            _record(1, 3, "stuck", error_code=17), _record(2, 1, "error", error_code=48),
        ))
        assert sensor.native_value == 48

    def test_missions_per_charge_counts_a_recharged_mission_once(self):
        entry = _entry(
            _record(1, 3, recharge_min=30), _record(2, 2), _record(3, 1),
        )
        sensor = PrimeMissionsPerChargeSensor("B", entry)
        assert sensor.native_value == 1.5
        assert sensor.extra_state_attributes == {
            "missions_30d": 3, "mid_mission_recharges_30d": 1, "single_charge_pct": 66.7,
        }

