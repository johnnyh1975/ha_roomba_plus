"""The buttons of a Prime robot: favorites, locate, skip, repeat, zone, dock, parts.

Classic's others (spot, off, sleep, map training) have no known command here.
Why: docs/development/controls.md
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .mission_record import MissionRecord
from .const import (
    CONF_PRIME_FAVORITE_BUTTONS,
    DEFAULT_PRIME_FAVORITE_BUTTONS,
    DOMAIN,
)
from .button import SkipRoomButton
from .entity import IRobotEntity
from .prime_parts import parts_the_robot_cannot_have
from .entity_cleanup import async_remove_stale_entities
from .favorites import async_run_favorite
from .prime_commands import _send_confirmed
from .services import async_send_watched
from .prime_coordinator import _dock_reports_itself, get_prime_capability_flags
# Used from here elsewhere. prime_favorites cannot make a cycle.
from .prime_favorites import (  # noqa: F401
    _favorite_is_for,
    _is_internal_favorite_name,
    _raw_favorite_is_for,
    async_favorites_attribute,
)
from .robot_log import robot_logger
from .sensor_prime import _KNOWN_PARTS

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)


class PrimeFavoriteButton(IRobotEntity, ButtonEntity):
    """One favorite, known by its id: it can be renamed in the app.

    Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_has_entity_name = True

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        favorite_id: str,
        name: str,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._favorite_id = favorite_id
        self._attr_translation_key = "prime_favorite"
        self._attr_translation_placeholders = {"favorite": name or favorite_id}
        # Without it Home Assistant does not register the entity.
        self._attr_unique_id = f"{self.robot_unique_id}_favorite_{favorite_id}"

    @property
    def suggested_object_id(self) -> str:
        """From the id: the same in every language, and after a new name in the app."""
        return f"favorite_{self._favorite_id}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"favorite_id": self._favorite_id}

    async def async_press(self) -> None:
        """Run the favorite as the action does. Its commands are read again, for edits in the app."""
        if not await async_send_watched(
            self.hass, self._config_entry, "favorite",
            lambda: async_run_favorite(self._config_entry, self._favorite_id),
        ):
            robot_logger(_LOGGER, self._config_entry).warning(
                "roomba_plus: favorite %s could not be run -- deleted in the "
                "iRobot app, or carrying no commands",
                self._favorite_id,
            )


@dataclass(frozen=True, kw_only=True)
class PrimeDockCommand:
    """One dock action, its wire command and the flag that gates it."""

    key: str
    command: str
    #: The ability of the dock, not of the robot.
    dock_cap_attr: str
    #: What replaces this button. It still works, and is off for new robots.
    deprecated_by: str | None = None
    ready_states: tuple[int, ...] | None = None
    #: The field of the dock `ready_states` is about.
    #: Why: docs/development/controls.md#the-dock-has-three-states-at-once
    state_attr: str | None = None


#: The dock's commands, as the app names them.
#: Why: docs/development/controls.md#more-than-the-app-offers-on-purpose
PRIME_DOCK_COMMANDS: tuple[PrimeDockCommand, ...] = (
    PrimeDockCommand(
        key="prime_empty_bin", command="evac", dock_cap_attr="evac",
        ready_states=(301, 355, 305), state_attr="state",
    ),
    PrimeDockCommand(
        key="prime_wash_pad", command="washpad", dock_cap_attr="pad_wash",
        ready_states=(601,), state_attr="pw_state",
    ),
    PrimeDockCommand(
        key="prime_stop_pad_dry", deprecated_by="switch.<robot>_pad_dry", command="stoppaddry", dock_cap_attr="pad_dry",
        # Why: docs/development/controls.md#more-than-the-app-offers-on-purpose
        ready_states=(702,), state_attr="pd_state",
    ),
    PrimeDockCommand(
        key="prime_start_pad_dry", deprecated_by="switch.<robot>_pad_dry", command="drypad", dock_cap_attr="pad_dry",
        ready_states=(701, 703), state_attr="pd_state",
    ),
)


class PrimeDockButton(IRobotEntity, ButtonEntity):
    """One dock command: empty the bin, wash the pad, dry it, stop drying.

    The dock's abilities count, and only an explicit 0 is a no.
    Why: docs/development/controls.md#the-dock-has-three-states-at-once
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_has_entity_name = True

    def __init__(
        self, blid: str, config_entry: RoombaConfigEntry, command: PrimeDockCommand
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._command = command
        self._attr_translation_key = command.key
        self._attr_unique_id = f"{self.robot_unique_id}_{command.key}"
        if command.deprecated_by is not None:
            # Off for new robots only. Automations go on working.
            self._attr_entity_registry_enabled_default = False

    @property
    def suggested_object_id(self) -> str:
        return self._command.key

    @property
    def available(self) -> bool:
        """When the dock can do it: no mission, no dock error, and a fitting state. Unknown is yes.

        Why: docs/development/controls.md#the-dock-has-three-states-at-once
        """
        if not super().available:
            return False

        state = self._current_state
        dock = getattr(state, "dock", None) if state is not None else None
        if dock is None:
            return True

        error = getattr(dock, "error", None)
        if isinstance(error, int) and 500 <= error <= 599:
            return False

        mission = getattr(state, "mission", None)
        cycle = getattr(mission, "cycle", None) if mission is not None else None
        if cycle in ("clean", "spot", "dock"):
            return False

        rule = self._command
        if rule.ready_states is None or rule.state_attr is None:
            return True
        current = getattr(dock, rule.state_attr, None)
        # An IntEnum, or an int in older messages.
        value = getattr(current, "value", current)
        if not isinstance(value, int):
            return True
        return value in rule.ready_states

    @property
    def _current_state(self) -> Any:
        """The parsed ro-currentstate shadow, or None if not seeded."""
        from roombapy_prime.models import CurrentStateShadow  # noqa: PLC0415

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-currentstate")
        if raw is None:
            return None
        return CurrentStateShadow.from_json(raw)

    async def async_added_to_hass(self) -> None:
        """Follow the status coordinator, so that `available` keeps up."""
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )

    async def async_press(self) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="robot_not_connected",
            )
        # Why: docs/development/controls.md#some-states-are-only-remembered
        await _send_confirmed(robot, self._command.command)


class PrimeLocateButton(IRobotEntity, ButtonEntity):
    """The robot says where it is."""
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_has_entity_name = True
    _attr_translation_key = "prime_locate"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_locate"

    @property
    def suggested_object_id(self) -> str:
        return "locate"

    async def async_press(self) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is not None:
            await _send_confirmed(robot, "find")


class PrimeSkipRoomButton(SkipRoomButton):
    """Skip the room the robot is cleaning."""

    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)

    @property
    def _cleaning(self) -> bool:
        """`run` in a cleaning. A mapping run has the same phase and no room to skip."""
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        state = ((coordinator.data if coordinator is not None else None) or {}).get("ro-currentstate") or {}
        status = state.get("cleanMissionStatus") or {}
        return status.get("phase") == "run" and status.get("cycle") == "clean"

    async def async_added_to_hass(self) -> None:
        """Follow the status coordinator, so that it comes and goes with the mission."""
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )


class PrimeRepeatMissionButton(IRobotEntity, ButtonEntity):
    """Repeat the last mission: its rooms, map, order and mode from the newest record that
    names them. A whole-home mission is a plain start.

    Why: docs/development/controls.md#repeat-last-mission-asks-two-sources
    """

    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached
    _attr_translation_key = "repeat_mission"
    _attr_entity_category = None

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_repeat_mission"

    def _last_mission(self) -> MissionRecord | None:
        store: MissionStore | None = self._config_entry.runtime_data.mission_store
        for record in reversed(list(store.records if store is not None else [])):
            if record.scope in ("rooms", "whole_home"):
                return record
        return None

    async def async_press(self) -> None:
        record = self._last_mission()
        if record is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_last_mission",
            )
        if record.scope == "whole_home":
            await self._async_start_whole_home()
            return
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_last_mission",
            )
        map_id = record.requested_map_id
        if not map_id:
            # An old record does not say which ids were zones.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="repeat_mission_unknown",
            )
        zones = set(record.requested_zone_ids or [])
        room_ids = [
            f"{map_id}/" + (f"zid_{rid}" if rid in zones else rid)
            for rid in record.requested_region_ids or []
        ]
        mode = (record.command or {}).get("operatingMode")
        modes: list[int | None] | None = (
            [mode] * len(room_ids) if isinstance(mode, int) else None
        )
        await async_send_watched(
            self.hass, self._config_entry, "repeat_last_mission",
            lambda: backend.clean_rooms(room_ids, operating_mode=modes),
        )

    async def _async_start_whole_home(self) -> None:
        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        vacuum_id = er.async_get(self.hass).async_get_entity_id(
            "vacuum", DOMAIN, self.robot_unique_id
        )
        if vacuum_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_last_mission",
            )
        await self.hass.services.async_call(
            "vacuum", "start", {"entity_id": vacuum_id}, blocking=True,
        )


async def async_build_prime_buttons(
    config_entry: RoombaConfigEntry,
) -> list[ButtonEntity]:
    """The buttons made at setup. Those of dock, parts and favorites are looked up again later."""
    data = config_entry.runtime_data
    robot = data.prime_robot
    if robot is None:
        return []

    entities: list[ButtonEntity] = [
        PrimeLocateButton(data.blid, config_entry),
        PrimeRepeatMissionButton(data.blid, config_entry),
        PrimeZoneCleanButton(data.blid, config_entry),
    ]

    # The app asks for `cap.mc` above 0. Unknown is yes.
    cap, _dock_cap = get_prime_capability_flags(config_entry)
    if getattr(cap, "mc", None) != 0:
        entities.append(PrimeSkipRoomButton(data.blid, config_entry))


    # An entity for each. Who has many can switch them off and use `run_favorite`.
    if not config_entry.options.get(
        CONF_PRIME_FAVORITE_BUTTONS, DEFAULT_PRIME_FAVORITE_BUTTONS
    ):
        return entities

    entities.extend(build_prime_favorite_buttons(config_entry))

    return entities


def build_prime_dock_buttons(config_entry: RoombaConfigEntry) -> list[ButtonEntity]:
    """The buttons this dock is known to have. Called with every message.

    Why: docs/development/controls.md#only-a-dock-that-has-shown-itself-gets-controls
    """
    data = config_entry.runtime_data
    built: list[ButtonEntity] = []
    for command in PRIME_DOCK_COMMANDS:
        if not _dock_reports_itself(config_entry):
            continue
        _, live_dock_cap = get_prime_capability_flags(config_entry)
        if (live_dock_cap is not None
                and getattr(live_dock_cap, command.dock_cap_attr, None) == 0):
            continue
        built.append(PrimeDockButton(data.blid, config_entry, command))
    return built


def build_prime_favorite_buttons(
    config_entry: RoombaConfigEntry,
) -> list[PrimeFavoriteButton]:
    """One button for each favorite of this robot, from what the coordinator has read. Called
    at setup and after every reading.
    """
    data = config_entry.runtime_data
    buttons: list[PrimeFavoriteButton] = []
    for favorite in data.prime_favorites or []:
        # Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
        if not _raw_favorite_is_for(favorite, data.blid):
            continue

        favorite_id = favorite.get("id")
        if not favorite_id:
            # Without an id it cannot be run.
            continue
        name = favorite.get("name") or ""
        if _is_internal_favorite_name(name):
            continue
        buttons.append(PrimeFavoriteButton(
            data.blid,
            config_entry,
            str(favorite_id),
            name,
        ))
    return buttons


class PrimeZoneCleanButton(IRobotEntity, ButtonEntity):
    """Clean what `PrimeZoneSelect` is set to. The id names its map, and a robot takes rooms of
    any of its maps.
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_translation_key = "prime_clean_zone"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        """Set up the button."""
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_clean_zone"

    async def async_press(self) -> None:
        """Send the robot to the selected room or zone."""
        from homeassistant.helpers import entity_platform as ep  # noqa: PLC0415

        wanted = f"{self.robot_unique_id}_prime_zone_select"
        segment_id: str | None = None
        for platform in ep.async_get_platforms(self.hass, "roomba_plus"):
            for entity in platform.entities.values():
                if getattr(entity, "unique_id", "") != wanted:
                    continue
                segment_id = getattr(entity, "selected_segment_id", None)
                break
            if segment_id:
                break

        if not segment_id:
            raise ServiceValidationError(
                "No room is selected. Pick one in the zone selector first.",
                translation_domain=DOMAIN,
                translation_key="no_zone_selected",
            )

        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            raise ServiceValidationError(
                "This robot has no room cleaning support.",
                translation_domain=DOMAIN,
                translation_key="no_room_cleaning",
            )

        _LOGGER.info(
            "PrimeZoneCleanButton: cleaning segment %s on %s",
            segment_id, self._blid,
        )
        await async_send_watched(
            self.hass, self._config_entry, "zone_button",
            lambda: backend.clean_segments([segment_id]),
        )


#: The name of the done button for each part sensor.
_PART_DONE_KEYS: dict[str, str] = {
    "prime_part_battery": "part_done_battery",
    "prime_part_cliff_sensors": "part_done_cliff_sensors",
    "prime_part_dirt_bag": "part_done_dirt_bag",
    "prime_part_dock_washing_system": "part_done_dock_washing_system",
    "prime_part_edge_brush": "part_done_edge_brush",
    "prime_part_filter": "part_done_filter",
    "prime_part_mop_pads": "part_done_mop_pads",
    "prime_part_mop_washing_system": "part_done_mop_washing_system",
    "prime_part_multi_surface_brush": "part_done_multi_surface_brush",
    "prime_part_pad_wash_cleaning": "part_done_pad_wash_cleaning",
    "prime_part_pad_wash_replacement": "part_done_pad_wash_replacement",
}


class PrimePartDoneButton(IRobotEntity, ButtonEntity):
    """One part is done: the same as in the to-do list and with `maintenance_done`. iRobot's
    counter starts again.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, blid: str, part_id: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._part_id = part_id
        known = _PART_DONE_KEYS.get(_KNOWN_PARTS.get(part_id, ""))
        if known is not None:
            self._attr_translation_key = known
        else:
            self._attr_translation_key = "part_done"
            self._attr_translation_placeholders = {"part": part_id}
        # Not `_prime_part_`: the part sensors sweep that prefix.
        self._attr_unique_id = f"{self.robot_unique_id}_part_done_{part_id}"

    async def async_press(self) -> None:
        tracker = self._config_entry.runtime_data.maintenance
        item = tracker.item_for_part(self._part_id) if tracker is not None else None
        if tracker is None or item is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cloud_part_unknown",
                translation_placeholders={"part": self._part_id},
            )
        await tracker.async_done(item.id, via="button")


@callback
def async_add_prime_part_buttons(
    config_entry: RoombaConfigEntry,
    async_add_entities: Callable[..., None],
    hass: Any = None,
) -> None:
    """A done button for each part, now and as they appear.

    Not for a part the dock cannot have. That of a part the robot stopped reporting goes.
    """
    data = config_entry.runtime_data
    coordinator = data.prime_parts_coordinator
    if coordinator is None:
        return
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        parts = coordinator.data or {}
        absent = parts_the_robot_cannot_have(config_entry)
        live = [pid for pid in sorted(parts) if str(pid) not in absent]
        new = [pid for pid in live if pid not in known]
        if not new:
            return
        known.update(new)
        async_add_entities(
            PrimePartDoneButton(data.blid, pid, config_entry) for pid in new
        )
        # Only when parts are added: one missing answer must not cost a part its button.
        if hass is not None:
            robot_uid = f"roomba_plus_{data.blid}"
            async_remove_stale_entities(
                hass, config_entry, prefix="_part_done_",
                live_unique_ids={f"{robot_uid}_part_done_{pid}" for pid in live},
            )
            known.intersection_update(live)

    _add_new()
    config_entry.async_on_unload(coordinator.async_add_listener(_add_new))
