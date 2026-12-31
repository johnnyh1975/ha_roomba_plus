"""Sensors that read the cloud's missions: the last 30 days, Wi-Fi, and the health score."""
from __future__ import annotations


from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTime,
)
from homeassistant.core import callback
from homeassistant.helpers.typing import StateType

from homeassistant.util import dt as dt_util
from . import mission_statistics
from .const import SQFT_TO_M2, get_localized_error_entry
from .entity import IRobotEntity
from .mission_archive import MissionArchive
from .mission_record import MissionRecord
from .mission_store import MissionStore
from .models import RoombaConfigEntry
from .cloud_coordinator import IrobotCloudCoordinator
from .sensor_helpers import (
    _raw_wifi_floor,
    _raw_wifi_quality_pct,
    _raw_wifi_stability,
    _robot_health_plain_status,
)

_LOGGER = logging.getLogger("custom_components.roomba_plus.sensor")


@dataclass(frozen=True, kw_only=True)
class CloudHistorySensorDescription(SensorEntityDescription):
    """One sensor of the history."""
    value_fn: Callable[[dict[str, Any]], StateType]


def _mh_sqft_to_m2(history: dict[str, Any]) -> StateType:
    """The area of the missions the cloud sends, some 30. The whole life is `total_cleaned_area`."""
    sqft = (history.get("runtimeStats") or {}).get("sqft")
    if sqft is None:
        return None
    return cast('str | int | float | None', round(sqft / 10.764, 1))


def _mh_total_minutes(history: dict[str, Any]) -> StateType:
    """The minutes of these missions, not of the whole life."""
    stats = history.get("runtimeStats") or {}
    hr = stats.get("hr")
    mn = stats.get("min")
    if hr is None or mn is None:
        return None
    return cast('str | int | float | None', hr * 60 + mn)


def _mh_total_missions(history: dict[str, Any]) -> StateType:
    """All missions ever: a counter of the robot."""
    return (history.get("bbmssn") or {}).get("nMssn")


CLOUD_HISTORY_SENSORS: tuple[CloudHistorySensorDescription, ...] = (
    CloudHistorySensorDescription(
        key="recent_area_30d",
        translation_key="recent_area_30d",  # Locks entity_id slug to the key string,
        name="Recent cleaned area (30 d)",
        native_unit_of_measurement="m²",
        device_class=SensorDeviceClass.AREA,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Off by default: in "Cleaning analytics" too.
        entity_registry_enabled_default=False,
        value_fn=_mh_sqft_to_m2,
    ),
    CloudHistorySensorDescription(
        key="recent_time_30d",
        translation_key="recent_time_30d",  # Same fix — see recent_area_30d above.
        name="Recent cleaning time (30 d)",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Off by default: in "Cleaning analytics" too.
        entity_registry_enabled_default=False,
        value_fn=_mh_total_minutes,
    ),
    CloudHistorySensorDescription(
        key="lifetime_missions",
        translation_key="lifetime_missions",
        name="Missions – Lifetime",
        native_unit_of_measurement="missions",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_mh_total_missions,
    ),
)


def performance_attributes(
    records: list[MissionRecord], store: MissionStore | None
) -> dict[str, Any]:
    """What "Cleaning performance" shows beside its state. The streak is from the store."""
    if not records:
        return {}
    speed_trend, dirt_trend = (
        mission_statistics.cleaning_speed_trend(records), mission_statistics.dirt_trend(records)
    )
    attrs: dict[str, Any] = {
        "speed_m2_per_min": mission_statistics.cleaning_speed(records),
        "trend": speed_trend,
        "dirt_trend": dirt_trend,
        "dirt_cause": mission_statistics.dirt_cause(dirt_trend, speed_trend),
    }
    if store is not None:
        newest = next((r.sqft for r in records if r.sqft and r.sqft > 0), None)
        usual = store.p75_area(60)
        if newest is not None and usual:
            attrs["coverage_pct"] = round(float(newest) / usual * 100, 1)
        attrs["clean_streak"] = store.clean_streak()
    return {name: value for name, value in attrs.items() if value is not None}


def error_attributes(error: MissionRecord | None, *, prime: bool) -> dict[str, Any]:
    """When the last error was and what it means, in English."""
    if error is None:
        return {}
    code = error.error_code
    label = get_localized_error_entry(code, "en", prime=prime).get("label") if code else None
    attrs = {"error_time": mission_statistics.ended_at_utc(error), "error_label": label}
    return {name: value for name, value in attrs.items() if value}


def known_counts(**counts: int | None) -> dict[str, Any]:
    """Only the counts the missions gave: a missing one is not 0."""
    return {name: count for name, count in counts.items() if count is not None}


def per_charge_attributes(records: list[MissionRecord]) -> dict[str, Any]:
    """What "Missions – Per charge" shows beside its state."""
    figures = mission_statistics.per_charge(records)
    if figures is None:
        return {}
    return {
        "missions_30d": figures.missions,
        "mid_mission_recharges_30d": figures.recharges,
        "single_charge_pct": figures.without_recharge_pct,
    }


class CloudHistorySensor(IRobotEntity, SensorEntity):
    """A figure of the history, for all robots with an account. Changes when the cloud is read."""

    entity_description: CloudHistorySensorDescription

    def __init__(
        self,
        roomba: Any,
        blid: str,
        coordinator: IrobotCloudCoordinator,
        description: CloudHistorySensorDescription,
    ) -> None:
        super().__init__(roomba, blid)
        self.entity_description = description
        self._coordinator = coordinator
        self._attr_unique_id = f"{self.robot_unique_id}_cloud_{description.key}"

    @property
    def native_value(self) -> StateType:
        if not self._coordinator.data:
            return None
        history = self._coordinator.data.get("mission_history", {})
        return self.entity_description.value_fn(history)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Says that area and time are of the last missions, not of the whole life."""
        key = self.entity_description.key
        if key == "lifetime_missions":
            return {"source": "lifetime_counter_from_robot"}
        if key in ("recent_area_30d", "recent_time_30d"):
            return {
                "source": "recent_mission_window",
                "note": "Aggregated from recent mission history (~30 missions). "
                        "Not a lifetime total — use the local MQTT sensor "
                        "'Lifetime cleaned area' for the true value.",
            }
        return {}

    @property
    def available(self) -> bool:
        return (
            self._coordinator.last_update_success
            and self._coordinator.data is not None
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False

    async def async_added_to_hass(self) -> None:
        """Listen to the coordinator."""
        await super().async_added_to_hass()

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self._coordinator.async_add_listener(_on_coordinator_update)
        )
class _ConsolidatedCloudSensor(IRobotEntity, SensorEntity):
    """Base of the sensors with one state and several figures beside it."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        roomba: Any,
        blid: str,
        coordinator: IrobotCloudCoordinator,
        config_entry: RoombaConfigEntry,
    ) -> None:
        super().__init__(roomba, blid)
        self._coordinator = coordinator
        self._config_entry = config_entry

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # updated by cloud coordinator only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(self._coordinator.async_add_listener(_on_coordinator_update))

    @property
    def available(self) -> bool:
        return (
            self._config_entry.runtime_data.has_cloud
            and self._coordinator.last_update_success
            and self._coordinator.data is not None
        )


class RoombaCleaningPerformanceSensor(_ConsolidatedCloudSensor):
    """Completed missions in %, with speed, trends and streak."""

    entity_description = SensorEntityDescription(
        key="cleaning_performance",
        name="Cleaning performance",
        translation_key="cleaning_performance",
    )
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_cleaning_performance"

    @property
    def native_value(self) -> StateType:
        return mission_statistics.completion_rate(self._coordinator.missions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = self._coordinator.missions
        attrs = performance_attributes(records, self._config_entry.runtime_data.mission_store)
        if records:
            # For the health score.
            self._config_entry.runtime_data.cleaning_speed_trend_value = attrs["trend"]
        return attrs


class RoombaCleaningAnalytics30dSensor(_ConsolidatedCloudSensor):
    """Area in m², with time, dirt and recharging."""

    entity_description = SensorEntityDescription(
        key="cleaning_analytics_30d",
        name="Cleaning analytics (30 days)",
        translation_key="cleaning_analytics_30d",
    )
    _attr_native_unit_of_measurement = "m²"
    _attr_device_class = SensorDeviceClass.AREA
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_cleaning_analytics_30d"

    @property
    def _runtime_stats(self) -> dict[str, Any]:
        """The totals, which are under `mission_history`."""
        history = (self._coordinator.data or {}).get("mission_history") or {}
        return history.get("runtimeStats") or {}

    @property
    def native_value(self) -> StateType:
        sqft = self._runtime_stats.get("sqft")
        if sqft is None:
            return None
        return round(float(sqft) * SQFT_TO_M2, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        stats = self._runtime_stats
        hr = stats.get("hr")
        mn = stats.get("min")
        if hr is not None and mn is not None:
            attrs["time_h"] = round((hr * 60 + mn) / 60, 1)
        records = self._coordinator.missions
        if records:
            dd = mission_statistics.dirt_density(records)
            if dd is not None:
                attrs["dirt_density"] = dd
            rf = mission_statistics.recharge_share(records)
            if rf is not None:
                attrs["recharge_pct"] = rf
        return attrs


class RoombaWifiHealthSensor(_ConsolidatedCloudSensor):
    """The mean quality of the Wi-Fi in %, with its steadiness and the weakest level seen.

    Why: docs/development/figures.md#wi-fi-the-first-number-is-the-strongest
    """

    entity_description = SensorEntityDescription(
        key="wifi_health",
        name="Wi-Fi – Health",
        translation_key="wifi_health",
    )
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_wifi_health"

    @property
    def native_value(self) -> StateType:
        return _raw_wifi_quality_pct(self._coordinator.missions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        stab = _raw_wifi_stability(self._coordinator.missions)
        if stab is not None:
            attrs["stability_pct"] = stab
        floor = _raw_wifi_floor(self._coordinator.missions)
        if floor is not None:
            attrs["weakest_bucket_observed"] = floor
        return attrs


class RoombaEventCounts30dSensor(_ConsolidatedCloudSensor):
    """The last error code, with the counts of recharges, emptyings and dirt."""

    entity_description = SensorEntityDescription(
        key="event_counts_30d",
        name="Event counts (30 days)",
        translation_key="event_counts_30d",
    )

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_event_counts_30d"

    @property
    def native_value(self) -> StateType:
        error = mission_statistics.last_error(self._coordinator.missions)
        return error.error_code if error is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = self._coordinator.missions
        if not records:
            return {}
        return {
            **known_counts(
                recharges=mission_statistics.recharges(records),
                evacuations=mission_statistics.evacuations(records),
                dirt_events=mission_statistics.dirt_events(records),
            ),
            **error_attributes(mission_statistics.last_error(records), prime=False),
        }


class RoombaRobotHealthSensor(IRobotEntity, SensorEntity):
    """One figure from 0 to 100. Unknown under 20 missions or with fewer than three parts.

    No diagnostic one: it is what people look at first.
    Why: docs/development/figures.md#the-two-scores
    """

    entity_description = SensorEntityDescription(
        key="robot_health_score",
        name="Robot health score",
        translation_key="robot_health_score",
    )
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = None   # Main entity — deliberate per L8 spec

    def __init__(
        self,
        roomba: Any,
        blid: str,
        coordinator: IrobotCloudCoordinator | None,
        config_entry: RoombaConfigEntry,
    ) -> None:
        # None on Prime: the mission store reports changes there.
        super().__init__(roomba, blid, config_entry)
        self._coordinator = coordinator
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_robot_health_score"

    def _score_and_breakdown(self) -> tuple[float | None, dict[str, Any]]:
        """(score, parts), worked out once for state and attributes."""
        data = self._config_entry.runtime_data
        ms  = data.mission_store
        rps = data.robot_profile_store

        if ms is None or rps is None:
            return None, {}

        records_30d = ms.query(30)
        if len(records_30d) < 20:
            return None, {}

        bat_retention = data.battery_retention_value

        gs = data.grid_store
        nav_ratio = rps.coverage_ratio(
            gs.edge_coverage_ratio() if gs is not None else None
        )

        trend = data.cleaning_speed_trend_value

        consecutive_anom = ms.consecutive_anomalous

        from .mission_store import MissionStore as _MS
        stuck_count = sum(
            1 for r in records_30d
            if r.result in _MS.STUCK_RESULTS
        )
        stuck_rate = stuck_count / len(records_30d) if records_30d else None

        score, breakdown = rps.compute_health_score(
            battery_retention_pct=bat_retention,
            nav_efficiency_ratio=nav_ratio,
            cleaning_speed_trend=trend,
            consecutive_anomalous=consecutive_anom,
            stuck_rate_30d=stuck_rate,
        )

        # Once a day, however often it is called.
        if score is not None:
            rps.record_health_score(score, dt_util.now().date().isoformat())

        return score, breakdown

    @property
    def native_value(self) -> StateType:
        score, _ = self._score_and_breakdown()
        return score

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The parts, and advice for the weakest."""
        _, breakdown = self._score_and_breakdown()
        if not breakdown:
            return {}
        status_text, recommendation = _robot_health_plain_status(self.hass, breakdown)
        return {
            **breakdown,
            "status_text": status_text,
            "recommendation": recommendation,
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # updated by cloud coordinator only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._coordinator is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self._coordinator.async_add_listener(_on_coordinator_update)
        )


class RoombaHealthScoreTrendSensor(IRobotEntity, SensorEntity):
    """The trend of the score against the robot's own past. Unknown until there is enough of it.

    Why: docs/development/figures.md#a-robot-is-compared-with-itself
    """

    entity_description = SensorEntityDescription(
        key="health_score_trend",
        name="Health score trend",
        translation_key="health_score_trend",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        roomba: Any,
        blid: str,
        coordinator: IrobotCloudCoordinator | None,
        config_entry: RoombaConfigEntry,
    ) -> None:
        # None on Prime: the mission store reports changes there.
        super().__init__(roomba, blid, config_entry)
        self._coordinator = coordinator
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_health_score_trend"

    @property
    def _rps(self) -> Any | None:
        return self._config_entry.runtime_data.robot_profile_store

    @property
    def native_value(self) -> StateType:
        rps = self._rps
        if rps is None:
            return None
        return cast('str | int | float | None', rps.health_score_trend())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rps = self._rps
        if rps is None:
            return {}
        from .robot_profile_store import (
            _HEALTH_SCORE_REFERENCE_EXCLUSION_DAYS,
            _HEALTH_SCORE_BASELINE_MIN_DAYS,
        )
        days_recorded = len(rps.health_score_history)
        min_days_needed = _HEALTH_SCORE_REFERENCE_EXCLUSION_DAYS + _HEALTH_SCORE_BASELINE_MIN_DAYS
        return {
            "baseline_ready": rps.health_score_baseline_ready,
            "days_recorded": days_recorded,
            # So that nobody has to know and subtract.
            "days_until_ready": max(0, min_days_needed - days_recorded),
            "baseline_score": (
                round(rps.health_score_baseline, 1)
                if rps.health_score_baseline is not None else None
            ),
            "declining_days": rps.health_score_declining_days(),
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # updated by cloud coordinator only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._coordinator is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self._coordinator.async_add_listener(_on_coordinator_update)
        )
def _channel_to_band(channel: int | None) -> str | None:
    """The band of a channel."""
    if channel is None:
        return None
    if 1 <= channel <= 13:
        return "2.4 GHz"
    if 36 <= channel <= 177:
        return "5 GHz"
    return None


class _ArchiveSensor(_ConsolidatedCloudSensor):
    """Base of the sensors that read the archive, from five missions on."""

    @property
    def _archive(self) -> MissionArchive | None:
        archive: MissionArchive | None = self._config_entry.runtime_data.mission_archive
        return archive

    @property
    def available(self) -> bool:
        arc = self._archive
        return (
            super().available
            and arc is not None
            and arc.record_count >= 5
        )


class RoombaWifiLastChannelSensor(_ArchiveSensor):
    """The last channel."""

    entity_description = SensorEntityDescription(
        key="wifi_last_channel",
        name="Wi-Fi – Last channel",
        translation_key="wifi_last_channel",
        entity_registry_enabled_default=False,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_wifi_last_channel"

    @property
    def native_value(self) -> Any:
        arc = self._archive
        if arc is None:
            return None
        latest = arc.latest
        return latest.wifi_channel if latest is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        arc = self._archive
        if arc is None:
            return {}
        latest = arc.latest
        if latest is None:
            return {}
        band = _channel_to_band(latest.wifi_channel)
        return {"band": band} if band else {}


class RoombaWifiChannelStabilitySensor(_ArchiveSensor):
    """How many of the last 30 missions were on the most used channel, in %."""

    entity_description = SensorEntityDescription(
        key="wifi_channel_stability",
        name="Wi-Fi – Channel stability",
        translation_key="wifi_channel_stability",
        entity_registry_enabled_default=False,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_wifi_channel_stability"

    @property
    def native_value(self) -> Any:
        arc = self._archive
        if arc is None:
            return None
        series = arc.wifi_channel_series(30)
        if not series:
            return None
        dominant_count = Counter(series).most_common(1)[0][1]
        return round(dominant_count / len(series) * 100, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        arc = self._archive
        if arc is None:
            return {}
        series = arc.wifi_channel_series(30)
        if not series:
            return {}
        dominant_ch, dominant_count = Counter(series).most_common(1)[0]
        return {
            "dominant_channel": dominant_ch,
            "dominant_channel_band": _channel_to_band(dominant_ch),
            "sample_count": len(series),
        }


class RoombaMissionsPerChargeSensor(_ArchiveSensor):
    """Missions per charge over 30 days: missions / (1 + recharges during them)."""

    entity_description = SensorEntityDescription(
        key="missions_per_charge",
        name="Missions – Per charge",
        translation_key="missions_per_charge",
        entity_registry_enabled_default=False,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, coordinator: Any, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, coordinator, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_missions_per_charge"

    @property
    def _recent(self) -> list[MissionRecord]:
        return self._archive.recent(30) if self._archive is not None else []

    @property
    def native_value(self) -> StateType:
        figures = mission_statistics.per_charge(self._recent)
        return figures.missions_per_charge if figures is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return per_charge_attributes(self._recent)
