"""`roomba_plus_stuck`, one payload for all who fire it.

A Classic robot is stuck in two ways. It says so (`phase: stuck`, with an
error), or it goes silent in the middle of cleaning, which only the
watchdog notices (binary_sensor.RoombaMqttStale). Until 4.9.1 only the
silence fired the event, so a robot that reported being stuck -- the
common case -- reached neither the event entity nor the "Robot stuck"
notification (discussion #307, @anshukapoor's Combo j9+).

A Prime robot reports the phase, too, and none of the rest
(prime_coordinator._note_stuck).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback

from .const import EVENT_STUCK, POSE_POINT_CM_TO_MM
from .geometry_utils import pose_point_to_map_mm

if TYPE_CHECKING:
    from .models import RoombaConfigEntry


def _last_known_position(reported: Mapping[str, Any]) -> dict[str, Any] | None:
    """The robot's own position, where it reports one.

    `x`/`y` stay the firmware's raw values (centimetres, firmware axis
    order) for whoever built on them; the millimetre pairs are what every
    other position in Roomba+ carries -- the tracker's `x_mm`/`y_mm` and,
    in the maps' frame, `map_x_mm`/`map_y_mm` (4.2.20).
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
        "error": (reported.get("cleanMissionStatus") or {}).get("error") or None,
        "stuck_count": (reported.get("bbrun") or {}).get("nStuck"),
        "minutes_stuck": minutes,
        "last_known_position": _last_known_position(reported),
    })
