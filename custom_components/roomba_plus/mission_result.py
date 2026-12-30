"""How a mission ended, as one event with a type (4.6.0, A5 and B3).

`roomba_plus_mission_completed` fires at every mission end with a
`result` field, and `event.<robot>_mission_completed` mirrors it with one
event type. An automation that wants "the run left rooms out" or "it got
stuck and gave up" has to read the payload and know the result values,
and the rooms a run skipped or never reached are in the stored record
but in no event at all (Thonno's skips, #178).

`roomba_plus_mission_result` carries the same mission with a type an
automation can pick in the editor, and the rooms:

- `completed`: done, every requested room cleaned as far as is known;
- `completed_with_skips`: done, but rooms were skipped by command or
  never reached;
- `cancelled`: stopped by someone, or a start that never happened
  (`blocked_timeout`);
- `stuck_abandoned`: stuck and not resumed;
- `error`: ended on an error.

Nothing that already exists changes: the mission-completed event and its
entity stay as they are (versionsplan: events only additive).

NOT REACHED is only claimed where the rooms the robot cleaned were
observed. A record whose rooms are still the request (`rooms_source`
`requested` or `awaiting_cloud`) says nothing about rooms not reached;
listing every requested room as missed would be a guess dressed as data.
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
    """The rooms the mission cleaned, None where nothing observed them.

    AN EMPTY LIST IS AN ANSWER only where the robot's own room events gave
    it: a Prime record carries `rooms_cleaned` once its timeline has a
    room, a Classic one says `cloud`. A mission stopped in its first room
    cleaned none and left all of them out.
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
    # PRIME (4.6.0): the regions of the start and the regions the
    # timeline cleaned, both as region ids; Classic keeps room names.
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
        # Why it ended before it was done, without an error: a cancel by
        # the robot's battery is not one by the user (review of 4.9.0b5,
        # C2). `low_battery` or None.
        "ended_by": record.ended_by,
    }


#: The result types that make a mission the robot's last error.
_ERROR_TYPES = frozenset({"error", "stuck_abandoned"})


def last_error(records: Iterable[MissionRecord] | None) -> tuple[Any, str | None] | None:
    """(error code, end time) of the newest mission that ended in error.

    The Prime source of `last_error_code` and `last_error_at` (4.6.0).
    Classic keeps both from its own mission end (callbacks.py), by the
    stored result; a Prime record has no `error` or `stuck` result, only
    `unknown` with the error the timeline raised, which `mission_outcome`
    already reads as an error. None when no mission ended that way.
    """
    for record in reversed(list(records or [])):
        outcome = mission_outcome(record)
        if outcome is not None and outcome["type"] in _ERROR_TYPES:
            return outcome["error_code"], record.ended_at
    return None


def note_last_error(data: RoombaData | None) -> None:
    """Set `last_error_code`/`last_error_at` from the stored missions.

    Leaves them as they are when no stored mission ended in error: the
    last error stays until there is a newer one, as on Classic.
    """
    if data is None or data.mission_store is None:
        return
    records = list(data.mission_store.records)
    found = last_error(records)
    if found is None:
        return
    data.last_error_code, data.last_error_at = found
    # THE ROOM, where the mission was sent to exactly one: then that is
    # where it failed. A mission sent to several says nothing about which.
    record = next(
        (r for r in reversed(records) if r.ended_at == found[1]), None
    )
    requested = list(record.requested_region_ids or []) if record is not None else []
    data.last_error_zone = (
        named_rooms(data, record, requested)[0] if len(requested) == 1 else None
    )


def named_rooms(data: RoombaData | None, record: MissionRecord | None, rooms: list[str]) -> list[str]:
    """Room names for the rooms of `record`, as Classic records carry them.

    A Prime record keeps region ids (4.6.0); they are named from the
    maps (`prime_names_for_history`), and an id without a name stays an id.
    Classic records are returned as they are.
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
    """The rooms `retry_missed_rooms` would clean, by name (Card I35).

    ONE ANSWER for the action, the last mission's sensor and the mission
    history, so that what is shown is what the action does.

    `[]` only where it is known that no room is missing: a mission sent to
    rooms that ran to its end, with the rooms observed. None where the
    robot does not say: a whole-home mission, rooms still waiting for the
    cloud, or a mission ended early whose last room counts as cleaned as
    far as it got.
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

    Listens to the mission-completed event both generations fire after
    the record is stored (callbacks.py, prime_mission_sync.py). A Prime
    sync that added more than one mission (the first one after setup
    adds the whole history) is a backfill, not a mission that just
    ended, and gets no result event.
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
