"""Rules about missions: which command a mission runs, what it covers, when
a room counts as cleaned, which faults stop a Prime start.

Split out of const.py (4.7-7), which keeps the constants these rules
read. Phase sets stay in const (4.7-4).
"""

from __future__ import annotations

from dataclasses import replace
import logging
from typing import Any, Final

from .mission_record import MissionRecord
from .const import (
    IN_MISSION_COMMANDS,
    MISSION_SCOPE_ROOMS,
    MISSION_SCOPE_WHOLE_HOME,
    PRIME_BLOCKING_FAULTS,
    ROBOT_SIDE_INITIATORS,
)


_LOGGER = logging.getLogger(__name__)


def classify_mission_result(record: dict[str, Any]) -> str:
    """Classify a raw /missionhistory record into a canonical result string.

    THE ONE RULE for the cloud's outcome of a Classic mission: the cloud
    coordinator, the mission archive and the mission store read it here.
    The archive had a copy of its own, and the two disagreed on a mission
    the cloud calls done and the user ended (#352).

    Uses the v2.0 classification scheme, which is more granular than the
    v1.9 MQTT-based scheme in callbacks.py:

      "completed"          — done="done"
      "cancelled_by_user"  — done_raw="usrEnd" (user pressed stop in the app)
      "cancelled"          — done="cncl" but not user-initiated
      "error_{code}"       — done="stuck" + pauseId>0, e.g. "error_17"
      "stuck"              — done="stuck" + pauseId=0 (no specific code)
      "unknown"            — unrecognised done value, logged for analysis

    Priority: done_raw wins over done for user-cancellation detection because
    the iRobot cloud normalises "usrEnd" → "cncl" in the done field, losing
    the user-intent signal. pauseId is the authoritative error code from the
    cloud — more reliable than cleanMissionStatus.error from MQTT, which
    sometimes never arrives on 900-series firmware.

    Args:
        record: A single raw record dict from /missionhistory.

    Returns:
        Canonical result string for use in sensors and REST API.
    """
    done: str = record.get("done", "") or ""
    done_raw: str = record.get("done_raw", "") or ""
    pause_id: int = int(record.get("pauseId", 0) or 0)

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

    # Known done values confirmed from field logs (June 2026, Roomba 980 v2.4.17):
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
        # Schedule error — robot failed to start at scheduled time.
        # pauseId 215 = schedule conflict, 216 = schedule internal error.
        if pause_id > 0:
            return f"error_{pause_id}"
        return "cancelled"

    if done == "inc":
        # Mission incomplete — robot aborted before finishing.
        # pauseId carries the error code when present (confirmed: pauseId=48
        # from CR3 debug, June 2026 — error during room navigation start).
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

    A stored record keeps the cloud's names (`chrgs`, `dirt`, `evacs`,
    MissionStore._merge_cloud_fields); the Prime sync writes `evacuations`.
    The last mission summary read names no record has (#350).
    """
    evacs = record.evac_count
    return {
        "recharges": record.recharge_count,
        "dirt_events": record.dirt,
        "evacuations": evacs if evacs is not None else record.evac_count,
    }


def mission_command(last_command: Any, held: Any = None) -> Any:
    """The command behind the running mission: `lastCommand`, or, when
    that is one given inside the mission (IN_MISSION_COMMANDS), the
    command before it, `held`. Without `held` (Home Assistant restarted
    since the start), `lastCommand` as it is.
    """
    command = last_command if isinstance(last_command, dict) else {}
    if command.get("command") in IN_MISSION_COMMANDS and isinstance(held, dict):
        return held
    return last_command


def mission_command_regions(
    mission: Any, last_command: Any, held: Any = None
) -> list[Any]:
    """The regions of the command behind the running mission, as far as
    `lastCommand` can say -- empty for a start from the robot's buttons.

    `lastCommand` IS THE ROBOT'S LAST COMMAND, NOT THE MISSION'S. A
    mission started with the robot's CLEAN button names no rooms, yet
    `lastCommand` can still hold the room or zone command that came
    before it, either because the robot reports the running mission
    before its new last command or because a button start is not a
    command at all. @Hardy-196's 44-minute run from the button was
    recorded as his zone "Couch", the zone command Roomba+ had sent
    earlier (4.3.4).

    The mission says who started it: `manual` and `dockBtn` are the
    robot's own buttons (Roomba+ reports `localApp` on the same
    firmware, the app `rmtApp`). Such a mission takes no regions from
    `lastCommand`. Every other start is read as before.

    A pause, resume or skip since the start is passed over for the
    command before it, `held` (mission_command, 4.3.5).
    """
    mission = mission if isinstance(mission, dict) else {}
    if mission.get("initiator") in ROBOT_SIDE_INITIATORS:
        return []
    command = mission_command(last_command, held)
    command = command if isinstance(command, dict) else {}
    regions = command.get("regions")
    return list(regions) if isinstance(regions, list) else []


def mission_scope(
    can_target_rooms: bool, mission: Any, last_command: Any, held: Any = None
) -> str:
    """`rooms` when the running mission was sent to rooms or zones,
    `whole_home` otherwise.

    A robot that cannot target rooms (900- and 600-series) always cleans
    the whole home. A Smart Map robot's mission is a room mission when its
    own `cmd` names regions, or `lastCommand` does and may belong to it
    (mission_command_regions).
    """
    if not can_target_rooms:
        return MISSION_SCOPE_WHOLE_HOME
    mission = mission if isinstance(mission, dict) else {}
    own = (mission.get("cmd") or {}) if isinstance(mission.get("cmd"), dict) else {}
    if own.get("regions") or mission_command_regions(mission, last_command, held):
        return MISSION_SCOPE_ROOMS
    return MISSION_SCOPE_WHOLE_HOME


def prime_blocking_faults(status: Any) -> dict[int, frozenset[str]]:
    """The start-blocking faults currently reported, with what each still allows.

    READS BOTH FIELDS. `error` carries a fault the robot hit; a readiness
    REFUSAL leaves `error` at 0 and puts its reasons in `cond_not_ready`
    instead. The four blocking codes can arrive either way, so checking
    one of the two would miss the case the check exists for.

    Returns an empty mapping when nothing blocks -- callers should treat
    that as "no opinion", not as "everything is possible", because this
    only knows about four codes out of a hundred and twelve.
    """
    if status is None:
        return {}
    codes: set[int] = set()
    error = getattr(status, "error", None)
    if isinstance(error, int) and error:
        codes.add(error)
    for reason in getattr(status, "cond_not_ready", None) or []:
        if isinstance(reason, int):
            codes.add(reason)
        elif isinstance(reason, str) and reason.isdigit():
            codes.add(int(reason))
    return {c: PRIME_BLOCKING_FAULTS[c] for c in codes if c in PRIME_BLOCKING_FAULTS}


#: What each operating mode needs of the robot, in the words of
#: PRIME_BLOCKING_FAULTS (4.4.2). 256 is the app's other mop bit.
_MODE_NEEDS: Final[dict[int, frozenset[str]]] = {
    2: frozenset({"vacuum"}),
    4: frozenset({"mop"}),
    256: frozenset({"mop"}),
    6: frozenset({"vacuum", "mop"}),
    32: frozenset({"vacuum", "mop"}),
    512: frozenset({"vacuum", "mop"}),
}


def prime_start_refusal(status: Any, modes: list[int | None]) -> list[int]:
    """The faults that rule out starting in `modes`, or [] (4.4.2).

    ONLY A START, AND ONLY WHAT THE FAULT ITSELF RULES OUT. The Prime
    app refuses a mission start while one of the four codes is active
    (`PadPlateMissionIntercept.blockFault`, 3.2.0). This is narrower:
    mopping with the plate missing (290) is refused, vacuuming with it
    missing is not. A mode of None -- a start that names none -- is
    refused only where nothing is possible (286, the robot off the
    floor).

    NEVER FOR THE DOCK. The app greys out every dock control during a
    task, so a drying cycle it started cannot be stopped; @chairstacker
    called that the big drawback of its UI, and nothing here copies it.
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


def error_is_stale(status: dict[str, object]) -> bool:
    """Whether `cleanMissionStatus.error` is left over from a mission
    that has ended: no cycle, and the robot at rest.

    The firmware does not reset the error when the robot docks after a
    failure. The error sensor and the vacuum's error attributes both use
    this, so they agree; the vacuum's attributes carried such an error
    while the sensor hid it (pointed out by @charchess)."""
    return status.get("cycle", "") == "none" and status.get("phase", "") in (
        "charge", "stop", "idle", ""
    )
