"""Answers for scripts and Assist: rooms, missions, a plan (4.6.0, B6, B8).

`get_rooms`, `get_missions`, `get_mission` and `plan_clean` are response
actions (`response_variable:` in a script). Until 4.6.0 a script that
wanted "which rooms does the robot know" or "what did the last run do"
had to read a sensor's attributes, which change shape between sensors
and are recorded with every state change. These read the stores and
answer once.

BOTH GENERATIONS, ONE SHAPE. Rooms come from the Classic cloud regions
or the Prime room names; missions from the mission store, which both
fill. A field a generation does not know is None, never missing.

NOTHING HERE TALKS TO THE CLOUD: every answer is what Roomba+ already
holds, so a call is cheap and works with the account offline.
"""
from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .mission_record import MissionRecord
from .area_resolver import async_room_area_fields
from .battery_wait import Room, needed_battery
from .estimate_quality import mission_estimate_error, room_quality
from .mission_estimate import overhead_sec
from .mission_result import mission_outcome, named_rooms
from .models import ConnectionType, RoombaConfigEntry, prime_names_by_map, prime_names_for_history
from .prime_coordinator import prime_reported_state
from .room_times import current_cleaning_mode, robot_default_mode, room_learning
from .zone_naming import classic_region_names

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaData

#: The mission fields every answer carries, in this order.
_SUMMARY_FIELDS = (
    "id", "started_at", "ended_at", "duration_min", "result", "initiator",
    "scope", "area_sqft", "error_code",
)


def reported_state(data: RoombaData) -> dict[str, Any]:
    """The robot's reported state, Prime's assembled from its shadows."""
    try:
        # Classic first; on Prime it is {} and the shadows answer.
        state = data.roomba_reported_state() or prime_reported_state(data)
    except Exception:  # noqa: BLE001 -- a missing state only loses the mode
        return {}
    return state if isinstance(state, dict) else {}


def _estimate(entry: Any, room: str) -> int | None:
    from .sensor_rooms import _compute_room_time_estimates  # noqa: PLC0415

    try:
        values = _compute_room_time_estimates(entry, [room])
    except Exception:  # noqa: BLE001 -- an estimate is a bonus here
        return None
    value = values[0] if values else None
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _cache(data: RoombaData) -> dict[str, float]:
    profile = data.robot_profile_store
    cache = profile.room_estimate_cache if profile is not None else None
    return cache if isinstance(cache, dict) else {}


def rooms_of(hass: HomeAssistant, entry: Any) -> list[dict[str, Any]]:
    """The rooms and zones the robot knows, with area and estimate.

    `[{"id", "name", "map_id", "type", "area_id", "area_name",
    "estimate_sec", "estimate_quality"}]`. Classic from the cloud's
    regions of the active map (`type` is the cloud's region type); Prime
    from the room names of its maps (`type` None: Prime keeps rooms and
    zones in one id set). Empty for a robot without a room map.
    """
    return [room for room, _known_as in _rooms_known_as(hass, entry)]


def rooms_read_at(data: RoombaData) -> str | None:
    """When a Classic robot's rooms and maps were read from the account
    (4.9.2), as an ISO time.

    Without the cloud they are the last ones it named, days old perhaps;
    a card can say so. None without an account's rooms, and on Prime,
    whose room names are read again every 15 minutes."""
    read_at = data.cloud_coordinator.maps_read_at if data.cloud_coordinator is not None else None
    return read_at.isoformat() if isinstance(read_at, datetime.datetime) else None


def _rooms_known_as(hass: HomeAssistant, entry: RoombaConfigEntry) -> list[tuple[dict[str, Any], str]]:
    """`rooms_of`, each with the name the mission records and the
    estimates know it by (the account's on Classic, the shown one on
    Prime)."""
    data = entry.runtime_data
    state = reported_state(data)
    # Docked, a robot reports no mode; its learned times are kept under
    # what it is (a vacuum vacuums), as callbacks.py learns them (#286).
    mode = current_cleaning_mode(state) or robot_default_mode(state)
    cache = _cache(data)
    #: id, the name shown, map, type, and the name the area mapping and
    #: the estimates know the room by (the account's on Classic).
    rows: list[tuple[str, str, Any, Any, str]] = []
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        # EACH MAP'S OWN ROOMS (#321): the same number is a room on each
        # of two floors, under two names.
        maps = data.prime_room_map_ids or {}
        by_map = prime_names_by_map(data)
        regions_known = [
            (rid, map_id, name)
            for map_id, names in by_map.items() for rid, name in names.items()
        ] + [
            (rid, maps.get(rid), name)
            for rid, name in (data.prime_room_names or {}).items()
            if rid not in by_map.get(maps.get(rid) or "", {})
        ]
        for rid, map_id, name in sorted(regions_known, key=lambda r: (str(r[0]), str(r[1]))):
            if name:
                rows.append((str(rid), str(name), map_id, None, str(name)))
    else:
        # The room select's rooms, by its names (#292): the account's
        # names alone left out the rooms named in Roomba+ and listed a
        # room under a name `clean_room` sends elsewhere.
        cloud = data.cloud_coordinator
        regions = [r for r in (cloud.regions if cloud is not None else None) or [] if isinstance(r, dict)]
        by_id = {str(r.get("id") or r.get("region_id") or ""): r for r in regions}
        options = getattr(entry, "options", None) or {}
        for rid, name, _kind in classic_region_names(regions, [], options):
            region = by_id.get(rid) or {}
            # LOOKED UP BY THE ACCOUNT'S NAME. Only the shown name changed
            # (#292); area mappings and estimates still know a region by
            # the account's name, and the shown one found another room's
            # -- "Living Room" got region 6's estimate (review, B1). A
            # region the account has no name for has none of either.
            rows.append((
                rid, name, region.get("pmap_id"), region.get("region_type"),
                str(region.get("name") or ""),
            ))
    out: list[tuple[dict[str, Any], str]] = []
    for rid, name, map_id, kind, known_as in rows:
        out.append(({
            "id": rid,
            "name": name,
            "map_id": map_id,
            "type": kind,
            **async_room_area_fields(
                hass, entry, known_as,
                rid if data.connection_type is ConnectionType.CLOUD_ONLY else None,
                map_id=map_id,
            ),
            "estimate_sec": _estimate(entry, known_as),
            "estimate_quality": room_quality(cache, known_as, mode),
        }, known_as))
    return out


def _names_for(data: RoombaData, map_id: str | None) -> dict[str, str]:
    """{region id: name} for a record's room ids: its map's, then every map's."""
    names = prime_names_for_history(data, map_id)
    cloud = data.cloud_coordinator
    for by_map in ((cloud.regions_by_pmap if cloud is not None else None) or {}).values():
        if isinstance(by_map, dict):
            for rid, name in by_map.items():
                names.setdefault(str(rid), str(name))
    return names


def mission_summary(data: RoombaData, record: MissionRecord) -> dict[str, Any]:
    """One stored mission, in the shape every answer uses."""
    out: dict[str, Any] = {key: getattr(record, key) for key in _SUMMARY_FIELDS}
    outcome = mission_outcome(record) or {}
    out["type"] = outcome.get("type")
    for key in ("requested_rooms", "skipped_rooms", "missed_rooms"):
        out[key] = named_rooms(data, record, list(outcome.get(key) or []))
    # Classic records keep room names; Prime records region ids.
    if record.last_cleaned_rooms:
        out["cleaned_rooms"] = [str(r) for r in record.last_cleaned_rooms]
    else:
        names = _names_for(data, record.requested_map_id)
        out["cleaned_rooms"] = [
            names.get(str(r), str(r)) for r in record.rooms_cleaned or []
        ]
    out["rooms_source"] = record.rooms_source
    out["battery_used_pct"] = record.battery_used_pct
    out["estimated_duration_min"] = record.estimated_duration_min
    return out


def mission_detail(data: RoombaData, record: MissionRecord) -> dict[str, Any]:
    """mission_summary() plus the battery and what the run taught (B9, B12)."""
    out = mission_summary(data, record)
    for key in (
        "battery_start_pct", "battery_end_pct", "battery_recharged",
        "battery_used_pct_per_m2", "recharge_min",
    ):
        out[key] = getattr(record, key)
    out["nMssn"] = record.number
    learning = record.room_learning
    rows = [dict(r) for r in learning] if isinstance(learning, list) else room_learning(record)
    names = _names_for(data, record.requested_map_id)
    for row in rows:
        if "room" not in row:
            row["room"] = names.get(str(row.get("room_id")), row.get("room_id"))
    out["room_learning"] = rows
    # Where the figures came from: the cloud's room events (Classic with
    # an account, and every Prime mission), or room tracking as the run
    # went (Classic without one), which takes every room it measures.
    out["room_learning_source"] = (
        None if not rows
        else "room_tracking" if rows and "room" in (learning or [{}])[0]
        else "timeline"
    )
    return out


def missions_of(
    data: RoombaData, *, limit: int = 20, days: int | None = None
) -> list[dict[str, Any]]:
    """The newest stored missions first, at most `limit`, within `days`."""
    store: MissionStore | None = data.mission_store
    records = list(store.records) if store is not None else []
    since = (
        dt_util.utcnow() - datetime.timedelta(days=days) if days is not None else None
    )
    out: list[dict[str, Any]] = []
    for record in reversed(records):
        if since is not None:
            ended = dt_util.parse_datetime(str(record.ended_at or ""))
            if ended is None or ended < since:
                continue
        out.append(mission_summary(data, record))
        if len(out) >= limit:
            break
    return out


def find_mission(data: RoombaData, mission_id: str | None) -> MissionRecord | None:
    """A stored mission by id, or the newest one."""
    store: MissionStore | None = data.mission_store
    records = list(store.records) if store is not None else []
    if mission_id is None:
        return records[-1] if records else None
    return next((r for r in reversed(records) if r.id == mission_id), None)


def plan_clean(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
    rooms: list[str] | None = None,
    *,
    end_by: datetime.datetime | None = None,
) -> dict[str, Any]:
    """What a clean would take, started now, without starting it (B8).

    ROOMS IN THE ORDER GIVEN, each with its estimate and how good that is
    (estimate_quality). The total is their sum and the robot's fixed time
    per mission (4.9.0, mission_estimate: leaving the dock, the drives,
    the way home), and None when any room has no estimate -- a total that
    leaves a room out would look complete. A whole-home plan (no rooms)
    is what sensor_rooms.whole_home_estimate_sec() says: the home's rooms
    and the fixed time, else the robot's whole-home runs.

    NOT IN IT: a recharge on the way. `past_error` says how far the recent
    missions' estimates were off, recharges left out.

    `end_by`: whether the plan ends by then (`fits`); None when the total
    is not known.
    """
    data = entry.runtime_data
    now = dt_util.utcnow()
    known = {r["name"].casefold(): (r, known_as) for r, known_as in _rooms_known_as(hass, entry)}
    keys: list[Room] = []
    store: MissionStore | None = data.mission_store
    past = mission_estimate_error(store.records if store is not None else [])
    planned: list[dict[str, Any]] = []
    unknown: list[str] = []
    total: float | None
    if rooms:
        total = 0.0
        for name in rooms:
            found = known.get(str(name).casefold())
            if found is None:
                unknown.append(str(name))
                continue
            room, known_as = found
            keys.append(Room(str(room["id"]), known_as or room["name"]))
            planned.append({
                "room": room["name"],
                "area_id": room["area_id"],
                "estimate_sec": room["estimate_sec"],
                "estimate_quality": room["estimate_quality"],
            })
            if room["estimate_sec"] is None:
                total = None
            elif total is not None:
                total += room["estimate_sec"]
        if not planned:
            total = None
        if total is not None:
            total += overhead_sec(data)
        scope = "rooms"
    else:
        from .sensor_rooms import whole_home_estimate_sec  # noqa: PLC0415

        total = whole_home_estimate_sec(entry)
        scope = "whole_home"
    # WHAT `min_battery: auto` WOULD WAIT FOR (Card I34), by the same
    # rule, so a dialog can say it before the start. None where the rule
    # knows nothing -- the start would be refused then -- and for a room
    # list with a name the robot does not know.
    estimates = {key.name: room["estimate_sec"] for key, room in zip(keys, planned, strict=True)}

    def _minutes(room: Room) -> float | None:
        sec = estimates.get(room.name)
        return sec / 60 if isinstance(sec, (int, float)) and sec else None

    records = list(store.records) if store is not None else []
    battery_needed = (
        None if unknown or (rooms and not keys)
        else needed_battery(records, keys or None, _minutes)
    )
    end = now + datetime.timedelta(seconds=total) if total is not None else None
    if end_by is not None and end_by.tzinfo is None:
        end_by = end_by.replace(tzinfo=dt_util.get_default_time_zone())
    return {
        "scope": scope,
        "rooms": planned,
        "unknown_rooms": unknown,
        "rooms_without_estimate": [r["room"] for r in planned if r["estimate_sec"] is None],
        "total_sec": round(total) if total is not None else None,
        "start": now.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds") if end is not None else None,
        "end_by": end_by.isoformat(timespec="seconds") if end_by is not None else None,
        "fits": (end <= end_by) if end is not None and end_by is not None else None,
        "past_error": past,
        "battery_needed": battery_needed,
    }
