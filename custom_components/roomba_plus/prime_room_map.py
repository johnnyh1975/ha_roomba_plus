"""Prime room maps, built the way Classic builds them.

WHAT CLASSIC DOES, AND WHY IT MATTERS HERE.

`RoombaRoomsImage` draws room polygons onto a dark canvas with rotating
per-room fill colours, and does **not** draw the room names into the
image. That is deliberate: since v2.7.3 the names are exposed as entity
ATTRIBUTES instead, because the xiaomi-vacuum-map-card renders its own
name overlay from them. Drawing them into the PNG as well would double
them up.

That is worth stating plainly, because "add a room map with names"
sounds like it means labels in the image, and for Classic it means the
opposite: coloured polygons in the image, names in the attributes.

So this file produces exactly the two things the Classic path consumes:

  - `{room_id: [(x_mm, y_mm), ...]}` -- polygons, for rendering
  - `{room_id: name}` -- for the attribute payload

Everything downstream (canvas, fill palette, outline colour, auto-fit,
the attribute shape the card expects) is the existing Classic code.

UNITS. Prime reports metres; the renderer works in millimetres. Getting
that wrong collapses every room into a few pixels and produces a map
that looks broken rather than empty, so the conversion is a named
constant rather than an inline 1000.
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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Fired when `runtime_data.prime_room_names` gains entries.
SIGNAL_PRIME_ROOM_NAMES = "roomba_plus_prime_room_names_{}"

#: Sent when the map select chose another map; the rooms map draws it.
SIGNAL_PRIME_MAP_CHOSEN = "roomba_plus_prime_map_chosen_{}"

#: Where the room names are kept between restarts (4.2.22). Listed in
#: `_STORAGE_KEYS_TO_REMOVE`, so deleting the entry deletes them.
PRIME_ROOM_NAMES_STORAGE_KEY = "roomba_plus_prime_room_names_{entry_id}"
_ROOM_NAMES_STORAGE_VERSION = 1

#: Prime coordinates are metres, the renderer works in millimetres.

METRES_TO_MM = 1000.0


def _room_names_store(hass: Any, entry_id: str) -> Any:
    from homeassistant.helpers.storage import Store  # noqa: PLC0415

    return Store(
        hass,
        _ROOM_NAMES_STORAGE_VERSION,
        PRIME_ROOM_NAMES_STORAGE_KEY.format(entry_id=entry_id),
    )


async def async_restore_prime_room_names(hass: Any, config_entry: Any) -> None:
    """Put the room names from the last run back before anything reads them.

    THEY WERE KEPT IN MEMORY ONLY. Every start-up began without names
    until the map had been read, and everything set up before that saw
    region numbers: the history (`10`, `11`, ...) and, until 4.2.22, no
    per-room sensors at all (@mrsnyds). Reading the map is a cloud call
    that can fail or be slow, and it runs in the map entity, which a user
    can disable.

    Names already in memory win: they are this run's. A failed read is
    logged and ignored -- the map still supplies them as before.
    """
    runtime = getattr(config_entry, "runtime_data", None)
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
            **(getattr(runtime, "prime_room_names", None) or {}),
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
            **(getattr(runtime, "prime_room_map_ids", None) or {}),
        }
    former = stored.get("former")
    if isinstance(former, dict):
        runtime.prime_former_room_names = {
            **{str(k): str(v) for k, v in former.items() if k and v},
            **(getattr(runtime, "prime_former_room_names", None) or {}),
        }


async def _async_save_prime_room_names(hass: Any, config_entry: Any) -> None:
    runtime = config_entry.runtime_data
    try:
        await _room_names_store(hass, config_entry.entry_id).async_save({
            "names": dict(getattr(runtime, "prime_room_names", None) or {}),
            "by_map": prime_names_by_map(runtime),
            "map_ids": dict(getattr(runtime, "prime_room_map_ids", None) or {}),
            "former": dict(getattr(runtime, "prime_former_room_names", None) or {}),
        })
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: could not save the room names", exc_info=True)


def regions_gone_from_map(
    map_ids: dict[str, str], p2map_id: str, current: set[str]
) -> set[str]:
    """The kept regions of this map that it no longer has (#300).

    Only regions recorded as THIS map's: one without a map (named by a
    command alone) or of another map is not judged by it. No current
    region at all is an answer that says nothing, not an empty map.
    """
    if not current:
        return set()
    return {rid for rid, mid in map_ids.items() if mid == p2map_id and rid not in current}


async def _async_current_regions(rest: Any, p2map_id: str, p2mapv_id: str) -> set[str]:
    """Every region id of the map version, rooms and zones, named or not;
    empty where its document cannot be read."""
    try:
        return {str(rid) for rid in await rest.get_map_region_ids(p2map_id, p2mapv_id) or []}
    except Exception:  # noqa: BLE001 -- then nothing is dropped
        _LOGGER.debug(
            "roomba_plus: could not read the regions of map %s", p2map_id, exc_info=True
        )
        return set()


async def _async_note_map_names(
    config_entry: Any,
    read: dict[str, dict[str, str]],
    current: dict[str, set[str]],
    listed: set[str] | None = None,
) -> None:
    """Take the names read from one or more maps into the runtime data.

    EACH MAP'S NAMES BY THEMSELVES (#321, @arielgr). One name per region
    id let the map read last rename the rooms of every other map that uses
    the same numbers, while the id kept the map it was first seen on.

    `current` holds every region id a map has, named or not. Names kept
    from before 4.9.1 may already be mixed: on a robot with several maps
    they are dropped for a map once that map has been read.

    `listed`: the maps the account has, where the caller just asked. A MAP
    DELETED IN THE APP GOES WITH ITS NAMES (review of 4.9.1b8). A home
    mapped again numbers its rooms from the start, and the old map's
    "Kitchen" stayed the name of the new map's bedroom.
    """
    runtime = config_entry.runtime_data
    by_map = prime_names_by_map(runtime)
    known = listed | set(read) if listed else None
    # Not evidence that a map is gone: setup keeps none without a version.
    versioned = set(getattr(runtime, "prime_map_versions", None) or {})
    _names_before = dict(getattr(runtime, "prime_room_names", None) or {})
    _map_ids_before = dict(getattr(runtime, "prime_room_map_ids", None) or {})
    _former_before = dict(getattr(runtime, "prime_former_room_names", None) or {})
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
            # Nothing to replace the kept names with: they stay, in the
            # flat view, until a reading names this map's regions.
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

    # COMMAND NAMES FILL WHAT THE MAP LEAVES BLANK.
    #
    # Zone names live in `lastCommand.regions[].region_name`, not in
    # the bundle -- APK 3.0.0's own resolver reads them from there.
    # @chairstacker has eight zones with no map name and an app
    # timeline that labels them anyway.
    #
    # Below the map names rather than above: a name someone typed
    # into the map editor beats one carried along by whichever
    # command last cleaned the region.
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

    # THE FLAT VIEW: one map per id, and the name that map gives it. An
    # id keeps its map as long as the map has it, so a name and its map
    # always belong together.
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
        # A deleted map's under its map only: the new map has the number.
        deleted = known is not None and p2map_id not in known
        former[f"{p2map_id}/{rid}" if deleted or rid in _map_ids else rid] = name
        if rid not in _map_ids:
            existing.pop(rid, None)
    # A region that is back is not a former one.
    back = {key for m, names in read.items() for rid in names for key in (rid, f"{m}/{rid}")}
    former = {key: name for key, name in former.items() if key not in back}

    runtime.prime_room_names_by_map = updated
    runtime.prime_room_names = existing
    runtime.prime_room_map_ids = _map_ids
    runtime.prime_former_room_names = former

    # TELL ANYONE WAITING. Region names are filled HERE, during a map
    # build -- not by the status coordinator. Entities built from them had
    # no way to learn they had arrived, so the per-region sensors were
    # created only if a map happened to be built before the sensor
    # platform set up, and vanished on reload when it was not
    # (@chairstacker, #84).
    #
    # The hass is FROM RUNTIME DATA: `config_entry.hass` does not exist,
    # so reading it gave None and this signal was never sent (@mrsnyds,
    # Roomba 105).
    _hass = getattr(runtime, "hass_ref", None)
    if _hass is None:
        return
    if existing != _kept[0] or updated != by_map:
        from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: PLC0415

        async_dispatcher_send(
            _hass, SIGNAL_PRIME_ROOM_NAMES.format(config_entry.entry_id)
        )
    # AND KEEP THEM for the next start-up (4.2.22), only when something
    # changed: this runs on every map refresh.
    if (existing, _map_ids, updated, former) != _kept:
        await _async_save_prime_room_names(_hass, config_entry)


async def async_read_prime_map_names(config_entry: Any, versions: Any) -> None:
    """The names of EVERY map, on a robot with several (#321).

    Only the map on screen is built, so the other one was named by
    whatever had been kept -- or by the map on screen, where the two
    share a region id. Read from each map's version document, once per
    version; a robot with one map asks only when another one was deleted.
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
    """A room's outer ring, converted to millimetres.

    Only `coordinates[0]`: interior rings are ignored, which matches
    what the app does elsewhere. A room with a hole would render filled,
    and for a floor plan that is the right answer.
    """
    coords = getattr(geometry, "coordinates", None)
    if not coords:
        return []
    try:
        ring = [
            (float(x) * METRES_TO_MM, float(y) * METRES_TO_MM)
            for x, y in coords[0]
        ]
    except (TypeError, ValueError, IndexError):
        # Present but not a coordinate ring. Returning [] lets the next
        # geometry candidate be tried instead of masking it.
        return []
    return ring if len(ring) >= 3 else []


def _geometry_candidates(room: Any) -> list[Any]:
    """Geometry sources for one room, in order of preference.

    `simplified_geometry` first when the cloud supplies one: it is the
    app's own reduced outline, so using it keeps our rendering closer to
    what the user sees in the iRobot app, with fewer points to draw.
    """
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
    """Room polygons in millimetres, and their names.

    Returns the two structures the Classic rooms-map path already
    consumes, so nothing about rendering or the attribute payload needs
    a Prime variant.

    A room whose geometry cannot be read is omitted rather than kept:
    keeping it would put an entry in the card's room list that has no
    outline to highlight.
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    if rest is None:
        return {}, {}, {}

    preferences: dict[str, dict[str, Any]] = {}
    try:
        map_data = await rest.get_map_metadata(p2map_id)
        # PREFERENCES COME FROM THIS SAME RESPONSE. Reading them in a
        # separate function meant a second get_map_metadata() per map
        # refresh -- for identical data, while the comment beside it
        # claimed "so no extra request".
        #
        # Returned alongside rather than fetched again, because the
        # caller wants both every time.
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
        # A NAME IS NOT GUARANTEED. Two real captures differ: one
        # account's rooms_metadata carries `name` for every room
        # ("Salon", "Bureau", "Couloir"), another's carries none at all
        # -- same firmware family, same endpoint.
        #
        # Stored as an empty string rather than skipped: the room still
        # has an outline worth drawing, and the caller supplies its own
        # "Room <id>" fallback for the label. Dropping unnamed rooms
        # would leave holes in the floor plan.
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
    """Three anchor pairs for xiaomi-vacuum-map-card.

    WHY PRIME NEEDS ITS OWN, AND WHY IT IS SHORTER.

    UmfAligner.calibration_points() does the same job for Classic, but
    it is gated on `self._aligned` -- the state reached once the cloud's
    UMF map has been fitted onto the robot's pose coordinate space. That
    fitting is the hard part of the Classic path, and Prime does not
    have it: the cloud hands over polygons already in the robot's own
    coordinates. There is nothing to align, so the gate would simply
    never open.

    ANCHOR CHOICE IS COPIED DELIBERATELY, including the reasoning.
    Classic used the dock origin (0, 0) as its first anchor until
    v2.7.2, and for a robot docked in a corner -- against a wall, which
    is where people put them -- that point maps OUTSIDE the rendered
    image and corrupts the card's affine transform. Three bounding-box
    corners are always inside it.

    That bug would have reproduced here exactly: Prime map origins are
    wherever the robot first docked, so (0, 0) is a corner far more
    often than not.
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
    """The parts of a Prime map bundle worth drawing.

    All three came from the same tester capture and are field-confirmed
    on two accounts, which matters: they were modelled from decompiled
    serializer classes and never checked against real data until 30 July
    2026 -- the same position `set_virtual_wall` was in while it looked
    complete and failed for months.

    Everything is millimetres by the time it lands here.
    """

    #: {room_id: name} from rooms.geojson, where the app appears to read
    #: them. Empty when the bundle has no rooms layer.
    #: The raw `cleanZones`, `adHocCleanZones` and `policyZones` files,
    #: unparsed. The renderer knows their shape; this only has to keep
    #: them so they are available when no mission is running.
    room_names: dict[str, str]
    #: {room_id: ring_mm} from rooms.geojson. On several robots this is
    #: the ONLY place outlines exist -- get_map_metadata() returns names
    #: and cleaning defaults but no geometry.
    room_polygons: dict[str, list[tuple[float, float]]]
    #: Fine-grained floor-plan outlines, including interior walls and
    #: doorway cut-outs.  These are separate from cleanable room polygons.
    floor_plan: list[list[tuple[float, float]]]
    #: Wall and boundary areas. MultiPolygon on the wire, so these are
    #: AREAS rather than lines -- confirmed, and worth stating because
    #: guessing lines would draw thin strokes where solid regions belong.
    #: Stored as separate exterior and interior outline paths.
    borders: list[list[tuple[float, float]]]
    #: Carpeted areas. The only observed floor_type value is "carpet",
    #: which suggests the file lists carpet rather than classifying every
    #: surface -- anything uncovered is hard floor by omission. Not
    #: confirmed: a robot with no carpet would settle it.
    carpet: list[list[tuple[float, float]]]
    #: Detected furniture outlines from the saved map.
    furniture: list[list[tuple[float, float]]]
    #: Dock position and which way it faces, or None.
    dock: tuple[float, float, float] | None
    #: The raw `cleanZones`, `adHocCleanZones` and `policyZones` files,
    #: unparsed. The renderer knows their shape; this only has to keep
    #: them so they are available when no mission is running.
    zone_layers: dict[str, Any] = dataclasses.field(default_factory=dict)
    #: Saved clean zones, same shape as `room_polygons`.
    #:
    #: Separate from rooms because a zone sits INSIDE one -- drawing
    #: them together would put a filled shape on top of the room it
    #: belongs to. They are outlined instead.
    zone_polygons: dict[str, list[tuple[float, float]]] = dataclasses.field(
        default_factory=dict
    )

    #: Which map this plan describes.
    #:
    #: NEEDED FOR THE MULTI-MAP CASE. The renderer prefers the LIVE
    #: bundle's zone layers over the saved ones, and the live bundle
    #: belongs to whichever map the robot is currently DRIVING -- not
    #: necessarily the one the dropdown selected.
    #:
    #: @chairstacker selected Master_Bathroom while a Whole_House
    #: mission ran and saw Whole_House's clean and keep-out boundaries
    #: drawn over the bathroom. Two sets of maps switching correctly,
    #: one set of zones that was simply on or off.
    #:
    #: Without an id on both sides there is nothing to compare, so the
    #: renderer had no way to notice.
    p2map_id: str | None = None


def _room_names_from_bundle(features: Any) -> dict[str, str]:
    """{room_id: name} from the bundle's rooms layer.

    A SECOND SOURCE, and on at least one account the more complete one.
    @DaRealGuGu's N185240 returns four rooms from get_map_metadata();
    three carry a name and the fourth carries none -- yet his iRobot app
    shows all four, the fourth being "Cuisine". The app is reading a name
    this endpoint does not return, and rooms.geojson carries `name` per
    feature.

    @jouwdan reached the same conclusion from a Roomba Max 705 by a
    different route (PR #63).

    Used as the PREFERRED source where present, because it is the one
    that matches what the user sees in the app. Metadata names remain the
    fallback: they are field-confirmed on three accounts and this layer
    is not guaranteed to exist.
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
    """{zone_id: name} from the bundle's `cleanZones` layer.

    ZONES HAVE NAMES AND NOBODY READ THEM. `_room_names_from_bundle`
    above reads the `rooms` layer only, so a zone fell through to the
    `Zone {id}` fallback everywhere -- calendar summaries, room lists,
    the map.

    Two testers reported it independently and neither was answered:
    @connormxy ("the zones seem to lack a name but have a number") and
    @chairstacker ("zone names are missing, though -- just as they are
    in the Whole_House map", i.e. on both of his maps and therefore not
    a multi-map problem).

    `CleanZoneFeatureProperties` carries `name`, and it is the one field
    distinguishing a saved clean zone from an ad-hoc one -- which is why
    only `cleanZones` is read here. An ad-hoc zone is a rectangle
    somebody drew for one run and has no name to find.
    """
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
    """{room_id: ring in mm} from the bundle's rooms layer.

    ON SEVERAL ROBOTS THIS IS THE ONLY SOURCE. get_map_metadata()
    returns names, types and cleaning defaults per room, but no
    geometry -- confirmed on a G185020 (@chairstacker, rooms map
    permanently unavailable) and an N185240 (@DaRealGuGu, metadata with
    no geometry field). @jouwdan reported the same from a Roomba Max 705
    and said outright that outlines live in rooms.geojson (PR #63).

    Three robots, three routes, one answer -- and the rooms map was
    unavailable on all of them because it looked in the metadata only.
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
    """GeoJSON polygon rings in millimetres.

    By default, return only each polygon's exterior ring. With
    ``include_holes=True``, also return its interior rings as separate
    paths, suitable for outlining rather than filling polygon areas.
    """
    rings: list[list[tuple[float, float]]] = []

    # A BARE FEATURE IS ALSO VALID GeoJSON, and at least one robot sends
    # one: the Roomba Max 705 returns its border layer as a single
    # Feature rather than a FeatureCollection (reported by @jouwdan,
    # PR #63).
    #
    # Reading only `features` silently yielded nothing on that robot --
    # no error, just a map without walls. Normalised here so every
    # caller gets the same shape.
    if isinstance(features, dict) and features.get("type") == "Feature":
        features = {"features": [features]}

    for feature in (features or {}).get("features") or []:
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        kind = geometry.get("type")
        # MultiPolygon nests one level deeper than Polygon.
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
    """GeoJSON line paths in millimetres, retaining wall openings."""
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
    """Rings whose properties say "carpet".

    Filtered rather than taking everything: the file may one day list
    other surfaces, and colouring hard floor as carpet is worse than
    drawing nothing.

    THE WIRE KEY IS `type`, not `floor_type`. A GeoJSON feature already
    has three other `type` keys around it -- the collection's, the
    feature's and the geometry's -- which is why the library names the
    attribute differently, and why a tester asked to grep for
    "floor_type" found nothing.
    """
    carpet: list[list[tuple[float, float]]] = []
    for feature in (features or {}).get("features") or []:
        if (feature.get("properties") or {}).get("type") != "carpet":
            continue
        carpet.extend(rings_mm({"features": [feature]}))
    return carpet


def _dock_from(features: Any) -> tuple[float, float, float] | None:
    """Dock position and orientation, in millimetres and radians."""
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
    """Walls, carpet and the dock, from the map bundle.

    A SEPARATE CLOUD CALL from the room polygons: rooms come from
    get_map_metadata(), this needs the bundle downloaded and unpacked.
    Kept separate rather than merged so a bundle failure costs the floor
    plan and not the rooms -- the rooms are what the map is for.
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

    # EVERY FILE IS OPTIONAL, and that is confirmed rather than
    # defensive. APK analysis: P2MapBundleContentHolder carries
    # `Map<String, byte[]> featureData` whose keys come from manifest.json
    # at runtime, and FeatureType is a Java generic parameter rather than
    # an enumeration -- there is no fixed set of files a bundle can hold.
    # The server decides per map which features it generates.
    #
    # Confirmed in the field too: one account's bundle has five files
    # (borders, dockPose, manifest, metadata, rooms) and another's has
    # eight, and the five-file set INCLUDES two that were previously
    # taken for extras of the eight-file set. It is not a per-SKU split.
    #
    # So: .get() throughout, absent means empty, and nobody should ever
    # add a required-file list here.
    # KEPT WHERE OTHER READERS CAN SEE THEM.
    #
    # The calendar builds its summaries from the schedule coordinator's
    # names and showed `Zone 10` for rooms this bundle names correctly
    # (@utkjmitch, a four-map account). One fetch, two consumers.
    names_for_others = _room_names_from_bundle(parsed.get("rooms"))
    # ZONES TOO, AND THEY WERE MISSING FROM THIS EXACT LINE.
    #
    # The `Zone 10` fix above read the rooms layer and stopped there, so
    # a saved clean zone still fell through to `Zone {id}` in every
    # consumer -- which is what @connormxy and @chairstacker each
    # reported without either being answered.
    #
    # Rooms win a collision: a region id appearing in both layers is a
    # room the user also drew a zone over, and the room name is the one
    # they set deliberately.
    zone_names = _zone_names_from_bundle(
        {"cleanZones": parsed.get("cleanZones")}
    )
    names_for_others = {**zone_names, **names_for_others}
    runtime = getattr(config_entry, "runtime_data", None)
    if runtime is not None and names_for_others:
        # WHAT THE MAP HAS LOST GOES (#300). Names were only ever added,
        # so a room merged away in the app stayed in every list, as a
        # zone, across restarts. The version document lists rooms and
        # zones; the bundle's own are added because not every account's
        # document has been seen.
        listed = await _async_current_regions(rest, p2map_id, p2mapv_id)
        await _async_note_map_names(
            config_entry, {p2map_id: names_for_others},
            {p2map_id: listed and listed | set(names_for_others)},
        )

    plan = PrimeFloorPlan(
        p2map_id=p2map_id,
        # THE ZONE LAYERS, KEPT RATHER THAN DROPPED.
        #
        # The renderer read them from the LIVE bundle, which arrives on
        # a map-update message -- that is, only while a mission runs.
        # @chairstacker ticked the three zone boxes, reloaded twice, and
        # saw nothing: correct, because a reload does not produce a live
        # bundle. Only driving does.
        #
        # Zones barely ever change, and nobody checks their keep-out
        # areas while the robot is mid-clean. This bundle is fetched
        # whenever the room map is built and carries the same three
        # files, so it is the right fallback.
        zone_layers={
            name: parsed.get(name)
            for name in ("cleanZones", "adHocCleanZones", "policyZones")
            if parsed.get(name)
        },
        # THE MERGED NAMES, NOT JUST THE ROOMS LAYER.
        #
        # @chairstacker (#64): zone names appeared in his calendar
        # entries and not on the map. Everything above merges three
        # sources -- the bundle's rooms layer, its `cleanZones` layer,
        # and `lastCommand.regions[].region_name` -- and writes the
        # result to `runtime.prime_room_names`. The renderer was then
        # handed `_room_names_from_bundle(parsed["rooms"])`, the rooms
        # layer ALONE, so every zone name the merge had just resolved
        # was dropped on the way to the picture.
        #
        # The calendar reads the merged store, which is why the same
        # names showed up there. Nothing was missing from the data; it
        # was not being passed on.
        #
        # Rooms-layer names still win: they are what the merge already
        # ranks highest, and re-applying them here keeps this call
        # independent of whether the merge above ran at all.
        room_names={
            **prime_names_on_map(runtime, p2map_id),
            **_room_names_from_bundle(parsed.get("rooms")),
        },
        room_polygons=_room_polygons_from_bundle(parsed.get("rooms")),
        # ZONES HAVE GEOMETRY TOO. `CleanZoneFeature` carries a Polygon
        # beside its name, and nothing read it -- so a zone had a name
        # in `prime_room_names` and no shape to attach it to, which is
        # why @chairstacker's map showed zone names nowhere while his
        # diagnostics carried all of them (#84).
        #
        # `_room_polygons_from_bundle` is already generic: it keys on
        # `feature.id`, which a zone has.
        zone_polygons=_room_polygons_from_bundle(parsed.get("cleanZones")),
        floor_plan=lines_mm(parsed.get("floorPlan")),
        # Unlike filled regions, borders are outlined ring by ring: retain
        # interior rings without inferring walls or changing room membership.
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


#: NO MAPPING FROM OPERATING MODE TO PROFILE NAME. Removed 31 July 2026.
#:
#: There was one here, built from a single account:
#:
#:     2 -> normal   4 -> normal   32 -> light   512 -> deep
#:
#: A second account disproved it. @DaRealGuGu's N185240 reports
#: operatingMode 2 with profile "smart" where @chairstacker's G185020
#: reports the same mode as "normal". The number does not determine the
#: name, and "smart" was not in the table at all.
#:
#: The profile string is read straight from the robot's own
#: operating_mode_defaults instead. When it is absent, no profile is
#: reported -- guessing one from the mode number is precisely what turned
#: out to be wrong.


def room_last_settings(rooms: Any) -> dict[str, dict[str, Any]]:
    """The settings each room was last cleaned with.

    NOT WHAT IS SET IN THE iROBOT APP, which this was built for and named
    after. @tmendo compared the two on his Mini (4.9.1b5): the app said
    *Normal*, suction 2, one pass; the map's `operating_mode_defaults` had
    the values of the last command that cleaned the room, on all 11 rooms.
    The app's code does not know the field either. Where the app keeps a
    room's own settings is not known.

    Returns {room_id: {suction_level, two_pass, carpet_boost, scrub,
    operating_mode}}, omitting whatever a given room does not carry. An
    absent key means the robot did not report it, which is different from
    a zero. `profile` is left out: it said `light` for every room of his,
    beside suction 4 and two passes.
    """
    preferences: dict[str, dict[str, Any]] = {}
    for room in rooms or []:
        room_id = getattr(room, "room_id", None)
        if room_id is None:
            continue
        mode = getattr(room, "last_operating_mode", None)
        defaults = getattr(room, "operating_mode_defaults", None) or {}
        # The defaults are keyed by mode, and last_operating_mode says
        # which one was actually used. Reading any other key would
        # report a setting for a mode the room is not in.
        #
        # THE LIBRARY'S OBJECT, NOT THE WIRE'S DICT (4.9.1, @tmendo).
        # roombapy-prime hands each mode's settings over as a
        # `CommandParams`. This asked for a dict, so it skipped every
        # room of every robot, and the tests fed it dicts.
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
