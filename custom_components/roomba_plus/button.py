"""The buttons: commands, maintenance ("replaced", "cleaned"), and starts of a clean.

Those for spot, quick, sleep and off are switched off: they come from the protocol and are only known
to work on a 900.
Why: docs/development/controls.md
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .mission_status import tells_mission
from .reported_state import roomba_reported_state
from .entity_cleanup import async_remove_stale_entities
from .command_record import record_command
from .commands import classic_region_start
from .favorites import _send_favorite
from .room_cleaning import _selected_cleaning_mode, refresh_command_version
from .prime_favorites import _raw_favorite_is_for
from . import capabilities
from .const import (
    DOCKED_PHASES,
    maintenance_changed_signal,
    dock_recorded_signal,
    DOMAIN,
    care_reminders_enabled,
    IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    IROBOT_PART_ROLE_SIDE_BRUSH,
    MISSION_SCOPE_WHOLE_HOME,
)
from .entity import IRobotEntity
from .mission_handoff import NOT_READY_MAP_WORK
from .models import ConnectionType, RoombaConfigEntry
from .robot_command import RobotCommand, tells_command
from .robot_counters import lifetime_hours
from .robot_log import robot_logger
from .robot_parts import Abilities
from .robot_settings import RobotSettings

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RoombaButtonDescription(ButtonEntityDescription):
    """Command button: sends a direct command to the robot."""
    command: str
    filter_fn: Any = None  # callable(state) -> bool | None = always create
    entity_registry_enabled_default: bool = True  # False = experimental


COMMAND_BUTTONS: tuple[RoombaButtonDescription, ...] = (
    RoombaButtonDescription(
        key="evac",
        translation_key="evac",
        name="Action – Empty bin",
        command="evac",
        filter_fn=lambda s: Abilities.of(s).dock_talks == 1,
    ),
    RoombaButtonDescription(
        key="locate",
        translation_key="locate",
        name="Action – Find robot",
        command="find",
        filter_fn=None,
    ),
    # Maps without cleaning. Only for robots with a Smart Map.
    RoombaButtonDescription(
        key="map_training",
        translation_key="map_training",
        name="Action – Start map training",
        entity_category=EntityCategory.CONFIG,
        command="train",
        filter_fn=lambda s: capabilities.of_state(s).has_smart_map,
        entity_registry_enabled_default=True,
    ),
    # In the protocol, and known to work on a 900. Off until the user wants them.
    RoombaButtonDescription(
        key="spot",
        translation_key="spot",
        name="Spot clean (experimental)",
        entity_category=EntityCategory.CONFIG,
        command="spot",
        filter_fn=lambda s: not capabilities.of_state(s).has_smart_map,  # EPHEMERAL: no persistent pmaps
        entity_registry_enabled_default=False,
    ),
    RoombaButtonDescription(
        key="quick",
        translation_key="quick",
        name="Quick clean (experimental)",
        entity_category=EntityCategory.CONFIG,
        command="quick",
        filter_fn=lambda s: not capabilities.of_state(s).has_smart_map,
        entity_registry_enabled_default=False,
    ),
    RoombaButtonDescription(
        key="sleep",
        translation_key="sleep",
        name="Sleep (experimental)",
        entity_category=EntityCategory.CONFIG,
        command="sleep",
        filter_fn=lambda s: not capabilities.of_state(s).has_smart_map,
        entity_registry_enabled_default=False,
    ),
    RoombaButtonDescription(
        key="power_off",
        translation_key="power_off",
        name="Power off (experimental)",
        entity_category=EntityCategory.CONFIG,
        command="off",
        filter_fn=lambda s: not capabilities.of_state(s).has_smart_map,
        entity_registry_enabled_default=False,
    ),
)


@dataclass(frozen=True, kw_only=True)
class MaintenanceButtonDescription(ButtonEntityDescription):
    """Something to record. `key` is the MaintenanceStore method, too."""

    entity_category: EntityCategory | None = EntityCategory.CONFIG
    #: iRobot's cloud keeps a counter for the part, reset with ours.
    in_cloud: bool = False


# Off on a new installation: what is done rarely, and can be recorded in
# Configure → Maintenance or with the maintenance_done action.
PART_RESETS: tuple[MaintenanceButtonDescription, ...] = (
    MaintenanceButtonDescription(
        key="reset_filter",
        translation_key="reset_filter",
        in_cloud=True,
    ),
    MaintenanceButtonDescription(
        key="reset_brush",
        translation_key="reset_brush",
        in_cloud=True,
    ),
    MaintenanceButtonDescription(
        key="reset_side_brush",
        translation_key="reset_side_brush",
        in_cloud=True,
    ),
    MaintenanceButtonDescription(
        key="reset_clean_base_bag",
        translation_key="reset_clean_base_bag",
        in_cloud=True,
    ),
    MaintenanceButtonDescription(
        key="reset_pad",
        translation_key="reset_pad",
    ),
    MaintenanceButtonDescription(
        key="reset_battery",
        translation_key="reset_battery",
        entity_registry_enabled_default=False,
    ),
)

# Cleaned, not replaced: the store notes the time, not the hours.
CLEANING_TASKS: tuple[MaintenanceButtonDescription, ...] = (
    MaintenanceButtonDescription(
        key="reset_wheel_cleaning",
        translation_key="reset_wheel_cleaning",
        entity_registry_enabled_default=False,
    ),
    MaintenanceButtonDescription(
        key="reset_contact_cleaning",
        translation_key="reset_contact_cleaning",
        entity_registry_enabled_default=False,
    ),
    MaintenanceButtonDescription(
        key="reset_bin_cleaning",
        translation_key="reset_bin_cleaning",
        entity_registry_enabled_default=False,
    ),
    MaintenanceButtonDescription(
        key="reset_filter_cleaning",
        translation_key="reset_filter_cleaning",
    ),
    MaintenanceButtonDescription(
        key="reset_brushes_cleaning",
        translation_key="reset_brushes_cleaning",
    ),
    MaintenanceButtonDescription(
        key="reset_side_brush_cleaning",
        translation_key="reset_side_brush_cleaning",
    ),
    MaintenanceButtonDescription(
        key="reset_cliff_sensors_cleaning",
        translation_key="reset_cliff_sensors_cleaning",
    ),
)


def _optional_parts(roomba: Any, config_entry: RoombaConfigEntry) -> set[str]:
    """The keys of the side brush and Clean Base bag resets this robot gets.

    By the cloud's parts where it lists any, else by what the robot reports: a Classic account often
    lists none.
    """
    store = config_entry.runtime_data.maintenance_store
    if store is None:
        return set()
    state = roomba_reported_state(roomba)
    cloud = config_entry.runtime_data.cloud_coordinator is not None

    def _has(role: str, local: bool) -> bool:
        if cloud and store.cloud_part_by_role(role) is not None:
            return True
        return local

    keys: set[str] = set()
    if _has(IROBOT_PART_ROLE_SIDE_BRUSH, capabilities.of_state(state).has_brushes):
        keys.add("reset_side_brush")
    # What the dock says counts more: the cloud lists a bag for a robot on a plain dock
    # too.
    dock = capabilities.of_state(state).dock
    if dock == "clean_base" or (dock == "unknown" and _has(IROBOT_PART_ROLE_CLEAN_BASE_BAG, False)):
        keys.add("reset_clean_base_bag")
    return keys


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up all button entities for this Roomba."""
    data = config_entry.runtime_data

    if data.connection_type is ConnectionType.CLOUD_ONLY:
        from .button_prime import async_build_prime_buttons  # noqa: PLC0415

        entities = await async_build_prime_buttons(config_entry)
        if entities:
            async_add_entities(entities)

        from .button_prime import async_add_prime_part_buttons  # noqa: PLC0415

        async_add_prime_part_buttons(config_entry, async_add_entities, hass)

        # Why: docs/development/prime-robots.md#a-docks-controls-are-added-never-removed
        from .button_prime import build_prime_dock_buttons  # noqa: PLC0415
        from .prime_coordinator import (  # noqa: PLC0415
            add_prime_entities_when_available,
        )

        add_prime_entities_when_available(
            config_entry,
            async_add_entities,
            lambda: build_prime_dock_buttons(config_entry),
        )

        # Why: docs/development/controls.md#schedules-and-favorites-come-and-go
        coordinator = config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is None:
            return

        # `robot_unique_id` begins so. A wrong prefix would remove nothing, without an error.
        favorite_prefix = f"roomba_plus_{config_entry.runtime_data.blid}_favorite_"

        known: set[str] = {
            str(entity.unique_id) for entity in entities
            if str(entity.unique_id).startswith(favorite_prefix)
        }

        @callback
        def _sync_favorite_buttons() -> None:
            from .button_prime import build_prime_favorite_buttons  # noqa: PLC0415

            wanted = {
                str(button.unique_id): button
                for button in build_prime_favorite_buttons(config_entry)
            }

            new = [b for uid, b in wanted.items() if uid not in known]
            if new:
                known.update(str(b.unique_id) for b in new)
                async_add_entities(new)

            # Nothing goes when the list is empty: that may be a failed reading.

            removed = async_remove_stale_entities(
                hass,
                config_entry,
                prefix="_favorite_",
                live_unique_ids=set(wanted),
            )
            if removed:
                known.difference_update(
                    uid for uid in list(known) if uid not in wanted
                )

            # Nothing is removed after a failed reading.
            if not coordinator.last_update_success:
                return

            registry = er.async_get(hass)
            prefix = favorite_prefix
            for entry in er.async_entries_for_config_entry(
                registry, config_entry.entry_id
            ):
                if entry.domain != Platform.BUTTON:
                    continue
                if not entry.unique_id.startswith(prefix):
                    continue
                if entry.unique_id in wanted:
                    continue
                known.discard(entry.unique_id)
                registry.async_remove(entry.entity_id)

        config_entry.async_on_unload(
            coordinator.async_add_listener(_sync_favorite_buttons)
        )
        return

    roomba = config_entry.runtime_data.roomba
    blid = config_entry.runtime_data.blid
    state = roomba_reported_state(roomba)

    entities = []

    entities.extend(
        RoombaCommandButton(roomba, blid, desc)
        for desc in COMMAND_BUTTONS
        if desc.filter_fn is None or desc.filter_fn(state)
    )

    if config_entry.runtime_data.renderer is not None:
        entities.append(RecordDockButton(roomba, blid, config_entry))

    # The pad's only on a Braava: it uses the slot of the main brush, which a Combo has too.
    # One left from an older version goes from the registry.
    caps = capabilities.of_state(state)
    keys = {
        "reset_filter", "reset_brush", "reset_battery",
        "reset_wheel_cleaning", "reset_contact_cleaning", "reset_bin_cleaning",
        *_optional_parts(roomba, config_entry),
    }
    if caps.is_braava:
        keys.add("reset_pad")
    else:
        _remove_pad_button(hass, config_entry, blid)
    # For the care reminders, and only with them. A Braava has no brushes.
    if care_reminders_enabled(config_entry.options):
        keys.add("reset_cliff_sensors_cleaning")
        if caps.has_brushes:
            keys |= {"reset_filter_cleaning", "reset_brushes_cleaning", "reset_side_brush_cleaning"}
    entities.extend(
        PartResetButton(roomba, blid, config_entry, part) for part in PART_RESETS if part.key in keys
    )
    entities.extend(
        CleaningTaskButton(roomba, blid, config_entry, task)
        for task in CLEANING_TASKS if task.key in keys
    )


    if RobotCommand.of(state).sent:
        entities.append(RepeatLastMissionButton(roomba, blid, config_entry))

    if robot_offers_skip(state):
        entities.append(SkipRoomButton(roomba, blid, config_entry))

    # Why: docs/development/controls.md#the-zone-button-prefers-the-map-in-use-and-does-not-insist
    if capabilities.of_state(state).has_smart_map:
        entities.append(SmartZoneButton(roomba, blid, config_entry))

    data = config_entry.runtime_data
    if data.has_cloud:
        favorites = data.cloud_coordinator.data.get("favorites", [])  # type: ignore[union-attr]
        for fav in favorites:
            # Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
            
            if not _raw_favorite_is_for(fav, data.blid):
                continue

            entities.append(FavoriteButton(data.roomba, data.blid, config_entry, fav))
            from .repairs import async_check_favorite_multi_command

            command_defs = fav.get("commanddefs") or []
            config_entry.async_create_task(
                hass,
                async_check_favorite_multi_command(
                    hass,
                    fav.get("favorite_id", ""),
                    fav.get("name", fav.get("favorite_id", "")),
                    len(command_defs),
                )
            )

    async_add_entities(entities)


class RoombaCommandButton(IRobotEntity, ButtonEntity):
    """One-shot button that sends a direct command to the robot."""
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    entity_description: RoombaButtonDescription

    def __init__(
        self,
        roomba: Any,
        blid: str,
        description: RoombaButtonDescription,
    ) -> None:
        super().__init__(roomba, blid)
        self.entity_description = description
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        self._attr_entity_registry_enabled_default = description.entity_registry_enabled_default

    async def async_press(self) -> None:
        _LOGGER.debug("CommandButton: %s → %s",
                      self.entity_description.key,
                      self.entity_description.command)
        await self.vacuum.send_command(self.entity_description.command)


class _MaintenanceResetButton(IRobotEntity, ButtonEntity):
    """What the maintenance buttons share: the running hours, the store, and telling the sensors."""

    entity_description: MaintenanceButtonDescription

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: MaintenanceButtonDescription,
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self.entity_description = description
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"

    def _current_hr(self) -> int:
        """The running hours, on the meter the sensors read."""
        return lifetime_hours(self.vacuum_state)

    def _maintenance_store(self) -> Any:
        """Return the MaintenanceStore from runtime_data."""
        return self._config_entry.runtime_data.maintenance_store

    async def _save(self) -> None:
        """Persist the updated MaintenanceStore to hass.storage."""
        store = self._maintenance_store()
        if store:
            await store.async_save(self.hass, self._config_entry.entry_id)
        # All entities of the robot, since the sensors show the hours left.
        async_dispatcher_send(self.hass, maintenance_changed_signal(self._blid))


class PartResetButton(_MaintenanceResetButton):
    """One of `PART_RESETS`: the part's hours start again."""

    async def async_press(self) -> None:
        description = self.entity_description
        part = description.key.removeprefix("reset_")
        hr = self._current_hr()
        _LOGGER.info("Part %s: reset at %dh", part, hr)
        store = self._maintenance_store()
        if not store:
            return
        getattr(store, description.key)(hr)
        await self._save()
        from .services import (  # noqa: PLC0415
            _async_push_part_reset_to_cloud,
            _fire_maintenance_reset_event,
            async_forget_old_battery,
        )

        if part == "battery":
            await async_forget_old_battery(self.hass, self._config_entry)
        _fire_maintenance_reset_event(self.hass, self._config_entry, part, hr)
        if description.in_cloud:
            await _async_push_part_reset_to_cloud(
                self._config_entry, self._config_entry.runtime_data, part
            )


class CleaningTaskButton(_MaintenanceResetButton):
    """One of `CLEANING_TASKS`: cleaned just now, whatever the hours."""

    async def async_press(self) -> None:
        store = self._maintenance_store()
        if store is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="maintenance_store_unavailable",
                translation_placeholders={"entity_id": str(self.entity_id)},
            )
        getattr(store, self.entity_description.key)()
        _LOGGER.info("%s: recorded", self.entity_description.key)
        await self._save()


#: Commands that begin a mission.
_STARTS = frozenset({"start", "clean", "quick", "spot"})


class RepeatLastMissionButton(IRobotEntity, ButtonEntity):
    """Repeat the last mission: the command that started it sent again, with its rooms if any.

    Why: docs/development/controls.md#repeat-last-mission-asks-two-sources
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_translation_key = "repeat_mission"
    _attr_entity_category = None   # primary action → Steuerelemente

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_repeat_mission"
        self._config_entry = config_entry

    def _last_start(self) -> dict[str, Any] | None:
        """The command of the last mission: the robot's last one, unless that was a stop, a dock
        or a resume; then the one before it, else what the newest mission says of itself."""
        data = self._config_entry.runtime_data
        for command in (RobotCommand.of(self.vacuum_state), data.mission_command):
            if command is not None and command.command in _STARTS:
                return dict(command.sent)
        for record in reversed(data.mission_store.records if data.mission_store is not None else []):
            if record.command and record.command.get("command", "start") in _STARTS:
                return record.command
            if record.scope is not None:
                return {"command": "start"} if record.scope == MISSION_SCOPE_WHOLE_HOME else None
        return None

    async def async_press(self) -> None:
        last = self._last_start()
        if last is None:
            robot_logger(_LOGGER, self._config_entry).warning("RepeatLastMission: no lastCommand in state")
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_last_mission",
            )

        command = last.get("command", "start")

        params: dict[str, Any] = {}
        for key in ("pmap_id", "user_pmapv_id", "regions", "ordered", "params", "favorite_id"):
            # The robot writes null for what a command did not say, as after a whole-home start.
            if last.get(key) not in (None, []):
                params[key] = last[key]

        # Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
        refresh_command_version(
            params, self.vacuum_state, self._config_entry, "RepeatLastMission"
        )

        _LOGGER.info(
            "RepeatLastMission: sending %s params=%s", command, params or "(none)"
        )
        from .services import async_send_watched  # noqa: PLC0415

        await async_send_watched(
            self.hass, self._config_entry, "repeat_last_mission",
            lambda: self.vacuum.send_command(command, params or {}),
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return tells_command(new_state)


def robot_offers_skip(state: dict[str, Any]) -> bool:
    """Whether the robot offers skipping a room: `cap.mc` 2 or 3, as the app asks."""
    return Abilities.of(state).skips_rooms


class SkipRoomButton(IRobotEntity, ButtonEntity):
    """Skip the room the robot is cleaning. Available while it cleans.

    Goes through `vacuum.send_command`, which knows when to refuse and what the app sends.
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_translation_key = "skip_room"
    _attr_entity_category = None   # a mission control, beside Repeat last mission

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_skip_room"

    @property
    def _cleaning(self) -> bool:
        return self.mission_status.phase == "run"

    @property
    def available(self) -> bool:
        return super().available and self._cleaning

    async def async_press(self) -> None:
        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        vacuum_id = er.async_get(self.hass).async_get_entity_id(
            "vacuum", DOMAIN, self.robot_unique_id
        )
        if vacuum_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="skip_not_supported",
            )
        await self.hass.services.async_call(
            "vacuum", "send_command",
            {"entity_id": vacuum_id, "command": "skip"},
            blocking=True,
        )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return tells_mission(new_state)


class RecordDockButton(IRobotEntity, ButtonEntity):
    """The dock is where the robot stands now, for a dock that was moved.

    Usually the map learns it when the robot drives home. Only while it stands on the dock; elsewhere the
    button says why and does nothing.
    """

    _attr_translation_key = "record_dock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_record_dock"
        self._config_entry = config_entry

    async def async_press(self) -> None:
        if self.mission_status.phase not in DOCKED_PHASES:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="record_dock_not_docked",
            )
        renderer = self._config_entry.runtime_data.renderer
        if renderer is None or not renderer.remember_dock_at_last_position():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="record_dock_no_position",
            )
        async_dispatcher_send(self.hass, dock_recorded_signal(self._config_entry.runtime_data.blid))


def pick_zone_selection(candidates: list[Any]) -> Any | None:
    """Which select's choice to act on: that of the map in use, else any. A select that does
    not say whether its map is in use counts as in use.

    Why: docs/development/controls.md#the-zone-button-prefers-the-map-in-use-and-does-not-insist
    """
    return next(
        (e for e in candidates if getattr(e, "_is_active_map", True)),
        candidates[0] if candidates else None,
    )


class SmartZoneButton(IRobotEntity, ButtonEntity):
    """Clean the zone chosen in the zone select. Needs no cloud."""
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_translation_key = "clean_smart_zone"
    _attr_entity_category = None   # primary action — visible by default

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_clean_smart_zone"
        self._config_entry = config_entry

    async def async_press(self) -> None:
        """Take the chosen zone and start it, without a map version.

        Why: docs/development/controls.md#the-zone-button-prefers-the-map-in-use-and-does-not-insist
        """
        from homeassistant.helpers import entity_platform as ep

        region_id: str | None = None
        pmap_id: str | None = None
        region_type = "rid"

        # Both kinds of zone select have the prefix and a `selected_region_id`.
        prefix = self.robot_unique_id

        # Why: docs/development/controls.md#the-zone-button-prefers-the-map-in-use-and-does-not-insist
        candidates: list[Any] = []
        for platform in ep.async_get_platforms(self.hass, "roomba_plus"):
            for entity in platform.entities.values():
                uid = getattr(entity, "unique_id", "") or ""
                if not uid.startswith(prefix):
                    continue
                if not hasattr(entity, "selected_region_id"):
                    continue
                if entity.selected_region_id:
                    candidates.append(entity)

        chosen = pick_zone_selection(candidates)
        if chosen is not None:
            region_id = chosen.selected_region_id
            region_type = getattr(chosen, "selected_region_type", "rid")
            pmap_info = getattr(chosen, "selected_pmap_info", {})
            if pmap_info.get("pmap_id"):
                pmap_id = pmap_info["pmap_id"]

        # The map: from the select, else from the stored zones, else from the last command.
        if region_id and not pmap_id:
            zone_data: dict[str, Any] = self._config_entry.options.get("smart_zone_data", {})
            pmap_id = zone_data.get(str(region_id), {}).get("pmap_id") or None

        if not region_id or not pmap_id:
            last = RobotCommand.of(self.vacuum_state)
            pmap_id = pmap_id or last.map_id
            if not region_id and last.regions:
                region_id = last.regions[0].id or None

        if not region_id or not pmap_id:
            robot_logger(_LOGGER, self._config_entry).warning(
                "SmartZoneButton: no region/pmap available — run a zone mission first"
            )
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_zone_selected",
            )

        # Why: docs/development/room-commands.md#a-robot-that-works-on-its-map-takes-no-rooms
        not_ready = self.mission_status.not_ready
        if not_ready in NOT_READY_MAP_WORK:
            robot_logger(_LOGGER, self._config_entry).warning(
                "SmartZoneButton: robot works on its Smart Map (notReady=%s) — "
                "wait until it is done before starting a zone clean",
                not_ready,
            )
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="map_updating",
            )


        settings = RobotSettings.of(self.vacuum_state)
        params = classic_region_start(
            [(str(region_id), region_type)],
            pmap_id=pmap_id,
            version=None,
            ordered=True,
            robot_two_pass=bool(settings.two_passes),
            robot_no_auto_passes=bool(settings.chosen_passes),
            selected_mode=_selected_cleaning_mode(self._config_entry),
            send_version=False,
        )
        _LOGGER.info(
            "SmartZoneButton: cleaning region %s on map %s",
            region_id, pmap_id[:12],
        )
        from .services import async_send_watched  # noqa: PLC0415

        await async_send_watched(
            self.hass, self._config_entry, "zone_button",
            lambda: self.vacuum.send_command("start", params),
        )
        # For the diagnostics.
        record_command(self._config_entry, "start (zone button)", params)


class FavoriteButton(IRobotEntity, ButtonEntity):
    """One favorite of the app, sent as the cloud gave it. Hidden ones are off by default.

    Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
    """
    _live_state = True   # sends a command to the robot; unavailable when it cannot be reached

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        favorite: dict[str, Any],
    ) -> None:
        super().__init__(roomba, blid)
        fav_id: str = favorite.get("favorite_id", "")
        fav_name: str = favorite.get("name", fav_id)

        self._config_entry = config_entry
        self._favorite = favorite
        self._attr_name = fav_name
        self._attr_unique_id = f"{self.robot_unique_id}_fav_{fav_id}"
        self._attr_entity_registry_enabled_default = not favorite.get("hidden", False)

    async def async_press(self) -> None:
        """Send the favorite's command to the robot."""
        command_defs = self._favorite.get("commanddefs") or []
        if not command_defs:
            _LOGGER.warning(
                "FavoriteButton '%s': no commanddefs in favorite payload",
                self._attr_name,
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="favorite_has_no_commands",
                translation_placeholders={"name": str(self._attr_name)},
            )

        # Several rooms are one command with several regions. A second command is not known yet.
        if len(command_defs) > 1:
            _LOGGER.warning(
                "FavoriteButton '%s': favorite has %d commanddefs entries — "
                "only the first will be sent, the rest are ignored",
                self._attr_name, len(command_defs),
            )
        cmd = command_defs[0]
        from .services import async_send_watched  # noqa: PLC0415

        await async_send_watched(
            self.hass, self._config_entry, "favorite",
            lambda: _send_favorite(
                self.hass, self.vacuum, cmd, self._config_entry, "FavoriteButton"
            ),
        )


def _remove_pad_button(hass: HomeAssistant, config_entry: RoombaConfigEntry, blid: str) -> None:
    """Drop the "pad replaced" button of a robot without a pad."""
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "button", DOMAIN, f"roomba_plus_{blid}_reset_pad"
    )
    if entity_id is not None:
        registry.async_remove(entity_id)
