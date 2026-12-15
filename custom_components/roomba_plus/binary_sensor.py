"""Binary sensor platform for Roomba+.

Entities:
  RoombaBinStatus         — True when the bin is full
  RoombaBinPresentStatus  — True when the bin is present/inserted
  RoombaConnectionStatus  — True when the robot is reachable via MQTT
  RoombaMopReadyStatus    — True when the Braava mop is ready to start
                            (tank present AND lid closed)
  RoombaMapSavingStatus   — True when the robot is saving/updating its
                            Smart Map (notReady bit 6 set). Only created
                            for Smart Map robots (i/s/j/Braava m6).
"""
from __future__ import annotations

import datetime as _dt
import time as _time_mod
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
from .geometry_utils import pose_point_to_map_mm
from . import capabilities
from .const import (
    RUNNING_PHASES,
    lifetime_hours,
    POSE_POINT_CM_TO_MM,
    CONSUMABLE_ROLES,
    CONF_BLOCKING_SENSORS,
    MAP_UPDATING_NOT_READY,
    DOMAIN,
    EVENT_STUCK,
    MAINTENANCE_ACTION_SLUGS,
    MQTT_WATCHDOG_SECONDS,
    MQTT_WATCHDOG_START_GRACE_SECONDS,
)
from .entity import IRobotEntity, mission_in_progress
from .mission_handoff import ReadyForMission
from .models import ConnectionType, RoombaConfigEntry
from .prime_coordinator import prime_reported_state
from .sensor_prime import _blocking_faults, get_localized_error_entry
from .prime_schedule_switch import prime_quiet_hours_windows

PARALLEL_UPDATES = 0

#: CORRECTED (a22). notReady is not a bitmask -- it is a scalar index,
#: and 67 means DownloadingMap. A local copy of the same magic number is
#: why the first sweep for the shared constant did not reach this file:
#: grepping for the name finds call sites, not duplicated values.
_NOT_READY_MAP_SAVING: int = MAP_UPDATING_NOT_READY


def _prime_reports_tank(config_entry: RoombaConfigEntry) -> bool:
    """True if the robot reports a tankPresent field at all.

    Deliberately checks for the KEY, not its value: False means "the
    tank is currently out", which is exactly what the sensor exists to
    show. Only a missing key means this robot has no onboard tank at
    all -- as on a Combo whose water lives in the Clean Base.

    THAT LAST SENTENCE IS DISPROVEN, BY THE TESTER WHO PROMPTED IT.

    This rule replaced a `cap.scrub` gate after @chairstacker got a tank
    sensor for a tank he does not have. Field presence looked like the
    honest answer: the robot itself would say.

    It does not. His 405 reports `tankPresent: true` and:

      - the iRobot app shows NO water level for the robot, only for the
        dock's two tanks
      - the robot has NO fill port on its body
      - the value does not move when either dock tank is removed

    So the field is present, constant, and describes nothing. A robot
    with no tank reports one as present.

    KEPT ANYWAY, AND NOT BECAUSE THE RULE SURVIVED. Nothing else
    distinguishes a robot with a tank from one without: there is no
    capability flag for it, `cap.ppWetLvl` describes pad wetness the
    DOCK applies, and `dock.cap.fr` is about the dock refilling itself.
    Removing the sensor for every Prime robot on one robot's evidence
    would take a working reading away from any robot where the field is
    real -- and none has been observed either way.

    WHAT WOULD SETTLE IT: one robot where `tankPresent` goes False when
    a tank is pulled. That is a working sensor and this stays. Until
    then it is documented as unreliable rather than quietly trusted,
    which is the difference between a caveat and a lie."""
    coordinator = getattr(config_entry.runtime_data, "prime_status_coordinator", None)
    data = getattr(coordinator, "data", None) or {}
    current = data.get("ro-currentstate") or {}
    return "tankPresent" in current


def _prime_current_state(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """The robot's `ro-currentstate` as the status coordinator last read
    it, or None while it has none yet."""
    coordinator = getattr(config_entry.runtime_data, "prime_status_coordinator", None)
    data = getattr(coordinator, "data", None) or {}
    current = data.get("ro-currentstate")
    return current if isinstance(current, dict) else None


def _prime_reports_bin_presence(config_entry: RoombaConfigEntry) -> bool | None:
    """Whether the robot reports if its bin is in, as `bin.present`:
    None while no state has been read.

    THE SAME RULE AS THE TANK: the field decides, not the model. A robot
    that leaves it out would carry a *Bin present* sensor that is
    unknown for good; the Classic sensor is made only for a robot that
    reports the field, and this one is now too."""
    current = _prime_current_state(config_entry)
    if current is None:
        return None
    bin_part = current.get("bin")
    return isinstance(bin_part, dict) and "present" in bin_part


def _forget_prime_entity(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, key: str
) -> None:
    """Removes the registry record of a Prime binary sensor this robot no
    longer gets, so it does not stay behind as unavailable."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    unique_id = f"roomba_plus_{config_entry.runtime_data.blid}_{key}"
    entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
    if entity_id is not None:
        registry.async_remove(entity_id)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors for this Roomba."""
    data = config_entry.runtime_data

    # NEW (V4/Prime): separate path -- battery/bin/tank presence comes
    # from PrimeStatusCoordinator's named-shadow data (CurrentStateShadow),
    # not roomba_reported_state()'s Classic shape. See sensor_prime.py's
    # own module docstring for why this project keeps CLOUD_ONLY entities
    # deliberately separate from the Classic SENSORS/RoombaSensor-style
    # machinery rather than threading branches through it.
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_status_coordinator is not None:
            from .prime_coordinator import get_prime_capability_flags

            cap, _dock_cap = get_prime_capability_flags(config_entry)

            entities: list[BinarySensorEntity] = [
                PrimeRobotConnectivitySensor(data.blid, config_entry),
                # NEW (this session): ro-currentstate.dock.error-backed,
                # confirmed type (int), no real error value observed yet.
                PrimeDockErrorSensor(data.blid, config_entry),
            ]
            # CORRECTED (this session, from a field report): gate on the
            # robot actually REPORTING a tank, not on it being able to mop.
            #
            # This used to check `cap.scrub != 0`. A tester's Combo can
            # mop -- so it passed -- but its water lives in the Clean
            # Base, not in the robot. He got a sensor for a tank he does
            # not have.
            #
            # Mop capability and an onboard tank coincide on most
            # hardware, which is exactly why this survived. The field
            # the sensor actually reads is `tankPresent`; if the robot
            # never reports it, there is nothing to show.
            #
            # Absent field means no entity. A present field means one,
            # whatever its value -- False is a real answer ("the tank is
            # out"), only absence means "this robot has no such thing".
            # THE GATE STAYS FIELD-BASED, and this is a deliberate
            # divergence from PR #76.
            #
            # That PR reintroduces `cap.scrub == 0` here as the disable
            # condition. `cap.scrub` is about SCRUBBING; `tankPresent`
            # is about the robot having a tank. They coincide on most
            # hardware, which is why the same reading survived once
            # before -- until @chairstacker got a tank sensor for a tank
            # he does not have, his water being in the Clean Base.
            #
            # Field presence answers the question the sensor asks.
            if _prime_reports_tank(config_entry):
                entities.append(PrimeTankPresentSensor(data.blid, config_entry))
            elif _prime_current_state(config_entry) is not None:
                _forget_prime_entity(hass, config_entry, "mop_tank_present")
            # Made while no state has been read yet: it reads unknown
            # until the first refresh rather than going missing.
            reports_bin = _prime_reports_bin_presence(config_entry)
            if reports_bin is not False:
                entities.append(PrimeBinPresentSensor(data.blid, config_entry))
            else:
                _forget_prime_entity(hass, config_entry, "bin_present")
            # NO CAPABILITY GATE. The four blocking codes are not
            # hardware-specific: 286 (robot off the floor) applies to
            # every robot, and a vacuum-only model can still report the
            # pad-plate pair if a plate is fitted. Gating this would
            # withhold the answer from exactly the robot whose owner
            # cannot work out why a command was refused.
            entities.append(PrimeStartBlockedSensor(data.blid, config_entry))
            # NOT GATED. Any household can carry quiet hours; one that
            # has none reports an empty list and the sensor sits `off`
            # rather than being withheld.
            entities.append(PrimeQuietHoursSensor(data.blid, config_entry))
            entities.extend(_shared_on_prime(config_entry))
            async_add_entities(entities)
        return

    roomba = data.roomba
    blid = data.blid
    state = roomba_reported_state(roomba)

    entities = []

    # Bin full: only create when the robot reports bin.full
    if "full" in (state.get("bin") or {}):
        entities.append(RoombaBinStatus(roomba, blid))

    # Bin present: only create when the robot reports bin.present
    if "present" in (state.get("bin") or {}):
        entities.append(RoombaBinPresentStatus(roomba, blid))

    # Connection sensor: always created
    entities.append(RoombaConnectionStatus(roomba, blid))

    # Mop ready: only for Braava (mopReady dict present in state)
    if "mopReady" in state:
        entities.append(RoombaMopReadyStatus(roomba, blid))
        entities.append(RoombaMopTankPresentStatus(roomba, blid))
        entities.append(RoombaMopLidClosedStatus(roomba, blid))

    # Map saving: only for Smart Map robots (i/s/j/Braava m6).
    # Reads notReady bit 6 — set while the robot is saving or uploading
    # its Smart Map after a training run or boundary edit.
    if capabilities.of_state(state).has_smart_map:
        entities.append(RoombaMapSavingStatus(roomba, blid))

    # v1.7.0 L2 — Maintenance due sensor
    if config_entry.runtime_data.maintenance_store is not None:
        entities.append(RoombaMaintenanceDue(roomba, blid, config_entry))

    # v3.2.0 FURNITURE — layout change detection (requires GridStore)
    if config_entry.runtime_data.grid_store is not None:
        entities.append(RoombaLayoutChangeDetected(roomba, blid, config_entry))

    # v1.7.0 L5 — Start blocked sensor (only when blocking sensors configured)
    if config_entry.options.get(CONF_BLOCKING_SENSORS):
        entities.append(RoombaStartBlocked(roomba, blid, config_entry))

    # v1.8.0 L6 — Schedule hold active sensor (only when robot supports schedHold)
    if "schedHold" in state:
        entities.append(RoombaScheduleHoldActive(roomba, blid, config_entry))

    # v1.9.0 — Braava lid and tank direct sensors
    if "lidOpen" in state:
        entities.append(RoombaMopLidOpen(roomba, blid))
    if "tankPresent" in state:
        entities.append(RoombaMopTankPresentDirect(roomba, blid))

    # v1.9.3 — Mid-mission recharge sensor (all robots)
    entities.append(RoombaMidMissionRecharge(roomba, blid, config_entry))

    # v2.2.0 — Mission active sensor (all robots) — card fix C1
    entities.append(RoombaMissionActive(roomba, blid, config_entry))
    # 4.9: ready for the next mission, past the map work (C10, @msva17).
    entities.append(RoombaReadyForMission(roomba, blid, config_entry))

    # F11 — demand clean blocked sensor (SMART + cloud + demand enabled)
    data = config_entry.runtime_data
    if (
        data.dirt_threshold_manager is not None
        and data.has_cloud
    ):
        entities.append(RoombaDemandCleanBlocked(roomba, blid, config_entry))

    # v2.8.3 — WIFI-CLOUD-HEALTH: robot-side cloud connectivity (always created;
    # returns None when wifistat absent from MQTT state).
    entities.append(RoombaCloudConnected(roomba, blid))

    # v2.8.3 — MQTT-WATCHDOG: silence detection during phase=run (always created).
    entities.append(RoombaMqttStale(roomba, blid, config_entry))

    # v2.8.3 — FW-SENSOR: firmware update indicator (always created; ON for
    # 24 h after softwareVer changes, then auto-resets to OFF).
    entities.append(RoombaFirmwareUpdated(roomba, blid, config_entry))

    async_add_entities(entities)


def _shared_on_prime(config_entry: RoombaConfigEntry) -> list[BinarySensorEntity]:
    """The shared binary sensors whose source a Prime robot has (4.6.0).

    Each reads something Prime has always had -- the maintenance
    entries, the blocking and demand-cleaning managers, the mission
    status in `ro-currentstate`, the software shadow -- and was missing
    only because the Prime branch above returns before the shared part.
    The gates are the Classic ones.
    """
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
    """A shared entity re-renders on every Prime shadow update.

    On Classic the robot's messages drive it (`new_state_filter`); a
    Prime robot sends none of those, so without this the state would
    change only when something else wrote it.
    """

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.vacuum is not None:
            return
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


class RoombaBinStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the Roomba's bin is full."""

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="bin_full",
        name="Bin full",
        translation_key="bin_full",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_bin_full"

    @property
    def is_on(self) -> bool:
        """Return True when the bin is full."""
        return bool((roomba_reported_state(self.vacuum).get("bin") or {}).get("full", False))

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "bin" in new_state


class RoombaBinPresentStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the dust bin is inserted.

    Relevant for i-series robots where the bin is removed by the Clean Base
    during evacuation and may accidentally be left out. When OFF (bin missing),
    the robot cannot start a cleaning mission.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="bin_present",
        name="Bin present",
        translation_key="bin_present",
    )

    # CORRECTED (this session, real field report -- chairstacker):
    # BinarySensorDeviceClass.PRESENCE makes HA display this as
    # "Home"/"Away", which is meaningless (and actively confusing) for a
    # water tank -- that device class exists for people/device trackers.
    # Removing it displays a plain On/Off instead. SAFE for existing
    # automations: a binary_sensor's STATE is always "on"/"off"
    # regardless of device_class; device_class only changes the label
    # the frontend renders. Applied to all five physical-component
    # presence sensors (bin + mop tank, Classic and V4/Prime alike) --
    # the same wrong label affected every one of them equally, and
    # fixing only the one that happened to be reported would have left
    # the others inconsistent for no reason.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_bin_present"

    @property
    def is_on(self) -> bool:
        """Return True when the bin is present."""
        return bool(
            (roomba_reported_state(self.vacuum).get("bin") or {}).get("present", True)
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "bin" in new_state


class RoombaConnectionStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the Roomba is connected via MQTT.

    Uses roombapy's `connected` flag and the on_disconnect callback
    to reflect real-time connectivity without polling.
    """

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
        """Return True when the Roomba MQTT connection is active.

        `connected`, not `roomba_connected`: roombapy 2.x renamed it.
        The old name survived the 4.2 migration because `self.vacuum` is
        typed `Any` on the entity base, so mypy checked nothing here --
        and a missing attribute on a live robot would have made this
        sensor raise on every state read.
        """
        return bool(self.vacuum.connected)

    async def async_added_to_hass(self) -> None:
        """Register both message and disconnect callbacks."""
        await super().async_added_to_hass()
        # Unsubscribe on removal — see IRobotEntity.async_added_to_hass.
        self.async_on_remove(
            self.vacuum.register_on_disconnect_callback(self._on_disconnect)
        )

    def _on_disconnect(self, error: str | None) -> None:
        """Schedule HA state update when the robot disconnects."""
        self.schedule_update_ha_state()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return True


class RoombaMopReadyStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the Braava mop is ready to start.

    Combines two conditions from mopReady:
      - tankPresent: the water tank is inserted
      - lidClosed:   the lid is closed

    Both must be True for the mop to start a mission. When either is False,
    the entity is OFF, making it easy to build an automation that warns the
    user before a scheduled mopping mission.

    Only created when mopReady is present in the state (Braava m6).
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mop_ready",
        name="Mop problem",
        translation_key="mop_ready",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_ready"

    @property
    def is_on(self) -> bool:
        """Return True when the mop has a problem (not ready).

        We use PROBLEM device class: ON = problem = mop NOT ready.
        This ensures the entity shows as a warning in the UI when attention
        is needed, consistent with how bin_full works.
        """
        mop_ready = roomba_reported_state(self.vacuum).get("mopReady", {})
        tank_present = mop_ready.get("tankPresent", True)
        lid_closed = mop_ready.get("lidClosed", True)
        # PROBLEM=ON when mop is NOT ready
        return not (tank_present and lid_closed)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return individual mop-ready conditions as attributes."""
        mop_ready = self.vacuum_state.get("mopReady", {})
        return {
            "tank_present": mop_ready.get("tankPresent"),
            "lid_closed": mop_ready.get("lidClosed"),
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "mopReady" in new_state


class RoombaMopTankPresentStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the Braava water tank is inserted.

    Separate from the combined mop_ready sensor to allow automations that
    specifically check whether the tank has been removed or forgotten.
    Only created on Braava m6 (mopReady present in state).
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mop_tank_present",
        name="Mop tank present",
        translation_key="mop_tank_present",
    )

    # CORRECTED (this session, real field report -- chairstacker):
    # BinarySensorDeviceClass.PRESENCE makes HA display this as
    # "Home"/"Away", which is meaningless (and actively confusing) for a
    # water tank -- that device class exists for people/device trackers.
    # Removing it displays a plain On/Off instead. SAFE for existing
    # automations: a binary_sensor's STATE is always "on"/"off"
    # regardless of device_class; device_class only changes the label
    # the frontend renders. Applied to all five physical-component
    # presence sensors (bin + mop tank, Classic and V4/Prime alike) --
    # the same wrong label affected every one of them equally, and
    # fixing only the one that happened to be reported would have left
    # the others inconsistent for no reason.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_tank_present"

    @property
    def is_on(self) -> bool:
        """Return True when the water tank is inserted."""
        return bool(
            roomba_reported_state(self.vacuum)
            .get("mopReady", {})
            .get("tankPresent", True)
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "mopReady" in new_state


class RoombaMopLidClosedStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON when the Braava lid is closed.

    Separate from the combined mop_ready sensor to allow automations that
    specifically alert when the lid has been left open after a pad change.
    Only created on Braava m6 (mopReady present in state).
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mop_lid_closed",
        name="Mop lid open",
        translation_key="mop_lid_closed",
    )

    _attr_device_class = BinarySensorDeviceClass.OPENING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_lid_closed"

    @property
    def is_on(self) -> bool:
        """Return True when the lid is OPEN (OPENING device class: ON = open).

        Note the inversion: OPENING is ON when open. The lid being open is
        the alert condition, consistent with door/window sensors in HA.
        """
        return not bool(
            roomba_reported_state(self.vacuum)
            .get("mopReady", {})
            .get("lidClosed", True)
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "mopReady" in new_state


class RoombaMapSavingStatus(IRobotEntity, BinarySensorEntity):
    """Binary sensor that is ON while the robot is saving its Smart Map.

    The iRobot firmware sets notReady bit 6 (value 64) during Smart Map
    save/upload operations that follow a training run or boundary edit in
    the iRobot app. While this bit is set:
      - The robot does not respond to region-targeted clean commands
      - Any clean_room or Smart Zone button press will be silently refused
        (the integration already guards against this with error 224)

    This sensor makes that state visible in HA so users can:
      - Build automations that wait for the map save to complete
        before issuing a zone clean
      - Show a warning in the dashboard when commands are blocked
      - Trigger notifications ("Smart Map is updating, please wait")

    Only created for Smart Map robots (i/s/j/Braava m6). The notReady
    field is not present on 900-series or 600-series robots.

    Device class UPDATE: ON = update in progress (map save running),
    OFF = idle (map save complete, commands accepted normally).
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="map_saving",
        name="Smart Map saving",
        translation_key="map_saving",
    )

    _attr_device_class = BinarySensorDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_map_saving"

    @property
    def is_on(self) -> bool:
        """Return True while the robot is saving its Smart Map."""
        not_ready: int = (
            roomba_reported_state(self.vacuum)
            .get("cleanMissionStatus", {})
            .get("notReady") or 0
        )
        return not_ready == _NOT_READY_MAP_SAVING

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return full notReady bitmask value for diagnostics."""
        not_ready: int = (
            roomba_reported_state(self.vacuum)
            .get("cleanMissionStatus", {})
            .get("notReady") or 0
        )
        return {"not_ready_bitmask": not_ready}

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state

class RoombaMaintenanceDue(IRobotEntity, BinarySensorEntity):
    """ON when a part to replace is due or overdue.

    Provides a single trigger point for maintenance automations instead of
    requiring four separate threshold checks. Attributes expose which
    consumables are due and by how many hours they are overdue.

    FROM THE MAINTENANCE ENTRIES (4.5.0), like every other surface: the
    sensor kept its own hour check, and could disagree with the status
    sensor and the list -- a 980 on its series profile, or a part whose
    cloud counter ran out first. The keys and attributes are the ones it
    always had. Without the entries (a robot still starting) it falls
    back to the store's own check.
    """

    entity_description = BinarySensorEntityDescription(
        key="maintenance_due",
        name="Maintenance due",
        translation_key="maintenance_due",
    )

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _shows_maintenance = True

    #: An entry's part to the key this sensor has always reported.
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
        tracker = getattr(self._entry.runtime_data, "maintenance", None)
        if tracker is None:
            return None
        return [
            item for item in tracker.items
            if item.action == "replace" and item.level in ("due", "overdue")
            and item.part in self._DUE_KEYS
        ]

    @property
    def is_on(self) -> bool:
        """Return True when at least one part to replace is due."""
        return bool(self._due_items())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return due consumables, overdue hours, and action slugs."""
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
        """The keys of the parts due: from the entries where they exist,
        else `MaintenanceStore.due_items()` (v3.4.3 FLEET-1)."""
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
    """ON while a smart_start is queued waiting for blocking sensors to clear.

    ON = start is currently blocked/queued (a problem condition).
    OFF = no pending start or all sensors clear.

    Attributes expose which sensors are currently blocking, when queueing
    started, and when the timeout will expire.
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
        """Return True while a start is queued."""
        bm = self._entry.runtime_data.blocking_manager
        return bm is not None and bm.is_queued

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return blocking entity IDs and queue timing."""
        bm = self._entry.runtime_data.blocking_manager
        if bm is None:
            return {}
        return {
            "blocking_entities": bm.blocking_entities,
            "queued_since": bm.queued_since,
            "timeout_at": bm.timeout_at,
        }

    async def async_added_to_hass(self) -> None:
        """Register callback with BlockingManager for immediate state updates."""
        await super().async_added_to_hass()
        bm = self._entry.runtime_data.blocking_manager
        if bm is not None:
            unsub = bm.register_state_callback(self.schedule_update_ha_state)
            self.async_on_remove(unsub)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        # This entity is updated externally when the BlockingManager changes
        # state — always accept updates (the filter is mostly cosmetic here).
        return True


class RoombaScheduleHoldActive(IRobotEntity, BinarySensorEntity):
    """ON when schedHold is True for any reason.

    The `source` attribute distinguishes presence-manager-managed holds
    from manual toggles via ScheduleHoldSwitch, allowing the Lovelace
    card to show the correct schedule zone state.

    Only created when the robot reports schedHold in its state.
    """

    entity_description = BinarySensorEntityDescription(
        key="schedule_hold_active",
        name="Schedule hold active",
        translation_key="schedule_hold_active",
    )

    # NO device class, deliberately (this session).
    #
    # This was BinarySensorDeviceClass.RUNNING, which makes Home
    # Assistant render the states as "Running"/"Not running" -- nonsense
    # for a HOLD. A tester reported the sensor showing Off while a
    # scheduled run was underway and reasonably read that as a bug; Off
    # is correct (nothing is holding the schedule back), but nothing in
    # how it presents itself says so.
    #
    # Same mistake as the presence device class that was on the tank and
    # bin sensors until a7, where it rendered as "Home"/"Away". A device
    # class only changes the label, never the state, so removing it
    # cannot break an automation -- it just stops the entity describing
    # itself wrongly.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_schedule_hold_active"

    @property
    def is_on(self) -> bool:
        """Return True when schedHold is active for any reason."""
        return bool(self.vacuum_state.get("schedHold", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the source of the current hold (presence_manager or manual)."""
        pm = self._entry.runtime_data.presence_manager
        source = "presence_manager" if (pm and pm.is_managed_hold) else "manual"
        return {"source": source}

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "schedHold" in new_state


class RoombaMopLidOpen(IRobotEntity, BinarySensorEntity):
    """Binary sensor: ON when the Braava lid is open.

    A pre-clean alert — if the lid is open the robot refuses to start a
    mission. Pair with an automation that warns the user before a scheduled
    mopping run begins.

    Reads the top-level `lidOpen` MQTT field.
    Only created when `lidOpen` is present in the initial state.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mop_lid_open",
        name="Lid open",
        translation_key="mop_lid_open",
    )

    _attr_device_class = BinarySensorDeviceClass.OPENING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_lid_open"

    @property
    def is_on(self) -> bool:
        return bool(roomba_reported_state(self.vacuum).get("lidOpen", False))

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "lidOpen" in new_state


class RoombaMopTankPresentDirect(IRobotEntity, BinarySensorEntity):
    """Binary sensor: ON when the Braava water tank is physically present.

    Reads the top-level `tankPresent` MQTT field — distinct from
    `mopReady.tankPresent` which combines tank presence with lid state.
    Both sensors coexist without conflict.

    Only created when `tankPresent` is present as a top-level state key.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = BinarySensorEntityDescription(
        key="mop_tank_present_direct",
        name="Tank present",
        translation_key="mop_tank_present_direct",
        # 4.8-3: Robot water tank covers this for everyday use.
        entity_registry_enabled_default=False,
    )

    # CORRECTED (this session, real field report -- chairstacker):
    # BinarySensorDeviceClass.PRESENCE makes HA display this as
    # "Home"/"Away", which is meaningless (and actively confusing) for a
    # water tank -- that device class exists for people/device trackers.
    # Removing it displays a plain On/Off instead. SAFE for existing
    # automations: a binary_sensor's STATE is always "on"/"off"
    # regardless of device_class; device_class only changes the label
    # the frontend renders. Applied to all five physical-component
    # presence sensors (bin + mop tank, Classic and V4/Prime alike) --
    # the same wrong label affected every one of them equally, and
    # fixing only the one that happened to be reported would have left
    # the others inconsistent for no reason.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_tank_present_direct"

    @property
    def is_on(self) -> bool:
        return bool(roomba_reported_state(self.vacuum).get("tankPresent", True))

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "tankPresent" in new_state


class RoombaMidMissionRecharge(_FollowsPrimeShadows, BinarySensorEntity):
    """Binary sensor: ON when the robot is recharging mid-mission.

    Distinguishes two states that the standard VacuumActivity.PAUSED covers:
    - mid-mission recharge: phase=charge AND cycle≠none (this sensor is ON)
    - user-paused:          phase=stop  AND cycle≠none (this sensor is OFF)

    Pair with mission_recharge_minutes to show time remaining until resume.
    Always created on all robots — the condition is universal across firmware.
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
    """ON whenever a mission is in progress — including mid-mission recharge.

    Card fix C1 — binary_sensor.*_mission_active.

    ON when cycle != "none" AND phase is not in the final completion set.
    This covers the full mission arc from start through any mid-mission
    recharge pauses to final dock.

    Distinction from RoombaMidMissionRecharge:
      - MidMissionRecharge: ON only when phase=="charge" AND cycle!="none"
      - MissionActive:      ON for the entire mission (run, hmMidMsn, charge,
                            hmPostMsn, evac...) until cycle returns to "none"

    phase=="charge" with cycle!="none" = mid-mission recharge → still ON.
    phase=="charge" with cycle=="none" = final dock after mission → OFF.
    """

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
        # Mid-mission recharge (charge with the cycle still set) stays ON.
        return mission_in_progress(_reported(self).get("cleanMissionStatus") or {})

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaReadyForMission(IRobotEntity, BinarySensorEntity):
    """ON when the robot will take a new mission now (Classic).

    Docked, no mission, `notReady` 0 for a while, and after a mission its
    map saved and loaded again (mission_handoff). A script that sends one
    room after another waits for this instead of the dock: a room sent
    while the map was being saved was accepted and dropped (@msva17's
    J9+ and Braava jet m6, #286). `waiting_for` says what it waits for.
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
        """Write the state, and wake up when it may change on its own:
        the hold over, or the wait for the map given up."""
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
    """ON when a demand clean was evaluated but blocked by presence or scheduling.

    F11 (v2.4.0) — diagnostic entity. Shows users why demand cleaning
    did not trigger despite dirt density exceeding the threshold.

    ON states:
      - Robot is busy (active mission, mid-mission recharge)
      - BlockingManager.is_queued is True
      - Presence gate blocked (someone home while demand triggered)

    OFF = demand clean would be allowed to fire if density exceeded threshold.
    None = DirtThresholdManager not configured or no evaluation yet.
    """

    entity_description = BinarySensorEntityDescription(
        key="demand_clean_blocked",
        name="Demand clean blocked",
        translation_key="demand_clean_blocked",
    )

    _attr_entity_category = None  # reclassified DIAG→MAIN (v2.6.0)

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_demand_clean_blocked"

    @property
    def is_on(self) -> bool | None:
        """Return True when demand clean is currently blocked.

        ALG3 (v2.6.0): delegates to DirtThresholdManager.gate_blocked() —
        single source of truth for gate logic.
        """
        data = self._config_entry.runtime_data
        dtm = getattr(data, "dirt_threshold_manager", None)
        if dtm is None:
            return None
        blocked, _ = dtm.gate_blocked()
        return bool(blocked)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


# ── v2.8.3 ────────────────────────────────────────────────────────────────────

class RoombaCloudConnected(IRobotEntity, BinarySensorEntity):
    """WIFI-CLOUD-HEALTH (v2.8.3) — robot-side iRobot cloud connectivity.

    ON when the robot reports wifistat.cloud != 0, meaning the robot itself
    can reach iRobot cloud servers.

    Distinct from:
      - RoombaConnectionStatus (MQTT between HA and robot)
      - CLOUD-STALE Repair Issue (HA fetching data from iRobot API)

    Returns None (Unknown) when wifistat is absent from MQTT state — older
    9-series firmware does not send this field.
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
        """Return True when robot reports cloud connectivity."""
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
    """MQTT-WATCHDOG (v2.8.3; phase set broadened then reverted v2.9.0,
    see _MISSION_ACTIVE_PHASES; start-grace added v2.9.0, see
    MQTT_WATCHDOG_START_GRACE_SECONDS) — silence detection during an
    active mission.

    ON when phase=="run" (see _MISSION_ACTIVE_PHASES) AND no MQTT message
    has been received for MQTT_WATCHDOG_SECONDS (5 min) AND the mission
    has been running for at least MQTT_WATCHDOG_START_GRACE_SECONDS
    (7 min) — the first few minutes after undocking can have a genuine,
    benign Wi-Fi gap (reassociation while the robot moves away from the
    router) that isn't a real connectivity problem. Checked on a
    60-second periodic tick.

    When ON:
      - Entity state turns ON (visible in the UI)
      - mqtt_watchdog Repair Issue fires, including the last known phase,
        actual elapsed silence in minutes, and a cloud-connectivity
        cross-check hint (v2.9.0 enrichment).

    When OFF (new message received):
      - Entity turns OFF
      - Repair Issue auto-resolves

    Returns False when no messages have been received at all since HA startup
    (last_mqtt_message_ts == 0.0) — avoids false positives on first boot.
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
        """Start 60-second watchdog tick."""
        await super().async_added_to_hass()
        self._unsub_tick = async_track_time_interval(
            self.hass,
            self._async_watchdog_tick,
            _MQTT_WATCHDOG_TICK,
        )

    async def async_will_remove_from_hass(self) -> None:
        """Cancel watchdog tick and clear any stale issue."""
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None
        ir.async_delete_issue(
            self.hass, DOMAIN, f"mqtt_watchdog_{self._entry.entry_id}"
        )

    @callback
    def _async_watchdog_tick(self, _now: _dt.datetime) -> None:
        """Re-evaluate watchdog state and fire/clear Repair Issue on transition."""
        now_stale = bool(self.is_on)
        if now_stale and not self._was_stale:
            # Transition OFF → ON: MQTT went silent during an active mission.
            #
            # v2.9.0 — a bare "connection lost, check your network" message
            # gives the user nothing to act on, and worse, may be flatly
            # wrong: a robot that is physically stuck/wedged can go quiet on
            # MQTT for long stretches with the local network completely
            # fine (confirmed scenario from real field data, 2026-06-19 —
            # last_stuck_count=165 on the exact mission this watchdog could
            # plausibly fire for). The message now includes the LAST KNOWN
            # PHASE before silence (so the user can immediately tell "it was
            # already stuck" from "it was actively cleaning and vanished"),
            # the ACTUAL elapsed silence duration (not a hardcoded "5
            # minutes" — could be 6 or 60), and the robot's own cloud
            # connectivity status when available (wifistat is absent on
            # 9-series firmware — reported as "unbekannt"/unknown there,
            # never guessed).
            data = self._entry.runtime_data
            last_phase = (
                roomba_reported_state(self.vacuum)
                .get("cleanMissionStatus", {})
                .get("phase", "")
            ) or "unbekannt"
            silence_min = int((_time_mod.time() - data.last_mqtt_message_ts) / 60)

            # v2.9.0 — read wifistat directly rather than looking up the
            # cloud_connected entity by a constructed entity_id string.
            # unique_id is not guaranteed to match the real entity_id slug
            # (HA slugifies independently, users can rename entities) — a
            # raw self.hass.states.get(f"binary_sensor.{...}") guess could
            # silently miss and always report "unknown". Mirrors exactly
            # the same field RoombaCloudConnected.is_on reads.
            #
            # BUGFIX (community report, boutXIII, v2.9.0) — this used to
            # build the cloud-connectivity hint as a hardcoded German
            # sentence fragment and insert it into the {cloud_hint}
            # placeholder of an otherwise-correctly-localized description,
            # so every non-German user saw a German clause stitched into
            # their own language's sentence. _async_watchdog_tick is a
            # @callback (synchronous, can't await a translation lookup), so
            # the fix is three separate, fully-localized translation_keys
            # instead of one key with a server-side-substituted hint value —
            # ir.async_create_issue resolves translation_key per the user's
            # locale the same way it already does for {minutes}/{last_phase}.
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

            # v3.2.0 STUCK-CONTEXT — same OFF->ON transition, same data
            # already computed above (last_phase, silence_min) — fires an
            # actionable event alongside the Repair Issue so users can
            # build a notification without template work, and so
            # logbook.py can record a searchable "Roomba got stuck"
            # entry (mirrors EVENT_MISSION_COMPLETED's existing dual use).
            reported = roomba_reported_state(self.vacuum)
            stuck_count = (reported.get("bbrun") or {}).get("nStuck")
            mts = getattr(data, "mission_timer_store", None)
            last_room = mts.current_room if mts is not None else None
            pose = reported.get("pose")
            last_known_position = None
            if isinstance(pose, dict):
                point = pose.get("point")
                if isinstance(point, dict) and "x" in point and "y" in point:
                    # `x`/`y` stay the firmware's raw values (centimetres,
                    # firmware axis order) for whoever built on them; the
                    # millimetre pairs are what every other position in
                    # Roomba+ carries -- the tracker's `x_mm`/`y_mm` and,
                    # in the maps' frame, `map_x_mm`/`map_y_mm` (4.2.20).
                    try:
                        map_x, map_y = pose_point_to_map_mm(point)
                        last_known_position = {
                            "x": point["x"],
                            "y": point["y"],
                            "x_mm": round(float(point["x"]) * POSE_POINT_CM_TO_MM),
                            "y_mm": round(float(point["y"]) * POSE_POINT_CM_TO_MM),
                            "map_x_mm": round(map_x),
                            "map_y_mm": round(map_y),
                        }
                    except (TypeError, ValueError):
                        last_known_position = {"x": point["x"], "y": point["y"]}

            self.hass.bus.async_fire(EVENT_STUCK, {
                "entry_id": self._entry.entry_id,
                "name": self._entry.title,
                "last_room": last_room,
                "phase": last_phase,
                "stuck_count": stuck_count,
                "minutes_stuck": silence_min,
                "last_known_position": last_known_position,
            })
        elif not now_stale and self._was_stale:
            # Transition ON → OFF: MQTT traffic resumed.
            ir.async_delete_issue(
                self.hass, DOMAIN, f"mqtt_watchdog_{self._entry.entry_id}"
            )
        self._was_stale = now_stale
        self.schedule_update_ha_state(force_refresh=True)

    # v2.9.0 — REVERTED. The phase set was briefly broadened to
    # CLEANING_PHASES | {"stuck", "pause"} on the theory that a robot
    # whose last message before going silent reported "stuck"/"pause"
    # should also be caught. That broadening was speculative — added
    # proactively from a single user screenshot, not a confirmed bug
    # report — and field use the same day confirmed a real, ongoing cost
    # for any robot that gets stuck often (the common case for some
    # hardware/environment combos): firmware appears to push bbrun/
    # cleanMissionStatus updates far less frequently while motionless and
    # "stuck" but otherwise still connected, which is NORMAL low-chatter
    # behaviour, not a connectivity problem. Under the broadened set this
    # fired on essentially every mission with a stuck episode — an 88s+
    # wait inflated to a recurring false alarm on every genuinely-stuck-
    # but-fine robot, not just the rare disconnect-while-stuck case it was
    # meant to catch.
    #
    # Back to "run" only — the watchdog's purpose is specifically network/
    # connectivity diagnosis. A robot that's "stuck" has a navigation or
    # hardware problem, not a network one; that's a job for stuck-pattern
    # detection (L7) and the cancellation/error recurrence Repair Issues,
    # not this sensor. MISSION_END_PHASES ("charge", "hmPostMsn", "stop")
    # and idle ("") remain excluded — quiet there is normal.
    _MISSION_ACTIVE_PHASES = RUNNING_PHASES

    @property
    def is_on(self) -> bool:
        """Return True when MQTT is silent during an active mission."""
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
        # v2.9.0 BUGFIX — see MQTT_WATCHDOG_START_GRACE_SECONDS. Read
        # mssnStrtTm from the same dict already fetched above (NOT via the
        # self.last_mission property — that depends on self.vacuum_state,
        # a CoordinatorEntity-style accessor this entity doesn't wire up;
        # roomba_reported_state(self.vacuum) is the access path this class
        # already uses everywhere else). 0/missing mssnStrtTm means there's
        # nothing to gate on — fall through to the normal silence check
        # rather than suppressing indefinitely.
        mission_start_ts = clean_mission_status.get("mssnStrtTm") or 0
        if mission_start_ts:
            mission_age_sec = _time_mod.time() - mission_start_ts
            if mission_age_sec < MQTT_WATCHDOG_START_GRACE_SECONDS:
                return False
        # v3.2.1 RESUME-GRACE — same benign undock gap (Wi-Fi reassociation
        # while moving away from the router) exists at a RESUME after
        # Zwischenladung or stuck recovery, but mssnStrtTm keeps the
        # ORIGINAL mission start (field-confirmed: 2h20 old at a recharge
        # resume), so the grace above can never cover it.  Gate on the last
        # observed transition into phase="run" instead, stamped by
        # make_mqtt_stamp_callback.  0.0 (no transition seen — e.g. HA
        # restarted mid-mission) falls through to the normal silence check,
        # exactly like a missing mssnStrtTm does above.
        run_transition_ts = data.last_run_transition_ts
        if run_transition_ts:
            run_age_sec = _time_mod.time() - run_transition_ts
            if run_age_sec < MQTT_WATCHDOG_START_GRACE_SECONDS:
                return False
        return (_time_mod.time() - ts) > MQTT_WATCHDOG_SECONDS

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaFirmwareUpdated(_FollowsPrimeShadows, BinarySensorEntity):
    """FW-SENSOR (v2.8.3) — firmware update indicator.

    ON for 24 h after softwareVer changes (detected by callbacks.py comparing
    successive softwareVer values).  Resets to OFF automatically after 24 h.

    OFF = firmware is at the same version as when last seen.
    ON  = firmware was updated within the past 24 hours.
    None = no firmware version seen yet.

    Use with blueprint: 'Notify me when firmware updates.'
    Pairs with sensor.*_firmware_version which shows the current version string.
    """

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
        """Return True when a firmware update was detected within the past 24 h."""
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
    """FURNITURE (v3.2.0) — ON when GridStore has at least one candidate
    cell: reliably covered for a long stretch, now absent for several
    consecutive missions (see GridStore.furniture_candidates()'s
    docstring for the exact bitmask-based detection).

    Deliberately a pure ground-truth reflection of GridStore's current
    state — NOT affected by the companion Repair Issue's dismiss/30-day
    suppression (see repairs.py's async_check_furniture_change). An
    automation relying on this entity's state should see the real
    situation regardless of whether a human has acknowledged the
    notification; the Issue is the separate "please look at this now"
    layer, same separation this project uses elsewhere (e.g.
    consecutive_mission_anomalies always shows the true count).

    extra_state_attributes exposes approximate_location for the first
    candidate cell (x_mm, y_mm) plus the full candidate count — a
    dashboard/automation wanting every candidate's location can call
    GridStore.furniture_candidates() directly via a template.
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
        """v3.2.0 UX fix — always includes furniture_readiness()'s
        learning-progress fields, not just when there's an active
        candidate. Before this fix, a fresh install and a genuinely
        "nothing to report, everything's fine" state looked identical
        (both empty attributes) — there was no way to tell "still
        learning" apart from "already checked, all clear"."""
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
    """Shared base for V4/Prime binary sensors reading from
    PrimeStatusCoordinator's named-shadow data (see prime_coordinator.py's
    own docstring). Not itself a full entity -- concrete subclasses mix
    this in alongside BinarySensorEntity."""

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        # CREATED BUT DISABLED, rather than not created (PR #76,
        # @jouwdan).
        #
        # A capability a robot reports as absent used to mean no entity
        # at all. That hides the decision: nothing tells the owner the
        # entity was considered and withheld, and nothing lets them
        # override a capability report that is wrong for their hardware.
        #
        # Registered-but-disabled says both. It also avoids the orphan
        # problem -- an entity that appears and disappears as a
        # capability flips leaves a dead registry entry behind, which is
        # exactly the "Unmanageable" row @chairstacker found for a
        # favourite.
        self._attr_entity_registry_enabled_default = not disabled

    @property
    def _current_state(self) -> Any:
        """Parses CurrentStateShadow from the coordinator's raw
        ro-currentstate data, or None if not seeded/available yet."""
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
    """V4/Prime equivalent of RoombaBinPresentStatus above -- same
    entity_description/device_class/translation_key, so it presents
    identically regardless of connection type. Reads
    CurrentStateShadow.bin.present (confirmed live, chairstacker) --
    matching the same "present": true structure as roomba_reported_state()'s
    own "bin" dict, just from a different transport."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="bin_present",
        name="Bin present",
        translation_key="bin_present",
    )
    # CORRECTED (this session, real field report -- chairstacker):
    # BinarySensorDeviceClass.PRESENCE makes HA display this as
    # "Home"/"Away", which is meaningless (and actively confusing) for a
    # water tank -- that device class exists for people/device trackers.
    # Removing it displays a plain On/Off instead. SAFE for existing
    # automations: a binary_sensor's STATE is always "on"/"off"
    # regardless of device_class; device_class only changes the label
    # the frontend renders. Applied to all five physical-component
    # presence sensors (bin + mop tank, Classic and V4/Prime alike) --
    # the same wrong label affected every one of them equally, and
    # fixing only the one that happened to be reported would have left
    # the others inconsistent for no reason.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry, disabled=disabled)
        self._attr_unique_id = f"{self.robot_unique_id}_bin_present"

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None or state.bin is None or state.bin.present is None:
            return None
        return bool(state.bin.present)


class PrimeTankPresentSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """THE ROBOT's water tank -- NOT the dock's (issue #27, RESOLVED).

    @chairstacker removed both DOCK tanks on a Roomba 405 and this
    sensor kept reading "present". It was right to: the app keeps three
    separate values, and `tankPresent` is the first of them.

        kTankLevel             the robot's own tank   <- this sensor
        kDockStateTankLevel    dock clean water
        kDockStateGWTankLevel  dock grey (dirty) water

    The app's own error strings confirm the split, and are specific
    where the pad strings were generic:

        "Dock Clean Tank: missing / low / drain issue / possible leak"
        "Dock Dirty Tank: missing / full / clog / pump issue"
        "%s's tank is missing."            <- the robot's
        "Tank missing: switched to vacuum only"

    So nothing here was broken, and the name was the whole problem: a
    sensor called "mop tank present" on a robot whose dock has two tanks
    reads as though it covers them.

    RENAMED accordingly. Dock tank levels would be separate entities
    fed by `gwTankLvl` and a clean-water sibling -- neither appears in
    any capture yet, including from the dock that has them. Whether that
    dock does not report them or they arrive somewhere this integration
    does not read is the open question now, and it is a different one.

    V4/Prime equivalent of RoombaMopTankPresentStatus above -- same
    entity_description/device_class/translation_key. Reads
    CurrentStateShadow.tank_present directly (confirmed live,
    chairstacker: a plain boolean, genuinely distinct from any numeric
    tank-fill-level field -- see that field's own docstring)."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="mop_tank_present",
        name="Mop tank present",
        translation_key="mop_tank_present",
    )
    # CORRECTED (this session, real field report -- chairstacker):
    # BinarySensorDeviceClass.PRESENCE makes HA display this as
    # "Home"/"Away", which is meaningless (and actively confusing) for a
    # water tank -- that device class exists for people/device trackers.
    # Removing it displays a plain On/Off instead. SAFE for existing
    # automations: a binary_sensor's STATE is always "on"/"off"
    # regardless of device_class; device_class only changes the label
    # the frontend renders. Applied to all five physical-component
    # presence sensors (bin + mop tank, Classic and V4/Prime alike) --
    # the same wrong label affected every one of them equally, and
    # fixing only the one that happened to be reported would have left
    # the others inconsistent for no reason.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry, disabled=disabled)
        self._attr_unique_id = f"{self.robot_unique_id}_mop_tank_present"

    @property
    def is_on(self) -> bool | None:
        state = self._current_state
        if state is None:
            return None
        return bool(state.tank_present)



class PrimeDockErrorSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """V4/Prime dock error indicator. Reads
    CurrentStateShadow.dock.error (confirmed live as an int, chairstacker
    -- always 0 in the one real capture seen so far, no actual error
    condition has ever been observed). NEW translation key -- no
    confirmed-equivalent Classic sensor found for this specific,
    dock-scoped error code (distinct from mission-level error codes).
    is_on is True for any nonzero value -- the specific MEANING of a
    given nonzero code is unconfirmed, so the raw value is also
    exposed as an extra_state_attribute for anyone who needs it."""
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="prime_dock_error",
        translation_key="prime_dock_error",
    )
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry, disabled=disabled)
        self._attr_unique_id = f"{self.robot_unique_id}_prime_dock_error"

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

        # THE NAMED REASON, where the code is one of the 86 confirmed
        # DockState members.
        #
        # This is how a dock reports a missing water tank -- there is no
        # presence field for it. The dock state model has thirteen
        # fields and none of them is a tankPresent equivalent; the app
        # reads the error instead:
        #
        #     650  PAD_WASH_CLEAR_FLUID_TANK_MISSING_ERROR   clean water
        #     653  PAD_WASH_GREY_WATER_TANK_MISSING_ERROR    grey water
        #     450  FLUID_REPLENISHMENT_TANK_MISSING_ERROR
        #
        # That resolves issue #27 completely. A tester removed both dock
        # tanks and watched `tankPresent` stay true -- correctly, since
        # that field is the ROBOT's tank. What he was looking for would
        # have appeared here.
        # ONLY WHEN THERE IS AN ERROR. Zero maps to
        # DOCK_NO_COMMON_ERROR, and putting that beside a sensor already
        # reading "off" adds a word without adding information.
        if not state.dock.error:
            return attrs

        try:
            from roombapy_prime.models.robot_info import (  # noqa: PLC0415
                DockState,
            )

            attrs["error_name"] = DockState(state.dock.error).name
        except (ValueError, ImportError):
            # An unlisted code. Deliberately not guessed at -- the raw
            # value above is still there, and a wrong name in an error
            # attribute is worse than none.
            pass

        return attrs


class PrimeRobotConnectivitySensor(IRobotEntity, BinarySensorEntity):
    """The robot's OWN reported connection to the AWS IoT broker --
    read from the named shadow "rw-constatus" (ConnectionStatusShadow),
    confirmed live (chairstacker) with a real bool value via Ghidra
    decompilation of the app's own constructor signature.

    Deliberately distinct from PrimeConnectionHealthSensor
    (sensor_prime.py): that one reflects THIS integration's own
    connection to the robot (this library's watch_mission_timeline()
    health); this one reflects the ROBOT's own self-reported
    connectivity, from a completely different data source
    (PrimeStatusCoordinator's rw-constatus, not PrimeCoordinator's
    mission timeline). The two could legitimately disagree -- e.g. if
    our own connection is fine but the robot itself has briefly lost
    its own link to AWS IoT, or vice versa."""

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
        # None when the shadow lacks the field — unknown, not "off".
        # `bool(None)` used to show a robot of unknown state as disconnected.
        connected = ConnectionStatusShadow.from_json(raw).connected
        return None if connected is None else bool(connected)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


class PrimeStartBlockedSensor(_PrimeStatusSensorBase, BinarySensorEntity):
    """Whether a fault currently stops a mission from starting.

    FOUR CODES, AND THE APP CHECKS EXACTLY THESE FOUR (`blockFault`,
    app 3.0.0). Three of them do not mean the robot is broken -- they
    mean one half of what you would ask is impossible right now:

        287  pad plate fitted      -> mop works, vacuum does not
        290  pad plate missing     -> vacuum works, mop does not
        234  plate fitted, no cloth -> vacuum works, mop does not
        286  robot off the floor   -> neither

    NOT A DIAGNOSTIC ENTITY, unlike almost everything else on this
    platform. A diagnostic entity is hidden from the dashboard by
    default, and the whole value here is being told before sending a
    command that will be refused. `sensor.*_prime_error` already carries
    these details as attributes and is diagnostic -- which is why it was
    not enough on its own.

    IT REPORTS AND DOES NOT GATE. A vacuum command against 287 still
    goes out. The app takes the other route and greys out every dock
    control once a task begins, so a drying cycle it started cannot be
    stopped there -- @chairstacker calls that the big drawback of the
    new UI, and this project deliberately does not copy it.

    READS BOTH SOURCES, because a readiness REFUSAL leaves `error` at 0
    and puts its codes in `cond_not_ready` instead. Checking one of the
    two would miss the case this sensor exists for.
    """
    _live_state = True   # mirrors the robot now; stale when unreachable

    entity_description = BinarySensorEntityDescription(
        key="prime_start_blocked",
        translation_key="prime_start_blocked",
        device_class=BinarySensorDeviceClass.PROBLEM,
    )

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, *, disabled: bool = False
    ) -> None:
        super().__init__(blid, config_entry, disabled=disabled)
        self._attr_unique_id = f"{self.robot_unique_id}_prime_start_blocked"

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
        """The same three answers the error sensor carries, beside a
        state a dashboard shows on its own.

        Duplicated on purpose: an automation branching on this sensor
        should not have to read a second, hidden entity to find out
        WHICH mode is still possible."""
        blocking = self._blocking
        if not blocking:
            return {}
        language = (
            getattr(getattr(self, "hass", None), "config", None)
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
    """Whether the robot is inside a Do Not Disturb window right now.

    THE INFORMATION WAS ALREADY BEING PARSED AND DISCARDED. Quiet hours
    arrive in the same household container as cleaning schedules, and
    the schedule switches skip them on purpose -- toggling one rewrites
    the whole container, so a switch there would let a user overwrite
    quiet hours we only partly understood. Skipping made the switches
    right and left the window invisible.

    READ ONLY ON PURPOSE. `roombapy-prime` has `set_dnd_settings()`, so
    writing is available and deliberately unused: a Prime robot has been
    observed CLEANING inside its own quiet-hours window. The setting
    reads back and its effect is unproven, and a control that appears to
    work and does nothing is worse than no control.

    So this publishes the window and an automation enforces it -- which
    is what the robot is not reliably doing. `windows` carries every
    interval, so an automation can also act ahead of one rather than
    only during it.

    NOT A CAPABILITY QUESTION. Every robot's household can carry quiet
    hours; a household that has none simply reports an empty list, and
    the sensor sits `off` rather than being withheld.

    THERE ARE TWO SOURCES AND THIS READS THE OTHER ONE.
    `get_dnd_settings()` is a dedicated endpoint returning `daily_start`,
    `daily_end`, `ends_at` and `status` -- exactly the shape the
    `set_quiet_hours` action WRITES. This sensor instead reads the
    household schedule container, where quiet hours also appear.
    
    THAT CHOICE WAS MADE FOR THE WRONG REASON: the container was already
    being parsed and filtered, so the data was to hand. Convenience is
    not a source-selection argument, and the write path and the read
    path now disagree about where the truth lives.

    @jouwdan's validation run confirms the dedicated endpoint answers on
    a real Prime account, which removes the one excuse for not using it.
    Left as it is for now because switching sources is a behaviour
    change and this shipped an hour ago -- but the endpoint is the
    better source, and `status` in particular is a field this has no
    equivalent for.

    NAMED "In quiet hours", NOT "Quiet hours", BECAUSE THE SWITCH
    EXISTS. `switch.*_prime_quiet_hours_active` is Do Not Disturb as an
    ad-hoc control; this is whether a SCHEDULED window covers right now.
    They answer different questions and can legitimately disagree -- the
    switch on, this off, because no window covers the moment.

    The first names were "Quiet hours" and "Quiet hours active", which
    a user would reasonably read as one thing and its state. A
    contradiction between two entities is confusing; a contradiction
    between two entities with near-identical names is a bug report.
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
        """The household's quiet-hours windows (prime_quiet_hours_windows)."""
        return prime_quiet_hours_windows(self._config_entry)

    @property
    def is_on(self) -> bool | None:
        """Inside an enabled window, by local clock.

        A DISABLED WINDOW IS NOT A WINDOW. The user switched it off in
        the app; reporting quiet hours for it would be reporting a
        setting rather than a state.

        `enabled is None` COUNTS AS ACTIVE, and that is a decision
        rather than a fall-through. The schedule switches treat None as
        "unanswered" and build no switch, because writing back a
        schedule we never saw would overwrite it. Here nothing is
        written, so the question is only which way to be wrong.
        Reporting quiet hours that may not apply costs a missed cleaning
        window; reporting none that do costs a robot running at night.

        Windows that cross midnight are the normal case for quiet hours
        and are handled by comparing against both ends rather than
        assuming start < end.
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
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
