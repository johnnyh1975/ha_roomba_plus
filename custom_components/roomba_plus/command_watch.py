"""Whether the robot did what it was told, and whether its state still follows it.

Why: docs/development/actions.md#a-command-taken-is-not-a-command-done
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .mission_status import MissionStatus, prime_shadow, tells_mission
from .const import EVENT_COMMAND_NOT_DELIVERED, EVENT_STATE_FROZEN
from .reported_state import loaded_data, roomba_reported_state
from .robot_command import RobotCommand

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData

_LOGGER = logging.getLogger(__name__)

def _is_prime(data: RoombaData) -> bool:
    from .models import ConnectionType  # noqa: PLC0415

    return data.connection_type is ConnectionType.CLOUD_ONLY


def topic_prefix_changed(entry: RoombaConfigEntry) -> bool:
    """Whether the robot has moved to another part of iRobot's cloud."""
    data = loaded_data(entry)
    robot = data.prime_robot if data is not None else None
    return robot is not None and robot.topic_prefix_changed is True


def mission_status(entry: RoombaConfigEntry) -> MissionStatus | None:
    """What either kind of robot does now. None when nothing can be
    read: then nothing may be said about a mission.
    """
    data = loaded_data(entry)
    if data is None:
        return None
    if data.roomba is not None:
        return MissionStatus.of(roomba_reported_state(data.roomba))
    if _is_prime(data):
        # Commands go nowhere now, and the entry reloads.
        if topic_prefix_changed(entry):
            return None
        shadow = prime_shadow(data)
        return MissionStatus.of(shadow) if tells_mission(shadow) else None
    return None


async def async_know_state(entry: RoombaConfigEntry | None) -> None:
    """Before a decision by what the robot does: connect to one that sleeps in its dock.

    Why: docs/development/classic-robots.md#a-robot-sleeps-only-without-a-connection
    """
    data = loaded_data(entry) if entry is not None else None
    if data is not None and data.dock_sleep is not None:
        await data.dock_sleep.async_know_state()


#: Commands that call off a start given before them.
HALTS = frozenset({"stop", "pause", "dock", "off", "sleep"})


def note_halt(entry: RoombaConfigEntry, command: str) -> None:
    """Count a stop that Roomba+ sends, so that a start before it is not sent again."""
    data = loaded_data(entry)
    if data is not None and command in HALTS:
        data.halts += 1


def last_command(entry: RoombaConfigEntry) -> RobotCommand:
    """What a Classic robot says it was told last, by anyone; empty on Prime."""
    data = loaded_data(entry)
    return RobotCommand.of(roomba_reported_state(data.roomba) if data is not None else None)


def halted_since(entry: RoombaConfigEntry, before: RobotCommand) -> bool:
    """Whether the robot took a stop since `before`, also one from the app or its buttons."""
    now = last_command(entry)
    return now.command in HALTS and now.sent != before.sent


def fire_not_delivered(
    hass: Any, entry: Any, what: str, status: MissionStatus | None,
    *, waited_sec: float, resent: bool,
) -> None:
    """The bus event for a command the robot took and did not act on."""
    status = status or MissionStatus()
    hass.bus.async_fire(EVENT_COMMAND_NOT_DELIVERED, {
        "entry_id": entry.entry_id,
        "name": getattr(entry, "title", None),
        "command": what,
        "phase": status.phase or None,
        "not_ready": status.not_ready,
        "error": status.error,
        "waited_sec": round(waited_sec),
        "resent": resent,
    })


#: How far the battery climbs in `run`, and for how long, before the state is frozen.
#: One point up is normal.
#: Why: docs/development/actions.md#a-robot-that-cleans-does-not-charge
FROZEN_BATTERY_RISE = 3
FROZEN_MIN_SECONDS = 600.0


@dataclass
class FrozenStateDetector:
    """Watches one robot's phase and battery for `run` while charging."""

    run_since: float | None = None
    #: The level when `run` began. It is the last report from the dock, up
    #: to a quarter of an hour old, and the robot charged on after it, so
    #: the first report out cleaning can be higher.
    level_at_start: int | None = None
    lowest_battery: int | None = None
    reported: bool = False

    def feed(self, phase: Any, battery: Any, now: float | None = None) -> dict[str, Any] | None:
        """Take one observation; the details once, when it turns frozen."""
        now = time.time() if now is None else now
        if phase != "run":
            self.run_since = None
            self.level_at_start = None
            self.lowest_battery = None
            self.reported = False
            return None
        if self.run_since is None:
            self.run_since = now
        if not isinstance(battery, int) or isinstance(battery, bool):
            return None
        if self.level_at_start is None:
            self.level_at_start = battery
        if self.lowest_battery is None and battery == self.level_at_start:
            return None
        if self.lowest_battery is None or battery < self.lowest_battery:
            self.lowest_battery = battery
        if (
            not self.reported
            and battery - self.lowest_battery >= FROZEN_BATTERY_RISE
            and now - self.run_since >= FROZEN_MIN_SECONDS
        ):
            self.reported = True
            return {
                "minutes_in_run": round((now - self.run_since) / 60),
                "battery_from": self.lowest_battery,
                "battery_to": battery,
            }
        return None


def note_state(hass: Any, entry: RoombaConfigEntry, status: MissionStatus) -> None:
    """Feed one status to the robot's frozen-state detector; report once."""
    data = loaded_data(entry)
    detector = data.frozen_state if data is not None else None
    if detector is None:
        return
    found = detector.feed(status.phase, status.battery)
    if found is None:
        return
    _LOGGER.warning(
        "%s: the robot's state has said 'running' for %d minutes while its "
        "battery charged from %s %% to %s %%. A robot cannot do both: the "
        "state has stopped following the robot, and commands are likely to "
        "be ignored until it is restarted (power off and on).",
        entry.title,
        found["minutes_in_run"], found["battery_from"], found["battery_to"],
    )
    hass.bus.async_fire(EVENT_STATE_FROZEN, {
        "entry_id": entry.entry_id,
        "name": entry.title,
        "phase": status.phase or None,
        "error": status.error,
        **found,
    })


def frozen(entry: RoombaConfigEntry) -> bool:
    """Whether the robot's state is frozen right now (no resend into it)."""
    data = loaded_data(entry)
    detector = data.frozen_state if data is not None else None
    return bool(detector.reported if detector is not None else False)


def make_classic_state_callback(hass: Any, entry: Any) -> Any:
    """The Classic feed: every local message, read against the full state."""

    def _on_message(_json_data: dict[str, Any]) -> None:
        status = mission_status(entry)
        if status is None:
            return
        # roombapy 2 calls back on the event loop.
        note_state(hass, entry, status)

    return _on_message


def note_prime_shadows(hass: Any, entry: Any, shadows: dict[str, Any]) -> None:
    """The Prime feed: one shadow update, before it reaches the coordinator."""
    current = shadows.get("ro-currentstate") if isinstance(shadows, dict) else None
    if not isinstance(current, dict):
        return
    note_state(hass, entry, MissionStatus.of(current))


async def sleep(seconds: float) -> None:
    """`asyncio.sleep`, one place for tests to replace."""
    await asyncio.sleep(seconds)
