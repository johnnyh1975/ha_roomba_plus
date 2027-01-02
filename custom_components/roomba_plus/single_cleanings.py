"""Single cleanings that the robot cannot keep: Home Assistant remembers them and starts the robot.

Why: docs/development/schedules.md#what-the-robot-cannot-keep-home-assistant-starts
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import ATTR_CLEANING_MODE, ATTR_ROOM_NAME, DOMAIN, SERVICE_CLEAN_ROOM
from .expected_errors import RESTORE_ERRORS
from .mission_status import MissionStatus
from .models import RoombaConfigEntry
from .pause_timeout import vacuum_entity_id
from .reported_state import roomba_reported_state
from .robot_settings import RobotSettings
from .schedule_parser import DEFAULT_EVENT_DURATION

# Without roombapy the import must not fail here: a repair names the conflict.
try:
    from roombapy import RoombaConnectionError
except ImportError:  # pragma: no cover - environment
    RoombaConnectionError = HomeAssistantError  # type: ignore[assignment,misc]

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX: Final = "roomba_plus_single_cleanings"
_STORE_VERSION: Final = 1

#: How long after its time a cleaning still starts, when Home Assistant or the robot was away.
LATE: Final = timedelta(minutes=15)
#: How long until a start that failed is tried again, and the wait after a restart.
RETRY: Final = timedelta(minutes=1)


@dataclass(frozen=True, kw_only=True)
class SingleCleaning:
    at: datetime
    #: Names, empty for the whole home.
    rooms: list[str] = field(default_factory=list)
    #: A key of `MODE_KEYS`, for the rooms.
    mode: str | None = None
    uid: str = field(default_factory=lambda: f"once-{uuid.uuid4().hex}")
    #: Nothing more to do. It stays in the calendar for as long as an event lasts.
    done: bool = False

    @property
    def end(self) -> datetime:
        return self.at + DEFAULT_EVENT_DURATION


class SingleCleanings:
    """Those of one robot."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
        self._hass = hass
        self._config_entry = config_entry
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{config_entry.entry_id}")
        self._held: dict[str, SingleCleaning] = {}
        self._cancel: Callable[[], None] | None = None
        self._listeners: list[Callable[[], None]] = []

    def __iter__(self) -> Iterator[SingleCleaning]:
        return iter(sorted(self._held.values(), key=lambda one: one.at))

    def get(self, uid: str) -> SingleCleaning | None:
        return self._held.get(uid)

    async def async_load(self) -> None:
        try:
            stored = await self._store.async_load() or {}
            found = [
                SingleCleaning(**{**one, "at": datetime.fromisoformat(one["at"])})
                for one in stored.get("cleanings", [])]
        except RESTORE_ERRORS:
            _LOGGER.warning("roomba_plus: the single cleanings could not be read", exc_info=True)
            return
        self._held = {one.uid: one for one in found}

    async def async_add(self, one: SingleCleaning) -> None:
        self._held[one.uid] = one
        await self._async_changed()

    async def async_remove(self, uid: str) -> None:
        self._held.pop(uid, None)
        await self._async_changed()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` after every change."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def start(self) -> None:
        """Wait for the next one; what fell into a restart comes a minute after it."""
        self._wait(not_before=dt_util.now() + RETRY)

    @callback
    def stop(self) -> None:
        if self._cancel is not None:
            self._cancel()
            self._cancel = None

    async def _async_changed(self) -> None:
        now = dt_util.now()
        self._held = {
            uid: one for uid, one in self._held.items() if not one.done or one.end > now}
        await self._store.async_save({"cleanings": [
            {**asdict(one), "at": one.at.isoformat()} for one in self]})
        self._wait()
        for listener in list(self._listeners):
            listener()

    @callback
    def _wait(self, *, not_before: datetime | None = None) -> None:
        self.stop()
        following = next((one.at for one in self if not one.done), None)
        if following is not None:
            self._cancel = async_track_point_in_time(
                self._hass, self._async_due, max(following, not_before or following))

    async def _async_due(self, now: datetime) -> None:
        self._cancel = None
        again = False
        for one in [one for one in self if not one.done and one.at <= now]:
            if await self._async_over(one, now):
                self._held[one.uid] = SingleCleaning(**{**vars(one), "done": True})
            else:
                again = True
        await self._async_changed()
        if again:
            self._wait(not_before=now + RETRY)

    async def _async_over(self, one: SingleCleaning, now: datetime) -> bool:
        """Start it. Whether there is nothing more to do for it."""
        late = now - one.at > LATE
        state = roomba_reported_state(self._config_entry.runtime_data.roomba)
        if late:
            _LOGGER.warning(
                "roomba_plus: the cleaning planned for %s did not start: Home Assistant or the robot "
                "was not available", one.at)
            return True
        if RobotSettings.of(state).schedule_held or MissionStatus.of(state).is_open:
            _LOGGER.info(
                "roomba_plus: the cleaning planned for %s is left out: the schedule is on hold, or the "
                "robot is cleaning already", one.at)
            return True
        vacuum = vacuum_entity_id(self._hass, self._config_entry)
        if vacuum is None:
            return False
        domain, action = "vacuum", "start"
        data: dict[str, Any] = {"entity_id": vacuum}
        if one.rooms:
            domain, action = DOMAIN, SERVICE_CLEAN_ROOM
            data = {**data, ATTR_ROOM_NAME: one.rooms, **({ATTR_CLEANING_MODE: one.mode} if one.mode else {})}
        try:
            await self._hass.services.async_call(domain, action, data, blocking=True)
        except (HomeAssistantError, RoombaConnectionError) as err:
            _LOGGER.info("roomba_plus: a planned cleaning could not start yet (%s)", type(err).__name__)
            return False
        return True
