"""Prime mission history, in the shape MissionStore already holds.

WHY THIS EXISTS.

MissionStore is the basis for mission statistics, anomaly detection
(dirt spikes, excessive recharging), rolling means and standard
deviations, and cleaning-interval tracking. Around 30 sensor lookups
read from it. For Prime robots it has been empty since v4.0.0a0 --
`_async_setup_entry_prime` never created a single store -- while the
data itself was available over REST the whole time.

So this file does not compute anything. It translates
`get_mission_history()` entries into the record shape Classic writes
from MQTT, and every existing consumer works unchanged.

WHERE THE TWO GENERATIONS DIFFER.

Classic accumulates records as missions END, from the MQTT stream: one
append per mission, driven by a phase transition. Prime has no such
event -- the history is a REST endpoint returning the last N missions.

That means this path is a RECONCILIATION, not an append: it has to skip
missions already stored, or every poll would duplicate the entire
history. Classic never needed that because its trigger fires once per
mission by construction.

WHAT IS DELIBERATELY NOT TRANSLATED.

`bbrun_hr`, `battery_cycles`, `npicks_delta`, `error_position_mm`,
`phase_at_error`, `self_recovered` and `zones` have no Prime equivalent.
They are left absent rather than defaulted: a zero would feed the
anomaly detectors real-looking values, and "no data" is not "zero
dirt". Consumers already handle missing keys, since Classic robots vary
in what they report.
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
    from .models import RoombaConfigEntry

from .mission_record import MissionRecord
from .const import EVENT_MISSION_COMPLETED, RESULT_EVAC_ONLY, ROOM_EVENT_PASS_DONE_STATUSES, ROOM_EVENT_SKIPPED_STATUSES, mission_store_changed_signal
from .mission_result import note_last_error
from . import correlation, mission_battery, mission_recorder
from .room_times import region_visits, visit_learning
from .structural_failures import record_failure, record_success
from .robot_log import robot_logger
from .models import prime_names_here
from .prime_rest import prime_rest

_LOGGER = logging.getLogger(__name__)

#: One lock per config entry, guarding the read-then-append sequence.
#:
#: HA's DataUpdateCoordinator does NOT serialise its updates -- verified
#: against the installed version, which has no lock in _async_refresh.
#: So a manual async_request_refresh() during the six-hourly update can
#: overlap it, and this function is not idempotent under overlap:
#:
#:   run A: known = query()   -> {}
#:   run B: known = query()   -> {}      (A has not appended yet)
#:   run A: append(p_x)
#:   run B: append(p_x)       -> duplicate
#:
#: Duplicated missions corrupt exactly what the store exists for: means,
#: standard deviations, cleaning intervals and the anomaly detectors.
#:
#: Keyed by entry_id rather than a module-level lock, so two robots on
#: one Home Assistant do not serialise against each other.
_SYNC_LOCKS: dict[str, asyncio.Lock] = {}

#: Prime `done_code` values, mapped to the result strings MissionStore
#: and its consumers already use. Confirmed from field captures; an
#: unrecognised code becomes "unknown" rather than being guessed at,
#: because "cancelled" and "completed" drive different sensors.
#: THIS TABLE MATCHED NONE OF THE ROBOT'S ACTUAL VALUES, TWICE.
#:
#: @chairstacker (#68, #69): `clean_streak` and `area_cleaned_today`
#: both read 0 on a robot with 128 stored missions. Every one of them
#: mapped to "unknown", which no sensor counts.
#:
#: FIRST VERSION -- invented. `success`, `completed`, `failed`,
#: `aborted`: plausible English words nobody had checked against
#: anything.
#:
#: SECOND VERSION -- derived, and still wrong. Aligned to
#: `roombapy_prime.DoneCode`, whose nineteen values came from bytecode
#: constant names lowercased by analogy with `RegionType`. Only `ok`
#: had ever been confirmed.
#:
#: THIS VERSION -- read out of app 3.0.0. The wire values are
#: **abbreviated camelCase**, and not one snake_case form appears
#: anywhere in the APK:
#:
#:     isMissionHistorySuccess    {ok, busy, dndEnd, returnHomeEnd,
#:                                 timeboxEnd}
#:     isMissionHistoryCancelled  {cncl, usrSlp, plcDoc, usrEnd,
#:                                 usrSpt, batcncl}
#:
#: WORTH KNOWING: the history endpoint takes
#: `supportedDoneCodes=dndEnd,returnHomeEnd`, telling the server which
#: newer codes the caller understands. These eleven are what a caller
#: sending that parameter gets; one that omits it may see others.
#:
#: Anything unmatched still becomes "unknown" rather than being guessed
#: into a bucket -- which is how this stayed invisible for two rounds.
_DONE_CODE_TO_RESULT: dict[str, str] = {
    # SUCCESS, per the app's own `isMissionHistorySuccess`.
    #
    # `busy`, `dndEnd` and `timeboxEnd` count as completed -- a mission
    # ended by quiet hours or a time window did its job. That is the
    # app's judgement, not ours.
    "ok": "completed",
    "busy": "completed",
    "dndEnd": "completed",
    "returnHomeEnd": "completed",
    "timeboxEnd": "completed",

    # CANCELLED, per `isMissionHistoryCancelled`. Note `batcncl` sits
    # here rather than under error: a robot that stopped for battery
    # was cancelled, not broken.
    "cncl": "cancelled",
    "usrSlp": "cancelled",
    "plcDoc": "cancelled",
    "usrEnd": "cancelled",
    "usrSpt": "cancelled",
    "batcncl": "cancelled",

    # NOT IN EITHER OF THE APP'S SETS, AND ON THE WIRE ALL THE SAME.
    # @jdapaetz2's 405 Combo: 14 of 32 runs ended `stuck`, 6 `inc`, and
    # every one of them was filed "unknown" -- its newest run, `inc`,
    # left the day's area, the streak and the last result empty. Both
    # read the way the Classic cloud history reads the same field
    # (mission_rules.classify_mission_result): `stuck` is stuck,
    # `inc` (a run that stopped short of its plan) is cancelled. The
    # error behind either is kept in `error_code`, from the timeline.
    "stuck": "stuck",
    "inc": "cancelled",
}


def _done_code_key(raw: Any) -> str:
    """The table key for a done code, matching case-exactly first.

    See `_DONE_CODE_TO_RESULT` -- the wire values are abbreviated
    camelCase, so a blanket `.lower()` matched nothing.
    """
    value = str(raw or "")
    if value in _DONE_CODE_TO_RESULT:
        return value
    folded = {k.lower(): k for k in _DONE_CODE_TO_RESULT}
    return folded.get(value.lower(), value)


def _as_iso(value: Any) -> str | None:
    """A timestamp as ISO text, whatever shape it arrived in.

    Prime entries have been seen carrying datetimes, epoch seconds and
    ISO strings across firmware versions, so this normalises rather than
    assuming one.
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


def _first_timeline_error(entry: Any) -> Any:
    """The first error code in a mission's timeline, or None.

    First rather than last: the error that ended a mission is the one
    worth recording, and a robot that recovers from one obstacle and
    fails on another is rarer than one that stops at the first.

    Best-effort -- a timeline this cannot read leaves the field as it
    was, which is what it would have been anyway.
    """
    for event in getattr(entry, "timeline", None) or []:
        error = getattr(event, "error", None)
        code = getattr(error, "value", None) if error is not None else None
        if isinstance(code, int):
            return code
    return None


def prime_entry_to_record(entry: Any) -> MissionRecord | None:
    """One Prime history entry as a MissionStore record.

    Returns None when the entry cannot be identified or placed in time:
    a record with no id would be re-appended on every poll, and one with
    no end time would corrupt the interval statistics it feeds.
    """
    mission_id = getattr(entry, "mission_id", None)
    ended_at = _as_iso(getattr(entry, "timestamp", None))
    if not ended_at:
        return None

    start_time = getattr(entry, "start_time", None)
    if mission_id:
        started_at = _as_iso(start_time)
    else:
        # Plus 416 history can omit missionId while retaining the mission
        # counter. Include the start because the counter can be reused.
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
        # Store IDs also appear in API paths. Use an integer UTC timestamp
        # here and keep the ISO timestamp in the record itself.
        mission_id = f"nmssn_{number}_{start_epoch}"

    record = MissionRecord(
        # Prefixed so a Prime record can never collide with a Classic
        # `m_<epoch>` id, which matters if a robot is ever migrated
        # between connection types on the same config entry.
        id=f"p_{mission_id}",
        ended_at=ended_at,
        result=_DONE_CODE_TO_RESULT.get(
            # NOT lowercased -- the wire values are camelCase
            # (`returnHomeEnd`, `usrSlp`, `batcncl`), and folding the
            # case turned every one of them into "unknown". The old
            # table was all-lowercase, so the fold was invisible.
            #
            # An exact match first, then a case-insensitive fallback:
            # `ok` is confirmed lowercase and a robot sending `OK`
            # should still count.
            _done_code_key(getattr(entry, "done_code", None)), "unknown"
        ),
    )

    # `started_at` FALLS BACK TO THE END TIME.
    #
    # Several sensors bucket missions by day using started_at rather
    # than ended_at -- area_cleaned_today among them. A record without
    # it is invisible to them, silently: no error, just a zero that
    # looks like a real measurement of nothing.
    #
    # Falling back to the end time is wrong by at most the mission's own
    # duration, which matters only for a mission spanning midnight.
    # A wrong day for one mission an evening beats a permanent zero.
    record.started_at = started_at or ended_at

    # Each mapped one-for-one, and only when actually present. A missing
    # value stays missing: the anomaly detectors treat a zero as a real
    # measurement, and "no dirt data" is not "no dirt".
    for target, source in (
        ("duration_min", "duration_m"),
        ("area_sqft", "square_feet_covered"),
        ("dirt", "number_of_dirt_detects"),
        ("recharge_min", "minutes_charging"),
        ("error_code", "error_code"),
    ):
        value = getattr(entry, source, None)
        if target == "error_code" and value is None:
            # THE PER-MISSION FIELD IS EMPTY AND THE TIMELINE IS NOT.
            #
            # @utkjmitch's 49-mission archive: `error_code` None on all
            # 49 records, on a robot with 16 missions ending `stuck` --
            # while the timelines carry 111 error events, **93 of them
            # error 48**, the blocked-entrance code.
            #
            # So a mission that plainly failed reported no error at
            # mission level. Taking the first timeline error gives the
            # record the code the robot actually raised.
            value = _first_timeline_error(entry)
        if value is not None:
            record.take(target, value)

    # A MISSION THE ROBOT DID NOT RUN IN CLEANED NOTHING. @tmendo's
    # Roomba Mini (#286) repeats the area of the mission before in such a
    # record (279 sqft for an evac from the app, after a 279 sqft
    # mission); the Combo and the 416 report 0. Counted, the area went in
    # twice: area cleaned today, the statistics. Only an explicit 0 says
    # it: a missing `runM` says nothing.
    if getattr(entry, "minutes_running", None) == 0 and record.area_sqft:
        record.area_sqft = 0

    # ONLY THE BIN EMPTIED (#286). Emptying the bin from the app is a
    # mission of its own in the history: command `evac`, no running time,
    # done "ok". Filed "completed", it counted as a cleaning everywhere:
    # missions completed, the success rate, the average duration (with 0
    # minutes), the mission-completed event. `evac_only` keeps it in the
    # archive and out of the mission store (see _async_sync_locked).
    cmd = getattr(entry, "command", None)
    if (getattr(cmd, "command", None) == "evac"
            and not (getattr(entry, "minutes_running", None) or 0) > 0):
        record.result = RESULT_EVAC_ONLY

    # Prime-only fields, kept because they are genuinely useful and cost
    # nothing: MissionStore stores records as opaque dicts.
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

    # `command` is the closest thing Prime has to Classic's `initiator`,
    # which the schedule sensors read. Not renamed silently -- kept under
    # the Classic key because that is what consumers look for, and noted
    # here so the mapping is findable.
    command = getattr(entry, "command", None)
    # THE COMMAND IS A RECORD, NOT A WORD (found 4.6.0). roombapy-prime
    # parses `cmd` into a MissionCommandRecord, and `str()` of it put the
    # whole dataclass repr -- robot id and map ids included -- into the
    # initiator, where the summary sensor, the REST history and the
    # diagnostics showed it. Its `initiator` field is the word.
    if isinstance(command, str):
        if command:
            record.initiator = command
    elif command is not None:
        initiator = getattr(command, "initiator", None)
        if initiator:
            record.initiator = str(initiator)
        # THE ROOMS ASKED FOR (4.6.0, A5): the regions of the start, in
        # the ids the timeline reports. With them a Prime mission knows
        # what it left out, as a Classic one does from its zones.
        region_ids = [
            str(rid) for region in (getattr(command, "regions", None) or [])
            if (rid := getattr(region, "region_id", None)) not in (None, "")
        ]
        if region_ids:
            record.requested_region_ids = region_ids
            record.scope = "rooms"
            # WHAT REPEATING IT NEEDS (4.8-10): which ids were zones, and
            # the map. A zone sent as a room cleans the room of its number.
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
        # WHAT THE ROBOT WAS TOLD TO DO (4.6.0, B14): `operatingMode`, in
        # the Classic record's `cmd` shape, so room_times'
        # record_cleaning_mode() reads vacuum or mop from a Prime mission
        # as it does from a Classic one. The start's own params first,
        # else the first region that carries one.
        mode = getattr(getattr(command, "params", None), "operating_mode", None)
        if mode is None:
            mode = next((
                m for region in (getattr(command, "regions", None) or [])
                if (m := getattr(getattr(region, "params", None), "operating_mode", None)) is not None
            ), None)
        if isinstance(mode, int) and not isinstance(mode, bool):
            record.command = {"operatingMode": mode}

    # PER ROOM AND ZONE, from the mission's own timeline (4.2.21).
    #
    # Measured durations are what Prime has instead of the cloud time
    # estimates Classic reads from regions[*].time_estimates: Prime's
    # cloud supplies none (not in RoomFeatureProperties, not in room
    # metadata, and `/v1/time-estimates` builds its request body in
    # native code).
    #
    # THIS NEVER PRODUCED ANYTHING BEFORE 4.2.21. The timeline's times
    # are Unix seconds -- `ts`/`ets`, typed `int` by roombapy-prime in
    # every release -- and the old code called `.total_seconds()` on
    # their difference. The AttributeError was caught per event, so
    # every Prime record went without room data, and with it every
    # per-room "last cleaned", the room history and the overdue rooms.
    # The tests built their events with datetimes, a shape the library
    # never delivers.
    #
    # Three fields, because they answer three questions:
    # - `room_durations_sec`: time per cleaned region, every visit added
    #   up -- what the room time estimates learn from.
    # - `rooms_cleaned`: the regions that count as cleaned, by Classic's
    #   rule (room_event_was_cleaned), in the order entered. Present,
    #   possibly empty, whenever the timeline had a room or zone event,
    #   so "none" can be told from "unknown".
    # - `room_ended_at`: when the robot was done with each cleaned
    #   region, so a multi-room mission dates each room on its own.
    events = _timeline_as_events(getattr(entry, "timeline", None))
    visits = region_visits(events, _epoch(getattr(entry, "timestamp", None)))
    if visits:
        # SKIPPED IS NOT CLEANED (4.9.1), as on Classic: the robot says so
        # itself (status 7 on @tmendo's Mini), whatever floor it had done.
        skipped = _skipped_rooms(events)
        for rid in skipped:
            visits[rid]["cleaned"] = False
        if skipped:
            record.skipped_rooms = skipped
        # CLEANED REGIONS ONLY, and not under half a minute -- the rule
        # Classic's learned room times use (room_times.MIN_ROOM_SECONDS).
        # A skipped room or a doorway strip leaves a few seconds, and the
        # estimate is a median: a room often closed off would read as
        # done the moment the robot reached it.
        # B9 (4.6.0): each region and whether its time counts, with why
        # not; the durations are the ones that do (room_times).
        learning = visit_learning(visits)
        record.room_learning = learning
        durations = {
            row["room_id"]: row["seconds"] for row in learning if row["accepted"]
        }
        if durations:
            record.room_durations_sec = durations
        record.rooms_cleaned = [rid for rid, v in visits.items() if v["cleaned"]]
        ended = {
            rid: _as_iso(v["ended_at"])
            for rid, v in visits.items()
            if v["cleaned"] and v["ended_at"] is not None
        }
        if ended:
            record.room_ended_at = ended

    # THE MISSION'S PATH THROUGH THE HOME (4.6.0, A4): each room or zone
    # entered, in order, with when. The same shape as the Classic
    # archive's `room_visits`, so the mission-path view reads one shape;
    # it answered 404 on every Prime robot. Ids only, no positions.
    path = _room_visits(events)
    if path:
        record.room_visits = path
    raw = getattr(entry, "raw", None)
    number = raw.get("nMssn") if isinstance(raw, dict) else None
    if isinstance(number, int) and not isinstance(number, bool):
        record.number = number

    return record


def _skipped_rooms(events: list[dict[str, Any]]) -> list[str]:
    """The rooms and zones the robot reports as skipped and never finished
    a pass in, in the order of the events."""
    skipped: list[str] = []
    done: set[str] = set()
    for ev in events:
        payload = ev.get("room") or ev.get("zone")
        if not isinstance(payload, dict):
            continue
        rid = str(payload.get("rid") or payload.get("zid") or "")
        if payload.get("status") in ROOM_EVENT_PASS_DONE_STATUSES:
            done.add(rid)
        elif rid and payload.get("status") in ROOM_EVENT_SKIPPED_STATUSES:
            skipped.append(rid)
    return [rid for rid in dict.fromkeys(skipped) if rid not in done]


def _room_visits(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`[{"rid", "ts"}]` for every room or zone event, oldest first."""
    visits: list[dict[str, Any]] = []
    for ev in events:
        ts = ev.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        region = ev.get("room") or ev.get("zone") or {}
        rid = region.get("rid") if isinstance(region, dict) else None
        rid = rid if rid is not None else (region.get("zid") if isinstance(region, dict) else None)
        if rid is None:
            continue
        visits.append({"rid": str(rid), "ts": int(ts)})
    visits.sort(key=lambda v: v["ts"])
    return visits


def _epoch(value: Any) -> float | None:
    """A timestamp as Unix seconds, whatever shape it arrived in."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    return None


def _region_payload(event_part: Any, id_attr: str, id_key: str) -> dict[str, Any] | None:
    """A RoomEvent or ZoneEvent as the cloud's dict, for the shared rules."""
    if event_part is None:
        return None
    region_id = getattr(event_part, id_attr, None)
    if not region_id:
        return None
    payload: dict[str, Any] = {id_key: str(region_id)}
    for key, attr in (
        ("status", "status"),
        ("passArea", "pass_area"),
        ("area", "area"),
        ("totalArea", "total_area"),
    ):
        value = getattr(event_part, attr, None)
        if value is not None:
            payload[key] = value
    return payload


def _timeline_as_events(timeline: Any) -> list[dict[str, Any]]:
    """roombapy-prime's timeline objects in the cloud's own shape.

    The room rules (`room_event_was_cleaned`, `region_visits`) are
    written against the cloud's dicts, which is what Classic stores.
    Translating here keeps one rule for both generations instead of a
    second copy written against the library's attribute names.

    Times pass through as they are: Unix seconds in every capture, and
    a datetime is turned into the same.
    """
    events: list[dict[str, Any]] = []
    for event in timeline or []:
        if isinstance(event, dict):
            events.append(event)
            continue
        ev: dict[str, Any] = {"type": getattr(event, "event_type", None)}
        ts = _epoch(getattr(event, "start_time", None))
        ets = _epoch(getattr(event, "end_time", None))
        if ts is not None:
            ev["ts"] = ts
        if ets is not None:
            ev["ets"] = ets
        room = _region_payload(getattr(event, "room", None), "region_id", "rid")
        zone = _region_payload(getattr(event, "zone", None), "zone_id", "zid")
        if room is not None:
            ev["room"] = room
            ev["type"] = ev["type"] or "room"
        elif zone is not None:
            ev["zone"] = zone
            ev["type"] = ev["type"] or "zone"
        events.append(ev)
    return events


def _parsed(history: Any) -> list[Any]:
    """The history as typed entries, whatever came back.

    Already-typed entries pass through untouched. A caller that has done
    its own parsing -- and every test in this file -- must not have the
    work undone, and a second parse of a dataclass produces nothing at
    all.
    """
    items = list(history or [])
    if items and not isinstance(items[0], dict):
        return items
    return list(parse_mission_history(history) or [])


async def async_sync_prime_missions(config_entry: RoombaConfigEntry) -> int:
    """Brings MissionStore up to date from Prime's mission history.

    Returns the number of records added, for logging and diagnostics.

    Reconciles rather than appends: the REST endpoint returns the whole
    recent history on every call, so appending blindly would duplicate
    it. Classic never faced this because its trigger fires once per
    mission.
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    store: MissionStore | None = getattr(data, "mission_store", None)
    if rest is None or store is None:
        return 0

    lock = _SYNC_LOCKS.setdefault(config_entry.entry_id, asyncio.Lock())
    async with lock:
        return await _async_sync_locked(config_entry, rest, store)


async def _async_sync_locked(
    config_entry: RoombaConfigEntry, rest: Any, store: MissionStore
) -> int:
    """The read-then-append sequence, holding the entry's lock.

    `config_entry` is threaded through rather than dropped: extracting
    this body left the profile update below reaching for a name that no
    longer existed in scope. Ruff caught it; nothing at runtime would
    have until the first sync actually added a record.

    That is the same shape as three other mistakes today -- a change
    applied to one layer and not the next.
    """
    try:
        # THE BLID IS REQUIRED, and this call has never supplied it.
        # The comment below documents the previous life of the same bug
        # -- a required `days` argument that made every sync fail
        # silently since the feature shipped. Fixing that one moved the
        # TypeError up a line rather than ending it (@utkjmitch).
        # THE PARSE STEP WAS MISSING, and that is why 46 missions
        # imported as 0 (@utkjmitch, Y351020).
        #
        # `get_mission_history()` returns the RAW response by design --
        # its own docstring calls conversion "a separate, optional step".
        # Nothing here took that step, so this iterated plain dicts and
        # asked them for attributes: `getattr(dict, "mission_id", None)`
        # is None on every entry, so every entry converted to None and
        # every one was dropped.
        #
        # SILENTLY, because dropping id-less entries is the correct
        # handling of a malformed record. The data was not malformed; it
        # was unparsed.
        #
        # THE THIRD LIFE OF THIS CALL SITE: a wrong `days` argument,
        # then a missing `blid`, now a missing parse. Each fix moved the
        # failure one layer deeper -- and no test covered the path,
        # which is how.
        #
        # The structural-failure tracker cannot see this one, through no
        # fault of its own: `record_success` fires after the fetch,
        # which did succeed. The loss happens past the exception
        # boundary, in data nothing watches.
        raw_history = await rest.get_mission_history(rest.blid)
        mission_recorder.note(
            getattr(config_entry.runtime_data, "hass_ref", None),
            config_entry.entry_id, "history", raw_history,
        )
        history = _parsed(raw_history)
        # THE SUCCESS SIDE MATTERS AS MUCH AS THE FAILURE SIDE. Without
        # it, a path that works would still be reported as structurally
        # broken the first two times a cloud call happened to time out.
        record_success("mission history import")
    except Exception:  # noqa: BLE001
        # A missing argument here made this fail on every call for weeks
        # while reporting "imported 0 missions". Now it says so.
        record_failure("mission history import", "reading the history")
        _LOGGER.debug("roomba_plus: could not read mission history", exc_info=True)
        return 0

    # `days` is REQUIRED, and omitting it raised TypeError before the
    # first record was ever compared. Every sync since the feature
    # shipped failed here, silently: the caller catches broadly and logs
    # at debug level, so nothing ever surfaced.
    #
    # A wide window on purpose -- this is a duplicate check, and a
    # mission older than the window would be re-added on every run.
    # EVERY STORED ID, not a date query. `store.query()` skips records
    # without a parseable `started_at`, and Prime records written before
    # `started_at` fell back to the end time have none. Their ids were
    # never "known", so each poll rebuilt them as new (@1lyra): dropped
    # as duplicates when recent, APPENDED a second time when older than
    # the five records `async_append` compares against.
    known = {rec.id for rec in store.records}
    #: Every record the history gave, for the archive (4.6.0, A4).
    read: list[MissionRecord] = []
    added = 0
    backfilled = 0
    #: Missions stored before as "completed" that only emptied the bin.
    dropped = 0
    newest: MissionRecord | None = None
    paired = False
    # Oldest first, so the store's own ordering assumptions and any
    # rolling statistics see missions in the order they happened.
    for entry in sorted(
        history or [],
        key=lambda e: _as_iso(getattr(e, "timestamp", None)) or "",
    ):
        record = prime_entry_to_record(entry)
        if record is None:
            continue
        read.append(record)
        if record.result == RESULT_EVAC_ONLY:
            # In the archive (`read`), not among the missions; one stored
            # before 4.9 as "completed" leaves the store.
            if store.drop_evac_only(record):
                backfilled += 1
                dropped += 1
            continue
        if record.id in known:
            # A MISSION STORED WITHOUT ITS ROOMS (before 4.2.21) gets them
            # now, from the same history entry read again.
            if store.add_missing_room_data(record):
                backfilled += 1
            # AND THE COMMAND FIELDS OF 4.6.0, the same way.
            if store.add_missing_command_data(record):
                backfilled += 1
            # AND A RESULT FILED "unknown" BEFORE THE TABLE KNEW ITS CODE.
            if store.refile_unknown_result(record):
                backfilled += 1
            continue
        known.add(record.id)
        # B12 (4.6.0): the battery figures the coordinator kept for this
        # mission number, if it saw the mission run.
        mission_battery.take_prime(config_entry.runtime_data, record)
        # Count only what was actually stored. A dropped duplicate counted
        # here would still trigger the save, the statistics backfill and
        # EVENT_MISSION_COMPLETED -- a "finished cleaning" for nothing.
        if await store.async_append(record):
            added += 1
            newest = record
            # 4.8-10: the mission's dirt detects against the snapshot of
            # the outside sensors taken at its start.
            paired = correlation.pair_with_record(config_entry, record) or paired

    # SAVED ONCE, AFTER THE LOOP.
    #
    # async_append() only mutates memory -- Classic follows every append
    # with its own async_save(), and this path had none at all. Without
    # it the whole sync was lost on restart and re-fetched from REST
    # every time, which happened to look like it worked because the
    # endpoint returns the same history again.
    #
    # It would have shown up as mission statistics resetting on every
    # Home Assistant restart, and only for records older than the
    # endpoint's window.
    #
    # Once rather than per record: a backfill of a hundred missions on
    # first run would otherwise be a hundred disk writes.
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
    # THE ARCHIVE KEEPS WHAT THE STORE DROPS (4.6.0, A4).
    archive = getattr(getattr(config_entry, "runtime_data", None), "prime_mission_archive", None)
    if archive is not None and read:
        try:
            if archive.add(read):
                await archive.async_save(_hass_of(config_entry), config_entry.entry_id)
        except Exception:  # noqa: BLE001 -- history, not a reason to stop the sync
            _LOGGER.debug("roomba_plus: could not update the mission archive", exc_info=True)
    if added:
        # THE LAST ERROR (4.6.0), before the entities re-read below.
        with contextlib.suppress(Exception):
            note_last_error(getattr(config_entry, "runtime_data", None))
    if added or backfilled:
        # EVERY ENTITY RE-READS ITS STORES on this signal (entity.py), as
        # it does after a Classic cloud merge. The per-room sensors
        # listen to the status coordinator too, but a backfill happens
        # without any status change to carry it.
        _blid = getattr(getattr(config_entry, "runtime_data", None), "blid", None)
        if _blid:
            async_dispatcher_send(
                _hass_of(config_entry), mission_store_changed_signal(_blid)
            )

    if added or dropped:
        # BACKFILL STATISTICS HERE TOO, not only at setup. And after a
        # mission that only emptied the bin left the store: the hours
        # after it count one mission less. Its own hour keeps what the
        # recorder has, when no other mission started in it: an import
        # writes the hours it has missions for.
        #
        # Setup starts the backfill before this sync has ever run, so on
        # a FIRST install the store is empty at that moment and the
        # long-term statistics stay blank until the next Home Assistant
        # restart. Running it again after records arrive closes that gap.
        #
        # Safe to repeat: async_add_external_statistics is idempotent, so
        # re-injecting the same points overwrites rather than duplicates.
        #
        # BOUND TO THE ENTRY (4.5.0): an unload waits for it instead of
        # leaving it running against an entry that is gone. Nor can an
        # interrupted run damage the store: it only READS the mission
        # store and hands complete per-series batches to the recorder.
        # A series not yet handed over is written by the next run, setup
        # or sync, in full, and an idempotent re-import overwrites.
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
            # A coroutine that never became a task is closed, so it does
            # not end as "coroutine ... was never awaited".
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

        # TELL THE SENSORS TO RE-READ.
        #
        # @chairstacker: clean_streak and area_cleaned_today were
        # correct only after a reload, never when the mission actually
        # ended. The sync updates the store, saves it, and backfills
        # statistics -- but the mission sensors read the store live and
        # nothing told them to look again. Home Assistant kept showing
        # the value from the last time they happened to write.
        #
        # A reload rebuilt the entities, which is why it "fixed" itself
        # and why the fix looked non-deterministic -- it depended on
        # when he next reloaded, not on the mission.
        #
        # The MQTT path already fires EVENT_MISSION_COMPLETED after its
        # store write, and the mission sensors listen for it. The Prime
        # cloud sync writes the same store and never fired it. Firing
        # the same event closes the gap through the path that already
        # works, rather than adding a parallel one.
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
    """The Classic payload of `roomba_plus_mission_completed`, from Prime.

    THE SAME FIELDS ON BOTH GENERATIONS, so an automation, the logbook
    and the mission-completed event entity read one shape. Prime sent
    `entry_id` alone (I5 of the card plan). Every Classic field is
    present; what a Prime history entry does not report is null, as the
    Classic payload already does for an unknown value.

    Describes the NEWEST mission this sync added. A sync can add several
    -- the first one after setup adds the whole history -- and
    `missions_added` says how many, so a consumer can tell one finished
    clean from a backfill.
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
        # One schema with Classic, which says `low_battery` when a robot
        # ends a mission on its battery (4.9); Prime's history does not.
        "ended_by": None,
        "is_anomalous": bool(explanation.get("is_anomalous", False)),
        "anomaly_reason": explanation.get("anomaly_reason"),
        "recommended_action": explanation.get("recommended_action"),
        "robot_lifted": bool(explanation.get("robot_lifted", False)),
        "mission_id": record.id or None,
        "missions_added": added,
    }


def _hass_of(config_entry: RoombaConfigEntry) -> Any:
    """The HomeAssistant instance, however this entry exposes it.

    ONLY from runtime_data. `config_entry.hass` does not exist --
    ConfigEntry carries no such attribute, and reading it raises
    AttributeError.

    Returns None when runtime_data has no reference, and every caller
    handles that: persisting is enrichment, and a sync that cannot write
    its result still leaves the records in memory for the next attempt.
    """
    runtime = getattr(config_entry, "runtime_data", None)
    return getattr(runtime, "hass_ref", None)


async def _async_update_profile(
    config_entry: RoombaConfigEntry, store: MissionStore, *, save: bool = False,
) -> None:
    """Recomputes rolling mission statistics after new records arrive.

    Same 30-day window Classic uses, and only when something was added:
    the statistics cannot move without new missions, so recomputing on
    every poll would write the store to disk for nothing.

    RobotProfileStore needs at least five missions before it produces
    means at all, so on a fresh install this quietly does nothing for
    the first few days -- which is correct rather than a gap. A mean of
    two missions is not a baseline, and the anomaly detectors that read
    it would flag ordinary variation.

    Only mission statistics are updated here. update_coverage_baseline
    and update_room_dirt_index need per-room dirt and zone data that
    Prime does not report, and calling them with nothing would establish
    an empty baseline that later real data would be compared against.
    `save` says the sync paired a correlation sample (4.8-10), which
    has to be kept even when the statistics did not move.
    """
    profile = getattr(config_entry.runtime_data, "robot_profile_store", None)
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
    data: Any, region_ids: list[str], map_id: str | None = None
) -> tuple[list[str], float | None, list[float | None]]:
    """A Prime mission's plan from its region ids: (names, total, per room).

    NAMES, NOT IDS (#259). The plan is what the current room shows and
    what the timeline's room reports are matched against, by name
    (PrimeCoordinator._show_room). A plan of ids showed
    @woopstar's `12` for his office and never moved on. A region the
    cloud has no name for keeps its id rather than being dropped, so the
    plan still has one entry per region the robot was sent to.

    `map_id` is the map the regions are on, else the robot's (#321).

    The total only when every room has a measured time: a partial sum
    would read as the whole mission.
    """
    known_names = prime_names_here(data, map_id)
    ids = [str(r) for r in region_ids]
    names = [str(known_names.get(r) or r) for r in ids]
    per_room = estimate_room_seconds(getattr(data, "mission_store", None), ids)
    known = [s for s in per_room if s is not None]
    total = sum(known) if ids and len(known) == len(ids) else None
    return names, total, per_room


def estimate_room_seconds(
    store: MissionStore | None, room_ids: list[str], *, max_missions: int = 10
) -> list[float | None]:
    """Expected seconds per room, from what past missions actually took.

    Returns one entry per requested room, None where that room has never
    been cleaned. Callers pass the list straight to
    MissionTimerStore.set_mission_plan(room_estimates_sec=...), which
    already accepts None per room -- a partially known plan is normal
    for Classic too, where a newly named room has no cloud estimate yet.

    MEDIAN, NOT MEAN, and over a bounded window. One mission where the
    robot got stuck in a doorway for forty minutes would drag a mean
    permanently; a median ignores it. The window keeps the estimate
    following reality after furniture moves, rather than averaging over
    a layout that no longer exists.

    A single past mission is enough to produce an estimate. It is a poor
    one, and it beats no progress indication at all -- which is what
    this replaces.
    """
    if store is None or not room_ids:
        return [None] * len(room_ids)

    try:
        records = store.query(days=3650)
        record_success("room time estimates")
    except Exception:  # noqa: BLE001
        # A missing argument here made this fail on every call for weeks
        # while reporting "imported 0 missions". Now it says so.
        record_failure("room time estimates", "reading estimates")
        _LOGGER.debug("roomba_plus: could not read mission history", exc_info=True)
        return [None] * len(room_ids)

    samples: dict[str, list[float]] = {}
    # Newest first, so the window is the most recent N missions that
    # actually mention the room rather than the most recent N overall.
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
