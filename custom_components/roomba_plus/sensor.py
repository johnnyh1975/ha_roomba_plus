"""Makes the sensors of an entry. Their classes are in the modules `sensor_*`.

They are imported here for the modules and tests that take them from this one.
"""
from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,  # noqa: F401 — for the tests
    SensorEntity,
    SensorStateClass,  # noqa: F401 — for the tests
)
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
# For tests that replace them here.
from homeassistant.helpers import issue_registry as ir  # noqa: F401 — for the tests
from homeassistant.util import dt as dt_util  # noqa: F401 — for the tests

from .mission_status import MissionStatus
from .reported_state import roomba_reported_state
from .entity_cleanup import async_remove_stale_entities
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import (
    CARE_ENTITY_KEYS,
    CONF_CORRELATION_ENTITIES,
    care_reminders_enabled,
    CONF_REGION_SENSORS,
    DEFAULT_REGION_SENSORS,
)
from .prime_room_map import SIGNAL_PRIME_ROOM_NAMES
from .entity import IRobotEntity
from .maintenance_model import LEVEL_DUE, LEVEL_OVERDUE, LEVEL_SOON, LEVELS
from .obstacle_review import RoombaObstacleReviewSensor
from .models import ConnectionType, RoombaConfigEntry
from .sensor_prime import (
    STATS_SENSORS,
    PrimeBatterySensor,
    PrimeConnectionHealthSensor,
    PrimeStreamSeenSensor,
    PrimeCleaningModeSensor,
    PrimeDetectedPadSensor,
    PrimeDockStatusSensor,
    PrimeErrorSensor,
    PrimeNextCleanSensor,
    PrimePhaseSensor,
    PrimeReadinessSensor,
    PrimeFirmwareVersionSensor,
    PrimeConsumablePartSensor,
    PrimeMissionEventSensor,
    PrimeDockTankLevelSensor,
    PrimeRegionLastCleanedSensor,
    PrimePadDryStatusSensor,
    PrimeJobInitiatorSensor,
    PrimePadWashStatusSensor,
    PrimeRuntimeHoursSensor,
    PrimeSerialNumberSensor,
    PrimeStatsSensor,
    PrimeSuctionLevelSensor,
)

from .prime_coordinator import add_prime_entities_when_available, prime_reported_state
from .robot_counters import ContactCounters, MissionCounts
from .robot_parts import RobotDock
from .sensor_core import (
    RoombaSensor,
    RoombaSensorDescription,  # noqa: F401 — for the tests
    SENSORS,
)
from .sensor_helpers import (
    _area_cleaned_today,  # noqa: F401 — for the tests
    _battery_age_days,  # noqa: F401 — for the tests
    _battery_capacity_retention,  # noqa: F401 — for the tests
    _completion_rate_30d,  # noqa: F401 — for the tests
    _compute_integration_health,  # noqa: F401 — for the tests
    _estimated_battery_eol,  # noqa: F401 — for the tests
    _expire_minutes_remaining,  # noqa: F401 — for the tests
    _health_band,  # noqa: F401 — for the tests
    _integration_health_plain_status,  # noqa: F401 — for the tests
    _last_error_code_value,  # noqa: F401 — for the tests
    _last_mission_team_id,  # noqa: F401 — for the tests
    _mission_elapsed_value,  # noqa: F401 — for the tests
    _mission_store_last_started_at,  # noqa: F401 — for the tests
    _mission_store_value,  # noqa: F401 — for the tests
    _mop_behavior,  # noqa: F401 — for the tests
    _mop_clean_mode,  # noqa: F401 — for the tests
    _mop_tank_status,  # noqa: F401 — for the tests
    _next_likely_clean_window,  # noqa: F401 — for the tests
    _parse_netinfo_addr,  # noqa: F401 — for the tests
    _phase_value,  # noqa: F401 — for the tests
    _presence_opportunities,  # noqa: F401 — for the tests
    _presence_utilisation,  # noqa: F401 — for the tests
    _problem_zone_value,  # noqa: F401 — for the tests
    _raw_wifi_floor,  # noqa: F401 — for the tests
    _raw_wifi_quality_pct,  # noqa: F401 — for the tests
    _raw_wifi_stability,  # noqa: F401 — for the tests
    _recharge_minutes_remaining,  # noqa: F401 — for the tests
    _robot_health_plain_status,  # noqa: F401 — for the tests
    _total_energy_consumed_kwh,  # noqa: F401 — for the tests
    _ts_or_none,  # noqa: F401 — for the tests
)
from .sensor_prime_analytics import (
    PrimeCleaningAnalytics30dSensor,
    PrimeCleaningPerformanceSensor,
    PrimeEventCounts30dSensor,
    PrimeMissionsPerChargeSensor,
)
from .sensor_cloud import (
    CLOUD_HISTORY_SENSORS,
    CloudHistorySensor,
    CloudHistorySensorDescription,  # noqa: F401 — for the tests
    RoombaCleaningAnalytics30dSensor,
    RoombaCleaningPerformanceSensor,
    RoombaEventCounts30dSensor,
    RoombaHealthScoreTrendSensor,
    RoombaMissionsPerChargeSensor,
    RoombaRobotHealthSensor,
    RoombaWifiChannelStabilitySensor,
    RoombaWifiHealthSensor,
    RoombaWifiLastChannelSensor,
    _channel_to_band,  # noqa: F401 — for the tests
    _mh_sqft_to_m2,  # noqa: F401 — for the tests
    _mh_total_minutes,  # noqa: F401 — for the tests
    _mh_total_missions,  # noqa: F401 — for the tests
)
from .sensor_rooms import (
    RoombaDirtCorrelationSensor,
    RoombaEdgeCoverageSensor,
    RoombaLastMissionSummarySensor,
    RoombaLearningPercentageSensor,
    RoombaMissionProgress,
    RoombaCurrentRoomSensor,
    RoombaEstimatedEndSensor,
    RoombaRelocalisationRateSensor,
    RoombaRoomAccessibilityScoresSensor,
    RoombaRoomAreasSensor,
    RoombaRoomCleaningHistorySensor,
    PrimeRoomCleaningHistorySensor,
    PrimeRoomsOverdueSensor,
    RoombaRoomsOverdueSensor,
    RoombaZoneSummarySensor,
    _compute_room_time_estimates,  # noqa: F401 — for the tests
    _get_planned_room_order,  # noqa: F401 — for the tests
    _id_to_display_name,  # noqa: F401 — for the tests
    _region_maps_for,  # noqa: F401 — for the tests
    _resolve_smart_tier_room_state,  # noqa: F401 — for the tests
)
from .sensor_areas import async_setup_area_sensors
from .sensor_diagnostics import (
    RawStateSensor,
    RoombaFirmwareVersionSensor,
    RoombaIntegrationHealthSensor,
    RoombaOptimalCleanWindow,
    RoombaResetDiagnosticsSensor,
)

if TYPE_CHECKING:
    from .models import RoombaData

#: Shared on purpose; mypy wants the names listed.
__all__ = [
    "_compute_room_time_estimates",
    "_region_maps_for",
    "_resolve_smart_tier_room_state",
]


PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Make the sensors this robot can fill."""
    data = config_entry.runtime_data

    # Areas for both kinds, then the ways part.
    is_prime = data.connection_type is ConnectionType.CLOUD_ONLY
    async_setup_area_sensors(
        hass, config_entry, async_add_entities, None if is_prime else data.roomba,
    )
    if is_prime:
        _add_prime_sensors(hass, config_entry, async_add_entities)
    else:
        async_add_entities(_classic_sensors(config_entry))


def _add_prime_sensors(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """The sensors of a Prime robot: those it has now, and those that come with a value."""
    from .prime_coordinator import add_prime_entities_when_available  # noqa: PLC0415

    data = config_entry.runtime_data
    entities = _prime_sensors(config_entry)
    # Why: docs/development/sensors.md#sensors-per-room-and-part-come-later
    if config_entry.options.get(CONF_REGION_SENSORS, DEFAULT_REGION_SENSORS):
        _add_prime_region_sensors(hass, config_entry, async_add_entities)
    if data.maintenance is not None:
        entities.append(RoombaMaintenanceStatusSensor(None, data.blid, config_entry))
    async_add_entities(entities)

    add_prime_entities_when_available(
        config_entry, async_add_entities, lambda: _prime_dock_sensors(config_entry)
    )

    # Why: docs/development/sensors.md#sensors-per-room-and-part-come-later
    _add_discovered_parts(hass, data, config_entry, async_add_entities)
    _add_prime_mission_sensors(data, config_entry, async_add_entities)
    _add_prime_shared_sensors(config_entry, async_add_entities)
    shared: list[SensorEntity] = [PrimeRawStateSensor(data.blid, config_entry)]
    if data.mission_store is not None:
        shared.append(RoombaLastMissionSummarySensor(None, data.blid, config_entry))
    if data.presence_manager is not None:
        shared.append(RoombaOptimalCleanWindow(None, data.blid, config_entry))
    async_add_entities(shared)


def _prime_sensors(config_entry: RoombaConfigEntry) -> list[SensorEntity]:
    """What a Prime robot has from the start, by its capabilities."""
    from .prime_coordinator import (  # noqa: PLC0415
        PRIME_STREAMS,
        get_prime_capability_flags,
    )

    data = config_entry.runtime_data
    cap, _ = get_prime_capability_flags(config_entry)
    entities: list[SensorEntity] = [
        PrimeMissionEventSensor(data.blid, config_entry),
        PrimeConnectionHealthSensor(data.blid, config_entry),
        *(PrimeStreamSeenSensor(data.blid, config_entry, s) for s in PRIME_STREAMS),
        PrimeBatterySensor(data.blid, config_entry),
        PrimeRuntimeHoursSensor(data.blid, config_entry),
        PrimeFirmwareVersionSensor(data.blid, config_entry),
        PrimeDockStatusSensor(data.blid, config_entry),
        PrimeErrorSensor(data.blid, config_entry),
        PrimePhaseSensor(data.blid, config_entry),
        PrimeReadinessSensor(data.blid, config_entry),
        *(PrimeStatsSensor(data.blid, config_entry, d) for d in STATS_SENSORS),
        PrimeSerialNumberSensor(data.blid, config_entry),
    ]
    # No question about mopping: every robot vacuums.
    entities.append(PrimeCleaningModeSensor(data.blid, config_entry))
    if cap is None or cap.scrub != 0:
        entities.append(PrimeDetectedPadSensor(data.blid, config_entry))
    if cap is None or cap.suction_lvl != 0:
        entities.append(PrimeSuctionLevelSensor(data.blid, config_entry))
    if data.prime_schedule_coordinator is not None:
        entities.append(PrimeNextCleanSensor(data.blid, config_entry))
    # Every robot says who started a mission.
    entities.append(PrimeJobInitiatorSensor(data.blid, config_entry))
    # By the field: `dock.cap` does not say which docks report it.
    coordinator = config_entry.runtime_data.prime_status_coordinator
    shadows = (coordinator.data if coordinator is not None else None) or {}
    if RobotDock.of(shadows.get("ro-currentstate")).tank_level is not None:
        entities.append(PrimeDockTankLevelSensor(data.blid, config_entry))

    # By the store and not by `has_cloud`, which is the account of a Classic robot.
    if data.mission_store is not None:
        entities.append(PrimeRoomsOverdueSensor(data.blid, config_entry))
        entities.append(
            PrimeRoomCleaningHistorySensor(data.blid, config_entry)
        )
    return entities


def _add_prime_region_sensors(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """A sensor for each room and zone, now and when a map brings a new one."""
    data = config_entry.runtime_data
    known: set[str] = set()

    # A callback, or Home Assistant would call it outside the event loop.
    @callback
    def _sync_region_sensors() -> None:
        new: list[SensorEntity] = []
        # Rooms and zones.
        names = data.prime_room_names
        if not names:
            return
        for region_id, region_name in sorted(names.items()):
            key = str(region_id)
            if key in known:
                continue
            known.add(key)
            new.append(
                PrimeRegionLastCleanedSensor(
                    data.blid, config_entry,
                    # Without a map: a Prime mission does not say which one, so an id two maps use has one sensor.
                    None, region_id, region_name,
                )
            )
        if new:
            async_add_entities(new)

    _sync_region_sensors()
    # Where the names are written: when a map is read.
    # Why: docs/development/sensors.md#sensors-per-room-and-part-come-later
    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_PRIME_ROOM_NAMES.format(config_entry.entry_id),
            _sync_region_sensors,
        )
    )


def _prime_dock_sensors(config_entry: RoombaConfigEntry) -> list[SensorEntity]:
    """What the dock reports, asked again at each update.

    Why: docs/development/prime-robots.md#a-docks-controls-are-added-never-removed
    """
    from .prime_coordinator import (  # noqa: PLC0415
        _dock_reports_itself,
        get_prime_capability_flags,
    )

    blid = config_entry.runtime_data.blid
    _, live_dock_cap = get_prime_capability_flags(config_entry)
    if not _dock_reports_itself(config_entry):
        return []
    built: list[SensorEntity] = []
    if live_dock_cap is None or live_dock_cap.pad_wash not in (0, None):
        built.append(PrimePadWashStatusSensor(blid, config_entry))
    if live_dock_cap is None or live_dock_cap.pad_dry not in (0, None):
        built.append(PrimePadDryStatusSensor(blid, config_entry))
    return built


def _classic_sensors(config_entry: RoombaConfigEntry) -> list[SensorEntity]:
    """The sensors of a Classic robot, by its state, map and account."""
    data = config_entry.runtime_data
    roomba, blid = data.roomba, data.blid
    state = roomba_reported_state(roomba)

    # Only with the option.
    care_off = not care_reminders_enabled(config_entry.options)
    entities: list[SensorEntity] = [
        RoombaSensor(roomba, blid, description, config_entry)
        for description in SENSORS
        if description.filter_fn(state)
        and not (care_off and description.key in CARE_ENTITY_KEYS)
    ]

    cc = data.cloud_coordinator
    if cc is not None and cc.data is not None:
        entities.extend([
            CloudHistorySensor(roomba, blid, cc, desc)
            for desc in CLOUD_HISTORY_SENSORS
        ])

    entities.extend(_classic_mission_sensors(config_entry))

    if data.maintenance is not None:
        entities.append(RoombaMaintenanceStatusSensor(roomba, blid, config_entry))

    entities.append(RawStateSensor(roomba, blid))

    entities.append(RoombaFirmwareVersionSensor(roomba, blid))

    entities.append(RoombaIntegrationHealthSensor(roomba, blid, config_entry))

    entities.append(RoombaLastMissionSummarySensor(roomba, blid, config_entry))

    if data.mission_store is not None:
        entities.append(RoombaRoomCleaningHistorySensor(roomba, blid, config_entry))
        # The same option as on Prime.
        if config_entry.options.get(CONF_REGION_SENSORS, DEFAULT_REGION_SENSORS):
            entities.extend(_classic_region_sensors(config_entry))

    if data.obstacle_review is not None:
        entities.append(
            RoombaObstacleReviewSensor(roomba, blid, config_entry, data.obstacle_review)
        )

    if data.umf_aligner is not None:
        entities.append(RoombaRoomAreasSensor(roomba, blid, config_entry))
        entities.append(RoombaRoomAccessibilityScoresSensor(roomba, blid, config_entry))

    if "bbrstinfo" in state:
        entities.append(RoombaResetDiagnosticsSensor(roomba, blid))

    # Smart Map robots only: a 900 does not send it.
    if data.umf_aligner is not None:
        entities.append(RoombaRelocalisationRateSensor(roomba, blid, config_entry))
    return entities


def _classic_mission_sensors(config_entry: RoombaConfigEntry) -> list[SensorEntity]:
    """What the map, the account and the missions of a Classic robot add."""
    data = config_entry.runtime_data
    roomba, blid = data.roomba, data.blid
    cloud = data.cloud_coordinator
    entities: list[SensorEntity] = []

    if data.grid_store is not None and data.map_capability.value != "none":
        entities.append(RoombaEdgeCoverageSensor(roomba, blid, config_entry))

    if data.map_capability.value == "smart" and cloud is not None:
        entities.append(RoombaLearningPercentageSensor(roomba, blid, config_entry))
        entities.append(RoombaZoneSummarySensor(roomba, blid, config_entry))
        entities.append(RoombaRoomsOverdueSensor(roomba, blid, config_entry))

    if config_entry.options.get(CONF_CORRELATION_ENTITIES) and cloud is not None:
        entities.append(RoombaDirtCorrelationSensor(roomba, blid, config_entry))

    if data.presence_manager is not None:
        entities.append(RoombaOptimalCleanWindow(roomba, blid, config_entry))

    if (
        data.map_capability.value == "smart"
        and cloud is not None
        and data.mission_timer_store is not None
    ):
        entities.append(RoombaMissionProgress(roomba, blid, config_entry))
        entities.append(RoombaCurrentRoomSensor(roomba, blid, config_entry))
        entities.append(RoombaEstimatedEndSensor(roomba, blid, config_entry))

    if cloud is not None and cloud.data is not None:
        entities.extend([
            RoombaCleaningPerformanceSensor(roomba, blid, cloud, config_entry),
            RoombaCleaningAnalytics30dSensor(roomba, blid, cloud, config_entry),
            RoombaWifiHealthSensor(roomba, blid, cloud, config_entry),
            RoombaEventCounts30dSensor(roomba, blid, cloud, config_entry),
            RoombaWifiLastChannelSensor(roomba, blid, cloud, config_entry),
            RoombaWifiChannelStabilitySensor(roomba, blid, cloud, config_entry),
            RoombaMissionsPerChargeSensor(roomba, blid, cloud, config_entry),
        ])

    if data.has_cloud and cloud is not None:
        entities.append(RoombaRobotHealthSensor(roomba, blid, cloud, config_entry))
        entities.append(RoombaHealthScoreTrendSensor(roomba, blid, cloud, config_entry))
    return entities


def _classic_region_sensors(config_entry: RoombaConfigEntry) -> list[SensorEntity]:
    """A sensor for each room and zone of every map of the account."""
    data = config_entry.runtime_data
    if not data.has_cloud or data.cloud_coordinator is None:
        return []
    return [
        PrimeRegionLastCleanedSensor(data.blid, config_entry, pmap_id, region_id, region_name)
        for pmap_id, names in (data.cloud_coordinator.regions_by_pmap or {}).items()
        for region_id, region_name in sorted(names.items())
    ]


#: Read the stored missions only, so a Prime robot fills them too.
#: Why: docs/development/sensors.md#a-prime-sensor-is-on-a-list
_PRIME_MISSION_SENSOR_KEYS: frozenset[str] = frozenset({
    # Left out on a 600 only, which has no area.
    "area_cleaned_today",
    "last_mission",
    "last_mission_result",
    "last_mission_duration",
    "clean_streak",
    "consecutive_mission_anomalies",
    "missions_last_30d",
    "last_error_code",
    "last_error_at",
    "last_error_zone",
    "presence_clean_opportunities_7d",
    "presence_clean_utilisation_7d",
    "next_likely_clean_window",
    "completion_rate_30d",
    "last_mission_area",
    "stuck_count_30d",
})

#: {sensor: (block, field)}: made when the field has arrived.
#: Why: docs/development/sensors.md#a-prime-sensor-is-on-a-list
_PRIME_MISSION_SENSORS: dict[str, Callable[[MissionStatus], Any]] = {
    "mission_start_time": lambda m: m.started_ts,
    "mission_elapsed_time": lambda m: m.started_ts,
    "mission_recharge_time": lambda m: m.recharge_ts,
    "mission_recharge_minutes": lambda m: m.recharge_ts,
    "mission_expire_time": lambda m: m.expire_ts,
    "mission_expire_minutes": lambda m: m.expire_ts,
    "mission_id": lambda m: m.mission_id,
}

#: What each reads from the shadows. The sensor is made once it is there.
_PRIME_SHADOW_SENSORS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "lifetime_completion_rate": lambda state: MissionCounts.of(state).done,
    "average_mission_time": lambda state: MissionCounts.of(state).average_min,
    "dock_contact_chatters": lambda state: ContactCounters.of(state).chatters,
    "dock_knockoffs": lambda state: ContactCounters.of(state).knockoffs,
    "dock_firmware_version": lambda state: RobotDock.of(state).firmware,
}


def _add_prime_shared_sensors(
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Make each shared sensor when its field arrives."""
    data = config_entry.runtime_data
    if data.prime_status_coordinator is None:
        return

    def _build() -> list[Any]:
        state = prime_reported_state(data)
        return [
            PrimeSharedSensor(None, data.blid, description, config_entry)
            for description in SENSORS
            if (of_shadows := _PRIME_SHADOW_SENSORS.get(description.key)) is not None
            and of_shadows(state) is not None
            or (of_mission := _PRIME_MISSION_SENSORS.get(description.key)) is not None
            and of_mission(MissionStatus.of(state)) is not None
        ]

    add_prime_entities_when_available(config_entry, async_add_entities, _build)


class PrimeSharedSensor(RoombaSensor):
    """A sensor of the common list, read from a Prime robot."""

    @property
    def vacuum_state(self) -> dict[str, Any]:
        return prime_reported_state(self._config_entry.runtime_data)

    @vacuum_state.setter
    def vacuum_state(self, _value: dict[str, Any]) -> None:
        """The base class sets it; a Prime robot has no local state."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


class PrimeRawStateSensor(RawStateSensor):
    """The whole state of a Prime robot, as in the diagnostics. Off by default."""

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_raw_state"

    @property
    def vacuum_state(self) -> dict[str, Any]:
        return prime_reported_state(self._config_entry.runtime_data)

    @vacuum_state.setter
    def vacuum_state(self, _value: dict[str, Any]) -> None:
        """The base class sets it; a Prime robot has no local state."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


#: Read what the user has recorded.
#: Why: docs/development/sensors.md#a-prime-sensor-is-on-a-list
_PRIME_MAINTENANCE_SENSOR_KEYS: frozenset[str] = frozenset({
    "filter_last_replaced",
    "brush_last_replaced",
    "pad_last_replaced",
    "battery_last_replaced",
})


def _add_prime_mission_sensors(
    data: RoombaData,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Make the sensors that read stored missions."""
    wanted: set[str] = set()
    if data.mission_store is not None:
        wanted |= _PRIME_MISSION_SENSOR_KEYS
    if data.maintenance_store is not None:
        wanted |= _PRIME_MAINTENANCE_SENSOR_KEYS
    entities: list[Any] = [
        RoombaSensor(None, data.blid, description, config_entry)
        for description in SENSORS
        if description.key in wanted
    ]
    if data.mission_store is not None:
        entities += [
            PrimeCleaningPerformanceSensor(data.blid, config_entry),
            PrimeCleaningAnalytics30dSensor(data.blid, config_entry),
            PrimeEventCounts30dSensor(data.blid, config_entry),
            PrimeMissionsPerChargeSensor(data.blid, config_entry),
        ]
        from .sensor_rooms import (  # noqa: PLC0415
            PrimeRoomAccessibilityScoresSensor,
            PrimeRoomAreasSensor,
        )

        entities += [
            PrimeRoomAreasSensor(data.blid, config_entry),
            PrimeRoomAccessibilityScoresSensor(data.blid, config_entry),
        ]
        if config_entry.options.get(CONF_CORRELATION_ENTITIES):
            entities.append(RoombaDirtCorrelationSensor(None, data.blid, config_entry))
        # From what a Prime robot gives: no battery and no coverage.
        if data.robot_profile_store is not None:
            entities += [
                RoombaRobotHealthSensor(None, data.blid, None, config_entry),
                RoombaHealthScoreTrendSensor(None, data.blid, None, config_entry),
            ]

    # It needs the timers only.
    if data.mission_timer_store is not None:
        from .sensor_rooms import RoombaMissionProgress  # noqa: PLC0415

        entities.append(RoombaMissionProgress(None, data.blid, config_entry))
        entities.append(RoombaCurrentRoomSensor(None, data.blid, config_entry))
        entities.append(RoombaEstimatedEndSensor(None, data.blid, config_entry))

    if entities:
        async_add_entities(entities)


def _add_discovered_parts(
    hass: HomeAssistant,
    data: RoombaData,
    config_entry: RoombaConfigEntry,
    async_add_entities: Callable[..., None],
) -> None:
    """A sensor for each part, now and later, each once.

    Why: docs/development/sensors.md#sensors-per-room-and-part-come-later
    """
    coordinator = data.prime_parts_coordinator
    if coordinator is None:
        return

    known: set[str] = set()

    @callback
    def _add_new() -> None:
        parts = coordinator.data or {}
        new = [pid for pid in sorted(parts) if pid not in known]
        if not new:
            return
        known.update(new)
        async_add_entities(
            PrimeConsumablePartSensor(data.blid, pid, config_entry) for pid in new
        )

        # Not for an empty answer.
        # Why: docs/development/home-assistant.md#an-entity-goes-only-when-a-list-arrived-without-it

        robot_uid = f"roomba_plus_{data.blid}"
        async_remove_stale_entities(
            hass,
            config_entry,
            prefix="_prime_part_",
            live_unique_ids={
                f"{robot_uid}_prime_part_{pid}" for pid in parts
            },
        )

    _add_new()
    config_entry.async_on_unload(coordinator.async_add_listener(_add_new))


class RoombaMaintenanceStatusSensor(IRobotEntity, SensorEntity):
    """The worst level of the maintenance list, with all entries in `items`."""

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(LEVELS)
    # Too large for the history.
    _unrecorded_attributes = frozenset({"items"})
    _shows_maintenance = True

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_maintenance"

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Changes with the list, not with a message."""
        return False

    @property
    def _tracker(self) -> Any:
        return self._config_entry.runtime_data.maintenance

    @property
    def native_value(self) -> str | None:
        tracker = self._tracker
        return tracker.level if tracker is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        tracker = self._tracker
        if tracker is None:
            return {}
        items = tracker.items
        return {
            "items": [item.as_dict() for item in items],
            **{
                level: sorted(i.id for i in items if i.level == level)
                for level in (LEVEL_SOON, LEVEL_DUE, LEVEL_OVERDUE)
            },
            # For the card: otherwise "off" looks like "none for this robot".
            "care_reminders": care_reminders_enabled(self._config_entry.options),
        }
