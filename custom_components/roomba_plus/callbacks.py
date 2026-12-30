"""What the messages of a Classic robot mean: missions, rooms, trouble, maps.

roombapy calls the functions made here for every message. The mission's
state between messages is in mission_flow.py, its record in mission_end.py.

Why the rules are as they are: docs/development/missions.md#start-and-end
and docs/development/rooms.md#the-next-room
"""
from __future__ import annotations

from time import monotonic

import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util
from homeassistant.core import HomeAssistant, callback

from .const import (
    lifetime_hours,
)
from .mission_request import (
    cached_last_command,
    hold_command,
    note_next_command,
    note_start_command,
    requested_map,
    requested_room_names,
    requested_scope,
)
from .mission_rules import mission_command_regions
from .area_resolver import async_room_area_fields
from . import mission_battery
from .cloud_catch_up import CLOUD_CATCHUP_MISSION_MATCH_SEC
from .mission_end import async_record_mission
from . import travel_rooms
from .mission_started import fire_mission_started
from .mission_counters import MissionCounters
from .mission_flow import MissionEnded, MissionFlow, MissionStarted
from .mission_flow import MissionState as _MissionState
from .mission_timeline import ROOM, recovered_after_stuck, reports
from .mission_timer_store import MissionTimerStore
from .const import ANY_MISSION_END_PHASES, CLEANING_PHASES, DRIVE_HOME_PHASES, CONF_CORRELATION_ENTITIES, END_SIGNAL_DEBOUNCE_COUNT, END_SIGNAL_MIN_HOLD_SECONDS, EVENT_MAP_RETRAIN_COMPLETED, EVENT_MAP_RETRAIN_STARTED, EVENT_ROOM_COMPLETED, ROOM_TRANSITION_CANDIDATE_PHASES, UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS
from .room_times import (
    add_run,
    cleaning_mode,
    current_cleaning_mode,
    remember as remember_room_time,
    robot_default_mode,
)
import time as _time_mod

if TYPE_CHECKING:
    from .cloud_coordinator import IrobotCloudCoordinator
    from .models import RoombaConfigEntry, RoombaData

from .cloud_coordinator import user_map_versions
from .reported_state import loaded_data, merged_top_level
from .room_plan import update_room_progress
from .structural_failures import record_failure, record_success
from .stuck import fire_stuck
from .robot_log import robot_logger

_LOGGER = logging.getLogger(__name__)

# The phases that begin a mission. Which phases end one is decided in
# _read_end_signal.
_ACTIVE_CLEANING_PHASES: frozenset[str] = CLEANING_PHASES

#: Kept as a name (tests import it): const.ANY_MISSION_END_PHASES.
_MISSION_END_PHASES: frozenset[str] = ANY_MISSION_END_PHASES

#: Cycles that are not a cleaning. Only what a recording has shown: `dock`,
#: for one, is an active cycle elsewhere (button_prime.py).
#: Why: docs/development/missions.md#a-start-needs-a-cleaning-phase-and-a-cycle-that-is-not-evac
_NON_MISSION_CYCLES: frozenset[str] = frozenset({"evac"})

# Phases that come between two rooms as well as at the end of a mission.
_ROOM_TRANSITION_CANDIDATE_PHASES = ROOM_TRANSITION_CANDIDATE_PHASES
_END_SIGNAL_DEBOUNCE_COUNT = END_SIGNAL_DEBOUNCE_COUNT
_END_SIGNAL_MIN_HOLD_SECONDS = END_SIGNAL_MIN_HOLD_SECONDS
_UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS = UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS

# The share of a room's expected time after which such a phase counts as the
# end of the room. Low, since large rooms take longer than the average.
_ROOM_TRANSITION_MIN_ELAPSED_RATIO: float = 0.5
#: A drive that ends sooner than this after entering a room stays within it. A
#: judgement: the measured drives from room to room took 8 to 32 s.
_ROOM_TRANSITION_MIN_SECONDS: float = 60.0

#: A drive that starts this soon after the mission leads to the first room.
#: Why: docs/development/rooms.md#a-drive-to-or-from-the-dock-is-no-room-change
_DRIVE_OFF_DOCK_SECONDS: float = 60.0

#: A drive that ends in one of these phases leads to the dock.
_DRIVE_HOME_PHASES: frozenset[str] = DRIVE_HOME_PHASES


def _observed_rooms(entry: RoombaConfigEntry, last_room_worked: bool = True) -> list[str] | None:
    """The planned rooms the robot worked in: every one before the current, and
    the current one when `last_room_worked`.

    None when nothing was tracked; the caller then uses the rooms asked for. An
    empty list when no room was worked in.

    Why: docs/development/rooms.md#a-room-reached-is-not-a-room-cleaned
    """
    try:
        data = loaded_data(entry)
        store = data.mission_timer_store if data is not None else None
        planned = list((store.planned_rooms if store is not None else None) or [])
        if not planned:
            return None
        index = max(0, min(int((store.current_room_idx if store is not None else 0) or 0), len(planned) - 1))
        return planned[: index + 1] if last_room_worked else planned[:index]
    except Exception:  # noqa: BLE001
        robot_logger(_LOGGER, entry).debug(
            "Rooms worked: room tracking unreadable, using the requested rooms",
            exc_info=True,
        )
        return None


def _start_position_rooms(entry: RoombaConfigEntry) -> None:
    """Start a 900-series mission without visited rooms. They are reset with the
    room plan otherwise, and a mission of the whole floor has none.
    """
    runtime = loaded_data(entry)
    if runtime is None or runtime.room_seg_store is None:
        return
    tracker = runtime.position_room if runtime is not None else None
    if tracker is not None:
        tracker.reset()


def _rooms_seen_by_position(entry: RoombaConfigEntry, zones: list[str]) -> list[str] | None:
    """The named rooms the position of a 900-series robot was in; None when it was
    in none, and the rooms asked for are used.

    Why: docs/development/rooms.md#a-room-reached-is-not-a-room-cleaned
    """
    runtime = loaded_data(entry)
    if runtime is None or runtime.room_seg_store is None:
        return None
    tracker = runtime.position_room if runtime is not None else None
    if tracker is None or tracker.last_in_room is None:
        return None
    return [room for room in tracker.visited if room in zones]


def _the_last_room(entry: RoombaConfigEntry, ms: _MissionState) -> tuple[str, int, float] | None:
    """The room the mission ended in, its index and the time in it: where the
    robot ran last, unless that room was skipped.
    """
    mts = entry.runtime_data.mission_timer_store
    planned = mts.planned_rooms if mts is not None else None
    if mts is None or not isinstance(planned, list) or not planned or not ms.ran_in_room:
        return None
    idx = mts.current_room_idx
    idx = max(0, min(idx if isinstance(idx, int) else 0, len(planned) - 1))
    room = planned[idx]
    skipped = mts.skipped_rooms
    if isinstance(skipped, list) and room in skipped:
        return None
    seconds = mts.time_in_current_room_sec
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        seconds = 0.0
    return room, idx, float(seconds)


def _learn_the_last_room(entry: RoombaConfigEntry, ms: _MissionState, mission: dict[str, Any] | None = None) -> None:
    """Learn the time of the last room, which no next room ends.

    Called before the record is written, so that it is in there. The mode is the
    last one that cleaned: the end message says 0.

    Why: docs/development/rooms.md#a-room-teaches-its-own-time
    """
    if entry.runtime_data.cloud_coordinator is not None:
        return
    last = _the_last_room(entry, ms)
    if last is None:
        return
    room, _idx, seconds = last
    try:
        _reported = entry.runtime_data.roomba_reported_state()
    except Exception:  # noqa: BLE001 -- only the mode's fallback is lost
        _reported = {}
    _remember_measured_room_time(
        entry, room, seconds,
        mode=(
            cleaning_mode(ms.operating_mode or (mission or {}).get("operatingMode"))
            or current_cleaning_mode(_reported)
            or robot_default_mode(_reported)
        ),
        mission_start_ts=ms.mission_start_ts,
    )


def _complete_the_last_room(hass: HomeAssistant, entry: Any, ms: _MissionState) -> None:
    """`room_completed` for the room the mission ended in, only when the robot
    finished the mission itself.

    Why: docs/development/rooms.md#the-last-room-is-reported-at-the-end-of-the-mission
    """
    last = _the_last_room(entry, ms)
    if last is None:
        return
    room, idx, seconds = last
    hass.bus.async_fire(
        EVENT_ROOM_COMPLETED,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "room_name": room,
            "room_idx": idx,
            "duration_sec": round(seconds) if seconds > 0 else None,
            **async_room_area_fields(hass, entry, room),
        },
    )

def _skipped_rooms(entry: RoombaConfigEntry) -> tuple[list[str], list[str]]:
    """(names, region ids) of the rooms skipped by command. Read at the end,
    before the timer store is cleared.
    """
    data = loaded_data(entry)
    store = data.mission_timer_store if data is not None else None
    names = store.skipped_rooms if store is not None else None
    rids = store.skipped_rids if store is not None else None
    return (
        [str(n) for n in names] if isinstance(names, list) else [],
        [str(r) for r in rids] if isinstance(rids, list) else [],
    )


def _leave_room_sent_home(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """Record the room the robot was in when it was sent home as skipped. Only
    with a room plan; twice changes nothing.

    Why: docs/development/rooms.md#a-room-reached-is-not-a-room-cleaned
    """
    data = loaded_data(entry)
    store = data.mission_timer_store if data is not None else None
    if store is None or store.mission_id is None:
        return
    planned = store.planned_rooms
    idx = store.current_room_idx
    if not isinstance(planned, list) or not isinstance(idx, int) or not 0 <= idx < len(planned):
        return
    if store.mark_skipped(idx, hass, entry.entry_id):
        _LOGGER.debug(
            "MissionStore: sent home in planned room %d of %d, recorded as skipped",
            idx + 1, len(planned),
        )


def _rooms_are_guesses(entry: RoombaConfigEntry, *, saw_travelling: bool) -> bool:
    """Whether the tracked rooms are a guess the cloud will replace: the robot
    never reported a drive, several rooms were planned, and there is an account.
    """
    if saw_travelling:
        return False
    runtime = loaded_data(entry)
    if runtime is None or runtime.cloud_coordinator is None:
        return False
    store = runtime.mission_timer_store if runtime is not None else None
    planned = (store.planned_rooms if store is not None else None) or []
    return isinstance(planned, list) and len(planned) > 1


def _remember_measured_room_time(
    entry: RoombaConfigEntry, room: str | None, seconds: float | None,
    mode: int | str | None = None,
    mission_start_ts: int = 0,
) -> None:
    """Keep how long a room took, for the estimates of the next missions.

    Why: docs/development/rooms.md#a-room-teaches-its-own-time
    """
    if not room or not seconds or seconds <= 0:
        return
    try:
        data = loaded_data(entry)
        profile = data.robot_profile_store if data is not None else None
        if profile is None:
            return
        cache = profile.room_estimate_cache
        _mode = mode if isinstance(mode, str) else cleaning_mode(mode)
        remember_room_time(cache, room, float(seconds), _mode)
        # The run with its mission, as its record will be called, so that it
        # can be taken out again (room_times.mission_keys).
        runs = profile.room_runs
        if isinstance(runs, list) and mission_start_ts:
            add_run(runs, f"id:m_{int(mission_start_ts)}", room, float(seconds), _mode)
        # What was learned, for the mission's record.
        timer = entry.runtime_data.mission_timer_store
        learned = timer.learned_rooms if timer is not None else None
        if isinstance(learned, list):
            learned.append({
                "room": room, "seconds": round(float(seconds), 1),
                "accepted": True, "reason": None,
            })
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: measured %s at %.0fs, kept for next time "
            "(the cloud offers no per-room estimate in auto pass mode)",
            room, seconds,
        )
    except Exception:  # noqa: BLE001
        # Learning is a bonus; the mission goes on without it.
        robot_logger(_LOGGER, entry).debug(
            "AUTO-ADVANCE-ROOM: measured room time not kept", exc_info=True,
        )
        return


def _room_transition_confidence_ok(
    mission: dict[str, Any],
    mts: MissionTimerStore,
    *,
    from_travel: bool = False,
) -> bool:
    """Whether the end of a drive or a phase between rooms may count as a room
    change: no error, the cycle still open, and enough time in the room.

    Why: docs/development/rooms.md#a-phase-between-rooms-counts-only-after-half-the-expected-time
    """
    error_code = mission.get("error", 0) or 0
    if error_code:
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: confidence check failed — "
            "active error_code=%d",
            error_code,
        )
        return False

    cycle = mission.get("cycle", "")
    if cycle not in ("clean", "quick"):
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: confidence check failed — "
            "cycle=%r not in (clean, quick)",
            cycle,
        )
        return False

    # Why: docs/development/rooms.md#an-estimate-never-refuses-what-was-observed
    if from_travel:
        return bool(
            mts.time_in_current_room_sec >= _ROOM_TRANSITION_MIN_SECONDS
        )

    expected = mts.expected_room_sec
    if expected is None or expected <= 0:
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: confidence check failed — "
            "expected_room_sec=%s (no per-room or total estimate available)",
            expected,
        )
        return False  # cannot confirm timing — conservative refusal (see docstring)

    elapsed = mts.time_in_current_room_sec

    _ok = elapsed >= expected * _ROOM_TRANSITION_MIN_ELAPSED_RATIO
    if not _ok:
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: confidence check failed — "
            "elapsed=%.1fs < expected=%.1fs * ratio=%.2f (room finished "
            "faster than estimated, or robot just entered it)",
            elapsed, expected, _ROOM_TRANSITION_MIN_ELAPSED_RATIO,
        )
    return bool(_ok)



def _mission_recovered_after_stuck(
    entry: RoombaConfigEntry, mission: dict[str, Any], stuck_at: float
) -> bool | None:
    """Whether the cloud's record says that the mission carried on after
    `stuck_at` (wall clock). None when there is no record, or no time.

    Why: docs/development/missions.md#stuck-carried-on-or-gave-up
    """
    if not stuck_at:
        return None
    cc = entry.runtime_data.cloud_coordinator
    if cc is None:
        return None
    mission_id = mission.get("missionId") or mission.get("mission_id")
    if not mission_id:
        return None

    for record in cc.missions:
        if record.cloud_id != mission_id:
            continue
        if record.timeline is None:
            return None
        return recovered_after_stuck(record.events, stuck_at)

    return None



def _mission_already_terminal(entry: RoombaConfigEntry, mssn_strt_tm: int) -> bool:
    """Whether a mission with this start time ended within the last minutes: the
    robot then repeats an old state and starts nothing.

    Why: docs/development/missions.md#the-same-start-time-within-two-minutes-is-not-a-new-mission
    """
    if not mssn_strt_tm:
        return False
    data: RoombaData = entry.runtime_data
    store = data.mission_store
    if store is None:
        return False
    from .mission_store import MissionStore
    candidate_id = f"m_{mssn_strt_tm}"
    # Ended just now, its record still waiting for the robot's counters.
    if candidate_id in data.ended_missions_waiting:
        return True
    now = dt_util.utcnow()
    for r in store.records:
        if (
            MissionStore.base_mission_id(r.id) == candidate_id
            and MissionStore.is_terminal_result(r.result)
        ):
            ended = r.ended_at
            ended_dt = dt_util.parse_datetime(ended) if ended else None
            if ended_dt is None or (now - ended_dt).total_seconds() <= CLOUD_CATCHUP_MISSION_MATCH_SEC:
                return True
    return False


# ── Callback factories ────────────────────────────────────────────────────────

def make_mqtt_stamp_callback(entry: RoombaConfigEntry) -> Any:
    """Note when the robot was last heard, before any entity reads the message.

    roombapy calls the callbacks in the order they were registered, so this one
    goes first: otherwise the message that ends a silence is compared with the
    old time and shows a problem for a moment.

    `last_mqtt_message_ts` at every message, whatever is in it. When the phase
    becomes `run`, `last_run_transition_ts`: a robot that sets off again gets the
    same grace as one that starts, and `mssnStrtTm` does not say that.
    """
    last_seen_phase: str = ""

    def _on_any_message(json_data: dict[str, Any]) -> None:
        nonlocal last_seen_phase
        entry.runtime_data.last_mqtt_message_ts = _time_mod.time()
        reported = json_data.get("state", {}).get("reported", {})
        mission = reported.get("cleanMissionStatus")
        # Every level and phase, to carry the level forward between reports
        # (battery_estimate.py).
        clock = entry.runtime_data.battery_clock
        if clock is not None and isinstance(reported, dict):
            clock.note(
                _time_mod.time(), level=reported.get("batPct"),
                phase=mission.get("phase") if isinstance(mission, dict) else None,
            )
            if "batPct" in reported:
                _keep_battery_clock(entry, clock)
        if not isinstance(mission, dict):
            return
        phase = mission.get("phase", "")
        if phase == "run" and last_seen_phase != "run":
            entry.runtime_data.last_run_transition_ts = _time_mod.time()
        last_seen_phase = phase

    return _on_any_message


def _keep_battery_clock(entry: RoombaConfigEntry, clock: Any) -> None:
    """Save what the battery clock learned of the robot, when it changed."""
    data = entry.runtime_data
    store = data.robot_profile_store
    hass = data.hass_ref
    if store is None or hass is None:
        return
    learned = clock.learned()
    if learned == store.battery_clock:
        return
    store.battery_clock = learned

    async def _save() -> None:
        try:
            await store.async_save(hass, entry.entry_id)
        except Exception:  # noqa: BLE001
            # A failed save loses only what one report taught.
            _LOGGER.debug("Roomba+: battery clock not saved", exc_info=True)

    entry.async_create_task(hass, _save())


def _seed_maintenance_baselines(
    entry: RoombaConfigEntry, reported: dict[str, Any]
) -> None:
    """Give each consumable a starting point once the hours are known. Without one
    a new entry would count the age of the robot as the age of its parts.

    Cheap to call for every message: a part that has one is left alone.
    """
    data = loaded_data(entry)
    store = data.maintenance_store if data is not None else None
    hass = data.hass_ref if data is not None else None
    if store is None:
        return

    current_hr = lifetime_hours({
        "bbrun": merged_top_level(entry, reported, "bbrun"),
        "runtimeStats": merged_top_level(entry, reported, "runtimeStats"),
    })
    if current_hr <= 0:
        return

    # A 600-series does not send its hours again after a reconnect, so the
    # last ones are kept. Saved when they change, once per hour of running.
    noted = store.note_hours(current_hr)

    seeded_now: list[str] = []
    for slot in ("filter", "brush", "side_brush", "clean_base_bag"):
        if getattr(store, f"{slot}_baseline_seeded", True):
            continue
        if getattr(store, f"{slot}_reset_history", None):
            continue
        setattr(store, f"{slot}_reset_hr", current_hr)
        setattr(store, f"{slot}_baseline_seeded", True)
        seeded_now.append(slot)

    if not seeded_now and not noted:
        return

    if seeded_now:
        _LOGGER.debug(
            "MaintenanceStore: seeded %s at %dh, on the first message "
            "carrying runtime hours (setup ran before MQTT had any)",
            ", ".join(seeded_now), current_hr,
        )
    if hass is not None:
        entry.async_create_task(
            hass,
            store.async_save(hass, entry.entry_id),
            eager_start=False,
        )







def _is_drive_off_the_dock(ms: _MissionState, now: float | None = None) -> bool:
    """Whether a drive that starts now leads from the dock to the first room."""
    start = ms.mission_start_ts
    if isinstance(start, bool) or not isinstance(start, (int, float)) or start <= 0:
        return False
    elapsed = (_time_mod.time() if now is None else now) - float(start)
    return 0.0 <= elapsed < _DRIVE_OFF_DOCK_SECONDS


def _evaluate_travel_edge(ms: _MissionState, travelling: bool | None) -> bool:
    """Whether this message is the end of a drive, which may be a room change.

    Writes `ms.travel_started_at`; the caller writes `ms.was_travelling` after
    using the result. `travelling` is None when the robot does not say.
    """
    returned = False
    if travelling is False and ms.was_travelling:
        _drive_sec = (
            (monotonic() - ms.travel_started_at)
            if ms.travel_started_at is not None
            else None
        )
        # How long the drive took says nothing.
        # Why: docs/development/rooms.md#a-drive-that-ends-is-a-room-change
        returned = _drive_sec is not None
        _LOGGER.debug(
            "AUTO-ADVANCE-ROOM: travel ended after %ss -> boundary "
            "candidate (confirmed only if the robot cleaned here)",
            round(_drive_sec, 1) if _drive_sec is not None else "?",
        )
        ms.travel_started_at = None
    elif travelling is True and not ms.was_travelling:
        ms.travel_started_at = monotonic()
    return returned




def _handle_mission_start(
    ms: _MissionState,
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    *,
    phase: str,
    reported: dict[str, Any],
    mission: dict[str, Any],
    candidate_cycle: Any,
    candidate_mission_start_ts: Any,
) -> dict[str, Any]:
    """Begin a new mission and set up its state.

    Returns `mission`, changed when Roomba+ itself started it for the dirt: the
    initiator is then "demand". The caller goes on with what is returned.
    """
    if (
        phase in _ACTIVE_CLEANING_PHASES
        and candidate_cycle not in _NON_MISSION_CYCLES
        and not ms.had_cleaning_phase
        and not _mission_already_terminal(entry, candidate_mission_start_ts)
    ):
        ms.had_cleaning_phase = True
        ms.current_mission_zones = requested_room_names(entry, reported)
        ms.current_mission_map = requested_map(entry, reported)
        _start_position_rooms(entry)
        ms.current_mission_scope = requested_scope(entry, reported)
        note_start_command(entry, reported, ms.current_mission_scope)
        ms.mission_start_ts = candidate_mission_start_ts
        ms.ran_in_room = False
        ms.sent_home = False
        ms.heading_home = False
        ms.saw_travelling = False
        ms.travel_room_changes = 0
        bbrun = merged_top_level(entry, reported, "bbrun")
        ms.nstuck_at_start = bbrun.get("nStuck", 0)
        ms.npicks_at_start = bbrun.get("nPicks", 0)
        # The battery at the start, for what the mission used.
        mission_battery.note_start(
            entry.runtime_data, mission_battery.level_now(entry, reported), mission.get("nMssn"),
        )
        ms.recharge_min_accumulator = 0
        ms.charge_stretch_started = 0.0
        ms.charge_stretch_recharging = False
        ms.recharge_counted_by_robot = False
        ms.finished_by_robot = False
        ms.robot_start_ts = 0
        ms.operating_mode = 0
        ms.home_for_battery = False
        ms.current_leg_rechrgM = 0
        ms.last_recharge_phase_ts = 0.0
        ms._last_mirrored_recharge_min = 0
        ms.had_stuck_event = False
        ms.mission_error_code = 0
        ms.stuck_cleared_ts = 0.0
        ms.stuck_at = 0.0
        ms.stuck_phase_at = 0.0
        _LOGGER.debug(
            "MissionStore: mission started ts=%s nstuck_baseline=%d",
            ms.mission_start_ts, ms.nstuck_at_start,
        )

        # For the times nobody is home; a second call changes nothing.
        _pm = entry.runtime_data.presence_manager
        if _pm is not None:
            try:
                _started_at = (
                    datetime.datetime.fromtimestamp(
                        ms.mission_start_ts, tz=datetime.timezone.utc
                    )
                    if ms.mission_start_ts
                    else datetime.datetime.now(datetime.timezone.utc)
                )
                _pm.record_clean_event(_started_at)
            except Exception:  # noqa: BLE001
                # Logged, because a clean missing from the counts is seen nowhere
                # else.
                _LOGGER.debug(
                    "Roomba+: PresenceManager clean event not recorded",
                    exc_info=True,
                )

        # The outside sensors at the start, if any are chosen; saved at once, so
        # a restart during the mission keeps them.
        _corr_entities = entry.options.get(CONF_CORRELATION_ENTITIES) or []
        _rps_corr = entry.runtime_data.robot_profile_store
        if (
            isinstance(_corr_entities, (list, tuple))
            and _corr_entities
            and _rps_corr is not None
        ):
            def _capture_corr_snapshot() -> None:
                try:
                    values: dict[str, float] = {}
                    for _eid in _corr_entities:
                        _st = hass.states.get(_eid)
                        if _st is None:
                            continue
                        try:
                            values[_eid] = float(_st.state)
                        except (TypeError, ValueError):
                            continue
                    if values:
                        import time as _t_corr
                        _rps_corr.record_correlation_snapshot(
                            values, _t_corr.time()
                        )
                        entry.async_create_task(
                            hass,
                            _rps_corr.async_save(hass, entry.entry_id),
                            name="roomba_plus_corr_snapshot_save",
                        )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("CROSS-CORR snapshot failed", exc_info=True)
            _capture_corr_snapshot()

        # Started by Roomba+ for the dirt within the last 30 seconds: "demand".
        _demand_ts = entry.runtime_data.demand_triggered_ts
        if isinstance(_demand_ts, float):
            import time as _t_mod
            if _t_mod.monotonic() - _demand_ts <= 30.0:
                mission = dict(mission)  # copy to avoid mutating reported state
                mission["initiator"] = "demand"
                entry.runtime_data.demand_triggered_ts = None
                _LOGGER.info("MissionStore: mission initiator overridden → demand")

        # After the override above, so the event names the same initiator.
        ms.start_initiator = mission.get("initiator") or None
        fire_mission_started(
            hass, entry,
            initiator=mission.get("initiator"),
            scope=ms.current_mission_scope,
            rooms=list(ms.current_mission_zones),
            mission_number=mission.get("nMssn"),
        )
        _announce(entry, MissionStarted(
            start_ts=ms.mission_start_ts,
            initiator=mission.get("initiator"),
            scope=ms.current_mission_scope,
            rooms=tuple(ms.current_mission_zones),
            mission_number=mission.get("nMssn"),
            phase=phase,
        ))
    return mission


def _announce(entry: "RoombaConfigEntry", event: Any) -> None:
    """Hand a decision to the entry's MissionFlow (mission_flow.py)."""
    data = loaded_data(entry)
    flow = data.mission_flow if data is not None else None
    if flow is not None:
        flow.announce(event)


#: After an absence longer than this, a mission that ended meanwhile is recorded
#: without `mission_completed`. A restart takes less.
AWAY_FOR_EVENTS_SEC = 600


def _resume_kept_mission(
    ms: _MissionState,
    entry: "RoombaConfigEntry",
    *,
    phase: str,
    mission: dict[str, Any],
    candidate_cycle: Any,
    candidate_mission_start_ts: int,
) -> None:
    """Carry on the mission Home Assistant was restarted in, without a second
    `mission_started`; close one that ended meanwhile.

    Why: docs/development/missions.md#a-restart-of-home-assistant-does-not-end-a-mission
    """
    if ms.had_cleaning_phase:
        return
    data = loaded_data(entry)
    flow = data.mission_flow if data is not None else None
    if flow is None:
        return
    over = candidate_cycle in (None, "", "none") or candidate_cycle in _NON_MISSION_CYCLES
    kept = flow.resumable(candidate_mission_start_ts, mission.get("nMssn"), over=over)
    if kept is None:
        return
    if _mission_already_terminal(entry, kept.get("mission_start_ts") or candidate_mission_start_ts):
        flow.forget()
        return
    entry.runtime_data.mission_battery = flow.restore(kept)
    ms.had_cleaning_phase = True
    if over:
        # Over meanwhile: the end gate closes it. The absence is measured at the
        # restart, not at the robot's first message, which can take hours.
        saved_at = kept.get("saved_at")
        back_at = getattr(flow, "loaded_at", 0.0) or _time_mod.time()
        if isinstance(saved_at, (int, float)) and back_at - saved_at > AWAY_FOR_EVENTS_SEC:
            ms.ended_while_away_at = float(saved_at)
            # What it did after it was last seen is not known: a recharge ends
            # there, and a drive home for the battery may have gone on.
            if ms.charge_stretch_started > 0.0:
                if ms.charge_stretch_recharging and not ms.recharge_counted_by_robot:
                    ms.recharge_min_accumulator += max(0, round(
                        (float(saved_at) - ms.charge_stretch_started) / 60
                    ))
                ms.charge_stretch_started = 0.0
                ms.charge_stretch_recharging = False
            ms.home_for_battery = False
        robot_logger(_LOGGER, entry).info(
            "Mission state: the mission that started at %s ended while Home "
            "Assistant was not running; recording it%s",
            ms.mission_start_ts,
            " (ended at the last time it was seen running, without mission_completed)"
            if ms.ended_while_away_at else "",
        )
    else:
        robot_logger(_LOGGER, entry).info(
            "Mission state: carrying on the mission that started at %s "
            "(Home Assistant restarted during it, now in phase %s)",
            candidate_mission_start_ts, phase,
        )
    _announce(entry, MissionStarted(
        start_ts=ms.mission_start_ts,
        initiator=ms.start_initiator,
        scope=ms.current_mission_scope,
        rooms=tuple(ms.current_mission_zones),
        mission_number=mission.get("nMssn"),
        phase=phase,
    ))




def _confirm_mission_end(
    ms: _MissionState,
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    *,
    end_gate_passes: bool,
    looks_like_end: bool,
    mission: dict[str, Any],
    phase: str,
    reported: dict[str, Any],
    counters: MissionCounters | None = None,
) -> None:
    """Close the mission: work out the result, announce the end, schedule the
    record and reset the state.

    Why: docs/development/missions.md#the-result
    """
    if (
        phase in _MISSION_END_PHASES
        and ms.had_cleaning_phase
        and looks_like_end
        and ms.end_signal_streak >= _END_SIGNAL_DEBOUNCE_COUNT
        and end_gate_passes
    ):
        ms.had_cleaning_phase = False
        ms.end_signal_streak = 0
        ms.end_signal_first_ts = 0.0
        bbrun_end = merged_top_level(entry, reported, "bbrun")
        nstuck_delta = max(0, bbrun_end.get("nStuck", 0) - ms.nstuck_at_start)
        npicks_delta = max(0, bbrun_end.get("nPicks", 0) - ms.npicks_at_start)

        # The robot counts giving up on an empty battery as a stuck.
        # Why: docs/development/missions.md#an-empty-battery-is-not-being-stuck
        _battery_abort = (mission.get("error") == 46)

        result_override: str | None = None
        if _battery_abort and ms.had_stuck_event and nstuck_delta > 0:
            result_override = "error"
        if not _battery_abort and ms.had_stuck_event and nstuck_delta > 0:
            # The robot's own count, its own drive home, the cloud's timeline; the
            # time is the last resort.
            # Why: docs/development/missions.md#stuck-carried-on-or-gave-up
            _resumed = (
                False if counters is not None
                and counters.finished(mission.get("nMssn") or 0) is False
                else True if ms.finished_by_robot
                else _mission_recovered_after_stuck(entry, mission, ms.stuck_at)
            )
            if _resumed is not None:
                result_override = (
                    "stuck_and_resumed" if _resumed
                    else "stuck_and_abandoned"
                )
        if (
            result_override is None
            and not _battery_abort
            and ms.had_stuck_event
            and nstuck_delta > 0
        ):
            elapsed_total = (
                _time_mod.monotonic() - (ms.stuck_cleared_ts if ms.stuck_cleared_ts else 0)
            )
            if ms.stuck_cleared_ts > 0 and elapsed_total > 300:
                result_override = "stuck_and_resumed"
            else:
                result_override = "stuck_and_abandoned"

        # Drove home to recharge and ended there: not done, so `cancelled`, with
        # the reason beside it. An error or a stuck keeps its own result.
        _ended_by: str | None = None
        if (
            result_override is None
            and ms.home_for_battery
            and not _battery_abort
            and not ((mission.get("error", 0) or 0) or ms.mission_error_code)
        ):
            result_override = "cancelled"
            _ended_by = "low_battery"
        # Why: docs/development/missions.md#the-robots-own-count-decides-a-quiet-stop
        if (
            result_override is None
            and nstuck_delta <= 0
            and not ((mission.get("error", 0) or 0) or ms.mission_error_code)
            and counters is not None
            and counters.finished(mission.get("nMssn") or 0) is False
        ):
            result_override = "cancelled"

        _observed = _observed_rooms(entry, last_room_worked=ms.ran_in_room)
        if _observed is None:
            _observed = _rooms_seen_by_position(entry, ms.current_mission_zones)
        # After the record is scheduled: an event must never cost the record.
        _last_room_finished = (
            ms.finished_by_robot
            and not ((mission.get("error", 0) or 0) or ms.mission_error_code)
            and result_override not in ("error", "stuck_and_abandoned", "cancelled")
            # A stuck counted only after the end: the record says `stuck`, and a
            # room is not done where the mission is not.
            and not (result_override is None and nstuck_delta > 0)
        )
        if _last_room_finished:
            try:
                _learn_the_last_room(entry, ms, mission)
            except Exception:  # noqa: BLE001
                robot_logger(_LOGGER, entry).warning(
                    "Room tracking: the last room's time could not be learned",
                    exc_info=True,
                )
        if ms.start_initiator:
            # From the start: a 600-series clears `initiator` at the end.
            mission = {**mission, "initiator": ms.start_initiator}
        _announce(entry, MissionEnded(
            start_ts=ms.mission_start_ts, phase=phase, result_override=result_override,
        ))
        entry.async_create_task(
            hass, async_record_mission(hass, entry, mission, reported, list(ms.current_mission_zones), observed_rooms=_observed, rooms_are_guesses=_rooms_are_guesses(entry, saw_travelling=ms.saw_travelling), start_ts=ms.mission_start_ts, nstuck_delta=nstuck_delta, mission_error_code=ms.mission_error_code, recharge_min=ms.recharge_min_accumulator + ms.current_leg_rechrgM, result_override=result_override, npicks_delta=npicks_delta, scope=ms.current_mission_scope, map_id=ms.current_mission_map, stuck_at=ms.stuck_at if ms.had_stuck_event else 0.0, skipped=_skipped_rooms(entry), travel_room_changes=ms.travel_room_changes if ms.saw_travelling else None, ended_at_ts=ms.ended_while_away_at or None, ended_by=_ended_by, counters=None if ms.finished_by_robot else counters)
        )
        if _last_room_finished and not ms.ended_while_away_at:
            try:
                _complete_the_last_room(hass, entry, ms)
            except Exception:  # noqa: BLE001
                robot_logger(_LOGGER, entry).warning(
                    "Room tracking: the last room's completion could not be "
                    "reported", exc_info=True,
                )
        _mts = entry.runtime_data.mission_timer_store
        if _mts is not None:
            _mts.clear(hass, entry.entry_id)

        ms.current_mission_zones = []
        ms.current_mission_map = None
        ms.current_mission_scope = None
        ms.start_initiator = None
        ms.ended_while_away_at = 0.0
        _flow_ended = entry.runtime_data.mission_flow
        if _flow_ended is not None:
            _flow_ended.forget()
        ms.mission_start_ts = 0
        ms.ran_in_room = False
        ms.sent_home = False
        ms.heading_home = False
        ms.travel_room_changes = 0
        ms.nstuck_at_start = 0
        ms.npicks_at_start = 0
        ms.recharge_min_accumulator = 0
        ms.charge_stretch_started = 0.0
        ms.charge_stretch_recharging = False
        ms.recharge_counted_by_robot = False
        ms.finished_by_robot = False
        ms.robot_start_ts = 0
        ms.operating_mode = 0
        ms.home_for_battery = False
        ms.current_leg_rechrgM = 0
        ms.last_recharge_phase_ts = 0.0
        ms._last_mirrored_recharge_min = 0
        ms.had_stuck_event = False
        ms.stuck_cleared_ts = 0.0
        ms.stuck_phase_at = 0.0


def _position_rooms_active(entry: "RoombaConfigEntry") -> bool:
    """Whether the robot's position decides the room."""
    data = loaded_data(entry)
    tracker = data.position_room if data is not None else None
    return tracker is not None and tracker.active()


def _apply_position_room(
    ms: _MissionState,
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    previous: str | None,
    room: str,
) -> None:
    """Show the room the position confirmed, and report the one the robot left as
    completed, if it was seen in it.

    Why: docs/development/rooms.md#the-position-decides-where-there-is-one
    """
    mts = entry.runtime_data.mission_timer_store
    if mts is None or not ms.mission_start_ts:
        return
    moved = mts.enter_room(room, hass, entry.entry_id)
    if moved is None:
        return
    left, seconds = moved
    ms.cleaned_in_room = False
    ms.ran_in_room = False
    _LOGGER.info(
        "Room tracking: the robot's position puts it in %s (left %s)",
        room, left,
    )
    if left is None or previous is None:
        return
    if entry.runtime_data.cloud_coordinator is None:
        _remember_measured_room_time(
            entry, left, seconds, mode=None, mission_start_ts=ms.mission_start_ts,
        )
    hass.bus.async_fire(
        EVENT_ROOM_COMPLETED,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "room_name": left,
            "room_idx": (
                mts.planned_rooms.index(left) if left in mts.planned_rooms else None
            ),
            "duration_sec": round(seconds) if seconds > 0 else None,
            **async_room_area_fields(hass, entry, left),
        },
    )


def _travel_route_switched_off(entry: RoombaConfigEntry, ms: _MissionState, *, travel_only: bool) -> bool:
    """Count a room change that only a drive tells, and say whether this robot's
    drives are ignored. Counted either way, so that it can be trusted again.

    Why: docs/development/rooms.md#a-robot-whose-drives-do-not-match-the-cloud-loses-them
    """
    if not travel_only:
        return False
    ms.travel_room_changes += 1
    data = loaded_data(entry)
    profile = data.robot_profile_store if data is not None else None
    checks = profile.travel_checks if profile is not None else None
    if isinstance(checks, list) and not travel_rooms.trusted(checks):
        _LOGGER.debug(
            "TRAVEL: drive ended in a cleaning phase, room kept: on this robot "
            "the travel signal has not matched the cloud's room changes"
        )
        return True
    return False


def _advance_room_on_drive_end(
    ms: _MissionState,
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    *,
    mts_upd: MissionTimerStore | None,
    returned_from_travel: bool,
    mission: dict[str, Any],
    phase: str,
) -> None:
    """Show the next planned room when a drive ends or a phase between rooms
    begins, and report the one before as completed.

    Why: docs/development/rooms.md#the-next-room
    """
    if mts_upd is not None and ms.mission_start_ts:
        phase_route = ms.last_phase != phase and phase in _ROOM_TRANSITION_CANDIDATE_PHASES
        travel_route = (
            returned_from_travel and ms.cleaned_in_room
            and phase not in _DRIVE_HOME_PHASES
        )
        if (
            (phase_route or travel_route)
            # A robot on its way home enters no room, not even as it docks.
            and not ms.heading_home
            and _room_transition_confidence_ok(
                mission, mts_upd, from_travel=returned_from_travel
            )
            and not _position_rooms_active(entry)
            and not _travel_route_switched_off(entry, ms, travel_only=travel_route and not phase_route)
        ):
            # How long it took, read before the room changes.
            _measured = mts_upd.time_in_current_room_sec if mts_upd is not None else None
            _finished_room = (
                mts_upd.planned_rooms[mts_upd.current_room_idx]
                if 0 <= mts_upd.current_room_idx < len(mts_upd.planned_rooms)
                else None
            )
            _advanced = mts_upd.advance_room(hass, entry.entry_id)
            # With an account the cloud's timeline teaches it after the mission;
            # both would count one visit twice.
            if _advanced and entry.runtime_data.cloud_coordinator is None:
                try:
                    _reported = entry.runtime_data.roomba_reported_state()
                except Exception:  # noqa: BLE001 -- only the mode's fallback is lost
                    _reported = {}
                _remember_measured_room_time(
                    entry, _finished_room, _measured,
                    mode=(
                        cleaning_mode(mission.get("operatingMode"))
                        or current_cleaning_mode(_reported)
                        or robot_default_mode(_reported)
                    ),
                    mission_start_ts=ms.mission_start_ts,
                )
            if _advanced:
                ms.cleaned_in_room = False
                ms.ran_in_room = False
                _LOGGER.info(
                    "AUTO-ADVANCE-ROOM: advanced to room %d/%d (%s) "
                    "on phase=%s confidence signal",
                    mts_upd.current_room_idx + 1,
                    len(mts_upd.planned_rooms),
                    mts_upd.current_room,
                    phase,
                )
                # The room just left, not the one shown now.
                _completed_idx = mts_upd.current_room_idx - 1
                _completed_room = (
                    mts_upd.planned_rooms[_completed_idx]
                    if 0 <= _completed_idx < len(mts_upd.planned_rooms)
                    else None
                )
                # Fired directly: roombapy calls this on the event loop.
                hass.bus.async_fire(
                    EVENT_ROOM_COMPLETED,
                    {
                        "entry_id": entry.entry_id,
                        "name": entry.title,
                        "room_name": _completed_room,
                        "room_idx": _completed_idx,
                        "duration_sec": (
                            round(_measured)
                            if isinstance(_measured, (int, float))
                            and not isinstance(_measured, bool)
                            and _measured > 0
                            else None
                        ),
                        **async_room_area_fields(hass, entry, _completed_room),
                    },
                )


# ── The end gate's room check ─────────────────────────────────────────

def _cloud_confirms_all_rooms_done(
    ms: _MissionState, entry: "RoombaConfigEntry", planned_rids: list[str]
) -> bool:
    if not planned_rids:
        return False
    cc = entry.runtime_data.cloud_coordinator
    if cc is None:
        return False
    match = next((
        r for r in cc.cloud_missions
        if r.start_ts is not None and abs(r.start_ts - ms.mission_start_ts) <= 120
    ), None)
    if match is None:
        return False
    done_rids = {room.region_id for room in reports(match.events, ROOM) if room.closed}
    confirmed = all(rid in done_rids for rid in planned_rids)
    if confirmed:
        _LOGGER.debug(
            "MissionStore: cloud finEvents confirm all %d planned "
            "room(s) done — marking the mission complete "
            "regardless of where current_room_idx stopped",
            len(planned_rids),
        )
    return confirmed


def _has_unvisited_planned_rooms(
    ms: _MissionState, entry: "RoombaConfigEntry"
) -> bool:
    _mts_check = entry.runtime_data.mission_timer_store
    if _mts_check is None:
        return False
    _rooms = _mts_check.planned_rooms or []
    if not isinstance(_rooms, list) or not _rooms:
        return False
    _room_secs = _mts_check.room_estimates_sec or []
    _has_any_estimate = (
        any(_s is not None for _s in _room_secs)
        or _mts_check.total_estimated_sec is not None
    )
    if not _has_any_estimate:
        # Without any estimate a phase never moves the room on, so rooms left
        # over say nothing.
        return False
    _idx = _mts_check.current_room_idx
    if not isinstance(_idx, int):
        return False
    # Rooms from the position are rooms entered, not a plan to finish.
    if _mts_check.rooms_from_positions is True:
        return False
    _visited = _mts_check.visited_rooms
    if isinstance(_visited, list) and _visited and all(
        i in _visited for i in range(len(_rooms))
    ):
        return False
    if _idx >= len(_rooms) - 1:
        return False
    # The cloud may know already that all are done.
    _master = getattr(entry.runtime_data.roomba, "master_state", None) or {}
    _reported = (_master.get("state") or {}).get("reported") or {}
    _planned_regions = mission_command_regions(
        _reported.get("cleanMissionStatus"), _reported.get("lastCommand"),
        entry.runtime_data.mission_command,
    )
    from .mission_store import MissionStore as _MS2
    _planned_rids = [
        rid for rid in (_MS2.extract_rid(r) for r in _planned_regions) if rid
    ]
    if _cloud_confirms_all_rooms_done(ms, entry, _planned_rids):
        return False
    return True


def _note_firmware(entry: RoombaConfigEntry, reported: dict[str, Any]) -> None:
    """When the robot last changed its firmware."""
    _fw_ver = reported.get("softwareVer")
    if _fw_ver is not None:
        _data = entry.runtime_data
        if (
            _data.last_firmware_version is not None
            and _fw_ver != _data.last_firmware_version
        ):
            _data.firmware_updated_at = _time_mod.time()
            _LOGGER.info(
                "Roomba+: firmware updated %s → %s",
                _data.last_firmware_version, _fw_ver,
            )
        _data.last_firmware_version = _fw_ver


def _note_way_home(ms: _MissionState, hass: HomeAssistant, entry: RoombaConfigEntry, phase: str) -> None:
    """Whether the robot is on its way home, and whether it was sent."""
    if phase == "hmUsrDock" and ms.last_phase != "hmUsrDock" and ms.had_cleaning_phase:
        _leave_room_sent_home(hass, entry)
    if phase == "hmUsrDock" and ms.had_cleaning_phase:
        ms.sent_home = True
    elif phase == "run":
        ms.sent_home = False   # resumed: the plan holds again
    if phase in ("hmUsrDock", "hmMidMsn"):
        ms.heading_home = True
    elif phase == "run":
        ms.heading_home = False


def _note_reported_recharge(ms: _MissionState, reported: dict[str, Any], phase: str) -> None:
    """The minutes of a recharge in `hmMidMsn`: the robot's own, or timed."""
    if phase == "hmMidMsn" and ms.last_phase != "hmMidMsn":
        # Whether the robot counts the minutes is open again for each recharge.
        ms.recharge_counted_by_robot = False
    if phase == "hmMidMsn":
        rechrgM = reported.get("cleanMissionStatus", {}).get("rechrgM")
        if rechrgM is not None:
            # It counts up within one recharge: set, not added.
            ms.current_leg_rechrgM = int(rechrgM)
        elif ms.last_recharge_phase_ts == 0.0:
            ms.last_recharge_phase_ts = _time_mod.monotonic()

    # The recharge is over: its minutes go to the total, timed where the robot
    # did not count them.
    if ms.last_phase == "hmMidMsn" and phase != "hmMidMsn":
        if ms.last_recharge_phase_ts > 0.0:
            elapsed_min = int((_time_mod.monotonic() - ms.last_recharge_phase_ts) / 60)
            ms.recharge_min_accumulator += elapsed_min
            ms.last_recharge_phase_ts = 0.0
        elif ms.current_leg_rechrgM > 0:
            ms.recharge_min_accumulator += ms.current_leg_rechrgM
            ms.recharge_counted_by_robot = True
        ms.current_leg_rechrgM = 0


def _note_recharge_on_dock(
    ms: _MissionState, entry: RoombaConfigEntry, reported: dict[str, Any], mission: dict[str, Any], phase: str,
    *, cycle_open: bool,
) -> None:
    """The minutes of a recharge in `charge`; and start time and mode as the
    robot reports them while it cleans."""
    # A recharge in `charge`, for robots that do not count it.
    # Why: docs/development/missions.md#recharging-is-counted-once
    if cycle_open and ms.had_cleaning_phase:
        # As the robot reports it now, to find the mission after a restart.
        _reported_start = mission.get("mssnStrtTm")
        if isinstance(_reported_start, int) and _reported_start > 0:
            ms.robot_start_ts = _reported_start
        # Only a mode that cleans: between rooms and on the way home a J9+
        # reports 1, travel.
        _reported_mode = mission.get("operatingMode")
        if isinstance(_reported_mode, int) and cleaning_mode(_reported_mode):
            ms.operating_mode = _reported_mode
    if phase == "charge" and cycle_open and ms.had_cleaning_phase:
        if ms.charge_stretch_started == 0.0:
            ms.charge_stretch_started = _time_mod.time()
            # The level it docked at, for the use of each leg.
            mission_battery.note_dock(entry.runtime_data, mission_battery.level_now(entry, reported))
        if mission.get("rechrgTm"):
            ms.charge_stretch_recharging = True
    elif ms.charge_stretch_started > 0.0:
        if ms.charge_stretch_recharging:
            mission_battery.note_resume(entry.runtime_data, mission_battery.level_after_recharge(entry))
        if ms.charge_stretch_recharging and not ms.recharge_counted_by_robot:
            ms.recharge_min_accumulator += round(
                (_time_mod.time() - ms.charge_stretch_started) / 60
            )
        ms.charge_stretch_started = 0.0
        ms.charge_stretch_recharging = False


def _note_who_ends_it(
    ms: _MissionState, entry: RoombaConfigEntry, reported: dict[str, Any], mission: dict[str, Any], phase: str,
    *, cycle_open: bool,
) -> None:
    """Whether the robot finished by itself, and whether it drove home for
    its battery."""
    # `hmPostMsn` is the robot's own end. Driving home in `hmMidMsn` is for the
    # battery, unless the bin is full; `bin.full` can come a moment later, so it
    # is read at each message. On the dock `notReady` 16 says the bin.
    if phase == "hmMidMsn" and ms.had_cleaning_phase:
        ms.home_for_battery = not merged_top_level(entry, reported, "bin").get("full")
    elif phase == "charge" and cycle_open and mission.get("rechrgTm"):
        # It recharges: the battery, whether or not the bin was full too.
        ms.home_for_battery = ms.had_cleaning_phase
    elif phase == "charge" and cycle_open and mission.get("notReady") == 16:
        ms.home_for_battery = False
    elif phase in ("run", "stuck", "hmUsrDock", "hmPostMsn") or (
        phase == "stop" and cycle_open
    ):
        ms.home_for_battery = False
    if phase == "run" and cycle_open:
        # Cleaning again: it was not over after all.
        ms.ended_while_away_at = 0.0
    if phase == "hmPostMsn" and ms.had_cleaning_phase:
        ms.finished_by_robot = True
    elif phase in ("run", "stuck", "hmUsrDock", "hmMidMsn") or (
        # A stop with the cycle open is the user's; one that closes it is how a
        # robot without a dock ends.
        phase == "stop" and cycle_open
    ):
        ms.finished_by_robot = False


def _show_recharge_and_standstill(
    ms: _MissionState, hass: HomeAssistant, entry: RoombaConfigEntry, phase: str, *, cycle_open: bool,
) -> None:
    """The recharge and the standstill so far, for the progress sensor."""
    # So that the progress sensor shows it during the mission. Written only when
    # it changed.
    _live_recharge_min = ms.recharge_min_accumulator + ms.current_leg_rechrgM
    if ms.charge_stretch_recharging and not ms.recharge_counted_by_robot:
        # The running recharge too, rounded as at the end.
        _live_recharge_min += round(
            (_time_mod.time() - ms.charge_stretch_started) / 60
        )
    # Paused or stuck: that time is no progress.
    _mts_standing = entry.runtime_data.mission_timer_store
    if _mts_standing is not None and ms.had_cleaning_phase:
        _mts_standing.note_standing(
            cycle_open and phase in ("stop", "stuck"), hass, entry.entry_id,
        )
    if _live_recharge_min != ms._last_mirrored_recharge_min:
        _mts_for_recharge = entry.runtime_data.mission_timer_store
        if _mts_for_recharge is not None and _mts_for_recharge.mission_id is not None:
            _mts_for_recharge.recharge_min = float(_live_recharge_min)
            _mts_for_recharge.schedule_save(hass, entry.entry_id)
        ms._last_mirrored_recharge_min = _live_recharge_min


def _note_trouble(
    ms: _MissionState, hass: HomeAssistant, entry: RoombaConfigEntry,
    reported: dict[str, Any], mission: dict[str, Any], phase: str,
) -> None:
    """The mission's error, and whether and when the robot got stuck."""
    # The error, whenever it comes.
    # Why: docs/development/missions.md#an-error-counts-for-the-whole-mission
    _err = mission.get("error") or 0
    if isinstance(_err, int) and _err > 0:
        ms.mission_error_code = _err

    if phase == "stuck" and ms.had_cleaning_phase and not ms.stuck_phase_at:
        ms.stuck_phase_at = _time_mod.time()
    # Said once each time it gets stuck, and not for a robot that already was
    # when Home Assistant started.
    if (
        phase == "stuck"
        and ms.had_cleaning_phase
        and ms.last_phase not in ("", "stuck")
    ):
        fire_stuck(hass, entry, entry.runtime_data.roomba_reported_state(), phase=phase)
    if ms.had_cleaning_phase and "bbrun" in reported and not ms.had_stuck_event:
        bbrun_now = reported["bbrun"]
        current_nstuck = bbrun_now.get("nStuck", ms.nstuck_at_start)
        if current_nstuck > ms.nstuck_at_start:
            ms.had_stuck_event = True
            ms.stuck_cleared_ts = _time_mod.monotonic()
            # When it got stuck: a Braava counts it only at the end.
            ms.stuck_at = ms.stuck_phase_at or _time_mod.time()
            _LOGGER.debug("MissionStore: stuck event detected during mission")

    # Back at work after a stuck.
    if ms.had_stuck_event and phase in _ACTIVE_CLEANING_PHASES and ms.last_phase not in _ACTIVE_CLEANING_PHASES:
        if ms.stuck_cleared_ts > 0 and (_time_mod.monotonic() - ms.stuck_cleared_ts) < 1800:
            ms.stuck_cleared_ts = _time_mod.monotonic()  # reset timer for next end


def _read_end_signal(
    ms: _MissionState, entry: RoombaConfigEntry, mission: dict[str, Any], phase: str,
) -> tuple[bool, bool]:
    """Whether this message looks like the mission's end, and whether the
    gate lets an end through: held long enough, no planned room to go."""
    # Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
    _cycle = mission.get("cycle", "")
    _is_inter_room_transition = _cycle in ("clean", "quick")
    _looks_like_end = phase in _MISSION_END_PHASES and not _is_inter_room_transition
    _ambiguous_end_phase = phase in _ROOM_TRANSITION_CANDIDATE_PHASES



    if ms.had_cleaning_phase:
        if not _looks_like_end:
            ms.end_signal_streak = 0
            ms.end_signal_first_ts = 0.0
        elif _ambiguous_end_phase:
            if ms.end_signal_streak == 0:
                ms.end_signal_first_ts = _time_mod.monotonic()
            ms.end_signal_streak += 1
        else:
            # `stop`, `completed` and `cancelled` count at once.
            ms.end_signal_streak = _END_SIGNAL_DEBOUNCE_COUNT

    # Worked out once, for the decision and for the log line that explains it.
    # A streak without a start time has not held for anything.
    _time_held = (
        _time_mod.monotonic() - ms.end_signal_first_ts
        if ms.end_signal_first_ts > 0
        else 0.0
    )
    _time_gate_open = _time_held >= _END_SIGNAL_MIN_HOLD_SECONDS
    # Asked only when it matters: it reads the timer store and the cloud.
    _unvisited_rooms = bool(
        _ambiguous_end_phase
        and phase in _MISSION_END_PHASES
        and ms.had_cleaning_phase
        # The user ended it, whatever rooms are left.
        and not ms.sent_home
        and _has_unvisited_planned_rooms(ms, entry)
        and _time_held < _UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS
    )
    _end_gate_passes = not _ambiguous_end_phase or (
        _time_gate_open and not _unvisited_rooms
    )

    if phase in _MISSION_END_PHASES and ms.had_cleaning_phase:
        _LOGGER.debug(
            "MissionStore: end-phase check phase=%s cycle=%s ambiguous=%s "
            "is_inter_room=%s end_signal_streak=%d time_held=%.3fs "
            "unvisited_rooms=%s",
            phase, _cycle, _ambiguous_end_phase,
            _is_inter_room_transition, ms.end_signal_streak, _time_held,
            _unvisited_rooms,
        )
        if (
            _looks_like_end
            and ms.end_signal_streak >= _END_SIGNAL_DEBOUNCE_COUNT
            and not _end_gate_passes
        ):
            if not _time_gate_open and _unvisited_rooms:
                _reason = "time gate AND unvisited rooms"
            elif not _time_gate_open:
                _reason = "time gate (time_held=%.3fs < %.1fs)" % (
                    _time_held, _END_SIGNAL_MIN_HOLD_SECONDS,
                )
            else:
                _reason = "unvisited rooms (time_held=%.3fs, OK)" % _time_held
            _LOGGER.debug(
                "MissionStore: end-phase burst rejected (%s) — "
                "mission still active",
                _reason,
            )
    return _looks_like_end, _end_gate_passes


def _note_driving(
    ms: _MissionState, entry: RoombaConfigEntry, mission: dict[str, Any], phase: str,
) -> bool:
    """Whether the robot drives or cleans; True when a drive just ended."""
    # Read whatever the phase, since a robot drives during `run`. Bit 0 is
    # `Traveling` on Classic robots only; Prime tells it in its timeline.
    # Why: docs/development/rooms.md#a-drive-that-ends-is-a-room-change
    _mode = (
        mission.get("operatingMode")
        if entry.runtime_data.prime_status_coordinator
        is None
        else None
    )
    _travelling = bool(_mode & 1) if isinstance(_mode, int) else None

    _returned_from_travel = _evaluate_travel_edge(ms, _travelling)

    if _travelling is True and not ms.was_travelling and _is_drive_off_the_dock(ms):
        # Before this drive it backed off the dock and worked in no room.
        ms.cleaned_in_room = False
        ms.ran_in_room = False
    # Not at the message that ends a drive: it says `run` without travel, and
    # the drive would seem to come from a room it worked in.
    if phase == "run" and _travelling is False and not _returned_from_travel:
        ms.cleaned_in_room = True
    if phase == "run" and _travelling is not True:
        ms.ran_in_room = True

    if isinstance(_travelling, bool):
        ms.was_travelling = _travelling
    if _travelling is True:
        ms.saw_travelling = True
    return _returned_from_travel


def make_mission_callback(
    hass: Any,
    entry: RoombaConfigEntry,
) -> Any:
    """The function that follows a robot's missions, for roombapy to call with
    every message. What it remembers is on MissionState.
    """
    # Made at setup, so that the cloud catch-up and the map can listen before
    # the first message.
    flow = entry.runtime_data.mission_flow
    if flow is None:
        _LOGGER.debug("Mission callback: no MissionFlow at setup, making one")
        flow = MissionFlow()
        entry.runtime_data.mission_flow = flow
    ms = flow.state
    # The robot sent its counters when it connected, before this was registered;
    # they come again only after a mission.
    counters = MissionCounters()
    counters.note(merged_top_level(entry, {}, "bbmssn"))
    entry.async_on_unload(counters.flush)

    # So was its last command: with it, a skip after a restart keeps the plan.
    hold_command(entry, cached_last_command(entry))

    # Why: docs/development/rooms.md#the-position-decides-where-there-is-one
    data = loaded_data(entry)
    _position_room = data.position_room if data is not None else None
    if _position_room is not None:
        entry.async_on_unload(
            _position_room.add_listener(
                lambda previous, room: _apply_position_room(
                    ms, hass, entry, previous, room
                )
            )
        )

    def _on_mission_message(json_data: dict[str, Any], _synthetic: bool = False) -> None:

        reported = json_data.get("state", {}).get("reported", {})
        if "lastCommand" in reported:
            note_next_command(entry, reported["lastCommand"])
            hold_command(entry, reported["lastCommand"])
        elif (data := loaded_data(entry)) is None or data.mission_command is None:
            hold_command(entry, cached_last_command(entry))
        # Before the end is read below: one message may have both.
        counters.note(reported.get("bbmssn"))
        if "cleanMissionStatus" not in reported:
            # The hours can come in a message of their own, as from a 600 on its
            # dock.
            if "bbrun" in reported or "runtimeStats" in reported:
                _seed_maintenance_baselines(entry, reported)
            return

        # At every message and not at setup: the hours may come only later.
        _seed_maintenance_baselines(entry, reported)

        _note_firmware(entry, reported)

        mission = reported["cleanMissionStatus"]
        phase = mission.get("phase", "")

        _candidate_mission_start_ts = mission.get("mssnStrtTm") or 0

        # Why: docs/development/missions.md#a-start-needs-a-cleaning-phase-and-a-cycle-that-is-not-evac
        _candidate_cycle = mission.get("cycle")
        _resume_kept_mission(
            ms, entry,
            phase=phase, mission=mission,
            candidate_cycle=_candidate_cycle,
            candidate_mission_start_ts=_candidate_mission_start_ts,
        )
        mission = _handle_mission_start(
            ms, hass, entry,
            phase=phase, reported=reported, mission=mission,
            candidate_cycle=_candidate_cycle,
            candidate_mission_start_ts=_candidate_mission_start_ts,
        )

        _note_way_home(ms, hass, entry, phase)
        _note_reported_recharge(ms, reported, phase)
        _cycle_open = mission.get("cycle") in ("clean", "quick")
        _note_recharge_on_dock(ms, entry, reported, mission, phase, cycle_open=_cycle_open)
        _note_who_ends_it(ms, entry, reported, mission, phase, cycle_open=_cycle_open)
        _show_recharge_and_standstill(ms, hass, entry, phase, cycle_open=_cycle_open)
        _note_trouble(ms, hass, entry, reported, mission, phase)

        # Kept for a restart, with this message's error and stuck.
        if ms.had_cleaning_phase:
            _flow_to_keep = entry.runtime_data.mission_flow
            if _flow_to_keep is not None:
                _flow_to_keep.keep(entry.runtime_data.mission_battery)

        _looks_like_end, _end_gate_passes = _read_end_signal(ms, entry, mission, phase)
        _confirm_mission_end(
            ms, hass, entry, end_gate_passes=_end_gate_passes, looks_like_end=_looks_like_end,
            mission=mission, phase=phase, reported=reported, counters=counters,
        )

        _mts_upd = entry.runtime_data.mission_timer_store
        _returned_from_travel = _note_driving(ms, entry, mission, phase)
        update_room_progress(ms, hass, entry, mts_upd=_mts_upd, phase=phase)


        _advance_room_on_drive_end(
            ms, hass, entry, mts_upd=_mts_upd, returned_from_travel=_returned_from_travel,
            mission=mission, phase=phase,
        )
        ms.last_phase = phase

    @callback
    def _async_recheck_stuck_end_state(_now: Any = None) -> None:
        """Read the last known state again, every 30 seconds, while a mission is open.

        On the event loop (`@callback`): a plain function would run in a thread, and
        the record could not be written from there.

        Why: docs/development/missions.md#the-end-is-checked-every-30-seconds-as-well
        """
        if not ms.had_cleaning_phase:
            return
        cached_state = entry.runtime_data.roomba_reported_state()
        if "cleanMissionStatus" not in cached_state:
            return
        _on_mission_message({"state": {"reported": cached_state}}, _synthetic=True)

    # __init__.py takes it from here and starts the timer.
    _on_mission_message.recheck_stuck_end_state = (  # type: ignore[attr-defined]
        _async_recheck_stuck_end_state
    )

    @callback
    def _async_resume_from_cached_state() -> None:
        """Read the state the robot sent when it connected, for a mission kept before
        the restart: on its dock it may send nothing for hours. Called once the
        platforms are set up, so the map hears of it.
        """
        flow = entry.runtime_data.mission_flow
        if ms.had_cleaning_phase or flow is None or flow.kept is None:
            return
        cached_state = entry.runtime_data.roomba_reported_state()
        if "cleanMissionStatus" not in cached_state:
            return
        _on_mission_message({"state": {"reported": cached_state}}, _synthetic=True)

    _on_mission_message.resume_from_cached_state = (  # type: ignore[attr-defined]
        _async_resume_from_cached_state
    )
    # For tests, to read the state after a message.
    _on_mission_message.state = ms  # type: ignore[attr-defined]
    return _on_mission_message


def make_map_retrain_callback(
    hass: Any,
    cloud_coordinator: IrobotCloudCoordinator,
    entry: RoombaConfigEntry,
) -> Any:
    """The function that reads the cloud again when the robot saved a new map
    version. It saves one after every mission; whether the map changed, the
    cloud tells (make_map_changed_callback).
    """
    last_pmapv: dict[str, str] = {}  # pmap_id → last seen pmapv_id

    async def _refresh(pids: list[str]) -> None:
        try:
            await cloud_coordinator.async_request_refresh()
            record_success("map version refresh")
        except Exception:  # noqa: BLE001
            record_failure("map version refresh", "refreshing after a new map version")
            _LOGGER.debug(
                "Roomba+ cloud: refresh after a new map version failed for pmap(s) %s",
                [p[:12] for p in pids],
                exc_info=True,
            )

    def _on_roomba_message(json_data: dict[str, Any]) -> None:
        reported = json_data.get("state", {}).get("reported", {})
        pmaps: list[dict[str, Any]] = reported.get("pmaps", [])
        changed_pids: list[str] = []
        for pmap_entry in pmaps:
            for pid, pmapv in pmap_entry.items():
                if last_pmapv.get(pid) not in (None, pmapv):
                    _LOGGER.debug(
                        "Roomba+ cloud: the robot saved a new version of pmap %s "
                        "(%s → %s) — refreshing",
                        pid[:12], last_pmapv[pid][:15], pmapv[:15],
                    )
                    changed_pids.append(pid)
                last_pmapv[pid] = pmapv
        if changed_pids:
            entry.async_create_task(hass, _refresh(changed_pids))

    return _on_roomba_message


def make_map_changed_callback(
    hass: HomeAssistant,
    cloud_coordinator: IrobotCloudCoordinator,
    entry: RoombaConfigEntry,
) -> Any:
    """The cloud listener that announces a map the user changed.

    `roomba_plus_map_retrain_started` and `_completed` come one after the other:
    the change is known only once the cloud has been read. The first versions
    seen are the baseline, so a restart announces nothing.
    """
    known = user_map_versions(cloud_coordinator.data)

    @callback
    def _on_cloud_refresh() -> None:
        if not cloud_coordinator.last_update_success:
            return
        for pmap_id, version in user_map_versions(cloud_coordinator.data).items():
            before = known.get(pmap_id)
            known[pmap_id] = version
            if before in (None, version):
                continue
            _LOGGER.info(
                "Roomba+ cloud: map %s was changed (%s → %s)",
                pmap_id[:12], before, version,
            )
            for event in (EVENT_MAP_RETRAIN_STARTED, EVENT_MAP_RETRAIN_COMPLETED):
                hass.bus.async_fire(event, {
                    "entry_id": entry.entry_id, "name": entry.title, "pmap_id": pmap_id,
                })

    return _on_cloud_refresh


def make_map_updating_callback(
    hass: Any,
    entry: RoombaConfigEntry,
) -> Any:
    """The function that tells repairs.py whether the robot is updating its Smart
    Map (`notReady` 67). How long that lasts and when to say so is decided there.

    For Smart Map robots only; the number means something else elsewhere.
    """
    from .const import MAP_UPDATING_NOT_READY

    def _on_roomba_message(json_data: dict[str, Any]) -> None:
        reported = json_data.get("state", {}).get("reported", {})
        mission = reported.get("cleanMissionStatus")
        if mission is None:
            return
        not_ready = mission.get("notReady", 0) or 0
        # Compared as a number: `notReady` is not a bit mask.
        map_updating = not_ready == MAP_UPDATING_NOT_READY

        from .repairs import async_check_map_retrain_workflow
        async_check_map_retrain_workflow(hass, entry, map_updating)

    return _on_roomba_message
