"""The events of a robot as entities.

Why: docs/development/notices.md#every-event-is-an-entity-too
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import (
    EVENT_COMMAND_NOT_DELIVERED,
    EVENT_START_BLOCKED,
    EVENT_START_TIMEOUT,
    EVENT_START_WAITING,
    EVENT_MISSION_COMPLETED,
    EVENT_MISSION_RESULT,
    EVENT_MISSION_STARTED,
    EVENT_ROOM_COMPLETED,
    EVENT_STATE_FROZEN,
    EVENT_STUCK,
    maintenance_event_signal,
)
from .maintenance_model import EVENT_TYPES as MAINTENANCE_EVENT_TYPES
from .mission_result import RESULT_TYPES
from .entity import IRobotEntity
from .models import ConnectionType, RoombaConfigEntry

PARALLEL_UPDATES = 0

#: (key, event, kind). The key is also the translation key.
_MOMENTS: tuple[tuple[str, str, str], ...] = (
    ("mission_started", EVENT_MISSION_STARTED, "mission_started"),
    ("mission_completed", EVENT_MISSION_COMPLETED, "mission_completed"),
    ("room_completed", EVENT_ROOM_COMPLETED, "room_completed"),
    ("stuck", EVENT_STUCK, "stuck"),
)

_CLASSIC_ONLY: frozenset[str] = frozenset()

#: Why: docs/development/notices.md#every-event-is-an-entity-too
_GROUPED_MOMENTS: tuple[tuple[str, dict[str, str]], ...] = (
    ("command", {
        EVENT_COMMAND_NOT_DELIVERED: "not_delivered",
        EVENT_STATE_FROZEN: "state_frozen",
        EVENT_START_BLOCKED: "start_blocked",
        EVENT_START_TIMEOUT: "start_timeout",
        EVENT_START_WAITING: "start_waiting",
    }),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = config_entry.runtime_data
    prime = data.connection_type == ConnectionType.CLOUD_ONLY
    entities: list[EventEntity] = [
        RoombaMomentEvent(
            None if prime else data.roomba, data.blid, config_entry,
            key=key, bus_event=bus_event, event_type=event_type,
        )
        for key, bus_event, event_type in _MOMENTS
        if not (prime and key in _CLASSIC_ONLY)
    ]
    if data.maintenance is not None:
        entities.append(
            RoombaMaintenanceEvent(None if prime else data.roomba, data.blid, config_entry)
        )
    entities.append(RoombaMissionResultEvent(
        None if prime else data.roomba, data.blid, config_entry,
    ))
    for key, bus_events in _GROUPED_MOMENTS:
        entities.append(RoombaGroupedEvent(
            None if prime else data.roomba, data.blid, config_entry,
            key=key, bus_events=bus_events,
        ))
    async_add_entities(entities)


class RoombaMomentEvent(IRobotEntity, EventEntity):
    """One event of this robot."""

    _attr_has_entity_name = True

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        *,
        key: str,
        bus_event: str,
        event_type: str,
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._bus_event = bus_event
        self._event_type = event_type
        self._attr_translation_key = key
        self._attr_event_types = [event_type]
        self._attr_unique_id = f"{self.robot_unique_id}_{key}"

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Changes with an event, not with a message."""
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(self._bus_event, self._on_bus_event)
        )

    @callback
    def _on_bus_event(self, event: Event[Any]) -> None:
        payload = dict(event.data or {})
        # Only of this robot.
        if payload.get("entry_id") != self._config_entry.entry_id:
            return
        self._trigger_event(self._event_type, payload)
        self.async_write_ha_state()


class RoombaMaintenanceEvent(IRobotEntity, EventEntity):
    """A task is due, overdue, done or put off. Once per change, also over a restart."""

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance"
    _attr_event_types = list(MAINTENANCE_EVENT_TYPES)

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_maintenance"

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, maintenance_event_signal(self._blid), self._on_maintenance,
            )
        )

    @callback
    def _on_maintenance(self, event_type: str, payload: dict[str, Any]) -> None:
        self._trigger_event(event_type, payload)
        self.async_write_ha_state()


class RoombaGroupedEvent(IRobotEntity, EventEntity):
    """Several events that answer one question."""

    _attr_has_entity_name = True

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        *,
        key: str,
        bus_events: dict[str, str],
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._bus_events = dict(bus_events)
        self._attr_translation_key = key
        self._attr_event_types = list(bus_events.values())
        self._attr_unique_id = f"{self.robot_unique_id}_{key}"

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Changes with an event, not with a message."""
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        for bus_event in self._bus_events:
            self.async_on_remove(
                self.hass.bus.async_listen(bus_event, self._on_bus_event)
            )

    @callback
    def _on_bus_event(self, event: Event[Any]) -> None:
        payload = dict(event.data or {})
        if payload.get("entry_id") != self._config_entry.entry_id:
            return
        event_type = self._bus_events.get(str(event.event_type))
        if event_type is None:
            return
        self._trigger_event(event_type, payload)
        self.async_write_ha_state()


class RoombaMissionResultEvent(IRobotEntity, EventEntity):
    """How a mission ended, by kind, with the rooms it left out."""

    _attr_has_entity_name = True
    _attr_translation_key = "mission_result"
    _attr_event_types = list(RESULT_TYPES)

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_mission_result"

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_MISSION_RESULT, self._on_result)
        )

    @callback
    def _on_result(self, event: Event[Any]) -> None:
        payload = dict(event.data or {})
        if payload.get("entry_id") != self._config_entry.entry_id:
            return
        if payload.get("type") not in RESULT_TYPES:
            return
        self._trigger_event(str(payload["type"]), payload)
        self.async_write_ha_state()
