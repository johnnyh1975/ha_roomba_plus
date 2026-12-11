"""Start only when the battery covers the rooms (C11).

A robot started on a room with too little battery goes back to recharge
in the middle of it, and the room takes hours (@msva17, a J9+ and a
Braava jet m6 taking turns room by room, #286). His script waited for a
battery level worked out per room; this is that, built in:
`min_battery` on `clean_room` and `smart_start`, a percentage or
`auto`, with `max_wait` and what to do when it runs out.

`auto`: the battery each room used in its last one-room missions (the
median of up to five, recharges left out), else its estimated minutes
times the robot's own use per minute; then a reserve and a margin, held
between a floor and a ceiling -- his rule, with the rate learned from
the missions Roomba+ already stores.

One waiting start per robot; a newer one replaces it. Not kept across a
restart of Home Assistant.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
import logging
import math
import statistics
from datetime import datetime, timedelta
from typing import Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .command_watch import mission_status
from .const import DOMAIN, EVENT_START_TIMEOUT, EVENT_START_WAITING
from .robot_log import robot_logger

_LOGGER = logging.getLogger(__name__)

#: `auto`: kept back on top of what the rooms use (msva17's 8 %).
RESERVE_PCT: Final = 8.0
#: `auto`: on top of what they used before (his 1.15).
MARGIN: Final = 1.15
#: `auto` is held between these: never start below the floor, never wait
#: for more than the ceiling.
FLOOR_PCT: Final = 30
CEILING_PCT: Final = 95
#: How many past missions a room's use, or the robot's rate, is read from.
RECENT: Final = 5
ROBOT_RECENT: Final = 10
#: A mission this short says little about its battery use.
MIN_MINUTES: Final = 3
CHECK_EVERY: Final = timedelta(seconds=30)

AFTER_START: Final = "start"


def _usable(record: dict[str, Any]) -> bool:
    used = record.get("battery_used_pct")
    minutes = record.get("duration_min")
    return (
        isinstance(used, (int, float)) and not isinstance(used, bool) and used > 0
        and isinstance(minutes, (int, float)) and minutes >= MIN_MINUTES
        and not record.get("battery_recharged")
        and not record.get("recharge_min")
        and not record.get("skipped_rooms")
        and record.get("result") in ("completed", "stuck_and_resumed")
    )


def _rooms_of(record: dict[str, Any]) -> list[str]:
    rooms = record.get("zones") if record.get("scope") == "rooms" else None
    return [str(r).casefold() for r in rooms or []]


def room_use(records: Iterable[dict[str, Any]], room: str) -> float | None:
    """The battery `room` used in its last one-room missions: a median."""
    key = room.casefold()
    used = [
        float(r["battery_used_pct"]) for r in records
        if _usable(r) and _rooms_of(r) == [key]
    ][-RECENT:]
    return statistics.median(used) if used else None


def robot_rate(records: Iterable[dict[str, Any]]) -> float | None:
    """The robot's battery use per minute over its last missions."""
    usable = [r for r in records if _usable(r)][-ROBOT_RECENT:]
    minutes = sum(float(r["duration_min"]) for r in usable)
    if not minutes:
        return None
    return sum(float(r["battery_used_pct"]) for r in usable) / minutes


def whole_home_use(records: Iterable[dict[str, Any]]) -> float | None:
    """What the robot's last whole-home missions used: a median."""
    used = [
        float(r["battery_used_pct"]) for r in records
        if _usable(r) and r.get("scope") != "rooms"
    ][-RECENT:]
    return statistics.median(used) if used else None


def needed_battery(
    records: list[dict[str, Any]], rooms: list[str] | None,
    estimate_min: Callable[[str], float | None],
) -> int | None:
    """`auto`: the battery to start these rooms with (None for the whole
    home), or None when the missions so far do not say."""
    if rooms:
        total = 0.0
        rate = robot_rate(records)
        for room in rooms:
            use = room_use(records, room)
            if use is None:
                minutes = estimate_min(room)
                if minutes is None or rate is None:
                    return None
                use = minutes * rate
            total += use
    else:
        use = whole_home_use(records)
        if use is None:
            return None
        total = use
    # Up, never to the nearest: a percent short is the wrong way to be out.
    return min(CEILING_PCT, max(FLOOR_PCT, math.ceil(RESERVE_PCT + total * MARGIN)))


class BatteryWait:
    """The one start a robot waits to have the battery for."""

    def __init__(self, hass: HomeAssistant, config_entry: Any) -> None:
        self._hass = hass
        self._entry = config_entry
        self.needed: int | None = None
        self.until: datetime | None = None
        self.rooms: list[str] | None = None
        self._after = AFTER_START
        self._start: Callable[[], Awaitable[None]] | None = None
        self._since: datetime | None = None
        #: Seen without a mission since the start was asked: a mission
        #: that opens after this was started some other way.
        self._seen_idle = False
        self._unsub: Callable[[], None] | None = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def waiting(self) -> bool:
        return self._start is not None

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    def _ready_sensor_on(self) -> bool:
        """The robot's *Ready for a new mission* (C10), where there is one:
        a start in the middle of the map work after a mission is dropped."""
        blid = getattr(self._entry.runtime_data, "blid", None)
        entity_id = er.async_get(self._hass).async_get_entity_id(
            "binary_sensor", DOMAIN, f"roomba_plus_{blid}_ready_for_mission",
        )
        state = self._hass.states.get(entity_id) if entity_id else None
        return state is None or state.state != "off"

    def battery(self) -> int | None:
        status = mission_status(self._entry) or {}
        value = status.get("batPct")
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _mission_open(self) -> bool:
        status = mission_status(self._entry) or {}
        return (status.get("cycle") or "none") != "none"

    def satisfied(self, needed: int) -> bool:
        if self._mission_open():
            return False
        battery = self.battery()
        return battery is not None and battery >= needed and self._ready_sensor_on()

    async def async_start_when_charged(
        self, needed: int, max_wait_min: int, after: str, rooms: list[str] | None,
        start: Callable[[], Awaitable[None]],
    ) -> bool:
        """Start now if the battery covers it; else wait. True when started."""
        if self.satisfied(needed):
            self.cancel()
            await start()
            return True
        if self.waiting:
            robot_logger(_LOGGER, self._entry).info(
                "Roomba+: a newer start replaces the one waiting for %s %% battery",
                self.needed,
            )
        self.cancel()
        now = dt_util.utcnow()
        self.needed, self.rooms, self._after, self._start = needed, rooms, after, start
        self._since, self.until = now, now + timedelta(minutes=max_wait_min)
        self._seen_idle = not self._mission_open()
        self._unsub = async_track_time_interval(self._hass, self._check, CHECK_EVERY)
        self._hass.bus.async_fire(EVENT_START_WAITING, {
            "entry_id": self._entry.entry_id,
            "name": getattr(self._entry, "title", None),
            "needed_battery": needed,
            "battery": self.battery(),
            "rooms": list(rooms or []),
            "until": self.until.isoformat(),
        })
        self._changed()
        return False

    @callback
    def _check(self, _now: Any = None) -> None:
        if self._start is None or self.needed is None or self.until is None:
            return
        if not self._mission_open():
            self._seen_idle = True
        elif self._seen_idle:
            # A mission started some other way: this start is not wanted.
            robot_logger(_LOGGER, self._entry).info(
                "Roomba+: a mission started; the start waiting for %s %% battery is dropped",
                self.needed,
            )
            self.cancel()
            return
        if self.satisfied(self.needed):
            self._go(timed_out=False)
        elif dt_util.utcnow() >= self.until:
            self._go(timed_out=True)

    def _go(self, *, timed_out: bool) -> None:
        start, needed, since = self._start, self.needed, self._since
        # Never into a mission still running when the time is up.
        started = (not timed_out or self._after == AFTER_START) and not self._mission_open()
        self.cancel()
        if timed_out and not started:
            # The same moment the blocking sensors' waiting start has:
            # the start is given up.
            self._hass.bus.async_fire(EVENT_START_TIMEOUT, {
                "entry_id": self._entry.entry_id,
                "name": getattr(self._entry, "title", None),
                "blocking_entities": [],
                "waited_sec": int((dt_util.utcnow() - since).total_seconds()) if since else None,
                "needed_battery": needed,
                "battery": self.battery(),
            })
        elif timed_out:
            robot_logger(_LOGGER, self._entry).info(
                "Roomba+: starting with %s %% battery after waiting for %s %%",
                self.battery(), needed,
            )
        if started and start is not None:
            self._entry.async_create_background_task(
                self._hass, self._run(start), "roomba_plus_battery_wait_start",
            )

    async def _run(self, start: Callable[[], Awaitable[None]]) -> None:
        # From a timer: an error has nobody to reach but the log (rule 4).
        try:
            await start()
        except Exception as err:  # noqa: BLE001
            robot_logger(_LOGGER, self._entry).warning(
                "Roomba+: the start that waited for the battery failed: %s", err,
            )

    def cancel(self) -> None:
        was_waiting = self.waiting
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        self.needed = self.until = self._since = self.rooms = self._start = None
        if was_waiting:
            self._changed()
