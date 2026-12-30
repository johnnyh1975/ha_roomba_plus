"""Draws the cleaning map of a Classic robot from its positions, as PNG.

Positions are in mm from the dock, headings in degrees counter-clockwise.
Why: docs/development/map-pictures.md
"""
from __future__ import annotations

import io
import logging
import math
import time as _time_mod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageFont

from .const import MAX_PLAUSIBLE_STEP_MM
from .room_layout import CELL_MM as LAYOUT_CELL_MM

if TYPE_CHECKING:
    from collections.abc import Callable
    from .geometry_store import GeometryStore
    from .room_layout import RoomLayout
    from .room_seg_store import RoomSegStore

_LOGGER = logging.getLogger(__name__)

# DejaVu Sans, free to pass on with its licence (fonts/LICENSE.txt).
_FONT_PATH = Path(__file__).parent / "fonts" / "DejaVuSans.ttf"


def map_mm_to_view(x_mm: float, y_mm: float) -> tuple[float, float]:
    """A stored position as a picture shows it: mirrored. Its own inverse.

    Why: docs/development/map-pictures.md#the-stored-coordinates-are-a-mirror-image
    """
    return -x_mm, y_mm


def raw_heading_to_view_deg(theta_deg: float) -> float:
    """The robot's heading in a picture drawn through `map_mm_to_view`: a quarter turn on."""
    return theta_deg + 90.0


#: The turns the user may choose, in degrees clockwise.
MAP_ROTATIONS: tuple[int, ...] = (0, 90, 180, 270)


def quarter_turns(rotation_deg: Any) -> int:
    """The option as quarters, 0 to 3; anything unknown is no turn."""
    try:
        deg = int(rotation_deg)
    except (TypeError, ValueError):
        return 0
    return MAP_ROTATIONS.index(deg) if deg in MAP_ROTATIONS else 0


def turn_view(u: float, v: float, turns: int) -> tuple[float, float]:
    """A point of a picture (y up), turned clockwise by `turns` quarters.

    Why: docs/development/map-pictures.md#a-map-has-no-north
    """
    k = turns % 4
    if k == 1:
        return v, -u
    if k == 2:
        return -u, -v
    if k == 3:
        return -v, u
    return u, v


def mm_to_view(
    x_mm: float, y_mm: float, mirror_x: bool, turns: int
) -> tuple[float, float]:
    """A stored position in the picture: mirrored where needed, then turned."""
    if mirror_x:
        x_mm, y_mm = map_mm_to_view(x_mm, y_mm)
    return turn_view(x_mm, y_mm, turns)


def view_to_mm(
    u: float, v: float, mirror_x: bool, turns: int
) -> tuple[float, float]:
    """`mm_to_view` undone."""
    x_mm, y_mm = turn_view(u, v, -turns)
    if mirror_x:
        x_mm, y_mm = map_mm_to_view(x_mm, y_mm)  # its own inverse
    return x_mm, y_mm


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """The bundled font in this size, or Pillow's own if the file is missing."""
    try:
        return ImageFont.truetype(str(_FONT_PATH), size)
    except OSError:
        _LOGGER.warning(
            "MAP-FONT: could not load bundled font at %s — falling back to "
            "PIL default bitmap font", _FONT_PATH,
        )
        return ImageFont.load_default()


# Read once, not for each picture.
LABEL_FONT      = _load_font(13)
LABEL_FONT_SMALL = _load_font(12)


# Why: docs/development/map-pictures.md#a-font-is-chosen-for-each-name

FONT_EXTENSIONS: tuple[str, ...] = (".ttf", ".otf", ".ttc")
SYSTEM_FONT_DIRS: tuple[Path, ...] = (Path("/usr/share/fonts"), Path("/usr/local/share/fonts"))
#: Parts of the file names of system fonts that hold such characters.
_SYSTEM_FONT_HINTS: tuple[str, ...] = (
    "cjk", "notosansjp", "notosanssc", "notosanstc", "notosanskr",
    "droidsansfallback", "wqy", "ipag", "ipaex", "takao", "nanum",
)
#: No font has it: it is drawn as the box for a missing character.
_NOT_A_CHARACTER = "\U0010FFFD"
_PROBE_SIZE = 16

_fallback_fonts: list[Path] = []
_fonts: dict[tuple[str, int], Any] = {}
_probe_masks: dict[tuple[str, str], bytes] = {}
_reported_missing: set[str] = set()


def find_fallback_fonts(user_dir: Path | None) -> list[Path]:
    """The user's fonts by name, then the system's. Reads the disk: run it in the
    executor.
    """
    found: list[Path] = []
    if user_dir is not None and user_dir.is_dir():
        found.extend(
            p for p in sorted(user_dir.iterdir())
            if p.is_file() and p.suffix.lower() in FONT_EXTENSIONS
        )
    system: list[Path] = []
    for root in SYSTEM_FONT_DIRS:
        if not root.is_dir():
            continue
        system.extend(
            p for p in root.rglob("*")
            if p.suffix.lower() in FONT_EXTENSIONS
            and any(hint in p.name.lower().replace("-", "").replace("_", "") for hint in _SYSTEM_FONT_HINTS)
        )
    # Sans before serif and regular before bold: a name should not look heavy.
    return found + sorted(system, key=_system_font_rank)


def _system_font_rank(path: Path) -> tuple[int, int, str]:
    name = path.name.lower()
    serif = 1 if "serif" in name or "mincho" in name or "myungjo" in name else 0
    weight = 1 if any(w in name for w in ("black", "bold", "heavy", "light", "thin", "medium")) else 0
    return serif, weight, name


def set_fallback_fonts(paths: list[Path]) -> None:
    """Use these fonts, in this order, for what DejaVu Sans lacks."""
    _fallback_fonts[:] = paths
    _fonts.clear()
    _probe_masks.clear()


def fallback_font_names() -> list[str]:
    """Their file names, for the diagnostics; no paths."""
    return [p.name for p in _fallback_fonts]


def _font(path: Path, size: int) -> Any | None:
    key = (str(path), size)
    if key not in _fonts:
        try:
            _fonts[key] = ImageFont.truetype(str(path), size)
        except OSError:
            _LOGGER.warning("MAP-FONT: could not load %s", path.name)
            _fonts[key] = None
    return _fonts[key]


def _probe(font: Any, path: Path, char: str) -> bytes:
    key = (str(path), char)
    if key not in _probe_masks:
        image = Image.new("L", (_PROBE_SIZE * 3, _PROBE_SIZE * 3))
        ImageDraw.Draw(image).text((_PROBE_SIZE, _PROBE_SIZE), char, font=font, fill=255)
        _probe_masks[key] = image.tobytes()
    return _probe_masks[key]


def _missing(path: Path, text: str) -> set[str]:
    """The characters of `text` the font at `path` draws as its box."""
    font = _font(path, _PROBE_SIZE)
    if font is None:
        return {c for c in text if not c.isspace()}
    box = _probe(font, path, _NOT_A_CHARACTER)
    return {c for c in set(text) if not c.isspace() and _probe(font, path, c) == box}


def label_font(text: str, base: Any) -> Any:
    """The font for `text` in the size of `base`: the first that has all its characters,
    else the one that misses fewest.
    """
    size = getattr(base, "size", None)
    if not text or not isinstance(size, int) or text.isascii():
        return base
    lacking = _missing(_FONT_PATH, text)
    if not lacking:
        return base
    best: tuple[int, Path] | None = None
    for path in _fallback_fonts:
        still = _missing(path, "".join(lacking))
        if not still:
            return _font(path, size) or base
        if best is None or len(still) < best[0]:
            best = (len(still), path)
    unseen = lacking - _reported_missing
    if unseen:
        _reported_missing.update(unseen)
        _LOGGER.warning(
            "MAP-FONT: no font draws %s on the map. Put a font that has "
            "them (for Japanese, Chinese or Korean e.g. Noto Sans CJK) into "
            "the folder roomba_plus/fonts in your Home Assistant "
            "configuration folder and restart Home Assistant",
            "".join(sorted(unseen)),
        )
    if best is not None and best[0] < len(lacking):
        return _font(best[1], size) or base
    return base

BG_COLOUR       = (255, 255, 255, 255)  # White background (floor)
FLOOR_BORDER    = (220, 220, 220, 255)  # Light grey — subtle canvas border
CLEANED_COLOUR  = (173, 216, 230, 255)  # Light blue — cleaned area
#: Laid over the floor plan at this opacity, so rooms and names show through. The
#: layer's colour gives CLEANED_COLOUR on white.
CLEANED_ALPHA   = 0.5
CLEANED_LAYER_COLOUR = (91, 177, 205, 255)
PATH_COLOUR     = ( 30, 100, 200, 255)  # Deep blue — travel path
DOCK_COLOUR     = ( 80, 180,  80, 255)  # Green — dock station marker
#: In no other layer: in the blue of the path the robot was hard to find.
ROBOT_COLOUR    = (190, 100, 200, 255)  # Magenta — robot position
ARROW_COLOUR    = (255, 255, 255, 255)  # White — direction arrow on robot
STUCK_COLOUR    = (220,  60,  60, 255)  # Red — stuck event marker

SUGGEST_OUTLINE  = (180, 180, 180, 180)  # Light grey — zone outline suggestion
SUGGEST_LABEL    = (160, 160, 160, 220)  # Grey — zone name text
DOOR_MARKER      = ( 24,  95, 165, 200)  # Blue — inferred door crossing marker
WALL_FILL        = ( 74,  85, 104, 255)  # Dark grey — user wall
WALL_CENTRE      = (255, 255, 255,  60)  # White tint — wall depth highlight
DOOR_FILL        = ( 24,  95, 165, 200)  # Blue dashed — user door gap line
DOOR_ARC_FILL    = ( 24,  95, 165,  35)  # Blue transparent — door swing arc
DOOR_ARC_OUTLINE = ( 24,  95, 165, 120)  # Blue — door swing arc border
OBSTACLE_FILL    = (186, 117,  23,  45)  # Amber — obstacle area fill
FLOOR_PLAN_FILL  = (238, 241, 246, 255)  # Pale grey-blue — a room of the floor plan
FLOOR_PLAN_LINE  = (170, 180, 195, 255)  # Grey — its outline
FLOOR_PLAN_TEXT  = (110, 120, 135, 255)  # Grey — its name
OBSTACLE_OUTLINE = (186, 117,  23, 190)  # Amber — obstacle border and hatch
LAYOUT_WALL      = ( 60,  66,  78, 255)  # Near black — a straight wall of the 900-series layout
LAYOUT_FURNITURE = (226, 210, 188, 255)  # Light brown — floor inside a room nothing drove: furniture
LAYOUT_DOOR      = ( 40, 150,  90, 230)  # Green — a door the robot went through

# A position is the middle of the robot. The 900-series measures 353 mm, i, s and j
# 339 mm. A Braava is not round and takes the default.
ROBOT_DIAMETER_MM_900_SERIES = 353
ROBOT_DIAMETER_MM_ISJ_SERIES = 339
ROBOT_DIAMETER_MM_DEFAULT    = 340   # generic fallback when model tier unknown

# Why: docs/development/map-pictures.md#floor-is-to-scale-markers-are-not
ARROW_LENGTH            = 16   # px direction arrow length — kept fixed (small UI element)
ROBOT_ICON_DIAMETER_MM  = 160  # current-position marker — a recognisable dot, not a footprint
DOCK_ICON_DIAMETER_MM   = 160  # dock marker — same marker convention as the robot icon
STUCK_DIAMETER_MM       = 140  # stuck-event marker — slightly smaller, visually distinct
PATH_WIDTH_MM           = 60   # real-world width of the travel-path line
DOCK_MIN_PX             = 3
ROBOT_MIN_PX            = 3
STUCK_MIN_PX            = 3
PATH_MIN_PX             = 2

WALL_WIDTH         = 6    # px user wall stroke width
WALL_CENTRE_WIDTH  = 2    # px wall centre highlight width
DOOR_MARKER_RADIUS = 5    # px inferred door crossing marker radius
OBSTACLE_HATCH_GAP = 8    # px obstacle hatching line spacing
SUGGEST_DASH       = (6, 4)  # px on/off for dashed suggestion outlines

_STATE_VERSION  = 1

# How many jumps are kept, with their place: kept, not used yet. They could show
# where a robot often loses its position.
MAX_ACCEPTED_JUMP_LOG = 500


@dataclass
class RendererConfig:
    """What the options say about the drawing."""

    size_px: int   = 600     # Canvas size (square)
    scale: float   = 10.0    # mm per pixel (600px @ 10mm/px → 6m × 6m)
    persist: bool  = True    # Keep last frame between missions
    auto_fit: bool = True    # Scale and centre map to fill canvas
    fit_margin: int = 40     # Pixel margin on each side when auto-fitting
    robot_diameter_mm: int = ROBOT_DIAMETER_MM_DEFAULT  # Real chassis diameter
    #: Positions are the stored, mirrored ones (map_mm_to_view). Off for a map in its
    #: own coordinates.
    mirror_x: bool = False
    #: Clockwise quarters, after the mirror (turn_view).
    quarter_turns: int = 0


class MapRenderer:
    """The path of a mission and its picture.

    Runs in the event loop: drawing a normal mission takes under 5 ms.
    """

    def __init__(
        self,
        config: RendererConfig,
        geometry_store: GeometryStore | None = None,
        room_seg_store: "RoomSegStore | None" = None,
    ) -> None:
        self._cfg = config
        self._geometry_store = geometry_store
        self._room_seg_store = room_seg_store
        self._points: list[tuple[int, int]] = []      # pixel coordinates
        #: The same points in mm, for measuring steps: pixels depend on the canvas.
        self._points_mm: list[tuple[float, float]] = []
        #: Indices of points that do not connect to the one before.
        #: Why: docs/development/map-pictures.md#a-jump-leaves-a-gap-in-the-line
        self._breaks: set[int] = set()
        #: When each point arrived.
        self._point_ts: list[float] = []
        self._stuck_px: list[tuple[int, int]] = []    # pixel coordinates
        self._robot_px: tuple[int, int] | None = None # current robot position
        #: Where the robot was seen docking, in mm; until then the origin counts. Kept over
        #: missions.
        self._dock_mm: tuple[float, float] | None = None
        self._theta: float = 0.0                      # current heading (degrees)
        self._last_png: bytes | None = None           # cached output (not persisted)
        # Set anew by each render().
        self._fit_scale: float = self._cfg.scale
        #: Two corners to fit to instead of the own content.
        #: Why: docs/development/map-pictures.md#two-pictures-can-share-one-zoom
        self._fit_bounds_px: list[tuple[int, int]] | None = None
        #: (name or None, outline) of each room, drawn under the path and counted for the
        #: zoom.
        self.floor_plan: list[tuple[str | None, list[tuple[float, float]]]] = []
        #: Walls, doors and furniture of a 900-series, instead of the dashed areas, while
        #: the user has drawn nothing.
        self.room_layout: RoomLayout | None = None
        #: The turn requested positions were drawn with, in radians; for the diagnostics.
        self.requested_turn_rad: float | None = None
        self._fit_cx: int = self._cfg.size_px // 2
        self._fit_cy: int = self._cfg.size_px // 2
        # (x, y, heading, time) of each jump. Not cleared with a new mission.
        self._accepted_jump_log: list[tuple[float, float, float, float]] = []


    def reset(self) -> None:
        """Forget the path, for a new mission."""
        self._points.clear()
        # These belong to the points one by one.
        self._points_mm.clear()
        self._point_ts.clear()
        self._breaks.clear()
        self._stuck_px.clear()
        self._robot_px = None
        self._theta = 0.0
        self.requested_turn_rad = None
        if not self._cfg.persist:
            self._last_png = None
        _LOGGER.debug("MapRenderer: mission reset")

    # Not used any more; see _allowed_step_mm.
    _MAX_POSE_JUMP_MM: float = 500.0
    #: The least speed taken, and the one before enough steps are known. The robot
    #: drives about 300 mm/s.
    _MAX_SPEED_MM_S: float = 350.0
    _SPEED_WINDOW: int = 40
    #: High enough for fast driving; a few jumps do not move it.
    _SPEED_PERCENTILE: float = 0.90
    #: The least time taken. Too high hides a jump, too low makes a gap that is none.
    _MIN_STEP_DT_S: float = 2.5
    _DT_WINDOW: int = 20
    #: More than this is always a jump.
    _MAX_STEP_CEILING_MM: float = MAX_PLAUSIBLE_STEP_MM


    def _allowed_step_mm(self, dt_s: float) -> float:
        """How far the robot can have driven in `dt_s`. Messages may arrive together, with no
        time between them, so at least the usual interval counts.

        Why: docs/development/map-pictures.md#what-counts-as-a-jump-is-measured-from-the-robot
        """
        return min(
            self._MAX_STEP_CEILING_MM,
            self._observed_speed_mm_s() * max(dt_s, self._typical_dt_s()),
        )

    def _observed_speed_mm_s(self) -> float:
        """A high percentile of the speed of the last steps."""
        if len(self._points_mm) < 10:
            return self._MAX_SPEED_MM_S
        pts = self._points_mm[-(self._SPEED_WINDOW + 1):]
        ts = self._point_ts[-(self._SPEED_WINDOW + 1):]
        speeds = sorted(
            math.hypot(b[0] - a[0], b[1] - a[1]) / (tb - ta)
            for a, b, ta, tb in zip(pts, pts[1:], ts, ts[1:], strict=False)
            if tb > ta
        )
        if not speeds:
            return self._MAX_SPEED_MM_S
        idx = min(len(speeds) - 1, int(len(speeds) * self._SPEED_PERCENTILE))
        # A robot standing still must not make the limit smaller.
        return max(speeds[idx], self._MAX_SPEED_MM_S)

    def _typical_dt_s(self) -> float:
        """The median time between the last messages: a long gap does not move it, as it would
        an average.
        """
        if len(self._point_ts) < 5:
            return self._MIN_STEP_DT_S
        recent = self._point_ts[-(self._DT_WINDOW + 1):]
        gaps = sorted(
            b - a for a, b in zip(recent, recent[1:], strict=False) if b > a
        )
        if not gaps:
            return self._MIN_STEP_DT_S
        median = gaps[len(gaps) // 2]
        # Messages arriving together must not make the limit smaller.
        return max(median, self._MIN_STEP_DT_S)

    def add_pose(self, x_mm: float, y_mm: float, theta_deg: float) -> bool:
        """Add a position in mm from the dock, axes already swapped. (0, 0) as the first one is
        ignored. Returns whether it was a jump: the point is kept, the line stops.
        """
        if x_mm == 0.0 and y_mm == 0.0 and not self._points:
            return False  # First point at dock — skip

        was_accepted_jump = False
        now_ts = _time_mod.time()
        if self._points_mm:
            prev_x_mm, prev_y_mm = self._points_mm[-1]
            jump_mm = math.hypot(x_mm - prev_x_mm, y_mm - prev_y_mm)
            dt_s = now_ts - self._point_ts[-1] if self._point_ts else 0.0
            allowed = self._allowed_step_mm(dt_s)
            if jump_mm > allowed:
                # Why: docs/development/map-pictures.md#a-jump-leaves-a-gap-in-the-line
                self._breaks.add(len(self._points))
                _LOGGER.debug(
                    "MapRenderer: discontinuity %.0f mm in %.1f s "
                    "(allowed %.0f mm) -- line breaks, point kept",
                    jump_mm, dt_s, allowed,
                )
                self._accepted_jump_log.append((x_mm, y_mm, theta_deg, now_ts))
                if len(self._accepted_jump_log) > MAX_ACCEPTED_JUMP_LOG:
                    self._accepted_jump_log = self._accepted_jump_log[-MAX_ACCEPTED_JUMP_LOG:]
                was_accepted_jump = True

        self._points_mm.append((x_mm, y_mm))
        self._point_ts.append(now_ts)
        px, py = self._mm_to_px(x_mm, y_mm)
        self._points.append((px, py))
        self._robot_px = (px, py)
        self._theta = theta_deg
        return was_accepted_jump

    def replace_range(
        self, start_index: int, corrected_points_mm: list[tuple[float, float]],
    ) -> None:
        """Replace the points from `start_index` by corrected ones: the last part of the path
        is known better once the robot is at its dock. An index out of range, after a new
        mission began, does nothing.
        """
        if start_index < 0 or start_index > len(self._points):
            _LOGGER.debug(
                "MapRenderer.replace_range: start_index %d out of range "
                "for %d points — ignoring (renderer state changed since "
                "the correction was computed)",
                start_index, len(self._points),
            )
            return
        new_px_points = [self._mm_to_px(x, y) for x, y in corrected_points_mm]
        self._points = self._points[:start_index] + new_px_points
        # Only the places change, not the times.
        self._points_mm = self._points_mm[:start_index] + list(corrected_points_mm)
        self._point_ts = self._point_ts[:start_index + len(new_px_points)]
        while len(self._point_ts) < len(self._points):
            self._point_ts.append(self._point_ts[-1] if self._point_ts else 0.0)
        # The corrected part has no jump in it.
        self._breaks = {i for i in self._breaks if i < start_index}
        if new_px_points:
            self._robot_px = new_px_points[-1]
        self._last_png = None  # force re-render; the cache reflects stale data

    def transform_path(
        self,
        fn: Callable[[float, float], tuple[float, float]],
        dtheta_deg: float = 0.0,
    ) -> None:
        """Move all points by `fn`, which takes and gives mm and must be a turn about the dock.
        Rounds by a pixel at most.
        """
        c = self._cfg.size_px // 2
        scale = self._cfg.scale

        def _redo(p: Any) -> tuple[int, int]:
            x_mm, y_mm = view_to_mm(
                (p[0] - c) * scale, (c - p[1]) * scale,
                self._cfg.mirror_x, self._cfg.quarter_turns,
            )
            return self._mm_to_px(*fn(x_mm, y_mm))

        self._points_mm = [fn(x, y) for x, y in self._points_mm]
        self._repixel(_redo)
        self._theta += dtheta_deg

    def reconfigure(
        self, *, size_px: int, scale: float, quarter_turns: int,
    ) -> bool:
        """Take over a new size, scale or turn, during a mission too. True when anything
        changed.
        """
        was = (
            self._cfg.mirror_x, self._cfg.quarter_turns,
            self._cfg.size_px, float(self._cfg.scale),
        )
        if (was[1] % 4, was[2], was[3]) == (quarter_turns % 4, size_px, float(scale)):
            return False
        self._cfg.size_px = size_px
        self._cfg.scale = scale
        self._cfg.quarter_turns = quarter_turns
        self._fit_scale = self._cfg.scale
        self._fit_cx = self._fit_cy = self._cfg.size_px // 2
        self._repixel(lambda p: self._px_from_canvas(p, *was))
        return True

    def _px_from_canvas(
        self, p: Any, was_mirrored: bool, was_turns: int, was_size: int, was_scale: float,
    ) -> tuple[int, int]:
        """A pixel of a canvas with other settings, on this one."""
        was_c = was_size // 2
        c = self._cfg.size_px // 2
        ratio = float(was_scale) / float(self._cfg.scale)
        x_mm, y_mm = view_to_mm(
            (p[0] - was_c) * ratio, (was_c - p[1]) * ratio, was_mirrored, was_turns,
        )
        u, v = mm_to_view(x_mm, y_mm, self._cfg.mirror_x, self._cfg.quarter_turns)
        return (int(round(c + u)), int(round(c - v)))

    def _repixel(self, from_old_px: Callable[[Any], tuple[int, int]]) -> None:
        """The pixels anew after a change: from the mm where they are known, else from the old
        pixels, which may be off by one. Robot and stuck marks follow.
        """
        old = list(self._points)
        if self._points_mm and len(self._points_mm) == len(old):
            new = [self._mm_to_px(x, y) for x, y in self._points_mm]
        else:
            new = [from_old_px(p) for p in old]
        moved: dict[tuple[int, int], tuple[int, int]] = {
            (int(p[0]), int(p[1])): q for p, q in zip(old, new)
        }

        def _follow(p: Any) -> tuple[int, int]:
            return moved.get((int(p[0]), int(p[1]))) or from_old_px(p)

        self._points = new
        self._stuck_px = [_follow(p) for p in self._stuck_px]
        if self._robot_px:
            self._robot_px = _follow(self._robot_px)
        self._last_png = None

    def remember_dock_at_last_position(self) -> bool:
        """The robot is charging, so its last position is the dock. False without one."""
        if not self._points_mm:
            return False
        x, y = self._points_mm[-1]
        self._dock_mm = (float(x), float(y))
        self._last_png = None
        return True

    def mark_stuck(self) -> None:
        """Record a stuck event at the current robot position."""
        if self._robot_px:
            self._stuck_px.append(self._robot_px)

    # A mission that has just begun must not fill the picture.
    _MIN_FIT_CONTENT_MM: float = 500.0

    # The robot takes up at most a quarter of the width, however short its way.
    _MIN_FIT_CONTENT_ROBOT_MULTIPLIER: float = 4.0

    def _compute_fit(self) -> tuple[float, float, float, float, int, int]:
        """The zoom: `(ratio, tx, ty, mm per px, dock x, dock y)`. Stored pixels times ratio,
        plus tx and ty, are those in the picture. Changes nothing itself.
        """
        size = self._cfg.size_px
        orig_cx = orig_cy = size // 2
        identity = (1.0, 0.0, 0.0, self._cfg.scale, orig_cx, orig_cy)
        if not self._cfg.auto_fit or not self._points:
            return identity

        # Why: docs/development/map-pictures.md#two-pictures-can-share-one-zoom
        if self._fit_bounds_px is not None:
            all_px = list(self._fit_bounds_px)
        else:
            all_px = list(self._points)
            all_px.extend(self._stuck_px)
            for _name, polygon in self.floor_plan:
                if len(polygon) >= 3:
                    all_px.extend(self._mm_to_px(x, y) for x, y in polygon)
        if self._robot_px:
            all_px.append(self._robot_px)
        if self._dock_mm is not None and self._fit_bounds_px is None:
            all_px.append(self._mm_to_px(*self._dock_mm))

        # Outlines lie outside the driven floor and would be cut off. In stored pixels:
        # the zoom is only being worked out here.
        if self._room_seg_store is not None and not (
            self._geometry_store is not None
            and self._geometry_store.has_user_geometry
        ):
            offset = (
                self._geometry_store.wall_offset_mm
                if self._geometry_store else 200
            )
            for room in self._room_seg_store.rooms.values():
                if room.hidden:
                    continue
                x_min, x_max, y_min, y_max = room.bbox
                all_px.append(self._mm_to_px(x_min - offset, y_max + offset))
                all_px.append(self._mm_to_px(x_max + offset, y_min - offset))

        xs = [p[0] for p in all_px]
        ys = [p[1] for p in all_px]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        min_content_mm = max(
            self._MIN_FIT_CONTENT_MM,
            self._cfg.robot_diameter_mm * self._MIN_FIT_CONTENT_ROBOT_MULTIPLIER,
        )
        min_content_px = min_content_mm / self._cfg.scale

        content_w = max(max_x - min_x, min_content_px)
        content_h = max(max_y - min_y, min_content_px)

        available = size - 2 * self._cfg.fit_margin
        if available < 10:
            return identity

        fit_ratio = available / max(content_w, content_h)

        scaled_cx = (min_x + max_x) / 2 * fit_ratio
        scaled_cy = (min_y + max_y) / 2 * fit_ratio
        tx = size / 2 - scaled_cx
        ty = size / 2 - scaled_cy

        new_scale = self._cfg.scale / fit_ratio

        fit_cx = int(orig_cx * fit_ratio + tx)
        fit_cy = int(orig_cy * fit_ratio + ty)

        return fit_ratio, tx, ty, new_scale, fit_cx, fit_cy

    def render(self) -> bytes:
        """Draw the map, or return the last picture if nothing is new."""
        if not self._points and self._last_png:
            return self._last_png

        fit_ratio, tx, ty, new_scale, fit_cx, fit_cy = self._compute_fit()
        self._fit_scale = new_scale
        self._fit_cx = fit_cx
        self._fit_cy = fit_cy

        def _fit_px(px: int, py: int) -> tuple[int, int]:
            """A stored pixel in the zoomed picture."""
            return (int(px * fit_ratio + tx), int(py * fit_ratio + ty))


        size = self._cfg.size_px
        img = Image.new("RGBA", (size, size), BG_COLOUR)
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, size - 1, size - 1], outline=FLOOR_BORDER, width=2)

        self._draw_floor_plan(draw)

        # Not drawn once the user has drawn walls.
        self._draw_inference_suggestions(draw)

        self._draw_user_geometry(draw)

        if self._points:
            # On its own layer, so that circles lying over each other do not get darker.
            cleaned = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            self._draw_cleaned_area(ImageDraw.Draw(cleaned), _fit_px)
            cleaned.putalpha(
                cleaned.getchannel("A").point(lambda a: int(a * CLEANED_ALPHA))
            )
            img.alpha_composite(cleaned)
            self._draw_path(draw, _fit_px)

        # Over the path, which would hide them.
        self._draw_floor_plan_names(draw)

        for sx, sy in self._stuck_px:
            fsx, fsy = _fit_px(sx, sy)
            stuck_r = self._mm_radius_px(STUCK_DIAMETER_MM / 2, min_px=STUCK_MIN_PX)
            self._draw_triangle(draw, fsx, fsy, stuck_r, STUCK_COLOUR)

        # The size of the robot around the dock, for comparison. On its own layer: Pillow
        # replaces what is below instead of mixing.
        dock_footprint_r = self._mm_radius_px(
            self._cfg.robot_diameter_mm / 2, min_px=DOCK_MIN_PX
        )
        # The origin is the dock only for positions the robot sends itself; requested ones
        # are in the iRobot map's coordinates.
        dock_px = _fit_px(*(
            self._mm_to_px(*self._dock_mm) if self._dock_mm is not None
            else (size // 2, size // 2)
        ))
        dcx, dcy = dock_px
        dock_overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(dock_overlay)
        overlay_draw.ellipse(
            [dcx - dock_footprint_r, dcy - dock_footprint_r,
             dcx + dock_footprint_r, dcy + dock_footprint_r],
            fill=(80, 180, 80, 90),
            outline=(30, 120, 30, 200),
            width=2,
        )
        img = Image.alpha_composite(img, dock_overlay)
        draw = ImageDraw.Draw(img)

        dock_r = self._mm_radius_px(DOCK_ICON_DIAMETER_MM / 2, min_px=DOCK_MIN_PX)
        draw.ellipse(
            [dcx - dock_r, dcy - dock_r, dcx + dock_r, dcy + dock_r],
            fill=DOCK_COLOUR,
            outline=(30, 120, 30, 255),
            width=2,
        )

        if self._robot_px:
            robot_r = self._mm_radius_px(ROBOT_ICON_DIAMETER_MM / 2, min_px=ROBOT_MIN_PX)
            rx, ry = _fit_px(*self._robot_px)
            draw.ellipse(
                [rx - robot_r, ry - robot_r,
                 rx + robot_r, ry + robot_r],
                fill=ROBOT_COLOUR,
            )
            angle_rad = math.radians(self._heading_view_deg())
            ex = rx + int(ARROW_LENGTH * math.cos(angle_rad))
            ey = ry - int(ARROW_LENGTH * math.sin(angle_rad))
            draw.line([rx, ry, ex, ey], fill=ARROW_COLOUR, width=3)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        self._last_png = buf.getvalue()
        return self._last_png


    def dump_state(self) -> dict[str, Any]:
        """What is needed to draw the path again, for the storage. Without the picture."""
        return {
            "version": _STATE_VERSION,
            "points": list(self._points),           # list[tuple[int, int]]
            "stuck_px": list(self._stuck_px),       # list[tuple[int, int]]
            "robot_px": list(self._robot_px) if self._robot_px else None,
            "dock_mm": list(self._dock_mm) if self._dock_mm is not None else None,
            "theta": self._theta,
            # How the pixels were made, so that other settings can be converted on restore.
            "mirror_x": self._cfg.mirror_x,
            "quarter_turns": self._cfg.quarter_turns,
            "size_px": self._cfg.size_px,
            "scale": self._cfg.scale,
            "accepted_jump_log": [list(j) for j in self._accepted_jump_log],
            "breaks": sorted(self._breaks),
        }

    def restore_state(self, state: dict[str, Any]) -> bool:
        """Take back a stored state. False if it does not fit: then the map starts empty."""
        try:
            version = state.get("version", 0)
            if version != _STATE_VERSION:
                _LOGGER.warning(
                    "MapRenderer: stored state version %d != current %d, skipping restore",
                    version, _STATE_VERSION,
                )
                return False

            self._points = [tuple(p) for p in state["points"]]
            self._stuck_px = [tuple(p) for p in state["stuck_px"]]
            robot_px = state.get("robot_px")
            self._robot_px = tuple(robot_px) if robot_px else None
            dock_mm = state.get("dock_mm")
            self._dock_mm = (
                (float(dock_mm[0]), float(dock_mm[1]))
                if isinstance(dock_mm, (list, tuple)) and len(dock_mm) == 2
                else None
            )
            if self._dock_mm is not None and bool(state.get("mirror_x", False)) != self._cfg.mirror_x:
                self._dock_mm = map_mm_to_view(*self._dock_mm)
            # Made with other settings: undone and done again about the middle of the picture.
            # Without a note it was made with these.
            was_mirrored = bool(state.get("mirror_x", False))
            was_turns = int(state.get("quarter_turns", 0) or 0)
            was_size = int(state.get("size_px", self._cfg.size_px) or self._cfg.size_px)
            was_scale = float(state.get("scale", self._cfg.scale) or self._cfg.scale)
            if (was_mirrored, was_turns % 4, was_size, was_scale) != (
                self._cfg.mirror_x, self._cfg.quarter_turns % 4,
                self._cfg.size_px, float(self._cfg.scale),
            ):
                def _redo(p: Any) -> tuple[int, int]:
                    return self._px_from_canvas(
                        p, was_mirrored, was_turns, was_size, was_scale,
                    )

                self._points = [_redo(p) for p in self._points]
                self._stuck_px = [_redo(p) for p in self._stuck_px]
                if self._robot_px:
                    self._robot_px = _redo(self._robot_px)
            self._theta = float(state.get("theta", 0.0))
            self._last_png = None  # will be re-rendered on demand
            # Older ones have no heading.
            self._accepted_jump_log = [
                (float(j[0]), float(j[1]), float(j[2]), float(j[3]))
                if len(j) >= 4 else
                (float(j[0]), float(j[1]), 0.0, float(j[2]))
                for j in state.get("accepted_jump_log", [])
            ]

            self._breaks = self._restored_breaks(state.get("breaks"))

            _LOGGER.debug(
                "MapRenderer: restored %d points, %d stuck events, %d breaks",
                len(self._points), len(self._stuck_px), len(self._breaks),
            )
            return True

        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("MapRenderer: restore_state failed: %s", exc)
            return False

    def _restored_breaks(self, saved: Any) -> set[int]:
        """The jumps of a stored path. One stored without them gets those longer than the
        ceiling; shorter ones cannot be told from driving.
        """
        if isinstance(saved, list):
            return {
                i for i in saved
                if isinstance(i, int) and 0 < i < len(self._points)
            }
        ceiling_px = self._MAX_STEP_CEILING_MM / max(float(self._cfg.scale), 1e-6)
        return {
            i for i in range(1, len(self._points))
            if math.dist(self._points[i - 1], self._points[i]) > ceiling_px
        }


    @property
    def accepted_jump_log(self) -> list[tuple[float, float, float, float]]:
        """(x, y, heading, time) of each jump. Not used yet."""
        return list(self._accepted_jump_log)


    @property
    def has_data(self) -> bool:
        """Whether there is a position."""
        return bool(self._points)

    @property
    def point_count(self) -> int:
        """How many positions there are."""
        return len(self._points)

    def render_keepout_zones(
        self,
        keepout_polygons_px: list[list[tuple[int, int]]],
    ) -> bytes | None:
        """Lay keep-out zones over the last picture, in red. Call after render(). Returns the
        new picture, or None without one or without zones.
        """
        if not keepout_polygons_px or self._last_png is None:
            return None
        import io as _io
        from PIL import Image as PILImage, ImageDraw
        base    = PILImage.open(_io.BytesIO(self._last_png)).convert("RGBA")
        overlay = PILImage.new("RGBA", base.size, (0, 0, 0, 0))
        draw    = ImageDraw.Draw(overlay)
        for poly in keepout_polygons_px:
            if len(poly) >= 3:
                draw.polygon(poly, fill=(255, 0, 0, 80))
        composite     = PILImage.alpha_composite(base, overlay).convert("RGB")
        buf           = _io.BytesIO()
        composite.save(buf, format="PNG")
        self._last_png = buf.getvalue()
        return self._last_png

    def render_observed_zones(
        self,
        circles_px: list[tuple[int, int, int]],
    ) -> bytes | None:
        """Lay the obstacles the robot found over the last picture, as orange circles
        `(x, y, radius)` in pixels. Otherwise as render_keepout_zones().
        """
        if not circles_px or self._last_png is None:
            return None
        import io as _io
        from PIL import Image as PILImage, ImageDraw
        base    = PILImage.open(_io.BytesIO(self._last_png)).convert("RGBA")
        overlay = PILImage.new("RGBA", base.size, (0, 0, 0, 0))
        draw    = ImageDraw.Draw(overlay)
        for cx, cy, r in circles_px:
            bbox = [cx - r, cy - r, cx + r, cy + r]
            draw.ellipse(bbox, fill=(255, 140, 0, 100))
        composite     = PILImage.alpha_composite(base, overlay).convert("RGB")
        buf           = _io.BytesIO()
        composite.save(buf, format="PNG")
        self._last_png = buf.getvalue()
        return self._last_png

    def render_room_outline(
        self,
        contour_points_mm: list[tuple[float, float]],
    ) -> bytes | None:
        """Lay the outline of the floor over the last picture, a grey dot per point, given in
        mm. Otherwise as render_keepout_zones().
        """
        if not contour_points_mm or self._last_png is None:
            return None
        import io as _io
        from PIL import Image as PILImage, ImageDraw
        base    = PILImage.open(_io.BytesIO(self._last_png)).convert("RGBA")
        overlay = PILImage.new("RGBA", base.size, (0, 0, 0, 0))
        draw    = ImageDraw.Draw(overlay)
        for (x_mm, y_mm) in contour_points_mm:
            fx, fy = self._mm_to_px_fit(x_mm, y_mm)
            if 0 <= fx < base.width and 0 <= fy < base.height:
                draw.rectangle([fx, fy, fx + 1, fy + 1], fill=(180, 180, 180, 140))
        composite     = PILImage.alpha_composite(base, overlay).convert("RGB")
        buf           = _io.BytesIO()
        composite.save(buf, format="PNG")
        self._last_png = buf.getvalue()
        return self._last_png

    @property
    def points_mm(self) -> list[tuple[float, float]]:
        """The positions in mm, as stored."""
        cx = cy = self._cfg.size_px // 2
        scale = self._cfg.scale
        return [
            view_to_mm(
                (px - cx) * scale, (cy - py) * scale,
                self._cfg.mirror_x, self._cfg.quarter_turns,
            )
            for px, py in self._points
        ]


    def diagnostic_info(self) -> dict[str, Any]:
        """For the diagnostics."""
        return {
            "size_px": self._cfg.size_px,
            "scale_mm_per_px": self._cfg.scale,
            "persist": self._cfg.persist,
            "point_count": len(self._points),
            "has_cached_image": self._last_png is not None,
            "stuck_event_count": len(self._stuck_px),
        }

    def set_floor_plan(
        self, plan: list[tuple[str | None, list[tuple[float, float]]]]
    ) -> None:
        """The rooms to draw under the path (see `floor_plan`)."""
        self.floor_plan = list(plan)

    def set_room_layout(self, layout: RoomLayout | None) -> None:
        """The 900-series layout to draw (see `room_layout`)."""
        self.room_layout = layout


    def _draw_floor_plan(self, draw: ImageDraw.ImageDraw) -> None:
        """The rooms, filled and outlined. Their names come later, over the path."""
        for _name, polygon in self.floor_plan:
            if len(polygon) < 3:
                continue
            points = [self._mm_to_px_fit(x, y) for x, y in polygon]
            draw.polygon(points, fill=FLOOR_PLAN_FILL, outline=FLOOR_PLAN_LINE, width=2)

    def _draw_floor_plan_names(self, draw: ImageDraw.ImageDraw) -> None:
        """The rooms' names, at the mean of the corners."""
        for name, polygon in self.floor_plan:
            if not name or len(polygon) < 3:
                continue
            cx = sum(x for x, _y in polygon) / len(polygon)
            cy = sum(y for _x, y in polygon) / len(polygon)
            draw.text(
                self._mm_to_px_fit(cx, cy), name,
                fill=FLOOR_PLAN_TEXT, anchor="mm", font=label_font(name, LABEL_FONT_SMALL),
            )

    def _draw_inference_suggestions(self, draw: ImageDraw.ImageDraw) -> None:
        """The areas as dashed boxes and the doors found as dots. Nothing once the user has
        drawn walls: the two would contradict each other.
        """
        if self._room_seg_store is None:
            return
        if self._geometry_store is not None and self._geometry_store.has_user_geometry:
            return  # user has confirmed layout — suggestions no longer shown
        if self.room_layout is not None:
            self._draw_room_layout(draw, self.room_layout)
            return

        offset = self._geometry_store.wall_offset_mm if self._geometry_store else 200
        for room in self._room_seg_store.rooms.values():
            if room.hidden:
                continue
            x_min, x_max, y_min, y_max = room.bbox
            x1, y1 = self._mm_to_px_fit(x_min - offset, y_max + offset)
            x2, y2 = self._mm_to_px_fit(x_max + offset, y_min - offset)
            self._draw_dashed_rect(draw, x1, y1, x2, y2, SUGGEST_OUTLINE, SUGGEST_DASH)
            # The name, or the number the naming form asks with (room_seg_store.area_number;
            # a test holds them equal, this module knows nothing of Home Assistant).
            label = room.name or room.id.removeprefix("room_")
            lx, ly = self._mm_to_px_fit(
                (x_min + x_max) / 2,
                (y_min + y_max) / 2,
            )
            draw.text((lx, ly), label, fill=SUGGEST_LABEL, anchor="mm", font=label_font(label, LABEL_FONT))

        if self._geometry_store:
            for marker in self._geometry_store.door_markers:
                if marker.mission_count < 2:
                    continue  # only show markers seen in ≥2 missions
                mx, my = self._mm_to_px_fit(marker.cx, marker.cy)
                r = DOOR_MARKER_RADIUS
                draw.ellipse(
                    [mx - r, my - r, mx + r, my + r],
                    fill=DOOR_MARKER,
                    outline=(255, 255, 255, 200),
                    width=1,
                )

    def _draw_room_layout(self, draw: ImageDraw.ImageDraw, layout: RoomLayout) -> None:
        """Furniture, straight walls and names. A door is a thin green line across its
        opening, a passage the opening alone.
        """
        cell = LAYOUT_CELL_MM
        for x, y in layout.furniture:
            x1, y1 = self._mm_to_px_fit(x * cell, (y + 1) * cell)
            x2, y2 = self._mm_to_px_fit((x + 1) * cell, y * cell)
            draw.rectangle(
                [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)],
                fill=LAYOUT_FURNITURE,
            )
        width = max(2, int(round(layout.wall_mm / max(self._fit_scale, 1e-6))))
        for wall in layout.walls:
            draw.line(
                [self._mm_to_px_fit(wall.x1, wall.y1), self._mm_to_px_fit(wall.x2, wall.y2)],
                fill=LAYOUT_WALL, width=width,
            )
        for door in layout.doors:
            if door.open:
                continue
            half = door.width_mm / 2
            if door.along_x:
                a, b = (door.cx - half, door.cy), (door.cx + half, door.cy)
            else:
                a, b = (door.cx, door.cy - half), (door.cx, door.cy + half)
            draw.line(
                [self._mm_to_px_fit(*a), self._mm_to_px_fit(*b)],
                fill=LAYOUT_DOOR, width=2,
            )
        for key, cells in layout.rooms.items():
            if not cells:
                continue
            mx = (sum(c[0] for c in cells) / len(cells) + 0.5) * cell
            my = (sum(c[1] for c in cells) / len(cells) + 0.5) * cell
            # As in room_seg_store.area_number.
            label = key.removeprefix("room_")
            draw.text(
                self._mm_to_px_fit(mx, my), label,
                fill=SUGGEST_LABEL, anchor="mm", font=label_font(label, LABEL_FONT),
            )

    def _draw_user_geometry(self, draw: ImageDraw.ImageDraw) -> None:
        """Walls, doors with their swing, and obstacles the user drew. Under the cleaned floor,
        so the path stays in front.
        """
        if self._geometry_store is None:
            return

        for wall in self._geometry_store.walls:
            x1, y1 = self._mm_to_px_fit(wall.x1, wall.y1)
            x2, y2 = self._mm_to_px_fit(wall.x2, wall.y2)
            draw.line([x1, y1, x2, y2], fill=WALL_FILL, width=WALL_WIDTH)
            draw.line([x1, y1, x2, y2], fill=WALL_CENTRE, width=WALL_CENTRE_WIDTH)
            if wall.label:
                mx, my = (x1 + x2) // 2, (y1 + y2) // 2
                draw.text((mx, my - 8), wall.label, fill=WALL_FILL, anchor="mm", font=label_font(wall.label, LABEL_FONT_SMALL))

        for door in self._geometry_store.doors:
            cx, cy = self._mm_to_px_fit(door.cx, door.cy)
            half_w_px = max(1, int(door.width_mm / 2 / self._fit_scale))
            # Stored angles are mirrored too.
            door_theta = (
                180.0 - door.theta_deg if self._cfg.mirror_x else door.theta_deg
            ) - 90.0 * self._cfg.quarter_turns
            theta_rad = math.radians(door_theta)
            dx = int(half_w_px * math.cos(theta_rad))
            dy = int(half_w_px * math.sin(theta_rad))
            self._draw_dashed_line(
                draw, cx - dx, cy + dy, cx + dx, cy - dy,
                DOOR_FILL, (6, 4), width=3,
            )
            self._draw_door_arc(
                draw, cx - dx, cy + dy, half_w_px * 2, door_theta,
                clockwise=self._cfg.mirror_x,
            )
            if door.label:
                draw.text((cx, cy - 10), door.label, fill=DOOR_FILL, anchor="mm", font=label_font(door.label, LABEL_FONT_SMALL))

        for obs in self._geometry_store.obstacles:
            x1, y1 = self._mm_to_px_fit(obs.x, obs.y + obs.h)   # top-left in image
            x2, y2 = self._mm_to_px_fit(obs.x + obs.w, obs.y)   # bottom-right in image
            size = self._cfg.size_px
            x1, x2 = sorted([max(0, min(size - 1, x1)), max(0, min(size - 1, x2))])
            y1, y2 = sorted([max(0, min(size - 1, y1)), max(0, min(size - 1, y2))])
            if x2 <= x1 or y2 <= y1:
                continue
            draw.rectangle([x1, y1, x2, y2], fill=OBSTACLE_FILL)
            self._draw_dashed_rect(draw, x1, y1, x2, y2, OBSTACLE_OUTLINE, (5, 3))
            self._draw_hatch(draw, x1, y1, x2, y2, OBSTACLE_OUTLINE)
            if obs.label:
                lx, ly = (x1 + x2) // 2, (y1 + y2) // 2
                draw.text((lx, ly), obs.label, fill=OBSTACLE_OUTLINE, anchor="mm", font=label_font(obs.label, LABEL_FONT_SMALL))


    @staticmethod
    def _draw_dashed_line(
        draw: ImageDraw.ImageDraw,
        x1: int, y1: int, x2: int, y2: int,
        colour: tuple[Any, ...],
        dash: tuple[int, int] = (6, 4),
        width: int = 1,
    ) -> None:
        """A dashed line."""
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 1:
            return
        on, off = dash
        step = on + off
        steps = max(1, int(length / step))
        for i in range(steps + 1):
            t_start = i * step / length
            t_end = min(1.0, (i * step + on) / length)
            if t_start >= 1.0:
                break
            sx = int(x1 + (x2 - x1) * t_start)
            sy = int(y1 + (y2 - y1) * t_start)
            ex = int(x1 + (x2 - x1) * t_end)
            ey = int(y1 + (y2 - y1) * t_end)
            draw.line([sx, sy, ex, ey], fill=colour, width=width)

    @classmethod
    def _draw_dashed_rect(
        cls,
        draw: ImageDraw.ImageDraw,
        x1: int, y1: int, x2: int, y2: int,
        colour: tuple[Any, ...],
        dash: tuple[int, int] = (6, 4),
    ) -> None:
        """Four dashed sides."""
        cls._draw_dashed_line(draw, x1, y1, x2, y1, colour, dash)  # top
        cls._draw_dashed_line(draw, x2, y1, x2, y2, colour, dash)  # right
        cls._draw_dashed_line(draw, x2, y2, x1, y2, colour, dash)  # bottom
        cls._draw_dashed_line(draw, x1, y2, x1, y1, colour, dash)  # left

    def _draw_door_arc(
        self,
        draw: ImageDraw.ImageDraw,
        hinge_px: int, hinge_py: int,
        radius_px: int,
        theta_deg: float,
        *,
        clockwise: bool = False,
    ) -> None:
        """The swing of a door: a quarter circle from theta_deg, counter-clockwise, or
        clockwise in a mirrored picture.
        """
        steps = max(8, radius_px // 2)
        start_rad = math.radians(theta_deg)
        end_rad = start_rad + (-math.pi / 2 if clockwise else math.pi / 2)
        pts = [(hinge_px, hinge_py)]
        for i in range(steps + 1):
            a = start_rad + (end_rad - start_rad) * i / steps
            pts.append((
                hinge_px + int(radius_px * math.cos(a)),
                hinge_py - int(radius_px * math.sin(a)),
            ))
        pts.append((hinge_px, hinge_py))
        if len(pts) >= 3:
            draw.polygon(pts, fill=DOOR_ARC_FILL, outline=DOOR_ARC_OUTLINE)

    @staticmethod
    def _draw_hatch(
        draw: ImageDraw.ImageDraw,
        x1: int, y1: int, x2: int, y2: int,
        colour: tuple[Any, ...],
    ) -> None:
        """Diagonal lines inside a rectangle."""
        w, h = x2 - x1, y2 - y1
        span = w + h
        step = OBSTACLE_HATCH_GAP
        for offset in range(0, span, step):
            sx = x1 + offset
            sy = y1
            ex = x1
            ey = y1 + offset
            if sx > x2:
                ey += sx - x2
                sx = x2
            if ey > y2:
                sx -= ey - y2
                ey = y2
            if sx >= x1 and ey <= y2 and sx <= x2 and ey >= y1:
                draw.line([sx, sy, ex, ey], fill=colour, width=1)


    def _heading_view_deg(self) -> float:
        """The heading in the picture, counter-clockwise from the right."""
        base = (
            raw_heading_to_view_deg(self._theta)
            if self._cfg.mirror_x else self._theta
        )
        return base - 90.0 * self._cfg.quarter_turns

    def _mm_to_px(self, x_mm: float, y_mm: float) -> tuple[int, int]:
        """mm to stored pixels, which do not depend on the zoom: points of different pictures
        stay comparable.
        """
        cx = cy = self._cfg.size_px // 2
        x_mm, y_mm = mm_to_view(
            x_mm, y_mm, self._cfg.mirror_x, self._cfg.quarter_turns
        )
        return (
            int(cx + x_mm / self._cfg.scale),
            int(cy - y_mm / self._cfg.scale),
        )

    def _mm_to_px_fit(self, x_mm: float, y_mm: float) -> tuple[int, int]:
        """mm to pixels of the picture being drawn. Only inside render()."""
        x_mm, y_mm = mm_to_view(
            x_mm, y_mm, self._cfg.mirror_x, self._cfg.quarter_turns
        )
        return (
            int(self._fit_cx + x_mm / self._fit_scale),
            int(self._fit_cy - y_mm / self._fit_scale),
        )

    def _mm_radius_px(self, mm: float, min_px: int = 2) -> int:
        """A size in mm in pixels of the picture, for everything that grows with the zoom:
        `mm / fit_scale`, with a minimum.
        """
        return max(min_px, int(mm / self._fit_scale))

    def _draw_cleaned_area(
        self, draw: ImageDraw.ImageDraw,
        fit_px: Callable[[int, int], tuple[int, int]],  # noqa: F821 — TYPE_CHECKING forward reference, pyflakes/ruff scope limitation
    ) -> None:
        """A circle in the size of the robot at each position."""
        r = self._mm_radius_px(self._cfg.robot_diameter_mm / 2, min_px=2)
        fitted = [fit_px(px, py) for px, py in self._points]
        # Why: docs/development/map-pictures.md#a-jump-leaves-a-gap-in-the-line
        starts = [0, *sorted(i for i in self._breaks if 0 < i < len(fitted))]
        for start, end in zip(starts, [*starts[1:], len(fitted)], strict=True):
            for px, py in self._interpolated(fitted[start:end], max_gap_px=r):
                draw.ellipse([px - r, py - r, px + r, py + r], fill=CLEANED_LAYER_COLOUR)

    def _draw_path(
        self, draw: ImageDraw.ImageDraw,
        fit_px: Callable[[int, int], tuple[int, int]],  # noqa: F821 — TYPE_CHECKING forward reference, pyflakes/ruff scope limitation
    ) -> None:
        """The line of the path."""
        if len(self._points) < 2:
            return
        size = self._cfg.size_px
        width_px = self._mm_radius_px(PATH_WIDTH_MM, min_px=PATH_MIN_PX)
        clipped = [
            (max(0, min(size - 1, px)), max(0, min(size - 1, py)))
            for px, py in (fit_px(px, py) for px, py in self._points)
        ]

        # One line per part without a jump.
        start = 0
        for end in sorted(i for i in self._breaks if 0 < i < len(clipped)):
            if end - start >= 2:
                draw.line(clipped[start:end], fill=PATH_COLOUR, width=width_px)
            start = end
        if len(clipped) - start >= 2:
            draw.line(clipped[start:], fill=PATH_COLOUR, width=width_px)

    @staticmethod
    def _interpolated(
        points: list[tuple[int, int]], max_gap_px: int
    ) -> list[tuple[int, int]]:
        """Points added where two lie further apart than max_gap_px."""
        if not points:
            return []
        result: list[tuple[int, int]] = [points[0]]
        for i in range(1, len(points)):
            p1, p2 = points[i - 1], points[i]
            dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            if dist > max_gap_px:
                steps = int(dist / max_gap_px)
                for s in range(1, steps):
                    result.append((
                        int(p1[0] + (p2[0] - p1[0]) * s / steps),
                        int(p1[1] + (p2[1] - p1[1]) * s / steps),
                    ))
            result.append(p2)
        return result

    @staticmethod
    def _draw_triangle(
        draw: ImageDraw.ImageDraw,
        cx: int, cy: int,
        r: int,
        colour: tuple[int, int, int, int],
    ) -> None:
        """Draw a downward-pointing equilateral triangle centred at (cx, cy)."""
        pts = [
            (cx, cy + r),
            (cx - int(r * 0.866), cy - r // 2),
            (cx + int(r * 0.866), cy - r // 2),
        ]
        draw.polygon(pts, fill=colour)


# Light colours that differ from each other and carry dark letters.
NAMING_AREA_PALETTE: list[tuple[int, int, int]] = [
    (166, 206, 227),  # light blue
    (178, 223, 138),  # light green
    (251, 154, 153),  # salmon
    (253, 191, 111),  # light orange
    (202, 178, 214),  # lavender
    (255, 237, 160),  # pale yellow
    (141, 211, 199),  # aqua
    (217, 217, 217),  # light grey
]
NAMING_BORDER = (90, 90, 90, 255)
NAMING_LABEL = (25, 25, 25, 255)
NAMING_LABEL_FONT = _load_font(18)


def _area_label_cell(cells: frozenset[tuple[int, int]]) -> tuple[int, int]:
    """The cell deepest inside an area, for its label: the middle of an L-shaped one can
    lie in the next room. Of equal ones the nearest to the middle.
    """
    edge = [
        c for c in cells
        if any((c[0] + dx, c[1] + dy) not in cells
               for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    ]
    depth = {c: 0 for c in edge}
    frontier = list(edge)
    while frontier:
        nxt = []
        for x, y in frontier:
            for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if n in cells and n not in depth:
                    depth[n] = depth[(x, y)] + 1
                    nxt.append(n)
        frontier = nxt
    mx = sum(c[0] for c in cells) / len(cells)
    my = sum(c[1] for c in cells) / len(cells)
    return max(
        cells,
        key=lambda c: (depth.get(c, 0), -((c[0] - mx) ** 2 + (c[1] - my) ** 2), c),
    )


def _area_colours(areas: list[frozenset[tuple[int, int]]]) -> list[int]:
    """A colour per area, never that of a neighbour it touches."""
    owner = {c: i for i, cells in enumerate(areas) for c in cells}
    colours: list[int] = []
    for i, cells in enumerate(areas):
        touching = {
            owner[n]
            for x, y in cells
            for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))
            if n in owner and owner[n] != i
        }
        taken = {colours[j] for j in touching if j < i}
        colours.append(
            next(
                (k for k in range(len(NAMING_AREA_PALETTE)) if k not in taken),
                i % len(NAMING_AREA_PALETTE),
            )
        )
    return colours


def render_area_map(
    areas: list[tuple[str, frozenset[tuple[int, int]]]],
    cell_mm: float,
    size_px: int = 600,
    quarter_turns: int = 0,
) -> bytes:
    """The areas of a 900-series in colours, with labels and the dock, for the form that asks
    for their names. Each area is its real cells: boxes would overlap. Nothing else is
    drawn. `cell_mm` is the size of a cell.
    """
    img = Image.new("RGBA", (size_px, size_px), BG_COLOUR)
    draw = ImageDraw.Draw(img)
    cell_sets = [cells for _label, cells in areas if cells]
    labelled = [(label, cells) for label, cells in areas if cells]
    if not labelled:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()

    xs = [c[0] for cells in cell_sets for c in cells]
    ys = [c[1] for cells in cell_sets for c in cells]
    # The dock stays in the picture.
    x_min, x_max = min(min(xs), 0) * cell_mm, (max(max(xs), 0) + 1) * cell_mm
    y_min, y_max = min(min(ys), 0) * cell_mm, (max(max(ys), 0) + 1) * cell_mm
    corners = [
        mm_to_view(x, y, True, quarter_turns)
        for x in (x_min, x_max) for y in (y_min, y_max)
    ]
    u_min = min(u for u, _ in corners)
    u_max = max(u for u, _ in corners)
    v_min = min(v for _, v in corners)
    v_max = max(v for _, v in corners)
    margin = 0.06 * size_px
    scale = max(u_max - u_min, v_max - v_min) / (size_px - 2 * margin)
    off_x = (size_px - (u_max - u_min) / scale) / 2
    off_y = (size_px - (v_max - v_min) / scale) / 2

    def to_px(x_mm: float, y_mm: float) -> tuple[float, float]:
        u, v = mm_to_view(x_mm, y_mm, True, quarter_turns)
        return (off_x + (u - u_min) / scale, off_y + (v_max - v) / scale)

    colours = _area_colours(cell_sets)
    owner = {c: i for i, cells in enumerate(cell_sets) for c in cells}
    for i, cells in enumerate(cell_sets):
        fill = (*NAMING_AREA_PALETTE[colours[i]], 255)
        for x, y in cells:
            ax, ay = to_px(x * cell_mm, (y + 1) * cell_mm)
            bx, by = to_px((x + 1) * cell_mm, y * cell_mm)
            draw.rectangle(
                [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)], fill=fill
            )

    width = max(1, round(size_px / 300))
    for i, cells in enumerate(cell_sets):
        for x, y in cells:
            for dx, dy, edge in (
                (1, 0, ((x + 1, y), (x + 1, y + 1))),
                (-1, 0, ((x, y), (x, y + 1))),
                (0, 1, ((x, y + 1), (x + 1, y + 1))),
                (0, -1, ((x, y), (x + 1, y))),
            ):
                if owner.get((x + dx, y + dy)) == i:
                    continue
                (ax, ay), (bx, by) = edge
                draw.line(
                    [to_px(ax * cell_mm, ay * cell_mm), to_px(bx * cell_mm, by * cell_mm)],
                    fill=NAMING_BORDER,
                    width=width,
                )

    dx_px, dy_px = to_px(0.0, 0.0)
    r = max(5, round(size_px / 70))
    draw.ellipse(
        [dx_px - r, dy_px - r, dx_px + r, dy_px + r],
        fill=DOCK_COLOUR,
        outline=(30, 120, 30, 255),
        width=2,
    )

    for label, cells in labelled:
        lx, ly = _area_label_cell(cells)
        px, py = to_px((lx + 0.5) * cell_mm, (ly + 0.5) * cell_mm)
        draw.text(
            (px, py),
            label,
            fill=NAMING_LABEL,
            anchor="mm",
            font=label_font(label, NAMING_LABEL_FONT),
            stroke_width=2,
            stroke_fill=(255, 255, 255, 255),
        )

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()
