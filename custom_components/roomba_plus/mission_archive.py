"""The missions of a Classic robot as the iRobot cloud keeps them.

The mission store holds what this integration saw; the cloud's history
goes further back and knows missions that left no local record. The
archive keeps up to `MAX_RECORDS` of them as `MissionRecord`s, with the
figures the sensors and events read, and what the cloud says of the course
of the mission: its timeline (plan, rooms, crossings, errors, emptyings),
the map it ran on and the Wi-Fi readings. The timeline is stored as it
came, never as extracts of it: a new reader finds old missions there too,
and a mistake in reading it can be put right later (#348).

It is filled in three ways: `async_initial_load()` once in the background,
paging back through the cloud's history; `async_delta_update()` with every
record the cloud coordinator reads, again for stored missions; and `async_load()` from the file
`.storage/roomba_plus_mission_archive_{entry_id}`. The file has the newest
mission first and keeps the keys it always had
(`mission_record.MissionRecord.to_archive`), so an older version still
reads it. The events an older version kept of some missions become their
timeline; its extracts are left out.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from roombapy_prime import RestClientError
from roombapy_prime.models.mission_history import MissionHistoryEntry

from .const import ROOM_EVENT_DONE_STATUSES
from .mission_record import MissionRecord
from .mission_rules import classify_mission_result, fin_events_in_order

if TYPE_CHECKING:
    from roombapy_prime import ClassicRestClient

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY_PREFIX = "roomba_plus_mission_archive"
MAX_RECORDS = 800          # FIFO cap — about 2 years at 1 mission/day
_INITIAL_LOAD_BATCH = 100  # records per /missionhistory page
_RATE_LIMIT_SLEEP = 2.0    # seconds between pagination requests
#: The only page size measured with the paging parameters (980, i7).
_MEASURED_PAGE_SIZE = 10
#: Upper bound on pages per paging-back run. Every page that does not end
#: the run stores at least one mission, so MAX_RECORDS at the measured
#: page size bounds it already; this is the belt to that.
_MAX_PAGE_BACK_PAGES = 100
#: Event types whose start ends the current room visit when capping a
#: constant mission-end `ets` on older cloud captures (matches room_times).
_VISIT_BOUNDARY_TYPES: frozenset[str] = frozenset(
    {"room", "travel", "charge", "evac"}
)


# ── Helpers (pure functions, no HA imports needed) ─────────────────────────

def _ts_to_iso(unix_ts: Any) -> str | None:
    """Convert a Unix timestamp (int or float) to ISO 8601 UTC string."""
    if not unix_ts:
        return None
    try:
        return datetime.fromtimestamp(int(unix_ts), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _visits_in_order(room_visits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """room_visits oldest first. Records archived before 4.2.16 hold them
    in the cloud's order, which is newest first (see
    mission_rules.fin_events_in_order)."""
    return sorted(room_visits, key=lambda visit: _safe_int(visit.get("ts")))


def _safe_int(val: Any, default: int = 0) -> int:
    """Convert val to int, returning default on TypeError/ValueError.

    For firmware versions where a
    field expected to be numeric arrives as a string (e.g. 'channel_6',
    '45m') or is unexpectedly None.
    """
    if val is None:
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _valid_ets(val: Any, ts: int) -> int | None:
    """Return val as int when it is a finite numeric timestamp >= ts."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if not math.isfinite(val):
        return None
    ets = int(val)
    return ets if ets >= ts else None


def _known_int(val: Any) -> int | None:
    """`val` as int, a 0 included; None when missing or not a number."""
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _known_float(val: Any) -> float | None:
    """`val` as a number, a 0 included; None when missing or none."""
    if isinstance(val, int):
        return val
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _of_type[T](val: Any, kind: type[T]) -> T | None:
    """`val` when it is a non-empty `kind`, else None."""
    return val if val and isinstance(val, kind) else None


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Convert val to float, returning default on TypeError/ValueError."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _without_repeats(records: list[MissionRecord]) -> list[MissionRecord]:
    """The records with each mission number once, the first of each kept.

    Before 2.8.6 a refresh could store its window again, so an old file
    holds copies. A record without a number is never taken for one."""
    seen: set[int | None] = set()
    kept: list[MissionRecord] = []
    for record in records:
        if record.number is not None and record.number in seen:
            continue
        seen.add(record.number)
        kept.append(record)
    return kept


def _room_visits(fin_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each room event's room and start, with its end where one is known.

    The end is the event's own `ets`, but never later than the next
    room, drive, recharge or emptying: older captures repeat the end of
    the mission on every event. One that starts in the same second does
    not end the visit."""
    visits: list[dict[str, Any]] = []
    for idx, event in enumerate(fin_events):
        rid, start = _event_rid(event), _safe_int(event.get("ts"))
        if not rid or not start:
            continue
        ends = [_valid_ets(event.get("ets"), start)]
        for later in fin_events[idx + 1:]:
            if later.get("type") in _VISIT_BOUNDARY_TYPES and (
                later_start := _valid_ets(later.get("ts"), start + 1)
            ):
                ends.append(later_start)
                break
        known = [end for end in ends if end is not None]
        visits.append(
            {"rid": rid, "ts": start, **({"ets": min(known)} if known else {})}
        )
    return visits


def _event_rid(event: dict[str, Any]) -> str:
    """The region id of a room event; empty for any other event."""
    if event.get("type") != "room":
        return ""
    return str((event.get("room") or {}).get("rid") or "")


def _rooms_completed(fin_events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The passes and the size of each finished room, by region id.

    `area` is the size of the room, which the dirt index divides by;
    `totalArea` counts the floor of every pass."""
    return {
        rid: {
            "passes": _safe_int(event["room"].get("passCount")),
            "area": _safe_float(event["room"].get("area")),
        }
        for event in fin_events
        if (rid := _event_rid(event))
        and event["room"].get("status") in ROOM_EVENT_DONE_STATUSES
    }


def _count(reported: int | None, fin_events: list[dict[str, Any]], event: str) -> int | None:
    """The robot's own count; without one, its events, and without those
    nothing is known."""
    if reported is not None or not fin_events:
        return reported
    return sum(1 for ev in fin_events if ev.get("type") == event)


def mission_from_history(raw: dict[str, Any]) -> MissionRecord:
    """A record of the cloud's Classic `/missionhistory`, as a mission.

    roombapy-prime knows the names iRobot gives the fields. The timeline
    and the start command are stored as the cloud sends them, so they
    come from the entry's `raw`. A figure that is missing or no number
    stays unknown; a 0 is a 0."""
    entry = MissionHistoryEntry.from_json(raw)
    lasted, done_after = _known_int(entry.duration_m), _known_int(entry.minutes_done)
    timeline = _of_type(entry.raw.get("timeline"), dict)
    fin_events = fin_events_in_order(timeline)
    bars = entry.wifi_bars_percent
    return MissionRecord(
        id=f"c_{_safe_int(entry.start_time) or _safe_int(entry.timestamp)}",
        # Read as the archive's own checks for a known mission read it.
        number=_safe_int(entry.raw.get("nMssn")) or None,
        started_at=_ts_to_iso(entry.start_time),
        ended_at=_ts_to_iso(entry.timestamp),
        duration_min=lasted if done_after is None else lasted or done_after,
        run_min=_known_int(entry.minutes_running),
        sqft=_known_float(entry.square_feet_covered),
        dirt=_known_int(entry.number_of_dirt_detects),
        wifi_channel=entry.wifi_channel,
        result=classify_mission_result(entry.raw),
        error_code=entry.end_error_code or None,
        initiator=entry.initiator or "none",
        room_visits=_room_visits(fin_events),
        rooms_completed=_rooms_completed(fin_events),
        recharge_count=_count(entry.number_of_recharges, fin_events, "charge"),
        evac_count=_count(_known_int(entry.number_of_evacuations), fin_events, "evac"),
        cloud_id=entry.mission_id or None,
        paused_min=_known_int(entry.minutes_paused),
        cloud_recharge_min=_known_int(entry.minutes_charging),
        # Stored strongest first, as the robot sends them (WL_BARS_MAX).
        wifi_bars=[bars[n] for n in sorted(bars, reverse=True)] if bars else None,
        # Region ids are only unique within one map.
        pmaps_info=[
            {"pmap_id": m.map_id, "pmapv_id": m.map_version} for m in entry.maps
        ] or None,
        timeline=timeline,
        docked_at_start=(
            entry.docked_at_start if isinstance(entry.docked_at_start, bool) else None
        ),
        command=_of_type(entry.raw.get("cmd"), dict),
    )


# ── MissionArchive ─────────────────────────────────────────────────────────

class MissionArchive:
    """Up to `MAX_RECORDS` missions of the cloud's history.

    Used from the event loop only."""

    def __init__(self, records: Iterable[MissionRecord] = ()) -> None:
        """`records`: missions to start with, oldest first."""
        self._records: list[MissionRecord] = []     # newest first, as in the file
        # The numbers of the stored missions, to tell a new one.
        self._archived_nmssns: set[int] = set()
        # Highest nMssn seen — used by sensors and REST API
        self._last_nMssn: int = 0
        # v2.8.6 — startTime of the record that set the current
        # _last_nMssn high-water mark. Needed to tell apart a genuine
        # counter reset (a chronologically NEWER mission reporting a
        # lower nMssn) from an ordinary re-delivery of an already-archived
        # OLDER record (same or older startTime) — nMssn value comparison
        # alone cannot distinguish these (see async_delta_update).
        self._last_nMssn_start_ts: int = 0
        # Set to True once the initial load completes
        self._initial_load_done: bool = False
        # 4.3.0b4 — set once paging back behind the first page has finished
        # (see _async_page_back). Absent from archives written before, so
        # those page back once.
        self._paged_back_done: bool = False
        # Whether the copies an old file can hold were looked for
        # (_without_repeats); asked once per archive.
        self._dedup_v1_done: bool = False
        # v2.9.0 (J) — CUMULATIVE-SQFT ACCUMULATOR. Summing the area of
        # the CURRENTLY-held records undercounts on any robot with
        # more than MAX_RECORDS (800) lifetime missions: _append()'s FIFO
        # trim permanently discards the oldest record (and its sqft
        # contribution) once the cap is exceeded, which would make a
        # live-recomputed sum DECREASE over time as old missions age out —
        # the opposite of what a lifetime total should ever do. This field
        # is incremented once per newly-archived mission, BEFORE any FIFO
        # trim happens, so evicted records' area is never lost. Persisted
        # across restarts; never recomputed from the current records.
        self._cumulative_sqft: float = 0.0
        for record in records:
            self._add(record)

    # ── Persistence ───────────────────────────────────────────────────────

    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Load persisted archive from hass.storage."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("MissionArchive: no persisted data for %s", entry_id)
            return
        try:
            self._records = [
                MissionRecord.from_archive(entry)
                for entry in data.get("derived") or [] if isinstance(entry, dict)
            ]
            self._adopt_events(data.get("raw"))
            self._dedup_v1_done = bool(data.get("dedup_v1_done", False))
            dedup_ran = not self._dedup_v1_done
            if dedup_ran:
                held = len(self._records)
                self._records = _without_repeats(self._records)
                self._dedup_v1_done = True
                if removed := held - len(self._records):
                    _LOGGER.warning(
                        "MissionArchive: removed %d duplicate mission(s) for %s, "
                        "left by a version before 2.8.6",
                        removed, entry_id,
                    )
            self._last_nMssn = int(data.get("last_nMssn", 0))
            self._last_nMssn_start_ts = int(data.get("last_nMssn_start_ts", 0))
            self._initial_load_done = bool(data.get("initial_load_done", False))
            self._paged_back_done = bool(data.get("paged_back_done", False))
            self._archived_nmssns = {
                r.number for r in self._records if r.number is not None
            }

            # v2.8.6 — one-time migration seed for installations upgrading
            # from a version that didn't persist last_nMssn_start_ts at
            # all (it would load as 0 above). Without this, the very
            # first async_delta_update() call after upgrade would see
            # last_nMssn_start_ts=0, making is_chronologically_newer
            # trivially True for any genuinely-new-but-older gap-filler
            # record (start_ts > 0 alone), reintroducing the exact
            # false-positive this version fixes for one cycle. Seed from
            # whichever currently-held record actually has
            # last_nMssn — self-healing after that.
            if (
                "last_nMssn_start_ts" not in data
                and self._last_nMssn
            ):
                self._last_nMssn_start_ts = next(
                    (
                        r.start_ts or 0 for r in self._records
                        if r.number == self._last_nMssn
                    ),
                    0,
                )

            # v2.9.0 (J) — load the persisted accumulator, or SEED it once
            # from whatever's currently held if this is the first load
            # after the feature was added (existing installations already
            # have up to MAX_RECORDS archived — starting the accumulator
            # at 0.0 would undercount for a long time until enough NEW
            # missions accumulate to "catch up", which is worse than the
            # old live-recompute behaviour it's meant to replace).
            if "cumulative_sqft" in data:
                self._cumulative_sqft = float(data["cumulative_sqft"] or 0.0)
            else:
                self._cumulative_sqft = sum(r.sqft or 0.0 for r in self._records)
                _LOGGER.debug(
                    "MissionArchive: seeded cumulative_sqft=%.0f from %d "
                    "already-archived record(s) (one-time migration)",
                    self._cumulative_sqft, len(self._records),
                )

            _LOGGER.debug(
                "MissionArchive: loaded %d record(s) (last_nMssn=%d) for %s",
                len(self._records), self._last_nMssn, entry_id,
            )
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            _LOGGER.warning(
                "MissionArchive: failed to load — %s; starting empty", exc
            )
            self._records = []
            self._last_nMssn = 0
            self._last_nMssn_start_ts = 0
            self._cumulative_sqft = 0.0
            return

        if dedup_ran:
            # Persist immediately rather than waiting for the next natural
            # save — otherwise an unlucky restart before the next mission
            # completes would re-run the dedup scan (harmless, but pointless)
            # and, more importantly, would leave the corrupted file on disk
            # for longer than necessary.
            await self.async_save(hass, entry_id)

    def _adopt_events(self, events: Any) -> None:
        """The events older versions kept beside the missions that did not
        end normally, by mission number, as the timeline of the mission."""
        left = dict(events) if isinstance(events, dict) else {}
        for record in self._records:
            kept = left.pop(str(record.number), None)
            if kept and record.timeline is None:
                record.timeline = {"finEvents": kept}

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Persist current archive to hass.storage."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save({
            "version": STORAGE_VERSION,
            "last_nMssn": self._last_nMssn,
            "last_nMssn_start_ts": self._last_nMssn_start_ts,
            "initial_load_done": self._initial_load_done,
            "paged_back_done": self._paged_back_done,
            "dedup_v1_done": self._dedup_v1_done,
            "derived": [r.to_archive() for r in self._records],
            "cumulative_sqft": self._cumulative_sqft,
        })

    # ── Initial load (background task) ────────────────────────────────────

    async def async_initial_load(
        self,
        cloud_api: "ClassicRestClient",
        blid: str,
        hass: HomeAssistant,
        entry_id: str,
    ) -> None:
        """One-time back-fill of the cloud mission history, in two parts.

        1. THE FIRST PAGE -- the Classic request the regular refresh makes
           (get_mission_history()): the cloud's recent window, stored
           newest-first. Marks the initial load done.
        2. PAGING BACK from the oldest stored mission
           (_async_page_back()), which appends older missions behind it.
           Marks `paged_back_done`.

        WHY TWO PARTS (4.3.0b4). Up to 4.3.0b3 the whole load paged with the
        Classic `count`/`before` parameters. A 980 and an i7 both ignore
        them and answer every page with the same recent window -- the
        load only ever stored that window (the "page with nothing new"
        rule below kept it to two requests). `maxReports` and
        `exclusiveStartTimestamp` do page on both robots, so step 2 uses
        those. Step 2 also runs,
        once, for an archive whose first load finished under an older
        version: it lacks `paged_back_done`.

        THE FIRST PAGE IS USUALLY IN ALREADY. The cloud coordinator's first
        refresh runs before this task and hands its window to
        async_delta_update(): the same request, since the cloud ignores
        `count`. With that window stored, step 1 only marks the load done;
        asking again fetched the same records and skipped every one. It
        still asks when the refresh brought nothing, for instance because
        the cloud failed at that moment.

        Runs as a background task; handles failures itself.
        """
        if not self._initial_load_done and self._records:
            self._initial_load_done = True
            await self.async_save(hass, entry_id)
            _LOGGER.info(
                "MissionArchive: initial load for %s taken from the first cloud "
                "refresh — %d records (last_nMssn=%d)",
                entry_id, len(self._records), self._last_nMssn,
            )
        elif not (self._initial_load_done and self._records):
            await self._async_first_page(cloud_api, blid, hass, entry_id)
        if self._initial_load_done and not self._paged_back_done:
            await self._async_page_back(cloud_api, blid, hass, entry_id)

    async def _async_first_page(
        self,
        cloud_api: "ClassicRestClient",
        blid: str,
        hass: HomeAssistant,
        entry_id: str,
    ) -> None:
        """The cloud's recent window, stored newest-first."""
        _LOGGER.info("MissionArchive: starting initial load for %s", entry_id)
        try:
            batch = await cloud_api.get_mission_history(blid, count=_INITIAL_LOAD_BATCH)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning(
                "MissionArchive: initial load failed for %s — %s", entry_id, exc
            )
            batch = []

        mission_records = (
            [r for r in batch if isinstance(r, dict)] if isinstance(batch, list) else []
        )
        # Oldest first, so each _append() (which prepends) leaves the
        # archive newest-first. By start time, not by the cloud's order:
        # the i3+ capture is newest-first, and nothing promises that.
        mission_records.sort(key=lambda r: _safe_int(r.get("startTime")))
        skipped = 0
        seen: set[tuple[Any, Any]] = set()
        for raw in mission_records:
            key = (raw.get("nMssn"), raw.get("startTime"))
            n = _safe_int(raw.get("nMssn"))
            if key in seen or (n and n in self._archived_nmssns):
                skipped += 1
                continue
            seen.add(key)
            self._append(raw)

        self._initial_load_done = True
        await self.async_save(hass, entry_id)
        _LOGGER.info(
            "MissionArchive: initial load complete for %s — %d records stored "
            "(%d skipped, last_nMssn=%d)",
            entry_id, len(self._records), skipped, self._last_nMssn,
        )

    def _oldest_start(self) -> int | None:
        """The start time (Unix seconds) of the oldest stored mission."""
        return min(
            (start for r in self._records if (start := r.start_ts) is not None),
            default=None,
        )

    async def _async_page_back(
        self,
        cloud_api: "ClassicRestClient",
        blid: str,
        hass: HomeAssistant,
        entry_id: str,
    ) -> None:
        """Appends the missions older than the oldest stored one, page by
        page, with get_mission_history_page() -- `maxReports` and
        `exclusiveStartTimestamp`, measured to page on a 980 and an i7.

        DONE, and never asked again, when the cloud has nothing older (an
        empty page, or no page that reaches further back), when the
        archive is full, when the mission counter shows a reset (below),
        or when the cloud refuses the request itself (a 4xx other than
        403: asking again will not change the answer). ANY OTHER FAILURE
        keeps what was fetched and leaves it pending: the next start
        continues from the new oldest mission.

        PAGE SIZE. Only 10 is measured. A refusal at the default of 100 is
        tried once more at 10 before paging counts as refused.

        A COUNTER RESET ENDS IT. Going back in time, mission numbers must
        fall. An older mission with a number at or above the lowest one
        stored comes from before a reset (a factory reset, a replacement
        unit, a robot with a previous owner). Storing it would put two
        missions under one number -- skipped as a duplicate, or taken for
        a new reset by async_delta_update(), which then stores the recent
        window twice. Paging stops there instead; the history before a
        reset is another robot's, as far as the archive is concerned.

        Never evicts: an older mission goes BEHIND the ones stored, so
        _append()'s FIFO trim (which drops the oldest) would drop exactly
        what was just fetched. Paging stops at MAX_RECORDS instead.
        """
        cursor = self._oldest_start()
        if cursor is None:
            return  # nothing stored to page back from; the next start tries again

        stored_numbers = [n for n in self._archived_nmssns if n > 0]
        lowest_number = min(stored_numbers) if stored_numbers else None
        page_size = _INITIAL_LOAD_BATCH
        added = pages = 0
        finished = False
        while pages < _MAX_PAGE_BACK_PAGES:
            if len(self._records) >= MAX_RECORDS:
                finished = True
                break
            try:
                batch = await cloud_api.get_mission_history_page(
                    blid, before=cursor, page_size=page_size
                )
            except RestClientError as exc:
                if exc.status == 403:
                    # Left after the client's own relogin: an account or
                    # cloud problem of the moment, not this request.
                    _LOGGER.info(
                        "MissionArchive: paging back not allowed for %s right now — %s; "
                        "continuing on the next start",
                        entry_id, exc,
                    )
                    break
                if page_size > _MEASURED_PAGE_SIZE:
                    page_size = _MEASURED_PAGE_SIZE
                    continue
                _LOGGER.info(
                    "MissionArchive: the cloud refused paging back for %s — %s; "
                    "keeping the %d mission(s) it has",
                    entry_id, exc, len(self._records),
                )
                finished = True
                break
            except Exception as exc:  # noqa: BLE001
                _LOGGER.info(
                    "MissionArchive: paging back failed for %s — %s; "
                    "continuing on the next start",
                    entry_id, exc,
                )
                break
            pages += 1

            older = [
                r for r in (batch if isinstance(batch, list) else [])
                if isinstance(r, dict) and 0 < _safe_int(r.get("startTime")) < cursor
            ]
            if not older:
                finished = True
                break
            # Newest of the older ones first, so the archive stays
            # newest-first as each one goes to the back.
            older.sort(key=lambda r: _safe_int(r.get("startTime")), reverse=True)
            for raw in older:
                if len(self._records) >= MAX_RECORDS:
                    break
                n = _safe_int(raw.get("nMssn"))
                if n > 0 and lowest_number is not None and n >= lowest_number:
                    _LOGGER.info(
                        "MissionArchive: mission %d from before a counter reset "
                        "for %s — paging back stops at mission %d",
                        n, entry_id, lowest_number,
                    )
                    finished = True
                    break
                self._append(raw, older=True)
                added += 1
                if n > 0:
                    lowest_number = n
            if finished:
                break
            cursor = _safe_int(older[-1].get("startTime"))
            await asyncio.sleep(_RATE_LIMIT_SLEEP)
        else:
            finished = True  # page limit: stop for good rather than grow forever

        self._paged_back_done = finished
        if added or finished:
            await self.async_save(hass, entry_id)
        _LOGGER.info(
            "MissionArchive: paged back for %s — %d older mission(s) in %d page(s), "
            "%d stored%s",
            entry_id, added, pages, len(self._records),
            "" if finished else "; continuing on the next start",
        )

    # ── What the cloud coordinator reads ──────────────────────────────────

    async def async_delta_update(
        self,
        missions: list[MissionRecord],
        hass: HomeAssistant,
        entry_id: str,
    ) -> bool:
        """Take in the missions of a cloud refresh, oldest first.

        A new mission is added; one already stored is replaced by the
        cloud's record where that says more or something else. Saves once,
        and only when something changed; returns whether it did.
        """
        # A list, not a generator in any(): every record is taken in.
        changed = any([self._take(mission, entry_id) for mission in missions])
        if changed:
            await self.async_save(hass, entry_id)
        return changed

    def _take(self, mission: MissionRecord, entry_id: str) -> bool:
        """Add or replace one mission; whether anything changed."""
        record = replace(mission)       # `_replace` completes it from the stored one
        if record.number is None or record.number < 0:
            return False

        # THE ROBOT'S COUNTER CAN START AGAIN (a factory reset, a replacement
        # unit). Its numbers are then all stored already, so this comes
        # before the check for a stored one. A lower number alone does not
        # say so: the cloud coordinator hands over its whole window at every
        # refresh, with missions below the highest number, stored or not.
        # What tells a reset is time: a mission with a stored, lower number
        # that started AFTER the one with the highest number.
        stored = record.number in self._archived_nmssns
        if (
            stored
            and record.number < self._last_nMssn
            and (record.start_ts or 0) > self._last_nMssn_start_ts
        ):
            _LOGGER.warning(
                "MissionArchive: nMssn discontinuity detected for %s "
                "(reported=%d, high-water mark=%d) — robot's lifetime "
                "mission counter appears to have reset; clearing dedup "
                "set so future missions are no longer silently blocked",
                entry_id, record.number, self._last_nMssn,
            )
            self._archived_nmssns.clear()
            self._last_nMssn = 0
            self._last_nMssn_start_ts = 0
        elif stored:
            return self._replace(record)

        self._add(record)
        return True

    def _replace(self, record: MissionRecord) -> bool:
        """Put the cloud's record in place of the stored one of the same
        mission. What an older version did not keep comes back this way;
        what the cloud no longer says stays."""
        for index, stored in enumerate(self._records):
            if stored.number == record.number and stored.start_ts == record.start_ts:
                record.fill_from(stored)
                if record == stored:
                    return False
                self._records[index] = record
                self._cumulative_sqft += (record.sqft or 0.0) - (stored.sqft or 0.0)
                return True
        return False

    # ── Internal append ───────────────────────────────────────────────────

    def _append(self, raw: dict[str, Any], *, older: bool = False) -> None:
        """Store a record of the cloud's history (_add)."""
        self._add(mission_from_history(raw), older=older)

    def _add(self, record: MissionRecord, *, older: bool = False) -> None:
        """Put the mission in front, and drop the oldest beyond MAX_RECORDS.

        `older=True` (paging back): the mission is older than every stored
        one and goes to the END. No trim then: the caller stops at
        MAX_RECORDS, since trimming would drop the mission just added.
        """
        # Before the trim: the lifetime total keeps the area of a dropped
        # mission.
        self._cumulative_sqft += record.sqft or 0.0
        self._records.insert(len(self._records) if older else 0, record)
        if record.number is not None:
            self._archived_nmssns.add(record.number)
            # The highest number and its start move together (see the
            # discontinuity guard in async_delta_update), and never by an
            # older mission: they belong to the newest one.
            if not older and record.number > self._last_nMssn:
                self._last_nMssn = record.number
                self._last_nMssn_start_ts = record.start_ts or 0
        if not older and len(self._records) > MAX_RECORDS:
            dropped = self._records.pop()
            if dropped.number is not None:
                self._archived_nmssns.discard(dropped.number)

    # ── Query API ─────────────────────────────────────────────────────────

    @property
    def record_count(self) -> int:
        """How many missions the archive holds."""
        return len(self._records)

    @property
    def cumulative_sqft(self) -> float:
        """Running lifetime total of area_sqft across every mission ever
        archived (v2.9.0 J) — survives FIFO eviction once MAX_RECORDS is
        exceeded, unlike summing `records`. See the
        accumulator's definition in __init__ for the full rationale.
        """
        return self._cumulative_sqft

    @property
    def last_nMssn(self) -> int:
        """Highest mission number seen — used to skip already-archived records."""
        return self._last_nMssn

    @property
    def initial_load_done(self) -> bool:
        """True once the first page of the back-fill is stored."""
        return self._initial_load_done

    @property
    def needs_cloud_load(self) -> bool:
        """True while async_initial_load() still has work: the first page,
        or paging back behind it (4.3.0b4)."""
        return not self._initial_load_done or not self._paged_back_done

    @property
    def records(self) -> list[MissionRecord]:
        """The missions, oldest first. A copy of the list, not of each record."""
        return self._records[::-1]

    @property
    def latest(self) -> MissionRecord | None:
        """The newest mission."""
        return self._records[0] if self._records else None

    def recent(self, days: int = 30) -> list[MissionRecord]:
        """The missions that started in the last `days` days, newest first."""
        cutoff = (dt_util.utcnow() - timedelta(days=days)).timestamp()
        return [
            r for r in self._records
            if (start := r.start_ts) is not None and start >= cutoff
        ]

    def find_by_nMssn(self, n_mssn: int) -> MissionRecord | None:  # noqa: N802 -- the robot's name
        """The record of mission number `n_mssn`, the newest first."""
        return next((r for r in self._records if r.number == n_mssn), None)

    @staticmethod
    def mission_path(room_visits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """v3.2.0 MISSION-REPLAY — collapse a mission's raw room_visits
        into a clean room-transition timeline: consecutive entries for
        the same rid collapse into one (keeping the FIRST timestamp of
        that run — "when did the robot arrive here", not every individual
        room finEvent). Room-name resolution deliberately isn't done here
        — that needs cloud_coordinator.regions (SMART) or
        room_seg_store.rooms (EPHEMERAL), neither of which MissionArchive
        owns; the caller (api_views.py) resolves rid -> display name.

        Returns [{"rid": str, "ts": int}, ...] in chronological order.
        """
        path: list[dict[str, Any]] = []
        for visit in _visits_in_order(room_visits):
            if path and path[-1]["rid"] == visit["rid"]:
                continue
            path.append({"rid": visit["rid"], "ts": visit["ts"]})
        return path

    @staticmethod
    def time_per_room(room_visits: list[dict[str, Any]]) -> dict[str, int]:
        """v3.2.0 ROOM-ACCESS — derive seconds spent per room from a single
        mission's room_visits list.

        When a visit has a valid end timestamp (`ets >= ts`), its own
        duration (`ets - ts`) is used directly — covering single-room
        missions, the final room of multi-room missions, and excluding
        intervening travel events. For legacy entries lacking a valid
        `ets`, fall back to `next_ts - ts`. Multiple entries for the same
        rid (re-entry after being interrupted) accumulate, and
        non-positive durations are ignored.
        """
        if not room_visits:
            return {}
        # Records archived before 4.2.16 kept the cloud's newest-first
        # order, which made every gap negative -- and every figure empty.
        room_visits = _visits_in_order(room_visits)

        totals: dict[str, int] = {}
        for i, visit in enumerate(room_visits):
            rid = visit["rid"]
            ts = _safe_int(visit.get("ts"))
            ets = _valid_ets(visit.get("ets"), ts)
            if ets is not None:
                delta = ets - ts
            elif i < len(room_visits) - 1:
                delta = _safe_int(room_visits[i + 1].get("ts")) - ts
            else:
                continue
            if delta > 0:
                totals[rid] = totals.get(rid, 0) + delta
        return totals

    def wifi_channel_series(self, n: int = 30) -> list[int]:
        """The Wi-Fi channel of each of the last `n` missions that has one,
        newest first."""
        return [r.wifi_channel for r in self._records[:n] if r.wifi_channel is not None]
