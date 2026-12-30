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
    """The mission status of a Prime robot that stands still inside an open
    mission, or None (#379).

    A plain `start` ends such a mission and begins a new one; `resume`
    carries it on, which the iRobot app also sends to a robot charging
    mid-mission (tests/fixtures/recordings: prime_combo_ha_padwash_evac,
    prime_mini_ha_room_stopped_sent_home). Read from the robot's own
    cycle and phase, not from the timeline: its `pause` event also
    follows a stop, after which nothing is left to resume. A mission that
    was just stopped from here counts as ended before the robot says so.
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
    """Sends a command and refuses to pretend it worked.

    `send_simple_command()` returns whether the broker acknowledged the
    publish, and every call site in this integration threw that away. A
    command that never reached iRobot therefore looked exactly like a
    command the robot chose to ignore: the button press succeeded, the
    service returned, and nothing happened.

    A field report described it as "no reaction from the logo" for start,
    locate and dry pad alike -- three controls, one silent transport, and
    four days spent looking at the controls.

    False means publication was not confirmed. It can also mean a lost
    PUBACK after delivery, so it does not prove the robot never received
    the command and must not cause an automatic retry.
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
