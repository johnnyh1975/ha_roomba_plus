"""What the Classic and Prime map images share: the floor-plan drawing
and its colours, and the attributes a map keeps out of the recorder.

Split out of image.py (4.7-7) with image_prime.py; image.py imports
from both and re-exports their names."""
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
    join_polygon_walls,
    polygon_walls,
)
from .map_renderer import (
    LABEL_FONT,
    label_font,
    quarter_turns,
)

_LOGGER = logging.getLogger(__name__)


# ROOM-PALETTE (v2.9.0) — rotating per-room fill colours for _render_rooms_png().
# Muted/desaturated tones chosen to read clearly against the dark (30,30,30)
# canvas background while staying visually distinct from each other and from
# the fixed outline colour (100,149,237). 8 entries — rotates via index % 8.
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
    """Remove the floor plan images of maps the account no longer has.

    Only called with the account's map list in hand: an empty or missing
    list says nothing about which maps are gone, so it removes nothing
    (the caller does not call). Returns how many were removed.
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


#: THE ROOMS MAPS HAVE NO BACKGROUND OF THEIR OWN (4.7.0). They were
#: drawn on a fixed dark canvas, which sat as a dark square on a light
#: dashboard theme (Gabriel). Transparent, the dashboard's own background
#: shows through, so everything drawn on it has to read on light and on
#: dark: mid-grey walls, and labels with a dark outline.
ROOMS_MAP_CANVAS = (0, 0, 0, 0)

#: Walls and doors on the rooms maps (4.5.0). Mid-grey rather than the
#: near-white of the dark canvas, so an outer wall still shows on a light
#: theme.
ROOMS_MAP_WALL = (150, 150, 150)

#: The dark edge round every label, so a light label reads on a room fill,
#: on a dark theme and on a light one.
ROOMS_MAP_LABEL_STROKE = (30, 30, 30)


ROOMS_MAP_DOOR = (70, 200, 120)


def _wall_and_door_mm(options: Mapping[str, Any] | None) -> tuple[float, float]:
    """The wall thickness and door width the user set, in mm."""
    options = options or {}
    return (
        10.0 * float(options.get(CONF_WALL_THICKNESS_CM, DEFAULT_WALL_THICKNESS_CM)),
        10.0 * float(options.get(CONF_DOOR_WIDTH_CM, DEFAULT_DOOR_WIDTH_CM)),
    )


def _rounded_wall_path(
    points: list[tuple[int, int]], *, closed: bool
) -> list[tuple[float, float]]:
    """Sample tangent cubic Béziers at the joins of a wall polyline."""
    count = len(points) - int(closed)
    if count < 3:
        return list(points)

    path: list[tuple[float, float]] = [] if closed else [points[0]]
    for index in range(0 if closed else 1, count if closed else count - 1):
        prev_x, prev_y = points[index - 1 if index else count - 1]
        x, y = points[index]
        next_x, next_y = points[index + 1]
        in_x, in_y = x - prev_x, y - prev_y
        out_x, out_y = next_x - x, next_y - y
        start_x, start_y = x - in_x * 0.20, y - in_y * 0.20
        control_in_x, control_in_y = x - in_x * 0.05, y - in_y * 0.05
        control_out_x, control_out_y = x + out_x * 0.05, y + out_y * 0.05
        end_x, end_y = x + out_x * 0.20, y + out_y * 0.20
        path.append((start_x, start_y))
        for step in range(1, 12):
            t = step / 12
            u = 1 - t
            a, b, c, d = u**3, 3 * u * u * t, 3 * u * t * t, t**3
            path.append((
                a * start_x + b * control_in_x + c * control_out_x + d * end_x,
                a * start_y + b * control_in_y + c * control_out_y + d * end_y,
            ))
        path.append((end_x, end_y))
    path.append(path[0] if closed else points[-1])
    return path


def _draw_polygon_walls(
    draw: Any,
    found: PolygonWalls,
    to_px: Callable[[float, float], tuple[int, int]],
    px_per_mm: float,
    *,
    supersample: int = 1,
) -> None:
    """Walls as thick as set; a door as a thin line across its opening,
    an open passage as the opening alone."""
    width = max(2 * supersample, round(found.wall_mm * px_per_mm * supersample))
    if supersample > 1:
        for wall in join_polygon_walls(found):
            path = _rounded_wall_path(
                [to_px(x, y) for x, y in wall], closed=wall[0] == wall[-1],
            )
            draw.line(path, fill=ROOMS_MAP_WALL, width=width, joint="curve")
    else:
        for wall in found.walls:
            draw.line([to_px(*wall.a), to_px(*wall.b)], fill=ROOMS_MAP_WALL, width=width)
    for opening in found.openings:
        if not opening.open:
            draw.line(
                [to_px(*opening.a), to_px(*opening.b)],
                fill=ROOMS_MAP_DOOR, width=2 * supersample,
            )


#: Map attributes kept out of the recorder (4.5.0). Room outlines,
#: calibration points, zones, doors and furniture are rewritten with every
#: image update, which is every state write of an image entity; the
#: recorder stored them each time. Cards read the current state, not the
#: history. Small flags (`alignment_pending`, `frame`, `layout_source`,
#: `position_source`) stay.
MAP_ATTRIBUTES_NOT_RECORDED: frozenset[str] = frozenset({
    "calibration_points", "rooms", "zones", "door_markers",
    "furniture_candidates", "room_preferences",
})


def _turn_px(px: int, py: int, size: int, turns: int) -> tuple[int, int]:
    """A pixel of a square picture, turned clockwise by `turns` quarters.

    The rooms map's counterpart of GridStore.render_heatmap's turn, so a
    point and the calibration describing it turn together (4.3.3).
    """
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


#: Floor inside a room of the local layout that nothing drove: furniture.
ROOMS_MAP_FURNITURE = (120, 104, 84)


def draw_local_layout_png(
    layout: RoomLayout,
    labels: Mapping[str, str],
    to_px: Callable[[float, float], tuple[int, int]],
    size: int,
    scale: float,
) -> bytes:
    """A 900-series' own layout as the rooms map draws it (4.8, card I24).

    The rooms map's look, from the robot's areas rather than a cloud map:
    rooms filled from their cells, furniture, the layout's straight walls
    and its doors. Transparent outside the rooms, like every rooms map.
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
    """Rooms, their names, walls and doors on a dark canvas, as PNG.

    THE DRAWING OF THE ROOMS MAP, shared since 4.5.4 with the floor plan
    of each map, so the two look alike and cannot drift apart. The rooms
    map's output is unchanged: the caller still works out the frame
    (`to_px`, `size`, `scale`) and which polygons can be drawn.
    """
    from PIL import Image, ImageDraw
    img  = Image.new("RGBA", (size, size), ROOMS_MAP_CANVAS)
    draw = ImageDraw.Draw(img)

    # ROOM-PALETTE (v2.9.0) — rotating per-room fill instead of a single
    # uniform colour, so adjacent rooms are visually distinguishable even
    # without the XVMC card's own room-name overlay. Outline stays fixed
    # (matches existing card highlight colour); only fill rotates.
    # Muted tones chosen to read clearly against the dark (30,30,30) canvas.
    resolved_polys: dict[str, list[tuple[float, float]]] = {}
    for idx, (rid, poly_umf) in enumerate(polygons.items()):
        resolved = resolve_poly(poly_umf)
        if not resolved:
            continue
        resolved_polys[str(rid)] = resolved
        poly_px = [to_px(x, y) for x, y in resolved]
        fill = ROOM_FILL_PALETTE[idx % len(ROOM_FILL_PALETTE)]
        draw.polygon(poly_px, outline=(100, 149, 237), fill=fill)

        # ROOM NAME, off by default. v2.7.3 removed these because the
        # xiaomi-vacuum-map-card renders its own overlay from the
        # `rooms` attribute, and drawing both doubles them up.
        #
        # The option restores them for everyone not using that card:
        # a plain picture-entity shows an image and nothing else, so
        # for those dashboards the names have to be in the picture or
        # they do not exist. Same option as the Prime map uses --
        # this is a preference about maps, not about robot
        # generations.
        #
        # AN UNNAMED ROOM SHOWS ITS NUMBER, as on the Prime rooms map:
        # the naming notice lists zones by number, and this is where
        # you see which room a number is.
        name = labels.get(str(rid))
        if name:
            # INSIDE THE ROOM (4.8), where the mean of its corners lies
            # outside an L- or U-shaped one.
            _draw_label(draw, label_point([(float(x), float(y)) for x, y in poly_px]), name)

    # WALLS AND DOORS (4.5.0). The rooms are iRobot's; the walls
    # between them and the doors are not in its map, and come from
    # where the polygons touch (room_layout.polygon_walls).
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
    """One map's floor plan: rooms and names in the map's own frame.

    THE FRAME OF THE ROOMS MAP BEFORE ALIGNMENT: the map's own
    coordinates, a 50 mm margin, 600 px. Shared by the Classic (4.5.4)
    and the Prime (4.6.0) floor plan, so the two look alike.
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
