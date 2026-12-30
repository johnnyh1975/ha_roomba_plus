"""The map of one finished mission: fetch its coverage from the cloud, and draw
it with the outlines of the rooms.

The record's `pmaps_info` names the map and its version, `get_pmap_umf()`
returns that version, and its header must name the mission. map_renderer.py
draws running missions; its style is used here.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from .mission_record import MissionRecord

if TYPE_CHECKING:
    from PIL.Image import Image
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

# The cloud's map is in metres, everything here in mm.
_M_TO_MM = 1000.0

_CACHE_MAX = 10
_CACHE_TTL_SEC = 24 * 3600


class MissionMapUnavailable(Exception):
    """Answered with 404: no such mission, no map, or no coverage in it."""


class MissionMapMismatch(Exception):
    """Answered with 409: the cloud's map belongs to another mission. A wrong map
    is never shown.
    """


def _extract_layers(
    umf: dict[str, Any],
) -> tuple[dict[str, Any], list[Any], list[Any], list[Any], list[Any]]:
    """(map_header, coverage_coords, point_area, coverage_poly, escape_events) of
    a map; what is missing is empty.

    `escape_events` are `{"pose": [x, y, theta], "event": str}` under
    `geometry.list`, in the cloud's frame. Whether robots fill them when they get
    stuck is not confirmed.
    """
    maps = umf.get("maps") or []
    map0 = maps[0] if maps and isinstance(maps[0], dict) else {}
    header = map0.get("map_header") or {}
    coverage: list[Any] = []
    point_area: list[Any] = []
    coverage_poly: list[Any] = []
    escape_events: list[Any] = []
    for layer in map0.get("layers") or []:
        if not isinstance(layer, dict):
            continue
        layer_type = layer.get("layer_type")
        if layer_type == "coverage":
            geom = layer.get("geometry") or {}
            coverage = geom.get("coordinates") or []
            point_area = geom.get("point_area") or []
        elif layer_type == "coverage_poly":
            geom = layer.get("geometry") or {}
            coverage_poly = geom.get("coordinates") or []
        elif layer_type == "escape_events":
            candidate = (layer.get("geometry") or {}).get("list")
            if isinstance(candidate, list) and candidate:
                escape_events = candidate
            elif candidate is None:
                # Most missions have none.
                other_keys = set(layer.keys()) - {"layer_type", "geometry"}
                if other_keys:
                    _LOGGER.warning(
                        "mission_map: escape_events layer present with "
                        "unexpected top-level keys (keys=%s) — verify "
                        "this against a real payload, shape may have "
                        "changed",
                        sorted(layer.keys()),
                    )
    return header, coverage, point_area, coverage_poly, escape_events


def _points_to_mm(coverage: list[Any]) -> list[list[float]]:
    """A coordinate that is no number skips its point, not the request."""
    out: list[list[float]] = []
    for p in coverage:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        try:
            out.append([float(p[0]) * _M_TO_MM, float(p[1]) * _M_TO_MM])
        except (TypeError, ValueError):
            continue
    return out


async def async_fetch_mission_map(
    data: "RoombaData", record: MissionRecord
) -> dict[str, Any]:
    """The checked coverage of one mission.

    Raises MissionMapUnavailable or MissionMapMismatch; CloudError goes to the
    caller. Kept in memory for 24 hours, for up to 10 missions.
    """
    record_id = record.id
    cache = data.mission_map_cache
    now = time.time()
    hit = cache.get(record_id)
    if hit is not None and now - hit[0] < _CACHE_TTL_SEC:
        return dict(hit[1])

    pmaps_info = record.pmaps_info or []
    first = pmaps_info[0] if pmaps_info and isinstance(pmaps_info[0], dict) else {}
    pmap_id = first.get("pmap_id")
    pmapv_id = first.get("pmapv_id")
    if not pmap_id or not pmapv_id:
        raise MissionMapUnavailable(
            "record carries no pmaps_info (EPHEMERAL tier, or recorded "
            "before v3.3.0's cloud merge of that field)"
        )
    cc = data.cloud_coordinator
    if cc is None:
        raise MissionMapUnavailable("cloud not configured")

    umf = await cc.api.get_pmap_umf(data.blid, pmap_id, pmapv_id)
    header, coverage, point_area, coverage_poly, escape_events = _extract_layers(umf)

    # The map must be of this mission.
    rec_nmssn = record.number
    hdr_nmssn = header.get("nmssn")
    # No number: cannot be compared, so the coverage decides.
    try:
        _rec_n = int(rec_nmssn) if rec_nmssn is not None else None
        _hdr_n = int(hdr_nmssn) if hdr_nmssn is not None else None
    except (TypeError, ValueError):
        _rec_n = _hdr_n = None
    if _rec_n is not None and _hdr_n is not None and _rec_n != _hdr_n:
        raise MissionMapMismatch(
            f"map_header.nmssn={hdr_nmssn} does not match record "
            f"nMssn={rec_nmssn} — refusing to serve the wrong map"
        )

    if not coverage:
        raise MissionMapUnavailable(
            "cloud returned no coverage layer for this mission — known "
            "open question for lewis/i-series firmware (plan D5); "
            "confirmed working on sapphire/j-series"
        )

    payload: dict[str, Any] = {
        "record_id": record_id,
        "mission_id": header.get("mission_id"),
        "nmssn": hdr_nmssn,
        "pmap_id": pmap_id,
        "pmapv_id": pmapv_id,
        "point_area_m": point_area,
        "coverage_mm": _points_to_mm(coverage),
        "coverage_poly": coverage_poly,
        # In the cloud's frame, for the caller to convert.
        "escape_events": escape_events,
    }

    cache[record_id] = (now, payload)
    if len(cache) > _CACHE_MAX:  # evict the oldest entry
        oldest = min(cache, key=lambda k: cache[k][0])
        del cache[oldest]
    return payload



_PNG_SIZE_PX = 800
_PNG_MARGIN_PX = 30
_MIN_CONTENT_MM = 1000.0  # guard against degenerate extents (zero division)


def render_mission_map_png(
    coverage_mm: list[list[float]],
    point_area_m: list[float],
    room_polygons_mm: list[list[tuple[float, float]]],
    rotate: int = 0,
) -> bytes:
    """Draw room outlines and one mission's coverage as a PNG, in the executor.

    A point is as large as the robot's footprint. `rotate` is 0, 90, 180 or 270
    clockwise, anything else counts as 0; these four lose no sharpness.
    """
    from PIL import Image, ImageDraw

    from .map_renderer import BG_COLOUR, CLEANED_COLOUR, FLOOR_BORDER, PATH_COLOUR

    # Extent over everything we draw
    xs = [p[0] for p in coverage_mm] + [v[0] for poly in room_polygons_mm for v in poly]
    ys = [p[1] for p in coverage_mm] + [v[1] for poly in room_polygons_mm for v in poly]
    if not xs:
        img = Image.new("RGBA", (_PNG_SIZE_PX, _PNG_SIZE_PX), BG_COLOUR)
        img = _apply_rotation(img, rotate)
        buf = __import__("io").BytesIO()
        img.save(buf, format="PNG")
        return bytes(buf.getvalue())
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    content_w = max(max_x - min_x, _MIN_CONTENT_MM)
    content_h = max(max_y - min_y, _MIN_CONTENT_MM)
    avail = _PNG_SIZE_PX - 2 * _PNG_MARGIN_PX
    scale = avail / max(content_w, content_h)  # px per mm, aspect kept

    def to_px(x_mm: float, y_mm: float) -> tuple[float, float]:
        # y flipped: UMF y grows up, image y grows down
        return (
            _PNG_MARGIN_PX + (x_mm - min_x) * scale,
            _PNG_SIZE_PX - _PNG_MARGIN_PX - (y_mm - min_y) * scale,
        )

    img = Image.new("RGBA", (_PNG_SIZE_PX, _PNG_SIZE_PX), BG_COLOUR)
    draw = ImageDraw.Draw(img)

    for poly in room_polygons_mm:
        if len(poly) >= 3:
            draw.polygon(
                [to_px(v[0], v[1]) for v in poly],
                outline=FLOOR_BORDER, width=2,
            )

    # From the footprint, at least 2 px to stay visible.
    try:
        side_mm = float(point_area_m[0]) * _M_TO_MM if point_area_m else 100.0
    except (TypeError, ValueError):  # no usable point_area
        side_mm = 100.0
    radius = max(2.0, side_mm * scale / 2.0)
    for x_mm, y_mm in coverage_mm:
        px, py = to_px(x_mm, y_mm)
        draw.ellipse(
            [px - radius, py - radius, px + radius, py + radius],
            fill=CLEANED_COLOUR, outline=PATH_COLOUR,
        )

    buf = __import__("io").BytesIO()
    img = _apply_rotation(img, rotate)
    img.save(buf, format="PNG")
    return bytes(buf.getvalue())


def _apply_rotation(img: "Image", rotate: int) -> "Image":  # noqa: F821 — TYPE_CHECKING forward reference, pyflakes/ruff scope limitation
    """Turn clockwise without loss; an unknown value does not turn."""
    from PIL import Image

    transpose_for = {
        90: Image.Transpose.ROTATE_270,  # PIL's ROTATE_N is counter-clockwise
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    method = transpose_for.get(rotate)
    return img.transpose(method) if method is not None else img
