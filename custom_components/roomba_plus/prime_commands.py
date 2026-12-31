"""Sending Prime commands so that a failure to send is visible.

Lives in its own module because both the vacuum entity and the Prime
buttons need it, and a late import from one into the other would be a
cycle-avoidance dodge where no cycle exists.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.vacuum import VacuumActivity
from homeassistant.exceptions import HomeAssistantError

from . import command_watch
from .const import DOMAIN, PHASE_TO_ACTIVITY


def paused_mission(entry: Any) -> dict[str, Any] | None:
    """The status of a Prime robot that stands in an open mission, else None. It needs `resume`: `start` ends the
    mission and begins another.

    By cycle and phase, not by the timeline, whose `pause` also follows a stop. One stopped from here has ended.
    """
    status = command_watch.mission_status(entry)
    if status is None or status.get("cycle") not in ("clean", "spot"):
        return None
    if entry.runtime_data.prime_stopped_mission == (status.get("nMssn"),):
        return None
    phase = status.get("phase")
    activity = PHASE_TO_ACTIVITY.get(phase) if isinstance(phase, str) else None
    at_rest = {VacuumActivity.PAUSED, VacuumActivity.IDLE, VacuumActivity.DOCKED}
    return status if activity in at_rest else None


def start_verb(entry: Any) -> str:
    """What a whole-home start sends to a Prime robot: `resume` for a
    paused mission, else `start`."""
    return "start" if paused_mission(entry) is None else "resume"


def note_verb(entry: Any, verb: str) -> None:
    """Remember the mission a delivered `stop` ends; any other command
    after it takes that back. By its number, so that a mission begun
    since, in the app for example, is resumed again."""
    status = command_watch.mission_status(entry) if verb == "stop" else None
    entry.runtime_data.prime_stopped_mission = (
        None if status is None else (status.get("nMssn"),)
    )


async def _send_confirmed(robot: Any, command: str) -> None:
    """Send, and raise when nobody confirmed it: otherwise it looks as if the robot ignored it.

    It may have arrived all the same, so it is not sent again.
    Why: docs/development/diagnostics.md#what-it-knows-from-before
    """
    raise_if_not_delivered(await robot.send_simple_command(command), command)


def raise_if_not_delivered(published: Any, command: str) -> None:
    """Refuse to pretend a Prime command was delivered when the broker did
    not acknowledge it: `published` is what `send_simple_command()` or
    `send_routine_command_via_cmd_topic()` returned."""
    if published is False:
        raise HomeAssistantError(
            f"Publication of the '{command}' command was not confirmed. "
            "Delivery is unknown; check the robot's state before retrying.", translation_domain=DOMAIN, translation_key="command_not_delivered", translation_placeholders={"command": str(command)}
        )
