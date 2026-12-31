"""Holds a start back while a chosen sensor is on, and drops it or lets it wait.

`cancel_queue` belongs into every unload.
"""
from __future__ import annotations

from collections.abc import Callable

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .battery_wait import GIVEN_UP_FAILED
from .mission_status import MissionStatus
from .command_record import record_command
from .services import async_send_watched
from .const import (
    CONF_BLOCKING_BEHAVIOR,
    CONF_BLOCKING_SENSORS,
    CONF_BLOCKING_TIMEOUT_MIN,
    DEFAULT_BLOCKING_BEHAVIOR,
    DEFAULT_BLOCKING_TIMEOUT_MIN,
    DOMAIN,
    EVENT_START_BLOCKED as _EVENT_START_BLOCKED,
    EVENT_START_TIMEOUT as _EVENT_START_TIMEOUT,
)
from .prime_commands import start_verb
from .robot_log import robot_logger

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

EVENT_START_BLOCKED = _EVENT_START_BLOCKED
EVENT_START_TIMEOUT = _EVENT_START_TIMEOUT

_ACTIVE_STATES = frozenset({"on", "home", "true"})
# Why: docs/development/demand-cleaning.md#a-sensor-that-cannot-be-read-does-not-block
_UNUSABLE_STATES = frozenset({"unavailable", "unknown"})


def _seconds_since(since: str | None) -> int | None:
    started = dt_util.parse_datetime(since) if since else None
    return int((dt_util.now() - started).total_seconds()) if started else None


class BlockingManager:
    """Asks the sensors before a start. Keeps something only while a start waits."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
        self._hass = hass
        self._entry = config_entry
        # Not empty while a start waits.
        self._cancel_listeners: list[Any] = []
        self._queued_since: str | None = None
        self._timeout_at: str | None = None
        self._timeout_task: asyncio.Task[None] | None = None
        self._queued_rooms: list[str] | None = None
        self._state_callbacks: list[Any] = []


    def register_state_callback(self, callback_fn: Any) -> Callable[[], None]:
        """Call this when a start begins or ends to wait. Returns the way to stop it."""
        self._state_callbacks.append(callback_fn)

        def _unsub() -> None:
            try:
                self._state_callbacks.remove(callback_fn)
            except ValueError:
                pass

        return _unsub

    def _notify_state_change(self) -> None:
        """Tell them all."""
        for cb in self._state_callbacks:
            try:
                cb()
            except Exception:  # noqa: BLE001
                # One that fails must not keep it from the others.
                robot_logger(_LOGGER, self._entry).debug(
                    "BlockingManager: a state listener failed", exc_info=True,
                )

    @property
    def is_queued(self) -> bool:
        """Whether a start waits."""
        return bool(self._cancel_listeners)

    @property
    def queued_since(self) -> str | None:
        """Since when, or None."""
        return self._queued_since

    @property
    def queued_rooms(self) -> list[str] | None:
        """Its rooms, None for the whole home."""
        return self._queued_rooms

    def cancel_by_request(self) -> bool:
        """Drop the waiting start and say so (`reason: cancelled`). False when none waited."""
        if self._queued_since is None:
            return False
        since = self._queued_since
        self.cancel_queue()
        self._hass.bus.async_fire(EVENT_START_TIMEOUT, {
            "entry_id": self._entry.entry_id,
            "name": getattr(self._entry, "title", None),
            "blocking_entities": self.blocking_entities,
            "unreadable_entities": self.unreadable_entities,
            "waited_sec": _seconds_since(since),
            "reason": "cancelled",
        })
        return True

    @property
    def timeout_at(self) -> str | None:
        """When it gives up, or None."""
        return self._timeout_at

    @property
    def blocking_entities(self) -> list[str]:
        """The sensors that hold a start back now."""
        sensor_ids: list[str] = self._entry.options.get(CONF_BLOCKING_SENSORS, [])
        blocking = []
        for eid in sensor_ids:
            state = self._hass.states.get(eid)
            if state is None:
                continue
            if state.state in _UNUSABLE_STATES:
                continue
            if state.state.lower() in _ACTIVE_STATES:
                blocking.append(eid)
        return blocking

    @property
    def unreadable_entities(self) -> list[str]:
        """The chosen sensors that say nothing. They do not block.

        Why: docs/development/demand-cleaning.md#a-sensor-that-cannot-be-read-does-not-block
        """
        unreadable = []
        for eid in self._entry.options.get(CONF_BLOCKING_SENSORS, []):
            state = self._hass.states.get(eid)
            if state is None or state.state in _UNUSABLE_STATES:
                unreadable.append(eid)
        return unreadable

    def warn_of_unreadable(self) -> None:
        """Name them in the log."""
        unreadable = self.unreadable_entities
        if unreadable:
            robot_logger(_LOGGER, self._entry).warning(
                "starting although these blocking sensors cannot be read: %s. "
                "A sensor that is unavailable or no longer exists does not "
                "block a start; check it, or remove it under Configure → "
                "Blocking sensors", ", ".join(unreadable),
            )


    async def check_and_start(
        self,
        rooms: list[str] | None,
        override: bool,
    ) -> None:
        """Start, wait or refuse. With `override` it starts whatever the sensors say."""
        if override or not self.blocking_entities:
            if not override:
                self.warn_of_unreadable()
            await self._do_start(rooms)
            return

        behavior: str = self._entry.options.get(
            CONF_BLOCKING_BEHAVIOR, DEFAULT_BLOCKING_BEHAVIOR
        )
        if behavior == "abort":
            self._hass.bus.async_fire(
                EVENT_START_BLOCKED,
                {
                    "entry_id": self._entry.entry_id,
                    "name": getattr(self._entry, "title", None),
                    "blocking_entities": self.blocking_entities,
                    "unreadable_entities": self.unreadable_entities,
                    "rooms": list(rooms) if rooms else None,
                },
            )
            _LOGGER.info(
                "BlockingManager: start aborted — active sensors: %s",
                self.blocking_entities,
            )
            return

        if self.is_queued:
            _LOGGER.debug(
                "BlockingManager: already queued — ignoring duplicate request"
            )
            return
        self._queue_start(rooms)


    def _queue_start(self, rooms: list[str] | None) -> None:
        """Wait for all sensors."""
        self._queued_rooms = rooms
        now = dt_util.now()
        timeout_min: int = self._entry.options.get(
            CONF_BLOCKING_TIMEOUT_MIN, DEFAULT_BLOCKING_TIMEOUT_MIN
        )
        self._queued_since = now.isoformat()
        self._timeout_at = (now + timedelta(minutes=timeout_min)).isoformat()
        self._notify_state_change()

        sensor_ids: list[str] = self._entry.options.get(CONF_BLOCKING_SENSORS, [])

        @callback
        def _on_state_changed(_event: Event[EventStateChangedData]) -> None:
            """A sensor changed: start when none blocks."""
            if not self.is_queued:
                return
            if not self.blocking_entities:
                # In the background: it calls an action and waits, which must not hold up an unload.
                self._entry.async_create_background_task(
                    self._hass,
                    self._trigger_queued_start(),
                    "roomba_plus_blocking_queue_start",
                )

        self._cancel_listeners.append(
            async_track_state_change_event(self._hass, sensor_ids, _on_state_changed)
        )

        self._timeout_task = self._entry.async_create_background_task(
            self._hass,
            self._run_timeout(timeout_min * 60),
            name="roomba_plus_blocking_timeout",
        )
        _LOGGER.info(
            "BlockingManager: start queued — will try for %d min. "
            "Active sensors: %s",
            timeout_min,
            self.blocking_entities,
        )

    async def _trigger_queued_start(self) -> None:
        """Start now."""
        if not self.is_queued:
            return  # Cancelled between check and execution
        rooms, since = self._queued_rooms, self._queued_since
        self.cancel_queue()
        self.warn_of_unreadable()
        # Nobody waits for this start, so a failure goes to the log and the bus.
        try:
            await self._do_start(rooms)
        except Exception as err:  # noqa: BLE001
            robot_logger(_LOGGER, self._entry).warning(
                "Roomba+: the start that waited for the blocking sensors failed: %s", err,
            )
            self._hass.bus.async_fire(EVENT_START_TIMEOUT, {
                "entry_id": self._entry.entry_id,
                "name": getattr(self._entry, "title", None),
                "blocking_entities": [],
                "unreadable_entities": self.unreadable_entities,
                "waited_sec": _seconds_since(since),
                "reason": GIVEN_UP_FAILED,
            })

    async def _run_timeout(self, seconds: int) -> None:
        """Give up after the time, and say so."""
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return  # Task was cancelled by cancel_queue() — no event
        if self.is_queued:
            robot_logger(_LOGGER, self._entry).warning(
                "BlockingManager: queue timed out after %d s — "
                "sensors still active: %s",
                seconds,
                self.blocking_entities,
            )
            # First cleared, then told: whoever hears it sees no waiting start.
            blocking = self.blocking_entities
            self.cancel_queue()
            self._hass.bus.async_fire(EVENT_START_TIMEOUT, {
                "entry_id": self._entry.entry_id,
                "name": getattr(self._entry, "title", None),
                "blocking_entities": blocking,
                "unreadable_entities": self.unreadable_entities,
                "waited_sec": seconds,
                "reason": "max_wait",
            })

            # Recorded as a mission that did not start.
            from .mission_end import async_record_mission
            self._entry.async_create_task(
                self._hass,
                async_record_mission(
                    self._hass,
                    self._entry,
                    mission=MissionStatus(),
                    reported={},
                    zones=[],
                    start_ts=int(dt_util.utcnow().timestamp()),
                    nstuck_delta=0,
                    result_override="blocked_timeout",
                ),
                name="roomba_plus_blocked_timeout_record",
            )

            store = self._entry.runtime_data.maintenance_store
            if store is not None:
                store.consecutive_skips += 1
                _LOGGER.debug(
                    "BlockingManager: consecutive_skips now %d",
                    store.consecutive_skips,
                )
                # For the sensor, also after a restart.
                self._entry.async_create_task(
                    self._hass,
                    store.async_save(self._hass, self._entry.entry_id),
                    name="roomba_plus_consecutive_skips_save",
                )

    async def _do_start(self, rooms: list[str] | None) -> None:
        """Start the robot: rooms through `clean_room`, which serves both generations."""
        from homeassistant.helpers import entity_registry as er
        from .models import RoombaData

        data: RoombaData = self._entry.runtime_data

        if rooms:
            # From the registry: an id cannot be made up.
            robot_unique_id = f"roomba_plus_{data.blid}"
            ent_reg = er.async_get(self._hass)
            entity_entry = ent_reg.async_get_entity_id(
                "vacuum", DOMAIN, robot_unique_id
            )
            if entity_entry is None:
                _LOGGER.error(
                    "BlockingManager: cannot resolve vacuum entity for blid=%s "
                    "— smart_start with rooms aborted",
                    data.blid,
                )
                return
            await self._hass.services.async_call(
                DOMAIN,
                "clean_room",
                {"entity_id": entity_entry, "room_name": rooms},
                blocking=True,
            )
        elif data.prime_robot is not None:
            _prime = data.prime_robot
            verb = start_verb(self._entry)
            _ok = await async_send_watched(
                self._hass, self._entry, "smart_start",
                lambda: _prime.send_simple_command(verb),
            )
            record_command(self._entry, verb, {"command": verb}, ok=bool(_ok))
            if _ok is False:
                # Not raised: nobody would see it.
                robot_logger(_LOGGER, self._entry).warning(
                    "Roomba+: the delayed start was not acknowledged by "
                    "iRobot's broker; delivery is unknown"
                )
        elif data.roomba is not None:
            # A Classic robot gives no answer: noted as sent, result unknown.
            _roomba = data.roomba
            await async_send_watched(
                self._hass, self._entry, "smart_start",
                lambda: _roomba.send_command("start"),
            )
            record_command(self._entry, "start", {"command": "start"})
        _LOGGER.info("BlockingManager: start issued")


    def cancel_queue(self) -> None:
        """Stop waiting. May be called at any time."""
        for unsub in self._cancel_listeners:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                robot_logger(_LOGGER, self._entry).debug(
                    "BlockingManager: a listener could not be cancelled", exc_info=True,
                )
        self._cancel_listeners.clear()
        self._queued_since = None
        self._timeout_at = None
        self._queued_rooms = None
        if self._timeout_task and not self._timeout_task.done():
            self._timeout_task.cancel()
        self._timeout_task = None
        _LOGGER.debug("BlockingManager: queue cancelled / cleaned up")
        self._notify_state_change()
