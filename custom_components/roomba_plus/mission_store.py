"""The missions of a robot, 365 at most, kept across restarts.

The sensors, the actions and the REST API read them here.

Why the rules are as they are: docs/development/missions.md#what-is-stored
"""
from __future__ import annotations

import importlib
import logging
import re
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import mission_statistics
from .mission_record import FINISHED_RESULTS, MissionRecord, read_records
from .const import (
    RESULT_EVAC_ONLY,
    ROOMS_AWAITING_CLOUD,
    ROOMS_AWAITING_CLOUD_MAX_SEC,
    ROOMS_FROM_CLOUD,
    ROOMS_TRACKED,
)
from .room_times import learn_from_records, record_cleaning_mode, record_region_visits, seed_runs
from .const import extract_region_id, SQFT_TO_M2
from .mission_battery import per_m2
from .mission_timeline import ROOM, recovered_after_stuck, reports

if TYPE_CHECKING:
    from .const import RobotProfile

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_missions"
STORAGE_VERSION = 1

#: Version of our own format; STORAGE_VERSION is Home Assistant's. It lets a
#: later format be recognised instead of read as this one.
PAYLOAD_VERSION = 1
MAX_RECORDS = 365

#: How many of a region's newest cleans its typical duration is the median
#: of: enough that one stuck clean does not move it, few enough to follow a
#: room whose furniture moved. `prime_mission_sync` uses the same number.
TYPICAL_REGION_CLEANS = 10

#: How long one per-region index serves its readers. Every per-room sensor
#: asks for it on each render, all together. An added record shows at once.
REGION_INDEX_TTL_S = 2.0

_SEGMENT_SUFFIX_RE = re.compile(r"_r\d+$")
# A repeated end arrives within seconds; a part after a recharge, minutes
# of charging later. The same window as CLOUD_CATCHUP_MISSION_MATCH_SEC.
_MISSION_REPLAY_MATCH_SEC = 120

#: How long after its end a cloud mission may be recorded from the cloud: by
#: then its local record is written, by the recheck of the end at the latest.
ADOPT_SETTLE_SEC = 600


def _adopted_result(cloud: MissionRecord) -> tuple[str, int | None]:
    """A cloud mission's outcome in the words a local record uses.

    classify_mission_result() is finer ("cancelled_by_user", "error_17");
    the store understands both, but a mission recorded from the cloud
    should read like the ones recorded here.
    """
    result = cloud.result or "unknown"
    if result.startswith("error_"):
        code = result.removeprefix("error_")
        return "error", int(code) if code.isdecimal() else None
    if result in ("cancelled", "cancelled_by_user"):
        return "cancelled", None
    return result, None

_TERMINAL_REPLAY_IMMUTABLE_FIELDS = frozenset({
    "id", "started_at", "ended_at", "duration_min", "initiator", "result",
    "result_from_counters",
})



def _began_after(local: MissionRecord, cloud: MissionRecord) -> bool:
    """Whether the local mission began only after the cloud's had ended:
    the one before it, paired by an end less than two minutes away."""
    return bool(
        cloud.end_ts and local.start_ts is not None and local.start_ts >= cloud.end_ts
    )


class BackfillResult(NamedTuple):
    """Result of backfill_from_cloud()."""
    corrected: int  # records where timestamps were corrected (delta > 300s)
    enriched: int   # records where analytics fields were merged


#: What backfill_from_cloud() takes from the cloud's record of a mission
#: where the local one does not know it.
_FROM_CLOUD: tuple[str, ...] = (
    "cloud_recharge_min",
    "dirt",
    "sqft",             # area_sqft follows from it (_backfill_area_sqft)
    "run_min",
    "recharge_count",
    "evac_count",
    "number",
    "timeline",         # the plan and what happened: rooms, crossings, emptyings
    "docked_at_start",
    "cloud_id",
    "paused_min",
    "command",          # the full start command with its passes per room
    "wifi_bars",
    "pmaps_info",       # the map and its version, the key to the mission's own map
)


@dataclass(frozen=True)
class DaySummary:
    """Aggregated mission stats for a single calendar day."""

    date: date
    total: int
    completed: int
    stuck: int
    area_sqft: float | None   # sum for day; None if 600-series
    result: str               # dominant: "stuck" > "error" > "completed" > "cancelled" > "none"; error_* counts as error
    dirt_density: float | None = None  # median dirt events/m² for day; None without cloud


@dataclass(frozen=True)
class MissionWindow:
    """A gap between two consecutive missions — potential all-away window."""

    started_at: datetime
    ended_at: datetime
    duration_min: int
    resulted_in_clean: bool   # True if a completed mission started within this window


def _without_duplicate_ids(records: list[MissionRecord]) -> tuple[list[MissionRecord], int]:
    """Drop records whose id was already seen, keeping the first and the order.

    Records without an id are kept: without one there is nothing to compare.
    """
    seen: set[Any] = set()
    kept: list[MissionRecord] = []
    dropped = 0
    for record in records:
        rid = record.id
        if rid is not None:
            if rid in seen:
                dropped += 1
                continue
            seen.add(rid)
        kept.append(record)
    return kept, dropped



#: How far apart the start and the end of two records may be for them to
#: be one mission recorded twice.
SAME_MISSION_TOLERANCE_SEC = 120
#: How much later than the local record the cloud may close the same mission.
#: Why: docs/development/missions.md#a-mission-is-stored-once
LATE_CLOUD_END_SEC = 30 * 60


def _span(record: MissionRecord) -> tuple[float, float] | None:
    """A record's (start, end) in epoch seconds, or None."""
    start = dt_util.parse_datetime(str(record.started_at or ""))
    end = dt_util.parse_datetime(str(record.ended_at or ""))
    if start is None or end is None:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return start.timestamp(), end.timestamp()


def _same_mission(a: MissionRecord, b: MissionRecord) -> bool:
    """Whether two records are one mission recorded twice.

    Both ends must agree, not just overlap: a 900-series keeps its start across
    recharges, so its parts overlap and are told apart by their ends.
    """
    sa, sb = _span(a), _span(b)
    if sa is None or sb is None:
        return False
    if min(sa[1] - sa[0], sb[1] - sb[0]) < 60:
        return False
    return (
        abs(sa[0] - sb[0]) <= SAME_MISSION_TOLERANCE_SEC
        and abs(sa[1] - sb[1]) <= SAME_MISSION_TOLERANCE_SEC
    )


def _is_cloud_record(record: MissionRecord) -> bool:
    """Whether a record was taken from the cloud (adopt_missing_from_cloud)."""
    return record.source == "cloud"


def _local_has_cloud_twin(
    local_span: tuple[float, float], cloud_start: float, cloud_end: float,
    *, end_unknown: bool = False,
) -> bool:
    """Whether a cloud mission is the one a local record covers.

    The start is what they share: the cloud closes a mission at its error, a
    980 reports the end hours later. `end_unknown`: it ended while Home
    Assistant was away, so only the start pairs it.

    Why: docs/development/missions.md#a-mission-is-stored-once
    """
    start, end = local_span
    if end_unknown:
        return abs(cloud_start - start) <= SAME_MISSION_TOLERANCE_SEC
    if end - start < 60:
        return False
    return (
        abs(cloud_start - start) <= SAME_MISSION_TOLERANCE_SEC
        and cloud_end <= end + LATE_CLOUD_END_SEC
    )


def _cloud_twin(local: MissionRecord, cloud: MissionRecord) -> bool:
    """Whether a cloud-taken record is the same mission as a local one."""
    if _is_cloud_record(local) or not _is_cloud_record(cloud):
        return False
    local_span, cloud_span = _span(local), _span(cloud)
    if local_span is None or cloud_span is None:
        return False
    return _local_has_cloud_twin(
        local_span, cloud_span[0], cloud_span[1],
        end_unknown=bool(local.end_unknown),
    )


#: What a local record keeps as its own when its cloud twin is folded in:
#: who it is, when the robot said it ran, and how it ended locally.
_TWIN_KEEPS_LOCAL: frozenset[str] = frozenset(
    {"id", "source", "started_at", "ended_at", "duration_min", "result", "error_code"}
)


def _take_cloud_end(local: MissionRecord, end_ts: float) -> bool:
    """Give a record whose end Home Assistant did not see the cloud's end and
    duration. Returns whether it did. An end is never moved back.
    """
    if not local.end_unknown:
        return False
    span = _span(local)
    if span is None or end_ts < span[1]:
        return False
    local.ended_at = datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat()
    local.duration_min = max(0, round((end_ts - span[0]) / 60))
    local.end_unknown = None
    return True


def _fill_from_cloud_twin(local: MissionRecord, cloud: MissionRecord) -> None:
    """Fold a cloud-taken record into the local record of the same mission."""
    cloud_span = _span(cloud)
    if cloud_span is not None:
        _take_cloud_end(local, cloud_span[1])
    local.fill_from(cloud, keep=_TWIN_KEEPS_LOCAL)


def _without_same_mission_twice(records: list[MissionRecord]) -> tuple[list[MissionRecord], int]:
    """Fold records of one mission recorded twice into the first one.

    A cloud-taken record is folded into the local one, whichever came first.

    Only records whose start falls in the same or an adjacent bucket are
    compared: each with all the others cost 0.4 s of the event loop at every
    start for a full store.
    """
    kept: list[MissionRecord] = []
    dropped = 0
    buckets: dict[int, list[MissionRecord]] = {}

    def _bucket(record: MissionRecord) -> int | None:
        span = _span(record)
        return None if span is None else int(span[0] // SAME_MISSION_TOLERANCE_SEC)

    def _near(bucket: int | None) -> list[MissionRecord]:
        if bucket is None:
            return []
        return [
            k for b in (bucket - 1, bucket, bucket + 1) for k in buckets.get(b, ())
        ]

    def _forget(record: MissionRecord, bucket: int | None) -> None:
        for i, k in enumerate(kept):
            if k is record:
                del kept[i]
                break
        if bucket is not None:
            buckets[bucket] = [k for k in buckets.get(bucket, []) if k is not record]

    for record in records:
        bucket = _bucket(record)
        near = _near(bucket)
        twin = next((k for k in near if _same_mission(k, record)), None)
        if twin is not None:
            twin.fill_from(record)
            dropped += 1
            continue
        local = next((k for k in near if _cloud_twin(k, record)), None)
        if local is not None:
            _fill_from_cloud_twin(local, record)
            dropped += 1
            continue
        copy = next((k for k in near if _cloud_twin(record, k)), None)
        if copy is not None:
            # The local record takes its own place in the order, not the
            # cloud copy's: it ends later, and the list is in end order.
            _forget(copy, _bucket(copy))
            _fill_from_cloud_twin(record, copy)
            dropped += 1
        kept.append(record)
        if bucket is not None:
            buckets.setdefault(bucket, []).append(record)
    return kept, dropped

def room_coverage(record: MissionRecord) -> dict[str, float]:
    """{region id: share cleaned, 0.0 to 1.0} of the rooms the mission
    finished; of a room with several events the largest."""
    coverage: dict[str, float] = {}
    for room in reports(record.events, ROOM):
        if room.finished and room.share is not None:
            coverage[room.region_id] = max(room.share, coverage.get(room.region_id, 0.0))
    return coverage


class MissionStore:
    """Append-only mission log — max 365 records FIFO.

    Lifecycle (must be respected by callers):
      - Instantiate in async_setup_entry.
      - Call async_load() immediately after instantiation.
      - Store in entry.runtime_data.mission_store.
      - No active listeners — no cancel/unload cleanup required.
    """

    def __init__(self) -> None:
        self._records: list[MissionRecord] = []
        # Usual figures from the archive, for a store with fewer than 20 missions.
        # Worked out at every setup, not stored.
        self.archive_baseline: dict[str, Any] | None = None
        # The ids of all records for append_validated(), built at its first use.
        self._record_ids: set[str] | None = None
        #: (record count, monotonic time, details, typical) -- see
        #: `_region_index()`. Not persisted.
        self._region_index_cache: tuple[int, float, Any, Any] | None = None

    # ── Public read API ────────────────────────────────────────────────────────

    @property
    def records(self) -> Sequence[MissionRecord]:
        """All records, oldest first, not a copy: the sensors read it often.

        Do not change the sequence or its records. Add with async_append (a mission
        just ended) or append_validated (import).
        """
        return self._records

    # ── Persistence ───────────────────────────────────────────────────────────

    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Load persisted records from hass.storage."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("MissionStore: no persisted data for %s", entry_id)
            return
        # Absent means version 1: files from before this field are in the
        # present format.
        stored_version = int(data.get("payload_version", 1) or 1)
        if stored_version > PAYLOAD_VERSION:
            _LOGGER.warning(
                "MissionStore: stored payload is version %d, this release "
                "understands %d — not loading it. Mission history starts empty. The file is "
                "left intact for a newer release to read.",
                stored_version, PAYLOAD_VERSION,
            )
            return
        try:
            self._records = read_records(data.get("records"))
            self._region_index_cache = None
            # Files of earlier versions can hold a mission twice, under one id or
            # under two. The statistics are rebuilt at every setup, so the double
            # counts go with it.
            self._records, _dropped = _without_duplicate_ids(self._records)
            self._records, _twice = _without_same_mission_twice(self._records)
            _dropped += _twice
            self._region_index_cache = None
            if _dropped:
                _LOGGER.info(
                    "MissionStore: removed %d duplicate mission record(s) on load", _dropped
                )
            _LOGGER.debug("MissionStore: loaded %d record(s) for %s", len(self._records), entry_id)
        except (TypeError, ValueError) as exc:
            _LOGGER.warning("MissionStore: failed to load — %s; starting empty", exc)
            self._records = []
            self._region_index_cache = None

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Persist current records to hass.storage."""
        # Every change is saved, those made to a record in place too, so this is
        # where the per-region index learns about them.
        self._region_index_cache = None
        # Without hass nothing is written and the records stay in memory; see
        # `prime_mission_sync._hass_of()`.
        if hass is None:
            return
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save(
            {"payload_version": PAYLOAD_VERSION, "records": [r.to_dict() for r in self._records]}
        )

    # ── Write ─────────────────────────────────────────────────────────────────

    #: The room fields of a Prime record; see
    #: prime_mission_sync.prime_entry_to_record.
    ROOM_DATA: tuple[str, ...] = (
        "rooms_cleaned", "room_ended_at", "room_durations_sec", "skipped_rooms",
    )

    def add_missing_room_data(self, record: MissionRecord) -> bool:
        """Give a stored Prime record the room fields it was written without.

        The sync only appends missions it has not seen, so a record stored without
        rooms would stay so. Fills only a record without `rooms_cleaned`, from the
        same mission read again (same id). Returns whether it did.
        """
        if record.rooms_cleaned is None:
            return False
        record_id = record.id
        if not record_id:
            return False
        for existing in self._records:
            if existing.id != record_id:
                continue
            if existing.rooms_cleaned is not None:
                return False
            for name in self.ROOM_DATA:
                if (value := getattr(record, name)) is not None:
                    setattr(existing, name, value)
            self._region_index_cache = None
            return True
        return False

    def refile_unknown_result(self, record: MissionRecord) -> bool:
        """Give a stored record filed "unknown" the result of the same mission read
        again (same id), once the table knows its code. Returns whether it changed.

        Why: docs/development/missions.md#the-result-comes-from-the-robots-code
        """
        result = record.result
        record_id = record.id
        if not record_id or not result or result == "unknown":
            return False
        for existing in self._records:
            if existing.id != record_id:
                continue
            if existing.result != "unknown":
                return False
            existing.result = result
            return True
        return False

    def drop_evac_only(self, record: MissionRecord) -> bool:
        """Take out the stored mission `record` says only emptied the bin (same id).
        Returns whether one was taken out.

        Why: docs/development/missions.md#emptying-the-bin-is-not-a-mission
        """
        record_id = record.id
        if not record_id or record.result != RESULT_EVAC_ONLY:
            return False
        kept = [r for r in self._records if r.id != record_id]
        if len(kept) == len(self._records):
            return False
        self._records = kept
        return True

    #: The command fields a Prime record stored by an earlier version may lack.
    COMMAND_DATA: tuple[str, ...] = (
        "initiator", "requested_region_ids", "scope", "command",
        "requested_zone_ids", "requested_map_id",
    )

    def add_missing_command_data(self, record: MissionRecord) -> bool:
        """Give a stored Prime record the command fields it lacks, from the same
        mission read again. Returns whether it changed.

        Earlier versions stored the text of the whole command record as the
        initiator, robot and map ids included, no `scope`, and no map for rooms.
        """
        record_id = record.id
        if not record_id:
            return False
        for existing in self._records:
            if existing.id != record_id:
                continue
            broken = str(existing.initiator or "").startswith("MissionCommandRecord(")
            no_map = record.requested_map_id is not None and existing.requested_map_id is None
            if not broken and existing.scope is not None and not no_map:
                return False
            changed = False
            if broken:
                existing.initiator = None
                changed = True
            for name in self.COMMAND_DATA:
                value = getattr(record, name)
                if value is not None and getattr(existing, name) != value:
                    setattr(existing, name, value)
                    changed = True
            return changed
        return False

    async def async_append(self, record: MissionRecord) -> bool:
        """Add the record of a mission that just ended. Returns whether it was
        stored: a caller must not announce a mission that was already there.

        Same start and same end is the same message again and is dropped. Same
        start and a later end is a part after a recharge (900-series) and gets an
        id of its own, `_r<N>`.

        Why: docs/development/missions.md#a-mission-is-stored-once
        """
        record_id = record.id
        if record_id:
            for existing in self._records[-5:]:
                if existing.id == record_id:
                    if existing.ended_at == record.ended_at:
                        # True MQTT re-delivery — same start AND same end
                        _LOGGER.debug(
                            "MissionStore: duplicate record %s dropped (MQTT re-delivery)",
                            record_id,
                        )
                        return False
                    if _cloud_twin(record, existing):
                        # The cloud's copy under the same id: replaced
                        # below, not a segment.
                        break
                    # Same start, later end: a part after a recharge, stored beside the
                    # first under an id of its own.
                    seg_n = sum(
                        1 for r in self._records
                        if r.id.startswith(record_id)
                    )
                    record = replace(record, id=f"{record_id}_r{seg_n}")
                    _LOGGER.debug(
                        "MissionStore: multi-recharge segment stored as %s",
                        record.id,
                    )
                    break
        # One mission, a second id: folded into the record already there. Only
        # recent ones are compared: a duplicate arrives within minutes.
        for existing in self._records[-5:]:
            if _same_mission(existing, record):
                existing.fill_from(record)
                self._region_index_cache = None
                _LOGGER.info(
                    "MissionStore: %s covers the same time as %s; recorded once",
                    record.id, existing.id,
                )
                return False
            if _cloud_twin(existing, record):
                _fill_from_cloud_twin(existing, record)
                self._region_index_cache = None
                return False
        # The cloud's copy came first: it closes a mission at its error, the
        # robot reports the end only later. The local record replaces it.
        recent = self._records[-5:]
        twin_at = next(
            (i for i, existing in enumerate(recent) if _cloud_twin(record, existing)),
            None,
        )
        if twin_at is not None:
            cloud_copy = self._records.pop(len(self._records) - len(recent) + twin_at)
            _fill_from_cloud_twin(record, cloud_copy)
            if self._record_ids is not None:
                self._record_ids.discard(cloud_copy.id)
            _LOGGER.info(
                "MissionStore: %s replaces %s, the cloud's copy of the same mission",
                record.id, cloud_copy.id,
            )
        self._records.append(record)
        if record.end_unknown and len(self._records) > 1 and str(
            self._records[-2].ended_at or ""
        ) > str(record.ended_at or ""):
            # latest() is the last one, and a mission recorded after a long
            # absence can end before one recorded already.
            self._records.sort(key=lambda r: str(r.ended_at or ""))
        self._region_index_cache = None
        if self._record_ids is not None and record.id:
            self._record_ids.add(record.id)
        self._trim()
        return True

    def update_terminal_fields(self, mission_id: str, incoming: MissionRecord) -> bool:
        """Merge a repeated end into the record of its mission, in place.

        Only what is new is added: the times and the result of a repeated message
        are worked out again later and would be wrong.

        False when there is no such record, its result is not settled, or its end
        is too far away to be a repetition; the caller then uses async_append.
        """
        for existing in reversed(self._records):
            if self.base_mission_id(existing.id) != mission_id:
                continue
            if not self.is_terminal_result(existing.result):
                continue
            if not self._is_replay_window(existing, incoming):
                continue
            keep = {*_TERMINAL_REPLAY_IMMUTABLE_FIELDS, "npicks_delta"}
            if existing.last_cleaned_rooms:
                # After a restart in the mission the repeated end has seen no drive
                # between rooms and would turn recorded rooms into a guess.
                keep |= {"rooms_source", "tracked_rooms"}
            if not existing.zones:
                existing.zones = incoming.zones or existing.zones
            existing.fill_from(incoming, keep=keep)
            if (incoming.npicks_delta or 0) > (existing.npicks_delta or 0):
                existing.npicks_delta = incoming.npicks_delta
            return True
        return False

    @staticmethod
    def _is_replay_window(existing: MissionRecord, incoming: MissionRecord) -> bool:
        """True when incoming is a re-delivery of existing's terminal event
        rather than a genuine later recharge segment: a replay arrives
        within MQTT re-delivery latency of the terminal record, while a
        real segment resume happens after minutes of charging.
        """
        if not isinstance(incoming.ended_at, str):
            return False
        if not isinstance(existing.ended_at, str):
            return False
        existing_dt = dt_util.parse_datetime(existing.ended_at)
        incoming_dt = dt_util.parse_datetime(incoming.ended_at)
        if existing_dt is None or incoming_dt is None:
            return False
        return (
            abs((incoming_dt - existing_dt).total_seconds())
            <= _MISSION_REPLAY_MATCH_SEC
        )

    def append_validated(self, record: MissionRecord) -> bool:
        """Add a record from an import or the cloud, unless its id is known.

        Compares with all records, not only the recent ones, and makes no parts of
        a mission: these records are final. Does not save; the caller does, once.
        """
        if self._record_ids is None:
            self._record_ids = {r.id for r in self._records}
        if record.id in self._record_ids:
            return False
        self._records.append(record)
        self._region_index_cache = None
        self._record_ids.add(record.id)
        self._trim()
        return True

    def _trim(self) -> None:
        """Keep the newest MAX_RECORDS."""
        if len(self._records) > MAX_RECORDS:
            self._records = self._records[-MAX_RECORDS:]
            self._region_index_cache = None
            # Some ids are gone; built again when needed.
            self._record_ids = None

    # ── Read ──────────────────────────────────────────────────────────────────

    def latest(self) -> MissionRecord | None:
        """Return the most recent record, or None."""
        return self._records[-1] if self._records else None

    def find_by_id(self, mission_id: str) -> MissionRecord | None:
        """The record with this `id` ("m_<start>") or this mission id of the cloud."""
        for record in self._records:
            if record.id == mission_id or record.cloud_id == mission_id:
                return record
        return None

    _ANOMALY_RECOMMENDATIONS: dict[str, str] = {
        "obstacle_or_blockage": (
            "Check for cords, rugs, or furniture the robot may have gotten "
            "stuck on or struggled to navigate around."
        ),
        "excessive_recharge": (
            "Battery may be degrading — check the battery capacity retention "
            "sensor, or the robot may be having trouble finding its dock."
        ),
        "dirt_spike": (
            "An unusually dirty area was detected — check for a spill, "
            "tracked-in debris, or a pet accident."
        ),
        "incomplete_coverage": (
            "The robot covered noticeably less area than expected for a "
            "typical mission — check whether a door was closed or a room "
            "was inaccessible."
        ),
    }

    def explain_mission(
        self,
        mission_id: str | None = None,
        record_override: MissionRecord | None = None,
    ) -> dict[str, Any] | None:
        """What was unusual about a mission, for the action and the REST API.

        Without `mission_id`, the most recent one, unusual or not. `record_override`
        is a mission that is only in the cloud, found by the caller; it has no
        `recharge_min` and no `npicks_delta`. None when there is no such mission.
        """
        record: MissionRecord | None
        if record_override is not None:
            record = record_override
        elif mission_id is not None:
            record = self.find_by_id(mission_id)
        else:
            record = self.latest()
        if record is None:
            return None

        stats = self.compute_rolling_stats()
        if stats is None:
            stats = self.archive_baseline   # as consecutive_anomalous

        reason = self.anomaly_reason(record, stats) if stats is not None else None
        npicks_delta = record.npicks_delta or 0

        return {
            "mission_id": record.id,
            "is_anomalous": reason is not None,
            "anomaly_reason": reason,
            # The same value twice: `robot_lifted` stays for those who read it.
            # Why: docs/development/missions.md#npicks-does-not-prove-that-the-robot-was-lifted
            "pick_events": npicks_delta > 0,
            "robot_lifted": npicks_delta > 0,
            "error_code": record.error_code,
            "recommended_action": (
                self._ANOMALY_RECOMMENDATIONS.get(reason)
                if reason is not None
                else None
            ),
        }

    # All result values that represent a stuck/failure event.
    STUCK_RESULTS: frozenset[str] = frozenset({
        "stuck", "stuck_and_resumed", "stuck_and_abandoned"
    })

    @staticmethod
    def is_terminal_result(result: Any) -> bool:
        """Whether a mission has a settled result. `unknown` is settled too: the
        mission is over, only its outcome has no name here.
        """
        return (
            isinstance(result, str)
            and bool(result)
            and result != "in_progress"
        )

    @staticmethod
    def base_mission_id(record_id: Any) -> str:
        """The id without the "_rN" of a part after a recharge (async_append)."""
        if not isinstance(record_id, str):
            return ""
        return _SEGMENT_SUFFIX_RE.sub("", record_id)

    def query(
        self,
        days: int,
        result: str | frozenset[str] | None = None,
    ) -> list[MissionRecord]:
        """Return records from the last `days` days, optionally filtered by result.

        ``result`` may be a single string for exact match or a frozenset of
        strings for any-of matching.  Use ``MissionStore.STUCK_RESULTS`` to
        query all stuck variants at once.

        Records are returned sorted ascending by started_at.
        """
        result_set: frozenset[str] | None = (
            None if result is None else
            result if isinstance(result, frozenset) else
            frozenset({result})
        )
        cutoff = dt_util.now() - timedelta(days=days)
        out = []
        for r in self._records:
            started = dt_util.parse_datetime(r.started_at or "")
            if started is None:
                continue
            # Make started timezone-aware for comparison if needed
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if started < cutoff:
                continue
            if result_set is not None and r.result not in result_set:
                continue
            out.append(r)
        return sorted(out, key=lambda r: r.started_at or "")

    def query_by_day(self, days: int) -> dict[date, DaySummary]:
        """Group query(days) results by local calendar date.

        Returns a dict keyed by date. Days with no missions are omitted.
        """
        from collections import defaultdict
        buckets: dict[date, list[MissionRecord]] = defaultdict(list)
        for r in self.query(days):
            dt = dt_util.parse_datetime(r.started_at or "")
            if dt:
                buckets[dt_util.as_local(dt).date()].append(r)

        summaries: dict[date, DaySummary] = {}
        for day, records in buckets.items():
            total = len(records)
            # stuck_and_resumed counts as completed, blocked_timeout only in total.
            completed = sum(
                1 for r in records
                if r.finished
            )
            stuck = sum(
                1 for r in records
                if r.result in ("stuck", "stuck_and_abandoned")
            )
            areas = [r.area_sqft for r in records if r.area_sqft is not None]
            area_sqft: float | None = float(sum(areas)) if areas else None
            # stuck before error: a stuck robot needs someone to come, an error often
            # clears itself. Imported records use `error_17` and `cancelled_by_user`.
            results = {r.result for r in records}
            has_error = any(
                isinstance(res, str)
                and (res == "error" or res.startswith("error_"))
                for res in results
            )
            dominant = (
                "stuck" if results & {"stuck", "stuck_and_abandoned"} else
                "error" if has_error else
                "completed" if results & FINISHED_RESULTS else
                "cancelled" if results & {"cancelled", "cancelled_by_user"} else
                "none"
            )
            summaries[day] = DaySummary(
                date=day,
                total=total,
                completed=completed,
                stuck=stuck,
                area_sqft=area_sqft,
                result=dominant,
            )
        return summaries

    # ── The rooms of a mission ─────────────────────────────────────────────────

    def _resolve_region_ids(
        self,
        rid_list: list[str],
        region_map: dict[str, str],
        record_map: dict[str, str] | None = None,
    ) -> list[str]:
        """Names for region ids; an id without a name stays as it is.

        `record_map` is the mission's own map and is tried first.
        Why: docs/development/missions.md#a-room-id-belongs-to-its-map
        """
        lookup = {**region_map, **(record_map or {})}
        return [lookup.get(rid, rid) for rid in rid_list]

    @staticmethod
    def extract_rid(region: Any) -> str | None:
        """const.extract_region_id, for callers that reach it through the class."""
        return extract_region_id(region)

    # Old name, still used by tests.
    _extract_rid = extract_rid

    def latest_cleaned_rooms(
        self,
        region_map: dict[str, str],
        umf_regions: dict[str, str] | None = None,
    ) -> list[str] | None:
        """The rooms the most recent mission cleaned, in the order they were done.

        `umf_regions` names them when `region_map` is empty (robots without a
        persistent map). None when nobody knows; an empty list when the cloud lists
        rooms and none counts as cleaned.
        """
        effective_map = region_map if region_map else (umf_regions or {})
        latest = self.latest()
        if latest is None:
            return None
        return self._record_room_names(latest, effective_map)

    def latest_rooms_source(self) -> str | None:
        """Where latest_cleaned_rooms() takes its rooms from: `cloud` for the
        timeline or the Prime history, else the record's own `rooms_source`.

        Why: docs/development/missions.md#rooms-asked-for-and-rooms-cleaned-are-kept-apart
        """
        latest = self.latest()
        if latest is None:
            return None
        if (
            self._timeline_cleaned_rids(latest)
            or self._timeline_has_room_events(latest)
            or isinstance(latest.rooms_cleaned, list)
        ):
            return ROOMS_FROM_CLOUD
        source = latest.rooms_source
        return source if isinstance(source, str) else None

    @staticmethod
    def _record_region_map(
        rec: MissionRecord,
        by_pmap: dict[str, dict[str, str]] | None,
    ) -> dict[str, str] | None:
        """{region id: name} of the map this mission ran on, or None when the record
        names no map or the cloud does not have it.
        """
        pmap_id = MissionStore.record_pmap_id(rec)
        if not by_pmap or pmap_id is None:
            return None
        return by_pmap.get(pmap_id)

    @staticmethod
    def record_pmap_id(rec: MissionRecord) -> str | None:
        """The map this mission ran on, from its `pmaps_info`, or None."""
        return rec.map_id

    @staticmethod
    def _timeline_has_room_events(rec: MissionRecord) -> bool:
        """Whether the cloud's timeline lists any room. Then its answer stands even
        when no room was cleaned: a room behind a closed door is one event, below
        the cleaned share. A mission of the whole home may list none.
        """
        return any(ev.kind == ROOM for ev in rec.events)

    @staticmethod
    def _skipped_rids(rec: MissionRecord) -> set[str]:
        """Region ids skipped by command. Not cleaned, whatever their event says: on
        lewis a skipped room ends on status 3 or 5, both with some floor done.
        """
        rids = rec.skipped_rids
        return {str(r) for r in rids} if isinstance(rids, list) else set()

    @staticmethod
    def _timeline_cleaned_rids(rec: MissionRecord) -> list[str]:
        """Region ids the cloud's room events count as cleaned, in
        completion order, each once. Empty without a timeline. Rooms
        skipped by command are left out (_skipped_rids)."""
        skipped = MissionStore._skipped_rids(rec)
        return [
            rid for rid in dict.fromkeys(
                room.region_id for room in reports(rec.events, ROOM) if room.cleaned
            )
            if rid not in skipped
        ]

    def store_rooms_from_timelines(
        self,
        effective_map: dict[str, str],
        by_pmap: dict[str, dict[str, str]] | None = None,
    ) -> int:
        """Write the cloud's rooms into `last_cleaned_rooms` once the timeline is
        there. Returns how many records changed. Does not save.

        Only when every room has a name, else the next refresh tries again; and only
        with names from the mission's own map when the record names one.

        Why: docs/development/missions.md#a-room-id-belongs-to-its-map
        """
        changed = 0
        for rec in self._records:
            rids = self._timeline_cleaned_rids(rec)
            if not rids and rec.rooms_source == ROOMS_AWAITING_CLOUD and isinstance(
                rec.timeline, dict
            ) and not self._timeline_has_room_events(rec):
                # The cloud knows the mission and lists no rooms for it: what
                # tracking guessed is all there is.
                tracked = rec.tracked_rooms
                rec.last_cleaned_rooms = list(tracked) if isinstance(tracked, list) else []
                rec.rooms_source = ROOMS_TRACKED
                changed += 1
                continue
            if not rids:
                # No cleaned room is an answer only when the cloud lists rooms.
                if self._timeline_has_room_events(rec) and (
                    rec.last_cleaned_rooms != []
                    or rec.rooms_source == ROOMS_AWAITING_CLOUD
                ):
                    rec.last_cleaned_rooms = []
                    if rec.rooms_source is not None:
                        rec.rooms_source = ROOMS_FROM_CLOUD
                    changed += 1
                continue
            if self.record_pmap_id(rec) is not None:
                lookup = self._record_region_map(rec, by_pmap) or {}
            else:
                lookup = effective_map
            if any(rid not in lookup for rid in rids):
                continue
            names = [lookup[rid] for rid in rids]
            if rec.last_cleaned_rooms != names or rec.rooms_source == ROOMS_AWAITING_CLOUD:
                rec.last_cleaned_rooms = names
                if rec.rooms_source is not None:
                    rec.rooms_source = ROOMS_FROM_CLOUD
                changed += 1
        return changed

    @staticmethod
    def _stale_guess(rec: MissionRecord) -> list[str] | None:
        """The tracked rooms of a record still waiting for the cloud,
        once it has waited ROOMS_AWAITING_CLOUD_MAX_SEC; None before."""
        ended = rec.ended_at
        if not isinstance(ended, str):
            return None
        try:
            parsed = datetime.fromisoformat(ended)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc).timestamp() - parsed.timestamp()
        if age < ROOMS_AWAITING_CLOUD_MAX_SEC:
            return None
        tracked = rec.tracked_rooms
        if not isinstance(tracked, list) or not tracked:
            return None
        return [str(r) for r in tracked if isinstance(r, str)]

    def _learning_names(
        self,
        rec: MissionRecord,
        effective_map: dict[str, str],
        by_pmap: dict[str, dict[str, str]] | None,
    ) -> dict[str, str]:
        """The names learn_room_times() and seed_room_runs() give a
        record's rooms: its own map's where the record names one (none if
        that map is unknown), else the active map's. One method, so the
        runs seeded are named as the times were learned."""
        if self.record_pmap_id(rec) is not None:
            return self._record_region_map(rec, by_pmap) or {}
        return effective_map

    def learn_room_times(
        self,
        cache: dict[str, float],
        learned_keys: list[str],
        effective_map: dict[str, str],
        by_pmap: dict[str, dict[str, str]] | None,
        default_mode: str | None,
        runs: list[dict[str, Any]] | None = None,
    ) -> tuple[int, int]:
        """Learn the time per room from the records not learned from yet.

        `learned_keys` says which missions are in `cache` already. Returns (figures
        learned, missions added); the profile store needs saving if either is not 0.
        """
        def names_for(rec: MissionRecord) -> dict[str, str]:
            return self._learning_names(rec, effective_map, by_pmap)

        return learn_from_records(
            self._records, cache, learned_keys, names_for, default_mode, runs,
        )

    def seed_room_runs(
        self,
        cache: dict[str, float],
        learned_keys: list[str],
        effective_map: dict[str, str],
        by_pmap: dict[str, dict[str, str]] | None,
        default_mode: str | None,
    ) -> list[dict[str, Any]]:
        """The runs of already learned missions, from their records
        (room_times.seed_runs), named as learn_room_times() names them."""
        def names_for(rec: MissionRecord) -> dict[str, str]:
            return self._learning_names(rec, effective_map, by_pmap)

        return seed_runs(self._records, cache, learned_keys, names_for, default_mode)

    def _record_room_names(
        self,
        rec: MissionRecord,
        effective_map: dict[str, str],
        by_pmap: dict[str, dict[str, str]] | None = None,
    ) -> list[str] | None:
        """The rooms one mission cleaned, in the order they were done; None when
        nobody knows, an empty list when none was.

        The order of the sources:
        docs/development/missions.md#rooms-asked-for-and-rooms-cleaned-are-kept-apart
        """
        ordered = self._timeline_cleaned_rids(rec)
        if ordered:
            return self._resolve_region_ids(
                ordered, effective_map, self._record_region_map(rec, by_pmap)
            )
        if self._timeline_has_room_events(rec):
            return []   # the cloud's answer is "none"
        prime_cleaned = rec.rooms_cleaned
        if isinstance(prime_cleaned, list):
            return self._resolve_region_ids(
                [str(r) for r in prime_cleaned if str(r)],
                effective_map,
                self._record_region_map(rec, by_pmap),
            )
        if rec.rooms_source == ROOMS_AWAITING_CLOUD:
            return self._stale_guess(rec)
        if (
            rec.result == "cancelled"
            and rec.run_min == 0 and rec.sqft == 0
        ):
            # Cancelled before it cleaned anything: tracking saw it run in the
            # room for some seconds.
            return []
        imported = rec.last_cleaned_rooms
        if isinstance(imported, list) and imported:
            return [str(r) for r in imported if isinstance(r, str)]
        return None

    def latest_planned_order(
        self,
        region_map: dict[str, str],
        umf_regions: dict[str, str] | None = None,
    ) -> list[str] | None:
        """The rooms the most recent mission was to clean, in the order chosen in the
        app; None when the timeline has no plan.
        """
        effective_map = region_map if region_map else (umf_regions or {})
        latest = self.latest()
        if latest is None:
            return None
        timeline = latest.timeline
        if not isinstance(timeline, dict):
            return None
        upcoming = (timeline.get("plan") or {}).get("upcoming")
        if not upcoming:
            return None
        raw_rids = [self._extract_rid(r) for r in upcoming]
        rids: list[str] = [r for r in raw_rids if r]
        if not rids:
            return None
        return self._resolve_region_ids(rids, effective_map)

    def latest_mission_destination(
        self,
        region_map: dict[str, str],
        umf_regions: dict[str, str] | None = None,
    ) -> str | None:
        """The last room of the planned order; None for a mission of the whole home."""
        planned = self.latest_planned_order(region_map, umf_regions)
        return planned[-1] if planned else None

    def latest_room_coverage(
        self,
        region_map: dict[str, str],
        umf_regions: dict[str, str] | None = None,
    ) -> dict[str, float] | None:
        """{room: share cleaned, 0.0 to 1.0} of the rooms the most recent mission
        finished; None when the timeline has none.

        The robot sends `totalArea`, the union of all passes, only from the second
        pass on. For one pass `passArea` is the same thing.
        """
        effective_map = region_map if region_map else (umf_regions or {})
        latest = self.latest()
        if latest is None:
            return None
        coverage = room_coverage(latest)
        if not coverage:
            return None
        return {effective_map.get(rid, rid): frac for rid, frac in coverage.items()}

    def room_cleaning_history(
        self,
        region_map: dict[str, str] | None = None,
        umf_regions: dict[str, str] | None = None,
        regions_by_pmap: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, str]:
        """{room: when it was last cleaned}, over all records.

        Without `region_map` and `umf_regions` the rooms are named by their ids.
        """
        result: dict[str, str] = {}
        for room, end, _rec in self._room_ends(region_map, umf_regions, regions_by_pmap):
            if room not in result:
                result[room] = end
        return result

    def room_cleaning_history_by_mode(
        self,
        region_map: dict[str, str] | None = None,
        umf_regions: dict[str, str] | None = None,
        regions_by_pmap: dict[str, dict[str, str]] | None = None,
        default_mode: str | None = None,
    ) -> dict[str, dict[str, str]]:
        """room_cleaning_history() by what the robot did:
        `{room: {"vacuum": iso, "mop": iso}}`.

        A mission that did both counts for both. A record without a cleaning mode
        counts as `default_mode` (a Braava mops), else as vacuum.
        """
        result: dict[str, dict[str, str]] = {}
        for room, end, rec in self._room_ends(region_map, umf_regions, regions_by_pmap):
            mode = record_cleaning_mode(rec, default_mode) or "vacuum"
            kinds = ("vacuum", "mop") if mode == "vacuum_mop" else (mode,)
            entry = result.setdefault(room, {})
            for kind in kinds:
                entry.setdefault(kind, end)
        return result

    def _room_ends(
        self,
        region_map: dict[str, str] | None,
        umf_regions: dict[str, str] | None,
        regions_by_pmap: dict[str, dict[str, str]] | None,
    ) -> Any:
        """(room, when it was done, record) newest record first, for the
        room histories above."""
        effective_map = region_map if region_map else (umf_regions or {})
        for rec in reversed(self._records):
            ended_at = rec.ended_at
            # An imported file can hold anything here.
            if not ended_at or not isinstance(ended_at, str):
                continue
            rooms = self._record_room_names(rec, effective_map, regions_by_pmap) or []
            if not rooms:
                continue
            # Each room's own end where the timeline has it, else the mission's.
            own_end: dict[str, str] = {}
            times = self.record_region_times(rec)
            if times:
                rids = list(times)
                names = self._resolve_region_ids(
                    rids, effective_map, self._record_region_map(rec, regions_by_pmap)
                )
                for rid, name in zip(rids, names, strict=True):
                    end = (times.get(rid) or {}).get("ended_at")
                    if end and name not in own_end:
                        own_end[name] = end
            for room in rooms:
                yield room, own_end.get(room) or ended_at, rec

    @staticmethod
    def record_region_ids(rec: MissionRecord) -> list[str]:
        """The region ids one mission cleaned, in the order they were done.

        By id, for the per-room sensors: a name changes when the room is renamed in
        the app, and the sensor would lose its history.
        """
        ordered = MissionStore._timeline_cleaned_rids(rec)
        if ordered:
            return ordered

        cleaned = rec.rooms_cleaned
        if isinstance(cleaned, list):
            return [str(rid) for rid in cleaned if str(rid)]
        # Older records: every region with a time.
        durations = rec.room_durations_sec
        if isinstance(durations, dict):
            return [str(rid) for rid in durations if str(rid)]
        return []

    @staticmethod
    def record_region_times(rec: MissionRecord) -> dict[str, dict[str, Any]]:
        """When each cleaned region of one mission was done and how long it took:
        `{region id: {"ended_at": iso | None, "seconds": float | None}}`.

        Prime keeps both in the record; Classic takes them from the timeline. For a
        region without a time of its own the caller uses the mission's end.
        """
        rids = MissionStore.record_region_ids(rec)
        if not rids:
            return {}
        ended = rec.room_ended_at
        durations = rec.room_durations_sec
        if isinstance(ended, dict) or isinstance(durations, dict):
            ended = ended if isinstance(ended, dict) else {}
            durations = durations if isinstance(durations, dict) else {}
            return {
                rid: {
                    "ended_at": ended.get(rid) if isinstance(ended.get(rid), str) else None,
                    "seconds": (
                        float(durations[rid])
                        if isinstance(durations.get(rid), (int, float))
                        and not isinstance(durations.get(rid), bool)
                        else None
                    ),
                }
                for rid in rids
            }
        visits = record_region_visits(rec)
        result: dict[str, dict[str, Any]] = {}
        for rid in rids:
            visit = visits.get(rid) or {}
            end = visit.get("ended_at")
            seconds = visit.get("seconds")
            result[rid] = {
                "ended_at": (
                    datetime.fromtimestamp(end, tz=timezone.utc).isoformat()
                    if isinstance(end, (int, float)) else None
                ),
                "seconds": float(seconds) if seconds else None,
            }
        return result

    def region_last_cleaned(self) -> dict[str, str]:
        """{"<map id>/<region id>": when it was last done}.

        A record without a map is keyed by the region id alone; a caller looks up
        the full key first.

        Why: docs/development/missions.md#a-room-id-belongs-to-its-map
        """
        return {
            key: detail["ended_at"]
            for key, detail in self.region_last_cleaned_details().items()
        }

    def region_last_cleaned_details(self) -> dict[str, dict[str, Any]]:
        """region_last_cleaned() with the time it took:
        `{key: {"ended_at": iso, "seconds": float | None}}`.
        """
        return dict(self._region_index()[0])

    def region_typical_seconds(self) -> dict[str, dict[str, Any]]:
        """How long a region usually takes: `{key: {"seconds": median, "samples": n}}`
        over its newest TYPICAL_REGION_CLEANS cleans with a time of their own.

        All visits of a clean added up, without charging and the drives to and from
        the dock. Not split by cleaning mode.
        """
        return dict(self._region_index()[1])

    def _region_index(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """Both per-region views from one pass, kept for REGION_INDEX_TTL_S.

        Every per-room sensor reads this on each render, all together: nine rooms
        were nine passes over all records.
        """
        cache = self._region_index_cache
        now = time.monotonic()
        if (
            cache is not None
            and cache[0] == len(self._records)
            and now - cache[1] < REGION_INDEX_TTL_S
        ):
            return cache[2], cache[3]
        details, typical = self._build_region_index()
        self._region_index_cache = (len(self._records), now, details, typical)
        return details, typical

    def _build_region_index(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        result: dict[str, dict[str, Any]] = {}
        samples: dict[str, list[float]] = {}
        for rec in reversed(self._records):
            ended_at = rec.ended_at
            if not ended_at or not isinstance(ended_at, str):
                continue
            pmaps_info = rec.pmaps_info
            pmap_id = ""
            if isinstance(pmaps_info, list) and pmaps_info:
                first = pmaps_info[0] if isinstance(pmaps_info[0], dict) else {}
                pmap_id = str(first.get("pmap_id") or "")
            times = self.record_region_times(rec)
            for rid in self.record_region_ids(rec):
                key = f"{pmap_id}/{rid}" if pmap_id else rid
                own = times.get(rid) or {}
                seconds = own.get("seconds")
                bucket = samples.setdefault(key, [])
                if seconds and len(bucket) < TYPICAL_REGION_CLEANS:
                    bucket.append(float(seconds))
                if key in result:
                    continue
                result[key] = {
                    "ended_at": own.get("ended_at") or ended_at,
                    "seconds": seconds,
                }
        typical = {
            key: {"seconds": statistics.median(values), "samples": len(values)}
            for key, values in samples.items()
            if values
        }
        return result, typical

    def room_visit_counts(
        self,
        region_map: dict[str, str] | None = None,
        umf_regions: dict[str, str] | None = None,
        regions_by_pmap: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, int]:
        """How often each room was cleaned, over all records."""
        effective_map = region_map if region_map else (umf_regions or {})
        counts: dict[str, int] = {}
        for rec in self._records:
            for room in self._record_room_names(
                rec, effective_map, regions_by_pmap
            ) or []:
                counts[room] = counts.get(room, 0) + 1
        return counts

    def rooms_overdue_merged(
        self,
        config: dict[str, str] | None,
        now_iso: str,
        region_map: dict[str, str] | None = None,
        umf_regions: dict[str, str] | None = None,
        regions_by_pmap: dict[str, dict[str, str]] | None = None,
        gone: set[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Which rooms are overdue, for the sensor and `clean_overdue_rooms`.

        With a frequency set in the options a room is overdue as soon as it is
        exceeded ("configured"). Without one its own usual interval counts
        ("learned"), with a margin: at the mean itself half of all rooms would be
        overdue. Else it is listed as "insufficient_data" and never overdue.

        `overdue_factor` puts the worst first. Left out are rooms never cleaned and
        those in `gone`, which the map no longer has.
        """
        from .const import ROOM_SCHEDULE_INTERVALS

        health = self.room_coverage_health(
            now_iso, region_map=region_map, umf_regions=umf_regions,
            regions_by_pmap=regions_by_pmap,
        )
        config = config or {}
        result: dict[str, dict[str, Any]] = {}
        for room, info in health.items():
            if gone and room in gone:
                continue
            days_since = info["days_since_last"]
            freq_key = config.get(room)
            if freq_key in ROOM_SCHEDULE_INTERVALS:
                expected: float | None = ROOM_SCHEDULE_INTERVALS[freq_key]
                source = "configured"
                status = "overdue" if days_since > expected else "healthy"
            elif info["expected_interval_days"] is not None:
                expected = info["expected_interval_days"]
                source = "learned"
                status = info["status"]
            else:
                expected = None
                source = "insufficient_data"
                status = "insufficient_data"
            result[room] = {
                "days_since_last": days_since,
                "expected_interval_days": (
                    round(expected, 2) if expected is not None else None
                ),
                "source": source,
                "status": status,
                "overdue_factor": (
                    round(days_since / expected, 2)
                    if expected and expected > 0 else None
                ),
            }
        return result

    def room_coverage_health(
        self,
        now_iso: str,
        days: int = 90,
        significance_multiplier: float = 2.0,
        min_intervals: int = 3,
        region_map: dict[str, str] | None = None,
        umf_regions: dict[str, str] | None = None,
        regions_by_pmap: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Whether each room is cleaned as often as it usually is.

        A room is "overdue" when the time since its last clean is longer than its
        own mean interval of the last `days` days plus `significance_multiplier`
        standard deviations (without a deviation, 1.5 times the mean). With fewer
        than `min_intervals` intervals it is "insufficient_data".

        Compared with the room itself and not with a fixed number of days, since
        homes differ. {} when no room is known to have been cleaned.
        """
        cutoff = dt_util.now() - timedelta(days=days)
        effective_map = region_map if region_map else (umf_regions or {})
        visits_by_room: dict[str, list[str]] = {}
        for rec in self._records:
            ended_at = rec.ended_at
            rooms: list[str] = self._record_room_names(
                rec, effective_map, regions_by_pmap
            ) or []
            # An imported file can hold anything here.
            if not ended_at or not isinstance(ended_at, str) or not rooms:
                continue
            ended_dt = dt_util.parse_datetime(ended_at)
            if ended_dt is None:
                continue
            if ended_dt.tzinfo is None:
                ended_dt = ended_dt.replace(tzinfo=timezone.utc)
            if ended_dt < cutoff:
                continue
            for room in rooms:
                visits_by_room.setdefault(room, []).append(ended_at)

        now_dt = dt_util.parse_datetime(now_iso)
        result: dict[str, dict[str, Any]] = {}

        for room, last_clean_iso in self.room_cleaning_history(
            region_map, umf_regions, regions_by_pmap
        ).items():
            last_dt = dt_util.parse_datetime(last_clean_iso)
            if now_dt is None or last_dt is None:
                continue
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            days_since_last = (now_dt - last_dt).total_seconds() / 86400.0

            timestamps = sorted(visits_by_room.get(room, []))
            intervals: list[float] = []
            for i in range(len(timestamps) - 1):
                t1 = dt_util.parse_datetime(timestamps[i])
                t2 = dt_util.parse_datetime(timestamps[i + 1])
                if t1 is None or t2 is None:
                    continue
                gap_days = (t2 - t1).total_seconds() / 86400.0
                if gap_days > 0:
                    intervals.append(gap_days)

            if len(intervals) < min_intervals:
                result[room] = {
                    "days_since_last": round(days_since_last, 1),
                    "expected_interval_days": None,
                    "status": "insufficient_data",
                }
                continue

            mean_interval = statistics.mean(intervals)
            stdev_interval = (
                statistics.stdev(intervals) if len(intervals) >= 2 else 0.0
            )
            threshold = (
                mean_interval + significance_multiplier * stdev_interval
                if stdev_interval > 0
                else mean_interval * 1.5
            )
            status = "overdue" if days_since_last > threshold else "healthy"
            result[room] = {
                "days_since_last": round(days_since_last, 1),
                "expected_interval_days": round(mean_interval, 1),
                "status": status,
            }

        return result

    def presence_windows(self, days: int) -> list[MissionWindow]:
        """The gaps between missions, as times when nobody may have been home.
        `resulted_in_clean` when a completed mission began at its end.
        """
        records = self.query(days)
        if len(records) < 2:
            return []

        windows: list[MissionWindow] = []
        completed_starts: set[str] = {
            r.started_at for r in records
            if r.started_at and r.finished
        }

        for i in range(len(records) - 1):
            prev_end_str = records[i].ended_at or ""
            next_start_str = records[i + 1].started_at or ""
            prev_end = dt_util.parse_datetime(prev_end_str)
            next_start = dt_util.parse_datetime(next_start_str)
            if prev_end is None or next_start is None:
                continue
            # Make timezone-aware if needed
            if prev_end.tzinfo is None:
                prev_end = prev_end.replace(tzinfo=timezone.utc)
            if next_start.tzinfo is None:
                next_start = next_start.replace(tzinfo=timezone.utc)
            if next_start <= prev_end:
                continue
            duration_min = int((next_start - prev_end).total_seconds() / 60)
            resulted = next_start_str in completed_starts
            windows.append(MissionWindow(
                started_at=prev_end,
                ended_at=next_start,
                duration_min=duration_min,
                resulted_in_clean=resulted,
            ))
        return windows

    def clean_streak(self) -> int:
        """Return consecutive days ending today with at least one completed mission."""
        today = dt_util.now().date()
        completed_dates: set[date] = set()
        for r in self._records:
            if r.finished:
                dt = dt_util.parse_datetime(r.started_at or "")
                if dt:
                    completed_dates.add(dt_util.as_local(dt).date())
        # A day on which it has not cleaned yet does not break the streak; a whole
        # day missed does. So it may end today or yesterday.
        if not completed_dates:
            return 0

        day = today if today in completed_dates else today - timedelta(days=1)
        if day not in completed_dates:
            return 0

        streak = 0
        while day in completed_dates:
            streak += 1
            day -= timedelta(days=1)
        return streak

    def p75_area(self, days: int) -> float | None:
        """The 75th percentile of the area of the last `days` days: what a full clean
        covers here, whatever partial and failed ones did. None with fewer than 5
        missions with an area.
        """
        areas = [
            float(r.area_sqft)
            for r in self.query(days)
            if r.area_sqft is not None and r.area_sqft > 0
        ]
        if len(areas) < 5:
            return None
        return mission_statistics.upper_quartile(areas)

    def wear_rate_since_reset(
        self,
        reset_hr: int,
        reset_at: str | None,
        current_hr: int,
    ) -> float | None:
        """Return average bbrun hours consumed per day since the last part reset.

        Returns None when:
        - reset_at is unknown (reset never recorded or store was empty)
        - current_hr has not advanced beyond reset_hr (robot not yet used)
        - fewer than 3 days have elapsed since reset (insufficient baseline)
        - reset_at cannot be parsed

        Never returns a negative value.
        """
        if reset_at is None or current_hr <= reset_hr:
            return None
        try:
            reset_dt = dt_util.parse_datetime(reset_at)
        except (ValueError, TypeError):
            return None
        if reset_dt is None:
            return None
        if reset_dt.tzinfo is None:
            reset_dt = reset_dt.replace(tzinfo=timezone.utc)
        days_elapsed = (dt_util.utcnow() - reset_dt).total_seconds() / 86400
        if days_elapsed < 3:
            return None
        rate = (current_hr - reset_hr) / days_elapsed
        return round(max(0.0, rate), 2)

    @staticmethod
    def _merge_cloud_fields(
        local: MissionRecord,
        cloud: MissionRecord,
        allow_result_rewrite: bool = True,
    ) -> bool:
        """Take from the cloud's record what the local one does not know, and correct
        its result where the robot's messages are known to be wrong, once per
        mission. Returns whether anything changed.

        Results stay in the words of a local record: "error", not "error_battery".

        Why: docs/development/missions.md#the-cloud-fills-gaps-and-rarely-corrects
        """
        wrote = False
        already_corrected = bool(local.result_corrected_from_cloud)
        rewrite_allowed = allow_result_rewrite and not already_corrected

        if rewrite_allowed and cloud.error_code == 224 and local.result == "stuck":
            local.result = "error"
            local.result_corrected_from_cloud = True
            if local.error_code is None:
                local.error_code = 224
            wrote = True

        local_result = local.result
        by_count = (
            local_result == "cancelled"
            and bool(local.result_from_counters)
            and not _began_after(local, cloud)
        )

        if rewrite_allowed and cloud.result == "error_battery" and (
            by_count or local_result in FINISHED_RESULTS
        ):
            local.result = "error"
            local.result_corrected_from_cloud = True
            if local.error_code is None:
                local.error_code = cloud.error_code
            wrote = True

        elif (
            rewrite_allowed
            and by_count
            and (told := _adopted_result(cloud))[0] not in ("cancelled", "unknown")
        ):
            local.result, code = told
            local.result_corrected_from_cloud = True
            if local.error_code is None and code is not None:
                local.error_code = code
            wrote = True

        elif (
            rewrite_allowed
            and local_result in FINISHED_RESULTS
            # The words the archive calls cancelled, so the two agree.
            and _adopted_result(cloud)[0] == "cancelled"
        ):
            local.result = "cancelled"
            local.result_corrected_from_cloud = True
            wrote = True

        # The timeline was not there at the end; it settles by the same rule.
        # Why: docs/development/missions.md#stuck-carried-on-or-gave-up
        elif (
            rewrite_allowed
            and local_result == "stuck_and_abandoned"
            and recovered_after_stuck(cloud.events, local.stuck_at_ts)
        ):
            local.result = "stuck_and_resumed"
            local.self_recovered = True
            local.result_corrected_from_cloud = True
            wrote = True

        if local.cloud_duration_min is None and cloud.duration_min is not None:
            local.cloud_duration_min = cloud.duration_min
            wrote = True
        for name in _FROM_CLOUD:
            value = getattr(cloud, name)
            if value is not None and getattr(local, name) in (None, []):
                setattr(local, name, value)
                wrote = True
        return wrote

    @staticmethod
    def _backfill_area_sqft(local: MissionRecord) -> bool:
        """Take the cloud's area where none is known here, and with it the battery per
        m², which could not be worked out before. Returns whether it did.
        """
        if local.area_sqft is None and local.sqft is not None:
            local.area_sqft = local.sqft
            if local.battery_used_pct is not None:
                local.battery_used_pct_per_m2 = per_m2(local)
            return True
        return False

    # ── Unusual missions ───────────────────────────────────────────────────────

    def compute_rolling_stats(self, days: int = 30) -> dict[str, Any] | None:
        """What a mission of the last `days` days usually is: means and deviations of
        duration and area, mean recharge, 75th percentile of the dirt events. None
        with fewer than 20 missions.
        """
        records = self.query(days)
        return mission_statistics.usual_mission(
            [r.duration_min for r in records if r.duration_min is not None],
            [r.area_sqft for r in records if r.area_sqft is not None],
            [r.recharge_min for r in records if r.recharge_min is not None],
            [r.dirt for r in records if r.dirt is not None],
        )

    @staticmethod
    def compute_archive_stats(records: list[MissionRecord]) -> dict[str, Any] | None:
        """compute_rolling_stats() for the missions of the cloud's archive.

        The baseline while the local store has fewer than 20 missions. The
        area is the cloud's `sqft`, and no recharge time is known, so its
        mean is 0. None with fewer than 20 completed missions.
        """
        completed = [
            r for r in records if r.result in ("completed", "cancelled_by_user")
        ]
        return mission_statistics.usual_mission(
            [r.duration_min for r in completed if r.duration_min is not None],
            [r.sqft for r in completed if r.sqft is not None],
            [],
            [r.dirt for r in completed if r.dirt is not None],
        )

    def anomaly_reason(
        self,
        record: MissionRecord,
        stats: dict[str, Any],
        profile: RobotProfile | None = None,
    ) -> str | None:
        """Why a mission is unusual, or None. The first that fits:

        1. "obstacle_or_blockage": slow and with little area
        2. "excessive_recharge": recharged unusually long
        3. "dirt_spike": an extreme number of dirt events
        4. "incomplete_coverage": little area for this model, only while there are
           no figures of its own

        An error and `nPicks` are not in here: they are facts of their own, not
        competing explanations.
        """
        dur   = record.duration_min
        area  = record.area_sqft
        rch   = record.recharge_min
        dirt  = record.dirt

        # 1 — struggling: slow AND low coverage
        if (
            dur is not None
            and stats["duration_std"] > 0
            and dur > stats["duration_mean"] + 2 * stats["duration_std"]
            and area is not None
            and stats["area_mean"] is not None
            and stats["area_std"] > 0
            and area < stats["area_mean"] - stats["area_std"]
        ):
            return "obstacle_or_blockage"

        # 2 — excessive recharge
        if rch is not None and rch > stats["recharge_mean"] + 120:
            return "excessive_recharge"

        # 3 — extreme dirt spike
        if (
            dirt is not None
            and stats["dirt_p75"] is not None
            and stats["dirt_p75"] > 0
            and dirt > stats["dirt_p75"] * 2.5
        ):
            return "dirt_spike"

        # 4 — against the model's usual area, only without figures of its own:
        # with them, a single room sent on purpose would count as unusual.
        if profile is not None and area is not None and stats["area_mean"] is None:
            typical = profile.typical_coverage_sqft
            if typical is not None and typical > 0:
                typical_m2 = typical * SQFT_TO_M2
                if area * SQFT_TO_M2 < typical_m2 * 0.4:
                    return "incomplete_coverage"

        return None

    def is_anomalous(
        self,
        record: MissionRecord,
        stats: dict[str, Any],
        profile: RobotProfile | None = None,
    ) -> bool:
        """Whether a mission is unusual; anomaly_reason() says why."""
        return self.anomaly_reason(record, stats, profile) is not None

    @property
    def consecutive_anomalous(self) -> int:
        """How many of the most recent missions in a row are unusual; 0 without
        figures to compare with.
        """
        stats = self.compute_rolling_stats()
        if stats is None:
            stats = self.archive_baseline
        if stats is None:
            return 0
        count = 0
        for record in reversed(self._records):
            if self.is_anomalous(record, stats):
                count += 1
            else:
                break
        return count

    def backfill_from_cloud(
        self,
        cloud_records: list[MissionRecord],
        tolerance_sec: int = 120,
    ) -> BackfillResult:
        """Complete the records with what the cloud's history says of them.

        Pairs by the end (within `tolerance_sec`), else by the start
        (_cloud_twin_of). What is missing is taken for every pair. The times are
        corrected only where the local start was lost.

        Why: docs/development/missions.md#the-clouds-times-replace-a-lost-start
        """
        if not cloud_records or not self._records:
            return BackfillResult(corrected=0, enriched=0)

        # Build index of cloud records keyed by end timestamp for O(1) lookup.
        cloud_by_end: dict[int, MissionRecord] = {}
        for cr in cloud_records:
            if cr.end_ts is not None:
                cloud_by_end.setdefault(cr.end_ts, cr)

        corrected = 0
        enriched = 0
        for local in self._records:
            ended_str = local.ended_at or ""
            if not ended_str:
                continue
            try:
                ended_dt = datetime.fromisoformat(ended_str)
            except (ValueError, TypeError):
                continue
            if ended_dt.tzinfo is None:
                ended_dt = ended_dt.replace(tzinfo=timezone.utc)
            local_end_ts = int(ended_dt.timestamp())

            # Find nearest cloud record within tolerance
            best_cr: MissionRecord | None = None
            best_delta = tolerance_sec + 1
            for cloud_ts, cr in cloud_by_end.items():
                delta = abs(cloud_ts - local_end_ts)
                if delta <= tolerance_sec and delta < best_delta:
                    best_delta = delta
                    best_cr = cr

            twin_only = False
            if best_cr is None:
                best_cr = self._cloud_twin_of(local, cloud_records, tolerance_sec)
                if best_cr is None:
                    continue
                # Only the start agrees: the fields are taken, the robot's own
                # times stay, unless Home Assistant never saw the end.
                twin_only = True
                if _take_cloud_end(local, best_cr.end_ts or 0):
                    enriched += 1

            cloud_start, cloud_end = best_cr.start_ts, best_cr.end_ts
            if not cloud_start or not cloud_end:
                continue

            new_started = datetime.fromtimestamp(cloud_start, tz=timezone.utc)
            new_ended = datetime.fromtimestamp(cloud_end, tz=timezone.utc)

            # Only correct if timestamps differ meaningfully (>5 min)
            old_started_str = local.started_at or ""
            try:
                old_started = datetime.fromisoformat(old_started_str)
                if old_started.tzinfo is None:
                    old_started = old_started.replace(tzinfo=timezone.utc)
                delta_start = abs((new_started - old_started).total_seconds())
            except (ValueError, TypeError):
                delta_start = float("inf")

            merge_wrote = self._merge_cloud_fields(local, best_cr)

            # Not tied to the times below: the area is missing on missions with
            # right times too.
            area_wrote = self._backfill_area_sqft(local)

            if merge_wrote or area_wrote:
                enriched += 1
            if twin_only:
                continue

            terminal = self.is_terminal_result(local.result)
            # The sign of a lost start; such a record is corrected although its
            # result is settled.
            degenerate_980 = (
                local.started_at == local.ended_at
                or not local.duration_min
            )

            # Only correct timestamps when they differ meaningfully (> 5 min).
            if delta_start < 300:
                continue
            if terminal and not degenerate_980:
                continue

            new_duration = max(0, round(
                (new_ended - new_started).total_seconds() / 60
            ))
            new_id = f"m_{int(new_started.timestamp())}"

            local.started_at   = new_started.isoformat()
            local.ended_at     = new_ended.isoformat()
            local.duration_min = new_duration
            local.id           = new_id

            corrected += 1
            _LOGGER.debug(
                "MissionStore backfill: corrected %s → started_at=%s "
                "duration=%dmin (was %s, delta=%.0fs)",
                new_id, new_started.isoformat(),
                new_duration, old_started_str, delta_start,
            )

        if corrected or enriched:
            _LOGGER.info(
                "MissionStore backfill: corrected=%d timestamp(s), enriched=%d record(s)",
                corrected, enriched,
            )
        return BackfillResult(corrected=corrected, enriched=enriched)

    def adopt_missing_from_cloud(
        self,
        cloud_records: list[MissionRecord],
        *,
        now_ts: float | None = None,
        tolerance_sec: int = 120,
        settle_sec: int = ADOPT_SETTLE_SEC,
        since_ts: float | None = None,
    ) -> int:
        """Record the cloud's missions that were never recorded here. Returns how
        many. Does not save.

        `since_ts` is when the entry was created: without it, a store that lost its
        first missions would never get them back. Fields only a running mission has
        stay empty, and no completion event is fired.

        Why: docs/development/missions.md#missions-nobody-saw-are-taken-from-the-cloud
        """
        if not cloud_records:
            return 0
        local_ends: list[float] = []
        # For the cloud missions whose end the local record does not share.
        local_spans: list[tuple[tuple[float, float], bool]] = []
        for local in self._records:
            parsed = dt_util.parse_datetime(str(local.ended_at or ""))
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                local_ends.append(parsed.timestamp())
            span = _span(local)
            if span is not None and not _is_cloud_record(local):
                local_spans.append((span, bool(local.end_unknown)))
        floors = [min(local_ends)] if local_ends else []
        if since_ts is not None:
            floors.append(float(since_ts))
        if not floors:
            return 0
        horizon = min(floors)
        now = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts

        adopted = 0
        for cloud in cloud_records:
            start, end = cloud.start_ts, cloud.end_ts
            if start is None or end is None:
                continue
            if end < start or end < horizon or now - end < settle_sec:
                continue
            if any(abs(end - known) <= tolerance_sec for known in local_ends):
                continue
            if any(
                _local_has_cloud_twin(span, start, end, end_unknown=unknown)
                for span, unknown in local_spans
            ):
                continue
            result, error_code = _adopted_result(cloud)
            record = MissionRecord(
                id=f"m_{start}",
                started_at=datetime.fromtimestamp(start, tz=timezone.utc).isoformat(),
                ended_at=datetime.fromtimestamp(end, tz=timezone.utc).isoformat(),
                duration_min=max(0, round((end - start) / 60)),
                result=result,
                initiator=cloud.initiator or "none",
                error_code=error_code,
                source="cloud",
            )
            self._merge_cloud_fields(record, cloud)
            self._backfill_area_sqft(record)
            if not self.append_validated(record):
                continue
            local_ends.append(float(end))
            adopted += 1
            _LOGGER.info(
                "MissionStore: recorded mission %s from the cloud -- it ended "
                "without a local record", record.id,
            )
        if adopted:
            # latest() is the last one, and an adopted mission can be older.
            self._records.sort(key=lambda r: str(r.ended_at or ""))
            self._region_index_cache = None
        return adopted

    def _cloud_twin_of(
        self,
        local: MissionRecord,
        cloud_records: list[MissionRecord],
        tolerance_sec: int,
    ) -> MissionRecord | None:
        """The cloud record of the mission `local` covers, found by its start.

        Only when no other local record has its end or its start: the parts of a
        900-series mission share one start, and the area of the whole mission must
        not go into each.
        """
        if _is_cloud_record(local):
            return None
        span = _span(local)
        if span is None:
            return None
        others = [
            other_span
            for other in self._records
            if other is not local
            and not _is_cloud_record(other)
            and (other_span := _span(other)) is not None
        ]
        best: MissionRecord | None = None
        best_delta = float("inf")
        for cr in cloud_records:
            start, end = cr.start_ts, cr.end_ts
            if start is None or end is None:
                continue
            if not _local_has_cloud_twin(
                span, start, end, end_unknown=bool(local.end_unknown),
            ):
                continue
            if any(
                abs(end - o_end) <= tolerance_sec
                or abs(start - o_start) <= SAME_MISSION_TOLERANCE_SEC
                for o_start, o_end in others
            ):
                continue
            delta = abs(start - span[0])
            if delta < best_delta:
                best, best_delta = cr, delta
        return best

    async def async_backfill_statistics(
        self,
        hass: HomeAssistant,
        entry_id: str,
        robot_name: str,
    ) -> None:
        """Write area, duration and number of completed missions of all records into
        Home Assistant's long-term statistics.

        The same start replaces the entry already there, so it can run at every
        setup. Without a recorder it does nothing: the import raises KeyError then.
        """
        if "recorder" not in hass.config.components:
            _LOGGER.debug(
                "MissionStore: recorder not set up -- skipping statistics backfill"
            )
            return
        try:
            from homeassistant.components.recorder.statistics import (
                async_add_external_statistics,
            )
            from homeassistant.components.recorder.models import (
                StatisticData,
                StatisticMetaData,
            )
            # Home Assistant 2026.11 requires `mean_type`; 2025.5 does not have the
            # enum. Read at run time, since an import fails the type check on one of
            # the two. 0 is NONE.
            _models = importlib.import_module(
                "homeassistant.components.recorder.models"
            )
            _mean_type_none: Any = getattr(_models, "StatisticMeanType", None)
            _mean_type_none = (
                _mean_type_none.NONE if _mean_type_none is not None else 0
            )
        except ImportError:
            _LOGGER.debug(
                "MissionStore: recorder not available -- skipping statistics backfill"
            )
            return

        import inspect as _inspect

        async def _import_stats(meta: Any, stats: Any) -> None:
            """Call async_add_external_statistics, handling both sync and async variants."""
            result = async_add_external_statistics(hass, meta, stats)
            if _inspect.isawaitable(result):
                await result

        # Only the fields this Home Assistant knows: newer ones require `mean_type`
        # and `unit_class`, older ones reject `unit_class` and write nothing.
        _known_fields = set(getattr(StatisticMetaData, "__annotations__", {}))

        def _make_meta(name: str, statistic_id: str, unit: str | None) -> Any:
            fields: dict[str, Any] = {
                "has_mean": False,
                "has_sum": True,
                "mean_type": _mean_type_none,   # 0 = NONE (no mean)
                "name": name,
                "source": source,
                "statistic_id": statistic_id,
                "unit_class": None,
                "unit_of_measurement": unit,
            }
            # A TypedDict is a dict: the filtered one is the metadata.
            return {k: v for k, v in fields.items() if k in _known_fields}

        if not self._records:
            return

        # One entry per hour with a running total: Home Assistant shows
        # `sum - previous sum`, and of two entries with one start one is lost.
        per_hour: dict[Any, list[float]] = {}   # bucket -> [area, duration, completed, has_area]
        for r in self._records:
            started_str = r.started_at or ""
            if not started_str:
                continue
            try:
                started_dt = dt_util.parse_datetime(started_str)
                if started_dt is None:
                    continue
                if started_dt.tzinfo is None:
                    started_dt = started_dt.replace(tzinfo=timezone.utc)
                bucket = started_dt.replace(minute=0, second=0, microsecond=0)
            except (ValueError, TypeError):
                continue
            slot = per_hour.setdefault(bucket, [0.0, 0.0, 0.0, 0.0])
            area_sqft = r.area_sqft
            if area_sqft is not None:
                slot[0] += round(float(area_sqft) * SQFT_TO_M2, 2)
                slot[3] = 1.0
            slot[1] += float(r.duration_min or 0)
            slot[2] += 1.0 if r.finished else 0.0

        area_stats: list[StatisticData] = []
        duration_stats: list[StatisticData] = []
        completion_stats: list[StatisticData] = []
        area_total = duration_total = completion_total = 0.0
        for bucket in sorted(per_hour):
            area, duration, completed, has_area = per_hour[bucket]
            if has_area:
                area_total = round(area_total + area, 2)
                area_stats.append(StatisticData(start=bucket, state=area, sum=area_total))
            duration_total += duration
            duration_stats.append(StatisticData(start=bucket, state=duration, sum=duration_total))
            completion_total += completed
            completion_stats.append(StatisticData(start=bucket, state=completed, sum=completion_total))

        source = "roomba_plus"

        # A statistic id allows only lower case, digits and underscores.
        safe_entry_id = entry_id.lower()

        if area_stats:
            await _import_stats(
                _make_meta(f"{robot_name} \u2014 Area cleaned", f"{source}:{safe_entry_id}_area_cleaned_m2", "m\u00b2"),
                area_stats,
            )

        if duration_stats:
            await _import_stats(
                _make_meta(f"{robot_name} \u2014 Mission duration", f"{source}:{safe_entry_id}_mission_duration_min", "min"),
                duration_stats,
            )

        if completion_stats:
            await _import_stats(
                _make_meta(f"{robot_name} \u2014 Missions completed", f"{source}:{safe_entry_id}_missions_completed", "missions"),
                completion_stats,
            )

        _LOGGER.debug(
            "MissionStore: statistics backfill complete for %s "
            "(%d area, %d duration, %d completion points)",
            entry_id,
            len(area_stats),
            len(duration_stats),
            len(completion_stats),
        )
