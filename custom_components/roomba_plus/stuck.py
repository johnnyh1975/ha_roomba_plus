"""`roomba_plus_stuck`, with one content for all who fire it.

A Classic robot says that it is stuck, or goes silent while cleaning (binary_sensor.RoombaMqttStale). A Prime robot
says so.
Why: docs/development/classic-robots.md#a-silent-robot-in-the-middle-of-a-run
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback

from .mission_status import MissionStatus
from .const import EVENT_STUCK, POSE_POINT_CM_TO_MM
from .geometry_utils import pose_point_to_map_mm
from .robot_counters import RunCounters

if TYPE_CHECKING:
    from .models import RoombaConfigEntry


def _last_known_position(reported: Mapping[str, Any]) -> dict[str, Any] | None:
    """The position of the robot, if it sends one.

    `x` and `y` as the firmware has them, in cm; the pairs in mm are those of the tracker.
    """
    pose = reported.get("pose")
    point = pose.get("point") if isinstance(pose, dict) else None
    if not isinstance(point, dict) or "x" not in point or "y" not in point:
        return None
    try:
        map_x, map_y = pose_point_to_map_mm(point)
        return {
            "x": point["x"],
            "y": point["y"],
            "x_mm": round(float(point["x"]) * POSE_POINT_CM_TO_MM),
            "y_mm": round(float(point["y"]) * POSE_POINT_CM_TO_MM),
            "map_x_mm": round(map_x),
            "map_y_mm": round(map_y),
        }
    except (TypeError, ValueError):
        return {"x": point["x"], "y": point["y"]}


@callback
def fire_stuck(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
    reported: Mapping[str, Any],
    *,
    phase: str,
    minutes: int | None = None,
) -> None:
    """Fire the event for a Classic robot. `minutes` is how long it has
    been silent; None when it has just reported being stuck."""
    timer = entry.runtime_data.mission_timer_store
    hass.bus.async_fire(EVENT_STUCK, {
        "entry_id": entry.entry_id,
        "name": entry.title,
        "last_room": timer.current_room if timer is not None else None,
        "phase": phase,
        "error": MissionStatus.of(reported).error or None,
        "stuck_count": RunCounters.of(reported).stuck,
        "minutes_stuck": minutes,
        "last_known_position": _last_known_position(reported),
    })
