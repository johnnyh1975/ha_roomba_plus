"""What a mission was asked to clean, read at its start from `lastCommand`: rooms, map, scope.

Keeps the last start command too, which a pause or a skip would replace.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .mission_status import MissionStatus
from .const import IN_MISSION_COMMANDS
from .mission_rules import mission_command, mission_command_regions, mission_scope
from .reported_state import loaded_data
from .robot_command import RobotCommand, tells_command
from .room_cleaning import region_names_for_command

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData


def requested_room_names(
    entry: RoombaConfigEntry,
    reported: dict[str, Any],
) -> list[str]:
    """The names of the rooms or zones the mission was started for."""
    from .models import MapCapability

    data: RoombaData = entry.runtime_data
    if data.room_seg_store:                      # EPHEMERAL
        # Without the hidden ones, which are areas put away as wrong, and each name
        # once: several areas can make one room.
        return list(dict.fromkeys(
            r.name for r in data.room_seg_store.rooms.values()
            if r.confirmed and not r.hidden
        ))
    if data.map_capability == MapCapability.SMART:
        last = RobotCommand.merged(entry, reported)
        held = data.mission_command
        # Not from a start at the robot's buttons (mission_command_regions).
        regions = [
            r for r in mission_command_regions(
                MissionStatus.merged(entry, reported), last, held,
            )
            if r.id
        ]
        if regions and data.cloud_coordinator:
            # By the command's map and each region's type: ids repeat across maps, and
            # between rooms and zones.
            return region_names_for_command(
                data.cloud_coordinator, regions, mission_command(last, held).map_id
            )
    return []  # NONE (600-series) or SMART without cloud


def requested_map(entry: RoombaConfigEntry, reported: dict[str, Any]) -> str | None:
    """The map the running mission's rooms were asked for on, or None."""
    last = RobotCommand.merged(entry, reported)
    held = entry.runtime_data.mission_command
    if not mission_command_regions(MissionStatus.merged(entry, reported), last, held):
        return None
    return mission_command(last, held).map_id


def requested_scope(entry: RoombaConfigEntry, reported: dict[str, Any]) -> str:
    """`rooms` or `whole_home` for the mission starting now."""
    from .models import MapCapability

    data: RoombaData = entry.runtime_data
    return mission_scope(
        data.map_capability == MapCapability.SMART,
        MissionStatus.merged(entry, reported),
        RobotCommand.merged(entry, reported),
        data.mission_command,
    )


def _command_summary(command: RobotCommand) -> dict[str, Any]:
    """A command as evidence: what, who, when, how many regions."""
    return {
        "command": command.command,
        "initiator": command.initiator,
        "time": command.time,
        "regions": len(command.regions),
        "region_types": sorted({r.type for r in command.regions if r.type}),
    }


def note_start_command(
    entry: RoombaConfigEntry, reported: dict[str, Any], scope: str
) -> None:
    """Keep which command a starting mission found (RoombaData.mission_start_commands).

    `in_this_message` says whether the start message carried it.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    log = entry.runtime_data.mission_start_commands
    mission = MissionStatus.merged(entry, reported)
    command = RobotCommand.merged(entry, reported)
    started = mission.started_ts
    log.append({
        "at": dt_util.utcnow().isoformat(timespec="seconds"),
        "mission": {
            "initiator": mission.initiator,
            "cycle": mission.cycle or None,
            "phase": mission.phase or None,
            "nMssn": mission.number,
        },
        "last_command": _command_summary(command),
        "in_this_message": tells_command(reported),
        "command_age_sec": (
            started - int(command.time) if started and command.time else None
        ),
        "scope": scope,
        "next_command": None,
    })


def cached_last_command(entry: RoombaConfigEntry) -> RobotCommand:
    """The last command in the robot's merged state."""
    data = loaded_data(entry)
    roomba = data.roomba if data is not None else None
    master = getattr(roomba, "master_state", None)
    if not isinstance(master, dict):
        return RobotCommand()
    reported = (master.get("state") or {}).get("reported") or {}
    return RobotCommand.of(reported)


def hold_command(entry: RoombaConfigEntry, command: RobotCommand) -> None:
    """Keep the last command that was not given inside a mission.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    data = loaded_data(entry)
    if data is not None and command.sent and command.command not in IN_MISSION_COMMANDS:
        data.mission_command = command


def note_next_command(entry: RoombaConfigEntry, command: RobotCommand) -> None:
    """The first command the robot reports after a mission's start, once."""
    data = loaded_data(entry)
    log = data.mission_start_commands if data is not None else None
    if not log:
        return
    last = log[-1]
    if last.get("next_command") is not None:
        return
    summary = _command_summary(command)
    if summary == last.get("last_command"):
        return
    started = dt_util.parse_datetime(str(last.get("at") or ""))
    summary["seconds_after_start"] = (
        int((dt_util.utcnow() - started).total_seconds()) if started else None
    )
    last["next_command"] = summary
