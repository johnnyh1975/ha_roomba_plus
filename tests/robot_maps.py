"""A map as the iRobot cloud sends it, for tests that begin behind the answer."""

from __future__ import annotations

from typing import Any

from custom_components.roomba_plus.robot_map import CloudMap, MapRegion


def map_of(
    map_id: str, name: str | None = None, *,
    regions: list[dict[str, Any]] | None = None, zones: list[dict[str, Any]] | None = None,
) -> CloudMap:
    """The map as the integration reads it from the account's record."""
    return CloudMap.read({"active_pmapv_details": {
        "active_pmapv": {"pmap_id": map_id},
        "map_header": {"name": name},
        "regions": regions or [],
        "zones": zones or [],
    }})


def rooms_of(rooms: list[dict[str, Any]] | None) -> list[MapRegion]:
    """Rooms as the cloud coordinator hands them on: id, name, region_type, pmap_id, seconds."""
    return [_region(kind_key="region_type", **room) for room in rooms or []]


def zones_of(zones: list[dict[str, Any]] | None) -> list[MapRegion]:
    """Zones as the cloud coordinator hands them on: id, name, zone_type, pmap_id."""
    return [_region(kind_key="zone_type", **zone) for zone in zones or []]


def _region(
    *, kind_key: str, id: str = "", name: str | None = "", pmap_id: str = "",
    one_pass_sec: int | None = None, two_pass_sec: int | None = None, **kind: str,
) -> MapRegion:
    assert set(kind) <= {kind_key}, f"unknown: {set(kind) - {kind_key}}"
    return MapRegion(
        id=id, name=name or "", kind=kind.get(kind_key) or "default", map_id=pmap_id,
        one_pass_sec=one_pass_sec, two_pass_sec=two_pass_sec,
    )
