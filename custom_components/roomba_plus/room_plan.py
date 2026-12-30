"""The rooms a mission is planned to clean, and how long they should take.

A Classic robot with a Smart Map gets the plan with the start command: the
rooms by name, in the order given, and the cloud's time estimate for each
where there is one. The mission's timer (mission_timer_store.py) moves
through that plan; every mission message comes through here
(callbacks.make_mission_callback).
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
        # A NEW START DURING THE MISSION IS A NEW PLAN (4.4.0). The
        # plan was built once, at the first `run`, so @frnchfrgg's
        # six-room start nine seconds after a two-room one left room
        # tracking on two rooms for a six-room run.
        #
        # Only a START replans -- a `find`, `dock` or `stop` is held
        # as the mission command too and has no rooms -- and only
        # once this session has built the plan: after a restart the
        # stored plan and its progress stand, and the first `run`
        # sees the held start with no plan time of its own yet.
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
            # AND WHAT THE RECORD SAYS WAS ASKED FOR (4.9.0, #286).
            # The start took its rooms from the command it found; a
            # command sent for this mission and reported after the
            # start left @msva17's j7+ recording "Office" as asked
            # for and "Charlie Bedroom" as cleaned instead.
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
        # v2.7.5: pass hass/entry_id so on_phase_other can save
        # the flushed delta without waiting for next on_phase_run.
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
    # v2.7.5: wire set_mission_plan on mission start so
    # planned_rooms is populated for current_room fallback
    # and for MTS persistence across HA restarts.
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
        # NO ROOMS IS A PLAN TOO (4.3.4): the whole home. The
        # last mission's rooms stayed the plan otherwise
        # whenever its end was missed, and the planned order
        # falls back to them.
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
    # v2.9.0 (D) — use MissionStore.extract_rid() instead of
    # only checking region_id/region_name. The iRobot app
    # (direct start, not via roomba_plus.clean_room) reports
    # regions as {"rid": ...} on lewis 22.52.10+ — the same
    # format _get_planned_room_order() already handles
    # correctly for the sensor display. This block builds
    # mts.planned_rooms (the AUTO-ADVANCE-ROOM/estimate-
    # wiring source) and previously missed this format
    # entirely, leaving planned_rooms empty for any mission
    # started directly from the iRobot app.
    #
    # v2.9.0 (H) — NAME-PRIORITY CONSISTENCY. This used to
    # prefer region_name (raw MQTT field) then the zone
    # alias, then the raw ID — a DIFFERENT priority order
    # than _get_planned_room_order() (sensor.py, the live
    # display path), which resolves PURELY from
    # cloud_coordinator.regions[*].name keyed by rid, never
    # considering region_name or the zone alias at all. With
    # a custom alias configured that differs from the cloud
    # name, mts.planned_rooms (this fallback source) and the
    # live sensor display could show two different strings
    # for the same room. Now matches the same priority:
    # cloud name first, region_name/alias/raw-id as
    # successive fallbacks only when cloud data is
    # unavailable (mirrors how _get_planned_room_order()
    # itself falls back to mts.planned_rooms when cc.regions
    # can't resolve a name).
    from .mission_store import MissionStore as _MS
    _cc = entry.runtime_data.cloud_coordinator
    # BY THE COMMAND'S MAP AND EACH REGION'S TYPE (4.5.0), as
    # the mission's names are (requested_room_names).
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
    # v2.8.0 AUTO-ADVANCE-ROOM (live wiring): use the real
    # cloud TE1 per-room time estimates instead of the
    # previous hardcoded 0. total_estimated_sec is the sum
    # of available per-room estimates (None entries are
    # excluded from the sum, not treated as 0 seconds).
    # Deferred import: sensor.py imports from this package's
    # __init__.py (roomba_reported_state), and __init__.py
    # imports this module at load time — a top-level import
    # here would be circular. Safe at call time since both
    # modules are fully loaded by then.
    #
    # Bug-hunt: this entire block is wrapped because
    # _compute_room_time_estimates() reads cloud_coordinator
    # and roomba_reported_state() — an unexpected None or a
    # malformed cloud payload there must not crash this
    # whole MQTT callback (which would also break mission
    # tracking, stuck detection, etc. for this message).
    # Falls back to the pre-v2.8.0 behaviour (no estimate)
    # on any failure, same as if cloud data were absent.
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
            # THE SHORTEST PLAUSIBLE PER-ROOM TIME,
            # before falling back to a whole-house
            # figure.
            #
            # The cloud holds one estimate per SET
            # OF CLEANING PARAMETERS for each room.
            # In Auto pass mode the robot picks a
            # set during the mission, so none can be
            # chosen in advance and the lookup above
            # yields nothing -- correct for a
            # displayed percentage, fatal for a gate.
            #
            # For "has enough time passed in this
            # room", the shortest of those estimates
            # is the point past which the answer can
            # be yes at all. It is a real per-room
            # figure from the robot's own cloud.
            #
            # WHAT IT REPLACES: a whole-house
            # mission average divided by the rooms
            # in THIS mission. On
            # @ScenicSystemsLLC's two-room run that
            # was 10.7 hours, giving 5.3 hours per
            # room -- a threshold no 17-minute
            # mission could ever cross.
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
            # v2.9.0 (A) — CONFIRMED ROOT CAUSE: every
            # planned room using Auto pass mode (no
            # per-room estimate exists by firmware design)
            # OR none of them yet having GOOD_CONFIDENCE
            # cloud history both leave _known_secs empty,
            # making total_estimated_sec permanently None
            # for the WHOLE mission — and with it,
            # expected_room_sec's uniform-split fallback
            # has nothing to divide. AUTO-ADVANCE-ROOM can
            # then never advance current_room_idx past 0,
            # for the entire mission, regardless of how
            # many rooms the robot actually visits. Likely
            # the majority case (Auto is the default pass
            # mode). Falls back to the robot's own
            # historical mean mission duration — already
            # used by mission_progress's "no room
            # sequence" branch for exactly this purpose,
            # same pattern applied here. Stays None only
            # for a brand-new install with no mission
            # history yet, in which case AUTO-ADVANCE-ROOM
            # correctly continues to conservatively refuse
            # (same behaviour as before this fix).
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
                # NAME THE REASON, do not list both.
                #
                # This said "Auto pass mode OR
                # insufficient cloud confidence" and
                # left the reader to pick. They are
                # different problems: Auto means no
                # estimate CAN be chosen yet, low
                # confidence means one exists and is
                # not trusted. A cache of past
                # estimates would help the second
                # and do nothing for the first.
                #
                # @ScenicSystemsLLC's mission hit one
                # of them and the log could not say
                # which, so the next step could not
                # be chosen either.
                # LATE: no cycle since 4.6.13
                # (scripts/check_late_imports.py).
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
            # NOT INSTRUMENTED: an estimate is
            # legitimately absent for Auto pass mode
            # and for rooms the robot has not
            # learned, so a failure here is a normal
            # state rather than a defect.
            "AUTO-ADVANCE-ROOM: room time estimate lookup "
            "failed — continuing without estimates",
            exc_info=True,
        )
    return _room_secs, _total_est


def _retry_estimates(
    hass: HomeAssistant, entry: RoombaConfigEntry, mts_upd: MissionTimerStore
) -> None:
    """Ask again for estimates that were missing when the mission started."""
    # v2.9.0 (E) — RETRY for missing estimates. set_mission_plan()
    # only ran once, at the first "run" message. If cloud TE1
    # data wasn't synced yet at that exact moment, total_estimated
    # _sec stayed None for the rest of the mission with no
    # chance to recover — even though the data might be ready
    # now, several messages later. One-shot per mission in
    # practice: once update_estimates() succeeds, this check is
    # always False afterwards (total_estimated_sec is no longer
    # None). Cheap and side-effect-free when cloud_coordinator
    # is None or regions are still empty — _compute_room_time_
    # estimates() degrades to all-None, update_estimates() just
    # re-saves the same None it already had.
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
                # NOT INSTRUMENTED: the retry exists because
                # the first attempt legitimately finds nothing.
                "AUTO-ADVANCE-ROOM: estimate retry failed — "
                "continuing without estimates",
                exc_info=True,
            )
