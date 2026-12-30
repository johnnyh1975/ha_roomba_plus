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
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .mission_record import MissionRecord
from .battery_estimate import estimated_level
from .command_watch import mission_status
from .const import DOMAIN, EVENT_START_TIMEOUT, EVENT_START_WAITING
from .mission_handoff import WAITING_DOCK
from .reported_state import loaded_data
from .robot_log import robot_logger

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: `auto`: kept back on top of what the rooms use. Not msva17's 8 %:
#: a Classic robot heads home to recharge at about 15 % (i7 13, i8 13-15,
#: j7+ 16, Combo Essential 18 in the recordings), so a start that leaves
#: it 8 % at the end of the room is a start that recharges in the middle
#: of it (#286, his j7+'s room 0, started on a fresh 40 %).
RESERVE_PCT: Final = 15.0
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
WHOLE_HOME_MIN_MINUTES: Final = 10
CHECK_EVERY: Final = timedelta(seconds=30)

AFTER_START: Final = "start"


def _usable(record: MissionRecord, *, recharged: bool = False) -> bool:
    """A mission to learn from. `recharged`: one that recharged on the
    way counts too, with the use its legs add up to (mission_battery,
    4.9.0rc4) -- for what a room or the home needs, not for the use per
    minute, whose minutes hold the charge."""
    used = record.battery_used_pct
    minutes = record.duration_min
    return (
        isinstance(used, (int, float)) and not isinstance(used, bool) and used > 0
        and isinstance(minutes, (int, float)) and minutes >= MIN_MINUTES
        and (recharged or not record.battery_recharged)
        and (recharged or not record.recharge_min)
        and not record.skipped_rooms
        and record.finished
    )


class Room(NamedTuple):
    """A room to start, as the mission records know it.

    `region_id`: the bare id, which Prime records list
    (`requested_region_ids`). `name`: the name Classic records list in
    `zones` -- the account's name of the region, not the one the room
    select shows (review of C11, B2: an alias or a name given in Roomba+
    found another room's missions, or none).
    """

    region_id: str | None
    name: str


def _alone(record: MissionRecord, room: Room) -> bool:
    """Whether `record` cleaned `room` and nothing else."""
    if record.scope != "rooms":
        return False
    ids = [str(i) for i in record.requested_region_ids or []]
    if ids:
        return room.region_id is not None and ids == [room.region_id]
    zones = [str(z).casefold() for z in record.zones or []]
    return zones == [room.name.casefold()]


def room_use(records: Iterable[MissionRecord], room: Room) -> float | None:
    """The battery `room` used in its last one-room missions: a median."""
    used = [
        float(r.battery_used_pct or 0) for r in records
        if _usable(r, recharged=True) and _alone(r, room)
    ][-RECENT:]
    return statistics.median(used) if used else None


def robot_rate(records: Iterable[MissionRecord]) -> float | None:
    """The robot's battery use per minute over its last missions."""
    usable = [r for r in records if _usable(r)][-ROBOT_RECENT:]
    minutes = sum(float(r.duration_min or 0) for r in usable)
    if not minutes:
        return None
    return sum(float(r.battery_used_pct or 0) for r in usable) / minutes


def whole_home_use(records: Iterable[MissionRecord]) -> float | None:
    """What the robot's last whole-home missions used: a median."""
    used = [
        float(r.battery_used_pct or 0) for r in records
        if _usable(r, recharged=True) and r.scope == "whole_home"
        # A spot clean is no whole home either (review of C11, C4).
        and float(r.duration_min or 0) >= WHOLE_HOME_MIN_MINUTES
    ][-RECENT:]
    return statistics.median(used) if used else None


def needed_battery(
    records: list[MissionRecord], rooms: list[Room] | None,
    estimate_min: Callable[[Room], float | None],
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


#: Why a waiting start ended without going (`reason` on `start_timeout`).
GIVEN_UP_WAITED: Final = "max_wait"
GIVEN_UP_MISSION: Final = "mission_started"
GIVEN_UP_FAILED: Final = "start_failed"
GIVEN_UP_CANCELLED: Final = "cancelled"

#: Sent with the entry id whenever a start begins or stops waiting, so the
#: vacuum's `waiting_start` follows it (I34).
SIGNAL_WAITING_START: Final = "roomba_plus_waiting_start_{}"
#: What `waiting_start.waiting_for` names.
WAITING_FOR_BATTERY: Final = "battery"
#: The battery covers the start; the robot is not ready for it yet: a
#: mission still open, or *Ready for a new mission* off while it saves
#: and loads its map (4.9.0, #286: @msva17 saw `battery` there for the
#: half minute after each room).
WAITING_FOR_READY: Final = "ready"
WAITING_FOR_BLOCKING: Final = "blocking_sensors"

#: A mission that opens this soon after the start was asked was most
#: likely started just before it (review of C11, S2): `clean_room A` then
#: `clean_room B` with `min_battery`; A returns before the robot reports
#: its mission. It is waited out, not taken for a mission started
#: some other way.
STARTED_JUST_BEFORE: Final = timedelta(seconds=90)


class BatteryWait:
    """The one start a robot waits to have the battery for."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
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
        #: The ready sensor followed while waiting, to start the moment
        #: it turns on rather than at the next check.
        self._unsub_ready: Callable[[], None] | None = None
        #: What `waiting_for` said last, to tell the vacuum when it changes.
        self._shown_for: str | None = None

    @property
    def waiting(self) -> bool:
        return self._start is not None

    def as_attribute(self) -> dict[str, Any] | None:
        """The vacuum's `waiting_start` while this start waits (I34)."""
        if not self.waiting:
            return None
        return {
            "waiting_for": self._waiting_for(),
            "needed_battery": self.needed,
            "rooms": list(self.rooms or []),
            "since": self._since.isoformat() if self._since else None,
            "until": self.until.isoformat() if self.until else None,
        }

    def _waiting_for(self) -> str:
        """`ready` once the battery covers the start, else `battery`."""
        battery = self.battery()
        if self.needed is not None and battery is not None and battery >= self.needed:
            return WAITING_FOR_READY
        return WAITING_FOR_BATTERY

    def _changed(self) -> None:
        self._shown_for = self._waiting_for() if self.waiting else None
        async_dispatcher_send(self._hass, SIGNAL_WAITING_START.format(self._entry.entry_id))

    def cancel_by_request(self) -> bool:
        """`cancel_waiting_start` (I34): drop the waiting start and say so.
        False when nothing waited."""
        if not self.waiting:
            return False
        self._give_up(GIVEN_UP_CANCELLED)
        return True

    def _ready_entity(self) -> str | None:
        blid = self._entry.runtime_data.blid
        return er.async_get(self._hass).async_get_entity_id(
            "binary_sensor", DOMAIN, f"roomba_plus_{blid}_ready_for_mission",
        )

    def _not_ready(self) -> bool:
        """The robot's *Ready for a new mission* (C10), where there is one,
        is off for a reason a start must wait out: the map work after a
        mission, a robot that reports it is not ready, the last seconds.

        Not for `dock`: a robot standing in a room with enough battery
        starts from there, as without `min_battery` and as on Prime
        (review of C11, S1)."""
        entity_id = self._ready_entity()
        state = self._hass.states.get(entity_id) if entity_id else None
        return (
            state is not None and state.state == "off"
            and state.attributes.get("waiting_for") != WAITING_DOCK
        )

    def battery(self) -> int | None:
        """The level now: carried forward from the last report (4.9.0,
        battery_estimate.py), else the one reported."""
        data = self._entry.runtime_data
        store: MissionStore | None = data.mission_store
        records = list(store.records) if store is not None else []
        estimate = estimated_level(data, time.time(), robot_rate(records))
        if estimate is not None:
            return estimate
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
        return battery is not None and battery >= needed and not self._not_ready()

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
        # THE MOMENT IT IS READY, not at the next check: after each room
        # the start waited out the map work and then up to 30 s more
        # (#286).
        if (ready := self._ready_entity()) is not None:
            self._unsub_ready = async_track_state_change_event(
                self._hass, [ready], self._ready_changed,
            )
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
    def _ready_changed(self, event: Any) -> None:
        new = event.data.get("new_state")
        if new is not None and new.state == "on":
            self._check()

    @callback
    def _check(self, _now: Any = None) -> None:
        if self._start is None or self.needed is None or self.until is None:
            return
        now = dt_util.utcnow()
        if not self._mission_open():
            self._seen_idle = True
        elif self._seen_idle and self._since is not None and now - self._since < STARTED_JUST_BEFORE:
            self._seen_idle = False
        elif self._seen_idle:
            robot_logger(_LOGGER, self._entry).info(
                "Roomba+: a mission started; the start waiting for %s %% battery is dropped",
                self.needed,
            )
            self._give_up(GIVEN_UP_MISSION)
            return
        if self.satisfied(self.needed):
            self._go(timed_out=False)
        elif now >= self.until:
            self._go(timed_out=True)
        elif self._waiting_for() != self._shown_for:
            # Still waiting, now for something else: the vacuum says so.
            self._changed()

    def _give_up(self, reason: str) -> None:
        """End the wait without a start."""
        needed, since = self.needed, self._since
        self.cancel()
        self._say_given_up(reason, needed, since)

    def _say_given_up(self, reason: str, needed: int | None, since: datetime | None) -> None:
        """On the bus, as the blocking sensors' waiting start says it."""
        self._hass.bus.async_fire(EVENT_START_TIMEOUT, {
            "entry_id": self._entry.entry_id,
            "name": getattr(self._entry, "title", None),
            "blocking_entities": [],
            "unreadable_entities": [],
            "waited_sec": int((dt_util.utcnow() - since).total_seconds()) if since else None,
            "needed_battery": needed,
            "battery": self.battery(),
            "reason": reason,
        })

    def _go(self, *, timed_out: bool) -> None:
        start, needed, since = self._start, self.needed, self._since
        # Never into a mission still running when the time is up.
        if timed_out and (self._after != AFTER_START or self._mission_open()):
            self._give_up(GIVEN_UP_WAITED)
            return
        if timed_out:
            robot_logger(_LOGGER, self._entry).info(
                "Roomba+: starting with %s %% battery after waiting for %s %%",
                self.battery(), needed,
            )
        self.cancel()
        if start is not None:
            self._entry.async_create_background_task(
                self._hass, self._run(start, needed, since), "roomba_plus_battery_wait_start",
            )

    async def _run(
        self, start: Callable[[], Awaitable[None]], needed: int | None, since: datetime | None,
    ) -> None:
        # From a timer: an error has nobody to reach but the log and the
        # bus (rule 4; review of C11, S2).
        try:
            await start()
        except Exception as err:  # noqa: BLE001
            robot_logger(_LOGGER, self._entry).warning(
                "Roomba+: the start that waited for the battery failed: %s", err,
            )
            # Only said: a newer start may already be waiting.
            self._say_given_up(GIVEN_UP_FAILED, needed, since)

    def cancel(self) -> None:
        was_waiting = self.waiting
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._unsub_ready is not None:
            self._unsub_ready()
            self._unsub_ready = None
        self.needed = self.until = self._since = self.rooms = self._start = None
        if was_waiting:
            self._changed()


def waiting_start(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """What the vacuum shows as `waiting_start` (I34): the start waiting
    for the battery, else one the blocking sensors hold back, else None.

    Neither is kept across a restart of Home Assistant, so after one this
    is None, as the start is gone."""
    data = loaded_data(config_entry)
    wait: BatteryWait | None = data.battery_wait if data is not None else None
    if wait is not None and (shown := wait.as_attribute()) is not None:
        return shown
    blocking = data.blocking_manager if data is not None else None
    # By `queued_since`: the manager says it queued before its listeners
    # are in place, so `is_queued` is still False when it tells.
    if blocking is not None and blocking.queued_since is not None:
        return {
            "waiting_for": WAITING_FOR_BLOCKING,
            "needed_battery": None,
            "rooms": list(blocking.queued_rooms or []),
            "since": blocking.queued_since,
            "until": blocking.timeout_at,
        }
    return None
