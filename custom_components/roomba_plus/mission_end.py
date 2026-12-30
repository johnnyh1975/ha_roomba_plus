"""A Classic mission is over: its record, and who hears of it.

`async_record_mission` turns what the mission callback collected into a
`MissionRecord` -- how it ended, how long it took, what it cleaned and what
it used -- and stores it. Storing it also feeds what is learned from
missions (robot_profile_store.py) and fires `roomba_plus_mission_completed`.

How a result is found and what a record says: docs/development/missions.md.
"""
from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from . import mission_battery
from .const import (
    CONF_BLID,
    EVENT_MISSION_COMPLETED,
    POSE_POINT_CM_TO_MM,
    ROOMS_AWAITING_CLOUD,
    ROOMS_REQUESTED,
    active_charge_cycles,
    estcap_to_mah,
    mission_store_changed_signal,
)
from .mission_counters import MissionCounters
from .mission_estimate import overhead_sec
from .mission_record import ERROR_RESULTS, MissionRecord
from .reported_state import merged_top_level
from .robot_log import robot_logger

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData
    from .robot_profile_store import RobotProfileStore

_LOGGER = logging.getLogger(__name__)


async def async_record_mission(
    hass: Any,
    entry: RoombaConfigEntry,
    mission: dict[str, Any],
    reported: dict[str, Any],
    zones: list[str],
    start_ts: int,
    nstuck_delta: int,
    observed_rooms: list[str] | None = None,
    rooms_are_guesses: bool = False,
    mission_error_code: int = 0,
    recharge_min: int = 0,
    result_override: str | None = None,
    npicks_delta: int = 0,
    scope: str | None = None,
    stuck_at: float = 0.0,
    skipped: tuple[list[str], list[str]] = ([], []),
    travel_room_changes: int | None = None,
    ended_at_ts: float | None = None,
    ended_by: str | None = None,
    map_id: str | None = None,
    counters: MissionCounters | None = None,
) -> None:
    """Build and append a mission record to MissionStore.

    mission, reported: `cleanMissionStatus` and the whole state of the last message.
    zones, start_ts, scope, map_id: what the mission was asked to clean, kept
        from its start (docs/development/missions.md#what-the-end-needs-is-noted-at-the-start).
    nstuck_delta, npicks_delta: how much `bbrun.nStuck` and `nPicks` rose in it.
    observed_rooms: the rooms the robot was seen to work in; None when nothing
        observed them.
    rooms_are_guesses: the cloud's rooms will replace the observed ones.
    skipped: names and region ids of the rooms skipped by command.
    mission_error_code: the last error of the mission, also one that cleared.
    recharge_min: minutes it recharged on the way.
    result_override: the result, where the caller knows it.
    ended_by: why it ended early without an error (`low_battery`).
    ended_at_ts: set when it ended while Home Assistant was away.
    counters: the robot's own, to wait for; None when it drove home itself.
    """
    data: RoombaData = entry.runtime_data
    if data.mission_store is None:
        return

    now = (
        datetime.datetime.fromtimestamp(ended_at_ts, datetime.timezone.utc)
        if ended_at_ts else dt_util.utcnow()
    )

    if start_ts:
        started_at = datetime.datetime.fromtimestamp(
            start_ts, datetime.timezone.utc
        )
    else:
        # Nothing better is known: the duration is 0 then.
        started_at = now
        robot_logger(_LOGGER, entry).warning(
            "MissionStore: mission end without a known start time — "
            "duration 0 if it is recorded"
        )

    phase = mission.get("phase", "")
    # Why: docs/development/missions.md#an-error-counts-for-the-whole-mission
    error_code: int = (mission.get("error", 0) or 0) or mission_error_code

    result = _result_of(phase, error_code, nstuck_delta, result_override)

    elapsed_sec = (now - started_at).total_seconds()
    duration_min = max(0, round(elapsed_sec / 60))
    # A recharge is part of the mission, never longer than it.
    recharge_min = min(recharge_min, duration_min) if start_ts else recharge_min

    # On the i-series `hr` is in runtimeStats, not in bbrun.
    bbrun = merged_top_level(entry, reported, "bbrun")
    runtime = merged_top_level(entry, reported, "runtimeStats")
    bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0

    # The lifetime counter, not this mission's share. None where the robot sends no
    # `bbchg3` (600 series, some j7+).
    battery_cycles = active_charge_cycles(merged_top_level(entry, reported, "bbchg3"))

    phase_at_error: str | None = phase if error_code else None

    self_recovered: bool | None = (
        True  if result == "stuck_and_resumed"   else
        False if result == "stuck_and_abandoned" else
        None
    )

    # Only a mission of several robots started together (Imprint Link) has a team id.
    last_cmd_for_team = merged_top_level(entry, reported, "lastCommand")
    team_id: str | None = (
        (last_cmd_for_team.get("params") or {}).get("team") or {}
    ).get("team_id")

    record = MissionRecord(
        id=f"m_{int(started_at.timestamp())}",
        started_at=started_at.isoformat(),
        ended_at=now.isoformat(),
        duration_min=duration_min,
        # Some robots send 0 for "unknown":
        # docs/development/missions.md#none-means-unknown-never-zero
        area_sqft=mission.get("sqft") or None,
        result=result,
        initiator=mission.get("initiator", "none"),
        zones=zones,
        # `rooms` or `whole_home`; None when its start was not seen.
        scope=scope,
        # Why both: docs/development/missions.md#rooms-asked-for-and-rooms-cleaned-are-kept-apart
        last_cleaned_rooms=[
            room for room in (
                [] if rooms_are_guesses and observed_rooms is not None
                else observed_rooms if observed_rooms is not None else zones
            )
            # Room tracking passes through a skipped room too.
            if room not in skipped[0]
        ],
        # The ids leave the room out of the cloud's room events, which can report
        # some floor for it.
        skipped_rooms=list(skipped[0]),
        skipped_rids=list(skipped[1]),
        error_code=error_code if error_code else None,
        bbrun_hr=bbrun_hr,
        battery_cycles=battery_cycles,
        recharge_min=recharge_min if recharge_min > 0 else None,
        # None without an error or without a position.
        error_position_mm=_error_position(entry, reported) if error_code else None,
        phase_at_error=phase_at_error,
        self_recovered=self_recovered,
        # For the cloud's timeline, which settles it later:
        # docs/development/missions.md#stuck-carried-on-or-gave-up
        stuck_at_ts=int(stuck_at) if stuck_at else None,
        team_id=team_id,
        npicks_delta=npicks_delta,
    )
    mission_battery.apply(record, mission_battery.finish(
        data, None if ended_at_ts else mission_battery.level_now(entry, reported),
        recharged=recharge_min > 0,
    ))
    # To compare with the cloud's timeline (travel_rooms.py).
    if travel_room_changes is not None:
        record.travel_room_changes = int(travel_room_changes)
    if ended_by:
        record.ended_by = ended_by
    if map_id and scope == "rooms":
        record.requested_map_id = map_id
    if ended_at_ts:
        # The cloud's copy gives the end (MissionStore._take_cloud_end).
        record.end_unknown = True
    _note_room_times_and_estimate(data, record)
    _note_where_the_rooms_come_from(record, observed_rooms, rooms_are_guesses)

    # Without a reason beside it, only the counters cancel a mission here.
    _cancelled_by_count = result_override == "cancelled" and not ended_by
    if _cancelled_by_count:
        record.result_from_counters = True
    # Why: docs/development/missions.md#a-short-run-that-did-nothing-is-not-a-mission
    _nothing_happened = (
        (result == "completed" or _cancelled_by_count)
        and not record.area_sqft
        and nstuck_delta <= 0
        and npicks_delta <= 0
    )
    if _nothing_happened and (not start_ts or elapsed_sec < 30):
        _LOGGER.debug(
            "MissionStore: a run with nothing cleaned (%s) is not recorded as a mission",
            f"{elapsed_sec:.0f} s" if start_ts else "no start time",
        )
        return

    async def _store() -> None:
        await _store_mission_record(
            hass, entry, record, reported, zones=zones, nstuck_delta=nstuck_delta,
            now=now, ended_while_away=bool(ended_at_ts),
        )

    if counters is None or result != "completed":
        await _store()
        return

    # The record is built before the wait: what it is built from is reset meanwhile.
    number = mission.get("nMssn")
    waiting = entry.runtime_data.ended_missions_waiting

    async def _store_counted() -> None:
        try:
            await _store()
        finally:
            waiting.discard(record.id)

    def _counted() -> None:
        if counters.finished(number) is False:
            record.result = "cancelled"
            record.result_from_counters = True
        entry.async_create_task(hass, _store_counted())

    waiting.add(record.id)
    counters.when_known(hass, number, _counted)


def _result_of(phase: str, error_code: int, nstuck_delta: int, result_override: str | None) -> str:
    """How the mission ended, as far as its last message and errors say."""
    if result_override:
        return result_override
    if error_code:
        return "error"
    if phase == "cancelled":
        return "cancelled"
    if nstuck_delta > 0:
        # Not noticed while it ran, so nothing says whether it carried on.
        return "stuck"
    return "completed"


def _error_position(entry: RoombaConfigEntry, reported: dict[str, Any]) -> dict[str, Any] | None:
    """Where the robot stood when the mission ended on an error, in mm."""
    # No pose from firmware 3.20 on and from the 600 series.
    _pose = merged_top_level(entry, reported, "pose")
    pose_point = _pose.get("point") if _pose else None
    if pose_point:
        try:
            # The robot sends cm.
            return {
                "x": float(pose_point.get("x", 0)) * POSE_POINT_CM_TO_MM,
                "y": float(pose_point.get("y", 0)) * POSE_POINT_CM_TO_MM,
            }
        except (TypeError, ValueError):
            pass
    return None


def _note_room_times_and_estimate(data: RoombaData, record: MissionRecord) -> None:
    """What the mission's timer knows at its end."""
    # Learned here only without a cloud account (room_times.py).
    _learned = data.mission_timer_store.learned_rooms if data.mission_timer_store is not None else None
    if isinstance(_learned, list) and _learned:
        record.room_learning = [dict(row) for row in _learned]
    # To compare the estimates with what missions took (estimate_quality.py).
    _estimate = data.mission_timer_store.total_estimated_sec if data.mission_timer_store is not None else None
    if isinstance(_estimate, (int, float)) and not isinstance(_estimate, bool) and _estimate > 0:
        # With the time outside the rooms: the whole mission.
        record.estimated_duration_min = round((float(_estimate) + overhead_sec(data)) / 60, 1)


def _note_where_the_rooms_come_from(
    record: MissionRecord, observed_rooms: list[str] | None, rooms_are_guesses: bool
) -> None:
    """Say so on the record where its rooms are a guess or only the request."""
    # Why: docs/development/missions.md#rooms-asked-for-and-rooms-cleaned-are-kept-apart
    if rooms_are_guesses and observed_rooms is not None:
        record.tracked_rooms = list(observed_rooms)
        record.rooms_source = ROOMS_AWAITING_CLOUD
    elif observed_rooms is None and record.last_cleaned_rooms:
        record.rooms_source = ROOMS_REQUESTED


async def _store_mission_record(
    hass: Any,
    entry: RoombaConfigEntry,
    record: MissionRecord,
    reported: dict[str, Any],
    *,
    zones: list[str],
    nstuck_delta: int,
    now: datetime.datetime,
    ended_while_away: bool,
) -> None:
    """Store a mission record and tell everyone: the second half of
    async_record_mission, once the result is settled."""
    data: RoombaData = entry.runtime_data
    if data.mission_store is None:
        return
    result = record.result
    error_code = record.error_code

    if data.mission_store.update_terminal_fields(record.id, record):
        # The robot repeated an end already stored: no second event.
        # Why: docs/development/missions.md#a-mission-is-stored-once
        await data.mission_store.async_save(hass, entry.entry_id)
        _blid = (getattr(entry, "data", None) or {}).get(CONF_BLID)
        if _blid:
            async_dispatcher_send(hass, mission_store_changed_signal(_blid))
        return
    if not await data.mission_store.async_append(record):
        # Already there under another id: nothing past this point may run twice.
        await data.mission_store.async_save(hass, entry.entry_id)
        return
    await data.mission_store.async_save(hass, entry.entry_id)
    # Entities render on robot messages, and a docked robot sends few.
    _blid = (getattr(entry, "data", None) or {}).get(CONF_BLID)
    if _blid:
        async_dispatcher_send(hass, mission_store_changed_signal(_blid))

    if data.robot_profile_store is not None:
        await _learn_relocalisations(hass, entry, data.robot_profile_store, reported)
        await _learn_battery_capacity(hass, entry, data.robot_profile_store, reported)

    # Why: docs/development/missions.md#a-restart-of-home-assistant-does-not-end-a-mission
    if not ended_while_away:
        _fire_mission_completed(hass, entry, record, result=result, zones=zones, nstuck_delta=nstuck_delta)

    # A completed mission ends the row of skipped ones.
    if result == "completed" and data.maintenance_store is not None:
        if data.maintenance_store.consecutive_skips > 0:
            data.maintenance_store.consecutive_skips = 0
            _LOGGER.debug("MissionStore: consecutive_skips reset on completed mission")
            await data.maintenance_store.async_save(hass, entry.entry_id)

    # Not during startup.
    if getattr(hass, "is_running", False):
        from .repairs import async_check_mixed_schedule, async_check_mission_anomaly
        entry.async_create_task(
            hass, async_check_mixed_schedule(hass, entry)
        )
        entry.async_create_task(
            hass, async_check_mission_anomaly(hass, entry)
        )

    # Not cleared by a completed mission: the last error stays until the next.
    if result in ERROR_RESULTS:
        data.last_error_code = error_code if error_code else None
        data.last_error_at   = now.isoformat()
        data.last_error_zone = zones[0] if zones else None

    _LOGGER.debug(
        "MissionStore: recorded %s result=%s duration=%dmin zones=%s",
        record.id, result, record.duration_min, zones,
    )


async def _learn_relocalisations(
    hass: Any, entry: RoombaConfigEntry, rps: RobotProfileStore, reported: dict[str, Any]
) -> None:
    """How often the robot lost its place, for its own baseline."""
    # Only after a real mission: "ready" alone resets these counters to about 0.
    nav_stats = reported.get("mssnNavStats")
    # Some i7+ and i8+ (firmware lewis) send every counter as 0 at all times. A real
    # reading has landmarks (`gLmk`, `lmk`) even when `reLc` is 0.
    _looks_populated = any(
        nav_stats.get(k) for k in ("gLmk", "lmk", "mTrk")
    ) if isinstance(nav_stats, dict) else False

    if isinstance(nav_stats, dict) and "reLc" in nav_stats and _looks_populated:
        try:
            relocs = int(nav_stats["reLc"])
        except (TypeError, ValueError):
            relocs = None
        if relocs is not None:
            rps.update_reloc_baseline(relocs)
            await rps.async_save(hass, entry.entry_id)


async def _learn_battery_capacity(
    hass: Any, entry: RoombaConfigEntry, rps: RobotProfileStore, reported: dict[str, Any]
) -> None:
    """The battery's capacity after this mission, for its own baseline."""
    # Once per mission: during one, the reading jitters without a charge in between.
    bbchg3 = merged_top_level(entry, reported, "bbchg3")
    raw_estcap = bbchg3.get("estCap")
    cycles_energy = active_charge_cycles(bbchg3)
    if raw_estcap:
        profile = entry.runtime_data.robot_profile
        if profile is not None:
            estcap_mah = estcap_to_mah(
                raw_estcap,
                profile.estcap_scale_liion,
                profile.estcap_scale_nimh,
                bbchg3.get("nNimhChrg"),
            )
            if estcap_mah is not None:
                rps.record_estcap_observation(estcap_mah)
                # Raised here and not when the sensor is read: the store is saved here anyway.
                voltage = profile.battery_voltage if profile else 14.8
                energy_kwh = round(
                    estcap_mah * voltage * int(cycles_energy or 0) / 1_000_000, 3
                )
                if energy_kwh:
                    rps.update_energy_high_water(energy_kwh)
                await rps.async_save(hass, entry.entry_id)


def _fire_mission_completed(
    hass: Any,
    entry: RoombaConfigEntry,
    record: MissionRecord,
    *,
    result: str | None,
    zones: list[str],
    nstuck_delta: int,
) -> None:
    """Tell automations the mission is over."""
    store = entry.runtime_data.mission_store
    if store is None:
        return
    # The three explanation fields are always there, so that a template needs no guard.
    explanation = store.explain_mission(record.id) or {}
    hass.bus.async_fire(
        EVENT_MISSION_COMPLETED,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "rooms_cleaned": len(zones),
            "area_sqft": record.area_sqft,
            "stuck_count": nstuck_delta,
            "result": result,
            # `low_battery`, else None.
            "ended_by": record.ended_by,
            "is_anomalous": bool(explanation.get("is_anomalous", False)),
            "anomaly_reason": explanation.get("anomaly_reason"),
            "recommended_action": explanation.get("recommended_action"),
            "robot_lifted": bool(explanation.get("robot_lifted", False)),
            # The same fields as the Prime sync sends.
            "mission_id": record.id,
            "missions_added": 1,
        },
    )
