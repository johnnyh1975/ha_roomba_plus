"""Image platform for Roomba+ — live cleaning map as ImageEntity.

ImageEntity is the correct HA platform for periodically-updated still images.
Unlike Camera, it renders inline in the frontend popup without streaming.

Key behaviour per HA ImageEntity docs:
  - async_image() returns bytes on demand (called by frontend)
  - image_last_updated must be bumped when new image data is available
  - Frontend re-fetches async_image() whenever state changes
  - access_tokens deque must be initialized and async_update_token() called
    once hass is available (in async_added_to_hass)

Mission lifecycle:
  Phase 'run'         -> MapRenderer.reset(), accumulate pose points
  Pose updates        -> MapRenderer.add_pose(), bump image_last_updated
  bbrun.nStuck rises  -> MapRenderer.mark_stuck()
  Phase 'charge' etc  -> ZoneStore.process_mission() (EPHEMERAL only)
                      -> renderer.dump_state() saved to hass.storage

Persistence:
  After every mission end the renderer state (pose points, stuck positions,
  heading) is written to hass.storage under the key
  'roomba_plus_map_{entry_id}'. On async_added_to_hass the stored state
  is restored so the last mission's map survives an HA restart.

  The cached PNG is not stored — it is re-rendered from the persisted points
  on the first async_image() call, which takes <5 ms.
"""
from __future__ import annotations

import asyncio
import collections
import datetime
import io
import functools
import logging
import math
import time as _time_mod
from datetime import datetime as dt_datetime
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .zone_naming import map_room_label, room_display_name
from .reported_state import roomba_reported_state
from .mission_flow import MissionEnded, MissionEvent, MissionFlow, MissionStarted
from .mission_queries import rooms_read_at
from .const import (
    ANY_MISSION_END_PHASES,
    CHARGING_PHASES,
    FRAME_CLOUD_MAP,
    FRAME_POSE,
    MISSION_SCOPE_ROOMS,
    SIGNAL_MAP_IMAGES_UPDATED,
    CONF_MAP_SCALE,
    CONF_MAP_SIZE_PX,
    DEFAULT_MAP_SCALE,
    DEFAULT_MAP_SIZE_PX,
    map_options_changed_signal,
    dock_recorded_signal,
    CONF_LIVE_POSITION_REQUESTS,
    CONF_MAP_ROTATION,
    DEFAULT_LIVE_POSITION_REQUESTS,
    room_slug,
    CONF_MAP_ROOM_LABELS,
    DEFAULT_MAP_ROOM_LABELS,
    DOMAIN,
    END_SIGNAL_DEBOUNCE_COUNT,
    END_SIGNAL_MIN_HOLD_SECONDS,
    GAP_THRESHOLD_MM,
    MAX_DOOR_WIDTH_MM,
    MIN_DOOR_WIDTH_MM,
    REGION_TYPE_ICONS,
    ROOM_TRANSITION_CANDIDATE_PHASES,
    reports_local_pose,
    DEFAULT_MAP_ROTATION,
)
from .mission_rules import mission_scope
from .entity import IRobotEntity
from .geometry_utils import pose_point_to_map_mm
from .cloud_coordinator import stored_maps
from .umf_aligner import umf_room_layout
from .position_room import (
    PathTurnLearner,
    PositionRoomTracker,
    auto_position_turn,
    fixed_live_path_turn,
    in_room_by_turn,
    nearest_turn_angle,
    room_at_position,
    turn_map_key,
)
from .room_layout import (
    DEFAULT_ROBOT_DIAMETER_MM,
    RoomLayout,
    cells_outlines,
    layout_from_stores,
)
from .geometry_utils import label_point
from .live_position import LivePositionStream, requested_position_mm
from .robot_on_map import vacuum_position
from .room_cleaning import region_names_across_maps
from .segment_anchoring import anchor_segment
from .trajectory_segments import split_into_segments
from .grid_store import GridStore, CELL_SIZE_MM, DECAY, VISIT_INCREMENT, epoch_day
from .map_renderer import (
    ROBOT_DIAMETER_MM_900_SERIES,
    MapRenderer,
    _load_font,
    label_font,
    map_mm_to_view,
    quarter_turns,
    render_area_map,
)
from .room_seg_store import CELL_MM as ROOM_SEG_CELL_MM, area_number
from .mission_map import (
    MissionMapMismatch,
    MissionMapUnavailable,
    async_fetch_mission_map,
    render_mission_map_png,
)
from .models import ConnectionType, MapCapability, RoombaConfigEntry
from .robot_log import robot_logger
from .image_common import (
    MAP_ATTRIBUTES_NOT_RECORDED,
    ROOMS_MAP_CANVAS,
    ROOMS_MAP_LABEL_STROKE,
    _MAP_STORAGE_VERSION,
    _turn_px,
    _wall_and_door_mm,
    async_remove_deleted_floor_plans,
    draw_local_layout_png,
    draw_room_layout_png,
    render_floor_plan_png,
)
from .image_prime import (
    PrimeMapImage,
    PrimeRoomsImage,
    _async_prime_floor_plans,
)

_LOGGER = logging.getLogger(__name__)


PARALLEL_UPDATES = 0









#: The rooms map's `layout_source` (4.8, card I24).
LAYOUT_SOURCE_CLOUD = "cloud"
LAYOUT_SOURCE_LOCAL = "local"


def _local_room_name(key: str, area_ids: list[str]) -> str:
    """A room of the local layout by its name, or by its area's number
    while it has none, as the naming form and the cleaning path show it."""
    return area_number(key) if key in area_ids else key


def _local_room_layout(holder: Any, config_entry: Any, robot_mm: float) -> RoomLayout | None:
    """A 900-series' layout from its areas, rebuilt only on a change.

    Shared by the cleaning path and the rooms map (4.8), which keep a
    cache each on `holder`. None where there are no areas, or where the
    robot's travel does not run along two axes
    (room_layout.MIN_AXIS_SHARE).
    """
    data = getattr(config_entry, "runtime_data", None) if config_entry is not None else None
    seg = getattr(data, "room_seg_store", None)
    if seg is None or not isinstance(getattr(seg, "revision", None), int):
        return None
    wall_mm, door_mm = _wall_and_door_mm(getattr(config_entry, "options", None))
    trajectories = getattr(data, "trajectory_store", None)
    missions = (
        trajectories.missions
        if trajectories is not None and isinstance(getattr(trajectories, "missions", None), list)
        else []
    )
    key = (
        id(seg), seg.revision, wall_mm, door_mm, robot_mm,
        tuple(str(m.get("mission_key", "")) for m in missions),
    )
    cached = getattr(holder, "_room_layout_cache", None)
    if cached is not None and cached[0] == key:
        layout: RoomLayout | None = cached[1]
        return layout
    layout = layout_from_stores(
        seg, trajectories, wall_mm=wall_mm, door_mm=door_mm, robot_mm=robot_mm,
    )
    holder._room_layout_cache = (key, layout)
    return layout


# CLEANING_PHASES and MISSION_END_PHASES moved to const.py (v2.3.0 Step 1)


# v2.8.2 — mission-in-progress checkpoint. Separate storage key/version from
# _MAP_STORAGE_VERSION (the renderer's "last completed mission" snapshot)
# because this one represents a possibly-incomplete, still-in-flight mission
# and has a different lifecycle: written on every stuck event, consumed
# (resumed or salvaged) exactly once on the first MQTT message after
# startup, and deleted once a mission reaches a normal end. See
# RoombaMapImage._consume_pending_checkpoint() / _salvage_orphaned_checkpoint().
_MISSION_CHECKPOINT_STORAGE_VERSION = 1


def _mission_checkpoint_storage_key(entry_id: str) -> str:
    return f"roomba_plus_map_checkpoint_{entry_id}"


# Fired by RoombaMapImage._refresh_terminal_mission_images() at every
# terminal mission, including pose-less ones GridStore never sees — the
# only way RoombaRoomsImage (new_state_filter always False) ever learns a
# mission ended.
_SIGNAL_COVERAGE_UPDATED = SIGNAL_MAP_IMAGES_UPDATED


async def _async_send_coverage_signal(hass: HomeAssistant, entry_id: str) -> None:
    """Fire the coverage-updated dispatcher signal on the HA event loop."""
    async_dispatcher_send(hass, _SIGNAL_COVERAGE_UPDATED.format(entry_id))





#: Where the cleaning map's path came from: the robot's own `pose` in its
#: shadow, or positions requested from a robot that publishes none (4.3).
#: Saved with the path, because the two are not known to share a frame
#: with the room data, and what is drawn over the path depends on it.
POSITION_SOURCE_POSE = "pose"
POSITION_SOURCE_REQUEST = "request"


def _map_storage_key(entry_id: str) -> str:
    return f"roomba_plus_map_{entry_id}"




async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up map image entities — only if robot reports pose data."""
    data = config_entry.runtime_data

    # NEW (V4/Prime): entirely separate path -- CLOUD_ONLY entries have no
    # roombapy Roomba object, no MapCapability tier, and their live map
    # comes from a completely different source (watch_live_map()'s
    # MapUpdateMessage, downloaded + decoded via decode_rawmap_to_png()),
    # not local MQTT pose data. Deliberately its own class rather than
    # threading CLOUD_ONLY branches through the Classic-oriented
    # RoombaMapImage below, which is built around pose points, mission
    # tracking, and dock-anchor correction that don't apply here at all.
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_robot is not None:
            # TWO ENTITIES, not one replacing the other.
            # Keep rooms_map as image/png for Home Assistant notifications;
            # cleaning_map is the additive SVG view for sharp zooming.
            #
            # PrimeMapImage shows iRobot's own rendered PNG -- where the
            # robot ACTUALLY CLEANED. PrimeRoomsImage shows the floor
            # plan with room outlines and, via attributes, room names.
            # Different information, and Classic carries three map
            # entities for the same reason.
            #
            # Replacing the PNG would also lose it before the trajectory
            # half exists: the live-map stream carries position samples
            # too, but nobody has yet counted how many arrive, and the
            # Classic renderer rejects poses more than 500 mm apart.
            async_add_entities([
                PrimeMapImage(
                    prime_robot=data.prime_robot,
                    blid=data.blid,
                    config_entry=config_entry,
                ),
                PrimeRoomsImage(
                    blid=data.blid, config_entry=config_entry, hass=hass
                ),
                PrimeRoomsImage(
                    blid=data.blid,
                    config_entry=config_entry,
                    hass=hass,
                    include_live=True,
                ),
                # THE FLOOR PLAN OF EACH STORED MAP (4.6.0), as Classic
                # has since 4.5.4. Disabled until the user enables one.
                *await _async_prime_floor_plans(hass, config_entry),
            ])
        return

    if data.map_capability == MapCapability.NONE:
        _LOGGER.debug("Roomba+ image: skipped — no pose capability")
        return

    cleaning_path = RoombaMapImage(
        roomba=data.roomba,
        blid=data.blid,
        renderer=data.renderer,
        map_capability=data.map_capability,
        config_entry=config_entry,
    )
    entities: list[Any] = []
    if _is_disabled(hass, cleaning_path.unique_id):
        # The coverage map, the rooms map and the area naming learn from
        # its missions; see async_learn_without_entity.
        config_entry.async_on_unload(
            await cleaning_path.async_learn_without_entity(hass)
        )
    else:
        entities.append(cleaning_path)

    # F9 — coverage heatmap entity (all pose-capable robots with GridStore)
    if data.grid_store is not None:
        entities.append(
            RoombaCoverageImage(
                roomba=data.roomba,
                blid=data.blid,
                grid_store=data.grid_store,
                config_entry=config_entry,
            )
        )

    # v2.3.2 — room layout entity for xiaomi-vacuum-map-card.
    # Extended from SMART-only to include EPHEMERAL when UmfAligner is present:
    # 900-series robots (e.g. 980) have cloud UMF geometry and a functioning
    # aligner but were excluded by the SMART gate despite having all required data.
    # AND A 900-SERIES THAT LEARNS ITS ROOMS ITSELF (4.8, card I24): the
    # areas give it a layout without any cloud map.
    if data.map_capability == MapCapability.SMART or (
        data.map_capability == MapCapability.EPHEMERAL
        and (data.umf_aligner is not None or data.room_seg_store is not None)
    ):
        entities.append(
            RoombaRoomsImage(
                roomba=data.roomba,
                blid=data.blid,
                config_entry=config_entry,
            )
        )

    # THE FLOOR PLAN OF EACH STORED MAP (4.5.4, @molnarpeterhu). Disabled
    # until the user enables one: nothing new on a dashboard, and no
    # cloud call for a picture nobody shows.
    cloud = data.cloud_coordinator if data.has_cloud else None
    cloud_data = getattr(cloud, "data", None) if cloud is not None else None
    if data.map_capability == MapCapability.SMART and isinstance(cloud_data, dict):
        maps = stored_maps(cloud_data)
        entities.extend(
            RoombaFloorPlanImage(
                data.roomba, data.blid, config_entry,
                pmap_id=pmap_id, map_name=map_name,
            )
            for pmap_id, map_name in maps
        )
        async_remove_deleted_floor_plans(
            hass, config_entry, data.blid, {pmap_id for pmap_id, _ in maps}
        )

    async_add_entities(entities)




def _check_dock_drift(final_position_mm: tuple[float, float]) -> tuple[float, float]:
    """Detect coordinate drift by comparing final position to dock origin.

    The Roomba always returns to the dock (0,0) after a successful mission.
    If final_position_mm significantly differs from origin, this is drift.
    Returns a (dx, dy) correction offset; (0,0) if within threshold.

    ROOM-SEG Stage 6 — relocated from ZoneStore.check_dock_drift() (deleted
    along with the rest of ZoneStore). Always was a pure function of its
    one argument with no dependency on ZoneStore's own state; only ever
    called from this module, so it lives here now rather than anywhere
    that needs a ZoneStore instance just to reach it.
    """
    dx, dy = final_position_mm
    threshold = 300.0  # mm — 30 cm drift is detectable
    if abs(dx) > threshold or abs(dy) > threshold:
        _LOGGER.debug(
            "Map: dock drift detected — final pos (%.0f, %.0f), threshold %.0f mm",
            dx, dy, threshold,
        )
        return (-dx, -dy)
    return (0.0, 0.0)


def _is_disabled(hass: HomeAssistant, unique_id: str | None) -> bool:
    """Whether the user disabled this robot's image entity of that id."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("image", DOMAIN, unique_id or "")
    entry = registry.async_get(entity_id) if entity_id else None
    return bool(entry and entry.disabled)


def _compute_dock_correction(
    measured_final_pos: tuple[float, float],
    measured_final_theta: float,
    dock_theta_baseline: float | None,
) -> tuple[float, float, float]:
    """v3.2.1 DOCK-ANCHOR — compute the (dx, dy, rotation_rad) correction
    that maps measured_final_pos/theta onto the known-true dock state
    (position always (0,0); heading dock_theta_baseline if available).

    Automatic v1→v2 upgrade, no manual switch: dock_theta_baseline is
    None until RobotProfileStore.dock_theta_baseline_ready — until then
    this returns rotation_rad=0.0 (pure translation, same as the
    existing _check_dock_drift, just restructured to also carry a
    rotation component once available). See Dock_Anchor_Korrektur_Plan.md
    for why rotation cannot safely start from an unvalidated first
    theta observation.
    """
    dx, dy = -measured_final_pos[0], -measured_final_pos[1]
    if dock_theta_baseline is None:
        return (dx, dy, 0.0)
    rotation_rad = math.radians(dock_theta_baseline - measured_final_theta)
    # Rotation is applied to segment points *before* translation elsewhere
    # (see _apply_dock_correction) — the translation component here must
    # be computed against the ALREADY-ROTATED final position, not the raw
    # measured one, or the two corrections would fight each other.
    cos_r, sin_r = math.cos(rotation_rad), math.sin(rotation_rad)
    mx, my = measured_final_pos
    rotated_x = mx * cos_r - my * sin_r
    rotated_y = mx * sin_r + my * cos_r
    return (-rotated_x, -rotated_y, rotation_rad)








def _driven_door_ids(room_seg_store: Any) -> set[str]:
    """Ids of the doors a path went through (4.5.0); none from a store
    without them."""
    doors = getattr(room_seg_store, "driven_doors", None)
    if not isinstance(doors, list):
        return set()
    return {str(getattr(d, "id", "")) for d in doors}


def _missions_learned(grid_store: Any) -> int | None:
    """GridStore.missions_learned, None from a stand-in without it."""
    value = getattr(grid_store, "missions_learned", None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _carried_back(dx: float, dy: float, picked_up: bool) -> bool:
    """Whether a dock correction is too large to be drift (4.5.0).

    A counted pickup has its own handling (_interpolate_and_correct_segment).
    Anything else beyond MAX_DOCK_CORRECTION_MM is a robot moved by hand
    without the robot counting it.
    """
    return not picked_up and math.hypot(dx, dy) > MAX_DOCK_CORRECTION_MM


def _apply_dock_correction(
    point: tuple[float, float], dx: float, dy: float, rotation_rad: float,
) -> tuple[float, float]:
    """Apply one (dx, dy, rotation_rad) correction to a single point —
    rotate around the origin first, then translate. Order matters: see
    _compute_dock_correction's docstring."""
    x, y = point
    if rotation_rad:
        cos_r, sin_r = math.cos(rotation_rad), math.sin(rotation_rad)
        x, y = x * cos_r - y * sin_r, x * sin_r + y * cos_r
    return (x + dx, y + dy)




def _mission_start_on_dock(phase_before: str) -> bool | None:
    """Whether a mission began on the dock, from the phase before it.

    THE ROBOT SAYS IT, nothing needs learning. Charging means it sat on
    the dock; any other phase it was seen in (stopped, stuck, sent home
    halfway) means it started where it stood. Nothing seen before the
    start -- Home Assistant started mid-mission -- is unknown, None.

    iRobot's own mission record agrees where it exists: `dockedAtStart`
    was 0 for exactly the one mission of a tester's four that started off
    the dock, and 1 for the rest.
    """
    if not phase_before:
        return None
    return phase_before in CHARGING_PHASES


def _checkpoint_ranges(checkpoint: Mapping[str, Any]) -> list[list[int]]:
    """The unverified ranges a checkpoint carries (4.5.0); none from one
    saved before it did."""
    raw = checkpoint.get("unverified_ranges")
    if not isinstance(raw, list):
        return []
    return [
        [int(r[0]), int(r[1])]
        for r in raw
        if isinstance(r, (list, tuple)) and len(r) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) for v in r)
    ]


def _checkpoint_on_dock(checkpoint: Mapping[str, Any]) -> bool | None:
    """The start flag a mission checkpoint carries; None from one saved
    before it did."""
    value = checkpoint.get("started_on_dock")
    return value if isinstance(value, bool) else None


#: The largest dock correction taken for drift (4.5.0). Odometry and
#: vSLAM drift on the maintainer's 980 measured 0.2 and 0.5 m; the one
#: correction of 6.2 m was taken for a robot carried back to its dock
#: after it got stuck, with no pickup counted. It may as well have been
#: the gap DOCK_POSE_WAIT_SECONDS closes: no positions on the way home. Spread over the path as drift, it bent the whole stretch
#: after the stuck and the areas cut from it.
MAX_DOCK_CORRECTION_MM = 1500.0

#: How long a confirmed dock contact waits for the robot's first position
#: AT the dock (4.5.0). The maintainer's 980 publishes no position on
#: its way home: on 22 October its last positions before two mid-mission
#: recharges lay 3.0 and 7.6 m from the dock, the contact was confirmed
#: before the next one arrived, and both stretches were taken as carried
#: (5383 of 6292 points). The positions it reported once docked were 0.17
#: and 0.10 m from the dock -- the real drift. Without such a position in
#: this time there is no measurement, and the stretch stays as measured.
DOCK_POSE_WAIT_SECONDS = 300.0
#: How long after the map closed a mission a cleaning phase under that
#: mission's own start time counts as the robot repeating its last state
#: rather than a new mission (4.5.2). The window the mission records use
#: for the same replay (callbacks._mission_already_terminal).
MISSION_REPLAY_WINDOW_SECONDS = 120.0
#: A last position this close to the dock already measures the contact:
#: a robot that reports its way home needs no wait.
DOCK_POSE_NEAR_MM = 500.0

#: One stretch of a mission the grid learns from: points[start:end],
#: shifted by (dx, dy) mm where anchoring placed it.
LearnedRun = tuple[int, int, float, float]


def _anchored_mission_points(
    points: list[tuple[float, float]],
    breaks: set[int],
    grid_store: Any,
) -> list[tuple[float, float]]:
    """The points of _anchored_runs(), joined."""
    return [
        (x + dx, y + dy)
        for start, end, dx, dy in _anchored_runs(points, breaks, grid_store)
        for x, y in points[start:end]
    ]


def _anchored_runs(
    points: list[tuple[float, float]],
    breaks: set[int],
    grid_store: Any,
) -> list[LearnedRun]:
    """Mission points with pre-break segments placed against known coverage.

    THE LAST SEGMENT IS ALREADY RIGHT. It ends at the dock and the
    dock-anchor correction verified it, so it is both kept as-is and
    used as part of the reference an earlier segment is matched against.

    A REFUSED SEGMENT IS DROPPED, and that is the deliberate half of
    this. Its coverage is real but its position is not established;
    stamping it anyway is what the accumulated grid has been doing all
    along, invisibly, and is how a grid smears. Losing one segment's
    cells costs a little coverage that the next mission re-drives.
    Writing it at the wrong offset costs data no later mission repairs.

    The live view is unaffected either way -- it draws from the
    renderer, where an unanchored segment still shows with its line
    broken, which is the honest picture of "here, position uncertain".
    """
    segments = split_into_segments(points, breaks)
    if len(segments) < 2:
        return [(0, len(points), 0.0, 0.0)] if points else []

    known: set[tuple[int, int]] = set(getattr(grid_store, "cells", {}) or {})
    # The final segment is dock-verified, so it joins the reference
    # before anything is matched against it -- an earlier segment
    # adjoining it can then anchor even on a grid that is still sparse.
    known |= _cells_of_points(segments[-1].points)

    out: list[LearnedRun] = []
    for seg in segments[:-1]:
        placement = anchor_segment(seg.points, known)
        if placement is None:
            _LOGGER.debug(
                "GridStore: dropping unanchored segment of %d points "
                "(%.1f m travelled) — position not established",
                seg.length, seg.path_mm / 1000,
            )
            continue
        moved = [
            (x + placement.dx_mm, y + placement.dy_mm) for x, y in seg.points
        ]
        _LOGGER.info(
            "GridStore: anchored a %d-point segment at (%.0f, %.0f) mm, "
            "%d cells overlap, margin %.2f",
            seg.length, placement.dx_mm, placement.dy_mm,
            placement.overlap_cells, placement.margin,
        )
        out.append((seg.start, seg.end, placement.dx_mm, placement.dy_mm))
        known |= _cells_of_points(moved)

    last = segments[-1]
    out.append((last.start, last.end, 0.0, 0.0))
    return out


def _mission_was_whole_home(data: Any) -> bool:
    """False for a mission sent to rooms or zones (4.5.4): read at its
    end from the robot's state, the way the mission record reads it at
    its start (mission_rules.mission_scope)."""
    reported = data.roomba_reported_state() if hasattr(data, "roomba_reported_state") else {}
    reported = reported if isinstance(reported, dict) else {}
    return mission_scope(
        getattr(data, "map_capability", None) == MapCapability.SMART,
        reported.get("cleanMissionStatus"),
        reported.get("lastCommand"),
        getattr(data, "mission_command", None),
    ) != MISSION_SCOPE_ROOMS


def _without_ranges(
    runs: list[LearnedRun], excluded: list[list[int]] | list[tuple[int, int]]
) -> list[LearnedRun]:
    """`runs` with the index ranges [start, end) of `excluded` cut out."""
    out = list(runs)
    for ex_start, ex_end in excluded:
        cut: list[LearnedRun] = []
        for start, end, dx, dy in out:
            if ex_end <= start or ex_start >= end:
                cut.append((start, end, dx, dy))
                continue
            if start < ex_start:
                cut.append((start, ex_start, dx, dy))
            if ex_end < end:
                cut.append((ex_end, end, dx, dy))
        out = cut
    return out


def _run_points(
    points: list[tuple[float, float]], runs: list[LearnedRun]
) -> tuple[list[tuple[float, float]], set[int]]:
    """The runs' points joined, and the indices where one run starts:
    the grid does not join two runs with a line."""
    joined: list[tuple[float, float]] = []
    starts: set[int] = set()
    for start, end, dx, dy in runs:
        if joined:
            starts.add(len(joined))
        joined.extend((x + dx, y + dy) for x, y in points[start:end])
    return joined, starts


def _cells_of_points(
    points: list[tuple[float, float]],
) -> set[tuple[int, int]]:
    return {
        (int(x // CELL_SIZE_MM), int(y // CELL_SIZE_MM)) for x, y in points
    }


def _interpolate_and_correct_segment(
    points: list[tuple[float, float]],
    dx: float, dy: float, rotation_rad: float,
    picked_up: bool = False,
    breaks: set[int] | None = None,
) -> list[tuple[float, float]]:
    """v3.2.1 DOCK-ANCHOR (4c) — distribute a dock-verified correction
    proportionally across a buffered segment instead of applying it
    uniformly or only to the last point.

    Rationale: drift accumulated since a stuck event is assumed to grow
    gradually (odometry/vSLAM error compounding over time), not appear
    in one jump right before the dock — so weight 0 at the FIRST
    buffered point (still anchored to the last trusted pre-stuck
    position) growing linearly to weight 1 (the full measured
    correction) at the LAST buffered point (right before dock contact).

    Internal accepted jumps within the segment (see MapRenderer.add_pose
    return value) are intentionally NOT treated as separate interpolation
    breakpoints in this first version — see Dock_Anchor_Korrektur_Plan.md
    4c: confidence-weighting for jump-adjacent sub-segments was
    deliberately deferred pending real field validation, not implemented
    speculatively ahead of evidence that simple linear interpolation
    isn't good enough.
    """
    n = len(points)
    if n == 0:
        return []
    if n == 1:
        return [_apply_dock_correction(points[0], dx, dy, rotation_rad)]
    out = []
    # A PICKUP IS NOT DRIFT, and spreading it like drift damages points
    # that were right.
    #
    # The ramp above assumes error compounds gradually -- true for
    # odometry and vSLAM error, false for a robot that was carried. Set
    # a robot down two metres away and EVERY pose afterwards is off by
    # the same two metres; the first one as much as the last. A linear
    # ramp then under-corrects the start of the segment and drags points
    # near the beginning, which were still accurate, away from where the
    # robot actually was.
    #
    # `bbrun.nPicks` says which case this is. It is already read, stored
    # per mission and documented in callbacks.py as "the robot was
    # physically picked up during this mission" -- the map simply never
    # asked. The code comment here used to defer this "pending real
    # field validation that simple linear interpolation isn't enough";
    # that validation is the whole reason this branch exists.
    if picked_up:
        # ONE OFFSET PER SEGMENT, and a mission can have several.
        #
        # An earlier version shifted the whole buffered stretch by a
        # single amount, which is right for one lift and wrong for two:
        # the second stretch has its own independent offset, and one
        # shift is as wrong for it as the ramp was for the first.
        #
        # What the dock actually verifies is the position of the LAST
        # segment, the one that ends at the dock. Everything before a
        # break is unverified by this measurement, so applying the
        # correction there would be spreading evidence across data it
        # does not cover. Earlier segments keep their positions and are
        # left for anchoring that has its own evidence.
        if breaks:
            last_break = max(i for i in breaks if 0 < i < len(points))
            return [
                *points[:last_break],
                *(
                    _apply_dock_correction(p, dx, dy, rotation_rad)
                    for p in points[last_break:]
                ),
            ]
        return [
            _apply_dock_correction(p, dx, dy, rotation_rad) for p in points
        ]

    for i, p in enumerate(points):
        weight = i / (n - 1)
        out.append(_apply_dock_correction(p, dx * weight, dy * weight, rotation_rad * weight))
    return out






class RoombaMapImage(IRobotEntity, ImageEntity):
    """Live cleaning map as an ImageEntity.

    The image updates on every MQTT pose message. image_last_updated is
    bumped after each new pose point so the frontend re-fetches the PNG.

    access_tokens is initialized manually here because ImageEntity.__init__
    requires hass which is not yet available at entity creation time.
    async_update_token() is called in async_added_to_hass once hass is set.

    Map state (pose points, stuck markers, heading) is persisted to
    hass.storage after each mission end and restored after HA restarts.
    """

    _unrecorded_attributes = MAP_ATTRIBUTES_NOT_RECORDED

    _attr_translation_key = "map"
    _attr_entity_category = None
    _attr_content_type = "image/png"
    #: Class-level default as well as set in __init__: tests build this
    #: entity with __new__, and a shadow path predates the attribute.
    _position_source: str | None = None
    #: Set when the learning runs without the entity.
    _without_entity = False

    def __init__(
        self,
        roomba: Any,
        blid: str,
        renderer: MapRenderer | None,
        map_capability: MapCapability,
        config_entry: RoombaConfigEntry,
    ) -> None:
        IRobotEntity.__init__(self, roomba, blid)

        # Manually initialize ImageEntity internals that require hass.
        # async_update_token() is called in async_added_to_hass.
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)

        self._renderer = renderer
        self._map_capability = map_capability
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_map"

        # Rendered cloud-coverage fallback, and the mission id it was
        # rendered from. Only populated for pose-less robots — see
        # _async_cloud_coverage_png().
        self._cloud_coverage_png: bytes | None = None
        self._cloud_coverage_png_for: str | None = None
        #: POSITION_SOURCE_POSE or _REQUEST once a path exists, else None.
        self._position_source: str | None = None
        #: The turn requested positions get, and the turn the path drawn
        #: from them HAS (4.4.1): set at the mission's first position,
        #: changed with the path when the setting changes
        #: (_sync_live_turn). None until then, and for a path restored
        #: from before 4.4.1, whose turn was not kept.
        self._live_position_turn_rad: float | None = None
        #: What "auto" read for this mission, at its first position: a map
        #: turned in the app during the mission reaches the robot at its
        #: next one, so switching back to auto returns to this, not to
        #: whatever the header says by then.
        self._live_turn_auto_rad: float | None = None

        # Mission tracking
        self._last_phase: str = ""
        #: Whether the robot is on its way to the dock (Jamd-pt).
        self._driving_home: bool = False
        #: Whether this mission began on the dock: True, False, or None
        #: when not known (the phase before it was not seen). See
        #: _mission_start_on_dock().
        self._mission_started_on_dock: bool | None = None
        self._last_stuck_count: int = 0
        #: Lifetime `bbrun.nPicks` at mission start, and whether it has
        #: risen since. The DELTA is what matters -- the lifetime counter
        #: is non-zero on any robot that has ever been moved, so reading
        #: it directly would mark every mission as a pickup. Same
        #: reasoning callbacks.py already applies to nStuck.
        self._npicks_at_start: int | None = None
        self._picked_up_this_mission: bool = False
        #: [start, end) ranges of _mission_points whose position no dock
        #: contact could verify -- a robot carried back (4.5.0,
        #: MAX_DOCK_CORRECTION_MM). Kept for the live picture and the
        #: trajectory, left out of what Roomba+ learns from.
        self._unverified_ranges: list[list[int]] = []
        self._mission_points: list[tuple[float, float]] = []
        # v3.2.1 — parallel theta list, same index alignment as
        # self._mission_points (mission_thetas[i] is the heading for
        # mission_points[i]). Kept SEPARATE rather than widening
        # _mission_points itself to (x,y,theta): that list is consumed
        # in many places as strict (x,y) pairs (GridStore.
        # update_from_mission, _check_dock_drift's final-position check,
        # etc.) — changing its shape would ripple through all of them.
        # Additive, no behaviour change: existing consumers are
        # untouched, new consumers (MissionTrajectoryStore, future
        # Dock-Anchor-Korrektur rotation math) read this list alongside.
        self._mission_thetas: list[float] = []
        self._stuck_mission_points: list[tuple[float, float]] = []
        # v3.2.1 DOCK-ANCHOR — replaces the old binary
        # _room_data_frozen_after_stuck with a proper buffer + state flag.
        # Field-confirmed rationale: a stuck event is exactly the moment a
        # human is most likely to have physically lifted and repositioned
        # the robot to free it — vSLAM's continuous camera-landmark
        # tracking breaks the instant the robot leaves the floor, and
        # after being set back down (possibly at a slightly different
        # heading than before), the pose stream may resume reporting
        # self-consistent-looking but subtly MISALIGNED positions relative
        # to everything recorded before the stuck event. A robot's own
        # motor-driven self-recovery (backing out, trying another angle)
        # does NOT necessarily break this — but we can't reliably tell the
        # two apart from the data alone, so the conservative rule applies
        # to every stuck event: only the DOCK gives a precise, independent
        # re-anchor (IR/contact-based, not vSLAM-dependent).
        #
        # While _dock_anchor_buffering is True, new pose points go into
        # _pending_segment_points/_thetas instead of _mission_points/
        # _mission_thetas. On a confirmed dock contact (see
        # _dock_contact_streak below), the buffered segment is corrected
        # (see _compute_dock_correction/_interpolate_and_correct_segment)
        # and merged INTO _mission_points/_mission_thetas — replacing the
        # old "freeze then discard at next mission start" behaviour with
        # "freeze then retroactively correct and keep, where possible".
        # Never touches self._renderer.add_pose() — the live-map visual
        # still shows the full path live (useful for troubleshooting);
        # only the GridStore/RoomSegStore/OutlineStore-feeding
        # _mission_points is affected, corrected in place once resolved.
        # See Dock_Anchor_Korrektur_Plan.md for the full design.
        self._dock_anchor_buffering: bool = False
        self._pending_segment_points: list[tuple[float, float]] = []
        self._pending_segment_thetas: list[float] = []
        # 4.5.0 -- the dock contact measures against the robot's own
        # position AT the dock, not the last one before it went home
        # (DOCK_POSE_WAIT_SECONDS). True once a position arrived while
        # docked in this contact episode; the confirmed contact waits for
        # one otherwise, and a mission end confirmed meanwhile waits with
        # it.
        self._pose_seen_docked: bool = False
        self._awaiting_dock_pose: bool = False
        self._dock_pose_timer: Any = None
        self._mission_end_waiting: str | None = None
        # v3.2.1 DOCK-ANCHOR — index into _mission_points/_mission_thetas
        # marking the start of the segment since the LAST confirmed dock
        # contact (or mission start, index 0, if none yet this mission).
        # Used by Fall B (a clean recharge-and-resume, no buffering) to
        # know how much of _mission_points to correct — everything since
        # this index, not the whole mission.
        self._last_dock_anchor_index: int = 0
        # v3.2.1 DOCK-ANCHOR — "confirmed at the dock" fires on ANY
        # sustained charge/hmPostMsn phase, whether the mission is ending
        # or just recharging mid-mission (Fall B, mission continues).
        self._dock_contact_streak: int = 0
        # v3.2.1 DOCK-ANCHOR — a hold time as well as a count: a ~21 ms
        # firmware burst of charge/hmPostMsn between rooms satisfies a
        # count as easily as a genuine dock contact.
        self._dock_contact_first_ts: float = 0.0
        # True from the mission's start to its end, as MissionFlow
        # announces them (_on_mission_event), or from a checkpoint that
        # resumed a mission after a restart.
        self._had_cleaning_phase: bool = False
        # v2.8.2 — mission-in-progress checkpoint state. mssn_strt_tm
        # identifies "is this still the same mission" across an HA restart
        # (same field callbacks.py already uses for this purpose — robust
        # because 980/900-series firmware does NOT reset it mid-mission,
        # unlike at mission end). _pending_checkpoint holds whatever was
        # loaded from storage at startup until the first MQTT message
        # resolves it (resume or salvage) — see _consume_pending_checkpoint().
        self._mission_checkpoint_mssn_strt_tm: int = 0
        # The mission the map closed last, to tell a replay of its state
        # from a new mission (_replays_ended_mission, 4.5.2).
        self._ended_mission_mssn_strt_tm: int = 0
        self._ended_mission_at: datetime.datetime | None = None
        self._pending_checkpoint: dict[str, Any] | None = None
        self._last_terminal_mission_key: str | None = None

        # Initial timestamp so frontend knows an image exists from the start
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)

    # ── HA lifecycle ──────────────────────────────────────────────────────────

    async def async_added_to_hass(self) -> None:
        """Register MQTT callback, restore persisted map state, generate token."""
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        await self._async_start_learning(self.async_on_remove)

    async def async_learn_without_entity(self, hass: HomeAssistant) -> Callable[[], None]:
        """Run the map's learning with the entity disabled. Returns the stop.

        THE LEARNING LIVES IN THIS ENTITY: the mission end feeds the
        coverage grid, the doorways, the outline, the room areas and the
        mission checkpoint. Home Assistant does not add a disabled
        entity, so with "Cleaning path" disabled none of that happened,
        and the coverage map, the rooms map and the area naming went
        without data. Setup starts it here instead: the same
        listeners and stores, no state written.
        """
        self.hass = hass
        self._without_entity = True
        stops: list[Callable[[], None]] = []
        if self.vacuum is not None:
            stops.append(self.vacuum.register_on_message_callback(self.on_message))
            self.vacuum_state = roomba_reported_state(self.vacuum)
        await self._async_start_learning(stops.append)

        def _stop() -> None:
            for stop in reversed(stops):
                stop()

        return _stop

    def async_write_ha_state(self) -> None:
        """No state without an entity (async_learn_without_entity)."""
        if self._without_entity:
            return
        super().async_write_ha_state()

    def schedule_update_ha_state(self, force_refresh: bool = False) -> None:
        """No state without an entity (async_learn_without_entity)."""
        if self._without_entity:
            return
        super().schedule_update_ha_state(force_refresh)

    async def _async_start_learning(
        self, on_remove: Callable[[Callable[[], None]], Any]
    ) -> None:
        """Listeners and stored state of the learning, entity or not."""
        # Positions requested from a robot that publishes none (4.3).
        # Type-checked, not None-checked: runtime_data is a MagicMock in
        # much of the test suite, and a mock would accept the listener.
        live = getattr(
            getattr(self._config_entry, "runtime_data", None), "live_position", None
        )
        if isinstance(live, LivePositionStream):
            on_remove(live.add_listener(self._handle_live_position))
        on_remove(self._cancel_dock_pose_timer)
        # THE MISSION'S START AND END FROM MISSIONFLOW (4.9-1, S2): the
        # rule the mission records use, not one of the map's own.
        flow = getattr(
            getattr(self._config_entry, "runtime_data", None), "mission_flow", None
        )
        if isinstance(flow, MissionFlow):
            on_remove(flow.add_listener(self._on_mission_event))
        # Options saved without a reload (4.4.1).
        blid = getattr(getattr(self._config_entry, "runtime_data", None), "blid", None)
        if isinstance(blid, str):
            on_remove(
                async_dispatcher_connect(
                    self.hass, map_options_changed_signal(blid),
                    self._handle_map_options_changed,
                )
            )
            # "Record dock here" (@jamd-pt).
            on_remove(
                async_dispatcher_connect(
                    self.hass, dock_recorded_signal(blid),
                    self._handle_dock_recorded,
                )
            )
        # Restore last mission's map from hass.storage (if any)
        await self._async_restore_map_state()
        # v2.8.2 — load (but do not yet apply) a mission-in-progress
        # checkpoint, if one exists. The first live MQTT message decides
        # whether to resume it or salvage it — see _consume_pending_checkpoint().
        await self._async_load_pending_checkpoint()
        # A START MISSIONFLOW DECIDED BEFORE THIS MAP SUBSCRIBED: the
        # mission callback hears messages from before the platforms are
        # set up, so a restart in the middle of a mission can open it
        # while the map is still loading (review of 4.9-1).
        if isinstance(flow, MissionFlow) and flow.in_mission and not self._had_cleaning_phase:
            if self.vacuum is not None:
                self.vacuum_state = roomba_reported_state(self.vacuum)
            if self._pending_checkpoint is not None:
                self._consume_pending_checkpoint()
            self._start_mission(MissionStarted(
                start_ts=flow.state.mission_start_ts,
                initiator=None,
                scope=flow.state.current_mission_scope,
                rooms=tuple(flow.state.current_mission_zones),
                mission_number=None,
            ))

    # ── ImageEntity interface ─────────────────────────────────────────────────

    async def async_naming_image(self) -> bytes | None:
        """The detected areas for the naming form (4.2.20, a tester).

        Each area as the cells it consists of, coloured and labelled --
        its number, or its name once it has one -- with the dock. The
        live map below drew areas as overlapping bounding boxes among
        the path, door markers and coverage outline, which is a lot to
        decode for a form that only asks "which area is which".

        Hidden areas are left out, as they are of the form. Without any
        area, the live map is shown instead.
        """
        data = self._config_entry.runtime_data if self._config_entry else None
        store = getattr(data, "room_seg_store", None)
        areas = [
            (room.name or area_number(room.id), frozenset(room.cells))
            for room in (store.rooms.values() if store is not None else ())
            if not room.hidden and room.cells
        ]
        if not areas:
            return await self.async_image()
        size = self._renderer._cfg.size_px if self._renderer is not None else 600
        turns = self._renderer._cfg.quarter_turns if self._renderer is not None else 0
        return await self.hass.async_add_executor_job(
            render_area_map, areas, ROOM_SEG_CELL_MM, size, turns
        )

    async def async_image(self) -> bytes | None:
        """Return current map as PNG bytes. Always returns a valid image."""
        if self._renderer is None:
            return self._blank_image()

        # A ROBOT THAT NEVER SENDS POSE CAN NEVER FILL THIS RENDERER.
        #
        # MapCapability is SMART whenever the robot has persistent maps,
        # independently of whether it reports pose (see __init__.py's
        # has_pose() or has_smart_map() test), so an i-series robot on
        # lewis/daredevil firmware gets a renderer built and then renders
        # an empty canvas forever: pose is the only thing that ever calls
        # add_pose(), and that message never arrives. The user sees a
        # blank white square with no error anywhere.
        #
        # The cloud already has the answer for exactly these robots —
        # iRobot's own app draws their "last clean" from it — and this
        # integration already fetches and renders it for the REST
        # /mission-map endpoint. So when the local renderer has nothing,
        # fall back to that instead of serving blank.
        #
        # Robots that DO report pose are untouched: has_data is true for
        # them as soon as the first pose lands, and before that they are
        # genuinely mid-first-mission with nothing to show yet.
        if not self._renderer.has_data:
            cloud_png = await self._async_cloud_coverage_png()
            if cloud_png is not None:
                # Returned directly, skipping the overlays below: those
                # project pose-space millimetres through the renderer's
                # own transform, which does not apply to a canvas the
                # cloud compositor scaled to its own extent. Drawing them
                # here would put keepout boxes in the wrong place.
                return cloud_png

        # SHARED FRAME, when the option is on and the room map has
        # rendered at least once. Both images then fit to the same
        # extent, so their calibration_points agree and one can be
        # overlaid on the other (@Thonno).
        _rt = getattr(self._config_entry, "runtime_data", None)
        _extent = getattr(_rt, "room_map_extent_mm", None)
        # The room map's extent is in the aligner's frame; a requested
        # path is not known to be (see _handle_live_position).
        if self._position_source == POSITION_SOURCE_REQUEST:
            _extent = None
        # Length-checked, not just None-checked: runtime_data is a
        # MagicMock in much of the test suite and returns one for any
        # attribute, so `is not None` is true for a value that cannot be
        # unpacked. A guard that a mock satisfies guards nothing.
        if isinstance(_extent, (tuple, list)) and len(_extent) == 4:
            _x0, _x1, _y0, _y1 = _extent
            self._renderer._fit_bounds_px = [
                self._renderer._mm_to_px(_x0, _y1),
                self._renderer._mm_to_px(_x1, _y0),
            ]
        else:
            self._renderer._fit_bounds_px = None

        # THE FLOOR PLAN UNDER THE PATH (4.4.0, @frnchfrgg).
        self._renderer.set_floor_plan(self._floor_plan())
        # A 900-SERIES' STRAIGHT WALLS, DOORS AND FURNITURE (4.5.0).
        self._renderer.set_room_layout(self._room_layout())

        png = await self.hass.async_add_executor_job(self._renderer.render)

        # v2.3.0 Step 6 — keepout zone overlay (Amendment 4), and the
        # observed obstacles. Both are cloud-map geometry, placed in this
        # path's frame the way its floor plan is (`_cloud_map_placement`),
        # so also over a requested path, which is drawn in the cloud map's
        # own frame and needs no alignment (@jamd-pt).
        if self._config_entry is not None:
            _data = self._config_entry.runtime_data
            aligner = _data.umf_aligner
            place = self._cloud_map_placement(aligner)
            if (
                place is not None
                and aligner is not None
                and _data.cloud_coordinator is not None
            ):
                keepout_raw = _data.cloud_coordinator.keepout_zones
                if keepout_raw:
                    polys_px: list[list[tuple[int, int]]] = []
                    for zone in keepout_raw:
                        poly_umf = aligner.keepout_polygon_umf(zone)
                        if not poly_umf:
                            continue
                        # FILTERED, NOT CHECKED. A placement returns
                        # `tuple | None` for a point outside the map, and
                        # `all(p is not None ...)` proves nothing to a
                        # reader or a type checker about the list itself.
                        # Building the narrowed list and comparing lengths
                        # says the same thing and carries the type.
                        raw_pose = [place(x, y) for x, y in poly_umf]
                        poly_pose = [p for p in raw_pose if p is not None]
                        if len(poly_pose) != len(raw_pose):
                            continue
                        polys_px.append(
                            [self._renderer._mm_to_px_fit(x, y) for x, y in poly_pose]
                        )
                    if polys_px:
                        overlay_png = await self.hass.async_add_executor_job(
                            self._renderer.render_keepout_zones, polys_px
                        )
                        if overlay_png is not None:
                            png = overlay_png

                # ZONE-OVERLAY (v3.0.0) — robot-observed obstacle zones as orange circles.
                # observed_zone_centroids are in UMF space, placed like the zones.
                # Available: any robot with active cloud coordinator (SMART + EPHEMERAL
                # with cloud credentials) — not limited to has_pmaps.
                centroids = _data.cloud_coordinator.observed_zone_centroids if _data.cloud_coordinator else []
                if centroids:
                    _OBSERVED_RADIUS_MM = 200  # approx obstacle circle radius in mm
                    circles_px: list[tuple[int, int, int]] = []
                    for c in centroids:
                        pose_xy = place(c["x"], c["y"])
                        if pose_xy is None:
                            continue
                        cx_px, cy_px = self._renderer._mm_to_px_fit(*pose_xy)
                        r_px = max(3, round(_OBSERVED_RADIUS_MM / self._renderer._fit_scale))
                        circles_px.append((int(cx_px), int(cy_px), r_px))
                    if circles_px:
                        overlay_png = await self.hass.async_add_executor_job(
                            self._renderer.render_observed_zones, circles_px
                        )
                        if overlay_png is not None:
                            png = overlay_png

        # F-EPHEMERAL — Room outline overlay (EPHEMERAL, mission_count >= 2)
        if self._config_entry is not None:
            _edata = self._config_entry.runtime_data
            _outline_store = getattr(_edata, "outline_store", None)
            if (
                _outline_store is not None
                and _outline_store.ready
                and self._renderer is not None
            ):
                from .models import MapCapability
                if _edata.map_capability == MapCapability.EPHEMERAL:
                    outline_png = await self.hass.async_add_executor_job(
                        self._renderer.render_room_outline,
                        _outline_store.contour_points,
                    )
                    if outline_png is not None:
                        png = outline_png
        return png

    async def _async_cloud_coverage_png(self) -> bytes | None:
        """Render the newest cloud mission's coverage, or None if unavailable.

        Only ever used as the fallback for a robot that reports no pose.
        Returns None — never a blank canvas — so the caller keeps its own
        blank-image behaviour and this path stays additive.

        The fetch half is shared with the REST /mission-map endpoint
        (mission_map.async_fetch_mission_map), including its 24 h cache and
        its nMssn verification gate, so this cannot serve a map belonging
        to a different mission. The rendered PNG is cached separately here,
        keyed on the mission it came from: async_image() is called on every
        frontend fetch, and the compositor is real CPU work.
        """
        if self._config_entry is None:
            return None
        data = self._config_entry.runtime_data
        cc = data.cloud_coordinator
        if cc is None:
            return None

        # FEATURE GATE. A pose-reporting robot must never land here: its
        # empty renderer means "mission hasn't started yet", not "this
        # robot cannot draw itself".
        #
        # Defensive because this runs in the render path: has_pose()
        # compares cap.pose numerically, so a malformed or non-numeric
        # capability payload would otherwise raise straight out of
        # async_image() and break the entity. "Cannot tell" is treated as
        # "do not take over" — the local render stays in charge rather
        # than this path hijacking it on a guess.
        state = roomba_reported_state(self.vacuum)
        if not isinstance(state, dict):
            return None
        # THE FLAG SAYS "CAN", NOT "DOES", and on lewis firmware those
        # differ. @pk-1966's i7 declares `cap.pose: 2` and then never
        # sends a `pose` key -- established on three robots (@veronoicc
        # in June, @Thonno's field dump, his). Gating on the capability
        # blocked this fallback for exactly the robots needing it most:
        # the ones that promise pose and do not deliver.
        #
        # What matters is whether a pose has ACTUALLY ARRIVED, which is
        # also what the renderer is waiting for. A robot mid-first-
        # mission still falls through to the local render, because this
        # only runs when the renderer is empty AND no pose has landed.
        try:
            if state.get("pose") is not None:
                return None
        except (TypeError, AttributeError):
            return None

        record = next(
            (r for r in cc.raw_records if r.get("pmaps_info")), None
        )
        if record is None:
            return None

        # raw_records rows carry no "id"; mint the same synthetic id the
        # REST layer uses so both share one cache entry per mission.
        ts = record.get("startTime") or record.get("timestamp")
        if ts is None:
            return None
        record_id = f"c_{int(ts)}"
        # Turned like every other picture of this map (4.3.2). Not
        # mirrored: the cloud's coverage is drawn in the Smart Map's own
        # frame, which is not the pose frame and shows the right way
        # round (@frnchfrgg).
        raw_turns = getattr(getattr(self._renderer, "_cfg", None), "quarter_turns", 0)
        turns = raw_turns % 4 if isinstance(raw_turns, int) else 0
        cache_key = f"{record_id}@{turns}"

        if self._cloud_coverage_png_for == cache_key:
            return self._cloud_coverage_png

        try:
            payload = await async_fetch_mission_map(
                data, {**record, "id": record_id}
            )
        except (MissionMapUnavailable, MissionMapMismatch) as exc:
            # Both are ordinary states for this path: a mission with no
            # coverage layer, or cloud data that failed verification.
            _LOGGER.debug(
                "Roomba+ map: no cloud coverage for %s (%s)", record_id, exc
            )
            return None
        except Exception:  # noqa: BLE001
            # Cloud transport failure must not break the image entity —
            # the caller falls back to the local (blank) render, which is
            # what it did before this path existed.
            _LOGGER.debug(
                "Roomba+ map: cloud coverage fetch failed for %s",
                record_id, exc_info=True,
            )
            return None

        coverage_mm = payload.get("coverage_mm") or []
        if not coverage_mm:
            return None

        png = await self.hass.async_add_executor_job(
            render_mission_map_png,
            coverage_mm,
            payload.get("point_area_m") or [],
            [],
            # The map rotation option (4.3.2); the REST endpoint still
            # takes its own ?rotate= per request.
            turns * 90,
        )
        self._cloud_coverage_png_for = cache_key
        self._cloud_coverage_png = png
        _LOGGER.debug(
            "Roomba+ map: rendered cloud coverage for %s (%d cell(s), nMssn=%s)",
            record_id, len(coverage_mm), payload.get("nmssn"),
        )
        return png

    # v2.3.0 Step 5 — calibration + rooms for xiaomi-vacuum-map-card
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose calibration and room polygon data for xiaomi-vacuum-map-card.

        Both attributes require UmfAligner confidence >= 0.70 and a renderer
        that has completed at least one render() call (so _mm_to_px() is valid).
        Returns empty dict when no aligner, not aligned, or no renderer.
        """
        attrs: dict[str, Any] = {}
        if self._config_entry is None or self._renderer is None:
            return attrs
        # A REQUESTED PATH GETS NO CALIBRATION (4.3). Every attribute
        # below places room data on this image through the aligner, in
        # the frame the robot's shadow pose or the cloud's coverage
        # defines. roombapy documents the requested frame as the same;
        # nobody has compared the two yet, and calibration points that
        # are wrong put every room in the wrong place on a card without
        # any sign of it. Saying where the path came from lets a card
        # tell this apart from "not aligned yet".
        if self._position_source == POSITION_SOURCE_REQUEST:
            return {"position_source": POSITION_SOURCE_REQUEST}
        data    = self._config_entry.runtime_data
        aligner = data.umf_aligner
        if aligner is None or not aligner.aligned:
            return attrs

        # calibration — three anchor point pairs for xiaomi-vacuum-map-card
        # v2.6.3 B1: _mm_to_px_fit gives fit-adjusted pixels matching displayed image
        # XVMC (v2.7.0): calibration_points key enables calibration_source: { camera: true }
        cal = aligner.calibration_points(self._renderer._mm_to_px_fit)
        if cal:
            attrs["calibration_points"] = cal

        # rooms — dict {name: {outline:[[x,y],...], name, icon, x, y}}
        # XVMC (v2.7.0): dict keyed by display name; outline uses [x,y] arrays.
        cc = data.cloud_coordinator
        rid_to_type = (
            {r["id"]: r.get("region_type", "default") for r in cc.regions}
            if cc is not None else {}
        )
        # THE ACCOUNT'S NAME FROM WHERE THE SELECT READS IT (4.2.20). The
        # aligner is built from the map's own UMF regions, whose name can
        # be empty where the map details carry one ("Salon" in the i3+
        # fixture); the room select reads the details. Details first --
        # active map winning, through the one shared lookup -- and the
        # aligner's name only where they have none.
        rid_to_name = {
            **aligner.rid_to_name(),
            **region_names_across_maps(cc),
        }
        rooms: dict[str, dict[str, Any]] = {}
        for rid, poly_umf in aligner.room_polygons_umf.items():
            # Filtered rather than checked, same as the keep-out path
            # above: `umf_to_pose` returns None outside the map, and a
            # length comparison narrows the list where `all(...)` does
            # not. The empty-polygon guard stays -- `all([])` is True,
            # which is the bug this line was added for.
            raw_pose = [aligner.umf_to_pose(x, y) for x, y in poly_umf]
            poly_pose = [p for p in raw_pose if p is not None]
            if not poly_pose or len(poly_pose) != len(raw_pose):
                continue
            room_name = room_display_name(
                str(rid), rid_to_name.get(rid), self._config_entry.options
            )
            # XVMC-COORDS: outline and centroid in pose-space mm (not pixels).
            # XVMC applies calibration (pose mm → display px) itself.
            cx = sum(x for x, _ in poly_pose) / len(poly_pose)
            cy = sum(y for _, y in poly_pose) / len(poly_pose)
            icon = REGION_TYPE_ICONS.get(
                rid_to_type.get(rid, "default"), REGION_TYPE_ICONS["default"]
            )
            rooms[room_name] = {
                "outline": [[x, y] for x, y in poly_pose],
                "name":    room_name,
                "room_id": room_slug(room_name),  # v2.7.3: ASCII slug for XVMC id
                # The robot's own id, which `clean_room` takes as well
                # and which survives a rename (4.2.20, I12).
                "region_id": str(rid),
                "icon":    icon,
                "x":       cx,
                "y":       cy,
            }
        if rooms:
            attrs["rooms"] = rooms

        # ZONE-OVERLAY (v3.3.1) + F24 — mirrors RoombaRoomsImage's identical
        # block for parity ("Both map entities expose calibration_points and
        # rooms attributes", docs/FEATURES.md). This class is always in
        # aligned mode by this point (early-returned above if not
        # aligner.aligned), so no extra gate is needed here.
        # zones — UMF-space source (observed_zone_centroids, keepout_zones),
        # genuinely needs the aligner transform, unlike door_markers/
        # furniture_candidates below.
        if cc is not None:
            zones: list[dict[str, Any]] = []
            for centroid in cc.observed_zone_centroids:
                pose_xy = aligner.umf_to_pose(centroid["x"], centroid["y"])
                if pose_xy is None:
                    continue
                zones.append({
                    "type": "observed",
                    "x":    pose_xy[0],
                    "y":    pose_xy[1],
                })
            for zone in cc.keepout_zones:
                keepout_umf = aligner.keepout_polygon_umf(zone)
                if not keepout_umf:
                    continue
                _raw = [aligner.umf_to_pose(x, y) for x, y in keepout_umf]
                poly_pose = [q for q in _raw if q is not None]
                if not poly_pose or len(poly_pose) != len(_raw):
                    continue
                zones.append({
                    "type":    "keepout",
                    "polygon": [[x, y] for x, y in poly_pose],
                })
            if zones:
                attrs["zones"] = zones

        # door_markers — already pose-space mm (collected directly from
        # self._mission_points / RoomSegStore.doors, never through UMF) —
        # exposed as-is, NOT through umf_to_pose(). Known caveat: markers
        # accumulate across missions and are not re-corrected by
        # GeometryStore.record_drift()/drift_recovered() (those only track
        # drift magnitude for the Repair Issue), so a marker's median
        # position can lag behind a large drift correction between
        # missions — same open-ended caveat class as observed_zone
        # centroids' Q6 note, not treated as a blocker.
        geometry_store = getattr(data, "geometry_store", None)
        if geometry_store is not None and geometry_store.door_markers:
            attrs["door_markers"] = [
                {
                    "id":            m.id,
                    "cx":            m.cx,
                    "cy":            m.cy,
                    "label":         m.label,
                    "mission_count": m.mission_count,
                }
                for m in geometry_store.door_markers
            ]

        # F24 — furniture shadow candidates. GridStore.furniture_
        # candidates()'s x_mm/y_mm come from _cell_to_mm(), the same
        # pose-space family hotspots()/format=hazards already documents —
        # no transform needed, exposed as-is.
        grid_store = getattr(data, "grid_store", None)
        if grid_store is not None:
            candidates = grid_store.furniture_candidates()
            if candidates:
                attrs["furniture_candidates"] = [
                    {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                ]

        return attrs

    # ── Push-update wiring ────────────────────────────────────────────────────

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return (
            "pose" in new_state
            or "cleanMissionStatus" in new_state
            or "bbrun" in new_state
        )

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Process MQTT update — feed pose to renderer, bump image timestamp."""
        state = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(state):
            return

        self.vacuum_state = roomba_reported_state(self.vacuum)
        current_phase = (
            (self.vacuum_state.get("cleanMissionStatus") or {}).get("phase", "")
        )

        # v2.8.2 — resolve any checkpoint loaded at startup against this,
        # the first live MQTT message since restart, unless MissionFlow's
        # start already did (_on_mission_event).
        if self._pending_checkpoint is not None:
            self._consume_pending_checkpoint()

        # Phase transitions
        if current_phase != self._last_phase:

            # WHERE THE DOCK IS, for requested positions (Jamd-pt): a robot
            # that drove home and is charging stands on it. Only after a
            # drive home -- one carried to the dock after dying elsewhere
            # would put it where it died.
            if current_phase in ("hmPostMsn", "hmMidMsn", "hmUsrDock"):
                self._driving_home = True
            elif current_phase == "run":
                self._driving_home = False
            elif current_phase == "charge" and self._driving_home:
                self._driving_home = False
                if (
                    self._renderer is not None
                    and self._position_source == POSITION_SOURCE_REQUEST
                ):
                    self._renderer.remember_dock_at_last_position()

            self._last_phase = current_phase

        if "cleanMissionStatus" in state:
            # The mission's end is MissionFlow's (_on_mission_event), which
            # settles a dock contact the end confirms before the map
            # learns from the mission (_settle_dock_contact_at_end).
            _was_in_cleaning_phase_this_message = self._had_cleaning_phase

            # v3.2.1 DOCK-ANCHOR — a dock contact is confirmed before the
            # map learns from the mission: _handle_mission_end feeds the
            # stores once, so the last segment must be corrected first.
            # Mid-mission it is confirmed here; at the end MissionFlow
            # decides first and _settle_dock_contact_at_end confirms it.
            #
            # v3.2.1 DOCK-ANCHOR — its own debounce: "confirmed at the dock" fires on ANY
            # SUSTAINED charge/hmPostMsn phase, whether the mission is
            # ending (Fall A/B, settled at the end) or just a mid-mission
            # recharge (Fall B only, mission continues —
            # _handle_mission_end() is NOT called for this case, so
            # without this block Fall B would never be detected at all).
            #
            # Field-confirmed gap in the first version of this block: it
            # originally skipped the hold-time check, reasoning that
            # END_SIGNAL_MIN_HOLD_SECONDS only exists to decide "is this
            # really the END." Wrong — a real regression test
            # (TestImageEndDebounceV281, the exact ~21ms lewis-firmware
            # burst scenario) showed the hold-time ALSO filters out
            # transient firmware glitches reporting charge/hmPostMsn
            # during a normal room transition, which is not a dock
            # contact at all. Count alone can't tell "sustained" from
            # "coincidentally happened twice fast" — the hold-time is
            # required for both purposes, not just the first.
            if (
                self._map_capability == MapCapability.EPHEMERAL
                and current_phase in ROOM_TRANSITION_CANDIDATE_PHASES
                and _was_in_cleaning_phase_this_message
            ):
                if self._dock_contact_streak >= 0:
                    if self._dock_contact_streak == 0:
                        self._dock_contact_first_ts = _time_mod.monotonic()
                    self._dock_contact_streak += 1
                    if (
                        self._dock_contact_streak >= END_SIGNAL_DEBOUNCE_COUNT
                        and (_time_mod.monotonic() - self._dock_contact_first_ts)
                        >= END_SIGNAL_MIN_HOLD_SECONDS
                    ):
                        # AGAINST THE POSITION AT THE DOCK (4.5.0): with
                        # none yet, wait for it -- see DOCK_POSE_WAIT_SECONDS.
                        if (
                            getattr(self, "_pose_seen_docked", False)
                            or not self._stretch_since_anchor()
                            or self._last_position_at_dock()
                        ):
                            self._handle_dock_contact_confirmed()
                        else:
                            self._wait_for_dock_pose()
                        # Sentinel -1: already handled this contact episode;
                        # re-arms to 0 only once phase leaves the contact
                        # set (see the else-branch below) — otherwise every
                        # subsequent message while simply parked charging
                        # would re-fire the (harmless but wasteful) handler.
                        self._dock_contact_streak = -1
            else:
                self._dock_contact_streak = 0
                self._dock_contact_first_ts = 0.0
                if current_phase not in ROOM_TRANSITION_CANDIDATE_PHASES:
                    # Off the dock again without a position from it: no
                    # measurement for this contact.
                    self._pose_seen_docked = False
                    if getattr(self, "_awaiting_dock_pose", False):
                        self._dock_contact_without_pose()

            self._end_resumed_mission_if_over(
                current_phase,
                (self.vacuum_state.get("cleanMissionStatus") or {}).get("cycle"),
            )

        # Pose update — process regardless of phase so the map and direction
        # vector stay live even when the robot is stuck, returning, or
        # between phases. Starts and ends come from MissionFlow.
        if "pose" in state and self._renderer:
            self._handle_pose(state["pose"])

        # Stuck detection
        if "bbrun" in state and self._renderer:
            _bbrun = self.vacuum_state.get("bbrun") or {}
            # PICKUP TRACKING. The first bbrun of a mission sets the
            # baseline; any rise after that is a physical lift, which
            # changes how the dock-anchor correction must be applied
            # (a constant offset, not a gradual ramp).
            _picks = _bbrun.get("nPicks")
            if isinstance(_picks, int):
                if self._npicks_at_start is None:
                    self._npicks_at_start = _picks
                elif _picks > self._npicks_at_start:
                    self._picked_up_this_mission = True
            stuck = (self.vacuum_state.get("bbrun") or {}).get("nStuck", 0) or 0
            if stuck > self._last_stuck_count:
                self._renderer.mark_stuck()
                # Record stuck position in mm for GridStore
                if self._mission_points:
                    self._stuck_mission_points.append(self._mission_points[-1])
                # v3.2.1 DOCK-ANCHOR — EPHEMERAL only, matching the old
                # _check_dock_drift block's own established scoping
                # (field-confirmed gap: this check was originally
                # missing entirely). SMART robots get authoritative room
                # data from the cloud's own persistent, self-correcting
                # map — GridStore/RoomSegStore/OutlineStore (the actual
                # beneficiaries of this correction) are themselves
                # EPHEMERAL-only constructs, so buffering/correcting a
                # SMART robot's local _mission_points would fix data
                # nothing downstream consumes, while still doing
                # unnecessary live-map replace_range() work and feeding
                # dock_theta_baseline/geometry_store.record_drift() for
                # a robot whose vSLAM-continuity story is different
                # (persistent cloud map, not a fresh-per-mission local
                # reconstruction).
                if self._map_capability == MapCapability.EPHEMERAL:
                    # v3.2.1 DOCK-ANCHOR — enter BUFFERING for the rest of
                    # this mission (or until a confirmed dock contact, see
                    # _handle_dock_contact_confirmed). See
                    # Dock_Anchor_Korrektur_Plan.md for the full rationale
                    # (vSLAM continuity risk after a likely pickup).
                    self._dock_anchor_buffering = True
                # v2.8.2 — checkpoint the in-progress mission. A stuck event
                # is exactly the moment a mission is most at risk of never
                # reaching a clean end (HA restart, manual intervention) —
                # see _async_save_mission_checkpoint() docstring.
                if self._config_entry is not None and self._had_cleaning_phase:
                    self._config_entry.async_create_task(
                        self.hass, self._async_save_mission_checkpoint()
                    )
            self._last_stuck_count = stuck

        self.schedule_update_ha_state()

    # ── Private helpers ───────────────────────────────────────────────────────
    def _on_mission_event(self, event: MissionEvent) -> None:
        """A mission's start or end, as MissionFlow decided it (4.9-1, S2).

        The map used to read both from the phases itself, with its own
        copy of the end rule but without the wait for planned rooms and
        the 30 s recheck: a mission the recheck ended stayed open on the
        map, and the next one was drawn onto its path.
        """
        # MissionFlow hears a message before the map does: the state the
        # map reads below is the one this message brought.
        if self.vacuum is not None:
            self.vacuum_state = roomba_reported_state(self.vacuum)
        if isinstance(event, MissionStarted):
            # A checkpoint from before a restart is resolved first: if it
            # resumes this mission, the map is already in it.
            if self._pending_checkpoint is not None:
                self._consume_pending_checkpoint()
            self._start_mission(event)
        elif isinstance(event, MissionEnded):
            self._end_mission(event.phase)

    def _start_mission(self, event: MissionStarted) -> None:
        """Reset the path for a new mission.

        Not when the map is already in this one (a checkpoint resumed it),
        not for the robot repeating the state of the mission the map just
        closed (_replays_ended_mission, 4.5.2), and not for a bin emptied
        right after it (4.5.1): MissionFlow tells that evacuation apart by
        the mission's start time, which a robot may report as 0.
        """
        if self._had_cleaning_phase:
            held = getattr(self, "_mission_checkpoint_mssn_strt_tm", 0) or 0
            if not (held and event.start_ts and held != event.start_ts):
                return
            # THE MAP STILL HOLDS ANOTHER MISSION OPEN (a resumed one that
            # never ended where the map could see it): closed first, so
            # this one is not drawn onto its path. Closed as it stands:
            # waiting for a dock position now would let the reset below
            # discard it unlearned (review of 4.9-1).
            self._awaiting_dock_pose = False
            self._dock_contact_streak = -1
            self._end_mission(self._last_phase or "stop")
        if self._replays_ended_mission() or (
            event.phase == "evac" and self._ended_moments_ago()
        ):
            return
        self._had_cleaning_phase = True
        if not self._renderer:
            return
        self._renderer.reset()
        # Decided again by whichever position arrives first.
        self._position_source = None
        # The app's turn is the one the robot loaded for this mission,
        # read at its first position.
        self._live_position_turn_rad = None
        self._live_turn_auto_rad = None
        self._mission_points = []
        self._mission_thetas = []
        self._stuck_mission_points = []
        # Per-mission, not lifetime: a pickup in the last run must not
        # change how this one is corrected.
        self._npicks_at_start = None
        self._picked_up_this_mission = False
        self._unverified_ranges = []
        # v3.2.1 DOCK-ANCHOR — a segment still buffered from the previous
        # mission never got a dock contact (stuck_and_abandoned); it is
        # discarded here.
        self._dock_anchor_buffering = False
        self._pending_segment_points = []
        self._pending_segment_thetas = []
        self._last_dock_anchor_index = 0
        self._dock_contact_streak = 0
        self._dock_contact_first_ts = 0.0
        self._pose_seen_docked = False
        self._awaiting_dock_pose = False
        self._mission_end_waiting = None
        self._cancel_dock_pose_timer()
        self._mission_start_ts: str | None = dt_util.now().isoformat()
        self._mission_started_on_dock = _mission_start_on_dock(self._last_phase)
        # Matched against a checkpoint saved on a stuck event, after a
        # restart (v2.8.2).
        self._mission_checkpoint_mssn_strt_tm = event.start_ts or 0
        _LOGGER.debug("Map: mission started, renderer reset")

    def _end_mission(self, phase: str) -> None:
        """Close the mission on the map and learn from it."""
        if not self._had_cleaning_phase:
            return
        self._resumed_outside_flow = False
        self._settle_dock_contact_at_end(phase)
        self._had_cleaning_phase = False
        self._ended_mission_mssn_strt_tm = getattr(
            self, "_mission_checkpoint_mssn_strt_tm", 0
        ) or 0
        self._ended_mission_at = dt_util.utcnow()
        if getattr(self, "_awaiting_dock_pose", False):
            # The dock contact must resolve first (order point 4 in
            # _handle_mission_end); it ends the mission then.
            self._mission_end_waiting = phase
        else:
            self._handle_mission_end(phase)

    def _mission_flow(self) -> MissionFlow | None:
        flow = getattr(
            getattr(self._config_entry, "runtime_data", None), "mission_flow", None
        )
        return flow if isinstance(flow, MissionFlow) else None

    def _ended_moments_ago(self) -> bool:
        """The map closed a mission within the replay window."""
        ended_at = getattr(self, "_ended_mission_at", None)
        return ended_at is not None and (
            (dt_util.utcnow() - ended_at).total_seconds() <= MISSION_REPLAY_WINDOW_SECONDS
        )

    def _end_resumed_mission_if_over(self, phase: str, cycle: Any) -> None:
        """End a mission resumed from a checkpoint that MissionFlow does
        not know of, when the robot reports it over.

        After a restart MissionFlow opens a mission only on an active
        phase. A robot stuck across the restart and then sent home never
        reports one, so MissionFlow announces no end, and the map held the
        resumed mission open until the next one was drawn onto it (review
        of 4.9-1). Once MissionFlow has the mission, its end decides.
        """
        if not getattr(self, "_resumed_outside_flow", False):
            return
        flow = self._mission_flow()
        if flow is not None and flow.in_mission:
            self._resumed_outside_flow = False
            return
        if phase not in ANY_MISSION_END_PHASES or cycle not in (None, "", "none"):
            self._resumed_end_streak = 0
            return
        self._resumed_end_streak = getattr(self, "_resumed_end_streak", 0) + 1
        if (
            phase in ROOM_TRANSITION_CANDIDATE_PHASES
            and self._resumed_end_streak < END_SIGNAL_DEBOUNCE_COUNT
        ):
            return
        self._end_mission(phase)

    def _settle_dock_contact_at_end(self, phase: str) -> None:
        """The dock contact the end confirms, before the map learns.

        v3.2.1 DOCK-ANCHOR: _handle_mission_end feeds the stores once, so
        the last segment must be corrected first. The map counted the
        contact on the same messages as its own end rule and confirmed
        both on the last one. MissionFlow ends the mission before the map
        reads that message, so the contact it began counting is confirmed
        here: the robot is at the dock, and MissionFlow held the end for
        as long as the contact needs. Also when the map counted no
        contact yet: an end the 30 s recheck decides comes without a new
        message.
        """
        if (
            self._map_capability != MapCapability.EPHEMERAL
            or phase not in ROOM_TRANSITION_CANDIDATE_PHASES
            or self._dock_contact_streak < 0
        ):
            return
        if (
            getattr(self, "_pose_seen_docked", False)
            or not self._stretch_since_anchor()
            or self._last_position_at_dock()
        ):
            self._handle_dock_contact_confirmed()
        else:
            self._wait_for_dock_pose()
        self._dock_contact_streak = -1

    def _replays_ended_mission(self) -> bool:
        """A cleaning phase under the start time of the mission the map
        just closed: the robot repeating its last state, not a new mission.

        THE PATH SURVIVES THE REPLAY (4.5.2). Taken as a mission start, a
        repeated `run` reset the path the mission had drawn, and the
        picture fell back to the cloud's coverage dots. The mission
        records already ignore the same replay within the same window
        (callbacks._mission_already_terminal); the map did not. One
        explanation that fits @nareso's j7+ -- dots after a zone clean,
        lines after a favourite -- not yet confirmed from his log.
        """
        ended_tm = getattr(self, "_ended_mission_mssn_strt_tm", 0)
        ended_at = getattr(self, "_ended_mission_at", None)
        if not ended_tm or ended_at is None:
            return False
        started = (
            (getattr(self, "vacuum_state", None) or {}).get("cleanMissionStatus") or {}
        ).get("mssnStrtTm") or 0
        return (
            started == ended_tm
            and (dt_util.utcnow() - ended_at).total_seconds()
            <= MISSION_REPLAY_WINDOW_SECONDS
        )

    def _take_ended_mission(self, data: dict[str, Any]) -> None:
        """The ended mission a saved path carries, for the replay guard."""
        try:
            ended_tm = int(data.get("ended_mission_mssn_strt_tm") or 0)
        except (TypeError, ValueError):
            return
        ended_at = dt_util.parse_datetime(str(data.get("ended_mission_at") or ""))
        if ended_tm and ended_at is not None:
            self._ended_mission_mssn_strt_tm = ended_tm
            self._ended_mission_at = ended_at

    def _refresh_terminal_mission_images(self) -> None:
        state = getattr(self, "vacuum_state", {})
        mission_status = state.get("cleanMissionStatus") or {}
        mssn_strt_tm = mission_status.get("mssnStrtTm") or getattr(
            self, "_mission_checkpoint_mssn_strt_tm", 0
        )
        if mssn_strt_tm:
            mission_key: str | None = f"mssnStrtTm:{mssn_strt_tm}"
        else:
            mission_number = (state.get("bbmssn") or {}).get("nMssn")
            mission_start = getattr(self, "_mission_start_ts", None)
            mission_key = (
                f"nMssn:{mission_number}"
                if mission_number
                else f"started:{mission_start}" if mission_start else None
            )
        if (
            mission_key is not None
            and mission_key == getattr(self, "_last_terminal_mission_key", None)
        ):
            return
        if mission_key is not None:
            self._last_terminal_mission_key = mission_key
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self._cache = None
        if self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, _async_send_coverage_signal(self.hass, self._config_entry.entry_id)
            )


    def _handle_pose(self, pose: dict[str, Any]) -> None:
        """Add pose point and signal frontend to re-fetch image.

        v2.9.0 — firmware reports pose.point.x/y in CENTIMETRES, not
        millimetres (confirmed from real field data; see POSE_POINT_CM_TO_MM
        in const.py for the full rationale). Converted here, at the single
        point this value first enters the system, so every downstream
        consumer (MapRenderer, self._mission_points -> GridStore/ZoneStore/
        OutlineStore) receives genuine millimetres and needs no changes.

        v3.2.1 DOCK-ANCHOR — while self._dock_anchor_buffering is True (a
        stuck event occurred and no confirmed dock contact has resolved
        it yet), points go into _pending_segment_points/_thetas instead
        of _mission_points/_mission_thetas — buffered for retroactive
        correction (see _handle_dock_contact_confirmed), not discarded
        outright as the old flag-based version did. The live MapRenderer
        visual is deliberately NOT frozen — add_pose() still runs
        unconditionally, so the on-screen path keeps showing what
        actually happened (troubleshooting value) until the buffered
        segment is corrected and merged in place.
        """
        point = pose.get("point", {})
        # v3.2.1 AXIS-SWAP FIX — roombapy's own source (roomba.py) does
        # `pose_point_x -> co_ords["y"]`, `pose_point_y -> co_ords["x"]`
        # ("# x and y are reversed..."), matching add_pose()'s own
        # long-standing docstring claim ("roombapy convention: co_ords['x']
        # = pose_point_y"). This code never actually applied that swap —
        # confirmed, independent bug from the raw firmware fields to this
        # single entry point. Tested in isolation (visualised trajectory)
        # and confirmed NOT to be the explanation for the "live map
        # doesn't match real room layout" symptom investigated this
        # session — that was the vSLAM continuity loss after stuck
        # events, fixed separately via the Dock-Anchor-Korrektur
        # mechanism. Fixed here anyway because it is a real, independently
        # confirmed discrepancy from the documented convention, not
        # because it explains that symptom.
        #
        # BREAKING DISCONTINUITY, not a silent one-line fix: every
        # downstream consumer of x/y (MapRenderer, GridStore, RoomSegStore,
        # OutlineStore, MissionTrajectoryStore) has been accumulating data
        # under the OLD (unswapped) axis meaning. Data recorded before
        # this fix and data recorded after it do NOT represent the same
        # physical directions — old and new history will not spatially
        # align if mixed. Combined with the already-recommended "fresh
        # start" for GridStore/RoomSegStore (stuck-event contamination
        # predating the Dock-Anchor-Korrektur, see that plan) rather than
        # attempting a coordinate-transform migration of old data.
        x, y = pose_point_to_map_mm(point)
        theta = float(pose.get("theta", 0))
        self._position_source = POSITION_SOURCE_POSE
        # v3.2.1 DOCK-ANCHOR — the very FIRST pose reading of a mission
        # (x=y=0, robot still literally on the dock before departure) is
        # arguably the CLEANEST possible dock_theta_baseline sample: the
        # robot is certainly at the dock, certainly stationary, and this
        # is before any stuck event or disturbance could have occurred
        # this mission — better grounds for "clean" than even a Fall B
        # recharge-return sample. MapRenderer.add_pose() already skips
        # this exact point for its own (unrelated) reasons, discarding
        # the theta entirely; captured here instead, roughly doubling
        # the sampling rate for dock_theta_baseline maturation (once at
        # start, once at end/recharge, per mission).
        if (
            self._map_capability == MapCapability.EPHEMERAL
            and x == 0.0 and y == 0.0
            and not self._dock_anchor_buffering
            and not self._mission_points
        ):
            if self._config_entry is not None:
                data = getattr(self._config_entry, "runtime_data", None)
                robot_profile_store = getattr(data, "robot_profile_store", None) if data else None
                if robot_profile_store is not None:
                    robot_profile_store.update_dock_theta_baseline(theta)
        if self._renderer:
            # v3.2.1 DOCK-ANCHOR — return value (accepted-jump flag) not
            # yet consumed here: confidence-weighting by internal jump
            # position was deliberately deferred (see
            # Dock_Anchor_Korrektur_Plan.md 4c) pending real field
            # validation that simple linear interpolation isn't enough.
            self._renderer.add_pose(x, y, theta)
        if self._dock_anchor_buffering:
            self._pending_segment_points.append((x, y))
            self._pending_segment_thetas.append(theta)
        else:
            self._mission_points.append((x, y))
            self._mission_thetas.append(theta)
        # THE ROBOT'S POSITION AT THE DOCK (4.5.0): what a dock contact
        # is measured against. A contact already confirmed resolves now.
        _phase_now = (
            (getattr(self, "vacuum_state", None) or {}).get("cleanMissionStatus") or {}
        ).get("phase")
        if _phase_now == "charge":
            self._pose_seen_docked = True
            if getattr(self, "_awaiting_dock_pose", False):
                self._resolve_waiting_dock_contact(with_position=True)
        self._observe_position_room(x, y, frame="pose")
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)

    def _room_layout(self) -> RoomLayout | None:
        """The 900-series layout from the areas, rebuilt only on a change.

        None where there are no areas, or where the robot's travel does
        not run along two axes (room_layout.MIN_AXIS_SHARE): walls there
        are not known to be straight, and the areas are drawn as before.
        """
        if getattr(self, "_map_capability", None) != MapCapability.EPHEMERAL:
            return None
        return _local_room_layout(
            self, self._config_entry,
            float(self._renderer._cfg.robot_diameter_mm)
            if self._renderer is not None else DEFAULT_ROBOT_DIAMETER_MM,
        )

    def _cloud_map_placement(
        self, aligner: Any
    ) -> Callable[[float, float], tuple[float, float] | None] | None:
        """How a point of the cloud map lands in this path's frame, or None.

        Positions requested from the robot are in the cloud map's frame
        (`_handle_live_position`): a point goes in as it is, mirrored the
        way those positions are. Otherwise the aligner places it, once it
        has aligned. Shared by the floor plan and the zone overlays, so a
        keep-out zone lands where the rooms under it are drawn.
        """
        if not aligner:
            return None
        if self._position_source == POSITION_SOURCE_REQUEST:
            mirror = getattr(getattr(self._renderer, "_cfg", None), "mirror_x", False) is True

            def place(x: float, y: float) -> tuple[float, float] | None:
                return map_mm_to_view(x, y) if mirror else (x, y)

            return place
        if aligner.aligned:
            umf_to_pose: Callable[[float, float], tuple[float, float] | None] = (
                aligner.umf_to_pose
            )
            return umf_to_pose
        return None

    def _floor_plan(self) -> list[tuple[str | None, list[tuple[float, float]]]]:
        """The rooms of the cloud map, in the frame this path is drawn in.

        ANCHORED TO THE FLOOR PLAN (4.4.0, @frnchfrgg): the path alone
        shows where the robot went, not where that is in the home.

          * Positions requested from the robot are in the cloud map's own
            frame (_handle_live_position), so its rooms go in as they
            are, handed over the way those positions are. No alignment
            is needed. A path that runs through walls says the turn of
            those positions is wrong ("Turn of the live path").
          * A Smart Map robot's own positions are in its frame: the rooms
            come through the aligner, once it has aligned, as the
            keep-out zones over this path do.
          * A 900-series has no cloud map; its areas are drawn already.

        Names only with "Draw room names on the map image", as on the
        rooms map.
        """
        data = (
            getattr(self._config_entry, "runtime_data", None)
            if self._config_entry is not None
            else None
        )
        aligner: Any = getattr(data, "umf_aligner", None)
        if aligner is None or self._renderer is None:
            return []
        polygons = getattr(aligner, "room_polygons_umf", None)
        if not isinstance(polygons, dict) or not polygons:
            return []
        placement = self._cloud_map_placement(aligner)
        if self._position_source == POSITION_SOURCE_REQUEST and placement is not None:
            place = placement
        elif self._position_source == POSITION_SOURCE_POSE and getattr(aligner, "aligned", False) is True:
            def place(x: float, y: float) -> tuple[float, float] | None:
                point = aligner.umf_to_pose(x, y)
                return (float(point[0]), float(point[1])) if point is not None else None
        else:
            return []
        options = getattr(self._config_entry, "options", None)
        labels_on = bool(
            options.get(CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS)
            if isinstance(options, Mapping)
            else DEFAULT_MAP_ROOM_LABELS
        )
        cloud_names = aligner.rid_to_name() if labels_on else {}
        plan: list[tuple[str | None, list[tuple[float, float]]]] = []
        for rid, polygon in polygons.items():
            placed = [place(float(x), float(y)) for x, y in polygon]
            points = [pt for pt in placed if pt is not None]
            if len(points) != len(placed) or len(points) < 3:
                continue
            name: str | None = None
            if labels_on:
                cloud = cloud_names.get(rid)
                name = map_room_label(
                    str(rid), None if cloud == rid else cloud, options or {},
                )
            plan.append((name, points))
        return plan

    def _observe_position_room(self, x: float, y: float, *, frame: str) -> None:
        """Hand the position to room tracking (4.4.0, position_room)."""
        data = (
            getattr(self._config_entry, "runtime_data", None)
            if self._config_entry is not None
            else None
        )
        tracker = getattr(data, "position_room", None)
        if not isinstance(tracker, PositionRoomTracker):
            return
        # ONLY WHILE CLEANING: a drive to the dock, or a wait on it, is
        # no visit to the rooms it passes.
        if self._last_phase != "run":
            return
        # The run's own names, so a zone clean is followed zone by zone.
        mts = getattr(data, "mission_timer_store", None)
        planned = list(getattr(mts, "planned_rooms", None) or [])
        tracker.observe(room_at_position(data, x, y, frame=frame, zones=planned))

    def _observe_turn_candidates(self, x: float, y: float) -> bool:
        """Count, per angle, whether this position lies in a room (4.4.2).

        As the robot answered, before the turn. Only while cleaning, as
        room tracking itself (_observe_position_room). For the mission's
        diagnostics, and per map for "Automatic" (4.5.0b3): True when the
        counts just changed the angle Automatic stands for.
        """
        data = (
            getattr(self._config_entry, "runtime_data", None)
            if self._config_entry is not None
            else None
        )
        if self._last_phase != "run":
            return False
        tried = in_room_by_turn(data, x, y)
        if tried is None:
            return False
        tracker = getattr(data, "position_room", None)
        if isinstance(tracker, PositionRoomTracker):
            tracker.observe_turns(tried)
        learner = getattr(data, "path_turn", None)
        if not isinstance(learner, PathTurnLearner):
            return False
        umf = self._cloud_umf()
        header = auto_position_turn(None, umf)[0]
        return learner.add(turn_map_key(umf, header), tried, nearest_turn_angle(header))

    def _cloud_umf(self) -> Any:
        """The cloud map the coordinator holds, or None."""
        entry = self._config_entry
        coordinator = (
            getattr(getattr(entry, "runtime_data", None), "cloud_coordinator", None)
            if entry is not None
            else None
        )
        return getattr(coordinator, "umf_data", None) if coordinator is not None else None

    @callback
    def _handle_live_position(self, position: Any) -> None:
        """Draw a position requested from the robot (4.3, live_position.py).

        THE LIVE PICTURE ONLY. Unlike _handle_pose(), this does not add
        to _mission_points, so nothing reaches GridStore, the door
        markers or the trajectory store at mission end. For these robots
        those are filled from the cloud's coverage record in the
        aligner's frame; roombapy says the requested frame is the
        shadow's (metres from the dock, x along the docked heading), and
        that has not been compared against a cloud map yet. A wrong
        frame in a persistent store would not wash out.

        IN THE CLOUD MAP'S FRAME, NOT THE DOCK'S (4.3.3). roombapy calls
        the frame the dock's; two i-series on lewis firmware say otherwise.
        @frnchfrgg's path, drawn through the shadow's axis swap and the
        4.3.2 mirror, lay a quarter turn counter-clockwise from his rooms
        map and his coverage (both the cloud map's frame), and only
        seemed to follow the iRobot app because he had turned the app's
        map by exactly that quarter; turned by the map rotation option
        as well, it came out turned twice. @catongates' path, drawn
        through the swap alone, needed a clockwise quarter and a mirror
        to meet his rooms map. Both are the cloud map's own (x, y) gone
        through our swap. So the position is drawn as the rooms map
        draws the cloud map: the picture shows (x, y) and the heading
        as given -- which, through a renderer that mirrors, means
        handing it the mirror image of both.
        """
        if self._renderer is None:
            return
        if reports_local_pose(roomba_reported_state(self.vacuum)):
            # The shadow's own pose is drawn by _handle_pose; two sources
            # in one path would draw a zigzag between them.
            return
        x, y = requested_position_mm(position, None)
        heading = math.degrees(position.theta)
        # Every angle tried before this mission's is applied (4.4.2).
        if self._observe_turn_candidates(x, y) and self._live_position_turn_rad is not None:
            # THE PATH SHOWED ANOTHER TURN (4.5.0b3, @nareso): Automatic
            # follows it now, and the path drawn so far turns with it, as
            # for a changed setting. A fixed angle is not touched.
            self._live_turn_auto_rad = None
            self._sync_live_turn(write_state=False)
        turn = self._live_position_turn()
        # TURNED BACK INTO THE MAP'S OWN FRAME (4.3.4, @frnchfrgg): the
        # robot answers in the map as the iRobot app turned it. The same
        # step the tracker takes (card #38).
        x, y = requested_position_mm(position, turn)
        heading += math.degrees(turn)
        # In the cloud map's frame now, the frame the rooms are in.
        self._observe_position_room(x, y, frame="umf")
        if getattr(getattr(self._renderer, "_cfg", None), "mirror_x", False) is True:
            # map_mm_to_view is its own inverse, and the renderer adds a
            # quarter to the heading of a mirrored frame (see
            # map_renderer.raw_heading_to_view_deg).
            x, y = map_mm_to_view(x, y)
            heading -= 90.0
        self._renderer.add_pose(x, y, heading)
        self._position_source = POSITION_SOURCE_REQUEST
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()

    def _live_position_turn(self) -> float:
        """The turn for this mission's requested positions, in radians.

        Fixed at the mission's first position: a map turned in the app
        during a mission reaches the robot at its next one, and the path
        drawn so far must not turn with the header. Only the user's
        setting turns it afterwards (_sync_live_turn).
        """
        if self._live_position_turn_rad is None:
            self._live_position_turn_rad = self._target_live_turn()
            self._note_live_turn()
        return self._live_position_turn_rad

    def _target_live_turn(self) -> float:
        """The turn "Turn of the live path" asks for now (4.4.1).

        An angle the user set (4.4.0) as it is. "auto" from the cloud map
        the coordinator holds, read once per mission and kept
        (_live_turn_auto_rad), so switching between an angle and auto
        comes back to the same place.
        """
        entry = self._config_entry
        fixed = fixed_live_path_turn(
            getattr(entry, "options", None) if entry is not None else None
        )
        if self._live_turn_auto_rad is None:
            # The header's turn, or what this map's path showed (4.5.0b3).
            self._live_turn_auto_rad = auto_position_turn(
                getattr(getattr(entry, "runtime_data", None), "path_turn", None)
                if entry is not None
                else None,
                self._cloud_umf(),
            )[0]
        if fixed is not None:
            return fixed
        return self._live_turn_auto_rad

    def _take_live_turn(self, saved: Mapping[str, Any]) -> None:
        """The turn a saved path or checkpoint was drawn with (4.4.1).

        None where it was not kept (before 4.4.1): a restored path then
        stays as drawn, and a resumed mission reads the turn again at its
        next position, as 4.4.0 did.
        """
        def _angle(value: Any) -> float | None:
            return (
                float(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else None
            )

        self._live_position_turn_rad = _angle(saved.get("live_turn_rad"))
        self._live_turn_auto_rad = _angle(saved.get("live_turn_auto_rad"))
        self._note_live_turn()

    def _note_live_turn(self) -> None:
        """The drawn path's turn, where the diagnostics (4.4.1) and the
        tracker (card #38) read it."""
        if self._renderer is not None:
            self._renderer.requested_turn_rad = self._live_position_turn_rad
        stream = getattr(
            getattr(self._config_entry, "runtime_data", None), "live_position", None
        )
        if isinstance(stream, LivePositionStream):
            stream.turn_rad = self._live_position_turn_rad

    @callback
    def _sync_live_turn(self, *, write_state: bool = True) -> bool:
        """Turn a requested path drawn under another setting (4.4.1).

        @frnchfrgg changed "Turn of the live path", reloaded, and the path
        stayed as it was: its positions are turned when they arrive and
        kept turned, in the picture and in storage. A setting that only
        reaches the next mission cannot be checked against the floor
        plan, which is the point of having it. So the path drawn so far
        is turned by the difference, about the dock, as the positions
        would have been: back out of the renderer's mirror, turned in the
        cloud map's frame, mirrored again.

        Nothing for a pose path, for no path, or for one restored from
        before 4.4.1, whose turn was not kept. True when it turned.
        """
        applied = self._live_position_turn_rad
        if (
            self._renderer is None
            or self._position_source != POSITION_SOURCE_REQUEST
            or applied is None
        ):
            return False
        target = self._target_live_turn()
        delta = math.atan2(math.sin(target - applied), math.cos(target - applied))
        if abs(delta) < 1e-6:
            return False
        mirror = getattr(getattr(self._renderer, "_cfg", None), "mirror_x", False) is True
        cos_d, sin_d = math.cos(delta), math.sin(delta)

        def _turn(x: float, y: float) -> tuple[float, float]:
            if mirror:
                x, y = map_mm_to_view(x, y)
            x, y = x * cos_d - y * sin_d, x * sin_d + y * cos_d
            if mirror:
                x, y = map_mm_to_view(x, y)
            return x, y

        self._renderer.transform_path(_turn, math.degrees(delta))
        self._live_position_turn_rad = target
        self._note_live_turn()
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        if write_state:
            self.async_write_ha_state()
        return True

    @callback
    def _handle_map_options_changed(self) -> None:
        """Options saved without a reload (4.4.1).

        Map rotation, size and scale move the path and the coverage grid,
        as the rooms map already follows the rotation; "Turn of the live
        path" turns a requested path drawn under another setting; and the
        picture is drawn anew for the options read at render.
        """
        moved = self._apply_canvas_options()
        turned = self._sync_live_turn(write_state=False)
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()
        if (
            (moved or turned)
            and not self._had_cleaning_phase
            and self._config_entry is not None
            and getattr(self._renderer, "has_data", False) is True
        ):
            # A finished path keeps its new place over a restart; a
            # running mission's is saved at its end.
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )

    @callback
    def _handle_dock_recorded(self) -> None:
        """The dock was recorded where the robot stands (@jamd-pt).

        The button moved it on the renderer this map shares. Drawn anew
        now; kept over a restart at once unless a mission is under way,
        whose end saves it with everything else.
        """
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()
        if not self._had_cleaning_phase and self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )

    def _apply_canvas_options(self) -> bool:
        """Map rotation, canvas size and scale, from the options (4.4.1).

        Read once at setup until now, so a saved change turned the rooms
        map and not the path (@frnchfrgg). True when the renderer moved.
        """
        entry = self._config_entry
        options = getattr(entry, "options", None) if entry is not None else None
        if not isinstance(options, Mapping):
            return False
        turns = quarter_turns(options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION))
        grid = getattr(getattr(entry, "runtime_data", None), "grid_store", None)
        if isinstance(grid, GridStore) and grid.quarter_turns % 4 != turns % 4:
            grid.quarter_turns = turns
            # The coverage map draws from the grid and caches its picture.
            async_dispatcher_send(
                self.hass, _SIGNAL_COVERAGE_UPDATED.format(entry.entry_id)
            )
        if not isinstance(self._renderer, MapRenderer):
            return False
        return self._renderer.reconfigure(
            size_px=int(options.get(CONF_MAP_SIZE_PX, DEFAULT_MAP_SIZE_PX)),
            scale=float(options.get(CONF_MAP_SCALE, DEFAULT_MAP_SCALE)),
            quarter_turns=turns,
        )

    def _stretch_since_anchor(self) -> bool:
        """Whether a dock contact has anything to measure: positions
        since the last anchor, or buffered ones."""
        if getattr(self, "_dock_anchor_buffering", False):
            return bool(getattr(self, "_pending_segment_points", None))
        points = getattr(self, "_mission_points", None) or []
        return len(points) > getattr(self, "_last_dock_anchor_index", 0)

    def _last_position_at_dock(self) -> bool:
        """Whether the newest position is within DOCK_POSE_NEAR_MM of
        the dock."""
        if getattr(self, "_dock_anchor_buffering", False):
            points = getattr(self, "_pending_segment_points", None) or []
        else:
            points = getattr(self, "_mission_points", None) or []
        return bool(points) and math.hypot(*points[-1]) <= DOCK_POSE_NEAR_MM

    def _wait_for_dock_pose(self) -> None:
        """A confirmed dock contact with no position from the dock yet
        (4.5.0): resolved by the next position while docked, or after
        DOCK_POSE_WAIT_SECONDS without one."""
        if getattr(self, "_awaiting_dock_pose", False):
            return
        self._awaiting_dock_pose = True
        hass = getattr(self, "hass", None)
        if hass is None:
            return
        self._cancel_dock_pose_timer()
        self._dock_pose_timer = async_call_later(
            hass, DOCK_POSE_WAIT_SECONDS, self._dock_pose_timed_out,
        )

    @callback
    def _dock_pose_timed_out(self, _now: Any) -> None:
        self._dock_pose_timer = None
        if getattr(self, "_awaiting_dock_pose", False):
            self._dock_contact_without_pose()

    def _cancel_dock_pose_timer(self) -> None:
        timer = getattr(self, "_dock_pose_timer", None)
        self._dock_pose_timer = None
        if callable(timer):
            timer()

    def _dock_contact_without_pose(self) -> None:
        """No position from the dock: nothing to measure the stretch
        against, so it stays as measured -- not corrected, not taken as
        carried, not a drift sample."""
        _LOGGER.info(
            "Map: dock contact without a position from the dock; the "
            "stretch since the last one is kept as measured"
        )
        self._resolve_waiting_dock_contact(with_position=False)

    def _resolve_waiting_dock_contact(self, *, with_position: bool) -> None:
        self._awaiting_dock_pose = False
        self._cancel_dock_pose_timer()
        if with_position:
            self._handle_dock_contact_confirmed()
        else:
            if self._dock_anchor_buffering:
                self._mission_points.extend(self._pending_segment_points)
                self._mission_thetas.extend(self._pending_segment_thetas)
            self._dock_anchor_buffering = False
            self._pending_segment_points = []
            self._pending_segment_thetas = []
            self._last_dock_anchor_index = len(self._mission_points)
        ending = getattr(self, "_mission_end_waiting", None)
        self._mission_end_waiting = None
        if ending is not None:
            self._handle_mission_end(ending)

    def _handle_dock_contact_confirmed(self) -> None:
        """v3.2.1 DOCK-ANCHOR — fires once per confirmed dock contact
        (debounced in _on_message), whether the mission is ending or
        just recharging mid-mission (Fall B). See
        Dock_Anchor_Korrektur_Plan.md for the full design.

        Fall A (self._dock_anchor_buffering True): a stuck event
        happened earlier this mission and has not yet been resolved.
        The buffered segment is corrected (interpolated, see
        _interpolate_and_correct_segment) and merged into
        _mission_points/_mission_thetas — rescued instead of discarded.
        dock_theta_baseline is NOT fed from this contact: it followed a
        disturbance, not a clean docking (see RobotProfileStore.
        update_dock_theta_baseline's docstring).

        Fall B (not buffering): a normal, undisturbed dock contact
        (recharge-and-resume, or a clean mission end). No buffering
        needed — directly correct the segment since the last dock
        anchor. This IS a clean contact, so it feeds
        dock_theta_baseline.

        Live-map correction (MapRenderer.replace_range) is a best-effort
        approximation: MapRenderer's own point list can be shorter than
        _mission_points/_pending_segment_points (it silently drops
        implausible-jump points that image.py's unfiltered pose stream
        still recorded) — there is no guaranteed 1:1 index
        correspondence between the two. Replacing MapRenderer's last N
        points (N = corrected segment length) is therefore an
        approximation, not an exact replay; acceptable because rejected
        jumps are rare and the live map is a visual aid, not a data
        source GridStore/RoomSeg/Outline depend on.
        """
        # v3.2.1 DOCK-ANCHOR — defensive belt-and-suspenders: the caller
        # (the dock-contact debounce block) already gates on EPHEMERAL,
        # so this should never actually be reached for a SMART robot in
        # practice — kept anyway so a future refactor that calls this
        # method from a new call site can't silently reintroduce the
        # SMART-robot gap fixed here (see the buffering-entry gate for
        # the full rationale).
        if self._map_capability != MapCapability.EPHEMERAL:
            return
        robot_profile_store = None
        if self._config_entry is not None:
            data = getattr(self._config_entry, "runtime_data", None)
            robot_profile_store = getattr(data, "robot_profile_store", None) if data else None

        dock_theta_baseline = None
        if robot_profile_store is not None and robot_profile_store.dock_theta_baseline_ready:
            dock_theta_baseline = robot_profile_store.dock_theta_baseline

        if self._dock_anchor_buffering:
            segment = self._pending_segment_points
            thetas = self._pending_segment_thetas
            is_clean_contact = False
        else:
            segment = self._mission_points[self._last_dock_anchor_index:]
            thetas = self._mission_thetas[self._last_dock_anchor_index:]
            is_clean_contact = True

        if segment:
            measured_final_pos = segment[-1]
            measured_final_theta = thetas[-1] if thetas else 0.0
            dx, dy, rotation_rad = _compute_dock_correction(
                measured_final_pos, measured_final_theta, dock_theta_baseline,
            )
            # CARRIED, NOT DRIFTED (4.5.0). See MAX_DOCK_CORRECTION_MM.
            # No dock contact verifies where this stretch was: it is kept
            # as measured, for the live picture and the trajectory, and
            # left out of the grid and the areas. Not a drift sample and
            # not a clean docking either.
            if _carried_back(dx, dy, getattr(self, "_picked_up_this_mission", False)):
                self._keep_unverified(segment, thetas)
            else:
                corrected_points = _interpolate_and_correct_segment(
                    segment, dx, dy, rotation_rad,
                    # getattr, not direct access: this entity is also built
                    # via __new__ in places that never run __init__, and a
                    # correction failing on a missing attribute would be a
                    # worse outcome than falling back to the ramp.
                    picked_up=getattr(self, "_picked_up_this_mission", False),
                    # Indices relative to this segment, which starts where
                    # buffering began -- not to the renderer's full list.
                    breaks={
                        i - self._last_dock_anchor_index
                        for i in getattr(self._renderer, "_breaks", set())
                        if i > self._last_dock_anchor_index
                    } if self._renderer else None,
                )
                rotation_deg = math.degrees(rotation_rad)
                n = len(thetas)
                corrected_thetas = [
                    (t + rotation_deg * (i / (n - 1) if n > 1 else 1.0)) % 360.0
                    for i, t in enumerate(thetas)
                ]

                if self._dock_anchor_buffering:
                    self._mission_points.extend(corrected_points)
                    self._mission_thetas.extend(corrected_thetas)
                else:
                    self._mission_points[self._last_dock_anchor_index:] = corrected_points
                    self._mission_thetas[self._last_dock_anchor_index:] = corrected_thetas

                if self._renderer is not None:
                    start_index = max(0, self._renderer.point_count - len(segment))
                    self._renderer.replace_range(start_index, corrected_points)

                if is_clean_contact and robot_profile_store is not None:
                    robot_profile_store.update_dock_theta_baseline(measured_final_theta)

                # v3.2.1 DOCK-ANCHOR — consolidates the old, disconnected
                # _check_dock_drift()-only diagnostic (pure logging, no
                # correction applied) into this single place that now both
                # detects AND corrects. GeometryStore.record_drift() keeps
                # its existing Repair-Issue-triggering behaviour, fed from
                # the SAME correction vector this method just applied.
                if self._config_entry is not None:
                    data = getattr(self._config_entry, "runtime_data", None)
                    geometry_store = getattr(data, "geometry_store", None) if data else None
                    if geometry_store is not None and (dx, dy) != (0.0, 0.0):
                        threshold_exceeded = geometry_store.record_drift(dx, dy)
                        if threshold_exceeded:
                            # v3.2.1 field-fix — self.hass.loop, not
                            # asyncio.get_event_loop(): this callback runs on
                            # roombapy's paho-MQTT thread (see
                            # _handle_mission_end's own "loop = self.hass.loop"
                            # a few lines below for the established pattern),
                            # not the HA event loop thread — get_event_loop()
                            # there is not guaranteed to return the same loop
                            # HA actually runs on.
                            self._config_entry.async_create_task(
                                self.hass, self._trigger_drift_issue_enriched(dx, dy)
                            )
                        # v3.2.1 field-fix — this save call was missing
                        # entirely in the first version: the old
                        # _check_dock_drift block always persisted
                        # geometry_store after recording a drift sample, and
                        # this new mechanism must too, or a HA restart right
                        # after a correction would silently lose the
                        # updated cumulative_drift_mm/recent_drifts_mm.
                        self._config_entry.async_create_task(
                            self.hass, geometry_store.async_save(self.hass, self._config_entry.entry_id)
                        )

        self._dock_anchor_buffering = False
        self._pending_segment_points = []
        self._pending_segment_thetas = []
        self._last_dock_anchor_index = len(self._mission_points)
        # v3.2.1 DOCK-ANCHOR — checkpoint right after a successful
        # resolution too, not just at the stuck event that started
        # buffering. Without this, an HA restart between a correction
        # and the NEXT stuck event would restore the STALE pre-
        # resolution checkpoint — reverting _dock_anchor_buffering back
        # to True with the original, now-superseded pending segment,
        # and losing whatever _mission_points accumulated afterward.
        if self._config_entry is not None and self._had_cleaning_phase:
            self._config_entry.async_create_task(
                self.hass, self._async_save_mission_checkpoint()
            )

    def _keep_unverified(
        self,
        segment: list[tuple[float, float]],
        thetas: list[float],
    ) -> None:
        """Keep a stretch the dock could not verify, marked as such."""
        start = (
            len(self._mission_points)
            if self._dock_anchor_buffering
            else self._last_dock_anchor_index
        )
        if self._dock_anchor_buffering:
            self._mission_points.extend(segment)
            self._mission_thetas.extend(thetas)
        end = len(self._mission_points)
        if end > start:
            ranges = getattr(self, "_unverified_ranges", None)
            if not isinstance(ranges, list):
                ranges = []
                self._unverified_ranges = ranges
            ranges.append([start, end])
        _LOGGER.info(
            "Map: dock contact %.1f m from where the robot measured itself, "
            "with no pickup counted -- carried back, not drift; %d points "
            "kept out of the coverage grid and the areas",
            math.hypot(*(segment[-1] if segment else (0.0, 0.0))) / 1000,
            end - start,
        )

    def _handle_mission_end(self, ending_phase: str = "") -> None:
        """End-of-mission processing. ORDER-SENSITIVE THROUGHOUT.

        READ THIS BEFORE MOVING ANYTHING. Eight releases have patched
        this method, and four of those patches were ordering fixes --
        v2.8.2, and three separate ones in v3.2.1. Each shipped as a
        real bug first.

        The constraints, collected here because they were previously
        discoverable only by reading all fourteen comment blocks below:

          1. Clear the checkpoint BEFORE the "nothing to process"
             early-return. A checkpoint may legitimately hold zero pose
             points, and a checkpoint that survives the return is
             re-salvaged on every HA restart, forever. (v2.8.2)

          2. Feed GridStore BEFORE recomputing room segmentation or the
             outline. Both now derive from GridStore.cells, so they
             need this mission's cells already in it. (v3.2.1)

          3. Record poses into MissionTrajectoryStore BEFORE clearing
             self._mission_points. The store reads the same list
             GridStore just consumed. (v3.2.1)

          4. Dock-drift is handled in _handle_dock_contact_confirmed(),
             which runs BEFORE this method. Do not recompute it here --
             that redundancy existed until v3.2.1 and produced two
             independent drift vectors.

        WHY THIS IS A COMMENT AND NOT STRUCTURE. Splitting these steps
        into named methods was considered and rejected: the
        dependencies do not flow through values but through SEVEN
        shared stores as side effects. A signature cannot express "this
        must run after GridStore already contains the current mission",
        so extraction would move the constraint further from the code
        that depends on it, not closer. The ordering is the contract;
        it needs stating, not hiding.

        The step-order test in test_image.py enforces points 2 and 3.
        """
        # RUNS ON THE EVENT LOOP. This used to be reached from roombapy's
        # paho-MQTT thread, and every coroutine here was scheduled with
        # asyncio.run_coroutine_threadsafe() because hass.async_create_task()
        # is not thread-safe. That has not been true since 4.2: roombapy 2.x
        # runs on aiomqtt and guarantees callbacks run on the loop.
        #
        # The bridge was therefore doing nothing useful and one thing
        # harmful — an exception inside a coroutine scheduled that way is
        # retrieved into a concurrent.futures.Future nobody reads, so
        # Python's "Task exception was never retrieved" never fires and
        # the failure is completely silent. config_entry.async_create_task
        # logs it and is cancelled on unload.
        #
        # NOTE FOR PRIME: roombapy-prime still uses paho and its callbacks
        # DO run on a network thread. Nothing in this class is reached from
        # there (RoombaMapImage is Classic-only; Prime gets PrimeMapImage),
        # but a new Prime callback would need the bridge back.

        # v2.8.2 bug-hunt fix — checkpoint clearing must happen unconditionally,
        # before the "nothing to process" early-return below. A checkpoint can
        # legitimately have empty mission_points (e.g. a stuck event fired
        # before any pose message had ever arrived this mission), and
        # _salvage_orphaned_checkpoint() loads exactly that into
        # self._mission_points before calling this method. With the clear
        # call previously placed after the early-return, that specific
        # checkpoint would never be deleted — it would be reloaded and
        # re-"salvaged" (a no-op) on every subsequent HA restart forever.
        # Store.async_remove() is a safe no-op when nothing is persisted, so
        # this is harmless on the (overwhelmingly common) normal-end path
        # where no checkpoint exists at all.
        if self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, self._async_clear_mission_checkpoint()
            )

        self._refresh_terminal_mission_images()
        if not self._mission_points:
            # A requested path never fills _mission_points (see
            # _handle_live_position), so without this it would be lost on
            # the next restart, when a shadow path is kept. Read through
            # getattr: several tests build this entity without a renderer.
            _renderer_now = getattr(self, "_renderer", None)
            if (
                self._position_source == POSITION_SOURCE_REQUEST
                and _renderer_now is not None
                and _renderer_now.has_data
                and self._config_entry is not None
            ):
                self._config_entry.async_create_task(
                    self.hass, self._async_save_map_state()
                )
            elif (
                _renderer_now is not None
                and not _renderer_now.has_data
                and self._config_entry is not None
                and not reports_local_pose(roomba_reported_state(self.vacuum))
            ):
                # A ROBOT WITHOUT A POSE THAT DREW NOTHING THIS TIME --
                # option off, or it never answered. Its map is the cloud's
                # record of this mission now; a path saved from an earlier
                # one would come back on the next restart and hide it.
                self._config_entry.async_create_task(
                    self.hass, self._async_clear_map_state()
                )
            return

        # v3.2.1 DOCK-ANCHOR — CONSOLIDATED (previously a KNOWN
        # REDUNDANCY, see Dock_Anchor_Korrektur_Plan.md Abschnitt 7
        # Punkt 1). This block used to independently recompute a drift
        # vector via _check_dock_drift() and call record_drift() —
        # exactly what _handle_dock_contact_confirmed() now does, and
        # (since the ordering fix) already does BEFORE this method runs.
        # By the time we reach here, self._mission_points[-1] is already
        # corrected (pulled to ~(0,0)) whenever a dock-anchor correction
        # applied — recomputing drift on that already-corrected point
        # would almost always find nothing (redundant at best). Detection
        # + correction + Repair-Issue-triggering is now solely
        # _handle_dock_contact_confirmed()'s responsibility. What remains
        # genuinely independent — and is kept — is the periodic
        # self-healing check below: it reads geometry_store's own
        # accumulated history, not anything this block itself computes.
        _dock_return = ending_phase in {"charge", "hmPostMsn"}

        if (self._map_capability == MapCapability.EPHEMERAL
                and _dock_return
                and len(self._mission_points) >= 20):
            data = self._config_entry.runtime_data
            if data.geometry_store:
                # v3.1.0 DRIFT-AUTO — self-healing check, independent of
                # this mission's own drift (already handled elsewhere,
                # see above). Recovery uses a lower hysteresis threshold
                # than the trigger, so the issue doesn't flap right at
                # the boundary.
                if data.geometry_store.drift_recovered():
                    self._config_entry.async_create_task(
                        self.hass, self._clear_drift_issue()
                    )
                self._config_entry.async_create_task(
                    self.hass, data.geometry_store.async_save(self.hass, self._config_entry.entry_id)
                )

        # v2.4.2 GS-SMART — accumulate door-crossing markers for SMART robots.
        # SMART robots have no ZoneStore, so gap detection runs directly on
        # the accumulated pose trajectory using the same constants as ZoneStore.
        # Must be an elif so the EPHEMERAL block above (which already calls
        # update_from_midpoints via update_from_mission) does not double-write.
        elif (
            self._map_capability == MapCapability.SMART
            and self._config_entry is not None
            and len(self._mission_points) >= 20
            # Same reason as the grid below: a path in a shifted frame.
            and getattr(self, "_mission_started_on_dock", None) is not False
        ):
            _data = self._config_entry.runtime_data
            if _data.geometry_store:
                _midpoints: list[tuple[float, float]] = []
                _pts = self._mission_points
                for _i in range(len(_pts) - 1):
                    _dist = math.hypot(
                        _pts[_i + 1][0] - _pts[_i][0],
                        _pts[_i + 1][1] - _pts[_i][1],
                    )
                    if _dist > GAP_THRESHOLD_MM and MIN_DOOR_WIDTH_MM <= _dist <= MAX_DOOR_WIDTH_MM:
                        _midpoints.append((
                            (_pts[_i][0] + _pts[_i + 1][0]) / 2.0,
                            (_pts[_i][1] + _pts[_i + 1][1]) / 2.0,
                        ))
                _LOGGER.debug(
                    "Map: SMART path — %d door gap midpoint(s) from %d pose points",
                    len(_midpoints), len(self._mission_points),
                )
                if _midpoints:
                    _data.geometry_store.update_from_midpoints(_midpoints)
                    self._config_entry.async_create_task(
                        self.hass, _data.geometry_store.async_save(self.hass, self._config_entry.entry_id)
                    )

        # Persist renderer state so the map survives an HA restart
        _renderer = self._renderer
        if _renderer and _renderer.has_data:
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )

        # F-EPHEMERAL — Room outline recompute moved AFTER the GridStore
        # update below (v3.2.1 redesign): it now derives directly from
        # GridStore.cells, so it must run once that store already
        # includes this just-finished mission's cells. See the block
        # after "Update GridStore for coverage heatmap".

        # NOT A MISSION THAT STARTED AWAY FROM THE DOCK. Positions count
        # from where a mission starts, so such a mission lands in the grid
        # turned and shifted against every other: a tester's 980 on 27
        # August started off the dock, its whole path turned by about 95
        # degrees, and 23% of the cells it left lay outside his house --
        # two phantom areas that stayed. The live picture still shows it;
        # only what Roomba+ learns from (grid, areas, doors) leaves it out.
        # Unknown (no phase seen before the start) counts as on the dock,
        # as every mission did before.
        _learn_from_mission = (
            getattr(self, "_mission_started_on_dock", None) is not False
        )
        if not _learn_from_mission and self._config_entry is not None:
            _LOGGER.info(
                "Map: mission started away from the dock; not adding it to "
                "the coverage grid or the areas"
            )
            _rt = self._config_entry.runtime_data
            _kept_out = getattr(_rt, "missions_kept_out_of_grid", 0)
            _rt.missions_kept_out_of_grid = (
                _kept_out if isinstance(_kept_out, int) else 0
            ) + 1

        # Update GridStore for coverage heatmap (all pose-capable robots)
        if (
            self._config_entry is not None
            and self._mission_points
            and self._renderer is not None
            and _learn_from_mission
        ):
            _gdata = self._config_entry.runtime_data
            if _gdata.grid_store is not None:
                # L7 (v2.7.0): compute local (weekday, hour) from mission start here
                # so grid_store.py stays HA-free (no homeassistant imports).
                _stuck_wh: tuple[int, int] | None = None
                _stuck_day: int | None = None
                _start_ts = getattr(self, "_mission_start_ts", None)
                if _start_ts:
                    try:
                        _parsed = dt_util.parse_datetime(_start_ts)
                        if _parsed is not None:
                            _local = dt_util.as_local(_parsed)
                            _stuck_wh = (_local.weekday(), _local.hour)
                            _stuck_day = epoch_day(_local.date())
                    except Exception:  # noqa: BLE001
                        pass
                # ANCHOR WHAT THE DOCK COULD NOT VERIFY.
                #
                # Segments before a discontinuity are unverified by the
                # dock measurement, and _interpolate_and_correct_segment
                # deliberately leaves them where they are. They were
                # nonetheless being stamped into the accumulated grid at
                # exactly those unverified positions -- permanently, and
                # invisibly.
                #
                # So this is not a new risk over the status quo: it
                # replaces "stamp at an arbitrary wrong offset" with
                # "stamp at a checked offset, or not at all". Both
                # outcomes beat what happened before.
                #
                # AND NOT WHAT NO DOCK VERIFIED (4.5.0): a stretch after a
                # robot was carried back is kept out (_keep_unverified).
                _learned_runs = _without_ranges(
                    _anchored_runs(
                        self._mission_points,
                        getattr(self._renderer, "_breaks", set()),
                        _gdata.grid_store,
                    ),
                    getattr(self, "_unverified_ranges", []),
                )
                _points_for_grid, _grid_breaks = _run_points(
                    self._mission_points, _learned_runs
                )
                _mission_key = str(getattr(self, "_mission_start_ts", "") or "")
                #: This mission's learned stretches, for the doors (4.5.0).
                _learned_paths = [(
                    _mission_key,
                    [
                        [(x + dx, y + dy) for x, y in self._mission_points[a:b]]
                        for a, b, dx, dy in _learned_runs
                    ],
                )] if _learned_runs else []
            if _gdata.grid_store is not None and _points_for_grid:
                _gdata.grid_store.update_from_mission(
                    _points_for_grid,
                    self._stuck_mission_points,
                    stuck_wh=_stuck_wh,
                    stuck_day=_stuck_day,
                    # v2.9.0 (DISK-FILL) — mark each pose point's actual
                    # swept footprint, not just its single centre cell.
                    # _cfg.robot_diameter_mm is already set correctly per
                    # robot tier (see __init__.py's map_capability-based
                    # selection) — grid_store.py stays HA-free by taking
                    # a plain float here rather than importing the
                    # tier-detection logic itself.
                    # `self._renderer` is checked at the top of this
                    # block, thirty lines up -- far enough that mypy has
                    # lost the narrowing by here. Read through a local
                    # rather than adding a second check for a condition
                    # already excluded.
                    robot_radius_mm=self._renderer._cfg.robot_diameter_mm / 2,
                    # THE RENDERER ALREADY KNOWS WHERE CONTINUITY BROKE.
                    #
                    # Without this the grid fell back to a plain distance
                    # rule (1200 mm), which cannot separate fast driving
                    # at a slow message rate from a small relocalisation
                    # -- the exact ambiguity the self-calibrating
                    # threshold was built to resolve. Passing the marks
                    # replaces a guessed constant with the decision that
                    # was already made against this robot's own stream.
                    #
                    # Index-aligned because nothing is dropped any more:
                    # every pose reaches both _points and _mission_points,
                    # so a break index means the same position in both.
                    # Where stretches were left out or anchored apart
                    # (4.5.0), each learned stretch starts a new run.
                    breaks=_grid_breaks,
                    # A room or zone mission is no evidence about the
                    # rest of the house (4.5.4).
                    whole_home=_mission_was_whole_home(_gdata),
                )
            if _gdata.grid_store is not None:
                # v3.4.0 GS-SMART-COVERAGE — stamp this mission's nMssn as
                # "already fed into GridStore via the live path". Shared
                # watermark with the cloud-backfill path (callbacks.py):
                # whichever path processes a mission first claims it here,
                # so the other path's candidate filter skips it — this is
                # the actual real-pose robots' path, so it runs (and
                # therefore claims the mission) BEFORE any cloud refresh
                # would otherwise re-process the same mission from UMF
                # data. mission_stats comes from IRobotEntity (entity.py).
                _gdata.grid_store.record_processed_nmssn(
                    self.mission_stats.get("nMssn")
                )
                self._config_entry.async_create_task(
                    self.hass, _gdata.grid_store.async_save(self.hass, self._config_entry.entry_id)
                )

                # v3.2.1 FIELD FIX — outline recompute's PURE, synchronous
                # half runs HERE, right after GridStore has this mission's
                # cells, unconditionally (matches the prior always-run
                # behaviour, not gated on room-seg's _recomputed below).
                # Moved out of the async-only path further down: anything
                # reading outline_store.contour_points later in THIS same
                # mission (the freeze-snapshot block below, inside the
                # room-seg branch) needs the fresh value available
                # immediately, not after an async_recompute() coroutine
                # merely gets SCHEDULED as a task -- a scheduled coroutine
                # is not a completed one. Field-
                # confirmed gap: the very first FreezeSnapshotStore
                # snapshot captured outline_points=0 for exactly this
                # reason. Persistence (async_save) still happens further
                # down, unchanged in spirit — see recompute_sync()'s
                # docstring in outline_store.py for the full rationale.
                if (
                    self._map_capability == MapCapability.EPHEMERAL
                    and _gdata.outline_store is not None
                ):
                    _gdata.outline_store.recompute_sync(_gdata.grid_store.cells)

                # ROOM-SEG — recompute room/door segmentation from the
                # just-updated GridStore. EPHEMERAL only (SMART robots get
                # authoritative room data from the cloud already).
                #
                # OFF THE EVENT LOOP (4.5.0). The watershed pipeline took
                # about 0.1 s on a real 980 grid (2,000 cells) and about
                # 1.5 s on a simulated 270 m² home, all of it on the loop:
                # the method was written when it ran on roombapy's MQTT
                # thread, and since roombapy 2.x it does not. What it needs
                # from this mission is read here, synchronously, before
                # the trajectory store records the mission below; the
                # segmentation itself runs in the executor, and the
                # follow-ups (save, naming repair, doors, freeze snapshot)
                # run once it is back.
                if (
                    self._map_capability == MapCapability.EPHEMERAL
                    and _gdata.room_seg_store is not None
                ):
                    _recent_paths = (
                        _gdata.trajectory_store.learned_paths()
                        if _gdata.trajectory_store is not None
                        and hasattr(_gdata.trajectory_store, "learned_paths")
                        else []
                    )
                    self._config_entry.async_create_task(
                        self.hass,
                        self._async_segment_rooms_after_mission(
                            _gdata,
                            unconfirmed_before=len(_gdata.room_seg_store.unconfirmed_rooms),
                            driven_before=_driven_door_ids(_gdata.room_seg_store),
                            # Rooms derived after a single mission come from
                            # the sparsest map the robot will ever produce,
                            # and this algorithm family splits rooms at
                            # unvisited thresholds. On this robot's own
                            # archives: 7 rooms after one mission, 6 after
                            # four, 5 once coverage settled.
                            #
                            # The missions THIS GRID learned from (4.5.0),
                            # not the robot's lifetime count: after the grid
                            # was emptied, that count let the first mission
                            # cut the areas.
                            missions_seen=_missions_learned(_gdata.grid_store),
                            # Which doors a path went through (4.5.0).
                            paths=[*_recent_paths, *_learned_paths],
                            learned_paths=list(_learned_paths),
                        ),
                        name="roomba_plus_room_segmentation",
                    )

                # F-EPHEMERAL — Room outline (v3.2.1 redesign): recompute
                # from the same just-updated GridStore.cells room-seg reads
                # above, unconditionally (not gated on _recomputed — the
                # outline is a cheap pure dict pass, unlike room-seg's
                # watershed pipeline, so there's no cost reason to skip it
                # on missions where segmentation itself didn't change).
                # v3.2.1 — persistence only: the actual recompute (contour
                # points + mission_count) already happened synchronously
                # right after the GridStore update above, unconditionally,
                # so this just needs to save that already-current state —
                # NOT call async_recompute() again, which would recompute
                # (harmless) but ALSO increment mission_count a second
                # time for the same mission (not harmless: would silently
                # double-count mission_count against MIN_MISSIONS_TO_SHOW).
                if (
                    self._map_capability == MapCapability.EPHEMERAL
                    and _gdata.outline_store is not None
                ):
                    self._config_entry.async_create_task(
                        self.hass, _gdata.outline_store.async_save(self.hass, self._config_entry.entry_id)
                    )

                # v3.2.1 — MissionTrajectoryStore: record this mission's raw
                # pose points (same self._mission_points GridStore just
                # consumed above) into the bounded last-N-missions window,
                # BEFORE they're cleared below. Same EPHEMERAL gate as
                # OutlineStore — see mission_trajectory_store.py docstring.
                if (
                    self._map_capability == MapCapability.EPHEMERAL
                    and _gdata.trajectory_store is not None
                ):
                    _gdata.trajectory_store.record_mission(
                        _mission_key, self._mission_points,
                        # Was never passed: every stored trajectory had an
                        # empty `ended_at` (a tester's backup).
                        ended_at=dt_util.now().isoformat(),
                        thetas_deg=self._mission_thetas,
                        # What the grid learned from (4.5.0), so that a
                        # later recompute checks doors against it.
                        learned_runs=[list(r) for r in _learned_runs],
                    )
                    self._config_entry.async_create_task(
                        self.hass, _gdata.trajectory_store.async_save(self.hass, self._config_entry.entry_id)
                    )
                _LOGGER.debug(
                    "GridStore: updated from mission — %d pose pts, %d stuck pts",
                    len(self._mission_points), len(self._stuck_mission_points),
                )

        self._mission_points = []
        self._mission_thetas = []
        self._stuck_mission_points = []
        self._npicks_at_start = None
        self._picked_up_this_mission = False
        self._unverified_ranges = []
        # v3.2.1 DOCK-ANCHOR — mission has now genuinely ended; any
        # still-buffered segment (stuck_and_abandoned, no dock contact
        # ever confirmed) is discarded here, same as the mission-start
        # reset does for the next mission. Harmless to reset both places
        # — whichever fires first for a given mission wins, the other is
        # a no-op on already-empty state.
        self._dock_anchor_buffering = False
        self._pending_segment_points = []
        self._pending_segment_thetas = []
        self._last_dock_anchor_index = 0
        self._dock_contact_streak = 0
        self._dock_contact_first_ts = 0.0
        self._mission_start_ts = None

    def _show_new_rooms(self) -> None:
        """A new picture once the segmentation has come back (4.5.0).

        The mission end already published one, in the same callback that
        used to segment; now the segmentation finishes up to 1.5 s later,
        and the frontend would keep the picture drawn from the old areas
        until some later message (review, 4.5.0).
        """
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self._cache = None
        if self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, _async_send_coverage_signal(self.hass, self._config_entry.entry_id)
            )
        if self.hass is not None and self.entity_id:
            self.async_write_ha_state()

    async def _async_segment_rooms_after_mission(
        self,
        gdata: Any,
        *,
        unconfirmed_before: int,
        driven_before: set[str],
        missions_seen: int | None,
        paths: list[Any],
        learned_paths: list[Any],
    ) -> None:
        """Segment rooms in the executor, then do the follow-ups here.

        See the ROOM-SEG note in _handle_mission_end. Nothing in here may
        fail the mission end, which has already finished: a failed
        segmentation leaves the rooms as they were, and the next mission
        tries again.
        """
        store = gdata.room_seg_store
        try:
            recomputed = await store.async_maybe_recompute(
                self.hass,
                gdata.grid_store.cells,
                missions_seen=missions_seen,
                paths=paths,
            )
        except Exception:  # noqa: BLE001
            robot_logger(_LOGGER, self._config_entry).warning(
                "Roomba+ room segmentation after the mission failed; the "
                "rooms stay as they were", exc_info=True,
            )
            return
        entry_id = self._config_entry.entry_id
        if not recomputed and learned_paths:
            store.note_paths(learned_paths)
        if not recomputed and _driven_door_ids(store) != driven_before:
            # A door driven for the first time: the areas are unchanged,
            # the doors shown are not.
            self._config_entry.async_create_task(
                self.hass, store.async_save(self.hass, entry_id)
            )
            if gdata.geometry_store is not None:
                gdata.geometry_store.update_from_room_seg_store(store)
                self._config_entry.async_create_task(
                    self.hass, gdata.geometry_store.async_save(self.hass, entry_id)
                )
        if not recomputed:
            if _driven_door_ids(store) != driven_before:
                self._show_new_rooms()
            return
        self._show_new_rooms()
        # ROOM-SEG — fire the same naming-wizard Repair Issue ZoneStore
        # used to trigger, only when the count of unconfirmed rooms
        # actually grew (a fresh genuinely-new room was found, not just an
        # existing unconfirmed one persisting across this recompute).
        if len(store.unconfirmed_rooms) > unconfirmed_before:
            self._config_entry.async_create_task(
                self.hass, self._trigger_zone_issue()
            )
        self._config_entry.async_create_task(
            self.hass, store.async_save(self.hass, entry_id)
        )
        # ROOM-SEG — sync GeometryStore's door_markers from the
        # just-recomputed RoomSegStore.doors (the old zone_store gap
        # heuristic was unreliable -- see ROOM_SEGMENTATION_NOTES.md).
        # Only when rooms actually changed.
        if gdata.geometry_store is not None:
            gdata.geometry_store.update_from_room_seg_store(store)
            self._config_entry.async_create_task(
                self.hass, gdata.geometry_store.async_save(self.hass, entry_id)
            )
        # v3.2.1 — FreezeSnapshotStore: count this successful recompute,
        # and if the interval is due, capture the current RoomSeg +
        # Outline state into the immutable backup. A periodic insurance
        # snapshot, not a live mirror; see freeze_snapshot_store.py for
        # the firmware-cutoff rationale.
        if gdata.freeze_snapshot_store is not None:
            gdata.freeze_snapshot_store.note_recompute()
            if gdata.freeze_snapshot_store.due():
                outline_pts = (
                    gdata.outline_store.contour_points
                    if gdata.outline_store is not None
                    else []
                )
                gdata.freeze_snapshot_store.snapshot(
                    [r.to_dict() for r in store.rooms.values()],
                    [d.to_dict() for d in store.doors],
                    outline_pts,
                    dt_util.now().isoformat(),
                )
                self._config_entry.async_create_task(
                    self.hass, gdata.freeze_snapshot_store.async_save(self.hass, entry_id)
                )

    async def _async_save_map_state(self) -> None:
        """Write renderer state to hass.storage after mission end."""
        if not self._renderer:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _map_storage_key(self._config_entry.entry_id),
        )
        # Additive key, no storage version bump: a dump without it is a
        # shadow path, which is all there was before 4.3.
        await store.async_save(
            {
                **self._renderer.dump_state(),
                "position_source": self._position_source,
                # The turn a requested path HAS, and what auto read for
                # its mission (4.4.1): to turn it again when the setting
                # changes. Absent from older dumps, which stay as drawn.
                "live_turn_rad": self._live_position_turn_rad,
                "live_turn_auto_rad": self._live_turn_auto_rad,
                # The mission the map closed (@cburrell16), so that the
                # replay guard (_replays_ended_mission) holds over a
                # restart. Absent from older dumps: the guard stays off.
                "ended_mission_mssn_strt_tm": self._ended_mission_mssn_strt_tm,
                "ended_mission_at": (
                    self._ended_mission_at.isoformat()
                    if self._ended_mission_at is not None
                    else None
                ),
            }
        )
        _LOGGER.debug(
            "Map: saved %d points to storage", self._renderer.point_count
        )

    async def _async_clear_map_state(self) -> None:
        """Remove the saved path (4.3, see _handle_mission_end)."""
        if self._config_entry is None:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _map_storage_key(self._config_entry.entry_id),
        )
        await store.async_remove()

    async def _async_restore_map_state(self) -> None:
        """Load renderer state from hass.storage on startup.

        If no stored state exists, or if it is incompatible, the renderer
        starts blank — nothing crashes, the user just sees an empty map until
        the next mission completes.
        """
        if not self._renderer:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _map_storage_key(self._config_entry.entry_id),
        )
        try:
            data = await store.async_load()
        except Exception as exc:  # noqa: BLE001
            robot_logger(_LOGGER, self._config_entry).warning("Map: failed to load stored state: %s", exc)
            return

        if not data:
            _LOGGER.debug("Map: no stored state found")
            return

        # A REQUESTED PATH WITH THE OPTION SINCE SWITCHED OFF is not
        # restored: the user chose the cloud's record of the last mission,
        # and a restored path would stand in front of it.
        if data.get("position_source") == POSITION_SOURCE_REQUEST and not (
            self._config_entry.options.get(
                CONF_LIVE_POSITION_REQUESTS, DEFAULT_LIVE_POSITION_REQUESTS
            )
        ):
            _LOGGER.debug("Map: requested path not restored, option is off")
            return

        # THE REPLAY GUARD OVER A RESTART (@cburrell16): restored before the
        # first live message, so a robot still repeating the ended mission's
        # `run` does not reset the path restored here.
        self._take_ended_mission(data)
        if self._renderer.restore_state(data):
            self._position_source = (
                POSITION_SOURCE_REQUEST
                if data.get("position_source") == POSITION_SOURCE_REQUEST
                else POSITION_SOURCE_POSE
            )
            if self._position_source == POSITION_SOURCE_REQUEST:
                # ITS TURN, AND THE SETTING SINCE (4.4.1): a reload after
                # changing "Turn of the live path" turns the path too.
                self._take_live_turn(data)
                self._sync_live_turn(write_state=False)
            # Bump image_last_updated so the frontend fetches the restored image
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
            _LOGGER.debug(
                "Map: restored %d points from storage",
                self._renderer.point_count,
            )
        else:
            robot_logger(_LOGGER, self._config_entry).warning("Map: stored state was incompatible, starting blank")

    # ── Mission checkpoint (v2.8.2) ──────────────────────────────────────────
    #
    # Distinct from the renderer's _async_save_map_state()/_async_restore_map_state()
    # above, which only ever runs at a clean mission end. These four methods
    # protect against the case that matters most for a robot with a high
    # mission-failure rate: a mission that gets stuck and never reaches a
    # clean end (HA restart, manual intervention) before that happens.

    async def _async_load_pending_checkpoint(self) -> None:
        """Load a mission checkpoint (if any) at startup.

        Does not apply it yet — self._pending_checkpoint is only resolved
        (resumed or salvaged) once the first live MQTT message arrives and
        we know the robot's current mssnStrtTm/phase. See
        _consume_pending_checkpoint().
        """
        if self._config_entry is None:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MISSION_CHECKPOINT_STORAGE_VERSION,
            _mission_checkpoint_storage_key(self._config_entry.entry_id),
        )
        try:
            data = await store.async_load()
        except Exception as exc:  # noqa: BLE001
            robot_logger(_LOGGER, self._config_entry).warning("Map: failed to load mission checkpoint: %s", exc)
            return
        if data:
            self._pending_checkpoint = data
            _LOGGER.debug(
                "Map: loaded pending mission checkpoint — %d pose pt(s)",
                len(data.get("mission_points", [])),
            )

    def _consume_pending_checkpoint(self) -> None:
        """Resolve self._pending_checkpoint against the first live message.

        Called at most once per entity lifetime — always sets
        self._pending_checkpoint back to None, whichever branch is taken,
        so a checkpoint is either resumed seamlessly (no extra
        process_mission()-style call) or salvaged exactly once. Never both,
        which would double-count the same trajectory data.

        Same mission still running (mssnStrtTm matches) -> resume: restore
        _mission_points/_stuck_mission_points/_mission_start_ts/
        _last_stuck_count and the renderer state, set
        _had_cleaning_phase=True so MissionFlow's start of this mission
        does not reset the restored path.

        v2.8.2 bug-hunt fix — deliberately does NOT also require
        current_phase to be an actively-cleaning phase. mssnStrtTm matching
        already proves this is the same physical mission (980/900-series
        firmware does not reset it mid-mission); requiring CLEANING_PHASES
        on top of that meant landing on an ordinary inter-room transition
        blip (current_phase == "charge"/"hmPostMsn", not yet confirmed as a
        genuine end) as the very first post-restart message would wrongly
        treat a still-running mission as ended and salvage it — fragmenting
        one continuous mission into an orphaned piece plus a fresh restart,
        exactly the kind of fragmentation this whole feature exists to
        prevent. Resuming unconditionally on a mssnStrtTm match instead lets
        the end decide: MissionFlow's, if it opens the mission; otherwise
        _end_resumed_mission_if_over, when the robot reports it over (with
        the real ending phase, for dock-return/drift detection).

        Otherwise (different mission already started, or mssnStrtTm absent
        from either side) -> orphaned -> salvage once through the same
        store-feeding logic a normal mission end uses, so the data isn't
        silently lost.
        """
        checkpoint = self._pending_checkpoint
        self._pending_checkpoint = None
        if checkpoint is None:
            return

        # ALREADY PROCESSED (4.3.2). A checkpoint can outlive the end of
        # its mission; resumed or salvaged, its end was then processed a
        # second time -- the maintainer's 980 stored 2 October twice,
        # identical to the point, and fed it to the grid twice. A mission
        # the trajectory store already holds is done: the leftover goes.
        if self._checkpoint_already_recorded(checkpoint):
            _LOGGER.debug(
                "Map: checkpoint of %s was already processed; discarded",
                checkpoint.get("mission_start_ts"),
            )
            if self._config_entry is not None:
                self._config_entry.async_create_task(
                    self.hass, self._async_clear_mission_checkpoint()
                )
            return

        live_mssn_strt_tm = (
            (self.vacuum_state.get("cleanMissionStatus") or {}).get("mssnStrtTm") or 0
        )
        checkpoint_mssn_strt_tm = checkpoint.get("mssn_strt_tm") or 0

        same_mission_still_active = (
            bool(live_mssn_strt_tm)
            and bool(checkpoint_mssn_strt_tm)
            and live_mssn_strt_tm == checkpoint_mssn_strt_tm
        )

        if same_mission_still_active:
            self._mission_points = list(checkpoint.get("mission_points", []))
            self._mission_thetas = list(checkpoint.get("mission_thetas", []))
            self._stuck_mission_points = list(checkpoint.get("stuck_mission_points", []))
            self._mission_start_ts = checkpoint.get("mission_start_ts")
            self._mission_started_on_dock = _checkpoint_on_dock(checkpoint)
            self._mission_checkpoint_mssn_strt_tm = live_mssn_strt_tm
            self._had_cleaning_phase = True
            # MissionFlow decides the end of a mission it opened. One it
            # never opened (Home Assistant came back while the robot was
            # stuck, and it was then sent home) only the map knows of
            # (_end_resumed_mission_if_over).
            flow = self._mission_flow()
            self._resumed_outside_flow = not (flow is not None and flow.in_mission)
            self._resumed_end_streak = 0
            # v2.8.2 bug-hunt fix — see _async_save_mission_checkpoint()
            # docstring for why this must be restored, not left at the
            # post-__init__ default of 0.
            self._last_stuck_count = checkpoint.get("last_stuck_count", 0)
            # v3.2.1 DOCK-ANCHOR — restore the full buffering state, not
            # just a boolean: a stuck event before the HA restart must
            # resume with its buffered segment intact, not silently lose
            # it (which discarding it here would do — worse than the old
            # flag-only version, which at least didn't have data to lose).
            self._dock_anchor_buffering = checkpoint.get("dock_anchor_buffering", False)
            self._pending_segment_points = list(checkpoint.get("pending_segment_points", []))
            self._pending_segment_thetas = list(checkpoint.get("pending_segment_thetas", []))
            self._last_dock_anchor_index = checkpoint.get("last_dock_anchor_index", 0)
            self._unverified_ranges = _checkpoint_ranges(checkpoint)
            renderer_state = checkpoint.get("renderer_state")
            if self._renderer is not None and renderer_state:
                self._renderer.restore_state(renderer_state)
            # This mission's turn, not the last finished path's (4.4.1).
            self._take_live_turn(checkpoint)
            _LOGGER.debug(
                "Map: resumed mission from checkpoint after restart — "
                "%d pose pt(s), %d stuck pt(s)",
                len(self._mission_points), len(self._stuck_mission_points),
            )
        else:
            _LOGGER.debug(
                "Map: checkpoint orphaned (mission ended or changed while "
                "HA was down) — salvaging %d pose pt(s)",
                len(checkpoint.get("mission_points", [])),
            )
            self._salvage_orphaned_checkpoint(checkpoint)

    def _checkpoint_already_recorded(self, checkpoint: Mapping[str, Any]) -> bool:
        """Whether the trajectory store already holds this checkpoint's
        mission. Without a trajectory store (Smart Map robots) or a start
        time, nothing can be said: False."""
        key = checkpoint.get("mission_start_ts")
        if not key or self._config_entry is None:
            return False
        store = getattr(
            getattr(self._config_entry, "runtime_data", None), "trajectory_store", None
        )
        has = getattr(store, "has_mission", None)
        # `is True`: only a real answer counts, not a stand-in object.
        return callable(has) and has(str(key)) is True

    def _salvage_orphaned_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        """Process an orphaned checkpoint exactly once via _handle_mission_end().

        Reuses _handle_mission_end() directly by temporarily loading the
        checkpoint's data into self._mission_points etc. — safe because at
        this point (entity just started, before the current message's own
        phase-transition handling has run) those attributes are still at
        their fresh __init__ defaults. _handle_mission_end() always clears
        them back to empty/None at the end and also deletes the now
        -consumed checkpoint file, so no explicit cleanup is needed here.

        ending_phase="" — matching the existing stuck-and-abandoned
        ("stop") case, since we don't actually know whether this mission
        made it back to the dock before HA went down. _dock_return inside
        _handle_mission_end() is False for any phase outside
        {"charge", "hmPostMsn"}, so drift detection is correctly skipped.
        """
        self._mission_points = list(checkpoint.get("mission_points", []))
        self._mission_thetas = list(checkpoint.get("mission_thetas", []))
        self._stuck_mission_points = list(checkpoint.get("stuck_mission_points", []))
        self._mission_start_ts = checkpoint.get("mission_start_ts")
        self._mission_started_on_dock = _checkpoint_on_dock(checkpoint)
        self._unverified_ranges = _checkpoint_ranges(checkpoint)
        renderer_state = checkpoint.get("renderer_state")
        if self._renderer is not None and renderer_state:
            self._renderer.restore_state(renderer_state)
        self._take_live_turn(checkpoint)
        self._handle_mission_end(ending_phase="")

    async def _async_save_mission_checkpoint(self) -> None:
        """Persist the in-progress mission so a stuck-then-interrupted
        mission doesn't silently lose its accumulated exploration data.

        Idempotent — safe to call repeatedly during the same mission (e.g.
        on every stuck event); each call overwrites the previous checkpoint
        for this config entry in place. Does NOT feed ZoneStore/GeometryStore
        /GridStore/OutlineStore — those still only run once, at a genuine
        mission end (normal or salvaged), to avoid double-counting.
        """
        if self._config_entry is None:
            return
        # READ AFTER THE CURRENT MESSAGE, NOT DURING IT (4.3.2). Tasks
        # start eagerly, so this body used to run inside the very
        # message that confirmed dock contact -- and copied the full
        # path a moment before the same message ended the mission and
        # deleted the checkpoint. Two writes to one file, unordered: the
        # copy could outlive the delete. Yielding once lets the message
        # finish; a mission it ended leaves nothing to write.
        await asyncio.sleep(0)
        if self._mission_start_ts is None and not self._mission_points:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MISSION_CHECKPOINT_STORAGE_VERSION,
            _mission_checkpoint_storage_key(self._config_entry.entry_id),
        )
        await store.async_save({
            "mssn_strt_tm": self._mission_checkpoint_mssn_strt_tm,
            "mission_points": list(self._mission_points),
            "mission_thetas": list(self._mission_thetas),
            "stuck_mission_points": list(self._stuck_mission_points),
            "mission_start_ts": self._mission_start_ts,
            "started_on_dock": getattr(self, "_mission_started_on_dock", None),
            "renderer_state": self._renderer.dump_state() if self._renderer else None,
            # The turn this mission's requested positions get (4.4.1): a
            # resumed mission goes on with it, not with the turn of the
            # last finished path restored at startup.
            "live_turn_rad": getattr(self, "_live_position_turn_rad", None),
            "live_turn_auto_rad": getattr(self, "_live_turn_auto_rad", None),
            # v2.8.2 bug-hunt fix — without this, a resumed mission would
            # see _last_stuck_count reset to its __init__ default of 0 (the
            # whole entity object is recreated on HA restart), so the very
            # next bbrun message with the robot's already-known nStuck count
            # would look like a brand-new stuck event (n > 0) and append a
            # spurious duplicate marker to _stuck_mission_points.
            "last_stuck_count": self._last_stuck_count,
            # v3.2.1 DOCK-ANCHOR — without this, a resumed mission after
            # an HA restart would lose an in-progress buffered segment
            # entirely (worse than the old flag-only version, which at
            # least had no data to lose) — a stuck event followed
            # immediately by an HA restart would silently discard
            # everything recorded since, instead of resuming buffering
            # and still being able to correct it at the next dock
            # contact.
            "dock_anchor_buffering": self._dock_anchor_buffering,
            "pending_segment_points": list(self._pending_segment_points),
            "pending_segment_thetas": list(self._pending_segment_thetas),
            "last_dock_anchor_index": self._last_dock_anchor_index,
            "unverified_ranges": [
                list(r) for r in getattr(self, "_unverified_ranges", [])
            ],
        })
        _LOGGER.debug(
            "Map: saved mission checkpoint — %d pose pt(s), %d stuck pt(s)",
            len(self._mission_points), len(self._stuck_mission_points),
        )

    async def _async_clear_mission_checkpoint(self) -> None:
        """Delete the mission checkpoint — it is now redundant.

        Called from _handle_mission_end(), which covers both a normal
        mission end (the authoritative, complete processing just ran) and
        a salvage call (the checkpoint was just consumed and fed through
        the same method).
        """
        if self._config_entry is None:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MISSION_CHECKPOINT_STORAGE_VERSION,
            _mission_checkpoint_storage_key(self._config_entry.entry_id),
        )
        await store.async_remove()

    async def _trigger_zone_issue(self) -> None:
        # `helpers.issue_registry`, NOT `components.repairs`.
        # `async_create_issue` and `IssueSeverity` live in the helper;
        # the components module has neither, so this raised
        # AttributeError and the zones-need-naming prompt never
        # appeared. Every other repair issue in this integration imports
        # the helper.
        from homeassistant.helpers import issue_registry as ir
        # One per robot (4.6.12): with a shared id the second robot's
        # new rooms replaced the first robot's notice.
        ir.async_create_issue(
            self.hass, DOMAIN, f"zones_need_naming_{self._config_entry.entry_id}",
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="zones_need_naming",
            translation_placeholders={"name": self._config_entry.title},
        )

    async def _trigger_drift_issue_enriched(self, dx: float, dy: float) -> None:
        """F6d -- fire the map_drift_detected event with bearing/magnitude
        enrichment. v3.5.0 Repairs redesign: demoted from Repair Issue to
        event — DRIFT-AUTO's own self-healing design already treats this as
        transient (see drift_recovered() below), which fits an event/
        Logbook model better than a persistent, must-dismiss Repair."""
        from .repairs import async_enrich_drift_issue
        await async_enrich_drift_issue(self.hass, self._config_entry, dx=dx, dy=dy)

    async def _clear_drift_issue(self) -> None:
        """v3.1.0 DRIFT-AUTO — self-healing: re-arm the map_drift_detected
        event once the recent drift window's mean has dropped back under
        the recovery threshold, so the next fresh occurrence fires again.
        """
        from .repairs import _disarm
        _disarm(self._config_entry.entry_id, "map_drift_detected")

    @staticmethod
    def _blank_image() -> bytes:
        from PIL import Image
        img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


class RoombaCoverageImage(IRobotEntity, ImageEntity):
    """GridStore occupancy grid heatmap — updated at mission end.

    F9 — renders the EMA-weighted GridStore as a PNG heatmap.
    Dark blue = high EMA (frequently visited), light = rarely visited,
    red overlay = stuck hotspot cells.

    EMA diagnostic attributes are exposed during the v2.2 validation period
    to allow users and developers to verify constants are appropriate for their
    cleaning frequency.

    Gate: registered only when data.grid_store is not None (controlled by
    __init__.py — only for map_capability != NONE with map enabled).
    """

    _attr_translation_key = "coverage_map"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_content_type = "image/png"

    def __init__(
        self,
        roomba: Any,
        blid: str,
        grid_store: GridStore,
        config_entry: RoombaConfigEntry,
    ) -> None:
        IRobotEntity.__init__(self, roomba, blid)
        self._cache: bytes | None = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)

        self._grid_store = grid_store
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_coverage_map"
        self._attr_image_last_updated: dt_datetime = dt_util.now(
            datetime.timezone.utc
        )

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        # v2.6.3 E — listen for GridStore update signal from RoombaMapImage.
        # RoombaMapImage fires the signal after every successful mission end so
        # the frontend knows to re-fetch the coverage image.
        @callback
        def _on_gridstore_updated() -> None:
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
            self._cache = None
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                _SIGNAL_COVERAGE_UPDATED.format(self._config_entry.entry_id),
                _on_gridstore_updated,
            )
        )

    async def async_image(self) -> bytes | None:
        rendered = await self.hass.async_add_executor_job(
            self._grid_store.render_heatmap
        )
        if rendered is None:
            return self._blank_image()
        return rendered

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """EMA diagnostic attributes — exposed during v2.2 validation period."""
        bbox = self._grid_store.bounding_box_mm()
        return {
            "cell_size_mm":      CELL_SIZE_MM,
            "decay":             DECAY,
            "visit_increment":   VISIT_INCREMENT,
            "cell_count":        self._grid_store.cell_count,
            "stuck_event_count": self._grid_store.stuck_event_count,
            "x_min_mm":          bbox[0] if bbox else None,
            "x_max_mm":          bbox[1] if bbox else None,
            "y_min_mm":          bbox[2] if bbox else None,
            "y_max_mm":          bbox[3] if bbox else None,
            # The frame the image is drawn in, which the bounding box
            # above is not: the picture is square (4.2.19, I10).
            "render_extent_mm":  self._grid_store.render_extent_mm(),
            # ALWAYS THE ROBOT'S FRAME (card I18): the grid takes the
            # robot's own positions, and on a robot without them the
            # cloud coverage turned into that frame by the alignment.
            # Requested positions never reach it.
            "frame":             FRAME_POSE,
            "last_mission_end":  self._attr_image_last_updated.isoformat()
                                 if self._attr_image_last_updated else None,
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state

    def on_message(self, json_data: dict[str, Any]) -> None:
        """React to MQTT state changes.

        GridStore updates and image_last_updated bumps are handled via the
        _SIGNAL_COVERAGE_UPDATED dispatcher signal (fired by RoombaMapImage
        after each mission end). This callback only triggers HA state refresh
        so the entity stays responsive to phase changes on the dashboard.
        """
        state = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(state):
            return
        self.vacuum_state = roomba_reported_state(self.vacuum)
        self.schedule_update_ha_state()

    @staticmethod
    def _blank_image() -> bytes:
        """Return a transparent 400×400 PNG when no grid data exists yet."""
        try:
            from PIL import Image
            img = Image.new("RGBA", (400, 400), (255, 255, 255, 0))
        except ImportError:
            # Pillow absent — return minimal valid PNG (1×1 transparent)
            import base64
            return base64.b64decode(
                b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVQI12NgAAIABQ"
                b"AABjkB6QAAAABJRU5ErkJggg=="
            )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


# v2.3.0 Step 5b — Issue #14 ──────────────────────────────────────────────────





def floor_plan_label(
    region_id: str, cloud_name: str | None, options: Mapping[str, Any], pmap_id: str
) -> str:
    """The text a floor plan writes into a room (4.5.4).

    The map's own name for it; else a name typed into the naming notice
    FOR THIS MAP; else its number. Aliases and older labels are keyed by
    room number alone, and room numbers repeat across maps, so on a
    floor plan of another map they could name the wrong room.
    """
    if cloud_name and cloud_name != region_id:
        return cloud_name
    zone_data = options.get("smart_zone_data") or {}
    entry = zone_data.get(region_id) if isinstance(zone_data, dict) else None
    if isinstance(entry, dict) and entry.get("pmap_id") == pmap_id and entry.get("name"):
        return str(entry["name"])
    return region_id


class RoombaFloorPlanImage(IRobotEntity, ImageEntity):
    """The floor plan of one stored Smart Map: rooms and names (4.5.4).

    @molnarpeterhu (i7+, "Ground Floor" and "Upstairs") asked for each
    map as its own lasting picture. The rooms map shows one map at a time
    and moves with the robot; this one stays on its map.

    Drawn as the rooms map draws before it is aligned: in the map's own
    frame, without the robot, the cleaning path or obstacles, so nothing
    on it depends on where the robot is. Created disabled.
    """

    _attr_content_type = "image/png"
    _attr_translation_key = "floor_plan"
    _attr_entity_category = None
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
        *,
        pmap_id: str,
        map_name: str,
    ) -> None:
        IRobotEntity.__init__(self, roomba, blid)
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)
        self._config_entry = config_entry
        self._pmap_id = pmap_id
        self._map_name = map_name
        self._attr_unique_id = f"{self.robot_unique_id}_floor_plan_{pmap_id}"
        self._attr_translation_placeholders = {"map": map_name}
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)
        self._shown_version: str | None = None
        self._room_count: int | None = None
        self._render_key: tuple[Any, ...] | None = None
        self._render_png: bytes | None = None

    def _cloud(self) -> Any:
        runtime = getattr(self._config_entry, "runtime_data", None)
        return getattr(runtime, "cloud_coordinator", None)

    def _version(self) -> str | None:
        cloud = self._cloud()
        return cloud.floor_plan_version(self._pmap_id) if cloud is not None else None

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        self._shown_version = self._version()
        cloud = self._cloud()
        if cloud is not None:
            self.async_on_remove(cloud.async_add_listener(self._on_cloud_update))

        # Room names, rotation, walls and doors are options; a change of
        # one has no reload behind it.
        async def _on_options_updated(_hass: HomeAssistant, _entry: Any) -> None:
            self._picture_changed()

        self.async_on_remove(self._config_entry.add_update_listener(_on_options_updated))

    @callback
    def _picture_changed(self) -> None:
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self._cache = None
        self.async_write_ha_state()

    @callback
    def _on_cloud_update(self) -> None:
        """A new version of this map is a new picture; anything else in the
        cloud's answer is not."""
        version = self._version()
        if version != self._shown_version:
            self._shown_version = version
            self._picture_changed()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # Cloud entity — no MQTT updates

    @property
    def available(self) -> bool:
        """Unavailable once the account no longer lists the map; the entity
        is removed at the next setup."""
        return self._version() is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "map_name": self._map_name,
            "map_version": self._shown_version,
            "room_count": self._room_count,
        }

    async def async_image(self) -> bytes | None:
        cloud = self._cloud()
        if cloud is None:
            return None
        plan = await cloud.async_floor_plan(self._pmap_id)
        if not plan:
            return None
        return await self.hass.async_add_executor_job(self._render, plan)

    def _render(self, plan: dict[str, Any]) -> bytes | None:
        """CPU-bound; runs in the executor."""
        polygons, names = umf_room_layout(plan["points2d"], plan["regions"])
        self._room_count = len(polygons)
        if not polygons:
            return None
        options = self._config_entry.options
        labels = {
            str(rid): floor_plan_label(str(rid), names.get(rid), options, self._pmap_id)
            for rid in polygons
        }
        turns = quarter_turns(options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION))
        wall_mm, door_mm = _wall_and_door_mm(options)
        key = (
            plan.get("version_id"), tuple(sorted(labels.items())), turns, wall_mm, door_mm,
        )
        if key == self._render_key and self._render_png is not None:
            return self._render_png
        png = render_floor_plan_png(polygons, labels, options)
        self._render_key = key
        self._render_png = png
        return png










#: Seconds between two writes of the rooms map for a new robot position.
POSITION_WRITE_SEC = 2.0


class RoombaRoomsImage(IRobotEntity, ImageEntity):
    """Static room-layout image for xiaomi-vacuum-map-card room selection.

    Renders UmfAligner room polygons onto a dark canvas using Pillow directly —
    no MapRenderer dependency. calibration and rooms attributes use the same
    local to_px() transform as the render so pixel coordinates are consistent.

    Distinct from RoombaMapImage (cleaning history + keepout overlay).
    Preferred source for xiaomi-vacuum-map-card configuration.
    """

    _unrecorded_attributes = MAP_ATTRIBUTES_NOT_RECORDED

    _attr_content_type    = "image/png"
    _attr_translation_key = "rooms_map"
    _attr_entity_category = None

    def __init__(
        self,
        roomba: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
    ) -> None:
        IRobotEntity.__init__(self, roomba, blid)
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_rooms_map"
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)

        # Persisted transform parameters for calibration_points consistency
        self._last_x_min: float = 0.0
        self._last_x_max: float = 1.0
        self._last_y_min: float = 0.0
        self._last_y_max: float = 1.0
        self._last_size:  int   = 600
        #: The quarter turns the last render was drawn with (4.3.3).
        self._last_turns: int   = 0
        # Guard: do not expose calibration/rooms until at least one render has
        # set the transform parameters correctly (avoids wrong coords at startup).
        self._rendered_once: bool = False

        # ZONE-LAYER-CACHE (v2.9.0): room polygons only change on map retrain
        # (new pmap_version_id) or alignment-state transitions — re-running
        # the full PIL render on every async_image() call (every frontend
        # poll/refresh) was wasted work the overwhelming majority of the time.
        # Cache key captures everything that affects the rendered output;
        # _last_x_min/_max/_y_min/_y_max/_last_size are restored from the
        # cache entry too, since other code (calibration_points, _to_px_last)
        # depends on them matching whatever PNG was actually returned.
        self._room_render_cache_key: tuple[Any, ...] | None = None
        self._room_render_cache: dict[str, Any] | None = None
        #: A 900-series' own layout as attributes (_refresh_local_attributes).
        self._local_attrs: dict[str, Any] | None = None
        #: The pending write of a new robot position (_robot_moved).
        self._position_write: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        # Prime the render immediately on startup so the image and attributes
        # are ready before the frontend first requests them.
        # Aligned path: calibration + rooms attributes populated.
        # Fallback path: UMF-space render visible even before alignment.
        data = self._config_entry.runtime_data
        if data.umf_aligner and data.umf_aligner.room_polygons_umf:
            await self.hass.async_add_executor_job(self._render_rooms_png)

        if getattr(data, "map_capability", None) == MapCapability.EPHEMERAL:
            await self._async_refresh_local_attributes()

        @callback
        def _on_mission_images_updated() -> None:
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
            self._cache = None
            if getattr(self._config_entry.runtime_data, "map_capability", None) != MapCapability.EPHEMERAL:
                self.async_write_ha_state()
                return
            self._config_entry.async_create_background_task(
                self.hass,
                self._async_write_with_local_attributes(),
                name="roomba_plus_rooms_map_attributes",
            )

        # A NAME TYPED INTO THE NAMING NOTICE IS AN OPTIONS CHANGE, with
        # no reload behind it. Without a new timestamp the frontend keeps
        # the picture it has, and the name would only appear after the
        # next mission.
        async def _on_options_updated(_hass: HomeAssistant, _entry: Any) -> None:
            _on_mission_images_updated()

        self.async_on_remove(self._config_entry.add_update_listener(_on_options_updated))

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                _SIGNAL_COVERAGE_UPDATED.format(self._config_entry.entry_id),
                _on_mission_images_updated,
            )
        )

        # The robot's position for cards that draw it here (4.9.2): asked
        # for on a Smart Map robot, published by the others (on_message).
        live = getattr(data, "live_position", None)
        if isinstance(live, LivePositionStream):
            self.async_on_remove(live.add_listener(lambda _position: self._robot_moved()))
        self.async_on_remove(self._forget_position_write)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # The picture follows the cloud, not the messages

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Nothing but the robot's own position matters here."""
        reported = (json_data.get("state") or {}).get("reported") or {}
        if self.enabled and "pose" in reported:
            self._robot_moved()

    @callback
    def _robot_moved(self) -> None:
        """Write the new position, at most every POSITION_WRITE_SEC: the
        attributes carry the whole map, and a robot moves all the time.
        The last position is written in any case."""
        if self._position_write is None:
            self._position_write = async_call_later(
                self.hass, POSITION_WRITE_SEC, self._write_position
            )

    @callback
    def _write_position(self, _now: Any) -> None:
        self._position_write = None
        self.async_write_ha_state()

    @callback
    def _forget_position_write(self) -> None:
        if self._position_write is not None:
            self._position_write()
            self._position_write = None

    def _refresh_local_attributes(self) -> None:
        """The 900-series' layout and its attributes, worked out here, in
        the executor, for extra_state_attributes to hand out (4.9.0,
        review 4.8 C9). The layout and the room outlines took the event
        loop on every state write."""
        source = self._layout_source()
        self._local_attrs = (
            self._local_attributes(source[1])
            if source is not None and source[0] == LAYOUT_SOURCE_LOCAL
            else None
        )

    async def _async_refresh_local_attributes(self) -> None:
        """Rework the local attributes in the executor. A layout that
        fails leaves the picture: on adding too (review S9), where it
        failed the whole entity."""
        try:
            await self.hass.async_add_executor_job(self._refresh_local_attributes)
        except Exception:  # noqa: BLE001 - the picture still updates
            _LOGGER.warning(
                "Roomba+ rooms map: the room layout could not be worked out",
                exc_info=True,
            )

    async def _async_write_with_local_attributes(self) -> None:
        """Rework the local attributes, then write the state."""
        await self._async_refresh_local_attributes()
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """Render room polygons from UmfAligner onto a dark canvas."""
        return await self.hass.async_add_executor_job(self._render_rooms_png)

    async def async_naming_image(self) -> bytes | None:
        """The rooms map with every room labelled, for the naming form.

        The form asks for names by number, so the picture above it must
        carry the numbers whatever "Draw room names on the map image" is
        set to: an unnamed room shows its number, a named one its name.
        """
        return await self.hass.async_add_executor_job(
            functools.partial(self._render_rooms_png, force_labels=True)
        )

    def _render_rooms_png(self, *, force_labels: bool = False) -> bytes:
        """CPU-bound render — called via async_add_executor_job.

        Two rendering modes:
        - Aligned (aligner.aligned=True): polygons in pose-space coordinates.
          calibration/rooms attributes are populated. Full xiaomi-card support.
        - Fallback (room_polygons_umf present but not aligned): polygons rendered
          directly in UMF-space coordinates. Image is visible immediately after
          install without requiring missions. calibration/rooms attributes are
          NOT set in this mode — xiaomi-card alignment pending. The image shows
          correct room shapes but may be rotated/mirrored vs. robot orientation.
          Once alignment succeeds (after 2+ missions), the aligned path takes over.
        """
        if self._config_entry is None:
            return self._blank_png()
        source = self._layout_source()
        if source is not None and source[0] == LAYOUT_SOURCE_LOCAL:
            self._local_attrs = self._local_attributes(source[1])
            return self._render_local_png(source[1], force_labels=force_labels)
        self._local_attrs = None
        data    = self._config_entry.runtime_data
        aligner = data.umf_aligner
        if not aligner:
            return self._no_layout_png()

        polygons_umf = aligner.room_polygons_umf
        if not polygons_umf:
            return self._no_layout_png()

        aligned = aligner.aligned

        # THE LABELS ARE PART OF THE PICTURE, so they are part of the cache
        # key. Keyed on the map version alone, switching "Draw room names"
        # on -- or naming a zone -- changed nothing on screen until the map
        # itself changed.
        labels: dict[str, str] = {}
        if force_labels or self._config_entry.options.get(
            CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS
        ):
            cloud_names = aligner.rid_to_name()
            for rid in polygons_umf:
                cloud = cloud_names.get(rid)
                # rid_to_name() falls back to the id itself for a region
                # without a name; that is no name.
                if cloud == rid:
                    cloud = None
                labels[str(rid)] = map_room_label(str(rid), cloud, self._config_entry.options)

        # ZONE-LAYER-CACHE (v2.9.0): room polygons are identical between
        # calls unless the map was retrained (pmap_version_id changes) or
        # alignment state flipped (fallback → aligned after enough missions).
        # Restore both the cached PNG and the transform parameters it was
        # computed with — calibration_points/_to_px_last depend on them
        # matching the returned image exactly.
        # TURNED AS THE OTHER PICTURES ARE (4.3.3): the map rotation
        # option turned the path and the coverage and left this one as it
        # was (@frnchfrgg), so the three no longer matched.
        turns = quarter_turns(
            self._config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        wall_mm, door_mm = _wall_and_door_mm(self._config_entry.options)
        cache_key = (
            aligner.pmap_version_id, aligned, tuple(sorted(labels.items())), turns,
            wall_mm, door_mm,
        )
        # Known limitation: this assumes umf_to_pose()'s rotation/translation
        # is stable for a given pmap_version_id once aligned=True is reached.
        # If a later alignment run meaningfully refines the transform for the
        # same map (not currently expected to happen, but not structurally
        # prevented either), the cached image would be stale until the next
        # map retrain changes pmap_version_id. Matches the scope agreed for
        # ZONE-LAYER-CACHE: invalidate on map retrain, not on every render.
        if (
            self._room_render_cache_key == cache_key
            and self._room_render_cache is not None
        ):
            cached = self._room_render_cache
            self._last_x_min = cached["x_min"]
            self._last_x_max = cached["x_max"]
            self._last_y_min = cached["y_min"]
            self._last_y_max = cached["y_max"]
            self._last_size  = cached["size"]
            self._last_turns = turns
            if aligned:
                self._rendered_once = True
            else:
                self._rendered_fallback = True
            return bytes(cached["png"])



        if aligned:
            # Pose-space path: transform UMF → pose coordinates
            all_coords: list[tuple[float, float]] = []
            for poly_umf in polygons_umf.values():
                for pt in poly_umf:
                    p = aligner.umf_to_pose(*pt)
                    if p:
                        all_coords.append(p)

            def resolve_poly(poly_umf: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
                pts = [aligner.umf_to_pose(x, y) for x, y in poly_umf]
                return pts if all(p is not None for p in pts) else None  # type: ignore[return-value]
        else:
            # Fallback: render directly in UMF-space coordinates
            _LOGGER.debug(
                "RoombaRoomsImage: pose alignment pending — rendering in UMF space "
                "(alignment_pending=True, fallback calibration active and accurate)"
            )
            all_coords = [
                pt for poly in polygons_umf.values() for pt in poly
            ]

            def resolve_poly(poly_umf: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
                return poly_umf if len(poly_umf) >= 3 else None

        if not all_coords:
            return self._blank_png()

        margin = 50.0
        xs = [c[0] for c in all_coords]
        ys = [c[1] for c in all_coords]
        x_min = min(xs) - margin
        x_max = max(xs) + margin
        y_min = min(ys) - margin
        y_max = max(ys) + margin
        size  = 600
        scale = size / max(x_max - x_min, y_max - y_min, 1.0)

        # Store transform for _to_px_last consistency — both aligned and fallback.
        # In fallback mode these are UMF-space values; in aligned mode pose-space.
        # _to_px_last uses whichever was set last, which always matches the
        # coordinate space of the most recent render.
        self._last_x_min = x_min
        self._last_x_max = x_max
        self._last_y_min = y_min
        self._last_y_max = y_max
        self._last_size  = size
        self._last_turns = turns
        # SHARE IT. The cleaning path fits to its own content otherwise,
        # so the two images publish calibration_points that describe
        # different frames and cannot be overlaid.
        _rt = getattr(self._config_entry, "runtime_data", None)
        if _rt is not None:
            _rt.room_map_extent_mm = (x_min, x_max, y_min, y_max)
        if aligned:
            self._rendered_once = True
        else:
            self._rendered_fallback = True

        def to_px(x: float, y: float) -> tuple[int, int]:
            return _turn_px(
                int((x - x_min) * scale),
                int(size - (y - y_min) * scale),  # y-flip: HA map convention
                size, turns,
            )

        png_bytes = draw_room_layout_png(
            polygons_umf, resolve_poly, labels, to_px, size, scale, wall_mm, door_mm,
        )

        # ZONE-LAYER-CACHE (v2.9.0): store for the next call.
        self._room_render_cache_key = cache_key
        self._room_render_cache = {
            "png": png_bytes,
            "x_min": x_min, "x_max": x_max,
            "y_min": y_min, "y_max": y_max,
            "size": size,
        }
        return png_bytes

    def _local_layout(self) -> RoomLayout | None:
        """The 900-series' own layout, with at least one room, or None."""
        data = getattr(self._config_entry, "runtime_data", None)
        if getattr(data, "map_capability", None) != MapCapability.EPHEMERAL:
            return None
        layout = _local_room_layout(self, self._config_entry, float(ROBOT_DIAMETER_MM_900_SERIES))
        return layout if layout is not None and layout.rooms else None

    def _cloud_aligned(self) -> bool:
        """Whether the cloud map is there and aligned: it wins (A′)."""
        aligner = getattr(getattr(self._config_entry, "runtime_data", None), "umf_aligner", None)
        return (
            bool(aligner) and bool(getattr(aligner, "room_polygons_umf", None))
            and getattr(aligner, "aligned", False) is True
        )

    def _layout_source(self) -> tuple[str, Any] | None:
        """Which rooms this map draws: (source, aligner or layout).

        THE CLOUD MAP WHEN IT IS ALIGNED, ELSE THE ROBOT'S OWN LAYOUT,
        ELSE THE CLOUD MAP AS IT IS (4.8, card I24, decided 5.12.). An
        aligned cloud map has the app's rooms and names in the robot's
        frame; a 900-series' own layout is in that frame from the start,
        where the unaligned cloud map is not.
        """
        data = getattr(self._config_entry, "runtime_data", None)
        aligner = getattr(data, "umf_aligner", None)
        has_cloud = bool(aligner) and bool(getattr(aligner, "room_polygons_umf", None))
        if self._cloud_aligned():
            return LAYOUT_SOURCE_CLOUD, aligner
        layout = self._local_layout()
        if layout is not None:
            return LAYOUT_SOURCE_LOCAL, layout
        if has_cloud:
            return LAYOUT_SOURCE_CLOUD, aligner
        return None

    def _local_frame(
        self, layout: RoomLayout
    ) -> tuple[tuple[float, float, float, float], Callable[[float, float], tuple[int, int]], float]:
        """The extent in the robot's frame, the step to pixels, the scale.

        MIRRORED AND TURNED AS THE CLEANING PATH IS: the robot's frame is
        a mirror image of the floor (map_renderer.map_mm_to_view). Only
        the pixels are; the millimetres of the attributes stay in the
        robot's frame, and the calibration points carry the mirror.
        """
        cells = [c for room in layout.rooms.values() for c in room]
        margin = 50.0
        x_min = min(x for x, _ in cells) * ROOM_SEG_CELL_MM - margin
        x_max = (max(x for x, _ in cells) + 1) * ROOM_SEG_CELL_MM + margin
        y_min = min(y for _, y in cells) * ROOM_SEG_CELL_MM - margin
        y_max = (max(y for _, y in cells) + 1) * ROOM_SEG_CELL_MM + margin
        size = 600
        scale = size / max(x_max - x_min, y_max - y_min, 1.0)
        turns = quarter_turns(
            self._config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        view_x_min = map_mm_to_view(x_max, 0.0)[0]

        def to_px(x: float, y: float) -> tuple[int, int]:
            vx, vy = map_mm_to_view(x, y)
            return _turn_px(
                int((vx - view_x_min) * scale),
                int(size - (vy - y_min) * scale),
                size, turns,
            )

        return (x_min, x_max, y_min, y_max), to_px, scale

    def _local_labels(self, layout: RoomLayout, *, force: bool) -> dict[str, str]:
        """Room key -> the name drawn on it: with the option only, as on
        the cloud rooms map, or for the naming form."""
        if not (force or self._config_entry.options.get(
            CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS
        )):
            return {}
        area_ids = self._local_area_ids()
        return {key: _local_room_name(key, area_ids.get(key) or [key]) for key in layout.rooms}

    def _local_area_ids(self) -> dict[str, list[str]]:
        seg = getattr(self._config_entry.runtime_data, "room_seg_store", None)
        ids = getattr(seg, "layout_area_ids", None)
        return ids() if callable(ids) else {}

    def _render_local_png(self, layout: RoomLayout, *, force_labels: bool = False) -> bytes:
        """The rooms map from a 900-series' own layout (4.8, card I24)."""
        extent, to_px, scale = self._local_frame(layout)
        labels = self._local_labels(layout, force=force_labels)
        turns = quarter_turns(
            self._config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        key = (id(layout), tuple(sorted(labels.items())), turns, extent)
        cached = getattr(self, "_local_render_cache", None)
        if cached is not None and cached[0] == key:
            return bytes(cached[1])
        # SHARED WITH THE CLEANING PATH, as the aligned cloud map's is, so
        # both pictures fit one extent and their calibration agrees.
        self._config_entry.runtime_data.room_map_extent_mm = extent
        png = draw_local_layout_png(layout, labels, to_px, 600, scale)
        self._local_render_cache = (key, png)
        return png

    def _local_attributes(self, layout: RoomLayout) -> dict[str, Any]:
        """The rooms map's attributes from a 900-series' own layout.

        The contract of the aligned cloud map: calibration from the
        robot's frame to the picture, rooms with outline and label point
        in the robot's frame, no alignment pending. Each room is one room
        of the layout: areas sharing a name are one room, with the
        smallest of their ids as its id and all of them in `region_ids`.
        """
        extent, to_px, _scale = self._local_frame(layout)
        x_min, x_max, y_min, y_max = extent
        attrs: dict[str, Any] = {
            "alignment_pending": False,
            "frame": FRAME_POSE,
            "layout_source": LAYOUT_SOURCE_LOCAL,
            "calibration_points": [
                {"vacuum": {"x": x, "y": y}, "map": {"x": px, "y": py}}
                for x, y in ((x_min, y_min), (x_max, y_min), (x_min, y_max))
                for px, py in [to_px(x, y)]
            ],
        }
        area_ids = self._local_area_ids()
        rooms: dict[str, dict[str, Any]] = {}
        for key, cells in layout.rooms.items():
            outlines = cells_outlines(cells)
            if not outlines:
                continue
            ids = area_ids.get(key) or [key]
            name = _local_room_name(key, ids)
            x, y = label_point(outlines[0])
            rooms[name] = {
                "outline": [[px, py] for px, py in outlines[0]],
                "name": name,
                "room_id": ids[0],
                "region_id": ids[0],
                "region_ids": list(ids),
                "icon": REGION_TYPE_ICONS["default"],
                "x": x,
                "y": y,
                "area_m2": round(len(cells) * (ROOM_SEG_CELL_MM / 1000.0) ** 2, 1),
            }
        if rooms:
            attrs["rooms"] = rooms
        geometry_store = getattr(self._config_entry.runtime_data, "geometry_store", None)
        if geometry_store is not None and geometry_store.door_markers:
            attrs["door_markers"] = [
                {
                    "id": m.id, "cx": m.cx, "cy": m.cy,
                    "label": m.label, "mission_count": m.mission_count,
                }
                for m in geometry_store.door_markers
            ]
        grid_store = getattr(self._config_entry.runtime_data, "grid_store", None)
        if grid_store is not None:
            candidates = grid_store.furniture_candidates()
            if candidates:
                attrs["furniture_candidates"] = [
                    {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                ]
        return attrs

    def _to_px_last(self, x_mm: float, y_mm: float) -> tuple[int, int]:
        """Reproduce to_px() using persisted transform for attribute consistency."""
        scale = self._last_size / max(
            self._last_x_max - self._last_x_min,
            self._last_y_max - self._last_y_min,
            1.0,
        )
        return _turn_px(
            int((x_mm - self._last_x_min) * scale),
            int(self._last_size - (y_mm - self._last_y_min) * scale),
            self._last_size, getattr(self, "_last_turns", 0),
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose calibration and room polygon data for xiaomi-vacuum-map-card.

        With `vacuum_position`, the robot on this map (robot_on_map.py),
        when its position is known in the frame the map is drawn in.
        """
        attrs = self._map_attributes()
        if attrs.get("calibration_points"):
            position = vacuum_position(
                self._config_entry, roomba_reported_state(self.vacuum), attrs.get("frame"),
            )
            if position is not None:
                attrs["vacuum_position"] = position
        return attrs

    def _map_attributes(self) -> dict[str, Any]:
        """The map itself: calibration, rooms, zones, doors, furniture.

        Uses the same local to_px() as _render_rooms_png() so pixel coordinates
        in attributes match the rendered image exactly.

        Aligned mode: calibration + rooms attributes populated for xiaomi-card.
        Fallback mode (not yet aligned): only alignment_pending=True exposed.
          The image is visible but calibration/rooms are withheld because the
          UMF→pose transform is unknown — pixel coords would be meaningless.
        """
        attrs: dict[str, Any] = {}
        if self._config_entry is None:
            return attrs
        # THE 900-SERIES' OWN LAYOUT, AS WORKED OUT IN THE EXECUTOR
        # (_refresh_local_attributes); never computed here, on the loop.
        local = getattr(self, "_local_attrs", None)
        if local is not None and not self._cloud_aligned():
            return dict(local)
        data    = self._config_entry.runtime_data
        aligner = data.umf_aligner
        if not aligner:
            return attrs

        polygons_umf = aligner.room_polygons_umf
        if not polygons_umf:
            return attrs

        aligned  = aligner.aligned
        rendered = (
            getattr(self, "_rendered_once", False)      # aligned render done
            or getattr(self, "_rendered_fallback", False)  # fallback render done
        )
        if not rendered:
            return attrs

        attrs["layout_source"] = LAYOUT_SOURCE_CLOUD
        # When the account named these rooms (4.9.2): without the cloud
        # they are the last ones it did.
        read_at = rooms_read_at(data)
        if read_at is not None:
            attrs["rooms_read_at"] = read_at
        if aligned:
            attrs["alignment_pending"] = False
            attrs["frame"] = FRAME_POSE
        else:
            # Fallback mode: image is in UMF-space, calibration uses UMF coords.
            # Works with calibration_source: camera: true — the card reads our
            # calibration attribute directly and does not use robot pose coords.
            attrs["alignment_pending"] = True
            attrs["frame"] = FRAME_CLOUD_MAP

        # calibration — 3 anchor points mapping vacuum coords → image pixels.
        # Aligned: vacuum coords are pose-space mm (dock-relative).
        # Fallback: vacuum coords are UMF-space units — consistent with the
        #           rendered image so calibration_source: camera: true works.
        all_coords = [pt for poly in polygons_umf.values() for pt in poly]
        if all_coords:
            xs = [c[0] for c in all_coords]
            ys = [c[1] for c in all_coords]
            if aligned:
                # Pose-space anchors via aligner transform
                cal = aligner.calibration_points(self._to_px_last)
                if cal:
                    attrs["calibration_points"] = cal  # XVMC (v2.7.0): renamed
            else:
                # UMF-space anchors — three corners of polygon bounding box.
                # Use actual min/max corners so all three points are within the
                # rendered image area and the card can calibrate correctly.
                anchors = [
                    (min(xs), min(ys)),
                    (max(xs), min(ys)),
                    (min(xs), max(ys)),
                ]
                attrs["calibration_points"] = [  # XVMC (v2.7.0): renamed
                    {
                        "vacuum": {"x": x, "y": y},
                        "map":    {"x": px, "y": py},
                    }
                    for x, y in anchors
                    for px, py in [self._to_px_last(x, y)]
                ]

        # rooms — dict {name: {outline:[[x,y],...], name, icon, x, y}}
        # XVMC (v2.7.0): dict keyed by display name; outline uses [x,y] arrays.
        # In fallback mode polygon vertices are in UMF-space — consistent with
        # the fallback calibration so the card overlays them correctly.
        cc = self._config_entry.runtime_data.cloud_coordinator
        rid_to_type = (
            {r["id"]: r.get("region_type", "default") for r in cc.regions}
            if cc is not None else {}
        )
        # THE ACCOUNT'S NAME FROM WHERE THE SELECT READS IT (4.2.20). The
        # aligner is built from the map's own UMF regions, whose name can
        # be empty where the map details carry one ("Salon" in the i3+
        # fixture); the room select reads the details. Details first --
        # active map winning, through the one shared lookup -- and the
        # aligner's name only where they have none.
        rid_to_name = {
            **aligner.rid_to_name(),
            **region_names_across_maps(cc),
        }
        rooms: dict[str, dict[str, Any]] = {}
        for rid, poly_umf in polygons_umf.items():
            poly_coords: list[tuple[float, float]]
            if aligned:
                # Filtered, not checked -- third instance of this shape
                # in the file. `all(p is not None ...)` proves the list
                # is clean without narrowing it, which is why the else
                # branch needed a `type: ignore` to assign into the same
                # name. Comparing lengths says the same thing and
                # carries the type, so the ignore goes.
                raw = [aligner.umf_to_pose(x, y) for x, y in poly_umf]
                poly_coords = [p for p in raw if p is not None]
                if len(poly_coords) != len(raw):
                    continue
            else:
                poly_coords = list(poly_umf)
            if not poly_coords:  # Bug 6 fix: guard against empty polygon
                continue
            room_name = room_display_name(
                str(rid), rid_to_name.get(rid), self._config_entry.options
            )
            # XVMC-COORDS: outline and label point in vacuum mm (pose or
            # UMF space). XVMC applies calibration (vacuum mm → display px)
            # itself. The point lies inside the room (4.8), where the mean
            # of the corners of an L-shaped one does not.
            cx, cy = label_point(poly_coords)
            icon = REGION_TYPE_ICONS.get(
                rid_to_type.get(rid, "default"), REGION_TYPE_ICONS["default"]
            )
            rooms[room_name] = {
                "outline": [[x, y] for x, y in poly_coords],
                "name":    room_name,
                "room_id": room_slug(room_name),  # v2.7.3: ASCII slug for XVMC id
                # The robot's own id, which `clean_room` takes as well
                # and which survives a rename (4.2.20, I12).
                "region_id": str(rid),
                "icon":    icon,
                "x":       cx,
                "y":       cy,
            }
        if rooms:
            attrs["rooms"] = rooms

        # ZONE-OVERLAY (v3.3.1) + F24 — only meaningful in aligned mode:
        # zones/door_markers/furniture_candidates are all pose-space (or
        # transformed to pose-space), which only matches the rendered image
        # when aligned=True. In fallback mode the image is UMF-space and
        # these would be spatially wrong if shown, so they're withheld
        # entirely (same reasoning as `rooms`'s aligned/fallback split above).
        if aligned:
            # zones — UMF-space source (observed_zone_centroids, keepout_zones),
            # genuinely needs the aligner transform, unlike door_markers/
            # furniture_candidates below.
            if cc is not None:
                zones: list[dict[str, Any]] = []
                for centroid in cc.observed_zone_centroids:
                    pose_xy = aligner.umf_to_pose(centroid["x"], centroid["y"])
                    if pose_xy is None:
                        continue
                    zones.append({
                        "type": "observed",
                        "x":    pose_xy[0],
                        "y":    pose_xy[1],
                    })
                for zone in cc.keepout_zones:
                    keepout_umf = aligner.keepout_polygon_umf(zone)
                    if not keepout_umf:
                        continue
                    _raw2 = [aligner.umf_to_pose(x, y) for x, y in keepout_umf]
                    poly_pose = [q for q in _raw2 if q is not None]
                    if not poly_pose or len(poly_pose) != len(_raw2):
                        continue
                    zones.append({
                        "type":    "keepout",
                        "polygon": [[x, y] for x, y in poly_pose],
                    })
                if zones:
                    attrs["zones"] = zones

            # door_markers — already pose-space mm (collected directly from
            # self._mission_points / RoomSegStore.doors, never through UMF)
            # — exposed as-is, NOT through umf_to_pose(). Known caveat:
            # markers accumulate across missions and are not re-corrected by
            # GeometryStore.record_drift()/drift_recovered() (those only
            # track drift magnitude for the Repair Issue), so a marker's
            # median position can lag behind a large drift correction
            # between missions — same open-ended caveat class as
            # observed_zone centroids' Q6 note, not treated as a blocker.
            geometry_store = getattr(data, "geometry_store", None)
            if geometry_store is not None and geometry_store.door_markers:
                attrs["door_markers"] = [
                    {
                        "id":            m.id,
                        "cx":            m.cx,
                        "cy":            m.cy,
                        "label":         m.label,
                        "mission_count": m.mission_count,
                    }
                    for m in geometry_store.door_markers
                ]

            # F24 — furniture shadow candidates. GridStore.furniture_
            # candidates()'s x_mm/y_mm come from _cell_to_mm(), the same
            # pose-space family hotspots()/format=hazards already
            # documents — no transform needed, exposed as-is.
            grid_store = getattr(data, "grid_store", None)
            if grid_store is not None:
                candidates = grid_store.furniture_candidates()
                if candidates:
                    attrs["furniture_candidates"] = [
                        {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                    ]

        return attrs

    @staticmethod
    def _blank_png(lines: tuple[str, ...] = ()) -> bytes:
        """Return a 600×600 PNG placeholder, with `lines` of text.

        Transparent like the rooms maps it stands in for (4.7.0), the text
        light with a dark edge so it reads on either theme.
        """
        try:
            from PIL import Image, ImageDraw
            img = Image.new("RGBA", (600, 600), ROOMS_MAP_CANVAS)
            if lines:
                font = _load_font(20)
                draw = ImageDraw.Draw(img)
                y = 290 - 16 * len(lines)
                for line in lines:
                    line_font = label_font(line, font)
                    width = draw.textlength(line, font=line_font)
                    draw.text(
                        ((600 - width) / 2, y), line, fill=(220, 220, 220), font=line_font,
                        stroke_width=2, stroke_fill=ROOMS_MAP_LABEL_STROKE,
                    )
                    y += 32
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()
        except ImportError:
            import base64
            return base64.b64decode(
                b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVQI12NgAAIABQ"
                b"AABjkB6QAAAABJRU5ErkJggg=="
            )

    def _no_layout_png(self) -> bytes:
        """The placeholder when there is no room layout to draw, SAYING WHY
        (4.2.15). The layout comes only from the iRobot account; without
        one this image stayed black for good, and the zone-naming notice
        sent people here to identify their zones (a tester)."""
        runtime = getattr(self._config_entry, "runtime_data", None)
        if getattr(runtime, "map_capability", None) == MapCapability.EPHEMERAL and getattr(
            runtime, "umf_aligner", None
        ) is None:
            return self._blank_png((
                "No room layout yet.",
                "A 900 series learns its rooms",
                "from its cleaning runs.",
            ))
        if getattr(runtime, "cloud_coordinator", None) is None:
            return self._blank_png((
                "No room layout.",
                "Room shapes come from the iRobot account:",
                "Configure > iRobot cloud credentials.",
            ))
        return self._blank_png((
            "No room layout yet.",
            "Waiting for it from the iRobot cloud.",
        ))

