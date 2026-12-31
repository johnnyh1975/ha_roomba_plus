"""The vacuum entity.

IRobotVacuum is the base, also for Prime. RoombaVacuum adds the bin,
RoombaVacuumCarpetBoost a fan speed and BraavaJet the mop.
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

#: How long a position may take after a skip, in seconds. iRobot's app shows "skipping"
#: for as long.
#: Why: docs/development/vacuum.md#skipping-needs-the-room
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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the vacuum in the class that fits the robot."""
    roomba = config_entry.runtime_data.roomba
    blid = config_entry.runtime_data.blid
    state = roomba_reported_state(roomba)

    constructor: type[IRobotVacuum]
    # Not `is_mop`: a Combo has a pad too, and BraavaJet offers no rooms.
    if capabilities.of_state(state).is_braava:
        constructor = BraavaJet
    elif capabilities.of_state(state).carpet_boost:
        constructor = RoombaVacuumCarpetBoost
    else:
        constructor = RoombaVacuum

    async_add_entities([constructor(roomba, blid, config_entry)])


def _can_mop(o_mode: object) -> bool:
    """Whether `cap.oMode` names mopping (4 or 256). Unknown counts as yes, for the log only."""
    if not isinstance(o_mode, int) or isinstance(o_mode, bool):
        return True
    return bool(o_mode & (4 | 256))


class IRobotVacuum(IRobotEntity, StateVacuumEntity):
    """The vacuum of any robot: its state, its commands and its attributes.

    Why: docs/development/vacuum.md#the-state
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    _attr_name = None
    _attr_available = True  # Always available so setup doesn't fail

    def __init__(self, roomba: Any, blid: str, config_entry: "RoombaConfigEntry | None" = None) -> None:
        """Initialise with roombapy Roomba object and BLID."""
        super().__init__(roomba, blid, config_entry)
        # Some tests make the entity without an entry.
        if config_entry is not None:
            self._connection_type = config_entry.runtime_data.connection_type
            self._prime_robot = config_entry.runtime_data.prime_robot
        else:
            self._connection_type = ConnectionType.LOCAL_PUSH
            self._prime_robot = None
        # The vacuum is the robot: its id has no suffix.
        self._attr_unique_id = self.robot_unique_id
        self._cap_position: bool = (
            (self.vacuum_state.get("cap") or {}).get("pose") == 1
        )
        # How often in a row the rooms differed.
        # Why: docs/development/vacuum.md#a-change-of-the-rooms-must-last
        self._segment_mismatch_streak: int = 0
        #: The last rooms that had names, and where they come from.
        self._last_resolved_rooms: list[str] | None = None
        self._last_resolved_rooms_source: str | None = None
        self._clean_area_explained = False

        #: `last_seen_segments` is not declared here.
        #: Why: docs/development/vacuum.md#what-home-assistant-owns-is-not-set-here

    @property
    def suggested_object_id(self) -> str | None:
        """None: the entity id is the device's name alone."""
        return None


    async def async_added_to_hass(self) -> None:
        """Follow the coordinators as well. The base class follows only the messages."""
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
            # The phase comes from this one.
            # Why: docs/development/vacuum.md#on-prime-the-phase-comes-before-the-timeline
            sc = self._config_entry.runtime_data.prime_status_coordinator
            if sc is not None:
                self.async_on_remove(
                    sc.async_add_listener(self._handle_prime_coordinator_update)
                )
            # For `waiting_start`: a start begins or stops waiting.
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
            # A level picked on the select is the fan speed too.
            if self._connection_type is ConnectionType.CLOUD_ONLY:
                from homeassistant.helpers.dispatcher import (  # noqa: PLC0415
                    async_dispatcher_connect,
                )

                self.async_on_remove(async_dispatcher_connect(
                    self.hass,
                    SIGNAL_SUCTION_PICK.format(self._config_entry.runtime_data.blid),
                    self.async_write_ha_state,
                ))


    @property
    def supported_features(self) -> VacuumEntityFeature:
        """What this robot offers. Rooms only where `clean_area_offer` says so."""
        flags = SUPPORT_IROBOT
        # For the speed on the vacuum card.
        caps = self._capabilities()
        if caps is not None and caps.is_prime:
            flags |= VacuumEntityFeature.FAN_SPEED
        # `hasattr` for the type checker: CLEAN_AREA came with Home Assistant 2026.3.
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
        """Whether rooms are offered, or why not."""
        caps = self._capabilities()
        if caps is None:
            return Offer(False, "no_room_data")
        return capabilities.clean_area_offer(
            caps, self.vacuum_state,
            room_list=async_get_room_cleaning_backend(self._config_entry) is not None,
            home_assistant_has_it=hasattr(VacuumEntityFeature, "CLEAN_AREA"),
        )


    #: `operatingMode` as the robot reports it, not the numbers of a command.
    #: Why: docs/development/prime-robots.md#the-cleaning-mode-is-read-from-one-field-and-set-with-other-numbers
    _PRIME_CLEANING_MODES: dict[int, str] = {
        2: "vacuuming",
        4: "mopping",
        6: "vacuuming_and_mopping",
    }

    def _prime_cleaning_mode(self) -> str | None:
        """Vacuuming, mopping or both. None in the dock, where the field tells of another mission."""
        data = loaded_data(self._config_entry)
        if data is None or data.connection_type is not ConnectionType.CLOUD_ONLY:
            return None

        coordinator = data.prime_status_coordinator
        shadows = (coordinator.data if coordinator is not None else None) or {}
        status = (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}

        if status.get("cycle") in (None, "none"):
            return None
        mode = status.get("operatingMode")
        if mode is None:
            return None
        return self._PRIME_CLEANING_MODES.get(mode)

    def _prime_dock_activity(self) -> str | None:
        """What the dock is doing, or None. A fixed word, not a translated one.

        Why: docs/development/vacuum.md#what-has-no-state-is-an-attribute
        """
        data = loaded_data(self._config_entry)
        if data is None or data.connection_type is not ConnectionType.CLOUD_ONLY:
            return None

        coordinator = data.prime_status_coordinator
        shadows = (coordinator.data if coordinator is not None else None) or {}
        dock = (shadows.get("ro-currentstate") or {}).get("dock") or {}

        try:
            from roombapy_prime.models.robot_info import DockState  # noqa: PLC0415

            # Only what is going on. An idle dock is just "docked".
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
        """The state, from the phase and the cycle, on Prime also from the timeline.

        Why: docs/development/vacuum.md#the-state
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            # The phase first: "travel" in the timeline is also the way home.
            # Why: docs/development/vacuum.md#on-prime-the-phase-comes-before-the-timeline
            status_coordinator = (
                self._config_entry.runtime_data.prime_status_coordinator
                if self._config_entry is not None else None
            )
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
                    # It charges in the middle of its mission.
                    # Why: docs/development/vacuum.md#the-cycle-corrects-the-phase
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
                report.event[0].event_type or "", VacuumActivity.IDLE
            )
            # "evac" is returning here, but without a mission the robot is in its dock.
            # Why: docs/development/vacuum.md#the-cycle-corrects-the-phase
            if activity == VacuumActivity.RETURNING and self._prime_cycle_is_idle():
                return VacuumActivity.DOCKED
            return activity

        status = self.vacuum_state.get("cleanMissionStatus") or {}
        # Missing is none, or a robot that has just connected would show as paused.
        cycle = status.get("cycle") or "none"
        phase = status.get("phase", "")

        try:
            activity = PHASE_TO_ACTIVITY[phase]
        except KeyError:
            _LOGGER.warning(
                "%s: unknown Roomba phase %r, reporting ERROR", self._config_entry.title, phase
            )
            return VacuumActivity.ERROR

        # In the middle of a mission.
        # Why: docs/development/vacuum.md#the-cycle-corrects-the-phase
        if cycle != "none" and activity in (
            VacuumActivity.IDLE,
            VacuumActivity.DOCKED,
        ):
            activity = VacuumActivity.PAUSED

        return activity


    def _classic_favorites_attribute(self) -> list[dict[str, str]]:
        """This robot's favorites as `{id, name}`, the form Prime has.

        The account has those of all robots.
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
        """The attributes, in plain JSON values.

        Why: docs/development/vacuum.md#the-attributes
        """
        state = self.vacuum_state
        attrs: dict[str, Any] = {
            ATTR_SOFTWARE_VERSION: state.get("softwareVer"),
            # roombapy gives a state in words. Prime has none, so it gets the activity.
            "status": (
                self.vacuum.current_state
                if self.vacuum is not None
                else self.activity.value
            ),
        }

        if self.activity == VacuumActivity.CLEANING:
            cleaning_time, cleaned_area = self._get_cleaning_status(state)
            attrs[ATTR_CLEANING_TIME] = cleaning_time
            attrs[ATTR_CLEANED_AREA] = cleaned_area

        # Not the error of a mission that has ended.
        if (
            self.vacuum is not None and self.vacuum.error_code
            and not error_is_stale(state.get("cleanMissionStatus") or {})
        ):
            # The app's words. roombapy's only for a number no table has.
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

        # The care task that would clear the error, with the link to its guide.
        data = loaded_data(self._config_entry)
        tracker = data.maintenance if data is not None else None
        care_task = tracker.care_cause_task() if tracker is not None else None
        if isinstance(care_task, str):
            attrs["care_task"] = care_task
            attrs["care_guide"] = guide_link(
                self.hass, self._config_entry.entry_id, guide_id("check", care_task),
            )

        if self._cap_position:
            pos_state = state.get("pose") or {}
            pos_x_raw = (pos_state.get("point") or {}).get("x")
            pos_y_raw = (pos_state.get("point") or {}).get("y")
            theta = pos_state.get("theta")
            if pos_x_raw is not None and pos_y_raw is not None and theta is not None:
                # The robot sends centimetres.
                pos_x = pos_x_raw * POSE_POINT_CM_TO_MM
                pos_y = pos_y_raw * POSE_POINT_CM_TO_MM
                # Why: docs/development/vacuum.md#in-the-dock-the-position-is-zero
                phase = (state.get("cleanMissionStatus") or {}).get("phase")
                if phase in DOCKED_PHASES:
                    pos_x = pos_y = 0.0
                attrs[ATTR_POSITION] = f"({pos_x}, {pos_y}, {theta})"
            else:
                attrs[ATTR_POSITION] = None

        mission = state.get("cleanMissionStatus") or {}
        # lewis robots send `mssnM` 0 during a mission. The clock counts then.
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
        # Tells a mission of the whole home from one whose rooms are unknown.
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

        # The running mission's plan. Below, the record must not overwrite it.
        # Why: docs/development/vacuum.md#during-a-mission-the-command-counts-after-it-the-record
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
            # lewis robots have no `cmd` during a mission.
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
                _rids: list[str] = [
                    rid
                    for rid in (_MS.extract_rid(r) for r in _cmd_regions)
                    if rid
                ]
                if _rids:
                    _names = [_live_region_map.get(rid, rid) for rid in _rids]
                    attrs["planned_room_order"]  = _names
                    attrs["mission_destination"] = _names[-1]

        # From the last record.
        if (
            self._config_entry is not None
            and self._config_entry.runtime_data.mission_store is not None
        ):
            _data = self._config_entry.runtime_data
            _store = _data.mission_store
            assert _store is not None  # noqa: S101 - narrowed by the condition above

            region_map: dict[str, str] = {}
            if (
                _data.has_cloud
                and _data.cloud_coordinator is not None
            ):
                region_map = region_names_across_maps(_data.cloud_coordinator)

            # Without names from the cloud: those the UmfAligner has found.
            umf_regions: dict[str, str] | None = None
            if not region_map and _data.umf_aligner and _data.umf_aligner.aligned:
                umf_regions = _data.umf_aligner.rid_to_name()

            # The last list with names stays while the names are missing.
            # Why: docs/development/vacuum.md#during-a-mission-the-command-counts-after-it-the-record
            if region_map or umf_regions:
                _rooms = _store.latest_cleaned_rooms(region_map, umf_regions)
                _coverage = _store.latest_room_coverage(region_map, umf_regions)
                _rooms_source = _store.latest_rooms_source() if _rooms is not None else None
                if _rooms:
                    self._last_resolved_rooms = _rooms
                    self._last_resolved_coverage = _coverage
                    self._last_resolved_rooms_source = _rooms_source
                attrs["last_cleaned_rooms"] = _rooms
                # `requested`: only sent there, nobody has seen it clean them.
                attrs["last_cleaned_rooms_source"] = _rooms_source
                attrs["room_coverage"]      = _coverage
            elif (
                self._last_resolved_rooms
                and phase not in CLEANING_PHASES
            ):
                # Not during a mission: it would look like this one's.
                attrs["last_cleaned_rooms"] = self._last_resolved_rooms
                attrs["last_cleaned_rooms_source"] = self._last_resolved_rooms_source
                attrs["room_coverage"]      = self._last_resolved_coverage
                if phase not in CLEANING_PHASES:
                    attrs["planned_room_order"]  = _store.latest_planned_order(region_map, umf_regions)
                    attrs["mission_destination"] = _store.latest_mission_destination(region_map, umf_regions)

        # From the timeline, under the same names as on Classic.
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


        # For automations and the map card. The id outlasts a new name.
        favorites = (
            self._config_entry.runtime_data.prime_favorites
            or self._classic_favorites_attribute()
            if self._config_entry is not None
            else None
        )
        if favorites:
            attrs["favorites"] = favorites

        # Why: docs/development/vacuum.md#what-has-no-state-is-an-attribute
        dock_activity = self._prime_dock_activity()
        if dock_activity is not None:
            attrs["dock_activity"] = dock_activity

        cleaning_mode = self._prime_cleaning_mode()
        if cleaning_mode is not None:
            attrs["cleaning_mode"] = cleaning_mode
        # None while the robot has not said.
        if self._config_entry is not None:
            attrs["smart_scrub_supported"] = capabilities.smart_scrub(self._config_entry)
            # 0: no choice. None: the robot has not said.
            if self._config_entry.runtime_data.connection_type is ConnectionType.CLOUD_ONLY:
                attrs["pad_wetness_levels"] = capabilities.pad_wetness_levels(self._config_entry)
            # For the battery or the blocking sensors. A restart ends the wait.
            attrs["waiting_start"] = waiting_start(self._config_entry)
        return attrs

    def _get_cleaning_status(
        self, state: dict[str, Any]
    ) -> tuple[int, int]:
        """The minutes and the area of the running mission."""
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


    async def async_start(self) -> None:
        """Start, or carry on a paused mission.

        Why: docs/development/vacuum.md#a-start-takes-the-chosen-mode-along
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            paused = paused_mission(self._config_entry)
            if paused is not None:
                # The mode of the paused mission counts, not the one picked for the next start.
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
            # Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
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
        # Only when no mission was open.
        # Why: docs/development/actions.md#in-an-open-mission-nobody-can-tell
        before = _mission_snapshot(self._config_entry)
        mode = self._start_mode()
        await self._async_send_start(mode)
        if before is not None and not _in_open_cycle(before):
            watch_for_swallowed_command(
                self.hass, self._config_entry, "start", before,
                lambda: self._async_send_start(mode),
            )

    async def _async_send_start(self, mode: int | None) -> None:
        """Send a start of the whole home in `mode`. The command watch may call it once more."""
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            if mode is not None:
                idle = self._prime_cycle_is_idle()
                if idle and await self._prime_start_whole_home(mode):
                    return
                # Without a word it would look as if the mode had been forgotten.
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
        # As iRobot's app: the mode in `params`, no map and no rooms.
        payload = classic_mode_start(mode)
        await self.vacuum.send_command("start", payload)
        record_command(self._config_entry, "start (mode)", payload)

    def _robot_o_mode(self) -> object:
        """`cap.oMode`, from the state on Classic and from a shadow on Prime."""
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
        """The mode a start of the whole home takes along, None for a plain start.

        Only for a robot that says it can mop.
        Why: docs/development/vacuum.md#a-start-takes-the-chosen-mode-along
        """
        o_mode = self._robot_o_mode()
        if not isinstance(o_mode, int) or isinstance(o_mode, bool):
            return None
        if not o_mode & (4 | 256):
            # A level goes with rooms only. One that was picked, not the last one used.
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
        """Start every room of the map in `mode`. False when the rooms are not known."""
        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if not isinstance(backend, PrimeRoomCleaning):
            return False
        rooms = await backend.whole_home_room_ids()
        if not rooms:
            return False
        # One mode for each room, by position.
        # Why: docs/development/vacuum.md#a-start-takes-the-chosen-mode-along
        await backend.clean_rooms(rooms, ordered=False, operating_mode=[mode] * len(rooms))
        return True

    def _prime_cycle_is_idle(self) -> bool:
        """Whether the robot says that no mission is open. Unknown is False."""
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

    #: `dock.state` 302: empties the bin, 403: refills the tank.
    #: Why: docs/development/vacuum.md#while-the-dock-works-a-prime-robot-takes-no-command
    _DOCK_BUSY_STATES: Final[frozenset[int]] = frozenset({302, 403})
    _DOCK_BUSY_PAD_WASH: Final[int] = 602
    _DOCK_BUSY_PAD_DRY: Final[int] = 702

    #: Not `find`.
    _DOCK_GUARDED_VERBS: Final[frozenset[str]] = frozenset(
        {"start", "stop", "pause", "resume", "dock"}
    )

    def _dock_operation_in_progress(self) -> str | None:
        """What the dock is doing during a mission, for the refusal. None for nothing.

        Prime only.
        Why: docs/development/vacuum.md#while-the-dock-works-a-prime-robot-takes-no-command
        """
        if self._connection_type is not ConnectionType.CLOUD_ONLY:
            return None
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
        """Send a plain command, on Prime only when the dock is not at work.

        Classic or Prime is a branch and not a subclass: the classes stand for what a robot
        can do, and any of them can be a Prime robot.
        """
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
        """Stop."""
        await self._async_send_verb("stop")

    async def async_pause(self) -> None:
        """Pause."""
        await self._async_send_verb("pause")

    #: The levels by the names iRobot's app gives them.
    PRIME_SUCTION: dict[str, int] = {name: level for level, name in PRIME_SUCTION_LEVELS.items()}

    def _prime_suction(self) -> dict[str, int]:
        """The levels this robot has. All while it has not said, none when there is only one."""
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
        """The level the suction select shows: the one picked, else the last start's.

        A level without a name is shown as its number.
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
        """Pick the level for the next start, as the suction select does.

        Nothing is written to the robot.
        Why: docs/development/vacuum.md#a-start-takes-the-chosen-mode-along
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
        """Say once why rooms are not offered. A warning, as nobody would look in the debug log."""
        if self._clean_area_explained:
            return
        self._clean_area_explained = True

        reason = self.clean_area_offer().reason
        if reason in (None, "home_assistant_too_old", "braava"):
            return  # nothing to explain, or withheld by design

        # No warning for a robot without a lasting map: nothing would help there.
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
        """Send the robot home. In its dock this empties the bin.

        Why: docs/development/vacuum.md#return-to-base-has-two-meanings
        """
        if self._connection_type is ConnectionType.CLOUD_ONLY:
            await self._async_send_verb("dock")
            return
        if self.activity == VacuumActivity.CLEANING:
            await self.async_pause()
            for _ in range(10):
                # Read again: async_pause() changes it, which mypy cannot know.
                current: VacuumActivity = self.activity
                if current == VacuumActivity.PAUSED:
                    break
                await asyncio.sleep(1)
            else:
                await self.vacuum.send_command("stop")
                await asyncio.sleep(1)
        await self.vacuum.send_command("dock")

    async def async_locate(self, **kwargs: Any) -> None:
        """Make the robot chime.

        Why: docs/development/vacuum.md#find-is-a-command-like-the-others
        """
        await self._async_send_verb("find")

    async def async_send_command(
        self,
        command: str,
        params: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a command as it is written, Classic only. `skip` works on both.

        A start may have `regions` and `pmap_id` in its params.
        """
        if command == "skip":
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
            # Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
            await async_send_watched(
                self.hass, self._config_entry, "send_command",
                lambda: self.vacuum.send_command(command, params or {}),
            )
            record_command(self._config_entry, f"{command} (send_command)", params or None)
        else:
            await self.vacuum.send_command(command, params or {})
            # For the diagnostics.
            record_command(self._config_entry, f"{command} (send_command)", params or None)

    def _skip_snapshot(self) -> dict[str, Any]:
        """The mission at this moment, for the diagnostics. No room names and no positions."""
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
        """Skip the current room, and note the state now, after 20 seconds and after a minute.

        Why: docs/development/vacuum.md#skipping-needs-the-room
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
            record["accepted_by_broker"] = await self._prime_robot.send_simple_command("skip")
            record_command(self._config_entry, "skip (send_command)", None)
        else:
            verb, payload, how = self._classic_skip_command(params)
            record["sent"] = verb
            record["room"] = how
            if verb == "dock":
                # Pause first: a robot that cleans does not take `dock`.
                record["paused_first"] = True
                await self.async_return_to_base()
                # The robot reports this room as done, but it was skipped.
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

        @callback
        def _after_20s(_now: Any) -> None:
            record["after_20s"] = self._skip_snapshot()

        @callback
        def _after_60s(_now: Any) -> None:
            record["after_60s"] = self._skip_snapshot()

        self._config_entry.async_on_unload(async_call_later(self.hass, 20, _after_20s))
        self._config_entry.async_on_unload(async_call_later(self.hass, 60, _after_60s))

    def _track_skip(self, how: dict[str, Any]) -> None:
        """Take the room out of the plan, and find out where the robot is now.

        Why: docs/development/vacuum.md#skipping-needs-the-room
        """
        data = loaded_data(self._config_entry)
        mts = data.mission_timer_store if data is not None else None
        idx = how.get("index")
        if (
            mts is None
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
            if tracker is not None and tracker.still_in(skipped):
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
        """(verb, payload, how the room was found) for a skip, or an error with the reason.

        `dock` when it is the last room.
        Why: docs/development/vacuum.md#skipping-needs-the-room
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
        # For the room history, which leaves it out.
        how = {**how, "rid": str(MissionStore.extract_rid(region))}
        last = index == len(regions) - 1
        # Only when it is in the last room, or rooms would be left out.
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

        A name means the room of this mission, whose map need not be the active one.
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
        # Only when the order is the command's and the plan is this command's.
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
        # The room that is shown.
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
        """The payload of a start with `regions`, on the caller's map or the robot's first.

        Without any map it is refused: the robot would clean the whole home.
        Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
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


    async def async_get_segments(self) -> list[Any]:
        """The rooms that can be given areas."""
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend as _get_backend,
        )

        if self._config_entry is None:
            return []
        backend = _get_backend(self._config_entry, self.hass)
        if backend is None:
            return []
        return await backend.get_segments()

    async def async_clean_area(self, cleaning_area_ids: list[str]) -> None:
        """Clean the segments Home Assistant has found for the areas, `<map>_<region>`."""
        await self.async_clean_segments(cleaning_area_ids)

    async def async_clean_segments(
        self, segment_ids: list[str], **kwargs: Any
    ) -> None:
        """Clean these segments. Other arguments are ignored."""
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend as _get_backend,
        )

        if self._config_entry is None:
            return
        backend = _get_backend(self._config_entry, self.hass)
        if backend is None:
            return
        # Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
        await async_send_watched(
            self.hass, self._config_entry, "clean_area",
            lambda: backend.clean_segments(segment_ids),
        )

    # Why: docs/development/vacuum.md#a-change-of-the-rooms-must-last
    _SEGMENT_MISMATCH_DEBOUNCE = 3

    def _handle_coordinator_update(self) -> None:
        """Ask for new areas when the rooms have changed for good.

        Never before the user has given any (`last_seen_segments` None).
        Why: docs/development/vacuum.md#a-change-of-the-rooms-must-last
        """

        data = self._config_entry.runtime_data if self._config_entry else None
        if not data or not data.has_cloud or data.cloud_coordinator is None:
            return

        # Why: docs/development/vacuum.md#what-home-assistant-owns-is-not-set-here
        last_seen = self.last_seen_segments  # type: ignore[attr-defined]
        if last_seen is None:
            return  # never configured — suppress Repair Issue

        # The same list the user has seen: rooms and zones.
        from .room_cleaning import classic_segment_ids  # noqa: PLC0415

        saved_ids = {seg.id for seg in last_seen}
        current_ids = classic_segment_ids(data.cloud_coordinator, saved_ids)
        if current_ids is None:
            # Nothing read yet.
            return
        if current_ids != saved_ids:
            self._segment_mismatch_streak += 1
            if self._segment_mismatch_streak >= self._SEGMENT_MISMATCH_DEBOUNCE:
                self.async_create_segments_issue()  # type: ignore[attr-defined]
        else:
            self._segment_mismatch_streak = 0

    def _handle_prime_coordinator_update(self) -> None:
        """Write the state after each message."""
        self.schedule_update_ha_state()


    def on_message(self, json_data: dict[str, Any]) -> None:
        """Take a message of the Classic robot."""
        state = json_data.get("state", {}).get("reported", {})
        if self.new_state_filter(state):
            _LOGGER.debug("Vacuum state update: %s", list(state.keys()))
            self.vacuum_state = roomba_reported_state(self.vacuum)
            self.schedule_update_ha_state()


class RoombaVacuum(IRobotVacuum):
    """A Roomba: adds the bin."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """With the state of the bin."""
        attrs = super().extra_state_attributes
        bin_raw = self.vacuum_state.get("bin") or {}
        if bin_raw.get("present") is not None:
            attrs[ATTR_BIN_PRESENT] = bin_raw["present"]
        if bin_raw.get("full") is not None:
            attrs[ATTR_BIN_FULL] = bin_raw["full"]
        return attrs


class RoombaVacuumCarpetBoost(RoombaVacuum):
    """A Roomba with carpet boost, which is its fan speed."""

    _attr_fan_speed_list = FAN_SPEEDS

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """With the fan speed."""
        return super().supported_features | VacuumEntityFeature.FAN_SPEED


    @property
    def fan_speed(self) -> str | None:
        """Automatic, performance or eco."""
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
        """Set the fan speed. Upper and lower case are the same: older automations use capitals."""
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

        # Both in one message: the robot drops one that comes alone.
        await self.vacuum.set_preferences(
            {"carpetBoost": carpet_boost, "vacHigh": high_perf}
        )


class BraavaJet(IRobotVacuum):
    """A Braava. Its fan speed is the mop mode and the amount of water, `<mode>-<1 to 3>`."""

    @property
    def supported_features(self) -> VacuumEntityFeature:
        """With the fan speed. Rooms are never offered for a mop."""
        return SUPPORT_IROBOT | VacuumEntityFeature.FAN_SPEED


    def __init__(self, roomba: Any, blid: str, config_entry: "RoombaConfigEntry | None" = None) -> None:
        """Make the list of fan speeds."""
        super().__init__(roomba, blid, config_entry)
        self._attr_fan_speed_list = [
            f"{behaviour}-{spray}"
            for behaviour in BRAAVA_MOP_BEHAVIORS
            for spray in BRAAVA_SPRAY_AMOUNT
        ]

    @property
    def fan_speed(self) -> str | None:
        """`<mode>-<amount>`."""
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
        """Set mode and amount."""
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
        """With tank, lid and pad."""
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
