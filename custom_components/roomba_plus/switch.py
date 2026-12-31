"""Switch platform for Roomba+.

Classic settings written with `set_preference()` (`SETTING_SWITCHES`, gentle
mode), and the Prime settings, schedules and quiet hours.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.restore_state import RestoreEntity

from .reported_state import roomba_reported_state
from .entity import IRobotEntity
from .models import ConnectionType, RoombaConfigEntry
from .const import DOMAIN, neutral_object_id
from .prime_commands import _send_confirmed
from .robot_settings import SCHEDULE_HOLD_KEY
from .select_prime import _settings_keys

if TYPE_CHECKING:
    from roombapy_prime.models.robot_settings import CapabilityFlags
    from roombapy_prime.models.shadow_state import DockCapabilities

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


async def _async_add_prime_schedule_switches(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One switch for each schedule, now and with every reading. An error here costs the
    schedules, not the platform.
    """
    from .prime_schedule_switch import (  # noqa: PLC0415
        build_prime_schedule_switches,
    )

    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    if coordinator is None:
        return

    try:
        await coordinator.async_config_entry_first_refresh()
    except HomeAssistantError:
        # The next reading adds them.
        _LOGGER.debug("roomba_plus: could not read schedules", exc_info=True)

    known: set[str] = set()

    @callback
    def _sync_entities() -> None:
        """Add switches for new schedules and remove those of deleted ones.

        Why: docs/development/controls.md#schedules-and-favorites-come-and-go
        """
        wanted = {
            str(switch.unique_id): switch
            for switch in build_prime_schedule_switches(
                config_entry, coordinator.data or [],
                coordinator.room_names,
                coordinator.weekday_names,
            )
        }

        new_entities = [
            switch for uid, switch in wanted.items() if uid not in known
        ]
        if new_entities:
            known.update(str(switch.unique_id) for switch in new_entities)
            async_add_entities(new_entities)

        # Nothing is removed after a failed reading.
        if not coordinator.last_update_success:
            return

        # The registry also knows those from before this start.
        registry = er.async_get(hass)
        prefix = f"{config_entry.runtime_data.blid}_schedule_"
        for entry in er.async_entries_for_config_entry(
            registry, config_entry.entry_id
        ):
            if entry.domain != Platform.SWITCH:
                continue
            if not entry.unique_id.startswith(prefix):
                continue
            if entry.unique_id in wanted:
                continue
            known.discard(entry.unique_id)
            registry.async_remove(entry.entity_id)

    _sync_entities()
    config_entry.async_on_unload(coordinator.async_add_listener(_sync_entities))


def _capability_permits(description: Any, cap: CapabilityFlags | None, dock_cap: DockCapabilities | None) -> bool:
    """Whether a setting gets its switch: unknown is yes, only an explicit 0 is no.

    Asks the robot's abilities or the dock's, as the description says.
    Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
    """
    for attr, source in (
        (description.cap_attr, cap),
        (getattr(description, "dock_cap_attr", None), dock_cap),
    ):
        if attr is None or source is None:
            continue
        value = getattr(source, attr, None)
        if value == 0:
            return False
        if value in getattr(description, "cap_excluded", ()):
            return False
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switch entities."""
    data = config_entry.runtime_data

    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_status_coordinator is not None:
            from .prime_coordinator import get_prime_capability_flags

            cap, dock_cap = get_prime_capability_flags(config_entry)
            if cap is None or cap.carpet_boost != 0:
                async_add_entities([
                    PrimeCarpetBoostSwitch(data.blid, config_entry),
                ])

            # Why: docs/development/prime-robots.md#a-docks-controls-are-added-never-removed
            from .prime_coordinator import (  # noqa: PLC0415
                _dock_reports_itself,
                add_prime_entities_when_available,
                get_prime_capability_flags,
            )

            def _build_pad_dry_switch() -> list[SwitchEntity]:
                _, live_dock_cap = get_prime_capability_flags(config_entry)
                if not _dock_reports_itself(config_entry):
                    return []
                if (live_dock_cap is not None
                        and live_dock_cap.pad_dry == 0):
                    return []
                return [PrimePadDrySwitch(data.blid, config_entry)]

            add_prime_entities_when_available(
                config_entry, async_add_entities, _build_pad_dry_switch
            )

        # Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
        present = _settings_keys(config_entry)
        setting_entities: list[Any] = [
            PrimeSettingSwitch(data.blid, config_entry, description)
            for description in PRIME_SETTING_SWITCHES
            if _capability_permits(description, cap, dock_cap)
            and (present is None or description.wire_key in present)
        ]
        # Quiet hours are a setting of the household. No ability speaks of them.
        setting_entities.append(PrimeQuietHoursSwitch(data.blid, config_entry))
        if setting_entities:
            async_add_entities(setting_entities)

        await _async_add_prime_schedule_switches(
            hass, config_entry, async_add_entities
        )
        return

    roomba = data.roomba
    blid = data.blid
    state = roomba_reported_state(roomba)

    entities: list[IRobotEntity] = []
    entities.extend(
        SettingSwitch(roomba, blid, description)
        for description in SETTING_SWITCHES
        if description.preference in state
    )

    # Why: docs/development/controls.md#one-setting-can-have-two-names
    if "gentle" in state or "gentleMode" in state:
        entities.append(GentleModeSwitch(roomba, blid))

    async_add_entities(entities)


@dataclass(frozen=True, kw_only=True)
class SettingSwitchDescription(SwitchEntityDescription):
    """An on/off setting of a Classic robot, created where the robot reports it."""

    entity_category: EntityCategory | None = EntityCategory.CONFIG
    preference: str
    #: On writes False: the robot's name says the opposite of the switch.
    inverted: bool = False
    #: What a robot does that does not report the setting.
    default: bool = False


# An i3 answered each of these written alone. It dropped `vacHigh`,
# `carpetBoost` and `noPP` without an error, so those get no switch.
SETTING_SWITCHES: tuple[SettingSwitchDescription, ...] = (
    SettingSwitchDescription(
        key="edge_clean",
        translation_key="edge_clean",
        preference="openOnly",
        inverted=True,
    ),
    # Keeps cleaning with a full bin: a Clean Base empties it on the way.
    SettingSwitchDescription(
        key="always_finish",
        translation_key="always_finish",
        preference="binPause",
        inverted=True,
        default=True,
    ),
    SettingSwitchDescription(
        key="schedule_hold",
        translation_key="schedule_hold",
        preference=SCHEDULE_HOLD_KEY,
    ),
    SettingSwitchDescription(
        key="child_lock",
        translation_key="child_lock",
        preference="childLock",
    ),
    SettingSwitchDescription(
        key="eco_charge",
        translation_key="eco_charge",
        preference="ecoCharge",
    ),
)


class SettingSwitch(IRobotEntity, SwitchEntity):
    """One of `SETTING_SWITCHES`."""

    _live_state = True   # shows a setting the robot reports; stale when unreachable
    entity_description: SettingSwitchDescription

    def __init__(self, roomba: Any, blid: str, description: SettingSwitchDescription) -> None:
        super().__init__(roomba, blid)
        self.entity_description = description
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"

    @property
    def is_on(self) -> bool:
        """Return True when the setting is on, in the switch's sense."""
        description = self.entity_description
        reported = bool(self.vacuum_state.get(description.preference, description.default))
        return reported is not description.inverted

    async def _async_set(self, on: bool) -> None:
        description = self.entity_description
        value = on is not description.inverted
        _LOGGER.debug("%s: setting %s to %s", description.key, description.preference, value)
        await self.vacuum.set_preference(description.preference, value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_set(False)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return self.entity_description.preference in new_state


class GentleModeSwitch(IRobotEntity, SwitchEntity):
    """Gentle cleaning: less suction and brush. Only where the robot reports the setting.

    Why: docs/development/controls.md#one-setting-can-have-two-names
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "gentle_mode"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_gentle_mode"

    @property
    def _key(self) -> str:
        """The name this robot's firmware uses for the setting."""
        return "gentleMode" if "gentleMode" in self.vacuum_state else "gentle"

    @property
    def is_on(self) -> bool:
        """Return True when gentle mode is active."""
        return bool(self.vacuum_state.get(self._key, False))

    async def _async_set(self, on: bool) -> None:
        """Write the setting under the name and in the form the robot reports."""
        key = self._key
        reported = self.vacuum_state.get(key)
        as_number = isinstance(reported, int) and not isinstance(reported, bool)
        _LOGGER.debug("GentleMode: setting %s to %s", key, on)
        await self.vacuum.set_preference(key, int(on) if as_number else on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable gentle mode."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable gentle mode."""
        await self._async_set(False)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "gentle" in new_state or "gentleMode" in new_state


class PrimeCarpetBoostSwitch(IRobotEntity, SwitchEntity):
    """More suction on carpet, which the robot's sensors decide. On or off only.

    That a robot stores it is confirmed, the effect is not.
    Why: docs/development/controls.md#accepted-is-not-obeyed
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    entity_description = SwitchEntityDescription(
        key="prime_carpet_boost",
        translation_key="prime_carpet_boost",
    )
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_carpet_boost"

    @property
    def _prime_robot(self) -> Any:
        return self._config_entry.runtime_data.prime_robot

    @property
    def is_on(self) -> bool | None:
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-settings")
        if raw is None:
            return None
        from roombapy_prime.models import RobotSettings

        return bool(RobotSettings.from_json(raw).carpet_boost)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._prime_robot.set_setting("carpetBoost", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._prime_robot.set_setting("carpetBoost", False)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(coordinator.async_add_listener(self.schedule_update_ha_state))


@dataclass(frozen=True, kw_only=True)
class PrimeSettingSwitchDescription(SwitchEntityDescription):
    """One rw-settings boolean, exposed as a switch."""

    #: The wire key set_setting() takes.
    wire_key: str
    #: The RobotSettings attribute it is read from. It can have another name: swScrub, scrub.
    model_attr: str
    #: The ability of the robot. None: always offered.
    #: Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
    cap_attr: str | None = None
    #: Other values that withhold the switch: a high level can mean less.
    cap_excluded: tuple[int, ...] = ()
    #: The ability of the dock instead.
    dock_cap_attr: str | None = None


#: What a robot was seen to take and report back.
#: Why: docs/development/controls.md#accepted-is-not-obeyed
PRIME_SETTING_SWITCHES: tuple[PrimeSettingSwitchDescription, ...] = (
    PrimeSettingSwitchDescription(
        key="prime_child_lock",
        translation_key="prime_child_lock",
        wire_key="childLock",
        model_attr="child_lock",
        entity_category=EntityCategory.CONFIG,
    ),
    # No ability speaks of it, and the app shows it to everybody.
    PrimeSettingSwitchDescription(
        key="prime_eco_charge",
        translation_key="prime_eco_charge",
        wire_key="ecoCharge",
        model_attr="eco_charge",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_pad_wash_allowed",
        translation_key="prime_pad_wash_allowed",
        wire_key="padWashAllowed",
        model_attr="pad_wash_allowed",
        dock_cap_attr="pad_wash",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_pad_dry_allowed",
        translation_key="prime_pad_dry_allowed",
        wire_key="padDryAllowed",
        model_attr="pad_dry_allowed",
        dock_cap_attr="pad_dry",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_two_pass",
        translation_key="prime_two_pass",
        wire_key="noAutoPasses",
        model_attr="no_auto_passes",
        cap_attr="multi_pass",
        # Level 3 knows one pass, or decides by itself.
        cap_excluded=(3,),
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_vac_high",
        translation_key="prime_vac_high",
        wire_key="vacHigh",
        model_attr="vac_high",
        cap_attr="suction_lvl",
        entity_category=EntityCategory.CONFIG,
    ),
)


class PrimeSettingSwitch(IRobotEntity, SwitchEntity):
    """A yes or no among the settings, written with set_setting() and read from the coordinator."""
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_has_entity_name = True
    entity_description: PrimeSettingSwitchDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSettingSwitchDescription,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"

    @property
    def suggested_object_id(self) -> str:
        """The same in every language. By default it comes from the translated name."""
        return neutral_object_id(self.entity_description.key)

    @property
    def is_on(self) -> bool | None:
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-settings")
        if raw is None:
            return None
        from roombapy_prime.models import RobotSettings  # noqa: PLC0415

        return getattr(
            RobotSettings.from_json(raw), self.entity_description.model_attr, None
        )

    @property
    def available(self) -> bool:
        """Unknown is not off."""
        return super().available and self.is_on is not None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            return
        await robot.set_setting(self.entity_description.wire_key, value)
        # Shown at once. The robot confirms it a second or two later.
        self._attr_is_on = value
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


class PrimeQuietHoursSwitch(IRobotEntity, SwitchEntity, RestoreEntity):
    """Quiet hours now, on or off. Their window is set with `set_quiet_hours`.

    Shows what was sent from here last. Whether a robot obeys is not known.
    Why: docs/development/controls.md#some-states-are-only-remembered
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_has_entity_name = True
    _attr_translation_key = "prime_quiet_hours_active"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_quiet_hours_active"
        self._is_on: bool | None = None

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    async def _send(self, command: str, new_state: bool) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            raise ServiceValidationError(
                "This robot has no cloud connection.",
                translation_domain=DOMAIN,
                translation_key="prime_not_connected",
            )
        # Why: docs/development/controls.md#some-states-are-only-remembered
        await _send_confirmed(robot, command)
        self._is_on = new_state
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send("start_dnd", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send("stop_dnd", False)

    async def async_added_to_hass(self) -> None:
        """Restore the last state: there is none to read."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self._is_on = last.state == "on"


class PrimePadDrySwitch(IRobotEntity, SwitchEntity):
    """Pad drying, on and off, as the dock reports it. It replaces a pair of buttons.

    Why: docs/development/controls.md#more-than-the-app-offers-on-purpose
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "prime_pad_dry"
    _attr_has_entity_name = True

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_pad_dry"

    @property
    def is_on(self) -> bool | None:
        """True while the dock dries, None when it has not said."""
        from roombapy_prime.models import CurrentStateShadow
        from roombapy_prime.models.robot_info import DockState

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-currentstate")
        if raw is None:
            return None
        dock = CurrentStateShadow.from_json(raw).dock
        if dock is None or dock.pd_state is None:
            return None
        # Why: docs/development/controls.md#the-dock-has-three-states-at-once
        return bool(dock.pd_state == DockState.PAD_DRY_IN_PROGRESS)

    async def _send(self, command: str) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            return
        # Why: docs/development/controls.md#some-states-are-only-remembered
        await _send_confirmed(robot, command)
        # No refresh: the coordinator waits for messages, and asking it raises an error.

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send("drypad")

    async def async_turn_off(self, **kwargs: Any) -> None:
        # Why: docs/development/controls.md#more-than-the-app-offers-on-purpose
        await self._send("stoppaddry")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
