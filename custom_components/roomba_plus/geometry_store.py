"""Doors found from the robot's paths, and walls, doors and obstacles the user drew.

What the user drew is never changed by what was found. Also keeps how far the
position was off at the dock in the last missions, for the repair about it.

Stored in `roomba_plus_geometry_{entry_id}`.
"""
from __future__ import annotations

import logging
import math
import statistics
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

if TYPE_CHECKING:
    from .room_seg_store import RoomSegStore

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_geometry"

# Home Assistant's own file version: stays 1, see outline_store.py.
_HA_STORE_VERSION  = 1
PAYLOAD_VERSION    = 2

DOOR_CLUSTER_TOL_MM = 400   # two midpoints within 400 mm → same crossing

DEFAULT_WALL_OFFSET_MM = 200

# The mean of the last missions decides, not a sum: 5 to 10 cm per mission are
# normal and would reach any limit in time.
_DRIFT_WINDOW                = 10
_DRIFT_MIN_SAMPLES           = 3
_RECENT_DRIFT_THRESHOLD_MM   = 250.0
_RECENT_DRIFT_RECOVERY_MM    = 150.0   # Hysterese: ~60% des Trigger-Schwellwerts

MAX_MARKER_OBSERVATIONS = 20


@dataclass
class DoorMarker:
    """A place the robot goes through, found over several missions. Becomes a UserDoor when
    the user confirms it.
    """

    id: str
    cx: float
    cy: float
    label: str = ""
    mission_count: int = 0
    observations: list[list[float]] = field(default_factory=list)
    # Plain lists, for JSON.

    def update(self, cx: float, cy: float) -> None:
        """Add a measurement; the place is the median of them."""
        self.observations.append([cx, cy])
        if len(self.observations) > MAX_MARKER_OBSERVATIONS:
            self.observations = self.observations[-MAX_MARKER_OBSERVATIONS:]
        self.cx = statistics.median(p[0] for p in self.observations)
        self.cy = statistics.median(p[1] for p in self.observations)
        self.mission_count = len(self.observations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "cx": self.cx,
            "cy": self.cy,
            "label": self.label,
            "mission_count": self.mission_count,
            "observations": self.observations,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DoorMarker:
        return cls(
            id=d["id"],
            cx=float(d["cx"]),
            cy=float(d["cy"]),
            label=d.get("label", ""),
            mission_count=int(d.get("mission_count", 0)),
            observations=[[float(p[0]), float(p[1])] for p in d.get("observations", [])],
        )


@dataclass
class UserWall:
    """A wall the user drew, in mm from the dock."""

    id: str
    x1: float
    y1: float
    x2: float
    y2: float
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x1": self.x1, "y1": self.y1,
            "x2": self.x2, "y2": self.y2,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> UserWall:
        return cls(
            id=d["id"],
            x1=float(d["x1"]), y1=float(d["y1"]),
            x2=float(d["x2"]), y2=float(d["y2"]),
            label=d.get("label", ""),
        )


@dataclass
class UserDoor:
    """A door the user drew or confirmed, in mm from the dock."""

    id: str
    cx: float
    cy: float
    width_mm: float
    theta_deg: float
    label: str = ""
    from_inference: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "cx": self.cx, "cy": self.cy,
            "width_mm": self.width_mm,
            "theta_deg": self.theta_deg,
            "label": self.label,
            "from_inference": self.from_inference,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> UserDoor:
        return cls(
            id=d["id"],
            cx=float(d["cx"]), cy=float(d["cy"]),
            width_mm=float(d["width_mm"]),
            theta_deg=float(d["theta_deg"]),
            label=d.get("label", ""),
            from_inference=bool(d.get("from_inference", False)),
        )


@dataclass
class UserObstacle:
    """Furniture or a blocked area the user drew, in mm."""

    id: str
    x: float
    y: float
    w: float
    h: float
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x": self.x, "y": self.y,
            "w": self.w, "h": self.h,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> UserObstacle:
        return cls(
            id=d["id"],
            x=float(d["x"]), y=float(d["y"]),
            w=float(d["w"]), h=float(d["h"]),
            label=d.get("label", ""),
        )


class GeometryStore:
    """The doors found and what the user drew.

    At a mission's end `update_from_room_seg_store()` or `update_from_midpoints()`
    brings the doors; `record_drift()` is called at a contact with the dock.
    """

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        """Back to an empty store: better than one loaded by half."""
        self.door_markers: list[DoorMarker] = []
        self.walls: list[UserWall] = []
        self.doors: list[UserDoor] = []
        self.obstacles: list[UserObstacle] = []
        self.zone_labels: dict[str, str] = {}
        self.wall_offset_mm: int = DEFAULT_WALL_OFFSET_MM
        self.cumulative_drift_mm: float = 0.0
        # How far off the last missions were, newest last. The sum of all is for the
        # diagnostics only.
        self.recent_drifts_mm: list[float] = []
        self._next_marker_id: int = 1


    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Load, or start empty where nothing fits."""
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("GeometryStore: no persisted geometry for %s", entry_id)
            return
        if data.get("version", 0) != PAYLOAD_VERSION:
            _LOGGER.warning(
                "GeometryStore: incompatible storage version %s for %s, starting clean",
                data.get("version"), entry_id,
            )
            return
        try:
            self._restore_from_dict(data)
            _LOGGER.debug(
                "GeometryStore: loaded %d markers, %d walls, %d doors, %d obstacles for %s",
                len(self.door_markers), len(self.walls), len(self.doors),
                len(self.obstacles), entry_id,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("GeometryStore: failed to load geometry for %s: %s", entry_id, exc)
            self._reset()

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Save."""
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save(self._to_dict())
        _LOGGER.debug(
            "GeometryStore: saved %d markers, %d walls for %s",
            len(self.door_markers), len(self.walls), entry_id,
        )


    def update_from_midpoints(self, midpoints: list[tuple[float, float]]) -> None:
        """Add places where a path went through a gap: each joins the door near it or makes a
        new one.
        """
        for cx, cy in midpoints:
            existing = self._find_close_marker(cx, cy)
            if existing is not None:
                existing.update(cx, cy)
                _LOGGER.debug(
                    "GeometryStore: updated marker %s → (%.0f, %.0f) count=%d",
                    existing.id, existing.cx, existing.cy, existing.mission_count,
                )
            else:
                marker_id = f"dm_{self._next_marker_id}"
                self._next_marker_id += 1
                marker = DoorMarker(id=marker_id, cx=cx, cy=cy)
                marker.update(cx, cy)
                self.door_markers.append(marker)
                _LOGGER.info(
                    "GeometryStore: new door marker %s at (%.0f, %.0f)",
                    marker_id, cx, cy,
                )

    def update_from_room_seg_store(self, room_seg_store: RoomSegStore) -> None:
        """Take over the doors of a 900-series as they are: RoomSegStore already knows each by
        its two rooms, which is more exact than by distance.
        """
        existing_by_id = {m.id: m for m in self.door_markers}
        synced: list[DoorMarker] = []
        # Why: docs/development/maps.md#a-door-is-where-a-path-went-through
        for seg_door in room_seg_store.driven_doors:
            gm_id = f"rs_{seg_door.id}"  # namespaced — can't collide with dm_N ids
            existing = existing_by_id.get(gm_id)
            if existing is not None:
                existing.cx, existing.cy = seg_door.cx, seg_door.cy
                existing.mission_count = len(seg_door.observations)
                existing.observations = [list(p) for p in seg_door.observations]
                synced.append(existing)
            else:
                marker = DoorMarker(
                    id=gm_id, cx=seg_door.cx, cy=seg_door.cy,
                    mission_count=len(seg_door.observations),
                    observations=[list(p) for p in seg_door.observations],
                )
                synced.append(marker)
                _LOGGER.info(
                    "GeometryStore: new door marker %s (from RoomSegStore) at (%.0f, %.0f)",
                    gm_id, marker.cx, marker.cy,
                )
        self.door_markers = synced

    def record_drift(self, dx: float, dy: float) -> bool:
        """Add how far off a mission was; whether the mean of the last ones is over the limit."""
        magnitude = math.hypot(dx, dy)
        if magnitude < 1.0:
            return False
        self.cumulative_drift_mm += magnitude

        self.recent_drifts_mm.append(magnitude)
        self.recent_drifts_mm = self.recent_drifts_mm[-_DRIFT_WINDOW:]

        _LOGGER.debug(
            "GeometryStore: drift %.0f mm recorded, cumulative %.0f mm, window=%s",
            magnitude, self.cumulative_drift_mm, self.recent_drifts_mm,
        )

        if len(self.recent_drifts_mm) < _DRIFT_MIN_SAMPLES:
            return False
        mean = sum(self.recent_drifts_mm) / len(self.recent_drifts_mm)
        return mean >= _RECENT_DRIFT_THRESHOLD_MM

    def drift_recovered(self) -> bool:
        """Whether the mean is well below the limit again: 150 mm, against 250 mm to start,
        so it does not flip. False while there are too few missions to tell.
        """
        if len(self.recent_drifts_mm) < _DRIFT_MIN_SAMPLES:
            return False
        mean = sum(self.recent_drifts_mm) / len(self.recent_drifts_mm)
        return mean < _RECENT_DRIFT_RECOVERY_MM

    def reset_drift(self) -> None:
        """Forget the drift, after the user confirmed the layout."""
        _LOGGER.debug(
            "GeometryStore: drift reset (was %.0f mm cumulative, window=%s)",
            self.cumulative_drift_mm, self.recent_drifts_mm,
        )
        self.cumulative_drift_mm = 0.0
        self.recent_drifts_mm = []


    def apply_user_edit(self, payload: dict[str, Any]) -> None:
        """Replace all the user drew by a checked payload. Leaves the found doors alone and
        gives an id to what has none.
        """
        self.walls = [
            UserWall.from_dict(self._ensure_id(w)) for w in payload.get("walls", [])
        ]
        self.doors = [
            UserDoor.from_dict(self._ensure_id(d)) for d in payload.get("doors", [])
        ]
        self.obstacles = [
            UserObstacle.from_dict(self._ensure_id(o)) for o in payload.get("obstacles", [])
        ]
        if "zone_labels" in payload:
            self.zone_labels = {str(k): str(v) for k, v in payload["zone_labels"].items()}
        if "wall_offset_mm" in payload:
            self.wall_offset_mm = int(payload["wall_offset_mm"])
        _LOGGER.debug(
            "GeometryStore: user edit applied — %d walls, %d doors, %d obstacles",
            len(self.walls), len(self.doors), len(self.obstacles),
        )


    @property
    def has_user_geometry(self) -> bool:
        """Whether the user drew anything."""
        return bool(self.walls or self.doors or self.obstacles)


    def diagnostic_info(self) -> dict[str, Any]:
        """For the diagnostics."""
        return {
            "door_marker_count": len(self.door_markers),
            "wall_count": len(self.walls),
            "door_count": len(self.doors),
            "obstacle_count": len(self.obstacles),
            "zone_label_count": len(self.zone_labels),
            "wall_offset_mm": self.wall_offset_mm,
            "cumulative_drift_mm": round(self.cumulative_drift_mm, 1),
            "has_user_geometry": self.has_user_geometry,
            "door_markers": [
                {"id": m.id, "cx": round(m.cx), "cy": round(m.cy),
                 "mission_count": m.mission_count, "label": m.label}
                for m in self.door_markers
            ],
        }

    def _restore_from_dict(self, data: dict[str, Any]) -> None:
        """Fill the store from its stored form."""
        self._next_marker_id = int(data.get("next_marker_id", 1))
        self.cumulative_drift_mm = float(data.get("cumulative_drift_mm", 0.0))
        # Missing in older files. That needs no new payload version, which would drop
        # the doors and all the user drew.
        raw_recent = data.get("recent_drifts_mm", [])
        self.recent_drifts_mm = [float(v) for v in raw_recent][-_DRIFT_WINDOW:]
        self.wall_offset_mm = int(data.get("wall_offset_mm", DEFAULT_WALL_OFFSET_MM))
        self.zone_labels = {str(k): str(v) for k, v in data.get("zone_labels", {}).items()}
        self.door_markers = [
            DoorMarker.from_dict(m) for m in data.get("door_markers", [])
        ]
        self.walls = [UserWall.from_dict(w) for w in data.get("walls", [])]
        self.doors = [UserDoor.from_dict(d) for d in data.get("doors", [])]
        self.obstacles = [UserObstacle.from_dict(o) for o in data.get("obstacles", [])]


    def _to_dict(self) -> dict[str, Any]:
        return {
            "version": PAYLOAD_VERSION,
            "next_marker_id": self._next_marker_id,
            "cumulative_drift_mm": self.cumulative_drift_mm,
            "recent_drifts_mm": self.recent_drifts_mm,
            "wall_offset_mm": self.wall_offset_mm,
            "zone_labels": self.zone_labels,
            "door_markers": [m.to_dict() for m in self.door_markers],
            "walls": [w.to_dict() for w in self.walls],
            "doors": [d.to_dict() for d in self.doors],
            "obstacles": [o.to_dict() for o in self.obstacles],
        }


    def _find_close_marker(self, cx: float, cy: float) -> DoorMarker | None:
        """The nearest door within DOOR_CLUSTER_TOL_MM, or None."""
        best: DoorMarker | None = None
        best_dist: float = DOOR_CLUSTER_TOL_MM
        for marker in self.door_markers:
            dist = math.hypot(cx - marker.cx, cy - marker.cy)
            if dist < best_dist:
                best_dist = dist
                best = marker
        return best

    @staticmethod
    def _ensure_id(element: dict[str, Any]) -> dict[str, Any]:
        """The element, with an id if it had none."""
        if not element.get("id"):
            element = {**element, "id": uuid.uuid4().hex[:8]}
        return element
