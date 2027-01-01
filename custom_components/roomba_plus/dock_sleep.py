"""Lets a Classic robot sleep in its dock: no connection while nothing is going on.

Some robots stay awake, lights on, for as long as somebody is connected to them.
Why: docs/development/classic-robots.md#a-robot-sleeps-only-without-a-connection
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from roombapy import RoombaClient, RoombaConnectionError

from . import mission_recorder
from .battery_wait import waiting_start
from .const import CONF_SLEEP_IN_DOCK, DEFAULT_SLEEP_IN_DOCK
from .mission_handoff import NOT_READY_MAP_WORK
from .mission_status import MissionStatus, tells_mission
from .reported_state import roomba_reported_state
from .robot_log import robot_logger
from .schedule_parser import parse_schedule_occurrences

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

StateCallback = Callable[[Literal["connected", "disconnected"], str | None], Any]

_LOGGER = logging.getLogger(__name__)

TICK: Final = timedelta(seconds=10)
#: How long the robot is left alone between two looks at it.
ASLEEP_SEC: Final = 300.0
#: After a failed connection.
RETRY_SEC: Final = 60.0
#: How long it is kept awake after the setup or a command, which is watched for this long, and
#: after a mission: the dock empties the bin, the robot saves its map, the recording goes on.
AFTER_COMMAND_SEC: Final = 300.0
AFTER_MISSION_SEC: Final = 600.0
#: A look ends once the robot has told its mission and then been quiet, at the latest after the second.
QUIET_SEC: Final = 5.0
LOOK_MAX_SEC: Final = 60.0
#: Awake around a cleaning of the robot's own schedule.
BEFORE_SCHEDULE: Final = timedelta(minutes=2)
AFTER_SCHEDULE: Final = timedelta(minutes=5)
#: For a command: to connect, and then for the robot to tell its state.
CONNECT_TIMEOUT_SEC: Final = 30.0
STATE_TIMEOUT_SEC: Final = 10.0
#: Sent all the time while connected.
_CHATTER: Final = frozenset({"signal"})


class WakingClient(RoombaClient):
    """roombapy's client, which connects by itself for a command."""

    #: Set while the robot may sleep.
    wake: Callable[[], Awaitable[None]] | None = None

    def __init__(self, address: str, blid: str, password: str) -> None:
        super().__init__(address, blid, password)
        self._followers: list[StateCallback] = []

    def register_on_connection_state_callback(self, callback: StateCallback) -> Callable[[], None]:
        unsubscribe = super().register_on_connection_state_callback(callback)
        self._followers.append(callback)

        def _leave() -> None:
            unsubscribe()
            if callback in self._followers:
                self._followers.remove(callback)

        return _leave

    def tell_unreachable(self, error: str) -> None:
        """roombapy itself says nothing when a first connection fails."""
        for follower in list(self._followers):
            follower("disconnected", error)

    async def _awake(self) -> None:
        if self.wake is not None:
            await self.wake()

    async def send_command(self, command: str, params: dict[str, Any] | None = None) -> None:
        await self._awake()
        await super().send_command(command, params)

    async def set_preferences(self, preferences: Mapping[str, str | int | dict[str, int]]) -> None:
        """`set_preference` comes here too."""
        await self._awake()
        await super().set_preferences(preferences)


def enabled(entry: RoombaConfigEntry) -> bool:
    return bool(entry.options.get(CONF_SLEEP_IN_DOCK, DEFAULT_SLEEP_IN_DOCK))


class DockSleep:
    """Closes the connection of one robot while it rests in its dock, and opens it again."""

    def __init__(
        self, hass: HomeAssistant, config_entry: RoombaConfigEntry, client: WakingClient,
    ) -> None:
        self._hass = hass
        self._entry = config_entry
        self._client = client
        self._lock = asyncio.Lock()
        self.asleep = False
        self._stopped = False
        now = time.monotonic()
        self._connected_at = now
        self._last_word = now
        #: Whether it has told its mission since the connection was opened.
        self._told = asyncio.Event()
        self._told.set()
        self._awake_until = now + AFTER_COMMAND_SEC
        self._next_look = now
        self._rested = self._rests()

    def start(self) -> None:
        """Follow the robot, until the entry is unloaded."""
        self._client.wake = self.async_wake
        self._entry.async_on_unload(self._client.register_on_message_callback(self._on_message))
        self._entry.async_on_unload(
            async_track_time_interval(self._hass, self._on_tick, TICK)
        )
        self._entry.async_on_unload(
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self.stop)
        )

    @callback
    def stop(self, _event: Event | None = None) -> None:
        """Connect no more. Before the client is disconnected for good."""
        self._stopped = True
        self._client.wake = None

    @callback
    def _on_message(self, message: Any) -> None:
        reported = (message.get("state") or {}).get("reported")
        if not isinstance(reported, dict) or not reported.keys() - _CHATTER:
            return
        now = time.monotonic()
        self._last_word = now
        if tells_mission(reported):
            self._told.set()
            rested, self._rested = self._rested, self._rests()
            # Counted from the message that ends the mission, not from the last one in it.
            if not (rested and self._rested):
                self._awake_until = max(self._awake_until, now + AFTER_MISSION_SEC)

    def _rests(self) -> bool:
        """Whether it stands in its dock with no mission open."""
        status = MissionStatus.of(roomba_reported_state(self._client))
        return status.phase == "charge" and status.cycle == "none"

    def _needed(self) -> bool:
        """Whether something is to come that must not wait for the next look."""
        recording = mission_recorder.recordings(self._hass).get(self._entry.entry_id)
        if waiting_start(self._entry) is not None or (recording is not None and recording.running):
            return True
        now = dt_util.now()
        return bool(parse_schedule_occurrences(
            roomba_reported_state(self._client), now - AFTER_SCHEDULE, now + BEFORE_SCHEDULE,
        ))

    def _may_sleep(self) -> bool:
        now = time.monotonic()
        if not self._client.connected or now < self._awake_until or not self._rests():
            return False
        if now - self._connected_at < LOOK_MAX_SEC and (
            not self._told.is_set() or now - self._last_word < QUIET_SEC
        ):
            return False
        status = MissionStatus.of(roomba_reported_state(self._client))
        return status.not_ready not in NOT_READY_MAP_WORK and not self._needed()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        if self._stopped or self._lock.locked():
            return
        if self.asleep:
            if time.monotonic() >= self._next_look or self._needed():
                self._entry.async_create_background_task(
                    self._hass, self._async_look(), "roomba_plus_dock_sleep_look",
                )
        elif self._may_sleep():
            self._entry.async_create_background_task(
                self._hass, self._async_sleep(), "roomba_plus_dock_sleep",
            )

    async def _async_sleep(self) -> None:
        async with self._lock:
            # A command may have come in between.
            if self._stopped or not self._may_sleep():
                return
            self.asleep = True
            self._next_look = time.monotonic() + ASLEEP_SEC
            await self._client.disconnect()
        _LOGGER.debug("The robot rests in its dock; disconnected so that it can sleep")

    async def _async_look(self) -> None:
        try:
            async with self._lock:
                await self._async_connect()
        except RoombaConnectionError as err:
            robot_logger(_LOGGER, self._entry).debug("no connection to the sleeping robot: %s", err)

    async def async_wake(self) -> None:
        """For a command: connected, and its state known. Raises RoombaConnectionError."""
        self._awake_until = max(self._awake_until, time.monotonic() + AFTER_COMMAND_SEC)
        async with self._lock:
            if not self.asleep or self._stopped:
                return
            await self._async_connect()
            try:
                async with asyncio.timeout(STATE_TIMEOUT_SEC):
                    await self._told.wait()
            except TimeoutError:
                _LOGGER.debug("The robot has not told its state yet; going on")

    async def async_know_state(self) -> None:
        """Before a decision by what the robot does: the state of a sleeping one is old.

        One that cannot be reached is left to the command that follows, which fails with the reason.
        """
        try:
            await self.async_wake()
        except RoombaConnectionError as err:
            _LOGGER.debug("The robot could not be woken: %s", err)

    async def _async_connect(self) -> None:
        if not self.asleep or self._stopped:
            return
        self._told.clear()
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_SEC):
                await self._client.connect()
        except (TimeoutError, RoombaConnectionError) as err:
            self._next_look = time.monotonic() + RETRY_SEC
            self._client.tell_unreachable(str(err))
            if isinstance(err, RoombaConnectionError):
                raise
            raise RoombaConnectionError(
                f"The robot did not answer within {CONNECT_TIMEOUT_SEC:.0f} s"
            ) from err
        self.asleep = False
        self._connected_at = self._last_word = time.monotonic()
