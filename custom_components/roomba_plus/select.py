"""The selects of a Classic robot, and the setup of all selects.

Why: docs/development/controls.md#selects
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .reported_state import roomba_reported_state
from . import capabilities
from .const import (
    DOMAIN,
    FAN_SPEED_AUTOMATIC,
    FAN_SPEED_ECO,
    FAN_SPEED_PERFORMANCE,
    FAN_SPEEDS,
)
from .entity import IRobotEntity, forget_withheld_entity
from .entity_cleanup import async_remove_entities_by_suffix
from .models import ConnectionType, RoombaConfigEntry
from .zone_naming import (
    classic_zone_name, collect_region_ids, resolve_zone_name, unlabelled_zone_ids,
)


_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0

# The states of the `clean_mode` sensor, so both are translated alike.
OPT_AUTO = "auto"
OPT_ONE = "one_pass"
OPT_TWO = "two_passes"

_PAD_WET_OPTIONS: list[str] = ["1", "2", "3"]  # Braava wetness levels (disposable + reusable)

# (noAutoPasses, twoPass). False for the first: the robot decides.
_OPTION_TO_PREFS: dict[str, tuple[bool, bool]] = {
    OPT_AUTO: (False, False),
    OPT_ONE:  (True,  False),
    OPT_TWO:  (True,  True),
}

# `odoaMode`: 0 avoids everything, 1 only the dock, 2 nothing. The app's "off" is 1.
OPT_OBST_AUTO = "automatic"
OPT_OBST_DOCK = "dock_only"
OPT_OBST_OFF = "off"
_OBST_OPTION_TO_MODE: dict[str, int] = {
    OPT_OBST_AUTO: 0,
    OPT_OBST_DOCK: 1,
    OPT_OBST_OFF: 2,
}
_OBST_MODE_TO_OPTION: dict[int, str] = {v: k for k, v in _OBST_OPTION_TO_MODE.items()}

# `chrgLrPtrn`: 0 shows docking and charging, 1 docking, 2 nothing.
OPT_SL_DOCK_CHARGE = "dock_and_charge"
OPT_SL_DOCK = "dock_only"
OPT_SL_NONE = "none"
_SL_OPTION_TO_PATTERN: dict[str, int] = {OPT_SL_DOCK_CHARGE: 0, OPT_SL_DOCK: 1, OPT_SL_NONE: 2}
_SL_PATTERN_TO_OPTION: dict[int, str] = {v: k for k, v in _SL_OPTION_TO_PATTERN.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the selects of this robot."""
    data = config_entry.runtime_data

    # Here and not in a branch: Python would not know the name in the other one.
    from .select_prime import PrimeCleaningModeSelect  # noqa: PLC0415

    if data.connection_type is ConnectionType.CLOUD_ONLY:
        from .prime_coordinator import get_prime_capability_flags  # noqa: PLC0415
        from .select_prime import (  # noqa: PLC0415
            PRIME_SELECTS,
            PrimePadWetnessSelect,
            PrimeSuctionLevelSelect,
            PrimeMapSelect,
            PrimeSettingSelect,
            PrimeZoneSelect,
        )

        from .select_prime import (  # noqa: PLC0415
            _autoevac_options,
            _pad_wash_heat_options,
            _wetness_levels,
            _wetness_options,
            _robot_sku,
            _settings_keys,
            _sku_narrowed,
        )

        from .prime_start_choice import suction_levels_of  # noqa: PLC0415

        cap, dock_cap = get_prime_capability_flags(config_entry)
        # Why: docs/development/controls.md#a-setting-needs-an-ability-and-a-key
        present = _settings_keys(config_entry)
        sku = _robot_sku(config_entry)

        selects: list[SelectEntity] = []
        for description in PRIME_SELECTS:
            if not (
                description.cap_attr is None
                or cap is None
                or getattr(cap, description.cap_attr, None) != 0
            ):
                forget_withheld_entity(hass, "select", data.blid, description.key)
                continue
            # The wetness goes with a start, so the robot need not have the key.
            if (
                present is not None and description.wire_key not in present
                and description.key != "prime_pad_wetness"
            ):
                continue
            if description.wire_key == "autoevacFreq":
                values: dict[int, str] | None = _autoevac_options(cap)
            elif description.wire_key == "pwHeat":
                values = _pad_wash_heat_options(dock_cap)
            elif description.wire_key == "padWetness.padPlate":
                values = _wetness_options(_wetness_levels(cap))
            elif description.wire_key == "suctionLevel":
                values = suction_levels_of(cap)
            else:
                narrowed = _sku_narrowed(
                    description.wire_key, sku, description.values
                )
                values = (
                    narrowed if narrowed != description.values else None
                )
            # No choice, no select.
            if values is not None and not values:
                forget_withheld_entity(hass, "select", data.blid, description.key)
                continue
            if description.key == "prime_suction_level":
                selects.append(
                    PrimeSuctionLevelSelect(data.blid, config_entry, description, values)
                )
                continue
            if description.key == "prime_pad_wetness":
                selects.append(
                    PrimePadWetnessSelect(data.blid, config_entry, description, values)
                )
                continue
            selects.append(
                PrimeSettingSelect(data.blid, config_entry, description, values)
            )
        async_add_entities(selects)
        async_add_entities([
            PrimeMapSelect(data.blid, config_entry),
            PrimeZoneSelect(data.blid, config_entry),
            PrimeCleaningModeSelect(data.blid, config_entry),
        ])
        return

    roomba = config_entry.runtime_data.roomba
    blid = config_entry.runtime_data.blid
    state = roomba_reported_state(roomba)
    data = config_entry.runtime_data

    entities: list[Any] = []

    if "noAutoPasses" in state:
        entities.append(CleaningPassesSelect(roomba, blid))

    if capabilities.of_state(state).carpet_boost:
        entities.append(CarpetBoostSelect(roomba, blid))
    elif isinstance(state.get("cap"), dict) and state["cap"]:
        # Older versions made it on robots without carpet boost. Only when the robot has said so.
        async_remove_entities_by_suffix(
            hass,
            config_entry,
            {"select": "carpet_boost_select", "sensor": "carpet_boost_mode"},
            "this robot has no carpet boost (cap.carpetBoost is not 1)",
        )

    # No select for zones on a 900: it takes no rooms and would clean everything.

    if capabilities.of_state(state).has_smart_map:
        if data.has_cloud:
            cc = data.cloud_coordinator
            active_pmap_id = cc.active_pmap_id  # type: ignore[union-attr]
            for pmap in cc.data.get("pmaps", []):  # type: ignore[union-attr]
                details = pmap.get("active_pmapv_details") or {}
                pmap_id = (details.get("active_pmapv") or {}).get("pmap_id", "")
                map_name = (details.get("map_header") or {}).get("name", "Map")
                regions = details.get("regions", [])
                zones = details.get("zones", [])
                is_active = (pmap_id == active_pmap_id)
                if regions or zones:
                    entities.append(
                        CloudSmartZoneSelect(
                            roomba, blid, config_entry,
                            pmap_id=pmap_id,
                            map_name=map_name,
                            regions=regions,
                            zones=zones,
                            is_active_map=is_active,
                        )
                    )
        else:
            smart_zone_select = SmartZoneSelect(roomba, blid, config_entry)
            entities.append(smart_zone_select)

    if "padWetness" in state:
        entities.append(DisposablePadWetnessSelect(roomba, blid))
        entities.append(ReusablePadWetnessSelect(roomba, blid))

        # A robot that reports `padWetness` mops.
        entities.append(PrimeCleaningModeSelect(blid, config_entry))

    if "odoaMode" in state:
        entities.append(ObstacleDetectionSelect(roomba, blid))

    if "chrgLrPtrn" in state:
        entities.append(StatusLightSelect(roomba, blid))

    async_add_entities(entities)


from dataclasses import dataclass
from typing import Callable, Coroutine
from homeassistant.components.select import SelectEntityDescription


@dataclass(frozen=True, kw_only=True)
class RoombaPlusSelectDescription(SelectEntityDescription):
    """A select for one setting of a Classic robot."""
    unique_id_suffix: str
    options: list[str]
    current_option_fn: Callable[[dict[str, Any]], str | None]
    select_fn: Callable[["SimpleRoombaSelect", str], Coroutine[Any, Any, Any]]
    state_filter_keys: tuple[str, ...]


class SimpleRoombaSelect(IRobotEntity, SelectEntity):
    """A select made from a RoombaPlusSelectDescription."""
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    entity_description: RoombaPlusSelectDescription
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str, description: RoombaPlusSelectDescription) -> None:
        super().__init__(roomba, blid)
        self.entity_description = description
        self._attr_options = list(description.options)
        self._attr_unique_id = f"{self.robot_unique_id}_{description.unique_id_suffix}"

    @property
    def current_option(self) -> str | None:
        return self.entity_description.current_option_fn(self.vacuum_state)

    async def async_select_option(self, option: str) -> None:
        await self.entity_description.select_fn(self, option)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return any(k in new_state for k in self.entity_description.state_filter_keys)


async def _select_cleaning_passes(entity: SimpleRoombaSelect, option: str) -> None:
    prefs = _OPTION_TO_PREFS.get(option)
    if prefs is None:
        _LOGGER.error("CleaningPasses: unknown option %r", option)
        return
    no_auto, two_pass = prefs
    _LOGGER.debug(
        "CleaningPasses: option=%r → noAutoPasses=%s twoPass=%s", option, no_auto, two_pass
    )
    # Why: docs/development/controls.md#two-values-in-one-message
    await entity.vacuum.set_preferences(
        {"noAutoPasses": no_auto, "twoPass": two_pass}
    )


async def _select_disposable_wetness(entity: SimpleRoombaSelect, option: str) -> None:
    level = int(option)
    current = entity.vacuum_state.get("padWetness", {})
    await entity.vacuum.set_preference("padWetness", {"disposable": level, "reusable": current.get("reusable", level)})


async def _select_reusable_wetness(entity: SimpleRoombaSelect, option: str) -> None:
    level = int(option)
    current = entity.vacuum_state.get("padWetness", {})
    await entity.vacuum.set_preference("padWetness", {"disposable": current.get("disposable", level), "reusable": level})


async def _select_carpet_boost(entity: SimpleRoombaSelect, option: str) -> None:
    """Write the suction, both keys in one message.

    Why: docs/development/controls.md#two-values-in-one-message
    """
    canonical = option.strip().lower()
    if canonical not in FAN_SPEEDS:
        _LOGGER.error("CarpetBoostSelect: %r is not a suction level", option)
        return

    carpet_boost = canonical == FAN_SPEED_AUTOMATIC
    vac_high = canonical == FAN_SPEED_PERFORMANCE
    _LOGGER.debug(
        "CarpetBoostSelect: option=%r → carpetBoost=%s vacHigh=%s",
        option, carpet_boost, vac_high,
    )
    await entity.vacuum.set_preferences(
        {"carpetBoost": carpet_boost, "vacHigh": vac_high}
    )


async def _select_obstacle_detection(entity: SimpleRoombaSelect, option: str) -> None:
    mode = _OBST_OPTION_TO_MODE.get(option)
    if mode is None:
        _LOGGER.error("ObstacleDetectionSelect: unknown option %r", option)
        return
    _LOGGER.debug("ObstacleDetectionSelect: option=%r → odoaMode=%s", option, mode)
    await entity.vacuum.set_preference("odoaMode", mode)


async def _select_status_light(entity: SimpleRoombaSelect, option: str) -> None:
    pattern = _SL_OPTION_TO_PATTERN.get(option)
    if pattern is None:
        _LOGGER.error("StatusLightSelect: unknown option %r", option)
        return
    _LOGGER.debug("StatusLightSelect: option=%r → chrgLrPtrn=%s", option, pattern)
    await entity.vacuum.set_preference("chrgLrPtrn", pattern)


_CLEANING_PASSES_DESC = RoombaPlusSelectDescription(
    key="cleaning_passes",
    translation_key="cleaning_passes",
    name="Setting – Cleaning passes",
    unique_id_suffix="cleaning_passes",
    options=[OPT_AUTO, OPT_ONE, OPT_TWO],
    current_option_fn=lambda state: (
        OPT_TWO   if (state.get("noAutoPasses") and state.get("twoPass"))  else
        OPT_ONE   if (state.get("noAutoPasses") and not state.get("twoPass")) else
        OPT_AUTO  if (state.get("noAutoPasses") is not None) else None
    ),
    select_fn=_select_cleaning_passes,
    state_filter_keys=("noAutoPasses", "twoPass"),
)

_DISPOSABLE_PAD_DESC = RoombaPlusSelectDescription(
    key="disposable_pad_wetness",
    translation_key="disposable_pad_wetness",
    name="Disposable pad wetness",
    unique_id_suffix="disposable_pad_wetness",
    options=_PAD_WET_OPTIONS,
    current_option_fn=lambda state: (
        str(v) if (v := (state.get("padWetness") or {}).get("disposable")) is not None else None
    ),
    select_fn=_select_disposable_wetness,
    state_filter_keys=("padWetness",),
)

_REUSABLE_PAD_DESC = RoombaPlusSelectDescription(
    key="reusable_pad_wetness",
    translation_key="reusable_pad_wetness",
    name="Reusable pad wetness",
    unique_id_suffix="reusable_pad_wetness",
    options=_PAD_WET_OPTIONS,
    current_option_fn=lambda state: (
        str(v) if (v := (state.get("padWetness") or {}).get("reusable")) is not None else None
    ),
    select_fn=_select_reusable_wetness,
    state_filter_keys=("padWetness",),
)

_CARPET_BOOST_DESC = RoombaPlusSelectDescription(
    key="carpet_boost_select",
    translation_key="carpet_boost_select",
    name="Carpet boost",
    unique_id_suffix="carpet_boost_select",
    options=list(FAN_SPEEDS),
    current_option_fn=lambda state: (
        FAN_SPEED_AUTOMATIC if state.get("carpetBoost")
        else FAN_SPEED_PERFORMANCE if state.get("vacHigh")
        else FAN_SPEED_ECO if state.get("carpetBoost") is not None
        else None
    ),
    select_fn=_select_carpet_boost,
    state_filter_keys=("carpetBoost", "vacHigh"),
)

_OBSTACLE_DETECTION_DESC = RoombaPlusSelectDescription(
    key="obstacle_detection",
    translation_key="obstacle_detection",
    name="Setting – Obstacle detection",
    unique_id_suffix="obstacle_detection",
    options=[OPT_OBST_AUTO, OPT_OBST_DOCK, OPT_OBST_OFF],
    current_option_fn=lambda state: (
        _OBST_MODE_TO_OPTION.get(state["odoaMode"])
        if state.get("odoaMode") is not None else None
    ),
    select_fn=_select_obstacle_detection,
    state_filter_keys=("odoaMode",),
)

_STATUS_LIGHT_DESC = RoombaPlusSelectDescription(
    key="status_light",
    translation_key="status_light",
    name="Setting – Status light",
    unique_id_suffix="status_light",
    options=[OPT_SL_DOCK_CHARGE, OPT_SL_DOCK, OPT_SL_NONE],
    current_option_fn=lambda state: (
        _SL_PATTERN_TO_OPTION.get(state["chrgLrPtrn"])
        if state.get("chrgLrPtrn") is not None else None
    ),
    select_fn=_select_status_light,
    state_filter_keys=("chrgLrPtrn",),
)


class CleaningPassesSelect(SimpleRoombaSelect):
    """Cleaning passes."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _CLEANING_PASSES_DESC)


class DisposablePadWetnessSelect(SimpleRoombaSelect):
    """Wetness of a disposable pad."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _DISPOSABLE_PAD_DESC)


class ReusablePadWetnessSelect(SimpleRoombaSelect):
    """Wetness of a washable pad."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _REUSABLE_PAD_DESC)


class CarpetBoostSelect(SimpleRoombaSelect):
    """Suction."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _CARPET_BOOST_DESC)


class ObstacleDetectionSelect(SimpleRoombaSelect):
    """What the robot avoids: everything, the dock, or nothing."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _OBSTACLE_DETECTION_DESC)


class StatusLightSelect(SimpleRoombaSelect):
    """What the light on the robot shows in the dock."""
    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid, _STATUS_LIGHT_DESC)


class SmartZoneSelect(IRobotEntity, SelectEntity):
    """The rooms and zones of a Smart Map robot without an account.

    The ids come from its schedules and its last command. They have no names, so a repair
    notice asks for them.
    Why: docs/development/controls.md#the-list-of-rooms-follows-the-map
    """

    _attr_translation_key = "smart_zone_select"
    _attr_entity_category = None   # primary control → Steuerelemente

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_smart_zone_select"
        self._selected: str | None = None
        # The ids the notice was made for.
        self._known_unlabelled: set[str] = set()

    async def async_added_to_hass(self) -> None:
        """Check for ids without a name. The state at the start is no message."""
        await super().async_added_to_hass()
        if self._config_entry.runtime_data.cloud_coordinator is not None:
            # Home Assistant keeps a notice across restarts.
            await self._async_dismiss_naming_issue()
        unlabelled = set(self._unlabelled_region_ids())
        if unlabelled:
            self._known_unlabelled = unlabelled
            _LOGGER.info(
                "SmartZoneSelect: %d unlabelled region_id(s) at startup: %s",
                len(unlabelled),
                sorted(unlabelled),
            )
            await self._async_raise_naming_issue(sorted(unlabelled))


    def _collect_region_ids(self) -> list[str]:
        """The ids, from zone_naming."""
        return collect_region_ids(self.vacuum_state, self._config_entry.options)

    def _unlabelled_region_ids(self) -> list[str]:
        """The ids without a name, from zone_naming."""
        return unlabelled_zone_ids(self.vacuum_state, self._config_entry.options)

    def _region_label(self, region_id: str) -> str:
        """The name: the user's alias, then the name typed in, then an old label, else "Zone <id>"."""
        from .const import CONF_SMART_ZONE_ALIASES
        options = self._config_entry.options
        aliases: dict[str, Any] = options.get(CONF_SMART_ZONE_ALIASES, {})
        zone_data: dict[str, Any] = options.get("smart_zone_data", {})
        labels: dict[str, Any] = options.get("smart_zone_labels", {})
        local_name = zone_data.get(region_id, {}).get("name") if region_id in zone_data else None
        return resolve_zone_name(region_id, aliases, None, local_name, labels)


    @property
    def options(self) -> list[str]:
        """The names, without hidden ones."""
        from .const import CONF_SMART_ZONE_HIDDEN
        hidden_ids: list[Any] = self._config_entry.options.get(CONF_SMART_ZONE_HIDDEN, [])
        return [
            self._region_label(rid)
            for rid in self._collect_region_ids()
            if rid not in hidden_ids
        ]

    @property
    def current_option(self) -> str | None:
        if not self.options:
            return None
        if self._selected not in self.options:
            self._selected = self.options[0]
        return self._selected

    @property
    def region_ids(self) -> list[str]:
        """The ids, in the order of the options."""
        return self._collect_region_ids()

    @property
    def selected_region_id(self) -> str | None:
        """The id of the chosen one."""
        ids = self._collect_region_ids()
        labels = [self._region_label(rid) for rid in ids]
        if self._selected in labels:
            idx = labels.index(self._selected)
            return ids[idx]
        return ids[0] if ids else None

    @property
    def selected_pmap_info(self) -> dict[str, Any]:
        """Map and version, from the last command or else a schedule."""
        last = self.vacuum_state.get("lastCommand", {})
        if last.get("pmap_id"):
            return {
                "pmap_id": last["pmap_id"],
                "user_pmapv_id": last.get("user_pmapv_id", ""),
            }
        for entry in self.vacuum_state.get("cleanSchedule2", []):
            cmd = entry.get("cmd", {})
            if cmd.get("pmap_id"):
                return {
                    "pmap_id": cmd["pmap_id"],
                    "user_pmapv_id": cmd.get("user_pmapv_id", ""),
                }
        return {}

    async def async_select_option(self, option: str) -> None:
        self._selected = option
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return bool(self._collect_region_ids())


    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanSchedule2" in new_state or "lastCommand" in new_state

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Take a message. New ids without a name raise the notice, once for each."""
        state = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(state):
            return

        self.vacuum_state = roomba_reported_state(self.vacuum)
        self.schedule_update_ha_state()

        unlabelled = set(self._unlabelled_region_ids())
        new_unlabelled = unlabelled - self._known_unlabelled
        if new_unlabelled:
            self._known_unlabelled = unlabelled
            _LOGGER.info(
                "SmartZoneSelect: %d new unlabelled region_id(s) discovered: %s",
                len(new_unlabelled),
                sorted(new_unlabelled),
            )
            # Now: when the task runs, the state may be another one.
            captured = sorted(new_unlabelled)
            self._config_entry.async_create_task(
                self.hass, self._async_raise_naming_issue(captured)
            )

        elif self._known_unlabelled and not unlabelled:
            self._known_unlabelled = set()
            self._config_entry.async_create_task(
                self.hass, self._async_dismiss_naming_issue()
            )

    async def _async_raise_naming_issue(self, region_ids: list[str]) -> None:
        """Raise the notice, or bring it up to date. Not with an account, which has the names."""
        from homeassistant.helpers import issue_registry as ir

        if not region_ids:
            return

        # Asks for the account, not for its data: the cloud may not have answered yet.
        if self._config_entry.runtime_data.cloud_coordinator is not None:
            _LOGGER.debug(
                "SmartZoneSelect: iRobot account configured — suppressing "
                "naming repair issue"
            )
            return

        # For the dialog, when the state no longer has them.
        new_options = dict(self._config_entry.options)
        existing_ids = set(new_options.get("discovered_zone_ids", []))
        new_options["discovered_zone_ids"] = sorted(existing_ids | set(region_ids))
        self.hass.config_entries.async_update_entry(
            self._config_entry, options=new_options
        )
        # Hidden ones need no name.
        from .const import CONF_SMART_ZONE_HIDDEN
        hidden_ids: set[Any] = set(new_options.get(CONF_SMART_ZONE_HIDDEN, []))
        unlabelled = [
            rid for rid in new_options["discovered_zone_ids"]
            if rid not in hidden_ids
        ]
        if not unlabelled:
            return  # All remaining zones are hidden — no issue needed

        issue_id = f"smart_zones_need_naming_{self._config_entry.entry_id}"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="smart_zones_need_naming",
            translation_placeholders={
                "zone_count": str(len(unlabelled)),
                "zone_ids": ", ".join(unlabelled),
                # With two robots the notices would look the same.
                "robot": (
                    getattr(self._config_entry, "title", None)
                    or "this robot"
                ),
            },
        )
        _LOGGER.debug(
            "SmartZoneSelect: repair issue raised for %d region_id(s)",
            len(unlabelled),
        )

    async def _async_dismiss_naming_issue(self) -> None:
        """Clear the notice."""
        from homeassistant.helpers import issue_registry as ir

        issue_id = f"smart_zones_need_naming_{self._config_entry.entry_id}"
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        _LOGGER.debug("SmartZoneSelect: repair issue dismissed — all zones labelled")


class CloudSmartZoneSelect(IRobotEntity, SelectEntity):
    """The rooms and zones of one map, with the names of the account.

    One select for each map. It changes with the cloud coordinator, not with messages.
    Why: docs/development/controls.md#the-list-of-rooms-follows-the-map
    """

    _attr_entity_category = None   # primary control — visible by default

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        *,
        pmap_id: str,
        map_name: str,
        regions: list[dict[str, Any]],
        zones: list[dict[str, Any]],
        is_active_map: bool = True,
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._pmap_id = pmap_id
        self._regions = regions   # list of {id, name, region_type}
        self._zones = zones       # list of {id, name, zone_type}
        self._is_active_map = is_active_map
        self._selected: str | None = None

        self._attr_unique_id = f"{self.robot_unique_id}_cloud_zone_{pmap_id}"
        self._attr_translation_key = "cloud_smart_zone_select"

        # Other maps than the active one are off by default, and say so in their name.
        self._map_name = map_name if is_active_map else f"{map_name} (inactive)"
        self._attr_entity_registry_enabled_default = is_active_map


    def _all_items(self) -> list[dict[str, Any]]:
        """The rooms and zones with their names, without hidden ones."""
        from .const import CONF_SMART_ZONE_ALIASES, CONF_SMART_ZONE_HIDDEN
        options = self._config_entry.options
        aliases: dict[str, Any] = options.get(CONF_SMART_ZONE_ALIASES, {})
        hidden_ids: list[Any] = options.get(CONF_SMART_ZONE_HIDDEN, [])
        labels: dict[str, Any] = options.get("smart_zone_labels", {})
        zone_data: dict[str, Any] = options.get("smart_zone_data", {})

        # The account has the id as `id`, `region_id` or `zone_id`. The kind has to go along: a
        # zone sent as a room is not cleaned.
        items = []
        for r in self._regions:
            rid = str(r.get("id") or r.get("region_id") or "")
            if not rid or rid in hidden_ids:
                continue
            cloud_name = r.get("name")
            local_name = zone_data.get(rid, {}).get("name") if rid in zone_data else None
            name = resolve_zone_name(rid, aliases, cloud_name, local_name, labels)
            items.append({"id": rid, "name": name, "pmap_id": self._pmap_id, "type": "rid"})
        room_ids = [str(r.get("id") or r.get("region_id") or "") for r in self._regions]
        for z in self._zones:
            zid = str(z.get("zone_id") or z.get("id") or "")
            if not zid:
                continue
            # Rooms and zones are numbered apart: see classic_zone_name().
            zone_name = classic_zone_name(zid, z.get("name"), options, room_ids)
            if zone_name is None:
                continue
            items.append({"id": zid, "name": zone_name, "pmap_id": self._pmap_id, "type": "zid"})
        return items

    @property
    def options(self) -> list[str]:
        return [item["name"] for item in self._all_items()]

    @property
    def current_option(self) -> str | None:
        opts = self.options
        if not opts:
            return None
        if self._selected not in opts:
            self._selected = opts[0]
        return self._selected

    async def async_select_option(self, option: str) -> None:
        self._selected = option
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return bool(self.options)


    @property
    def selected_region_id(self) -> str | None:
        """The id of the chosen one."""
        item = self._selected_item()
        return str(item["id"]) if item else None

    @property
    def selected_region_type(self) -> str:
        """`rid` for a room, `zid` for a zone."""
        item = self._selected_item()
        return str(item.get("type", "rid")) if item else "rid"

    def _selected_item(self) -> dict[str, Any] | None:
        items = self._all_items()
        for item in items:
            if item["name"] == self._selected:
                return item
        return items[0] if items else None

    @property
    def selected_pmap_info(self) -> dict[str, str]:
        """The map. No version, as the button sends none."""
        return {"pmap_id": self._pmap_id, "user_pmapv_id": ""}


    @property
    def icon(self) -> str:
        # The icon follows the kind of room, which icons.json cannot know.
        """The icon for the kind of the chosen room."""
        from .const import REGION_TYPE_ICONS
        current = self._selected
        for r in self._regions:
            if r.get("name") == current or str(r.get("id")) == current:
                region_type = r.get("region_type", "default")
                return REGION_TYPE_ICONS.get(region_type, REGION_TYPE_ICONS["default"])
        return REGION_TYPE_ICONS["default"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        from .const import REGION_TYPE_ICONS
        items = self._all_items()
        selected = next(
            (i for i in items if i["name"] == self._selected), items[0] if items else {}
        )

        region_icons: dict[str, str] = {}
        for r in self._regions:
            region_type = r.get("region_type", "default")
            icon = REGION_TYPE_ICONS.get(region_type, REGION_TYPE_ICONS["default"])
            name = next(
                (i["name"] for i in items if str(i.get("id")) == str(r.get("id"))),
                r.get("name", ""),
            )
            if name:
                region_icons[name] = icon

        learning_pct = None
        try:
            cc = self._config_entry.runtime_data.cloud_coordinator
            if cc and cc.data:
                for pmap in cc.data.get("pmaps", []):
                    details = pmap.get("active_pmapv_details") or {}
                    if (details.get("active_pmapv") or {}).get("pmap_id") == self._pmap_id:
                        learning_pct = (details.get("map_header") or {}).get("learning_percentage")
                        break
        except Exception:  # noqa: BLE001
            pass

        # Only for the map the UmfAligner was made for, the active one.
        region_areas_m2: dict[str, float] = {}
        try:
            aligner = self._config_entry.runtime_data.umf_aligner
            if aligner is not None:
                areas_by_rid = aligner.room_areas_m2
                for r in self._regions:
                    rid = str(r.get("id", ""))
                    if rid not in areas_by_rid:
                        continue
                    name = next(
                        (i["name"] for i in items if str(i.get("id")) == rid),
                        r.get("name", ""),
                    )
                    if name:
                        region_areas_m2[name] = areas_by_rid[rid]
        except Exception:  # noqa: BLE001
            pass

        # Zones that lie in a room. Only for the same map.
        segment_type = {
            i["name"]: "zone" if i.get("type") == "zid" else "room" for i in items
        }
        zone_room: dict[str, str] = {}
        try:
            aligner = self._config_entry.runtime_data.umf_aligner
            if aligner is not None and aligner.pmap_id in (
                "", self._pmap_id,
            ):
                room_name_by_id = {
                    str(i["id"]): i["name"] for i in items if i.get("type") == "rid"
                }
                zone_rid = aligner.zone_region_ids()
                for i in items:
                    if i.get("type") != "zid":
                        continue
                    rid = zone_rid.get(str(i["id"])) or zone_rid.get(
                        f"name:{str(i['name']).casefold()}", ""
                    )
                    room = room_name_by_id.get(rid)
                    if room:
                        zone_room[i["name"]] = room
        except Exception:  # noqa: BLE001
            pass

        attrs = {
            "map_name": self._map_name,
            "pmap_id": self._pmap_id,
            "region_id": selected.get("id"),
            "region_count": len(self._regions),
            "zone_count": len(self._zones),
            "source": "cloud",
            "is_active_map": self._is_active_map,
            "region_icons": region_icons,
            "segment_type": segment_type,
        }
        if zone_room:
            attrs["zone_room"] = zone_room
        if learning_pct is not None:
            attrs["learning_percentage"] = learning_pct
        if region_areas_m2:
            attrs["region_areas_m2"] = region_areas_m2

        try:
            cc = self._config_entry.runtime_data.cloud_coordinator
            if cc:
                keepout = cc.keepout_zones
                attrs["keepout_zone_count"] = len(keepout)
                names = [z.get("name") for z in keepout if z.get("name")]
                if names:
                    attrs["keepout_zone_names"] = names
        except Exception:  # noqa: BLE001
            pass

        return attrs


    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        # The coordinator does it.
        return False


