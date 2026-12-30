"""The parts of a Prime map from the cloud, in millimetres: rooms, names, walls,
carpets, zones and the dock. The map images draw them.

Why: docs/development/map-pictures.md#what-a-prime-map-is-made-of
"""

from __future__ import annotations

import contextlib
import dataclasses

import logging
from .models import prime_names_by_map, prime_names_on_map
from .prime_coordinator import prime_last_command, prime_region_names_from_command
from .structural_failures import record_failure, record_success
from .robot_log import robot_logger
from .prime_rest import prime_rest
from .reported_state import loaded_data
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Fired when `runtime_data.prime_room_names` gains entries.
SIGNAL_PRIME_ROOM_NAMES = "roomba_plus_prime_room_names_{}"

#: Sent when another map was chosen; the rooms map draws it.
SIGNAL_PRIME_MAP_CHOSEN = "roomba_plus_prime_map_chosen_{}"

#: Names over a restart. In `_STORAGE_KEYS_TO_REMOVE`, so they go with the entry.
PRIME_ROOM_NAMES_STORAGE_KEY = "roomba_plus_prime_room_names_{entry_id}"
_ROOM_NAMES_STORAGE_VERSION = 1

#: The cloud gives metres.

METRES_TO_MM = 1000.0


def _room_names_store(hass: Any, entry_id: str) -> Any:
    from homeassistant.helpers.storage import Store  # noqa: PLC0415

    return Store(
        hass,
        _ROOM_NAMES_STORAGE_VERSION,
        PRIME_ROOM_NAMES_STORAGE_KEY.format(entry_id=entry_id),
    )


async def async_restore_prime_room_names(hass: Any, config_entry: RoombaConfigEntry) -> None:
    """Take back the names of the last run before anything reads them. Names already there
    are newer and stay; a failed read is only logged.

    Why: docs/development/map-pictures.md#names-belong-to-a-map
    """
    runtime = loaded_data(config_entry)
    if runtime is None:
        return
    try:
        stored = await _room_names_store(hass, config_entry.entry_id).async_load()
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: could not read the saved room names", exc_info=True)
        return
    if not isinstance(stored, dict):
        return
    names = stored.get("names")
    if isinstance(names, dict):
        runtime.prime_room_names = {
            **{str(k): str(v) for k, v in names.items() if k and v},
            **(runtime.prime_room_names or {}),
        }
    by_map = stored.get("by_map")
    if isinstance(by_map, dict):
        runtime.prime_room_names_by_map = {
            **{
                str(m): {str(k): str(v) for k, v in kept.items() if k and v}
                for m, kept in by_map.items() if isinstance(kept, dict)
            },
            **prime_names_by_map(runtime),
        }
    map_ids = stored.get("map_ids")
    if isinstance(map_ids, dict):
        runtime.prime_room_map_ids = {
            **{str(k): str(v) for k, v in map_ids.items() if k and v},
            **(runtime.prime_room_map_ids or {}),
        }
    former = stored.get("former")
    if isinstance(former, dict):
        runtime.prime_former_room_names = {
            **{str(k): str(v) for k, v in former.items() if k and v},
            **(runtime.prime_former_room_names or {}),
        }


async def _async_save_prime_room_names(hass: Any, config_entry: RoombaConfigEntry) -> None:
    runtime = config_entry.runtime_data
    try:
        await _room_names_store(hass, config_entry.entry_id).async_save({
            "names": dict(runtime.prime_room_names or {}),
            "by_map": prime_names_by_map(runtime),
            "map_ids": dict(runtime.prime_room_map_ids or {}),
            "former": dict(runtime.prime_former_room_names or {}),
        })
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: could not save the room names", exc_info=True)


def regions_gone_from_map(
    map_ids: dict[str, str], p2map_id: str, current: set[str]
) -> set[str]:
    """The kept regions of this map that it no longer has. Only those known to be of this map;
    an answer without any region says nothing.
    """
    if not current:
        return set()
    return {rid for rid, mid in map_ids.items() if mid == p2map_id and rid not in current}


async def _async_current_regions(rest: Any, p2map_id: str, p2mapv_id: str) -> set[str]:
    """Ids of all rooms and zones of this version, named or not; empty if it cannot be
    read.
    """
    try:
        return {str(rid) for rid in await rest.get_map_region_ids(p2map_id, p2mapv_id) or []}
    except Exception:  # noqa: BLE001 -- then nothing is dropped
        _LOGGER.debug(
            "roomba_plus: could not read the regions of map %s", p2map_id, exc_info=True
        )
        return set()


async def _async_note_map_names(
    config_entry: RoombaConfigEntry,
    read: dict[str, dict[str, str]],
    current: dict[str, set[str]],
    listed: set[str] | None = None,
) -> None:
    """Take over the names read from maps, each for its own map. `current` has all region
    ids of a map, `listed` the maps the account has, if just asked. Older files may
    hold names of several maps mixed: those of a map go once it was read.
    Why: docs/development/map-pictures.md#names-belong-to-a-map
    """
    runtime = config_entry.runtime_data
    by_map = prime_names_by_map(runtime)
    known = listed | set(read) if listed else None
    # A missing version does not mean that a map is gone.
    versioned = set(runtime.prime_map_versions or {})
    _names_before = dict(runtime.prime_room_names or {})
    _map_ids_before = dict(runtime.prime_room_map_ids or {})
    _former_before = dict(runtime.prime_former_room_names or {})
    _kept = (dict(_names_before), dict(_map_ids_before), by_map, _former_before)
    several = len(
        set(by_map) | set(read) | versioned if known is None else known
    ) > 1

    updated = {
        map_id: dict(names) for map_id, names in by_map.items()
        if known is None or map_id in known
    }
    lost: list[tuple[str, str, str]] = []
    if known is not None:
        gone = {
            **{(mid, rid): _names_before[rid]
               for rid, mid in _map_ids_before.items() if rid in _names_before},
            **{(mid, rid): name for mid, names in by_map.items() for rid, name in names.items()},
        }
        lost += [(mid, rid, name) for (mid, rid), name in gone.items() if mid not in known]
        _map_ids_before = {rid: mid for rid, mid in _map_ids_before.items() if mid in known}
        for rid in {rid for _mid, rid, _name in lost} - set(_map_ids_before):
            _names_before.pop(rid, None)
    for p2map_id, names in read.items():
        unproven = p2map_id not in by_map
        if several and unproven and not names:
            # Nothing better known: the kept names stay until this map's regions are named.
            continue
        own = {
            rid: _names_before[rid]
            for rid, mid in _map_ids_before.items()
            if mid == p2map_id and rid in _names_before
        } if unproven else updated[p2map_id]
        for rid in regions_gone_from_map(
            dict.fromkeys(own, p2map_id), p2map_id, current.get(p2map_id) or set()
        ):
            lost.append((p2map_id, rid, own.pop(rid)))
        updated[p2map_id] = {**({} if several and unproven else own), **names}

    # Names from the last command fill gaps: some zones have their name only there. The
    # map's own names count more, since the user typed them.
    from_command: dict[str, str] = {}
    with contextlib.suppress(Exception):
        from_command = prime_region_names_from_command(runtime)
        last = prime_last_command(runtime)
        on_map = last.get("p2map_id") or last.get("pmap_id")
        here = known or (versioned | set(updated) if versioned else None)
        if on_map and here is not None and on_map not in here:
            from_command = {}
        for map_id, rid, _name in lost:
            if on_map in (None, map_id):
                from_command.pop(rid, None)
        from_command = {
            rid: name for rid, name in from_command.items()
            if f"{on_map}/{rid}" not in _former_before
        }
        if several and on_map in updated:
            updated[on_map] = {**from_command, **updated[on_map]}

    # One name per id, with its map. An id keeps its map as long as that has it.
    _map_ids = {
        rid: mid for rid, mid in _map_ids_before.items()
        if mid not in updated or rid in updated[mid]
    }
    for p2map_id, names in updated.items():
        for _region_id in names:
            _map_ids.setdefault(str(_region_id), p2map_id)
    existing = {
        **from_command,
        **{
            rid: name for rid, name in _names_before.items()
            if rid in _map_ids or rid not in _map_ids_before
        },
        **{rid: updated[mid][rid] for rid, mid in _map_ids.items() if mid in updated},
    }

    former = dict(_former_before)
    for p2map_id, rid, name in lost:
        # With its map, since a new map uses the number too.
        deleted = known is not None and p2map_id not in known
        former[f"{p2map_id}/{rid}" if deleted or rid in _map_ids else rid] = name
        if rid not in _map_ids:
            existing.pop(rid, None)
    back = {key for m, names in read.items() for rid in names for key in (rid, f"{m}/{rid}")}
    former = {key: name for key, name in former.items() if key not in back}

    runtime.prime_room_names_by_map = updated
    runtime.prime_room_names = existing
    runtime.prime_room_map_ids = _map_ids
    runtime.prime_former_room_names = former

    # Sensors for rooms are made when their names arrive. The hass comes from the
    # runtime data: a config entry has none.
    _hass = runtime.hass_ref
    if _hass is None:
        return
    if existing != _kept[0] or updated != by_map:
        from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: PLC0415

        async_dispatcher_send(
            _hass, SIGNAL_PRIME_ROOM_NAMES.format(config_entry.entry_id)
        )
    # Only after a change: this runs with every refresh.
    if (existing, _map_ids, updated, former) != _kept:
        await _async_save_prime_room_names(_hass, config_entry)


async def async_read_prime_map_names(config_entry: RoombaConfigEntry, versions: Any) -> None:
    """The names of every map of a robot with several, since only the chosen one is drawn.
    Read once per version. With one map only if another was deleted.
    """
    runtime = config_entry.runtime_data
    rest = prime_rest(runtime)
    found = {
        str(v["p2map_id"]): str(v.get("active_p2mapv_id") or "")
        for v in versions or []
        if isinstance(v, dict) and v.get("p2map_id")
    }
    done = runtime.prime_names_read
    if rest is None or not found:
        return
    kept = {*prime_names_by_map(runtime), *(runtime.prime_room_map_ids or {}).values()}
    gone = kept - set(found)
    for p2map_id in gone:
        done.pop(p2map_id, None)
    if len(found) < 2 and not gone:
        return
    read: dict[str, dict[str, str]] = {}
    current: dict[str, set[str]] = {}
    for p2map_id, version in found.items():
        if not version or done.get(p2map_id) == version:
            continue
        try:
            names = await rest.get_map_region_names(p2map_id, version)
        except Exception:  # noqa: BLE001 -- the names it had stay
            _LOGGER.debug(
                "roomba_plus: could not read the names of map %s", p2map_id, exc_info=True
            )
            continue
        done[p2map_id] = version
        read[p2map_id] = {str(rid): str(name) for rid, name in names.items() if rid and name}
        current[p2map_id] = await _async_current_regions(rest, p2map_id, version)
    if read or gone:
        await _async_note_map_names(config_entry, read, current, set(found))


def _ring_mm(geometry: Any) -> list[tuple[float, float]]:
    """The outer edge of a room in mm. Holes are left out: the app fills them too."""
    coords = getattr(geometry, "coordinates", None)
    if not coords:
        return []
    try:
        ring = [
            (float(x) * METRES_TO_MM, float(y) * METRES_TO_MM)
            for x, y in coords[0]
        ]
    except (TypeError, ValueError, IndexError):
        # Empty, so that the next source is tried.
        return []
    return ring if len(ring) >= 3 else []


def _geometry_candidates(room: Any) -> list[Any]:
    """Where a room's outline may be, best first: the app's own simplified one."""
    props = getattr(room, "properties", None)
    return [
        getattr(props, "simplified_geometry", None) if props else None,
        getattr(props, "geometry", None) if props else None,
        getattr(room, "simplified_geometry", None),
        getattr(room, "geometry", None),
    ]


async def async_build_prime_room_polygons(
    config_entry: RoombaConfigEntry, p2map_id: str
) -> tuple[
    dict[str, list[tuple[float, float]]],
    dict[str, str],
    dict[str, dict[str, Any]],
]:
    """Outlines and names of the rooms, from the map's metadata. A room without an outline
    is left out: a card could not show it.
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    if rest is None:
        return {}, {}, {}

    preferences: dict[str, dict[str, Any]] = {}
    try:
        map_data = await rest.get_map_metadata(p2map_id)
        # From the same answer, which saves a call.
        preferences.update(
            room_last_settings(getattr(map_data, "rooms_metadata", None))
        )
    except Exception:  # noqa: BLE001
        robot_logger(_LOGGER, config_entry).warning(
            "roomba_plus: could not read room geometry for map %s", p2map_id,
            exc_info=True,
        )
        return {}, {}, {}

    polygons: dict[str, list[tuple[float, float]]] = {}
    names: dict[str, str] = {}

    for room in getattr(map_data, "rooms_metadata", None) or []:
        room_id = getattr(room, "room_id", None)
        if not room_id:
            continue

        ring: list[tuple[float, float]] = []
        for candidate in _geometry_candidates(room):
            ring = _ring_mm(candidate)
            if ring:
                break
        if not ring:
            continue

        polygons[str(room_id)] = ring
        # Not every account has names here. A room without one is still drawn.
        names[str(room_id)] = getattr(room, "name", "") or f"Room {room_id}"

    _LOGGER.debug(
        "roomba_plus: built %d Prime room polygon(s) for map %s",
        len(polygons), p2map_id,
    )
    return polygons, names, preferences


def prime_calibration_points(
    polygons_mm: dict[str, list[tuple[float, float]]],
    mm_to_px_fn: Any,
) -> list[dict[str, dict[str, float]]] | None:
    """Three points for the map card. Corners of the rooms and not the dock, which can lie
    outside the picture. Nothing has to be matched as for a Classic map.
    """
    all_points = [pt for ring in polygons_mm.values() for pt in ring]
    if not all_points:
        return None

    xs = [x for x, _ in all_points]
    ys = [y for _, y in all_points]
    anchors_mm = [
        (min(xs), min(ys)),
        (max(xs), min(ys)),
        (max(xs), max(ys)),
    ]

    result: list[dict[str, dict[str, float]]] = []
    for x_mm, y_mm in anchors_mm:
        px_x, px_y = mm_to_px_fn(x_mm, y_mm)
        result.append({
            "vacuum": {"x": x_mm, "y": y_mm},
            "map": {"x": px_x, "y": px_y},
        })
    return result


@dataclass(frozen=True)
class PrimeFloorPlan:
    """The parts of a map's bundle that are drawn, in mm. Checked on two accounts."""

    room_names: dict[str, str]
    #: Outline of each room; on some robots only here.
    room_polygons: dict[str, list[tuple[float, float]]]
    #: Lines of the walls inside, with gaps at the doors.
    floor_plan: list[list[tuple[float, float]]]
    #: Areas, not lines. Outer and inner edges, each on its own.
    borders: list[list[tuple[float, float]]]
    #: Only "carpet" was ever seen here, so the rest is taken as hard floor.
    carpet: list[list[tuple[float, float]]]
    furniture: list[list[tuple[float, float]]]
    #: (x, y, heading), or None.
    dock: tuple[float, float, float] | None
    #: The zone files as they came, for when no mission is running.
    zone_layers: dict[str, Any] = dataclasses.field(default_factory=dict)
    #: Zones lie inside rooms, so they are kept apart and only outlined.
    zone_polygons: dict[str, list[tuple[float, float]]] = dataclasses.field(
        default_factory=dict
    )

    #: Its map: the live zones may be of another one.
    #: Why: docs/development/map-pictures.md#the-robot-is-drawn-only-on-its-own-map
    p2map_id: str | None = None


def _room_names_from_bundle(features: Any) -> dict[str, str]:
    """Names of the rooms from the bundle, as the app shows them.

    Why: docs/development/map-pictures.md#no-file-of-the-map-is-certain
    """
    if isinstance(features, dict) and features.get("type") == "Feature":
        features = {"features": [features]}

    names: dict[str, str] = {}
    for feature in (features or {}).get("features") or []:
        properties = feature.get("properties") or {}
        room_id = (
            feature.get("id")
            or properties.get("room_id")
            or properties.get("id")
        )
        name = properties.get("name")
        if room_id is not None and name:
            names[str(room_id)] = str(name)
    return names


def _zone_names_from_bundle(zone_layers: Any) -> dict[str, str]:
    """Names of the saved zones. Zones drawn for one mission have none."""
    names: dict[str, str] = {}
    layer = (zone_layers or {}).get("cleanZones")
    features = (layer or {}).get("features") if isinstance(layer, dict) else None
    for feature in features or []:
        if not isinstance(feature, dict):
            continue
        properties = feature.get("properties") or {}
        zone_id = properties.get("id") or feature.get("id")
        name = properties.get("name")
        if zone_id is not None and name:
            names[str(zone_id)] = str(name)
    return names


def _room_polygons_from_bundle(
    features: Any,
) -> dict[str, list[tuple[float, float]]]:
    """Outline of each room, or zone, in mm.

    Why: docs/development/map-pictures.md#no-file-of-the-map-is-certain
    """
    if isinstance(features, dict) and features.get("type") == "Feature":
        features = {"features": [features]}

    polygons: dict[str, list[tuple[float, float]]] = {}
    for feature in (features or {}).get("features") or []:
        properties = feature.get("properties") or {}
        room_id = (
            feature.get("id")
            or properties.get("room_id")
            or properties.get("id")
        )
        if room_id is None:
            continue
        rings = rings_mm({"features": [feature]})
        if rings:
            polygons[str(room_id)] = rings[0]
    return polygons


def rings_mm(
    features: Any, *, include_holes: bool = False
) -> list[list[tuple[float, float]]]:
    """Outer edges of the areas in mm; with `include_holes` the inner ones too, each as a path
    of its own.
    """
    rings: list[list[tuple[float, float]]] = []

    # One robot (Max 705) sends its borders as a single feature.
    if isinstance(features, dict) and features.get("type") == "Feature":
        features = {"features": [features]}

    for feature in (features or {}).get("features") or []:
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        kind = geometry.get("type")
        polygons = coords if kind == "MultiPolygon" else [coords]
        for polygon in polygons:
            for coordinates in (polygon if include_holes else polygon[:1]):
                try:
                    ring = [
                        (float(x) * METRES_TO_MM, float(y) * METRES_TO_MM)
                        for x, y in coordinates
                    ]
                except (TypeError, ValueError, IndexError):
                    continue
                if len(ring) >= 3:
                    rings.append(ring)
    return rings


def lines_mm(features: Any) -> list[list[tuple[float, float]]]:
    """Lines in mm, with the gaps at the doors."""
    lines: list[list[tuple[float, float]]] = []
    if isinstance(features, dict) and features.get("type") == "Feature":
        features = {"features": [features]}

    for feature in (features or {}).get("features") or []:
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        kind = geometry.get("type")
        if kind == "MultiLineString":
            paths = coords
        elif kind == "LineString":
            paths = [coords]
        elif kind == "Polygon":
            paths = coords
        elif kind == "MultiPolygon":
            paths = [ring for polygon in coords for ring in polygon]
        else:
            paths = []
        for path in paths:
            try:
                line = [
                    (float(x) * METRES_TO_MM, float(y) * METRES_TO_MM)
                    for x, y in path
                ]
            except (TypeError, ValueError, IndexError):
                continue
            if len(line) >= 2:
                if kind in {"Polygon", "MultiPolygon"} and line[0] != line[-1]:
                    line.append(line[0])
                lines.append(line)
    return lines


def _carpet_rings_mm(features: Any) -> list[list[tuple[float, float]]]:
    """Areas that say "carpet"; other floors may be listed one day. The key is `type`, which
    the library calls floor_type.
    """
    carpet: list[list[tuple[float, float]]] = []
    for feature in (features or {}).get("features") or []:
        if (feature.get("properties") or {}).get("type") != "carpet":
            continue
        carpet.extend(rings_mm({"features": [feature]}))
    return carpet


def _dock_from(features: Any) -> tuple[float, float, float] | None:
    """Place in mm and heading in radians."""
    for feature in (features or {}).get("features") or []:
        coords = (feature.get("geometry") or {}).get("coordinates")
        if not coords or len(coords) < 2:
            continue
        try:
            x, y = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            continue
        orientation = (feature.get("properties") or {}).get("orientation")
        return (
            x * METRES_TO_MM,
            y * METRES_TO_MM,
            float(orientation) if orientation is not None else 0.0,
        )
    return None


async def async_build_prime_floor_plan(
    config_entry: RoombaConfigEntry, p2map_id: str, p2mapv_id: str
) -> PrimeFloorPlan:
    """Walls, carpets, zones and dock, from the bundle. A cloud call of its own: when it
    fails, the rooms are still there.
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    empty = PrimeFloorPlan(
        room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[],
        furniture=[], dock=None, p2map_id=p2map_id,
    )
    if rest is None:
        return empty

    try:
        from roombapy_prime.models.map_bundle import parse_map_bundle  # noqa: PLC0415

        link = await rest.get_map_geojson_link(p2map_id, p2mapv_id)
        url = link.get("map_url") or next(
            (v for v in link.values() if isinstance(v, str) and v.startswith("http")),
            None,
        )
        if not url:
            return empty
        parsed = parse_map_bundle(await rest.download_map_bundle(url))
        record_success("map bundle read")
    except Exception:  # noqa: BLE001
        record_failure("map bundle read", "downloading the bundle")
        _LOGGER.debug(
            "roomba_plus: could not read the map bundle for %s", p2map_id, exc_info=True
        )
        return empty

    # Any file may be missing. The names also go to the runtime data, for the calendar.
    # Why: docs/development/map-pictures.md#no-file-of-the-map-is-certain
    names_for_others = _room_names_from_bundle(parsed.get("rooms"))
    # A number that is a room and a zone gets the name of the room.
    zone_names = _zone_names_from_bundle(
        {"cleanZones": parsed.get("cleanZones")}
    )
    names_for_others = {**zone_names, **names_for_others}
    runtime = loaded_data(config_entry)
    if runtime is not None and names_for_others:
        # From the version document, plus the bundle's own: not every account's document
        # was seen.
        listed = await _async_current_regions(rest, p2map_id, p2mapv_id)
        await _async_note_map_names(
            config_entry, {p2map_id: names_for_others},
            {p2map_id: listed and listed | set(names_for_others)},
        )

    plan = PrimeFloorPlan(
        p2map_id=p2map_id,
        # The live bundle comes only during a mission; zones hardly change.
        zone_layers={
            name: parsed.get(name)
            for name in ("cleanZones", "adHocCleanZones", "policyZones")
            if parsed.get(name)
        },
        # All names known for this map, so that the picture and the calendar agree. Those of
        # the rooms file count most.
        room_names={
            **prime_names_on_map(runtime, p2map_id),
            **_room_names_from_bundle(parsed.get("rooms")),
        },
        room_polygons=_room_polygons_from_bundle(parsed.get("rooms")),
        zone_polygons=_room_polygons_from_bundle(parsed.get("cleanZones")),
        floor_plan=lines_mm(parsed.get("floorPlan")),
        # With the inner edges: borders are drawn as lines.
        borders=rings_mm(parsed.get("borders"), include_holes=True),
        carpet=_carpet_rings_mm(parsed.get("floorTypes")),
        furniture=rings_mm(parsed.get("furniture")),
        dock=_dock_from(parsed.get("dockPose")),
    )
    _LOGGER.debug(
        "roomba_plus: floor plan for %s -- %d border(s), %d carpet area(s), dock %s",
        p2map_id, len(plan.borders), len(plan.carpet),
        "found" if plan.dock else "absent",
    )
    return plan


#: The mode's number does not give the name of its profile: 2 is "normal" on one
#: robot and "smart" on another.


def room_last_settings(rooms: Any) -> dict[str, dict[str, Any]]:
    """The settings each room was last cleaned with. Not those set in the app: compared
    on one robot, they differed in all 11 rooms.

    {room_id: {suction_level, two_pass, carpet_boost, scrub, operating_mode}}; what
    a room did not report is missing. `profile` is left out, it was wrong.
    """
    preferences: dict[str, dict[str, Any]] = {}
    for room in rooms or []:
        room_id = getattr(room, "room_id", None)
        if room_id is None:
            continue
        mode = getattr(room, "last_operating_mode", None)
        defaults = getattr(room, "operating_mode_defaults", None) or {}
        # `last_operating_mode` says which entry was used. The library gives an object
        # (`CommandParams`), not a dict.
        settings = defaults.get(str(mode)) if mode is not None else None
        if settings is None:
            continue

        entry: dict[str, Any] = {}
        for attr in ("suction_level", "two_pass", "carpet_boost", "scrub"):
            value = getattr(settings, attr)
            if value is not None:
                entry[attr] = value
        if entry:
            entry["operating_mode"] = mode
            preferences[str(room_id)] = entry
    return preferences
