"""Divide the visited cells into areas, and find where they touch.

Distance to the edge (edt.py), smoothed (smooth.py), its peaks as seeds
(peaks.py), flooded from there (watershed.py); areas without a real ridge
between them are joined again (merge.py). Without the smoothing, real data
gave about 19 areas instead of 5.

Walls cannot be told from furniture: that needs obstacle positions, which a
900-series does not give.
"""
from __future__ import annotations

from typing import Any
from dataclasses import dataclass, field

from .edt import distance_transform_edt
from .smooth import gaussian_blur
from .peaks import find_peaks
from .watershed import watershed
from .merge import merge_regions


@dataclass
class RoomSegmentationResult:
    rooms: dict[int, set[tuple[int, int]]]
    doors: list[dict[str, Any]]
    dist: dict[tuple[int, int], float]
    seeds: list[tuple[int, int]]
    #: The smoothed field, for a caller that divides an area afterwards and
    #: measures its doors the same way.
    dist_smooth: dict[tuple[int, int], float] = field(default_factory=dict)


def segment_rooms(
    cells: dict[tuple[int, int], float],
    cell_mm: float = 150.0,
    smoothing_sigma: float = 1.0,
    min_distance_cells: float = 8.0,
    #: The mask is narrower than the floor by this on every side.
    robot_radius_mm: float = 170.0,
    merge_ratio: float = 0.55,
) -> RoomSegmentationResult:
    if not cells:
        return RoomSegmentationResult(rooms={}, doors=[], dist={}, seeds=[])

    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    x_min, x_max = min(xs) - 1, max(xs) + 1
    y_min, y_max = min(ys) - 1, max(ys) + 1
    w = x_max - x_min + 1
    h = y_max - y_min + 1

    mask_2d = [[False] * w for _ in range(h)]
    for (gx, gy) in cells:
        mask_2d[gy - y_min][gx - x_min] = True

    dist_2d = distance_transform_edt(mask_2d)
    dist_smooth_2d = gaussian_blur(dist_2d, sigma=smoothing_sigma)

    dist = {c: dist_2d[c[1] - y_min][c[0] - x_min] for c in cells}
    dist_smooth = {c: dist_smooth_2d[c[1] - y_min][c[0] - x_min] for c in cells}

    seeds_coords = find_peaks(dist_smooth, min_distance=min_distance_cells)
    if not seeds_coords:
        seeds_coords = [next(iter(cells))]
    seeds = {coord: i for i, coord in enumerate(seeds_coords)}

    mask_set = set(cells.keys())
    elevation = {c: -dist_smooth[c] for c in mask_set}
    labels = watershed(elevation, seeds, mask_set)

    merged_labels, _saddle_log = merge_regions(labels, dist_smooth, merge_ratio=merge_ratio)

    rooms: dict[int, set[tuple[int, int]]] = {}
    for coord, r in merged_labels.items():
        rooms.setdefault(r, set()).add(coord)

    doors = find_doors(rooms, dist_smooth, cell_mm, robot_radius_mm)

    return RoomSegmentationResult(
        rooms=rooms, doors=doors, dist=dist, seeds=seeds_coords,
        dist_smooth=dist_smooth,
    )


def find_doors(
    rooms: dict[int, set[tuple[int, int]]],
    dist_smooth: dict[tuple[int, int], float],
    cell_mm: float = 150.0,
    robot_radius_mm: float = 170.0,
) -> list[dict[str, Any]]:
    """Every pair of areas that touch, measured at the narrowest point of their
    boundary. Touching is not a door yet: RoomSegStore.note_paths() decides.

    Why: docs/development/maps.md#an-opening-is-wider-than-the-grid-says
    """
    final_ids = sorted(rooms.keys())
    merged_labels = {c: r for r, cs in rooms.items() for c in cs}
    # Each area's widest point, for the constriction ratio below.
    peak = {r: max(dist_smooth[c] for c in cs) for r, cs in rooms.items()}
    neighbors8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    doors: list[dict[str, Any]] = []
    checked: set[tuple[int, int]] = set()
    for a in final_ids:
        for b in final_ids:
            if a >= b or (a, b) in checked:
                continue
            checked.add((a, b))
            best = None
            widest: float | None = None
            for coord in rooms[a]:
                x, y = coord
                for dx, dy in neighbors8:
                    nb = (x + dx, y + dy)
                    if merged_labels.get(nb) == b:
                        # The smoothed field; in the raw one nearly every boundary has a point one
                        # cell from the edge.
                        # Why: docs/development/maps.md#an-opening-is-wider-than-the-grid-says
                        v = min(dist_smooth[coord], dist_smooth[nb])
                        if best is None or v < best[0]:
                            best = (v, coord)
                        if widest is None or v > widest:
                            widest = v
            if best is not None:
                # Without the robot's radius, by which the mask is short.
                # Why: docs/development/maps.md#an-opening-is-wider-than-the-grid-says
                saddle_raw_mm = best[0] * cell_mm
                doors.append({
                    "a": a, "b": b, "cell": best[1],
                    #: Not corrected, as in results stored before.
                    "saddle_mm": saddle_raw_mm,
                    #: The physical clearance, half-width and full.
                    "clearance_mm": saddle_raw_mm + robot_radius_mm,
                    "width_mm": 2.0 * (saddle_raw_mm + robot_radius_mm),
                    # For the diagnostics only: the widest point, without the radius, and how much
                    # the opening narrows the smaller of the two areas.
                    "opening_mm": 2.0 * (widest or 0.0) * cell_mm,
                    "constriction": (
                        (widest or 0.0) / min(peak[a], peak[b])
                        if min(peak[a], peak[b]) > 0 else 0.0
                    ),
                })

    return doors
