"""The outline of the floor a 900-series has covered, from the coverage grid. Not a
drawn line but a point per cell at the edge.

Stored in `roomba_plus_outline_{entry_id}`. It is worked out anew from the
whole grid each time, so it follows the grid when old floor fades.
"""
from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX   = "roomba_plus_outline"

# Home Assistant's own file version. It stays 1: raised without a migration
# function, the setup fails for everyone. What the data holds has its own version,
# which may rise: older data is then dropped.
_HA_STORE_VERSION    = 1
PAYLOAD_VERSION      = 4

MIN_MISSIONS_TO_SHOW = 2
# Fewer edge cells are no outline yet; one floor has 60 to 150.
MIN_CONTOUR_POINTS   = 50

# As in GridStore.
CELL_MM = 150.0


def compute_boundary_points_mm(
    cells: dict[tuple[int, int], Any],
    cell_mm: float = CELL_MM,
) -> list[tuple[float, float]]:
    """The middle, in mm from the dock, of each cell that lacks a neighbour above, below,
    left or right. Diagonal ones do not count: a narrow passage would lose its edge.
    """
    if not cells:
        return []
    boundary: list[tuple[float, float]] = []
    for (gx, gy) in cells:
        if (
            (gx + 1, gy) not in cells
            or (gx - 1, gy) not in cells
            or (gx, gy + 1) not in cells
            or (gx, gy - 1) not in cells
        ):
            boundary.append((gx * cell_mm + cell_mm / 2, gy * cell_mm + cell_mm / 2))
    return boundary


class OutlineStore:
    """The outline, and how many missions it has seen. In `runtime_data.outline_store`."""

    def __init__(self) -> None:
        self._mission_count: int = 0
        self._contour_points: list[tuple[float, float]] = []
        self._store: Any = None

    def _get_store(self, hass: Any, entry_id: str) -> Any:
        """The storage, made on first use."""
        if self._store is None:
            from homeassistant.helpers.storage import Store
            self._store = Store(
                hass,
                _HA_STORE_VERSION,
                f"{STORAGE_KEY_PREFIX}_{entry_id}",
                private=True,
            )
        return self._store


    async def async_load(self, hass: Any, entry_id: str) -> None:
        """Load persisted outline state from hass.storage."""
        store = self._get_store(hass, entry_id)
        data = await store.async_load()
        if data and isinstance(data, dict) and data.get("version") == PAYLOAD_VERSION:
            try:
                self._mission_count = int(data.get("mission_count") or 0)
                raw = data.get("contour_points") or []
                self._contour_points = [
                    (float(p[0]), float(p[1]))
                    for p in raw
                    if isinstance(p, (list, tuple)) and len(p) == 2
                ]
            except (TypeError, ValueError, KeyError, AttributeError, IndexError) as exc:
                _LOGGER.warning(
                    "OutlineStore: failed to load for %s — %s; starting empty",
                    entry_id, exc,
                )
                self._mission_count = 0
                self._contour_points = []
        _LOGGER.debug(
            "OutlineStore: loaded mission_count=%d contour_points=%d",
            self._mission_count, len(self._contour_points),
        )

    async def async_save(self, hass: Any, entry_id: str) -> None:
        """Persist outline state to hass.storage."""
        store = self._get_store(hass, entry_id)
        await store.async_save({
            "version": PAYLOAD_VERSION,
            "mission_count": self._mission_count,
            "contour_points": list(self._contour_points),
        })


    def recompute_sync(self, cells: dict[tuple[int, int], Any]) -> None:
        """Work the outline out from the grid at once and count the mission. Saving comes
        after: whoever reads the outline in the same mission end needs the new one.
        """
        if not cells:
            return
        try:
            self._contour_points = compute_boundary_points_mm(cells)
            self._mission_count += 1
        except Exception:  # noqa: BLE001
            _LOGGER.exception("OutlineStore: unexpected error in recompute_sync")

    async def async_recompute(
        self,
        cells: dict[tuple[int, int], Any],
        hass: Any,
        entry_id: str,
    ) -> None:
        """Work the outline out and save it."""
        if not cells:
            return
        try:
            self.recompute_sync(cells)
            await self.async_save(hass, entry_id)
            _LOGGER.debug(
                "OutlineStore: recomputed mission_count=%d contour_points=%d",
                self._mission_count, len(self._contour_points),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("OutlineStore: unexpected error in async_recompute")


    @property
    def ready(self) -> bool:
        """Whether there are missions and points enough to show it."""
        return (
            self._mission_count >= MIN_MISSIONS_TO_SHOW
            and len(self._contour_points) >= MIN_CONTOUR_POINTS
        )

    @property
    def mission_count(self) -> int:
        """How many missions it has seen."""
        return self._mission_count

    @property
    def contour_points(self) -> list[tuple[float, float]]:
        """The points in mm from the dock."""
        return self._contour_points

    @property
    def contour_point_count(self) -> int:
        """How many points, for the diagnostics."""
        return len(self._contour_points)
