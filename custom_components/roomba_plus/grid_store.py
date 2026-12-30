"""Where a robot was, as a sparse grid of 150 mm cells from the dock with a
weight each, and where it got stuck. Without Home Assistant but for storage.

Why: docs/development/maps.md#the-grid
"""
from __future__ import annotations

from .geometry_utils import point_in_polygon

import datetime
import logging
import math
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)


#: Why: docs/development/maps.md#a-stuck-pattern-ages
STUCK_PATTERN_WINDOW_DAYS = 180


def today_epoch_day() -> int:
    """Today as days since 1970-01-01, by the local date of the process. Home
    Assistant OS sets that to the configured zone.
    """
    return epoch_day(datetime.date.fromtimestamp(time.time()))


def epoch_day(day: datetime.date) -> int:
    """A date as days since 1970-01-01. The local date, like the weekday and hour of
    a stuck.
    """
    return day.toordinal() - _EPOCH_ORDINAL


_EPOCH_ORDINAL = datetime.date(1970, 1, 1).toordinal()

STORAGE_KEY_PREFIX     = "roomba_plus_grid"

# Home Assistant's own version of the file never changes: without a migration
# function a new one stops the setup. PAYLOAD_VERSION is ours; older cells were
# ten times too close together and are dropped on load.
_HA_STORE_VERSION      = 1
PAYLOAD_VERSION        = 2

CELL_SIZE_MM           = 150
DECAY                  = 0.85
VISIT_INCREMENT        = 0.30
PRUNE_THRESHOLD        = 0.05
STUCK_HOTSPOT_THRESHOLD = 3

# The rule the history was written under; 2: only missions sent everywhere
# count. An older one loses its candidates once.
# Why: docs/development/maps.md#only-a-mission-sent-everywhere-can-miss-a-place
COVERAGE_HISTORY_RULE = 2

_FURNITURE_RECENT_ABSENT       = 3
_FURNITURE_ESTABLISHED_WINDOW  = 20
_FURNITURE_ESTABLISHED_MIN_HITS = 18
_FURNITURE_WINDOW_BITS = _FURNITURE_RECENT_ABSENT + _FURNITURE_ESTABLISHED_WINDOW
_FURNITURE_HISTORY_MASK = (1 << _FURNITURE_WINDOW_BITS) - 1
_FURNITURE_RECENT_MASK = (1 << _FURNITURE_RECENT_ABSENT) - 1
_FURNITURE_ESTABLISHED_MASK = (
    ((1 << _FURNITURE_ESTABLISHED_WINDOW) - 1) << _FURNITURE_RECENT_ABSENT
)


def _mm_to_cell(x_mm: float, y_mm: float) -> tuple[int, int]:
    """The cell of a position in mm from the dock."""
    return (
        int(math.floor(x_mm / CELL_SIZE_MM)),
        int(math.floor(y_mm / CELL_SIZE_MM)),
    )


def _densified(
    pose_points: list[tuple[float, float]],
    radius_mm: float,
    max_break_mm: float = 1200.0,
    breaks: set[int] | None = None,
) -> list[tuple[float, float]]:
    """Points between the positions, so that consecutive disks overlap.

    `breaks` are the indices whose point does not connect to the one before;
    nothing is filled there. Without them a step over `max_break_mm` counts as
    one, which is a guess: driving fast looks the same.
    """
    if len(pose_points) < 2:
        return list(pose_points)
    step = max(radius_mm, CELL_SIZE_MM / 2.0)
    out: list[tuple[float, float]] = [pose_points[0]]
    # enumerate, not .index(): a robot comes to the same position again.
    for idx, ((x0, y0), (x1, y1)) in enumerate(
        zip(pose_points, pose_points[1:], strict=False), start=1
    ):
        dist = math.hypot(x1 - x0, y1 - y0)
        connected = (
            idx not in breaks if breaks is not None else dist <= max_break_mm
        )
        if step < dist and connected:
            for i in range(1, int(dist / step)):
                f = i * step / dist
                out.append((x0 + (x1 - x0) * f, y0 + (y1 - y0) * f))
        out.append((x1, y1))
    return out


def _disk_filled_cells(
    pose_points: list[tuple[float, float]],
    radius_mm: float,
    breaks: set[int] | None = None,
) -> set[tuple[int, int]]:
    """Every cell whose centre is within radius_mm of a position or of the way
    between two.

    Why: docs/development/maps.md#a-mission-marks-the-floor-under-the-robot-not-its-centre
    """
    touched: set[tuple[int, int]] = set()
    cell_radius = int(radius_mm // CELL_SIZE_MM) + 1
    pose_points = _densified(pose_points, radius_mm, breaks=breaks)
    for x_mm, y_mm in pose_points:
        cx, cy = _mm_to_cell(x_mm, y_mm)
        # Always the cell it is in, even near a corner of it.
        touched.add((cx, cy))
        for dx in range(-cell_radius, cell_radius + 1):
            for dy in range(-cell_radius, cell_radius + 1):
                gx, gy = cx + dx, cy + dy
                cell_centre_x = gx * CELL_SIZE_MM + CELL_SIZE_MM / 2
                cell_centre_y = gy * CELL_SIZE_MM + CELL_SIZE_MM / 2
                if (cell_centre_x - x_mm) ** 2 + (cell_centre_y - y_mm) ** 2 <= radius_mm ** 2:
                    touched.add((gx, gy))
    return touched


def _cell_to_mm(gx: int, gy: int) -> tuple[float, float]:
    """Return the centre of a grid cell in dock-relative mm."""
    return (
        (gx + 0.5) * CELL_SIZE_MM,
        (gy + 0.5) * CELL_SIZE_MM,
    )


def _bearing_deg(x_mm: float, y_mm: float) -> int:
    """Return compass bearing from dock (0 = up/north in map space)."""
    angle = math.degrees(math.atan2(x_mm, y_mm))
    return int(angle % 360)


def _distance_mm(x_mm: float, y_mm: float) -> int:
    """Return Euclidean distance from dock in mm."""
    return int(math.sqrt(x_mm ** 2 + y_mm ** 2))


class GridStore:
    """The grid of one robot; saved after each mission it learned from."""

    def __init__(self) -> None:
        #: Draw the heatmap mirrored in x: a 900-series' frame is a mirror image of
        #: the floor. The cells keep their frame.
        self.mirror_x: bool = False
        #: Clockwise quarter turns the user chose for the maps; display only.
        self.quarter_turns: int = 0
        self._cells: dict[tuple[int, int], float] = {}   # (gx, gy) → EMA weight
        # {cell: {"count", "times": [(weekday, hour, day), ...]}}
        self._stuck: dict[tuple[int, int], dict[str, Any]] = {}
        #: The date given to entries saved without one, so that they age as well.
        self._stuck_undated_day: int | None = None
        # By edge_depth_mm; emptied when the cells change.
        self._edge_ratio_cache: dict[float, float] = {}
        self._last_valid_edge_coverage_ratio: float | None = None
        # Per cell, which of the last missions visited it (bit 0 is the newest), and
        # for how many it is known: unknown is not the same as missed.
        self._coverage_history: dict[tuple[int, int], int] = {}
        self._coverage_history_age: dict[tuple[int, int], int] = {}
        # When the user dismissed a cell's repair issue; it may come back after 30
        # days. `_structure_cells` marks only the cells of the positions themselves:
        # the disks cover thin walls. Collected, not used yet.
        self._furniture_dismissed_at: dict[tuple[int, int], str] = {}
        self._structure_cells: dict[tuple[int, int], float] = {}
        # Why: docs/development/maps.md#a-mission-is-counted-once-whoever-brings-it
        self._last_processed_nmssn: int = 0
        #: Missions learned from since the grid was empty; None for a grid saved
        #: before they were counted.
        self._missions_learned: int | None = 0


    async def async_load(self, hass: Any, entry_id: str) -> None:
        """Load the grid; one from an older PAYLOAD_VERSION is dropped."""
        from homeassistant.helpers.storage import Store
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("GridStore: no persisted data for %s", entry_id)
            return
        if data.get("version") != PAYLOAD_VERSION:
            _LOGGER.warning(
                "GridStore: discarding pre-units-fix grid data for %s "
                "(stored cells were built from pose coordinates that were "
                "10x too small) — starting empty", entry_id,
            )
            return
        date_undated = False
        try:
            raw_cells = data.get("cells") or {}
            self._cells = {
                (int(k.split(",")[0]), int(k.split(",")[1])): float(v)
                for k, v in raw_cells.items()
            }
            raw_stuck = data.get("stuck") or {}
            for k, v in raw_stuck.items():
                cell = (int(k.split(",")[0]), int(k.split(",")[1]))
                if isinstance(v, (int, float)):
                    # Written by an old version: only the count.
                    self._stuck[cell] = {"count": int(v), "times": []}
                elif isinstance(v, dict):
                    self._stuck[cell] = {
                        "count": int(v.get("count", 0)),
                        "times": [list(t) for t in (v.get("times") or [])],
                    }
            _LOGGER.debug(
                "GridStore: loaded %d cell(s), %d stuck cell(s) for %s",
                len(self._cells), len(self._stuck), entry_id,
            )
            undated = any(
                len(t) == 2 for v in self._stuck.values() for t in v["times"]
            )
            if undated:
                stored_day = data.get("stuck_undated_day")
                self._stuck_undated_day = (
                    int(stored_day) if isinstance(stored_day, int) else today_epoch_day()
                )
                # Saved at once, or each restart would date them anew; after the whole file
                # was read, or the fields below would be saved empty.
                date_undated = not isinstance(stored_day, int)
            raw_history = data.get("coverage_history") or {}
            self._coverage_history = {
                (int(k.split(",")[0]), int(k.split(",")[1])): int(v)
                for k, v in raw_history.items()
            }
            raw_age = data.get("coverage_history_age") or {}
            self._coverage_history_age = {
                (int(k.split(",")[0]), int(k.split(",")[1])): int(v)
                for k, v in raw_age.items()
            }
            raw_dismissed = data.get("furniture_dismissed_at") or {}
            self._furniture_dismissed_at = {
                (int(k.split(",")[0]), int(k.split(",")[1])): str(v)
                for k, v in raw_dismissed.items()
            }
            if data.get("coverage_history_rule") != COVERAGE_HISTORY_RULE:
                stale = self.drop_furniture_candidates()
                if stale:
                    _LOGGER.info(
                        "GridStore: dropped %d layout-change spot(s) for %s, "
                        "recorded before room cleans stopped counting as misses",
                        stale, entry_id,
                    )
            raw_structure = data.get("structure_cells") or {}
            self._structure_cells = {
                (int(k.split(",")[0]), int(k.split(",")[1])): float(v)
                for k, v in raw_structure.items()
            }
            # Without it every mission may still be taken in.
            self._last_processed_nmssn = int(data.get("last_processed_nmssn", 0) or 0)
            learned = data.get("missions_learned")
            self._missions_learned = (
                int(learned)
                if isinstance(learned, int) and not isinstance(learned, bool)
                else (0 if not self._cells else None)
            )
            last_valid_ratio = data.get("last_valid_edge_coverage_ratio")
            self._last_valid_edge_coverage_ratio = (
                float(last_valid_ratio)
                if isinstance(last_valid_ratio, (int, float))
                and not isinstance(last_valid_ratio, bool)
                and math.isfinite(last_valid_ratio)
                and 0.0 <= last_valid_ratio <= 1.0
                else None
            )
        except (KeyError, ValueError, IndexError, TypeError, AttributeError) as exc:
            _LOGGER.warning("GridStore: failed to load — %s; starting empty", exc)
            self._cells = {}
            self._stuck = {}
            self._coverage_history = {}
            self._coverage_history_age = {}
            self._furniture_dismissed_at = {}
            self._structure_cells = {}
            self._last_processed_nmssn = 0
            self._missions_learned = 0
            self._last_valid_edge_coverage_ratio = None
            return
        if date_undated:
            await self.async_save(hass, entry_id)

    async def async_save(self, hass: Any, entry_id: str) -> None:
        """Persist current grid to hass.storage."""
        from homeassistant.helpers.storage import Store
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save({
            "version": PAYLOAD_VERSION,
            "cells": {f"{gx},{gy}": w for (gx, gy), w in self._cells.items()},
            "stuck": {
                f"{gx},{gy}": {"count": v["count"], "times": v["times"]}
                for (gx, gy), v in self._stuck.items()
            },
            "stuck_undated_day": self._stuck_undated_day,
            "coverage_history": {
                f"{gx},{gy}": bm for (gx, gy), bm in self._coverage_history.items()
            },
            "coverage_history_age": {
                f"{gx},{gy}": age for (gx, gy), age in self._coverage_history_age.items()
            },
            "furniture_dismissed_at": {
                f"{gx},{gy}": ts for (gx, gy), ts in self._furniture_dismissed_at.items()
            },
            "structure_cells": {
                f"{gx},{gy}": w for (gx, gy), w in self._structure_cells.items()
            },
            "last_processed_nmssn": self._last_processed_nmssn,
            "coverage_history_rule": COVERAGE_HISTORY_RULE,
            "missions_learned": self._missions_learned,
            "last_valid_edge_coverage_ratio": self._last_valid_edge_coverage_ratio,
        })


    def update_from_mission(
        self,
        pose_points: list[tuple[float, float]],
        stuck_points: list[tuple[float, float]],
        stuck_wh: tuple[int, int] | None = None,
        robot_radius_mm: float | None = None,
        breaks: set[int] | None = None,
        whole_home: bool = True,
        stuck_day: int | None = None,
    ) -> None:
        """Let the old cells fade and add this mission.

        Points are (x_mm, y_mm). `stuck_wh` is the local (weekday, hour) and
        `stuck_day` the date of the mission. `whole_home=False`, for one sent to rooms,
        leaves the search for moved furniture out. Without `robot_radius_mm` only the
        cells of the points are marked.

        Why: docs/development/maps.md#old-coverage-fades
        """
        self._edge_ratio_cache.clear()
        to_prune = [
            cell for cell, weight in self._cells.items()
            if weight * DECAY < PRUNE_THRESHOLD
        ]
        for cell in to_prune:
            del self._cells[cell]
        for cell in self._cells:
            self._cells[cell] *= DECAY

        # All cells first, then each once: many disks touch the same cell.
        if robot_radius_mm is not None and robot_radius_mm > 0:
            touched = _disk_filled_cells(pose_points, robot_radius_mm)
        else:
            touched = {_mm_to_cell(x, y) for x, y in pose_points}
        for cell in touched:
            self._cells[cell] = min(1.0, self._cells.get(cell, 0.0) + VISIT_INCREMENT)

        # The same for the cells of the points themselves.
        centre_touched = {_mm_to_cell(x, y) for x, y in pose_points}
        structure_prune = [
            cell for cell, weight in self._structure_cells.items()
            if weight * DECAY < PRUNE_THRESHOLD
        ]
        for cell in structure_prune:
            del self._structure_cells[cell]
        for cell in self._structure_cells:
            self._structure_cells[cell] *= DECAY
        for cell in centre_touched:
            self._structure_cells[cell] = min(
                1.0, self._structure_cells.get(cell, 0.0) + VISIT_INCREMENT
            )

        # Why: docs/development/maps.md#only-a-mission-sent-everywhere-can-miss-a-place
        if whole_home:
            self._update_coverage_history(touched)

        for x_mm, y_mm in stuck_points:
            cell = _mm_to_cell(x_mm, y_mm)
            if cell not in self._stuck:
                self._stuck[cell] = {"count": 0, "times": []}
            self._stuck[cell]["count"] += 1
            if stuck_wh is not None:
                times_list = self._stuck[cell]["times"]
                times_list.append(
                    [*stuck_wh, stuck_day if stuck_day is not None else today_epoch_day()]
                )
                if len(times_list) > 200:
                    self._stuck[cell]["times"] = times_list[-200:]

        if self._missions_learned is not None:
            self._missions_learned += 1

        _LOGGER.debug(
            "GridStore: update complete — %d cell(s), %d stuck cell(s)",
            len(self._cells), len(self._stuck),
        )

    @property
    def missions_learned(self) -> int | None:
        """Missions fed in since the grid was empty; None when not known."""
        return self._missions_learned

    @property
    def last_processed_nmssn(self) -> int:
        """The highest mission number taken in, live or from the cloud."""
        return self._last_processed_nmssn

    def record_processed_nmssn(self, nmssn: Any) -> None:
        """Move that number up, never down; anything but a number is ignored.

        Why: docs/development/maps.md#a-mission-is-counted-once-whoever-brings-it
        """
        if nmssn is None:
            return
        try:
            n = int(nmssn)
        except (TypeError, ValueError):
            return
        if n > self._last_processed_nmssn:
            self._last_processed_nmssn = n

    def seed_from_observed_zones(
        self, centroids: list[dict[str, Any]]
    ) -> int:
        """Mark the cloud's observed obstacles as places where the robot got stuck,
        where nothing is known yet; how many were new.

        `centroids` have `x` and `y` in the units of the cloud's map.
        """
        seeded = 0
        for c in centroids:
            x = c.get("x")
            y = c.get("y")
            if x is None or y is None:
                continue
            try:
                cell = _mm_to_cell(float(x), float(y))
            except (TypeError, ValueError):
                continue
            if cell not in self._stuck:
                self._stuck[cell] = {"count": STUCK_HOTSPOT_THRESHOLD, "times": []}
                seeded += 1
        return seeded


    @property
    def cell_count(self) -> int:
        """Number of active (non-pruned) cells."""
        return len(self._cells)

    @property
    def cells(self) -> dict[tuple[int, int], float]:
        """A copy of cell to weight."""
        return dict(self._cells)

    @property
    def structure_cells(self) -> dict[tuple[int, int], float]:
        """A copy of the cells of the positions themselves; not used yet."""
        return dict(self._structure_cells)

    @property
    def stuck_event_count(self) -> int:
        """Total stuck events recorded."""
        return sum(v["count"] for v in self._stuck.values())

    def bounding_box_mm(self) -> tuple[float, float, float, float] | None:
        """Return (x_min, x_max, y_min, y_max) in mm, or None if no cells."""
        if not self._cells:
            return None
        xs = [_cell_to_mm(gx, gy)[0] for gx, gy in self._cells]
        ys = [_cell_to_mm(gx, gy)[1] for gx, gy in self._cells]
        return min(xs), max(xs), min(ys), max(ys)

    def edge_coverage_ratio(
        self, edge_depth_mm: float = 300.0
    ) -> float | None:
        """Share of cells within `edge_depth_mm` of the bounding box's sides; low with a
        high coverage means that edges are left out.

        With the default depth the last valid value while there are too few cells,
        else None.
        """
        cached = self._edge_ratio_cache.get(edge_depth_mm)
        if cached is not None:
            return cached
        last_valid = (
            self._last_valid_edge_coverage_ratio
            if edge_depth_mm == 300.0
            else None
        )
        if len(self._cells) < 10:
            return last_valid
        bbox = self.bounding_box_mm()
        if bbox is None:
            return last_valid
        x_min, x_max, y_min, y_max = bbox
        _min_span = 4.0 * edge_depth_mm
        if (x_max - x_min) < _min_span or (y_max - y_min) < _min_span:
            return last_valid
        edge_count = 0
        for (gx, gy) in self._cells:
            x_mm, y_mm = _cell_to_mm(gx, gy)
            if (
                x_mm - x_min <= edge_depth_mm
                or x_max - x_mm <= edge_depth_mm
                or y_mm - y_min <= edge_depth_mm
                or y_max - y_mm <= edge_depth_mm
            ):
                edge_count += 1
        result = round(edge_count / len(self._cells), 4)
        self._edge_ratio_cache[edge_depth_mm] = result
        if edge_depth_mm == 300.0:
            self._last_valid_edge_coverage_ratio = result
        return result

    def hotspots(
        self, threshold: int = STUCK_HOTSPOT_THRESHOLD
    ) -> list[dict[str, Any]]:
        """Cells where the robot got stuck often, for the REST API; `room_name` is None."""
        result = []
        for (gx, gy), v in self._stuck.items():
            count = v["count"]
            if count < threshold:
                continue
            x_mm, y_mm = _cell_to_mm(gx, gy)
            result.append({
                "gx":          gx,
                "gy":          gy,
                "x_mm":        x_mm,
                "y_mm":        y_mm,
                "stuck_count": count,
                "room_name":   None,
                "bearing_deg": _bearing_deg(x_mm, y_mm),
                "distance_mm": _distance_mm(x_mm, y_mm),
                "source":      "stuck_events",
            })
        return sorted(result, key=lambda h: h["stuck_count"], reverse=True)

    def stuck_pattern(
        self,
        threshold: int = 8,
        dominant_pct: float = 0.60,
    ) -> dict[tuple[int, int], tuple[int, int]] | None:
        """{cell: (weekday, hour)} of the cells with a pattern, or None."""
        details = self.stuck_pattern_details(threshold, dominant_pct)
        return {cell: d["slot"] for cell, d in details.items()} or None

    def stuck_pattern_details(
        self,
        threshold: int = 8,
        dominant_pct: float = 0.60,
        window_days: int = STUCK_PATTERN_WINDOW_DAYS,
        today: int | None = None,
    ) -> dict[tuple[int, int], dict[str, Any]]:
        """Cells with a stuck pattern: {cell: {slot, count, last_day}}.

        Of the events of the last `window_days`, at least `threshold`, and at least
        `dominant_pct` of them in one (weekday, hour). Without a time they do not count.

        Why: docs/development/maps.md#a-stuck-pattern-ages
        """
        from collections import Counter

        today = today_epoch_day() if today is None else today
        oldest = today - window_days
        found: dict[tuple[int, int], dict[str, Any]] = {}
        for cell, v in self._stuck.items():
            recent: list[tuple[int, int, int]] = []
            for t in v.get("times", []):
                if len(t) < 2:
                    continue
                day = t[2] if len(t) > 2 else self._stuck_undated_day
                if day is None or day >= oldest:
                    recent.append((int(t[0]), int(t[1]), int(day if day is not None else today)))
            if len(recent) < threshold:
                continue
            slot_counts: Counter[tuple[int, int]] = Counter((w, h) for w, h, _ in recent)
            (slot, slot_count) = slot_counts.most_common(1)[0]
            if slot_count / len(recent) >= dominant_pct:
                found[cell] = {
                    "slot": slot,
                    "count": len(recent),
                    "last_day": max(d for _, _, d in recent),
                }
        return found

    def coverage_by_polygon(
        self,
        polygons_pose: dict[str, list[tuple[float, float]]],
    ) -> dict[str, float]:
        """{room id: share of its cells that were visited}, outlines in mm from the dock;
        against all cells in the outline, since dropped ones are not in the grid.
        """
        result: dict[str, float] = {}
        if not self._cells:
            return result

        for rid, polygon in polygons_pose.items():
            if len(polygon) < 3:
                result[rid] = 0.0
                continue
            half = CELL_SIZE_MM / 2
            min_x = min(p[0] for p in polygon) - half
            max_x = max(p[0] for p in polygon) + half
            min_y = min(p[1] for p in polygon) - half
            max_y = max(p[1] for p in polygon) + half

            gx_min = int(min_x // CELL_SIZE_MM)
            gx_max = int(max_x // CELL_SIZE_MM)
            gy_min = int(min_y // CELL_SIZE_MM)
            gy_max = int(max_y // CELL_SIZE_MM)

            total = 0
            visited = 0
            for gx in range(gx_min, gx_max + 1):
                for gy in range(gy_min, gy_max + 1):
                    cx, cy = _cell_to_mm(gx, gy)
                    if not (min_x <= cx <= max_x and min_y <= cy <= max_y):
                        continue
                    if not point_in_polygon(cx, cy, polygon):
                        continue
                    total += 1
                    score = self._cells.get((gx, gy))
                    if score is not None and score > PRUNE_THRESHOLD:
                        visited += 1
            result[rid] = visited / total if total > 0 else 0.0
        return result

    def stuck_by_polygon(
        self,
        polygons_pose: dict[str, list[tuple[float, float]]],
    ) -> dict[str, int]:
        """{room id: stuck events in its outline}, outlines in mm from the dock."""
        result: dict[str, int] = {}
        if not self._stuck:
            return result

        for rid, polygon in polygons_pose.items():
            if len(polygon) < 3:
                result[rid] = 0
                continue
            half = CELL_SIZE_MM / 2
            min_x = min(p[0] for p in polygon) - half
            max_x = max(p[0] for p in polygon) + half
            min_y = min(p[1] for p in polygon) - half
            max_y = max(p[1] for p in polygon) + half

            count = 0
            for (gx, gy), v in self._stuck.items():
                cx, cy = _cell_to_mm(gx, gy)
                if not (min_x <= cx <= max_x and min_y <= cy <= max_y):
                    continue
                if not point_in_polygon(cx, cy, polygon):
                    continue
                count += v.get("count", 0)
            result[rid] = count
        return result

    def _update_coverage_history(self, touched: set[tuple[int, int]]) -> None:
        """Move every known cell's history on by one mission; one without a visit left
        in the window is dropped.
        """
        cells_to_update = set(self._coverage_history.keys()) | touched
        for cell in cells_to_update:
            bitmask = self._coverage_history.get(cell, 0)
            bitmask = (bitmask << 1) & _FURNITURE_HISTORY_MASK
            if cell in touched:
                bitmask |= 1
            age = self._coverage_history_age.get(cell, 0)
            # Bounded: it only has to reach the window.
            self._coverage_history_age[cell] = min(age + 1, _FURNITURE_WINDOW_BITS * 2)

            if bitmask == 0:
                self._coverage_history.pop(cell, None)
                self._coverage_history_age.pop(cell, None)
            else:
                self._coverage_history[cell] = bitmask

    def furniture_candidates(self) -> list[dict[str, Any]]:
        """Cells cleaned reliably for long and then missed in the last missions:
        [{"cell", "x_mm", "y_mm"}].

        Why: docs/development/maps.md#only-a-mission-sent-everywhere-can-miss-a-place
        """
        results: list[dict[str, Any]] = []
        for cell, bitmask in self._coverage_history.items():
            if self._coverage_history_age.get(cell, 0) < _FURNITURE_WINDOW_BITS:
                continue  # not enough history yet to distinguish from "never tracked"
            if bitmask & _FURNITURE_RECENT_MASK != 0:
                continue  # covered at least once in the recent window — not "gone"
            established_hits = bin(bitmask & _FURNITURE_ESTABLISHED_MASK).count("1")
            if established_hits < _FURNITURE_ESTABLISHED_MIN_HITS:
                continue  # wasn't reliably covered before either — nothing changed
            x_mm, y_mm = _cell_to_mm(*cell)
            results.append({"cell": cell, "x_mm": x_mm, "y_mm": y_mm})
        return results

    def drop_furniture_candidates(self) -> int:
        """Forget the history of every candidate, for one written under an older rule."""
        cells = [c["cell"] for c in self.furniture_candidates()]
        for cell in cells:
            self._coverage_history.pop(cell, None)
            self._coverage_history_age.pop(cell, None)
            self._furniture_dismissed_at.pop(cell, None)
        return len(cells)

    def furniture_readiness(self) -> dict[str, Any]:
        """How far the search is: `cells_tracked`, `most_mature_cell_age`,
        `missions_until_first_ready`. Else learning looks like finding nothing.
        """
        if not self._coverage_history_age:
            return {
                "cells_tracked": 0,
                "most_mature_cell_age": 0,
                "missions_until_first_ready": _FURNITURE_WINDOW_BITS,
            }
        most_mature = min(
            max(self._coverage_history_age.values()), _FURNITURE_WINDOW_BITS
        )
        return {
            "cells_tracked": len(self._coverage_history_age),
            "most_mature_cell_age": most_mature,
            "missions_until_first_ready": max(0, _FURNITURE_WINDOW_BITS - most_mature),
        }

    def furniture_dismiss_suppressed(
        self, cell: tuple[int, int], now_iso: str, suppress_days: int = 30,
    ) -> bool:
        """Whether this cell's repair issue was dismissed less than `suppress_days` ago;
        by the date, a day more or less does not matter.
        """
        dismissed_at = self._furniture_dismissed_at.get(cell)
        if dismissed_at is None:
            return False
        try:
            from datetime import date
            d_dismissed = date.fromisoformat(dismissed_at[:10])
            d_now = date.fromisoformat(now_iso[:10])
        except ValueError:
            return False
        return (d_now - d_dismissed).days < suppress_days

    def record_furniture_dismissed(self, cell: tuple[int, int], now_iso: str) -> None:
        """Record that this cell's issue was just observed as dismissed."""
        self._furniture_dismissed_at[cell] = now_iso

    def furniture_dismissed_cells(self) -> tuple[tuple[int, int], ...]:
        """The cells with a dismissal, as a copy to iterate over."""
        return tuple(self._furniture_dismissed_at.keys())

    def is_furniture_dismissed(self, cell: tuple[int, int]) -> bool:
        """Whether there is a dismissal, however old."""
        return cell in self._furniture_dismissed_at

    def stuck_count(self, cell: tuple[int, int]) -> int:
        """Stuck events of a cell, 0 when unknown; old files have a plain number."""
        entry = self._stuck.get(cell)
        if entry is None:
            return 0
        if isinstance(entry, dict):
            try:
                return int(entry.get("count", 0))
            except (TypeError, ValueError):
                return 0
        try:
            return int(entry)
        except (TypeError, ValueError):
            return 0

    def clear_furniture_dismissed(self, cell: tuple[int, int]) -> None:
        """Forget a dismissal, so that the issue may come back."""
        self._furniture_dismissed_at.pop(cell, None)

    def render_extent_mm(self, size_px: int = 400) -> dict[str, float] | None:
        """The millimetres the square heatmap covers; None without cells.

        (x, y) is drawn at ((x - x_min) * s, (y_max - y) * s) with
        s = size_px / (x_max - x_min); with `mirror_x` at ((x_max - x) * s, ...). Each of
        the `quarter_turns` then takes (p, q), as shares of the size, to (1 - q, p).
        """
        bbox = self.bounding_box_mm()
        if bbox is None:
            return None
        x_min, x_max, y_min, y_max = bbox
        span_x = max(x_max - x_min, CELL_SIZE_MM)
        span_y = max(y_max - y_min, CELL_SIZE_MM)
        side = max(span_x, span_y) + CELL_SIZE_MM
        if self.mirror_x:
            x_lo, x_hi = x_max - side, x_max
        else:
            x_lo, x_hi = x_min, x_min + side
        return {
            "x_min": float(x_lo),
            "x_max": float(x_hi),
            "y_min": float(y_max - side),
            "y_max": float(y_max),
            "size_px": float(size_px),
            "mirror_x": bool(self.mirror_x),
            "quarter_turns": int(self.quarter_turns) % 4,
        }

    def render_heatmap(self, size_px: int = 400) -> bytes | None:
        """The grid as a PNG, darker where visited often, red where it got stuck; None
        without cells.
        """
        if not self._cells:
            return None
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            _LOGGER.warning("GridStore: Pillow not available — cannot render heatmap")
            return None

        import io
        # The same frame the image entity publishes for a card.
        extent = self.render_extent_mm(size_px)
        if extent is None:
            return None
        x_min = extent["x_min"]
        x_max = extent["x_max"]
        y_max = extent["y_max"]
        # One cell wider than the centres are apart, or the outermost row falls off.
        scale = size_px / (extent["x_max"] - extent["x_min"])

        img = Image.new("RGBA", (size_px, size_px), (255, 255, 255, 0))
        draw = ImageDraw.Draw(img)

        hotspot_cells = {
            cell for cell, v in self._stuck.items()
            if v["count"] >= STUCK_HOTSPOT_THRESHOLD
        }

        for (gx, gy), weight in self._cells.items():
            x_mm, y_mm = _cell_to_mm(gx, gy)
            px = int(
                (x_max - x_mm) * scale if self.mirror_x else (x_mm - x_min) * scale
            )
            # Upwards from y_max, as in every other map; from size_px the topmost row
            # would lie outside.
            cell_px = max(2, int(CELL_SIZE_MM * scale))
            py = int((y_max - y_mm) * scale)
            # The cell as a box: a corner alone would leave the picture.
            for _ in range(int(self.quarter_turns) % 4):
                px, py = size_px - py - cell_px, px
            if (gx, gy) in hotspot_cells:
                colour: tuple[int, int, int, int] = (220, 50, 50, 220)
            else:
                blue = int(255 * weight)
                r = int(30 * (1 - weight))
                g = int(100 * (1 - weight))
                colour = (r, g, blue, 200)
            draw.rectangle(
                [px, py, px + cell_px - 1, py + cell_px - 1],
                fill=colour,
            )

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


