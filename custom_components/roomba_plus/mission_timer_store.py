"""The open mission's plan, the room shown and its clocks, kept over a restart.

room_plan.py sets the plan, callbacks.py moves the room, sensor_rooms.py shows
both. Saved up to 15 seconds after a change; what is older than two hours is
not taken up again.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)


def _safe_float(val: Any) -> float | None:
    """`val` as a number, or None: the cloud may send anything."""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


STORAGE_VERSION = 1

#: Version of what we store; STORAGE_VERSION is Home Assistant's and stays 1,
#: since raising it starts a migration.
PAYLOAD_VERSION = 1
_DELAY_SAVE_SEC = 15.0
_STORAGE_KEY_PREFIX = "roomba_plus_mission_timer"
_STALE_THRESHOLD_SEC = 7200  # 2 hours — if snapshot is older, timer is stale


#: The longest gap between two `run` messages that counts as run time: longer
#: than a robot stays quiet, shorter than an outage worth counting.
_RUN_GAP_CAP_SEC: float = 1800.0


class MissionTimerStore:
    """What is known about the open mission: its plan, rooms and clocks."""

    def __init__(self) -> None:
        self.mission_id: str | None = None
        self.run_sec: float = 0.0
        self._last_phase_was_run: bool = False
        self._ha_store: Store[dict[str, Any]] | None = None
        self.total_estimated_sec: float | None = None
        self.planned_rooms: list[str] = []
        self.current_room_idx: int = 0

        #: Whether the index has moved this mission. It starts at the first planned
        #: room, which is shown as a plan and not as an observation until then: some
        #: robots send no phase between rooms.
        self.room_progress_observed: bool = False
        #: Indices of the planned rooms a position or a skip has marked.
        self.visited_rooms: list[int] = []
        #: Whether a position put the robot in the current room; a skip does not.
        self.room_from_position: bool = False
        #: A whole-home run: planned_rooms are the rooms entered, not a plan.
        self.rooms_from_positions: bool = False
        #: Rooms skipped by command, by name and by region id. The record keeps them,
        #: since a skipped room can look cleaned. They stay when the plan changes.
        self.skipped_rooms: list[str] = []
        self.skipped_rids: list[str] = []
        #: Room times learned this mission without an account, for the record:
        #: `{"room", "seconds", "accepted", "reason"}`, accepted always True.
        self.learned_rooms: list[dict[str, Any]] = []
        self._room_listeners: list[Callable[[], None]] = []
        self.recharge_positions: list[int] = []
        self.snapshot_ts: float = 0.0
        self._last_phase_ts: float = 0.0
        # run_sec when the current room was entered.
        self.room_entered_run_sec: float = 0.0
        # Seconds per planned room, None where nothing is known.
        self.room_estimates_sec: list[float | None] = []
        # Start of the mission as Unix time.
        # Why: docs/development/rooms.md#three-clocks-run-during-a-mission
        self.mission_started_wall_ts: float = 0.0
        # Minutes recharged so far, from callbacks.py.
        self.recharge_min: float = 0.0
        #: Seconds paused or stuck, without the stretch that is running, and when
        #: that one began (Unix time, so it survives a restart).
        self.paused_sec: float = 0.0
        self.paused_since: float = 0.0

    # ── Persistence ───────────────────────────────────────────────────────────

    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Load persisted timer from hass.storage."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{_STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            return
        # Older files carry no version and have the current format.
        stored_version = int(data.get("payload_version", 1) or 1)
        if stored_version > PAYLOAD_VERSION:
            _LOGGER.warning(
                "MissionTimerStore: stored payload is version %d, this "
                "release understands %d — not loading it. An in-flight "
                "mission's timer restarts; the file is left intact.",
                stored_version, PAYLOAD_VERSION,
            )
            return
        try:
            snapshot_ts = float(data.get("snapshot_ts", 0))
            if snapshot_ts and (time.time() - snapshot_ts) > _STALE_THRESHOLD_SEC:
                _LOGGER.debug(
                    "MissionTimerStore: stale snapshot (%.0f s old) — discarding",
                    time.time() - snapshot_ts,
                )
                return
            self.mission_id           = data.get("mission_id")
            self.run_sec              = float(data.get("run_sec", 0))
            self.total_estimated_sec  = data.get("total_estimated_sec")
            self.planned_rooms        = data.get("planned_rooms") or []
            self.current_room_idx     = int(data.get("current_room_idx", 0))
            self.recharge_positions   = data.get("recharge_positions") or []
            self.room_entered_run_sec = float(data.get("room_entered_run_sec", 0))
            self.room_estimates_sec  = data.get("room_estimates_sec") or []
            self.visited_rooms = [
                int(i) for i in data.get("visited_rooms") or [] if isinstance(i, int)
            ]
            self.room_from_position = bool(
                data.get("room_from_position", bool(self.visited_rooms))
            )
            self.rooms_from_positions = bool(data.get("rooms_from_positions", False))
            self.skipped_rooms = [
                str(n) for n in data.get("skipped_rooms") or [] if isinstance(n, str)
            ]
            self.skipped_rids = [
                str(r) for r in data.get("skipped_rids") or [] if isinstance(r, str)
            ]
            self.learned_rooms = [
                dict(r) for r in data.get("learned_rooms") or [] if isinstance(r, dict)
            ]
            self.mission_started_wall_ts = float(data.get("mission_started_wall_ts", 0))
            self.recharge_min          = float(data.get("recharge_min", 0))
            self.paused_sec            = float(data.get("paused_sec", 0))
            self.paused_since          = float(data.get("paused_since", 0))
            self.snapshot_ts          = snapshot_ts
            _LOGGER.debug(
                "MissionTimerStore: resumed mission=%s run_sec=%.0f rooms=%s idx=%d",
                self.mission_id, self.run_sec,
                self.planned_rooms, self.current_room_idx,
            )
        except (TypeError, ValueError) as exc:
            _LOGGER.warning("MissionTimerStore: load failed — %s", exc)

    def _payload(self) -> dict[str, Any]:
        """What is stored."""
        return {
            "payload_version":     PAYLOAD_VERSION,
            "mission_id":          self.mission_id,
            "run_sec":             self.run_sec,
            "total_estimated_sec": self.total_estimated_sec,
            "planned_rooms":       self.planned_rooms,
            "current_room_idx":    self.current_room_idx,
            "recharge_positions":  self.recharge_positions,
            "room_entered_run_sec": self.room_entered_run_sec,
            "room_estimates_sec":  self.room_estimates_sec,
            "visited_rooms":       self.visited_rooms,
            "room_from_position":  self.room_from_position,
            "rooms_from_positions": self.rooms_from_positions,
            "skipped_rooms":       self.skipped_rooms,
            "skipped_rids":        self.skipped_rids,
            "learned_rooms":       self.learned_rooms,
            "mission_started_wall_ts": self.mission_started_wall_ts,
            "recharge_min":        self.recharge_min,
            "paused_sec":          self.paused_sec,
            "paused_since":        self.paused_since,
            "snapshot_ts":         time.time(),
        }

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Save now."""
        store = self._get_ha_store(hass, entry_id)
        await store.async_save(self._payload())

    def _get_ha_store(self, hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
        """One Store for all saves: async_delay_save waits per instance."""
        if self._ha_store is None:
            self._ha_store = Store(
                hass, STORAGE_VERSION, f"{_STORAGE_KEY_PREFIX}_{entry_id}"
            )
        return self._ha_store

    def schedule_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Save within 15 seconds. A message comes every few seconds, and a crash
        may cost that much run time. Tests replace `_schedule_save`.
        """
        self._delay_save_on_loop(hass, entry_id)

    def _delay_save_on_loop(self, hass: HomeAssistant, entry_id: str) -> None:
        """Has to run on the event loop."""
        self._get_ha_store(hass, entry_id).async_delay_save(
            self._payload, _DELAY_SAVE_SEC
        )

    # The name used within this module and by tests.
    _schedule_save = schedule_save

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def last_phase_ts(self) -> float:
        """Monotonic time of the last `run` message, 0.0 without one."""
        return self._last_phase_ts

    def set_mission_plan(
        self,
        mission_id: str,
        planned_rooms: list[str],
        total_estimated_sec: float | None,
        hass: HomeAssistant,
        entry_id: str,
        room_estimates_sec: list[float | None] | None = None,
        *,
        replan: bool = False,
    ) -> None:
        """Take the planned rooms and their times at the start of a mission.

        `replan`: a new start reached the running mission. The run time stays, the
        rooms begin again with the first of the new plan.
        Why: docs/development/rooms.md#a-new-start-during-the-mission-is-a-new-plan
        """
        if self.mission_id != mission_id:
            self.mission_id          = mission_id
            self.run_sec             = 0.0
            self.current_room_idx    = 0
            self.room_progress_observed = False
            self.recharge_positions  = []
            self._last_phase_ts      = 0.0
            self.room_entered_run_sec = 0.0
            self.visited_rooms       = []
            self.room_from_position = False
            self.rooms_from_positions = False
            self.skipped_rooms       = []
            self.skipped_rids        = []
            self.learned_rooms       = []
        elif replan:
            self.current_room_idx    = 0
            self.room_progress_observed = False
            self.room_entered_run_sec = self.run_sec
            self.visited_rooms       = []
            self.room_from_position = False
            self.rooms_from_positions = False
        self.planned_rooms       = planned_rooms
        self.total_estimated_sec = total_estimated_sec
        self.room_estimates_sec  = room_estimates_sec or []
        self._schedule_save(hass, entry_id)

    def update_estimates(
        self,
        total_estimated_sec: float | None,
        room_estimates_sec: list[float | None] | None,
        hass: HomeAssistant,
        entry_id: str,
    ) -> None:
        """Fill in estimates that were missing at the start; nothing else changes."""
        self.total_estimated_sec = total_estimated_sec
        self.room_estimates_sec  = room_estimates_sec or []
        self._schedule_save(hass, entry_id)

    def on_recharge(self, hass: HomeAssistant, entry_id: str) -> None:
        """Note in which room the robot broke off to recharge."""
        if self.current_room_idx not in self.recharge_positions:
            self.recharge_positions.append(self.current_room_idx)
        self._schedule_save(hass, entry_id)

    def note_standing(self, standing: bool, hass: HomeAssistant, entry_id: str) -> None:
        """Whether the mission stands still now: paused or stuck."""
        if self.mission_id is None or standing == (self.paused_since > 0):
            return
        now = time.time()
        if standing:
            self.paused_since = now
        else:
            self.paused_sec += max(0.0, now - self.paused_since)
            self.paused_since = 0.0
        self._schedule_save(hass, entry_id)

    @property
    def standing_sec(self) -> float:
        """Seconds the mission has stood still, the running stretch included."""
        running = time.time() - self.paused_since if self.paused_since > 0 else 0.0
        return self.paused_sec + max(0.0, running)

    def on_phase_run(self, mission_id: str, hass: HomeAssistant, entry_id: str) -> None:
        """Count the time since the last message as run time; a new mission id starts
        everything anew.
        Why: docs/development/rooms.md#three-clocks-run-during-a-mission
        """
        now = time.monotonic()
        if self.mission_id != mission_id:
            _LOGGER.debug(
                "MissionTimerStore: on_phase_run sees NEW mission_id "
                "(old=%s new=%s) — resetting run_sec (was %.0f)",
                self.mission_id, mission_id, self.run_sec,
            )
            self.mission_id      = mission_id
            self.run_sec         = 0.0
            self._last_phase_ts  = now
            self.mission_started_wall_ts = time.time()
            self.recharge_min    = 0.0
            self.paused_sec      = 0.0
            self.paused_since    = 0.0
            # The rooms too: set_mission_plan() resets them only for an id it has not
            # seen, and the id is set here.
            self.current_room_idx = 0
            self.room_progress_observed = False
            self.room_entered_run_sec = 0.0
            self.recharge_positions = []
            self.visited_rooms = []
            self.room_from_position = False
            self.rooms_from_positions = False
            self.skipped_rooms = []
            self.skipped_rids = []
            self.learned_rooms = []
            self._schedule_save(hass, entry_id)
            return

        if self._last_phase_ts > 0:
            delta = now - self._last_phase_ts
            # `run` before and `run` now: it ran in between, however quiet it was.
            _continuous = self._last_phase_was_run
            _cap = _RUN_GAP_CAP_SEC if _continuous else 120
            if 0 < delta < _cap:
                self.run_sec += delta
                self._schedule_save(hass, entry_id)
            else:
                _LOGGER.debug(
                    "MissionTimerStore: on_phase_run gap=%.1fs outside "
                    "run-gap cap — NOT accumulated into run_sec=%.0f",
                    delta, self.run_sec,
                )
        self._last_phase_ts = now
        self._last_phase_was_run = True

    def on_phase_other(
        self,
        hass: HomeAssistant | None = None,
        entry_id: str | None = None,
    ) -> None:
        """Count the time since the last `run` message and stop the run clock.

        Robots with the lewis firmware send another phase between two rooms; without
        this the run time would jump back there.
        """
        now = time.monotonic()
        if self._last_phase_ts > 0:
            delta = now - self._last_phase_ts
            if 0 < delta < 120:
                self.run_sec += delta
                if hass is not None and entry_id is not None:
                    self._schedule_save(hass, entry_id)
        self._last_phase_ts = 0.0
        self._last_phase_was_run = False

    def advance_room(self, hass: HomeAssistant, entry_id: str) -> bool:
        """Show the next planned room. False at the last one or without a plan."""
        if not self.planned_rooms:
            return False
        if self.current_room_idx >= len(self.planned_rooms) - 1:
            return False  # already at last room
        self.current_room_idx += 1
        self.room_from_position = False
        self.room_progress_observed = True
        self.room_entered_run_sec = self.run_sec
        self._schedule_save(hass, entry_id)
        self._room_moved()
        _LOGGER.debug(
            "MissionTimerStore: advance_room → idx=%d (%s)",
            self.current_room_idx,
            self.planned_rooms[self.current_room_idx]
            if self.current_room_idx < len(self.planned_rooms)
            else "?",
        )
        return True

    def mark_skipped(
        self, idx: int, hass: HomeAssistant, entry_id: str, rid: str | None = None
    ) -> bool:
        """Mark a planned room as skipped by command. True when that changed anything.

        The end of the mission no longer waits for it and the remaining time leaves it
        out, even where the robot has been in it. Where the robot is, is another
        question (move_to_room).
        """
        if not 0 <= idx < len(self.planned_rooms):
            return False
        changed = False
        name = self.planned_rooms[idx]
        if isinstance(name, str) and name not in self.skipped_rooms:
            self.skipped_rooms = [*self.skipped_rooms, name]
            changed = True
        if rid and str(rid) not in self.skipped_rids:
            self.skipped_rids = [*self.skipped_rids, str(rid)]
            changed = True
        if idx not in self.visited_rooms:
            self.visited_rooms = [*self.visited_rooms, idx]
            changed = True
        if changed:
            self._schedule_save(hass, entry_id)
        return changed

    def async_add_room_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` whenever another room is shown."""
        self._room_listeners.append(listener)

        def remove() -> None:
            if listener in self._room_listeners:
                self._room_listeners.remove(listener)

        return remove

    def _room_moved(self) -> None:
        for listener in list(self._room_listeners):
            listener()

    def next_unvisited_after(self, idx: int) -> int | None:
        """The first planned room after `idx` not yet visited or skipped."""
        for later in range(idx + 1, len(self.planned_rooms)):
            if later not in self.visited_rooms:
                return later
        return None

    def move_to_room(self, idx: int, hass: HomeAssistant, entry_id: str) -> bool:
        """Show planned room `idx` after a skip that no position settled. True when
        it moved.
        """
        if not 0 <= idx < len(self.planned_rooms) or idx == self.current_room_idx:
            return False
        self.current_room_idx = idx
        self.room_from_position = False
        self.room_progress_observed = True
        self.room_entered_run_sec = self.run_sec
        if idx not in self.visited_rooms:
            self.visited_rooms = [*self.visited_rooms, idx]
        self._schedule_save(hass, entry_id)
        self._room_moved()
        return True

    def assume_in_room(self, idx: int, hass: HomeAssistant, entry_id: str) -> None:
        """Take the robot to be in planned room `idx`, which was skipped while it was
        shown. In an ordered run the rooms before it count as visited.
        """
        if self.move_to_room(idx, hass, entry_id):
            self.visited_rooms = sorted({*self.visited_rooms, *range(idx)})

    def enter_room(
        self, name: str, hass: HomeAssistant, entry_id: str
    ) -> tuple[str | None, float] | None:
        """A position put the robot in `name`.

        A planned room is shown, in whatever order the robot takes. On a whole-home
        run the room is added. A room outside the plan changes nothing: the robot
        passes through.

        Returns (room left, seconds in it) when the room moved, with None for the room
        at the first one; None when nothing moved.
        """
        if self.mission_id is None:
            return None
        if name in self.planned_rooms:
            idx = self.planned_rooms.index(name)
        elif not self.planned_rooms or self.rooms_from_positions:
            self.planned_rooms = [*self.planned_rooms, name]
            if self.room_estimates_sec:
                self.room_estimates_sec = [*self.room_estimates_sec, None]
            self.rooms_from_positions = True
            idx = len(self.planned_rooms) - 1
        else:
            return None
        first = not self.visited_rooms
        if idx == self.current_room_idx and not first:
            if not self.room_from_position:
                self.room_from_position = True
                self._schedule_save(hass, entry_id)
                self._room_moved()
            return None
        left = None if first else self.current_room
        seconds = max(0.0, self.run_sec - self.room_entered_run_sec)
        self.current_room_idx = idx
        self.room_from_position = True
        self.room_progress_observed = True
        self.room_entered_run_sec = self.run_sec
        if idx not in self.visited_rooms:
            self.visited_rooms = [*self.visited_rooms, idx]
        self._schedule_save(hass, entry_id)
        self._room_moved()
        return left, seconds

    def clear(self, hass: HomeAssistant, entry_id: str) -> None:
        """Forget the mission at its end."""
        self.mission_id          = None
        self.run_sec             = 0.0
        self.total_estimated_sec = None
        self.planned_rooms       = []
        self.current_room_idx    = 0
        self.recharge_positions  = []
        self.room_entered_run_sec = 0.0
        self.room_estimates_sec  = []
        self.visited_rooms       = []
        self.room_from_position = False
        self.rooms_from_positions = False
        self.skipped_rooms       = []
        self.skipped_rids        = []
        self.learned_rooms       = []
        self.mission_started_wall_ts = 0.0
        self.recharge_min        = 0.0
        self.paused_sec          = 0.0
        self.paused_since        = 0.0
        self.snapshot_ts         = 0.0
        self._last_phase_ts      = 0.0
        self._schedule_save(hass, entry_id)

    # ── Derived properties (for sensor.py) ────────────────────────────────────

    @property
    def elapsed_run_min(self) -> float | None:
        """Run time in minutes, one decimal."""
        if not self.mission_id:
            return None
        return round(self.run_sec / 60, 1)

    @property
    def mission_duration_min(self) -> float | None:
        """Minutes since the mission started, everything included."""
        if not self.mission_id or self.mission_started_wall_ts <= 0:
            return None
        return round(max(0.0, time.time() - self.mission_started_wall_ts) / 60, 1)

    @property
    def effective_elapsed_min(self) -> float | None:
        """Minutes since the start without recharging, pauses and being stuck.
        Why: docs/development/rooms.md#three-clocks-run-during-a-mission
        """
        duration = self.mission_duration_min
        if duration is None:
            return None
        return max(0.0, round(duration - self.recharge_min - self.standing_sec / 60, 1))

    @property
    def current_room(self) -> str | None:
        """The room shown, None without a plan."""
        if not self.planned_rooms:
            return None
        idx = min(self.current_room_idx, len(self.planned_rooms) - 1)
        return self.planned_rooms[idx]

    @property
    def next_room(self) -> str | None:
        """The planned room after the one shown."""
        if not self.planned_rooms:
            return None
        next_idx = self.current_room_idx + 1
        if next_idx >= len(self.planned_rooms):
            return None
        return self.planned_rooms[next_idx]

    @property
    def time_in_current_room_sec(self) -> float:
        """Run time since the current room was entered."""
        return max(0.0, self.run_sec - self.room_entered_run_sec)

    @property
    def expected_room_sec(self) -> float | None:
        """Seconds the current room should take: its own estimate, else the mission's
        divided by its rooms, else None.
        Why: docs/development/rooms.md#the-expected-time-comes-from-the-best-source-there-is
        """
        if (
            self.room_estimates_sec
            and 0 <= self.current_room_idx < len(self.room_estimates_sec)
            and self.room_estimates_sec[self.current_room_idx] is not None
        ):
            _safe = _safe_float(self.room_estimates_sec[self.current_room_idx])
            if _safe is not None and _safe > 0:
                return _safe
        if not self.total_estimated_sec or not self.planned_rooms:
            return None
        _total = _safe_float(self.total_estimated_sec)
        if _total is None or _total <= 0:
            return None
        return _total / len(self.planned_rooms)
