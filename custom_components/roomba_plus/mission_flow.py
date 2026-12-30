"""The running mission of a Classic robot: its state, and who hears of it.

`callbacks.make_mission_callback` decides when a mission starts and ends;
this object holds what it remembers, keeps it across a restart and tells
the start and the end to whoever listens.

Why the rules are as they are: docs/development/missions.md#start-and-end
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

#: What a mission keeps across a restart of Home Assistant. The rest of
#: MissionState is about the message before, and starts afresh.
#: Why: docs/development/missions.md#a-restart-of-home-assistant-does-not-end-a-mission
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
#: A running mission is written at least this often: one that ended while
#: Home Assistant was away is closed at the last write.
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
    """Everything `_on_mission_message` remembers between messages."""

    last_phase: str = ""
    #: The `time` of the start command the room plan was built from: a newer
    #: one during the mission replaces the plan. `plan_built` turns True once
    #: this session has built or adopted it.
    plan_command_time: Any = None
    plan_built: bool = False
    was_travelling: bool = False
    #: Whether the robot reported travelling at any point in this mission. A
    #: Braava never does: room tracking then sees no room change, and the
    #: rooms it records are guesses (_rooms_are_guesses).
    saw_travelling: bool = False
    #: Whether a working mode has been seen since the current room was
    #: entered; see the note in the advance block.
    cleaned_in_room: bool = False
    #: Whether the user sent the robot home in this mission (`hmUsrDock`).
    #: Its end is then no pause between rooms, whatever the plan says.
    sent_home: bool = False
    #: Whether the robot is heading for the dock (sent home or recharging),
    #: until it runs again. A dock reached that way is no room change.
    heading_home: bool = False
    #: How often the travel route moved the room in this mission, or would
    #: have where it is switched off (travel_rooms).
    travel_room_changes: int = 0
    #: Whether the robot has run since the current room was entered, without
    #: travelling where it reports that. Decides whether the last room goes
    #: into the record; `cleaned_in_room` would drop it on a Braava.
    ran_in_room: bool = False
    travel_started_at: float | None = None
    current_mission_zones: list[str] = dataclasses.field(default_factory=list)
    #: `rooms` or `whole_home`, captured with the zones.
    current_mission_scope: str | None = None
    #: The map a room mission was sent to, captured with them.
    current_mission_map: str | None = None
    mission_start_ts: int = 0
    nstuck_at_start: int = 0
    #: `bbrun.nPicks` at the start; the record stores the difference.
    #: Why: docs/development/missions.md#npicks-does-not-prove-that-the-robot-was-lifted
    npicks_at_start: int = 0
    #: How many messages in a row look like the end, and when the first of
    #: them came (monotonic).
    #: Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
    end_signal_streak: int = 0
    end_signal_first_ts: float = 0.0
    #: Minutes of the recharges that are over, and of the running one.
    #: `rechrgM` counts up within one recharge, so the latter is set, not
    #: added to.
    recharge_min_accumulator: int = 0
    current_leg_rechrgM: int = 0
    last_recharge_phase_ts: float = 0.0
    #: The last value given to MissionTimerStore, to save only a change.
    _last_mirrored_recharge_min: int = 0
    had_stuck_event: bool = False
    #: Any error seen during the mission, not the one in its last message.
    #: Why: docs/development/missions.md#an-error-counts-for-the-whole-mission
    mission_error_code: int = 0
    stuck_cleared_ts: float = 0.0
    #: Wall-clock time the stuck was detected, to compare with the cloud's
    #: times. `stuck_cleared_ts` is monotonic and cannot be.
    stuck_at: float = 0.0
    #: Wall-clock time of the first `stuck` phase. A Braava counts a stuck in
    #: `bbrun.nStuck` only at the end; this says when it happened.
    stuck_phase_at: float = 0.0
    #: Whether a mission is running. Not read from the last phase: after
    #: `stuck`, a stop must still end the mission and a `run` not start one.
    had_cleaning_phase: bool = False
    #: A stretch in `charge` with the cycle still open: when it began (wall
    #: clock, so it survives a reboot), and whether `rechrgTm` said that the
    #: robot recharges, not only empties its bin or waits with a full one.
    charge_stretch_started: float = 0.0
    charge_stretch_recharging: bool = False
    #: The robot's own start time as it reports it now: a Combo Essential
    #: moves `mssnStrtTm` 14 s into the mission, so a restart matches either.
    robot_start_ts: int = 0
    #: The last drive home was to recharge (`hmMidMsn`) and the robot has not
    #: cleaned since: a mission that ends so has `ended_by: low_battery`.
    home_for_battery: bool = False
    #: A mission that ended while Home Assistant was away, closed at the last
    #: time it was seen running (wall clock; 0 otherwise).
    ended_while_away_at: float = 0.0
    #: The last cleaning mode the mission reported; the end message says 0.
    operating_mode: int = 0
    #: The robot gave its own figure for this recharge (`rechrgM` > 0);
    #: cleared when the next drive home for a recharge begins.
    recharge_counted_by_robot: bool = False
    #: The last drive home was the robot's own end of the mission
    #: (`hmPostMsn`), not a stop, a send-home or getting stuck: what the last
    #: room's `room_completed` needs.
    finished_by_robot: bool = False
    #: Who started the mission, noted at its start: a 600-series clears
    #: `initiator` in its end message.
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
        #: When the kept mission was read: Home Assistant was away from its
        #: last keep until then.
        self.loaded_at: float = 0.0

    async def async_load(self, hass: HomeAssistant, entry: Any) -> None:
        """Read the mission kept before a restart. Writes are started on
        `entry`, so its unload waits for them."""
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

        `over`: the robot reports no mission running. A 600-series clears the
        start time then; the mission number tells it, the kept one or the next.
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
        # Monotonic, so kept as wall-clock time.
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
