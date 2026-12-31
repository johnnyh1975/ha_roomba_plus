"""Sensors that only a Prime robot has.

They read the shadows of `PrimeStatusCoordinator` or the timeline of `PrimeCoordinator`,
and pass no Classic robot to the entity base. Bin and tank are in binary_sensor.py.
Why: docs/development/prime-robots.md#what-the-values-mean
"""
from __future__ import annotations

import time

from typing import TYPE_CHECKING, Any, Final

from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers import entity_registry as er

from roombapy_prime.models.mission_history import FaultScene

from .parts_catalog import guide_url_for, help_url_for
from .prime_parts import part_count_in_display_unit
from .prime_dirt import unfinished_missions
from .sensor_helpers import gone_silent
from .const import (
    DOMAIN,
    neutral_object_id,
    prime_runtime_hours,
    PHASE_LABELS,
    CLEANING_PHASES,
    DOCK_TASK_PHASES,
    JOB_INITIATOR_SLUGS,
    PRIME_ERROR_SEVERITY,
    READINESS_STATE_LABELS,
    decode_not_ready,
    get_localized_error_entry,
    state_slug,
)
from .mission_rules import prime_blocking_faults
from .entity import IRobotEntity
from .models import RoombaConfigEntry, prime_names_for_history, prime_names_here
from .prime_coordinator import prime_last_command
from .reported_state import loaded_data
from .schedule_ownership import this_robots
from .schedule_parser import parse_prime_schedule_occurrences

if TYPE_CHECKING:
    from .mission_store import MissionStore

#: binary_sensor.py takes it from here.
__all__ = ["get_localized_error_entry"]


class PrimeMissionEventSensor(IRobotEntity, SensorEntity):
    """The mission's last timeline event, in the robot's own word, and the room it is about.

    The vacuum's activity puts several events together: "reloc" and "travel" are both cleaning.
    """

    entity_description = SensorEntityDescription(
        key="prime_mission_event",
        translation_key="prime_mission_event",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_mission_event"

    @property
    def suggested_object_id(self) -> str:
        return neutral_object_id(self.entity_description.key)

    @property
    def _report(self) -> Any | None:
        pc = (
            self._config_entry.runtime_data.prime_coordinator
            if self._config_entry is not None else None
        )
        return pc.data if pc is not None else None

    @property
    def native_value(self) -> str | None:
        report = self._report
        if report is None or not report.event:
            return None
        return str(report.event[0].event_type)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        report = self._report
        if report is None or not report.event:
            return {}
        attrs: dict[str, Any] = {"mission_id": report.mission_id}
        current = report.event[0]
        # An event about a zone has `zone_id` instead of `region_id`.
        room = current.room or current.travel
        zone = getattr(current, "zone", None)
        if room is None and zone is not None and getattr(zone, "zone_id", None):
            room = zone
        if room is not None:
            attrs["current_room_id"] = str(
                getattr(room, "region_id", None)
                or getattr(room, "zone_id", None)
            )

            # The timeline has ids only. A command takes the id, so it stays beside the name.
            _names = prime_names_here(self._config_entry.runtime_data)
            _name = _names.get(str(room.region_id))
            if _name:
                attrs["current_room"] = _name

        if current.room is not None:
            attrs["current_room_area"] = current.room.area
            attrs["current_room_pass_count"] = current.room.pass_count

        # A mission can end as completed and still have left out a room.
        unfinished = self._unfinished_rooms()
        if unfinished:
            attrs["unfinished_rooms"] = unfinished
        return attrs

    def _unfinished_rooms(self) -> dict[str, Any]:
        """The rooms the last mission left out, empty where they cannot be read."""
        data = self._config_entry.runtime_data
        scores = data.prime_clean_scores
        if not scores:
            return {}
        try:
            found = unfinished_missions(scores)
        except Exception:  # noqa: BLE001
            return {}
        names = prime_names_for_history(data)
        return {
            names.get(rid, rid): info.get("mission_number")
            for rid, info in found.items()
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        pc = (
            self._config_entry.runtime_data.prime_coordinator
            if self._config_entry is not None else None
        )
        if pc is not None:
            self.async_on_remove(pc.async_add_listener(self.schedule_update_ha_state))


class PrimeStreamSeenSensor(IRobotEntity, SensorEntity):
    """When a stream last sent a message. Off by default.

    Shown and not judged: silence can be normal. To the minute, because the live map sends
    several messages a second.
    Why: docs/development/prime-robots.md#a-silent-stream-raises-no-error
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, blid: str, config_entry: RoombaConfigEntry, stream: str) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._stream = stream
        key = f"prime_stream_{stream}"
        self.entity_description = SensorEntityDescription(key=key, translation_key=key)
        self._attr_unique_id = f"{self.robot_unique_id}_{key}"

    @property
    def native_value(self) -> datetime | None:
        seen = (self._config_entry.runtime_data.prime_stream_seen or {}).get(
            self._stream
        )
        if not isinstance(seen, (int, float)) or isinstance(seen, bool):
            return None
        return dt_util.utc_from_timestamp(float(seen)).replace(second=0, microsecond=0)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(
            self.hass,
            callback(lambda _now: self.async_write_ha_state()),
            timedelta(minutes=1),
        ))


class PrimeConnectionHealthSensor(IRobotEntity, SensorEntity):
    """Whether Roomba+ itself is connected: "error" after a stream has failed.

    Why: docs/development/prime-robots.md#three-connections-three-sensors
    """

    entity_description = SensorEntityDescription(
        key="prime_connection_health",
        translation_key="prime_connection_health",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_connection_health"

    @property
    def suggested_object_id(self) -> str:
        return neutral_object_id(self.entity_description.key)

    @property
    def _coordinator(self) -> Any | None:
        return (
            self._config_entry.runtime_data.prime_coordinator
            if self._config_entry is not None else None
        )

    @property
    def native_value(self) -> str:
        coordinator = self._coordinator
        if coordinator is None or coordinator.last_update_success:
            return "ok"
        return "error"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        coordinator = self._coordinator
        if coordinator is None or coordinator.last_exception is None:
            return {}
        return {"last_error": str(coordinator.last_exception)}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        pc = self._coordinator
        if pc is not None:
            self.async_on_remove(pc.async_add_listener(self.schedule_update_ha_state))


class _PrimeCurrentStateSensorBase(IRobotEntity, SensorEntity):
    """Reads `ro-currentstate`. For binary sensors see `_PrimeStatusSensorBase`."""

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{self.entity_description.key}"

    @property
    def suggested_object_id(self) -> str:
        return neutral_object_id(self.entity_description.key)

    @property
    def _current_state(self) -> Any:
        from roombapy_prime.models import CurrentStateShadow

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-currentstate")
        if raw is None:
            return None
        return CurrentStateShadow.from_json(raw)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


class PrimeBatterySensor(_PrimeCurrentStateSensorBase):
    """Battery level, under the same key and unit as on Classic."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    )
    _attr_entity_category = None

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry)
        self._attr_entity_registry_enabled_default = not disabled
        self._attr_unique_id = f"{self.robot_unique_id}_battery"

    @property
    def native_value(self) -> int | None:
        state = self._current_state
        return state.bat_pct if state is not None else None


class PrimeCleaningModeSensor(_PrimeCurrentStateSensorBase):
    """Vacuuming, mopping or both, while a mission runs.

    A sensor, because VacuumActivity has no mopping.
    Why: docs/development/prime-robots.md#the-cleaning-mode-is-read-from-one-field-and-set-with-other-numbers
    """

    #: `operatingMode` to the state. Any other value is unknown.
    _MODES: dict[int, str] = {
        2: "vacuuming",
        4: "mopping",
        6: "vacuuming_and_mopping",
    }

    entity_description = SensorEntityDescription(
        key="prime_cleaning_mode",
        translation_key="prime_cleaning_mode",
        device_class=SensorDeviceClass.ENUM,
        options=["vacuuming", "mopping", "vacuuming_and_mopping"],
    )
    # The control is the Cleaning mode select.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry)
        self._attr_entity_registry_enabled_default = not disabled
        self._attr_unique_id = f"{self.robot_unique_id}_prime_cleaning_mode"

    @property
    def suggested_object_id(self) -> str:
        return "cleaning_mode"

    @property
    def native_value(self) -> str | None:
        """None in the dock, where the field tells of the last or the next mission."""
        state = self._current_state
        status = getattr(state, "clean_mission_status", None) if state else None
        if status is None:
            return None
        cycle = getattr(status, "cycle", None)
        if cycle in (None, "none"):
            return None
        return self._MODES.get(getattr(status, "operating_mode", None) or 0)


class PrimeDetectedPadSensor(_PrimeCurrentStateSensorBase):
    """Whether the pad plate is on the robot, or the type of the pad.

    Not whether there is a cloth on the plate: nothing about mopping may depend on it.
    Why: docs/development/prime-robots.md#a-sensor-needs-its-field
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_detected_pad",
        translation_key="prime_detected_pad",
        device_class=SensorDeviceClass.ENUM,
        # All values of roombapy-prime's RobotPadCategory: an unlisted one would be an error.
        options=[
            "pad_plate",
            "no_pad",
            "disp_dry",
            "disp_wet",
            "reusable_dry",
            "reusable_wet",
            "invalid",
        ],
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        """The state for the robot's value. An unknown value is shown as it is."""
        state = self._current_state
        raw = state.detected_pad if state is not None else None
        if raw is None:
            return None
        return _PAD_STATE_SLUGS.get(str(raw), str(raw))


#: The robot's value to the state. Both spellings of "no pad" occur.
_PAD_STATE_SLUGS: dict[str, str] = {
    "padPlate": "pad_plate",
    "NoPad": "no_pad",
    "noPad": "no_pad",
    "dispDry": "disp_dry",
    "dispWet": "disp_wet",
    "reusableDry": "reusable_dry",
    "reusableWet": "reusable_wet",
    "invalid": "invalid",
}


#: States a dock has sent that `DockState` does not have.
#: Why: docs/development/prime-robots.md#the-dock-has-a-state-for-each-of-its-jobs
_FIELD_OBSERVED_DOCK_STATE_SLUGS: Final[dict[int, str]] = {
    671: "pad_wash_blocked_check_tanks",
}


def _dock_state_label(raw_value: Any) -> str | None:
    """The state for a number of `DockState`: DOCK_READY becomes "dock_ready".

    Not an ENUM sensor: most of the 86 are rare errors. A number nobody knows is
    "unrecognized", and the attributes have it.
    """
    from roombapy_prime.models.robot_info import DockState

    if raw_value is None:
        return None
    try:
        member = DockState(raw_value)
    except ValueError:
        return _FIELD_OBSERVED_DOCK_STATE_SLUGS.get(raw_value, "unrecognized")
    return state_slug(member.name)


class PrimeDockStatusSensor(_PrimeCurrentStateSensorBase):
    """The state of the dock, `dock.state`."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_dock_status",
        translation_key="prime_dock_status",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        if state is None or state.dock is None:
            return None

        # A dock the robot does not recognise sends no state.
        # Why: docs/development/prime-robots.md#the-dock-has-a-state-for-each-of-its-jobs
        if state.dock.state is None:
            return (
                "not_reported"
                if state.dock.known is False
                else None
            )

        return _dock_state_label(state.dock.state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        if state is None or state.dock is None or state.dock.state is None:
            return {}
        return {"code": int(state.dock.state)}


class PrimePadWashStatusSensor(_PrimeCurrentStateSensorBase):
    """The state of pad washing, `dock.pwState`."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_pad_wash_status",
        translation_key="prime_pad_wash_status",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        if state is None or state.dock is None:
            return None
        return _dock_state_label(state.dock.pw_state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        if state is None or state.dock is None or state.dock.pw_state is None:
            return {}
        return {"code": int(state.dock.pw_state)}


class PrimeDockTankLevelSensor(_PrimeCurrentStateSensorBase):
    """How full the dock's clean water tank is, for a dock that sends it.

    No ability says which docks do. Grey water has no sensor: no dock has sent `gwTankLvl`.
    Why: docs/development/prime-robots.md#a-sensor-needs-its-field
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_dock_tank_level",
        translation_key="prime_dock_tank_level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        state = self._current_state
        if state is None or state.dock is None:
            return None
        return int(state.dock.tank_lvl)


class PrimePadDryStatusSensor(_PrimeCurrentStateSensorBase):
    """The state of pad drying, `dock.pdState`."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_pad_dry_status",
        translation_key="prime_pad_dry_status",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        if state is None or state.dock is None:
            return None
        return _dock_state_label(state.dock.pd_state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        if state is None or state.dock is None or state.dock.pd_state is None:
            return {}
        return {"code": int(state.dock.pd_state)}


class PrimeSuctionLevelSensor(_PrimeCurrentStateSensorBase):
    """The suction level that is set, from `rw-settings`."""

    entity_description = SensorEntityDescription(
        key="prime_suction_level",
        translation_key="prime_suction_level",
        device_class=SensorDeviceClass.ENUM,
        options=["invalid", "low", "medium", "high", "turbo"],
        # The Suction level select shows and sets it.
        entity_registry_enabled_default=False,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        from roombapy_prime.models import RobotSettings
        from roombapy_prime.models.mission_control import SuctionLevel

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-settings")
        if raw is None:
            return None
        settings = RobotSettings.from_json(raw)
        if settings.suction_level is None:
            return None
        try:
            return str(SuctionLevel(settings.suction_level).name.lower())
        except ValueError:
            return None


#: Marks in the entity registry that the sensor has hidden itself.
#: Why: docs/development/prime-robots.md#a-runtime-that-cannot-be-true-is-hidden
RUNTIME_HIDDEN_OPTION: Final = "hidden_impossible_runtime"


class PrimeRuntimeHoursSensor(_PrimeCurrentStateSensorBase):
    """Hours the robot has cleaned in its life, the minutes as an attribute.

    Why: docs/development/prime-robots.md#a-runtime-that-cannot-be-true-is-hidden
    """

    entity_description = SensorEntityDescription(
        key="prime_runtime_hours",
        device_class=SensorDeviceClass.DURATION,
        translation_key="prime_runtime_hours",
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        hours, why = prime_runtime_hours(self._shadows())
        return hours if why is None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        if state is None or state.runtime_stats is None:
            return {}
        attrs: dict[str, Any] = {"minutes": state.runtime_stats.minutes}
        hours, why = prime_runtime_hours(self._shadows())
        if why is not None:
            # What the robot said, for the diagnostics and an issue.
            attrs["reported_hours"] = hours
            attrs["rejected"] = why
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self._sync_hidden))
        self._sync_hidden()

    @callback
    def _sync_hidden(self) -> None:
        """Hide the entity while the runtime cannot be true, and show it again after that.

        Only what it has hidden itself, and once: the user's own choice stays.
        Why: docs/development/prime-robots.md#a-runtime-that-cannot-be-true-is-hidden
        """
        entry = self.registry_entry
        if self.hass is None or entry is None:
            return
        hours, why = prime_runtime_hours(self._shadows())
        options = entry.options.get(DOMAIN)
        ours = bool(options and options.get(RUNTIME_HIDDEN_OPTION))
        registry = er.async_get(self.hass)
        if why is not None and not ours and entry.hidden_by is None:
            registry.async_update_entity(
                entry.entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION
            )
            registry.async_update_entity_options(
                entry.entity_id, DOMAIN, {RUNTIME_HIDDEN_OPTION: True}
            )
        elif why is None and hours is not None and ours:
            if entry.hidden_by is er.RegistryEntryHider.INTEGRATION:
                registry.async_update_entity(entry.entity_id, hidden_by=None)
            registry.async_update_entity_options(entry.entity_id, DOMAIN, None)

    def _shadows(self) -> Any:
        """The status coordinator's shadows."""
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        return coordinator.data if coordinator is not None else None


class PrimeFirmwareVersionSensor(IRobotEntity, SensorEntity):
    """The firmware, from `rw-software`."""

    entity_description = SensorEntityDescription(
        key="prime_firmware_version",
        translation_key="prime_firmware_version",
        entity_registry_enabled_default=True,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_firmware_version"

    @property
    def native_value(self) -> str | None:
        from roombapy_prime.models import SoftwareStatusShadow

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-software")
        if raw is None:
            return None
        version = SoftwareStatusShadow.from_json(raw).software_version
        return None if version is None else str(version)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


@dataclass(frozen=True, kw_only=True)
class PrimeStatsDescription(SensorEntityDescription):
    """A lifetime counter of the robot, from its `ro-stats` shadow."""

    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC
    state_class: SensorStateClass | str | None = SensorStateClass.TOTAL_INCREASING
    #: Where `StatsShadow` has it: `stats.<group>.<field>`.
    group: str
    field: str


STATS_SENSORS: tuple[PrimeStatsDescription, ...] = (
    # Counts from the start of a mission, the outcomes from its end: while one
    # runs, the total is one more than their sum.
    PrimeStatsDescription(
        key="prime_total_missions",
        translation_key="total_missions",
        group="bbmssn",
        field="n_mssn",
    ),
    PrimeStatsDescription(
        key="prime_successful_missions",
        translation_key="successful_missions",
        group="bbmssn",
        field="n_mssn_ok",
    ),
    PrimeStatsDescription(
        key="prime_canceled_missions",
        translation_key="canceled_missions",
        group="bbmssn",
        field="n_mssn_canceled",
    ),
    PrimeStatsDescription(
        key="prime_failed_missions",
        translation_key="failed_missions",
        group="bbmssn",
        field="n_mssn_failed",
    ),
    PrimeStatsDescription(
        key="prime_charge_cycles_ok",
        translation_key="prime_charge_cycles_ok",
        entity_registry_enabled_default=False,
        group="bbchg",
        field="n_chg_ok",
    ),
    PrimeStatsDescription(
        key="prime_charge_cycles_error",
        translation_key="prime_charge_cycles_error",
        entity_registry_enabled_default=False,
        group="bbchg",
        field="n_chg_err",
    ),
    # Hours switched on, not the robot's age: unplugged for months, it stands still.
    PrimeStatsDescription(
        key="prime_system_uptime",
        translation_key="prime_system_uptime",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_registry_enabled_default=False,
        group="bbsys",
        field="hours",
    ),
    # Not Classic's *reset diagnostics*, which counts resets for safety.
    PrimeStatsDescription(
        key="prime_navigation_resets",
        translation_key="prime_navigation_resets",
        entity_registry_enabled_default=False,
        group="bbrstinfo",
        field="n_nav_rst",
    ),
)


class PrimeStatsSensor(IRobotEntity, SensorEntity):
    """One of `STATS_SENSORS`."""

    entity_description: PrimeStatsDescription

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, description: PrimeStatsDescription
    ) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self.entity_description = description
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"

    @property
    def suggested_object_id(self) -> str:
        return neutral_object_id(self.entity_description.key)

    @property
    def native_value(self) -> int | None:
        from roombapy_prime.models import StatsShadow

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        raw = (coordinator.data or {}).get("ro-stats") if coordinator is not None else None
        if raw is None:
            return None
        group = getattr(StatsShadow.from_json(raw), self.entity_description.group)
        return None if group is None else int(getattr(group, self.entity_description.field))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


class PrimeSerialNumberSensor(IRobotEntity, SensorEntity):
    """The serial number, from `ro-configinfo`."""

    entity_description = SensorEntityDescription(
        key="prime_serial_number",
        translation_key="prime_serial_number",
        entity_registry_enabled_default=False,
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_serial_number"

    @property
    def suggested_object_id(self) -> str:
        return neutral_object_id(self.entity_description.key)

    @property
    def native_value(self) -> str | None:
        from roombapy_prime.models import ConfigInfoShadow

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-configinfo")
        if raw is None:
            return None
        config_info = ConfigInfoShadow.from_json(raw)
        if config_info.hw_parts_rev is None:
            return None
        return config_info.hw_parts_rev.nav_serial_no or None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


def _blocking_faults(status: Any) -> dict[int, frozenset[str]]:
    """mission_rules.prime_blocking_faults(), under the name the sensors use."""
    return prime_blocking_faults(status)


class PrimeErrorSensor(_PrimeCurrentStateSensorBase):
    """The number of the robot's error, None while it rests without a mission.

    iRobot's words and what the robot can still do are attributes, and so are the reasons
    of a refused start, which leaves the error at 0.
    Why: docs/development/prime-robots.md#an-error-is-a-number-with-irobots-words-beside-it
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_error",
        translation_key="error",
    )
    # No category, as on Classic.

    @property
    def _mission_status(self) -> Any:
        state = self._current_state
        return None if state is None else state.clean_mission_status

    @property
    def native_value(self) -> str | None:
        status = self._mission_status
        if status is None:
            return None
        # The robot keeps the last error after the mission.
        if (status.cycle or "none") == "none" and (status.phase or "") in ("charge", "stop", "idle", ""):
            return None
        code = status.error or 0
        if code == 0:
            return None
        return f"Error {code}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self._mission_status
        if status is None:
            return {}
        attrs: dict[str, Any] = {
            "error_code": status.error,
            "not_ready": status.not_ready,
            "cond_not_ready": status.cond_not_ready,
        }
        # iRobot's own severity. `allowed_modes` is a bit mask, shown undecoded: what its bits
        # mean is not known.
        severity = PRIME_ERROR_SEVERITY.get(status.error or 0)
        if severity is not None:
            bucket, allowed_modes = severity
            attrs["severity"] = bucket
            attrs["allowed_modes"] = allowed_modes
            attrs["partially_operable"] = allowed_modes != 0

        # iRobot's own words. English before the entity is in Home Assistant. The language is
        # needed below too, where `error` is 0.
        language = (
            getattr(self.hass, "config", None)
            and self.hass.config.language
        ) or "en"
        robot_name = getattr(self._config_entry, "title", None)
        if status.error:
            entry = get_localized_error_entry(
                int(status.error), language, prime=True, robot_name=robot_name
            )
            if entry.get("label"):
                attrs["error_title"] = entry["label"]
            if entry.get("description"):
                attrs["error_description"] = entry["description"]
            # What to do, where the text is ours.
            if entry.get("action"):
                attrs["error_action"] = entry["action"]
            if entry.get("source"):
                attrs["error_text_source"] = entry["source"]
            help_url = help_url_for(
                loaded_data(self._config_entry),
                int(status.error),
                prime=True,
            )
            if help_url:
                attrs["help_url"] = help_url

        # Nothing is blocked here: it only says what the robot will refuse.
        # Why: docs/development/classic-robots.md#four-errors-keep-a-prime-robot-from-starting
        blocking = _blocking_faults(status)
        if blocking:
            available = set().union(*blocking.values())
            attrs["blocked_modes"] = sorted({"vacuum", "mop"} - available)
            attrs["available_modes"] = sorted(available)
            attrs["blocking_faults"] = sorted(blocking)

            # A refused start leaves `error` at 0, so there is no `error_title` for it.
            texts = [
                t
                for t in (
                    get_localized_error_entry(
                        code, language, prime=True, robot_name=robot_name
                    ).get("label")
                    for code in sorted(blocking)
                )
                if t
            ]
            if texts:
                attrs["blocked_reason"] = " · ".join(texts)

        # The same number means different things in different tasks. None where no rule of the
        # app is known: a wrong task would be worse.
        if status.error:
            scene = FaultScene.scene_for(
                command=str(
                    prime_last_command(self._config_entry.runtime_data).get("command")
                    or ""
                )
                or None,
                cycle=getattr(status, "cycle", None),
                phase=getattr(status, "phase", None),
            )
            if scene is not None:
                attrs["fault_scene"] = scene.name.lower()
        return attrs


#: The part's id to its translation key. An unknown id is shown as a number.
#: Why: docs/development/maintenance.md#a-prime-robots-parts-count-themselves
_KNOWN_PARTS: dict[str, str] = {
    "67": "prime_part_edge_brush",
    "71": "prime_part_multi_surface_brush",
    "72": "prime_part_filter",
    "147": "prime_part_dirt_bag",
    "148": "prime_part_mop_pads",
    # Other robots number the same parts differently.
    "69": "prime_part_multi_surface_brush",
    "149": "prime_part_mop_pads",
    # Only by elimination.
    "68": "prime_part_filter",
    "213": "prime_part_cliff_sensors",
    # Named by what is due. Which part of the dock it is, is not known.
    "202": "prime_part_pad_wash_cleaning",
    "212": "prime_part_pad_wash_replacement",
    # The newer app names parts instead of numbering them.
    "main_brush": "prime_part_multi_surface_brush",
    "side_brush": "prime_part_edge_brush",
    "filter": "prime_part_filter",
    "bag": "prime_part_dirt_bag",
    "pad": "prime_part_mop_pads",
    "sensor": "prime_part_cliff_sensors",
    # Which of the two is 202 and which 212 is not known. Without a translation the to-do
    # list makes the name out of the key.
    "dock_washing_system": "prime_part_dock_washing_system",
    "mop_washing_system": "prime_part_mop_washing_system",
    "battery": "prime_part_battery",
}


#: The unit for `count_type`. An unknown one gets none: a wrong unit is worse.
_PART_COUNT_UNITS: dict[str, str | None] = {
    "hr": UnitOfTime.HOURS,
    "hours": UnitOfTime.HOURS,
    "routines": "routines",
    "evacs": "evacuations",
    "evacuations": "evacuations",
    "missions": "missions",
    # Sent in minutes, shown in hours by native_value.
    "minutes": UnitOfTime.HOURS,   # converted in native_value
    "combo_missions": "routines",
    "pad_washes_used": "pad washes",
    # In the app's list, sent by no robot yet.
    "battery": "charge cycles",
    "sqft": "ft²",
    # The app knows both spellings.
    "padWashesUsed": "pad washes",
}


class PrimeConsumablePartSensor(IRobotEntity, SensorEntity):
    """What is left of one part, as the cloud says. One sensor for each part it names.

    Nothing is calculated, so the intervals in the options do not apply.
    Why: docs/development/maintenance.md#a-prime-robots-parts-count-themselves
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _shows_maintenance = True

    def __init__(self, blid: str, part_id: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._part_id = part_id
        self.entity_description = SensorEntityDescription(
            key=f"prime_part_{part_id}",
            translation_key="prime_consumable_part",
        )
        known = _KNOWN_PARTS.get(part_id)
        if known:
            self.entity_description = SensorEntityDescription(
                key=f"prime_part_{part_id}",
                translation_key=known,
            )
        else:
            # An unknown part shows its number.
            self._attr_translation_placeholders = {"part": part_id}
        self._attr_unique_id = f"{self.robot_unique_id}_prime_part_{part_id}"

    @property
    def suggested_object_id(self) -> str:
        return f"prime_part_{self._part_id}"

    @property
    def _part(self) -> Any:
        coordinator = self._config_entry.runtime_data.prime_parts_coordinator
        if coordinator is None or not coordinator.data:
            return None
        return coordinator.data.get(self._part_id)

    @property
    def available(self) -> bool:
        return super().available and self._part is not None

    @property
    def native_value(self) -> int | None:
        part = self._part
        if part is None:
            return None
        return part_count_in_display_unit(part, part.count_remaining)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """The unit the cloud gives for this part."""
        part = self._part
        if part is None:
            return None
        return _PART_COUNT_UNITS.get((part.count_type or "").lower())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        part = self._part
        if part is None:
            return {}
        return {
            "part_id": part.part_id,
            "count_type": part.count_type,
            "count_used": part.count_used,
            "minutes_remaining": part.minutes_remaining,
            # With it an unknown part can be found in the app.
            "raw_count_remaining": part.count_remaining,
            "category": part.counter_category,
            "counter": getattr(part, "counter", None),
            "reset_by": getattr(part, "reset_by", None),
            # iRobot's guide for the part, where its catalogue has one.
            **(
                {"guide_url": guide}
                if (guide := guide_url_for(self._config_entry.runtime_data, part.part_id))
                else {}
            ),
            **self._maintenance_attributes(),
        }

    def _maintenance_attributes(self) -> dict[str, Any]:
        """The maintenance entry's figures for this part."""
        tracker = self._config_entry.runtime_data.maintenance
        item = tracker.item_for_part(self._part_id) if tracker is not None else None
        if item is None:
            return {}
        attrs: dict[str, Any] = {
            "level": item.level,
            "used": item.used,
            "due": item.due,
            "interval_source": item.interval_source,
            "last_replaced": item.last_done,
            "wear_rate": item.wear_rate,
        }
        if item.buy_url:
            attrs["buy_url"] = item.buy_url
        return attrs


class PrimePhaseSensor(_PrimeCurrentStateSensorBase):
    """What the robot is doing, with the same states as on Classic.

    Why: docs/development/prime-robots.md#a-robot-that-charges-is-not-cleaning
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_phase",
        translation_key="phase",
        device_class=SensorDeviceClass.ENUM,
    )

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_prime_phase"
        self._last_battery: float | None = None
        self._last_phase: str | None = None
        #: Since when it is in `run`, by `time.monotonic()`.
        self._run_since: float | None = None

    #: How long it must be in `run` before a rising battery counts.
    _STALE_GRACE_SEC: Final = 600

    def _battery_rising(self) -> bool:
        """Whether the level is higher than at the last call."""
        state = self._current_state
        level = getattr(state, "bat_pct", None) if state else None
        if not isinstance(level, (int, float)):
            return False
        previous = self._last_battery
        self._last_battery = level
        return isinstance(previous, (int, float)) and level > previous

    async def async_added_to_hass(self) -> None:
        """Also look at the clock: silence is no message to react to."""
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(
            self.hass, self._async_look_for_silence, timedelta(seconds=60),
        ))

    @callback
    def _async_look_for_silence(self, _now: datetime) -> None:
        state = self._current_state
        phase = getattr(state.clean_mission_status, "phase", None) if state else None
        if phase is not None and gone_silent(self._config_entry.runtime_data, str(phase)):
            self.async_write_ha_state()

    @property
    def options(self) -> list[str]:
        """All states of the phases in the app's list, and those Roomba+ adds.

        A state outside this list is an error for Home Assistant, so `native_value` gives None.
        """
        return [
            # Made from the phases by PHASE_LABELS, for both kinds of robot.
            "stopped", "charging", "running", "stuck",
            "returning_after_mission", "docking_mid_mission",
            "sent_home", "sent_to_charge",
            "base_unplugged", "updating_map", "emptying_bin",
            "refilling_tank", "washing_pad", "drying_pad",
            "paused", "new_mission", "not_responding",
            "charging_mid_mission", "no_contact",
            "idle", "unknown",
        ]

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        status = None if state is None else state.clean_mission_status
        phase = getattr(status, "phase", None)
        if phase is None:
            return None
        text = str(phase)

        # Rising while it runs: the robot is frozen.
        # Why: docs/development/prime-robots.md#a-robot-that-charges-is-not-cleaning
        now = time.monotonic()
        if text == "run" and self._last_phase != "run":
            self._run_since = now
        self._last_phase = text
        if text == "run":
            # Asked in the first minutes too, so that it has a level to compare with.
            rising = self._battery_rising()
            run_since = self._run_since
            grace_over = (
                run_since is not None
                and (now - run_since) >= self._STALE_GRACE_SEC
            )
            if rising and grace_over:
                return "not_responding"

        # Charging in the middle of a mission is not the end.
        if text == "charge":
            _cycle = getattr(status, "cycle", None)
            if _cycle not in (None, "", "none"):
                return "charging_mid_mission"

        if gone_silent(self._config_entry.runtime_data, text):
            return "no_contact"

        mapped = PHASE_LABELS.get(text)
        if mapped is not None:
            return mapped
        return text if text in self.options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Whether it cleans, is at an end, or works at the dock.

        Washing and drying the pad and filling the tank are neither cleaning nor an end.
        Why: docs/development/classic-robots.md#each-question-has-its-own-set-of-phases
        """
        state = self._current_state
        status = None if state is None else state.clean_mission_status
        phase = getattr(status, "phase", None)
        if phase is None:
            return {}
        return {
            "dock_task": str(phase) in DOCK_TASK_PHASES,
            "cleaning": str(phase) in CLEANING_PHASES,
        }


def readiness_readings(code: int) -> dict[str, str | None]:
    """Both readings of a `notReady` above 10, empty below: as it is, and by Classic's table.

    Why: docs/development/prime-robots.md#readiness-above-10-is-not-decided
    """
    if code <= 10:
        return {}
    as_index = READINESS_STATE_LABELS.get(code)
    wire_index = decode_not_ready(code)
    as_wire = READINESS_STATE_LABELS.get(wire_index) if wire_index is not None else None
    return {
        "as_index": state_slug(as_index) if as_index else None,
        "as_wire": state_slug(as_wire) if as_wire else None,
    }


def readiness_observation(state: Any, at: str) -> dict[str, Any] | None:
    """One reading with what the robot was doing, for the diagnostics. No positions.

    None without a number.
    """
    status = None if state is None else state.clean_mission_status
    raw = getattr(status, "not_ready", None)
    if raw is None:
        return None
    try:
        code = int(raw)
    except (TypeError, ValueError):
        return None
    dock = getattr(state, "dock", None)
    return {
        "at": at,
        "code": code,
        **readiness_readings(code),
        "cond_not_ready": list(getattr(status, "cond_not_ready", None) or []),
        "battery_pct": getattr(state, "bat_pct", None),
        "phase": getattr(status, "phase", None),
        "cycle": getattr(status, "cycle", None),
        "error": getattr(status, "error", None),
        "dock_state": getattr(dock, "state", None),
    }


class PrimeReadinessSensor(_PrimeCurrentStateSensorBase):
    """Why the robot will not start. It refuses without a word, only this says why.

    Why: docs/development/prime-robots.md#readiness-above-10-is-not-decided
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = SensorEntityDescription(
        key="prime_readiness",
        translation_key="readiness",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        status = None if state is None else state.clean_mission_status
        code = getattr(status, "not_ready", None)
        if code is None:
            return None
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            return None
        # Looked up as it is. An unknown number is "unrecognized".
        # Why: docs/development/prime-robots.md#readiness-above-10-is-not-decided
        label = READINESS_STATE_LABELS.get(code_int)
        return state_slug(label) if label else "unrecognized"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        status = None if state is None else state.clean_mission_status
        code = getattr(status, "not_ready", None)
        if code is None:
            return {}
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            return {}
        return {"code": code_int, **readiness_readings(code_int)}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self._record))
        self._record()

    def _record(self) -> None:
        """Keep each change for the diagnostics."""
        log = self._config_entry.runtime_data.readiness_observations
        seen = readiness_observation(
            self._current_state, dt_util.utcnow().isoformat(timespec="seconds")
        )
        if seen is None:
            return
        if log and log[-1].get("code") == seen["code"]:
            return
        log.append(seen)


class PrimeJobInitiatorSensor(_PrimeCurrentStateSensorBase):
    """Who started the mission, from the same field and with the same names as on Classic.

    Why: docs/development/prime-robots.md#who-started-a-mission-and-who-sent-the-last-command
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    _attr_has_entity_name = True

    entity_description = SensorEntityDescription(
        key="job_initiator",
        translation_key="job_initiator",
        entity_category=EntityCategory.DIAGNOSTIC,
    )

    @property
    def native_value(self) -> str | None:
        state = self._current_state
        if state is None:
            return None
        status = state.clean_mission_status
        raw = getattr(status, "initiator", None)
        if not raw:
            return None
        return JOB_INITIATOR_SLUGS.get(str(raw), "none")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Who sent the last command, and the untranslated values."""
        state = self._current_state
        attrs: dict[str, Any] = {}
        if state is not None:
            raw = getattr(state.clean_mission_status, "initiator", None)
            if raw:
                attrs["initiator"] = str(raw)

        last = prime_last_command(self._config_entry.runtime_data)
        if last:
            command = last.get("command")
            initiator = last.get("initiator")
            if command:
                attrs["last_command"] = str(command)
            if initiator:
                attrs["last_command_by"] = JOB_INITIATOR_SLUGS.get(str(initiator), "none")
                attrs["last_command_initiator"] = str(initiator)
            if last.get("time"):
                attrs["last_command_time"] = last["time"]
        return attrs


class PrimeRegionLastCleanedSensor(IRobotEntity, SensorEntity):
    """When a room or zone was last cleaned, from the stored missions. One for each.

    By map and id: a name can change, and an id can occur on several maps.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        pmap_id: str | None,
        region_id: str,
        region_name: str,
    ) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._pmap_id = pmap_id
        self._region_id = region_id
        # The name comes from the account, the words around it from the translations.
        self._attr_translation_key = "region_last_cleaned"
        self._attr_translation_placeholders = {"region": region_name}
        self._attr_unique_id = (
            # Without a map none is named, or "None" would be part of the id. A Prime record does not
            # say its map, so an id that occurs on several maps has one sensor.
            f"{self.robot_unique_id}_last_cleaned_{region_id}"
            if pmap_id is None else
            f"{self.robot_unique_id}_last_cleaned_{pmap_id}_{region_id}"
        )

    def _detail(self) -> dict[str, Any] | None:
        """The region's last cleaning: `{"ended_at", "seconds"}`, or None."""
        return self._lookup("region_last_cleaned_details")

    def _typical(self) -> dict[str, Any] | None:
        """The region's usual time: `{"seconds", "samples"}`, or None."""
        return self._lookup("region_typical_seconds")

    def _lookup(self, reader: str) -> dict[str, Any] | None:
        """This region in one of the store's tables, which all use the same keys."""
        store: MissionStore | None = self._config_entry.runtime_data.mission_store
        read = getattr(store, reader, None) if store is not None else None
        if not callable(read):
            return None
        history = read()
        if not isinstance(history, dict):
            return None
        # Records without a map have the bare id.
        detail = history.get(f"{self._pmap_id}/{self._region_id}") or history.get(
            self._region_id
        )
        if not detail and self._pmap_id is None:
            # Only for a sensor without a map. With one, this would show the cleaning of another
            # floor's region.
            _suffix = f"/{self._region_id}"
            for _key, _value in history.items():
                if _key.endswith(_suffix):
                    detail = _value
                    break
        return detail if isinstance(detail, dict) else None

    @property
    def native_value(self) -> datetime | None:
        detail = self._detail()
        raw = detail.get("ended_at") if detail else None
        if not raw or not isinstance(raw, str):
            return None
        return dt_util.parse_datetime(raw)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The map, how long the last cleaning took here and how long it usually takes."""
        attrs: dict[str, Any] = {"region_id": self._region_id, "pmap_id": self._pmap_id}
        detail = self._detail()
        seconds = detail.get("seconds") if detail else None
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0:
            attrs["last_duration_min"] = round(seconds / 60, 1)
        # The median of the last cleanings, without charging.
        typical = self._typical()
        typical_s = typical.get("seconds") if typical else None
        if (
            isinstance(typical_s, (int, float))
            and not isinstance(typical_s, bool)
            and typical_s > 0
        ):
            attrs["typical_duration_min"] = round(typical_s / 60, 1)
            attrs["typical_duration_cleans"] = int((typical or {}).get("samples") or 0)
        return attrs

    async def async_added_to_hass(self) -> None:
        """Follow the status coordinator, which reads the history after a mission."""
        await super().async_added_to_hass()
        coordinator = (
            self._config_entry.runtime_data.prime_status_coordinator
            if self._config_entry is not None else None
        )
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )


class PrimeNextCleanSensor(IRobotEntity, SensorEntity):
    """The next start, by the rules of the calendar. Unknown when no weekly schedule is on."""

    _attr_translation_key = "next_clean"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_next_clean"

    @property
    def suggested_object_id(self) -> str:
        return "next_clean"

    @property
    def _coordinator(self) -> Any:
        return self._config_entry.runtime_data.prime_schedule_coordinator

    @property
    def native_value(self) -> datetime | None:
        coordinator = self._coordinator
        if coordinator is None or not coordinator.data:
            return None
        # The household's schedules contain those of other robots.
        schedules = this_robots(
            [s for _cid, container in coordinator.data for s in container],
            self._config_entry.runtime_data.blid,
        )
        now = dt_util.now()
        starts = [
            start for start, *_rest in parse_prime_schedule_occurrences(
                schedules, now, now + timedelta(days=8),
            )
            if start > now
        ]
        return min(starts) if starts else None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.async_write_ha_state))
        self.async_on_remove(
            async_track_time_interval(self.hass, self._tick, timedelta(minutes=5))
        )

    @callback
    def _tick(self, _now: datetime) -> None:
        self.async_write_ha_state()
