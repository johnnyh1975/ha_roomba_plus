"""What a mission was asked to clean, and by which command.

A Classic robot reports a start command (`lastCommand`) and the mission
it runs separately. Read here, at the mission's start: the rooms or zones
by name, the map they are on, and whether the whole home was meant. And
kept: the last start command, which a pause or a skip would replace, and
which command each start found.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import IN_MISSION_COMMANDS
from .mission_rules import mission_command, mission_command_regions, mission_scope
from .reported_state import loaded_data, merged_top_level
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
        last_cmd = merged_top_level(entry, reported, "lastCommand")
        held = data.mission_command
        # Not from a start at the robot's buttons (mission_command_regions).
        regions = [
            r for r in mission_command_regions(
                merged_top_level(entry, reported, "cleanMissionStatus"), last_cmd, held,
            )
            if isinstance(r, dict) and r.get("region_id")
        ]
        if regions and data.cloud_coordinator:
            # By the command's map and each region's type: ids repeat across maps, and
            # between rooms and zones.
            command = mission_command(last_cmd, held)
            pmap_id = command.get("pmap_id") if isinstance(command, dict) else None
            return region_names_for_command(
                data.cloud_coordinator, regions,
                str(pmap_id) if pmap_id else None,
            )
    return []  # NONE (600-series) or SMART without cloud


def requested_map(entry: RoombaConfigEntry, reported: dict[str, Any]) -> str | None:
    """The map the running mission's rooms were asked for on, or None."""
    last_cmd = merged_top_level(entry, reported, "lastCommand")
    held = entry.runtime_data.mission_command
    if not mission_command_regions(
        merged_top_level(entry, reported, "cleanMissionStatus"), last_cmd, held,
    ):
        return None
    command = mission_command(last_cmd, held)
    pmap_id = command.get("pmap_id") if isinstance(command, dict) else None
    return str(pmap_id) if pmap_id else None


def requested_scope(entry: RoombaConfigEntry, reported: dict[str, Any]) -> str:
    """`rooms` or `whole_home` for the mission starting now."""
    from .models import MapCapability

    data: RoombaData = entry.runtime_data
    return mission_scope(
        data.map_capability == MapCapability.SMART,
        merged_top_level(entry, reported, "cleanMissionStatus"),
        merged_top_level(entry, reported, "lastCommand"),
        data.mission_command,
    )


def _command_summary(command: Any) -> dict[str, Any]:
    """A command as evidence: what, who, when, how many regions."""
    command = command if isinstance(command, dict) else {}
    regions = command.get("regions")
    regions = regions if isinstance(regions, list) else []
    return {
        "command": command.get("command"),
        "initiator": command.get("initiator"),
        "time": command.get("time"),
        "regions": len(regions),
        "region_types": sorted({
            str(r.get("type")) for r in regions
            if isinstance(r, dict) and r.get("type")
        }),
    }


def note_start_command(
    entry: RoombaConfigEntry, reported: dict[str, Any], scope: str
) -> None:
    """Keep which command a starting mission found (RoombaData.mission_start_commands).

    `in_this_message` says whether the start message carried it.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    log = entry.runtime_data.mission_start_commands
    mission = merged_top_level(entry, reported, "cleanMissionStatus")
    command = merged_top_level(entry, reported, "lastCommand")
    started = mission.get("mssnStrtTm")
    sent = command.get("time")
    log.append({
        "at": dt_util.utcnow().isoformat(timespec="seconds"),
        "mission": {
            "initiator": mission.get("initiator"),
            "cycle": mission.get("cycle"),
            "phase": mission.get("phase"),
            "nMssn": mission.get("nMssn"),
        },
        "last_command": _command_summary(command),
        "in_this_message": "lastCommand" in reported,
        "command_age_sec": (
            int(started) - int(sent)
            if isinstance(started, (int, float)) and isinstance(sent, (int, float))
            and started and sent
            else None
        ),
        "scope": scope,
        "next_command": None,
    })


def cached_last_command(entry: RoombaConfigEntry) -> Any:
    """`lastCommand` from the robot's merged state, or None."""
    data = loaded_data(entry)
    roomba = data.roomba if data is not None else None
    master = getattr(roomba, "master_state", None)
    if not isinstance(master, dict):
        return None
    reported = (master.get("state") or {}).get("reported") or {}
    return reported.get("lastCommand") if isinstance(reported, dict) else None


def hold_command(entry: RoombaConfigEntry, command: Any) -> None:
    """Keep the last command that was not given inside a mission.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    data = loaded_data(entry)
    if (
        data is not None
        and isinstance(command, dict)
        and command
        and command.get("command") not in IN_MISSION_COMMANDS
    ):
        data.mission_command = dict(command)


def note_next_command(entry: RoombaConfigEntry, command: Any) -> None:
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
