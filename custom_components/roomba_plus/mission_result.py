"""How a mission ended, as the event `roomba_plus_mission_result`, with a type
an automation can choose and the rooms left out.

- `completed`: every requested room cleaned, as far as is known
- `completed_with_skips`: done, but rooms were skipped or not reached
- `cancelled`: stopped by someone, or never started (`blocked_timeout`)
- `stuck_abandoned`: stuck and not resumed
- `error`: ended on an error

Why: docs/development/missions.md#a-room-is-only-called-missed-when-the-rooms-were-observed
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from homeassistant.core import Event, HomeAssistant, callback

from .mission_record import FINISHED_RESULTS, MissionRecord
from .const import (
    EVENT_MISSION_COMPLETED,
    EVENT_MISSION_RESULT,
    ROOMS_AWAITING_CLOUD,
    ROOMS_FROM_CLOUD,
    ROOMS_REQUESTED,
)
from .models import RoombaConfigEntry, prime_names_for_history
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

RESULT_TYPES: tuple[str, ...] = (
    "completed",
    "completed_with_skips",
    "cancelled",
    "stuck_abandoned",
    "error",
)

_GUESSED_ROOMS = frozenset({ROOMS_REQUESTED, ROOMS_AWAITING_CLOUD})


def _cleaned_rooms(record: MissionRecord) -> set[str] | None:
    """The rooms the mission cleaned, None where nothing observed them. An empty
    list is an answer only from the robot's own room events.
    """
    if record.rooms_source in _GUESSED_ROOMS:
        return None
    cleaned = record.last_cleaned_rooms or record.rooms_cleaned or []
    from_events = (
        isinstance(record.rooms_cleaned, list)
        or record.rooms_source == ROOMS_FROM_CLOUD
    )
    return {str(r) for r in cleaned} if cleaned or from_events else None


def mission_outcome(record: MissionRecord | None) -> dict[str, Any] | None:
    """The result type of a stored mission and the rooms it left out.

    None for a mission whose result is not settled (`in_progress`), or
    is `unknown` without an error code: no type would be honest there.
    """
    if record is None:
        return None
    result = record.result
    skipped = [str(r) for r in record.skipped_rooms or []]
    # Prime: both as region ids; Classic keeps names.
    requested = [
        str(r) for r in (record.zones or record.requested_region_ids or [])
    ]
    cleaned = _cleaned_rooms(record)
    missed: list[str] = []
    if cleaned is not None and record.scope == "rooms":
        missed = [r for r in requested if r not in cleaned and r not in skipped]

    if result == "error" or (result == "unknown" and record.error_code):
        kind = "error"
    elif result in ("stuck", "stuck_and_abandoned"):
        kind = "stuck_abandoned"
    elif result in ("cancelled", "blocked_timeout"):
        kind = "cancelled"
    elif result in FINISHED_RESULTS:
        kind = "completed_with_skips" if skipped or missed else "completed"
    else:
        return None
    return {
        "type": kind,
        "result": result,
        "skipped_rooms": skipped,
        "missed_rooms": missed,
        "requested_rooms": requested,
        "error_code": record.error_code,
        # `low_battery` or None: not cancelled by the user.
        "ended_by": record.ended_by,
    }


#: The result types that make a mission the robot's last error.
_ERROR_TYPES = frozenset({"error", "stuck_abandoned"})


def last_error(records: Iterable[MissionRecord] | None) -> tuple[Any, str | None] | None:
    """(error code, end time) of the newest mission that ended in error, or None.

    For Prime; Classic keeps both from its own mission end.
    """
    for record in reversed(list(records or [])):
        outcome = mission_outcome(record)
        if outcome is not None and outcome["type"] in _ERROR_TYPES:
            return outcome["error_code"], record.ended_at
    return None


def note_last_error(data: RoombaData | None) -> None:
    """Set `last_error_code` and `last_error_at` from the stored missions; the last
    error stays until there is a newer one.
    """
    if data is None or data.mission_store is None:
        return
    records = list(data.mission_store.records)
    found = last_error(records)
    if found is None:
        return
    data.last_error_code, data.last_error_at = found
    # The room only for a mission sent to exactly one: else nobody knows which.
    record = next(
        (r for r in reversed(records) if r.ended_at == found[1]), None
    )
    requested = list(record.requested_region_ids or []) if record is not None else []
    data.last_error_zone = (
        named_rooms(data, record, requested)[0] if len(requested) == 1 else None
    )


def named_rooms(data: RoombaData | None, record: MissionRecord | None, rooms: list[str]) -> list[str]:
    """Names for the rooms of a Prime record, which keeps region ids; an id
    without a name stays an id. Classic records have names already.
    """
    if record is None or record.zones or not (
        # A whole-home mission asked for no room and can still skip one.
        record.requested_region_ids or isinstance(record.rooms_cleaned, list)
    ):
        return list(rooms)
    names = prime_names_for_history(data, record.requested_map_id)
    return [names.get(str(r)) or str(r) for r in rooms]


def rooms_to_retry(record: MissionRecord | None) -> list[str]:
    """Rooms a mission skipped or did not reach, in the order requested."""
    outcome = mission_outcome(record)
    if outcome is None:
        return []
    wanted = set(outcome["skipped_rooms"]) | set(outcome["missed_rooms"])
    ordered = [r for r in outcome["requested_rooms"] if r in wanted]
    ordered += [r for r in outcome["skipped_rooms"] if r not in ordered]
    return ordered


def rooms_left_out(data: RoombaData | None, record: MissionRecord | None) -> list[str] | None:
    """The rooms `retry_missed_rooms` would clean, by name: one answer for the
    action, the sensor and the history.

    [] only when no room is missing for certain. None for a whole-home mission,
    while rooms wait for the cloud, and for a mission that ended early.
    """
    rooms = named_rooms(data, record, rooms_to_retry(record))
    if rooms or record is None:
        return rooms or None
    outcome = mission_outcome(record)
    all_done = (
        outcome is not None
        and outcome["type"] == "completed"
        and record.scope == "rooms"
        and bool(outcome["requested_rooms"])
        and _cleaned_rooms(record) is not None
    )
    return [] if all_done else None


@callback
def async_setup_mission_result(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """Fire `roomba_plus_mission_result` after this robot's mission ends.

    Not when a Prime sync adds several missions: that is the history, not a
    mission that just ended.
    """

    @callback
    def _on_completed(event: Event[Any]) -> None:
        data = dict(event.data or {})
        if data.get("entry_id") != entry.entry_id:
            return
        if (data.get("missions_added") or 1) != 1:
            return
        loaded = loaded_data(entry)
        store: MissionStore | None = loaded.mission_store if loaded is not None else None
        mission_id = data.get("mission_id")
        record = store.find_by_id(mission_id) if store is not None and mission_id else None
        outcome = mission_outcome(record)
        if outcome is None:
            return
        runtime = loaded_data(entry)
        for key in ("skipped_rooms", "missed_rooms", "requested_rooms"):
            outcome[key] = named_rooms(runtime, record, outcome[key])
        hass.bus.async_fire(EVENT_MISSION_RESULT, {
            "entry_id": entry.entry_id,
            "name": getattr(entry, "title", None),
            "mission_id": mission_id,
            **outcome,
        })

    entry.async_on_unload(hass.bus.async_listen(EVENT_MISSION_COMPLETED, _on_completed))
