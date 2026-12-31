"""Presence-aware scheduling: schedules rest while someone is home and run when all are away.

A setup makes the manager, calls `start()` once `runtime_data` is set, and `cancel()` at unload.
Why: docs/development/schedules.md#presence
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

try:
    from roombapy import RoombaConnectionError
except ImportError:  # pragma: no cover - environment
    RoombaConnectionError = Exception  # type: ignore[assignment,misc]

try:
    from roombapy_prime import CloudError
except ImportError:  # pragma: no cover - environment
    CloudError = Exception  # type: ignore[assignment,misc]

from .mission_status import MissionStatus
from .const import (
    CLEANING_PHASES,
    CONF_AWAY_DELAY_MIN,
    CONF_CLEAN_DELAY_MIN,
    CONF_PRESENCE_ENTITIES,
    CONF_PRESENCE_MODE,
    CONF_PRESENCE_SCHEDULING_ENABLED,
    DEFAULT_AWAY_DELAY_MIN,
    DEFAULT_CLEAN_DELAY_MIN,
    DEFAULT_PRESENCE_MODE,
    EVENT_ALL_AWAY,
    EVENT_PERSON_DETECTED_DURING_CLEAN,
    SCHEDULE_OWNER_OTHER,
)
from .robot_log import robot_logger
from .prime_rest import prime_rest
from . import schedule_ownership as _ownership
from .reported_state import loaded_data, roomba_reported_state
from .robot_settings import SCHEDULE_HOLD_KEY, RobotSettings

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData

_LOGGER = logging.getLogger(__name__)

# Every other state is "away".
_HOME_STATES = frozenset({"home", "on", "true"})
# Such a person might be home.
_PRESENCE_UNUSABLE = frozenset({"unavailable", "unknown"})
_ACTIVE_CLEANING_PHASES = CLEANING_PHASES

#: Seconds between attempts at a robot that does not answer; the last one repeats.
#: Why: docs/development/schedules.md#an-unreachable-robot-is-tried-again
RETRY_DELAYS_S: Final = (60, 300, 900, 1800)


class SchedulesUnavailable(Exception):
    """The Prime cloud did not return the schedules to pause or resume."""


#: What an unreachable robot raises: Classic, the cloud, a read without an answer.
_UNREACHABLE: Final = (RoombaConnectionError, CloudError, SchedulesUnavailable)

#: Why: docs/development/schedules.md#only-what-roomba-changed-is-changed-back
STORAGE_KEY: Final = "roomba_plus_presence_{entry_id}"
STORAGE_VERSION: Final = 1


def _event_dt(item: datetime | tuple[datetime, bool]) -> datetime:
    """The time of a stored clean event: `(time, all away)`, or only the time in older data."""
    return item[0] if isinstance(item, tuple) else item


class PresenceManager:
    """Manage schedHold based on tracked person entity states."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
        self._hass = hass
        self._entry = config_entry
        self._cancel_listeners: list[Any] = []
        self._away_task: asyncio.Task[None] | None = None
        self._managed_hold: bool = False
        self._did_unfreeze: bool = False  # True only when PM actually performed the unfreeze
        #: This absence was acted on; the next one begins once someone was home.
        self._absence_done: bool = False
        #: Until the first of them is home again.
        self._everyone_was_away: bool = False
        #: The Prime schedules this manager switched off.
        #: Why: docs/development/schedules.md#only-what-roomba-changed-is-changed-back
        self._paused_schedule_ids: set[str] = set()
        #: None until `async_load`: nothing is kept then.
        self._store: Store[dict[str, Any]] | None = None
        #: The next attempt, and how many have failed in a row.
        self._cancel_retry_timer: Callable[[], None] | None = None
        self._failed_attempts: int = 0
        # By (weekday, hour). `_event_dt` reads both forms.
        self._clean_events: dict[
            tuple[int, int], list[datetime | tuple[datetime, bool]]
        ] = defaultdict(list)


    async def async_load(self) -> None:
        """Restore what was paused before a restart. A file that cannot be read starts empty."""
        self._store = Store(
            self._hass, STORAGE_VERSION,
            STORAGE_KEY.format(entry_id=self._entry.entry_id),
        )
        try:
            stored = await self._store.async_load()
        except (HomeAssistantError, OSError, ValueError):
            _LOGGER.warning("PresenceManager: stored pause state unreadable", exc_info=True)
            return
        if not isinstance(stored, dict):
            return
        ids = stored.get("paused_schedule_ids")
        if isinstance(ids, list):
            self._paused_schedule_ids = {str(i) for i in ids}
        self._did_unfreeze = self._absence_done = stored.get("did_unfreeze") is True
        self._managed_hold = stored.get("managed_hold") is True

    async def _async_save(self) -> None:
        """Keep the pause state for the next start."""
        if self._store is None:
            return
        try:
            await self._store.async_save({
                "paused_schedule_ids": sorted(self._paused_schedule_ids),
                "did_unfreeze": self._did_unfreeze,
                "managed_hold": self._managed_hold,
            })
        except (HomeAssistantError, OSError):
            _LOGGER.warning("PresenceManager: pause state not stored", exc_info=True)

    @property
    def will_resume(self) -> bool:
        """Whether this manager runs and resumes by itself: on, with people to watch, in *Unfreeze
        when all away*.
        """
        options = self._entry.options
        return bool(
            options.get(CONF_PRESENCE_SCHEDULING_ENABLED)
            and options.get(CONF_PRESENCE_ENTITIES)
            and options.get(CONF_PRESENCE_MODE, DEFAULT_PRESENCE_MODE) == "away_only"
        )

    @property
    def holds_paused_schedules(self) -> bool:
        """Whether Prime schedules this manager switched off are still off."""
        return bool(self._paused_schedule_ids)

    async def async_release(self) -> None:
        """Switch back on what this manager paused, when presence scheduling was switched off
        meanwhile. A failure leaves it for the next start.
        """
        try:
            await self._set_schedules_paused(False)
        except _UNREACHABLE as err:
            _LOGGER.warning(
                "PresenceManager: schedules it paused not switched back on yet: %s", err
            )
            return
        self._managed_hold = False
        self._did_unfreeze = False
        await self._async_save()

    def start(self) -> None:
        """Listen to the people and act on where they are now. Needs `runtime_data`."""
        person_ids: list[str] = self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
        if not person_ids:
            robot_logger(_LOGGER, self._entry).warning(
                "PresenceManager: no presence entities configured — inactive"
            )
            return

        @callback
        def _on_state_changed(event: Any) -> None:
            old, new = event.data.get("old_state"), event.data.get("new_state")
            if old is not None and new is not None and old.state == new.state:
                return   # only an attribute, such as a new GPS position
            self._entry.async_create_task(
                self._hass,
                self._evaluate_presence(),
                name="roomba_plus_presence_eval",
            )

        self._cancel_listeners.append(
            async_track_state_change_event(self._hass, person_ids, _on_state_changed)
        )

        # A Classic robot says when it is back.
        data = loaded_data(self._entry)
        roomba = data.roomba if data is not None else None
        if roomba is not None:
            self._cancel_listeners.append(
                roomba.register_on_connection_state_callback(self._on_connection_state)
            )

        self._entry.async_create_task(self._hass, self._evaluate_presence())
        _LOGGER.debug(
            "PresenceManager: started, tracking %s", person_ids
        )


    def _all_away(self) -> bool | None:
        """Whether every tracked person is away; None without any."""
        person_ids: list[str] = self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
        if not person_ids:
            return None
        return all(
            (st := self._hass.states.get(eid)) is not None
            and st.state not in _PRESENCE_UNUSABLE  # unusable → treat as "might be home"
            and st.state not in _HOME_STATES
            for eid in person_ids
        )

    def _someone_home(self) -> bool:
        """Whether a tracked person is home for certain, not only unknown."""
        return any(
            (st := self._hass.states.get(eid)) is not None and st.state in _HOME_STATES
            for eid in self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
        )

    def _is_cleaning(self) -> bool:
        """Whether the robot is on a mission and cleans, Classic or Prime."""
        mission = MissionStatus.now(self._entry.runtime_data)
        # The dock empties the bin after the mission too.
        return mission.phase in _ACTIVE_CLEANING_PHASES and mission.cycle not in ("none", "evac")

    def _note_arrival(self, all_away: bool) -> None:
        """Tell when the first person comes home while the robot cleans.

        Why: docs/development/schedules.md#coming-home-is-told-whoever-started-the-cleaning
        """
        if all_away:
            self._everyone_was_away = True
        elif self._everyone_was_away and self._someone_home():
            self._everyone_was_away = False
            if self._is_cleaning():
                self._hass.bus.async_fire(EVENT_PERSON_DETECTED_DURING_CLEAN, self._robot())

    async def _evaluate_presence(self) -> None:
        """Check all tracked persons and act on the result."""
        all_away = self._all_away()
        if all_away is None:
            return  # safety guard: no entities configured
        self._note_arrival(all_away)
        self._cancel_retry()
        if not all_away:
            self._absence_done = False
        elif self._absence_done:
            return
        # In a task of its own: an error not caught here would surface nowhere.
        try:
            if all_away:
                await self._handle_all_away()
            else:
                await self._handle_someone_home()
        except _UNREACHABLE as err:
            self._robot_unreachable("schedule change skipped", err)

    async def _handle_all_away(self) -> None:
        """All persons away — start delay before unfreezing schedule."""
        if self._away_task is not None and not self._away_task.done():
            return  # delay already running

        delay_min: int = self._entry.options.get(
            CONF_AWAY_DELAY_MIN, DEFAULT_AWAY_DELAY_MIN
        )
        _LOGGER.debug(
            "PresenceManager: all away — %d min delay started", delay_min
        )
        self._away_task = self._entry.async_create_background_task(
            self._hass,
            self._away_delay(delay_min * 60),
            name="roomba_plus_away_delay",
        )

    async def _away_delay(self, seconds: int) -> None:
        """Wait then unfreeze schedule or fire event depending on mode."""
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return

        # Why: docs/development/schedules.md#two-delays-two-questions
        clean_delay: int = self._entry.options.get(
            CONF_CLEAN_DELAY_MIN, DEFAULT_CLEAN_DELAY_MIN
        )
        if clean_delay > 0:
            _LOGGER.debug(
                "PresenceManager: away confirmed, %d min before cleaning",
                clean_delay,
            )
            try:
                await asyncio.sleep(clean_delay * 60)
            except asyncio.CancelledError:
                # Somebody came home.
                return

        try:
            await self._act_on_all_away()
        except _UNREACHABLE as err:
            self._robot_unreachable("schedules not resumed", err)
        self._away_task = None

    async def _act_on_all_away(self) -> None:
        """Everyone has been away long enough: resume or ask."""
        mode = self._entry.options.get(CONF_PRESENCE_MODE, DEFAULT_PRESENCE_MODE)
        if mode == "away_only":
            # Not broken off by an arrival, or it would be resumed without a note.
            await asyncio.shield(self._resume())
        else:
            # always_ask: the user's automation decides.
            self._hass.bus.async_fire(EVENT_ALL_AWAY, self._robot())
            self._absence_done = True

    async def _resume(self) -> None:
        """Resume, note it, and pause again if someone came home meanwhile.

        Shielded, so it catches what it expects: a cancelled caller no longer hears of it.
        """
        try:
            await self._set_schedules_paused(False)
        except _UNREACHABLE as err:
            self._robot_unreachable("schedules not resumed", err)
            return
        self._managed_hold = False
        self._did_unfreeze = True  # remember we performed the unfreeze
        self._absence_done = True
        await self._async_save()
        if self._all_away() is False:
            try:
                await self._handle_someone_home()
            except _UNREACHABLE as err:
                self._robot_unreachable("schedule change skipped", err)

    def _robot(self) -> dict[str, Any]:
        """Which robot an event is about: each has its own manager."""
        return {"entry_id": self._entry.entry_id, "name": self._entry.title}


    def _robot_unreachable(self, what: str, err: BaseException) -> None:
        """Log the first failure, and try again later.

        Why: docs/development/schedules.md#an-unreachable-robot-is-tried-again
        """
        delay = RETRY_DELAYS_S[min(self._failed_attempts, len(RETRY_DELAYS_S) - 1)]
        if self._failed_attempts == 0:
            _LOGGER.warning(
                "PresenceManager: robot unreachable, %s; trying again in %d s: %s",
                what, delay, err,
            )
        else:
            _LOGGER.debug(
                "PresenceManager: robot still unreachable (%d), %s: %s",
                self._failed_attempts + 1, what, err,
            )
        self._failed_attempts += 1
        self._cancel_retry()
        self._cancel_retry_timer = async_call_later(
            self._hass, delay, self._on_retry_timer
        )

    def _robot_reached(self) -> None:
        """A schedule change went through; say so after a failure."""
        if self._failed_attempts:
            _LOGGER.info(
                "PresenceManager: robot reachable again, schedule change "
                "applied after %d failed attempt(s)",
                self._failed_attempts,
            )
        self._failed_attempts = 0
        self._cancel_retry()

    def _cancel_retry(self) -> None:
        if self._cancel_retry_timer is not None:
            self._cancel_retry_timer()
            self._cancel_retry_timer = None

    @callback
    def _on_retry_timer(self, _now: Any) -> None:
        self._cancel_retry_timer = None
        self._entry.async_create_task(
            self._hass,
            self._retry(), name="roomba_plus_presence_retry"
        )

    @callback
    def _on_connection_state(self, state: str, _error: str | None = None) -> None:
        """roombapy calls this on every transition, on the event loop."""
        if state == "connected" and self._cancel_retry_timer is not None:
            self._cancel_retry()
            self._entry.async_create_task(
                self._hass,
                self._retry(), name="roomba_plus_presence_retry"
            )

    async def _retry(self) -> None:
        """Apply what presence asks for now, without the delays."""
        all_away = self._all_away()
        if all_away is None:
            return
        try:
            if all_away:
                if self._away_task is not None and not self._away_task.done():
                    return
                if not self._did_unfreeze:
                    await self._act_on_all_away()
            else:
                await self._handle_someone_home()
        except _UNREACHABLE as err:
            self._robot_unreachable("schedule change skipped", err)

    async def _handle_someone_home(self) -> None:
        """A person arrived — cancel delay and re-freeze if WE unfroze it."""
        if self._away_task and not self._away_task.done():
            self._away_task.cancel()
            self._away_task = None
            _LOGGER.debug("PresenceManager: arrival cancelled away delay")
            return

        data = self._entry.runtime_data

        # Prime has no local state to read. `_did_unfreeze` says whether the pause is ours.
        if data.roomba is None:
            if self._did_unfreeze:
                await self._set_schedules_paused(True)
                self._managed_hold = True
                self._did_unfreeze = False
                await self._async_save()
            return

        state = roomba_reported_state(data.roomba)

        if SCHEDULE_HOLD_KEY not in state:
            _LOGGER.debug(
                "PresenceManager: schedHold not in state — cannot write"
            )
            return

        # A hold the user has set is not ours.
        if not RobotSettings.of(state).schedule_held and self._did_unfreeze:
            await self._set_schedules_paused(True)
            self._managed_hold = True
            self._did_unfreeze = False
            await self._async_save()

    async def _set_schedules_paused(self, paused: bool) -> None:
        """Pause or resume the schedules: `schedHold` on Classic, `enabled` of each on Prime.

        Why: docs/development/schedules.md#classic-is-held-prime-is-switched-off
        """
        data = self._entry.runtime_data
        if data.prime_robot is None:
            await self._set_sched_hold(paused)
            self._robot_reached()
            return

        # At module level this would be a cycle.
        from .prime_schedule_switch import (  # noqa: PLC0415
            _container_lock,
            async_read_schedule_containers,
        )

        containers = await async_read_schedule_containers(self._entry)
        if containers is None:
            # Raised, so that it is tried again.
            raise SchedulesUnavailable("the schedules could not be read")
        if not containers:
            self._robot_reached()
            return

        # In sorted order, so that no two writers wait for each other.
        # Why: docs/development/schedules.md#a-write-replaces-everything
        locked = sorted({cid for cid, _ in containers})
        async with contextlib.AsyncExitStack() as locks:
            for container_id in locked:
                await locks.enter_async_context(
                    _container_lock(self._entry.entry_id, container_id)
                )
            containers = await async_read_schedule_containers(self._entry)
            if containers is None:
                raise SchedulesUnavailable("the schedules could not be read")
            if not {cid for cid, _ in containers} <= set(locked):
                # A new container, whose lock is not held. The next attempt takes it.
                raise SchedulesUnavailable("the schedules changed while being read")
            # Why: docs/development/schedules.md#whose-a-schedule-is
            owner = _ownership.schedule_owner(
                [s for _cid, items in containers for s in items or []],
                data.blid,
            )
            # Shown at once, also when a later container fails.
            stored = dict(containers)
            try:
                for container_id, schedules in containers:
                    written = await self._pause_container(
                        data, container_id, schedules or [], paused, owner
                    )
                    if written is not None:
                        stored[container_id] = written
            finally:
                coordinator = data.prime_schedule_coordinator
                if coordinator is not None and stored != dict(containers):
                    coordinator.async_set_updated_data(list(stored.items()))
            if not paused:
                # Deleted during the pause: forget it.
                present = {
                    s.schedule_id for _cid, items in containers for s in items or []
                    if getattr(getattr(s, "options", None), "deleted", None) is not True
                }
                if self._paused_schedule_ids - present:
                    self._paused_schedule_ids &= present
                    await self._async_save()
        self._robot_reached()

    async def _pause_container(
        self, data: RoombaData, container_id: str, schedules: list[Any], paused: bool,
        owner: Callable[[Any], str | None] | None = None,
    ) -> list[Any] | None:
        """Switch one container's schedules off, or those we paused back on. Returns what was
        written, or None. The library's schedules are frozen, so new ones are made.

        Why: docs/development/schedules.md#only-what-roomba-changed-is-changed-back
        """
        written: list[Any] = []
        stopped: set[str] = set()
        resumed: set[str] = set()
        for schedule in schedules:
            options = getattr(schedule, "options", None)
            sid = getattr(schedule, "schedule_id", None)
            if (
                options is None or getattr(options, "deleted", None)
                # Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
                or getattr(options, "end", None) is not None
                or getattr(options, "end_commands", None)
                # Why: docs/development/schedules.md#whose-a-schedule-is
                or (owner is not None and owner(schedule) == SCHEDULE_OWNER_OTHER)
            ):
                written.append(schedule)
            elif paused and getattr(options, "enabled", None) is True:
                written.append(replace(schedule, options=replace(options, enabled=False)))
                if sid is not None:
                    stopped.add(sid)
            elif not paused and sid in self._paused_schedule_ids:
                written.append(replace(schedule, options=replace(options, enabled=True)))
                resumed.add(sid)
            else:
                written.append(schedule)
        if not (stopped or resumed):
            return None
        await prime_rest(data).update_schedules(
            data.prime_household_id or "", container_id, written
        )
        # Only now: after a failed resume they are still needed.
        self._paused_schedule_ids |= stopped
        self._paused_schedule_ids -= resumed
        await self._async_save()
        return written

    async def _set_sched_hold(self, value: bool) -> None:
        """Write `schedHold` to a Classic robot that has it. In an executor, since it blocks."""
        data = self._entry.runtime_data

        roomba = data.roomba
        if roomba is None:
            _LOGGER.debug(
                "PresenceManager: schedHold is a Classic field and there "
                "is no local robot -- schedules are paused directly"
            )
            return

        # Why: docs/development/schedules.md#classic-is-held-prime-is-switched-off
        state = roomba_reported_state(roomba)
        if SCHEDULE_HOLD_KEY not in state:
            robot_logger(_LOGGER, self._entry).warning(
                "PresenceManager: schedHold not in robot state — cannot write"
            )
            return
        await roomba.set_preference(SCHEDULE_HOLD_KEY, value)
        _LOGGER.info("PresenceManager: schedHold set to %s", value)


    def record_clean_event(self, started_at: datetime) -> None:
        """Note a clean and whether everyone was away, by weekday and hour.

        Above 500 events, those older than 90 days go.
        """
        total = sum(len(v) for v in self._clean_events.values())
        if total > 500:
            cutoff = dt_util.utcnow() - timedelta(days=90)
            for key in list(self._clean_events):
                self._clean_events[key] = [
                    item for item in self._clean_events[key]
                    if _event_dt(item) > cutoff
                ]
        # Home Assistant's time zone, as in preferred_window().
        local_dt = dt_util.as_local(started_at)
        slot = (local_dt.weekday(), local_dt.hour)

        person_ids: list[str] = self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
        was_all_away = (
            bool(person_ids)
            and all(
                (st := self._hass.states.get(eid)) is not None
                and st.state not in _PRESENCE_UNUSABLE
                and st.state not in _HOME_STATES
                for eid in person_ids
            )
        )
        self._clean_events[slot].append((started_at, was_all_away))
        _LOGGER.debug(
            "PresenceManager: recorded clean at weekday=%d hour=%d away=%s",
            *slot, was_all_away,
        )

    def presence_windows(self) -> dict[tuple[int, int], float]:
        """{(weekday, hour): share of cleans begun with everyone away}, 0.0 to 1.0, Monday = 0.

        Of the last 30 days. Hours with fewer than three cleans are left out; empty below five in all.
        """
        person_ids: list[str] = self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
        if not person_ids:
            return {}

        total_events = sum(len(v) for v in self._clean_events.values())
        if total_events < 5:
            return {}

        now = dt_util.utcnow()
        result: dict[tuple[int, int], float] = {}
        for slot, events in self._clean_events.items():
            if not events:
                continue
            recent = [
                item for item in events
                if (now - _event_dt(item)).days <= 30
            ]
            if len(recent) < 3:
                continue
            away_count = sum(1 for item in recent if isinstance(item, tuple) and item[1])
            result[slot] = away_count / len(recent)
        return result

    def preferred_window(self) -> tuple[int, int] | None:
        """The (weekday, hour) of today with the highest share, or None. In Home Assistant's time zone."""
        windows = self.presence_windows()
        if not windows:
            return None
        today = dt_util.now().weekday()   # R2: HA timezone, not server timezone
        today_slots = {
            (wd, hr): score
            for (wd, hr), score in windows.items()
            if wd == today and score > 0
        }
        if not today_slots:
            return None
        return max(today_slots, key=today_slots.__getitem__)

    @property
    def window_is_today(self) -> bool:
        """Whether the best window is on today's weekday. Tells a dashboard "today" from
        "tomorrow".
        """
        slot = self.preferred_window()
        if slot is None:
            return False
        return slot[0] == dt_util.now().weekday()

    @property
    def is_managed_hold(self) -> bool:
        """True when this manager is the source of the current schedHold=True."""
        return self._managed_hold

    def cancel(self) -> None:
        """Cancel all listeners and tasks. May be called twice."""
        for unsub in self._cancel_listeners:
            try:
                unsub()
            except Exception:  # noqa: BLE001 -- the others are to go too
                _LOGGER.debug("Presence: a listener could not be cancelled", exc_info=True)
        self._cancel_listeners.clear()

        if self._away_task and not self._away_task.done():
            self._away_task.cancel()
        self._away_task = None
        self._cancel_retry()

        _LOGGER.debug("PresenceManager: cancelled")
