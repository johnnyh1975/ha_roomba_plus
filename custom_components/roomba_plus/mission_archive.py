"""The missions of a Classic robot as the iRobot cloud keeps them, up to
`MAX_RECORDS`, with their timeline as it came.

Filled by `async_initial_load()`, once in the background, and by
`async_delta_update()` with each cloud refresh. Stored in
`roomba_plus_mission_archive_{entry_id}`, the newest mission first, with the
keys it always had, so that an older version can read it.

Why: docs/development/missions.md#the-archive-holds-the-clouds-missions-with-their-timeline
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

from .mission_record import MissionRecord
from .mission_rules import classify_mission_result
from .mission_timeline import ROOM, TimelineEvent, read_timeline, reports, visits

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
#: Only a safeguard: each page stores a mission or ends the run.
_MAX_PAGE_BACK_PAGES = 100



def _ts_to_iso(unix_ts: Any) -> str | None:
    """Convert a Unix timestamp (int or float) to ISO 8601 UTC string."""
    if not unix_ts:
        return None
    try:
        return datetime.fromtimestamp(int(unix_ts), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _visits_in_order(room_visits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """room_visits oldest first; older files have them newest first."""
    return sorted(room_visits, key=lambda visit: _safe_int(visit.get("ts")))


def _safe_int(val: Any, default: int = 0) -> int:
    """`val` as int, or `default`: some firmware sends text such as '45m'."""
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
    """The records with each mission number once; an old file can hold copies. A
    record without a number is never taken for one.
    """
    seen: set[int | None] = set()
    kept: list[MissionRecord] = []
    for record in records:
        if record.number is not None and record.number in seen:
            continue
        seen.add(record.number)
        kept.append(record)
    return kept


def _room_visits(
    events: tuple[TimelineEvent, ...], mission_end: float | None
) -> list[dict[str, Any]]:
    """Each room's id and start, with its end where one is known."""
    return [
        {
            "rid": visit.region_id, "ts": int(visit.start),
            **({} if visit.end is None else {"ets": int(visit.end)}),
        }
        for visit in visits(events, mission_end, ROOM)
    ]


def _rooms_completed(events: tuple[TimelineEvent, ...]) -> dict[str, dict[str, Any]]:
    """The passes and the size of each finished room, by region id. The
    dirt index divides by the size, not by the floor of every pass."""
    return {
        room.region_id: {"passes": room.passes or 0, "area": room.size or 0.0}
        for room in reports(events, ROOM) if room.finished
    }


def _count(reported: int | None, events: tuple[TimelineEvent, ...], kind: str) -> int | None:
    """The robot's own count; without one, its events, and without those
    nothing is known."""
    if reported is not None or not events:
        return reported
    return sum(1 for ev in events if ev.kind == kind)


def mission_from_history(raw: dict[str, Any]) -> MissionRecord:
    """A record of the cloud's Classic `/missionhistory`, as a mission. What is
    missing stays unknown; a 0 is a 0.
    """
    entry = MissionHistoryEntry.from_json(raw)
    lasted, done_after = _known_int(entry.duration_m), _known_int(entry.minutes_done)
    timeline = _of_type(entry.raw.get("timeline"), dict)
    events = read_timeline(timeline)
    bars = entry.wifi_bars_percent
    return MissionRecord(
        id=f"c_{_safe_int(entry.start_time) or _safe_int(entry.timestamp)}",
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
        room_visits=_room_visits(events, _known_float(entry.timestamp)),
        rooms_completed=_rooms_completed(events),
        recharge_count=_count(entry.number_of_recharges, events, "charge"),
        evac_count=_count(_known_int(entry.number_of_evacuations), events, "evac"),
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
        # The start of the mission with that number.
        # Why: docs/development/missions.md#a-lower-mission-number-can-mean-a-reset
        self._last_nMssn_start_ts: int = 0
        # Set to True once the initial load completes
        self._initial_load_done: bool = False
        # Older missions were fetched too (_async_page_back).
        self._paged_back_done: bool = False
        # Whether the copies an old file can hold were looked for
        # (_without_repeats); asked once per archive.
        self._dedup_v1_done: bool = False
        # The area of every mission ever stored. A sum over the records would fall
        # once the oldest are dropped.
        self._cumulative_sqft: float = 0.0
        for record in records:
            self._add(record)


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

            # A file of an older version has no start for the highest number: take it
            # from that mission, or any older one would look like a reset.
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

            # A file of an older version has no total: begin with what is stored.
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
            # At once, or a restart would look for copies again.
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


    async def async_initial_load(
        self,
        cloud_api: "ClassicRestClient",
        blid: str,
        hass: HomeAssistant,
        entry_id: str,
    ) -> None:
        """Fetch the cloud's history once: its recent window, then older missions page
        by page. Runs in the background and handles failures itself.

        Why: docs/development/missions.md#the-archive-is-filled-from-the-newest-mission-back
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
        # Oldest first, since each goes to the front. By start time: the cloud
        # promises no order.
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
        """Append the missions older than the oldest stored one, page by page.

        Why: docs/development/missions.md#the-archive-is-filled-from-the-newest-mission-back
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
                    # The client has logged in again already: a problem of the moment.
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
            # Newest first, as each goes to the end.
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
        # By number and start: after a reset the cloud still lists missions from
        # before it.
        for index, known in enumerate(self._records):
            if known.number == record.number and known.start_ts == record.start_ts:
                return self._replace(index, record)

        # Why: docs/development/missions.md#a-lower-mission-number-can-mean-a-reset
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
            return False

        self._add(record)
        return True

    def _replace(self, index: int, record: MissionRecord) -> bool:
        """Put the cloud's record in place of the stored one; what the cloud no longer
        says stays.
        """
        stored = self._records[index]
        record.fill_from(stored)
        if record == stored:
            return False
        self._records[index] = record
        self._cumulative_sqft += (record.sqft or 0.0) - (stored.sqft or 0.0)
        return True


    def _append(self, raw: dict[str, Any], *, older: bool = False) -> None:
        """Store a record of the cloud's history (_add)."""
        self._add(mission_from_history(raw), older=older)

    def _add(self, record: MissionRecord, *, older: bool = False) -> None:
        """Put the mission in front and drop the oldest beyond MAX_RECORDS.

        `older=True`: it goes to the end, and nothing is dropped, since that would
        be this one.
        """
        # Before the trim: the lifetime total keeps the area of a dropped
        # mission.
        self._cumulative_sqft += record.sqft or 0.0
        self._records.insert(len(self._records) if older else 0, record)
        if record.number is not None:
            self._archived_nmssns.add(record.number)
            # Both belong to the newest mission, so an older one never moves them.
            if not older and record.number > self._last_nMssn:
                self._last_nMssn = record.number
                self._last_nMssn_start_ts = record.start_ts or 0
        if not older and len(self._records) > MAX_RECORDS:
            dropped = self._records.pop()
            if dropped.number is not None:
                self._archived_nmssns.discard(dropped.number)


    @property
    def record_count(self) -> int:
        """How many missions the archive holds."""
        return len(self._records)

    @property
    def cumulative_sqft(self) -> float:
        """The area of every mission ever stored, dropped ones included."""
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
        """True while async_initial_load() still has work."""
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
        """The rooms in the order the robot came to them, `[{"rid", "ts"}]`; visits to
        the same room in a row are one. The caller looks up the names.
        """
        path: list[dict[str, Any]] = []
        for visit in _visits_in_order(room_visits):
            if path and path[-1]["rid"] == visit["rid"]:
                continue
            path.append({"rid": visit["rid"], "ts": visit["ts"]})
        return path

    @staticmethod
    def time_per_room(room_visits: list[dict[str, Any]]) -> dict[str, int]:
        """Seconds per room of one mission, visits added up.

        A visit without an end lasts until the next one began, which counts the
        drive between them.
        """
        if not room_visits:
            return {}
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
