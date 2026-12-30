"""The Classic maps as image entities: cleaning map, coverage map, rooms map and
the floor plan of each map. The cleaning map also feeds what is learned from a mission.

Why: docs/development/map-pictures.md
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
from typing import TYPE_CHECKING, Any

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
from .reported_state import loaded_data, roomba_reported_state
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
from .live_position import requested_position_mm
from .robot_on_map import vacuum_position
from .room_cleaning import region_names_across_maps
from .segment_anchoring import LearnedRun, anchor_segment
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

if TYPE_CHECKING:
    from .umf_aligner import UmfAligner
    from .room_seg_store import RoomSegStore
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)


PARALLEL_UPDATES = 0


#: The rooms map's `layout_source`.
LAYOUT_SOURCE_CLOUD = "cloud"
LAYOUT_SOURCE_LOCAL = "local"


def _local_room_name(key: str, area_ids: list[str]) -> str:
    """A room by its name, else by the number of its area, as the naming form shows it."""
    return area_number(key) if key in area_ids else key


def _local_room_layout(holder: Any, config_entry: RoombaConfigEntry, robot_mm: float) -> RoomLayout | None:
    """A 900-series' rooms from its areas, worked out only on a change and kept on
    `holder`. None without areas, or without lanes along two axes.

    Why: docs/development/maps.md#walls-are-straight-where-the-robots-lanes-are
    """
    data = loaded_data(config_entry) if config_entry is not None else None
    seg = data.room_seg_store if data is not None else None
    if seg is None:
        return None
    wall_mm, door_mm = _wall_and_door_mm(getattr(config_entry, "options", None))
    trajectories = data.trajectory_store if data is not None else None
    missions = (
        trajectories.missions
        if trajectories is not None and isinstance(trajectories.missions, list)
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


# The running mission, apart from the last finished map: another lifetime.
# Why: docs/development/maps.md#a-restart-does-not-lose-the-running-mission
_MISSION_CHECKPOINT_STORAGE_VERSION = 1


def _mission_checkpoint_storage_key(entry_id: str) -> str:
    return f"roomba_plus_map_checkpoint_{entry_id}"


# Sent at the end of every mission, also one without positions: the rooms map has
# no other way to know.
_SIGNAL_COVERAGE_UPDATED = SIGNAL_MAP_IMAGES_UPDATED


async def _async_send_coverage_signal(hass: HomeAssistant, entry_id: str) -> None:
    """Tell the other maps that a mission has ended."""
    async_dispatcher_send(hass, _SIGNAL_COVERAGE_UPDATED.format(entry_id))


#: Where the path came from: sent by the robot, or an answer to a request. Saved
#: with it, since the two are in different coordinates.
#: Why: docs/development/positions.md#three-sources
POSITION_SOURCE_POSE = "pose"
POSITION_SOURCE_REQUEST = "request"


def _map_storage_key(entry_id: str) -> str:
    return f"roomba_plus_map_{entry_id}"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the map images."""
    data = config_entry.runtime_data

    # Prime has its own classes: other sources, other coordinates.
    if data.connection_type is ConnectionType.CLOUD_ONLY:
        if data.prime_robot is not None:
            # Two pictures: iRobot's own, which shows what was cleaned, and ours with the
            # rooms.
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
        # Why: docs/development/maps.md#it-is-learned-even-with-the-picture-switched-off
        config_entry.async_on_unload(
            await cleaning_path.async_learn_without_entity(hass)
        )
    else:
        entities.append(cleaning_path)

    if data.grid_store is not None:
        entities.append(
            RoombaCoverageImage(
                roomba=data.roomba,
                blid=data.blid,
                grid_store=data.grid_store,
                config_entry=config_entry,
            )
        )

    # A 900-series has rooms from its account's map or from its own areas; one of the
    # two is enough.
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

    # Switched off until the user wants one: no cloud call for a picture nobody
    # looks at.
    cloud = data.cloud_coordinator if data.has_cloud else None
    cloud_data = cloud.data if cloud is not None else None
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


def _is_disabled(hass: HomeAssistant, unique_id: str | None) -> bool:
    """Whether the user switched off this image entity."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("image", DOMAIN, unique_id or "")
    entry = registry.async_get(entity_id) if entity_id else None
    return bool(entry and entry.disabled)


def _compute_dock_correction(
    measured_final_pos: tuple[float, float],
    measured_final_theta: float,
    dock_theta_baseline: float | None,
) -> tuple[float, float, float]:
    """(dx, dy, turn) that brings the measured last position to the dock at (0, 0).
    Without a known heading in the dock it only moves.

    Why: docs/development/positions.md#drift-grows-a-lift-happens-at-once
    """
    dx, dy = -measured_final_pos[0], -measured_final_pos[1]
    if dock_theta_baseline is None:
        return (dx, dy, 0.0)
    rotation_rad = math.radians(dock_theta_baseline - measured_final_theta)
    # Points are turned first, then moved, so the move is measured on the turned
    # position.
    cos_r, sin_r = math.cos(rotation_rad), math.sin(rotation_rad)
    mx, my = measured_final_pos
    rotated_x = mx * cos_r - my * sin_r
    rotated_y = mx * sin_r + my * cos_r
    return (-rotated_x, -rotated_y, rotation_rad)


def _driven_door_ids(room_seg_store: RoomSegStore) -> set[str]:
    """Doors a path went through."""
    return {str(d.id) for d in room_seg_store.driven_doors}


def _carried_back(dx: float, dy: float, picked_up: bool) -> bool:
    """Whether a correction is too large for drift, without a counted lift.

    Why: docs/development/positions.md#drift-grows-a-lift-happens-at-once
    """
    return not picked_up and math.hypot(dx, dy) > MAX_DOCK_CORRECTION_MM


def _apply_dock_correction(
    point: tuple[float, float], dx: float, dy: float, rotation_rad: float,
) -> tuple[float, float]:
    """Turn a point about the origin, then move it."""
    x, y = point
    if rotation_rad:
        cos_r, sin_r = math.cos(rotation_rad), math.sin(rotation_rad)
        x, y = x * cos_r - y * sin_r, x * sin_r + y * cos_r
    return (x + dx, y + dy)


def _mission_start_on_dock(phase_before: str) -> bool | None:
    """Whether a mission began on the dock; None when nothing was seen before it.
    iRobot's own `dockedAtStart` agreed in all recorded missions.

    Why: docs/development/positions.md#a-mission-that-began-elsewhere-is-not-learned
    """
    if not phase_before:
        return None
    return phase_before in CHARGING_PHASES


def _checkpoint_ranges(checkpoint: Mapping[str, Any]) -> list[list[int]]:
    """The ranges no dock could verify; none in a state saved without them."""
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
    """Whether the mission began on the dock; None in a state saved without it."""
    value = checkpoint.get("started_on_dock")
    return value if isinstance(value, bool) else None


#: The largest correction taken for drift: 0.2 and 0.5 m were measured.
#: Why: docs/development/positions.md#drift-grows-a-lift-happens-at-once
MAX_DOCK_CORRECTION_MM = 1500.0

#: How long a contact waits for a position sent at the dock.
#: Why: docs/development/positions.md#the-contact-is-measured-at-the-dock
DOCK_POSE_WAIT_SECONDS = 300.0
#: How long the robot may repeat the state of an ended mission.
#: Why: docs/development/missions.md#the-same-start-time-within-two-minutes-is-not-a-new-mission
MISSION_REPLAY_WINDOW_SECONDS = 120.0
#: A last position this close to the dock already measures the contact.
DOCK_POSE_NEAR_MM = 500.0


def _anchored_runs(
    points: list[tuple[float, float]],
    breaks: set[int],
    grid_store: GridStore,
) -> list[LearnedRun]:
    """The parts of the mission with their place. The last one was corrected at the
    dock and helps to match the earlier ones; a part without a place is left out.

    Why: docs/development/positions.md#the-dock-proves-only-the-last-part
    """
    segments = split_into_segments(points, breaks)
    if len(segments) < 2:
        return [LearnedRun(0, len(points))] if points else []

    known: set[tuple[int, int]] = set(grid_store.cells or {})
    # The last part first: an earlier one next to it can be matched even when the
    # grid knows little yet.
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
        _LOGGER.info(
            "GridStore: anchored a %d-point segment at (%.0f, %.0f) mm, "
            "turned by %.0f degrees, %d cells overlap, margin %.2f",
            seg.length, placement.dx_mm, placement.dy_mm, placement.rotation_deg,
            placement.overlap_cells, placement.margin,
        )
        run = LearnedRun.of(seg.start, seg.end, points, placement)
        out.append(run)
        known |= _cells_of_points(run.placed(points))

    last = segments[-1]
    out.append(LearnedRun(last.start, last.end))
    return out


def _mission_was_whole_home(data: RoombaData) -> bool:
    """False for a mission sent to rooms or zones."""
    reported = data.roomba_reported_state() if hasattr(data, "roomba_reported_state") else {}
    reported = reported if isinstance(reported, dict) else {}
    return mission_scope(
        data is not None and data.map_capability == MapCapability.SMART,
        reported.get("cleanMissionStatus"),
        reported.get("lastCommand"),
        data.mission_command,
    ) != MISSION_SCOPE_ROOMS


def _without_ranges(
    runs: list[LearnedRun], excluded: list[list[int]] | list[tuple[int, int]]
) -> list[LearnedRun]:
    """`runs` without the index ranges [start, end) of `excluded`."""
    out = list(runs)
    for ex_start, ex_end in excluded:
        cut: list[LearnedRun] = []
        for run in out:
            if ex_end <= run.start or ex_start >= run.end:
                cut.append(run)
                continue
            if run.start < ex_start:
                cut.append(run._replace(end=ex_start))
            if ex_end < run.end:
                cut.append(run._replace(start=ex_end))
        out = cut
    return out


def _run_points(
    points: list[tuple[float, float]], runs: list[LearnedRun]
) -> tuple[list[tuple[float, float]], set[int]]:
    """The points of all runs, and the indices where one begins: the grid draws no line
    between two runs.
    """
    joined: list[tuple[float, float]] = []
    starts: set[int] = set()
    for run in runs:
        if joined:
            starts.add(len(joined))
        joined.extend(run.placed(points))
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
    """Spread the correction over the points: growing from none to all of it, or after a
    lift the same for every point since the last jump.

    Why: docs/development/positions.md#drift-grows-a-lift-happens-at-once
    """
    n = len(points)
    if n == 0:
        return []
    if n == 1:
        return [_apply_dock_correction(points[0], dx, dy, rotation_rad)]
    out = []
    if picked_up:
        # The dock proves only the part that ends there.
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
    """The cleaning map. It keeps the positions of the running mission, corrects them
    at the dock and hands them to the stores when the mission ends.

    Why: docs/development/positions.md#what-reaches-the-stored-map
    """

    _unrecorded_attributes = MAP_ATTRIBUTES_NOT_RECORDED

    _attr_translation_key = "map"
    _attr_entity_category = None
    _attr_content_type = "image/png"
    #: Tests build this entity without its constructor.
    _position_source: str | None = None
    #: Set when only the learning runs.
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

        # What ImageEntity.__init__ sets, which needs a `hass` that is not there yet.
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)

        self._renderer = renderer
        self._map_capability = map_capability
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_map"

        # The picture from the cloud and the mission it shows.
        self._cloud_coverage_png: bytes | None = None
        self._cloud_coverage_png_for: str | None = None
        #: Set once there is a path.
        self._position_source: str | None = None
        #: The turn the path from answers is drawn with. None before the first position,
        #: and for a path stored without it.
        #: Why: docs/development/map-pictures.md#answers-are-drawn-in-the-maps-coordinates
        self._live_position_turn_rad: float | None = None
        #: What "Automatic" read at the first position: a map turned in the app reaches the
        #: robot only with its next mission.
        self._live_turn_auto_rad: float | None = None

        self._last_phase: str = ""
        self._driving_home: bool = False
        #: True, False, or None when not known.
        #: Why: docs/development/positions.md#a-mission-that-began-elsewhere-is-not-learned
        self._mission_started_on_dock: bool | None = None
        self._last_stuck_count: int = 0
        #: The robot counts lifts over its whole life, so only a rise during the mission
        #: says that it was lifted.
        self._npicks_at_start: int | None = None
        self._picked_up_this_mission: bool = False
        #: Ranges [start, end) of positions no dock could verify: shown and recorded, but
        #: not learned from.
        self._unverified_ranges: list[list[int]] = []
        self._mission_points: list[tuple[float, float]] = []
        # The headings, beside the points: many readers take plain (x, y) pairs.
        self._mission_thetas: list[float] = []
        self._stuck_mission_points: list[tuple[float, float]] = []
        # Positions since the robot was stuck, held back until the dock.
        # Why: docs/development/positions.md#after-being-stuck-positions-wait-for-the-dock
        self._dock_anchor_buffering: bool = False
        self._pending_segment_points: list[tuple[float, float]] = []
        self._pending_segment_thetas: list[float] = []
        # A contact without a position from the dock waits for one, and the end of the
        # mission waits with it.
        # Why: docs/development/positions.md#the-contact-is-measured-at-the-dock
        self._pose_seen_docked: bool = False
        self._awaiting_dock_pose: bool = False
        self._dock_pose_timer: Any = None
        self._mission_end_waiting: str | None = None
        # Where the way since the last contact with the dock begins.
        self._last_dock_anchor_index: int = 0
        # A contact counts whether the mission ends or only recharges, and after a time
        # as well as a count.
        # Why: docs/development/positions.md#the-contact-is-measured-at-the-dock
        self._dock_contact_streak: int = 0
        self._dock_contact_first_ts: float = 0.0
        # True from the start to the end of a mission, as MissionFlow says.
        self._had_cleaning_phase: bool = False
        # The start time tells after a restart whether it is still the same mission; the
        # stored state waits for the first message.
        # Why: docs/development/maps.md#a-restart-does-not-lose-the-running-mission
        self._mission_checkpoint_mssn_strt_tm: int = 0
        # The mission ended last, to know its repeated state.
        # Why: docs/development/missions.md#the-same-start-time-within-two-minutes-is-not-a-new-mission
        self._ended_mission_mssn_strt_tm: int = 0
        self._ended_mission_at: datetime.datetime | None = None
        self._pending_checkpoint: dict[str, Any] | None = None
        self._mission_start_ts: str | None = None
        #: A mission resumed here that MissionFlow does not know, and how many messages in
        #: a row said it is over.
        self._resumed_outside_flow: bool = False
        self._resumed_end_streak: int = 0
        self._last_terminal_mission_key: str | None = None

        # So that the picture is asked for from the start.
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)


    async def async_added_to_hass(self) -> None:
        """Restore the last path and start to listen."""
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        await self._async_start_learning(self.async_on_remove)

    async def async_learn_without_entity(self, hass: HomeAssistant) -> Callable[[], None]:
        """Run the learning while the entity is switched off. Returns what stops it.

        Why: docs/development/maps.md#it-is-learned-even-with-the-picture-switched-off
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
        """No state without an entity."""
        if self._without_entity:
            return
        super().async_write_ha_state()

    def schedule_update_ha_state(self, force_refresh: bool = False) -> None:
        """No state without an entity."""
        if self._without_entity:
            return
        super().schedule_update_ha_state(force_refresh)

    async def _async_start_learning(
        self, on_remove: Callable[[Callable[[], None]], Any]
    ) -> None:
        """Listeners and stored state, with or without the entity."""
        data = loaded_data(self._config_entry)
        live = data.live_position if data is not None else None
        if live is not None:
            on_remove(live.add_listener(self._handle_live_position))
        on_remove(self._cancel_dock_pose_timer)
        # A mission starts and ends when MissionFlow says so, as for its record.
        data = loaded_data(self._config_entry)
        flow = data.mission_flow if data is not None else None
        if flow is not None:
            on_remove(flow.add_listener(self._on_mission_event))
        data = loaded_data(self._config_entry)
        blid = data.blid if data is not None else None
        if blid is not None:
            on_remove(
                async_dispatcher_connect(
                    self.hass, map_options_changed_signal(blid),
                    self._handle_map_options_changed,
                )
            )
            on_remove(
                async_dispatcher_connect(
                    self.hass, dock_recorded_signal(blid),
                    self._handle_dock_recorded,
                )
            )
        await self._async_restore_map_state()
        # Only loaded: the first message decides what becomes of it.
        await self._async_load_pending_checkpoint()
        # MissionFlow hears messages before this map exists, so a mission can already
        # be running.
        if flow is not None and flow.in_mission and not self._had_cleaning_phase:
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


    async def async_naming_image(self) -> bytes | None:
        """The areas for the naming form: their cells in colour, each with its number or
        name, and the dock. Hidden areas are left out. Without areas, the map itself.
        """
        data = self._config_entry.runtime_data if self._config_entry else None
        store = data.room_seg_store if data is not None else None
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
        """The map as PNG. There is always a picture."""
        if self._renderer is None:
            return self._blank_image()

        # A robot without positions never fills this map: take the cloud's.
        # Why: docs/development/map-pictures.md#the-way-comes-from-the-robot-else-from-the-cloud
        if not self._renderer.has_data:
            cloud_png = await self._async_cloud_coverage_png()
            if cloud_png is not None:
                # Without zones: this picture has its own scale.
                return cloud_png

        # The extent of the rooms map, so that both can lie over each other.
        # Why: docs/development/map-pictures.md#two-pictures-can-share-one-zoom
        _rt = loaded_data(self._config_entry)
        _extent = _rt.room_map_extent_mm if _rt is not None else None
        # A path from answers is in other coordinates.
        if self._position_source == POSITION_SOURCE_REQUEST:
            _extent = None
        if isinstance(_extent, (tuple, list)) and len(_extent) == 4:
            _x0, _x1, _y0, _y1 = _extent
            self._renderer._fit_bounds_px = [
                self._renderer._mm_to_px(_x0, _y1),
                self._renderer._mm_to_px(_x1, _y0),
            ]
        else:
            self._renderer._fit_bounds_px = None

        self._renderer.set_floor_plan(self._floor_plan())
        self._renderer.set_room_layout(self._room_layout())

        png = await self.hass.async_add_executor_job(self._renderer.render)

        # Zones are placed like the rooms under them, also below a path from answers.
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
                        # A zone with a point outside the map is left out.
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

                # Obstacles the robot reported, in the coordinates of the iRobot map.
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

        if self._config_entry is not None:
            _edata = self._config_entry.runtime_data
            _outline_store = _edata.outline_store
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
        """The floor cleaned in the newest cloud mission, or None. Fetched as for
        `/mission-map`, with its cache and its check that the map belongs to the mission.

        Why: docs/development/map-pictures.md#the-way-comes-from-the-robot-else-from-the-cloud
        """
        if self._config_entry is None:
            return None
        data = self._config_entry.runtime_data
        cc = data.cloud_coordinator
        if cc is None:
            return None

        state = roomba_reported_state(self.vacuum)
        if not isinstance(state, dict):
            return None
        # Whether a position has come counts, not whether the robot says it can. An
        # unreadable state leaves it to the local picture.
        try:
            if state.get("pose") is not None:
                return None
        except (TypeError, AttributeError):
            return None

        record = next(
            (r for r in cc.missions if r.pmaps_info and (r.started_at or r.ended_at)), None
        )
        if record is None:
            return None

        record_id = record.id       # the REST layer's, so both share one cache entry
        # Turned as the user chose, but not mirrored: it is in the iRobot map's
        # coordinates.
        raw_turns = self._renderer._cfg.quarter_turns if self._renderer is not None else 0
        turns = raw_turns % 4
        cache_key = f"{record_id}@{turns}"

        if self._cloud_coverage_png_for == cache_key:
            return self._cloud_coverage_png

        try:
            payload = await async_fetch_mission_map(data, record)
        except (MissionMapUnavailable, MissionMapMismatch) as exc:
            # Both are ordinary: no coverage, or a map of another mission.
            _LOGGER.debug(
                "Roomba+ map: no cloud coverage for %s (%s)", record_id, exc
            )
            return None
        except Exception:  # noqa: BLE001
            # A cloud that does not answer leaves the local picture.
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
            turns * 90,
        )
        self._cloud_coverage_png_for = cache_key
        self._cloud_coverage_png = png
        _LOGGER.debug(
            "Roomba+ map: rendered cloud coverage for %s (%d cell(s), nMssn=%s)",
            record_id, len(coverage_mm), payload.get("nmssn"),
        )
        return png

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Calibration, rooms, zones, doors and furniture for a map card. Empty until the
        rooms can be laid over the robot's coordinates.
        """
        attrs: dict[str, Any] = {}
        if self._config_entry is None or self._renderer is None:
            return attrs
        # No points for a path from answers: with wrong ones a card would place every room
        # wrongly, and nobody could see why.
        if self._position_source == POSITION_SOURCE_REQUEST:
            return {"position_source": POSITION_SOURCE_REQUEST}
        data    = self._config_entry.runtime_data
        aligner = data.umf_aligner
        if aligner is None or not aligner.aligned:
            return attrs

        # `calibration_points` is the name Xiaomi Vacuum Map Card reads.
        cal = aligner.calibration_points(self._renderer._mm_to_px_fit)
        if cal:
            attrs["calibration_points"] = cal

        cc = data.cloud_coordinator
        rid_to_type = (
            {r["id"]: r.get("region_type", "default") for r in cc.regions}
            if cc is not None else {}
        )
        # The name the room list shows; the map's own outline can come without one.
        rid_to_name = {
            **aligner.rid_to_name(),
            **region_names_across_maps(cc),
        }
        rooms: dict[str, dict[str, Any]] = {}
        for rid, poly_umf in aligner.room_polygons_umf.items():
            # A room with a point outside the map is left out, and so is one without points.
            raw_pose = [aligner.umf_to_pose(x, y) for x, y in poly_umf]
            poly_pose = [p for p in raw_pose if p is not None]
            if not poly_pose or len(poly_pose) != len(raw_pose):
                continue
            room_name = room_display_name(
                str(rid), rid_to_name.get(rid), self._config_entry.options
            )
            # Millimetres: the card makes pixels of them.
            cx = sum(x for x, _ in poly_pose) / len(poly_pose)
            cy = sum(y for _, y in poly_pose) / len(poly_pose)
            icon = REGION_TYPE_ICONS.get(
                rid_to_type.get(rid, "default"), REGION_TYPE_ICONS["default"]
            )
            rooms[room_name] = {
                "outline": [[x, y] for x, y in poly_pose],
                "name":    room_name,
                "room_id": room_slug(room_name),
                # `clean_room` takes the id too, and it survives a new name.
                "region_id": str(rid),
                "icon":    icon,
                "x":       cx,
                "y":       cy,
            }
        if rooms:
            attrs["rooms"] = rooms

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

        # In the robot's coordinates already. A later correction does not move them.
        # Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
        geometry_store = data.geometry_store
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

        grid_store = data.grid_store
        if grid_store is not None:
            candidates = grid_store.furniture_candidates()
            if candidates:
                attrs["furniture_candidates"] = [
                    {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                ]

        return attrs


    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return (
            "pose" in new_state
            or "cleanMissionStatus" in new_state
            or "bbrun" in new_state
        )

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Follow the phase, the position and the stuck count of a message."""
        state = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(state):
            return

        self.vacuum_state = roomba_reported_state(self.vacuum)
        current_phase = (
            (self.vacuum_state.get("cleanMissionStatus") or {}).get("phase", "")
        )

        # The first message after a restart.
        if self._pending_checkpoint is not None:
            self._consume_pending_checkpoint()

        if current_phase != self._last_phase:

            # A robot that drove home and charges stands on its dock. One carried there does
            # not tell where the dock is.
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
            _was_in_cleaning_phase_this_message = self._had_cleaning_phase

            # A contact in the middle of a mission; at its end `_settle_dock_contact_at_end`
            # confirms it. Two messages alone can be a slip between two rooms.
            # Why: docs/development/positions.md#the-contact-is-measured-at-the-dock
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
                        if (
                            self._pose_seen_docked
                            or not self._stretch_since_anchor()
                            or self._last_position_at_dock()
                        ):
                            self._handle_dock_contact_confirmed()
                        else:
                            self._wait_for_dock_pose()
                        # -1: handled, until the robot leaves the dock.
                        self._dock_contact_streak = -1
            else:
                self._dock_contact_streak = 0
                self._dock_contact_first_ts = 0.0
                if current_phase not in ROOM_TRANSITION_CANDIDATE_PHASES:
                    self._pose_seen_docked = False
                    if self._awaiting_dock_pose:
                        self._dock_contact_without_pose()

            self._end_resumed_mission_if_over(
                current_phase,
                (self.vacuum_state.get("cleanMissionStatus") or {}).get("cycle"),
            )

        # In every phase, so that the map also follows a robot on its way home.
        if "pose" in state and self._renderer:
            self._handle_pose(state["pose"])

        if "bbrun" in state and self._renderer:
            _bbrun = self.vacuum_state.get("bbrun") or {}
            _picks = _bbrun.get("nPicks")
            if isinstance(_picks, int):
                if self._npicks_at_start is None:
                    self._npicks_at_start = _picks
                elif _picks > self._npicks_at_start:
                    self._picked_up_this_mission = True
            stuck = (self.vacuum_state.get("bbrun") or {}).get("nStuck", 0) or 0
            if stuck > self._last_stuck_count:
                self._renderer.mark_stuck()
                if self._mission_points:
                    self._stuck_mission_points.append(self._mission_points[-1])
                # Only a 900-series: a Smart Map robot corrects its map itself.
                # Why: docs/development/positions.md#after-being-stuck-positions-wait-for-the-dock
                if self._map_capability == MapCapability.EPHEMERAL:
                    self._dock_anchor_buffering = True
                # A stuck mission is the most likely not to end properly.
                # Why: docs/development/maps.md#a-restart-does-not-lose-the-running-mission
                if self._config_entry is not None and self._had_cleaning_phase:
                    self._config_entry.async_create_task(
                        self.hass, self._async_save_mission_checkpoint()
                    )
            self._last_stuck_count = stuck

        self.schedule_update_ha_state()

    def _on_mission_event(self, event: MissionEvent) -> None:
        """A mission's start or end, as MissionFlow decided it. A rule of its own ended
        missions at other times and drew the next one onto the old path.
        """
        # MissionFlow hears a message first: take over its state.
        if self.vacuum is not None:
            self.vacuum_state = roomba_reported_state(self.vacuum)
        if isinstance(event, MissionStarted):
            # If it is this mission, the map is already in it.
            if self._pending_checkpoint is not None:
                self._consume_pending_checkpoint()
            self._start_mission(event)
        elif isinstance(event, MissionEnded):
            self._end_mission(event.phase)

    def _start_mission(self, event: MissionStarted) -> None:
        """Begin a new path. Not when the mission was resumed after a restart, not for a
        repeated state of the last one, and not for emptying the bin right after it.
        """
        if self._had_cleaning_phase:
            held = self._mission_checkpoint_mssn_strt_tm or 0
            if not (held and event.start_ts and held != event.start_ts):
                return
            # Another mission is still open here: end it as it is. Waiting for the dock would
            # let the reset below discard it.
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
        self._position_source = None
        self._live_position_turn_rad = None
        self._live_turn_auto_rad = None
        self._mission_points = []
        self._mission_thetas = []
        self._stuck_mission_points = []
        self._npicks_at_start = None
        self._picked_up_this_mission = False
        self._unverified_ranges = []
        # What was still held back never saw the dock.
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
        self._mission_start_ts = dt_util.now().isoformat()
        self._mission_started_on_dock = _mission_start_on_dock(self._last_phase)
        self._mission_checkpoint_mssn_strt_tm = event.start_ts or 0
        _LOGGER.debug("Map: mission started, renderer reset")

    def _end_mission(self, phase: str) -> None:
        """End the mission on the map and learn from it."""
        if not self._had_cleaning_phase:
            return
        self._resumed_outside_flow = False
        self._settle_dock_contact_at_end(phase)
        self._had_cleaning_phase = False
        self._ended_mission_mssn_strt_tm = self._mission_checkpoint_mssn_strt_tm or 0
        self._ended_mission_at = dt_util.utcnow()
        if self._awaiting_dock_pose:
            # The contact comes first and then ends the mission.
            # Why: docs/development/maps.md#the-end-of-a-mission-has-an-order
            self._mission_end_waiting = phase
        else:
            self._handle_mission_end(phase)

    def _mission_flow(self) -> MissionFlow | None:
        data = loaded_data(self._config_entry)
        return data.mission_flow if data is not None else None

    def _ended_moments_ago(self) -> bool:
        """Whether a mission ended so recently that its state can be repeated."""
        ended_at = self._ended_mission_at
        return ended_at is not None and (
            (dt_util.utcnow() - ended_at).total_seconds() <= MISSION_REPLAY_WINDOW_SECONDS
        )

    def _end_resumed_mission_if_over(self, phase: str, cycle: Any) -> None:
        """End a resumed mission that MissionFlow does not know. A robot that was stuck over
        the restart and is then sent home never reports a cleaning phase, so nobody
        would end it.
        """
        if not self._resumed_outside_flow:
            return
        flow = self._mission_flow()
        if flow is not None and flow.in_mission:
            self._resumed_outside_flow = False
            return
        if phase not in ANY_MISSION_END_PHASES or cycle not in (None, "", "none"):
            self._resumed_end_streak = 0
            return
        self._resumed_end_streak = self._resumed_end_streak + 1
        if (
            phase in ROOM_TRANSITION_CANDIDATE_PHASES
            and self._resumed_end_streak < END_SIGNAL_DEBOUNCE_COUNT
        ):
            return
        self._end_mission(phase)

    def _settle_dock_contact_at_end(self, phase: str) -> None:
        """Confirm the contact the end of the mission proves, before anything is learned.
        Also when none was counted yet: the end can come without a new message.
        """
        if (
            self._map_capability != MapCapability.EPHEMERAL
            or phase not in ROOM_TRANSITION_CANDIDATE_PHASES
            or self._dock_contact_streak < 0
        ):
            return
        if (
            self._pose_seen_docked
            or not self._stretch_since_anchor()
            or self._last_position_at_dock()
        ):
            self._handle_dock_contact_confirmed()
        else:
            self._wait_for_dock_pose()
        self._dock_contact_streak = -1

    def _replays_ended_mission(self) -> bool:
        """Whether this is the ended mission again, by its start time. Taken for a new one,
        it would erase the path.

        Why: docs/development/missions.md#the-same-start-time-within-two-minutes-is-not-a-new-mission
        """
        ended_tm = self._ended_mission_mssn_strt_tm
        ended_at = self._ended_mission_at
        if not ended_tm or ended_at is None:
            return False
        started = (
            (self.vacuum_state or {}).get("cleanMissionStatus") or {}
        ).get("mssnStrtTm") or 0
        return (
            started == ended_tm
            and (dt_util.utcnow() - ended_at).total_seconds()
            <= MISSION_REPLAY_WINDOW_SECONDS
        )

    def _take_ended_mission(self, data: dict[str, Any]) -> None:
        """The ended mission a stored path carries."""
        try:
            ended_tm = int(data.get("ended_mission_mssn_strt_tm") or 0)
        except (TypeError, ValueError):
            return
        ended_at = dt_util.parse_datetime(str(data.get("ended_mission_at") or ""))
        if ended_tm and ended_at is not None:
            self._ended_mission_mssn_strt_tm = ended_tm
            self._ended_mission_at = ended_at

    def _refresh_terminal_mission_images(self) -> None:
        state = self.vacuum_state
        mission_status = state.get("cleanMissionStatus") or {}
        mssn_strt_tm = mission_status.get("mssnStrtTm") or self._mission_checkpoint_mssn_strt_tm
        if mssn_strt_tm:
            mission_key: str | None = f"mssnStrtTm:{mssn_strt_tm}"
        else:
            mission_number = (state.get("bbmssn") or {}).get("nMssn")
            mission_start = self._mission_start_ts
            mission_key = (
                f"nMssn:{mission_number}"
                if mission_number
                else f"started:{mission_start}" if mission_start else None
            )
        if (
            mission_key is not None
            and mission_key == self._last_terminal_mission_key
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
        """Take one position the robot sent: always into the picture, and into the mission's
        points or, after the robot was stuck, into those held back.

        Why: docs/development/positions.md#after-being-stuck-positions-wait-for-the-dock
        """
        point = pose.get("point", {})
        # The only place where the axes are swapped and centimetres become millimetres.
        # Why: docs/development/positions.md#the-robots-axes-are-swapped-once
        x, y = pose_point_to_map_mm(point)
        theta = float(pose.get("theta", 0))
        self._position_source = POSITION_SOURCE_POSE
        # The first position is still on the dock, so its heading is a good sample.
        if (
            self._map_capability == MapCapability.EPHEMERAL
            and x == 0.0 and y == 0.0
            and not self._dock_anchor_buffering
            and not self._mission_points
        ):
            if self._config_entry is not None:
                data = loaded_data(self._config_entry)
                robot_profile_store = data.robot_profile_store if data is not None else None
                if robot_profile_store is not None:
                    robot_profile_store.update_dock_theta_baseline(theta)
        if self._renderer:
            self._renderer.add_pose(x, y, theta)
        if self._dock_anchor_buffering:
            self._pending_segment_points.append((x, y))
            self._pending_segment_thetas.append(theta)
        else:
            self._mission_points.append((x, y))
            self._mission_thetas.append(theta)
        # A contact that waited for a position at the dock is measured now.
        _phase_now = (
            (self.vacuum_state or {}).get("cleanMissionStatus") or {}
        ).get("phase")
        if _phase_now == "charge":
            self._pose_seen_docked = True
            if self._awaiting_dock_pose:
                self._resolve_waiting_dock_contact(with_position=True)
        self._observe_position_room(x, y, frame="pose")
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)

    def _room_layout(self) -> RoomLayout | None:
        """The 900-series' rooms with straight walls, or None."""
        if self._map_capability != MapCapability.EPHEMERAL:
            return None
        return _local_room_layout(
            self, self._config_entry,
            float(self._renderer._cfg.robot_diameter_mm)
            if self._renderer is not None else DEFAULT_ROBOT_DIAMETER_MM,
        )

    def _cloud_map_placement(
        self, aligner: UmfAligner | None
    ) -> Callable[[float, float], tuple[float, float] | None] | None:
        """How a point of the iRobot map gets onto this path, or None. Answers are in that
        map's coordinates and only need the mirror, sent positions need the aligner.
        """
        if not aligner:
            return None
        if self._position_source == POSITION_SOURCE_REQUEST:
            mirror = self._renderer is not None and self._renderer._cfg.mirror_x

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
        """The rooms under the path, from the iRobot map; a 900-series draws its own. Names
        only when the user wants them in the picture.
        """
        data = (
            loaded_data(self._config_entry)
            if self._config_entry is not None
            else None
        )
        aligner = data.umf_aligner if data is not None else None
        if aligner is None or self._renderer is None:
            return []
        polygons = aligner.room_polygons_umf
        if not isinstance(polygons, dict) or not polygons:
            return []
        placement = self._cloud_map_placement(aligner)
        if self._position_source == POSITION_SOURCE_REQUEST and placement is not None:
            place = placement
        elif self._position_source == POSITION_SOURCE_POSE and aligner.aligned is True:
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
        """Tell the current room from this position."""
        data = (
            loaded_data(self._config_entry)
            if self._config_entry is not None
            else None
        )
        tracker = data.position_room if data is not None else None
        if tracker is None:
            return
        # Only while cleaning: driving through a room is no visit.
        if self._last_phase != "run":
            return
        # The names of this run, so that zones are followed as zones.
        mts = data.mission_timer_store if data is not None else None
        planned = list((mts.planned_rooms if mts is not None else None) or [])
        tracker.observe(room_at_position(data, x, y, frame=frame, zones=planned))

    def _observe_turn_candidates(self, x: float, y: float) -> bool:
        """Count for each angle whether this position lies in a room. True when that changed
        the angle "Automatic" stands for.
        """
        data = (
            loaded_data(self._config_entry)
            if self._config_entry is not None
            else None
        )
        if self._last_phase != "run":
            return False
        tried = in_room_by_turn(data, x, y)
        if tried is None:
            return False
        tracker = data.position_room if data is not None else None
        if tracker is not None:
            tracker.observe_turns(tried)
        learner = data.path_turn if data is not None else None
        if learner is None:
            return False
        umf = self._cloud_umf()
        header = auto_position_turn(None, umf)[0]
        return learner.add(turn_map_key(umf, header), tried, nearest_turn_angle(header))

    def _cloud_umf(self) -> Any:
        """The iRobot map at hand, or None."""
        data = loaded_data(self._config_entry)
        coordinator = data.cloud_coordinator if data is not None else None
        return coordinator.umf_data if coordinator is not None else None

    @callback
    def _handle_live_position(self, position: Any) -> None:
        """Draw an answer to a request. Only into the picture: nothing of it is stored.

        Why: docs/development/map-pictures.md#answers-are-drawn-in-the-maps-coordinates
        """
        if self._renderer is None:
            return
        if reports_local_pose(roomba_reported_state(self.vacuum)):
            # Two sources in one path would draw a zigzag.
            return
        x, y = requested_position_mm(position, None)
        heading = math.degrees(position.theta)
        if self._observe_turn_candidates(x, y) and self._live_position_turn_rad is not None:
            # "Automatic" has another angle now: turn the path so far with it.
            self._live_turn_auto_rad = None
            self._sync_live_turn(write_state=False)
        turn = self._live_position_turn()
        # The answer is turned as in the app. Take that back.
        x, y = requested_position_mm(position, turn)
        heading += math.degrees(turn)
        self._observe_position_room(x, y, frame="umf")
        if self._renderer._cfg.mirror_x is True:
            # The renderer mirrors, so hand it the mirror image, heading included.
            x, y = map_mm_to_view(x, y)
            heading -= 90.0
        self._renderer.add_pose(x, y, heading)
        self._position_source = POSITION_SOURCE_REQUEST
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()

    def _live_position_turn(self) -> float:
        """The turn of this mission, read at its first position."""
        if self._live_position_turn_rad is None:
            self._live_position_turn_rad = self._target_live_turn()
            self._note_live_turn()
        return self._live_position_turn_rad

    def _target_live_turn(self) -> float:
        """The turn the setting asks for: the angle the user chose, or what "Automatic" read
        for this mission.
        """
        entry = self._config_entry
        fixed = fixed_live_path_turn(
            getattr(entry, "options", None) if entry is not None else None
        )
        if self._live_turn_auto_rad is None:
            data = loaded_data(entry)
            self._live_turn_auto_rad = auto_position_turn(
                (data.path_turn if data is not None else None)
                if entry is not None
                else None,
                self._cloud_umf(),
            )[0]
        if fixed is not None:
            return fixed
        return self._live_turn_auto_rad

    def _take_live_turn(self, saved: Mapping[str, Any]) -> None:
        """The turn a stored path was drawn with; None where it was not stored."""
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
        """Keep the turn where diagnostics and tracker read it."""
        if self._renderer is not None:
            self._renderer.requested_turn_rad = self._live_position_turn_rad
        data = loaded_data(self._config_entry)
        stream = data.live_position if data is not None else None
        if stream is not None:
            stream.turn_rad = self._live_position_turn_rad

    @callback
    def _sync_live_turn(self, *, write_state: bool = True) -> bool:
        """Turn the path on the screen when the setting changed. True when it did. A path
        stored without its turn stays as it is.

        Why: docs/development/map-pictures.md#answers-are-drawn-in-the-maps-coordinates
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
        mirror = self._renderer._cfg.mirror_x is True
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
        """Take over options saved without a reload: size, turn and what is drawn."""
        moved = self._apply_canvas_options()
        turned = self._sync_live_turn(write_state=False)
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()
        if (
            (moved or turned)
            and not self._had_cleaning_phase
            and self._config_entry is not None
            and (self._renderer.has_data if self._renderer is not None else False) is True
        ):
            # A running mission is stored at its end.
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )

    @callback
    def _handle_dock_recorded(self) -> None:
        """The user recorded the dock where the robot stands. Stored at once, or with the
        running mission at its end.
        """
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self.async_write_ha_state()
        if not self._had_cleaning_phase and self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )

    def _apply_canvas_options(self) -> bool:
        """Turn, size and scale from the options. True when something changed."""
        entry = self._config_entry
        options = getattr(entry, "options", None) if entry is not None else None
        if not isinstance(options, Mapping):
            return False
        turns = quarter_turns(options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION))
        data = loaded_data(entry)
        grid = data.grid_store if data is not None else None
        if grid is not None and grid.quarter_turns % 4 != turns % 4:
            grid.quarter_turns = turns
            async_dispatcher_send(
                self.hass, _SIGNAL_COVERAGE_UPDATED.format(entry.entry_id)
            )
        if self._renderer is None:
            return False
        return self._renderer.reconfigure(
            size_px=int(options.get(CONF_MAP_SIZE_PX, DEFAULT_MAP_SIZE_PX)),
            scale=float(options.get(CONF_MAP_SCALE, DEFAULT_MAP_SCALE)),
            quarter_turns=turns,
        )

    def _stretch_since_anchor(self) -> bool:
        """Whether there are positions since the last contact with the dock."""
        if self._dock_anchor_buffering:
            return bool(self._pending_segment_points)
        points = self._mission_points or []
        return len(points) > self._last_dock_anchor_index

    def _last_position_at_dock(self) -> bool:
        """Whether the newest position is at the dock."""
        if self._dock_anchor_buffering:
            points = self._pending_segment_points or []
        else:
            points = self._mission_points or []
        return bool(points) and math.hypot(*points[-1]) <= DOCK_POSE_NEAR_MM

    def _wait_for_dock_pose(self) -> None:
        """Wait for a position from the dock before the contact is measured.

        Why: docs/development/positions.md#the-contact-is-measured-at-the-dock
        """
        if self._awaiting_dock_pose:
            return
        self._awaiting_dock_pose = True
        hass = self.hass
        if hass is None:
            return
        self._cancel_dock_pose_timer()
        self._dock_pose_timer = async_call_later(
            hass, DOCK_POSE_WAIT_SECONDS, self._dock_pose_timed_out,
        )

    @callback
    def _dock_pose_timed_out(self, _now: Any) -> None:
        self._dock_pose_timer = None
        if self._awaiting_dock_pose:
            self._dock_contact_without_pose()

    def _cancel_dock_pose_timer(self) -> None:
        timer = self._dock_pose_timer
        self._dock_pose_timer = None
        if callable(timer):
            timer()

    def _dock_contact_without_pose(self) -> None:
        """No position came from the dock: nothing is corrected, and nothing counts as drift."""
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
        ending = self._mission_end_waiting
        self._mission_end_waiting = None
        if ending is not None:
            self._handle_mission_end(ending)

    def _handle_dock_contact_confirmed(self) -> None:
        """Correct the way since the last contact, or what was held back since the robot was
        stuck. Only a contact without that counts for the heading in the dock. The live
        picture gets the same points.

        Why: docs/development/positions.md#drift-grows-a-lift-happens-at-once
        """
        if self._map_capability != MapCapability.EPHEMERAL:
            return
        robot_profile_store = None
        if self._config_entry is not None:
            data = loaded_data(self._config_entry)
            robot_profile_store = data.robot_profile_store if data is not None else None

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
            if _carried_back(dx, dy, self._picked_up_this_mission):
                self._keep_unverified(segment, thetas)
            else:
                corrected_points = _interpolate_and_correct_segment(
                    segment, dx, dy, rotation_rad,
                    picked_up=self._picked_up_this_mission,
                    # Counted from the start of this part.
                    breaks={
                        i - self._last_dock_anchor_index
                        for i in self._renderer._breaks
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

                # The only place that measures drift.
                if self._config_entry is not None:
                    data = loaded_data(self._config_entry)
                    geometry_store = data.geometry_store if data else None
                    if geometry_store is not None and (dx, dy) != (0.0, 0.0):
                        threshold_exceeded = geometry_store.record_drift(dx, dy)
                        if threshold_exceeded:
                            self._config_entry.async_create_task(
                                self.hass, self._trigger_drift_issue_enriched(dx, dy)
                            )
                        self._config_entry.async_create_task(
                            self.hass, geometry_store.async_save(self.hass, self._config_entry.entry_id)
                        )

        self._dock_anchor_buffering = False
        self._pending_segment_points = []
        self._pending_segment_thetas = []
        self._last_dock_anchor_index = len(self._mission_points)
        # Else a restart would bring back the state from before the correction.
        if self._config_entry is not None and self._had_cleaning_phase:
            self._config_entry.async_create_task(
                self.hass, self._async_save_mission_checkpoint()
            )

    def _keep_unverified(
        self,
        segment: list[tuple[float, float]],
        thetas: list[float],
    ) -> None:
        """Keep a part the dock could not verify, and mark it."""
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
            self._unverified_ranges.append([start, end])
        _LOGGER.info(
            "Map: dock contact %.1f m from where the robot measured itself, "
            "with no pickup counted -- carried back, not drift; %d points "
            "kept out of the coverage grid and the areas",
            math.hypot(*(segment[-1] if segment else (0.0, 0.0))) / 1000,
            end - start,
        )

    def _handle_mission_end(self, ending_phase: str = "") -> None:
        """End the mission: delete its stored state, feed what learns from it, forget it.
        The order matters.

        Why: docs/development/maps.md#the-end-of-a-mission-has-an-order
        """

        # Before the return below: a mission without positions has a stored state too.
        if self._config_entry is not None:
            self._config_entry.async_create_task(
                self.hass, self._async_clear_mission_checkpoint()
            )

        self._refresh_terminal_mission_images()
        if not self._mission_points:
            self._keep_or_clear_map_without_poses()
            return

        self._update_doors_and_drift(ending_phase)

        _renderer = self._renderer
        if _renderer and _renderer.has_data:
            self._config_entry.async_create_task(
                self.hass, self._async_save_map_state()
            )


        # Unknown counts as on the dock.
        # Why: docs/development/positions.md#a-mission-that-began-elsewhere-is-not-learned
        _learn_from_mission = (
            self._mission_started_on_dock is not False
        )
        if not _learn_from_mission and self._config_entry is not None:
            _LOGGER.info(
                "Map: mission started away from the dock; not adding it to "
                "the coverage grid or the areas"
            )
            _rt = self._config_entry.runtime_data
            _kept_out = _rt.missions_kept_out_of_grid
            _rt.missions_kept_out_of_grid = (
                _kept_out if isinstance(_kept_out, int) else 0
            ) + 1

        if (
            self._config_entry is not None
            and self._mission_points
            and self._renderer is not None
            and _learn_from_mission
        ):
            _gdata = self._config_entry.runtime_data
            if _gdata.grid_store is not None:
                self._feed_learning_stores(_gdata, self._renderer)

        self._forget_mission()

    def _keep_or_clear_map_without_poses(self) -> None:
        """What stays of the map after a mission without sent positions."""
        # A path from answers is stored as well.
        _renderer_now = self._renderer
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
            # Nothing drawn: an older path would hide the cloud's picture of this mission.
            self._config_entry.async_create_task(
                self.hass, self._async_clear_map_state()
            )

    def _update_doors_and_drift(self, ending_phase: str) -> None:
        """What the geometry store takes from this mission."""
        _dock_return = ending_phase in {"charge", "hmPostMsn"}

        if (self._map_capability == MapCapability.EPHEMERAL
                and _dock_return
                and len(self._mission_points) >= 20):
            data = self._config_entry.runtime_data
            if data.geometry_store:
                # Recovered below a lower limit than it began, so that it does not flicker.
                if data.geometry_store.drift_recovered():
                    self._config_entry.async_create_task(
                        self.hass, self._clear_drift_issue()
                    )
                self._config_entry.async_create_task(
                    self.hass, data.geometry_store.async_save(self.hass, self._config_entry.entry_id)
                )

        # A Smart Map robot has no areas: its doors are the gaps in its path.
        elif (
            self._map_capability == MapCapability.SMART
            and self._config_entry is not None
            and len(self._mission_points) >= 20
            and self._mission_started_on_dock is not False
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

    def _feed_learning_stores(self, _gdata: Any, renderer: MapRenderer) -> None:
        """Give the mission to the stores that learn from it, in this order.

        Why: docs/development/maps.md#the-end-of-a-mission-has-an-order
        """
        _learned_runs = _without_ranges(
            _anchored_runs(
                self._mission_points,
                renderer._breaks,
                _gdata.grid_store,
            ),
            self._unverified_ranges,
        )
        _points_for_grid, _grid_breaks = _run_points(
            self._mission_points, _learned_runs
        )
        _mission_key = str(self._mission_start_ts or "")
        #: For the doors.
        _learned_paths = [(
            _mission_key,
            [run.placed(self._mission_points) for run in _learned_runs],
        )] if _learned_runs else []
        if _points_for_grid:
            self._feed_grid(_gdata, renderer, _points_for_grid, _grid_breaks)
        # Why: docs/development/maps.md#a-mission-is-counted-once-whoever-brings-it
        _gdata.grid_store.record_processed_nmssn(
            self.mission_stats.get("nMssn")
        )
        self._config_entry.async_create_task(
            self.hass, _gdata.grid_store.async_save(self.hass, self._config_entry.entry_id)
        )

        # Now and not in a task: the backup copy below reads it.
        if (
            self._map_capability == MapCapability.EPHEMERAL
            and _gdata.outline_store is not None
        ):
            _gdata.outline_store.recompute_sync(_gdata.grid_store.cells)

        self._start_room_segmentation(_gdata, _learned_paths)

        # Only save: working it out again would count the mission twice.
        if (
            self._map_capability == MapCapability.EPHEMERAL
            and _gdata.outline_store is not None
        ):
            self._config_entry.async_create_task(
                self.hass, _gdata.outline_store.async_save(self.hass, self._config_entry.entry_id)
            )

        self._record_trajectory(_gdata, _mission_key, _learned_runs)
        _LOGGER.debug(
            "GridStore: updated from mission — %d pose pts, %d stuck pts",
            len(self._mission_points), len(self._stuck_mission_points),
        )

    def _feed_grid(
        self,
        _gdata: Any,
        renderer: MapRenderer,
        _points_for_grid: list[tuple[float, float]],
        _grid_breaks: set[int],
    ) -> None:
        """Add what was learned from the mission to the grid."""
        # Local time here: the grid store knows no Home Assistant.
        _stuck_wh: tuple[int, int] | None = None
        _stuck_day: int | None = None
        _start_ts = self._mission_start_ts
        if _start_ts:
            try:
                _parsed = dt_util.parse_datetime(_start_ts)
                if _parsed is not None:
                    _local = dt_util.as_local(_parsed)
                    _stuck_wh = (_local.weekday(), _local.hour)
                    _stuck_day = epoch_day(_local.date())
            except Exception:  # noqa: BLE001
                pass
        _gdata.grid_store.update_from_mission(
            _points_for_grid,
            self._stuck_mission_points,
            stuck_wh=_stuck_wh,
            stuck_day=_stuck_day,
            robot_radius_mm=renderer._cfg.robot_diameter_mm / 2,
            breaks=_grid_breaks,
            whole_home=_mission_was_whole_home(_gdata),
        )

    def _start_room_segmentation(
        self, _gdata: Any, _learned_paths: list[Any]
    ) -> None:
        """Work out the areas in the executor. What it needs of this mission is read now,
        before the mission is recorded and forgotten.
        """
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
                    # Why: docs/development/maps.md#three-missions-come-first
                    missions_seen=_gdata.grid_store.missions_learned,
                    paths=[*_recent_paths, *_learned_paths],
                    learned_paths=list(_learned_paths),
                ),
                name="roomba_plus_room_segmentation",
            )

    def _record_trajectory(
        self, _gdata: Any, _mission_key: str, _learned_runs: list[LearnedRun]
    ) -> None:
        """Keep the mission's path among the last ones."""
        if (
            self._map_capability == MapCapability.EPHEMERAL
            and _gdata.trajectory_store is not None
        ):
            _gdata.trajectory_store.record_mission(
                _mission_key, self._mission_points,
                ended_at=dt_util.now().isoformat(),
                thetas_deg=self._mission_thetas,
                # For checking the doors again later.
                learned_runs=[list(r) for r in _learned_runs],
            )
            self._config_entry.async_create_task(
                self.hass, _gdata.trajectory_store.async_save(self.hass, self._config_entry.entry_id)
            )

    def _forget_mission(self) -> None:
        """Empty what was collected during the mission."""
        self._mission_points = []
        self._mission_thetas = []
        self._stuck_mission_points = []
        self._npicks_at_start = None
        self._picked_up_this_mission = False
        self._unverified_ranges = []
        # Still held back means that the dock was never reached.
        self._dock_anchor_buffering = False
        self._pending_segment_points = []
        self._pending_segment_thetas = []
        self._last_dock_anchor_index = 0
        self._dock_contact_streak = 0
        self._dock_contact_first_ts = 0.0
        self._mission_start_ts = None

    def _show_new_rooms(self) -> None:
        """A new picture once the areas are there: the one of the mission's end has the old."""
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
        """Work out the areas and do what follows from them. When it fails, they stay as
        they were until the next mission.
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
            # The areas are the same, the doors shown are not.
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
        # Only for a new area without a name.
        if len(store.unconfirmed_rooms) > unconfirmed_before:
            self._config_entry.async_create_task(
                self.hass, self._trigger_zone_issue()
            )
        self._config_entry.async_create_task(
            self.hass, store.async_save(self.hass, entry_id)
        )
        if gdata.geometry_store is not None:
            gdata.geometry_store.update_from_room_seg_store(store)
            self._config_entry.async_create_task(
                self.hass, gdata.geometry_store.async_save(self.hass, entry_id)
            )
        # A copy now and then, should the live one be damaged.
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
        """Store the finished path."""
        if not self._renderer:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _map_storage_key(self._config_entry.entry_id),
        )
        await store.async_save(
            {
                **self._renderer.dump_state(),
                "position_source": self._position_source,
                # To turn the path when the setting changes.
                "live_turn_rad": self._live_position_turn_rad,
                "live_turn_auto_rad": self._live_turn_auto_rad,
                # So that a repeated state is known after a restart too.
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
        """Remove the stored path."""
        if self._config_entry is None:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _map_storage_key(self._config_entry.entry_id),
        )
        await store.async_remove()

    async def _async_restore_map_state(self) -> None:
        """Load the stored path; without one the map starts empty."""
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

        # Asking was switched off since: the user wants the cloud's picture.
        if data.get("position_source") == POSITION_SOURCE_REQUEST and not (
            self._config_entry.options.get(
                CONF_LIVE_POSITION_REQUESTS, DEFAULT_LIVE_POSITION_REQUESTS
            )
        ):
            _LOGGER.debug("Map: requested path not restored, option is off")
            return

        # Before the first message, which may repeat the ended mission.
        self._take_ended_mission(data)
        if self._renderer.restore_state(data):
            self._position_source = (
                POSITION_SOURCE_REQUEST
                if data.get("position_source") == POSITION_SOURCE_REQUEST
                else POSITION_SOURCE_POSE
            )
            if self._position_source == POSITION_SOURCE_REQUEST:
                self._take_live_turn(data)
                self._sync_live_turn(write_state=False)
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
            _LOGGER.debug(
                "Map: restored %d points from storage",
                self._renderer.point_count,
            )
        else:
            robot_logger(_LOGGER, self._config_entry).warning("Map: stored state was incompatible, starting blank")


    async def _async_load_pending_checkpoint(self) -> None:
        """Load the state of a running mission; the first message decides about it."""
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
        """Go on with the stored mission if the robot still reports its start time, whatever
        its phase, else end it once.

        Why: docs/development/maps.md#a-restart-does-not-lose-the-running-mission
        """
        checkpoint = self._pending_checkpoint
        self._pending_checkpoint = None
        if checkpoint is None:
            return

        # Its end was already taken in.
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
            # A mission MissionFlow does not know is ended by `_end_resumed_mission_if_over`.
            flow = self._mission_flow()
            self._resumed_outside_flow = not (flow is not None and flow.in_mission)
            self._resumed_end_streak = 0
            self._last_stuck_count = checkpoint.get("last_stuck_count", 0)
            self._dock_anchor_buffering = checkpoint.get("dock_anchor_buffering", False)
            self._pending_segment_points = list(checkpoint.get("pending_segment_points", []))
            self._pending_segment_thetas = list(checkpoint.get("pending_segment_thetas", []))
            self._last_dock_anchor_index = checkpoint.get("last_dock_anchor_index", 0)
            self._unverified_ranges = _checkpoint_ranges(checkpoint)
            renderer_state = checkpoint.get("renderer_state")
            if self._renderer is not None and renderer_state:
                self._renderer.restore_state(renderer_state)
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
        """Whether the path of this mission is already recorded. False where that cannot be
        known, as on a Smart Map robot.
        """
        key = checkpoint.get("mission_start_ts")
        if not key or self._config_entry is None:
            return False
        data = loaded_data(self._config_entry)
        store = data.trajectory_store if data is not None else None
        has = store.has_mission if store is not None else None
        return callable(has) and has(str(key)) is True

    def _salvage_orphaned_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        """End a stored mission as if it had just stopped. No phase is given, since nobody
        knows whether it reached the dock, so no drift is measured.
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
        """Store the running mission, each time over the last copy. Nothing is learned from
        it before its end.

        Why: docs/development/maps.md#a-restart-does-not-lose-the-running-mission
        """
        if self._config_entry is None:
            return
        # Tasks start at once, inside the message that caused them. That message can still
        # end the mission and delete the copy, so let it finish first.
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
            "started_on_dock": self._mission_started_on_dock,
            "renderer_state": self._renderer.dump_state() if self._renderer else None,
            "live_turn_rad": self._live_position_turn_rad,
            "live_turn_auto_rad": self._live_turn_auto_rad,
            # Else the known stuck count would look like a new stuck event.
            "last_stuck_count": self._last_stuck_count,
            "dock_anchor_buffering": self._dock_anchor_buffering,
            "pending_segment_points": list(self._pending_segment_points),
            "pending_segment_thetas": list(self._pending_segment_thetas),
            "last_dock_anchor_index": self._last_dock_anchor_index,
            "unverified_ranges": [
                list(r) for r in self._unverified_ranges
            ],
        })
        _LOGGER.debug(
            "Map: saved mission checkpoint — %d pose pt(s), %d stuck pt(s)",
            len(self._mission_points), len(self._stuck_mission_points),
        )

    async def _async_clear_mission_checkpoint(self) -> None:
        """Delete the stored state of the running mission."""
        if self._config_entry is None:
            return
        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MISSION_CHECKPOINT_STORAGE_VERSION,
            _mission_checkpoint_storage_key(self._config_entry.entry_id),
        )
        await store.async_remove()

    async def _trigger_zone_issue(self) -> None:
        from homeassistant.helpers import issue_registry as ir
        # One for each robot, else the second would replace the first.
        ir.async_create_issue(
            self.hass, DOMAIN, f"zones_need_naming_{self._config_entry.entry_id}",
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="zones_need_naming",
            translation_placeholders={"name": self._config_entry.title},
        )

    async def _trigger_drift_issue_enriched(self, dx: float, dy: float) -> None:
        """Send `map_drift_detected` with direction and distance. An event and no repair
        notice, since it usually goes away by itself.
        """
        from .repairs import async_enrich_drift_issue
        await async_enrich_drift_issue(self.hass, self._config_entry, dx=dx, dy=dy)

    async def _clear_drift_issue(self) -> None:
        """Drift is small again: the next one is reported anew."""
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
    """The coverage grid as a picture: dark where the robot was often, light where
    seldom, red where it was often stuck. New after each mission.

    Why: docs/development/maps.md#the-grid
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
        """Figures of the grid, and the extent and coordinates of the picture."""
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
            # The picture is square, the bounding box is not.
            "render_extent_mm":  self._grid_store.render_extent_mm(),
            # The grid is always in the robot's coordinates: the cloud's coverage is turned
            # into them, and answers never reach it.
            "frame":             FRAME_POSE,
            "last_mission_end":  self._attr_image_last_updated.isoformat()
                                 if self._attr_image_last_updated else None,
        }

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return "cleanMissionStatus" in new_state

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Only the state: a new picture is announced by the end of a mission."""
        state = json_data.get("state", {}).get("reported", {})
        if not self.new_state_filter(state):
            return
        self.vacuum_state = roomba_reported_state(self.vacuum)
        self.schedule_update_ha_state()

    @staticmethod
    def _blank_image() -> bytes:
        """An empty picture while the grid has nothing."""
        try:
            from PIL import Image
            img = Image.new("RGBA", (400, 400), (255, 255, 255, 0))
        except ImportError:
            # Without Pillow: one transparent pixel.
            import base64
            return base64.b64decode(
                b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVQI12NgAAIABQ"
                b"AABjkB6QAAAABJRU5ErkJggg=="
            )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


def floor_plan_label(
    region_id: str, cloud_name: str | None, options: Mapping[str, Any], pmap_id: str
) -> str:
    """The name in a room of a floor plan: the map's own, else one typed in for this
    map, else the number. Names without a map are not used: numbers repeat.
    """
    if cloud_name and cloud_name != region_id:
        return cloud_name
    zone_data = options.get("smart_zone_data") or {}
    entry = zone_data.get(region_id) if isinstance(zone_data, dict) else None
    if isinstance(entry, dict) and entry.get("pmap_id") == pmap_id and entry.get("name"):
        return str(entry["name"])
    return region_id


class RoombaFloorPlanImage(IRobotEntity, ImageEntity):
    """The rooms of one stored map, whichever map the robot is on. In the map's own
    coordinates, so without robot and path. Switched off until the user wants it.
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
        runtime = loaded_data(self._config_entry)
        return runtime.cloud_coordinator if runtime is not None else None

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

        # These options are saved without a reload.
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
        """A new version of this map is a new picture."""
        version = self._version()
        if version != self._shown_version:
            self._shown_version = version
            self._picture_changed()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # Cloud entity — no MQTT updates

    @property
    def available(self) -> bool:
        """Unavailable once the account has the map no longer."""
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
        """Runs in the executor."""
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


#: Seconds between two writes of a new position.
POSITION_WRITE_SEC = 2.0


class RoombaRoomsImage(IRobotEntity, ImageEntity):
    """The rooms map: rooms, walls and doors, with what a map card needs to choose a
    room. Its attributes go the same way to pixels as the picture.

    Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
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

        # How the last picture went from millimetres to pixels.
        self._last_x_min: float = 0.0
        self._last_x_max: float = 1.0
        self._last_y_min: float = 0.0
        self._last_y_max: float = 1.0
        self._last_size:  int   = 600
        self._last_turns: int   = 0
        # Before the first picture there is nothing the attributes could belong to.
        self._rendered_once: bool = False
        self._rendered_fallback: bool = False
        self._local_render_cache: tuple[Any, bytes] | None = None

        # Why: docs/development/map-pictures.md#the-rooms-are-drawn-again-only-when-something-changed
        self._room_render_cache_key: tuple[Any, ...] | None = None
        self._room_render_cache: dict[str, Any] | None = None
        self._local_attrs: dict[str, Any] | None = None
        self._position_write: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        # Draw at once, so that the attributes are there before anyone asks.
        data = self._config_entry.runtime_data
        if data.umf_aligner and data.umf_aligner.room_polygons_umf:
            await self.hass.async_add_executor_job(self._render_rooms_png)

        if data is not None and data.map_capability == MapCapability.EPHEMERAL:
            await self._async_refresh_local_attributes()

        @callback
        def _on_mission_images_updated() -> None:
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
            self._cache = None
            if self._config_entry.runtime_data.map_capability != MapCapability.EPHEMERAL:
                self.async_write_ha_state()
                return
            self._config_entry.async_create_background_task(
                self.hass,
                self._async_write_with_local_attributes(),
                name="roomba_plus_rooms_map_attributes",
            )

        # A name typed in is an option saved without a reload.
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

        live = data.live_position
        if live is not None:
            self.async_on_remove(live.add_listener(lambda _position: self._robot_moved()))
        self.async_on_remove(self._forget_position_write)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # The picture follows the cloud, not the messages

    def on_message(self, json_data: dict[str, Any]) -> None:
        """Only the robot's position matters here."""
        reported = (json_data.get("state") or {}).get("reported") or {}
        if self.enabled and "pose" in reported:
            self._robot_moved()

    @callback
    def _robot_moved(self) -> None:
        """Write a new position, but not too often: the attributes hold the whole map. The
        last one is always written.
        """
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
        """Work out the 900-series' attributes in the executor, not on every state write."""
        source = self._layout_source()
        self._local_attrs = (
            self._local_attributes(source[1])
            if source is not None and source[0] == LAYOUT_SOURCE_LOCAL
            else None
        )

    async def _async_refresh_local_attributes(self) -> None:
        """The same as a task. If it fails, the picture stays."""
        try:
            await self.hass.async_add_executor_job(self._refresh_local_attributes)
        except Exception:  # noqa: BLE001 - the picture still updates
            _LOGGER.warning(
                "Roomba+ rooms map: the room layout could not be worked out",
                exc_info=True,
            )

    async def _async_write_with_local_attributes(self) -> None:
        """Work out the attributes, then write the state."""
        await self._async_refresh_local_attributes()
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """The rooms map as PNG."""
        return await self.hass.async_add_executor_job(self._render_rooms_png)

    async def async_naming_image(self) -> bytes | None:
        """The rooms map with a name or number in every room, whatever the setting says: the
        form asks by number.
        """
        return await self.hass.async_add_executor_job(
            functools.partial(self._render_rooms_png, force_labels=True)
        )

    def _render_rooms_png(self, *, force_labels: bool = False) -> bytes:
        """Draw the rooms in the executor: in the robot's coordinates once the map is laid
        over them, before that in the map's own, which can look turned.

        Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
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

        # Names are part of the picture, and so of its key.
        labels: dict[str, str] = {}
        if force_labels or self._config_entry.options.get(
            CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS
        ):
            cloud_names = aligner.rid_to_name()
            for rid in polygons_umf:
                cloud = cloud_names.get(rid)
                # A room without a name comes with its number as the name.
                if cloud == rid:
                    cloud = None
                labels[str(rid)] = map_room_label(str(rid), cloud, self._config_entry.options)

        # Why: docs/development/map-pictures.md#the-rooms-are-drawn-again-only-when-something-changed
        turns = quarter_turns(
            self._config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        wall_mm, door_mm = _wall_and_door_mm(self._config_entry.options)
        cache_key = (
            aligner.pmap_version_id, aligned, tuple(sorted(labels.items())), turns,
            wall_mm, door_mm,
        )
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

        self._last_x_min = x_min
        self._last_x_max = x_max
        self._last_y_min = y_min
        self._last_y_max = y_max
        self._last_size  = size
        self._last_turns = turns
        # For the cleaning map, so that both can lie over each other.
        _rt = loaded_data(self._config_entry)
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

        self._room_render_cache_key = cache_key
        self._room_render_cache = {
            "png": png_bytes,
            "x_min": x_min, "x_max": x_max,
            "y_min": y_min, "y_max": y_max,
            "size": size,
        }
        return png_bytes

    def _local_layout(self) -> RoomLayout | None:
        """The 900-series' own rooms, or None when there is not one."""
        data = loaded_data(self._config_entry)
        if data is None or data.map_capability != MapCapability.EPHEMERAL:
            return None
        layout = _local_room_layout(self, self._config_entry, float(ROBOT_DIAMETER_MM_900_SERIES))
        return layout if layout is not None and layout.rooms else None

    def _cloud_aligned(self) -> bool:
        """Whether the iRobot map is laid over the robot's coordinates."""
        data = loaded_data(self._config_entry)
        aligner = data.umf_aligner if data is not None else None
        return (
            aligner is not None and bool(aligner.room_polygons_umf)
            and aligner.aligned is True
        )

    def _layout_source(self) -> tuple[str, Any] | None:
        """Which rooms are drawn, and from what.

        Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
        """
        data = loaded_data(self._config_entry)
        aligner = data.umf_aligner if data is not None else None
        has_cloud = aligner is not None and bool(aligner.room_polygons_umf)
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
        """The extent, the way to pixels and the scale. Mirrored and turned like the path;
        the millimetres of the attributes are not.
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
        """The names to draw: with the setting, or for the naming form."""
        if not (force or self._config_entry.options.get(
            CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS
        )):
            return {}
        area_ids = self._local_area_ids()
        return {key: _local_room_name(key, area_ids.get(key) or [key]) for key in layout.rooms}

    def _local_area_ids(self) -> dict[str, list[str]]:
        seg = self._config_entry.runtime_data.room_seg_store
        ids = seg.layout_area_ids if seg is not None else None
        return ids() if callable(ids) else {}

    def _render_local_png(self, layout: RoomLayout, *, force_labels: bool = False) -> bytes:
        """Draw the 900-series' own rooms."""
        extent, to_px, scale = self._local_frame(layout)
        labels = self._local_labels(layout, force=force_labels)
        turns = quarter_turns(
            self._config_entry.options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)
        )
        key = (id(layout), tuple(sorted(labels.items())), turns, extent)
        cached = self._local_render_cache
        if cached is not None and cached[0] == key:
            return bytes(cached[1])
        self._config_entry.runtime_data.room_map_extent_mm = extent
        png = draw_local_layout_png(layout, labels, to_px, 600, scale)
        self._local_render_cache = (key, png)
        return png

    def _local_attributes(self, layout: RoomLayout) -> dict[str, Any]:
        """The attributes of the 900-series' own rooms, as for an iRobot map. Areas with one
        name are one room, with the smallest of their ids and all of them in `region_ids`.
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
        geometry_store = self._config_entry.runtime_data.geometry_store
        if geometry_store is not None and geometry_store.door_markers:
            attrs["door_markers"] = [
                {
                    "id": m.id, "cx": m.cx, "cy": m.cy,
                    "label": m.label, "mission_count": m.mission_count,
                }
                for m in geometry_store.door_markers
            ]
        grid_store = self._config_entry.runtime_data.grid_store
        if grid_store is not None:
            candidates = grid_store.furniture_candidates()
            if candidates:
                attrs["furniture_candidates"] = [
                    {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                ]
        return attrs

    def _to_px_last(self, x_mm: float, y_mm: float) -> tuple[int, int]:
        """Millimetres to pixels as in the last picture."""
        scale = self._last_size / max(
            self._last_x_max - self._last_x_min,
            self._last_y_max - self._last_y_min,
            1.0,
        )
        return _turn_px(
            int((x_mm - self._last_x_min) * scale),
            int(self._last_size - (y_mm - self._last_y_min) * scale),
            self._last_size, self._last_turns,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The map, and with `vacuum_position` the robot on it when that is known."""
        attrs = self._map_attributes()
        if attrs.get("calibration_points"):
            position = vacuum_position(
                self._config_entry, roomba_reported_state(self.vacuum), attrs.get("frame"),
            )
            if position is not None:
                attrs["vacuum_position"] = position
        return attrs

    def _map_attributes(self) -> dict[str, Any]:
        """Calibration, rooms, zones, doors and furniture. While the rooms are in the map's
        own coordinates, only calibration and rooms, with `alignment_pending`.

        Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
        """
        attrs: dict[str, Any] = {}
        if self._config_entry is None:
            return attrs
        # Worked out before, never here in the event loop.
        local = self._local_attrs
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
            self._rendered_once      # aligned render done
            or self._rendered_fallback  # fallback render done
        )
        if not rendered:
            return attrs

        attrs["layout_source"] = LAYOUT_SOURCE_CLOUD
        # Without the cloud these are the names it last had.
        read_at = rooms_read_at(data)
        if read_at is not None:
            attrs["rooms_read_at"] = read_at
        if aligned:
            attrs["alignment_pending"] = False
            attrs["frame"] = FRAME_POSE
        else:
            attrs["alignment_pending"] = True
            attrs["frame"] = FRAME_CLOUD_MAP

        # Three points, in the coordinates of the picture.
        all_coords = [pt for poly in polygons_umf.values() for pt in poly]
        if all_coords:
            xs = [c[0] for c in all_coords]
            ys = [c[1] for c in all_coords]
            if aligned:
                cal = aligner.calibration_points(self._to_px_last)
                if cal:
                    attrs["calibration_points"] = cal
            else:
                anchors = [
                    (min(xs), min(ys)),
                    (max(xs), min(ys)),
                    (min(xs), max(ys)),
                ]
                attrs["calibration_points"] = [
                    {
                        "vacuum": {"x": x, "y": y},
                        "map":    {"x": px, "y": py},
                    }
                    for x, y in anchors
                    for px, py in [self._to_px_last(x, y)]
                ]

        cc = self._config_entry.runtime_data.cloud_coordinator
        rid_to_type = (
            {r["id"]: r.get("region_type", "default") for r in cc.regions}
            if cc is not None else {}
        )
        # The name the room list shows; the map's own outline can come without one.
        rid_to_name = {
            **aligner.rid_to_name(),
            **region_names_across_maps(cc),
        }
        rooms: dict[str, dict[str, Any]] = {}
        for rid, poly_umf in polygons_umf.items():
            poly_coords: list[tuple[float, float]]
            if aligned:
                # A room with a point outside the map is left out.
                raw = [aligner.umf_to_pose(x, y) for x, y in poly_umf]
                poly_coords = [p for p in raw if p is not None]
                if len(poly_coords) != len(raw):
                    continue
            else:
                poly_coords = list(poly_umf)
            if not poly_coords:
                continue
            room_name = room_display_name(
                str(rid), rid_to_name.get(rid), self._config_entry.options
            )
            # Millimetres: the card makes pixels of them. The point lies inside the room, which
            # the middle of an L-shaped one need not.
            cx, cy = label_point(poly_coords)
            icon = REGION_TYPE_ICONS.get(
                rid_to_type.get(rid, "default"), REGION_TYPE_ICONS["default"]
            )
            rooms[room_name] = {
                "outline": [[x, y] for x, y in poly_coords],
                "name":    room_name,
                "room_id": room_slug(room_name),
                # `clean_room` takes the id too, and it survives a new name.
                "region_id": str(rid),
                "icon":    icon,
                "x":       cx,
                "y":       cy,
            }
        if rooms:
            attrs["rooms"] = rooms

        # These are in the robot's coordinates, so only on a picture that is too.
        if aligned:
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

            # In the robot's coordinates already. A later correction does not move them.
            geometry_store = data.geometry_store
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

            grid_store = data.grid_store if data is not None else None
            if grid_store is not None:
                candidates = grid_store.furniture_candidates()
                if candidates:
                    attrs["furniture_candidates"] = [
                        {"x_mm": c["x_mm"], "y_mm": c["y_mm"]} for c in candidates
                    ]

        return attrs

    @staticmethod
    def _blank_png(lines: tuple[str, ...] = ()) -> bytes:
        """A picture with only a few lines of text, readable on light and dark."""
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
        """The picture when there are no rooms, with the reason in words."""
        runtime = loaded_data(self._config_entry)
        if (
            runtime is not None
            and runtime.map_capability == MapCapability.EPHEMERAL
            and runtime.umf_aligner is None
        ):
            return self._blank_png((
                "No room layout yet.",
                "A 900 series learns its rooms",
                "from its cleaning runs.",
            ))
        if runtime is None or runtime.cloud_coordinator is None:
            return self._blank_png((
                "No room layout.",
                "Room shapes come from the iRobot account:",
                "Configure > iRobot cloud credentials.",
            ))
        return self._blank_png((
            "No room layout yet.",
            "Waiting for it from the iRobot cloud.",
        ))

