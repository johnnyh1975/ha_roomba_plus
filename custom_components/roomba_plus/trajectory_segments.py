"""Splits a mission's path at its jumps, into parts within which positions fit
together. Where a part belongs is for others to find out. Works on plain values.

Why: docs/development/positions.md#a-jump-starts-a-new-part
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Segment:
    """A part without a jump: `points[start:end]`. Indices, so that headings and times
    in lists beside the points can be cut the same way.
    """

    start: int
    end: int
    points: list[tuple[float, float]] = field(default_factory=list)

    @property
    def length(self) -> int:
        return self.end - self.start

    @property
    def path_mm(self) -> float:
        """The way driven, which can be long in a small room."""
        return sum(
            math.hypot(b[0] - a[0], b[1] - a[1])
            for a, b in zip(self.points, self.points[1:], strict=False)
        )

    @property
    def extent_mm(self) -> tuple[float, float]:
        """Width and height of the floor it covers: that is what a match with known floor
        needs, however long the way.
        """
        if not self.points:
            return (0.0, 0.0)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (max(xs) - min(xs), max(ys) - min(ys))


def split_into_segments(
    points: list[tuple[float, float]],
    breaks: set[int] | None = None,
) -> list[Segment]:
    """Cut `points` at every break: the index of the first point after a jump, as in
    `MapRenderer._breaks`. A break at 0 or outside the list is ignored.
    """
    if not points:
        return []
    cuts = sorted(
        i for i in (breaks or set()) if 0 < i < len(points)
    )
    bounds = [0, *cuts, len(points)]
    return [
        Segment(start=a, end=b, points=points[a:b])
        for a, b in zip(bounds, bounds[1:], strict=False)
        if b > a
    ]


def describe(segments: list[Segment]) -> str:
    """One line for the log, always in the same form, so that reports compare."""
    if not segments:
        return "no segments"
    parts = [
        f"{s.length}pts/{s.path_mm / 1000:.1f}m"
        for s in segments
    ]
    return f"{len(segments)} segment(s): " + ", ".join(parts)
