"""The robot's place by name: the room, or why there is none.

Why: docs/development/tracker.md#a-place-or-why-there-is-none
"""
from __future__ import annotations

import logging

from typing import TYPE_CHECKING, Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .reported_state import loaded_data, roomba_reported_state
from .const import (
    DOCK_TASK_PHASES,
    FRAME_POSE,
    MISSION_END_PHASES,
    POSE_POINT_CM_TO_MM,
)
from .geometry_utils import pose_point_to_map_mm
from .robot_on_map import robot_on_map
from .entity import IRobotEntity
from .structural_failures import record_failure, record_success
from .models import (
    ConnectionType,
    RoombaConfigEntry,
    prime_names_by_map,
    prime_region_map,
)

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# The state is text, so it is translated here.
_DOCKED_LABEL: dict[str, str] = {
    "de": "Angedockt",
    "en": "Docked",
    "es": "Acoplado",
    "fr": "Sur la base",
    "it": "Sulla base",
    "nl": "Gedockt",
    "pl": "Zadokowany",
    "pt": "Na base",
}
_STUCK_LABEL: dict[str, str] = {
    "de": "Steckt fest",
    "en": "Stuck",
    "es": "Atascado",
    "fr": "Coincé",
    "it": "Bloccato",
    "nl": "Vastgelopen",
    "pl": "Utknął",
    "pt": "Preso",
}

_ERROR_LABEL: dict[str, str] = {
    "de": "Fehler",
    "en": "Error",
    "es": "Error",
    "fr": "Erreur",
    "it": "Errore",
    "nl": "Fout",
    "pl": "Błąd",
    "pt": "Erro",
}

#: Emptying, washing, drying: it takes minutes and can be heard.
_DOCK_TASK_LABEL: dict[str, str] = {
    "de": "Dock arbeitet",
    "en": "Dock busy",
    "es": "Base en marcha",
    "fr": "Base en action",
    "it": "Base al lavoro",
    "nl": "Dock bezig",
    "pl": "Stacja pracuje",
    "pt": "Base a trabalhar",
}

#: Away from the dock.
_STOPPED_LABEL: dict[str, str] = {
    "de": "Angehalten",
    "en": "Stopped",
    "es": "Detenido",
    "fr": "Arrêté",
    "it": "Fermo",
    "nl": "Gestopt",
    "pl": "Zatrzymany",
    "pt": "Parado",
}

_ACTIVE_FALLBACK_LABEL: dict[str, str] = {
    "de": "Unterwegs",
    "en": "Cleaning",
    "es": "Limpiando",
    "fr": "Nettoyage",
    "it": "Pulizia",
    "nl": "Schoonmaken",
    "pl": "Sprzątanie",
    "pt": "A limpar",
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Every robot gets one."""
    roomba = config_entry.runtime_data.roomba
    blid = config_entry.runtime_data.blid
    async_add_entities([RoombaDeviceTracker(roomba, blid, config_entry)])


class RoombaDeviceTracker(IRobotEntity, TrackerEntity):
    """Where the robot is."""

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    _attr_name = None
    _attr_translation_key = "position"
    # Home Assistant switches a tracker without MAC address and device off by default.
    _attr_entity_registry_enabled_default = True

    def __init__(
        self, roomba: Any, blid: str, config_entry: RoombaConfigEntry
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        #: Ids that were looked at, also those left out.
        self._seen_region_ids: set[str] = set()
        self._attr_unique_id = f"{self.robot_unique_id}_position"
        #: Prime only: {name: qualified id}.
        self._prime_rooms: dict[str, str] = {}

    @property
    def suggested_object_id(self) -> str | None:
        """None: the entity id is made of the name of the device alone."""
        return None

    @property
    def source_type(self) -> SourceType:
        # There is no type for a position the robot works out itself.
        return SourceType.ROUTER

    def _label(self, table: dict[str, str]) -> str:
        lang = (self.hass.config.language or "en")[:2]
        return table.get(lang, table["en"])

    @property
    def state(self) -> str | None:
        """The room, or why there is none. `location_name` ends in Home Assistant 2027.7.

        Why: docs/development/tracker.md#a-place-or-why-there-is-none
        """
        data = self._config_entry.runtime_data

        # A Prime robot has its phase in its status.
        if data.connection_type is ConnectionType.CLOUD_ONLY:
            coordinator = data.prime_status_coordinator
            shadows = (coordinator.data if coordinator is not None else None) or {}
            _status = (
                (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus")
                or {}
            )
            phase = _status.get("phase", "")
        else:
            state = roomba_reported_state(self.vacuum)
            _status = state.get("cleanMissionStatus") or {}
            phase = _status.get("phase", "")

        # First: a robot that failed to dock reports an end phase too.
        _err = _status.get("error")
        if isinstance(_err, int) and _err != 0:
            return self._label(_ERROR_LABEL)

        # It stands where it was stopped. With an open mission it is only paused.
        if phase == "stop":
            if (_status.get("cycle") or "none") != "none":
                room = self._resolve_room(data)
                if room:
                    return room
            return self._label(_STOPPED_LABEL)

        if phase in MISSION_END_PHASES or phase == "":
            return self._label(_DOCKED_LABEL)

        # The dock works, the robot stands in it.
        if phase in DOCK_TASK_PHASES:
            return self._label(_DOCK_TASK_LABEL)

        # No end phase, since the mission is not over.
        if phase == "stuck":
            return self._label(_STUCK_LABEL)

        room = self._resolve_room(data)
        if room:
            return room
        return self._label(_ACTIVE_FALLBACK_LABEL)

    def _resolve_room(self, data: RoombaData) -> str | None:
        """The room, in the way this robot allows."""
        # First: `map_capability` is NONE on Prime.
        if data.connection_type is ConnectionType.CLOUD_ONLY:
            return self._resolve_prime_room(data)

        if data.map_capability.value == "smart":
            return self._resolve_smart_tier_room(data)
        return self._resolve_ephemeral_tier_room(data)

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)

        # A robot that is asked for its position: written with each answer.
        live = self._config_entry.runtime_data.live_position
        if live is not None:
            self.async_on_remove(
                live.add_listener(lambda _position: self.async_write_ha_state())
            )

        # The names come from the cloud, which cannot be asked while the state is read.
        data = self._config_entry.runtime_data
        if data.connection_type is ConnectionType.CLOUD_ONLY:
            await self._async_refresh_prime_rooms()
            coordinator = data.prime_coordinator
            if coordinator is not None:
                self.async_on_remove(
                    coordinator.async_add_listener(self._handle_prime_update)
                )

            # The state is made from this one, the names come from the other.
            status_coordinator = data.prime_status_coordinator
            if status_coordinator is not None:
                self.async_on_remove(
                    status_coordinator.async_add_listener(
                        self.async_write_ha_state
                    )
                )

    @callback
    def _handle_prime_update(self) -> None:
        """Write the state, and read names that are still missing.

        Why: docs/development/tracker.md#names-come-after-the-entity
        """
        self.async_write_ha_state()
        # Why: docs/development/tracker.md#names-come-after-the-entity
        data = loaded_data(self._config_entry)
        _flat = (data.prime_room_names if data is not None else None) or {}
        # Ids and not counts: two regions can have one name.
        _unseen = {str(rid) for rid in _flat} - self._seen_region_ids
        if not self._prime_rooms or _unseen:
            self._config_entry.async_create_task(
                self.hass, self._async_refresh_prime_rooms()
            )

    async def _async_refresh_prime_rooms(self) -> None:
        """Read the names, at the start and when some are missing."""
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        try:
            backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
            if backend is not None:
                self._prime_rooms = await backend.available_rooms()

                # The rooms have no zones among them. A room keeps its name against a zone.
                zones = self._config_entry.runtime_data.prime_room_names or {}
                for region_id, name in zones.items():
                    if name and str(name) not in self._prime_rooms:
                        self._prime_rooms[str(name)] = str(region_id)
                # Also those left out, or it would be asked again with every message.
                if not hasattr(self, "_seen_region_ids"):
                    self._seen_region_ids = set()
                self._seen_region_ids |= {str(r) for r in zones}

                record_success("prime room names")
        except Exception:  # noqa: BLE001
            record_failure("prime room names", "refreshing room names")
            _LOGGER.debug("roomba_plus: could not refresh Prime room names", exc_info=True)

    def _resolve_prime_room(self, data: RoombaData) -> str | None:
        """The room of the last event in the timeline.

        Not from the plan: that is there only for missions started here.
        """
        coordinator = data.prime_coordinator
        report = coordinator.data if coordinator is not None else None
        if report is None:
            return None

        # `room` and `travel` have a `region_id`, `zone` has a `zone_id`.
        region_id: str | None = None
        for entry in getattr(report, "event", None) or []:
            room_event = getattr(entry, "room", None)
            if room_event is not None and getattr(room_event, "region_id", None):
                region_id = str(room_event.region_id)
            zone_event = getattr(entry, "zone", None)
            if zone_event is not None and getattr(zone_event, "zone_id", None):
                region_id = str(zone_event.zone_id)

        if not region_id:
            return None

        # By the map the robot is on, where there are several.
        region_map = prime_region_map(data, region_id)
        if region_map is not None:
            return prime_names_by_map(data)[region_map][region_id]
        for name, qualified in self._prime_rooms.items():
            # A room is "MAP/15", a zone "MAP/zid_101".
            _tail = str(qualified).rsplit("/", 1)[-1]
            if (
                _tail == str(region_id)
                # Written out, since `room_cleaning` cannot be imported here.
                or _tail == f"zid_{region_id}"
                or qualified == region_id
            ):
                return name

        # Without a name yet.
        return f"Room {region_id}"

    def _resolve_smart_tier_room(self, data: RoombaData) -> str | None:
        """The same as in the progress sensor."""
        from .sensor import _resolve_smart_tier_room_state
        room_state = _resolve_smart_tier_room_state(self._config_entry)
        return room_state.get("current_room")

    def _resolve_ephemeral_tier_room(self, data: RoombaData) -> str | None:
        """None: for a 900 the room is not worked out here."""
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {}


        # In centimetres from the robot, in millimetres here.
        state = roomba_reported_state(self.vacuum)
        pose = state.get("pose")
        if isinstance(pose, dict):
            point = pose.get("point", {})
            x = point.get("x")
            y = point.get("y")
            if x is not None and y is not None:
                attrs["x_mm"] = round(float(x) * POSE_POINT_CM_TO_MM)
                attrs["y_mm"] = round(float(y) * POSE_POINT_CM_TO_MM)
                # The first pair is in the robot's axes, this one in the map's.
                map_x, map_y = pose_point_to_map_mm(point)
                attrs["map_x_mm"] = round(map_x)
                attrs["map_y_mm"] = round(map_y)
                attrs["frame"] = FRAME_POSE

        data = self._config_entry.runtime_data

        # For a robot that is asked. `position_source` says so.
        live = data.live_position
        if (
            "x_mm" not in attrs
            and live is not None
            and live.latest is not None
        ):
            attrs["x_mm"] = round(live.latest.x * 1000.0)
            attrs["y_mm"] = round(live.latest.y * 1000.0)
            robot = robot_on_map(self._config_entry, {})
            if robot is not None:
                attrs["map_x_mm"] = round(robot.x_mm)
                attrs["map_y_mm"] = round(robot.y_mm)
                attrs["frame"] = robot.frame
            attrs["position_source"] = "request"
        mts = data.mission_timer_store
        phase = (state.get("cleanMissionStatus") or {}).get("phase", "")
        if (
            mts is not None
            and mts.mission_id is not None
            and phase not in MISSION_END_PHASES
            and phase != ""
        ):
            room = self._resolve_room(data)
            attrs["room"] = room

            # For automations: an area keeps its id when a room is renamed.
            area_id = self._async_area_for(room) if room else None
            if area_id:
                attrs["area_id"] = area_id

            if data.map_capability.value == "smart":
                from .sensor import _resolve_smart_tier_room_state
                room_state = _resolve_smart_tier_room_state(self._config_entry)
                attrs["next_room"] = room_state.get("next_room")

        return attrs

    def _async_area_for(self, room: str) -> str | None:
        """The area of this room.

        Why: docs/development/tracker.md#from-a-room-to-an-area
        """
        from .area_resolver import async_area_for_room  # noqa: PLC0415

        return async_area_for_room(
            self.hass, self._config_entry, room,
            self._prime_rooms,
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state or "pose" in new_state
