"""Where the robot is on the map of its rooms, for the tracker and the map alike.

From its own position, with the axes swapped, or from one it was asked for, which is in the frame of the cloud.
Why: docs/development/positions.md#three-sources
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .const import FRAME_CLOUD_MAP, FRAME_POSE
from .geometry_utils import pose_point_to_map_mm
from .live_position import LivePositionStream, requested_position_mm
from .position_room import auto_position_turn, fixed_live_path_turn
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData


@dataclass(frozen=True)
class RobotOnMap:
    """A position in millimetres, with the frame they are in."""

    x_mm: float
    y_mm: float
    #: Degrees counter-clockwise from the frame's x axis, in [0, 360).
    #: None when the robot named no heading.
    heading_deg: float | None
    frame: str
    #: Asked for (LivePositionStream), not published by the robot.
    requested: bool
    #: The saved map a requested position belongs to, when it said so.
    pmap_id: str | None = None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _full_circle(degrees: float) -> float:
    """In [0, 360). Rounded first: the remainder of a hair below zero is
    360 itself."""
    return round(degrees, 3) % 360.0


def _published(pose: Any) -> RobotOnMap | None:
    """The robot's own `pose`: centimetres and degrees."""
    point = pose.get("point") if isinstance(pose, dict) else None
    if not isinstance(point, dict):
        return None
    if _number(point.get("x")) is None or _number(point.get("y")) is None:
        return None
    x, y = pose_point_to_map_mm(point)
    theta = _number(pose.get("theta"))
    # THE SWAP IS A MIRROR, so the heading turns the other way round: 90
    # degrees minus what the robot says (map_renderer.map_mm_to_view).
    heading = None if theta is None else _full_circle(90.0 - theta)
    return RobotOnMap(x, y, heading, FRAME_POSE, requested=False)


def _requested(entry: Any, data: RoombaData | None, live: LivePositionStream) -> RobotOnMap | None:
    """The last requested position.

    The turn is the one the cleaning map applies to this mission; with
    that map off, the one "Align the path with the rooms" gives.
    """
    position = live.latest
    if position is None:
        return None
    turn = live.turn_rad
    if turn is None:
        turn = fixed_live_path_turn(getattr(entry, "options", None))
        if turn is None:
            coordinator = data.cloud_coordinator if data is not None else None
            turn = auto_position_turn(
                (data.path_turn if data is not None else None),
                coordinator.umf_data if coordinator is not None else None,
            )[0]
    x, y = requested_position_mm(position, turn)
    theta = _number(position.theta)
    heading = None if theta is None else theta + turn
    frame = FRAME_CLOUD_MAP
    aligner = data.umf_aligner if data is not None else None
    if aligner is not None and aligner.aligned is True:
        placed = aligner.umf_to_pose(x, y)
        if isinstance(placed, tuple) and len(placed) == 2:
            if heading is not None:
                # By a point one metre ahead: right whatever the alignment
                # does, a mirror included.
                ahead = aligner.umf_to_pose(
                    x + 1000.0 * math.cos(heading), y + 1000.0 * math.sin(heading)
                )
                if ahead is not None:
                    heading = math.atan2(ahead[1] - placed[1], ahead[0] - placed[0])
            x, y = float(placed[0]), float(placed[1])
            frame = FRAME_POSE
    return RobotOnMap(
        x, y, None if heading is None else _full_circle(math.degrees(heading)), frame,
        requested=True, pmap_id=getattr(position, "pmap_id", None),
    )


def robot_on_map(entry: RoombaConfigEntry, state: dict[str, Any]) -> RobotOnMap | None:
    """The robot's position in the frame the rooms map is drawn in, as
    far as that is known; None without one. `state`: what it reports."""
    published = _published(state.get("pose"))
    if published is not None:
        return published
    data = loaded_data(entry)
    live = data.live_position if data is not None else None
    return _requested(entry, data, live) if live is not None else None


def vacuum_position(entry: RoombaConfigEntry, state: dict[str, Any], frame: Any) -> dict[str, float] | None:
    """`{x, y, a}` in the coordinates of the map's `calibration_points`.

    None rather than a wrong place: before both frames are aligned, or on another map than the one shown.
    """
    robot = robot_on_map(entry, state)
    if robot is None or robot.frame != frame:
        return None
    if robot.pmap_id is not None:
        data = loaded_data(entry)
        coordinator = data.cloud_coordinator if data is not None else None
        shown = ((coordinator.umf_data if coordinator is not None else None) or {}).get("pmap_id")
        if shown is not None and shown != robot.pmap_id:
            return None
    position = {"x": float(round(robot.x_mm)), "y": float(round(robot.y_mm))}
    if robot.heading_deg is not None:
        position["a"] = round(robot.heading_deg, 1) % 360.0
    return position
