"""Lays iRobot's map over the robot's own coordinates, by the doors both know.

The map's points are in metres; everything here is in mm.

Why: docs/development/positions.md#doors-lay-the-map-over-the-robots-coordinates
"""

from __future__ import annotations

from .geometry_utils import point_in_polygon, room_of_zone

import logging
import math
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .robot_map import MapRegion
    from .geometry_store import DoorMarker, GeometryStore

_LOGGER = logging.getLogger(__name__)

# The map's points are in metres.
UMF_TO_MM: float = 1000.0

_MIN_CONFIDENCE:          float = 0.70   # below: no room coverage, no auto-naming
_RESIDUAL_SCALE:          float = 500.0  # mm — residual > this → confidence ~0
_DOOR_MATCH_TOLERANCE:    float = 400.0  # mm — max UMF↔GS marker distance for pair
_DOOR_GAP_MIN:            float = 600.0  # mm — minimum door width
_DOOR_GAP_MAX:            float = 1200.0 # mm — maximum door width


class UmfAligner:
    """iRobot's map and the robot's coordinates, laid over each other.

    `align()` takes time: run it in the executor. `umf_to_pose()` and
    `pose_to_umf()` give None until `aligned`.
    """

    def __init__(
        self,
        points2d: list[dict[str, Any]],
        regions: list[dict[str, Any]],
        geometry_store: GeometryStore,
        pmap_version_id: str = "",
        door_mm: float | None = None,
        pmap_id: str = "",
        zones: list[dict[str, Any]] | None = None,
    ) -> None:
        self._points2d      = points2d
        #: Its zones: name, id and an outline, like a keep-out zone.
        self._zones = [z for z in (zones or []) if isinstance(z, dict)]
        #: The id of the map: with several maps the versions of two can be equal.
        self.pmap_id = pmap_id
        # Doors are gaps from 20 cm narrower to 40 cm wider than the width set; at 80 cm
        # that is what the constants say.
        self._door_gap_min = (
            door_mm - 200.0 if door_mm is not None else _DOOR_GAP_MIN
        )
        self._door_gap_max = (
            door_mm + 400.0 if door_mm is not None else _DOOR_GAP_MAX
        )
        self._regions       = regions
        self._geometry_store = geometry_store
        self.pmap_version_id = pmap_version_id

        self._coord_lookup:   dict[str, tuple[float, float]] = {}
        self._room_polygons:  dict[str, list[tuple[float, float]]] = {}
        self._door_candidates: list[tuple[float, float]] = []
        self._transform:      tuple[float, float, float] | None = None  # (rot_rad, tx, ty)
        self._confidence:     float = 0.0
        self._aligned:        bool  = False
        # Stand-ins for the robot's doors, from the cloud's records.
        self._bootstrap_markers: list[Any] = []


    @property
    def aligned(self) -> bool:
        """Whether the match is good enough to use."""
        return self._aligned

    @property
    def confidence(self) -> float:
        """0.0 to 1.0."""
        return self._confidence

    def set_bootstrap_markers(
        self, umf_positions: list[tuple[float, float]]
    ) -> None:
        """Doors for a robot that sends no position: places where it changed rooms, in the
        map's own coordinates, so the match changes nothing. Needs two.
        """
        if len(umf_positions) < 2:
            _LOGGER.debug(
                "UmfAligner.set_bootstrap_markers: need ≥2 positions, got %d — ignored",
                len(umf_positions),
            )
            return
        from .geometry_store import DoorMarker
        self._bootstrap_markers = [
            DoorMarker(id=f"bootstrap_{i}", cx=x, cy=y, mission_count=3)
            for i, (x, y) in enumerate(umf_positions)
        ]
        _LOGGER.info(
            "UmfAligner: %d bootstrap marker(s) set for pose-free alignment",
            len(self._bootstrap_markers),
        )

    @property
    def room_polygons_umf(self) -> dict[str, list[tuple[float, float]]]:
        """Outline of each room on iRobot's map. Empty until `align()` ran."""
        return dict(self._room_polygons)

    @property
    def room_areas_m2(self) -> dict[str, float]:
        """Area of each room in m², by its id. Right without a match too. Rooms with fewer
        than three points are left out.
        """
        areas: dict[str, float] = {}
        for rid, vertices_mm in self._room_polygons.items():
            area = _polygon_area_m2(vertices_mm)
            if area is not None:
                areas[rid] = area
        return areas


    def align(self) -> float:
        """Match the doors and return the confidence. Takes time: run it in the executor.

        The rooms are resolved first, so they are there without a match too.
        """
        self._build_coord_lookup()
        self._detect_door_gaps()
        self._resolve_room_polygons()

        gs_markers = [
            m for m in self._geometry_store.door_markers
            if m.mission_count >= 2
        ]
        if not gs_markers and self._bootstrap_markers:
            gs_markers = self._bootstrap_markers
            _LOGGER.debug(
                "UmfAligner: using %d bootstrap marker(s) (no local GS data)",
                len(gs_markers),
            )
        if len(gs_markers) < 2 or len(self._door_candidates) < 2:
            _LOGGER.debug(
                "UmfAligner: pose alignment deferred — %d GS markers, %d door "
                "candidates (need ≥2 each); fallback UMF-space calibration is "
                "active and coordinates are accurate for XVMC",
                len(gs_markers), len(self._door_candidates),
            )
            self._confidence = 0.0
            self._aligned    = False
            return 0.0

        pairs = self._hungarian_match(self._door_candidates, gs_markers)
        if len(pairs) < 2:
            _LOGGER.debug("UmfAligner: Hungarian match yielded < 2 pairs")
            self._confidence = 0.0
            self._aligned    = False
            return 0.0

        self._transform  = self._estimate_rigid_body(pairs)
        residual         = self._validate_transform(gs_markers)
        self._confidence = max(0.0, 1.0 - residual / _RESIDUAL_SCALE)
        self._aligned    = self._confidence >= _MIN_CONFIDENCE
        _LOGGER.info(
            "UmfAligner: confidence=%.2f aligned=%s residual=%.1f pairs=%d rooms=%d",
            self._confidence, self._aligned, residual, len(pairs),
            len(self._room_polygons),
        )
        return self._confidence

    def umf_to_pose(self, x_umf: float, y_umf: float) -> tuple[float, float] | None:
        """From iRobot's map to the robot's coordinates (mm from the dock); None without a match."""
        if not self._aligned or self._transform is None:
            return None
        rot, tx, ty = self._transform
        cos_r, sin_r = math.cos(rot), math.sin(rot)
        return (
            cos_r * x_umf - sin_r * y_umf + tx,
            sin_r * x_umf + cos_r * y_umf + ty,
        )

    def pose_to_umf(self, x_pose: float, y_pose: float) -> tuple[float, float] | None:
        """From the robot's coordinates to iRobot's map; None without a match."""
        if not self._aligned or self._transform is None:
            return None
        rot, tx, ty = self._transform
        dx, dy      = x_pose - tx, y_pose - ty
        cos_r, sin_r = math.cos(-rot), math.sin(-rot)
        return (
            cos_r * dx - sin_r * dy,
            sin_r * dx + cos_r * dy,
        )

    def room_centroids_umf(self) -> dict[str, tuple[float, float]]:
        """The mean of each room's corners in mm: good enough to order rooms by distance."""
        out: dict[str, tuple[float, float]] = {}
        for rid, poly in self._room_polygons.items():
            if len(poly) < 3:
                continue
            out[rid] = (
                sum(p[0] for p in poly) / len(poly),
                sum(p[1] for p in poly) / len(poly),
            )
        return out

    def room_name_at(self, x_umf: float, y_umf: float) -> str | None:
        """The room a point on iRobot's map lies in, or None."""
        rid_map = self.rid_to_name()
        for rid, poly in self._room_polygons.items():
            if point_in_polygon(x_umf, y_umf, poly):
                return rid_map.get(rid, rid)
        return None

    def zone_name_at(
        self, x_umf: float, y_umf: float, names: Collection[str]
    ) -> str | None:
        """The zone among `names` a point lies in, or None. In a zone mission the room says
        nothing: two zones can share one. Only the zones being cleaned count, so
        one the robot only crosses is no visit.
        """
        wanted = {str(n).casefold() for n in names if n}
        if not wanted or not self._zones:
            return None
        if not self._coord_lookup:
            self._build_coord_lookup()
        for zone in self._zones:
            name = str(zone.get("name") or "")
            if name.casefold() not in wanted:
                continue
            poly = self.keepout_polygon_umf(zone)
            if poly and point_in_polygon(x_umf, y_umf, poly):
                return name
        return None

    def zone_region_ids(self) -> dict[str, str]:
        """The room each zone lies in, by the zone's id and as `name:<casefolded name>`:
        no robot has shown yet that these ids are those of the zone list.
        """
        if not self._zones or not self._room_polygons:
            return {}
        if not self._coord_lookup:
            self._build_coord_lookup()
        out: dict[str, str] = {}
        for zone in self._zones:
            zid = str(zone.get("id") or zone.get("zone_id") or "")
            poly = self.keepout_polygon_umf(zone)
            if not zid or not poly:
                continue
            rid = room_of_zone(poly, self._room_polygons)
            if rid is not None:
                out[zid] = rid
                name = str(zone.get("name") or "").casefold()
                if name:
                    out.setdefault(f"name:{name}", rid)
        return out

    def rid_to_name(self) -> dict[str, str]:
        """Room id to name."""
        return {
            r["id"]: r.get("name", r["id"])
            for r in self._regions
            if r.get("id")
        }

    def keepout_polygon_umf(
        self, zone: dict[str, Any]
    ) -> list[tuple[float, float]] | None:
        """A zone's outline on iRobot's map, or None with fewer than three points."""
        geometry  = zone.get("geometry", {})
        ids_lists = geometry.get("ids", [])
        if not ids_lists:
            return None
        exterior_ids = ids_lists[0]
        vertices = [
            self._coord_lookup[pid]
            for pid in exterior_ids
            if pid in self._coord_lookup
        ]
        return vertices if len(vertices) >= 3 else None

    def calibration_points(
        self,
        mm_to_px_fn: Any,
    ) -> list[dict[str, Any]] | None:
        """Three pairs of points for the vacuum map card, `{"vacuum": {x, y}, "map": {x, y}}`:
        mm and pixels. None without a match or rooms.
        """
        if not self._aligned or not self._room_polygons:
            return None

        all_pose: list[tuple[float, float]] = []
        for poly_umf in self._room_polygons.values():
            for pt in poly_umf:
                p = self.umf_to_pose(*pt)
                if p:
                    all_pose.append(p)
        if not all_pose:
            return None

        xs = [p[0] for p in all_pose]
        ys = [p[1] for p in all_pose]
        # Corners of the rooms, not the dock: a dock at a wall can lie outside the
        # picture, and then the card's whole map is off.
        anchors_mm: list[tuple[float, float]] = [
            (min(xs), min(ys)),
            (max(xs), min(ys)),
            (max(xs), max(ys)),
        ]
        result = []
        for x_mm, y_mm in anchors_mm:
            px_x, px_y = mm_to_px_fn(x_mm, y_mm)
            result.append({
                "vacuum": {"x": x_mm, "y": y_mm},
                "map":    {"x": px_x,  "y": px_y},
            })
        return result


    def _build_coord_lookup(self) -> None:
        """Point id to (x, y) in mm."""
        # Filled aside and set at once: `align()` can run again in the executor while
        # the map is being drawn from the old one.
        lookup: dict[str, tuple[float, float]] = {}
        for p in self._points2d:
            pid    = p.get("id")
            coords = p.get("coordinates", [])
            if pid and len(coords) >= 2:
                try:
                    lookup[pid] = (
                        float(coords[0]) * UMF_TO_MM,
                        float(coords[1]) * UMF_TO_MM,
                    )
                except (TypeError, ValueError):
                    continue
        self._coord_lookup = lookup

    def _detect_door_gaps(self) -> None:
        """Two neighbouring wall points as far apart as a door is wide are one; its middle is
        kept.
        """
        self._door_candidates = []
        gaps: list[float] = []
        for i in range(len(self._points2d) - 1):
            c1 = self._coord_lookup.get(self._points2d[i].get("id", ""))
            c2 = self._coord_lookup.get(self._points2d[i + 1].get("id", ""))
            if c1 and c2:
                gap = math.dist(c1, c2)
                gaps.append(gap)
                if self._door_gap_min <= gap <= self._door_gap_max:
                    mid = ((c1[0] + c2[0]) / 2.0, (c1[1] + c2[1]) / 2.0)
                    self._door_candidates.append(mid)
        if gaps:
            _LOGGER.debug(
                "UmfAligner: gap stats — min=%.3f max=%.3f mean=%.3f "
                "candidates=%d (thresholds: %.0f–%.0f)",
                min(gaps), max(gaps), sum(gaps) / len(gaps),
                len(self._door_candidates),
                self._door_gap_min, self._door_gap_max,
            )

    def _resolve_room_polygons(self) -> None:
        """The outline of each room: the first list in `geometry.ids`. Rooms with fewer than
        three points are left out.
        """
        # Set at once, as in _build_coord_lookup.
        polygons: dict[str, Any] = {}
        for region in self._regions:
            rid       = region.get("id")
            geometry  = region.get("geometry", {})
            ids_lists = geometry.get("ids", [])
            if not rid or not ids_lists:
                continue
            exterior_ids = ids_lists[0]
            vertices = [
                self._coord_lookup[pid]
                for pid in exterior_ids
                if pid in self._coord_lookup
            ]
            if len(vertices) >= 3:
                polygons[rid] = vertices
        self._room_polygons = polygons


    def _hungarian_match(
        self,
        candidates: list[tuple[float, float]],
        markers: list[DoorMarker],
    ) -> list[tuple[tuple[float, float], DoorMarker]]:
        """Pair each door of the map with the nearest one left of the robot's, within the
        tolerance. Not the best overall, which is enough for the doors of a home.
        """
        remaining_markers = list(markers)
        pairs: list[tuple[tuple[float, float], DoorMarker]] = []

        for cand in candidates:
            if not remaining_markers:
                break
            best_marker = min(
                remaining_markers,
                key=lambda m: math.dist(cand, (m.cx, m.cy)),
            )
            dist = math.dist(cand, (best_marker.cx, best_marker.cy))
            if dist <= _DOOR_MATCH_TOLERANCE:
                pairs.append((cand, best_marker))
                remaining_markers.remove(best_marker)

        return pairs

    def _estimate_rigid_body(
        self,
        pairs: list[tuple[tuple[float, float], DoorMarker]],
    ) -> tuple[float, float, float]:
        """Turn and move, `(radians, tx, ty)`, that bring the pairs closest together."""
        n = len(pairs)
        cx_umf  = sum(c[0] for c, _ in pairs) / n
        cy_umf  = sum(c[1] for c, _ in pairs) / n
        cx_pose = sum(m.cx  for _, m in pairs) / n
        cy_pose = sum(m.cy  for _, m in pairs) / n

        sxx = sxy = syx = syy = 0.0
        for (ux, uy), m in pairs:
            dux, duy = ux - cx_umf, uy - cy_umf
            dpx, dpy = m.cx - cx_pose, m.cy - cy_pose
            sxx += dux * dpx
            sxy += dux * dpy
            syx += duy * dpx
            syy += duy * dpy

        rot = math.atan2(sxy - syx, sxx + syy)
        cos_r, sin_r = math.cos(rot), math.sin(rot)
        tx = cx_pose - (cos_r * cx_umf - sin_r * cy_umf)
        ty = cy_pose - (sin_r * cx_umf + cos_r * cy_umf)
        return (rot, tx, ty)

    def _validate_transform(self, gs_markers: list[Any] | None = None) -> float:
        """How far the map's doors then lie from the robot's nearest ones, on average in mm.
        Turns the points itself, since `umf_to_pose` waits for `aligned`.

        Why: docs/development/positions.md#doors-lay-the-map-over-the-robots-coordinates
        """
        if gs_markers is None:
            gs_markers = self._geometry_store.door_markers
        if self._transform is None or not self._door_candidates:
            return 0.0
        if not gs_markers:
            return _RESIDUAL_SCALE / 2  # moderate penalty when no markers

        rot, tx, ty = self._transform
        cos_r, sin_r = math.cos(rot), math.sin(rot)

        residuals: list[float] = []
        for cx_umf, cy_umf in self._door_candidates:
            x_pose = cos_r * cx_umf - sin_r * cy_umf + tx
            y_pose = sin_r * cx_umf + cos_r * cy_umf + ty
            nearest = min(
                math.dist((x_pose, y_pose), (m.cx, m.cy))
                for m in gs_markers
            )
            residuals.append(nearest)

        return sum(residuals) / len(residuals) if residuals else 0.0


def aligner_from_umf(
    umf_data: dict[str, Any],
    fallback_regions: list[MapRegion],
    geometry_store: GeometryStore | None,
    *,
    door_mm: float | None = None,
) -> UmfAligner | None:
    """For the map the cloud describes, not matched yet: the one builder for setup and
    every rebuild. None without wall points, regions or a geometry store.

    Why: docs/development/positions.md#a-new-map-version-needs-its-outlines
    """
    points2d = umf_data.get("points2d")
    regions = umf_data.get("regions") or [{"id": r.id, "name": r.name} for r in fallback_regions]
    if not points2d or not regions or geometry_store is None:
        return None
    return UmfAligner(
        points2d=points2d,
        regions=regions,
        geometry_store=geometry_store,
        pmap_version_id=str(umf_data.get("version_id") or ""),
        door_mm=door_mm,
        pmap_id=str(umf_data.get("pmap_id") or ""),
        zones=umf_data.get("zones") or [],
    )


class _NoEvidence:
    """A geometry store without doors, for a map that is only drawn."""

    door_markers: list[Any] = []


def umf_room_layout(
    points2d: list[dict[str, Any]], regions: list[dict[str, Any]]
) -> tuple[dict[str, list[tuple[float, float]]], dict[str, str]]:
    """Outlines and names of the rooms of one map, in mm. For drawing a map the robot may
    not be on, so nothing is matched.
    """
    layout = UmfAligner(points2d, regions, _NoEvidence())  # type: ignore[arg-type]
    layout._build_coord_lookup()
    layout._resolve_room_polygons()
    return layout.room_polygons_umf, layout.rid_to_name()


def _polygon_area_m2(vertices_mm: list[tuple[float, float]]) -> float | None:
    """Area in m², or None with fewer than three points."""
    if len(vertices_mm) < 3:
        return None
    area_mm2 = 0.0
    n = len(vertices_mm)
    for i in range(n):
        x1, y1 = vertices_mm[i]
        x2, y2 = vertices_mm[(i + 1) % n]
        area_mm2 += x1 * y2 - x2 * y1
    return round(abs(area_mm2) / 2.0 / 1_000_000.0, 1)


