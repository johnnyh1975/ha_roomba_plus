"""The endpoints under /api/roomba_plus/, described in docs/API.md.

Why: docs/development/rest-api.md#before-you-change-something
"""
from __future__ import annotations

from dataclasses import replace
import datetime
import logging
from typing import TYPE_CHECKING, Any

from http import HTTPStatus

from aiohttp import web
from aiohttp.typedefs import LooseHeaders
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from roombapy_prime import CloudError

from .mission_record import MissionRecord
from .const import DOMAIN, SQFT_TO_M2
from .mission_rules import mission_counts
from .mission_result import mission_outcome, named_rooms, rooms_left_out
from .mission_statistics import usual_daily_dirt
from .mission_store import room_coverage
from .models import ConnectionType, prime_names_for_history
from .room_cleaning import region_names_across_maps
from .prime_parts import prime_parts_due
from .reported_state import loaded_data, roomba_reported_state
from .schedules import SchedulesNotLoaded, schedules_payload

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

_VALID_FORMATS = {"summary", "records", "hazards", "export", "zone_coverage_health"}


#: Goes up when a reader can trip over a change, with a line in docs/API.md.
#: Why: docs/development/rest-api.md#before-you-change-something
ROOMBA_PLUS_API_VERSION = 2
API_VERSION_HEADER = "X-Roomba-Plus-Api-Version"


class RoombaPlusView(HomeAssistantView):
    """Every endpoint: sends the version as a header with each answer."""

    def json(  # type: ignore[override]
        self,
        result: Any,
        status_code: HTTPStatus | int = HTTPStatus.OK,
        headers: LooseHeaders | None = None,
    ) -> web.Response:
        merged: dict[str, str] = dict(headers or {})  # type: ignore[arg-type]
        merged.setdefault(API_VERSION_HEADER, str(ROOMBA_PLUS_API_VERSION))
        return super().json(result, status_code, merged)


def _start_ts(started_at: str | None, ended_at: str | None) -> int | None:
    """The start in Unix time, else the end, else None."""
    value = started_at or ended_at
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return int(when.timestamp())


def _nearest[T](index: dict[int, T], record: dict[str, Any], tolerance_sec: int) -> T | None:
    """The entry of the stored mission that started when `record` did."""
    started = _start_ts(record.get("started_at"), record.get("ended_at"))
    if started is None or not index:
        return None
    best = min(index, key=lambda ts: abs(ts - started))
    return index[best] if abs(best - started) <= tolerance_sec else None


_LEFT_OUT_UNKNOWN: dict[str, list[str] | None] = {
    "rooms_to_retry": None, "skipped_rooms": None, "missed_rooms": None,
}


def _left_out(data: RoombaData, record: MissionRecord) -> dict[str, list[str] | None]:
    """The rooms left out: all, the skipped ones, those not reached. None where not known."""
    rooms = rooms_left_out(data, record)
    outcome = mission_outcome(record)
    if rooms is None or outcome is None:
        return dict(_LEFT_OUT_UNKNOWN)
    return {
        "rooms_to_retry": rooms,
        **{key: named_rooms(data, record, outcome[key])
           for key in ("skipped_rooms", "missed_rooms")},
    }


def _add_rooms_left_out(
    data: RoombaData, rows: list[dict[str, Any]], tolerance_sec: int = 120,
) -> None:
    """Fill them in from the stored missions: the cloud does not know what was asked for."""
    index = {
        started: _left_out(data, record)
        for record in (data.mission_store.records if data.mission_store else [])
        if (started := _start_ts(record.started_at, record.ended_at)) is not None
    }
    for row in rows:
        found = _nearest(index, row, tolerance_sec)
        if found is not None:
            row.update(found)


def _build_local_zones_index(mission_store_records: list[MissionRecord]) -> dict[int, list[str]]:
    """{start: rooms} of the stored missions.

    Why: docs/development/rest-api.md#two-records-of-one-mission-are-found-by-their-start
    """
    index: dict[int, list[str]] = {}
    for r in mission_store_records:
        # Old records have no start.
        started = _start_ts(r.started_at, r.ended_at)
        zones = r.zones or []
        if started is None or not zones:
            continue
        index[started] = list(zones)
    return index


def _inject_zones(
    record: dict[str, Any],
    local_zones_index: dict[int, list[str]],
    tolerance_sec: int = 120,
) -> dict[str, Any]:
    """Give a row of the cloud the rooms of the stored mission.

    Why: docs/development/rest-api.md#two-records-of-one-mission-are-found-by-their-start
    """
    zones = _nearest(local_zones_index, record, tolerance_sec)
    if zones:
        return {**record, "zones": zones}
    return record


def _safe_int(value: Any) -> int | None:
    """A number or None. An import may hold anything."""
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _room_coverage(
    record: MissionRecord,
    names: dict[str, str] | None = None,
    by_pmap: dict[str, dict[str, str]] | None = None,
) -> dict[str, float] | None:
    """{room: share covered, 0 to 1} from the mission's own room events, or None."""
    coverage = room_coverage(record)
    if not coverage:
        return None
    lookup = dict(names or {})
    if by_pmap and record.map_id:
        lookup.update(by_pmap.get(record.map_id) or {})
    return {lookup.get(rid, rid): round(share, 3) for rid, share in coverage.items()}


def _cloud_record_to_unified(
    record: MissionRecord,
    names: dict[str, str] | None = None,
    by_pmap: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """A mission of the cloud as a row."""
    return {
        "id":           record.id,
        "started_at":   record.started_at,
        "ended_at":     record.ended_at,
        "duration_min": record.duration_min or 0,
        "run_min":      record.run_min,
        "area_sqft":    record.sqft,
        "result":       record.result or "unknown",
        "initiator":    record.initiator or "none",
        "zones":        [],   # F4a: populated by _inject_zones() below
        "error_code":   record.error_code,
        "ended_by":     None,                        # the cloud does not say
        **_LEFT_OUT_UNKNOWN,                         # _add_rooms_left_out()
        **mission_counts(record),
        "wifi_signal":  record.wifi_bars,
        "source":       "cloud",
        "room_coverage":        _room_coverage(record, names, by_pmap),
        "alignment_confidence": None,
        # For `/mission/{n_mssn}/path`.
        "n_mssn":       record.number,
    }


def _cloud_mission(data: "RoombaData", mission_id: str) -> MissionRecord | None:
    """The cloud's mission behind a row without a stored one, whose id is "c_" and its start.

    None when it is another id, or the cloud no longer has it.
    """
    if not mission_id.startswith("c_") or data.cloud_coordinator is None:
        return None
    found = next(
        (r for r in data.cloud_coordinator.cloud_missions if r.id == mission_id), None
    )
    return replace(found, area_sqft=found.sqft) if found is not None else None


def _prime_rooms(record: MissionRecord, names: dict[str, str] | None) -> list[str]:
    """The rooms of a Prime mission in their order, by name where it is known."""
    # Older records have only the time per region.
    cleaned = record.rooms_cleaned
    if isinstance(cleaned, list):
        return [(names or {}).get(str(rid), str(rid)) for rid in cleaned if str(rid)]
    per_room = record.room_durations_sec
    if not isinstance(per_room, dict):
        return []
    return [(names or {}).get(str(rid), str(rid)) for rid in per_room]


def _local_record_to_unified(
    record: MissionRecord,
    names: dict[str, str] | None = None,
    by_pmap: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """A stored mission as a row. `source` says where it came from, not what completed it."""
    return {
        "id":           record.id,
        "started_at":   record.started_at,
        "ended_at":     record.ended_at,
        "duration_min": record.duration_min,
        "run_min":      None,                        # local source never has runM
        "area_sqft":    record.area_sqft,
        "result":       record.result or "unknown",
        "initiator":    record.initiator or "none",
        "zones":        record.zones or _prime_rooms(record, names),
        "error_code":   record.error_code,
        "ended_by":     record.ended_by,
        **_LEFT_OUT_UNKNOWN,                         # _add_rooms_left_out()
        **mission_counts(record),
        "wifi_signal":  record.wifi_bars,        # from CR1 merge
        "source":       "local",
        "room_coverage":        _room_coverage(record, names, by_pmap),
        "alignment_confidence": None,
        # None until the cloud has completed the record.
        "n_mssn":       _safe_int(record.number),
    }


def _local_record_has_cloud_merge_signal(record: MissionRecord) -> bool:
    """Whether the cloud knows this stored mission: one of its own fields is filled.

    Why: docs/development/rest-api.md#the-list-of-missions-has-two-sources
    """
    return record.has_cloud_figures


class MissionHistoryView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/mission_history"""

    url = "/api/roomba_plus/{entry_id}/mission_history"
    name = "api:roomba_plus:mission_history"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)

        # Asked before the setup is done.
        if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
            return self.json_message("Integration initialising", status_code=503)

        data: RoombaData = entry.runtime_data

        fmt = request.query.get("format", "summary").strip().lower()

        if fmt not in _VALID_FORMATS:
            return self.json_message(
                f"Unknown format '{fmt}'. Valid values: {', '.join(sorted(_VALID_FORMATS))}",
                status_code=400,
            )

        if fmt == "summary":
            if data.mission_store is None:
                return self.json([], status_code=200)
            try:
                days = int(request.query.get("days", 28))
                days = max(1, min(days, 90))
            except (ValueError, TypeError):
                days = 28

            by_day = data.mission_store.query_by_day(days)
            _p30d_baseline: float | None = None
            _daily_density: dict[str, float] = {}
            if data.has_cloud and data.cloud_coordinator is not None:
                _daily_density = data.cloud_coordinator.daily_dirt_density
                _p30d_baseline = usual_daily_dirt(_daily_density)

            _room_dirt_relative: dict[str, float] | None = None
            _rps = data.robot_profile_store
            if _rps is not None:
                _room_dirt_relative = _rps.room_dirt.relative(
                    data.cloud_coordinator.active_pmap_id
                    if data.cloud_coordinator is not None else None
                ) or None

            result = [
                {
                    "date":               summary.date.isoformat(),
                    "total":              summary.total,
                    "completed":          summary.completed,
                    "stuck":              summary.stuck,
                    "area_sqft":          summary.area_sqft,
                    "result":             summary.result,
                    "dirt_density":       _daily_density.get(summary.date.isoformat()),
                    "relative_to_baseline": (
                        round(_daily_density[summary.date.isoformat()] / _p30d_baseline, 3)
                        if summary.date.isoformat() in _daily_density and _p30d_baseline
                        else None
                    ),
                    "room_dirt_index": _room_dirt_relative,
                }
                for summary in sorted(by_day.values(), key=lambda s: s.date)
            ]
            return self.json(result)

        # A format of its own: it is per room, and the summary is a list of days.
        if fmt == "zone_coverage_health":
            if data.mission_store is None:
                return self.json({}, status_code=200)
            _region_map = region_names_across_maps(data.cloud_coordinator)
            _umf = (
                data.umf_aligner.rid_to_name()
                if not _region_map and data.umf_aligner and data.umf_aligner.aligned
                else None
            )
            return self.json(data.mission_store.room_coverage_health(
                dt_util.now().isoformat(), region_map=_region_map, umf_regions=_umf
            ))

        if fmt == "hazards":
            from .models import MapCapability
            if data.map_capability == MapCapability.NONE or data.grid_store is None:
                return self.json([])
            hazards = data.grid_store.hotspots()
            # Why: docs/development/rest-api.md#hazards-are-in-the-robots-coordinates
            for hazard in hazards:
                hazard.setdefault("space", "pose")
            aligner = data.umf_aligner
            aligned = bool(aligner is not None and aligner.aligned)
            import math

            def _from_map(x_umf: float, y_umf: float, source: str) -> dict[str, Any]:
                pose = aligner.umf_to_pose(x_umf, y_umf) if aligned else None  # type: ignore[union-attr]
                pin: dict[str, Any] = {
                    "gx":          None,
                    "gy":          None,
                    "stuck_count": None,
                    "room_name":   None,
                    "source":      source,
                    "x_umf":       x_umf,
                    "y_umf":       y_umf,
                }
                if pose is not None:
                    x, y = pose
                    pin.update(
                        x_mm=x, y_mm=y, space="pose",
                        bearing_deg=int(math.degrees(math.atan2(x, y)) % 360),
                        distance_mm=int(math.sqrt(x ** 2 + y ** 2)),
                    )
                else:
                    pin.update(
                        x_mm=x_umf, y_mm=y_umf, space="umf",
                        bearing_deg=None, distance_mm=None,
                    )
                return pin

            cloud = data.cloud_coordinator
            if cloud is not None and cloud.data is not None:
                for centroid in cloud.observed_zone_centroids:
                    hazards.append(_from_map(
                        float(centroid.get("x") or 0.0),
                        float(centroid.get("y") or 0.0),
                        "robot_learned",
                    ))
                for zone in cloud.keepout_zones:
                    cx = zone.get("cx") or zone.get("centroid_x") or zone.get("x")
                    cy = zone.get("cy") or zone.get("centroid_y") or zone.get("y")
                    if cx is not None and cy is not None:
                        hazards.append(_from_map(float(cx), float(cy), "keepout"))

            # The weekday and hour, from eight events on. The pin itself needs three.
            patterns = data.grid_store.stuck_pattern()
            for hazard in hazards:
                dominant_weekday = None
                dominant_hour = None
                if hazard.get("source") == "stuck_events" and patterns:
                    slot = patterns.get((hazard["gx"], hazard["gy"]))
                    if slot:
                        dominant_weekday, dominant_hour = slot
                hazard["dominant_weekday"] = dominant_weekday
                hazard["dominant_hour"] = dominant_hour

            # In the map's coordinates.
            if aligned:
                for hazard in hazards:
                    if "x_umf" in hazard:
                        hazard["room_name"] = aligner.room_name_at(  # type: ignore[union-attr]
                            hazard["x_umf"], hazard["y_umf"]
                        )
                    elif hazard.get("source") == "stuck_events":
                        pt_umf = aligner.pose_to_umf(hazard["x_mm"], hazard["y_mm"])  # type: ignore[union-attr]
                        if pt_umf:
                            hazard["room_name"] = aligner.room_name_at(*pt_umf)  # type: ignore[union-attr]

            return self.json(hazards)

        # For a backup. A new field is null in an older one.
        if fmt == "export":
            records_out: list[dict[str, Any]] = []
            if data.mission_store is not None:
                records_out = [r.to_dict() for r in data.mission_store.records]
            blid = entry.data.get("blid", "")
            return self.json({
                "export_version": 1,
                "exported_at": dt_util.utcnow().isoformat(),
                "blid": blid,
                "record_count": len(records_out),
                "records": records_out,
            })

        _cc = data.cloud_coordinator
        if _cc is not None and _cc.data is not None and not _cc.last_update_success:
            return self.json_message("Cloud coordinator unavailable", status_code=503)

        local_zones_index: dict[int, list[str]] = {}
        if data.mission_store is not None:
            local_zones_index = _build_local_zones_index(
            list(data.mission_store.records) if data.mission_store else []
        )

        _names = region_names_across_maps(_cc) if _cc is not None else {}
        # Prime has its names elsewhere.
        if not _names:
            _names = prime_names_for_history(data)
        _by_pmap = (_cc.regions_by_pmap or {}) if _cc is not None else {}

        if _cc is not None and _cc.data is not None and _cc.cloud_missions:
            unified = [
                _cloud_record_to_unified(r, _names, _by_pmap)
                for r in _cc.cloud_missions
            ]
            if local_zones_index:
                unified = [_inject_zones(r, local_zones_index) for r in unified]
            # Oldest first for the card.
            records = list(reversed(unified))

            # Why: docs/development/rest-api.md#the-list-of-missions-has-two-sources
            if data.mission_store is not None:
                try:
                    union_days = int(request.query.get("days", 90))
                    union_days = max(1, min(union_days, 90))
                except (ValueError, TypeError):
                    union_days = 90
                unmatched_local = [
                    _local_record_to_unified(r, _names, _by_pmap)
                    for r in data.mission_store.query(union_days)
                    if not _local_record_has_cloud_merge_signal(r)
                ]
                if unmatched_local:
                    records = sorted(
                        records + unmatched_local,
                        key=lambda r: r.get("started_at") or "",
                    )
        elif data.mission_store is not None:
            try:
                days = int(request.query.get("days", 90))
                days = max(1, min(days, 90))
            except (ValueError, TypeError):
                days = 90
            local = data.mission_store.query(days)
            records = [_local_record_to_unified(r, _names, _by_pmap) for r in local]
        else:
            records = []
        _add_rooms_left_out(data, records)

        aligner = data.umf_aligner
        if aligner and aligner.aligned:
            conf = round(aligner.confidence, 2)
            for r in records:
                if r.get("source") == "cloud":
                    r["alignment_confidence"] = conf

        return self.json(records)


class ExplainMissionView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/mission/{mission_id}/explain

    The same as the action `explain_mission`. "latest" is the last mission.
    """

    url = "/api/roomba_plus/{entry_id}/mission/{mission_id}/explain"
    name = "api:roomba_plus:mission_explain"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, mission_id: str
    ) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)

        if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
            return self.json_message("Integration initialising", status_code=503)

        data: RoombaData = entry.runtime_data
        if data.mission_store is None:
            return self.json_message("No mission history available", status_code=404)

        resolved_id = None if mission_id == "latest" else mission_id

        # A mission that is not stored here.
        record_override = None
        if resolved_id is not None and resolved_id.startswith("c_"):
            record_override = _cloud_mission(data, resolved_id)
            if record_override is None:
                return self.json_message("Mission not found", status_code=404)

        result = data.mission_store.explain_mission(
            None if record_override is not None else resolved_id,
            record_override=record_override,
        )
        if result is None:
            return self.json_message("Mission not found", status_code=404)

        return self.json(result)


class MissionPathView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/mission/{nMssn}/path

    Which room when, from the visits of the mission. No positions.
    """

    url = "/api/roomba_plus/{entry_id}/mission/{n_mssn}/path"
    name = "api:roomba_plus:mission_path"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, n_mssn: str
    ) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)

        if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
            return self.json_message("Integration initialising", status_code=503)

        data: RoombaData = entry.runtime_data
        archive = data.mission_archive
        # A Prime robot has no archive, its visits are in the store.
        prime_store = (
            data.mission_store
            if data.connection_type is ConnectionType.CLOUD_ONLY
            else None
        )
        if archive is None and prime_store is None:
            return self.json_message("No mission archive available", status_code=404)

        try:
            n_mssn_int = int(n_mssn)
        except ValueError:
            return self.json_message("Invalid mission number", status_code=400)

        prime_archive = data.prime_mission_archive if prime_store is not None else None
        if archive is not None:
            record = archive.find_by_nMssn(n_mssn_int)
        elif prime_archive is not None and (found := prime_archive.find_by_nMssn(n_mssn_int)):
            # The archive goes back further.
            record = found
        else:
            record = next(
                (
                    rec for rec in (prime_store.records if prime_store is not None else [])
                    if rec.number == n_mssn_int
                ),
                None,
            )
        if record is None:
            return self.json_message("Mission not found", status_code=404)

        from .mission_archive import MissionArchive, _ts_to_iso
        path = MissionArchive.mission_path(record.room_visits or [])

        id_to_name: dict[str, str] = {}
        cc = data.cloud_coordinator
        if prime_store is not None:
            id_to_name = prime_names_for_history(data)
        elif cc is not None and cc.regions:
            id_to_name = region_names_across_maps(cc)
        elif data.room_seg_store is not None:
            id_to_name = {
                rid: room.name
                for rid, room in data.room_seg_store.rooms.items()
                if room.name
            }

        timeline = [
            {
                "room": id_to_name.get(step["rid"], step["rid"]),
                "time": _ts_to_iso(step["ts"]),
            }
            for step in path
        ]

        return self.json({"nMssn": n_mssn_int, "path": timeline})


class MissionHistoryImportView(RoombaPlusView):
    """POST /api/roomba_plus/{entry_id}/mission_history/import

    Takes an export. Missions we have are skipped.
    Why: docs/development/rest-api.md#what-is-imported-is-checked-first
    """

    url = "/api/roomba_plus/{entry_id}/mission_history/import"
    name = "api:roomba_plus:mission_history_import"
    requires_auth = True

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)

        if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
            return self.json_message("Integration initialising", status_code=503)

        data: RoombaData = entry.runtime_data
        if data.mission_store is None:
            return self.json_message("Mission store unavailable", status_code=503)

        try:
            body = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON body", status_code=400)

        if not isinstance(body, dict):
            return self.json_message("Body must be a JSON object", status_code=400)

        version = body.get("export_version")
        if version is None:
            return self.json_message(
                "Missing export_version field", status_code=400
            )
        if version != 1:
            return self.json_message(
                f"Unsupported export_version {version!r}. Only version 1 is supported.",
                status_code=400,
            )

        incoming: list[dict[str, Any]] = body.get("records", [])
        if not isinstance(incoming, list):
            return self.json_message("records must be a list", status_code=400)

        from .mission_store import MAX_RECORDS
        if len(incoming) > MAX_RECORDS * 2:
            return self.json_message(
                f"records list too large: {len(incoming)} entries "
                f"(maximum {MAX_RECORDS * 2})",
                status_code=400,
            )

        imported = 0
        skipped = 0
        errors: list[str] = []

        def _record_type_errors(rec: dict[str, Any]) -> str | None:
            """Fields of the wrong type.

            Why: docs/development/rest-api.md#what-is-imported-is-checked-first
            """
            for key in ("started_at", "ended_at", "result", "initiator"):
                if key in rec and rec[key] is not None and not isinstance(rec[key], str):
                    return f"field {key!r} must be a string or null"
            for key in ("duration_min", "area_sqft", "error_code", "bbrun_hr"):
                if key in rec and rec[key] is not None and not isinstance(rec[key], (int, float)):
                    return f"field {key!r} must be a number or null"
            for key in ("zones", "last_cleaned_rooms"):
                if key in rec and rec[key] is not None:
                    if not isinstance(rec[key], list) or not all(
                        isinstance(z, str) for z in rec[key]
                    ):
                        return f"field {key!r} must be a list of strings or null"
            return None

        for i, rec in enumerate(incoming):
            if not isinstance(rec, dict):
                errors.append(f"Record at index {i} is not a dict — skipped")
                skipped += 1
                continue
            rec_id = rec.get("id")
            if not rec_id or not isinstance(rec_id, str):
                errors.append(f"Record at index {i} has no string id field — skipped")
                skipped += 1
                continue
            type_error = _record_type_errors(rec)
            if type_error is not None:
                errors.append(f"Record {rec_id!r}: {type_error} — skipped")
                skipped += 1
                continue
            if not data.mission_store.append_validated(MissionRecord.from_dict(rec)):
                skipped += 1  # duplicate id anywhere in the full history
                continue
            imported += 1

        if imported > 0:
            await data.mission_store.async_save(hass, entry_id)
            _LOGGER.info(
                "MissionHistoryImport: imported %d new record(s) for %s",
                imported, entry_id,
            )

        return self.json({
            "imported": imported,
            "skipped": skipped,
            "errors": errors,
        })


class HouseholdSummaryView(RoombaPlusView):
    """GET /api/roomba_plus/household?days=28

    All robots, by floor where one is set, with their state.
    """

    url = "/api/roomba_plus/household"
    name = "api:roomba_plus:household"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]

        try:
            days = int(request.query.get("days", 28))
            days = max(1, min(days, 90))
        except (ValueError, TypeError):
            days = 28

        entries = hass.config_entries.async_entries(DOMAIN)
        robots: list[dict[str, Any]] = []
        total_missions = 0
        total_completed = 0
        total_area: float | None = None
        floors: dict[str, dict[str, Any]] = {}

        for entry in entries:
            if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
                continue
            data: RoombaData = entry.runtime_data
            if data.mission_store is None:
                continue

            by_day = data.mission_store.query_by_day(days)
            missions   = sum(s.total     for s in by_day.values())
            completed  = sum(s.completed for s in by_day.values())
            area_vals  = [s.area_sqft   for s in by_day.values()
                          if s.area_sqft is not None]
            area: float | None = sum(area_vals) if area_vals else None
            comp_pct   = round(100 * completed / missions, 1) if missions else 0.0

            floor_label = data.floor_label or ""

            health_trend = None
            if data.robot_profile_store is not None:
                health_trend = data.robot_profile_store.health_score_trend()

            maintenance_due = False
            maintenance_level = None
            tracker = data.maintenance
            if tracker is not None:
                # Parts to replace only. The level counts the care tasks as well.
                maintenance_due = any(
                    item.action == "replace" and item.level in ("due", "overdue")
                    for item in tracker.items
                )
                maintenance_level = tracker.level
            elif data.connection_type is ConnectionType.CLOUD_ONLY:
                # A Prime robot counts its parts itself.
                maintenance_due = bool(prime_parts_due(entry))
            elif data.maintenance_store is not None:
                vac_state = roomba_reported_state(data.roomba)
                maintenance_due = bool(
                    data.maintenance_store.due_items(vac_state, entry.options)
                )

            needs_attention = maintenance_due or health_trend == "declining"

            robots.append({
                "entry_id":       entry.entry_id,
                "name":           entry.title or "Roomba",
                "floor":          floor_label,
                "missions":       missions,
                "completed":      completed,
                "completion_pct": comp_pct,
                "area_sqft":      area,
                "health_trend":                    health_trend,
                "battery_capacity_retention_pct":  data.battery_retention_value,
                "maintenance_due":                 maintenance_due,
                "maintenance_level":               maintenance_level,
                "needs_attention":                 needs_attention,
            })
            total_missions  += missions
            total_completed += completed
            if area is not None:
                total_area = (total_area or 0.0) + area

            if floor_label:
                f = floors.setdefault(floor_label, {
                    "label": floor_label, "missions": 0,
                    "completed": 0, "area_sqft": None,
                })
                f["missions"]  += missions
                f["completed"] += completed
                if area is not None:
                    f["area_sqft"] = (f["area_sqft"] or 0.0) + area

        total_comp_pct = (
            round(100 * total_completed / total_missions, 1)
            if total_missions else 0.0
        )

        robots_needing_attention = [
            r["name"] for r in robots if r["needs_attention"]
        ]

        result: dict[str, Any] = {
            "period_days": days,
            "total": {
                "missions":       total_missions,
                "completed":      total_completed,
                "completion_pct": total_comp_pct,
                "area_sqft":      total_area,
            },
            "fleet_health": {
                "robot_count":              len(robots),
                "robots_needing_attention": robots_needing_attention,
            },
            "robots": robots,
        }
        if floors:
            result["floors"] = list(floors.values())

        return self.json(result)


class MaintenanceView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/maintenance

    The same list as the maintenance status. An item is marked with `maintenance_done`.
    """

    url = "/api/roomba_plus/{entry_id}/maintenance"
    name = "api:roomba_plus:maintenance"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)
        data = loaded_data(entry)
        tracker = data.maintenance if data is not None else None
        if tracker is None:
            return self.json_message("Integration initialising", status_code=503)
        return self.json({
            "level": tracker.level,
            "generated_at": dt_util.now().isoformat(),
            "items": [item.as_dict() for item in tracker.items],
        })


class SchedulesView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/schedules

    What is known here, without asking the cloud. Written with the schedule actions.
    """

    url = "/api/roomba_plus/{entry_id}/schedules"
    name = "api:roomba_plus:schedules"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)
        if loaded_data(entry) is None:
            return self.json_message("Integration initialising", status_code=503)
        try:
            return self.json(schedules_payload(hass, entry))
        except SchedulesNotLoaded:
            return self.json_message("Schedules not read yet", status_code=503)


class DailyDigestView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/digest?date=2026-06-16

    One day, today without a date.
    Why: docs/development/rest-api.md#a-days-share-of-a-lifetime-count
    """

    url = "/api/roomba_plus/{entry_id}/digest"
    name = "api:roomba_plus:digest"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Entry not found", status_code=404)

        if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
            return self.json_message("Integration initialising", status_code=503)

        data: RoombaData = entry.runtime_data

        date_str = request.query.get("date")
        if date_str:
            try:
                target_date = datetime.date.fromisoformat(date_str)
            except ValueError:
                return self.json_message(
                    f"Invalid date '{date_str}' — expected YYYY-MM-DD",
                    status_code=400,
                )
        else:
            target_date = dt_util.now().date()

        if data.mission_store is None:
            return self.json({
                "missions": 0, "area_m2": None, "stuck_events": 0,
                "demand_cleans": 0, "filter_hours_today": None,
                "battery_cycles_today": None,
            })

        # All of them: the last mission before that day may be long ago.
        from .mission_store import MAX_RECORDS
        all_records = data.mission_store.query(MAX_RECORDS + 30)

        day_records = [
            r for r in all_records
            if (lambda dt: dt is not None and dt_util.as_local(dt).date() == target_date)
            (dt_util.parse_datetime(r.started_at or ""))
        ]

        areas = [r.area_sqft for r in day_records if r.area_sqft is not None]
        stuck_events = sum(
            1 for r in day_records
            if r.result in ("stuck", "stuck_and_abandoned")
        )
        demand_cleans = sum(1 for r in day_records if r.initiator == "demand")

        filter_hours_today = self._lifetime_delta_for_day(
            all_records, target_date, "bbrun_hr",
        )
        battery_cycles_today_raw = self._lifetime_delta_for_day(
            all_records, target_date, "battery_cycles",
        )

        return self.json({
            "missions": len(day_records),
            "area_m2": round(sum(areas) * SQFT_TO_M2, 1) if areas else None,
            "stuck_events": stuck_events,
            "demand_cleans": demand_cleans,
            "filter_hours_today": (
                round(filter_hours_today, 1)  # bbrun_hr is already in hours
                if filter_hours_today is not None else None
            ),
            "battery_cycles_today": (
                int(round(battery_cycles_today_raw))
                if battery_cycles_today_raw is not None else None
            ),
        })

    @staticmethod
    def _lifetime_delta_for_day(
        all_records: list[MissionRecord],
        target_date: datetime.date,
        field: str,
    ) -> float | None:
        """The day's share of a counter, None where it is not known. Oldest record first.

        Why: docs/development/rest-api.md#a-days-share-of-a-lifetime-count
        """
        on_day: float | None = None
        before_day: float | None = None
        for r in all_records:
            dt = dt_util.parse_datetime(r.started_at or "")
            if dt is None:
                continue
            r_date = dt_util.as_local(dt).date()
            value = getattr(r, field)
            if value is None:
                continue
            if r_date == target_date:
                on_day = float(value)   # query() is ascending — last write wins
            elif r_date < target_date:
                before_day = float(value)
        if on_day is None:
            return None
        if before_day is None:
            return None
        return max(0.0, on_day - before_day)


class MissionMapJsonView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/missions/{record_id}/map.json

    What one mission covered. 404 without a map, 409 when the map is not this mission's, 502
    when the cloud fails.
    """

    url = "/api/roomba_plus/{entry_id}/missions/{record_id}/map.json"
    name = "api:roomba_plus:mission_map_json"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, record_id: str
    ) -> web.Response:
        payload, data, err = await _mission_map_payload(request, entry_id, record_id)
        if err is not None:
            return self.json_message(err[1], status_code=err[0])
        # The rooms as they are today, only as a background.
        rooms: dict[str, list[Any]] = {}
        aligner = data.umf_aligner
        if aligner is not None and aligner.aligned:
            name_of = aligner.rid_to_name()
            for rid, poly in aligner.room_polygons_umf.items():
                rooms[name_of.get(rid, rid)] = [list(p) for p in poly]
        return self.json({**payload, "rooms": rooms})


class MissionMapPngView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/missions/{record_id}/map.png

    The same as a picture. `?rotate=90|180|270` turns it clockwise.
    """

    url = "/api/roomba_plus/{entry_id}/missions/{record_id}/map.png"
    name = "api:roomba_plus:mission_map_png"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, record_id: str
    ) -> web.Response:
        payload, data, err = await _mission_map_payload(request, entry_id, record_id)
        if err is not None:
            return self.json_message(err[1], status_code=err[0])
        hass: HomeAssistant = request.app["hass"]
        rooms: list[list[Any]] = []
        aligner = data.umf_aligner
        if aligner is not None and aligner.aligned:
            rooms = list(aligner.room_polygons_umf.values())
        try:
            rotate = int(request.query.get("rotate", 0))
        except ValueError:
            rotate = 0
        from .mission_map import render_mission_map_png
        png = await hass.async_add_executor_job(
            render_mission_map_png, payload["coverage_mm"],
            payload.get("point_area_m") or [], rooms, rotate,
        )
        return web.Response(body=png, content_type="image/png")


async def _mission_map_payload(
    request: web.Request, entry_id: str, record_id: str
) -> Any:
    """(payload, data, None) or (None, data, (status, message)), for both views."""
    from .mission_map import (
        MissionMapMismatch,
        MissionMapUnavailable,
        async_fetch_mission_map,
    )

    hass: HomeAssistant = request.app["hass"]
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        return None, None, (404, "Entry not found")
    if not hasattr(entry, "runtime_data") or entry.runtime_data is None:
        return None, None, (503, "Integration initialising")
    data: RoombaData = entry.runtime_data
    ms = data.mission_store
    if ms is None:
        return None, None, (404, "No mission history available")
    if record_id == "latest":
        record = ms.latest()
    elif record_id.startswith("c_"):
        # A mission that is not stored here.
        record = _cloud_mission(data, record_id)
    else:
        record = next(
            (r for r in ms.records if str(r.id) == record_id), None
        )
    if record is None:
        return None, None, (404, "Mission not found")
    try:
        payload = await async_fetch_mission_map(data, record)
    except MissionMapUnavailable as exc:
        return None, None, (404, str(exc))
    except MissionMapMismatch as exc:
        return None, None, (409, str(exc))
    except CloudError as exc:
        return None, None, (502, f"Cloud error: {exc}")
    return payload, data, None
