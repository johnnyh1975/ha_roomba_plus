"""What the map images of both generations share: drawing rooms, and the attributes a
map keeps out of the recorder. image.py re-exports the names.
"""
from __future__ import annotations

import io
import logging
from collections.abc import Callable, Mapping
from typing import Any
from homeassistant.core import HomeAssistant, callback
from .const import (
    CONF_MAP_ROTATION,
    CONF_DOOR_WIDTH_CM,
    CONF_WALL_THICKNESS_CM,
    DEFAULT_MAP_ROTATION,
    DEFAULT_DOOR_WIDTH_CM,
    DEFAULT_WALL_THICKNESS_CM,
)
from .geometry_utils import label_point
from .room_layout import (
    CELL_MM as LAYOUT_CELL_MM,
    PolygonWalls,
    RoomLayout,
    cells_outlines,
    polygon_walls,
)
from .map_renderer import (
    LABEL_FONT,
    label_font,
    quarter_turns,
)

_LOGGER = logging.getLogger(__name__)


# Fill colours of the rooms, one after the other: muted, and apart from each other
# and from the outline.
ROOM_FILL_PALETTE: list[tuple[int, int, int]] = [
    (61, 74, 94),    # slate blue   (close to the old single uniform fill)
    (74, 94, 61),    # olive green
    (94, 61, 74),    # muted maroon
    (94, 86, 61),    # warm ochre
    (61, 94, 91),    # teal
    (86, 61, 94),    # muted purple
    (94, 75, 61),    # burnt orange
    (61, 79, 94),    # steel blue
]


_MAP_STORAGE_VERSION = 1


@callback
def async_remove_deleted_floor_plans(
    hass: HomeAssistant, config_entry: Any, blid: str, kept: set[str]
) -> int:
    """Remove the floor plans of maps the account no longer has; returns how many.
    Only to be called with the list of maps: without one nothing is known to be gone.
    """
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    prefix = f"roomba_plus_{blid}_floor_plan_"
    registry = er.async_get(hass)
    removed = 0
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        unique_id = entry.unique_id or ""
        if entry.domain != "image" or not unique_id.startswith(prefix):
            continue
        if unique_id[len(prefix):] in kept:
            continue
        _LOGGER.info(
            "roomba_plus: removing %s -- its map is no longer on the account",
            entry.entity_id,
        )
        registry.async_remove(entry.entity_id)
        removed += 1
    return removed


#: Why: docs/development/map-pictures.md#the-background-is-transparent
ROOMS_MAP_CANVAS = (0, 0, 0, 0)

#: Middle grey: readable on a light and a dark theme.
ROOMS_MAP_WALL = (150, 150, 150)

#: The dark edge round light names, for the same reason.
ROOMS_MAP_LABEL_STROKE = (30, 30, 30)


ROOMS_MAP_DOOR = (70, 200, 120)


def _wall_and_door_mm(options: Mapping[str, Any] | None) -> tuple[float, float]:
    """The wall thickness and door width the user set, in mm."""
    options = options or {}
    return (
        10.0 * float(options.get(CONF_WALL_THICKNESS_CM, DEFAULT_WALL_THICKNESS_CM)),
        10.0 * float(options.get(CONF_DOOR_WIDTH_CM, DEFAULT_DOOR_WIDTH_CM)),
    )


def _draw_polygon_walls(
    draw: Any,
    found: PolygonWalls,
    to_px: Callable[[float, float], tuple[int, int]],
    px_per_mm: float,
) -> None:
    """Walls as thick as set; a door as a thin line across its opening, a passage as the
    opening alone.
    """
    width = max(2, int(round(found.wall_mm * px_per_mm)))
    for wall in found.walls:
        draw.line([to_px(*wall.a), to_px(*wall.b)], fill=ROOMS_MAP_WALL, width=width)
    for opening in found.openings:
        if not opening.open:
            draw.line([to_px(*opening.a), to_px(*opening.b)], fill=ROOMS_MAP_DOOR, width=2)


#: Kept out of the recorder: they are written with every new picture, and cards
#: read only the current ones.
MAP_ATTRIBUTES_NOT_RECORDED: frozenset[str] = frozenset({
    "calibration_points", "rooms", "zones", "door_markers",
    "furniture_candidates", "room_last_settings", "vacuum_position",
    "rooms_read_at",
})


def _turn_px(px: int, py: int, size: int, turns: int) -> tuple[int, int]:
    """A pixel of a square picture, turned clockwise by `turns` quarters."""
    for _ in range(turns % 4):
        px, py = size - py, px
    return px, py


def _draw_label(draw: Any, at: tuple[float, float], name: str) -> None:
    """A room's name, light with a dark edge, centred on `at`."""
    draw.text(
        at, name, fill=(230, 230, 230),
        anchor="mm", font=label_font(name, LABEL_FONT),
        stroke_width=2, stroke_fill=ROOMS_MAP_LABEL_STROKE,
    )


#: Floor inside a room that nobody drove: furniture.
ROOMS_MAP_FURNITURE = (120, 104, 84)


def draw_local_layout_png(
    layout: RoomLayout,
    labels: Mapping[str, str],
    to_px: Callable[[float, float], tuple[int, int]],
    size: int,
    scale: float,
) -> bytes:
    """A 900-series' rooms, furniture, walls and doors, looking like the rooms map of a
    Smart Map robot.
    """
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), ROOMS_MAP_CANVAS)
    draw = ImageDraw.Draw(img)
    named: list[tuple[list[tuple[float, float]], str]] = []
    for idx, (key, cells) in enumerate(layout.rooms.items()):
        outlines = cells_outlines(cells)
        fill = ROOM_FILL_PALETTE[idx % len(ROOM_FILL_PALETTE)]
        for outline in outlines:
            draw.polygon([to_px(x, y) for x, y in outline], outline=(100, 149, 237), fill=fill)
        if outlines and labels.get(key):
            named.append((outlines[0], labels[key]))
    for x, y in layout.furniture:
        a = to_px(x * LAYOUT_CELL_MM, y * LAYOUT_CELL_MM)
        b = to_px((x + 1) * LAYOUT_CELL_MM, (y + 1) * LAYOUT_CELL_MM)
        draw.rectangle(
            [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])],
            fill=ROOMS_MAP_FURNITURE,
        )
    width = max(2, int(round(layout.wall_mm * scale)))
    for wall in layout.walls:
        draw.line([to_px(wall.x1, wall.y1), to_px(wall.x2, wall.y2)], fill=ROOMS_MAP_WALL, width=width)
    for door in layout.doors:
        if door.open:
            continue
        half = door.width_mm / 2
        if door.along_x:
            ends = [(door.cx - half, door.cy), (door.cx + half, door.cy)]
        else:
            ends = [(door.cx, door.cy - half), (door.cx, door.cy + half)]
        draw.line([to_px(*ends[0]), to_px(*ends[1])], fill=ROOMS_MAP_DOOR, width=2)
    for outline, name in named:
        _draw_label(draw, to_px(*label_point(outline)), name)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def draw_room_layout_png(
    polygons: Mapping[str, list[tuple[float, float]]],
    resolve_poly: Callable[[list[tuple[float, float]]], list[tuple[float, float]] | None],
    labels: Mapping[str, str],
    to_px: Callable[[float, float], tuple[int, int]],
    size: int,
    scale: float,
    wall_mm: float,
    door_mm: float,
) -> bytes:
    """Rooms, names, walls and doors as PNG: for the rooms map and the floor plans, so that
    they look alike. The caller gives the frame (`to_px`, `size`, `scale`).
    """
    from PIL import Image, ImageDraw
    img  = Image.new("RGBA", (size, size), ROOMS_MAP_CANVAS)
    draw = ImageDraw.Draw(img)

    resolved_polys: dict[str, list[tuple[float, float]]] = {}
    for idx, (rid, poly_umf) in enumerate(polygons.items()):
        resolved = resolve_poly(poly_umf)
        if not resolved:
            continue
        resolved_polys[str(rid)] = resolved
        poly_px = [to_px(x, y) for x, y in resolved]
        fill = ROOM_FILL_PALETTE[idx % len(ROOM_FILL_PALETTE)]
        draw.polygon(poly_px, outline=(100, 149, 237), fill=fill)

        # Why: docs/development/map-pictures.md#names-are-off-until-asked-for
        name = labels.get(str(rid))
        if name:
            # The middle of an L-shaped room's corners can lie outside it.
            _draw_label(draw, label_point([(float(x), float(y)) for x, y in poly_px]), name)

    # iRobot's map has no walls and doors: they come from where rooms meet.
    _draw_polygon_walls(
        draw, polygon_walls(resolved_polys, wall_mm, door_mm), to_px, scale,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_floor_plan_png(
    polygons: Mapping[str, list[tuple[float, float]]],
    labels: Mapping[str, str],
    options: Mapping[str, Any],
) -> bytes:
    """One map's floor plan in the map's own coordinates, 600 px with a margin of 50 mm.
    For both generations.
    """
    turns = quarter_turns(options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION))
    wall_mm, door_mm = _wall_and_door_mm(options)
    coords = [pt for poly in polygons.values() for pt in poly]
    margin = 50.0
    x_min = min(x for x, _ in coords) - margin
    x_max = max(x for x, _ in coords) + margin
    y_min = min(y for _, y in coords) - margin
    y_max = max(y for _, y in coords) + margin
    size = 600
    scale = size / max(x_max - x_min, y_max - y_min, 1.0)

    def to_px(x: float, y: float) -> tuple[int, int]:
        return _turn_px(
            int((x - x_min) * scale),
            int(size - (y - y_min) * scale),  # y-flip: HA map convention
            size, turns,
        )

    return draw_room_layout_png(
        polygons,
        lambda poly: poly if len(poly) >= 3 else None,
        labels, to_px, size, scale, wall_mm, door_mm,
    )
