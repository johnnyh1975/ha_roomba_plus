"""Finds where a part of a mission belongs, by matching the floor it covers with
known floor, and says None rather than something doubtful.

Why: docs/development/positions.md#the-dock-proves-only-the-last-part
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import NamedTuple

#: As in GridStore.
CELL_SIZE_MM = 150.0

#: How far to look, in cells. A robot is mostly set down near where it was picked
#: up, and a wider search finds more wrong places.
SEARCH_RADIUS_CELLS = 20

#: Turns tried. Finer steps cost more and give more places that fit nearly as
#: well, while a cell is 15 cm anyway.
ROTATIONS_DEG = (0, 15, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180,
                 195, 210, 225, 240, 255, 270, 285, 300, 315, 330, 345)

#: Fewer cells than this overlap nearly anywhere.
MIN_OVERLAP_CELLS = 40

#: The best place must beat the next one by this factor. Else neither is known to
#: be right.
MIN_MARGIN = 1.25


@dataclass(frozen=True)
class Placement:
    """Where a segment belongs, and how well that was established."""

    dx_mm: float
    dy_mm: float
    rotation_deg: float
    overlap_cells: int
    margin: float


class LearnedRun(NamedTuple):
    """A stretch of a mission the grid learns from, points[start:end], and where
    it belongs: turned by `turn_deg` about the dock, then moved by (dx, dy) mm."""

    start: int
    end: int
    dx_mm: float = 0.0
    dy_mm: float = 0.0
    turn_deg: float = 0.0

    def placed(
        self, points: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        """The stretch of `points`, where it belongs."""
        stretch = points[self.start:self.end]
        if self.turn_deg:
            stretch = _rotated(stretch, self.turn_deg, (0.0, 0.0))
        return [(x + self.dx_mm, y + self.dy_mm) for x, y in stretch]

    @classmethod
    def of(
        cls, start: int, end: int, points: list[tuple[float, float]],
        placement: Placement,
    ) -> LearnedRun:
        """points[start:end] placed as `placement` says, which turns it about its
        own middle: that turn is one about the dock and a further move."""
        cx, cy = _middle(points[start:end])
        ((tx, ty),) = _rotated([(cx, cy)], placement.rotation_deg, (0.0, 0.0))
        return cls(
            start, end, placement.dx_mm + cx - tx, placement.dy_mm + cy - ty,
            placement.rotation_deg,
        )


def _middle(points: list[tuple[float, float]]) -> tuple[float, float]:
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def _cells_of(points: list[tuple[float, float]]) -> set[tuple[int, int]]:
    return {
        (int(math.floor(x / CELL_SIZE_MM)), int(math.floor(y / CELL_SIZE_MM)))
        for x, y in points
    }


def _rotated(
    points: list[tuple[float, float]], degrees: float,
    about: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """Turn about `about`, else about the middle of the points: turned about the dock,
    a part far away would move much further with the same angle.
    """
    if degrees == 0:
        return points
    cx, cy = about or _middle(points)
    rad = math.radians(degrees)
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    return [
        (
            cx + (x - cx) * cos_r - (y - cy) * sin_r,
            cy + (x - cx) * sin_r + (y - cy) * cos_r,
        )
        for x, y in points
    ]


def anchor_segment(
    segment_points: list[tuple[float, float]],
    known_cells: set[tuple[int, int]],
    *,
    search_radius_cells: int = SEARCH_RADIUS_CELLS,
    min_overlap_cells: int = MIN_OVERLAP_CELLS,
    min_margin: float = MIN_MARGIN,
) -> Placement | None:
    """The best place of `segment_points` on `known_cells`. None means that no place is
    known, not that the part is where it belongs.
    """
    if len(segment_points) < 2 or not known_cells:
        return None

    scores: list[tuple[int, float, float, float]] = []
    for deg in ROTATIONS_DEG:
        turned = _rotated(segment_points, deg)
        base = _cells_of(turned)
        if not base:
            continue
        for gx in range(-search_radius_cells, search_radius_cells + 1):
            for gy in range(-search_radius_cells, search_radius_cells + 1):
                shifted = {(cx + gx, cy + gy) for cx, cy in base}
                overlap = len(shifted & known_cells)
                if overlap:
                    scores.append(
                        (overlap, gx * CELL_SIZE_MM, gy * CELL_SIZE_MM, float(deg))
                    )

    if not scores:
        return None
    scores.sort(key=lambda s: -s[0])
    best = scores[0]
    if best[0] < min_overlap_cells:
        return None

    # The next best has to be another place: neighbours of the right one fit almost
    # as well.
    runner_up = next(
        (
            s
            for s in scores[1:]
            if math.hypot(s[1] - best[1], s[2] - best[2]) > 3 * CELL_SIZE_MM
            or abs(s[3] - best[3]) > 30
        ),
        None,
    )
    margin = best[0] / runner_up[0] if runner_up and runner_up[0] else float("inf")
    if margin < min_margin:
        return None

    return Placement(
        dx_mm=best[1],
        dy_mm=best[2],
        rotation_deg=best[3],
        overlap_cells=best[0],
        margin=margin,
    )
