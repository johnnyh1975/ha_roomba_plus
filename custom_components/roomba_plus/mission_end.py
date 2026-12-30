"""A Classic mission is over: its record, and who hears of it.

`async_record_mission` turns what the mission callback collected into a
`MissionRecord` -- how it ended, how long it took, what it cleaned and what
it used -- and stores it. Storing it also feeds what is learned from
missions (robot_profile_store.py) and fires `roomba_plus_mission_completed`.

A mission that would count as completed although the robot did not drive
home on its own waits a moment for the robot's own counters (#339).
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

    `counters`: the robot's mission counters, for a mission that would be
    recorded as completed although the robot did not drive home on its
    own: they are waited for briefly, and a mission the robot does not
    count as done is `cancelled` (#339).

    `map_id`: the map a room mission was sent to. A room's name can be on
    two maps, and `retry_missed_rooms` has to clean the one meant (I39).

    `ended_by`: why a mission ended before it was done, when the robot
    says so without an error -- `low_battery`. Stored only then.

    `ended_at_ts`: a mission that ended while Home Assistant was away (C8)
    ends at the last time it was seen running, has no end battery level
    (the robot has charged since), and fires no `mission_completed`.

    Args:
        hass:            HomeAssistant instance (for storage and dt_util).
        entry:           Config entry whose runtime_data holds the MissionStore.
        mission:         cleanMissionStatus dict from the end-of-mission MQTT message.
        reported:        Full reported state dict from the same MQTT message.
        zones:           Zone names captured at mission START (not end).
        observed_rooms:  Rooms the tracker saw worked in (_observed_rooms);
                         None when tracking did not run.
        rooms_are_guesses: The robot gave no room-change signal, and the
                         cloud's room events will follow (_rooms_are_guesses):
                         the tracked rooms are kept aside, not recorded.
        start_ts:        mssnStrtTm cached at mission START. The 980/900-series
                         firmware resets this field to 0 in the end MQTT message,
                         so it must be captured when the cleaning phase begins.
        nstuck_delta:    bbrun.nStuck delta since mission start. Using the delta
                         rather than the lifetime counter prevents marking every
                         mission as stuck when bbrun arrives in the same packet.
        npicks_delta:    v3.2.0 ANOMALY-EXPLAIN — bbrun.nPicks delta since mission
                         start, same delta-not-lifetime-counter reasoning as
                         nstuck_delta. >0 means the robot was physically picked
                         up during this mission. Unlike nstuck_delta (only used
                         to derive `result`), this IS stored directly on the
                         record — there's no other field it could be inferred
                         from later.
        recharge_min:    F4e — minutes spent recharging mid-mission, accumulated
                         from rechrgM fields across hmMidMsn phase entries.
        result_override: F6c — when set, overrides the computed result string
                         (e.g. "blocked_timeout" from BlockingManager).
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
        # Fallback: wall-clock at recording time (duration will be ~0).
        # Should not be reached after the closure fix — log for diagnostics.
        started_at = now
        robot_logger(_LOGGER, entry).warning(
            "MissionStore: mission end without a known start time — "
            "duration 0 if it is recorded"
        )

    phase = mission.get("phase", "")
    # THE MISSION, NOT THE LAST FRAME. `mission.error` is whatever the
    # end message carried; `mission_error_code` is whatever appeared at
    # any point. An error that fires mid-drive and clears itself -- the
    # 42 that filed a failed mission as `completed` -- is only in the
    # second.
    error_code: int = (mission.get("error", 0) or 0) or mission_error_code

    result = _result_of(phase, error_code, nstuck_delta, result_override)

    elapsed_sec = (now - started_at).total_seconds()
    duration_min = max(0, round(elapsed_sec / 60))
    # A recharge is part of the mission, never longer than it (review of
    # 4.9.0b5, S3).
    recharge_min = min(recharge_min, duration_min) if start_ts else recharge_min

    # Merge bbrun + runtimeStats — mirrors entity.py run_stats.
    # On i-series (lewis firmware) hr lives in runtimeStats, not bbrun.
    bbrun = merged_top_level(entry, reported, "bbrun")
    runtime = merged_top_level(entry, reported, "runtimeStats")
    bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0

    # v2.9.0 DAILY-DIGEST — chemistry-aware lifetime charge-cycle snapshot at
    # mission end, mirrors bbrun_hr above: a per-mission absolute-counter
    # snapshot, not a delta. api_views.py computes the cross-day delta the
    # same way it already does for bbrun_hr (filter_hours_today). None when
    # bbchg3 can be entirely absent (confirmed on 600-series AND on a j7+
    # running sapphire firmware — not a 600-series-exclusive phenomenon,
    # see MISSIONSTORE_FIELD_REGISTRY.md's raw vacuum_state findings).
    battery_cycles = active_charge_cycles(merged_top_level(entry, reported, "bbchg3"))

    phase_at_error: str | None = phase if error_code else None

    self_recovered: bool | None = (
        True  if result == "stuck_and_resumed"   else
        False if result == "stuck_and_abandoned" else
        None
    )

    # v3.2.0 TEAM-INDICATOR — was this mission part of an Imprint Link
    # team clean? lastCommand.params.team.team_id is only present when the
    # mission was started as part of a multi-robot team routine (confirmed
    # via KingAntDesigns' j7+ field data — three scheduled team routines +
    # the actual last mission run). Purely informational; None on ordinary
    # single-robot missions, which is the vast majority.
    last_cmd_for_team = merged_top_level(entry, reported, "lastCommand")
    team_id: str | None = (
        (last_cmd_for_team.get("params") or {}).get("team") or {}
    ).get("team_id")

    record = MissionRecord(
        id=f"m_{int(started_at.timestamp())}",
        started_at=started_at.isoformat(),
        ended_at=now.isoformat(),
        duration_min=duration_min,
        # v2.8.2: "or None" added — some robots (confirmed: 980 9-series with
        # aftermarket NiMH battery) report cleanMissionStatus.sqft as a literal
        # 0 rather than omitting the field, even for missions lasting hours.
        # Without this, the merge-precedence rule ("never overwrite a
        # non-None value") permanently locks out cloud backfill, even though
        # the cloud often has a real area value for the same mission. A
        # genuine 0-sqft mission is indistinguishable from "no data" anyway,
        # so this loses nothing and lets backfill work as intended.
        area_sqft=mission.get("sqft") or None,   # None for 600-series — correct
        result=result,
        initiator=mission.get("initiator", "none"),
        zones=zones,
        # WHAT IT WAS ASKED TO CLEAN (4.3.4): `rooms` or `whole_home`.
        # Empty `zones` alone read as missing data; None before 4.3.4 and
        # for a mission whose start was not seen.
        scope=scope,
        # WHAT WAS ACTUALLY CLEANED, alongside what was asked for.
        #
        # `zones` is resolved at mission START -- the request. A room
        # the robot never reached is in it all the same.
        #
        # The completed-room source is `timeline.finEvents`, and the
        # timeline is Prime-only. On Classic the resolution therefore
        # found nothing every time and the vacuum attribute held
        # whatever it had last managed to resolve: @ScenicSystemsLLC saw
        # all seven rooms of a whole-house run still listed after two
        # separate two-room missions.
        #
        # Room tracking now confirms transitions from observations on
        # both generations, so the rooms it advanced through are rooms
        # the robot worked in. Stored under the key the resolver already
        # falls back to, so no new source is needed -- the timeline
        # still wins where it exists, because it reports real
        # completions with a status.
        last_cleaned_rooms=[
            room for room in (
                [] if rooms_are_guesses and observed_rooms is not None
                else observed_rooms if observed_rooms is not None else zones
            )
            # NOT A SKIPPED ROOM (4.4.2): room tracking passed through it,
            # which is not cleaning it.
            if room not in skipped[0]
        ],
        # ROOMS SKIPPED BY COMMAND (4.4.2, @Thonno): names, and the
        # region ids room history leaves out of the cloud's room events
        # (MissionStore). On lewis a skipped room ends on status 3 with
        # some floor done, which otherwise reads as cleaned.
        skipped_rooms=list(skipped[0]),
        skipped_rids=list(skipped[1]),
        error_code=error_code if error_code else None,
        bbrun_hr=bbrun_hr,
        battery_cycles=battery_cycles,   # v2.9.0 DAILY-DIGEST
        recharge_min=recharge_min if recharge_min > 0 else None,  # F4e
        # F8b — error context fields (None when no error or no pose data)
        error_position_mm=_error_position(entry, reported) if error_code else None,
        phase_at_error=phase_at_error,
        self_recovered=self_recovered,
        # WHEN IT GOT STUCK (4.4.0), so the cloud's timeline can still
        # settle the outcome once it arrives (MissionStore
        # _merge_cloud_fields): at mission end it is almost never there.
        stuck_at_ts=int(stuck_at) if stuck_at else None,
        team_id=team_id,   # v3.2.0 TEAM-INDICATOR
        npicks_delta=npicks_delta,   # v3.2.0 ANOMALY-EXPLAIN
    )
    # B12 (4.6.0): the battery the mission used; none for one that
    # recharged on the way (mission_battery.py).
    mission_battery.apply(record, mission_battery.finish(
        data, None if ended_at_ts else mission_battery.level_now(entry, reported),
        recharged=recharge_min > 0,
    ))
    # #257: the travel route's room changes, for the check against the
    # cloud's timeline (travel_rooms); only where the robot sends it.
    if travel_room_changes is not None:
        record.travel_room_changes = int(travel_room_changes)
    if ended_by:
        record.ended_by = ended_by
    if map_id and scope == "rooms":
        record.requested_map_id = map_id
    if ended_at_ts:
        # Its end was not seen: the cloud's copy, if there is one, gives
        # it (MissionStore._take_cloud_end; review of 4.9.0b5, B1).
        record.end_unknown = True
    _note_room_times_and_estimate(data, record)
    _note_where_the_rooms_come_from(record, observed_rooms, rooms_are_guesses)

    # NOT A MISSION: "completed", nothing cleaned, nothing stuck or lifted,
    # and either under half a minute from a known start or no start at
    # all. A tester's 980 stored eleven short ones among sixteen records
    # -- five within five minutes on one evening -- and iRobot's own
    # history has none of them. They counted as missions everywhere a
    # mission is counted.
    #
    # WITHOUT A START TOO (4.5.2, the maintainer's 980 on 23 October):
    # its battery ran out at 09:48 and ended mission 462; at 14:47 a
    # "completed" run with no start, no area and no mission number was
    # recorded, and iRobot's history has nothing after 462. A real
    # mission ends with the area it cleaned, so one with an unknown start
    # is kept as long as it cleaned something.
    # Not done by the robot's own count (#339): the counters were there
    # when the mission ended. No other end is cancelled without a reason.
    _cancelled_by_count = result_override == "cancelled" and not ended_by
    if _cancelled_by_count:
        record.result_from_counters = True
    _nothing_happened = (
        # Counted as not done, it is no more a mission when it is this short.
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

    # AFTER THE RECORD IS BUILT: what it is built from is reset for the
    # next mission while the counters are waited for.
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
    # F6c — result_override takes precedence (e.g. "blocked_timeout")
    if result_override:
        return result_override
    if error_code:
        return "error"
    if phase == "cancelled":
        return "cancelled"
    if nstuck_delta > 0:
        # F6h — default to stuck_and_abandoned; caller may override to
        # stuck_and_resumed if the phase returned to "run" after the stuck event.
        return "stuck"
    return "completed"


def _error_position(entry: RoombaConfigEntry, reported: dict[str, Any]) -> dict[str, Any] | None:
    """Where the robot stood when the mission ended on an error, in mm."""
    # F8b — capture error context at mission end
    # pose is None for firmware 3.20+ and 600-series; absent when null.
    _pose = merged_top_level(entry, reported, "pose")
    pose_point = _pose.get("point") if _pose else None
    if pose_point:
        try:
            # v2.9.0 — firmware reports cm, not mm. See POSE_POINT_CM_TO_MM
            # in const.py.
            return {
                "x": float(pose_point.get("x", 0)) * POSE_POINT_CM_TO_MM,
                "y": float(pose_point.get("y", 0)) * POSE_POINT_CM_TO_MM,
            }
        except (TypeError, ValueError):
            pass
    return None


def _note_room_times_and_estimate(data: RoombaData, record: MissionRecord) -> None:
    """What the mission's timer knows at its end."""
    # B9 (4.6.0): the room times room tracking learned in this mission
    # without a cloud account, which takes each one (room_times).
    _learned = data.mission_timer_store.learned_rooms if data.mission_timer_store is not None else None
    if isinstance(_learned, list) and _learned:
        record.room_learning = [dict(row) for row in _learned]
    # B11 (4.6.0): what the run was estimated to take, to measure the
    # estimates against what missions took (estimate_quality.py).
    _estimate = data.mission_timer_store.total_estimated_sec if data.mission_timer_store is not None else None
    if isinstance(_estimate, (int, float)) and not isinstance(_estimate, bool) and _estimate > 0:
        # With the fixed time per mission (4.9.0): what the mission is
        # estimated to take, not only its rooms.
        record.estimated_duration_min = round((float(_estimate) + overhead_sec(data)) / 60, 1)


def _note_where_the_rooms_come_from(
    record: MissionRecord, observed_rooms: list[str] | None, rooms_are_guesses: bool
) -> None:
    """Say so on the record where its rooms are a guess or only the request."""
    # GUESSES WAIT FOR THE CLOUD (4.2.15). A robot that reports no room
    # change (no travel signal, no position) leaves room tracking to the
    # clock, and the rooms it names are a guess. @ScenicSystemsLLC's
    # Braava recorded two rooms of a five-room plan after a run that
    # ended stranded -- neither confirmed by anything. With a cloud
    # account the real answer arrives minutes later as room events
    # (store_rooms_from_timelines); until then the record claims no
    # rooms, and the guess is kept beside it for a mission the cloud
    # never reports (MissionStore._record_room_names).
    if rooms_are_guesses and observed_rooms is not None:
        record.tracked_rooms = list(observed_rooms)
        record.rooms_source = ROOMS_AWAITING_CLOUD
    elif observed_rooms is None and record.last_cleaned_rooms:
        # ASKED FOR, NOT SEEN (4.5.0). Without room tracking the list
        # above is `zones`: the rooms the mission was sent to. They stay
        # -- nothing better is known until the cloud answers -- but the
        # record says what they are, and so do the vacuum and the last
        # mission sensor. A room the robot never reached was shown as
        # cleaned (#196 side note).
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
        # A REPLAY OF AN END ALREADY RECORDED (same start, within two
        # minutes): what it adds is merged, and that is all. It went on
        # as a new mission and fired roomba_plus_mission_completed a
        # second time, so an automation on "finished cleaning" ran twice.
        # Saved, and the entities read the merged record.
        await data.mission_store.async_save(hass, entry.entry_id)
        _blid = (getattr(entry, "data", None) or {}).get(CONF_BLID)
        if _blid:
            async_dispatcher_send(hass, mission_store_changed_signal(_blid))
        return
    if not await data.mission_store.async_append(record):
        # NOT STORED: the same mission is already there -- a re-
        # delivered end, or one mission recorded under a second id.
        # Whatever it added was folded in; nothing past this point
        # (completion event, baselines, statistics) may run twice.
        await data.mission_store.async_save(hass, entry.entry_id)
        return
    await data.mission_store.async_save(hass, entry.entry_id)
    # AND SHOW IT NOW (4.2.15). Entities re-render on robot messages,
    # and a robot that has just docked sends few: the vacuum's
    # `last_cleaned_rooms` kept an earlier mission's ["Guest Bathroom"]
    # after @ScenicSystemsLLC's Braava had recorded a five-room run. The
    # cloud merge got this signal in 4.2.14; a local record needs it too.
    _blid = (getattr(entry, "data", None) or {}).get(CONF_BLID)
    if _blid:
        async_dispatcher_send(hass, mission_store_changed_signal(_blid))

    if data.robot_profile_store is not None:
        await _learn_relocalisations(hass, entry, data.robot_profile_store, reported)
        await _learn_battery_capacity(hass, entry, data.robot_profile_store, reported)

    # Not for a mission that ended while Home Assistant was away (C8):
    # an automation must not act hours later on a mission long over.
    if not ended_while_away:
        _fire_mission_completed(hass, entry, record, result=result, zones=zones, nstuck_delta=nstuck_delta)

    # F6g — reset consecutive skip counter on any successful completion
    if result == "completed" and data.maintenance_store is not None:
        if data.maintenance_store.consecutive_skips > 0:
            data.maintenance_store.consecutive_skips = 0
            _LOGGER.debug("MissionStore: consecutive_skips reset on completed mission")
            await data.maintenance_store.async_save(hass, entry.entry_id)

    # F6e — check for mixed schedule patterns after each mission
    # Guard: only fire when hass is fully initialised (has config attribute)
    if getattr(hass, "is_running", False):
        from .repairs import async_check_mixed_schedule, async_check_mission_anomaly
        entry.async_create_task(
            hass, async_check_mixed_schedule(hass, entry)
        )
        # L3 — check for consecutive anomalous missions after each append
        entry.async_create_task(
            hass, async_check_mission_anomaly(hass, entry)
        )

    # Update L3 runtime error state.
    # Only update on error/stuck — do NOT clear on completed so the last
    # error remains visible until the next error occurs.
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
    # v3.1.0 L9-MAP — update the personal relocalisation baseline.
    # Same gate as the MissionStore record itself (this function only runs
    # when had_cleaning_phase was True, i.e. a genuine cleaning mission
    # occurred) — avoids polluting the baseline with the automatic nMssn
    # increments that happen at "mission ready" without any actual cleaning
    # (field-confirmed by Thonno: mssnNavStats resets to near-zero values on
    # those pseudo-missions, which would corrupt a baseline meant to reflect
    # real navigation behaviour).
    nav_stats = reported.get("mssnNavStats")
    # AN EMPTY RECORD IS NOT A MEASUREMENT OF ZERO.
    #
    # Two of three robots on the same `lewis` firmware report
    # `mssnNavStats` with EVERY counter at zero -- no landmarks
    # seen, none tracked, no relocalisations -- during a mission and
    # after it, unchanged. A robot navigating by vSLAM does not see
    # zero landmarks; the record is simply never populated on those
    # units (@veronoicc, i7+ and i8+).
    #
    # `reLc` feeds a per-robot percentile of localisation quality.
    # Taking those zeros as real readings fills that distribution
    # with values the robot never measured, and the percentile then
    # describes nothing.
    #
    # `gLmk` and `lmk` are the tell: a genuine record has landmarks
    # in it even when `reLc` is legitimately 0.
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
            # v3.5.0 Repairs redesign — the reloc_rate_elevated Repair
            # Issue was removed; RoombaRelocalisationRateSensor now
            # exposes percentile_rank directly (see
            # RobotProfileStore.reloc_percentile_rank()), computed
            # fresh from update_reloc_baseline() above whenever the
            # sensor is read — no separate check call needed here.


async def _learn_battery_capacity(
    hass: Any, entry: RoombaConfigEntry, rps: RobotProfileStore, reported: dict[str, Any]
) -> None:
    """The battery's capacity after this mission, for its own baseline."""
    # v3.1.0 L9-BATTERY — record this mission's estCap observation into
    # the noise-floor baseline. Same had_cleaning_phase gate as above —
    # a consistent per-mission cadence is what the noise-floor baseline
    # is meant to characterise; recording on every MQTT update instead
    # would mix in mid-mission jitter unrelated to charge-cycle deltas.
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
                # F12e — advance the lifetime energy high-water here,
                # where RobotProfileStore is already being persisted:
                # the sensor read path stays side-effect-free and a
                # restart between polls cannot lose the floor.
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
    # v2.9.0 EVENT-BUS — fire roomba_plus_mission_completed for automations.
    # entry_id + name included (unlike the older L6 presence events) so
    # multi-robot installs can filter without a separate lookup.
    #
    # v3.2.0 UX fix — the ANOMALY-EXPLAIN result is folded directly into
    # the payload instead of requiring the user to (a) know the
    # explain_mission service exists and (b) call it themselves after
    # every mission. The record was appended above, so explain_mission()
    # sees it; the computation is once-per-mission-end, negligible.
    # Payload shape is CONSTANT: the three explanation fields are always
    # present (null when not anomalous) so automation templates never
    # have to guard against missing keys depending on the mission.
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
            # Why it ended before it was done, without an error
            # (`low_battery`), else None.
            "ended_by": record.ended_by,
            "is_anomalous": bool(explanation.get("is_anomalous", False)),
            "anomaly_reason": explanation.get("anomaly_reason"),
            "recommended_action": explanation.get("recommended_action"),
            "robot_lifted": bool(explanation.get("robot_lifted", False)),
            # One schema on both generations (4.2.19): the Prime sync
            # sends these two as well, and a card reads one shape.
            "mission_id": record.id,
            "missions_added": 1,
        },
    )
