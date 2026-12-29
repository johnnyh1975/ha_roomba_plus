"""Room- and mission-related sensors for the Roomba+ sensor platform.

SENSOR-SPLIT (v3.4.0): extracted from the former sensor.py monolith.
Covers mission progress, zone/room summaries, dirt correlation, edge
coverage, per-room cleaning history/areas/accessibility, and
relocalisation rate — plus the room-order/time-estimate/smart-tier
helpers used both here and (via the sensor.py facade) by
callbacks.py, device_tracker.py, and services.py. No behaviour
change vs. v3.3.1.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import datetime
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import StateType

from homeassistant.util import dt as dt_util

from .mission_record import MissionRecord
from .area_resolver import async_room_area_fields
from .const import CONF_ROOM_SCHEDULE, prime_room_outlines_signal
from .mission_estimate import overhead_sec
from .mission_result import rooms_left_out
from .mission_rules import mission_command, mission_command_regions, mission_counts
from .entity import IRobotEntity
from .position_room import PositionRoomTracker
from .prime_room_map import SIGNAL_PRIME_ROOM_NAMES
from .models import RoombaConfigEntry, prime_names_for_history, prime_rooms_gone
from .robot_profile_store import RobotProfileStore
from .prime_coordinator import prime_current_state, prime_last_command
from .room_times import (
    STAT_SUFFIXES,
    current_cleaning_mode,
    measured_room_seconds,
    robot_default_mode,
    trusted_room_seconds,
    typical_room_seconds,
)
from .room_cleaning import CommandRegionNames, region_names_across_maps
from .room_cleaning import region_maps_for, regions_by_pmap_for

if TYPE_CHECKING:
    from .mission_store import MissionStore

_LOGGER = logging.getLogger("custom_components.roomba_plus.sensor")

#: The region maps are worked out in room_cleaning since 4.7-7, next to
#: the commands that use them. The old names stay: the sensor facade
#: exports `_region_maps_for`, and the tests patch both here.
_region_maps_for = region_maps_for
_regions_by_pmap_for = regions_by_pmap_for


class RoombaEdgeCoverageSensor(IRobotEntity, SensorEntity):
    """Ratio of edge cells to total cells in GridStore.

    F12d (v2.4.0) — a low ratio with high total coverage indicates the robot
    is over-cleaning the centre and under-covering room edges/walls.

    State: float 0.0–1.0 from the current grid or its last valid measurement.
    entity_category: DIAGNOSTIC.
    Unit: None (dimensionless ratio).
    """

    entity_description = SensorEntityDescription(
        key="recent_edge_coverage_ratio",
        name="Recent edge coverage ratio",
        translation_key="recent_edge_coverage_ratio",
        entity_registry_enabled_default=False,  # 4.8-3: rarely needed
    )

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = None
    _attr_suggested_display_precision = 3

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_recent_edge_coverage_ratio"

    @property
    def native_value(self) -> float | None:
        """Return the current or retained edge_coverage_ratio from GridStore."""
        gs = self._config_entry.runtime_data.grid_store
        if gs is None:
            return None
        return gs.edge_coverage_ratio()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        gs = self._config_entry.runtime_data.grid_store
        if gs is None:
            return {}
        attrs: dict[str, Any] = {
            "total_cells": gs.cell_count,
            "edge_depth_mm": 300,
        }
        # L6 (v2.6.0): ratio vs personal baseline (1.0 = on-par; <1 = below norm)
        rps = getattr(self._config_entry.runtime_data, "robot_profile_store", None)
        if rps is not None:
            current = self.native_value
            ratio = rps.coverage_ratio(current if isinstance(current, float) else None)
            if ratio is not None:
                attrs["coverage_vs_baseline"] = round(ratio, 3)
        return attrs

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "pose" in new_state


def _mission_elapsed_wall_sec(status: dict[str, Any] | None) -> float | None:
    """Seconds since the robot said this mission started, or None.

    `cleanMissionStatus.mssnStrtTm` is a unix timestamp the robot sets
    at mission start. Where it is present this beats any accumulation:
    no gaps to miss, no clamp to trip over, no dependence on how
    talkative the robot happens to be.

    None when absent, zero, or in the future -- a clock skew between
    robot and host would otherwise produce a negative elapsed and a
    progress bar running backwards.
    """
    import time  # noqa: PLC0415

    if not isinstance(status, dict):
        return None
    started = status.get("mssnStrtTm")
    if not isinstance(started, (int, float)) or started <= 0:
        return None
    elapsed = time.time() - float(started)
    # A day is longer than any mission; past that the timestamp is
    # stale rather than a running mission.
    return elapsed if 0 <= elapsed < 86400 else None


def _get_planned_room_order(data: Any) -> list[str]:
    """Resolve planned_room_order from lastCommand.regions in MQTT state.

    MP1 helper — reads the live MQTT state so planned order is available
    immediately at mission start without waiting for a cloud refresh.
    Returns an empty list when no room-select command was issued (whole-home).

    v2.6.3 — uses MissionStore.extract_rid() to handle all confirmed region
    key formats: {"region_id": ...} (Roomba+ app), {"rid": ...} (iRobot app /
    lewis 22.52.10+), and plain string (some firmware variants).

    v2.7.5 — falls back to mts.planned_rooms (set at mission start by
    set_mission_plan) when lastCommand.regions is temporarily empty or when
    cc.regions is unavailable mid-mission:
      * Lewis firmware can send cleanMissionStatus with a transitional
        lastCommand that has no regions field at inter-room boundaries.
      * The F4b cloud refresh triggered by a transient end-phase can leave
        active_pmap_id returning None, making cc.regions return [].
    Either path previously caused all tracker values to flip to unknown.
    """
    cc = getattr(data, "cloud_coordinator", None)
    if cc is None:
        # A PRIME ROBOT HAS NO CLOUD COORDINATOR, AND ITS PLAN IS IN THE
        # TIMER STORE (#280, @LasseBSJ). The plan is written there at the
        # mission's start, from Home Assistant or from the app's command,
        # with room names. Returning nothing here left every Prime
        # mission without a room list: `room_sequence` empty, no
        # per-room estimates (_prime_room_time_estimates was never
        # reached), and a remaining time taken from the average of whole
        # missions -- 76 minutes where the app said 11.
        #
        # NOT A LIST OF THE ROOMS ENTERED SO FAR. A mission without a plan
        # collects the rooms the timeline names (`rooms_from_positions`);
        # that is a record, not a forecast, and read as a plan it would
        # leave only the current room to count down.
        mts = getattr(data, "mission_timer_store", None)
        if mts is None or getattr(mts, "rooms_from_positions", False) is True:
            return []
        planned = getattr(mts, "planned_rooms", None)
        return [str(n) for n in planned] if isinstance(planned, list) else []
    reported = data.roomba.master_state.get("state", {}).get("reported", {})
    last_cmd = reported.get("lastCommand", {})

    from .mission_store import MissionStore as _MS
    # Not from a start at the robot's buttons (mission_command_regions).
    region_ids = [
        _MS.extract_rid(r)
        for r in mission_command_regions(
            reported.get("cleanMissionStatus"), last_cmd,
            getattr(data, "mission_command", None),
        )
        if _MS.extract_rid(r)
    ]
    mts = getattr(data, "mission_timer_store", None)
    if not region_ids:
        # lastCommand.regions temporarily empty — fall back to MTS snapshot.
        _LOGGER.debug(
            "_get_planned_room_order: lastCommand.regions empty, "
            "falling back to mts.planned_rooms=%s",
            getattr(mts, "planned_rooms", None) if mts else None,
        )
        if mts is not None and mts.planned_rooms:
            return list(mts.planned_rooms)
        return []

    # Every map, not just the active one -- see
    # `region_names_across_maps()` for why, and for the bug that made it
    # visible.
    #
    # AND THE COMMAND'S OWN MAP WINS A TIE. Region ids repeat across
    # maps: @ScenicSystemsLLC's favourite targeted map "Second Floor"
    # region 1 = Master Bedroom, while a one-room map whose region 1 is
    # "Primary Bathroom" was active. Without the hint the active map won
    # and the display named the wrong room, confidently, for eighty
    # minutes.
    #
    # `lastCommand.pmap_id` is what the robot was actually told, and it
    # is already read three lines above for the region ids themselves.
    #
    # AND EACH REGION BY ITS TYPE (4.5.0): a zone and a room may share a
    # number. CommandRegionNames looks up a zone among zones and a room
    # among rooms, on the command's map first; the planned order and the
    # mission's names now come from the same lookup.
    _command = mission_command(last_cmd, getattr(data, "mission_command", None))
    _pmap = _command.get("pmap_id") if isinstance(_command, dict) else None
    _lookup = CommandRegionNames(cc, str(_pmap) if _pmap else last_cmd.get("pmap_id"))
    _regions = [
        r for r in mission_command_regions(
            reported.get("cleanMissionStatus"), last_cmd,
            getattr(data, "mission_command", None),
        )
        if _MS.extract_rid(r)
    ]
    result = [n for n in (_lookup.name(r) for r in _regions) if n]

    # v2.9.0 — region_ids had entries, but not all of them resolved via
    # cc.regions (id_to_name). The pre-v2.9.0 fallback only triggered when
    # `result` was COMPLETELY empty, missing the case where it's a PARTIAL
    # match (e.g. region_ids=["21","25"] but cc.regions is mid-refresh and
    # only resolves "21" — result=["Corridoio"], non-empty, no fallback
    # triggered). A genuine 2-room mission's planned_order would then
    # silently shrink to 1 room mid-mission, corrupting every
    # elapsed/estimate calculation derived from it (mission_progress,
    # current_room/next_room, estimated_remaining_min) — a strong candidate
    # for Thonno's "progress reset" report, since phase stayed "run" the
    # whole time in his capture (ruling out every phase-based mechanism
    # already investigated). Logged at debug so the next capture confirms
    # or refutes this directly instead of guessing again.
    if len(result) != len(region_ids):
        _LOGGER.debug(
            "_get_planned_room_order: PARTIAL resolution — "
            "region_ids=%s resolved=%s (cc.regions stale/mid-refresh?). "
            "mts.planned_rooms=%s",
            region_ids, result,
            getattr(mts, "planned_rooms", None) if mts else None,
        )
        if mts is not None and mts.planned_rooms:
            return list(mts.planned_rooms)
    return result


def _prime_room_time_estimates(
    config_entry: Any, planned_order: list[str]
) -> list[int | None]:
    """Per-room estimates in seconds, from the Prime time-estimates call.

    MATCHED BY ROOM NAME, because the planned order is names and the
    estimates are keyed by region id. The schedule coordinator already
    keeps that mapping for the switch labels, so this reuses it rather
    than building a second one that could disagree.

    A room with no usable estimate contributes None rather than a
    substitute, and the caller already knows what to do with that: the
    progress sensor treats an incomplete plan as no answer, which is the
    right outcome. A percentage built on half the rooms would be
    confidently wrong.
    """
    estimates = getattr(config_entry.runtime_data, "prime_time_estimates", None)
    if not isinstance(getattr(estimates, "by_region", None), dict):
        # NO CLOUD ESTIMATES IS THE CASE OUR OWN MEASUREMENTS EXIST FOR.
        #
        # This returned early, and the fallback to what we measured
        # ourselves sat further down -- so the one situation it was
        # built for never reached it. A robot in auto pass mode gets no
        # cloud estimate by design, which is exactly when the
        # measurement matters.
        #
        # @ScenicSystemsLLC measured Guest Bathroom three times across
        # three missions -- 232s, 220s, 197s, each logged as "kept for
        # next time" -- and every run still began with
        # `estimates=[None, None]`. He ran the same pairing three times
        # to rule out a timing fluke.
        #
        # SAME SHAPE AS THE FAULT BEFORE IT: a fallback behind a guard
        # the affected case never passes. That is twice in two releases.
        # Rounded: the caller's contract is whole seconds, and a
        # measurement is not precise enough for the fraction to mean
        # anything.
        return [
            int(_seconds) if (_seconds := cached_room_seconds(
                config_entry, str(room_name))) else None
            for room_name in planned_order
        ]

    coordinator = getattr(
        config_entry.runtime_data, "prime_schedule_coordinator", None
    )
    # REGION IDS FIRST, NAMES ONLY AS A FALLBACK.
    #
    # The estimates are indexed by region id and so are the schedules --
    # matching them through names was a detour that fails on a room
    # without one. @DaRealGuGu's region 11 has no name in its map
    # metadata while the other three do, and one room without an
    # estimate discards the whole calculation, so a single nameless room
    # would have left mission progress permanently blank.
    room_names = getattr(coordinator, "room_names", None) or {}
    by_name = {
        str(name).lower(): str(rid) for rid, name in room_names.items() if name
    }

    command_params = _prime_command_params(config_entry)
    out: list[int | None] = []
    for room_name in planned_order:
        # The planned order may already be ids; if it is, use them
        # directly rather than looking for a name that will not match.
        key = str(room_name or "")
        # `estimates` is Optional -- a robot the cloud has no timing for
        # yields no per-room estimate, which is the same answer an
        # unmatched name gives.
        by_region = estimates.by_region if estimates is not None else {}
        rid = key if key in by_region else by_name.get(key.lower())
        best = (
            _estimate_for_mission(by_region.get(rid) or [], command_params.get(rid))
            if rid else None
        )
        # Our own figure first once it rests on three runs, as on
        # Classic (4.9.0, #286).
        own = trusted_room_seconds(_profile_cache(config_entry), key, None)
        if own:
            out.append(int(own))
            continue
        if best is None or not best.is_confident or best.seconds is None:
            out.append(None)
            continue
        out.append(int(best.seconds))
    return out


def _profile_cache(config_entry: Any) -> dict[str, float]:
    profile = getattr(config_entry.runtime_data, "robot_profile_store", None)
    cache = getattr(profile, "room_estimate_cache", None)
    return cache if isinstance(cache, dict) else {}


def _prime_command_params(config_entry: Any) -> dict[str, dict[str, Any]]:
    """The cleaning parameters of each room in the robot's last command.

    A Prime command carries them per region: `{"region_id": "14",
    "params": {"operatingMode": 2, "suctionLevel": 2, "twoPass": false}}`
    (@LasseBSJ's diagnostics, #280). Empty where the command has none.
    """
    try:
        last = prime_last_command(config_entry.runtime_data)
    except Exception:  # noqa: BLE001 -- an estimate is not worth an error
        return {}
    out: dict[str, dict[str, Any]] = {}
    for region in (last.get("regions") if isinstance(last, dict) else None) or []:
        if not isinstance(region, dict):
            continue
        rid = region.get("region_id") or region.get("id")
        params = region.get("params")
        if rid is not None and isinstance(params, dict) and params:
            out[str(rid)] = dict(params)
    return out


def _estimate_for_mission(estimates: list[Any], params: dict[str, Any] | None) -> Any:
    """The room's estimate for the settings this mission cleans with (#280).

    THE FIRST ESTIMATE IS NOT THE MISSION'S. iRobot sends one estimate per
    set of cleaning settings, 36 per room on @LasseBSJ's robot, in an order
    of its own. Taking the first gave 588, 750 and 808 seconds for three
    rooms the mission's settings put at 294, 375 and 202: 36 minutes where
    the app said 15.

    Matched on the settings the estimates know (a key they never carry,
    such as `noAutoPasses`, is left out of the match); the closest set
    wins (TimeEstimates.best). Without settings, or with none matching,
    the first confident estimate, as before.
    """
    from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

    if params:
        known = {
            str(k) for e in estimates for k in (getattr(e, "params", None) or {})
        }
        wanted = {k: v for k, v in params.items() if k in known}
        if wanted:
            matched = TimeEstimates.best(estimates, **wanted)
            if matched is not None:
                return matched
            _LOGGER.debug(
                "roomba_plus: no time estimate for the settings %s; first "
                "confident one used", sorted(wanted),
            )
    return TimeEstimates.best(estimates)


def _estimate_cache_key(region_id: str, params: dict[str, Any] | None) -> str:
    """One cache slot per room AND parameter set.

    The cloud holds a separate estimate for each set of cleaning
    parameters, and they differ by up to a factor of two for the same
    room. Keyed by room alone, a cached value would be handed back for
    the wrong pass count without anything saying so.
    """
    items = sorted((str(k), str(v)) for k, v in (params or {}).items())
    return f"{region_id}|" + ",".join(f"{k}={v}" for k, v in items)


def remember_confident_estimates(config_entry: Any) -> int:
    """Store every confident estimate the cloud currently offers.

    WHY KEEP THEM AT ALL: the response is fetched once at setup and held
    in memory. @ScenicSystemsLLC had `GOOD_CONFIDENCE` estimates for his
    rooms in the morning and none by the evening, on the same robot and
    the same rooms -- the figures were used and discarded.

    Returns how many were stored, for the caller to log.
    """
    estimates = getattr(config_entry.runtime_data, "prime_time_estimates", None)
    by_region = getattr(estimates, "by_region", None)
    profile = getattr(config_entry.runtime_data, "robot_profile_store", None)
    if not isinstance(by_region, dict) or profile is None:
        return 0

    cache = getattr(profile, "room_estimate_cache", None)
    if cache is None:
        return 0

    stored = 0
    for region_id, candidates in by_region.items():
        for est in candidates or []:
            seconds = getattr(est, "seconds", None)
            if not getattr(est, "is_confident", False) or not seconds:
                continue
            cache[_estimate_cache_key(str(region_id), getattr(est, "params", None))] = (
                float(seconds)
            )
            stored += 1
    return stored


def cached_room_seconds(config_entry: Any, region_id: str) -> float | None:
    """The shortest remembered estimate for a room, across parameter sets.

    Same reasoning as `shortest_plausible_room_seconds()`: this feeds a
    gate, and a gate wants the point past which "enough time" can be
    true at all. Which parameter set the robot will choose is not known
    in Auto mode, so the shortest remembered one is the honest floor.
    """
    profile = getattr(config_entry.runtime_data, "robot_profile_store", None)
    cache = getattr(profile, "room_estimate_cache", None) or {}
    prefix = f"{region_id}|"
    # COUNTS ARE NOT DURATIONS. A measured entry stores how many runs it
    # averages alongside the average itself, and both live under the
    # same room prefix. Without this filter a count of 3 would be read
    # as a three-second room and win the `min()` outright.
    seconds = [
        v for k, v in cache.items()
        # The spread's sums too (4.6.0, room_times.STAT_SUFFIXES).
        if k.startswith(prefix) and v > 0 and not k.endswith(STAT_SUFFIXES)
    ]
    return min(seconds) if seconds else None


def shortest_plausible_room_seconds(
    config_entry: Any, planned_order: list[str]
) -> list[float | None]:
    """Lower-bound per-room seconds, for a GATE and nothing else.

    `_compute_room_time_estimates()` deliberately returns None where the
    cloud is not confident: a progress percentage or a remaining-minutes
    figure built on a poor estimate looks exactly as authoritative as
    one built on a good estimate, and that is worse than showing
    nothing.

    A GATE WANTS THE OPPOSITE. The room-advance check asks "has enough
    time passed in this room", and the answer it needs is a floor, not a
    forecast. Refusing to answer means refusing the advance -- which is
    how @ScenicSystemsLLC's display sat on the first room for a whole
    mission.

    So this reads the same data with a different question. Each region
    carries one estimate PER SET OF CLEANING PARAMETERS, and in Auto
    pass mode the robot picks a set during the mission from the dirt it
    finds -- nothing can choose in advance, and averaging is wrong
    (eighteen minutes under one set, thirty-four under another in the
    vendor's own sample). The SHORTEST is the point past which "enough
    time" can be true at all.

    Confidence is not required here. An unconfident lower bound still
    beats a whole-house mission average divided by the rooms in this
    mission, which is what this replaces -- 10.7 hours on one robot,
    which no elapsed time could ever exceed.
    """
    estimates = getattr(config_entry.runtime_data, "prime_time_estimates", None)
    by_region = getattr(estimates, "by_region", None)
    if not isinstance(by_region, dict) or not by_region:
        # THE SAME EARLY RETURN AS THE DISPLAY LOOKUP, eighty lines up,
        # and it hides the same fallback.
        #
        # This one feeds the transition GATE rather than the display, so
        # in auto pass mode the gate fell through to a whole-house mean
        # while real measurements of these rooms sat in the cache the
        # tail of this function already reads.
        #
        # THIRD TIME FOR THIS SHAPE: a fallback behind a guard the
        # affected case never passes -- `cleaned_in_room`, the display
        # estimate, and now the gate estimate. Found by searching for
        # the pattern rather than by waiting for the next report.
        return [
            cached_room_seconds(config_entry, str(room_name))
            for room_name in planned_order
        ]

    coordinator = getattr(
        config_entry.runtime_data, "prime_schedule_coordinator", None
    )
    room_names = getattr(coordinator, "room_names", None) or {}
    by_name = {
        str(name).lower(): str(rid)
        for rid, name in room_names.items()
        if name
    }

    out: list[float | None] = []
    for room_name in planned_order:
        key = str(room_name)
        rid = key if key in by_region else by_name.get(key.lower())
        seconds = [
            float(e.seconds)
            for e in (by_region.get(rid) or [] if rid else [])
            if getattr(e, "seconds", None) is not None
        ]
        if seconds:
            out.append(min(seconds))
            continue
        # NOTHING LIVE -- FALL BACK TO WHAT THE CLOUD SAID LAST TIME.
        #
        # The estimates are fetched once at setup and held in memory, so
        # a robot that had them this morning can have none this evening
        # (@ScenicSystemsLLC, same rooms, same day). A remembered figure
        # for the right room beats a whole-house average every time.
        # CLOUD FIRST, THEN OUR OWN MEASUREMENT.
        #
        # What we measured is keyed by room NAME, because that is all
        # the mission store carries when a room finishes -- it has no
        # region ids. The cloud entries are keyed by region id, so both
        # live in the same dict without colliding.
        #
        # Order matters and this is the honest one: a cloud estimate for
        # this room is a better figure than one run of our own. But a
        # measurement of THIS room beats the whole-house mean that
        # follows, which is what a robot in auto pass mode gets today --
        # 5.9 hours per room on a two-room mission (@ScenicSystemsLLC).
        _cached = cached_room_seconds(config_entry, rid) if rid else None
        if _cached is None:
            _cached = cached_room_seconds(config_entry, str(room_name))
        out.append(_cached)
    return out


def why_no_room_estimates(config_entry: Any) -> str:
    """Which of the two reasons applies, named rather than listed.

    The log said "Auto pass mode OR insufficient cloud confidence" and
    left the reader to guess. They are different problems with different
    answers: Auto means no estimate CAN be chosen, because the robot has
    not decided which pass count it will use; low confidence means the
    estimate exists and the cloud does not trust it yet.

    @ScenicSystemsLLC's mission fell into one of them and his log cannot
    say which, so neither could I -- and a cache of past estimates only
    helps one of the two cases.

    THE TWO GENERATIONS REACH IT DIFFERENTLY. Classic reads the pass
    mode out of `lastCommand`, Prime out of the estimate's own
    confidence flag, so the answer has to be worked out per generation
    rather than shared.
    """
    cc = getattr(config_entry.runtime_data, "cloud_coordinator", None)

    if cc is not None:
        data = config_entry.runtime_data
        reported = (
            data.roomba.master_state.get("state", {}).get("reported", {})
            if getattr(data, "roomba", None) is not None else {}
        )
        last_regions = [
            r for r in mission_command_regions(
                reported.get("cleanMissionStatus"), reported.get("lastCommand"),
                getattr(data, "mission_command", None),
            )
            if isinstance(r, dict) and r.get("params")
        ]
        if last_regions:
            if not any(
                r["params"].get("noAutoPasses") for r in last_regions
            ):
                return "auto pass mode (no per-room estimate exists)"
            return "no confident estimate for these rooms yet"
        return "the last command carried no regions to read a pass mode from"

    estimates = getattr(
        config_entry.runtime_data, "prime_time_estimates", None
    )
    by_region = getattr(estimates, "by_region", None)
    if not isinstance(by_region, dict):
        return "no time-estimates response cached for this robot"
    if not by_region:
        return "the time-estimates response was empty"
    return "no confident estimate for these rooms yet"


def _compute_room_time_estimates(
    config_entry: Any, planned_order: list[str]
) -> list[int | None]:
    """Return per-room time estimates (seconds) in planned order.

    Reads from cloud_coordinator.regions[*].time_estimates (TE1). Returns
    None for any room where confidence < GOOD_CONFIDENCE or pass mode is
    Auto (no estimate available at runtime for Auto).

    Module-level (not class-bound) so it can be called from callbacks.py at
    mission start to wire MissionTimerStore.room_estimates_sec — see v2.8.0
    AUTO-ADVANCE-ROOM. Originally a method on RoombaMissionProgress only.
    """
    cc = config_entry.runtime_data.cloud_coordinator
    if cc is None:
        # PRIME HAS ITS OWN SOURCE, and having none was why
        # mission_progress read "unknown" on every Prime robot: this
        # returned nothing but a list of Nones, and the sensor has no
        # percentage to compute without estimates.
        #
        # `/v1/time-estimates` is the Prime equivalent of what the cloud
        # coordinator provides on Classic -- per-room predictions from
        # the robot's own history, fetched once at setup.
        return _prime_room_time_estimates(config_entry, planned_order)

    # v2.7.5 (TP-EST-FIX): per-room params in lastCommand.regions take
    # priority over cleanMissionStatus global fields. cleanMissionStatus
    # reflects the robot's global default, which stays at the device-level
    # setting even when a room-clean mission is started with explicit per-
    # region twoPass/noAutoPasses params. Reading from the wrong source
    # caused two-pass missions to be estimated at one-pass durations.
    # THROUGH THE PRIME FALLBACK -- and it recovers less than it looks.
    #
    # The comment above records a fix from the Classic side: per-room
    # params must win over the global default, or a two-pass mission is
    # estimated at one-pass durations. On a Prime entry
    # `roomba_reported_state()` returns {}, so `last_regions` was empty
    # and that fix was inert -- the same wrong estimate, reached a
    # different way.
    #
    # Prime carries `lastCommand` on rw-software with three scalar
    # fields and NO `regions`. So this yields an honest empty answer
    # rather than a wrong one; per-room pass counts stay unavailable on
    # Prime until something carries them.
    reported = config_entry.runtime_data.roomba_reported_state()
    last_cmd = prime_last_command(config_entry.runtime_data)
    last_regions = [
        r for r in (last_cmd.get("regions") or [])
        if isinstance(r, dict) and r.get("params")
    ]
    if last_regions:
        has_no_auto = any(r["params"].get("noAutoPasses") for r in last_regions)
        has_two_pass = any(r["params"].get("twoPass") for r in last_regions)
        if not has_no_auto:
            pass_key = None          # Auto — no reliable per-room estimate
        elif has_two_pass:
            pass_key = "two_pass_sec"
        else:
            pass_key = "one_pass_sec"
    else:
        # Fallback: read from cleanMissionStatus global fields.
        #
        # ALSO THROUGH THE PRIME SHADOW. This is the branch a Prime robot
        # always lands in, since its lastCommand carries no regions -- so
        # reading the global defaults from a dict that is empty by design
        # meant every Prime estimate used the hardcoded fallbacks below,
        # not the robot's own settings.
        # TOP LEVEL FIRST -- that is where these actually live.
        #
        # Every diagnostics download we have carries `noAutoPasses` and
        # `twoPass` as top-level keys of `reported`, never inside
        # `cleanMissionStatus`: three robots, three generations, none
        # nested. `button.py` and `room_cleaning.py` both read them from
        # the top level; this was the only place that did not.
        #
        # The effect was silent: the lookup missed, the defaults said
        # single-pass, and every two-pass mission got estimates roughly
        # half the size it needed -- but only once `lastCommand` had
        # been overwritten by a later command, so it looked intermittent.
        # @Thonno's mission had `lastCommand: querydock` by the time it
        # mattered.
        #
        # cleanMissionStatus is kept as a second place to look rather
        # than dropped: no robot has been seen carrying them there, and
        # removing a lookup nobody has disproved would be a guess in the
        # other direction.
        _cms = (reported.get("cleanMissionStatus") or {}) or _prime_pass_settings(
            config_entry.runtime_data
        )
        _passes = reported if "noAutoPasses" in reported else _cms
        noap = _passes.get("noAutoPasses", True)
        two_pass = _passes.get("twoPass", False)
        if not noap:
            pass_key = None
        elif two_pass:
            pass_key = "two_pass_sec"
        else:
            pass_key = "one_pass_sec"

    # Our own measurements, and the mode they are read in (4.2.15).
    _profile = getattr(config_entry.runtime_data, "robot_profile_store", None)
    _cache = getattr(_profile, "room_estimate_cache", None) or {}
    _mode = current_cleaning_mode(reported)
    # Docked, a robot reports no mode; its runs are kept under what it is
    # (a vacuum vacuums), as callbacks.py learns them.
    _trust_mode = _mode or robot_default_mode(reported)

    # Build name→estimates map from coordinator
    region_map: dict[str, dict[str, Any]] = {}
    for region in cc.regions:
        name = region.get("name", "")
        if name:
            region_map[name.lower()] = region.get("time_estimates") or {}

    result: list[int | None] = []
    for room_name in planned_order:
        # Bug-hunt: room_name can theoretically be None/empty if a future
        # caller builds planned_order differently than callbacks.py's
        # current name-resolution chain (which always falls back to a
        # string). (room_name or "") avoids an AttributeError crash on
        # .lower() rather than relying on that invariant holding forever.
        est = region_map.get((room_name or "").lower(), {})
        _cloud = est.get(pass_key) if pass_key is not None else None
        # THE THIRD PLACE THAT READS OUR OWN MEASUREMENTS.
        #
        # Three lookups answer "how long does this room take", and the
        # fallback to what we measured ourselves went into two of
        # them. This one serves robots WITH cloud credentials and only
        # ever asked the cloud -- so a room the cloud has no figure
        # for stayed None even with a real measurement on file.
        #
        # @Thonno's log showed both halves in one mission:
        #
        #   measured Bagno principale at 665s, kept for next time
        #   measured Corridoio at 510s, kept for next time
        #   ...
        #   estimates=[None, None, 1900]
        #
        # Measured, kept, never read. His countdown then worked from
        # one room's figure applied to all three and ran out early.
        #
        # THIRD INSTANCE IN THREE RELEASES. Repairing one branch and
        # leaving its siblings is the mistake this keeps being.
        # OUR OWN FIGURE FIRST once it rests on three runs (4.9.0): the
        # cloud's is one per room and parameter set, and was a third short
        # to almost double across the recordings (#286).
        _own = trusted_room_seconds(_cache, str(room_name), _trust_mode)
        if _own:
            result.append(int(_own))
        elif _cloud:
            result.append(_cloud)
        else:
            # Whole seconds, as the cloud figures are: a measurement is
            # not precise enough for the fraction to carry meaning.
            #
            # IN THIS MISSION'S MODE FIRST (4.2.15): a mop run is
            # estimated from mop runs where there are any. The gate's
            # floor (cached_room_seconds) keeps taking the smallest.
            _measured = measured_room_seconds(_cache, str(room_name), _mode)
            result.append(int(_measured) if _measured else None)

    # A ROOM NOT MEASURED YET GETS A TYPICAL ROOM (4.2.15), from every
    # room this robot has been measured in -- in this mode where it can.
    # Without it the only figure left was the average of whole missions,
    # one-room runs and whole-house runs alike: @ScenicSystemsLLC's
    # Braava showed 99 % after an hour of a five-room mop run.
    if any(r is None for r in result):
        _typical = typical_room_seconds(_cache, _mode)
        if _typical:
            result = [r if r is not None else int(_typical) for r in result]
    return result


def whole_home_rooms(config_entry: Any) -> list[str]:
    """The rooms a run that names none cleans: the active map's rooms
    (Classic, by name, as the estimates are looked up), or the Prime
    robot's rooms by region id."""
    data = config_entry.runtime_data
    cc = getattr(data, "cloud_coordinator", None)
    if cc is not None:
        return [
            str(region["name"]) for region in (getattr(cc, "regions", None) or [])
            if isinstance(region, dict) and region.get("name")
        ]
    coordinator = getattr(data, "prime_schedule_coordinator", None)
    names = getattr(coordinator, "room_names", None)
    return [str(rid) for rid in names] if isinstance(names, dict) else []


def whole_home_estimate_sec(config_entry: Any) -> float | None:
    """What a run that names no rooms takes (4.9.0, #286).

    Its rooms and the fixed time per mission, where every room has a
    figure; else the mean of this robot's whole-home runs without their
    recharges; else, as before, the mean of all its missions -- one-room
    runs and recharges mixed in, which put @djdelorie's whole-home run a
    third done when it had hardly started.
    """
    data = config_entry.runtime_data
    rooms = whole_home_rooms(config_entry)
    if rooms:
        estimates = _compute_room_time_estimates(config_entry, rooms)
        if estimates and all(e for e in estimates):
            return float(sum(estimates)) + overhead_sec(data)  # type: ignore[arg-type]
    profile = getattr(data, "robot_profile_store", None)
    whole = getattr(profile, "whole_home_mean_sec", None)
    if isinstance(whole, (int, float)) and not isinstance(whole, bool) and whole > 0:
        return float(whole)
    mean = getattr(profile, "mission_duration_mean_sec", None)
    if isinstance(mean, (int, float)) and not isinstance(mean, bool) and mean > 0:
        return float(mean)
    return None


# ── MP1 — Mission Progress sensor ─────────────────────────────────────────────

def _prime_pass_settings(data: Any) -> dict[str, Any]:
    """The global two-pass settings, in the wire shape the caller reads.

    NOT FROM `cleanMissionStatus`. The first draft of this helper read
    them there, mirroring the Classic shape -- and the library's
    `CleanMissionStatus` has no such fields, so it returned two Nones
    and would have looked like "the robot reports nothing".

    On Prime they live in `rw-settings` as `noAutoPasses` and `twoPass`,
    which is also where the six settings controls read them. Confirmed
    from a real dump.

    Returned as wire keys rather than model attributes because the
    caller reads wire keys, and translating twice is one more place for
    the two to drift apart."""
    coordinator = getattr(data, "prime_status_coordinator", None)
    if coordinator is None or coordinator.data is None:
        return {}
    raw = coordinator.data.get("rw-settings")
    if not isinstance(raw, dict):
        return {}
    reported = raw.get("state", {}).get("reported") if "state" in raw else raw
    if not isinstance(reported, dict):
        return {}
    return {
        key: reported[key]
        for key in ("noAutoPasses", "twoPass")
        if key in reported
    }


def _mission_phase(data: Any) -> str:
    """The mission phase, from whichever tier is actually reporting one.

    Classic robots report it in master_state. CLOUD_ONLY/Prime entries
    return ``{}`` from ``roomba_reported_state()`` BY DESIGN (see its
    docstring: no master_state-shaped translation exists for V4) -- so a
    phase read through the Classic shape is ``""`` for the life of the
    entry, and every caller that GATES on it is closed on Prime forever.

    THAT WAS `mission_progress` ON A ROBOT WHERE EVERYTHING ELSE WORKED.
    @utkjmitch's Y351020 mid-mission: timer store with `mission_id`,
    `elapsed_run_min` 10.7, `estimated_remaining_min` 42 against a
    persisted 52.2-minute mean -- all three rendering as attributes, and
    the state `unknown` for fifty minutes. Zero `mission_progress:`
    debug lines in the log, because `native_value` returned at the phase
    gate before its first debug call. The attributes read the same dead
    phase and simply did not gate on it.

    Three fixes were needed and this was the third: storage (a32),
    the estimates fetch (a32), and the gate.

    The fallback reads ``ro-currentstate`` -- the same shadow document
    the prime coordinator feeds the mission timer store from, so the gate
    and the data it guards move together. Classic is read FIRST and
    returned when non-empty: a LOCAL entry never reaches the fallback and
    behaves exactly as before.

    SEVEN OTHER SITES READ THE PHASE THIS WAY. Two are fixed here; see
    services.py's advance_room guard for the one that fails OPEN rather
    than closed.
    """
    state = data.roomba_reported_state()
    phase = (state.get("cleanMissionStatus") or {}).get("phase", "")
    if phase:
        return str(phase)
    status = getattr(prime_current_state(data), "clean_mission_status", None)
    return str(getattr(status, "phase", None) or "")


def shown_room_index(config_entry: Any) -> int | None:
    """Which of the mission's planned rooms is shown as the current one
    (4.9.1, Card I38), None when that is not one of them.

    The room a person sees and skips. Room tracking's own index can be
    behind it: where the room is an estimate, the clock moves the display
    and not the index.
    """
    mts = getattr(config_entry.runtime_data, "mission_timer_store", None)
    rooms = getattr(mts, "planned_rooms", None)
    index = getattr(mts, "current_room_idx", None)
    if not isinstance(rooms, list) or not rooms:
        return None
    shown = _resolve_smart_tier_room_state(config_entry).get("current_room")
    if isinstance(index, int) and 0 <= index < len(rooms) and shown in (None, rooms[index]):
        return index
    return rooms.index(shown) if rooms.count(shown) == 1 else None


def _resolve_smart_tier_room_state(config_entry: Any) -> dict[str, Any]:
    """Resolve current_room/next_room/elapsed/estimated_remaining_min for a
    SMART-tier robot's active mission.

    v2.9.0 — EXTRACTED from RoombaMissionProgress.extra_state_attributes
    (was inline there since v2.7.2/MP-ELAPSED-FIX) into a shared,
    module-level function so RoombaDeviceTracker can use the EXACT same
    room resolution — current_room shown by the device tracker and by
    mission_progress must always agree; two separately-maintained copies
    of this logic would risk drifting apart over time as either one gets
    tweaked independently.

    Prefers the estimate-based room when the calculation succeeds (all
    per-room estimates available and elapsed within range); falls back to
    MissionTimerStore's own current_room/next_room when no per-room
    estimates exist (e.g. Auto pass mode — see the v2.9.0 AUTO-ADVANCE-ROOM
    Auto-mode fallback fix for why that's now far less restrictive than
    it used to be).
    """
    data = config_entry.runtime_data
    phase = _mission_phase(data)
    mts = data.mission_timer_store
    if mts is None or mts.mission_id is None:
        return {}

    planned_order: list[str] = _get_planned_room_order(data)
    # v2.9.0 — elapsed is now (mission_duration_min - recharge_min) * 60,
    # i.e. wall-clock time since mission start MINUS robot-confirmed
    # recharge minutes (hmMidMsn/rechrgM, F4e) and the time it stood
    # still (#337) — no time-based gap clamp.
    # Falls back to the old live-delta clamp-based calculation only for a
    # mission that was already in progress when this code shipped (its
    # mission_started_wall_ts is 0 since that field didn't exist yet) —
    # this fallback naturally stops mattering once that one mission ends.
    effective_min = mts.effective_elapsed_min
    elapsed = (
        effective_min * 60 if effective_min is not None
        else RoombaMissionProgress._elapsed_sec(mts, phase)
    )
    estimates = (
        _compute_room_time_estimates(config_entry, planned_order)
        if planned_order else []
    )

    # Determine current and next room from elapsed
    current_room: str | None = None
    next_room: str | None = None
    estimated_remaining_min: int | None = None

    # Filtered rather than checked -- ninth instance of this shape
    # today. `all(e is not None ...)` proves the list is clean without
    # narrowing it, so every read below still saw Optionals.
    known = [e for e in (estimates or []) if e is not None]
    if planned_order and estimates and len(known) == len(estimates):
        cumulative = 0
        for i, est in enumerate(estimates):
            assert est is not None
            if elapsed < cumulative + est:
                current_room = planned_order[i]
                next_room = planned_order[i + 1] if i + 1 < len(planned_order) else None
                # `known` is the narrowed list built above; `estimates`
                # still reads as holding Optionals.
                remaining_sec = (cumulative + est - elapsed) + sum(
                    known[j]
                    for j in range(i + 1, len(known))
                )
                estimated_remaining_min = max(0, round(remaining_sec / 60))
                break
            cumulative += est
        else:
            # All rooms elapsed — in final room
            # THE CLOCK RAN PAST THE WHOLE ESTIMATE, and the tracker
            # knows where the robot actually is.
            #
            # This loop asks the estimates which room the elapsed time
            # falls into. Once elapsed exceeds their sum no room
            # matches, and everything below fell through to a
            # whole-house mean that was also exceeded -- so the
            # countdown read 0 while three of four rooms were done and
            # the fourth had not started.
            #
            # @Thonno hit this because 4.2.7 works: his measured room
            # times replaced a generous average with real, shorter
            # figures, so the mission outran its own estimate. A fix
            # creating the conditions for the next one.
            #
            # SIXTH TIME FOR THIS SHAPE -- an observation exists and
            # the code re-derives it from a forecast. The room
            # display, the percentage, the gate estimate, and now the
            # countdown. The percentage learned it in 4.2.8; this is
            # its sibling.
            current_room = planned_order[-1]
            _idx = int(getattr(mts, "current_room_idx", 0) or 0)
            if 0 <= _idx < len(planned_order):
                current_room = planned_order[_idx]
                next_room = (
                    planned_order[_idx + 1]
                    if _idx + 1 < len(planned_order) else None
                )
                _in_room = float(
                    getattr(mts, "time_in_current_room_sec", 0.0) or 0.0
                )
                _this_room = float(
                    getattr(mts, "expected_room_sec", 0.0) or 0.0
                ) or (known[_idx] if _idx < len(known) else 0.0)
                remaining_sec = max(0.0, _this_room - _in_room) + sum(
                    known[j] for j in range(_idx + 1, len(known))
                )
                estimated_remaining_min = max(0, round(remaining_sec / 60))

    # THE POSITION SAYS WHERE THE ROBOT IS (4.4.0, @frnchfrgg). Where the
    # robot's position placed it in a room this mission (position_room,
    # MissionTimerStore.enter_room), that room is shown -- in the
    # robot's order, not the plan's -- and the clock above only counts
    # down what is left: the rest of this room and the rooms not yet
    # entered.
    _by_position = False
    _follows = False
    _visited = getattr(mts, "visited_rooms", None)
    _rooms = getattr(mts, "planned_rooms", None)
    _idx_now = getattr(mts, "current_room_idx", None)
    if (
        isinstance(_visited, list) and _visited
        and isinstance(_rooms, list)
        and isinstance(_idx_now, int) and 0 <= _idx_now < len(_rooms)
    ):
        _follows = True
        # FOLLOWED, AND NOT ALWAYS FROM A POSITION (4.9.1, Card I38): a
        # skip marks rooms and moves on without one. Then the clock counts
        # on from there, as it did before the skip: a robot that reports
        # neither positions nor drives would show the room after the
        # skipped one until the end.
        _by_position = getattr(mts, "room_from_position", False) is True
        _by_name = dict(zip(planned_order, estimates or []))
        _left = [
            name for i, name in enumerate(_rooms)
            if i not in _visited and i != _idx_now
        ]
        current_room = _rooms[_idx_now]
        _in_room = float(getattr(mts, "time_in_current_room_sec", 0.0) or 0.0)
        while (
            not _by_position and _left
            and (_est := _by_name.get(current_room)) is not None and _in_room >= _est
        ):
            _in_room -= float(_est)
            current_room = _left.pop(0)
        next_room = (
            None if getattr(mts, "rooms_from_positions", False) is True
            else (_left[0] if _left else None)
        )
        _rest = [_by_name.get(name) for name in _left]
        _this = _by_name.get(current_room)
        if _this is not None and all(e is not None for e in _rest):
            estimated_remaining_min = max(0, round(
                (max(0.0, float(_this) - _in_room) + sum(float(e) for e in _rest if e is not None))
                / 60
            ))
        else:
            estimated_remaining_min = None

    # NEVER BEHIND AN OBSERVED ROOM CHANGE (4.2.15). Room times now come
    # from every mission, so the clock-based room above applies to far
    # more robots than before -- including ones whose room tracking has
    # SEEN the robot move on (a travel signal). The clock may still run
    # ahead of the tracker, as it always could; it may not show a room
    # the robot has been seen to leave.
    if (
        not _follows
        and current_room is not None
        and getattr(mts, "room_progress_observed", False) is True
    ):
        _seen = int(getattr(mts, "current_room_idx", 0) or 0)
        if current_room in planned_order and planned_order.index(current_room) < _seen < len(planned_order):
            current_room = planned_order[_seen]
            next_room = planned_order[_seen + 1] if _seen + 1 < len(planned_order) else None

    # THE LAST ROOM A POSITION CONFIRMED, NO LONGER FOLLOWED (4.8.1, #283,
    # @cwar36). When positions stop, the room the robot was last seen in
    # stays on display: a whole-home run has no plan to move on to. It was
    # still labelled `position`, half an hour after the last one arrived,
    # and an automation following the robot had no way to tell.
    _tracker = getattr(data, "position_room", None)
    _last_position = (
        _by_position
        and isinstance(_tracker, PositionRoomTracker)
        and _tracker.last_in_room is not None
        and _tracker.current == current_room
        and not _tracker.active()
    )

    if estimated_remaining_min is None:
        # v2.9.0 — fallback for whenever the per-room estimate calculation
        # above didn't produce a value: no planned_order at all, OR a
        # planned_order with one or more None per-room estimates (e.g. Auto
        # pass mode, where TE1 cloud data has no per-room times at all —
        # confirmed via Thonno's field report). Mirrors native_value()'s
        # same fallback rather than leaving estimated_remaining_min (and
        # therefore the whole "Unknown" percentage) stuck for the entire
        # mission whenever per-room estimates aren't available.
        # A run that names no rooms against the whole home, as
        # native_value() measures it (4.9.0, #286).
        if not planned_order:
            whole_sec = whole_home_estimate_sec(config_entry) or 0.0
        else:
            rps = getattr(data, "robot_profile_store", None)
            whole_sec = rps.mission_duration_mean_sec if rps is not None else 0
        if whole_sec > 0:
            estimated_remaining_min = max(0, round((whole_sec - elapsed) / 60))

    return {
        # Prefer estimate-based room when the calculation succeeded (all
        # estimates available and elapsed > 0). MTS value is the fallback
        # for when no per-room estimates exist.
        "current_room": current_room if current_room is not None else mts.current_room,
        "next_room":    next_room    if current_room is not None else mts.next_room,
        # HOW THIS ROOM WAS ARRIVED AT, since it is not a measurement.
        #
        # `current_room` comes from elapsed mission time against per-room
        # estimates. It never checks where the robot is -- so a room that
        # takes longer or shorter than estimated moves the value on while
        # the robot has not, and the error persists for the rest of the
        # run (@ScenicSystemsLLC, reported twice, once early-mission and
        # once late).
        #
        # A position-based resolver is the obvious fix and would produce
        # nothing on his S9+: `cap.pose` reads 2 and no position has ever
        # arrived. So the estimate is the ceiling on that hardware, and
        # the honest thing is to say so rather than assert a room nobody
        # verified. His framing, and it is the right one.
        "current_room_source": (
            "last_position" if _last_position
            else "position" if _by_position
            else "estimate" if current_room is not None
            else "mission_timer"
        ),
        # WHETHER THE ROBOT HAS ACTUALLY BEEN SEEN TO MOVE ON.
        #
        # The room index starts at 0 and only advances when a transition
        # is detected. Until one is, the name above is the FIRST PLANNED
        # ROOM -- a plan, not an observation, and indistinguishable from
        # a real reading without this flag.
        #
        # That distinction was invisible for a long time: on `soho`
        # firmware no transition was ever detected, so the display sat
        # on the first planned room for entire missions while the robot
        # worked through the house (@ScenicSystemsLLC, 80 minutes).
        # Transitions are now also detected from the robot returning
        # out of travel, but a consumer still deserves to know which of
        # the two it is looking at.
        "room_progress_observed": bool(
            getattr(mts, "room_progress_observed", False)
        ),
        "elapsed_run_min": round(elapsed / 60, 1),
        "estimated_remaining_min": estimated_remaining_min,
        "room_sequence": planned_order,
        # v2.9.0 — Gesamtdauer (always-correct wall-clock) and Charging-Zeit
        # (robot-confirmed via F4e), shown alongside elapsed_run_min so the
        # difference between "total time" and "effective time" is visible
        # rather than silently disappearing.
        "mission_duration_min": mts.mission_duration_min,
        "recharge_min": round(mts.recharge_min, 1),
    }


class RoombaMissionProgress(IRobotEntity, SensorEntity):
    """Estimated mission completion percentage (0–100).

    MP1 (v2.6.0) — uses per-room time estimates from TE1 and elapsed run-only
    seconds from MissionTimerStore to show real-time mission progress without
    requiring manual calibration.

    Available only for SMART robots with cloud credentials and a loaded
    MissionTimerStore. Shows Unknown when no mission is active.
    """

    _live_state = True  # unavailable while the robot is unreachable (availability.py)

    entity_description = SensorEntityDescription(
        key="mission_progress",
        name="Mission – Progress",
        translation_key="mission_progress",
    )

    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = None  # main entity — visible on device page

    #: Held so a finished mission reads 100% rather than Unknown.
    #: Cleared when a new mission id appears. See native_value().
    _last_progress: int | None = None
    _last_mission_id: str | None = None

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_mission_progress"

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _room_estimates(self, planned_order: list[str]) -> list[int | None]:
        """Return per-room time estimates (seconds) in planned order.

        Delegates to the module-level _compute_room_time_estimates (extracted
        in v2.8.0 so callbacks.py can reuse this logic for AUTO-ADVANCE-ROOM).
        """
        return _compute_room_time_estimates(self._config_entry, planned_order)

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _elapsed_sec(mts: Any, phase: str) -> float:
        """Return elapsed run seconds including current in-progress live delta.

        v2.7.2 (MP-ELAPSED-FIX): previously only native_value added the live
        delta; extra_state_attributes used mts.run_sec only, causing
        elapsed_run_min to freeze and current_room/next_room to lag on lewis
        firmware that sends cleanMissionStatus only on state changes.
        """
        import time as _time_mod
        elapsed = mts.run_sec
        if phase == "run" and mts.last_phase_ts > 0:
            live_delta = int(_time_mod.monotonic() - mts.last_phase_ts)
            if 0 < live_delta < 7200:   # cap at 2 h; restart/long-pause guard
                elapsed += live_delta
        return float(elapsed)

    # ── Sensor state ──────────────────────────────────────────────────────────

    async def async_added_to_hass(self) -> None:
        """Register 30 s periodic refresh for smooth progress updates.

        Lewis firmware sends cleanMissionStatus only on state changes, not
        continuously. Gaps between messages can exceed the 120 s accumulation
        clamp in MissionTimerStore, causing run_sec to stall.  The tick drives
        schedule_update_ha_state() from the event loop so native_value() can
        add the live delta directly, giving smooth updates regardless of MQTT
        message frequency.
        """
        await super().async_added_to_hass()
        import datetime as _dt
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                # A bare lambda runs in HA's thread pool, so this did not
                # run "from the event loop" as the docstring says. Harmless
                # here -- schedule_update_ha_state is thread-safe -- but
                # it is the shape of the 4.2.13 mission-record bug, and the
                # guard that finds that shape accepts no exceptions.
                callback(lambda _: self.async_schedule_update_ha_state()),
                _dt.timedelta(seconds=30),
            )
        )

    @property
    def native_value(self) -> StateType:
        """Return completion % (0–100) or None when inactive."""
        data = self._config_entry.runtime_data
        phase = _mission_phase(data)
        mts = data.mission_timer_store

        # THE LAST VALUE SURVIVES THE MISSION END.
        #
        # @chairstacker (#72): this dropped to "Unknown" the moment a
        # mission finished, so the graph of a completed clean ended in a
        # gap rather than at 100%. Returning None is right for "no
        # mission has run"; it is wrong for "the mission just ended".
        #
        # The last figure is held until the next mission starts, which
        # is also the useful answer for an aborted run: whatever it had
        # reached when it stopped.
        # THE GUARD IS FOR AFTER THE MISSION, NOT DURING IT.
        #
        # Holding the cached value whenever the phase is not one of the
        # three active ones assumes the phase is current. On lewis it is
        # not: that firmware sends `cleanMissionStatus` only on state
        # changes, so between rooms the sensor reads whatever arrived
        # last -- and if that is not `run`, the percentage freezes while
        # elapsed_run_min and estimated_remaining_min keep moving
        # (@Thonno: 20% held against 32.7 minutes elapsed, the two
        # implying mission averages of 164 and 56 minutes).
        #
        # An active mission is known independently of the phase: the
        # timer store holds a mission_id until the mission ends. So the
        # cache is now only consulted once that is gone, which is the
        # case it was built for.
        # TERMINAL PHASES STILL COMPLETE THE MISSION. `charge` and
        # `hmPostMsn` mean the robot went home -- that is the case this
        # guard was built for, and the timer store can still be holding
        # a mission_id at that moment.
        #
        # Everything else that is not an active phase is the lewis
        # reporting gap, and there the cached value is wrong.
        _terminal = phase in ("charge", "hmPostMsn", "stop", "cancelled")
        _mission_active = mts is not None and mts.mission_id is not None
        # A RECHARGE IS NOT THE END. `charge` with the cycle still running
        # is the robot charging in the middle of the mission: it read 100%
        # there and the card showed "Living Room 100 %" through the rest of
        # @djdelorie's j7+ mission (#286). The figure is held instead.
        _cms = getattr(self, "clean_mission_status", None)
        _cycle = _cms.get("cycle") if isinstance(_cms, dict) else None
        if phase == "charge" and _mission_active and _cycle not in (None, "", "none"):
            return self._last_progress
        if _terminal or (
            not _mission_active and phase not in ("run", "hmMidMsn", "evac")
        ):
            # A FINISHED MISSION IS 100%, NOT WHATEVER THE CLOCK SAID.
            #
            # @chairstacker (#72 follow-up): a favourite that completed
            # successfully -- 4 minutes, 20 sq ft, app header "Cleaning
            # Completed" -- froze at **34%**. The percentage is elapsed
            # time against a per-room estimate, and the estimate was
            # three times the real duration, so the run ended a third
            # of the way through a clock that was simply wrong.
            #
            # Holding the last value (a38) was right for an aborted
            # run and wrong for a completed one. Completion is known:
            # the robot went home and docked.
            #
            # `hmPostMsn` and `charge` are the return after work.
            # `stop` is not -- a mission stopped where it stood keeps
            # whatever it had reached, which is the honest figure there.
            if (
                self._last_progress is not None
                and phase in ("hmPostMsn", "charge")
            ):
                self._last_progress = 100
            return self._last_progress
        if mts is None or mts.mission_id is None:
            return self._last_progress

        # A new mission clears the held value rather than carrying the
        # previous one into it.
        if mts.mission_id != self._last_mission_id:
            self._last_mission_id = mts.mission_id
            self._last_progress = None

        # v2.9.0 — elapsed is now wall-clock mission duration minus
        # robot-confirmed recharge_min (F4e), not the old gap-clamped
        # live-delta. Same fallback as _resolve_smart_tier_room_state() for
        # a mission already in progress when this code shipped.
        # THE ROBOT'S OWN START TIME FIRST.
        #
        # Both sources below are accumulated from the gaps between MQTT
        # messages, and that accumulation drops any gap longer than two
        # minutes -- a clamp meant for recharges and restarts. A robot
        # that simply has nothing new to say during steady cleaning
        # falls foul of it too, and the total then lags real time badly.
        #
        # @Thonno's i7+ read 0% for a whole mission and reports
        # `mssnM: 0`, so the robot's own minute counter was no help
        # either. But `mssnStrtTm` is there -- a wall-clock timestamp of
        # when this mission began -- and needs no accumulating at all.
        #
        # THIS IS WALL TIME, drives and silences included. `run_sec`
        # stays what it is, and the room transition guard keeps using it,
        # because "has this room had enough cleaning" is a different
        # question.
        #
        # PAUSES ARE NOT (#337): @BookCatKid's j7, paused after ten
        # seconds, went from 2% to 99% when it resumed 90 minutes later.
        # Nor is the time it is stuck.
        #
        # RECHARGES ARE NOT EITHER. The figure it is held against is cleaning
        # time; @djdelorie's j7+ (#286) came off an 85-minute recharge
        # with 156 minutes on the clock against 116 to clean, and read
        # 100% for the rest of the mission.
        _elapsed_wall = _mission_elapsed_wall_sec(
            getattr(self, "clean_mission_status", None)
        )
        if _elapsed_wall is not None:
            _recharged = getattr(mts, "recharge_min", 0) or 0
            if isinstance(_recharged, (int, float)) and not isinstance(_recharged, bool):
                _elapsed_wall = max(0.0, _elapsed_wall - float(_recharged) * 60)
            _standing = getattr(mts, "standing_sec", 0)
            if isinstance(_standing, (int, float)) and not isinstance(_standing, bool):
                _elapsed_wall = max(0.0, _elapsed_wall - float(_standing))

        effective_min = mts.effective_elapsed_min
        elapsed = (
            _elapsed_wall if _elapsed_wall is not None
            else effective_min * 60 if effective_min is not None
            else self._elapsed_sec(mts, phase)
        )

        planned_order: list[str] = _get_planned_room_order(data)

        # v2.9.0 — comprehensive diagnostic for Thonno's "progress reset"
        # report. Every phase-based mechanism already investigated has been
        # ruled out (phase stays "run" throughout his capture); this logs
        # every input to the progress calculation on every poll so the next
        # capture shows directly whether planned_order/estimates change
        # shape mid-mission while phase never leaves "run".
        _LOGGER.debug(
            "mission_progress: phase=%s elapsed=%.1fs mission_id=%s "
            "planned_order=%s",
            phase, elapsed, mts.mission_id, planned_order,
        )

        if not planned_order:
            # NO ROOM SEQUENCE -> ELAPSED TIME AGAINST THE ROLLING MEAN.
            #
            # This is a duration estimate, not coverage, and it is
            # convincing enough to be mistaken for one. @ratpic83
            # watched it climb at a near-constant 1% per minute
            # (88 -> 93 -> 96 -> 99) while `area_cleaned_today` stayed
            # at 0.0 m² for the same job -- a reading that looks like
            # measured progress and is arithmetic on the clock.
            #
            # THE 99 CEILING IS DELIBERATE and is the other half of what
            # he saw: this never returns 100, because "finished" is a
            # phase transition rather than a percentage. A stuck phase
            # therefore parks it at 99 indefinitely, and his did.
            #
            # Kept because the alternative is no percentage at all on a
            # robot with no planned room order -- but it is an estimate,
            # and the release notes and the feature docs now say so.
            #
            # AGAINST THE WHOLE HOME (4.9.0, #286), not the mean of every
            # mission: whole_home_estimate_sec().
            whole_sec = whole_home_estimate_sec(self._config_entry)
            if whole_sec:
                self._last_progress = min(99, round(elapsed / whole_sec * 100))
                return self._last_progress
            return None

        estimates = self._room_estimates(planned_order)
        _LOGGER.debug(
            "mission_progress: planned_order=%s estimates=%s",
            planned_order, estimates,
        )
        if any(e is None for e in estimates):
            # At least one room has no estimate — use count-based progress
            total_rooms = len(planned_order)
            # Estimate current room from elapsed vs. mean-per-room
            total_known = sum(e for e in estimates if e is not None)
            known_count = len([e for e in estimates if e is not None])
            avg_sec = total_known / max(known_count, 1)
            # ROOMS FINISHED IS OBSERVED; THE CURRENT ROOM IS ESTIMATED.
            #
            # `completed_rooms` used to be derived from elapsed time
            # divided by an average -- so a room cleaned FASTER than the
            # estimate counted as zero rooms done. @Thonno's bathroom
            # took about 11 minutes against a 13.8-minute figure, the
            # display moved to Corridoio in front of him, and the
            # percentage sat at 0.
            #
            # Room tracking already knows how many rooms are behind it:
            # `current_room_idx` is an observation, and since 4.2.6 a
            # reliable one. Re-deriving it from a forecast threw that
            # away -- the same habit that made the display itself stick.
            #
            # THE CLOCK STILL MOVES IT. Whole rooms alone would jump
            # once per room and stand still in between, which reads as
            # frozen on a long room. So the finished rooms set the floor
            # and the time spent in the current one fills the step
            # above it, capped at one room's worth: a room running over
            # its estimate must not push the bar into the next room.
            _idx = int(getattr(mts, "current_room_idx", 0) or 0)
            _observed_done = (
                min(_idx, total_rooms - 1)
                if getattr(mts, "room_progress_observed", False) else 0
            )
            if avg_sec > 0:
                _by_time = min(total_rooms - 1, int(elapsed / avg_sec))
                completed_rooms = max(_observed_done, _by_time)

                _in_room = float(
                    getattr(mts, "time_in_current_room_sec", 0.0) or 0.0
                )
                _room_sec = float(
                    getattr(mts, "expected_room_sec", 0.0) or 0.0
                ) or avg_sec
                _part = min(1.0, _in_room / _room_sec) if _room_sec > 0 else 0.0

                _pct = min(
                    99,
                    round((completed_rooms + _part) / total_rooms * 100),
                )
                _LOGGER.debug(
                    "mission_progress: count-based branch total_rooms=%d "
                    "avg_sec=%.1f observed_done=%d by_time=%d part=%.2f "
                    "-> %d%%",
                    total_rooms, avg_sec, _observed_done, _by_time,
                    _part, _pct,
                )
                # NEVER BACKWARDS. The floor only rises, but a shorter
                # `expected_room_sec` arriving mid-room could shrink the
                # fraction, and a bar that goes down mid-clean is worse
                # than one that pauses.
                if self._last_progress is not None:
                    _pct = max(_pct, int(self._last_progress))
                self._last_progress = _pct
                return self._last_progress
            # v2.9.0 — known_count==0 here (ALL per-room estimates are None,
            # e.g. Auto pass mode — TE1 cloud data has no per-room times for
            # that mode at all, confirmed via Thonno's field report). Falls
            # through to the SAME mission_duration_mean rolling-average
            # fallback as the "no room sequence" branch above, instead of
            # returning None — previously this meant percentage/remaining
            # time stayed "Unknown" for the entire mission whenever Auto
            # mode was used, not just transiently.
            rps = getattr(data, "robot_profile_store", None)
            mean_sec = rps.mission_duration_mean_sec if rps is not None else 0
            if mean_sec > 0:
                self._last_progress = min(99, round(elapsed / mean_sec * 100))
                return self._last_progress
            return None

        rooms_sec = sum(estimates)  # type: ignore[arg-type]
        if rooms_sec == 0:
            return None
        # THE FIXED TIME PER MISSION (4.9.0, mission_estimate): leaving the
        # dock, the drives and the way home are in no room's figure.
        # @msva17's two-minute rooms took five and six (#286).
        total_sec = rooms_sec + overhead_sec(data)

        # THE SAME OBSERVED-ROOM RULE AS THE BRANCH ABOVE.
        #
        # This is the all-estimates-known path, and it was pure
        # elapsed/total. 4.2.8 taught the other branch to use the room
        # the tracker is actually in; this twin was left as it was.
        #
        # @Thonno landed here BECAUSE 4.2.7 works: once his measured
        # room times filled every slot, no estimate was missing any
        # more, so he stopped taking the branch that had been fixed. He
        # saw 75% for most of the third room and then 99% for the rest
        # of the mission -- elapsed/total saturating, with the tracker
        # sitting on the answer.
        #
        # SEVENTH TIME FOR THIS SHAPE, and the first I caused myself:
        # repairing one branch and leaving its twin is how the gate
        # estimate went wrong two releases ago. Found by a tester again,
        # not by me.
        _rooms = len(planned_order)
        _idx = int(getattr(mts, "current_room_idx", 0) or 0)
        _done = (
            min(_idx, _rooms - 1)
            if getattr(mts, "room_progress_observed", False) else 0
        )
        _in_room = float(getattr(mts, "time_in_current_room_sec", 0.0) or 0.0)
        _this_room = float(
            getattr(mts, "expected_room_sec", 0.0) or 0.0
        ) or (estimates[_idx] if _idx < len(estimates) else 0.0)
        _part = (
            min(1.0, _in_room / _this_room) if _this_room else 0.0
        )

        _by_time = round(elapsed / total_sec * 100)
        _observed = round((_done + _part) / _rooms * 100) if _rooms else 0
        _pct = min(99, max(_by_time, _observed))

        # Never backwards: a shorter estimate arriving mid-room must not
        # shrink the bar.
        if self._last_progress is not None:
            _pct = max(_pct, int(self._last_progress))
        self._last_progress = _pct
        return self._last_progress

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return _resolve_smart_tier_room_state(self._config_entry)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state




# ── B5 (4.6.0) — current room, estimated end, room states ─────────────────────

#: Matter's per-room progress states (ServiceArea), the vocabulary a
#: card or an automation already knows (C79 of the review).
ROOM_PENDING = "pending"
ROOM_OPERATING = "operating"
ROOM_SKIPPED = "skipped"
ROOM_COMPLETED = "completed"


def mission_room_states(config_entry: Any) -> list[dict[str, str]]:
    """Each room of the running mission with its Matter progress state.

    From the same resolution `current_room` comes from
    (`_resolve_smart_tier_room_state`), so the two never disagree: the
    rooms before the current one are `completed`, the current one
    `operating`, the rest `pending`, and a room skipped by command
    `skipped` wherever it is. As good as `current_room` is -- where that
    is an estimate (`current_room_source`), so is this.

    Empty without a running mission or a room sequence.
    """
    state = _resolve_smart_tier_room_state(config_entry)
    rooms = [str(r) for r in state.get("room_sequence") or []]
    if not rooms:
        return []
    mts = getattr(config_entry.runtime_data, "mission_timer_store", None)
    skipped = {str(r) for r in getattr(mts, "skipped_rooms", None) or []}
    current = state.get("current_room")
    here = rooms.index(current) if current in rooms else -1
    out: list[dict[str, str]] = []
    for i, room in enumerate(rooms):
        if room in skipped:
            kind = ROOM_SKIPPED
        elif i < here:
            kind = ROOM_COMPLETED
        elif i == here:
            kind = ROOM_OPERATING
        else:
            kind = ROOM_PENDING
        out.append({"room": room, "state": kind})
    return out


class _RunningMissionSensor(IRobotEntity, SensorEntity):
    """A figure of the running mission, refreshed like mission_progress.

    Both generations, created where `mission_progress` is (sensor.py).
    A 30 s tick, because lewis firmware reports the mission only on state
    changes, and every mission status message. On Prime also every report
    of the mission timeline, which is what places the robot in a room.
    """

    _live_state = True
    _key = ""

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{self._key}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                callback(lambda _: self.async_schedule_update_ha_state()),
                datetime.timedelta(seconds=30),
            )
        )
        coordinator = getattr(self._config_entry.runtime_data, "prime_coordinator", None)
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        # AT ONCE ON A ROOM CHANGE (4.9.1, I39). A Classic robot's position
        # comes in no mission status message, so the room shown was up to
        # 30 s behind the one *Skip current room* takes when pressed.
        timer_store = getattr(self._config_entry.runtime_data, "mission_timer_store", None)
        if timer_store is not None:
            self.async_on_remove(
                timer_store.async_add_room_listener(self.async_write_ha_state)
            )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaCurrentRoomSensor(_RunningMissionSensor):
    """The room the running mission is in (4.6.0, B5).

    Was only the `current_room` attribute of `mission_progress`; as a
    state it can trigger an automation ("robot is in the kitchen") and
    show in history. Unknown without a running mission. The attributes
    say how it was arrived at and where the rest of the run stands.
    """

    _key = "current_room"
    entity_description = SensorEntityDescription(
        key="current_room", translation_key="current_room",
    )

    @property
    def native_value(self) -> StateType:
        room = _resolve_smart_tier_room_state(self._config_entry).get("current_room")
        return str(room) if room else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = _resolve_smart_tier_room_state(self._config_entry)
        room = state.get("current_room")
        attrs: dict[str, Any] = {
            "current_room_source": state.get("current_room_source"),
            "room_progress_observed": state.get("room_progress_observed"),
            "next_room": state.get("next_room"),
            "room_states": mission_room_states(self._config_entry),
        }
        if self.hass is not None and room:
            attrs.update(async_room_area_fields(self.hass, self._config_entry, room))
        else:
            attrs.update({"area_id": None, "area_name": None})
        return attrs


class RoombaEstimatedEndSensor(_RunningMissionSensor):
    """When the running mission is expected to end (4.6.0, B5).

    `estimated_remaining_min` of `mission_progress` from now, to the
    minute. Moves only when the estimate moves by more than a minute,
    so the 30 s tick does not write a new time every time. Unknown
    without a running mission or an estimate.
    """

    _key = "estimated_end_time"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    entity_description = SensorEntityDescription(
        key="estimated_end_time", translation_key="estimated_end_time",
    )
    _last_end: Any = None

    @property
    def native_value(self) -> Any:
        remaining = _resolve_smart_tier_room_state(self._config_entry).get(
            "estimated_remaining_min"
        )
        if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
            self._last_end = None
            return None
        end = (dt_util.utcnow() + datetime.timedelta(minutes=float(remaining))).replace(
            second=0, microsecond=0,
        )
        last = self._last_end
        if last is not None and abs((end - last).total_seconds()) <= 60:
            return last
        self._last_end = end
        return end


# ── IA74-LP — Map Learning Percentage sensor ───────────────────────────────────

class RoombaLearningPercentageSensor(IRobotEntity, SensorEntity):
    """Map learning completeness score from the iRobot cloud (0–100 %).

    IA74-LP (v2.6.0) — SMART robots only. The robot's own assessment of how
    well it knows its environment. Low values indicate the robot has not fully
    explored the home; a stable map requires values near 100.
    """

    entity_description = SensorEntityDescription(
        key="map_learning",
        name="Map learning",
        translation_key="map_learning",
    )

    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_map_learning"

    @property
    def native_value(self) -> StateType:
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return None
        return cc.learning_percentage

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # Updated by cloud coordinator listener only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(cc.async_add_listener(_on_coordinator_update))


# ── IA74-ZONE — Zone Summary sensor ───────────────────────────────────────────

class RoombaZoneSummarySensor(IRobotEntity, SensorEntity):
    """Count of active clean zones on the SMART map.

    IA74-ZONE (v2.6.0) — surfaces the three zone categories as a single sensor
    (state = clean zone count) with keepout and observed counts as attributes.
    Provides a quick map health overview without requiring the user to open the
    iRobot app.

    SMART + cloud only. State = number of clean zones (int).
    """

    entity_description = SensorEntityDescription(
        key="zone_summary",
        name="Zone summary",
        translation_key="zone_summary",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_zone_summary"

    @property
    def native_value(self) -> StateType:
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return None
        return cc.zone_counts.get("clean")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return {}
        counts = cc.zone_counts
        return {
            "clean_zones":    counts.get("clean", 0),
            "keepout_zones":  counts.get("keepout", 0),
            "observed_zones": counts.get("observed", 0),
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # updated by cloud coordinator only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(cc.async_add_listener(_on_coordinator_update))


class RoombaRoomsOverdueSensor(IRobotEntity, SensorEntity):
    """v3.3.0 ROOM-SCHED — which rooms are overdue for cleaning.

    State = number of overdue rooms (0 = everything in rhythm).
    One dict sensor, no per-room entities (PRIMARY-SLIM).

    Merge semantics live in MissionStore.rooms_overdue_merged() — the
    single shared rule with the clean_overdue_rooms service:
    configured frequency (options flow) beats the self-calibrated
    learned interval (COVERAGE-FREQ); insufficient_data never flags.

    Self-calibration extras (DIRT-VEL):
    - suggested_interval_days: target_density / velocity per room —
      a recommendation only, never part of the overdue rule.
    - daily_suggested: rooms whose suggested interval is < 1.5 days
      and that are not already configured as daily.

    SMART + cloud only: the room data source (timeline.finEvents room
    events) only exists on cloud-enriched SMART records.
    """

    #: Per-room dicts, rewritten on every update (4.5.0); `overdue_rooms`
    #: and `daily_suggested` stay for history and automations.
    _unrecorded_attributes = frozenset({"rooms", "suggested_interval_days"})

    entity_description = SensorEntityDescription(
        key="rooms_overdue",
        name="Rooms – Overdue",
        translation_key="rooms_overdue",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_rooms_overdue"

    def _merged(self) -> dict[str, dict[str, Any]]:
        data = self._config_entry.runtime_data
        ms = data.mission_store
        if ms is None:
            return {}
        config = self._config_entry.options.get(CONF_ROOM_SCHEDULE) or {}
        region_map, umf_regions = _region_maps_for(data)
        return ms.rooms_overdue_merged(
            config, dt_util.now().isoformat(),
            region_map=region_map, umf_regions=umf_regions,
            regions_by_pmap=_regions_by_pmap_for(data),
            gone=prime_rooms_gone(data),
        )

    @property
    def native_value(self) -> StateType:
        return sum(
            1 for info in self._merged().values()
            if info["status"] == "overdue"
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        merged = self._merged()
        data = self._config_entry.runtime_data
        config = self._config_entry.options.get(CONF_ROOM_SCHEDULE) or {}
        attrs: dict[str, Any] = {
            "rooms": merged,
            "overdue_rooms": sorted(
                (n for n, i in merged.items() if i["status"] == "overdue"),
                key=lambda n: merged[n]["overdue_factor"] or 0,
                reverse=True,
            ),
        }
        rps = getattr(data, "robot_profile_store", None)
        if rps is not None:
            suggested_by_rid = rps.suggested_cleaning_interval_days()
            if suggested_by_rid:
                # EVERY MAP, NOT THE ACTIVE ONE.
                #
                # @dduff617 (#94): the history fix landed and this
                # neighbour kept raw ids 1, 2 and 5, because it still
                # resolved through `_region_maps_for` -- the active-map
                # view, deliberately filtered so a room COMMAND cannot
                # go to the wrong floor.
                #
                # A suggested interval is not a command. It is a
                # statement about a room that exists somewhere, and on a
                # four-map household most of them are not on whichever
                # map happens to be active. Same distinction the history
                # fix rested on: naming a room is not deciding where to
                # send the robot.
                region_map, umf_regions = _region_maps_for(data)
                name_of = dict(region_map or (umf_regions or {}))
                for per_map in (_regions_by_pmap_for(data) or {}).values():
                    for rid, name in per_map.items():
                        # The active map wins a collision -- it is the
                        # one the user is looking at.
                        name_of.setdefault(rid, name)
                suggested = {
                    name_of.get(rid, rid): days
                    for rid, days in suggested_by_rid.items()
                }
                attrs["suggested_interval_days"] = suggested
                attrs["daily_suggested"] = sorted(
                    room for room, days in suggested.items()
                    if days < 1.5 and config.get(room) != "daily"
                )
        return attrs

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # room data changes via cloud enrichment only

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(cc.async_add_listener(_on_coordinator_update))


class RoombaDirtCorrelationSensor(IRobotEntity, SensorEntity):
    """v3.3.0 CROSS-CORR — Pearson correlation between mission dirt and
    the configured external HA sensors (opt-in, fully local).

    State: r of the strongest passing correlation — only when |r| > 0.3
    AND n >= 30 (spec gates); None otherwise. Attributes expose every
    configured entity with its r and sample count so users see progress
    toward the 30-sample threshold.
    Registered only when correlation entities are configured (opt-in)
    and cloud is available (the dirt field is cloud-enriched).
    """

    entity_description = SensorEntityDescription(
        key="dirt_weather_correlation",
        name="Dirt correlation",
        translation_key="dirt_weather_correlation",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: Any) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_dirt_weather_correlation"

    def _results(self) -> dict[str, dict[str, Any]]:
        rps = getattr(self._config_entry.runtime_data, "robot_profile_store", None)
        if rps is None:
            return {}
        return dict(rps.correlation_results())

    @staticmethod
    def _passing(results: dict[str, dict[str, Any]]) -> list[tuple[str, float]]:
        return sorted(
            (
                (eid, info["r"]) for eid, info in results.items()
                if info["r"] is not None and abs(info["r"]) > 0.3
            ),
            key=lambda p: abs(p[1]),
            reverse=True,
        )

    @property
    def native_value(self) -> StateType:
        passing = self._passing(self._results())
        return passing[0][1] if passing else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        results = self._results()
        passing = self._passing(results)
        return {
            "by_entity": results,
            "strongest_entity": passing[0][0] if passing else None,
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # samples only change via cloud enrichment

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        cc = self._config_entry.runtime_data.cloud_coordinator
        if cc is None:
            return

        @callback
        def _on_coordinator_update() -> None:
            self.async_write_ha_state()

        self.async_on_remove(cc.async_add_listener(_on_coordinator_update))
class RoombaLastMissionSummarySensor(IRobotEntity, SensorEntity):
    """LAST-MISSION-SUMMARY (v3.1.0) — last completed mission as a single entity.

    native_value = result string of the last mission record.
    extra_state_attributes = all relevant mission fields in one place.

    Primary use-cases:
    - Troubleshooting: attach one entity to a bug report instead of digging
      through diagnostics.
    - Notification automations: trigger on state change, use attributes for
      the notification body without template work.

    Gate: none — available for all robots and all tiers. Returns None /
    empty attributes when MissionStore has no records yet.
    """

    _attr_translation_key = "last_mission_summary"
    _attr_entity_category = None          # Primary — visible on the device page
    _attr_has_entity_name = True

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_last_mission_summary"

    @property
    def suggested_object_id(self) -> str:
        return "last_mission_summary"

    @property
    def _latest(self) -> MissionRecord | None:
        """Return the most recent MissionStore record, or None."""
        store = self._entry.runtime_data.mission_store
        if store is None:
            return None
        return store.latest()

    @property
    def native_value(self) -> str | None:
        """Return the result of the last mission, e.g. 'completed'."""
        rec = self._latest
        return rec.result if rec else None

    @property
    def _region_map_and_umf(self) -> tuple[dict[str, str], dict[str, str] | None]:
        """v3.1.1 ROOM-COVERAGE-IN-SUMMARY — build (region_map, umf_regions)
        exactly like vacuum.py's extra_state_attributes does, so
        latest_cleaned_rooms()/latest_room_coverage() resolve room display
        names the same way on both entities.
        """
        data = self._entry.runtime_data
        region_map: dict[str, str] = {}
        if data.has_cloud and data.cloud_coordinator is not None:
            region_map = region_names_across_maps(data.cloud_coordinator)
        # PRIME (4.6.0): the names its maps give, the same the room
        # history uses. A Prime entry has no Classic cloud or aligner.
        if not region_map:
            region_map = prime_names_for_history(data)
        umf_regions: dict[str, str] | None = None
        if not region_map and data.umf_aligner and data.umf_aligner.aligned:
            umf_regions = data.umf_aligner.rid_to_name()
        return region_map, umf_regions

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose all mission fields as attributes for easy automation use.

        v3.1.1 ROOM-COVERAGE-IN-SUMMARY — fixes a pre-existing bug where
        cleaned_rooms always returned None: the MissionStore record itself
        never carries a "last_cleaned_rooms" key (that name only exists as
        vacuum.py's *computed* attribute name, derived on the fly from
        timeline.finEvents via MissionStore.latest_cleaned_rooms() — it was
        never a literal stored field). Both cleaned_rooms and the new
        room_coverage attribute now call the same MissionStore methods
        vacuum.py uses, with the same region_map/umf_regions resolution,
        instead of reading a record key that was never populated.
        """
        rec = self._latest
        if rec is None:
            return {
                "result": None,
                "duration_min": None,
                "area_sqft": None,
                "cleaned_rooms": None,
                "room_coverage": None,
                "battery_start_pct": None,
                "battery_end_pct": None,
                "battery_used_pct": None,
                "battery_used_pct_per_m2": None,
                "battery_recharged": None,
                "recharges": None,
                "dirt_events": None,
                "evacuations": None,
                "error_code": None,
                "ended_by": None,
                "initiator": None,
                "started_at": None,
                "ended_at": None,
                "mission_id": None,
                "rooms_to_retry": None,
            }

        store = self._entry.runtime_data.mission_store
        cleaned_rooms = None
        room_coverage = None
        if store is not None:
            region_map, umf_regions = self._region_map_and_umf
            if region_map or umf_regions:
                cleaned_rooms = store.latest_cleaned_rooms(region_map, umf_regions)
                room_coverage = store.latest_room_coverage(region_map, umf_regions)

        return {
            "result": rec.result,
            "duration_min": rec.duration_min,
            "area_sqft": rec.area_sqft,
            "cleaned_rooms": cleaned_rooms,
            # `requested` when nothing observed the rooms (4.5.0): they
            # are the rooms the mission was sent to. See
            # MissionStore.latest_rooms_source() for the other values.
            "cleaned_rooms_source": (
                store.latest_rooms_source() if cleaned_rooms is not None and store else None
            ),
            "room_coverage": room_coverage,
            # Read here since 3.1.0 and written since 4.6.0 (B12,
            # mission_battery.py): no record carried them before.
            "battery_start_pct": rec.battery_start_pct,
            "battery_end_pct": rec.battery_end_pct,
            "battery_used_pct": rec.battery_used_pct,
            "battery_used_pct_per_m2": rec.battery_used_pct_per_m2,
            "battery_recharged": rec.battery_recharged,
            **mission_counts(rec),
            "error_code": rec.error_code,
            # Why it ended before it was done, without an error
            # (`low_battery`, 4.9); None otherwise.
            "ended_by": rec.ended_by,
            "initiator": rec.initiator,
            # `rooms` or `whole_home` (4.3.4); None for older records.
            "scope": rec.scope,
            "started_at": rec.started_at,
            "ended_at": rec.ended_at,
            # What `retry_missed_rooms` takes and would clean (4.9.1, Card
            # I35): [] when no room is missing, None when it is not known.
            "mission_id": rec.id,
            "rooms_to_retry": rooms_left_out(self._entry.runtime_data, rec),
        }


class RoombaRoomCleaningHistorySensor(IRobotEntity, SensorEntity):
    """ROOM-CLEANING-HISTORY (v3.1.0) — last clean timestamp per room.

    native_value = number of rooms for which a cleaning timestamp is known.
    extra_state_attributes = {room_name: iso_timestamp} dict spanning all
    records in MissionStore, newest-first scan so each room shows its most
    recent clean.

    Gate: only created when the robot has ever recorded room data
    (``last_cleaned_rooms`` in at least one MissionStore record). In practice
    this means SMART robots with cloud credentials, but the sensor is
    tier-agnostic — if an EPHEMERAL robot gains room data via future
    enrichment it will appear automatically.

    Primary use-cases:
    - Dashboard: "When was the kitchen last cleaned?"
    - Automation: template sensor pulling a single room's timestamp for
      a time-based notification.
    """

    #: The nested copy of the flat room keys (4.5.0). The flat keys are
    #: named after the rooms and cannot be listed here; they stay.
    _unrecorded_attributes = frozenset({"rooms"})  # ROOMS_ATTRIBUTE, defined below

    _attr_translation_key = "room_cleaning_history"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_room_cleaning_history"

    @property
    def suggested_object_id(self) -> str:
        return "room_cleaning_history"

    @property
    def _history(self) -> dict[str, str]:
        store = self._entry.runtime_data.mission_store
        if store is None:
            return {}
        # v3.3.0 ROOM-SCHED foundation fix — pass the name-resolution
        # maps: live records derive rooms from timeline.finEvents now.
        region_map, umf_regions = _region_maps_for(self._entry.runtime_data)
        # AND THE PER-MAP VIEW, so a mission run on another Smart Map
        # resolves against ITS map. @dduff617 (S9+, four maps) saw rooms
        # from other floors rendered as raw ids -- `"2"`, `"5"` -- next
        # to correctly named ones, because every record was resolved
        # against whichever map is active now.
        data = self._entry.runtime_data
        by_pmap: dict[str, dict[str, str]] | None = None
        if data.has_cloud and data.cloud_coordinator is not None:
            by_pmap = data.cloud_coordinator.regions_by_pmap
        gone = prime_rooms_gone(data)
        return {
            room: at
            for room, at in store.room_cleaning_history(region_map, umf_regions, by_pmap).items()
            if room not in gone
        }

    @property
    def native_value(self) -> int:
        """Number of rooms with a known last-clean timestamp."""
        return len(self._history)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Room display name → ISO timestamp of its last clean.

        TWICE: flat, as since v3.1.0, so `state_attr(history, 'Kitchen')`
        keeps working; and under `rooms`, so a template can list the
        rooms without also getting `friendly_name`, `state_class` and
        whatever Home Assistant adds next. @mrsnyds built his clean order
        by enumerating the attributes and rejecting the two that were
        not rooms, which breaks the day a third appears.

        A room literally named "rooms" loses its flat key to the nested
        one; it keeps its entry inside `rooms`.
        """
        history = self._history
        return {**history, ROOMS_ATTRIBUTE: dict(history)}


#: The nested room → last-clean mapping on the cleaning history sensor.
ROOMS_ATTRIBUTE = "rooms"






def _id_to_display_name(cc: Any) -> dict[str, str]:
    """v3.2.0 ROOM-TYPE-SUGGEST — shared {rid: display_name} resolver for
    ROOM-SIZE and ROOM-ACCESS (the two sensors that fall back to a raw
    region ID when a room isn't named — RoombaRoomCleaningHistorySensor
    doesn't need this: its room names already come pre-resolved from
    MissionStore's last_cleaned_rooms, not raw IDs).

    Fallback chain: user-set cc.regions name (authoritative — never
    overridden) -> iRobot's own top-scored region_suggestions type,
    ONLY when that top score is positive (a negative score, confirmed in
    real field data, means "probably NOT this type" — using it as a
    label would be actively misleading, not just imprecise) -> the raw
    rid as the final fallback, same as before this existed.

    Reliability of region_suggestions across many pmaps beyond the one
    sample seen (see MISSIONSTORE_FIELD_REGISTRY.md) is unconfirmed for
    most model families — this conservative positive-score gate is
    deliberately cautious about that uncertainty, not just about
    formatting the suggestion nicely. Second independent sample received
    (July 2026, Thonno, i7/lewis firmware, RESEARCH-ROOMTYPE) — the
    positive/negative gating held up exactly as expected on that
    device/firmware. Still open for other model families.
    """
    if cc is None:
        return {}
    id_to_name: dict[str, str] = region_names_across_maps(cc)
    for suggestion in (cc.region_suggestions or []):
        rid = suggestion.get("region_id")
        if not rid or rid in id_to_name:
            continue
        types = suggestion.get("suggested_types") or []
        if not types:
            continue
        best = max(types, key=lambda t: t.get("score", float("-inf")))
        score = best.get("score")
        region_type = best.get("region_type")
        if score is not None and score > 0 and region_type:
            id_to_name[rid] = region_type.replace("_", " ").title()
    return id_to_name


class RoombaRoomAreasSensor(IRobotEntity, SensorEntity):
    """ROOM-SIZE (v3.1.0) — per-room floor area in m² from UMF polygons.

    native_value = number of rooms with a known area.
    extra_state_attributes = {room_display_name: area_m2} dict.

    Source: UmfAligner.room_areas_m2 (shoelace formula on UMF polygon
    vertices). Keys are translated from region IDs to display names via
    cloud_coordinator.regions. Falls back to region ID as key when the
    display name is not available.

    Does NOT require UmfAligner.aligned — room_areas_m2 is populated by
    _resolve_room_polygons() before the alignment step, so areas are
    available even at low confidence.

    Gate: SMART-tier + umf_aligner present. The UmfAligner is only
    instantiated for SMART robots with cloud credentials.
    """

    _attr_translation_key = "room_areas"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_room_areas"

    @property
    def suggested_object_id(self) -> str:
        return "room_areas"

    @property
    def _areas(self) -> dict[str, float]:
        """Return {display_name: area_m2} from UmfAligner, or {} if unavailable."""
        data = self._entry.runtime_data
        aligner = data.umf_aligner
        if aligner is None:
            return {}
        areas_by_rid = aligner.room_areas_m2          # {rid: float}
        if not areas_by_rid:
            return {}
        id_to_name = _id_to_display_name(data.cloud_coordinator)
        return {
            id_to_name.get(rid, rid): round(area, 2)
            for rid, area in areas_by_rid.items()
        }

    @property
    def native_value(self) -> int:
        """Number of rooms with a known floor area."""
        return len(self._areas)

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        """Dict mapping room display name → floor area in m²."""
        return self._areas


class RoombaRoomAccessibilityScoresSensor(IRobotEntity, SensorEntity):
    """ROOM-ACCESS (v3.2.0) — per-room accessibility score 0-100, combining
    three signals: coverage fraction (GridStore.coverage_by_polygon),
    stuck-event rate (GridStore.stuck_by_polygon), and traversal time
    efficiency (MissionArchive.time_per_room, aggregated across mission
    history and normalised by ROOM-SIZE's room areas).

    native_value = number of rooms with a computed score.
    extra_state_attributes = {room_display_name: {"score": float,
    "limiting_factor": str}} — dict-sensor design, deliberately not one
    entity per room, matching the ROOM-CLEANING-HISTORY / ROOM-SIZE
    precedent from v3.1.0's PRIMARY-SLIM direction (avoid entity sprawl)
    rather than the original version-plan wording's implied per-room
    entities.

    Stuck-rate and time-efficiency sub-scores are judged against this
    robot's OWN average across its OWN rooms — see
    RobotProfileStore.room_accessibility_scores()'s docstring for why a
    fixed external threshold doesn't work here.

    Gate: SMART-tier + umf_aligner present (same as ROOM-SIZE — room
    polygons come from the same source).
    """

    _attr_translation_key = "room_accessibility_scores"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_room_accessibility_scores"

    @property
    def suggested_object_id(self) -> str:
        return "room_accessibility_scores"

    @property
    def _scores(self) -> dict[str, dict[str, Any]]:
        """Return {display_name: {"score": float, "limiting_factor": str}},
        or {} if the required inputs (UMF room polygons) aren't available."""
        data = self._entry.runtime_data
        aligner = data.umf_aligner
        if aligner is None:
            return {}
        polygons = aligner.room_polygons_umf
        areas_m2 = aligner.room_areas_m2
        if not polygons:
            return {}

        gs = data.grid_store
        coverage_by_room = gs.coverage_by_polygon(polygons) if gs is not None else {}
        stuck_by_room = gs.stuck_by_polygon(polygons) if gs is not None else {}

        # Average time-per-room across missions that recorded a positive
        # time for that room, then normalise by room area to get
        # seconds/m2 (so rooms cleaned more often aren't penalised).
        time_by_room: dict[str, int] = {}
        missions_by_room: dict[str, int] = {}
        archive = data.mission_archive
        if archive is not None:
            from .mission_archive import MissionArchive
            cloud = data.cloud_coordinator
            for record in archive.records:
                # Only the missions on the map the polygons are of: room 1
                # of another floor is another room.
                if cloud is not None and not cloud.ran_on_map(record, aligner.pmap_id or None):
                    continue
                for rid, seconds in MissionArchive.time_per_room(record.room_visits or []).items():
                    if seconds > 0:
                        time_by_room[rid] = time_by_room.get(rid, 0) + seconds
                        missions_by_room[rid] = missions_by_room.get(rid, 0) + 1

        time_per_area_by_room: dict[str, float] = {}
        for rid, seconds in time_by_room.items():
            area = areas_m2.get(rid)
            count = missions_by_room.get(rid, 0)
            if area and area > 0 and count > 0:
                time_per_area_by_room[rid] = (seconds / count) / area

        from .robot_profile_store import RobotProfileStore
        raw_scores = RobotProfileStore.room_accessibility_scores(
            coverage_by_room, stuck_by_room, time_per_area_by_room,
        )

        id_to_name = _id_to_display_name(data.cloud_coordinator)
        return {
            id_to_name.get(rid, rid): v
            for rid, v in raw_scores.items()
            if v.get("score") is not None
        }

    @property
    def native_value(self) -> int:
        """Number of rooms with a computed accessibility score."""
        return len(self._scores)

    @property
    def extra_state_attributes(self) -> dict[str, dict[str, Any]]:
        return self._scores
def _ring_area_m2(ring_mm: list[tuple[float, float]]) -> float:
    """Shoelace area of a ring in millimetres, in m²."""
    twice = sum(
        x1 * y2 - x2 * y1
        for (x1, y1), (x2, y2) in zip(ring_mm, ring_mm[1:] + ring_mm[:1], strict=True)
    )
    return abs(twice) / 2 / 1_000_000


class _PrimeRoomOutlineSensor(IRobotEntity, SensorEntity):
    """Reads the outlines the Prime rooms map published (4.8-9).

    The rooms map fetches the map once for its picture; these sensors
    take its outlines rather than fetching it a second time. They are
    empty while that image entity is disabled.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _key: str

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._entry = config_entry
        self._attr_translation_key = self._key
        self._attr_unique_id = f"{self.robot_unique_id}_{self._key}"

    @property
    def suggested_object_id(self) -> str:
        return self._key

    @property
    def _outlines(self) -> dict[str, tuple[str, list[tuple[float, float]]]]:
        return getattr(self._entry.runtime_data, "prime_room_outlines", None) or {}

    def _areas_by_rid(self) -> dict[str, float]:
        return {
            rid: _ring_area_m2(ring)
            for rid, (_name, ring) in self._outlines.items()
            if len(ring) >= 3
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, prime_room_outlines_signal(self._blid), self.async_write_ha_state
            )
        )


class PrimeRoomAreasSensor(_PrimeRoomOutlineSensor):
    """Floor area per room on Prime, from the rooms map's outlines."""

    _key = "room_areas"

    @property
    def native_value(self) -> int:
        return len(self.extra_state_attributes)

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        outlines = self._outlines
        return {
            outlines[rid][0]: round(area, 2) for rid, area in self._areas_by_rid().items()
        }


class PrimeRoomAccessibilityScoresSensor(_PrimeRoomOutlineSensor):
    """Accessibility per room on Prime: the time per m² only.

    Classic adds coverage and stuck spots from its coverage grid, which
    Prime has no counterpart of; the score here compares each room's
    cleaning time per m² with this robot's other rooms.
    """

    _key = "room_accessibility_scores"

    @property
    def _scores(self) -> dict[str, dict[str, Any]]:
        areas = self._areas_by_rid()
        store: MissionStore | None = getattr(self._entry.runtime_data, "mission_store", None)
        if not areas or store is None:
            return {}
        # THE RECORDS OF THE OUTLINES' MAP (4.9.0, review 4.8 C10). Room
        # ids are per map: room 12 of the ground floor and room 12 upstairs
        # were added up into one time per m². A record without a map (a
        # whole-home run, or one from before 4.8) still counts.
        outlines_map = getattr(self._entry.runtime_data, "prime_room_outlines_map", None)
        seconds: dict[str, float] = {}
        for record in store.records:
            on_map = record.requested_map_id
            if outlines_map and on_map and str(on_map) != outlines_map:
                continue
            for rid, value in (record.room_durations_sec or {}).items():
                if isinstance(value, (int, float)) and value > 0:
                    seconds[str(rid)] = seconds.get(str(rid), 0.0) + value
        time_per_area = {
            rid: total / areas[rid] for rid, total in seconds.items() if areas.get(rid)
        }
        raw = RobotProfileStore.room_accessibility_scores({}, {}, time_per_area)
        outlines = self._outlines
        return {
            outlines[rid][0]: value
            for rid, value in raw.items()
            if value.get("score") is not None and rid in outlines
        }

    @property
    def native_value(self) -> int:
        return len(self._scores)

    @property
    def extra_state_attributes(self) -> dict[str, dict[str, Any]]:
        return self._scores


class RoombaRelocalisationRateSensor(IRobotEntity, SensorEntity):
    """L9-MAP (v3.1.0) — self-calibrating relocalisation rate sensor.

    native_value = recent-window mean reLc per mission (rounded to 2dp),
    or None until reloc_baseline_ready (needs _RELOC_BASELINE_MIN_MISSIONS
    observations).

    extra_state_attributes expose the underlying baseline, window, and
    (v3.5.0) percentile_rank — where the current window sits in this
    robot's own historical distribution, 0-100, with no fixed threshold
    baked in. This replaces the old reloc_rate_elevated Repair Issue and
    its fixed 3.0x multiplier (fragile against zero-inflated reLc data —
    see RobotProfileStore.reloc_percentile_rank()'s docstring); the
    integration no longer decides what counts as "elevated" for you —
    automate on percentile_rank with whatever cutoff matters to you.

    Gate: SMART-tier only — mssnNavStats is confirmed present on i7+/s9+
    (lewis firmware) via field data (Thonno), absent on 980/900-series.
    DIAGNOSTIC, disabled by default — this is a debugging/power-user signal,
    not a primary daily-use sensor, consistent with nav_quality (l_squal)
    which uses the same gating pattern.
    """

    _attr_translation_key = "relocalisation_rate"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid)
        self._entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_relocalisation_rate"

    @property
    def suggested_object_id(self) -> str:
        return "relocalisation_rate"

    @property
    def _rps(self) -> Any:
        return self._entry.runtime_data.robot_profile_store

    @property
    def native_value(self) -> float | None:
        rps = self._rps
        if rps is None or not rps.reloc_baseline_ready:
            return None
        if not rps.recent_relocs:
            return None
        return float(round(sum(rps.recent_relocs) / len(rps.recent_relocs), 2))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rps = self._rps
        if rps is None:
            return {
                "baseline": None,
                "baseline_mission_count": 0,
                "recent_window": [],
                "percentile_rank": None,
            }
        return {
            "baseline": round(rps.reloc_baseline, 2) if rps.reloc_baseline is not None else None,
            "baseline_mission_count": rps.reloc_mission_count,
            "recent_window": list(rps.recent_relocs),
            "percentile_rank": rps.reloc_percentile_rank(),
        }


class PrimeRoomsOverdueSensor(RoombaRoomsOverdueSensor):
    """The overdue-rooms count for V4/Prime robots.

    A SUBCLASS RATHER THAN A COPY. Everything the Classic sensor does
    here is tier-neutral already: `_merged()` reads `mission_store` and
    `runtime_data`, never the local robot object, and
    `new_state_filter` returns False because room data only ever
    arrives through cloud enrichment. Only two things differ, and both
    are below.

    IT MATTERS MORE ON PRIME, not less. Prime robots have zones as well
    as rooms -- @chairstacker has seven rooms and twelve zones -- so
    there is more to fall behind, and his stated use for the
    integration is exactly this: watch, and notify when something has
    not been cleaned.
    """

    def __init__(self, blid: str, config_entry: Any) -> None:
        # No local robot object exists on a CLOUD_ONLY entry; every
        # Prime entity passes None here.
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        # A DISTINCT unique_id, so a robot that somehow had both would
        # not collide -- and so this one is recognisable in a registry.
        self._attr_unique_id = f"{self.robot_unique_id}_prime_rooms_overdue"

    async def async_added_to_hass(self) -> None:
        """Follow the coordinator that drives the history sync.

        The Classic sensor is refreshed by the local state push. Prime
        has none, so without this the count would be read once at
        start-up and never move -- the same omission that would have
        frozen the per-region "last cleaned" sensors.
        """
        await super().async_added_to_hass()
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
        # AND WHEN THE ROOM NAMES ARRIVE. They are read from the map a
        # few seconds after start-up, and a robot at rest sends nothing
        # that would redraw this -- so the history kept showing region
        # numbers until the next command made the robot talk (@mrsnyds).
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self.async_write_ha_state,
            )
        )


class PrimeRoomCleaningHistorySensor(RoombaRoomCleaningHistorySensor):
    """Per-room last-clean timestamps for V4/Prime robots.

    THE SAME SHAPE CLASSIC HAS ALWAYS SHIPPED: one entity, with
    `{region_name: timestamp}` as attributes. Prime had none of this at
    all -- not a decision, just the order things were built in.

    Built as the DEFAULT after counting what the alternative costs: a
    per-region entity for @chairstacker's seven rooms and twelve zones
    is twenty new entities for data Classic delivers in one. Whoever
    wants the entities can turn on CONF_REGION_SENSORS, on either tier.

    `_history` is already tier-neutral -- it reads the mission store
    and the cloud coordinator, never the local robot object -- so only
    the two Prime differences are below.
    """

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        # NOT super().__init__(): the Classic parent calls
        # `IRobotEntity.__init__(roomba, blid)` WITHOUT the config
        # entry, which is fine there -- model and serial come off the
        # local robot object. A Prime entry has no such object, so
        # those fields come only from the config entry, and going
        # through the parent produced `model=None` on the device.
        # Caught by the device-info guard, which exists for this.
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._entry = config_entry
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_room_cleaning_history"

    async def async_added_to_hass(self) -> None:
        """Follow the coordinator that drives the history sync.

        Classic is refreshed by the local state push; Prime has none.
        Without this the attributes would be read once at start-up and
        never move.
        """
        await super().async_added_to_hass()
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
        # AND WHEN THE ROOM NAMES ARRIVE. They are read from the map a
        # few seconds after start-up, and a robot at rest sends nothing
        # that would redraw this -- so the history kept showing region
        # numbers until the next command made the robot talk (@mrsnyds).
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self.async_write_ha_state,
            )
        )
