"""From a room of the robot to an area of Home Assistant.

Why: docs/development/tracker.md#from-a-room-to-an-area
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import entity_registry as er

from .models import (
    ConnectionType,
    prime_names_by_map,
    prime_names_here,
    prime_region_map,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: In the options of the registry entry, `area_mapping` and `last_seen_segments`. An older Home
#: Assistant has neither.
_VACUUM_DOMAIN = "vacuum"
_AREA_MAPPING_KEY = "area_mapping"
_SEEN_SEGMENTS_KEY = "last_seen_segments"


def _vacuum_options(options: Any) -> dict[str, Any]:
    raw = (options or {}).get(_VACUUM_DOMAIN)
    return raw if isinstance(raw, dict) else {}


def _mapping_from_options(options: Any) -> dict[str, str]:
    """{segment id: area id}. Home Assistant has it the other way round, with a list per area."""
    raw = _vacuum_options(options).get(_AREA_MAPPING_KEY)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for area_id, segment_ids in raw.items():
        if isinstance(segment_ids, str):
            segment_ids = [segment_ids]
        if not isinstance(segment_ids, (list, tuple)):
            continue
        for segment_id in segment_ids:
            out.setdefault(str(segment_id), str(area_id))
    return out


def _seen_segments(options: Any) -> list[dict[str, Any]]:
    raw = _vacuum_options(options).get(_SEEN_SEGMENTS_KEY)
    if not isinstance(raw, list):
        return []
    return [seg for seg in raw if isinstance(seg, dict)]


def _vacuum_entries(hass: HomeAssistant, config_entry: RoombaConfigEntry) -> list[Any]:
    registry = er.async_get(hass)
    return [
        entry
        for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id)
        if entry.domain == _VACUUM_DOMAIN
    ]


def _is_zone_segment(segment_id: str) -> bool:
    # "zid_..." on Prime, "<map>_zid_<id>" on Classic.
    return "zid_" in segment_id


def async_area_for_segment(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, segment_id: str
) -> str | None:
    """The area of a segment, None where the user has not mapped it."""
    if not segment_id:
        return None
    for entry in _vacuum_entries(hass, config_entry):
        area = _mapping_from_options(entry.options).get(segment_id)
        if area:
            return area
    return None


def _area_for_prime_region(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, region_id: str,
    map_id: str | None = None,
) -> str | None:
    """The area of a Prime room by its region id. Without a map, only where all maps agree."""
    if not region_id:
        return None
    data = config_entry.runtime_data
    region_map = prime_region_map(data, region_id)
    if map_id and len(prime_names_by_map(data)) > 1:
        region_map = map_id
    suffix = f"/{region_id}"
    bare = f"rid_{region_id}"
    areas: set[str] = set()
    for entry in _vacuum_entries(hass, config_entry):
        for segment_id, area in _mapping_from_options(entry.options).items():
            if segment_id == bare or (
                segment_id == f"rid_{region_map}{suffix}" if region_map
                else segment_id.startswith("rid_") and segment_id.endswith(suffix)
            ):
                areas.add(area)
    return areas.pop() if len(areas) == 1 else None


def _area_for_segment_name(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, room_name: str
) -> str | None:
    """The area of a mapped room with this name. Zones do not count."""
    wanted = room_name.casefold().strip()
    if not wanted:
        return None
    for entry in _vacuum_entries(hass, config_entry):
        mapping = _mapping_from_options(entry.options)
        if not mapping:
            continue
        for segment in _seen_segments(entry.options):
            segment_id = str(segment.get("id") or "")
            if not segment_id or _is_zone_segment(segment_id):
                continue
            if str(segment.get("name") or "").casefold().strip() != wanted:
                continue
            area = mapping.get(segment_id)
            if area:
                return area
    return None


def async_area_for_room_name(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, room_name: str
) -> str | None:
    """The area with the name of the room. The last way."""
    if not room_name:
        return None

    from homeassistant.helpers import area_registry as ar  # noqa: PLC0415

    wanted = room_name.casefold().strip()
    for area in ar.async_get(hass).async_list_areas():
        if area.name.casefold().strip() == wanted:
            return area.id
        for alias in getattr(area, "aliases", None) or ():
            if str(alias).casefold().strip() == wanted:
                return area.id
    return None


def async_area_for_room(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    room: str,
    prime_rooms: dict[str, str] | None = None,
) -> str | None:
    """The area of a room by name, or None. Never raises.

    `prime_rooms` ({name: "<map>/<room>"}) saves asking for it again.
    Why: docs/development/tracker.md#from-a-room-to-an-area
    """
    if not room:
        return None
    try:
        return _area_for_room(hass, config_entry, room, prime_rooms)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: area resolution failed", exc_info=True)
        return None


def _area_for_room(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    room: str,
    prime_rooms: dict[str, str] | None,
) -> str | None:
    """The same, but may raise."""
    data = config_entry.runtime_data
    area: str | None = None
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        qualified = (prime_rooms or {}).get(room)
        if qualified and "/" in str(qualified):
            area = async_area_for_segment(hass, config_entry, f"rid_{qualified}")
        else:
            names = prime_names_here(data)
            rid = next(
                (str(k) for k, v in names.items() if str(v) == room), None
            )
            if rid:
                area = _area_for_prime_region(hass, config_entry, rid)
    else:
        # Classic: `<map>_<region>`.
        regions = (data.cloud_coordinator.regions if data.cloud_coordinator is not None else None) or []
        for region in regions:
            pmap_id, region_id = region.get("pmap_id"), region.get("id")
            if str(region.get("name") or "") != room or not (pmap_id and region_id):
                continue
            area = async_area_for_segment(hass, config_entry, f"{pmap_id}_{region_id}")
            if area:
                break
    return (
        area
        or _area_for_segment_name(hass, config_entry, room)
        or async_area_for_room_name(hass, config_entry, room)
    )


def async_area_name(hass: HomeAssistant, area_id: str | None) -> str | None:
    """The name of an area, or None."""
    if not area_id:
        return None
    from homeassistant.helpers import area_registry as ar  # noqa: PLC0415

    area = ar.async_get(hass).async_get_area(area_id)
    return area.name if area is not None else None


def async_room_area_fields(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    room: Any,
    region_id: Any = None,
    *,
    map_id: Any = None,
) -> dict[str, str | None]:
    """`area_id` and `area_name` for an event, both None without an area.

    `region_id` is the Prime region, looked up first.
    """
    area_id: str | None = None
    if region_id:
        try:
            area_id = _area_for_prime_region(
                hass, config_entry, str(region_id), str(map_id) if map_id else None
            )
        except Exception:  # noqa: BLE001
            area_id = None
    if area_id is None and room:
        area_id = async_area_for_room(hass, config_entry, str(room))
    try:
        name = async_area_name(hass, area_id)
    except Exception:  # noqa: BLE001
        name = None
    return {"area_id": area_id, "area_name": name}
