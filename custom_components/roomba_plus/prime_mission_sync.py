"""The mission history of a Prime robot, as records of the mission store.

A Prime robot sends no message with a finished mission; the cloud's history
is read and compared with what is stored. A value the history does not have
stays empty.

Why the rules are as they are: docs/development/missions.md#prime
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from homeassistant.helpers.dispatcher import async_dispatcher_send

from roombapy_prime.models.mission_history import parse_mission_history
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry, RoombaData

from .mission_record import MissionRecord
from .const import EVENT_MISSION_COMPLETED, RESULT_EVAC_ONLY, mission_store_changed_signal
from .mission_result import note_last_error
from . import correlation, mission_battery, mission_recorder
from .mission_timeline import ROOM, ZONE, TimelineEvent, read_timeline, reports, visits
from .room_times import region_visits, visit_learning
from .structural_failures import record_failure, record_success
from .robot_log import robot_logger
from .models import prime_names_here
from .prime_rest import prime_rest
from .reported_state import loaded_data

_LOGGER = logging.getLogger(__name__)

#: One lock per config entry around reading and storing: Home Assistant does
#: not keep two refreshes of a coordinator apart.
#: Why: docs/development/missions.md#the-history-is-compared-not-appended
_SYNC_LOCKS: dict[str, asyncio.Lock] = {}

#: The robot's `done_code` as a result of the mission store. The first two
#: groups are the ones the iRobot app makes in its history.
#: Why: docs/development/missions.md#the-result-comes-from-the-robots-code
_DONE_CODE_TO_RESULT: dict[str, str] = {
    # Ended by quiet hours or a time window counts as done.
    "ok": "completed",
    "busy": "completed",
    "dndEnd": "completed",
    "returnHomeEnd": "completed",
    "timeboxEnd": "completed",

    # Stopped for its battery is cancelled here, not an error.
    "cncl": "cancelled",
    "usrSlp": "cancelled",
    "plcDoc": "cancelled",
    "usrEnd": "cancelled",
    "usrSpt": "cancelled",
    "batcncl": "cancelled",

    # In neither group, but sent. Read as Classic reads the same words
    # (mission_rules.classify_mission_result); `inc` stopped short of its plan.
    "stuck": "stuck",
    "inc": "cancelled",
}


def _done_code_key(raw: Any) -> str:
    """The key of a done code in the table: as it is, else in any case."""
    value = str(raw or "")
    if value in _DONE_CODE_TO_RESULT:
        return value
    folded = {k.lower(): k for k in _DONE_CODE_TO_RESULT}
    return folded.get(value.lower(), value)


def _as_iso(value: Any) -> str | None:
    """A time as ISO text. The history has had datetimes, epoch seconds and ISO
    text, depending on the firmware.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    if isinstance(value, str):
        return value
    return None


def _first_error(events: tuple[TimelineEvent, ...]) -> int | None:
    """The first error of a mission: more robots stop at the first one than
    recover from it and fail at another.
    """
    return next((ev.error for ev in events if ev.error is not None), None)


def prime_entry_to_record(entry: Any) -> MissionRecord | None:
    """One entry of the Prime history as a record.

    None when it has no id or no end: without an id it would be stored again at
    every reading, without an end it would spoil the intervals.
    """
    events = read_timeline(getattr(entry, "timeline", None))
    mission_id = getattr(entry, "mission_id", None)
    ended_at = _as_iso(getattr(entry, "timestamp", None))
    if not ended_at:
        return None

    start_time = getattr(entry, "start_time", None)
    if mission_id:
        started_at = _as_iso(start_time)
    else:
        # A 416 can leave out missionId and still send the counter. The start
        # is part of the id because the counter can begin anew.
        raw = getattr(entry, "raw", None)
        number = raw.get("nMssn") if isinstance(raw, dict) else None
        if (
            isinstance(number, bool)
            or not isinstance(number, int)
            or number < 0
            or isinstance(start_time, bool)
        ):
            return None
        try:
            start_iso = _as_iso(start_time)
            if start_iso is None:
                return None
            start = datetime.fromisoformat(start_iso)
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            started_at = start.astimezone(timezone.utc).isoformat()
            start_epoch = int(start.timestamp())
        except (OSError, OverflowError, ValueError):
            return None
        # The id is part of an API path, so it holds the start as a number.
        mission_id = f"nmssn_{number}_{start_epoch}"

    record = MissionRecord(
        # With a prefix of its own, never the `m_<epoch>` of a Classic record.
        id=f"p_{mission_id}",
        ended_at=ended_at,
        result=_DONE_CODE_TO_RESULT.get(
            _done_code_key(getattr(entry, "done_code", None)), "unknown"
        ),
    )

    # Sensors that count by day use the start and leave out a record without
    # one. The end is wrong by the length of the mission at most.
    record.started_at = started_at or ended_at

    # Only what is there.
    # Why: docs/development/missions.md#none-means-unknown-never-zero
    for target, source in (
        ("duration_min", "duration_m"),
        ("area_sqft", "square_feet_covered"),
        ("dirt", "number_of_dirt_detects"),
        ("recharge_min", "minutes_charging"),
        ("error_code", "error_code"),
    ):
        value = getattr(entry, source, None)
        if target == "error_code" and value is None:
            # Often empty on a mission whose timeline has errors.
            # Why: docs/development/missions.md#the-result-comes-from-the-robots-code
            value = _first_error(events)
        if value is not None:
            record.take(target, value)

    # Only an explicit running time of 0 says that nothing was cleaned.
    # Why: docs/development/missions.md#emptying-the-bin-is-not-a-mission
    if getattr(entry, "minutes_running", None) == 0 and record.area_sqft:
        record.area_sqft = 0

    # Kept in the archive and out of the store (_async_sync_locked).
    cmd = getattr(entry, "command", None)
    if (getattr(cmd, "command", None) == "evac"
            and not (getattr(entry, "minutes_running", None) or 0) > 0):
        record.result = RESULT_EVAC_ONLY

    for target, source in (
        ("paused_min", "minutes_paused"),
        ("evacuations", "number_of_evacuations"),
        ("docked_at_start", "docked_at_start"),
        ("ended_on_dock", "ended_on_dock"),
        ("coverage_strategy", "coverage_strategy"),
    ):
        value = getattr(entry, source, None)
        if value is not None:
            record.take(target, value)

    command = getattr(entry, "command", None)
    # The command is a record of its own; its `initiator` is the word. The text
    # of the whole record would show the ids of the robot and the map.
    if isinstance(command, str):
        if command:
            record.initiator = command
    elif command is not None:
        initiator = getattr(command, "initiator", None)
        if initiator:
            record.initiator = str(initiator)
        # The rooms asked for, in the ids the timeline uses, to tell what the
        # mission left out.
        region_ids = [
            str(rid) for region in (getattr(command, "regions", None) or [])
            if (rid := getattr(region, "region_id", None)) not in (None, "")
        ]
        if region_ids:
            record.requested_region_ids = region_ids
            record.scope = "rooms"
            # To repeat it: a zone sent as a room cleans the room of its number.
            zones = [
                str(region.region_id) for region in command.regions
                if str(getattr(region, "region_type", "")).lower().endswith("zid")
            ]
            if zones:
                record.requested_zone_ids = zones
            map_id = getattr(command, "map_id", None)
            if map_id:
                record.requested_map_id = str(map_id)
        elif getattr(command, "command", None) == "start":
            record.scope = "whole_home"
        # Vacuum or mop, in the shape of a Classic record, so that
        # room_times.record_cleaning_mode() reads both.
        mode = getattr(getattr(command, "params", None), "operating_mode", None)
        if mode is None:
            mode = next((
                m for region in (getattr(command, "regions", None) or [])
                if (m := getattr(getattr(region, "params", None), "operating_mode", None)) is not None
            ), None)
        if isinstance(mode, int) and not isinstance(mode, bool):
            record.command = {"operatingMode": mode}

    # Why: docs/development/missions.md#the-rooms-of-a-prime-mission-come-from-its-timeline
    regions = region_visits(events, _epoch(getattr(entry, "timestamp", None)), ROOM, ZONE)
    if regions:
        # Skipped is not cleaned, whatever floor it had done before.
        skipped = _skipped_rooms(events)
        for rid in regions.keys() & skipped:
            regions[rid]["cleaned"] = False
        if skipped:
            record.skipped_rooms = skipped
        # Each region and whether its time counts, with why not. A few seconds
        # in a doorway would spoil the estimate (room_times.MIN_ROOM_SECONDS).
        learning = visit_learning(regions)
        record.room_learning = learning
        durations = {
            row["room_id"]: row["seconds"] for row in learning if row["accepted"]
        }
        if durations:
            record.room_durations_sec = durations
        record.rooms_cleaned = [rid for rid, v in regions.items() if v["cleaned"]]
        ended = {
            rid: _as_iso(v["ended_at"])
            for rid, v in regions.items()
            if v["cleaned"] and v["ended_at"] is not None
        }
        if ended:
            record.room_ended_at = ended

    # Each room or zone entered, in order, in the shape of the Classic
    # archive's `room_visits`. Ids only, no positions.
    path = [
        {"rid": visit.region_id, "ts": int(visit.start)}
        for visit in visits(events, None, ROOM, ZONE)
    ]
    if path:
        record.room_visits = path
    raw = getattr(entry, "raw", None)
    number = raw.get("nMssn") if isinstance(raw, dict) else None
    if isinstance(number, int) and not isinstance(number, bool):
        record.number = number

    return record


def _skipped_rooms(events: tuple[TimelineEvent, ...]) -> list[str]:
    """The rooms and zones the robot reports as skipped and never finished
    a pass in, in the order of the events."""
    regions = reports(events, ROOM, ZONE)
    done = {region.region_id for region in regions if region.pass_done}
    return [
        rid for rid in dict.fromkeys(r.region_id for r in regions if r.skipped)
        if rid not in done
    ]


def _epoch(value: Any) -> float | None:
    """A timestamp as Unix seconds, whatever shape it arrived in."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    return None


def _parsed(history: Any) -> list[Any]:
    """The history as typed entries. Entries that are typed already stay as they
    are: parsing them again gives nothing.
    """
    items = list(history or [])
    if items and not isinstance(items[0], dict):
        return items
    return list(parse_mission_history(history) or [])


async def async_sync_prime_missions(config_entry: RoombaConfigEntry) -> int:
    """Bring the mission store up to date from the Prime history. Returns how
    many missions were added.

    Why: docs/development/missions.md#the-history-is-compared-not-appended
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    store: MissionStore | None = data.mission_store
    if rest is None or store is None:
        return 0

    lock = _SYNC_LOCKS.setdefault(config_entry.entry_id, asyncio.Lock())
    async with lock:
        return await _async_sync_locked(config_entry, rest, store)


async def _async_sync_locked(
    config_entry: RoombaConfigEntry, rest: Any, store: MissionStore
) -> int:
    """Read, compare and store, holding the lock of the entry."""
    try:
        # The history comes as the cloud sent it; `_parsed` makes entries of it.
        # An entry that is not parsed has no id and would be dropped silently.
        raw_history = await rest.get_mission_history(rest.blid)
        mission_recorder.note(
            config_entry.runtime_data.hass_ref,
            config_entry.entry_id, "history", raw_history,
        )
        history = _parsed(raw_history)
        # Without this, two timeouts would report a working import as broken.
        record_success("mission history import")
    except Exception:  # noqa: BLE001
        # Counted, so that a call that fails every time is reported.
        record_failure("mission history import", "reading the history")
        _LOGGER.debug("roomba_plus: could not read mission history", exc_info=True)
        return 0

    # Every stored id, not those of some days: query() leaves out records
    # without a start, and those would count as new each time.
    known = {rec.id for rec in store.records}
    #: Every record the history gave, for the archive.
    read: list[MissionRecord] = []
    added = 0
    backfilled = 0
    #: Missions stored before as "completed" that only emptied the bin.
    dropped = 0
    newest: MissionRecord | None = None
    paired = False
    # Oldest first, so the store gets them in the order they happened.
    for entry in sorted(
        history or [],
        key=lambda e: _as_iso(getattr(e, "timestamp", None)) or "",
    ):
        record = prime_entry_to_record(entry)
        if record is None:
            continue
        read.append(record)
        if record.result == RESULT_EVAC_ONLY:
            # In the archive (`read`), not among the missions. An earlier version
            # may have stored it as "completed".
            if store.drop_evac_only(record):
                backfilled += 1
                dropped += 1
            continue
        if record.id in known:
            # What an earlier version stored without its rooms, its command or
            # a known result gets it now, from the same entry read again.
            if store.add_missing_room_data(record):
                backfilled += 1
            if store.add_missing_command_data(record):
                backfilled += 1
            if store.refile_unknown_result(record):
                backfilled += 1
            continue
        known.add(record.id)
        # The battery figures the coordinator kept, if it saw the mission.
        mission_battery.take_prime(config_entry.runtime_data, record)
        # Only what was stored counts: a duplicate must not announce a
        # finished cleaning.
        if await store.async_append(record):
            added += 1
            newest = record
            # Its dirt with what the outside sensors said at its start.
            paired = correlation.pair_with_record(config_entry, record) or paired

    # Saved once, after the loop: async_append() changes only the memory, and
    # the first reading can bring a hundred missions.
    if backfilled and not added:
        # Rooms only: nothing for the statistics, just the store to keep.
        try:
            await store.async_save(_hass_of(config_entry), config_entry.entry_id)
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not persist room data for %d record(s)",
                backfilled, exc_info=True,
            )
    if backfilled:
        _LOGGER.info(
            "roomba_plus: added room data to %d stored mission record(s)",
            backfilled,
        )
    # The archive keeps what the store drops.
    data = loaded_data(config_entry)
    archive = data.prime_mission_archive if data is not None else None
    if archive is not None and read:
        try:
            if archive.add(read):
                await archive.async_save(_hass_of(config_entry), config_entry.entry_id)
        except Exception:  # noqa: BLE001 -- history, not a reason to stop the sync
            _LOGGER.debug("roomba_plus: could not update the mission archive", exc_info=True)
    if added:
        # Before the entities read again below.
        with contextlib.suppress(Exception):
            note_last_error(loaded_data(config_entry))
    if added or backfilled:
        # Every entity reads its stores again on this signal (entity.py). Filling
        # in an old record comes without a status change that would do it.
        data = loaded_data(config_entry)
        _blid = data.blid if data is not None else None
        if _blid:
            async_dispatcher_send(
                _hass_of(config_entry), mission_store_changed_signal(_blid)
            )

    if added or dropped:
        # Here as well as at setup: at the first setup the store is still empty
        # then. Bound to the entry, so an unload waits for it. Repeating it is
        # harmless, the same hours are written again.
        backfill = None
        try:
            hass = _hass_of(config_entry)
            backfill = store.async_backfill_statistics(
                hass, config_entry.entry_id, config_entry.title or "Roomba"
            )
            config_entry.async_create_task(
                hass,
                backfill,
                name="roomba_plus_prime_statistics_backfill_after_sync",
            )
        except Exception:  # noqa: BLE001
            # Closed, or it would end as "coroutine was never awaited".
            if backfill is not None:
                backfill.close()
            _LOGGER.debug(
                "roomba_plus: statistics backfill after sync failed", exc_info=True
            )

        try:
            await store.async_save(_hass_of(config_entry), config_entry.entry_id)
        except Exception:  # noqa: BLE001
            robot_logger(_LOGGER, config_entry).warning(
                "roomba_plus: could not persist %d new mission record(s); they "
                "will be re-read from the cloud next time",
                added, exc_info=True,
            )

    if added:
        _LOGGER.debug("roomba_plus: added %d mission record(s) from Prime history", added)
        await _async_update_profile(config_entry, store, save=paired)

        # The mission sensors read the store again on this event, as on Classic.
        _hass_of(config_entry).bus.async_fire(
            EVENT_MISSION_COMPLETED,
            _mission_completed_payload(config_entry, store, newest, added),
        )
    return added


def _mission_completed_payload(
    config_entry: RoombaConfigEntry,
    store: MissionStore,
    newest: MissionRecord | None,
    added: int,
) -> dict[str, Any]:
    """What `roomba_plus_mission_completed` says, with the fields of Classic;
    what the Prime history does not tell is None.

    Why: docs/development/missions.md#one-event-for-new-missions-not-for-old-ones
    """
    record = newest if newest is not None else MissionRecord(id="")
    explanation: dict[str, Any] = {}
    if record.id:
        try:
            explanation = store.explain_mission(record.id) or {}
        except Exception:  # noqa: BLE001 -- the event matters more
            _LOGGER.debug("roomba_plus: explain_mission failed", exc_info=True)
    rooms = record.rooms_cleaned
    if rooms is None:
        rooms = list(record.room_durations_sec or {})
    return {
        "entry_id": config_entry.entry_id,
        "name": config_entry.title,
        "rooms_cleaned": len(rooms),
        "area_sqft": record.area_sqft,
        # Prime's history carries no stuck count.
        "stuck_count": None,
        "result": record.result,
        # Classic says `low_battery` here; Prime's history does not tell.
        "ended_by": None,
        "is_anomalous": bool(explanation.get("is_anomalous", False)),
        "anomaly_reason": explanation.get("anomaly_reason"),
        "recommended_action": explanation.get("recommended_action"),
        "robot_lifted": bool(explanation.get("robot_lifted", False)),
        "mission_id": record.id or None,
        "missions_added": added,
    }


def _hass_of(config_entry: RoombaConfigEntry) -> Any:
    """Home Assistant, from the runtime data; a config entry does not have it.

    None when it is not there: the records then stay in memory for the next
    attempt.
    """
    runtime = loaded_data(config_entry)
    return runtime.hass_ref if runtime is not None else None


async def _async_update_profile(
    config_entry: RoombaConfigEntry, store: MissionStore, *, save: bool = False,
) -> None:
    """Work out the usual figures of the last 30 days again, after new missions.

    They stay empty below five missions: with two, any variation would look
    unusual. `save` when a correlation sample was added, to be kept even if the
    figures did not move.
    """
    profile = config_entry.runtime_data.robot_profile_store
    if profile is None:
        return
    try:
        if profile.update_mission_stats(store.query(days=30)) or save:
            await profile.async_save(
                _hass_of(config_entry),
                config_entry.entry_id,
            )
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: profile statistics update failed", exc_info=True)


def prime_mission_plan(
    data: RoombaData, region_ids: list[str], map_id: str | None = None
) -> tuple[list[str], float | None, list[float | None]]:
    """A Prime mission's plan from its region ids: (names, total, per room).

    Names, because the current room is matched against the plan by name; a
    region without one keeps its id. `map_id` is the map they are on, else the
    robot's. The total only when every room has a time: a partial sum would read
    as the whole mission.
    """
    known_names = prime_names_here(data, map_id)
    ids = [str(r) for r in region_ids]
    names = [str(known_names.get(r) or r) for r in ids]
    per_room = estimate_room_seconds(data.mission_store, ids)
    known = [s for s in per_room if s is not None]
    total = sum(known) if ids and len(known) == len(ids) else None
    return names, total, per_room


def estimate_room_seconds(
    store: MissionStore | None, room_ids: list[str], *, max_missions: int = 10
) -> list[float | None]:
    """Expected seconds per room, from the last missions that cleaned it; None for
    a room without any.

    The median, so one mission stuck in a doorway does not move it; over
    `max_missions`, so it follows a room whose furniture moved. One mission is
    enough for a first estimate.
    """
    if store is None or not room_ids:
        return [None] * len(room_ids)

    try:
        records = store.query(days=3650)
        record_success("room time estimates")
    except Exception:  # noqa: BLE001
        # Counted, so that a call that fails every time is reported.
        record_failure("room time estimates", "reading estimates")
        _LOGGER.debug("roomba_plus: could not read mission history", exc_info=True)
        return [None] * len(room_ids)

    samples: dict[str, list[float]] = {}
    # Newest first: the last missions with this room, not the last of all.
    for record in reversed(records or []):
        for region_id, seconds in (record.room_durations_sec or {}).items():
            bucket = samples.setdefault(str(region_id), [])
            if len(bucket) < max_missions:
                bucket.append(float(seconds))

    estimates: list[float | None] = []
    for room_id in room_ids:
        values = sorted(samples.get(str(room_id), []))
        if not values:
            estimates.append(None)
            continue
        middle = len(values) // 2
        estimates.append(
            values[middle]
            if len(values) % 2
            else (values[middle - 1] + values[middle]) / 2
        )
    return estimates
