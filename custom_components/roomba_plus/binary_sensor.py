"""Binary sensor platform for Roomba+.

`REPORTED_STATE_SENSORS` lists the Classic sensors that show one value the
robot reports. The others, Prime's among them, are classes.
"""
from __future__ import annotations

import datetime as _dt
import time as _time_mod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .reported_state import roomba_reported_state
from . import capabilities
from .const import (
    RUNNING_PHASES,
    lifetime_hours,
    CONSUMABLE_ROLES,
    CONF_BLOCKING_SENSORS,
    DOMAIN,
    MAINTENANCE_ACTION_SLUGS,
    MQTT_WATCHDOG_SECONDS,
    MQTT_WATCHDOG_START_GRACE_SECONDS,
)
from .entity import IRobotEntity, forget_withheld_entity, mission_in_progress
from .mission_handoff import NOT_READY_MAP_WORK, ReadyForMission
from .models import ConnectionType, RoombaConfigEntry
from .prime_coordinator import prime_reported_state
from .sensor_prime import _blocking_faults, get_localized_error_entry
from .prime_schedule_switch import prime_quiet_hours_windows
from .stuck import fire_stuck

PARALLEL_UPDATES = 0


def _prime_reports_tank(config_entry: RoombaConfigEntry) -> bool:
    """Whether the robot sends `tankPresent`, whatever its value.

    Not reliable: a robot without a tank has sent true all the time. Nothing else tells them apart.
    Why: docs/development/prime-robots.md#a-sensor-needs-its-field
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    data = (coordinator.data if coordinator is not None else None) or {}
    current = data.get("ro-currentstate") or {}
    return "tankPresent" in current


def _prime_current_state(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """`ro-currentstate`, or None before the first reading."""
    coordinator = config_entry.runtime_data.prime_status_coordinator
    data = (coordinator.data if coordinator is not None else None) or {}
    current = data.get("ro-currentstate")
    return current if isinstance(current, dict) else None


def _prime_reports_bin_presence(config_entry: RoombaConfigEntry) -> bool | None:
    """Whether the robot sends `bin.present`, None before the first reading.

    Why: docs/development/prime-robots.md#a-sensor-needs-its-field
    """
    current = _prime_current_state(config_entry)
    if current is None:
        return None
    bin_part = current.get("bin")
    return isinstance(bin_part, dict) and "present" in bin_part


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors for this Roomba."""
    data = config_entry.runtime_data

    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_status_coordinator is not None:
            from .prime_coordinator import get_prime_capability_flags

            cap, _dock_cap = get_prime_capability_flags(config_entry)

            entities: list[BinarySensorEntity] = [
                PrimeRobotConnectivitySensor(data.blid, config_entry),
                PrimeDockErrorSensor(data.blid, config_entry),
            ]
            # The ability to mop does not say that the robot has a tank.
            # Why: docs/development/prime-robots.md#a-sensor-needs-its-field
            if _prime_reports_tank(config_entry):
                entities.append(PrimeTankPresentSensor(data.blid, config_entry))
            elif _prime_current_state(config_entry) is not None:
                forget_withheld_entity(hass, "binary_sensor", data.blid, "mop_tank_present")
            # Made before the first reading too, and unknown until then.
            reports_bin = _prime_reports_bin_presence(config_entry)
            if reports_bin is not False:
                entities.append(PrimeBinPresentSensor(data.blid, config_entry))
            else:
                forget_withheld_entity(hass, "binary_sensor", data.blid, "bin_present")
            # For every robot: one that only vacuums can be off the floor too.
            entities.append(PrimeStartBlockedSensor(data.blid, config_entry))
            entities.append(PrimeQuietHoursSensor(data.blid, config_entry))
            entities.extend(_shared_on_prime(config_entry))
            async_add_entities(entities)
        return

    roomba = data.roomba
    blid = data.blid
    state = roomba_reported_state(roomba)

    entities = []

    entities.extend(
        ReportedStateSensor(roomba, blid, description)
        for description in REPORTED_STATE_SENSORS
        if description.exists(state)
    )

    entities.append(RoombaConnectionStatus(roomba, blid))

    if config_entry.runtime_data.maintenance_store is not None:
        entities.append(RoombaMaintenanceDue(roomba, blid, config_entry))

    if config_entry.runtime_data.grid_store is not None:
        entities.append(RoombaLayoutChangeDetected(roomba, blid, config_entry))

    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        entities.append(RoombaStartBlocked(roomba, blid, config_entry))

    if "schedHold" in state:
        entities.append(RoombaScheduleHoldActive(roomba, blid, config_entry))

    entities.append(RoombaMidMissionRecharge(roomba, blid, config_entry))

    entities.append(RoombaMissionActive(roomba, blid, config_entry))
    entities.append(RoombaReadyForMission(roomba, blid, config_entry))

    data = config_entry.runtime_data
    if (
        data.dirt_threshold_manager is not None
        and data.has_cloud
    ):
        entities.append(RoombaDemandCleanBlocked(roomba, blid, config_entry))

    entities.append(RoombaCloudConnected(roomba, blid))

    entities.append(RoombaMqttStale(roomba, blid, config_entry))

    entities.append(RoombaFirmwareUpdated(roomba, blid, config_entry))

    async_add_entities(entities)


def _shared_on_prime(config_entry: RoombaConfigEntry) -> list[BinarySensorEntity]:
    """The shared sensors a Prime robot has the values for, under the same conditions as on Classic."""
    data = config_entry.runtime_data
    blid = data.blid
    entities: list[BinarySensorEntity] = [
        RoombaMidMissionRecharge(None, blid, config_entry),
        RoombaMissionActive(None, blid, config_entry),
        RoombaFirmwareUpdated(None, blid, config_entry),
    ]
    if data.maintenance_store is not None:
        entities.append(RoombaMaintenanceDue(None, blid, config_entry))
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        entities.append(RoombaStartBlocked(None, blid, config_entry))
    if data.dirt_threshold_manager is not None:
        entities.append(RoombaDemandCleanBlocked(None, blid, config_entry))
    return entities


def _reported(entity: IRobotEntity) -> dict[str, Any]:
    """The robot's state in the local shape, on either generation."""
    if entity.vacuum is None:
        return prime_reported_state(entity._config_entry.runtime_data)
    return roomba_reported_state(entity.vacuum)


class _FollowsPrimeShadows(IRobotEntity):
    """Writes its state with every reading of a Prime robot.

    On Classic the robot's messages do that (`new_state_filter`), which a Prime robot does not send.
    """

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.vacuum is not None:
            return
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


@dataclass(frozen=True, kw_only=True)
class ReportedStateDescription(BinarySensorEntityDescription):
    """A sensor for one value a Classic robot reports."""

    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC
    #: The part of the state it reads: a message without it changes nothing.
    state_key: str
    exists: Callable[[dict[str, Any]], bool]
    is_on: Callable[[dict[str, Any]], bool]
    attributes: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _bin(state: dict[str, Any]) -> dict[str, Any]:
    return state.get("bin") or {}


def _mop_ready(state: dict[str, Any]) -> dict[str, Any]:
    return state.get("mopReady") or {}


def _not_ready(state: dict[str, Any]) -> int:
    return (state.get("cleanMissionStatus") or {}).get("notReady") or 0


# Bin and tank have no device class: "presence" is for people, and Home
# Assistant would show them as home or away.
REPORTED_STATE_SENSORS: tuple[ReportedStateDescription, ...] = (
    ReportedStateDescription(
        key="bin_full",
        name="Bin full",
        translation_key="bin_full",
        device_class=BinarySensorDeviceClass.PROBLEM,
        state_key="bin",
        exists=lambda state: "full" in _bin(state),
        is_on=lambda state: bool(_bin(state).get("full", False)),
    ),
    ReportedStateDescription(
        key="bin_present",
        name="Bin present",
        translation_key="bin_present",
        state_key="bin",
        exists=lambda state: "present" in _bin(state),
        is_on=lambda state: bool(_bin(state).get("present", True)),
    ),
    # A problem, so on means that the Braava cannot mop: tank out or lid open.
    ReportedStateDescription(
        key="mop_ready",
        name="Mop problem",
        translation_key="mop_ready",
        device_class=BinarySensorDeviceClass.PROBLEM,
        state_key="mopReady",
        exists=lambda state: "mopReady" in state,
        is_on=lambda state: not (
            _mop_ready(state).get("tankPresent", True) and _mop_ready(state).get("lidClosed", True)
        ),
        attributes=lambda state: {
            "tank_present": _mop_ready(state).get("tankPresent"),
            "lid_closed": _mop_ready(state).get("lidClosed"),
        },
    ),
    ReportedStateDescription(
        key="mop_tank_present",
        name="Mop tank present",
        translation_key="mop_tank_present",
        state_key="mopReady",
        exists=lambda state: "mopReady" in state,
        is_on=lambda state: bool(_mop_ready(state).get("tankPresent", True)),
    ),
    # On means open, as for a door.
    ReportedStateDescription(
        key="mop_lid_closed",
        name="Mop lid open",
        translation_key="mop_lid_closed",
        device_class=BinarySensorDeviceClass.OPENING,
        state_key="mopReady",
        exists=lambda state: "mopReady" in state,
        is_on=lambda state: not _mop_ready(state).get("lidClosed", True),
    ),
    # While it saves or loads the map, the robot accepts a room command and
    # drops it. An automation waits for this to go off.
    ReportedStateDescription(
        key="map_saving",
        name="Smart Map saving",
        translation_key="map_saving",
        device_class=BinarySensorDeviceClass.UPDATE,
        state_key="cleanMissionStatus",
        exists=lambda state: capabilities.of_state(state).has_smart_map,
        is_on=lambda state: _not_ready(state) in NOT_READY_MAP_WORK,
        attributes=lambda state: {"not_ready_bitmask": _not_ready(state)},
    ),
    ReportedStateDescription(
        key="mop_lid_open",
        name="Lid open",
        translation_key="mop_lid_open",
        device_class=BinarySensorDeviceClass.OPENING,
        state_key="lidOpen",
        exists=lambda state: "lidOpen" in state,
        is_on=lambda state: bool(state.get("lidOpen", False)),
    ),
    # Off by default: "Robot water tank" says it for everyday use.
    ReportedStateDescription(
        key="mop_tank_present_direct",
        name="Tank present",
        translation_key="mop_tank_present_direct",
        entity_registry_enabled_default=False,
        state_key="tankPresent",
        exists=lambda state: "tankPresent" in state,
        is_on=lambda state: bool(state.get("tankPresent", True)),
    ),
)


class ReportedStateSensor(IRobotEntity, BinarySensorEntity):
    """One of `REPORTED_STATE_SENSORS`."""

    _live_state = True  # unavailable while the robot is unreachable (availability.py)
    entity_description: ReportedStateDescription

    def __init__(self, roomba: Any, blid: str, description: ReportedStateDescription) -> None:
        super().__init__(roomba, blid)
        self.entity_description = description
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"

    @property
    def is_on(self) -> bool:
        """What the robot reports now."""
        return self.entity_description.is_on(roomba_reported_state(self.vacuum))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The raw values behind the state, where it combines or interprets them."""
        attributes = self.entity_description.attributes
        return attributes(roomba_reported_state(self.vacuum)) if attributes else None

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return self.entity_description.state_key in new_state


class RoombaConnectionStatus(IRobotEntity, BinarySensorEntity):
    """On while the Classic robot is connected."""

    entity_description = BinarySensorEntityDescription(
        key="connected",
        name="Connected",
        translation_key="connected",
    )

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_connected"

    @property
    def is_on(self) -> bool:
        """roombapy calls it `connected`. `self.vacuum` is untyped, so mypy checks no name here."""
        return bool(self.vacuum.connected)

    async def async_added_to_hass(self) -> None:
        """Follow the messages and the loss of the connection."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.vacuum.register_on_disconnect_callback(self._on_disconnect)
        )

    def _on_disconnect(self, error: str | None) -> None:
        """Write the state when the connection is lost."""
        self.schedule_update_ha_state()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return True


class RoombaMaintenanceDue(IRobotEntity, BinarySensorEntity):
    """On when a part should be replaced. The attributes say which, and how late.

    From the maintenance entries, like the list and the status sensor. Before there are any,
    from the store's own check.
    """

    entity_description = BinarySensorEntityDescription(
        key="maintenance_due",
        name="Maintenance due",
        translation_key="maintenance_due",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _shows_maintenance = True

    #: The key of each part in the attributes.
    _DUE_KEYS: dict[str, str] = {
        **{role: spec.due_key for role, spec in CONSUMABLE_ROLES.items()},
        "pad": "pad",
    }

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_maintenance_due"

    def _due_entries(self) -> list[Any] | None:
        """The due or overdue parts to replace, or None without entries."""
        tracker = self._entry.runtime_data.maintenance
        if tracker is None:
            return None
        return [
            item for item in tracker.items
            if item.action == "replace" and item.level in ("due", "overdue")
            and item.part in self._DUE_KEYS
        ]

    @property
    def is_on(self) -> bool:
        """Whether a part is due."""
        return bool(self._due_items())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The parts due, the hours over and what to do."""
        due = self._due_items()
        overdue: dict[str, int] = {}
        entries = self._due_entries()
        if entries is not None:
            for item in entries:
                if item.unit == "hours" and item.used is not None and item.interval:
                    overdue[self._DUE_KEYS[item.part]] = max(
                        0, round((item.used - 1) * item.interval),
                    )
        else:
            store = self._entry.runtime_data.maintenance_store
            if store and due:
                current_hr = store.hours(lifetime_hours(self.vacuum_state))
                is_mop_device = capabilities.of_state(self.vacuum_state).has_pad
                for role, spec in CONSUMABLE_ROLES.items():
                    part = (
                        spec.mop_due_key
                        if spec.mop_due_key and is_mop_device
                        else spec.due_key
                    )
                    if part in due:
                        reset_hr = getattr(store, f"{spec.slot}_reset_hr")
                        threshold = store.threshold_hours(role, self._entry.options)
                        overdue[part] = max(0, (current_hr - reset_hr) - threshold)
        return {
            "due": due,
            "overdue_by_hours": overdue,
            "required_actions": {
                part: MAINTENANCE_ACTION_SLUGS[part]
                for part in due
                if part in MAINTENANCE_ACTION_SLUGS
            },
        }

    def _due_items(self) -> list[str]:
        """The keys of the parts due, from the entries or else from the store."""
        entries = self._due_entries()
        if entries is not None:
            return [self._DUE_KEYS[item.part] for item in entries]
        store = self._entry.runtime_data.maintenance_store
        if not store:
            return []
        return store.due_items(dict(self.vacuum_state), self._entry.options)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "bbrun" in new_state


class RoombaStartBlocked(IRobotEntity, BinarySensorEntity):
    """On while a smart start waits for the blocking sensors.

    The attributes say for which, since when and until when.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="start_blocked",
        name="Start blocked",
        translation_key="start_blocked",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_start_blocked"

    @property
    def is_on(self) -> bool:
        """Whether a start waits."""
        bm = self._entry.runtime_data.blocking_manager
        return bm is not None and bm.is_queued

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """What it waits for, since when and until when."""
        bm = self._entry.runtime_data.blocking_manager
        if bm is None:
            return {}
        return {
            "blocking_entities": bm.blocking_entities,
            "unreadable_entities": bm.unreadable_entities,
            "queued_since": bm.queued_since,
            "timeout_at": bm.timeout_at,
        }

    async def async_added_to_hass(self) -> None:
        """Follow the BlockingManager."""
        await super().async_added_to_hass()
        bm = self._entry.runtime_data.blocking_manager
        if bm is not None:
            unsub = bm.register_state_callback(self.schedule_update_ha_state)
            self.async_on_remove(unsub)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return True


class RoombaScheduleHoldActive(IRobotEntity, BinarySensorEntity):
    """On while the robot holds its schedule back, whoever asked for it.

    The attribute `source` tells the presence manager from a user.
    """

    entity_description = BinarySensorEntityDescription(
        key="schedule_hold_active",
        name="Schedule hold active",
        translation_key="schedule_hold_active",
    )

    # No device class: RUNNING would show "Not running" while the robot cleans on schedule.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_schedule_hold_active"

    @property
    def is_on(self) -> bool:
        """Whether the schedule is held back."""
        return bool(self.vacuum_state.get("schedHold", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Who asked for it: `presence_manager` or `manual`."""
        pm = self._entry.runtime_data.presence_manager
        source = "presence_manager" if (pm and pm.is_managed_hold) else "manual"
        return {"source": source}

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "schedHold" in new_state


class RoombaMidMissionRecharge(_FollowsPrimeShadows, BinarySensorEntity):
    """On while the robot charges in the middle of a mission.

    The vacuum shows the same state for it and for a pause by the user.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mid_mission_recharge",
        name="Mid-mission recharge",
        translation_key="mid_mission_recharge",
    )

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_mid_mission_recharge"

    @property
    def is_on(self) -> bool:
        status = _reported(self).get("cleanMissionStatus") or {}
        return bool(
            status.get("phase") == "charge"
            and status.get("cycle", "none") != "none"
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaMissionActive(_FollowsPrimeShadows, BinarySensorEntity):
    """On from the start of a mission to its end, charging in between included."""

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mission_active",
        name="Mission active",
        translation_key="mission_active",
    )

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_mission_active"

    @property
    def is_on(self) -> bool:
        return mission_in_progress(_reported(self).get("cleanMissionStatus") or {})

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaReadyForMission(IRobotEntity, BinarySensorEntity):
    """On when a Classic robot will take a new mission now. `waiting_for` says what is missing.

    Being in the dock is not enough: while it saves its map it drops a command.
    Why: docs/development/waiting-starts.md#docked-is-not-ready
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="ready_for_mission",
        name="Ready for a new mission",
        translation_key="ready_for_mission",
    )

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_ready_for_mission"
        state = roomba_reported_state(roomba)
        self._ready = ReadyForMission(
            capabilities.of_state(state).has_smart_map, _time_mod.monotonic(),
        )
        self._ready.message(state, _time_mod.monotonic())
        self._unsub_timer: Any = None

    @property
    def is_on(self) -> bool:
        return self._ready.waiting_for(_time_mod.monotonic()) is None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"waiting_for": self._ready.waiting_for(_time_mod.monotonic())}

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state or "pmaps" in new_state

    def on_message(self, json_data: dict[str, Any]) -> None:
        if not self.enabled:
            return
        reported = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(reported):
            return
        self._ready.message(reported, _time_mod.monotonic())
        if self.hass is not None:
            self._async_update()

    @callback
    def _async_update(self) -> None:
        """Write the state, and come back when it can change without a message."""
        self._cancel_timer()
        now = _time_mod.monotonic()
        at = self._ready.next_change(now)
        if at is not None:
            self._unsub_timer = async_call_later(self.hass, at - now + 0.1, self._on_timer)
        self.async_write_ha_state()

    @callback
    def _on_timer(self, _now: Any) -> None:
        self._unsub_timer = None
        self._async_update()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_timer)
        self._async_update()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None


class RoombaDemandCleanBlocked(_FollowsPrimeShadows, BinarySensorEntity):
    """On when cleaning by dirt would not start now: busy, waiting, or someone is home.

    None without a DirtThresholdManager.
    """

    entity_description = BinarySensorEntityDescription(
        key="demand_clean_blocked",
        name="Demand clean blocked",
        translation_key="demand_clean_blocked",
    )

    _attr_entity_category = None

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_demand_clean_blocked"

    @property
    def is_on(self) -> bool | None:
        """What `DirtThresholdManager.gate_blocked()` says."""
        data = self._config_entry.runtime_data
        dtm = data.dirt_threshold_manager
        if dtm is None:
            return None
        blocked, _ = dtm.gate_blocked()
        return bool(blocked)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaCloudConnected(IRobotEntity, BinarySensorEntity):
    """Whether the robot itself reaches iRobot's cloud, from `wifistat.cloud`.

    None on robots that do not send it, such as the 900 series.
    """

    entity_description = BinarySensorEntityDescription(
        key="cloud_connected",
        name="Cloud connected",
        translation_key="cloud_connected",
    )

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_cloud_connected"

    @property
    def is_on(self) -> bool | None:
        """What the robot says."""
        wifistat = roomba_reported_state(self.vacuum).get("wifistat")
        if wifistat is None:
            return None  # Field absent on 9-series — report Unknown
        cloud_val = wifistat.get("cloud") if isinstance(wifistat, dict) else None
        if cloud_val is None:
            return None
        return bool(cloud_val)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "wifistat" in new_state


_MQTT_WATCHDOG_TICK = _dt.timedelta(seconds=60)
_FIRMWARE_UPDATED_WINDOW_SECONDS: float = 86400.0  # 24 h


class RoombaMqttStale(IRobotEntity, BinarySensorEntity):
    """On when a robot falls silent in the middle of a run. Checked once a minute.

    It also raises the repair notice and clears it.
    Why: docs/development/classic-robots.md#a-silent-robot-in-the-middle-of-a-run
    """

    entity_description = BinarySensorEntityDescription(
        key="mqtt_stale",
        name="MQTT stale",
        translation_key="mqtt_stale",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_mqtt_stale"
        self._unsub_tick: Any | None = None
        self._was_stale: bool = False

    async def async_added_to_hass(self) -> None:
        """Start the check."""
        await super().async_added_to_hass()
        self._unsub_tick = async_track_time_interval(
            self.hass,
            self._async_watchdog_tick,
            _MQTT_WATCHDOG_TICK,
        )

    async def async_will_remove_from_hass(self) -> None:
        """Stop the check and clear the notice."""
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None
        ir.async_delete_issue(
            self.hass, DOMAIN, f"mqtt_watchdog_{self._entry.entry_id}"
        )

    @callback
    def _async_watchdog_tick(self, _now: _dt.datetime) -> None:
        """Check again. Raise or clear the notice when the state has changed."""
        now_stale = bool(self.is_on)
        if now_stale and not self._was_stale:
            data = self._entry.runtime_data
            last_phase = (
                roomba_reported_state(self.vacuum)
                .get("cleanMissionStatus", {})
                .get("phase", "")
            ) or "unbekannt"
            silence_min = int((_time_mod.time() - data.last_mqtt_message_ts) / 60)

            # The robot's own connection, one notice text for each answer, so that every text is
            # translated.
            wifistat = roomba_reported_state(self.vacuum).get("wifistat")
            cloud_val = (
                wifistat.get("cloud") if isinstance(wifistat, dict) else None
            )
            if wifistat is None or cloud_val is None:
                watchdog_translation_key = "mqtt_watchdog_cloud_unknown"
            elif bool(cloud_val):
                watchdog_translation_key = "mqtt_watchdog_cloud_connected"
            else:
                watchdog_translation_key = "mqtt_watchdog_cloud_disconnected"

            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"mqtt_watchdog_{self._entry.entry_id}",
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=watchdog_translation_key,
                translation_placeholders={
                    "name": self._entry.title,
                    "minutes": str(silence_min),
                    "last_phase": last_phase,
                },
            )

            # For automations and the logbook.
            fire_stuck(
                self.hass, self._entry, roomba_reported_state(self.vacuum),
                phase=last_phase, minutes=silence_min,
            )
        elif not now_stale and self._was_stale:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"mqtt_watchdog_{self._entry.entry_id}"
            )
        self._was_stale = now_stale
        self.schedule_update_ha_state(force_refresh=True)

    # Not `stuck` or `pause`: a robot that stands still sends little.
    # Why: docs/development/classic-robots.md#a-silent-robot-in-the-middle-of-a-run
    _MISSION_ACTIVE_PHASES = RUNNING_PHASES

    @property
    def is_on(self) -> bool:
        """Whether it has been silent for too long."""
        data = self._entry.runtime_data
        ts = data.last_mqtt_message_ts
        if ts == 0.0:
            return False  # No message received yet since HA startup
        clean_mission_status = roomba_reported_state(self.vacuum).get(
            "cleanMissionStatus", {}
        )
        phase = clean_mission_status.get("phase", "")
        if phase not in self._MISSION_ACTIVE_PHASES:
            return False
        mission_start_ts = clean_mission_status.get("mssnStrtTm") or 0
        if mission_start_ts:
            mission_age_sec = _time_mod.time() - mission_start_ts
            if mission_age_sec < MQTT_WATCHDOG_START_GRACE_SECONDS:
                return False
        # After charging the start of the mission is long ago. 0.0: no change to `run` seen.
        run_transition_ts = data.last_run_transition_ts
        if run_transition_ts:
            run_age_sec = _time_mod.time() - run_transition_ts
            if run_age_sec < MQTT_WATCHDOG_START_GRACE_SECONDS:
                return False
        return (_time_mod.time() - ts) > MQTT_WATCHDOG_SECONDS

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaFirmwareUpdated(_FollowsPrimeShadows, BinarySensorEntity):
    """On for 24 hours after the firmware has changed. None before a version is known."""

    entity_description = BinarySensorEntityDescription(
        key="firmware_updated",
        name="Firmware updated",
        translation_key="firmware_updated",
    )

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_firmware_updated"

    @property
    def is_on(self) -> bool | None:
        """Whether it changed in the last 24 hours."""
        data = self._entry.runtime_data
        if data.last_firmware_version is None:
            return None  # No firmware version seen yet
        updated_at = data.firmware_updated_at
        if updated_at is None:
            return False
        return (_time_mod.time() - updated_at) < _FIRMWARE_UPDATED_WINDOW_SECONDS

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "softwareVer" in new_state


class RoombaLayoutChangeDetected(IRobotEntity, BinarySensorEntity):
    """On when a spot that was always cleaned is now missed several times: moved furniture.

    It shows what GridStore finds, also after the user has dismissed the repair notice. The
    attributes have the first spot and how many there are.
    """

    entity_description = BinarySensorEntityDescription(
        key="layout_change_detected",
        name="Layout change detected",
        translation_key="layout_change_detected",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_layout_change_detected"

    def _candidates(self) -> list[dict[str, Any]]:
        gs = self._entry.runtime_data.grid_store
        if gs is None:
            return []
        return gs.furniture_candidates()

    @property
    def is_on(self) -> bool:
        return bool(self._candidates())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Also how far it has learned: "nothing found" and "still learning" look alike."""
        gs = self._entry.runtime_data.grid_store
        readiness = gs.furniture_readiness() if gs is not None else {
            "cells_tracked": 0, "most_mature_cell_age": 0,
            "missions_until_first_ready": None,
        }
        candidates = self._candidates()
        if not candidates:
            return readiness
        first = candidates[0]
        return {
            **readiness,
            "approximate_location": {"x_mm": first["x_mm"], "y_mm": first["y_mm"]},
            "candidate_count": len(candidates),
        }


class _PrimeStatusSensorBase(IRobotEntity):
    """Reads the shadows of `PrimeStatusCoordinator`."""

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{self.entity_description.key}"

    @property
    def _current_state(self) -> Any:
        """`ro-currentstate`, or None before the first reading."""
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


class PrimeBinPresentSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """Whether the bin is in, as on Classic."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="bin_present",
        name="Bin present",
        translation_key="bin_present",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None or state.bin is None or state.bin.present is None:
            return None
        return bool(state.bin.present)


class PrimeTankPresentSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """Whether the robot's own water tank is in. Not the dock's tanks.

    Why: docs/development/prime-robots.md#a-sensor-needs-its-field
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="mop_tank_present",
        name="Mop tank present",
        translation_key="mop_tank_present",
    )
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None:
            return None
        return bool(state.tank_present)


class PrimeDockErrorSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """On when the dock reports an error. The attributes have its number and name."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="prime_dock_error",
        translation_key="prime_dock_error",
    )
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None or state.dock is None or state.dock.error is None:
            return None
        return bool(state.dock.error != 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._current_state
        if state is None or state.dock is None:
            return {}
        attrs: dict[str, Any] = {"raw_error_code": state.dock.error}

        # A missing tank of the dock is an error here, it has no field of its own.
        # Why: docs/development/prime-robots.md#a-sensor-needs-its-field
        if not state.dock.error:
            return attrs

        try:
            from roombapy_prime.models.robot_info import (  # noqa: PLC0415
                DockState,
            )

            attrs["error_name"] = DockState(state.dock.error).name
        except (ValueError, ImportError):
            # An unknown number has no name.
            pass

        return attrs


class PrimeRobotConnectivitySensor(IRobotEntity, BinarySensorEntity):
    """Whether the robot itself is connected to the cloud, as it says.

    Why: docs/development/prime-robots.md#three-connections-three-sensors
    """

    entity_description = BinarySensorEntityDescription(
        key="connected",
        name="Connected",
        translation_key="connected",
    )
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_connected"

    @property
    def is_on(self) -> bool | None:
        from roombapy_prime.models import ConnectionStatusShadow

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-constatus")
        if raw is None:
            return None
        # Not sent is unknown, not disconnected.
        connected = ConnectionStatusShadow.from_json(raw).connected
        return None if connected is None else bool(connected)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


class PrimeStartBlockedSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """On when an error keeps the robot from starting. It only reports, no command is stopped.

    Not diagnostic: it should be seen before a command is sent.
    Why: docs/development/classic-robots.md#four-errors-keep-a-prime-robot-from-starting
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="prime_start_blocked",
        translation_key="prime_start_blocked",
        device_class=BinarySensorDeviceClass.PROBLEM,
    )

    @property
    def _blocking(self) -> dict[int, frozenset[str]]:
        state = self._current_state
        return _blocking_faults(None if state is None else state.clean_mission_status)

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None:
            return None
        return bool(self._blocking)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """What is still possible, so that nobody has to read the error sensor for it."""
        blocking = self._blocking
        if not blocking:
            return {}
        language = (
            getattr(self.hass, "config", None)
            and self.hass.config.language
        ) or "en"
        available = set().union(*blocking.values())
        texts = [
            t
            for t in (
                get_localized_error_entry(
                    code, language, prime=True,
                    robot_name=getattr(self._config_entry, "title", None),
                ).get("label")
                for code in sorted(blocking)
            )
            if t
        ]
        attrs: dict[str, Any] = {
            "blocked_modes": sorted({"vacuum", "mop"} - available),
            "available_modes": sorted(available),
            "blocking_faults": sorted(blocking),
        }
        if texts:
            attrs["blocked_reason"] = " · ".join(texts)
        return attrs


class PrimeQuietHoursSensor(IRobotEntity, BinarySensorEntity):
    """On inside the household's quiet hours. `windows` has all of them.

    The switch for quiet hours is something else: quiet now, without a window. A Prime robot
    has cleaned within its quiet hours, so an automation has to see to them.
    """

    _attr_translation_key = "prime_quiet_hours"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_quiet_hours"

    @property
    def _windows(self) -> list[dict[str, Any]]:
        """The windows of the household."""
        return prime_quiet_hours_windows(self._config_entry)

    @property
    def is_on(self) -> bool | None:
        """Inside a window that is not switched off, by local time, across midnight too.

        A window that does not say counts as on: a missed cleaning is better than one at night.
        """
        windows = self._windows
        if not windows:
            return False
        now = dt_util.now().strftime("%H:%M")
        for window in windows:
            if window.get("enabled") is False:
                continue
            start, end = window.get("start"), window.get("end")
            if not start or not end:
                continue
            if start <= end:
                if start <= now < end:
                    return True
            elif now >= start or now < end:
                return True
        return False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"windows": self._windows}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
