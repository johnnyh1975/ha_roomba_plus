"""The documentation's map pictures of an invented home.

    python scripts/docs_demo/maps.py docs/images

The simulated robot of this demo is a 980, which has no Smart Map. The
pictures of a Smart Map and of a Prime robot are drawn here instead, by the
integration's own drawing code, from a floor plan made up for the purpose:
no real home, nothing from the iRobot apps. Needs what demo.py needs, but
no running Home Assistant.
"""
from __future__ import annotations

import asyncio
import io
import math
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

Point = tuple[float, float]

#: Room: (x0, y0, x1, y1) in mm, wall centre to wall centre, y up.
ROOMS: dict[str, tuple[int, int, int, int]] = {
    "Living room": (0, 0, 6500, 4500),
    "Kitchen": (6500, 0, 11000, 3500),
    "Hallway": (6500, 3500, 11000, 5000),
    "Bedroom": (0, 4500, 4500, 8000),
    "Bathroom": (4500, 4500, 6500, 8000),
    "Office": (6500, 5000, 11000, 8000),
}
#: Doors on the wall between two rooms: (x0, y0, x1, y1).
DOORS = [
    (6500, 1200, 6500, 2100), (8000, 3500, 8900, 3500), (8000, 5000, 8900, 5000),
    (1500, 4500, 2400, 4500), (5000, 4500, 5900, 4500), (6500, 3700, 6500, 4400),
]
HALF_WALL = 75.0


def outline(room: tuple[int, int, int, int]) -> list[Point]:
    """The room as a robot's map has it: half a wall in from the middle of
    each wall, and out to the middle of the wall where a door is, so two
    rooms touch at their doors and nowhere else."""
    x0, y0, x1, y1 = room
    w = HALF_WALL
    pts: list[Point] = [(x0 + w, y0 + w)]
    for a, b, c, _d in sorted(d for d in DOORS if d[1] == d[3] == y0 and x0 <= d[0] < x1):
        pts += [(a, y0 + w), (a, b), (c, b), (c, y0 + w)]
    pts.append((x1 - w, y0 + w))
    for a, b, _c, d in sorted((d for d in DOORS if d[0] == d[2] == x1 and y0 <= d[1] < y1), key=lambda d: d[1]):
        pts += [(x1 - w, b), (a, b), (a, d), (x1 - w, d)]
    pts.append((x1 - w, y1 - w))
    for a, b, c, _d in sorted((d for d in DOORS if d[1] == d[3] == y1 and x0 <= d[0] < x1), reverse=True):
        pts += [(c, y1 - w), (c, b), (a, b), (a, y1 - w)]
    pts.append((x0 + w, y1 - w))
    for a, b, _c, d in sorted((d for d in DOORS if d[0] == d[2] == x0 and y0 <= d[1] < y1), key=lambda d: -d[1]):
        pts += [(x0 + w, d), (a, d), (a, b), (x0 + w, b)]
    return pts


POLYGONS = {str(n): outline(r) for n, r in enumerate(ROOMS.values(), 1)}
NAMES = {str(n): name for n, name in enumerate(ROOMS, 1)}


def lanes(room: str, pitch: int = 330, margin: int = 330) -> list[Point]:
    """The back-and-forth path of a clean through one room."""
    x0, y0, x1, y1 = ROOMS[room]
    out: list[Point] = []
    y = float(y0 + margin)
    right = True
    while y <= y1 - margin:
        ends = (x0 + margin, x1 - margin)
        out += [(ends[not right], y), (ends[right], y)]
        right = not right
        y += pitch
    return out


def rect(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    """A closed ring in metres, as the Prime bundle has them."""
    return [[x / 1000, y / 1000] for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]


def feature(kind: str, coordinates: Any, **properties: Any) -> dict[str, Any]:
    return {"type": "Feature", "properties": properties, "geometry": {"type": kind, "coordinates": coordinates}}


def collection(*features: dict[str, Any]) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": list(features)}


# ── the pictures ─────────────────────────────────────────────────────────────

def smart_map(rotation: int = 0, names: bool = True) -> Image.Image:
    """The rooms map of a Classic Smart Map robot."""
    from custom_components.roomba_plus.const import CONF_MAP_ROTATION  # noqa: PLC0415
    from custom_components.roomba_plus.image_common import render_floor_plan_png  # noqa: PLC0415

    png = render_floor_plan_png(POLYGONS, NAMES if names else {}, {CONF_MAP_ROTATION: str(rotation)})
    return Image.open(io.BytesIO(png)).convert("RGBA")


async def _prime(options: dict[str, Any], bundle: dict[str, Any], positions: list[tuple[float, float, float]],
                 cycle: str) -> Image.Image:
    from homeassistant.core import HomeAssistant  # noqa: PLC0415

    from custom_components.roomba_plus.image_prime import PrimeRoomsImage  # noqa: PLC0415
    from custom_components.roomba_plus.prime_room_map import PrimeFloorPlan  # noqa: PLC0415

    hass = HomeAssistant(tempfile.mkdtemp())
    entry: Any = SimpleNamespace(options=options, data={}, entry_id="demo", title="Demo", runtime_data=SimpleNamespace(
        prime_positions=positions,
        prime_status_coordinator=SimpleNamespace(data={"ro-currentstate": {"cleanMissionStatus": {"cycle": cycle}}}),
        prime_selected_map=None, roomba=None,
    ))
    entity = PrimeRoomsImage("demo", entry, hass, include_live=True)
    entity._polygons = POLYGONS  # noqa: SLF001
    entity._names = NAMES  # noqa: SLF001
    entity._floor_plan = PrimeFloorPlan(  # noqa: SLF001
        room_names=NAMES, room_polygons=POLYGONS, floor_plan=[], borders=[],
        carpet=[], furniture=[], dock=(450.0, 450.0, 0.0), p2map_id="demo",
    )
    entity._live_bundle = bundle  # noqa: SLF001
    return Image.open(io.BytesIO(entity._render_png())).convert("RGBA")  # noqa: SLF001


def prime_map() -> Image.Image:
    """A Prime robot in the middle of a run: vacuumed, mopped and both."""
    from custom_components.roomba_plus.const import CONF_MAP_ROOM_LABELS  # noqa: PLC0415

    cover, paths = [], []
    for room, modes in (("Living room", ["vacuuming"]), ("Bathroom", ["mopping"]),
                        ("Kitchen", ["vacuuming", "mopping"])):
        x0, y0, x1, y1 = ROOMS[room]
        cover.append(feature("Polygon", [rect(x0 + 160, y0 + 160, x1 - 160, y1 - 160)], operatingModes=modes))
        paths.append(feature("LineString", [[x / 1000, y / 1000] for x, y in lanes(room)], operatingModes=modes))
    drive = [[6.17, 3.96], [8.4, 3.96], [8.4, 3.17]]
    paths.append(feature("LineString", drive, operatingModes=["traveling"]))
    return asyncio.run(_prime({CONF_MAP_ROOM_LABELS: True}, {
        "coverage": collection(*cover), "trajectories": collection(*paths),
    }, [], "none"))


def zones_map() -> Image.Image:
    """The zones a map can show, each switched on."""
    from custom_components.roomba_plus.const import (  # noqa: PLC0415
        CONF_MAP_CLEAN_ZONES,
        CONF_MAP_KEEPOUT_ZONES,
        CONF_MAP_NOMOP_ZONES,
        CONF_MAP_ROOM_LABELS,
    )

    return asyncio.run(_prime(
        {CONF_MAP_CLEAN_ZONES: True, CONF_MAP_KEEPOUT_ZONES: True, CONF_MAP_NOMOP_ZONES: True, CONF_MAP_ROOM_LABELS: True},
        {
            "cleanZones": collection(feature("Polygon", [rect(7600, 500, 9800, 1300)])),
            "policyZones": collection(
                feature("Polygon", [rect(500, 5000, 1500, 6200)], type="KeepOutZone"),
                feature("Polygon", [rect(900, 1500, 3600, 2900)], type="NoMopZone"),
            ),
            "hazard": collection(feature("Point", [9.9, 6.9]), feature("Point", [5.6, 1.0])),
        }, [], "none"))


def legend(img: Image.Image, rows: list[tuple[tuple[int, int, int], str]]) -> Image.Image:
    """A legend under a map, on a panel that reads on a light and a dark page."""
    from custom_components.roomba_plus.map_renderer import _load_font  # noqa: PLC0415

    font = _load_font(17)
    box = img.getbbox() or (0, 0, *img.size)
    img = img.crop((0, max(0, box[1] - 10), img.width, min(img.height, box[3] + 10)))
    out = Image.new("RGBA", (img.width, img.height + 12 + 30 * math.ceil(len(rows) / 2)), (0, 0, 0, 0))
    out.alpha_composite(img)
    draw = ImageDraw.Draw(out)
    draw.rounded_rectangle((8, img.height, out.width - 8, out.height - 2), 8, fill=(38, 42, 48, 255))
    for n, (colour, text) in enumerate(rows):
        x, y = 24 + (n % 2) * (img.width // 2), img.height + 8 + 30 * (n // 2)
        draw.rounded_rectangle((x, y + 3, x + 26, y + 19), 4, fill=colour)
        draw.text((x + 36, y + 11), text, fill=(235, 235, 235), font=font, anchor="lm")
    return out


def rotations() -> Image.Image:
    """The same rooms map at 0, 90, 180 and 270 degrees."""
    from custom_components.roomba_plus.map_renderer import _load_font  # noqa: PLC0415

    side, gap = 250, 18
    out = Image.new("RGBA", (4 * side + 3 * gap, side + 34), (0, 0, 0, 0))
    draw = ImageDraw.Draw(out)
    for n, deg in enumerate((0, 90, 180, 270)):
        img = trimmed(smart_map(deg))
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
        x = n * (side + gap)
        out.alpha_composite(img, (x + (side - img.width) // 2, (side - img.height) // 2))
        draw.rounded_rectangle((x + side // 2 - 30, side + 4, x + side // 2 + 30, side + 32), 8, fill=(38, 42, 48, 255))
        draw.text((x + side // 2, side + 18), f"{deg}°", fill=(235, 235, 235), font=_load_font(16), anchor="mm")
    return out


def trimmed(img: Image.Image, margin: int = 6) -> Image.Image:
    x0, y0, x1, y1 = img.getbbox() or (0, 0, *img.size)
    return img.crop((max(0, x0 - margin), max(0, y0 - margin), min(img.width, x1 + margin), min(img.height, y1 + margin)))


def main(target: Path) -> None:
    from custom_components.roomba_plus import image_prime as ip  # noqa: PLC0415

    paths = ip._PRIME_TRAJECTORY_COLORS  # noqa: SLF001
    pictures = {
        "rooms-map.png": trimmed(smart_map()),
        "prime-map.png": legend(prime_map(), [
            (paths["vacuuming"], "vacuumed"), (paths["mopping"], "mopped"),
            (paths["combo"], "vacuumed and mopped"), (paths["traveling"], "driving, not cleaning"),
        ]),
        "map-zones.png": legend(zones_map(), [
            ((120, 200, 120), "clean zone"), ((220, 120, 120), "keep-out zone"),
            ((200, 160, 220), "no-mop zone"), ((240, 150, 60), "obstacle the robot met"),
        ]),
        "map-rotation.png": rotations(),
    }
    for name, img in pictures.items():
        img.save(target / name, optimize=True)
        print(name, img.size, (target / name).stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
