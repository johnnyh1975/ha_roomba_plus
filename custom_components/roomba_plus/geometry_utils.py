"""Geometry for everyone who needs it, each once."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .const import POSE_POINT_CM_TO_MM


def point_in_polygon(
    x: float, y: float, polygon: list[tuple[float, float]]
) -> bool:
    """Ray-casting point-in-polygon test.

    Returns True when (x, y) is inside the polygon.
    No external geometry library required.
    """
    inside = False
    px, py = polygon[-1]
    for qx, qy in polygon:
        if ((qy > y) != (py > y)) and (
            x < (px - qx) * (y - qy) / (py - qy) + qx
        ):
            inside = not inside
        px, py = qx, qy
    return inside


def label_point(polygon: list[tuple[float, float]]) -> tuple[float, float]:
    """A point inside the polygon for its name.

    The mean of the corners where that lies inside; otherwise (an L, a
    U) the middle of the widest stretch inside along the line through
    that mean, or along the nearest line that crosses the polygon.
    """
    cx = sum(x for x, _ in polygon) / len(polygon)
    cy = sum(y for _, y in polygon) / len(polygon)
    if point_in_polygon(cx, cy, polygon):
        return cx, cy
    ys = sorted({y for _, y in polygon})
    levels = [cy] + sorted(
        ((a + b) / 2 for a, b in zip(ys, ys[1:])), key=lambda y: abs(y - cy)
    )
    for y in levels:
        crossings = sorted(
            ax + (y - ay) * (bx - ax) / (by - ay)
            for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1])
            if (ay > y) != (by > y)
        )
        spans = list(zip(crossings[::2], crossings[1::2]))
        if spans:
            a, b = max(spans, key=lambda span: span[1] - span[0])
            return (a + b) / 2, y
    return cx, cy


def room_of_zone(
    zone: list[tuple[float, float]],
    rooms: Mapping[str, list[tuple[float, float]]],
) -> str | None:
    """The room a zone lies in, or None: the one its middle is in.

    Where the middle is in none, as with an L around a corner, the first corner in a room counts.
    """
    if not zone:
        return None
    cx = sum(x for x, _ in zone) / len(zone)
    cy = sum(y for _, y in zone) / len(zone)
    for x, y in [(cx, cy), *zone]:
        for room_id, room in rooms.items():
            if len(room) >= 3 and point_in_polygon(x, y, room):
                return room_id
    return None


def raw_pose_mm_to_map(x_mm: float, y_mm: float) -> tuple[float, float]:
    """A position of the robot in the axes of the maps, which are the other way round.

    The tracker's `x_mm`, the vacuum's `position` and a stored `error_position_mm` are in the robot's axes.
    Why: docs/development/positions.md#the-robots-axes-are-swapped-once
    """
    return y_mm, x_mm


def pose_point_to_map_mm(point: Mapping[str, Any]) -> tuple[float, float]:
    """The firmware's `pose.point` (centimetres) in map millimetres."""
    return raw_pose_mm_to_map(
        float(point.get("x", 0)) * POSE_POINT_CM_TO_MM,
        float(point.get("y", 0)) * POSE_POINT_CM_TO_MM,
    )
