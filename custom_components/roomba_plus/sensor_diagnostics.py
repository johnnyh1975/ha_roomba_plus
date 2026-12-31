"""Sensors about the robot and the connection: raw state, firmware, health, resets, best time."""
from __future__ import annotations

from typing import Any
import datetime as dt_stdlib

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    EVENT_HEALTH_CHANGE,
    INTEGRATION_HEALTH_TICK_SECONDS,
)
from .entity import IRobotEntity
from .models import RoombaConfigEntry
from .sensor_helpers import (
    _compute_integration_health,
    _health_band,
    _integration_health_plain_status,
)


class RawStateSensor(IRobotEntity, SensorEntity):
    """The whole state of the robot in the attributes, for unknown models. Off by default.

    Its value is the number of keys.
    """

    entity_description = SensorEntityDescription(
        key="raw_state",
        name="Raw MQTT state",
        translation_key="raw_state",
    )

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_raw_state"

    @property
    def native_value(self) -> int:
        """The number of keys."""
        return len(self.vacuum_state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The state; lists and dicts as JSON."""
        import json as _json
        result: dict[str, Any] = {}
        for key, value in self.vacuum_state.items():
            if isinstance(value, (dict, list)):
                try:
                    result[key] = _json.dumps(value, default=str)
                except Exception:  # noqa: BLE001
                    result[key] = str(value)
            else:
                result[key] = value
        return result

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return True


class RoombaOptimalCleanWindow(IRobotEntity, SensorEntity):
    """The next good time to clean, learned from when the robot was started. Unknown under five starts."""

    entity_description = SensorEntityDescription(
        key="optimal_clean_window",
        name="Optimal clean window",
        translation_key="optimal_clean_window",
    )

    _attr_entity_category = None
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = None  # timestamp sensors have no state_class

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_optimal_clean_window"

    @property
    def native_value(self) -> Any:
        """The next time that hour comes."""
        import datetime as _dt
        pm = self._config_entry.runtime_data.presence_manager
        if pm is None:
            return None
        slot = pm.preferred_window()
        if slot is None:
            return None
        _, hour = slot
        now = _dt.datetime.now(_dt.timezone.utc).astimezone()
        candidate = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if candidate <= now:
            candidate += _dt.timedelta(days=1)
        return candidate

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The share of each hour."""
        pm = self._config_entry.runtime_data.presence_manager
        if pm is None:
            return {}
        windows = pm.presence_windows()
        # JSON has no tuples as keys.
        return {
            "windows": {
                f"{wd}_{hr}": round(score, 3)
                for (wd, hr), score in windows.items()
            },
            "preferred_slot": pm.preferred_window(),
            "window_is_today": pm.window_is_today,
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False
class RoombaFirmwareVersionSensor(IRobotEntity, SensorEntity):
    """The firmware. Keeps its value while the robot is away."""

    entity_description = SensorEntityDescription(
        key="firmware_version",
        name="Firmware version",
        translation_key="firmware_version",
    )

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_firmware_version"

    @property
    def native_value(self) -> str | None:
        """`softwareVer`."""
        return self.vacuum_state.get("softwareVer")

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "softwareVer" in new_state


class RoombaIntegrationHealthSensor(IRobotEntity, SensorEntity):
    """The health of the connection, 0 to 100.

    A timer of 60 s fires `roomba_plus_health_change` when it gets into another band. Not in `native_value`, which is
    read much more often.
    Why: docs/development/figures.md#the-two-scores
    """

    entity_description = SensorEntityDescription(
        key="integration_health",
        name="Integration health",
        translation_key="integration_health",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    )

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_integration_health"
        self._unsub_tick: Any | None = None
        # None at first: then there is nothing it has changed from.
        self._last_health_band: str | None = None
        self._last_health_score: int | None = None

    async def async_added_to_hass(self) -> None:
        """Start the timer."""
        await super().async_added_to_hass()
        self._unsub_tick = async_track_time_interval(
            self.hass,
            self._async_health_tick,
            dt_stdlib.timedelta(seconds=INTEGRATION_HEALTH_TICK_SECONDS),
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None

    @callback
    def _async_health_tick(self, _now: Any) -> None:
        """Work it out again and fire the event. No notice: there is nothing for the user to do."""
        # The first time only takes note.
        score, _ = _compute_integration_health(self.hass, self._entry)
        band = _health_band(score)
        if self._last_health_band is not None and band != self._last_health_band:
            self.hass.bus.async_fire(
                EVENT_HEALTH_CHANGE,
                {
                    "entry_id": self._entry.entry_id,
                    "name": self._entry.title,
                    "score": score,
                    "previous_score": self._last_health_score,
                    "band": band,
                    "previous_band": self._last_health_band,
                },
            )
        self._last_health_band = band
        self._last_health_score = score

        self.schedule_update_ha_state(force_refresh=True)

    @property
    def native_value(self) -> int:
        score, _ = _compute_integration_health(self.hass, self._entry)
        return score

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        _, breakdown = _compute_integration_health(self.hass, self._entry)
        status_text, recommendation = _integration_health_plain_status(
            self.hass, breakdown
        )
        return {
            **breakdown,
            "status_text": status_text,
            "recommendation": recommendation,
        }
class RoombaResetDiagnosticsSensor(IRobotEntity, SensorEntity):
    """How often the robot has restarted itself, by cause (`bbrstinfo`). The state is safety restarts.

    Not part of the health score: `nOomRst` is sent by the j series only.
    """

    _attr_translation_key = "reset_diagnostics_summary"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_reset_diagnostics"

    @property
    def suggested_object_id(self) -> str:
        return "reset_diagnostics"

    @property
    def _info(self) -> dict[str, Any]:
        return self.vacuum_state.get("bbrstinfo") or {}

    @property
    def native_value(self) -> int | None:
        """Restarts for safety, the one worth looking at."""
        info = self._info
        if not info:
            return None
        return info.get("nSafRst")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """All causes. `nOomRst` only where it is sent."""
        info = self._info
        attrs: dict[str, Any] = {
            "nav_resets": info.get("nNavRst"),
            "mobility_resets": info.get("nMobRst"),
            "safety_resets": info.get("nSafRst"),
            "safety_reset_causes": info.get("safCauses"),
        }
        if "nOomRst" in info:
            attrs["oom_resets"] = info.get("nOomRst")
        return attrs
