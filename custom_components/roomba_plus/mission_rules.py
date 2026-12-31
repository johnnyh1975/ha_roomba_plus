"""Rules about missions: which command a mission runs, what it covers, when a
room counts as cleaned, which faults stop a Prime start.
"""

from __future__ import annotations

from dataclasses import replace
import logging
from typing import TYPE_CHECKING, Any, Final

from .mission_status import MissionStatus
from .mission_record import MissionRecord
from .const import (
    IN_MISSION_COMMANDS,
    MISSION_SCOPE_ROOMS,
    MISSION_SCOPE_WHOLE_HOME,
    PRIME_BLOCKING_FAULTS,
    ROBOT_SIDE_INITIATORS,
)
from .robot_command import Region, RobotCommand


if TYPE_CHECKING:
    from roombapy_prime.models.shadow_state import CleanMissionStatus

_LOGGER = logging.getLogger(__name__)


def classify_mission_result(record: dict[str, Any]) -> str:
    """The result of a mission in the cloud's Classic history, for everyone who reads it.

    `done_raw` first: the cloud makes `cncl` of `usrEnd` in `done`, and who ended it is lost. `pauseId` is the
    error code.
    """
    done: str = record.get("done", "") or ""
    done_raw: str = record.get("done_raw", "") or ""
    try:
        pause_id = int(record.get("pauseId", 0) or 0)
    except (OverflowError, TypeError, ValueError):
        pause_id = 0

    if done == "done":
        return "completed"

    if done_raw == "usrEnd":
        return "cancelled_by_user"

    if done in ("cncl",):
        return "cancelled"

    if done == "stuck":
        if pause_id > 0:
            return f"error_{pause_id}"
        return "stuck"

    if done == "ok":
        # Cloud normalisation of a successful mission (alternate to "done")
        return "completed"

    if done == "full":
        # Robot stopped because the bin is full
        return "cancelled"

    if done == "bat":
        # Robot stopped due to battery depletion (failed to reach dock)
        return "error_battery"

    if done == "schErr":
        # The scheduled start failed; 215 is a conflict, 216 an internal error.
        if pause_id > 0:
            return f"error_{pause_id}"
        return "cancelled"

    if done == "inc":
        # Gave up before it was done; `pauseId` has the error where there is one.
        if pause_id > 0:
            return f"error_{pause_id}"
        return "cancelled"

    if done:
        _LOGGER.debug(
            "classify_mission_result: unknown done=%r done_raw=%r pauseId=%d — "
            "logging for further analysis",
            done, done_raw, pause_id,
        )
    return "unknown"


#: The mission store's results in the words of classify_mission_result().
_CLOUD_WORDS: Final[dict[str, str]] = {
    "stuck_and_resumed": "completed",
    "stuck_and_abandoned": "stuck",
}


def in_cloud_words(record: MissionRecord) -> MissionRecord:
    """A stored mission with its result as the cloud's history says it, for
    the figures both are worked out for."""
    result = record.result or "unknown"
    if result == "error" and record.error_code:
        result = f"error_{record.error_code}"
    return replace(record, result=_CLOUD_WORDS.get(result, result))


def mission_counts(record: MissionRecord) -> dict[str, Any]:
    """How often a stored mission recharged, found dirt and emptied its
    bin, by the names Home Assistant shows. None where nothing is known; a
    0 stays a 0.
    """
    return {
        "recharges": record.recharge_count,
        "dirt_events": record.dirt,
        "evacuations": record.evac_count,
    }


def mission_command(last: RobotCommand, held: RobotCommand | None) -> RobotCommand:
    """The command behind the running mission: the last one, or `held` when that was
    given inside the mission.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    return held if last.command in IN_MISSION_COMMANDS and held is not None else last


def mission_command_regions(
    mission: MissionStatus, last: RobotCommand, held: RobotCommand | None
) -> tuple[Region, ...]:
    """The regions of the command behind the running mission; empty for a start
    from the robot's buttons.

    Why: docs/development/missions.md#the-last-command-may-not-be-the-missions
    """
    if mission.initiator in ROBOT_SIDE_INITIATORS:
        return ()
    return mission_command(last, held).regions


def mission_scope(
    can_target_rooms: bool, mission: MissionStatus, last: RobotCommand, held: RobotCommand | None
) -> str:
    """`rooms` when the mission was sent to rooms or zones, else `whole_home`; a
    robot that cannot target rooms always cleans the whole home.
    """
    if not can_target_rooms:
        return MISSION_SCOPE_WHOLE_HOME
    if mission.regions or mission_command_regions(mission, last, held):
        return MISSION_SCOPE_ROOMS
    return MISSION_SCOPE_WHOLE_HOME


def prime_blocking_faults(status: CleanMissionStatus | None) -> dict[int, frozenset[str]]:
    """The faults reported now that block a start, with what each still allows.

    They come as `error` or in `cond_not_ready`, so both are read. Empty means
    that nothing is known to block, not that everything is possible.
    """
    if status is None:
        return {}
    codes: set[int] = set()
    error = status.error
    if isinstance(error, int) and error:
        codes.add(error)
    for reason in status.cond_not_ready or []:
        if isinstance(reason, int):
            codes.add(reason)
        elif isinstance(reason, str) and reason.isdigit():
            codes.add(int(reason))
    return {c: PRIME_BLOCKING_FAULTS[c] for c in codes if c in PRIME_BLOCKING_FAULTS}


#: What each operating mode needs, in the words of PRIME_BLOCKING_FAULTS; 256
#: is the app's other mop bit.
_MODE_NEEDS: Final[dict[int, frozenset[str]]] = {
    2: frozenset({"vacuum"}),
    4: frozenset({"mop"}),
    256: frozenset({"mop"}),
    6: frozenset({"vacuum", "mop"}),
    32: frozenset({"vacuum", "mop"}),
    512: frozenset({"vacuum", "mop"}),
}


def prime_start_refusal(status: CleanMissionStatus | None, modes: list[int | None]) -> list[int]:
    """The faults that rule out starting in `modes`, or [].

    Only what the fault itself rules out: without the pad plate (290) mopping is
    refused, vacuuming is not. Never for the dock's functions, which work during
    a fault.
    """
    blocking = prime_blocking_faults(status)
    if not blocking:
        return []
    allowed = frozenset.intersection(*blocking.values())
    for mode in modes or [None]:
        need = _MODE_NEEDS.get(mode, frozenset()) if mode is not None else frozenset()
        if (need and not need <= allowed) or (not need and not allowed):
            return sorted(blocking)
    return []
