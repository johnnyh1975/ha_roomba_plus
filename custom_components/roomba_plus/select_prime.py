"""The selects of a Prime robot: its settings, the map, the rooms, and what a start takes along.

The Xiaomi vacuum map card reads a select's options too.
Why: docs/development/controls.md#the-values-are-irobots-and-so-are-their-names
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError
from homeassistant.core import callback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

from .const import (
    CLEANING_MODES_PRIME,
    cleaning_mode_select_unique_id,
    cleaning_modes_available,
    cleaning_modes_for,
)
from .models import ConnectionType
from .entity import IRobotEntity
import contextlib
from homeassistant.helpers.dispatcher import async_dispatcher_send
from .prime_room_map import SIGNAL_PRIME_MAP_CHOSEN, SIGNAL_PRIME_ROOM_NAMES
from .commands import ZID_PREFIX
from .structural_failures import record_failure, record_success
from .const import DOMAIN
from .robot_log import robot_logger
from .prime_rest import prime_rest
from .prime_start_choice import (
    PRIME_SUCTION_LEVELS,
    SIGNAL_SUCTION_PICK,
    SIGNAL_WETNESS_PICK,
    last_start_command,
    prime_suction_choice,
    prime_wetness_choice,
    set_prime_suction_pick,
    set_prime_wetness_pick,
    start_marker,
)

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Level to option. The keys are older than the names on screen, and automations use them.
SUCTION_LEVELS: dict[int, str] = PRIME_SUCTION_LEVELS


#: The values below are the app's lists, not what it shows for a model.
#: Why: docs/development/controls.md#the-values-are-irobots-and-so-are-their-names

#: `padDryDur`, how long the dock dries, in hours. The app's `DryDurType`.
PAD_DRY_DURATIONS: dict[int, str] = {
    2: "2_hours", 3: "3_hours", 4: "4_hours", 5: "5_hours", 6: "6_hours",
}

#: `pwHeat`, how warm the water for washing is. The app's `HeatType`: 1 is the usual heat.
PAD_WASH_HEAT_LEVELS: dict[int, str] = {
    0: "no_heat", 1: "default_heat", 2: "high_heat",
}

#: What a dock can heat, by `dock.cap.pw`, as in the app's `WashHeatViewModel`. For the
#: whole home: `heatedWater` in a command is for one room and has no control here.
_PAD_WASH_HEAT_LEVELS_BY_CAP: dict[int, tuple[int, ...]] = {
    0: (),
    1: (),
    2: (0, 1),
    3: (0, 1, 2),
    4: (0, 1, 2),
}


def _pad_wash_heat_options(dock_cap: Any) -> dict[int, str]:
    """What this dock can heat. All while it has not said."""
    level = getattr(dock_cap, "pad_wash", None) if dock_cap is not None else None
    allowed = _PAD_WASH_HEAT_LEVELS_BY_CAP.get(level) if isinstance(level, int) else None
    if allowed is None:
        return dict(PAD_WASH_HEAT_LEVELS)
    return {v: label for v, label in PAD_WASH_HEAT_LEVELS.items() if v in allowed}

#: `pwAreaInterval`, square metres between two washes. Counts while `pwReturn` is 2.
#: The app's `ReturnByArea`. It shows only three of them.
PAD_WASH_AREA_INTERVALS: dict[int, str] = {
    6: "6", 8: "8", 10: "10", 15: "15", 20: "20",
}

#: `pwTimeInterval`, minutes between two washes. Counts while `pwReturn` is 1.
#: The app's `ReturnByTime`.
PAD_WASH_TIME_INTERVALS: dict[int, str] = {
    10: "10", 15: "15", 20: "20", 25: "25",
}

#: `pwReturn`, when the pad is washed. The app's `ReturnByMode`.
#: Why: docs/development/controls.md#when-the-pad-is-washed-has-two-scales-in-one-field
PAD_WASH_RETURN_MODES: dict[int, str] = {
    0: "after_each_room",
    1: "by_time",
    2: "by_area",
    100: "mission",
    101: "refill",
    102: "refill_and_room",
}

#: `autoevacFreq`, how often the bin is emptied. The app's `ClearFreqType`.
AUTOEVAC_FREQUENCIES: dict[int, str] = {
    0: "every_routine",
    1: "every_2_routines",
    2: "every_3_routines",
    4: "on_dock_return",
    10: "10", 15: "15", 25: "25", 30: "30", 50: "50",
}

#: What each level of `cap.autoevac` offers. Whether there is a control at all, says the key.
_AUTOEVAC_LEVELS: dict[int, tuple[int, ...]] = {
    0: (),                                    # taskEndOnly: no choice
    1: (0, 1, 2),                             # freqModes
    2: (0, 1, 2, 10, 15, 25, 30, 50),         # freqWithArea
    3: (0, 1, 2, 4, 10, 15, 25, 30, 50),      # taskEndOrDockReturn
}


#: Models whose app shows fewer values, by the start of the part number. Only where two
#: sources of the app agree: a value left out by mistake would be missed by nobody.
_SKU_VALUE_LISTS: dict[str, dict[str, tuple[int, ...]]] = {
    "G2": {"pwAreaInterval": (6, 8, 10)},
    "R2": {"pwAreaInterval": (10, 15, 20)},
    "Z1": {"padDryDur": (4, 5, 6), "autoevacFreq": (0, 15, 30)},
}


def _sku_narrowed(wire_key: str, sku: str | None, values: dict[int, str]) -> dict[int, str]:
    """The values for this model. All while the part number is not known."""
    if not sku:
        return values
    allowed = _SKU_VALUE_LISTS.get(sku[:2].upper(), {}).get(wire_key)
    if not allowed:
        return values
    return {v: label for v, label in values.items() if v in allowed}


def _autoevac_options(cap: Any) -> dict[int, str]:
    """The values for this level of `cap.autoevac`. All while the robot has not said.

    Not by model: the app of a 405 shows what its ability says.
    """
    level = getattr(cap, "autoevac", None) if cap is not None else None
    allowed = _AUTOEVAC_LEVELS.get(level) if isinstance(level, int) else None
    if allowed is None:
        return dict(AUTOEVAC_FREQUENCIES)
    return {v: label for v, label in AUTOEVAC_FREQUENCIES.items() if v in allowed}


@dataclass(frozen=True, kw_only=True)
class PrimeSelectDescription(SelectEntityDescription):
    """A setting with several values."""

    #: The key that is written.
    wire_key: str
    #: The RobotSettings attribute it is read from. The names can differ.
    model_attr: str
    values: dict[int, str]
    #: The ability of the robot. None: always offered.
    #: Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
    cap_attr: str | None = None


#: How wet the pad is, `padWetness.padPlate`. The app's `CleanWaterLevel`, 3 at most.
PAD_WETNESS_LEVELS: Final[dict[int, str]] = {1: "1", 2: "2", 3: "3"}


def _wetness_levels(cap: Any) -> int | None:
    """How many levels the robot has, `ppWetLvl`. None while it has not said."""
    count = getattr(cap, "pp_wet_lvl", None) if cap is not None else None
    if not isinstance(count, int) or isinstance(count, bool):
        return None
    return 0 if count <= 1 else min(count, 3)


def _wetness_options(levels: int | None = None) -> dict[int, str]:
    """The levels from 1 up to its count. All three while it has not said, none for 0."""
    if levels == 0:
        return {}
    count = 3 if levels is None else levels
    return {level: name for level, name in PAD_WETNESS_LEVELS.items() if level <= count}


#: The app's list each table is made from, checked by scripts/check_vendor_value_tables.py.
#: Named, not found: the same values stand in several lists.
VENDOR_ENUM_SOURCES: dict[str, str | None] = {
    # The keys of the options are our own.
    "SUCTION_LEVELS": "CleanWindSuction",
    "PRIME_SUCTION_LEVELS": "CleanWindSuction",
    "PAD_WETNESS_LEVELS": "CleanWaterLevel",
    "PAD_DRY_DURATIONS": "DryDurType",
    "PAD_WASH_HEAT_LEVELS": "HeatType",
    "PAD_WASH_AREA_INTERVALS": "ReturnByArea",
    "PAD_WASH_TIME_INTERVALS": "ReturnByTime",
    "PAD_WASH_RETURN_MODES": "ReturnByMode",
    "AUTOEVAC_FREQUENCIES": "ClearFreqType",
    # The keys of these two are abilities.
    "_AUTOEVAC_LEVELS": "CapAutoEvac",
    "_PAD_WASH_HEAT_LEVELS_BY_CAP": "DockPadWashingType",
}


#: Values the app knows and shows nowhere, with the reason. The same script reads it.
VENDOR_VALUES_NOT_OFFERED: dict[str, dict[int, str]] = {
    "PAD_WETNESS_LEVELS": {
        0: "CleanWaterLevel.none: no wetness, the mode that only vacuums",
        101: "CleanWaterLevel.sprayWater: never sent as padWetness (buildByValues keeps 1-3)",
    },
    "PAD_WASH_HEAT_LEVELS": {
        3: (
            "HeatType.deepHeat: WashHeatViewModel.initData offers noHeat, "
            "defaultHeat and highHeat from dock.cap.pw 3 up, level 4 "
            "included. deepHeat's title only renames highHeat on R10/X10."
        ),
    },
    "PAD_WASH_RETURN_MODES": {
        103: (
            "ReturnByMode.smartMode: no title, no subtitle and no screen "
            "offering it; the wash-frequency view model names the other "
            "six. What a robot does with 103 is unknown, and a value no "
            "robot has reported and the app does not send is not written "
            "from Home Assistant."
        ),
    },
}


PRIME_SELECTS: tuple[PrimeSelectDescription, ...] = (
    PrimeSelectDescription(
        key="prime_suction_level",
        translation_key="prime_suction_level",
        wire_key="suctionLevel",
        model_attr="suction_level",
        values=SUCTION_LEVELS,
        cap_attr="suction_lvl",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wetness",
        translation_key="prime_pad_wetness",
        wire_key="padWetness.padPlate",
        model_attr="pad_wetness",
        values=PAD_WETNESS_LEVELS,
        # 0 is a robot without a choice.
        cap_attr="pp_wet_lvl",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_dry_duration",
        translation_key="prime_pad_dry_duration",
        wire_key="padDryDur",
        model_attr="pad_dry_duration",
        values=PAD_DRY_DURATIONS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_return",
        translation_key="prime_pad_wash_return",
        wire_key="pwReturn",
        model_attr="pad_wash_return",
        values=PAD_WASH_RETURN_MODES,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_area_interval",
        translation_key="prime_pad_wash_area_interval",
        wire_key="pwAreaInterval",
        model_attr="pad_wash_area_interval",
        values=PAD_WASH_AREA_INTERVALS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_time_interval",
        translation_key="prime_pad_wash_time_interval",
        wire_key="pwTimeInterval",
        model_attr="pad_wash_time_interval",
        values=PAD_WASH_TIME_INTERVALS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_heat",
        translation_key="prime_pad_wash_heat",
        wire_key="pwHeat",
        model_attr="pad_wash_heat",
        values=PAD_WASH_HEAT_LEVELS,
        entity_category=EntityCategory.CONFIG,
    ),
    #: Its values depend on the robot: see _autoevac_options().
    PrimeSelectDescription(
        key="prime_autoevac_frequency",
        translation_key="prime_autoevac_frequency",
        wire_key="autoevacFreq",
        model_attr="autoevac_freq",
        values=AUTOEVAC_FREQUENCIES,
        entity_category=EntityCategory.CONFIG,
    ),
)


class PrimeSettingSelect(IRobotEntity, SelectEntity):
    """A setting with several values, written with set_setting() and read from the coordinator."""
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        #: What this robot offers, else all.
        self._values = values or description.values
        self._attr_options = list(self._values.values())

    @property
    def suggested_object_id(self) -> str:
        """The same in every language."""
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-settings")
        if raw is None:
            return None

        from roombapy_prime.models import RobotSettings  # noqa: PLC0415

        value = getattr(
            RobotSettings.from_json(raw), self.entity_description.model_attr, None
        )
        if value is None:
            return None
        # A value outside the table is shown as its number.
        known = self._values.get(int(value))
        if known is not None:
            return known
        return str(int(value))

    @property
    def options(self) -> list[str]:
        """The options, and the robot's own value: Home Assistant rejects one that is not among them."""
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    @property
    def available(self) -> bool:
        """Unknown is not the first of the list."""
        return super().available and self.current_option is not None

    async def async_select_option(self, option: str) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            return
        wire_value = next(
            (v for v, name in self._values.items() if name == option),
            None,
        )
        if wire_value is None:
            robot_logger(_LOGGER, self._config_entry).warning(
                "roomba_plus: %r is not a known option for %s",
                option, self.entity_description.key,
            )
            return
        # The coordinator logs the answer.
        if _LOGGER.isEnabledFor(logging.DEBUG):
            robot_logger(_LOGGER, self._config_entry).debug(
                "roomba_plus: %s: writing %s=%d (%s), was %s",
                self.entity_description.key, self.entity_description.wire_key,
                wire_value, option, self.current_option,
            )
        await robot.set_setting(self.entity_description.wire_key, wire_value)
        # Shown at once. The robot confirms it a second or two later.
        self._attr_current_option = option
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


class PrimeMapSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """The map the Rooms map image shows: the one the robot is on, or a chosen one.

    It exists with one map too, or automations would lose it when a map is deleted.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "prime_map"

    FOLLOW_ROBOT = "follow_robot"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_map"
        self._names: dict[str, str] = {}
        #: The option from before the restart, until the maps are known.
        self._restore: str | None = None

    @property
    def suggested_object_id(self) -> str:
        return "prime_map"

    @property
    def options(self) -> list[str]:
        """The maps by name, "follow the robot" first. A map without a name shows its id."""
        return [self.FOLLOW_ROBOT, *self._names.values()]

    @property
    def current_option(self) -> str | None:
        selected = self._config_entry.runtime_data.prime_selected_map_id
        if selected is None:
            return self.FOLLOW_ROBOT
        # A chosen map can have been deleted in the app.
        return self._names.get(selected, self.FOLLOW_ROBOT)

    async def async_select_option(self, option: str) -> None:
        data = self._config_entry.runtime_data
        if option == self.FOLLOW_ROBOT:
            data.prime_selected_map_id = None
        else:
            match = next(
                (mid for mid, name in self._names.items() if name == option), None
            )
            if match is None:
                raise ServiceValidationError(
                    f"{option} is not one of this account's maps", translation_domain=DOMAIN, translation_key="not_an_account_map", translation_placeholders={"option": str(option)}
                )
            data.prime_selected_map_id = match

        self.async_write_ha_state()
        self._tell_the_choice_changed()

    def _tell_the_choice_changed(self) -> None:
        # The list of rooms depends on the map.
        with contextlib.suppress(Exception):
            async_dispatcher_send(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
            )
            # The image is fetched again only when its state changes.
            async_dispatcher_send(
                self.hass,
                SIGNAL_PRIME_MAP_CHOSEN.format(self._config_entry.entry_id),
            )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        # Not in the options: a change there reloads the integration.
        last = await self.async_get_last_state()
        if last is not None and last.state not in (None, "unknown", "unavailable"):
            self._restore = last.state
        await self._async_load_names()

    async def _async_load_names(self) -> None:
        """The names of the maps, read once."""
        rest = prime_rest(self._config_entry.runtime_data)
        if rest is None:
            return
        try:
            versions = await rest.get_active_map_versions()
            record_success("map name read")
        except Exception:  # noqa: BLE001
            record_failure("map name read", "listing map names")
            _LOGGER.debug(
                "roomba_plus: could not read map names for %s -- the select "
                "will offer only 'follow the robot'", self._blid, exc_info=True,
            )
            return

        names: dict[str, str] = {}
        for entry in versions or []:
            if not isinstance(entry, dict):
                continue
            map_id = entry.get("p2map_id")
            if not map_id:
                continue
            names[str(map_id)] = str(entry.get("name") or map_id)
        self._names = names

        restore = self._restore
        if restore and restore != self.FOLLOW_ROBOT:
            match = next((m for m, n in names.items() if n == restore), None)
            if match is not None:
                self._config_entry.runtime_data.prime_selected_map_id = match
                self._tell_the_choice_changed()
        self.async_write_ha_state()


class PrimeCleaningModeSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """What a start does: vacuum, mop, or both. On Classic too, for a robot that mops.

    Why: docs/development/controls.md#what-a-start-takes-along-is-not-a-setting
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "prime_cleaning_mode"

    #: The modes of Prime. For either kind use `cleaning_modes_for(is_prime)`: "vacuum and
    #: mop" has another number on Classic.
    MODES: dict[str, int] = CLEANING_MODES_PRIME

    #: The last start when the user picked. On the class, for a pick restored without one.
    _choice_base: Any = None
    _has_choice_base: bool = False

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        # room_cleaning finds the entity by this id.
        self._attr_unique_id = cleaning_mode_select_unique_id(blid)
        self._restored: str | None = None
        # The modes of this kind of robot. A wrong number would mop a carpet.
        self.MODES = cleaning_modes_for(
            config_entry.runtime_data.connection_type
            is ConnectionType.CLOUD_ONLY
        )

    @property
    def suggested_object_id(self) -> str:
        return "prime_cleaning_mode"

    @property
    def options(self) -> list[str]:
        # Asked each time: the abilities can arrive after the entity is made.
        available = cleaning_modes_available(
            self._is_classic_tier, self._robot_o_mode()
        )

        # And the mode of its last start: what it has done, it can do.
        options = list(available)
        current = self.current_option
        if current is not None and current not in options:
            options.append(current)
        return options

    @property
    def _is_classic_tier(self) -> bool:
        return (
            self._config_entry.runtime_data.connection_type
            is ConnectionType.CLOUD_ONLY
        )

    def _robot_o_mode(self) -> object:
        """`cap.oMode`, from the state on Classic and from a shadow on Prime."""
        state = self.vacuum_state
        if isinstance(state, dict):
            caps = state.get("cap")
            if isinstance(caps, dict) and caps.get("oMode") is not None:
                return caps["oMode"]

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        shadows = coordinator.data if coordinator is not None else None
        if not isinstance(shadows, dict):
            return None
        for body in shadows.values():
            if not isinstance(body, dict):
                continue
            block = body.get("cap")
            if isinstance(block, dict) and block.get("oMode") is not None:
                return block["oMode"]
        return None

    def _last_start(self) -> dict[str, Any] | None:
        """The last command, if it was a `start`."""
        return last_start_command(self._config_entry)

    def _start_marker(self) -> Any:
        """What tells one start from the next."""
        return start_marker(self._config_entry)

    def _mode_from_last_start(self) -> str | None:
        """The mode of the last start, from its first region."""
        last = self._last_start()
        if last is None:
            return None
        for region in last.get("regions") or []:
            if not isinstance(region, dict):
                continue
            mode = (region.get("params") or {}).get("operatingMode")
            for name, value in self.MODES.items():
                if mode == value:
                    return name
            # Another mode is not shown as one of the four.
            return None
        return None

    @property
    def current_option(self) -> str | None:
        """The pick since the last start, else that start's mode, else the restored pick.

        Why: docs/development/controls.md#what-a-start-takes-along-is-not-a-setting
        """
        if (
            self._restored is not None
            and self._has_choice_base
            and self._choice_base == self._start_marker()
        ):
            return self._restored
        return self._mode_from_last_start() or self._restored

    async def async_select_option(self, option: str) -> None:
        if option not in self.MODES:
            raise ServiceValidationError(f"{option} is not a cleaning mode", translation_domain=DOMAIN, translation_key="not_a_cleaning_mode", translation_placeholders={"option": str(option)})
        # An action can name any option. One the robot cannot do would be ignored by it.
        if option not in self.options:
            raise ServiceValidationError(
                f"This robot cannot {option.replace('_', ' ')}. "
                f"It can: {', '.join(self.options)}", translation_domain=DOMAIN, translation_key="cleaning_mode_unsupported", translation_placeholders={"option": option.replace("_", " "), "supported": ", ".join(self.options)}
            )
        self._restored = option
        self._choice_base = self._start_marker()
        self._has_choice_base = True
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The start before the pick, for a restart."""
        if not self._has_choice_base:
            return None
        return RestoredExtraData({"choice_base": self._choice_base})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Not in the options: a change there reloads the integration.
        last = await self.async_get_last_state()
        if last is not None and last.state in self.MODES:
            self._restored = last.state
            extra = await self.async_get_last_extra_data()
            data = extra.as_dict() if extra is not None else {}
            if "choice_base" in data:
                self._choice_base = data["choice_base"]
                self._has_choice_base = True


class PrimeSuctionLevelSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """The suction level a start takes along. The stored setting is in the sensor.

    Why: docs/development/controls.md#what-a-start-takes-along-is-not-a-setting
    """
    _live_state = True

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        self._values = values if values else description.values

    @property
    def suggested_object_id(self) -> str:
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        level = prime_suction_choice(self._config_entry)
        if level is None:
            return None
        # A level without a name shows its number.
        return self._values.get(level) or str(level)

    @property
    def options(self) -> list[str]:
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    async def async_select_option(self, option: str) -> None:
        level = next((v for v, name in self._values.items() if name == option), None)
        if level is None and option.isdigit():
            level = int(option)
        if level is None:
            raise ServiceValidationError(
                f"{option} is not one of this robot's suction levels",
                translation_domain=DOMAIN, translation_key="not_a_suction_level",
                translation_placeholders={"fan_speed": str(option)},
            )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            robot_logger(_LOGGER, self._config_entry).debug(
                "roomba_plus: suction level %d (%s) picked for the next start, was %s",
                level, option, self.current_option,
            )
        set_prime_suction_pick(self.hass, self._config_entry, level)
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The pick and the start before it, for a restart."""
        pick = self._config_entry.runtime_data.prime_suction_pick
        if pick is None:
            return None
        return RestoredExtraData({"level": pick[0], "choice_base": pick[1]})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        data = extra.as_dict() if extra is not None else {}
        if isinstance(data.get("level"), int) and "choice_base" in data:
            set_prime_suction_pick(
                None, self._config_entry, int(data["level"]), data["choice_base"],
            )
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        from homeassistant.helpers.dispatcher import async_dispatcher_connect  # noqa: PLC0415

        self.async_on_remove(async_dispatcher_connect(
            self.hass,
            SIGNAL_SUCTION_PICK.format(self._config_entry.runtime_data.blid),
            self.async_write_ha_state,
        ))


class PrimePadWetnessSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """How wet the pad is in the rooms a start mops.

    Why: docs/development/controls.md#what-a-start-takes-along-is-not-a-setting
    """
    _live_state = True

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        self._values = values if values else _wetness_options()

    @property
    def suggested_object_id(self) -> str:
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        level = prime_wetness_choice(self._config_entry)
        return None if level is None else str(level)

    @property
    def options(self) -> list[str]:
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    async def async_select_option(self, option: str) -> None:
        level = next((v for v, name in self._values.items() if name == option), None)
        if level is None:
            # A level of the last start is shown, but cannot be picked when the robot lacks it.
            raise ServiceValidationError(
                f"Pad wetness {option} is outside 1 to {len(self._values)}",
                translation_domain=DOMAIN, translation_key="pad_wetness_out_of_range",
                translation_placeholders={"level": str(option), "max": str(len(self._values))},
            )
        set_prime_wetness_pick(self.hass, self._config_entry, level)
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The pick and the start before it, for a restart."""
        pick = self._config_entry.runtime_data.prime_wetness_pick
        if pick is None:
            return None
        return RestoredExtraData({"level": pick[0], "choice_base": pick[1]})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        data = extra.as_dict() if extra is not None else {}
        if isinstance(data.get("level"), int) and "choice_base" in data:
            set_prime_wetness_pick(
                None, self._config_entry, int(data["level"]), data["choice_base"],
            )
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        from homeassistant.helpers.dispatcher import async_dispatcher_connect  # noqa: PLC0415

        self.async_on_remove(async_dispatcher_connect(
            self.hass,
            SIGNAL_WETNESS_PICK.format(self._config_entry.runtime_data.blid),
            self.async_write_ha_state,
        ))

def _robot_sku(config_entry: RoombaConfigEntry) -> str | None:
    """The part number, from the unnamed shadow. None before it is there."""
    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None
    for key in ("", "thing"):
        raw = coordinator.data.get(key) if key else coordinator.data.get("state")
        if isinstance(raw, dict):
            reported = raw.get("state", {}).get("reported") if "state" in raw else raw
            if isinstance(reported, dict) and reported.get("sku"):
                return str(reported["sku"])
    return None


def _settings_keys(config_entry: RoombaConfigEntry) -> set[str] | None:
    """The keys of the settings this robot has. None before they are there: offer all.

    Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None
    raw = coordinator.data.get("rw-settings")
    if not isinstance(raw, dict):
        return None
    reported = raw.get("state", {}).get("reported") if "state" in raw else raw
    if not isinstance(reported, dict):
        return None
    return set(reported)


def _map_of(segment_id: str) -> str:
    """The map in a segment id, "" for an old id without one."""
    for prefix in ("rid_", "zid_"):
        if segment_id.startswith(prefix):
            rest = segment_id[len(prefix):]
            return rest.split("/", 1)[0] if "/" in rest else ""
    return ""

def _schedule_room_id(segment_id: str) -> str:
    """A segment id as the schedule actions take it.

    `rid_<map>/<room>` becomes `<map>/<room>`, and a zone `<map>/zid_<zone>`.
    """
    zone = _is_zone_segment(segment_id)
    rest = segment_id
    for prefix in ("rid_", "zid_"):
        if rest.startswith(prefix):
            rest = rest[len(prefix):]
            break
    map_id, _, local = rest.rpartition("/")
    if local.startswith(ZID_PREFIX):
        local = local[len(ZID_PREFIX):]
    local = f"{ZID_PREFIX}{local}" if zone else local
    return f"{map_id}/{local}" if map_id else local


def _unique_labels(
    pairs: list[tuple[str, str]], map_names: dict[str, str],
) -> dict[str, str]:
    """{label: segment id}. Names that occur twice get their floor, or the id of the map."""
    counts: dict[str, int] = {}
    for name, _seg_id in pairs:
        counts[name] = counts.get(name, 0) + 1
    labels: dict[str, str] = {}
    for name, seg_id in pairs:
        label = name
        if counts[name] > 1:
            floor = map_names.get(_map_of(seg_id)) or _map_of(seg_id) or seg_id
            label = f"{name} ({floor})"
        if label in labels:
            label = f"{label} ({seg_id})"
        labels[label] = seg_id
    return labels


def _is_zone_segment(segment_id: str) -> bool:
    """Whether it is a zone: `zid_…`, or `rid_<map>/zid_<id>` from the map's own list of rooms."""
    return segment_id.startswith(ZID_PREFIX) or segment_id.rsplit("/", 1)[
        -1
    ].startswith(ZID_PREFIX)


#: Seconds between two readings when the robot reports no new map.
_ZONE_LIST_READ_EVERY = 15 * 60


def _map_signature(data: Any) -> tuple[tuple[str, str], ...] | None:
    """(map, version) for each map the robot reports, None for none. An edited map has a new version."""
    current = (data or {}).get("ro-currentstate") if isinstance(data, dict) else None
    p2maps = (current or {}).get("p2maps") if isinstance(current, dict) else None
    if not isinstance(p2maps, list):
        return None
    return tuple(sorted(
        (
            str(entry.get("p2map_id") or ""),
            str(entry.get("active_p2mapv_id") or entry.get("last_p2mapv_ts") or ""),
        )
        for entry in p2maps
        if isinstance(entry, dict)
    ))


class PrimeZoneSelect(IRobotEntity, SelectEntity):
    """The room or zone the Clean zone button starts.

    Why: docs/development/controls.md#the-list-of-rooms-follows-the-map
    """

    _attr_translation_key = "prime_zone_select"
    _attr_entity_category = None   # primary control — visible by default

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        """Prepare an empty list."""
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_zone_select"
        self._selected: str | None = None
        #: The id of the chosen one: its label can change.
        self._selected_id: str | None = None
        #: Label to segment id.
        self._segments: dict[str, str] = {}
        #: Label to name, as a label can have a floor in it.
        self._segment_names: dict[str, str] = {}
        #: The rooms of the zones as last written, to see a change after the signal.
        self._written_zone_rooms: dict[str, str] = {}
        self._segment_maps: dict[str, str] = {}
        self._robot_on_map: str | None = None
        self._robot_map_is_live: bool = False
        #: The names of the maps, for the robot's floor between two readings.
        self._map_names: dict[str, str] = {}
        #: The maps at the last reading that worked, and when it was.
        self._map_signature: tuple[tuple[str, str], ...] | None = None
        self._last_full_read = time.monotonic()
        self._reload_running = False

    async def async_added_to_hass(self) -> None:
        """Read the list, and read it again when it can have changed.

        Why: docs/development/controls.md#the-list-of-rooms-follows-the-map
        """
        await super().async_added_to_hass()
        await self._async_load_segments()

        # The names of zones arrive with the map picture, after the start.
        from homeassistant.helpers.dispatcher import (  # noqa: PLC0415
            async_dispatcher_connect,
        )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self._schedule_segment_reload,
            )
        )

        # A new version of a map can have other rooms.
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self._map_signature = _map_signature(coordinator.data)
            self.async_on_remove(
                coordinator.async_add_listener(self._on_status_update)
            )

    @callback
    def _on_status_update(self) -> None:
        """Read the list when a map has changed, or after 15 minutes. Else only the robot's floor.

        Not every edit in the app is known to give the map a new version.
        """
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        signature = _map_signature(coordinator.data if coordinator is not None else None)
        # A reading that failed is due again at once. One at a time.
        due = (
            not self._segments
            or time.monotonic() - self._last_full_read >= _ZONE_LIST_READ_EVERY
        )
        if signature != self._map_signature or due:
            if not self._reload_running:
                self._schedule_segment_reload(signature)
            return
        self._config_entry.async_create_background_task(
            self.hass,
            self._async_update_where(),
            name=f"roomba_plus_zone_select_where_{self._blid}",
        )

    async def _async_update_where(self) -> None:
        """The robot's floor, from its state."""
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        if not self._segment_maps:
            return
        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            return
        try:
            where, live = await backend.where_the_robot_is()
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not read the robot's floor for the zone selector",
                exc_info=True,
            )
            return
        on_map = self._map_names.get(where or "")
        if (on_map, live) != (self._robot_on_map, self._robot_map_is_live):
            self._robot_on_map, self._robot_map_is_live = on_map, live
            self.async_write_ha_state()

    @callback
    def _schedule_segment_reload(self, signature: Any = ...) -> None:
        """Read the list in a task: the coordinator calls all its listeners in a row."""
        self._reload_running = True
        self._config_entry.async_create_background_task(
            self.hass,
            self._async_reload_segments(signature),
            name=f"roomba_plus_zone_select_reload_{self._blid}",
        )

    def _zone_rooms(self) -> dict[str, str]:
        """{zone: room}, each zone on its own map. Without a map in its id, any map counts."""
        by_map = self._config_entry.runtime_data.prime_zone_rooms or {}
        anywhere: dict[str, str] = {}
        for rooms in by_map.values():
            anywhere.update(rooms)
        found: dict[str, str] = {}
        for label, seg_id in self._segments.items():
            if not _is_zone_segment(seg_id):
                continue
            name = self._segment_names.get(label, label)
            map_id = _map_of(seg_id) or None
            room = (by_map.get(map_id) or {}).get(name) if map_id else anywhere.get(name)
            if room is not None:
                found[label] = room
        return found

    async def _async_reload_segments(self, signature: Any = ...) -> None:
        """Read, and write the state if something has changed."""
        before = dict(self._segments)
        try:
            read = await self._async_load_segments()
        finally:
            self._reload_running = False
        if read:
            self._last_full_read = time.monotonic()
            if signature is not ...:
                self._map_signature = signature
        zone_rooms = self._zone_rooms()
        if self._segments != before or zone_rooms != self._written_zone_rooms:
            self._written_zone_rooms = zone_rooms
            self.async_write_ha_state()

    async def _async_load_segments(self) -> bool:
        """Read the rooms and zones. True when it worked."""
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            return False
        try:
            segments = await backend.get_segments()
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not read segments for the zone selector",
                exc_info=True,
            )
            return False
        pairs = [(segment.name, segment.id) for segment in segments]
        names_by_id = dict((seg_id, name) for name, seg_id in pairs)
        # With the names from before: a failed reading must not change the labels.
        self._segments = _unique_labels(pairs, self._map_names)
        self._segment_names = {
            label: names_by_id[seg_id] for label, seg_id in self._segments.items()
        }

        # Without them the list still works.
        try:
            map_names = await backend.map_names()
            self._map_names = dict(map_names)
            self._segments = _unique_labels(pairs, dict(map_names))
            self._segment_names = {
                label: names_by_id[seg_id] for label, seg_id in self._segments.items()
            }
            self._segment_maps = {
                label: map_names.get(_map_of(seg_id), "")
                for label, seg_id in self._segments.items()
                if _map_of(seg_id)
            }
            # In the dock the robot reports no map. This gives the last one, and says so.
            _where, _live = await backend.where_the_robot_is()
            self._robot_on_map = map_names.get(_where or "")
            self._robot_map_is_live = _live
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not label the room list by map",
                exc_info=True,
            )
            self._segment_maps = {}
            self._robot_on_map = None
            self._robot_map_is_live = False
        return True

    @property
    def options(self) -> list[str]:
        """The rooms and zones of all maps."""
        return sorted(self._segments)

    @property
    def current_option(self) -> str | None:
        """The chosen one, by its id, else the first."""
        if self._selected_id is not None:
            for label, seg_id in self._segments.items():
                if seg_id == self._selected_id:
                    return label
        if self._selected in self._segments:
            return self._selected
        return next(iter(sorted(self._segments)), None)

    async def async_select_option(self, option: str) -> None:
        """Remember it. The button sends."""
        self._selected = option
        self._selected_id = self._segments.get(option)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The floor and kind of each entry, and the floor the robot is on.

        Why: docs/development/controls.md#the-list-of-rooms-follows-the-map
        """
        attrs: dict[str, Any] = {}
        if self._segments:
            attrs["segment_type"] = {
                name: "zone" if _is_zone_segment(seg_id) else "room"
                for name, seg_id in self._segments.items()
            }
            # The id for the schedule actions, which holds the floor.
            attrs["segment_id"] = {
                name: _schedule_room_id(seg_id)
                for name, seg_id in self._segments.items()
            }
        # The room each zone lies in, from the maps drawn so far.
        zone_room = self._zone_rooms()
        if zone_room:
            attrs["zone_room"] = zone_room
        if not self._segment_maps:
            return attrs
        attrs.update({
            "segment_map": dict(self._segment_maps),
            "robot_on_map": self._robot_on_map,
            # False: where it was last. Someone may have carried it.
            "robot_map_is_live": self._robot_map_is_live,
        })
        return attrs

    @property
    def available(self) -> bool:
        """Not without rooms."""
        return bool(self._segments)

    @property
    def selected_segment_id(self) -> str | None:
        """The id the button cleans, with its map and kind."""
        chosen = self.current_option
        return self._segments.get(chosen) if chosen else None
