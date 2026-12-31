"""A map as the iRobot cloud sends it, for tests that begin behind the answer."""

from __future__ import annotations

from typing import Any

from custom_components.roomba_plus.robot_map import CloudMap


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
