"""The rooms a Classic mission is planned to clean, and how long they should
take.

Called with every mission message (callbacks.make_mission_callback); the plan
itself is kept in mission_timer_store.py.
Why: docs/development/rooms.md#the-plan
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant

from .const import CONF_SMART_ZONE_DATA
from .mission_flow import MissionState
from .mission_request import requested_map, requested_room_names, requested_scope
from .mission_rules import mission_command, mission_command_regions
from .mission_timer_store import MissionTimerStore
from .room_cleaning import CommandRegionNames

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)


def update_room_progress(
    ms: MissionState,
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
    *,
    mts_upd: MissionTimerStore | None,
    phase: str,
) -> None:
    """Advance the room display and its timer from one message."""
    if mts_upd is None or not ms.mission_start_ts:
        return
    _mission_id = f"{entry.data.get('blid', '')}_{ms.mission_start_ts}"
    if phase == "run":
        _is_new_mission = mts_upd.mission_id != _mission_id
        mts_upd.on_phase_run(_mission_id, hass, entry.entry_id)
        # A new start, not a `find` or `dock`, and not the one a restart finds.
        # Why: docs/development/rooms.md#a-new-start-during-the-mission-is-a-new-plan
        _held = entry.runtime_data.mission_command
        _held_time = _held.get("time") if isinstance(_held, dict) else None
        _replanned = (
            not _is_new_mission
            and ms.plan_built
            and isinstance(_held, dict)
            and _held.get("command") == "start"
            and _held_time is not None
            and _held_time != ms.plan_command_time
        )
        if not _is_new_mission and not ms.plan_built:
            ms.plan_command_time = _held_time
            ms.plan_built = True
        if _replanned:
            # The record names the rooms of the new command too.
            ms.current_mission_zones = requested_room_names(entry, {})
            ms.current_mission_map = requested_map(entry, {})
            ms.current_mission_scope = requested_scope(entry, {})
        if _is_new_mission or _replanned:
            _position_room = entry.runtime_data.position_room
            if _position_room is not None:
                _position_room.reset()
            ms.plan_command_time = _held_time
            ms.plan_built = True
            _set_plan(hass, entry, mts_upd, _mission_id, replan=_replanned)
    else:
        mts_upd.on_phase_other(hass, entry.entry_id)
        _retry_estimates(hass, entry, mts_upd)


def _set_plan(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
    mts_upd: MissionTimerStore,
    mission_id: str,
    *,
    replan: bool,
) -> None:
    """Give the mission's timer the rooms of the start command."""
    names = _planned_room_names(entry)
    if names:
        room_secs, total_est = _estimates_for(entry, names)
        mts_upd.set_mission_plan(
            mission_id,
            names,
            total_est,
            hass,
            entry.entry_id,
            room_estimates_sec=room_secs,
            replan=replan,
        )
    else:
        # The whole home. Without this the last mission's rooms would stay the plan
        # when its end was missed.
        mts_upd.set_mission_plan(
            mission_id, [], None, hass, entry.entry_id,
            replan=replan,
        )


def _planned_room_names(entry: RoombaConfigEntry) -> list[str]:
    """The names of the rooms the held start command asks for, in its order."""
    _master = (
        getattr(entry.runtime_data.roomba, "master_state", None) or {}
    )
    _rep = (_master.get("state") or {}).get("reported") or {}
    _regions = mission_command_regions(
        _rep.get("cleanMissionStatus"), _rep.get("lastCommand"),
        entry.runtime_data.mission_command,
    )
    _zone = entry.options.get(CONF_SMART_ZONE_DATA, {})
    # The cloud's name first, as everywhere, so that a room has one name.
    from .mission_store import MissionStore as _MS
    _cc = entry.runtime_data.cloud_coordinator
    # By the command's map and each region's type, as in requested_room_names().
    _plan_cmd = mission_command(
        _rep.get("lastCommand"),
        entry.runtime_data.mission_command,
    )
    _plan_pmap = (
        _plan_cmd.get("pmap_id") if isinstance(_plan_cmd, dict) else None
    )
    _cloud_names = CommandRegionNames(
        _cc, str(_plan_pmap) if _plan_pmap else None
    )
    return [
        _cloud_names.name(r)
        or r.get("region_name")
        or (_zone.get(_rid) or {}).get("name")
        or _rid
        for r in _regions
        if isinstance(r, dict) and (_rid := _MS.extract_rid(r))
    ]


def _estimates_for(
    entry: RoombaConfigEntry, names: list[str]
) -> tuple[list[float | None], float | None]:
    """Seconds per room, and for all of them, as far as anything says."""
    # Why: docs/development/rooms.md#the-expected-time-comes-from-the-best-source-there-is
    _room_secs: list[float | None] = [None] * len(names)
    _total_est: float | None = None
    try:
        from .sensor import _compute_room_time_estimates
        _room_secs = list(
            _compute_room_time_estimates(
                entry, [str(x) for x in names]
            )
        )
        _known_secs: list[float] = []
        for _s in _room_secs:
            if _s is None:
                continue
            try:
                _sf = float(_s)
            except (TypeError, ValueError):
                continue
            if _sf > 0:
                _known_secs.append(_sf)
        if _known_secs:
            _total_est = sum(_known_secs)
        else:
            # Too short for a forecast, right for asking whether the robot can be done
            # with a room.
            from .sensor_rooms import (  # noqa: PLC0415
                shortest_plausible_room_seconds,
            )

            _floor_secs = [
                s for s in shortest_plausible_room_seconds(
                    entry, [str(x) for x in names]
                ) if s and s > 0
            ]
            if _floor_secs:
                _total_est = sum(_floor_secs)
                _LOGGER.debug(
                    "AUTO-ADVANCE-ROOM: no confident "
                    "per-room estimate — using the "
                    "shortest plausible cloud estimate "
                    "for %d of %d room(s), "
                    "total_estimated_sec=%.0f",
                    len(_floor_secs), len(names),
                    _total_est,
                )
        if _total_est is None:
            # The mean of whole missions; None on a robot without any.
            _rps = entry.runtime_data.robot_profile_store
            _mean_min = (
                _rps.mission_duration_mean
                if _rps is not None else None
            )
            _total_est = (
                round(_mean_min * 60)
                if _mean_min and _mean_min > 0
                else None
            )
            if _total_est:
                from .sensor_rooms import (  # noqa: PLC0415
                    why_no_room_estimates,
                )

                _LOGGER.debug(
                    "AUTO-ADVANCE-ROOM: no per-room "
                    "estimates — %s. Falling back to "
                    "robot_profile_store"
                    ".mission_duration_mean=%.1fmin "
                    "(total_estimated_sec=%s), which is a "
                    "WHOLE-HOUSE figure divided by the "
                    "rooms in THIS mission",
                    why_no_room_estimates(entry),
                    _mean_min, _total_est,
                )
    except Exception:  # noqa: BLE001
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: room time estimate lookup "
            "failed — continuing without estimates",
            exc_info=True,
        )
    return _room_secs, _total_est


def _retry_estimates(
    hass: HomeAssistant, entry: RoombaConfigEntry, mts_upd: MissionTimerStore
) -> None:
    """Ask again for estimates that were missing when the mission started."""
    # The cloud's times may come only after the first `run`.
    if (
        mts_upd.total_estimated_sec is None
        and mts_upd.planned_rooms
    ):
        try:
            from .sensor import _compute_room_time_estimates
            _retry_secs = _compute_room_time_estimates(
                entry, mts_upd.planned_rooms
            )
            _retry_known = [
                float(_s) for _s in _retry_secs
                if _s is not None and float(_s) > 0
            ]
            if _retry_known:
                mts_upd.update_estimates(
                    sum(_retry_known), [*_retry_secs],
                    hass, entry.entry_id,
                )
                _LOGGER.info(
                    "AUTO-ADVANCE-ROOM: retry succeeded — cloud "
                    "estimates now available (total_estimated_sec"
                    "=%.0fs), updated mid-mission without "
                    "resetting progress",
                    sum(_retry_known),
                )
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "AUTO-ADVANCE-ROOM: estimate retry failed — "
                "continuing without estimates",
                exc_info=True,
            )
