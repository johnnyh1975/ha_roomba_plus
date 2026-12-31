"""Base entity class for Roomba+ integration."""
from __future__ import annotations

import datetime
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from homeassistant.helpers import device_registry as dr
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .reported_state import roomba_reported_state
from .availability import is_locally_available, local_availability_signal
from .const import (
    MISSION_STOPPED_PHASES,
    DOMAIN,
    neutral_object_id,
    maintenance_changed_signal,
    maintenance_items_signal,
    mission_store_changed_signal,
)

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)


def forget_withheld_entity(hass: Any, domain: str, blid: str, key: str) -> None:
    """Remove the registry entry of an entity this robot no longer gets.

    Only after the robot has reported that it lacks it: the user's name and area go with it.
    """
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(domain, DOMAIN, f"roomba_plus_{blid}_{key}")
    if entity_id is not None:
        registry.async_remove(entity_id)


def _device_info(fields: Mapping[str, Any]) -> DeviceInfo:
    """DeviceInfo from fields: a TypedDict up to Home Assistant 2026.11, then a dataclass.

    Through `Any`, because mypy checks the keys against the TypedDict.
    """
    factory: Any = DeviceInfo
    return cast("DeviceInfo", factory(**fields))


def mission_in_progress(status: Mapping[str, Any]) -> bool:
    """Whether a mission runs: `cycle` is not "none", charging in between included.

    Not by `mssnStrtTm`, which the robot keeps after the mission.
    """
    if status.get("cycle", "none") == "none":
        return False
    return status.get("phase", "") not in MISSION_STOPPED_PHASES


class IRobotEntity(Entity):
    """The base of all entities: device, unique id, and following the robot's messages.

    A subclass overrides `new_state_filter()` to react to its own values only.
    Why: docs/development/vacuum.md#what-every-entity-has
    """

    _attr_should_poll = False
    _attr_has_entity_name = True

    #: True for what the robot does or reports now. In a class, or for one entity.
    #: Why: docs/development/vacuum.md#only-what-is-true-now-becomes-unavailable
    _live_state: bool = False
    #: Write the state when the maintenance entries change.
    _shows_maintenance: bool = False

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: "RoombaConfigEntry | None" = None,
    ) -> None:
        """Prepare the entity and its device. `roomba` is None on Prime.

        Why: docs/development/vacuum.md#the-devices-name-has-one-source
        """
        self.vacuum = roomba
        self._blid = blid

        #: Never None where it is read: a class that reads it takes an entry. Many set it
        #: themselves after this call, so the parameter may be None.
        self._config_entry: RoombaConfigEntry = config_entry  # type: ignore[assignment]
        self.vacuum_state = roomba_reported_state(roomba)

        # Kept, so that a new name makes a new DeviceInfo: from 2026.12 it cannot be changed.
        fields: dict[str, Any]
        if roomba is None and config_entry is not None:
            fields = self._prime_device_fields(blid, config_entry)
        else:
            fields = {
                "identifiers": {(DOMAIN, self.robot_unique_id)},
                "serial_number": (
                    (self.vacuum_state.get("hwPartsRev") or {}).get("navSerialNo")
                ),
                "manufacturer": "iRobot",
                "model": self.vacuum_state.get("sku"),
                "model_id": self.vacuum_state.get("sku"),   # IA74-MI: full SKU in device registry
                "name": self._resolve_name(self.vacuum_state, blid),
                "sw_version": self.vacuum_state.get("softwareVer"),
                "hw_version": str(self.vacuum_state.get("hardwareRev", "")),
            }

        mac_address: str | None = (
            (self.vacuum_state.get("hwPartsRev") or {}).get("wlan0HwAddr")
            or self.vacuum_state.get("mac")
        )
        if mac_address:
            fields["connections"] = {(dr.CONNECTION_NETWORK_MAC, mac_address)}
        self._device_info_fields: dict[str, Any] = fields
        self._attr_device_info = _device_info(fields)

    def _prime_device_fields(self, blid: str, config_entry: "RoombaConfigEntry") -> dict[str, Any]:
        """The device of a Prime robot, named by the entry's title. What is not known is left out."""
        data = config_entry.runtime_data
        serial_info = data.prime_serial_info
        status_coordinator = data.prime_status_coordinator
        coordinator_data = (status_coordinator.data if status_coordinator is not None else None) or {}
        software_shadow = coordinator_data.get("rw-software") or {}

        return {
            "identifiers": {(DOMAIN, self.robot_unique_id)},
            "serial_number": getattr(serial_info, "serial_number", None),
            "manufacturer": "iRobot",
            "model": getattr(serial_info, "sku", None) or getattr(serial_info, "family", None),
            "model_id": getattr(serial_info, "sku", None),
            "name": config_entry.title or f"Roomba {blid[-4:]}",
            "sw_version": software_shadow.get("softwareVer"),
        }


    @property
    def robot_unique_id(self) -> str:
        """The robot's id, the start of every unique id."""
        return f"roomba_plus_{self._blid}"

    @property
    def suggested_object_id(self) -> str | None:
        """The English key at the end of the unique id.

        With an EntityDescription, return its key instead. Never set `_attr_name`.
        Why: docs/development/vacuum.md#an-entity-id-is-english
        """
        uid: str | None = self._attr_unique_id
        if uid:
            prefix = f"{self.robot_unique_id}_"
            if uid.startswith(prefix):
                return neutral_object_id(uid[len(prefix):])
        return None


    @property
    def run_stats(self) -> dict[str, Any]:
        """The lifetime figures: `bbrun`, and `runtimeStats` over it.

        lewis robots have hours and area in the second, the 900 series in the first.
        """
        bbrun = self.vacuum_state.get("bbrun", {})
        runtime = self.vacuum_state.get("runtimeStats", {})
        return {**bbrun, **runtime}  # runtimeStats wins on key collision (hr, sqft, min)

    @property
    def mission_stats(self) -> dict[str, Any]:
        """Lifetime mission counts, `bbmssn`."""
        return dict(self.vacuum_state.get("bbmssn", {}))

    @property
    def nav_stats(self) -> dict[str, Any]:
        """Navigation figures, `bbnav`. Only the 900 series sends them."""
        return self.vacuum_state.get("bbnav") or {}

    @property
    def battery_stats(self) -> dict[str, Any]:
        """Battery figures, `bbchg3`."""
        return dict(self.vacuum_state.get("bbchg3", {}))

    @property
    def dock_stats(self) -> dict[str, Any]:
        """Figures of the charging contacts, `bbchg`.

        nChatters: contact lost for a moment, nKnockoffs: pushed off the dock, nAborts: charging
        broken off, smberr: errors on the battery's bus.
        """
        return self.vacuum_state.get("bbchg") or {}

    @property
    def clean_mission_status(self) -> dict[str, Any]:
        """The running mission, `cleanMissionStatus`."""
        return dict(self.vacuum_state.get("cleanMissionStatus", {}))

    @property
    def tank_level(self) -> int | None:
        """Tank fill level (Braava only)."""
        return self.vacuum_state.get("tankLvl")

    @property
    def dock_tank_level(self) -> int | None:
        """Dock tank fill level."""
        return (self.vacuum_state.get("dock") or {}).get("tankLvl")

    @property
    def last_mission(self) -> Any | None:
        """When the running or last mission started. None on a 900 in its dock, which sends 0.

        The Last mission sensor asks the MissionStore instead.
        """
        ts = self.clean_mission_status.get("mssnStrtTm")
        if ts is None or ts == 0:
            return None
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)


    async def async_added_to_hass(self) -> None:
        """Follow the robot, and correct the device's name.

        By now the robot has sent its whole state, which `__init__` may not have seen.
        """
        if self.vacuum is not None:
            self.async_on_remove(
                self.vacuum.register_on_message_callback(self.on_message)
            )
            self.vacuum_state = roomba_reported_state(self.vacuum)
        if self._live_state:
            # Also when it is back: the value of its own may not come for hours.
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    local_availability_signal(self._blid),
                    self._on_local_availability,
                )
            )
        # After a reset. For all entities, as it is rare.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                maintenance_changed_signal(self._blid),
                self._on_maintenance_changed,
            )
        )
        # These change with every hour of cleaning.
        if self._shows_maintenance:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    maintenance_items_signal(self._blid),
                    self._on_maintenance_changed,
                )
            )
        # After a mission is stored, or the cloud has added to it.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                mission_store_changed_signal(self._blid),
                self._on_maintenance_changed,
            )
        )
        await self._async_update_device_name()
        # Or it would be unavailable until the first message.
        self.schedule_update_ha_state()

    @callback
    def _on_maintenance_changed(self) -> None:
        """Write the state from the stores."""
        self.async_write_ha_state()

    @callback
    def _on_local_availability(self, _available: bool) -> None:
        """Write the state when the robot goes or comes back."""
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """False only for a live value of a robot that is away.

        Why: docs/development/vacuum.md#only-what-is-true-now-becomes-unavailable
        """
        if not super().available:
            return False
        if not self._live_state:
            return True
        return is_locally_available(self._blid)

    async def _async_update_device_name(self) -> None:
        """Write the robot's name to the device registry, which reads it only once by itself.

        Why: docs/development/vacuum.md#the-devices-name-has-one-source
        """
        # Prime has its name from the entry.
        # Why: docs/development/vacuum.md#the-devices-name-has-one-source
        if self.vacuum is None:
            return

        name = self._resolve_name(self.vacuum_state, self._blid)

        self._device_info_fields = {**self._device_info_fields, "name": name}
        self._attr_device_info = _device_info(self._device_info_fields)

        registry = dr.async_get(self.hass)

        # The registry's functions for this differ between versions of Home Assistant.
        device = self.device_entry
        if device is None:
            device = registry.async_get_device(
                identifiers={(DOMAIN, self.robot_unique_id)}
            )
        if device is None:
            _LOGGER.debug(
                "IRobotEntity: device not yet in registry, skipping name patch"
            )
            return

        if device.name_by_user:
            # The user's own name stays.
            return

        if device.name == name:
            return  # Nothing to do

        registry.async_update_device(device.id, name=name)
        _LOGGER.debug("IRobotEntity: device name updated to %r", name)


    @staticmethod
    def _resolve_name(state: dict[str, Any], blid: str) -> str:
        """The robot's name, else "Roomba" and the end of its id."""
        return state.get("name", "").strip() or f"Roomba {blid[-4:]}"


    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Whether this message concerns the entity. By default all but the signal strength."""
        return len(new_state) > 1 or "signal" not in new_state

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Take a message. A disabled entity does nothing: Home Assistant would warn."""
        if not self.enabled:
            return
        state = json_data.get("state", {}).get("reported", {})
        if self.new_state_filter(state):
            self.vacuum_state = roomba_reported_state(self.vacuum)
            self.schedule_update_ha_state()
