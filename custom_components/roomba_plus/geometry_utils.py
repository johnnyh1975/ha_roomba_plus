"""Geometry shared by the spatial stores.

ONE DEFINITION PER SHAPE. `point_in_polygon` previously existed twice,
in grid_store and umf_aligner, byte-identical down to the AST. Both
decide whether a robot position falls inside a room outline; two copies
of that means two chances for a fix to land in one and not the other,
with the symptom being a room that counts coverage differently
depending on which store asked.
"""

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
    """A point inside the polygon for its name (4.8, card I24).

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
    """The id of the room a zone lies in, or None (#256).

    A ZONE BELONGS TO THE ROOM ITS MIDDLE IS IN. The map gives a zone an
    outline but not a room; its centre is the fair test, and a zone drawn
    across a doorway goes to the room holding most of it. Where the
    centre lies in no room (an L-shaped zone around a corner), the first
    corner inside a room decides. A zone in no room is left out rather
    than guessed.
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
    """A robot position, in millimetres, in the frame every map is drawn in.

    THE AXES ARE SWAPPED, and this is the one place that says so. The
    firmware's `pose.point.x` runs along the maps' y axis and the other
    way round -- roombapy's own threaded client swapped them for that
    reason, and the cleaning path, the coverage grid, the door markers,
    the UMF aligner and the stuck pins all use the swapped frame.

    The robot's own reports are not swapped: the tracker's `x_mm`/`y_mm`,
    the vacuum's `position` and the `error_position_mm` stored with a
    mission carry the firmware's order. Anything that puts one of those
    on a map, or hands it to the aligner, goes through here (I11 of the
    card plan; `repairs.py` named the wrong room for a recurring error
    because it did not).
    """
    return y_mm, x_mm


def pose_point_to_map_mm(point: Mapping[str, Any]) -> tuple[float, float]:
    """The firmware's `pose.point` (centimetres) in map millimetres."""
    return raw_pose_mm_to_map(
        float(point.get("x", 0)) * POSE_POINT_CM_TO_MM,
        float(point.get("y", 0)) * POSE_POINT_CM_TO_MM,
    )
