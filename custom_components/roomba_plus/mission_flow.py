"""The one place that says what happens in a mission (4.9-1).

Concept: KONZEPT_4_9_MISSIONSABLAUF. Today three places decide for
themselves when a Classic mission starts and ends -- the mission
callback, the map and the cloud catch-up -- and a rule corrected in one
was missed in the next (review 4.6, A2).

S1: the Classic rules still run in `callbacks.make_mission_callback`.
This object holds their state and announces the two decisions they
make, a mission's start and its end, to whoever listens. Nothing about
the decisions changed. S2 moves the map and the cloud catch-up onto
these announcements, so the end is decided once.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)

#: What a mission keeps across a restart of Home Assistant (4.9-1): who
#: and what started it, the counters its record is measured against, and
#: the recharge so far. The rest of MissionState is about the message
#: before, and starts afresh.
RESUME_FIELDS: tuple[str, ...] = (
    "mission_start_ts", "robot_start_ts", "start_initiator",
    "current_mission_zones", "current_mission_scope", "current_mission_map",
    "nstuck_at_start",
    "npicks_at_start", "recharge_min_accumulator", "current_leg_rechrgM",
    "recharge_counted_by_robot", "charge_stretch_started",
    "charge_stretch_recharging", "had_stuck_event", "stuck_at", "stuck_phase_at",
    "mission_error_code", "saw_travelling", "travel_room_changes",
    "finished_by_robot", "ran_in_room", "operating_mode", "home_for_battery",
)
#: A kept mission older than this is not resumed: no Classic mission,
#: recharges included, runs a day.
RESUME_MAX_AGE_SEC = 24 * 3600
#: While the mission runs it is written at least this often, so the last
#: write says when Home Assistant last saw it running (C8, review of
#: 0800efd): a mission that ended while Home Assistant was away is
#: closed at that time.
KEEP_HEARTBEAT_SEC = 300
_STORE_VERSION = 1


@dataclasses.dataclass(frozen=True)
class MissionStarted:
    """The robot started a mission: what `mission_started` reports."""

    start_ts: int
    initiator: str | None
    scope: str | None
    rooms: tuple[str, ...]
    mission_number: Any
    #: The phase the start was decided on (`run`, `hmMidMsn`, `evac`).
    phase: str = ""


@dataclasses.dataclass(frozen=True)
class MissionEnded:
    """The mission is over, past every gate of the end rule."""

    start_ts: int
    phase: str
    result_override: str | None


MissionEvent = MissionStarted | MissionEnded


@dataclasses.dataclass
class MissionState:
    """Everything `_on_mission_message` remembers between messages.

    Extracted from eighteen `nonlocal` variables of
    `make_mission_callback`. Nothing about the values changed; they
    were only made visible. The comments are the ones that sat beside
    each variable in the factory.
    """

    last_phase: str = ""
    #: The `time` of the start command the room plan was built from
    #: (4.4.0): a newer one during the mission replaces the plan.
    #: `plan_built` turns True once this session has built or adopted it.
    plan_command_time: Any = None
    plan_built: bool = False
    was_travelling: bool = False
    #: Whether the robot reported travelling at any point in this mission
    #: (4.2.15). A robot that never does -- a Braava -- gives room
    #: tracking no room change to see, so the rooms it records are
    #: guesses (_rooms_are_guesses).
    saw_travelling: bool = False
    #: Whether a working mode has been seen since the current room
    #: was entered; see the note in the advance block.
    cleaned_in_room: bool = False
    #: Whether the user sent the robot home in this mission (`hmUsrDock`,
    #: #257). Its end is then no inter-room blip, whatever the plan says.
    sent_home: bool = False
    #: Whether the robot is heading for the dock in this mission (sent
    #: home or recharging), until it runs again (#257). A dock reached
    #: that way is no room change, whichever route would read it as one.
    heading_home: bool = False
    #: How often the travel route moved the room in this mission, or
    #: would have where it is switched off (#257, travel_rooms).
    travel_room_changes: int = 0
    #: Whether the robot has RUN since the current room was entered --
    #: travelling excluded where the robot reports it, counted where it
    #: does not (Braava). Decides whether the last room reached goes
    #: into the mission record (_observed_rooms, 4.2.13). Separate from
    #: `cleaned_in_room`, which needs the travel bit and would drop the
    #: last room on every robot that does not send it.
    ran_in_room: bool = False
    travel_started_at: float | None = None
    current_mission_zones: list[str] = dataclasses.field(default_factory=list)
    #: `rooms` or `whole_home`, captured with the zones (4.3.4).
    current_mission_scope: str | None = None
    #: The map a room mission was sent to, captured with them (4.9.1, I39).
    current_mission_map: str | None = None
    mission_start_ts: int = 0
    nstuck_at_start: int = 0
    # v3.2.0 ANOMALY-EXPLAIN — npicks (bbrun.nPicks) at mission start,
    # mirrors nstuck_at_start exactly. Unlike nStuck, nPicks has no
    # existing proxy visible on the record (nstuck_delta only feeds into
    # `result` classification, never stored directly), so npicks_delta
    # needs its own record field.
    #
    # WHAT IT COUNTS IS NOT SETTLED, and this said "robot picked up off
    # the floor" as though it were. @AlakazipLabs went back through
    # every increment in his archive -- ten of them -- and retracted his
    # own earlier claim that it witnesses a lift:
    #
    #   * eight have no wheel-drop reading at all, and six of those
    #     eight fall inside a dock-leave or dock-contact window
    #   * it did NOT increment when he placed the robot on its dock by
    #     hand
    #
    # So it counts something around dock contact, and a lift may or may
    # not be part of it. The delta is still worth recording -- it
    # correlates with missions that went wrong -- but nothing should
    # present it to a user as "the robot was picked up". n=1 robot.
    npicks_at_start: int = 0
    # v2.8.1 (END-DEBOUNCE) — consecutive-message counter for the genuine-end
    # debounce below. Resets to 0 whenever a message does not look like a
    # genuine end (cycle still active, or phase back in an active phase).
    end_signal_streak: int = 0
    # v2.8.3 — monotonic timestamp of when the current end_signal_streak
    # first started (i.e. when streak went from 0 → 1 on an ambiguous phase).
    # Used together with END_SIGNAL_MIN_HOLD_SECONDS to reject rapid-burst
    # transitions: lewis firmware 22.52.10 sends exactly two consecutive
    # end-looking messages within ~21 ms during an inter-room transition —
    # the count-only gate (END_SIGNAL_DEBOUNCE_COUNT=2) fires on the burst.
    # The time gate ensures the signal must have been present for at least
    # 2 s, which a burst cannot satisfy but a genuinely-docked robot can.
    end_signal_first_ts: float = 0.0
    # F4e — accumulate recharge minutes across mid-mission recharge phases.
    # recharge_min_accumulator = total from COMPLETED legs only.
    # current_leg_rechrgM = live (overwritten, not added) value for the
    # IN-PROGRESS leg — rechrgM is already cumulative for that one leg, so
    # repeated hmMidMsn messages within the same leg must SET this, not add
    # to it, or every message would double-count the same leg's minutes.
    recharge_min_accumulator: int = 0
    current_leg_rechrgM: int = 0
    last_recharge_phase_ts: float = 0.0
    # v2.9.0 — tracks the last value mirrored into MissionTimerStore.recharge_min,
    # so we only write/save when it actually changes (not on every message).
    _last_mirrored_recharge_min: int = 0
    # F6h — stuck recovery tracking
    had_stuck_event: bool = False
    #: Any error seen during the mission, not the one in its last
    #: message. A code that fires and clears -- error 42 on the way to
    #: dock, filed as `completed` -- leaves no trace in the end state.
    mission_error_code: int = 0
    stuck_cleared_ts: float = 0.0
    # Wall-clock time the stuck was detected, to compare with the cloud
    # record's own timestamps. stuck_cleared_ts is monotonic and cannot be.
    stuck_at: float = 0.0
    # Wall-clock time of the first `stuck` phase. A Braava counts the
    # stuck in `bbrun.nStuck` only at the mission's end (@msva17's m6):
    # the stuck is then dated to when it happened, not to the end.
    stuck_phase_at: float = 0.0
    # v2.6.3 A+D — True once robot enters an active cleaning phase in this mission.
    # Replaces the last_phase-in-_CLEANING_PHASES guard so that:
    #   A) stuck → stop/charge correctly triggers mission end (not bypassed)
    #   D) stuck → run does NOT re-fire mission start (no false reset)
    had_cleaning_phase: bool = False
    #: A stretch in `charge` with the cycle still open (4.9-1, S3): when
    #: it began (wall clock, so it survives a reboot of the host: the
    #: monotonic clock starts again with it), and whether the robot said
    #: it was recharging
    #: (`rechrgTm` set) rather than only emptying its bin or waiting with
    #: a full one.
    charge_stretch_started: float = 0.0
    charge_stretch_recharging: bool = False
    #: The robot's own start time as it reports it now: a Combo
    #: Essential moves `mssnStrtTm` 14 s into the mission (@gloopy-purple-
    #: liquid, #286), so a restart is matched on either (review, S2).
    robot_start_ts: int = 0
    #: The robot's last drive home was to recharge (`hmMidMsn`) and it
    #: has not cleaned since: a mission that ends so ran out of battery
    #: (@gloopy-purple-liquid's Combo Essential, #286), `ended_by:
    #: low_battery`.
    home_for_battery: bool = False
    #: A mission that ended while Home Assistant was away, closed at the
    #: last time it was seen running (wall clock; 0 otherwise, C8).
    ended_while_away_at: float = 0.0
    #: The last cleaning mode the mission reported; the end message says
    #: 0 (review, C5).
    operating_mode: int = 0
    #: The robot gave its own figure for this recharge (`rechrgM` > 0);
    #: cleared when the next drive home for a recharge begins.
    recharge_counted_by_robot: bool = False
    #: The robot's last drive home was its own end of the mission
    #: (`hmPostMsn`), not a stop, a send-home or getting stuck: what the
    #: last room's `room_completed` needs (review of S3, S1).
    finished_by_robot: bool = False
    #: Who started the mission, as `mission_started` said (4.9-1): the
    #: record takes it from here, since a 600-series clears `initiator`
    #: in its end message and a demand clean is only named at the start.
    start_initiator: str | None = None


class MissionFlow:
    """A robot's mission: its state, and who hears of its start and end."""

    def __init__(self) -> None:
        self.state = MissionState()
        self._listeners: list[Callable[[MissionEvent], None]] = []
        self._store: Store[dict[str, Any]] | None = None
        self._owner: Any = None
        #: The mission kept before the last restart, until the robot
        #: shows whether it is still running (`resumable`).
        self.kept: dict[str, Any] | None = None
        self._last_saved: dict[str, Any] | None = None
        #: When the kept mission was read: Home Assistant was away from
        #: its last keep until then (C8).
        self.loaded_at: float = 0.0

    async def async_load(self, hass: HomeAssistant, entry: Any) -> None:
        """Read the mission kept before a restart (4.9-1). Writes are
        started on `entry`, so its unload waits for them."""
        self._owner = entry
        entry_id = entry.entry_id
        self._store = Store(hass, _STORE_VERSION, f"roomba_plus_mission_flow_{entry_id}")
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001 -- a lost resume costs figures, not the setup
            _LOGGER.warning("Mission state from before the restart unreadable", exc_info=True)
            data = None
        kept = (data or {}).get("mission")
        self.kept = kept if isinstance(kept, dict) else None
        self.loaded_at = time.time()

    def resumable(
        self, start_ts: Any, mission_number: Any = None, *, over: bool = False,
    ) -> dict[str, Any] | None:
        """The kept mission, if it is the one with this start time -- as
        the mission began or as the robot last reported it -- and not too
        old to be the same run.

        `over`: the robot reports no mission running. Some clear the start
        time once a mission is over (a 600-series, @tankdeer, #286); then
        the mission number tells it, the kept one or the next (C8).
        """
        kept = self.kept
        if not kept:
            return None
        if not start_ts or start_ts not in (
            kept.get("mission_start_ts"), kept.get("robot_start_ts"),
        ):
            battery = kept.get("battery")
            number = battery.get("number") if isinstance(battery, dict) else None
            if not (
                over and not start_ts
                and isinstance(number, int) and isinstance(mission_number, int)
                and mission_number in (number, number + 1)
            ):
                return None
        saved = kept.get("saved_at")
        if not isinstance(saved, (int, float)) or time.time() - saved > RESUME_MAX_AGE_SEC:
            return None
        return kept

    def keep(self, battery: Any) -> None:
        """Save what a restart must not lose, when it changed.

        `battery` is the mission's battery state (mission_battery); the
        charge stretch is kept as wall-clock time, since the monotonic
        clock starts again with the process.
        """
        if self._store is None:
            return
        st = self.state
        snapshot: dict[str, Any] = {f: getattr(st, f) for f in RESUME_FIELDS}
        snapshot["current_mission_zones"] = list(st.current_mission_zones)
        # When the robot last came back after a stuck: monotonic, so kept
        # as wall-clock time (review, S3).
        snapshot["stuck_cleared_at"] = (
            time.time() - (time.monotonic() - st.stuck_cleared_ts)
            if st.stuck_cleared_ts else 0.0
        )
        snapshot["battery"] = dict(battery) if isinstance(battery, dict) else None
        compared = {k: v for k, v in snapshot.items() if k != "stuck_cleared_at"}
        compared["stuck_cleared"] = st.stuck_cleared_ts
        if compared == self._last_saved and (
            self.kept is not None
            and time.time() - (self.kept.get("saved_at") or 0) < KEEP_HEARTBEAT_SEC
        ):
            return
        self._last_saved = compared
        snapshot["saved_at"] = time.time()
        self.kept = snapshot
        self._write({"mission": snapshot})

    def restore(self, kept: dict[str, Any]) -> Any:
        """Put a kept mission back into the state; returns its battery
        state for mission_battery."""
        st = self.state
        for field in RESUME_FIELDS:
            if field in kept:
                setattr(st, field, kept[field])
        st.current_mission_zones = list(kept.get("current_mission_zones") or [])
        cleared_at = kept.get("stuck_cleared_at") or 0.0
        # After a reboot of the host the monotonic clock may be younger
        # than the time since: then it was simply long ago (> 0 still
        # means "came back").
        st.stuck_cleared_ts = (
            max(1e-6, time.monotonic() - max(0.0, time.time() - cleared_at))
            if cleared_at else 0.0
        )
        self._last_saved = None
        return kept.get("battery")

    def forget(self) -> None:
        """The mission is over: nothing to resume after a restart."""
        self.kept = None
        self._last_saved = None
        self._write({"mission": None})

    def _write(self, data: dict[str, Any]) -> None:
        """Written at once, not after a delay: it changes a few times a
        mission (its start, a recharge, a stuck robot), and an entry
        reloaded right after must find it, which the entry's unload
        waiting for the write ensures. The store serialises writes."""
        store = self._store
        if store is not None and self._owner is not None:
            self._owner.async_create_task(
                store.hass, store.async_save(data), "roomba_plus mission flow save",
            )

    @property
    def in_mission(self) -> bool:
        """Whether a mission is running: started, and not yet ended."""
        return self.state.had_cleaning_phase

    def add_listener(self, listener: Callable[[MissionEvent], None]) -> Callable[[], None]:
        """Hear every start and end; returns the call that stops it."""
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def announce(self, event: MissionEvent) -> None:
        """Tell every listener. One that fails is logged and the others
        still hear it: the mission's own bookkeeping must not depend on
        a listener."""
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("A mission listener failed on %s", type(event).__name__)
