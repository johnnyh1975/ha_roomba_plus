"""Mission analytics on Prime, from the mission store (4.8-7).

Classic computes these four sensors from the records of its cloud
mission history. A Prime robot has no such history, but every mission
it ran is in the mission store, with the fields the Classic formulas
read under other names. `window_records` renames them, so the formulas
in sensor_cloud are the ones both generations use, and the entities
keep Classic's keys, names and attributes.

What Prime does not report is left out instead of guessed:

- the number of recharges during a mission: Prime gives the minutes, so
  a mission with recharge minutes counts as one recharge in *Missions –
  Per charge*, and *Event counts* has no `recharges`;
- a Clean Base's evacuations are reported, a mission's dirt events too.

All four re-read the store on its change signal (entity.py), like the
other mission sensors.
"""
from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .mission_record import MissionRecord
from .const import SQFT_TO_M2, get_localized_error_entry
from .entity import IRobotEntity
from .sensor_cloud import (
    _classify_dirt_cause,
    _raw_cleaning_speed,
    _raw_cleaning_speed_trend,
    _raw_completion_rate,
    _raw_dirt_density,
    _raw_dirt_density_trend,
    _raw_dirt_events,
    _raw_evacuations,
    _raw_recharge_fraction,
)

if TYPE_CHECKING:
    from .mission_store import MissionStore

WINDOW_DAYS = 30

#: Mission store results in the words of the Classic cloud history.
_CLASSIFIED = {
    "completed": "completed",
    "stuck_and_resumed": "completed",
    "stuck": "stuck",
    "stuck_and_abandoned": "stuck",
}


def _epoch(value: Any) -> float | None:
    parsed = dt_util.parse_datetime(value) if isinstance(value, str) else None
    return parsed.timestamp() if parsed is not None else None


def raw_record(record: MissionRecord) -> dict[str, Any]:
    """One mission store record in the shape of a Classic cloud record."""
    duration = record.duration_min
    recharge = record.recharge_min
    run = None
    if duration is not None:
        run = float(duration) - float(recharge or 0) - float(record.paused_min or 0)
    return {
        "classified_result": _CLASSIFIED.get(str(record.result), str(record.result)),
        "sqft": record.area_sqft,
        "durationM": duration,
        "runM": run if run is not None and run >= 0 else None,
        "chrgM": recharge,
        "dirt": record.dirt,
        "evacs": record.evac_count,
        "pauseId": record.error_code,
        "timestamp": _epoch(record.ended_at),
        "startTime": _epoch(record.started_at),
    }


def window_records(store: MissionStore | None, days: int = WINDOW_DAYS) -> list[dict[str, Any]]:
    """The last `days` of missions, newest first, as the formulas want."""
    if store is None:
        return []
    return [raw_record(r) for r in reversed(store.query(days))]


class _PrimeAnalyticsSensor(IRobotEntity, SensorEntity):
    """Reads the mission store of a Prime robot."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(self, blid: str, config_entry: Any) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{self.entity_description.key}"

    @property
    def _store(self) -> Any:
        return getattr(self._config_entry.runtime_data, "mission_store", None)

    @property
    def _records(self) -> list[dict[str, Any]]:
        return window_records(self._store)


class PrimeCleaningPerformanceSensor(_PrimeAnalyticsSensor):
    """Completion rate of the last 30 days, with speed, trends and streak."""

    entity_description = SensorEntityDescription(
        key="cleaning_performance", translation_key="cleaning_performance",
    )
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> StateType:
        return _raw_completion_rate(self._records)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = self._records
        attrs: dict[str, Any] = {}
        if not records:
            return attrs
        speed = _raw_cleaning_speed(records)
        if speed is not None:
            attrs["speed_m2_per_min"] = speed
        trend = _raw_cleaning_speed_trend(records)
        if trend is not None:
            attrs["trend"] = trend
        # The robot health score reads it (4.8-8), as on Classic.
        self._config_entry.runtime_data.cleaning_speed_trend_value = (
            str(trend) if trend is not None else None
        )
        dirt_trend = _raw_dirt_density_trend(records)
        if dirt_trend is not None:
            attrs["dirt_trend"] = dirt_trend
            if dirt_trend == "rising" and trend is not None:
                attrs["dirt_cause"] = _classify_dirt_cause(str(dirt_trend), str(trend))
        store = self._store
        recent_sqft = next((r["sqft"] for r in records if r.get("sqft")), None)
        p75 = store.p75_area(60)
        if recent_sqft is not None and p75:
            attrs["coverage_pct"] = round(float(recent_sqft) / p75 * 100, 1)
        streak = store.clean_streak()
        if streak is not None:
            attrs["clean_streak"] = streak
        return attrs


class PrimeCleaningAnalytics30dSensor(_PrimeAnalyticsSensor):
    """Area cleaned in the last 30 days, with time, dirt and recharge."""

    entity_description = SensorEntityDescription(
        key="cleaning_analytics_30d", translation_key="cleaning_analytics_30d",
    )
    _attr_native_unit_of_measurement = "m²"
    _attr_device_class = SensorDeviceClass.AREA
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> StateType:
        areas = [float(r["sqft"]) for r in self._records if r.get("sqft") is not None]
        if not areas:
            return None
        return round(sum(areas) * SQFT_TO_M2, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = self._records
        attrs: dict[str, Any] = {}
        minutes = [float(r["durationM"]) for r in records if r.get("durationM") is not None]
        if minutes:
            attrs["time_h"] = round(sum(minutes) / 60, 1)
        density = _raw_dirt_density(records)
        if density is not None:
            attrs["dirt_density"] = density
        recharge = _raw_recharge_fraction(records)
        if recharge is not None:
            attrs["recharge_pct"] = recharge
        return attrs


class PrimeEventCounts30dSensor(_PrimeAnalyticsSensor):
    """The last error of the last 30 days, with evacuations and dirt events."""

    entity_description = SensorEntityDescription(
        key="event_counts_30d", translation_key="event_counts_30d",
    )

    def _last_error(self) -> dict[str, Any] | None:
        for r in self._records:
            if r["classified_result"] == "stuck" and r.get("pauseId"):
                return r
        return None

    @property
    def native_value(self) -> StateType:
        last = self._last_error()
        return int(last["pauseId"]) if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = self._records
        attrs: dict[str, Any] = {}
        if not records:
            return attrs
        if any(r.get("evacs") is not None for r in records):
            attrs["evacuations"] = _raw_evacuations(records)
        if any(r.get("dirt") is not None for r in records):
            attrs["dirt_events"] = _raw_dirt_events(records)
        last = self._last_error()
        if last is not None:
            if last.get("timestamp"):
                attrs["error_time"] = datetime.datetime.fromtimestamp(
                    last["timestamp"], tz=datetime.UTC
                ).isoformat()
            label = get_localized_error_entry(last["pauseId"], "en", prime=True).get("label")
            if label:
                attrs["error_label"] = label
        return attrs


class PrimeMissionsPerChargeSensor(_PrimeAnalyticsSensor):
    """Missions per charge in the last 30 days.

    Prime reports how long a mission recharged, not how often: a mission
    with recharge minutes counts as one recharge.
    """

    entity_description = SensorEntityDescription(
        key="missions_per_charge", translation_key="missions_per_charge",
        entity_registry_enabled_default=False,
    )
    _attr_state_class = SensorStateClass.MEASUREMENT

    def _counts(self) -> tuple[int, int]:
        records = self._records
        recharged = sum(1 for r in records if (r.get("chrgM") or 0) > 0)
        return len(records), recharged

    @property
    def native_value(self) -> StateType:
        total, recharged = self._counts()
        if not total:
            return None
        return round(total / (1 + recharged), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        total, recharged = self._counts()
        if not total:
            return {}
        return {
            "missions_30d": total,
            "mid_mission_recharges_30d": recharged,
            "single_charge_pct": round((total - recharged) / total * 100, 1),
        }

