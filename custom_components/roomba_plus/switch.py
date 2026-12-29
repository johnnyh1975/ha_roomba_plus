"""Switch platform for Roomba+.

Binary on/off settings that map to set_preference() delta commands:

  EdgeCleanSwitch    — enable/disable edge cleaning along walls
  AlwaysFinishSwitch — continue cleaning even if bin is full (Clean Base models)
  ScheduleHoldSwitch — freeze the schedule without deleting it (e.g. during holidays)
  ChildLockSwitch    — lock the robot's physical control buttons
  EcoChargeSwitch    — enable/disable eco charging mode
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.restore_state import RestoreEntity

from .reported_state import roomba_reported_state
from .entity import IRobotEntity
from .models import ConnectionType, RoombaConfigEntry
from .const import DOMAIN, neutral_object_id
from .prime_commands import _send_confirmed
from .select_prime import _settings_keys

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


async def _async_add_prime_schedule_switches(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One switch per schedule the robot actually has.

    Awaited during setup rather than created blind: the names come from
    the robot, and an entity with a placeholder name that later changes
    would leave a stale entity_id behind.

    A failure here adds no switches and is not fatal. Schedules are one
    feature among many, and taking down the whole switch platform for
    them would cost the user carpet boost and child lock too.
    """
    from .prime_schedule_switch import (  # noqa: PLC0415
        build_prime_schedule_switches,
    )

    coordinator = getattr(
        config_entry.runtime_data, "prime_schedule_coordinator", None
    )
    if coordinator is None:
        return

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:  # noqa: BLE001
        # Best-effort: a failure adds no switches now and the coordinator
        # will try again on its own cycle, at which point the listener
        # below adds them.
        _LOGGER.debug("roomba_plus: could not read schedules", exc_info=True)

    known: set[str] = set()

    @callback
    def _sync_entities() -> None:
        """Adds switches for new schedules and removes vanished ones.

        WHY THIS IS NOT A ONE-OFF (@DaRealGuGu, a19 field test). a19
        added a coordinator so that a schedule toggled in the iRobot app
        reaches Home Assistant without a reload. It refreshes the STATE
        of switches that already exist, and entities were still built
        exactly once, here, at setup.

        His four-row test matrix showed what that leaves:

            create a schedule in the app  -> no switch until reload
            delete a schedule in the app -> switch goes unavailable and
                                            then stays forever

        REMOVAL WAS MISSING IN a20 AND CLAIMED AS DONE. The a20 release
        notes said a deleted schedule's switch "will disappear"; only
        the additive half had been written. He tested it and reported
        three switches still sitting there greyed out after well over
        the refresh interval, which is exactly right.

        MATCHED BY schedule_id, NEVER BY CONTENT. The order of
        `start.day` is not stable between two reads of the same
        unchanged schedule -- [4,3,1,2], then [1,2,4,3], then [3,1,2,4]
        across his captures. Comparing content would report a change on
        every refresh and churn the entity list endlessly.
        """
        wanted = {
            str(switch.unique_id): switch
            for switch in build_prime_schedule_switches(
                config_entry, coordinator.data or [],
                getattr(coordinator, "room_names", None),
                getattr(coordinator, "weekday_names", None),
            )
        }

        new_entities = [
            switch for uid, switch in wanted.items() if uid not in known
        ]
        if new_entities:
            known.update(str(switch.unique_id) for switch in new_entities)
            async_add_entities(new_entities)

        # REMOVAL ONLY AFTER A READ THAT SUCCEEDED.
        #
        # A refresh that failed leaves coordinator.data at its last good
        # value, so in practice nothing would vanish -- but tying
        # deletion to a flag that says "this data is current" is the
        # difference between a rule and a coincidence. Deleting a user's
        # switches because the cloud hiccuped would be the worst thing
        # in this file.
        if not getattr(coordinator, "last_update_success", True):
            return

        # THE REGISTRY IS THE SOURCE, NOT THE `known` SET.
        #
        # a21 removed `known - wanted`, and `known` only ever holds what
        # THIS SESSION added. After a restart it starts empty, gets
        # filled with whatever exists now, and the difference is empty by
        # construction -- so an entity whose schedule disappeared while
        # Home Assistant was down, or before the upgrade that added this
        # code, could never be reached.
        #
        # @DaRealGuGu had four of them still sitting there on a21, and
        # the release notes said they would go. Removal that only works
        # for deletions observed live is removal that does not work.
        registry = er.async_get(hass)
        prefix = f"{config_entry.runtime_data.blid}_schedule_"
        for entry in er.async_entries_for_config_entry(
            registry, config_entry.entry_id
        ):
            if entry.domain != Platform.SWITCH:
                continue
            # Only this platform's schedule switches. The prefix carries
            # the blid, so a second robot in the same entry keeps its own.
            if not entry.unique_id.startswith(prefix):
                continue
            if entry.unique_id in wanted:
                continue
            known.discard(entry.unique_id)
            registry.async_remove(entry.entity_id)

    _sync_entities()
    config_entry.async_on_unload(coordinator.async_add_listener(_sync_entities))


def _capability_permits(description: Any, cap: Any, dock_cap: Any) -> bool:
    """Whether a setting switch should exist on this device.

    THE CONTRACT IS UNCHANGED: None means unknown, and unknown means
    offer. Only an explicit 0 withholds an entity -- a robot that has
    not reported its capabilities yet gets the switch rather than
    losing it.

    What is new is the second object. Some settings are gated on the
    ROBOT's capabilities and some on the DOCK's, and until now every
    description could only name the first. `dock_cap` was already being
    fetched at the call site and thrown away.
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

    # NEW (V4/Prime): separate path, same reasoning as binary_sensor.py's
    # own CLOUD_ONLY branch -- Prime data comes from PrimeStatusCoordinator's
    # named-shadow data, not roomba_reported_state()'s Classic shape.
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_status_coordinator is not None:
            from .prime_coordinator import get_prime_capability_flags

            cap, dock_cap = get_prime_capability_flags(config_entry)
            # NEW (this session): capability-gated -- see
            # get_prime_capability_flags()'s own docstring for the
            # "None means unknown, only explicit 0 means absent" contract.
            if cap is None or cap.carpet_boost != 0:
                async_add_entities([
                    PrimeCarpetBoostSwitch(data.blid, config_entry),
                ])

            # PAD DRYING AS ONE SWITCH, alongside the start/stop button
            # pair rather than replacing it. @chairstacker asked for
            # this: the buttons only ever appear together, and a switch
            # is one log entry and one colour-coded tile instead of two
            # controls that show only that they can be pressed.
            #
            # Same dock-capability contract as the buttons, and the same
            # caveat: `dock.known` decides this, and it describes dock
            # IDENTITY rather than pad hardware -- it travels with `pn`,
            # `fwVer` and `hwRev` (@Thonno) and flips transiently after
            # a user dock command (@AlakazipLabs).
            #
            # Nothing better is available, so the gate is unchanged and
            # the timing is not: this builder is re-run on every shadow
            # and only ever adds, which is what makes an unstable source
            # harmless here.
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
                        and getattr(live_dock_cap, "pad_dry", None) == 0):
                    return []
                return [PrimePadDrySwitch(data.blid, config_entry)]

            add_prime_entities_when_available(
                config_entry, async_add_entities, _build_pad_dry_switch
            )

        # SETTING SWITCHES. Capability-gated on the same "None means
        # unknown, only explicit 0 means absent" contract the carpet
        # boost switch uses -- a robot that has not reported its
        # capabilities yet should get the switch, not lose it.
        # AND ON KEY PRESENCE, which the selects have used since the six
        # #46 controls and the switches never did.
        #
        # `available` here is `is_on is not None`, so a switch whose key
        # the robot does not report is created and then permanently
        # unavailable. @ratpic83's `prime_vac_high` has been in exactly
        # that state since setup -- his `cap.suctionLvl` is 4, so the
        # capability gate passes, and `vacHigh` is simply not among his
        # rw-settings keys.
        #
        # A capability says what the hardware can do. The key set says
        # what THIS robot lets you configure, and @utkjmitch's robot
        # already showed the two disagreeing: `cap.autoevac` 1 with no
        # `autoevacFreq` key.
        present = _settings_keys(config_entry)
        setting_entities: list[Any] = [
            PrimeSettingSwitch(data.blid, config_entry, description)
            for description in PRIME_SETTING_SWITCHES
            if _capability_permits(description, cap, dock_cap)
            and (present is None or description.wire_key in present)
        ]
        # NOT CAPABILITY-GATED. Quiet hours are a household setting, not
        # hardware -- `cap` says nothing about them, and a robot that
        # ignores the command still accepts it. Withholding the switch
        # would hide the one place a user can turn quiet hours off.
        setting_entities.append(PrimeQuietHoursSwitch(data.blid, config_entry))
        if setting_entities:
            async_add_entities(setting_entities)

        # SCHEDULE SWITCHES, one per schedule on the robot.
        #
        # Reading schedules has worked since v4.0.0a5 (the calendar);
        # writing was field-confirmed twice and has sat in the version
        # plan as "confirmed, not wired" since. This is that wiring.
        #
        # Discovered rather than fixed: how many schedules exist, and
        # what they are called, is the user's business. A fixed set would
        # be wrong for everyone.
        await _async_add_prime_schedule_switches(
            hass, config_entry, async_add_entities
        )
        return

    roomba = data.roomba
    blid = data.blid
    state = roomba_reported_state(roomba)

    entities: list[IRobotEntity] = []

    # Edge clean: present when openOnly key exists in state
    if "openOnly" in state:
        entities.append(EdgeCleanSwitch(roomba, blid))

    # WHICH OF THESE THE ROBOT ACTUALLY ACCEPTS, measured rather than
    # assumed. @AlakazipLabs wrote each key one at a time on a docked i3
    # (daredevil 2.6.0) and watched the wire for the echo:
    #
    #   single key, echoed   binPause, openOnly, ecoCharge, schedHold,
    #                        childLock
    #   pair only            noAutoPasses + twoPass
    #   silently dropped     vacHigh, carpetBoost, noPP
    #
    # Every switch built below is in the first group, so each is one
    # write and each is confirmed to land. The pair goes out together
    # since 4.2 (`set_preferences`), and `noPP` is not written anywhere
    # in this integration -- which is just as well, since this robot
    # ignores it.
    #
    # "Silently dropped" is the whole reason for measuring: the write
    # returns, nothing echoes, and the switch snaps back with no error
    # anywhere. n=1 robot, one firmware line.
    #
    # Always finish: present when binPause key exists in state
    # (Clean Base models that support auto-evacuation mid-mission)
    if "binPause" in state:
        entities.append(AlwaysFinishSwitch(roomba, blid))

    # Schedule hold: present when schedHold key exists in state
    if "schedHold" in state:
        entities.append(ScheduleHoldSwitch(roomba, blid))

    # Child lock: present when childLock key exists in state
    if "childLock" in state:
        entities.append(ChildLockSwitch(roomba, blid))

    # Eco charge: present when ecoCharge key exists in state
    if "ecoCharge" in state:
        entities.append(EcoChargeSwitch(roomba, blid))

    # Gentle mode: TWO KEY NAMES, one feature.
    #
    # This looked for `gentle` alone, confirmed on i7 firmware. An S9+
    # on `soho` reports `cap.gentle: 1` -- the robot has the feature --
    # and carries it in state as **`gentleMode`**. So the switch was
    # never created there, on a robot that supports it
    # (@ScenicSystemsLLC, two S9+ units, both key lists identical).
    #
    # Which name a robot uses is firmware-dependent, like so much else
    # in this state document. Accepting both is the only reading that
    # works on all of them.
    if "gentle" in state or "gentleMode" in state:
        entities.append(GentleModeSwitch(roomba, blid))

    async_add_entities(entities)


class EdgeCleanSwitch(IRobotEntity, SwitchEntity):
    """Switch that enables/disables cleaning along room edges and walls.

    The Roomba preference is called 'openOnly':
      openOnly=True  → edge cleaning OFF (robot avoids edges)
      openOnly=False → edge cleaning ON  (robot cleans edges)
    We invert this so the switch is ON when edge cleaning is active.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "edge_clean"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_edge_clean"

    @property
    def is_on(self) -> bool:
        """Return True when edge cleaning is enabled (openOnly is False)."""
        return not self.vacuum_state.get("openOnly", False)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable edge cleaning."""
        _LOGGER.debug("EdgeClean: turning ON (openOnly=False)")
        await self.vacuum.set_preference("openOnly", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable edge cleaning."""
        _LOGGER.debug("EdgeClean: turning OFF (openOnly=True)")
        await self.vacuum.set_preference("openOnly", True)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "openOnly" in new_state


class AlwaysFinishSwitch(IRobotEntity, SwitchEntity):
    """Switch that controls whether the Roomba finishes its mission when the bin is full.

    The Roomba preference is called 'binPause':
      binPause=True  -> robot PAUSES when bin is full (default without Clean Base)
      binPause=False -> robot CONTINUES (Clean Base empties the bin mid-mission)

    When ON (AlwaysFinish active), binPause=False — the robot never pauses for
    a full bin because the Clean Base will evacuate it automatically.

    Only created on models that report this preference (Clean Base models).
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "always_finish"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_always_finish"

    @property
    def is_on(self) -> bool:
        """Return True when the robot will not pause for a full bin."""
        # binPause=False means the robot keeps going -> switch is ON
        return not self.vacuum_state.get("binPause", True)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable always-finish mode (binPause=False)."""
        _LOGGER.debug("AlwaysFinish: turning ON (binPause=False)")
        await self.vacuum.set_preference("binPause", False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable always-finish mode (binPause=True — pause when bin is full)."""
        _LOGGER.debug("AlwaysFinish: turning OFF (binPause=True)")
        await self.vacuum.set_preference("binPause", True)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "binPause" in new_state


class ScheduleHoldSwitch(IRobotEntity, SwitchEntity):
    """Switch that freezes the cleaning schedule without deleting it.

    The Roomba preference is called 'schedHold':
      schedHold=True  -> schedule is frozen (no automatic cleans)
      schedHold=False -> schedule is active (normal operation)

    Useful for holidays, having guests, or temporary situations where
    automatic cleaning should be suppressed without losing the schedule.

    Only created on models that report this preference.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "schedule_hold"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_schedule_hold"

    @property
    def is_on(self) -> bool:
        """Return True when the schedule is frozen."""
        return bool(self.vacuum_state.get("schedHold", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Freeze the schedule."""
        _LOGGER.debug("ScheduleHold: turning ON (schedHold=True)")
        await self.vacuum.set_preference("schedHold", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Unfreeze the schedule."""
        _LOGGER.debug("ScheduleHold: turning OFF (schedHold=False)")
        await self.vacuum.set_preference("schedHold", False)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "schedHold" in new_state


class ChildLockSwitch(IRobotEntity, SwitchEntity):
    """Switch that locks the robot's physical control buttons.

    The Roomba preference is called 'childLock':
      childLock=True  -> physical buttons on the robot are locked
      childLock=False -> physical buttons work normally (default)

    Useful for households with kids or pets that might otherwise trigger
    the robot's onboard Clean button by accident.

    Only created on models that report this preference.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "child_lock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_child_lock"

    @property
    def is_on(self) -> bool:
        """Return True when the physical buttons are locked."""
        return bool(self.vacuum_state.get("childLock", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Lock the physical buttons."""
        _LOGGER.debug("ChildLock: turning ON (childLock=True)")
        await self.vacuum.set_preference("childLock", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Unlock the physical buttons."""
        _LOGGER.debug("ChildLock: turning OFF (childLock=False)")
        await self.vacuum.set_preference("childLock", False)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "childLock" in new_state


class EcoChargeSwitch(IRobotEntity, SwitchEntity):
    """Switch that enables/disables the robot's eco charging mode.

    The Roomba preference is called 'ecoCharge':
      ecoCharge=True  -> eco charging active
      ecoCharge=False -> normal charging (default)

    Only created on models that report this preference.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "eco_charge"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, roomba: Any, blid: str) -> None:
        super().__init__(roomba, blid)
        self._attr_unique_id = f"{self.robot_unique_id}_eco_charge"

    @property
    def is_on(self) -> bool:
        """Return True when eco charging is active."""
        return bool(self.vacuum_state.get("ecoCharge", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable eco charging."""
        _LOGGER.debug("EcoCharge: turning ON (ecoCharge=True)")
        await self.vacuum.set_preference("ecoCharge", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable eco charging."""
        _LOGGER.debug("EcoCharge: turning OFF (ecoCharge=False)")
        await self.vacuum.set_preference("ecoCharge", False)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "ecoCharge" in new_state


class GentleModeSwitch(IRobotEntity, SwitchEntity):
    """Switch that enables/disables the robot's gentle cleaning mode.

    On is gentle mode (reduced vacuum/brush aggressiveness), off is normal
    cleaning (default). The firmware calls it `gentle` or `gentleMode`, and
    the switch reads, writes and listens to the name this robot reports.

    v3.4.3 GENTLE-MODE — confirmed stable across multiple i7 firmware
    generations in real field data (see CLASSIC_APK_ANALYSIS_FINDINGS.md),
    never implemented despite that stability. Same shape as EcoChargeSwitch
    above — a plain preference boolean, no inversion.

    Only created on models that report this preference.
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
        """Write the setting under the name the robot reports (#354).

        It went out as `gentle` always, so a robot that knows only
        `gentleMode` kept its value and the switch went back to off. A
        robot that reports the value as a number gets a number.
        """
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
    """V4/Prime carpet boost toggle -- reads/writes RobotSettings.carpet_boost
    (wire key "carpetBoost") on the named shadow "rw-settings", via
    roombapy-prime's own set_setting()/PrimeStatusCoordinator.

    carpet_boost is a real, sensor-driven, real-time "boost suction
    when the robot detects carpet" feature (confirmed via iRobot's own
    public product documentation) -- NOT a three-way Auto/Performance/
    Eco selector (that concept, CarpetBoostSettings, is confirmed dead
    code in the app itself -- see that enum's own docstring in
    roombapy-prime's models/mission_control.py). This switch only
    toggles the feature on/off; the robot's own sensors decide when to
    actually apply the boost.

    WRITE MECHANISM CONFIRMED, EFFECT NOT YET CONFIRMED: the generic
    shadow-write this relies on (set_setting(), the same mechanism
    trigger_echo_via_shadow() already confirmed works at the transport
    level) is known to produce a real, accepted response -- but whether
    toggling THIS specific field actually changes the robot's real
    carpet-boost behavior hasn't been confirmed the way locate's own
    working mechanism eventually was. Treat a successful toggle here as
    "the write went through", not yet as "confirmed working" the way
    start/stop/dock/find are."""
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
    #: The RobotSettings attribute the value is read back from. Named
    #: separately because the two differ: swScrub/scrub, langs2/
    #: languages_raw and others were renamed in the model, and assuming
    #: they match has produced false "field missing" reports before.
    model_attr: str
    #: cap flag that must not be explicitly 0. None means "always
    #: offer" -- see get_prime_capability_flags()'s own contract:
    #: unknown is not absent, only an explicit 0 is.
    cap_attr: str | None = None
    #: Capability VALUES that withhold the entity, beyond the explicit
    #: 0 the contract already excludes.
    #:
    #: Needed because some capabilities are graduated and a high value
    #: does not always mean "more" -- `MultiPassType` level 3 means one
    #: pass only, which is less capable than level 1.
    cap_excluded: tuple[int, ...] = ()
    #: DOCK cap flag, same contract, different object.
    #:
    #: `cap_attr` reads the ROBOT's capability object; some settings are
    #: gated on the DOCK's instead. The vendor's own gate table
    #: (`RobotServiceHandler.capabilityFromKey`, app 3.0.0) puts pad
    #: drying under `dock.cap.pd` -- a dock property, not a robot one --
    #: and no robot-level flag covers it.
    #:
    #: Both fields exist because a description needs to say WHICH object
    #: to ask. Folding them into one would mean guessing from the
    #: attribute name, which is how this project has been wrong before.
    dock_cap_attr: str | None = None


#: Settings confirmed writable AND read-back on real hardware.
#:
#: The project rule is to never build on unconfirmed field names, and
#: the write-path test status records these four as write ✅ /
#: read-back ✅ -- meaning the robot echoed the new value, which is the
#: proof that it accepted it. childLock additionally has a confirmed
#: PHYSICAL effect: the robot announced it audibly.
#:
#: DELIBERATELY ABSENT: schedHold. Write and read-back both succeed and
#: the robot ignores it entirely -- a switch the robot accepts and does
#: nothing about is worse than no switch, because the UI would lie.
PRIME_SETTING_SWITCHES: tuple[PrimeSettingSwitchDescription, ...] = (
    PrimeSettingSwitchDescription(
        key="prime_child_lock",
        translation_key="prime_child_lock",
        wire_key="childLock",
        model_attr="child_lock",
        entity_category=EntityCategory.CONFIG,
    ),
    # NO CAPABILITY GATE, and that is correct rather than an omission.
    #
    # A tester reported "I'm pretty sure Eco Charging does not exist on
    # my device", which read like a missing check. An APK pass settled
    # it: the app's Capability enum has 113 entries -- SuctionLevel,
    # MultiCleaningPasses, PadPlateWetnessLevel, PadWashing, ChildLock
    # and so on -- and NOT ONE of them mentions Eco, Charge or Charging.
    #
    # The app cannot gate this setting either. It shows it to everyone,
    # and a robot without the feature ignores the write. Adding a check
    # here would mean inventing a capability the vendor does not model.
    PrimeSettingSwitchDescription(
        key="prime_eco_charge",
        translation_key="prime_eco_charge",
        wire_key="ecoCharge",
        model_attr="eco_charge",
        entity_category=EntityCategory.CONFIG,
    ),
    # THE ONLY AutoWash SETTING THAT IS SAFE TO OFFER, and the reason is
    # worth writing down because six sibling settings sit right next to
    # it in the same shadow and are NOT here.
    #
    # A tester asked for controls over the app's "Mop AutoWash Settings"
    # -- pad wash frequency and mop dry duration. The data is all in
    # rw-settings: padDryAllowed, padDryDur, padWashAllowed,
    # pwAreaInterval, pwTimeInterval, pwReturn, autoevacFreq.
    #
    # An APK pass found the obstacle. Of 37 Set*Command classes exactly
    # one covers this area: SetPadDryAllowCommand. Everything else goes
    # through SetAllRoombaPreferences with a RoombaPreferencesCommandValue
    # whose constructor takes TEN booleans -- the app writes these
    # settings as a BUNDLE. Which fields travel together is decided in
    # getPreferenceJsonString(), whose field names live in BSS constants
    # and are not statically readable.
    #
    # So a control that writes one of the bundled fields alone might be
    # accepted and do nothing. That is not hypothetical here: schedHold
    # is taken by the server and ignored.
    #
    # padDryAllowed has its own command, so it is written the way the
    # app writes it. The other six stay out until a field capture shows
    # whether one slider moves one field or several.
    PrimeSettingSwitchDescription(
        key="prime_pad_wash_allowed",
        translation_key="prime_pad_wash_allowed",
        wire_key="padWashAllowed",
        model_attr="pad_wash_allowed",
        # WITHHELD UNTIL NOW ON AN OBSOLETE READING. The comment above
        # says the only Set*Command covering this area is
        # `SetPadDryAllowCommand`, so everything else would have to
        # travel as a bundle -- true of app 2.2.4, and the reason this
        # switch was not built.
        #
        # App 3.0.0 settled it the other way round. Its settings handler
        # writes 24 keys individually, and `padWashAllowed` is one of
        # them; `padDryAllowed` is NOT in that list, and is written
        # through its own command instead. So the field this project
        # withheld is the writable one.
        #
        # Gated on the dock's wash capability for the same reason the
        # dry switch is gated on `pd`: a dock that cannot wash should
        # not be offered a permission for washing.
        dock_cap_attr="pad_wash",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_pad_dry_allowed",
        translation_key="prime_pad_dry_allowed",
        wire_key="padDryAllowed",
        model_attr="pad_dry_allowed",
        # GATED ON THE DOCK, ADDED after the vendor's gate table showed
        # `dockPadDrying -> dock.cap.pd`. This switch had NO gate at all,
        # so a robot reporting `dock: {"known": false}` --
        # @utkjmitch's Y351020 -- was offered a pad-drying setting for a
        # dock that cannot dry. (That robot has an auto-empty dock, not
        # the plain charge dock once assumed; it still has no pad
        # drying, so this gate is unaffected.)
        #
        # The dock capability was already being fetched here and
        # discarded into `_dock_cap`. Same shape as the orphans this
        # project keeps finding: the answer was in the function, unused.
        dock_cap_attr="pad_dry",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSettingSwitchDescription(
        key="prime_two_pass",
        translation_key="prime_two_pass",
        wire_key="noAutoPasses",
        model_attr="no_auto_passes",
        cap_attr="multi_pass",
        # LEVEL 3 CANNOT DO TWO PASSES, and the "not 0" rule let it
        # through.
        #
        # `MultiPassType` (app 3.0.0) names what this project treated as
        # a graduated flag with unknown meaning:
        #
        #     0  unsupported
        #     1  twoPassBoolean                    <- both testers
        #     2  twoPassBooleanWithNoAutoPasses
        #     3  onePassOrAutoPassOnly
        #
        # A robot at level 3 does one pass or decides for itself; a
        # two-pass toggle there writes a setting the robot will not act
        # on. Nobody has reported it because both testers read 1 -- the
        # kind of bug that waits for the first person with different
        # hardware.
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
    """A boolean on the rw-settings shadow.

    Same mechanism PrimeCarpetBoostSwitch uses -- set_setting() to write,
    PrimeStatusCoordinator to read back -- generalised over a description
    rather than copied four times. Copying it would have meant four
    places to fix when the shadow name or the read path changes.
    """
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
        """Locale-independent slug. has_entity_name plus translation_key
        otherwise makes HA derive the entity_id from the TRANSLATED name,
        producing different ids per language on first registration."""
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
        """Unknown is not off.

        A setting whose value has never been read must not render as
        disabled -- someone would toggle it "on" and either write a value
        that was already set, or believe child lock was off when it was
        on.
        """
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
        # Optimistic, then corrected by the coordinator: the shadow
        # delta arrives within a second or two, and leaving the UI on the
        # old value until then reads as a failed command.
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
    """Do Not Disturb, on and off right now.

    TWO MECHANISMS, AND THIS IS THE OTHER ONE. Quiet hours have a
    WINDOW, written with `PUT /v1/households/{id}/settings/dnd`, and an
    AD-HOC state, switched with the `start_dnd` and `stop_dnd` commands.
    The report is explicit that these two commands only turn quiet hours
    on and off; the period is set separately.

    This project had neither, and conflated them for a while -- the
    window is `roomba_plus.set_quiet_hours`, this is the switch.

    A SWITCH FITS HERE AND DOES NOT FIT THE WINDOW. "Quiet hours are on
    now" is a state with two values and a way to change each. A daily
    window is neither, which is why that one is an action.

    THE WIRE VALUES WERE WRONG UNTIL RECENTLY. `MissionCommandType` said
    `startDoNotDisturb`/`stopDoNotDisturb` -- the Kotlin constant names,
    mirrored so closely that nobody questioned them. The wire carries
    `start_dnd` and `stop_dnd`, confirmed from the payload builder. A
    switch built a week ago would have sent a command no robot answers.

    STATE IS OPTIMISTIC, and that is a real limitation rather than
    laziness. No shadow field reports whether quiet hours are currently
    active: `rw-settings` carries the schedule container, not a live
    flag. So this reflects what was last sent from here and restores
    across a restart -- and a change made in the iRobot app will not
    show up.

    AND ITS EFFECT IS UNPROVEN. A Prime robot has been observed cleaning
    inside its own quiet-hours window. The command is accepted; whether
    the robot obeys is a separate question no field report has answered
    yes. Keep automations that depend on quiet hours in Home Assistant.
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
        robot = getattr(self._config_entry.runtime_data, "prime_robot", None)
        if robot is None:
            raise ServiceValidationError(
                "This robot has no cloud connection.",
                translation_domain=DOMAIN,
                translation_key="prime_not_connected",
            )
        # CONFIRMED, NOT FIRED AND FORGOTTEN. `send_simple_command()`
        # returns whether the broker acknowledged the publish, and
        # throwing that away made a command that never left look exactly
        # like one the robot chose to ignore -- a field report described
        # it as "no reaction from the logo" and cost four days.
        #
        # It also matters more here than for a button: this switch has
        # no shadow field to read back from, so its state is whatever it
        # last claimed. Flipping it on an unsent command would leave a
        # lasting lie rather than a momentary one.
        await _send_confirmed(robot, command)
        self._is_on = new_state
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send("start_dnd", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send("stop_dnd", False)

    async def async_added_to_hass(self) -> None:
        """Restores the last state this switch sent.

        RESTORED RATHER THAN READ, because there is nothing to read.
        Without this the switch would come back `unknown` after every
        restart, which reads as "quiet hours are off" to an automation
        and is not the same thing."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self._is_on = last.state == "on"


class PrimePadDrySwitch(IRobotEntity, SwitchEntity):
    """Pad drying as one switch instead of a start/stop button pair.

    @chairstacker: the two buttons only ever appear together, and a
    switch is "one activity/log entry" he can display as a single
    colour-coded tile rather than two. He is right, and the condition
    that usually blocks this kind of change is met: the dock reports
    `PAD_DRY_IN_PROGRESS`, so the switch shows what the dock is
    actually doing rather than remembering what was last pressed.

    THE BUTTONS STAY. This is the better default control, but an
    automation that wants to send exactly one command should not have
    to reason about switch state to do it -- and if `stoppaddry` turns
    out not to be honoured in some state, a button that is ignored is
    a nuisance where a switch that springs back looks broken.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_translation_key = "prime_pad_dry"
    _attr_has_entity_name = True

    def __init__(self, blid: str, config_entry: Any) -> None:
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_pad_dry"

    @property
    def is_on(self) -> bool | None:
        """True while the dock reports a drying cycle in progress.

        None when the dock has not reported at all -- unknown is the
        honest answer there, and better than showing "off" for a dock
        that might be running.
        """
        from roombapy_prime.models import CurrentStateShadow
        from roombapy_prime.models.robot_info import DockState

        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-currentstate")
        if raw is None:
            return None
        dock = CurrentStateShadow.from_json(raw).dock
        # GUARD ON THE FIELD ACTUALLY READ. This checked `dock.state`
        # while returning a verdict about `pd_state` -- a dock reporting
        # pad drying but no overall state would have returned None.
        if dock is None or dock.pd_state is None:
            return None
        # `pd_state`, NOT `state`. The dock reports three status fields
        # in separate numeric bands: `state` for the dock itself (301 =
        # DOCK_READY), `pw_state` for pad washing (601), and `pd_state`
        # for pad drying (701 = PAD_DRY_OKAY).
        #
        # PAD_DRY_IN_PROGRESS is 702 -- a 700-band value, so it can only
        # ever appear in `pd_state`. Reading `state` for it meant this
        # was never true, whatever the dock was doing.
        #
        # @chairstacker (#71): the switch behaved as a momentary one.
        # Home Assistant shows it on until the next state write, then
        # `is_on` read the wrong field, found 301, and reported off --
        # and turning it off did nothing because it was never on.
        #
        # The pad-dry STATUS sensor beside it has read `pd_state`
        # correctly all along, which is why his screenshot showed "Pad
        # dry in progress" while the switch showed off. Two entities,
        # one dock, two fields.
        return bool(dock.pd_state == DockState.PAD_DRY_IN_PROGRESS)

    async def _send(self, command: str) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            return
        # A dry that never reached iRobot is an error, not a silent no-op
        # (KONZEPT_4_7_BEFEHLSBAU, E5).
        await _send_confirmed(robot, command)
        # NO REFRESH REQUEST. `PrimeStatusCoordinator` is push-driven --
        # it has no `_async_update_data`, so `async_request_refresh()`
        # falls through to Home Assistant's default and raises
        # `NotImplementedError("Update method not implemented")`.
        #
        # @chairstacker (#71) saw that error on every press. It came
        # from this line, not from the command: the command had already
        # been sent and the dock had already acted. The switch reported
        # failure for work that succeeded, which is the worst shape a
        # failure can take -- it invites pressing again.
        #
        # Nothing is needed here anyway. The dock pushes its state, and
        # the subscription in async_added_to_hass writes it. Waiting for
        # that is the honest behaviour; asking for it was never more
        # than an attempt to shorten the wait.

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send("drypad")

    async def async_turn_off(self, **kwargs: Any) -> None:
        # THE APP CANNOT DO THIS -- it greys out dock controls once a
        # task begins. The divergence is deliberate and predates this
        # switch; see prime_stop_pad_dry in button_prime.py.
        await self._send("stoppaddry")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
