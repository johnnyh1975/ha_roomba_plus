"""Sensors about rooms and missions: progress, current room, summary, overdue
rooms, areas and accessibility, dirt correlation, relocalisation.

The planned order and the time estimates are used by callbacks.py,
room_plan.py, device_tracker.py and services.py as well.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import datetime
import logging
import statistics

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
from .prime_room_map import SIGNAL_PRIME_ROOM_NAMES
from .models import RoombaConfigEntry, prime_names_for_history, prime_rooms_gone
from .reported_state import roomba_reported_state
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
    from .mission_timer_store import MissionTimerStore
    from .cloud_coordinator import IrobotCloudCoordinator
    from .mission_store import MissionStore
    from .models import RoombaData

_LOGGER = logging.getLogger("custom_components.roomba_plus.sensor")

#: Kept under the old names: the sensor facade exports the first, and the
#: tests patch both here.
_region_maps_for = region_maps_for
_regions_by_pmap_for = regions_by_pmap_for


class RoombaEdgeCoverageSensor(IRobotEntity, SensorEntity):
    """Share of edge cells in all cells of GridStore, 0 to 1.

    Low with a high total coverage means that the robot cleans the middle and
    misses the edges of rooms. Keeps its last valid value.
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

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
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
        # Against this robot's own mean: 1.0 is as usual, less is below it.
        rps = self._config_entry.runtime_data.robot_profile_store
        if rps is not None:
            current = self.native_value
            ratio = rps.coverage_ratio(current if isinstance(current, float) else None)
            if ratio is not None:
                attrs["coverage_vs_baseline"] = round(ratio, 3)
        return attrs

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "pose" in new_state


def _mission_elapsed_wall_sec(status: dict[str, Any] | None) -> float | None:
    """Seconds since the start the robot itself reports (`mssnStrtTm`), or None.

    None in the future as well: with a clock that is off, the progress would
    run backwards.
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


def _get_planned_room_order(data: RoombaData) -> list[str]:
    """The rooms of the running mission in the order planned, or an empty list
    for a run that names none.

    Why: docs/development/rooms.md#a-message-without-rooms-does-not-end-the-plan
    """
    cc = data.cloud_coordinator
    if cc is None:
        # A Prime plan is in the timer store. Rooms collected from positions are a
        # record of what was, not a plan: only the current one would count down.
        mts = data.mission_timer_store
        if mts is None or mts.rooms_from_positions is True:
            return []
        planned = mts.planned_rooms
        return [str(n) for n in planned] if isinstance(planned, list) else []
    reported = roomba_reported_state(data.roomba)
    last_cmd = reported.get("lastCommand", {})

    from .mission_store import MissionStore as _MS
    # Not from a start at the robot's buttons (mission_command_regions).
    region_ids = [
        _MS.extract_rid(r)
        for r in mission_command_regions(
            reported.get("cleanMissionStatus"), last_cmd,
            data.mission_command,
        )
        if _MS.extract_rid(r)
    ]
    mts = data.mission_timer_store
    if not region_ids:
        _LOGGER.debug(
            "_get_planned_room_order: lastCommand.regions empty, "
            "falling back to mts.planned_rooms=%s",
            mts.planned_rooms if mts else None,
        )
        if mts is not None and mts.planned_rooms:
            return list(mts.planned_rooms)
        return []

    # Ids repeat across maps and types: the command's own map comes first, and a
    # zone is looked up among zones.
    _command = mission_command(last_cmd, data.mission_command)
    _pmap = _command.get("pmap_id") if isinstance(_command, dict) else None
    _lookup = CommandRegionNames(cc, str(_pmap) if _pmap else last_cmd.get("pmap_id"))
    _regions = [
        r for r in mission_command_regions(
            reported.get("cleanMissionStatus"), last_cmd,
            data.mission_command,
        )
        if _MS.extract_rid(r)
    ]
    result = [n for n in (_lookup.name(r) for r in _regions) if n]

    # Some names missing while the cloud's rooms are read anew: the stored plan is
    # whole, a shorter one would change every figure made from it.
    if len(result) != len(region_ids):
        _LOGGER.debug(
            "_get_planned_room_order: PARTIAL resolution — "
            "region_ids=%s resolved=%s (cc.regions stale/mid-refresh?). "
            "mts.planned_rooms=%s",
            region_ids, result,
            mts.planned_rooms if mts else None,
        )
        if mts is not None and mts.planned_rooms:
            return list(mts.planned_rooms)
    return result


def _prime_room_time_estimates(
    config_entry: RoombaConfigEntry, planned_order: list[str]
) -> list[int | None]:
    """Seconds per room from the cloud's Prime estimates, None where it has none
    it trusts.

    Why: docs/development/rooms.md#the-expected-time-comes-from-the-best-source-there-is
    """
    estimates = config_entry.runtime_data.prime_time_estimates
    if not isinstance(getattr(estimates, "by_region", None), dict):
        # Without the cloud's times, which is usual with automatic passes, what this
        # robot was measured at.
        return [
            int(_seconds) if (_seconds := cached_room_seconds(
                config_entry, str(room_name))) else None
            for room_name in planned_order
        ]

    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    # By id first: a room without a name has an estimate too, and one missing
    # room makes the whole forecast impossible.
    room_names = (coordinator.room_names if coordinator is not None else None) or {}
    by_name = {
        str(name).lower(): str(rid) for rid, name in room_names.items() if name
    }

    command_params = _prime_command_params(config_entry)
    out: list[int | None] = []
    for room_name in planned_order:
        key = str(room_name or "")
        by_region = estimates.by_region if estimates is not None else {}
        rid = key if key in by_region else by_name.get(key.lower())
        best = (
            _estimate_for_mission(by_region.get(rid) or [], command_params.get(rid))
            if rid else None
        )
        own = trusted_room_seconds(_profile_cache(config_entry), key, None)
        if own:
            out.append(int(own))
            continue
        if best is None or not best.is_confident or best.seconds is None:
            out.append(None)
            continue
        out.append(int(best.seconds))
    return out


def _profile_cache(config_entry: RoombaConfigEntry) -> dict[str, float]:
    profile = config_entry.runtime_data.robot_profile_store
    cache = profile.room_estimate_cache if profile is not None else None
    return cache if isinstance(cache, dict) else {}


def _prime_command_params(config_entry: RoombaConfigEntry) -> dict[str, dict[str, Any]]:
    """The cleaning parameters of each room in the last command, by region id;
    empty where the command has none.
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
    """The room's estimate for the settings this mission cleans with; without
    settings or a match, the first the cloud trusts.

    Why: docs/development/rooms.md#the-clouds-time-is-the-one-for-this-missions-settings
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
    """One entry per room and set of parameters: their times differ by up to a
    factor of two.
    """
    items = sorted((str(k), str(v)) for k, v in (params or {}).items())
    return f"{region_id}|" + ",".join(f"{k}={v}" for k, v in items)


def remember_confident_estimates(config_entry: RoombaConfigEntry) -> int:
    """Keep every estimate the cloud trusts now, and return how many.

    They are read once at setup, and a room that has one in the morning can be
    without in the evening.
    """
    estimates = config_entry.runtime_data.prime_time_estimates
    by_region = getattr(estimates, "by_region", None)
    profile = config_entry.runtime_data.robot_profile_store
    if not isinstance(by_region, dict) or profile is None:
        return 0

    cache = profile.room_estimate_cache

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


def cached_room_seconds(config_entry: RoombaConfigEntry, region_id: str) -> float | None:
    """The shortest time kept for a room over all sets of parameters.

    Why: docs/development/rooms.md#the-shortest-time-is-for-a-question-not-for-a-display
    """
    profile = config_entry.runtime_data.robot_profile_store
    cache = (profile.room_estimate_cache if profile is not None else None) or {}
    prefix = f"{region_id}|"
    # The number of runs and the sums of the spread are kept under the same
    # prefix; they are no durations.
    seconds = [
        v for k, v in cache.items()
        if k.startswith(prefix) and v > 0 and not k.endswith(STAT_SUFFIXES)
    ]
    return min(seconds) if seconds else None


def shortest_plausible_room_seconds(
    config_entry: RoombaConfigEntry, planned_order: list[str]
) -> list[float | None]:
    """The shortest time each room can take, None where nothing is known. Not for
    a display.

    Why: docs/development/rooms.md#the-shortest-time-is-for-a-question-not-for-a-display
    """
    estimates = config_entry.runtime_data.prime_time_estimates
    by_region = getattr(estimates, "by_region", None)
    if not isinstance(by_region, dict) or not by_region:
        return [
            cached_room_seconds(config_entry, str(room_name))
            for room_name in planned_order
        ]

    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    room_names = (coordinator.room_names if coordinator is not None else None) or {}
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
        # What was kept from the cloud, by id; then what was measured, by name.
        _cached = cached_room_seconds(config_entry, rid) if rid else None
        if _cached is None:
            _cached = cached_room_seconds(config_entry, str(room_name))
        out.append(_cached)
    return out


def why_no_room_estimates(config_entry: RoombaConfigEntry) -> str:
    """Which of the two reasons applies, for the log: automatic passes, where no
    estimate can be chosen, or an estimate the cloud does not trust yet.

    Classic says so in its last command, Prime in the estimate itself.
    """
    cc = config_entry.runtime_data.cloud_coordinator

    if cc is not None:
        data = config_entry.runtime_data
        reported = (
            data.roomba.master_state.get("state", {}).get("reported", {})
            if data.roomba is not None else {}
        )
        last_regions = [
            r for r in mission_command_regions(
                reported.get("cleanMissionStatus"), reported.get("lastCommand"),
                data.mission_command,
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

    estimates = config_entry.runtime_data.prime_time_estimates
    by_region = getattr(estimates, "by_region", None)
    if not isinstance(by_region, dict):
        return "no time-estimates response cached for this robot"
    if not by_region:
        return "the time-estimates response was empty"
    return "no confident estimate for these rooms yet"


def _compute_room_time_estimates(
    config_entry: RoombaConfigEntry, planned_order: list[str]
) -> list[int | None]:
    """Seconds per room in the planned order, None where nothing is known.

    Why: docs/development/rooms.md#the-expected-time-comes-from-the-best-source-there-is
    """
    cc = config_entry.runtime_data.cloud_coordinator
    if cc is None:
        return _prime_room_time_estimates(config_entry, planned_order)

    # The settings of the command's rooms win over the robot's own.
    # Why: docs/development/rooms.md#the-clouds-time-is-the-one-for-this-missions-settings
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
        # The robot's own settings. They are at the top level of its state; no
        # recording has them in `cleanMissionStatus`.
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

    _profile = config_entry.runtime_data.robot_profile_store
    _cache = (_profile.room_estimate_cache if _profile is not None else None) or {}
    _mode = current_cleaning_mode(reported)
    # A docked robot reports no mode; its runs are kept under its default one.
    _trust_mode = _mode or robot_default_mode(reported)

    region_map: dict[str, dict[str, Any]] = {}
    for region in cc.regions:
        name = region.get("name", "")
        if name:
            region_map[name.lower()] = region.get("time_estimates") or {}

    result: list[int | None] = []
    for room_name in planned_order:
        est = region_map.get((room_name or "").lower(), {})
        _cloud = est.get(pass_key) if pass_key is not None else None
        _own = trusted_room_seconds(_cache, str(room_name), _trust_mode)
        if _own:
            result.append(int(_own))
        elif _cloud:
            result.append(_cloud)
        else:
            # In this mission's mode first; fractions would claim too much.
            _measured = measured_room_seconds(_cache, str(room_name), _mode)
            result.append(int(_measured) if _measured else None)

    # A room never measured gets the mean of the measured ones.
    if any(r is None for r in result):
        _typical = typical_room_seconds(_cache, _mode)
        if _typical:
            result = [r if r is not None else int(_typical) for r in result]
    return result


def whole_home_rooms(config_entry: RoombaConfigEntry) -> list[str]:
    """The rooms a run without rooms cleans: the active map's by name (Classic),
    or the robot's by region id (Prime).
    """
    data = config_entry.runtime_data
    cc = data.cloud_coordinator
    if cc is not None:
        return [
            str(region["name"]) for region in (cc.regions or [])
            if isinstance(region, dict) and region.get("name")
        ]
    coordinator = data.prime_schedule_coordinator
    names = coordinator.room_names if coordinator is not None else None
    return [str(rid) for rid in names] if isinstance(names, dict) else []


def whole_home_estimate_sec(config_entry: RoombaConfigEntry) -> float | None:
    """How long a run without rooms takes, or None.

    All its rooms and the time outside them, where each room has a time; else
    the mean of the whole-home runs; else of all missions, short ones included.
    """
    data = config_entry.runtime_data
    rooms = whole_home_rooms(config_entry)
    if rooms:
        estimates = _compute_room_time_estimates(config_entry, rooms)
        if estimates and all(e for e in estimates):
            return float(sum(estimates)) + overhead_sec(data)  # type: ignore[arg-type]
    profile = data.robot_profile_store
    whole = profile.whole_home_mean_sec if profile is not None else None
    if isinstance(whole, (int, float)) and not isinstance(whole, bool) and whole > 0:
        return float(whole)
    mean = profile.mission_duration_mean_sec if profile is not None else None
    if isinstance(mean, (int, float)) and not isinstance(mean, bool) and mean > 0:
        return float(mean)
    return None



def _prime_pass_settings(data: RoombaData) -> dict[str, Any]:
    """`noAutoPasses` and `twoPass` as the robot sends them in `rw-settings`;
    its `cleanMissionStatus` does not have them.
    """
    coordinator = data.prime_status_coordinator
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


def _mission_phase(data: RoombaData) -> str:
    """The phase of the mission, for both generations.

    `roomba_reported_state()` is empty for a Prime robot, whose phase is in
    `ro-currentstate`. Read there alone, anything that waits for a phase never
    runs on Prime.
    """
    state = data.roomba_reported_state()
    phase = (state.get("cleanMissionStatus") or {}).get("phase", "")
    if phase:
        return str(phase)
    status = getattr(prime_current_state(data), "clean_mission_status", None)
    return str(getattr(status, "phase", None) or "")


def shown_room_index(config_entry: RoombaConfigEntry) -> int | None:
    """The index of the room shown, None when it is not in the plan.

    The room people see and skip. Where it is an estimate, it can be ahead of
    the index room tracking has.
    """
    mts = config_entry.runtime_data.mission_timer_store
    rooms = mts.planned_rooms if mts is not None else None
    index = mts.current_room_idx if mts is not None else None
    if not isinstance(rooms, list) or not rooms:
        return None
    shown = _resolve_smart_tier_room_state(config_entry).get("current_room")
    if isinstance(index, int) and 0 <= index < len(rooms) and shown in (None, rooms[index]):
        return index
    return rooms.index(shown) if shown is not None and rooms.count(shown) == 1 else None


def _resolve_smart_tier_room_state(config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """Current and next room, time run and time left of the running mission.

    Why: docs/development/rooms.md#every-display-asks-the-same-place-for-the-room
    """
    data = config_entry.runtime_data
    phase = _mission_phase(data)
    mts = data.mission_timer_store
    if mts is None or mts.mission_id is None:
        return {}

    planned_order: list[str] = _get_planned_room_order(data)
    # None only for a mission started before its start time was stored.
    effective_min = mts.effective_elapsed_min
    elapsed = (
        effective_min * 60 if effective_min is not None
        else RoombaMissionProgress._elapsed_sec(mts, phase)
    )
    estimates = (
        _compute_room_time_estimates(config_entry, planned_order)
        if planned_order else []
    )

    current_room: str | None = None
    next_room: str | None = None
    estimated_remaining_min: int | None = None

    known = [e for e in (estimates or []) if e is not None]
    if planned_order and estimates and len(known) == len(estimates):
        cumulative = 0
        for i, est in enumerate(estimates):
            assert est is not None
            if elapsed < cumulative + est:
                current_room = planned_order[i]
                next_room = planned_order[i + 1] if i + 1 < len(planned_order) else None
                remaining_sec = (cumulative + est - elapsed) + sum(
                    known[j]
                    for j in range(i + 1, len(known))
                )
                estimated_remaining_min = max(0, round(remaining_sec / 60))
                break
            cumulative += est
        else:
            # Past all estimates, room tracking says where the robot is.
            # Why: docs/development/rooms.md#the-clock-may-run-ahead-of-the-room-but-not-behind-it
            current_room = planned_order[-1]
            _idx = int(mts.current_room_idx or 0)
            if 0 <= _idx < len(planned_order):
                current_room = planned_order[_idx]
                next_room = (
                    planned_order[_idx + 1]
                    if _idx + 1 < len(planned_order) else None
                )
                _in_room = float(
                    mts.time_in_current_room_sec or 0.0
                )
                _this_room = float(
                    mts.expected_room_sec or 0.0
                ) or (known[_idx] if _idx < len(known) else 0.0)
                remaining_sec = max(0.0, _this_room - _in_room) + sum(
                    known[j] for j in range(_idx + 1, len(known))
                )
                estimated_remaining_min = max(0, round(remaining_sec / 60))

    # Rooms were visited: the one the robot is in is shown, and the time left is
    # the rest of it and of the rooms not entered yet.
    _by_position = False
    _follows = False
    _visited = mts.visited_rooms
    _rooms = mts.planned_rooms
    _idx_now = mts.current_room_idx
    if (
        isinstance(_visited, list) and _visited
        and isinstance(_rooms, list)
        and isinstance(_idx_now, int) and 0 <= _idx_now < len(_rooms)
    ):
        _follows = True
        # A skip marks rooms without a position. The clock goes on from there, or a
        # robot without positions and drives would stay in that room to the end.
        _by_position = mts.room_from_position is True
        _by_name = dict(zip(planned_order, estimates or []))
        _left = [
            name for i, name in enumerate(_rooms)
            if i not in _visited and i != _idx_now
        ]
        current_room = _rooms[_idx_now]
        _in_room = float(mts.time_in_current_room_sec or 0.0)
        while (
            not _by_position and _left
            and (_est := _by_name.get(current_room)) is not None and _in_room >= _est
        ):
            _in_room -= float(_est)
            current_room = _left.pop(0)
        next_room = (
            None if mts.rooms_from_positions is True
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

    # Why: docs/development/rooms.md#the-clock-may-run-ahead-of-the-room-but-not-behind-it
    if (
        not _follows
        and current_room is not None
        and mts.room_progress_observed is True
    ):
        _seen = int(mts.current_room_idx or 0)
        if current_room in planned_order and planned_order.index(current_room) < _seen < len(planned_order):
            current_room = planned_order[_seen]
            next_room = planned_order[_seen + 1] if _seen + 1 < len(planned_order) else None

    # Positions have stopped: the room stays, marked as the last one known.
    _tracker = data.position_room
    _last_position = (
        _by_position
        and _tracker is not None
        and _tracker.last_in_room is not None
        and _tracker.current == current_room
        and not _tracker.active()
    )

    if estimated_remaining_min is None:
        # A room without a time: against the whole home, or the mean mission.
        if not planned_order:
            whole_sec = whole_home_estimate_sec(config_entry) or 0.0
        else:
            rps = data.robot_profile_store
            whole_sec = rps.mission_duration_mean_sec if rps is not None else 0
        if whole_sec > 0:
            estimated_remaining_min = max(0, round((whole_sec - elapsed) / 60))

    return {
        "current_room": current_room if current_room is not None else mts.current_room,
        "next_room":    next_room    if current_room is not None else mts.next_room,
        # Says how the room was found, since an estimate is no measurement.
        "current_room_source": (
            "last_position" if _last_position
            else "position" if _by_position
            else "estimate" if current_room is not None
            else "mission_timer"
        ),
        # False until the robot was seen to change rooms: the room shown is only
        # the first of the plan then.
        "room_progress_observed": bool(
            mts.room_progress_observed
        ),
        "elapsed_run_min": round(elapsed / 60, 1),
        "estimated_remaining_min": estimated_remaining_min,
        "room_sequence": planned_order,
        "mission_duration_min": mts.mission_duration_min,
        "recharge_min": round(mts.recharge_min, 1),
    }


class RoombaMissionProgress(IRobotEntity, SensorEntity):
    """How far the running mission is, in percent. An estimate, not the area
    cleaned.

    Why: docs/development/rooms.md#the-percentage-takes-the-further-of-time-and-rooms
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

    #: Kept after the mission, cleared by the next one.
    _last_progress: int | None = None
    _last_mission_id: str | None = None

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_mission_progress"


    def _room_estimates(self, planned_order: list[str]) -> list[int | None]:
        """Seconds per room in the planned order."""
        return _compute_room_time_estimates(self._config_entry, planned_order)


    @staticmethod
    def _elapsed_sec(mts: MissionTimerStore, phase: str) -> float:
        """The time in `run`, with the seconds since the last message: a robot with
        the lewis firmware reports only changes.
        """
        import time as _time_mod
        elapsed = mts.run_sec
        if phase == "run" and mts.last_phase_ts > 0:
            live_delta = int(_time_mod.monotonic() - mts.last_phase_ts)
            if 0 < live_delta < 7200:   # cap at 2 h; restart/long-pause guard
                elapsed += live_delta
        return float(elapsed)


    async def async_added_to_hass(self) -> None:
        """Refresh every 30 seconds; a robot with the lewis firmware can be quiet
        for minutes.
        """
        await super().async_added_to_hass()
        import datetime as _dt
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                # `callback`: a bare lambda would run in the thread pool.
                callback(lambda _: self.async_schedule_update_ha_state()),
                _dt.timedelta(seconds=30),
            )
        )

    @property
    def native_value(self) -> StateType:
        """Percent, or None before the first mission."""
        data = self._config_entry.runtime_data
        phase = _mission_phase(data)
        mts = data.mission_timer_store

        # Why: docs/development/rooms.md#a-finished-mission-shows-100-percent
        # The phase alone cannot tell the end, so the stored mission is asked too.
        _terminal = phase in ("charge", "hmPostMsn", "stop", "cancelled")
        _mission_active = mts is not None and mts.mission_id is not None
        # Charging with the cycle still running is a recharge: the value waits.
        _cms = self.clean_mission_status
        _cycle = _cms.get("cycle") if isinstance(_cms, dict) else None
        if phase == "charge" and _mission_active and _cycle not in (None, "", "none"):
            return self._last_progress
        if _terminal or (
            not _mission_active and phase not in ("run", "hmMidMsn", "evac")
        ):
            # Why: docs/development/rooms.md#a-finished-mission-shows-100-percent
            if (
                self._last_progress is not None
                and phase in ("hmPostMsn", "charge")
            ):
                self._last_progress = 100
            return self._last_progress
        if mts is None or mts.mission_id is None:
            return self._last_progress

        if mts.mission_id != self._last_mission_id:
            self._last_mission_id = mts.mission_id
            self._last_progress = None

        # The robot's start time, without recharges and standing still.
        # Why: docs/development/rooms.md#the-progress-uses-the-robots-own-start-time
        _elapsed_wall = _mission_elapsed_wall_sec(
            self.clean_mission_status
        )
        if _elapsed_wall is not None:
            _recharged = mts.recharge_min or 0
            if isinstance(_recharged, (int, float)) and not isinstance(_recharged, bool):
                _elapsed_wall = max(0.0, _elapsed_wall - float(_recharged) * 60)
            _standing = mts.standing_sec
            if isinstance(_standing, (int, float)) and not isinstance(_standing, bool):
                _elapsed_wall = max(0.0, _elapsed_wall - float(_standing))

        effective_min = mts.effective_elapsed_min
        elapsed = (
            _elapsed_wall if _elapsed_wall is not None
            else effective_min * 60 if effective_min is not None
            else self._elapsed_sec(mts, phase)
        )

        planned_order: list[str] = _get_planned_room_order(data)

        _LOGGER.debug(
            "mission_progress: phase=%s elapsed=%.1fs mission_id=%s "
            "planned_order=%s",
            phase, elapsed, mts.mission_id, planned_order,
        )

        if not planned_order:
            # Why: docs/development/rooms.md#the-percentage-takes-the-further-of-time-and-rooms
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
            # A room has no time: by rooms, with the mean of the known times.
            total_rooms = len(planned_order)
            total_known = sum(e for e in estimates if e is not None)
            known_count = len([e for e in estimates if e is not None])
            avg_sec = total_known / max(known_count, 1)
            # Why: docs/development/rooms.md#the-percentage-takes-the-further-of-time-and-rooms
            _idx = int(mts.current_room_idx or 0)
            _observed_done = (
                min(_idx, total_rooms - 1)
                if mts.room_progress_observed else 0
            )
            if avg_sec > 0:
                _by_time = min(total_rooms - 1, int(elapsed / avg_sec))
                completed_rooms = max(_observed_done, _by_time)

                _in_room = float(
                    mts.time_in_current_room_sec or 0.0
                )
                _room_sec = float(
                    mts.expected_room_sec or 0.0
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
                # Never backwards, when a shorter time arrives within a room.
                if self._last_progress is not None:
                    _pct = max(_pct, int(self._last_progress))
                self._last_progress = _pct
                return self._last_progress
            # No room has a time: against the mean mission.
            rps = data.robot_profile_store
            mean_sec = rps.mission_duration_mean_sec if rps is not None else 0
            if mean_sec > 0:
                self._last_progress = min(99, round(elapsed / mean_sec * 100))
                return self._last_progress
            return None

        rooms_sec = sum(estimates)  # type: ignore[arg-type]
        if rooms_sec == 0:
            return None
        # Leaving the dock, drives and the way home are in no room's time.
        total_sec = rooms_sec + overhead_sec(data)

        # Why: docs/development/rooms.md#the-percentage-takes-the-further-of-time-and-rooms
        _rooms = len(planned_order)
        _idx = int(mts.current_room_idx or 0)
        _done = (
            min(_idx, _rooms - 1)
            if mts.room_progress_observed else 0
        )
        _in_room = float(mts.time_in_current_room_sec or 0.0)
        _this_room = float(
            mts.expected_room_sec or 0.0
        ) or (estimates[_idx] if _idx < len(estimates) else 0.0)
        _part = (
            min(1.0, _in_room / _this_room) if _this_room else 0.0
        )

        _by_time = round(elapsed / total_sec * 100)
        _observed = round((_done + _part) / _rooms * 100) if _rooms else 0
        _pct = min(99, max(_by_time, _observed))

        if self._last_progress is not None:
            _pct = max(_pct, int(self._last_progress))
        self._last_progress = _pct
        return self._last_progress

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return _resolve_smart_tier_room_state(self._config_entry)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state





#: Matter's words for the progress of a room (ServiceArea).
ROOM_PENDING = "pending"
ROOM_OPERATING = "operating"
ROOM_SKIPPED = "skipped"
ROOM_COMPLETED = "completed"


def mission_room_states(config_entry: RoombaConfigEntry) -> list[dict[str, str]]:
    """Each room of the running mission with its state; empty without a plan.

    Why: docs/development/rooms.md#every-display-asks-the-same-place-for-the-room
    """
    state = _resolve_smart_tier_room_state(config_entry)
    rooms = [str(r) for r in state.get("room_sequence") or []]
    if not rooms:
        return []
    mts = config_entry.runtime_data.mission_timer_store
    skipped = {str(r) for r in (mts.skipped_rooms if mts is not None else None) or []}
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
    """A figure of the running mission, refreshed every 30 seconds, with every
    mission message and, on Prime, with every report of the timeline.
    """

    _live_state = True
    _key = ""

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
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
        coordinator = self._config_entry.runtime_data.prime_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        # At once: a position comes in no mission message, and *Skip current room*
        # must take the room that is shown.
        timer_store = self._config_entry.runtime_data.mission_timer_store
        if timer_store is not None:
            self.async_on_remove(
                timer_store.async_add_room_listener(self.async_write_ha_state)
            )

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state


class RoombaCurrentRoomSensor(_RunningMissionSensor):
    """The room the running mission is in; the attributes say how it was found."""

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
    """When the running mission is expected to end, to the minute.

    Moves only by more than a minute, or each refresh would write a new time.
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



class RoombaLearningPercentageSensor(IRobotEntity, SensorEntity):
    """How complete the robot itself says its map is, 0 to 100."""

    entity_description = SensorEntityDescription(
        key="map_learning",
        name="Map learning",
        translation_key="map_learning",
    )

    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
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



class RoombaZoneSummarySensor(IRobotEntity, SensorEntity):
    """Number of clean zones on the active map; keep-out and observed zones are
    attributes.
    """

    entity_description = SensorEntityDescription(
        key="zone_summary",
        name="Zone summary",
        translation_key="zone_summary",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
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
    """How many rooms are overdue, by the same rule as the action that cleans
    them (MissionStore.rooms_overdue_merged()).

    `suggested_interval_days` comes from how fast a room gets dirty. It is a
    suggestion and makes no room overdue.
    """

    #: Per-room dicts, rewritten on every update; the other two are recorded.
    _unrecorded_attributes = frozenset({"rooms", "suggested_interval_days"})

    entity_description = SensorEntityDescription(
        key="rooms_overdue",
        name="Rooms – Overdue",
        translation_key="rooms_overdue",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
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
        rps = data.robot_profile_store
        if rps is not None:
            # Every map: a suggestion is about a room, wherever the robot is.
            # The active map comes last, so its room wins a shared name. A room
            # without a name shows its id there, and is a deleted one elsewhere.
            by_map = dict(_regions_by_pmap_for(data) or {})
            region_map, umf_regions = _region_maps_for(data)
            cloud = data.cloud_coordinator
            active = (cloud.active_pmap_id if cloud is not None else None) or ""
            by_map[active] = {
                **by_map.pop(active, {}), **(region_map or umf_regions or {})
            }
            suggested_by_map = rps.room_dirt.suggested_days()
            suggested = {
                name: days
                for map_id, names in by_map.items()
                for rid, days in suggested_by_map.get(map_id, {}).items()
                if (name := names.get(rid, rid if map_id == active else None)) is not None
            }
            if suggested:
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
    """How strongly the dirt found goes along with other sensors the user chose.

    The strongest r, only above 0.3 and with 30 missions. The attributes show
    every sensor and how many missions it has.
    """

    entity_description = SensorEntityDescription(
        key="dirt_weather_correlation",
        name="Dirt correlation",
        translation_key="dirt_weather_correlation",
    )

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_dirt_weather_correlation"

    def _results(self) -> dict[str, dict[str, Any]]:
        rps = self._config_entry.runtime_data.robot_profile_store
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
    """The last mission in one entity: its result, and all figures as attributes,
    for a report or a notification.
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
        """The newest record, or None."""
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
        """The room names, as the vacuum entity takes them."""
        data = self._entry.runtime_data
        region_map: dict[str, str] = {}
        if data.has_cloud and data.cloud_coordinator is not None:
            region_map = region_names_across_maps(data.cloud_coordinator)
        # Prime: from its maps, as in the room history.
        if not region_map:
            region_map = prime_names_for_history(data)
        umf_regions: dict[str, str] | None = None
        if not region_map and data.umf_aligner and data.umf_aligner.aligned:
            umf_regions = data.umf_aligner.rid_to_name()
        return region_map, umf_regions

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The fields of the record. Its rooms come from the store's methods, since
        a record holds ids and not names.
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
            # `requested` when nothing observed the rooms: MissionStore names the others.
            "cleaned_rooms_source": (
                store.latest_rooms_source() if cleaned_rooms is not None and store else None
            ),
            "room_coverage": room_coverage,
            "battery_start_pct": rec.battery_start_pct,
            "battery_end_pct": rec.battery_end_pct,
            "battery_used_pct": rec.battery_used_pct,
            "battery_used_pct_per_m2": rec.battery_used_pct_per_m2,
            "battery_recharged": rec.battery_recharged,
            **mission_counts(rec),
            "error_code": rec.error_code,
            # Why it ended early without an error (`low_battery`), else None.
            "ended_by": rec.ended_by,
            "initiator": rec.initiator,
            # `rooms` or `whole_home`; None in older records.
            "scope": rec.scope,
            "started_at": rec.started_at,
            "ended_at": rec.ended_at,
            # For `retry_missed_rooms`: [] when no room is missing, None when unknown.
            "mission_id": rec.id,
            "rooms_to_retry": rooms_left_out(self._entry.runtime_data, rec),
        }


class RoombaRoomCleaningHistorySensor(IRobotEntity, SensorEntity):
    """When each room was last cleaned; the state is the number of rooms."""

    #: The flat keys hold the same and are recorded.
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
        region_map, umf_regions = _region_maps_for(self._entry.runtime_data)
        # Each record by its own map: ids repeat, and a room of another floor would
        # show as a number or as the wrong room.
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
        """Number of rooms with a known time."""
        return len(self._history)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Room name to time, flat for `state_attr(history, 'Kitchen')`, and under
        `rooms` for a template that lists them without the attributes Home
        Assistant adds. A room named "rooms" is only in there.
        """
        history = self._history
        return {**history, ROOMS_ATTRIBUTE: dict(history)}


ROOMS_ATTRIBUTE = "rooms"






def _id_to_display_name(cc: IrobotCloudCoordinator | None) -> dict[str, str]:
    """Region id to name: the user's name, else the room type iRobot suggests,
    else the id.

    A suggestion counts only with a positive score. A negative one means that
    the room is probably not of that type.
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
    """The floor area of each room in m², from the outlines of the cloud's map.

    Needs no aligned map: an area does not depend on where the room lies.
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
        """Room name to m², empty without outlines."""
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
        """Number of rooms with a known area."""
        return len(self._areas)

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        """Room name to m²."""
        return self._areas


class RoombaRoomAccessibilityScoresSensor(IRobotEntity, SensorEntity):
    """How easily the robot cleans each room, 0 to 100, from coverage, how often
    it got stuck, and time per m².

    Each is compared with this robot's other rooms: no fixed limit fits every
    home (RobotProfileStore.room_accessibility_scores()).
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
        """Room name to score and limiting factor, empty without outlines."""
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

        # The mean per mission, or a room cleaned often would look slow.
        time_by_room: dict[str, int] = {}
        missions_by_room: dict[str, int] = {}
        archive = data.mission_archive
        if archive is not None:
            from .mission_archive import MissionArchive
            cloud = data.cloud_coordinator
            for record in archive.records:
                # Only missions on the map of the outlines: ids repeat across maps.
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
        """Number of rooms with a score."""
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
    """Reads the outlines the Prime rooms map has fetched for its picture; empty
    while that image entity is disabled.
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
        return self._entry.runtime_data.prime_room_outlines or {}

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
    """Accessibility per room from the time per m² only: Prime has no coverage
    grid.
    """

    _key = "room_accessibility_scores"

    @property
    def _scores(self) -> dict[str, dict[str, Any]]:
        areas = self._areas_by_rid()
        store: MissionStore | None = self._entry.runtime_data.mission_store
        if not areas or store is None:
            return {}
        # Only missions on the map of the outlines: ids repeat across maps. A record
        # without a map still counts.
        outlines_map = self._entry.runtime_data.prime_room_outlines_map
        seconds: dict[str, list[float]] = {}
        for record in store.records:
            on_map = record.requested_map_id
            if outlines_map and on_map and str(on_map) != outlines_map:
                continue
            for rid, value in (record.room_durations_sec or {}).items():
                if isinstance(value, (int, float)) and value > 0:
                    seconds.setdefault(str(rid), []).append(value)
        time_per_area = {
            rid: statistics.mean(times) / areas[rid]
            for rid, times in seconds.items() if areas.get(rid)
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
    """How often the robot had to find its place again per recent mission; None
    until there are enough missions.

    `percentile_rank` is where that lies among this robot's own missions. A
    fixed limit does not work, since most missions have none.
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
    """RoombaRoomsOverdueSensor for a Prime robot, refreshed by its coordinators
    instead of messages from the robot.
    """

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_rooms_overdue"

    async def async_added_to_hass(self) -> None:
        """Follow the coordinator that syncs the history."""
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
        # And when the room names arrive: a robot at rest sends nothing that would
        # redraw this.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self.async_write_ha_state,
            )
        )


class PrimeRoomCleaningHistorySensor(RoombaRoomCleaningHistorySensor):
    """RoombaRoomCleaningHistorySensor for a Prime robot. One entity by default;
    CONF_REGION_SENSORS adds one per region.
    """

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        # Not the parent's: it passes no config entry, and a Prime device takes its
        # model and serial number from there.
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._entry = config_entry
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_room_cleaning_history"

    async def async_added_to_hass(self) -> None:
        """Follow the coordinator that syncs the history."""
        await super().async_added_to_hass()
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.schedule_update_ha_state)
            )
        # And when the room names arrive: a robot at rest sends nothing that would
        # redraw this.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self.async_write_ha_state,
            )
        )
