"""Vacuum platform for Roomba+.

Implements the full iRobot vacuum hierarchy:
  IRobotVacuum          — base with all standard commands
  RoombaVacuum          — adds bin state attributes
  RoombaVacuumCarpetBoost — adds carpet boost / fan speed control
  BraavaJet             — adds mop behaviour and spray amount
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any, Final

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
# Segment is imported locally in async_get_segments — requires HA 2026.3.
# On HA < 2026.3, VacuumEntityFeature.CLEAN_AREA is absent, so supported_features
# never sets the flag and HA never calls async_get_segments(). The try/except
# ImportError below is defensive depth only; the hasattr guard is the primary gate.
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM

from .reported_state import loaded_data, roomba_reported_state
from .prime_commands import _send_confirmed, note_verb, paused_mission
from .prime_favorites import _raw_favorite_is_for
from .care_guides import guide_id, guide_link
from .parts_catalog import help_url_for
from .battery_wait import SIGNAL_WAITING_START, waiting_start
from .const import (
    CLEANING_MODES_PRIME,
    DOMAIN,
    error_label,
    ATTR_BIN_FULL,
    ATTR_BIN_PRESENT,
    ATTR_CLEANED_AREA,
    ATTR_CLEANING_TIME,
    ATTR_DETECTED_PAD,
    ATTR_ERROR,
    ATTR_ERROR_CODE,
    ATTR_LID_CLOSED,
    ATTR_POSITION,
    POSE_POINT_CM_TO_MM,
    ATTR_SOFTWARE_VERSION,
    ATTR_TANK_LEVEL,
    ATTR_TANK_PRESENT,
    BRAAVA_MOP_BEHAVIORS,
    BRAAVA_SPRAY_AMOUNT,
    CLEANING_PHASES,
    DOCKED_PHASES,
    FAN_SPEED_AUTOMATIC,
    FAN_SPEED_ECO,
    FAN_SPEED_PERFORMANCE,
    FAN_SPEEDS,
    MOP_DEEP,
    MOP_EXTENDED,
    MOP_STANDARD,
    OVERLAP_DEEP,
    OVERLAP_EXTENDED,
    OVERLAP_STANDARD,
    MISSION_EVENT_TYPE_TO_ACTIVITY,
    PHASE_TO_ACTIVITY,
    SQFT_TO_M2,
)
from .mission_rules import error_is_stale, mission_command, mission_command_regions, mission_scope
from .entity import IRobotEntity
from .models import ConnectionType, MapCapability, RoombaConfigEntry
from .command_record import record_command
from .mission_store import MissionStore
from .mission_timer_store import MissionTimerStore
from .position_room import PositionRoomTracker
from .services import (
    _in_open_cycle,
    _mission_snapshot,
    async_send_watched,
    watch_for_swallowed_command,
)
from . import capabilities
from .capabilities import Offer, RobotCapabilities
from .commands import classic_mode_start
from .prime_start_choice import (
    PRIME_SUCTION_LEVELS,
    SIGNAL_SUCTION_PICK,
    prime_suction_choice,
    prime_suction_pick_level,
    set_prime_suction_pick,
    suction_levels,
)
from .room_cleaning import (
    PrimeRoomCleaning,
    _selected_cleaning_mode,
    async_get_room_cleaning_backend,
    raise_if_prime_start_blocked,
    CommandRegionNames,
    region_names_across_maps,
)
from .sensor_rooms import shown_room_index

_LOGGER = logging.getLogger(__name__)

#: After a skip, how long a position has to confirm where the robot went
#: before room tracking moves to the next planned room itself (4.4.1):
#: the iRobot app's own limit for showing "skipping".
SKIP_SETTLE_SEC = 20
PARALLEL_UPDATES = 0

SUPPORT_IROBOT = (
    VacuumEntityFeature.PAUSE
    | VacuumEntityFeature.RETURN_HOME
    | VacuumEntityFeature.SEND_COMMAND
    | VacuumEntityFeature.START
    | VacuumEntityFeature.STATE
    | VacuumEntityFeature.STOP
    | VacuumEntityFeature.LOCATE
)

SUPPORT_ROOMBA_CARPET_BOOST = SUPPORT_IROBOT | VacuumEntityFeature.FAN_SPEED
SUPPORT_BRAAVA = SUPPORT_IROBOT | VacuumEntityFeature.FAN_SPEED


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the vacuum entity, choosing the right class for the device."""
    roomba = config_entry.runtime_data.roomba
    blid = config_entry.runtime_data.blid
    state = roomba_reported_state(roomba)

    # Determine device class using capability helpers.
    # is_mop() detects Braava by presence of 'detectedPad' in state.
    # has_carpet_boost() decides by cap.carpetBoost (4.2.15): the 980 and
    # the s9 declare it; an i7 reports the setting keys without it.
    constructor: type[IRobotVacuum]
    # `is_braava`, NOT `is_mop` -- AND THIS IS THE SECOND TIME.
    #
    # `is_mop()` is true for anything with a pad, which includes every
    # Combo. @connormxy's c755020 was therefore built as a BraavaJet,
    # whose `supported_features` deliberately excludes CLEAN_AREA
    # because a Braava genuinely has no regions to clean.
    #
    # The same substitution was fixed inside the base class for him
    # weeks ago. It was the right condition in a place this robot never
    # reached -- the class was already wrong by then, so the corrected
    # check never ran.
    #
    # His a30 diagnostics said so and I misread them: `withheld_features`
    # came back EMPTY, meaning the base class considered CLEAN_AREA
    # offered. It did. Nothing asked it.
    if capabilities.of_state(state).is_braava:
        constructor = BraavaJet
    elif capabilities.of_state(state).carpet_boost:
        constructor = RoombaVacuumCarpetBoost
    else:
        constructor = RoombaVacuum

    async_add_entities([constructor(roomba, blid, config_entry)])


def _can_mop(o_mode: object) -> bool:
    """`cap.oMode` names a mopping mode (4 or 256); unknown counts as yes,
    so a log line does not call a mopping robot a vacuum."""
    if not isinstance(o_mode, int) or isinstance(o_mode, bool):
        return True
    return bool(o_mode & (4 | 256))


class IRobotVacuum(IRobotEntity, StateVacuumEntity):
    """Base vacuum entity for all iRobot robots in Roomba+.

    Handles:
    - Activity state mapping from cleanMissionStatus phase/cycle
    - Standard commands: start, stop, pause, return_home, locate, send_command
    - Position attribute (when cap.pose == 1)
    - Error attributes
    - Cleaning time and area during active missions
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    _attr_name = None
    _attr_available = True  # Always available so setup doesn't fail

    def __init__(self, roomba: Any, blid: str, config_entry: "RoombaConfigEntry | None" = None) -> None:
        """Initialise with roombapy Roomba object and BLID."""
        super().__init__(roomba, blid, config_entry)
        # NEW (V4/Prime): read connection type / prime_robot from
        # runtime_data when available. Defaults (LOCAL_PUSH/None)
        # preserve exact existing behavior for any caller that
        # constructs an entity without a config_entry (some existing
        # unit tests do this directly).
        if config_entry is not None:
            self._connection_type = config_entry.runtime_data.connection_type
            self._prime_robot = config_entry.runtime_data.prime_robot
        else:
            self._connection_type = ConnectionType.LOCAL_PUSH
            self._prime_robot = None
        # Vacuum is the primary entity — its unique_id IS the device identifier.
        self._attr_unique_id = self.robot_unique_id
        self._cap_position: bool = (
            (self.vacuum_state.get("cap") or {}).get("pose") == 1
        )
        # v3.5.0 — SEGMENT-DEBOUNCE (dixi83 field report): consecutive
        # coordinator refreshes with a segment mismatch, used to debounce
        # _handle_coordinator_update()'s call into HA's native remap flow.
        # See that method for the full rationale.
        self._segment_mismatch_streak: int = 0
        #: The rooms the last mission cleaned, and where they come from.
        self._last_resolved_rooms: list[str] | None = None
        self._last_resolved_rooms_source: str | None = None
        self._clean_area_explained = False

        #: `last_seen_segments` IS HOME ASSISTANT'S, AND ASSIGNING TO IT
        #: BROKE EVERY VACUUM ENTITY IN a38.
        #:
        #: mypy against the pinned HA (2025.1.4, the newest installable
        #: on Python 3.12) reports it as undefined, and a38 "fixed" that
        #: by declaring it here. On HA 2026.7 and later it is a
        #: `@final @property` with no setter, so the assignment raised
        #: `property has no setter` and took vacuum setup down with it --
        #: @ScenicSystemsLLC lost all three robots on upgrade.
        #:
        #: @utkjmitch confirmed from source that it is `@final` back
        #: through 2026.7.4, so there is no HA version where a subclass
        #: could assign to it.
        #:
        #: Same forward-compatibility shape as
        #: `AddConfigEntryEntitiesCallback` and `StatisticMetaData`'s
        #: `mean_type`: written against a newer HA than this environment
        #: can install. Reading it is correct; declaring it is not.

    @property
    def suggested_object_id(self) -> str | None:
        """Override: vacuum is the primary entity, entity_id = device name only.

        Its unique_id equals robot_unique_id with no suffix, so the IRobotEntity
        base implementation already returns None here (prefix never matches).
        This explicit override documents the intent and guards against future
        changes to the base prefix-strip logic silently appending a suffix.
        """
        return None

    # ── HA lifecycle ──────────────────────────────────────────────────────────

    async def async_added_to_hass(self) -> None:
        """Extend parent setup to register cloud/prime coordinator listeners.

        F-I15 (v2.4.0): IRobotVacuum is not a CoordinatorEntity, so the HA
        framework does not call _handle_coordinator_update automatically.
        We register manually so segment change-detection fires after each
        cloud refresh (map retrain → async_create_segments_issue).

        NEW (V4/Prime): same manual-registration pattern for
        prime_coordinator -- pushes a new MissionTimelineReport on every
        real mission event, which should re-render activity/
        extra_state_attributes. A separate, much simpler callback
        (_handle_prime_coordinator_update) than the cloud one above --
        just a state re-render, no segment-mismatch logic applies here."""
        await super().async_added_to_hass()
        if self._config_entry is not None:
            cc = self._config_entry.runtime_data.cloud_coordinator
            if cc is not None:
                self.async_on_remove(
                    cc.async_add_listener(self._handle_coordinator_update)
                )
            pc = self._config_entry.runtime_data.prime_coordinator
            if pc is not None:
                self.async_on_remove(
                    pc.async_add_listener(self._handle_prime_coordinator_update)
                )
            # THE STATUS COORDINATOR TOO -- this was missing, and it is
            # where activity actually comes from.
            #
            # ROOT CAUSE of a field report (DaRealGuGu) that survived two
            # attempted fixes. His vacuum showed "Returning to dock" while
            # the robot sat on it, and his diagnostics download showed
            # phase="charge", cycle="none" -- data that maps cleanly to
            # DOCKED. The data was right the whole time; nothing ever
            # asked the entity to look at it again.
            #
            # activity reads cleanMissionStatus.phase from THIS
            # coordinator. Subscribing only to the mission-event one
            # meant the vacuum re-rendered when an event arrived and
            # never when the phase changed -- so a phase that settled to
            # "charge" after the last event was simply never displayed.
            #
            # Both earlier attempts (a9, a11) corrected the mapping
            # instead, which was the wrong layer: no mapping fix can
            # help an entity that is not re-reading its source.
            sc = self._config_entry.runtime_data.prime_status_coordinator
            if sc is not None:
                self.async_on_remove(
                    sc.async_add_listener(self._handle_prime_coordinator_update)
                )
            # `waiting_start` follows the start as it begins and stops
            # waiting (I34), for the battery or the blocking sensors.
            from homeassistant.helpers.dispatcher import (  # noqa: PLC0415
                async_dispatcher_connect as _connect,
            )

            self.async_on_remove(_connect(
                self.hass,
                SIGNAL_WAITING_START.format(self._config_entry.entry_id),
                self.async_write_ha_state,
            ))
            blocking = self._config_entry.runtime_data.blocking_manager
            if blocking is not None:
                self.async_on_remove(
                    blocking.register_state_callback(self.async_write_ha_state)
                )
            # A suction level picked on the select shows as the fan
            # speed at once (4.8-13).
            if self._connection_type is ConnectionType.CLOUD_ONLY:
                from homeassistant.helpers.dispatcher import (  # noqa: PLC0415
                    async_dispatcher_connect,
                )

                self.async_on_remove(async_dispatcher_connect(
                    self.hass,
                    SIGNAL_SUCTION_PICK.format(self._config_entry.runtime_data.blid),
                    self.async_write_ha_state,
                ))

    # ── Feature flags ────────────────────────────────────────────────────────

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """Return supported features, adding CLEAN_AREA for SMART robots with cloud.

        F-I15 (HA 2026.3): CLEAN_AREA is gated on:
          - MapCapability.SMART (i/s/j/m-series only — stable region IDs)
          - cloud coordinator active and has data
          - not a Braava mop (Braava uses padWetness Select, not room segments)
        """
        flags = SUPPORT_IROBOT
        # SUCTION ON THE VACUUM CARD, for Prime.
        #
        # @arielgr went looking for suction and cleaning mode on the card
        # that opens when you click the robot, because that is where the
        # iRobot app puts them. Both existed only as separate select
        # entities under Configuration, which is a different screen.
        #
        # Home Assistant renders a speed control on the vacuum card when
        # the entity advertises FAN_SPEED. Two Classic classes did;
        # Prime, which uses this class directly, did not -- so the one
        # control Home Assistant CAN show there was missing on the
        # generation that has the richest settings.
        #
        # The mode has no equivalent vacuum feature and stays a select.
        caps = self._capabilities()
        if caps is not None and caps.is_prime:
            flags |= VacuumEntityFeature.FAN_SPEED
        # ONE COPY OF THE CONDITIONS (4.7-4): capabilities.clean_area_offer,
        # which withheld_features and _log_clean_area_absent read too. It
        # asks the room cleaning backend (rooms the robot can be sent to)
        # and is_braava, not is_mop: a Combo has a pad AND region ids, and
        # @connormxy's j7+ Combo lost room cleaning to that mix-up.
        # The hasattr is the offer's own first condition, repeated for the
        # type checker: CLEAN_AREA is absent before Home Assistant 2026.3.
        if self.clean_area_offer().offered and hasattr(VacuumEntityFeature, "CLEAN_AREA"):
            flags |= VacuumEntityFeature.CLEAN_AREA
        else:
            self._log_clean_area_absent()
        return flags

    def _capabilities(self) -> RobotCapabilities | None:
        if self._config_entry is None:
            return None
        return capabilities.of(self._config_entry, self.vacuum_state)

    def clean_area_offer(self) -> Offer:
        """`vacuum.clean_area`: offered, or why not (capabilities.py)."""
        caps = self._capabilities()
        if caps is None:
            return Offer(False, "no_room_data")
        return capabilities.clean_area_offer(
            caps, self.vacuum_state,
            room_list=async_get_room_cleaning_backend(self._config_entry) is not None,
            home_assistant_has_it=hasattr(VacuumEntityFeature, "CLEAN_AREA"),
        )

    # ── Activity ──────────────────────────────────────────────────────────

    #: Mission-status operatingMode -> what the robot is doing now.
    #:
    #: CONFIRMED across four captures from one Combo (@DaRealGuGu),
    #: including one taken during the mopping half of a scheduled
    #: vacuum-then-mop run:
    #:
    #:     docked          2   vacuum
    #:     combo running   6   2|4, vacuuming and mopping together
    #:     mopping half    4   mop only
    #:
    #: NOT THE COMMAND NUMBERS. A command asks for 512 (vacuum then mop)
    #: or 32 (combined), and neither ever appears here. Reading one
    #: table against the other is what made 6 look impossible for two
    #: days.
    #:
    #: Anything outside these three is left unreported rather than
    #: guessed: the bitmask may carry values nobody has seen.
    _PRIME_CLEANING_MODES: dict[int, str] = {
        2: "vacuuming",
        4: "mopping",
        6: "vacuuming_and_mopping",
    }

    def _prime_cleaning_mode(self) -> str | None:
        """Vacuuming, mopping, or both -- while a mission is running.

        Only during a mission. A docked robot still reports a mode, and
        it describes the last or next job rather than anything happening
        now -- reporting that would be worse than reporting nothing.
        """
        data = loaded_data(self._config_entry)
        if data is None or data.connection_type is not ConnectionType.CLOUD_ONLY:
            return None

        coordinator = data.prime_status_coordinator
        shadows = (coordinator.data if coordinator is not None else None) or {}
        status = (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}

        if status.get("cycle") in (None, "none"):
            return None
        # A shadow carrying no operatingMode has no mode to name, and
        # `dict.get(None)` looks up a key this map cannot hold.
        mode = status.get("operatingMode")
        if mode is None:
            return None
        return self._PRIME_CLEANING_MODES.get(mode)

    def _prime_dock_activity(self) -> str | None:
        """What the dock is doing right now, or None if nothing.

        Reads the same two fields the dedicated pad-wash and pad-dry
        sensors use -- this is a convenience view of them on the entity
        people actually look at, not a new source of truth.

        Returns a stable slug rather than a translated string: an
        attribute is consumed by templates and automations, and a value
        that changes with the user's language breaks both.
        """
        data = loaded_data(self._config_entry)
        if data is None or data.connection_type is not ConnectionType.CLOUD_ONLY:
            return None

        coordinator = data.prime_status_coordinator
        shadows = (coordinator.data if coordinator is not None else None) or {}
        dock = (shadows.get("ro-currentstate") or {}).get("dock") or {}

        try:
            from roombapy_prime.models.robot_info import DockState  # noqa: PLC0415

            # IN PROGRESS ONLY. The "okay" states mean the dock is idle
            # and well, which the vacuum's own "docked" already says.
            in_progress = {
                DockState.PAD_WASH_IN_PROGRESS: "pad_washing",
                DockState.PAD_DRY_IN_PROGRESS: "pad_drying",
                DockState.DOCK_EVACUATION_IN_PROGRESS: "evacuating",
            }
            for raw in (dock.get("pwState"), dock.get("pdState"), dock.get("state")):
                if raw is None:
                    continue
                try:
                    activity = in_progress.get(DockState(raw))
                except ValueError:
                    continue
                if activity is not None:
                    return activity
        except ImportError:
            return None
        return None

    @property
    def activity(self) -> VacuumActivity:
        """Map the current cleanMissionStatus phase to a VacuumActivity.

        NEW (V4/Prime): for CLOUD_ONLY entries, derives activity from
        the latest mission/timeline/report event type instead -- see
        MISSION_EVENT_TYPE_TO_ACTIVITY's own docstring (const.py) for
        the confidence breakdown per event type. Falls back to IDLE if
        no coordinator data exists yet, or the event type isn't in the
        known set -- deliberately NOT the classic path's ERROR fallback
        below: an unrecognized mission-timeline event type here is far
        more likely to be one of the several known-but-not-yet-mapped
        types (see MissionTimelineEvent's 20 sub-event types) than a
        genuine fault, unlike the classic phase map, where an
        unrecognized phase really would be unexpected. Still NOT a
        complete state facade -- battery level / a direct docked
        boolean (RobotStatusV2) remain unconfirmed; this only
        approximates activity from mission events.
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            # NEW (this session, prompted by a real field report,
            # chairstacker): the mission-timeline event type alone
            # CANNOT express "heading home". His own activity log shows
            # why -- "travel" fires both for room-to-room travel
            # mid-mission AND for the final trip back to the dock, so a
            # completed mission still reported CLEANING all the way
            # home, only flipping once "evac" arrived (by which point
            # the robot was already AT the dock being emptied, so even
            # that RETURNING was both late and, strictly, wrong).
            #
            # cleanMissionStatus.phase (ro-currentstate) is CONFIRMED
            # LIVE for Prime (chairstacker's own real payload, see
            # CleanMissionStatus's docstring in roombapy-prime) and
            # draws exactly the distinction the event stream can't:
            # hmPostMsn (heading home, mission done) vs. hmMidMsn
            # (heading home to recharge, mission continues) vs. run.
            # Reuses Classic's own long-proven PHASE_TO_ACTIVITY map
            # rather than inventing a second, parallel mapping.
            #
            # Falls back to the event-type map when phase is absent or
            # unrecognized -- the event stream stays the safety net,
            # since phase living in a shadow means it could in
            # principle lag or be missing on some firmware, which the
            # event stream would not be.
            status_coordinator = (
                self._config_entry.runtime_data.prime_status_coordinator
                if self._config_entry is not None else None
            )
            # Read once, OUTSIDE the branch below. The event branch
            # further down needs the same cycle value, and scoping it to
            # the phase branch is what let a9's fix cover only half the
            # problem.
            mission_status: dict[str, Any] = {}
            if status_coordinator is not None and status_coordinator.data:
                current_state = status_coordinator.data.get("ro-currentstate") or {}
                mission_status = current_state.get("cleanMissionStatus") or {}
                phase = mission_status.get("phase")
                if phase in PHASE_TO_ACTIVITY:
                    activity = PHASE_TO_ACTIVITY[phase]
                    if (
                        activity == VacuumActivity.RETURNING
                        and self._prime_cycle_is_idle()
                    ):
                        return VacuumActivity.DOCKED
                    # AND THE SAME TEST IN THE OTHER DIRECTION.
                    #
                    # `charge` maps to DOCKED, but a robot that returns
                    # to top up mid-run is not done -- its cycle is
                    # still `clean`. @chairstacker (#71) saw his
                    # activity timeline read Cleaning, Docked for about
                    # 70 seconds, then Cleaning again, which looks like
                    # the mission ended and a new one started.
                    #
                    # That is worse than cosmetic: an automation
                    # reacting to "docked" fires mid-clean, and one
                    # reacting to "cleaning" fires several times per
                    # run.
                    #
                    # The Classic path has had this rule for a long
                    # time -- an active cycle while idle or docked means
                    # paused. Only the Prime branch was checking the
                    # cycle in one direction and not the other.
                    if (
                        activity
                        in (VacuumActivity.DOCKED, VacuumActivity.IDLE)
                        and not self._prime_cycle_is_idle()
                    ):
                        return VacuumActivity.PAUSED
                    return activity
            coordinator = (
                self._config_entry.runtime_data.prime_coordinator
                if self._config_entry is not None else None
            )
            report = coordinator.data if coordinator is not None else None
            if report is None or not report.event:
                return VacuumActivity.IDLE
            activity = MISSION_EVENT_TYPE_TO_ACTIVITY.get(
                # `event_type` is Optional on the wire model; a mapping
                # lookup needs a key it can hold.
                report.event[0].event_type or "", VacuumActivity.IDLE
            )
            # THE SAME CORROBORATION AS THE PHASE BRANCH ABOVE, which it
            # was missing (this session, second field report from the
            # same tester).
            #
            # a9 added the cycle check to the phase branch only. He
            # still saw "Returning to dock" on a robot sitting at its
            # dock -- because when the phase is unmapped or the status
            # shadow has not been seeded, control falls through to HERE,
            # where nothing checked anything.
            #
            # The likely event is "evac": MISSION_EVENT_TYPE_TO_ACTIVITY
            # maps it to RETURNING on the reasoning that a self-emptying
            # base can evac MID-mission, so it is not reliably "docked".
            # That reasoning holds for the mission, not for the robot's
            # position -- during evac the robot has ARRIVED at the dock,
            # mid-mission or not. HA's DOCKED means "at the dock", not
            # "mission over".
            #
            # Left as a corroborated correction rather than remapping
            # evac outright: the mapping's own justification is sound
            # for the mid-mission case, and cycle == "none" is exactly
            # what distinguishes that case from this one.
            if activity == VacuumActivity.RETURNING and self._prime_cycle_is_idle():
                return VacuumActivity.DOCKED
            return activity

        status = self.vacuum_state.get("cleanMissionStatus") or {}
        # Default to "none" so a missing/sparse cleanMissionStatus (cycle absent
        # → None) is treated as "no active cycle". Without this, `None != "none"`
        # is True and the override below would flip a freshly-connected idle or
        # docked robot to PAUSED before its first full status frame arrives.
        cycle = status.get("cycle") or "none"
        phase = status.get("phase", "")

        try:
            activity = PHASE_TO_ACTIVITY[phase]
        except KeyError:
            _LOGGER.warning(
                "%s: unknown Roomba phase %r, reporting ERROR", self._config_entry.title, phase
            )
            return VacuumActivity.ERROR

        # If a cycle is active but we appear idle/docked, we are actually paused
        if cycle != "none" and activity in (
            VacuumActivity.IDLE,
            VacuumActivity.DOCKED,
        ):
            activity = VacuumActivity.PAUSED

        return activity

    # ── Extra attributes ──────────────────────────────────────────────────

    def _classic_favorites_attribute(self) -> list[dict[str, str]]:
        """Classic favourites in the shape the Prime attribute uses.

        Same source and same per-robot filter as the Classic favourite
        BUTTONS, which have worked all along: `/user/favorites` returns
        the whole household, so a favourite belonging to another robot
        must not be offered here either.

        Reshaped to `{id, name}` rather than passed through raw, so a
        template written against one generation works on the other.
        """
        entry = self._config_entry
        data = loaded_data(entry)
        coordinator = data.cloud_coordinator if data is not None else None
        raw = ((coordinator.data if coordinator is not None else None) or {}).get("favorites") or []
        if not raw:
            return []

        data = loaded_data(entry)
        blid = data.blid if data is not None else None
        out: list[dict[str, str]] = []
        for fav in raw:
            if not isinstance(fav, dict) or fav.get("hidden"):
                continue
            if blid and not _raw_favorite_is_for(fav, blid):
                continue
            fav_id = str(fav.get("favorite_id", "") or "")
            if fav_id:
                out.append({"id": fav_id, "name": str(fav.get("name", "") or "")})
        return out


    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra attributes.

        All values are JSON-serialisable primitives.
        Datetime objects are converted to ISO-8601 strings.

        BUG FOUND (bug-hunt round, V4/Prime): self.vacuum.current_state/
        error_code/error_message crashed for a CLOUD_ONLY entity
        (self.vacuum is None) -- and unlike async_added_to_hass() (called
        once at setup), this property is evaluated on every state write,
        so this would have crashed immediately and repeatedly, not just
        once. "status"/error attrs are None for CLOUD_ONLY -- honest "no
        data available" (no master_state-shaped translation exists yet,
        see RobotStatusV2 blocker), not a fabricated guess.
        """
        state = self.vacuum_state
        attrs: dict[str, Any] = {
            ATTR_SOFTWARE_VERSION: state.get("softwareVer"),
            # PRIME HAS NO `current_state`, AND None IS NOT AN ANSWER.
            #
            # @jouwdan (#88): a Prime entry has no local robot, so this
            # attribute read `None` for every V4 robot -- an automation
            # templating on `status` got nothing at all.
            #
            # `activity` is derived for Prime from the mission phase and
            # always returns a VacuumActivity, never None, so its value
            # is a real answer: "docked", "cleaning", "returning".
            "status": (
                self.vacuum.current_state
                if self.vacuum is not None
                else self.activity.value
            ),
        }

        # Cleaning progress (only while actively cleaning)
        if self.activity == VacuumActivity.CLEANING:
            cleaning_time, cleaned_area = self._get_cleaning_status(state)
            attrs[ATTR_CLEANING_TIME] = cleaning_time
            attrs[ATTR_CLEANED_AREA] = cleaned_area

        # Error info -- not one left over from a mission that has ended,
        # the error sensor's rule (pointed out by @charchess).
        if (
            self.vacuum is not None and self.vacuum.error_code
            and not error_is_stale(state.get("cleanMissionStatus") or {})
        ):
            # The Classic app's label (4.5.0), as on the error sensor;
            # roombapy's own message only where no table has the code.
            attrs[ATTR_ERROR] = error_label(
                self.vacuum.error_code,
                prime=False,
                sku=state.get("sku"),
                clean_base=capabilities.of_state(state).has_clean_base,
                robot_name=self._config_entry.title,
            ) or self.vacuum.error_message
            attrs[ATTR_ERROR_CODE] = self.vacuum.error_code
            help_url = help_url_for(
                self._config_entry.runtime_data, self.vacuum.error_code, prime=False
            )
            if help_url:
                attrs["help_url"] = help_url

        # THE CARE TASK AN ERROR POINTS TO (4.5.0, H), on both
        # generations: "filter" for a clogged filter, with the signed
        # path of our care guide -- for a notification's link. Only
        # while the robot reports such an error.
        data = loaded_data(self._config_entry)
        tracker = data.maintenance if data is not None else None
        care_task = tracker.care_cause_task() if tracker is not None else None
        if isinstance(care_task, str):
            attrs["care_task"] = care_task
            attrs["care_guide"] = guide_link(
                self.hass, self._config_entry.entry_id, guide_id("check", care_task),
            )

        # Position (models with cap.pose == 1)
        if self._cap_position:
            pos_state = state.get("pose") or {}
            pos_x_raw = (pos_state.get("point") or {}).get("x")
            pos_y_raw = (pos_state.get("point") or {}).get("y")
            theta = pos_state.get("theta")
            if pos_x_raw is not None and pos_y_raw is not None and theta is not None:
                # v2.9.0 — firmware reports cm, not mm. See
                # POSE_POINT_CM_TO_MM in const.py.
                pos_x = pos_x_raw * POSE_POINT_CM_TO_MM
                pos_y = pos_y_raw * POSE_POINT_CM_TO_MM
                # ON THE DOCK, AT THE DOCK (#291, @bebo-creator). The pose
                # is odometry from where the mission left the dock, the
                # origin of the map's frame. Back on the dock it has
                # drifted metres off (3.1 and 4.8 m on his 980), and stays
                # so until the next mission resets it: a card drew the
                # docked robot in another room. On the dock it is at the
                # origin; its heading is left as reported.
                phase = (state.get("cleanMissionStatus") or {}).get("phase")
                if phase in DOCKED_PHASES:
                    pos_x = pos_y = 0.0
                attrs[ATTR_POSITION] = f"({pos_x}, {pos_y}, {theta})"
            else:
                attrs[ATTR_POSITION] = None

        # v1.7.0 — mid-mission attributes consumed by Lovelace card (v1.8).
        # Available on all robots; None for 600-series (no sqft) and when docked.
        mission = state.get("cleanMissionStatus") or {}
        # mission_elapsed_min: use mssnM when available; fall back to wall-clock
        # elapsed same as cleaning_time (lewis firmware reports mssnM=0 mid-mission).
        _mssn_m = mission.get("mssnM")
        if not _mssn_m:
            _start_ts = mission.get("mssnStrtTm")
            if _start_ts and mission.get("phase", "") in CLEANING_PHASES:
                import datetime as _dt
                _now = dt_util.now(_dt.timezone.utc).timestamp()
                if _now > _start_ts:
                    _mssn_m = int((_now - _start_ts) // 60)
        attrs["mission_elapsed_min"] = _mssn_m if _mssn_m else None
        attrs["mission_area_sqft"]   = mission.get("sqft")      # int | None, 600=None

        # v1.9.3 — mission phase intelligence attributes
        # Allows dashboards to distinguish mid-mission recharge from user-pause
        # and to show time-remaining without needing separate sensor entities.
        cycle = mission.get("cycle", "none")
        phase = mission.get("phase", "")
        attrs["mid_mission_recharge"] = (
            phase == "charge" and cycle != "none"
        )
        recharge_m = mission.get("rechrgM", 0)
        attrs["recharge_minutes_remaining"] = recharge_m if recharge_m else None
        expire_m = mission.get("expireM", 0)
        attrs["expire_minutes_remaining"] = expire_m if expire_m else None
        attrs["mission_id"] = mission.get("missionId") or None
        # WHAT THIS MISSION WAS ASKED TO CLEAN (4.3.4): `rooms` or
        # `whole_home` while one runs, None between missions. Without it
        # a whole-home run showed as no planned rooms, which reads as
        # missing data.
        _rt = loaded_data(self._config_entry)
        attrs["mission_scope"] = (
            mission_scope(
                _rt is not None and _rt.map_capability == MapCapability.SMART,
                mission,
                state.get("lastCommand"),
                (_rt.mission_command if _rt is not None else None),
            )
            if cycle not in ("none", "") else None
        )

        # v2.3.0 Step 11 — Live source for planned_room_order / mission_destination
        # during active mission. Two sources tried in order:
        #   1. cleanMissionStatus.cmd.regions — present on some firmware variants
        #      when mission is started via the robot API directly.
        #   2. lastCommand.regions — confirmed present on lewis 22.52.10 when
        #      mission is started via roomba_plus.clean_room (localApp initiator).
        #      cleanMissionStatus.cmd is absent on lewis during active mission.
        # The MissionStore CR4 block below must NOT overwrite these values during
        # an active mission — it only has post-mission timeline data.
        # last_cleaned_rooms and room_coverage are definitionally post-mission.
        if (
            phase in CLEANING_PHASES
            and self._config_entry is not None
            and self._config_entry.runtime_data.has_cloud
            and self._config_entry.runtime_data.cloud_coordinator is not None
        ):
            _live = self._config_entry.runtime_data
            _live_region_map = region_names_across_maps(
                _live.cloud_coordinator
            )
            # Try cleanMissionStatus.cmd.regions first, fall back to lastCommand.regions
            _cmd_regions = (
                (
                    (self.vacuum_state.get("cleanMissionStatus") or {})
                    .get("cmd") or {}
                ).get("regions", [])
            ) or mission_command_regions(
                self.vacuum_state.get("cleanMissionStatus"),
                self.vacuum_state.get("lastCommand"),
                _live.mission_command,
            )
            if _cmd_regions and _live_region_map:
                from .mission_store import MissionStore as _MS
                # A NEW NAME FOR THE NARROWED LIST. `extract_rid()`
                # returns `str | None`, and reassigning the same name
                # after filtering does not tell a type checker that the
                # Nones are gone -- the stronger return type on
                # `region_names_across_maps()` is what surfaced it.
                _rids: list[str] = [
                    rid
                    for rid in (_MS.extract_rid(r) for r in _cmd_regions)
                    if rid
                ]
                if _rids:
                    _names = [_live_region_map.get(rid, rid) for rid in _rids]
                    attrs["planned_room_order"]  = _names
                    attrs["mission_destination"] = _names[-1]

        # v2.2.0 CR4 — timeline-derived mission attributes (SMART + EPHEMERAL).
        # Populated when a merged timeline field exists in the most recent
        # MissionStore record. Overwrites live source values when available.
        if (
            self._config_entry is not None
            and self._config_entry.runtime_data.mission_store is not None
        ):
            _data = self._config_entry.runtime_data
            # BOUND LOCALLY so the check above carries. The condition
            # narrows `self._config_entry.runtime_data.mission_store`,
            # and every read below goes through `_data` -- a different
            # expression as far as mypy is concerned, so the narrowing
            # was lost at four call sites.
            _store = _data.mission_store
            assert _store is not None  # noqa: S101 - narrowed by the condition above

            # Build region_map from coordinator (SMART path)
            region_map: dict[str, str] = {}
            if (
                _data.has_cloud
                and _data.cloud_coordinator is not None
            ):
                region_map = region_names_across_maps(_data.cloud_coordinator)

            # EPHEMERAL fallback (v2.3.0 Step 10 — Q7 gate)
            # When region_map is empty and UmfAligner is aligned, use its rid→name map.
            umf_regions: dict[str, str] | None = None
            if not region_map and _data.umf_aligner and _data.umf_aligner.aligned:
                umf_regions = _data.umf_aligner.rid_to_name()

            # THE DATA NEVER LEFT; THE NAMES DID.
            #
            # Both attributes need a rid->name map, and that comes from
            # the cloud coordinator via `active_pmap_id`. On a robot
            # with more than one map, or while the cloud is between
            # refreshes, the map resolves to nothing and both attributes
            # went to `unknown` -- then came back minutes later.
            #
            # @Thonno reported it twice, the second time to correct
            # himself when the values reappeared. That is the cost of an
            # attribute that looks like data loss: it gets reported as
            # one.
            #
            # The mission store had the rooms throughout. Keeping the
            # last resolved value means the attribute reflects what was
            # cleaned rather than whether a name lookup happened to
            # succeed on this particular update.
            if region_map or umf_regions:
                _rooms = _store.latest_cleaned_rooms(region_map, umf_regions)
                _coverage = _store.latest_room_coverage(region_map, umf_regions)
                _rooms_source = _store.latest_rooms_source() if _rooms is not None else None
                if _rooms:
                    self._last_resolved_rooms = _rooms
                    self._last_resolved_coverage = _coverage
                    self._last_resolved_rooms_source = _rooms_source
                # RE-RENDERED WHEN A MISSION IS RECORDED (4.2.15). This
                # is computed while HA writes the entity's state, and
                # until 4.2.15 nothing triggered a write when the mission
                # record was stored -- the attribute lagged until the
                # robot's next message (@ScenicSystemsLLC, twice). The
                # record path and the cloud merge now both send
                # `mission_store_changed_signal`, which every entity of
                # the robot answers with a state write.
                attrs["last_cleaned_rooms"] = _rooms
                # `requested` (4.5.0): the rooms it was sent to, nothing
                # observed them. MissionStore.latest_rooms_source().
                attrs["last_cleaned_rooms_source"] = _rooms_source
                attrs["room_coverage"]      = _coverage
            elif (
                self._last_resolved_rooms
                and phase not in CLEANING_PHASES
            ):
                # NOT WHILE A MISSION IS RUNNING.
                #
                # This is a sticky cache: it re-serves the last list that
                # resolved, so a momentary lookup failure does not blank
                # the attribute. Between missions that is right.
                #
                # DURING one it is a false claim. A whole-house start
                # carries no region list at all, so nothing resolves,
                # and the attribute went on reporting the rooms of an
                # EARLIER mission while the robot was working. On
                # @ScenicSystemsLLC's bare `vacuum.start` it showed
                # `["Guest Bathroom"]` -- a real room, from the day
                # before, that nobody saw him enter on that run.
                #
                # He flagged it as probably stale rather than claiming
                # it as a room visit, which is the only reason it did
                # not become evidence for something else.
                attrs["last_cleaned_rooms"] = self._last_resolved_rooms
                attrs["last_cleaned_rooms_source"] = self._last_resolved_rooms_source
                attrs["room_coverage"]      = self._last_resolved_coverage
                # planned_room_order and mission_destination: only update from
                # MissionStore when not in an active cleaning phase. During a
                # mission the live source (lastCommand/cmd.regions) is authoritative;
                # MissionStore only has the previous mission's timeline at this point
                # and would overwrite the live values with stale data.
                if phase not in CLEANING_PHASES:
                    attrs["planned_room_order"]  = _store.latest_planned_order(region_map, umf_regions)
                    attrs["mission_destination"] = _store.latest_mission_destination(region_map, umf_regions)

        # NEW (V4/Prime). Informational room/mission-progress attributes
        # from the confirmed mission/timeline/report channel -- see
        # activity's own docstring and PrimeCoordinator's module
        # docstring for the full evidence trail. Deliberately does NOT
        # attempt battery level or a docked boolean (RobotStatusV2
        # remains unconfirmed) -- only what this specific channel
        # actually confirms. Reuses the SAME "mission_id" key the
        # classic path above already populates (from a different
        # source) rather than inventing a parallel name, since it's the
        # same real-world concept either way.
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            coordinator = (
                self._config_entry.runtime_data.prime_coordinator
                if self._config_entry is not None else None
            )
            report = coordinator.data if coordinator is not None else None
            if report is not None:
                attrs["mission_id"] = report.mission_id
                if report.event:
                    current = report.event[0]
                    attrs["mission_event_type"] = current.event_type
                    room = current.room or current.travel
                    if room is not None:
                        attrs["current_room_id"] = room.region_id
                    if current.room is not None:
                        attrs["current_room_area"] = current.room.area
                        attrs["current_room_pass_count"] = current.room.pass_count


        # SAVED FAVOURITES, id and name.
        #
        # PRIME ONLY HERE, AND THAT IS A GAP RATHER THAN A FACT. The
        # comment that stood here said "Classic has no equivalent
        # concept". It has: the cloud coordinator fetches them from
        # `/user/favorites`, `async_run_classic_favorite()` runs them,
        # and they already appear as buttons -- @ScenicSystemsLLC's
        # Braava reports eight.
        #
        # What is missing is this attribute reading them. So on Classic
        # the buttons work and the automations that iterate, the
        # templates that list, and the map card menu below get nothing.
        #
        # BOTH GENERATIONS NOW. Prime keeps its own list; Classic reads
        # the cloud coordinator's, filtered to this robot -- the same
        # source and the same per-robot filter the Classic favourite
        # buttons already use, reshaped to `{id, name}` so a template
        # written against one generation works on the other.
        #
        # Costs no entity, and covers what buttons cannot: automations
        # that iterate, templates that list, and the
        # xiaomi-vacuum-map-card menu, which reads attributes.
        #
        # The ID is here on purpose. An automation written against it
        # survives a rename in the iRobot app; one written against the
        # name does not -- and a name is all a button or a select could
        # offer.
        # `_config_entry` DEFAULTS TO None IN THIS CONSTRUCTOR, so it is
        # genuinely optional rather than an invariant mypy cannot see.
        # An entity built without one has no favourites to report.
        favorites = (
            self._config_entry.runtime_data.prime_favorites
            or self._classic_favorites_attribute()
            if self._config_entry is not None
            else None
        )
        if favorites:
            attrs["favorites"] = favorites

        # WHAT THE DOCK IS DOING, alongside the vacuum's own state.
        #
        # Requested by @DaRealGuGu: a robot having its pad washed shows
        # as "docked", which is true and unhelpful -- the dock is busy
        # and he wants to see that on the main entity.
        #
        # AN ATTRIBUTE, NOT A STATE. Home Assistant's VacuumActivity has
        # exactly six members -- cleaning, docked, idle, paused,
        # returning, error -- and a vacuum entity reporting anything
        # else is broken, not extended. So "pad washing" cannot be a
        # state no matter how much it deserves to be one.
        #
        # As an attribute it drives a template sensor, a card's
        # secondary line, or an automation condition, which is what he
        # actually wants it for.
        dock_activity = self._prime_dock_activity()
        if dock_activity is not None:
            attrs["dock_activity"] = dock_activity

        # WHAT THE ROBOT IS DOING, when a mission is running.
        #
        # `cycle` stays "clean" for a whole vacuum-then-mop job, so this
        # is the only way to tell the two halves apart. Same reasoning
        # as dock_activity above: an attribute, because VacuumActivity
        # has six members and none of them is "mopping".
        cleaning_mode = self._prime_cleaning_mode()
        if cleaning_mode is not None:
            attrs["cleaning_mode"] = cleaning_mode
        # WHETHER SMART SCRUB IS THERE TO OFFER (4.9.0, Card I23): None
        # while the robot has not said.
        if self._config_entry is not None:
            attrs["smart_scrub_supported"] = capabilities.smart_scrub(self._config_entry)
            # HOW MANY PAD WETNESS LEVELS A RUN TAKES (4.9, Card I32), on
            # Prime: 0 no choice, None while the robot has not said.
            # Classic keeps what it had.
            if self._config_entry.runtime_data.connection_type is ConnectionType.CLOUD_ONLY:
                attrs["pad_wetness_levels"] = capabilities.pad_wetness_levels(self._config_entry)
            # A START THAT WAITS (4.9, Card I34): for the battery
            # (`min_battery`) or for the blocking sensors; None otherwise,
            # and after a restart, as the start is gone then. The event
            # alone could not say that a start had gone ahead.
            attrs["waiting_start"] = waiting_start(self._config_entry)
        return attrs

    def _get_cleaning_status(
        self, state: dict[str, Any]
    ) -> tuple[int, int]:
        """Return (cleaning_time_minutes, cleaned_area) for the current mission."""
        mission = state.get("cleanMissionStatus") or {}
        if not mission:
            return 0, 0

        cleaning_time: int = mission.get("mssnM", 0)
        if not cleaning_time:
            start_ts = mission.get("mssnStrtTm")
            if start_ts:
                now = dt_util.now(datetime.timezone.utc).timestamp()
                if now > start_ts:
                    cleaning_time = int((now - start_ts) // 60)

        cleaned_area: int = mission.get("sqft", 0)
        if cleaned_area and self.hass.config.units is METRIC_SYSTEM:
            cleaned_area = round(cleaned_area * SQFT_TO_M2)

        return cleaning_time, cleaned_area

    # ── Commands ──────────────────────────────────────────────────────────

    async def async_start(self) -> None:
        """Start or resume cleaning.

        Both generations send `resume` to a paused robot. On Prime a
        `start` would end the paused mission and begin a new one (#379);
        `paused_mission()` says when there is one.
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            paused = paused_mission(self._config_entry)
            if paused is not None:
                # A fault that rules out the paused mission's own mode
                # rules out carrying it on; the mode picked for the next
                # start has no say here.
                raise_if_prime_start_blocked(
                    loaded_data(self._config_entry),
                    [paused.get("operatingMode")],
                    robot_name=getattr(self._config_entry, "title", None),
                )
                await self._async_send_verb("resume")
                return
            mode = self._start_mode()
            raise_if_prime_start_blocked(
                loaded_data(self._config_entry), [mode],
                robot_name=getattr(self._config_entry, "title", None),
            )
            # THE SAME WATCH AS ON CLASSIC (4.6.0): Prime reports the
            # mission state in its cloud shadow, and a start the broker
            # confirmed can still never reach the robot (Combo 105, 4.5.3).
            before = _mission_snapshot(self._config_entry)
            await self._async_send_start(mode)
            if before is not None and not _in_open_cycle(before):
                watch_for_swallowed_command(
                    self.hass, self._config_entry, "start", before,
                    lambda: self._async_send_start(mode),
                )
            return
        if self.activity == VacuumActivity.PAUSED:
            await self.vacuum.send_command("resume")
            return
        # THE SAME WATCH AS A ROOM CLEAN (4.5.2), from a closed cycle
        # only: a start into an open mission resumes it, and whether
        # the robot took that cannot be told from the state.
        before = _mission_snapshot(self._config_entry)
        mode = self._start_mode()
        await self._async_send_start(mode)
        if before is not None and not _in_open_cycle(before):
            watch_for_swallowed_command(
                self.hass, self._config_entry, "start", before,
                lambda: self._async_send_start(mode),
            )

    async def _async_send_start(self, mode: int | None) -> None:
        """Send a whole-home start in `mode`, the way each generation's app
        does; once from `async_start`, and once more from the command
        watch if the robot ignored it (4.6.0)."""
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            if mode is not None:
                idle = self._prime_cycle_is_idle()
                if idle and await self._prime_start_whole_home(mode):
                    return
                # SAY WHY THE MODE STAYED BEHIND (4.4.3): a bare start in
                # a mopping mode looks exactly like the bug it replaced.
                # A robot that only vacuums has no mode, only a level.
                _LOGGER.info(
                    "Roomba+: started without the %s: %s",
                    "suction level picked" if not _can_mop(self._robot_o_mode())
                    else f"cleaning mode ({mode})",
                    "a mission is open" if not idle
                    else "the rooms of the robot's map are not known",
                )
            await _send_confirmed(self._prime_robot, "start")
            return
        if mode is None:
            await self.vacuum.send_command("start")
            return
        # THE CLASSIC APP'S WHOLE-HOME START (7.18.0, APK_MODUS_RECHERCHE
        # F5): the mode in `params` at the top, no map, no rooms.
        payload = classic_mode_start(mode)
        await self.vacuum.send_command("start", payload)
        record_command(self._config_entry, "start (mode)", payload)

    def _robot_o_mode(self) -> object:
        """`cap.oMode`: Classic in its state, Prime in a shadow (as the
        cleaning-mode select reads it)."""
        state = self.vacuum_state if self._connection_type is not ConnectionType.CLOUD_ONLY else None
        if isinstance(state, dict):
            caps = state.get("cap")
            if isinstance(caps, dict) and caps.get("oMode") is not None:
                return caps["oMode"]
        data = loaded_data(self._config_entry)
        coordinator = data.prime_status_coordinator if data is not None else None
        shadows = coordinator.data if coordinator is not None else None
        if isinstance(shadows, dict):
            for body in shadows.values():
                block = body.get("cap") if isinstance(body, dict) else None
                if isinstance(block, dict) and block.get("oMode") is not None:
                    return block["oMode"]
        return None

    def _start_mode(self) -> int | None:
        """The cleaning mode a plain start carries, or None for a bare
        start (4.4.2, #214).

        @homux-tech set his Combo 505 to mopping, pressed Start, and it
        vacuumed: the selector went only with room and zone commands.
        Both iRobot apps send the mode with a whole-home start
        (APK_MODUS_RECHERCHE).

        ONLY FOR A ROBOT THAT CAN MOP, by its own `cap.oMode` (4 or 256).
        A vacuum's selector has nothing to choose, and an unknown
        capability keeps the start as it always was.

        Classic: only 2, 4 and 6 -- the Classic app knows no 512.
        """
        o_mode = self._robot_o_mode()
        if not isinstance(o_mode, int) or isinstance(o_mode, bool):
            return None
        if not o_mode & (4 | 256):
            # A ROBOT THAT ONLY VACUUMS, WITH A SUCTION LEVEL PICKED IN
            # HOME ASSISTANT (4.8-13): the level goes with a region
            # start, so the whole home is started in vacuum. Without a
            # pick -- the last start's level is shown, not sent -- the
            # bare start as always (review before 4.8.0, F1).
            if (
                self._connection_type is ConnectionType.CLOUD_ONLY
                and prime_suction_pick_level(self._config_entry) is not None
            ):
                return CLEANING_MODES_PRIME["vacuum"]
            return None
        mode = _selected_cleaning_mode(self._config_entry)
        if mode is None:
            return None
        if self._connection_type is not ConnectionType.CLOUD_ONLY and mode not in (2, 4, 6):
            return None
        return mode

    async def _prime_start_whole_home(self, mode: int) -> bool:
        """The whole home in `mode`, as the Prime app sends it: every room
        of the map, each with the mode (4.4.2). False where the rooms are
        not known -- the caller then sends the bare start."""
        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if not isinstance(backend, PrimeRoomCleaning):
            return False
        rooms = await backend.whole_home_room_ids()
        if not rooms:
            return False
        # EVERY ROOM, NOT THE FIRST (@tar-gezed). The list is per room
        # and positional: a one-element list set the mode on the first
        # room and left the others to the robot, which mopped one room
        # of a "vacuum and mop" start and vacuumed the rest.
        await backend.clean_rooms(rooms, ordered=False, operating_mode=[mode] * len(rooms))
        return True

    def _prime_cycle_is_idle(self) -> bool:
        """True when the robot reports no active cleaning cycle.

        Used to corroborate a "returning" reading. Returns False when
        the status shadow is unavailable -- unknown must not be read as
        idle, or a genuine trip back to the dock would be reported as
        docked.
        """
        coordinator = (
            self._config_entry.runtime_data.prime_status_coordinator
            if self._config_entry is not None else None
        )
        if coordinator is None or not coordinator.data:
            return False
        current_state = coordinator.data.get("ro-currentstate") or {}
        mission_status = current_state.get("cleanMissionStatus") or {}
        if "cycle" not in mission_status:
            return False
        return (mission_status.get("cycle") or "none") == "none"

    #: Dock sub-states that mean "an operation is running right now",
    #: from the iRobot app's own res/raw availability spec
    #: (spec_buttons_cleaning_status_dock_operations). While a mission is
    #: under way AND one of these is set, the app offers NO robot
    #: controls at all -- an empty button list, not a greyed-out one.
    #:
    #: 302 evacuating · 403 refilling · 602 pad washing · 702 pad drying
    #:
    #: evac and fluid replenishment share `dock.state` in this project's
    #: model; pad wash and pad dry have fields of their own.
    _DOCK_BUSY_STATES: Final[frozenset[int]] = frozenset({302, 403})
    _DOCK_BUSY_PAD_WASH: Final[int] = 602
    _DOCK_BUSY_PAD_DRY: Final[int] = 702

    #: Verbs the dock guard applies to. `find` is deliberately absent:
    #: the app's spec covers mission controls, and refusing to help
    #: someone locate their robot has no upside.
    _DOCK_GUARDED_VERBS: Final[frozenset[str]] = frozenset(
        {"start", "stop", "pause", "resume", "dock"}
    )

    def _dock_operation_in_progress(self) -> str | None:
        """The dock operation currently running, or None.

        PRIME ONLY. These rules come from the Prime app's own spec, and
        the Classic app was not checked -- a Classic robot keeps every
        control it has today rather than inheriting a rule from evidence
        that does not cover it.

        Returns the name so the refusal can say WHICH operation is in
        the way. "Try again later" without a reason is the kind of
        message this project has already had to correct once, when eight
        unrelated readiness states were all reported as a map update.
        """
        if self._connection_type is not ConnectionType.CLOUD_ONLY:
            return None
        # getattr, not attribute access. `_config_entry` is optional on
        # this class -- the constructor says so -- and some tests build
        # the entity without running __init__ at all, so the attribute is
        # ABSENT rather than None. Reaching through it unguarded turns a
        # missing fixture into an AttributeError inside a command path,
        # which is the wrong place to discover it.
        entry = self._config_entry
        if entry is None:
            return None
        coordinator = entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("ro-currentstate")
        if raw is None:
            return None
        from roombapy_prime.models import CurrentStateShadow  # noqa: PLC0415

        state = CurrentStateShadow.from_json(raw)
        mission = getattr(state, "clean_mission_status", None)
        if getattr(mission, "cycle", None) not in ("clean", "spot"):
            return None
        dock = getattr(state, "dock", None)
        if dock is None:
            return None

        def _value(attr: str) -> int | None:
            raw_value = getattr(dock, attr, None)
            raw_value = getattr(raw_value, "value", raw_value)
            return raw_value if isinstance(raw_value, int) else None

        if _value("state") in self._DOCK_BUSY_STATES:
            return "emptying the bin or refilling the tank"
        if _value("pw_state") == self._DOCK_BUSY_PAD_WASH:
            return "washing the mop pad"
        if _value("pd_state") == self._DOCK_BUSY_PAD_DRY:
            return "drying the mop pad"
        return None

    async def _async_send_verb(self, verb: str) -> None:
        """Sends one simple command verb over whichever transport this
        robot uses.

        EXTRACTED (this session). Four methods -- start, stop, pause and
        locate -- each carried their own identical copy of this branch:

            if CLOUD_ONLY:
                await _send_confirmed(self._prime_robot, verb)
                return
            await self.hass.async_add_executor_job(self.vacuum.send_command, verb)

        Four copies of one decision is four chances to update three of
        them. That is not hypothetical here: a fix belonging in one of
        these branches has already been put in the wrong one once.

        THE DOCK GUARD LIVES HERE for the same reason. While the dock is
        emptying, refilling, washing or drying mid-mission, the iRobot
        app offers no robot controls at all -- and a command sent then is
        one the robot will not act on.

        NOTE ON WHY THIS IS NOT A SUBCLASS. An earlier architecture note
        proposed an IRobotVacuumPrime subclass for exactly this problem.
        That was wrong, and the reason is worth recording so nobody
        tries it again: the entity class is chosen by DEVICE CAPABILITY
        (BraavaJet / RoombaVacuumCarpetBoost / RoombaVacuum), and
        connection type is orthogonal to that. A Prime robot can be any
        of the three, so subclassing would need BraavaJetPrime,
        RoombaVacuumCarpetBoostPrime and so on -- a combinatorial
        explosion to remove one if-statement.

        Only the four uniform verbs go through here. return_to_base and
        send_command keep their own branches because their two paths
        genuinely differ in behaviour, not just in transport."""
        busy = (
            self._dock_operation_in_progress()
            if verb in self._DOCK_GUARDED_VERBS
            else None
        )
        if busy is not None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="dock_operation_in_progress",
                translation_placeholders={"operation": busy},
            )

        if self._connection_type is ConnectionType.CLOUD_ONLY:
            await _send_confirmed(self._prime_robot, verb)
            note_verb(self._config_entry, verb)
            return
        await self.vacuum.send_command(verb)

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop the vacuum cleaner."""
        await self._async_send_verb("stop")

    async def async_pause(self) -> None:
        """Pause the cleaning cycle."""
        await self._async_send_verb("pause")

    #: Prime's own three, in the robot's wire values. The names match
    #: the iRobot app rather than Home Assistant's eco/performance
    #: vocabulary, because a user reading the card should see what the
    #: app taught them.
    #: The suction levels by name, as the suction select keys them; level
    #: 1 ("low") since 4.9. A robot offers 1 up to its `cap.suctionLvl`.
    PRIME_SUCTION: dict[str, int] = {name: level for level, name in PRIME_SUCTION_LEVELS.items()}

    def _prime_suction(self) -> dict[str, int]:
        """The robot's levels by name: all four while it has not said,
        none when it has one or none (independent review 8.12., finding
        2: a robot with one level was offered four)."""
        levels = (
            suction_levels(self._config_entry)
            if self._config_entry is not None else PRIME_SUCTION_LEVELS
        )
        return {name: level for level, name in levels.items()}

    @property
    def fan_speed_list(self) -> list[str]:
        if self._prime_robot is None:
            return list(FAN_SPEEDS)
        base = list(self._prime_suction())
        current = self.fan_speed
        return [*base, current] if current is not None and current not in base else base

    @property
    def fan_speed(self) -> str | None:
        """The suction level as the suction select shows it (4.8-13):
        the pick since the robot's last start, which the next start
        carries, else that start's level. None while neither is known.

        A LEVEL WITHOUT A NAME AS ITS NUMBER (4.9.0, F9), as the select
        shows it. Level 1, which the app sends in some starts, is `low`
        since 4.9.0b2; a level above 4 would show as its number.
        """
        if self._prime_robot is None or self._config_entry is None:
            return None
        level = prime_suction_choice(self._config_entry)
        if level is None:
            return None
        for name, value in self.PRIME_SUCTION.items():
            if level == value:
                return name
        return str(level)

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Picks the suction level the next start carries, as the
        suction select does: the two cannot disagree.

        NOT WRITTEN TO THE ROBOT (4.8-13, #279). This wrote
        `rw-settings.suctionLevel`, which the iRobot app never writes,
        and a lowered level came back one step higher.
        """
        if self._prime_robot is None:
            return
        value = self._prime_suction().get(fan_speed)
        if value is None and fan_speed.isdigit() and fan_speed == self.fan_speed:
            value = int(fan_speed)
        if value is None:
            raise ServiceValidationError(
                f"{fan_speed} is not one of this robot's suction levels", translation_domain=DOMAIN, translation_key="not_a_suction_level", translation_placeholders={"fan_speed": str(fan_speed)}
            )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "roomba_plus: fan speed: suction level %d (%s) picked for the next start, was %s",
                value, fan_speed, self.fan_speed,
            )
        set_prime_suction_pick(self.hass, self._config_entry, value)
        self.async_write_ha_state()

    def _log_clean_area_absent(self) -> None:
        """Explains a withheld CLEAN_AREA, at most once per entity.

        WARNING RATHER THAN DEBUG, because the person who needs it does
        not know to turn debug logging on -- they are looking at a
        service picker that will not offer their robot. Once, because
        `supported_features` is read on every state write.
        """
        if self._clean_area_explained:
            return
        self._clean_area_explained = True

        reason = self.clean_area_offer().reason
        if reason in (None, "home_assistant_too_old", "braava"):
            return  # nothing to explain, or withheld by design

        # ONLY A ROBOT THAT COULD CLEAN ROOMS IS WARNED ABOUT (4.2.15).
        # A 900-series or 600-series robot keeps no map between missions
        # and cannot be sent to a room at all. The warning told the owner
        # of a 980 at every start that credentials or smart zones would
        # make rooms available; neither can.
        if reason == "no_persistent_map":
            _LOGGER.debug(
                "roomba_plus: room cleaning is not offered for %s: the robot "
                "keeps no persistent map, so it cannot clean single rooms",
                self._blid,
            )
            return

        _LOGGER.warning(
            "roomba_plus: room cleaning (vacuum.clean_area) is not offered for "
            "%s because this integration has no room list for it. On a locally "
            "connected robot that list comes from your iRobot account -- adding "
            "those credentials, or defining smart zones, makes the rooms "
            "available. Nothing is wrong with the robot.",
            self._blid,
        )

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Return the vacuum to its dock.

        When cleaning: pauses and waits up to 10 s for confirmation before
        sending dock. If the pause is not confirmed in time, sends stop first
        so the robot is in a defined state before the dock command.
        When already docked or idle: sends dock directly.

        NOT A NO-OP ON THE ROBOT, which this said for a long time. A
        `dock` command reaching a docked robot is accepted and starts a
        BIN EVACUATION -- @AlakazipLabs sent exactly one, to a robot at
        100% on its dock with nothing before or after it, and captured
        22 seconds of evac cycle and dock handshake on the wire.

        So the same verb means two things: a recall when the robot is
        away, an empty-the-bin when it is home. Home Assistant offers
        `vacuum.return_to_base` with no notion of that, and a user
        pressing it twice gets a second evacuation.

        Left as it is deliberately. Suppressing the send would mean this
        integration deciding the robot is docked, and `activity` is not
        reliable enough for that on either generation -- a wrong guess
        would swallow a recall, which is worse than an unwanted
        evacuation. Documented rather than guarded, and the entity
        description says so too.

        NEW (V4/Prime): sends "dock" directly, skipping the pause-then-
        wait dance above entirely: a Prime robot takes "dock" while it
        cleans.
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            # THROUGH _async_send_verb, not around it. "dock" is listed
            # in _DOCK_GUARDED_VERBS, but this branch called
            # send_simple_command() directly and skipped the guard
            # entirely -- so Return to base was the one control that
            # still fired while the dock was mid-cycle, which is exactly
            # the case the guard exists for.
            #
            # The Classic branch below keeps its own pause-then-wait
            # dance and needs no guard: those rules come from the Prime
            # app's spec and Classic was never checked against them.
            await self._async_send_verb("dock")
            return
        if self.activity == VacuumActivity.CLEANING:
            await self.async_pause()
            for _ in range(10):
                # RE-READ, because `async_pause()` is what changes it.
                # mypy narrows `self.activity` from the check above and
                # then reports this comparison as impossible -- it
                # cannot know the await in between moved the robot.
                current: VacuumActivity = self.activity
                if current == VacuumActivity.PAUSED:
                    break
                await asyncio.sleep(1)
            else:
                # Pause not confirmed — stop first for a clean state transition
                await self.vacuum.send_command("stop")
                await asyncio.sleep(1)
        await self.vacuum.send_command("dock")

    async def async_locate(self, **kwargs: Any) -> None:
        """Play a sound to locate the robot.

        RESOLVED (jayjay, real device test): send_simple_command("find")
        is CONFIRMED WORKING -- a genuine, audible chime with no robot
        movement. This is the third mechanism tried for this feature;
        the two earlier ones below were both tried live and confirmed
        NOT working, kept here as historical record, not active code.

        FIRST HYPOTHESIS -- DISPROVEN (chairstacker, v4.0.0a0 field
        test): poll_echo_value(), a dedicated REST endpoint for this
        exact feature (CONFIRMED from base_roomba_config.json + native
        SetRoombaEchoAwsIotSerializer analysis) -- did not actually
        make the robot chime, even though the equivalent action works
        fine from the real app.

        SECOND HYPOTHESIS -- ALSO DISPROVEN (chairstacker, real device
        test): the app's own command config names this feature's
        underlying command "SetEchoCommand" -- a shadow WRITE, not a
        REST POST, so roombapy-prime's
        PrimeRobot.trigger_echo_via_shadow() was tried as an
        alternative -- writing to the "echo" field of the named
        "rw-constatus" shadow. The write itself succeeded (a genuine,
        accepted shadow update/delta came back), but the robot did NOT
        chime. Not wired in here -- it doesn't work either.

        THIRD, CONFIRMED-WORKING MECHANISM: send_simple_command("find")
        -- the exact same cmd-topic transport already confirmed for
        start/pause/stop/resume/dock, just a different verb. See
        roombapy-prime's own send_simple_command() docstring for the
        full evidence trail (native analysis tracing the real app's
        own locate button through MissionUIServiceCommand.
        FindLocateRobotRunAction to this exact CommandType.FIND value).
        """
        await self._async_send_verb("find")

    async def async_send_command(
        self,
        command: str,
        params: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a raw command to the vacuum.

        Supports region cleaning via extended params:
            command="start", params={"regions": [...], "pmap_id": "..."}

        NEW (V4/Prime): not supported yet for CLOUD_ONLY entries -- raises
        a clear ServiceValidationError rather than crashing on
        self.vacuum being None. Region-aware commands specifically are
        explicitly out of v4.0.0a0's scope (send_simple_command() has
        no known way to specify regions/zones at all -- see its
        docstring in roombapy-prime), and even a plain passthrough
        command has no confirmed-safe generic path the way
        send_simple_command()'s narrow, tested verb set does.
        """
        if command == "skip":
            # SKIP THE CURRENT ROOM (4.3.4, #178; as the iRobot app sends
            # it since 4.3.7), on both generations, and recorded.
            await self._async_send_skip(params if isinstance(params, dict) else None)
            return
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            raise ServiceValidationError(
                "send_command is not yet supported for V4/Prime robots -- "
                "use the standard vacuum actions (start/pause/stop/"
                "return_to_base/locate) instead.", translation_domain=DOMAIN, translation_key="send_command_prime_unsupported"
            )
        _LOGGER.debug("send_command %s params=%s", command, params)

        if command == "start" and isinstance(params, dict) and "regions" in params:
            region_cmd = self._build_region_command(params)
            await async_send_watched(
                self.hass, self._config_entry, "send_command",
                lambda: self.vacuum.send_command("start", region_cmd),
            )
            record_command(self._config_entry, "start (send_command)", region_cmd)
        elif command == "start":
            # A plain start by hand is a start too (4.6.0): watched.
            await async_send_watched(
                self.hass, self._config_entry, "send_command",
                lambda: self.vacuum.send_command(command, params or {}),
            )
            record_command(self._config_entry, f"{command} (send_command)", params or None)
        else:
            await self.vacuum.send_command(command, params or {})
            # IN THE SENT COMMANDS TOO (4.3.4). A command sent by hand
            # left no trace in the diagnostics, so a test of one could
            # not show what went out.
            record_command(self._config_entry, f"{command} (send_command)", params or None)

    def _skip_snapshot(self) -> dict[str, Any]:
        """The mission as a skip finds it: state, plan position, last command.

        Counts and positions in the plan, no room names and no coordinates.
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            data = loaded_data(self._config_entry)
            coordinator = data.prime_status_coordinator if data is not None else None
            current = (((coordinator.data if coordinator is not None else None) or {}).get("ro-currentstate")) or {}
            status = current.get("cleanMissionStatus") or {}
            last: dict[str, Any] = {}
        else:
            status = self.vacuum_state.get("cleanMissionStatus") or {}
            last = self.vacuum_state.get("lastCommand") or {}
        data = loaded_data(self._config_entry)
        mts = data.mission_timer_store if data is not None else None
        planned = mts.planned_rooms if mts is not None else None
        return {
            **{k: status.get(k) for k in ("cycle", "phase", "nMssn", "error", "notReady", "initiator")},
            "room_index": (mts.current_room_idx if mts is not None else None),
            "rooms_planned": len(planned) if isinstance(planned, list) else None,
            "last_command": {k: last.get(k) for k in ("command", "initiator", "time")},
        }

    async def _async_send_skip(self, params: dict[str, Any] | None = None) -> None:
        """Skip the current room, and keep the mission's state now, 20 s
        and a minute later.

        CLASSIC SENDS A MISSION COMMAND, NOT A BARE VERB (4.3.7). Until
        4.3.6 this sent `{"command": "skip"}` and an S9+ recorded it and
        cleaned on. The iRobot app (7.18.0, claude/APK_SKIP_RECHERCHE.md)
        sends the mission's map and the room to skip, and only offers it
        while the robot cleans a room it knows -- see
        `_classic_skip_command()`. Where the room is the last one, the
        app sends the robot home instead, and so does this.

        Prime keeps the bare verb, as its app sends it.

        The record (diagnostics: field_evidence.skip_attempts) is what
        the test in #178 reads.
        """
        record: dict[str, Any] = {
            "at": dt_util.utcnow().isoformat(timespec="seconds"),
            "generation": (
                "prime" if self._connection_type is ConnectionType.CLOUD_ONLY
                else "classic"
            ),
            "before": self._skip_snapshot(),
            "sent": "skip",
            "after_20s": None,
            "after_60s": None,
        }
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            if self._prime_robot is None:
                raise ServiceValidationError(
                    "send_command is not yet supported for V4/Prime robots -- "
                    "use the standard vacuum actions (start/pause/stop/"
                    "return_to_base/locate) instead.", translation_domain=DOMAIN,
                    translation_key="send_command_prime_unsupported",
                )
            # `localApp`, as every other command Roomba+ sends; the Prime
            # app says `rmtApp`, and nothing so far tells the two apart.
            record["accepted_by_broker"] = await self._prime_robot.send_simple_command("skip")
            record_command(self._config_entry, "skip (send_command)", None)
        else:
            verb, payload, how = self._classic_skip_command(params)
            record["sent"] = verb
            record["room"] = how
            if verb == "dock":
                # HOME THE WAY RETURN TO BASE GOES (4.4.1, @Thonno's i7+):
                # pause, then dock. A bare `dock` while it cleans is not
                # taken -- 20 s and a minute later his robot was still in
                # `run`, cleaning the room it had been told to skip.
                record["paused_first"] = True
                await self.async_return_to_base()
                # SKIPPED ALL THE SAME (4.4.2): @Thonno's last room, sent
                # home this way, ended on status 5 with floor done, and
                # room history counted it as cleaned.
                self._track_skip(how)
            else:
                await self.vacuum.send_command(verb, payload)
                self._track_skip(how)
            record_command(self._config_entry, f"{verb} (skip)", payload or None)
        data = loaded_data(self._config_entry)
        log = data.skip_attempts if data is not None else None
        if log is not None:
            log.append(record)
        _LOGGER.info(
            "Roomba+: skip sent (phase %s); what the robot does is recorded "
            "in the diagnostics under field_evidence.skip_attempts",
            record["before"].get("phase"),
        )

        # 20 S: THE APP'S OWN LIMIT for the room to change before it stops
        # showing "skipping"; a minute for what the robot settles on.
        @callback
        def _after_20s(_now: Any) -> None:
            record["after_20s"] = self._skip_snapshot()

        @callback
        def _after_60s(_now: Any) -> None:
            record["after_60s"] = self._skip_snapshot()

        self._config_entry.async_on_unload(async_call_later(self.hass, 20, _after_20s))
        self._config_entry.async_on_unload(async_call_later(self.hass, 60, _after_60s))

    def _track_skip(self, how: dict[str, Any]) -> None:
        """Room tracking after a skip, in two steps (4.4.1, @Thonno).

        1. AT ONCE: the skipped room is done -- the end of the mission
           no longer waits for it and the remaining time leaves it out.
        2. WHERE THE ROBOT IS needs evidence. A position confirming a room
           moves the display itself (position_room). Where none has
           moved it after SKIP_SETTLE_SEC -- the time the iRobot app
           shows "skipping" -- it moves to the next planned room, unless
           the latest position still lies in the skipped one: then the
           robot did not take the skip, and the display stays.

        His i7+ took the skip and drove on; room tracking stayed on the
        skipped room for the rest of the run, because no position found a
        room and a skip moved nothing.
        """
        data = loaded_data(self._config_entry)
        mts = data.mission_timer_store if data is not None else None
        idx = how.get("index")
        if (
            not isinstance(mts, MissionTimerStore)
            or not isinstance(idx, int)
            or len(mts.planned_rooms) != how.get("of")
        ):
            return
        entry_id = self._config_entry.entry_id
        mission = mts.mission_id
        skipped = mts.planned_rooms[idx]
        if how.get("shown") and idx != mts.current_room_idx:
            mts.assume_in_room(idx, self.hass, entry_id)
        was_current = idx == mts.current_room_idx
        mts.mark_skipped(idx, self.hass, entry_id, rid=how.get("rid"))
        if not was_current:
            return

        @callback
        def _move_on(_now: Any) -> None:
            if mts.mission_id != mission or mts.current_room_idx != idx:
                return  # another mission, or a position moved it
            tracker = data.position_room if data is not None else None
            if isinstance(tracker, PositionRoomTracker) and tracker.still_in(skipped):
                return  # the robot is where it was: the skip was not taken
            nxt = mts.next_unvisited_after(idx)
            if nxt is not None and mts.move_to_room(nxt, self.hass, entry_id):
                self.async_write_ha_state()

        self._config_entry.async_on_unload(
            async_call_later(self.hass, SKIP_SETTLE_SEC, _move_on)
        )

    def _classic_skip_command(
        self, params: dict[str, Any] | None
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """`(verb, payload, how the room was found)` for a Classic skip.

        AS THE IROBOT APP DOES IT (7.18.0, `getSkipRefuseReason` and the
        skip command builder), with Roomba+'s own room tracking where the
        app has the cloud's live timeline:

        - only a robot that offers it (`cap.mc` 2 or 3), while it cleans
          or drives between the rooms of a room mission (phase `run`);
        - the map of the mission's own start command (`pmap_id`,
          `user_pmapv_id`), the one room to skip with its type, unordered,
          and `reschedule: false`;
        - the room is the one room tracking is in, or the one named in
          `params: {room: ...}` (a name or an id of the mission's rooms);
        - the mission's last room is not skipped: the robot is sent home,
          as the Prime app does, since nothing is left to clean.

        Refused with the reason otherwise -- the app does not offer skip
        then, and a skip without its room was recorded and ignored.
        """
        state = self.vacuum_state
        cap = state.get("cap")
        if not isinstance(cap, dict) or cap.get("mc") not in (2, 3):
            raise ServiceValidationError(
                "This robot does not offer skipping a room.",
                translation_domain=DOMAIN, translation_key="skip_not_supported",
            )
        status = state.get("cleanMissionStatus") or {}
        if status.get("phase") != "run":
            raise ServiceValidationError(
                "A room can only be skipped while the robot cleans.",
                translation_domain=DOMAIN, translation_key="skip_not_cleaning",
                translation_placeholders={"phase": str(status.get("phase") or "-")},
            )
        data = loaded_data(self._config_entry)
        held = data.mission_command if data is not None else None
        start = mission_command(state.get("lastCommand"), held)
        start = start if isinstance(start, dict) else {}
        regions = [
            r for r in mission_command_regions(status, state.get("lastCommand"), held)
            if isinstance(r, dict)
        ]
        pmap_id = start.get("pmap_id")
        if not regions or not pmap_id:
            raise ServiceValidationError(
                "Only a room mission started with its map can skip a room.",
                translation_domain=DOMAIN, translation_key="skip_not_room_mission",
            )

        index, how = self._skip_room_index(regions, params, str(pmap_id))
        region = regions[index]
        # The room's id goes with the record (4.4.2): room history leaves
        # a skipped room out by it.
        how = {**how, "rid": str(MissionStore.extract_rid(region))}
        last = index == len(regions) - 1
        # HOME ONLY FROM THE LAST ROOM ITSELF (4.9.1, Card I38). Named from
        # another room, or shown there by the clock alone, it would end a
        # mission with rooms still to clean; the plain skip, which the
        # Classic app sends for the last room too, leaves out that one.
        mts = self._config_entry.runtime_data.mission_timer_store
        if last and (len(regions) == 1 or (mts.current_room_idx if mts is not None else None) == index):
            return "dock", {}, {**how, "last_room": True}
        payload: dict[str, Any] = {
            "pmap_id": pmap_id,
            "regions": [{
                "region_id": MissionStore.extract_rid(region),
                "type": region.get("type") or "rid",
            }],
            "ordered": 0,
            "params": {"reschedule": False},
        }
        if start.get("user_pmapv_id"):
            payload["user_pmapv_id"] = start["user_pmapv_id"]
        return "skip", payload, {**how, "last_room": last}

    def _skip_room_index(
        self, regions: list[dict[str, Any]], params: dict[str, Any] | None, pmap_id: str
    ) -> tuple[int, dict[str, Any]]:
        """Which of the mission's rooms to skip, and how it was found.

        A name means the room of that name in THIS mission: on its map and
        by its type, as `current_room` names it (4.9.1, Card I38). Taken
        from the active map, "Bedroom" was region 2 there and the office
        of the map the robot was cleaning.
        """
        ids = [str(MissionStore.extract_rid(r)) for r in regions]
        shown = shown_room_index(self._config_entry)
        wanted = (params or {}).get("room")
        if wanted not in (None, ""):
            cloud = self._config_entry.runtime_data.cloud_coordinator
            names = CommandRegionNames(cloud, pmap_id)
            for i, rid in enumerate(ids):
                if str(wanted) in (rid, names.name(regions[i])):
                    return i, {"source": "given", "index": i, "of": len(ids), "shown": i == shown}
            raise ServiceValidationError(
                f"{wanted} is not one of this mission's rooms.",
                translation_domain=DOMAIN, translation_key="skip_room_unknown",
            )
        mts = self._config_entry.runtime_data.mission_timer_store
        planned = mts.planned_rooms if mts is not None else None
        index = mts.current_room_idx if mts is not None else None
        # THE INDEX MEANS SOMETHING ONLY IN THE MISSION'S ORDER: an
        # unordered start lets the robot choose, and a plan of another
        # length is not this command's.
        held = self._config_entry.runtime_data.mission_command or {}
        ordered = len(ids) == 1 or held.get("ordered") in (1, True)
        if (
            not ordered
            or not isinstance(planned, list) or len(planned) != len(ids)
            or not isinstance(index, int) or not 0 <= index < len(ids)
        ):
            raise ServiceValidationError(
                "The room the robot is in is not known.",
                translation_domain=DOMAIN, translation_key="skip_room_unknown",
            )
        # THE ROOM ON DISPLAY, which is what the person pressing it sees
        # (4.9.1, Card I38).
        if shown is None:
            raise ServiceValidationError(
                "The room the robot is in is not known.",
                translation_domain=DOMAIN, translation_key="skip_room_unknown",
            )
        return shown, {
            "source": "tracked" if shown == index else "estimate",
            "index": shown, "of": len(ids), "shown": True,
        }

    def _build_region_command(self, params: dict[str, Any]) -> dict[str, Any]:
        """Build the region-cleaning payload for send_command.

        The caller's map, else the first map the robot lists. The map's
        version as for every saved command (room_cleaning.
        refresh_command_version): the fresh one, else the caller's, else
        none -- never the robot's own `pmaps` entry, the uncommitted
        version behind error 224 (#183). No map at all is refused, like a
        room clean whose map is unknown: a region list without one would
        start a whole-house clean (4.7.0b4; it went out as `null`).
        """
        from .room_cleaning import refresh_command_version  # noqa: PLC0415

        pmap_id: str | None = params.get("pmap_id")
        pmaps: list[dict[str, Any]] = self.vacuum_state.get("pmaps", [])
        if not pmap_id and pmaps:
            pmap_id = next(iter(pmaps[0]), None)
        if not pmap_id:
            raise ServiceValidationError(
                "The map for these regions is not known, so the command "
                "would start a whole-house clean. Name a pmap_id.",
                translation_domain=DOMAIN, translation_key="room_map_unknown",
            )

        regions = params.get("regions", [])
        normalised_regions = []
        for region in regions:
            if isinstance(region, dict):
                normalised_regions.append(region)
            elif str(region).isdigit():
                normalised_regions.append({"region_id": str(region), "type": "rid"})

        command: dict[str, Any] = {
            "ordered": 1,
            "pmap_id": pmap_id,
            "regions": normalised_regions,
        }
        if params.get("user_pmapv_id"):
            command["user_pmapv_id"] = params["user_pmapv_id"]
        refresh_command_version(
            command, self.vacuum_state, self._config_entry, "send_command"
        )
        return command

    # ── CLEAN_AREA (F-I15, HA 2026.3) ───────────────────────────────────────

    async def async_get_segments(self) -> list[Any]:
        """The rooms HA can map to areas. Delegates to the backend."""
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend as _get_backend,
        )

        # `_config_entry` defaults to None in this constructor -- real
        # optionality, not an invariant mypy cannot see.
        if self._config_entry is None:
            return []
        backend = _get_backend(self._config_entry, self.hass)
        if backend is None:
            return []
        return await backend.get_segments()

    async def async_clean_area(self, cleaning_area_ids: list[str]) -> None:
        """Handle vacuum.clean_area — VacuumEntityFeature.CLEAN_AREA (HA 2026.3+).

        HA resolves the user-configured area → segment mapping from device
        settings and passes the matching vacuum segment IDs here in
        ``{pmap_id}_{region_id}`` format.  Forward directly to
        async_clean_segments() which applies the active-pmap filter and
        sends the command to the robot.

        Note: this method was missing in v2.6.0 / v2.6.1, causing the
        "Start cleaning" button in HA's Clean Area UI to silently do nothing.
        Reported by ronluna (GitHub issue #15).
        """
        await self.async_clean_segments(cleaning_area_ids)

    async def async_clean_segments(
        self, segment_ids: list[str], **kwargs: Any
    ) -> None:
        """Start a segment-cleaning mission. Delegates to the backend.

        Both generations now go through RoomCleaningBackend, so the id
        format is agreed inside one class per generation rather than
        across two files. kwargs (including repeat) are ignored --
        removed from the HA spec in Oct 2025.
        """
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend as _get_backend,
        )

        # `_config_entry` defaults to None in this constructor -- real
        # optionality, not an invariant mypy cannot see.
        if self._config_entry is None:
            return
        backend = _get_backend(self._config_entry, self.hass)
        if backend is None:
            return
        # Watched like a room clean (4.6.0): `vacuum.clean_area` lands here.
        await async_send_watched(
            self.hass, self._config_entry, "clean_area",
            lambda: backend.clean_segments(segment_ids),
        )

    # v3.5.0 — SEGMENT-DEBOUNCE (dixi83 field report): the number of
    # consecutive coordinator refreshes a segment mismatch must persist
    # before triggering HA's native "map vacuum segments to areas" remap
    # flow. Mirrors this codebase's established window+hysteresis pattern
    # (DRIFT-AUTO, MAP-RETRAIN-WF) for exactly the same reason: a single
    # snapshot comparison fires on any one-refresh blip (a transient
    # region-ID/pmap-ID inconsistency on iRobot's own cloud side, not a
    # genuine map retrain), and the native remap flow is disruptive enough
    # (a modal the user must act on) that it should only trigger for a
    # change that actually sticks around.
    _SEGMENT_MISMATCH_DEBOUNCE = 3

    def _handle_coordinator_update(self) -> None:
        """Standard HA coordinator callback — checks for segment changes.

        F-I15 change-detection: if the region set has changed since the user
        last mapped areas, raise a Repair Issue prompting re-mapping.
        Suppressed when last_seen_segments is None (never configured).

        v3.5.0 SEGMENT-DEBOUNCE: requires the mismatch to persist across
        _SEGMENT_MISMATCH_DEBOUNCE consecutive refreshes before actually
        triggering the remap flow — see _segment_mismatch_streak above.
        Previously fired on the very first mismatched refresh, which meant
        any transient inconsistency in iRobot's own pmap_id/region_id
        assignment (not a real retrain) reopened the same disruptive native
        prompt repeatedly. A genuine retrain still triggers reliably; it
        just needs a few consecutive confirmations first, not a fresh
        rebuild the map from scratch.
        """
        # No super() call needed — IRobotEntity is not a CoordinatorEntity.
        # The listener is registered in async_added_to_hass; HA does not call
        # this method automatically (no CoordinatorEntity in MRO).

        data = self._config_entry.runtime_data if self._config_entry else None
        if not data or not data.has_cloud or data.cloud_coordinator is None:
            return

        # `type: ignore` RATHER THAN A DECLARATION. Declaring this is
        # what broke a38: on HA 2026.7+ it is a `@final @property` with
        # no setter, and assigning raised `property has no setter`,
        # taking vacuum setup down on every robot.
        #
        # The pinned HA here (2025.1.4, newest installable on Python
        # 3.12) does not have it, so mypy cannot see it. Suppressing the
        # lookup is the only option that is both honest and harmless.
        last_seen = self.last_seen_segments  # type: ignore[attr-defined]
        if last_seen is None:
            return  # never configured — suppress Repair Issue

        # THE LIST HOME ASSISTANT SHOWS, for the maps the mapping names
        # (4.5.4, @adamvig): rooms AND zones. Built from the active map's
        # rooms alone, this never matched on a robot with zones.
        from .room_cleaning import classic_segment_ids  # noqa: PLC0415

        saved_ids = {seg.id for seg in last_seen}
        current_ids = classic_segment_ids(data.cloud_coordinator, saved_ids)
        if current_ids is None:
            # Coordinator not yet fetched — avoid false positive Repair Issue
            return
        if current_ids != saved_ids:
            self._segment_mismatch_streak += 1
            if self._segment_mismatch_streak >= self._SEGMENT_MISMATCH_DEBOUNCE:
                # Same as above: Home Assistant's, absent from the
                # pinned version, and not ours to define.
                self.async_create_segments_issue()  # type: ignore[attr-defined]
        else:
            self._segment_mismatch_streak = 0

    def _get_two_pass(self) -> bool:
        """Read twoPass preference from live robot state.

        Mirrors what CleaningPassesSelect reads -- no entity lookup needed.
        Returns False when the preference is absent (Auto/One-pass modes).

        UNCALLED BY PRODUCTION CODE, and kept anyway. `select.py` reads
        the same preference itself, so this is a second reader with no
        consumer -- but it has its own tests, and deleting a tested
        helper to satisfy a "nothing calls this" check would trade a
        harmless duplicate for a lost intent.

        If a caller ever needs the preference in `vacuum.py`, this is
        it. If none appears, it costs four lines.
        """
        return bool(self.vacuum_state.get("twoPass", False))

    def _handle_prime_coordinator_update(self) -> None:
        """NEW (V4/Prime). Registered as prime_coordinator's listener in
        async_added_to_hass() -- fires on every new MissionTimelineReport
        (a real mission event pushed via mission/timeline/report). Unlike
        _handle_coordinator_update() above, no segment-mismatch logic
        applies here; this just needs to re-render activity/
        extra_state_attributes against the newly-arrived report."""
        self.schedule_update_ha_state()

    # ── Push updates ──────────────────────────────────────────────────────

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Handle state updates from the Roomba MQTT broker."""
        state = json_data.get("state", {}).get("reported", {})
        if self.new_state_filter(state):
            _LOGGER.debug("Vacuum state update: %s", list(state.keys()))
            self.vacuum_state = roomba_reported_state(self.vacuum)
            self.schedule_update_ha_state()


class RoombaVacuum(IRobotVacuum):
    """Roomba without carpet boost — adds bin state to attributes."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return attributes including bin state."""
        attrs = super().extra_state_attributes
        bin_raw = self.vacuum_state.get("bin") or {}
        if bin_raw.get("present") is not None:
            attrs[ATTR_BIN_PRESENT] = bin_raw["present"]
        if bin_raw.get("full") is not None:
            attrs[ATTR_BIN_FULL] = bin_raw["full"]
        return attrs


class RoombaVacuumCarpetBoost(RoombaVacuum):
    """Roomba with carpet boost — exposes fan speed control."""

    _attr_fan_speed_list = FAN_SPEEDS

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """Add FAN_SPEED to the base feature set (Option B)."""
        return super().supported_features | VacuumEntityFeature.FAN_SPEED


    @property
    def fan_speed(self) -> str | None:
        """Return current fan speed: Automatic / Performance / Eco."""
        carpet_boost = self.vacuum_state.get("carpetBoost")
        high_perf = self.vacuum_state.get("vacHigh")
        if carpet_boost is None or high_perf is None:
            return None
        if carpet_boost:
            return FAN_SPEED_AUTOMATIC
        if high_perf:
            return FAN_SPEED_PERFORMANCE
        return FAN_SPEED_ECO

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set fan speed by sending two delta preferences to the Roomba.

        v3.1.0 CARPET-BOOST-SLUG-FIX: FAN_SPEEDS values changed from
        Capital-Case ("Automatic") to lowercase slugs ("automatic") to
        satisfy HA's translation_key requirements. Matching is
        case-insensitive so existing automations that still call
        vacuum.set_fan_speed with the old Capital-Case value keep working.
        """
        canonical = fan_speed.lower()
        if canonical not in FAN_SPEEDS:
            _LOGGER.error("Unknown fan speed: %s", fan_speed)
            return

        carpet_boost: bool
        high_perf: bool

        if canonical == FAN_SPEED_AUTOMATIC:
            carpet_boost, high_perf = True, False
        elif canonical == FAN_SPEED_PERFORMANCE:
            carpet_boost, high_perf = False, True
        else:  # Eco
            carpet_boost, high_perf = False, False

        # ONE MESSAGE, BOTH KEYS -- see the note in select.py. The
        # comment that stood here said these "cannot be batched", which
        # had it exactly backwards: sent separately the firmware drops
        # both, because one handler reads the pair and needs each of
        # them present.
        await self.vacuum.set_preferences(
            # BOOLEANS, NOT `str(...)`. This sent the Python strings
            # "True"/"False", which nothing explains and no comment ever
            # did. Its confirmed-working sibling one file over --
            # cleaning passes, verified on hardware across two firmware
            # families -- sends real booleans through the same call.
            #
            # Inference from that sibling rather than from a capture, so
            # it is the first thing to re-check if suction still does
            # not take.
            {"carpetBoost": carpet_boost, "vacHigh": high_perf}
        )


class BraavaJet(IRobotVacuum):
    """Braava Jet mopping robot.

    Exposes mop behaviour (Standard / Deep / Extended) and spray amount (1–3)
    through the fan_speed interface as "<Behaviour>-<SprayAmount>".
    """

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """Braava uses FAN_SPEED for mop mode — never CLEAN_AREA (Option B).

        is_mop() guard in the parent property already excludes Braava from
        CLEAN_AREA, but we override cleanly to add FAN_SPEED.
        """
        return SUPPORT_IROBOT | VacuumEntityFeature.FAN_SPEED


    def __init__(self, roomba: Any, blid: str, config_entry: "RoombaConfigEntry | None" = None) -> None:
        """Initialise and build the fan speed list."""
        super().__init__(roomba, blid, config_entry)
        self._attr_fan_speed_list = [
            f"{behaviour}-{spray}"
            for behaviour in BRAAVA_MOP_BEHAVIORS
            for spray in BRAAVA_SPRAY_AMOUNT
        ]

    @property
    def fan_speed(self) -> str | None:
        """Return current mop mode as '<Behaviour>-<SprayAmount>'."""
        rank_overlap = self.vacuum_state.get("rankOverlap")
        behaviour_map = {
            OVERLAP_STANDARD: MOP_STANDARD,
            OVERLAP_DEEP: MOP_DEEP,
            OVERLAP_EXTENDED: MOP_EXTENDED,
        }
        behaviour = (
            behaviour_map.get(rank_overlap) if rank_overlap is not None else None
        )
        pad_wetness = self.vacuum_state.get("padWetness") or {}
        spray_value = pad_wetness.get("disposable")
        if behaviour is None or spray_value is None:
            return None
        return f"{behaviour}-{spray_value}"

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set mop behaviour and spray amount."""
        try:
            behaviour_str, spray_str = fan_speed.split("-", 1)
            spray = int(spray_str)
        except (ValueError, IndexError):
            _LOGGER.error(
                "Invalid fan speed format %r — expected '<Behaviour>-<Amount>'",
                fan_speed,
            )
            return

        behaviour = behaviour_str.capitalize()
        if behaviour not in BRAAVA_MOP_BEHAVIORS:
            _LOGGER.error("Unknown mop behaviour: %s", behaviour)
            return
        if spray not in BRAAVA_SPRAY_AMOUNT:
            _LOGGER.error("Invalid spray amount: %d", spray)
            return

        overlap_map = {
            MOP_STANDARD: OVERLAP_STANDARD,
            MOP_DEEP: OVERLAP_DEEP,
            MOP_EXTENDED: OVERLAP_EXTENDED,
        }
        overlap = overlap_map[behaviour]

        await self.vacuum.set_preference("rankOverlap", overlap)
        await self.vacuum.set_preference("padWetness", {"disposable": spray, "reusable": spray})

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return Braava-specific state attributes."""
        attrs = super().extra_state_attributes

        state = self.vacuum_state

        attrs[ATTR_DETECTED_PAD] = state.get("detectedPad")
        mop_ready = state.get("mopReady") or {}
        attrs[ATTR_LID_CLOSED] = mop_ready.get("lidClosed")
        attrs[ATTR_TANK_PRESENT] = mop_ready.get("tankPresent") or state.get(
            "tankPresent"
        )
        attrs[ATTR_TANK_LEVEL] = state.get("tankLvl")

        bin_raw = state.get("bin") or {}
        if bin_raw.get("present") is not None:
            attrs[ATTR_BIN_PRESENT] = bin_raw["present"]
        if bin_raw.get("full") is not None:
            attrs[ATTR_BIN_FULL] = bin_raw["full"]

        return attrs
