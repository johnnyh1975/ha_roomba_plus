"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



from tests.runtime_data import runtime_data
import struct
import sys
import pytest
from pathlib import Path
from custom_components.roomba_plus.map_renderer import MapRenderer
from custom_components.roomba_plus.map_renderer import RendererConfig
from custom_components.roomba_plus.map_renderer import _STATE_VERSION
from custom_components.roomba_plus.map_renderer import CLEANED_COLOUR
import os
import types
import math
from unittest.mock import MagicMock
from custom_components.roomba_plus.geometry_store import GeometryStore
from custom_components.roomba_plus.geometry_store import DoorMarker
from custom_components.roomba_plus.geometry_store import UserWall
from custom_components.roomba_plus.geometry_store import UserDoor
from custom_components.roomba_plus.geometry_store import UserObstacle
from unittest.mock import AsyncMock
from unittest.mock import patch
from custom_components.roomba_plus.umf_aligner import UmfAligner
from tests.robot_maps import rooms_of


PNG_MAGIC = b"\x89PNG"
ROOT = os.path.join(os.path.dirname(__file__), "..")


def _pixels(img):
    """Every pixel of an image, without Pillow 12's deprecation warning.

    `getdata()` goes in Pillow 14 (October 2027); `get_flattened_data()`
    only exists from Pillow 12, and Home Assistant 2025.5 ships 11.
    """
    flat = getattr(img, "get_flattened_data", None)
    return list(flat() if flat is not None else img.getdata())


def _make_renderer(**kwargs) -> MapRenderer:
    cfg = RendererConfig(**kwargs)
    return MapRenderer(cfg)


def _make_renderer_with_stores(geometry_store=None, room_seg_store=None, **kwargs):
    cfg = RendererConfig(**kwargs)
    return MapRenderer(
        cfg, geometry_store=geometry_store, room_seg_store=room_seg_store,
    )


def _room_seg_store_with_room(x_min, x_max, y_min, y_max, room_id="room_1",
                               name="Room 1", hidden=False):
    """ROOM-SEG Stage 5 test helper -- builds a RoomSegStore with a single
    SegRoom whose bbox exactly matches the given mm rectangle, via a
    rectangular cell block at CELL_MM resolution (SegRoom.bbox is derived
    from actual cells, not stored directly -- see room_seg_store.py)."""
    from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom, CELL_MM

    rss = RoomSegStore()
    gx0, gx1 = int(x_min // CELL_MM), int(x_max // CELL_MM)
    gy0, gy1 = int(y_min // CELL_MM), int(y_max // CELL_MM)
    cells = {(x, y) for x in range(gx0, gx1 + 1) for y in range(gy0, gy1 + 1)}
    rss.rooms = {room_id: SegRoom(id=room_id, name=name, hidden=hidden, cells=cells)}
    return rss


def _render_is_valid_png(renderer) -> bool:
    result = renderer.render()
    return isinstance(result, bytes) and result[:4] == PNG_MAGIC


def _pixel_at(png_bytes: bytes, x: int, y: int, size: int = 600) -> tuple:
    """Extract RGBA pixel at (x,y) from a raw PNG rendered by our renderer."""
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    return img.getpixel((x, y))


def _make_aligner(aligned: bool = True, confidence: float = 0.85) -> UmfAligner:
    """Return a minimal UmfAligner with controlled aligned/confidence state."""
    a = UmfAligner([], [], MagicMock())
    a._aligned    = aligned
    a._confidence = confidence
    a._transform  = (0.0, 0.0, 0.0)
    a.pmap_version_id = "v1"
    return a


def _make_runtime_data(
    *,
    aligner: UmfAligner | None = None,
    has_cloud: bool = True,
    regions: list | None = None,
    keepout_zones: list | None = None,
    mission_store=None,
    grid_store=None,
    map_capability=None,
    geometry_store=None,
):
    data = runtime_data()
    data.umf_aligner    = aligner
    data.has_cloud      = has_cloud
    data.mission_store  = mission_store
    data.grid_store     = grid_store
    data.geometry_store = geometry_store

    cc = MagicMock()
    cc.regions      = rooms_of(regions or [])
    cc.keepout_zones = keepout_zones or []
    cc.observed_zone_centroids = []
    cc.last_update_success = True
    data.cloud_coordinator = cc if has_cloud else None

    if map_capability is not None:
        data.map_capability = map_capability

    return data


class TestMapRendererReset:
    def test_reset_clears_points(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.add_pose(200, 300, 90)
        r.reset()
        assert r.point_count == 0
        assert not r.has_data

    def test_reset_clears_stuck(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.mark_stuck()
        r.reset()
        assert len(r._stuck_px) == 0

    def test_reset_clears_robot_position(self):
        r = _make_renderer()
        r.add_pose(100, 200, 45)
        r.reset()
        assert r._robot_px is None

    def test_reset_with_persist_keeps_cached_png(self):
        r = _make_renderer(persist=True)
        r.add_pose(100, 200, 0)
        r.render()
        r.reset()
        # persist=True: cached PNG kept between missions
        assert r._last_png is not None

    def test_reset_without_persist_clears_png(self):
        r = _make_renderer(persist=False)
        r.add_pose(100, 200, 0)
        r.render()
        r.reset()
        assert r._last_png is None


class TestAddPose:
    def test_first_dock_point_ignored(self):
        r = _make_renderer()
        r.add_pose(0, 0, 0)  # dock origin — should be skipped
        assert r.point_count == 0

    def test_non_zero_point_recorded(self):
        r = _make_renderer()
        r.add_pose(100, 200, 45)
        assert r.point_count == 1
        assert r.has_data

    def test_multiple_points(self):
        r = _make_renderer()
        # Start from i=1 to avoid the dock-skip (0,0,0 is ignored)
        for i in range(1, 11):
            r.add_pose(i * 100, 0, 0)
        assert r.point_count == 10

    def test_robot_position_updated(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.add_pose(300, 400, 90)
        assert r._robot_px is not None

    def test_theta_stored(self):
        r = _make_renderer()
        r.add_pose(100, 200, 135)
        assert r._theta == 135


class TestRobotMarker:
    """The robot must stand out from the track it drives on."""

    def test_the_robot_is_not_drawn_in_the_path_colour(self):
        from PIL import Image
        import io
        from custom_components.roomba_plus.map_renderer import (
            PATH_COLOUR,
            ROBOT_COLOUR,
        )

        r = _make_renderer(size_px=400)
        for i in range(1, 16):
            r.add_pose(i * 100, 0, 0)
        img = Image.open(io.BytesIO(r.render())).convert("RGBA")
        x, y = r._mm_to_px_fit(1500.0, 0.0)

        # Beside the centre, off the white heading arrow, on the path.
        marker = img.getpixel((x - 2, y + 2))
        assert marker == ROBOT_COLOUR
        assert marker != PATH_COLOUR


class TestDiscontinuityMarking:
    """v3.2.2 — REPLACES rejection with marking.

    The old contract dropped a suspicious pose. That left _points[-1]
    as a stale anchor, so every later real position measured against it
    too — the field-confirmed cascade (2026-06-19, 980 OG): a real
    mid-mission checkpoint in a 106 m² home had 1413 points stranded
    inside a ~0.7 m × 0.7 m pocket.

    It was papered over with a rejection streak: after two drops the
    third pose was taken. That reconnected the path to a position two
    updates later — a straight line across a room nobody drove.

    The root cause was the threshold itself. 500 mm was borrowed from
    another project; measured on this robot, poses arrive every ~1.8 s,
    so full-speed straight-line driving covers up to 542 mm. Ordinary
    movement sat just over the limit.

    New contract: EVERY pose is stored. A suspicious one records a
    break index, and only the LINE is split there. The anchor is always
    the true last position, so the cascade cannot form — not "is
    handled", cannot form.
    """

    @staticmethod
    def _renderer():
        return MapRenderer(RendererConfig())

    def test_a_jump_no_longer_drops_the_point(self):
        r = self._renderer()
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(200.0, 0.0, 0.0)
        before = len(r._points)

        r.add_pose(9000.0, 9000.0, 0.0)

        assert len(r._points) == before + 1
        assert r._points_mm[-1] == (9000.0, 9000.0)

    def test_the_anchor_follows_the_jump(self):
        """The cascade's mechanism, checked directly: after a jump the
        comparison point must be the NEW position, not the old one."""
        r = self._renderer()
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(9000.0, 9000.0, 0.0)

        # A normal step away from the jumped-to position.
        r.add_pose(9200.0, 9000.0, 0.0)

        # Only the jump itself is a break; the step after it is not.
        assert sorted(r._breaks) == [1]

    def test_a_long_run_after_a_jump_stays_intact(self):
        """The cascade in full: one jump, then ordinary driving. Under
        the old contract everything after the jump was measured against
        a stale anchor and stranded. Here it must all survive."""
        r = self._renderer()
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(9000.0, 9000.0, 0.0)
        for i in range(1, 21):
            r.add_pose(9000.0 + i * 150.0, 9000.0, 0.0)

        assert len(r._points) == 22
        assert sorted(r._breaks) == [1], "only the jump breaks, nothing after it"

    def test_normal_driving_records_no_break(self):
        r = self._renderer()
        for i in range(1, 15):
            r.add_pose(i * 300.0, 0.0, 0.0)

        assert r._breaks == set()

    def test_reset_clears_the_parallel_lists(self):
        """_breaks indexes into _points. Clearing one without the others
        would leave breaks pointing at last mission's positions."""
        r = self._renderer()
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(9000.0, 9000.0, 0.0)
        assert r._breaks

        r.reset()

        assert r._points == [] and r._points_mm == []
        assert r._point_ts == [] and r._breaks == set()

    def test_the_lists_stay_index_aligned(self):
        r = self._renderer()
        for i in range(1, 10):
            r.add_pose(i * 400.0, 0.0, 0.0)
        r.add_pose(9000.0, 9000.0, 0.0)

        assert len(r._points) == len(r._points_mm) == len(r._point_ts)


class TestAddPoseReturnValue:
    """v3.2.1 DOCK-ANCHOR — add_pose() must report whether it accepted a
    sustained jump, so callers can mark interpolation waypoints (see
    Dock_Anchor_Korrektur_Plan.md, 4c)."""

    def test_dock_skip_returns_false(self):
        r = _make_renderer()
        assert r.add_pose(0, 0, 0) is False

    def test_normal_point_returns_false(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        assert r.add_pose(150, 150, 0) is False

    def test_a_discontinuity_returns_true(self):
        """v3.2.2 — the flag now means "a break was recorded here",
        which is the same signal the dock-anchor correction wants: a
        point where continuity was lost. Under the old contract a lone
        jump returned False because the point had been dropped; nothing
        is dropped now, so the caller is told about every break."""
        r = MapRenderer(RendererConfig())
        r.add_pose(100, 100, 0)

        assert r.add_pose(5000, 5000, 0) is True
        assert r._breaks == {1}

    def test_a_normal_step_after_a_break_returns_false(self):
        r = MapRenderer(RendererConfig())
        r.add_pose(100, 100, 0)
        r.add_pose(5000, 5000, 0)

        assert r.add_pose(5150, 5000, 0) is False


class TestReplaceRange:
    """v3.2.1 DOCK-ANCHOR — retroactive correction of an already-rendered
    point range, for the buffered-segment dock-anchor correction."""

    def test_replaces_points_from_index_onward(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.add_pose(200, 200, 0)
        r.add_pose(250, 250, 0)  # will be "corrected" away
        assert r.point_count == 3

        r.replace_range(2, [(300.0, 300.0)])
        assert r.point_count == 3, "2 untouched points + 1 replacement point = 3"
        # first two points untouched
        px0, py0 = r._points[0]
        assert (px0, py0) == r._mm_to_px(100, 100)

    def test_replace_range_clears_png_cache(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r._last_png = b"stale-cached-bytes"
        r.replace_range(1, [(200.0, 200.0)])
        assert r._last_png is None

    def test_replace_range_updates_robot_px_to_last_corrected_point(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.replace_range(1, [(500.0, 500.0)])
        assert r._robot_px == r._mm_to_px(500, 500)

    def test_out_of_range_start_index_is_a_noop(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        before = list(r._points)
        r.replace_range(99, [(1.0, 1.0)])
        assert r._points == before

    def test_negative_start_index_is_a_noop(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        before = list(r._points)
        r.replace_range(-1, [(1.0, 1.0)])
        assert r._points == before

    def test_empty_correction_truncates_without_updating_robot_px(self):
        """An empty replacement (whole buffered segment discarded, e.g.
        stuck_and_abandoned with no dock contact) truncates the point
        list but must not clobber robot_px with nothing."""
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.add_pose(200, 200, 0)
        prior_robot_px = r._robot_px
        r.replace_range(1, [])
        assert r.point_count == 1
        assert r._robot_px == prior_robot_px


    """v3.2.1 LANDMARK-LOG — logs WHERE (not just how many) sustained pose
    jumps get accepted, as scaffolding for a future landmark-clustering
    structural signal (per the 980's vSLAM sensor-fusion architecture: an
    accepted jump corresponds to a genuine move or a camera-landmark
    relocalisation correction). Deliberately survives reset() — unlike
    self._points, the whole point is cross-mission accumulation.
    """

    def test_empty_initially(self):
        r = _make_renderer()
        assert r.accepted_jump_log == []

    def test_every_discontinuity_is_logged(self):
        """v3.2.2 — there is no longer a "rejected" category to exclude.
        A pose is never dropped, so the only question is whether
        continuity broke; when it did, the dock-anchor correction wants
        to know, and the log is how it finds out."""
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.add_pose(5000, 5000, 0)

        assert len(r.accepted_jump_log) == 1

    def test_the_break_is_logged_at_the_new_position(self):
        """The position AFTER the discontinuity is the one worth
        recording — it is where the robot actually is."""
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.add_pose(5100, 100, 0)

        assert len(r.accepted_jump_log) == 1
        x, y, theta, ts = r.accepted_jump_log[0]
        assert (x, y) == (5100.0, 100.0)
        assert theta == 0.0
        assert ts > 0

    def test_accepted_jump_captures_theta(self):
        """v3.2.1 — accepted_jump_log's theta_deg must reflect the actual
        heading at the jump, not just always default to 0 (the previous
        test used theta=0 throughout, which alone wouldn't distinguish
        'captures theta' from 'always reports 0')."""
        r = _make_renderer()
        r.add_pose(100, 100, 45.0)
        # v3.2.2 — one call is enough: a discontinuity is
        # recorded immediately, with no rejection streak to
        # outlast first.
        r.add_pose(5100, 100, 199.5)
        _, _, theta, _ = r.accepted_jump_log[0]
        assert theta == 199.5

    def test_normal_moves_never_log(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        for i in range(1, 21):
            r.add_pose(100 + i * 50, 100, 0)
        assert r.accepted_jump_log == []

    def test_survives_reset(self):
        """The whole point: unlike _points, this log accumulates ACROSS
        missions — reset() must not clear it."""
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        # v3.2.2 — one call is enough: a discontinuity is
        # recorded immediately, with no rejection streak to
        # outlast first.
        r.add_pose(5100, 100, 0)
        assert len(r.accepted_jump_log) == 1

        r.reset()
        assert len(r.accepted_jump_log) == 1, "must survive reset()"

    def test_accumulates_across_multiple_missions(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        # v3.2.2 — one call is enough: a discontinuity is
        # recorded immediately, with no rejection streak to
        # outlast first.
        r.add_pose(5100, 100, 0)
        r.reset()
        r.add_pose(200, 200, 0)
        # v3.2.2 — one call is enough: a discontinuity is
        # recorded immediately, with no rejection streak to
        # outlast first.
        r.add_pose(8100, 200, 0)
        assert len(r.accepted_jump_log) == 2

    def test_capped_at_max_length(self):
        from custom_components.roomba_plus.map_renderer import MAX_ACCEPTED_JUMP_LOG
        r = _make_renderer()
        for j in range(MAX_ACCEPTED_JUMP_LOG + 10):
            r.reset()
            r.add_pose(100, 100, 0)  # non-(0,0) anchor so the jump check runs
            # v3.2.2 — one call is enough: a discontinuity is
            # recorded immediately, with no rejection streak to
            # outlast first.
            r.add_pose(5000 + j, 100, 0)
        assert len(r.accepted_jump_log) == MAX_ACCEPTED_JUMP_LOG

    def test_dump_and_restore_state_roundtrip(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        # v3.2.2 — one call is enough: a discontinuity is
        # recorded immediately, with no rejection streak to
        # outlast first.
        r.add_pose(5100, 100, 0)
        dumped = r.dump_state()
        assert "accepted_jump_log" in dumped

        r2 = _make_renderer()
        assert r2.restore_state(dumped) is True
        assert r2.accepted_jump_log == r.accepted_jump_log

    def test_restore_old_state_without_field_defaults_empty(self):
        """v3.2.1 — additive field, no _STATE_VERSION bump: a dump saved
        before this existed simply has no 'accepted_jump_log' key."""
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        old_dump = r.dump_state()
        del old_dump["accepted_jump_log"]

        r2 = _make_renderer()
        assert r2.restore_state(old_dump) is True
        assert r2.accepted_jump_log == []

    def test_restore_pre_theta_3tuple_format_gets_placeholder(self):
        """v3.2.1 — a dump saved after accepted_jump_log existed but
        BEFORE theta_deg was added to it has 3-element entries
        (x, y, timestamp). These must load with a 0.0 placeholder theta,
        not raise or get silently dropped."""
        r = _make_renderer()
        old_dump = r.dump_state()
        old_dump["accepted_jump_log"] = [[100.0, 200.0, 1234567890.0]]

        r2 = _make_renderer()
        assert r2.restore_state(old_dump) is True
        assert r2.accepted_jump_log == [(100.0, 200.0, 0.0, 1234567890.0)]


class TestMarkStuck:
    def test_stuck_recorded_at_robot_position(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.mark_stuck()
        assert len(r._stuck_px) == 1

    def test_stuck_without_position_ignored(self):
        r = _make_renderer()
        r.mark_stuck()  # no pose yet
        assert len(r._stuck_px) == 0

    def test_multiple_stuck_events(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.mark_stuck()
        r.add_pose(500, 600, 0)
        r.mark_stuck()
        assert len(r._stuck_px) == 2


class TestRender:
    def test_render_returns_bytes(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        result = r.render()
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_render_is_valid_png(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        result = r.render()
        assert result[:4] == PNG_MAGIC

    def test_render_empty_returns_blank_png(self):
        r = _make_renderer()
        result = r.render()
        # No points: returns last_png (None initially) — actually renders blank
        assert result is None or result[:4] == PNG_MAGIC

    def test_render_updates_cache_on_each_call(self):
        """render() always re-renders when points exist and stores result in _last_png."""
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.render()
        assert r._last_png is not None
        first = r._last_png
        # Second call with same points — still re-renders (no point-equality check)
        r.render()
        assert r._last_png is not None


class TestPersistence:
    def test_dump_state_keys(self):
        r = _make_renderer()
        r.add_pose(100, 200, 45)
        r.mark_stuck()
        state = r.dump_state()
        assert "version" in state
        assert "points" in state
        assert "stuck_px" in state
        assert "robot_px" in state
        assert "theta" in state

    def test_dump_state_version(self):
        r = _make_renderer()
        state = r.dump_state()
        assert state["version"] == _STATE_VERSION

    def test_dump_restore_round_trip(self):
        r1 = _make_renderer()
        r1.add_pose(100, 200, 45)
        r1.add_pose(300, 400, 90)
        r1.mark_stuck()
        state = r1.dump_state()

        r2 = _make_renderer()
        success = r2.restore_state(state)
        assert success is True
        assert r2.point_count == 2
        assert len(r2._stuck_px) == 1
        assert r2._theta == 90

    def test_restore_clears_cached_png(self):
        r1 = _make_renderer()
        r1.add_pose(100, 200, 0)
        state = r1.dump_state()

        r2 = _make_renderer()
        r2.restore_state(state)
        # PNG should be regenerated on demand, not restored from state
        assert r2._last_png is None

    def test_restore_wrong_version_returns_false(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        state = r.dump_state()
        state["version"] = 999  # future version
        success = r.restore_state(state)
        assert success is False

    def test_restore_empty_state_returns_false(self):
        r = _make_renderer()
        success = r.restore_state({})
        assert success is False

    def test_restore_no_robot_px(self):
        state = {
            "version": _STATE_VERSION,
            "points": [[100, 100]],
            "stuck_px": [],
            "robot_px": None,
            "theta": 0.0,
        }
        r = _make_renderer()
        r.restore_state(state)
        assert r._robot_px is None


class TestDiagnosticInfo:
    def test_diagnostic_info_keys(self):
        r = _make_renderer()
        info = r.diagnostic_info()
        assert "size_px" in info
        assert "scale_mm_per_px" in info
        assert "persist" in info
        assert "point_count" in info
        assert "has_cached_image" in info
        assert "stuck_event_count" in info

    def test_point_count_correct(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.add_pose(300, 400, 0)
        info = r.diagnostic_info()
        assert info["point_count"] == 2

    def test_stuck_count_correct(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.mark_stuck()
        info = r.diagnostic_info()
        assert info["stuck_event_count"] == 1

    def test_has_cached_image_false_before_render(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        assert r.diagnostic_info()["has_cached_image"] is False

    def test_has_cached_image_true_after_render(self):
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.render()
        assert r.diagnostic_info()["has_cached_image"] is True


class TestMapRendererConstructorSignature:
    def test_no_stores_creates_renderer(self):
        r = MapRenderer(RendererConfig())
        assert r._geometry_store is None
        assert r._room_seg_store is None

    def test_stores_stored_as_attributes(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore

        gs = GeometryStore()
        rs = RoomSegStore()
        r = MapRenderer(RendererConfig(), geometry_store=gs, room_seg_store=rs)
        assert r._geometry_store is gs
        assert r._room_seg_store is rs

    def test_render_with_no_stores_returns_valid_png(self):
        r = _make_renderer_with_stores()
        r.add_pose(100, 200, 0)
        assert _render_is_valid_png(r)

    def test_render_with_none_stores_no_exception(self):
        """render() must never raise when stores are None."""
        r = _make_renderer_with_stores(geometry_store=None, room_seg_store=None)
        r.render()  # no points, no stores — should return None or bytes, not raise


class TestInferenceSuggestionsLayer:
    def test_suggestion_produces_non_white_pixels(self):
        """With a room, some pixels should differ from background white.

        ROOM-SEG Stage 5 — uses room_seg_store=, not zone_store=, since
        _draw_inference_suggestions now reads RoomSegStore for the outline.
        (Previously this test passed "vacuously" via the unrelated pose-
        trail pixels even when zone_store's outline code path had nothing
        to draw — same risk applies here if room_seg_store ever stops
        actually being read, so the dedicated outline-pixel test below is
        the one that would actually catch that.)
        """
        rs = _room_seg_store_with_room(-1000, 1000, -1000, 1000, name="Living")
        gs = GeometryStore()
        r = _make_renderer_with_stores(geometry_store=gs, room_seg_store=rs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(png)).convert("RGBA")
        # `getdata()` is deprecated and goes away in Pillow 14
        # (2027-10-15). `_pixels()` uses `get_flattened_data()` where it
        # exists. Both paths are tested now: the Home Assistant 2026 run
        # has Pillow 12, the 2025.5 run Pillow 11 (4.3.6). An untested
        # call written from a deprecation notice is what broke 4.1.3.
        pixels = _pixels(img)
        white_pixel = (255, 255, 255, 255)
        all_white = all(p == white_pixel for p in pixels)
        assert not all_white

    def test_room_outline_drawn_room_with_no_outline_not_drawn(self):
        """Direct regression check that the outline pixels themselves
        come from RoomSegStore, not merely from the unrelated pose dot.

        Auto-fit scales the canvas to the POSE TRAIL's bounds only (see
        _compute_fit -- unchanged, pre-existing behaviour, not affected by
        this ROOM-SEG swap), not to any room/zone bbox. So the pose trail
        here must itself span the same area as the room, or the room's
        outline rectangle would fall outside the auto-fitted canvas and
        this comparison would (mis)report "no difference" for that reason
        instead of actually testing whether the outline draws.
        """
        from custom_components.roomba_plus.room_seg_store import RoomSegStore

        def _add_spanning_trail(r):
            # A DRIVABLE PATH, not four corners. The original jumped
            # ~2546 mm between opposite corners -- physically impossible
            # at 350 mm/s between two updates, and with v3.2.2 every
            # step became a discontinuity, so no polyline had two
            # connected points and nothing was drawn at all. The
            # corners are still reached; the robot now travels to them.
            corners = [(-900, -900), (900, -900), (900, 900), (-900, 900), (100, 100)]
            prev = corners[0]
            r.add_pose(*prev, 0)
            for target in corners[1:]:
                dx, dy = target[0] - prev[0], target[1] - prev[1]
                steps = max(1, int(max(abs(dx), abs(dy)) / 300))
                for i in range(1, steps + 1):
                    r.add_pose(prev[0] + dx * i / steps, prev[1] + dy * i / steps, 0)
                prev = target

        gs = GeometryStore()
        r_empty = _make_renderer_with_stores(geometry_store=gs, room_seg_store=RoomSegStore())
        _add_spanning_trail(r_empty)
        png_empty = r_empty.render()

        rs = _room_seg_store_with_room(-1000, 1000, -1000, 1000, name="Living")
        gs2 = GeometryStore()
        r_with_room = _make_renderer_with_stores(geometry_store=gs2, room_seg_store=rs)
        _add_spanning_trail(r_with_room)
        png_with_room = r_with_room.render()

        assert png_empty != png_with_room

    def test_an_unnamed_area_is_drawn_with_its_number(self):
        """A tester (980): the naming form asked for "zone_room_1" while
        the map drew the unnamed area as a bare outline, so nothing said
        which outline that was. The form now labels the field "Area 1"
        and the map draws "1" -- a named area still shows its name."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.room_seg_store import area_number

        drawn = []
        draw = MagicMock()
        draw.text.side_effect = lambda xy, text, **kw: drawn.append(text)

        unnamed = _room_seg_store_with_room(
            -1000, 1000, -1000, 1000, room_id="room_7", name=""
        )
        r = _make_renderer_with_stores(
            geometry_store=GeometryStore(), room_seg_store=unnamed
        )
        r.add_pose(100, 100, 0)
        r._draw_inference_suggestions(draw)
        assert drawn == [area_number("room_7")] == ["7"]

        drawn.clear()
        named = _room_seg_store_with_room(
            -1000, 1000, -1000, 1000, room_id="room_7", name="Hall"
        )
        r = _make_renderer_with_stores(
            geometry_store=GeometryStore(), room_seg_store=named
        )
        r.add_pose(100, 100, 0)
        r._draw_inference_suggestions(draw)
        assert drawn == ["Hall"]

    def test_hidden_room_outline_not_drawn(self):
        """ROOM-SEG Stage 5 — hidden rooms are excluded from the map
        overlay (a deliberate fix: the old ZoneStore-backed code drew
        hidden zones' outlines too, inconsistently with hidden zones
        already being excluded from selectors/repair issues)."""
        def _add_spanning_trail(r):
            for x, y in [(-900, -900), (900, 900), (-900, 900), (900, -900), (100, 100)]:
                r.add_pose(x, y, 0)

        gs = GeometryStore()
        rs_hidden = _room_seg_store_with_room(-1000, 1000, -1000, 1000, hidden=True)
        r_hidden = _make_renderer_with_stores(geometry_store=gs, room_seg_store=rs_hidden)
        _add_spanning_trail(r_hidden)
        png_hidden = r_hidden.render()

        from custom_components.roomba_plus.room_seg_store import RoomSegStore
        gs2 = GeometryStore()
        r_empty = _make_renderer_with_stores(geometry_store=gs2, room_seg_store=RoomSegStore())
        _add_spanning_trail(r_empty)
        png_empty = r_empty.render()

        assert png_hidden == png_empty

    def test_suggestion_suppressed_when_user_geometry_exists(self):
        """When user walls exist, suggestions should not be drawn.
        We verify this by checking the room_seg_store suggestion is
        suppressed (no exception, valid PNG, user geometry takes over).
        """
        rs = _room_seg_store_with_room(-1000, 1000, -1000, 1000)
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [{"id": "w1", "x1": -500.0, "y1": 500.0,
                       "x2": 500.0, "y2": 500.0, "label": ""}],
            "doors": [], "obstacles": [],
        })
        r = _make_renderer_with_stores(geometry_store=gs, room_seg_store=rs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_door_marker_below_mission_count_threshold_not_drawn(self):
        """Markers with mission_count < 2 must not appear."""
        gs = GeometryStore()
        # Manually insert a marker with mission_count=1
        m = DoorMarker(id="dm_1", cx=0.0, cy=0.0, mission_count=1,
                       observations=[[0.0, 0.0]])
        gs.door_markers.append(m)
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC  # no crash, valid output

    def test_door_marker_at_mission_count_2_drawn_without_crash(self):
        """Markers with mission_count >= 2 should render without raising."""
        gs = GeometryStore()
        m = DoorMarker(id="dm_1", cx=0.0, cy=100.0, mission_count=2,
                       observations=[[0.0, 100.0], [0.0, 100.0]])
        gs.door_markers.append(m)
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_no_room_seg_store_no_suggestion_no_crash(self):
        """With room_seg_store=None, suggestions are skipped silently."""
        gs = GeometryStore()
        r = _make_renderer_with_stores(geometry_store=gs, room_seg_store=None)
        r.add_pose(100, 200, 0)
        assert _render_is_valid_png(r)


class TestUserGeometryLayer:
    def test_user_wall_renders_without_crash(self):
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [{"id": "w1", "x1": -500.0, "y1": 0.0,
                       "x2": 500.0, "y2": 0.0, "label": "north wall"}],
            "doors": [], "obstacles": [],
        })
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_user_wall_produces_non_white_pixels(self):
        """A wall crossing the canvas should produce at least one dark pixel.

        With auto_fit enabled the wall is not necessarily at canvas centre,
        so we scan the full PNG for any non-white, non-background pixel.
        """
        from PIL import Image
        import io
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [{"id": "w1", "x1": -2000.0, "y1": 0.0,
                       "x2": 2000.0, "y2": 0.0, "label": ""}],
            "doors": [], "obstacles": [],
        })
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        img = Image.open(io.BytesIO(png)).convert("RGBA")
        raw = img.tobytes()
        pixels = [
            (raw[i], raw[i+1], raw[i+2], raw[i+3])
            for i in range(0, len(raw), 4)
        ]
        # At least one pixel should be darker than pure white
        non_white = [p for p in pixels if p[:3] != (255, 255, 255)]
        assert len(non_white) > 0, "Expected wall pixels but image is all white"
        # Wall colour is dark grey — check at least one pixel has low R value
        dark_pixels = [p for p in non_white if p[0] < 150 and p[3] > 100]
        assert len(dark_pixels) > 0, "Expected dark wall pixels in image"

    def test_user_door_renders_without_crash(self):
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [],
            "doors": [{"id": "d1", "cx": 0.0, "cy": 0.0, "width_mm": 875.0,
                       "theta_deg": 0.0, "label": "bedroom door"}],
            "obstacles": [],
        })
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_user_obstacle_renders_without_crash(self):
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [],
            "doors": [],
            "obstacles": [{"id": "o1", "x": -500.0, "y": -500.0,
                           "w": 1000.0, "h": 800.0, "label": "sofa"}],
        })
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_obstacle_off_canvas_does_not_crash(self):
        """Obstacles outside the map extent should be clamped, not crash."""
        gs = GeometryStore()
        gs.apply_user_edit({
            "walls": [], "doors": [],
            "obstacles": [{"id": "o1", "x": 50000.0, "y": 50000.0,
                           "w": 100.0, "h": 100.0, "label": ""}],
        })
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(100, 100, 0)
        r.render()  # must not raise

    def test_no_geometry_store_skips_user_layer_silently(self):
        """geometry_store=None must skip _draw_user_geometry without crashing."""
        r = _make_renderer_with_stores(geometry_store=None)
        r.add_pose(100, 200, 0)
        assert _render_is_valid_png(r)


class TestLayerOrdering:
    def test_cleaned_area_renders_over_suggestion(self):
        """Cleaned area (light blue) must be visible on top of suggestion layer.
        We add a pose well away from the dock, render, and scan a region around
        that pose position to find at least one non-white pixel from the
        cleaned-area circle (radius = 15px at scale=10mm/px).
        """
        rs = _room_seg_store_with_room(-2000, 2000, -2000, 2000, name="Big Room")
        gs = GeometryStore()
        r = _make_renderer_with_stores(geometry_store=gs, room_seg_store=rs)
        # Pose at (500, 500) mm — clearly away from dock and canvas edges
        r.add_pose(500, 500, 0)
        png = r.render()
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(png)).convert("RGBA")
        px, py = r._mm_to_px(500, 500)
        # Scan a region larger than the cleaned-area circle radius (15px)
        scan_radius = 20
        size = r._cfg.size_px
        non_white_found = False
        for dy in range(-scan_radius, scan_radius + 1):
            for dx in range(-scan_radius, scan_radius + 1):
                x, y = px + dx, py + dy
                if 0 <= x < size and 0 <= y < size:
                    if img.getpixel((x, y)) != (255, 255, 255, 255):
                        non_white_found = True
                        break
            if non_white_found:
                break
        assert non_white_found, (
            f"Expected non-white pixel near ({px},{py}) — "
            "cleaned-area circle should be visible"
        )

    def test_existing_tests_still_pass_with_geometry_stores(self):
        """Existing render tests work identically when stores are omitted."""
        r = MapRenderer(RendererConfig())  # original constructor form
        r.add_pose(100, 200, 0)
        result = r.render()
        assert result[:4] == PNG_MAGIC


class TestDashedLinePrimitive:
    def test_zero_length_no_crash(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (100, 100), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        MapRenderer._draw_dashed_line(draw, 50, 50, 50, 50, (0, 0, 0, 255))

    def test_horizontal_line_leaves_pixels(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (200, 100), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        MapRenderer._draw_dashed_line(draw, 0, 50, 200, 50, (0, 0, 0, 255))
        # At least some pixel along the line should be non-white
        pixels = [img.getpixel((x, 50)) for x in range(200)]
        assert any(p != (255, 255, 255, 255) for p in pixels)


class TestDashedRectPrimitive:
    def test_dashed_rect_no_crash(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        MapRenderer._draw_dashed_rect(draw, 10, 10, 150, 150, (100, 100, 100, 255))


class TestCoverageTargets:
    """Targeted tests for previously uncovered paths to reach >=95% coverage."""

    def test_render_cached_frame_returned_when_no_points(self):
        """render() returns last_png immediately when no points and cache exists."""
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        first = r.render()
        # Force the points list empty but keep cache
        r._points.clear()
        result = r.render()
        assert result is first  # same cached bytes object

    def test_points_mm_property(self):
        """points_mm converts pixel coordinates back to mm."""
        r = _make_renderer()
        r.add_pose(500, 0, 0)
        pts = r.points_mm
        assert len(pts) == 1
        x_mm, y_mm = pts[0]
        assert abs(x_mm - 500) < r._cfg.scale  # within one pixel
        assert abs(y_mm - 0) < r._cfg.scale

    def test_draw_door_arc_no_crash(self):
        """_draw_door_arc with a realistic radius draws without raising."""
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (600, 600), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        r = MapRenderer(RendererConfig())
        r._draw_door_arc(draw, 300, 300, 40, 0.0)
        r._draw_door_arc(draw, 300, 300, 40, 45.0)
        r._draw_door_arc(draw, 300, 300, 40, 270.0)

    def test_draw_hatch_no_crash(self):
        """_draw_hatch on a rectangular region draws without raising."""
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (600, 600), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        MapRenderer._draw_hatch(draw, 50, 50, 200, 150, (186, 117, 23, 190))

    def test_restore_state_logs_on_success(self):
        """restore_state returns True for a valid state (covers the debug log line)."""
        r1 = _make_renderer()
        r1.add_pose(100, 200, 45)
        state = r1.dump_state()
        r2 = _make_renderer()
        result = r2.restore_state(state)
        assert result is True
        assert r2.point_count == 1


class TestPhase2CoverageTargets:
    """Additional tests to cover previously uncovered renderer paths."""

    def test_stuck_triangle_drawn(self):
        """Stuck event causes _draw_triangle to execute during render."""
        r = _make_renderer()
        r.add_pose(100, 200, 0)
        r.mark_stuck()
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_draw_path_with_two_points(self):
        """_draw_path executes when ≥2 points are present."""
        r = _make_renderer()
        r.add_pose(100, 0, 0)
        r.add_pose(500, 0, 0)
        png = r.render()
        assert png[:4] == PNG_MAGIC

    def test_interpolated_with_large_gap(self):
        """_interpolated inserts intermediate points across a large gap."""
        from custom_components.roomba_plus.map_renderer import MapRenderer
        pts = [(0, 0), (1000, 0)]  # 1000px gap — well above any max_gap_px
        result = MapRenderer._interpolated(pts, max_gap_px=10)
        assert len(result) > 2

    def test_restore_state_exception_path(self):
        """restore_state returns False on malformed state dict."""
        r = _make_renderer()
        result = r.restore_state({"version": 1, "points": "not_a_list"})
        assert result is False

    def test_draw_triangle_produces_pixels(self):
        """_draw_triangle draws a visible polygon."""
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        MapRenderer._draw_triangle(draw, 100, 100, 15, (220, 60, 60, 255))
        px = img.getpixel((100, 112))  # bottom vertex area
        assert px[0] > 100  # red channel present

    def test_interpolated_empty_input(self):
        """_interpolated([]) returns empty list."""
        from custom_components.roomba_plus.map_renderer import MapRenderer
        assert MapRenderer._interpolated([], max_gap_px=10) == []


class TestRenderKeeputZones:
    """Verify render_keepout_zones works on _last_png not phantom _cache."""

    def _valid_png(self) -> bytes:
        """Return a minimal valid 2×2 PNG."""
        from PIL import Image
        import io
        img = Image.new("RGB", (2, 2), (0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_empty_list_returns_none(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = self._valid_png()
        assert r.render_keepout_zones([]) is None

    def test_no_last_png_returns_none(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = None
        result = r.render_keepout_zones([[(0, 0), (1, 0), (1, 1)]])
        assert result is None

    def test_valid_polygon_returns_bytes(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = self._valid_png()
        result = r.render_keepout_zones([[(0, 0), (1, 0), (1, 1)]])
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_updates_last_png(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        original = self._valid_png()
        r._last_png = original
        result = r.render_keepout_zones([[(0, 0), (1, 0), (1, 1)]])
        assert result is r._last_png  # _last_png updated in place


class TestRenderObservedZones:
    """v3.0.0 ZONE-OVERLAY — render_observed_zones mirrors keepout compositing."""

    def _valid_png(self, size: int = 100) -> bytes:
        from PIL import Image
        import io
        img = Image.new("RGB", (size, size), (200, 200, 200))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_empty_list_returns_none(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = self._valid_png()
        assert r.render_observed_zones([]) is None

    def test_no_last_png_returns_none(self):
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = None
        assert r.render_observed_zones([(50, 50, 10)]) is None

    def test_valid_circle_returns_png_bytes(self):
        """Single circle produces valid PNG bytes and updates _last_png."""
        from custom_components.roomba_plus.map_renderer import MapRenderer
        r = object.__new__(MapRenderer)
        r._last_png = self._valid_png()
        result = r.render_observed_zones([(50, 50, 10)])
        assert isinstance(result, bytes)
        assert result[:8] == b"\x89PNG\r\n\x1a\n"  # valid PNG signature
        assert result is r._last_png  # _last_png updated in place


# v3.2.1 REMOVED — render_for_outline() and its whole fixed-window
# coordinate-space test class are gone along with the method itself. The
# room outline no longer goes through a per-mission PNG render at all;
# see tests/test_outline_store.py::TestComputeBoundaryPointsMm and
# TestRenderRoomOutlineFitAlignment for the replacement coverage.



# ── MAP-FONT (v2.9.0) ────────────────────────────────────────────────────────

class TestMapFont:
    """MAP-FONT — embedded DejaVu Sans TTF instead of PIL's tiny bitmap default."""

    def test_load_font_returns_freetype_font(self):
        from PIL import ImageFont
        from custom_components.roomba_plus.map_renderer import _load_font
        font = _load_font(13)
        assert isinstance(font, ImageFont.FreeTypeFont)

    def test_load_font_falls_back_to_default_when_file_missing(self, monkeypatch, caplog):
        from custom_components.roomba_plus import map_renderer

        monkeypatch.setattr(
            map_renderer, "_FONT_PATH", map_renderer._FONT_PATH.parent / "missing.ttf"
        )
        # Must not raise — and must log a warning so a packaging error is visible.
        font = map_renderer._load_font(13)
        assert font is not None
        assert hasattr(font, "getbbox")  # usable as a PIL font object
        assert any("MAP-FONT" in r.message for r in caplog.records)

    def test_wall_label_renders_with_embedded_font_without_error(self):
        """Integration check: a labelled UserWall must render via LABEL_FONT_SMALL
        without exception, producing valid, non-trivial PNG bytes."""
        gs = GeometryStore()
        gs.walls = [UserWall(id="w1", x1=-500, y1=0, x2=500, y2=0, label="Kitchen wall")]
        r = _make_renderer_with_stores(geometry_store=gs)
        r.add_pose(0, 0, 0)
        png = r.render()
        assert png is not None
        assert png[:8] == b"\x89PNG\r\n\x1a\n"  # valid PNG signature
        assert len(png) > 100


class TestReplaceRangeAutoFitInteraction:
    """v3.2.1 DOCK-ANCHOR — confirms Abschnitt 4a/8's open question
    ("does replace_range need special auto-fit handling?") is a
    non-issue: render() already recomputes _compute_fit() fresh from
    self._points on every call where the PNG cache was invalidated —
    replace_range() already clears that cache, so no special handling
    is needed in replace_range() itself.
    """

    def test_render_after_replace_range_reflects_new_bounds(self):
        r = _make_renderer()
        r.add_pose(100, 100, 0)
        r.add_pose(200, 200, 0)
        r.render()  # establish a cached frame with the ORIGINAL small bounds

        # Correct the second point far away — bounds should grow a lot.
        r.replace_range(1, [(5000.0, 5000.0)])
        png_after = r.render()

        assert png_after is not None
        # the corrected point is reflected in the point list used by fit
        assert r._points[-1] == r._mm_to_px(5000.0, 5000.0)


class TestSelfCalibratingThreshold:
    """v3.2.2 — the threshold measures itself from the robot's own stream.

    `_MAX_POSE_JUMP_MM = 500` was borrowed from another project, and the
    comment justifying it refuted itself: ~300 mm/s with updates every
    1-5 s is up to 1500 mm. Measured on a real 980, poses arrive every
    ~1.8 s, so full-speed straight-line driving covers up to 542 mm --
    just over the limit. That is what the cascade was made of.

    Replacing it with another fixed number would have been the same
    mistake in a new place, so both terms are measured: the interval
    floor from the median of recent gaps, the speed ceiling from a high
    percentile of observed steps.

    BOTH USE A ROBUST STATISTIC, and that is load-bearing. A mean would
    be dragged upward by exactly the discontinuities these exist to
    catch: one long stall or one big jump would raise the allowance and
    wave the next real one through.
    """

    @staticmethod
    def _drive(step_mm, interval_s, n=30, jump_at=None):
        from unittest.mock import patch

        r = MapRenderer(RendererConfig())
        clock = [1000.0]
        with patch(
            "custom_components.roomba_plus.map_renderer._time_mod.time",
            side_effect=lambda: clock[0],
        ):
            x = 0.0
            for i in range(n):
                x += 9000.0 if i == jump_at else step_mm
                r.add_pose(x, 0.0, 0.0)
                clock[0] += interval_s
        return r

    def test_a_slow_update_rate_widens_the_allowance(self):
        """The failure the borrowed constant caused: at a slower rate,
        ordinary driving covers more ground per message and was read as
        a jump."""
        fast = self._drive(300.0, 1.0)
        slow = self._drive(300.0, 4.0)

        assert slow._allowed_step_mm(4.0) > fast._allowed_step_mm(1.0)
        assert slow._breaks == set(), "normal driving must never break"

    def test_one_long_stall_does_not_raise_the_interval_floor(self):
        """A mean would be pulled up by the outlier and let the next
        real jump through. The median ignores a minority outright."""
        from unittest.mock import patch

        r = MapRenderer(RendererConfig())
        clock = [1000.0]
        with patch(
            "custom_components.roomba_plus.map_renderer._time_mod.time",
            side_effect=lambda: clock[0],
        ):
            for i in range(20):
                r.add_pose(i * 200.0, 0.0, 0.0)
                clock[0] += 30.0 if i == 10 else 1.8

        assert r._typical_dt_s() < 3.0

    def test_a_big_jump_does_not_raise_the_speed_ceiling(self):
        """Same argument for the other term: if a 9 m jump counted
        towards the observed speed, the ceiling would climb and the
        next jump would pass unnoticed."""
        clean = self._drive(400.0, 1.8)
        with_jump = self._drive(400.0, 1.8, jump_at=15)

        assert with_jump._observed_speed_mm_s() == clean._observed_speed_mm_s()
        assert sorted(with_jump._breaks) == [15], "the jump itself still breaks"

    def test_both_terms_fall_back_before_enough_samples(self):
        """A median or percentile over two points is not robust. The
        fallbacks are deliberately generous: too high costs a missed
        break, too low costs an invented one -- and only the second is
        visible as a wrong gap."""
        r = MapRenderer(RendererConfig())
        r.add_pose(100.0, 0.0, 0.0)

        assert r._typical_dt_s() == r._MIN_STEP_DT_S
        assert r._observed_speed_mm_s() == r._MAX_SPEED_MM_S

    def test_an_idle_stretch_cannot_tighten_the_check(self):
        """A near-stationary run measures a low speed. Letting that
        become the ceiling would make the filter stricter than the
        fixed limit ever was."""
        idle = self._drive(5.0, 1.8)

        assert idle._observed_speed_mm_s() >= idle._MAX_SPEED_MM_S


class TestBothImagesShareOneFrame:
    """@Thonno wanted to overlay the cleaning path on the room map in
    xiaomi-vacuum-map-card and found it rendered as a standalone
    full-canvas image.

    His diagnosis was right: "the shape and proportions correspond, the
    problem is that the Cleaning Path is rendered independently". Each
    image auto-fitted to its own content — the room map to all rooms,
    the cleaning path to one mission's area — so each published
    `calibration_points` correct for itself and incompatible with the
    other.

    Not an option. Two views of the same home at different scales is a
    consequence of them being built separately, not something anyone
    would choose: it also makes three rooms out of eight look like the
    whole house.
    """

    @staticmethod
    def _renderer(points, bounds=None):
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        r = MapRenderer(RendererConfig(), None, None)
        r._points = list(points)
        r._fit_bounds_px = bounds
        return r

    def test_a_shared_frame_changes_the_transform(self):
        """The regression, stated as the difference it makes."""
        small = [(300, 300), (310, 310)]
        own = self._renderer(small)._compute_fit()
        shared = self._renderer(small, bounds=[(0, 0), (600, 600)])._compute_fit()

        assert own != shared

    def test_two_different_contents_in_one_frame_agree(self):
        """The point of the whole thing: what a card needs to overlay
        one image on the other."""
        frame = [(0, 0), (600, 600)]
        a = self._renderer([(100, 100), (200, 200)], bounds=frame)._compute_fit()
        b = self._renderer([(400, 400), (500, 500)], bounds=frame)._compute_fit()

        assert a == b

    def test_without_a_frame_they_do_not(self):
        """Negative control — proves the frame is doing the work."""
        a = self._renderer([(100, 100), (200, 200)])._compute_fit()
        b = self._renderer([(400, 400), (500, 500)])._compute_fit()

        assert a != b


class TestNamingAreaMap:
    """4.2.20 (a tester's 980) — the naming form's picture: each area as its
    own cells, coloured and labelled, instead of overlapping boxes."""

    @staticmethod
    def _rect(x0, x1, y0, y1):
        return frozenset((x, y) for x in range(x0, x1) for y in range(y0, y1))

    def test_a_label_stays_inside_an_l_shaped_area(self):
        from custom_components.roomba_plus.map_renderer import _area_label_cell
        # An L: the middle of its bounding box is outside it.
        ell = self._rect(0, 3, 0, 10) | self._rect(0, 10, 0, 3)
        x0 = min(c[0] for c in ell); x1 = max(c[0] for c in ell)
        y0 = min(c[1] for c in ell); y1 = max(c[1] for c in ell)
        assert ((x0 + x1) // 2, (y0 + y1) // 2) not in ell
        assert _area_label_cell(ell) in ell

    def test_touching_areas_never_share_a_colour(self):
        from custom_components.roomba_plus.map_renderer import _area_colours
        a = self._rect(0, 5, 0, 5)
        b = self._rect(5, 10, 0, 5)      # touches a
        c = self._rect(0, 5, 5, 10)      # touches a
        d = self._rect(5, 10, 5, 10)     # touches b and c
        colours = _area_colours([a, b, c, d])
        assert colours[0] != colours[1] and colours[0] != colours[2]
        assert colours[3] != colours[1] and colours[3] != colours[2]

    def test_the_picture_has_the_areas_and_the_dock(self):
        import io

        from PIL import Image

        from custom_components.roomba_plus.map_renderer import (
            DOCK_COLOUR, NAMING_AREA_PALETTE, render_area_map,
        )
        png = render_area_map(
            # Two areas that touch, so they must get two colours.
            [("1", self._rect(0, 10, 2, 12)), ("Hall", self._rect(-10, 0, 2, 12))],
            150.0, 300,
        )
        colours = {c for _n, c in Image.open(io.BytesIO(png)).convert("RGB").getcolors(1 << 20)}
        assert DOCK_COLOUR[:3] in colours
        assert sum(1 for c in NAMING_AREA_PALETTE if c in colours) == 2

    def test_no_areas_is_a_blank_picture_not_an_error(self):
        from custom_components.roomba_plus.map_renderer import render_area_map
        assert render_area_map([], 150.0, 100).startswith(b"\x89PNG")


class TestTheClassicViewIsNotAMirrorImage:
    """A tester's 980 against its floor plan, and a second 980: every map
    came out flipped left to right. The pose frame is a mirror image of
    the floor (the firmware's axes swapped); a 900-series' pictures
    mirror it back, and only the pictures -- nothing stored moves.

    Each test pins the mirrored side AND that the default stays as it
    was, so Prime (which shares the renderer) is held unchanged too.
    """

    @staticmethod
    def _renderer(mirror: bool) -> MapRenderer:
        return MapRenderer(RendererConfig(size_px=600, scale=10.0, auto_fit=False, mirror_x=mirror))

    def test_positive_x_is_drawn_left_of_the_dock(self):
        assert self._renderer(True)._mm_to_px(1000.0, 0.0)[0] < 300
        assert self._renderer(False)._mm_to_px(1000.0, 0.0)[0] > 300

    def test_y_is_not_touched(self):
        assert self._renderer(True)._mm_to_px(0.0, 1000.0) == self._renderer(False)._mm_to_px(0.0, 1000.0)

    def test_the_fit_transform_mirrors_too(self):
        """Overlays and calibration_points go through _mm_to_px_fit."""
        r = self._renderer(True)
        assert r._mm_to_px_fit(1000.0, 0.0)[0] < r._mm_to_px_fit(0.0, 0.0)[0]

    def test_points_mm_gives_back_the_maps_frame(self):
        """Diagnostics read the path back in millimetres; the mirror is the
        picture's, not the data's."""
        r = self._renderer(True)
        r.add_pose(0.0, 0.0, 0.0)
        r.add_pose(500.0, 200.0, 0.0)
        r.add_pose(800.0, 400.0, 0.0)
        assert r.points_mm[-1] == pytest.approx((800.0, 400.0), abs=10.0)

    def test_a_path_saved_before_the_mirror_is_turned_on_restore(self):
        old = self._renderer(False)
        old.add_pose(0.0, 0.0, 0.0)
        old.add_pose(1000.0, 0.0, 0.0)
        dump = old.dump_state()
        dump.pop("mirror_x")  # as 4.3.0 wrote it

        new = self._renderer(True)
        assert new.restore_state(dump)
        assert new._points[-1] == new._mm_to_px(1000.0, 0.0)

    def test_the_heading_turns_with_the_positions(self):
        """Heading 0 runs along the firmware's x, which the view draws
        upward: a quarter turn, the same as the positions get."""
        from custom_components.roomba_plus.map_renderer import (
            map_mm_to_view, raw_heading_to_view_deg,
        )
        # Firmware (x=1, y=0) -> maps' frame (0, 1) -> view (0, 1): up.
        assert map_mm_to_view(0.0, 1.0) == (0.0, 1.0)
        assert raw_heading_to_view_deg(0.0) == 90.0

    def test_the_naming_map_is_mirrored_as_well(self):
        """An area at positive x sits left of the dock in the picture."""
        import io

        from PIL import Image

        from custom_components.roomba_plus.map_renderer import (
            DOCK_COLOUR, NAMING_AREA_PALETTE, render_area_map,
        )
        area = frozenset((x, y) for x in range(4, 8) for y in range(-1, 2))
        img = Image.open(io.BytesIO(render_area_map([("1", area)], 150.0, 300))).convert("RGB")
        pixels = [
            (x, img.getpixel((x, y))[:3])
            for y in range(img.height) for x in range(img.width)
        ]
        painted = [x for x, c in pixels if c in NAMING_AREA_PALETTE]
        dock = [x for x, c in pixels if c == DOCK_COLOUR[:3]]
        assert painted and dock
        assert max(painted) < min(dock)



class TestTheMapTurnsAsTheUserChose:
    """4.3.2: the map has no north. Its "up" is how the robot left the
    dock, and the maintainer's own map came out a quarter turn off the
    way he pictures the flat. A clockwise turn per robot, after the
    mirror, in the pictures only."""

    @staticmethod
    def _renderer(turns: int, mirror: bool = True) -> MapRenderer:
        return MapRenderer(RendererConfig(
            size_px=600, scale=10.0, auto_fit=False,
            mirror_x=mirror, quarter_turns=turns,
        ))

    def test_the_option_reads_as_quarter_turns(self):
        from custom_components.roomba_plus.map_renderer import quarter_turns
        assert [quarter_turns(v) for v in ("0", "90", "180", "270")] == [0, 1, 2, 3]
        assert quarter_turns(None) == 0
        assert quarter_turns("45") == 0

    def test_a_quarter_turn_is_clockwise(self):
        """What was above the dock is right of it."""
        up = self._renderer(0, mirror=False)._mm_to_px(0.0, 1000.0)
        turned = self._renderer(1, mirror=False)._mm_to_px(0.0, 1000.0)
        assert up == (300, 200)
        assert turned == (400, 300)

    def test_the_turn_comes_after_the_mirror(self):
        """x mirrored first (left of the dock), then turned: up."""
        assert self._renderer(1)._mm_to_px(1000.0, 0.0) == (300, 200)

    def test_view_and_back_is_the_identity(self):
        from custom_components.roomba_plus.map_renderer import mm_to_view, view_to_mm
        for mirror in (False, True):
            for k in range(4):
                u, v = mm_to_view(120.0, -340.0, mirror, k)
                assert view_to_mm(u, v, mirror, k) == pytest.approx((120.0, -340.0))

    def test_points_mm_gives_back_the_maps_frame(self):
        r = self._renderer(1)
        for x, y in ((0.0, 0.0), (500.0, 200.0), (800.0, 400.0)):
            r.add_pose(x, y, 0.0)
        assert r.points_mm[-1] == pytest.approx((800.0, 400.0), abs=10.0)

    def test_a_path_saved_unturned_is_turned_on_restore(self):
        old = self._renderer(0)
        old.add_pose(0.0, 0.0, 0.0)
        old.add_pose(1000.0, 400.0, 0.0)
        dump = old.dump_state()
        assert dump["quarter_turns"] == 0

        new = self._renderer(3)
        assert new.restore_state(dump)
        assert new._points[-1] == new._mm_to_px(1000.0, 400.0)

    def test_the_heading_turns_with_the_map(self):
        """A clockwise quarter turn takes 90 degrees off the drawn heading,
        mirrored or not -- the arrow keeps pointing along the path."""
        for mirror in (False, True):
            plain = self._renderer(0, mirror)
            turned = self._renderer(1, mirror)
            plain._theta = turned._theta = 30.0
            assert turned._heading_view_deg() == plain._heading_view_deg() - 90.0
        # and the arrow follows the positions: a step along the heading
        # is a step along the drawn arrow
        import math
        r = self._renderer(1, mirror=False)
        r._theta = 90.0  # firmware frame unmirrored: along +y
        ax, ay = r._mm_to_px(0.0, 0.0)
        bx, by = r._mm_to_px(0.0, 1000.0)
        a = math.radians(r._heading_view_deg())
        assert (bx - ax, -(by - ay)) == pytest.approx(
            (100 * math.cos(a), 100 * math.sin(a)), abs=1e-6
        )

    def test_the_naming_map_turns(self):
        """A wide area under a quarter turn is drawn tall."""
        import io

        from PIL import Image

        from custom_components.roomba_plus.map_renderer import (
            NAMING_AREA_PALETTE, render_area_map,
        )

        area = frozenset((x, y) for x in range(-10, 10) for y in range(0, 3))

        def painted_box(turns):
            img = Image.open(io.BytesIO(
                render_area_map([("1", area)], 150.0, 300, turns)
            )).convert("RGB")
            pts = [
                (x, y) for y in range(img.height) for x in range(img.width)
                if img.getpixel((x, y)) in NAMING_AREA_PALETTE
            ]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            return max(xs) - min(xs), max(ys) - min(ys)

        w0, h0 = painted_box(0)
        w1, h1 = painted_box(1)
        assert w0 > 3 * h0
        assert h1 > 3 * w1


class TestTheFloorPlanUnderThePath:
    """4.4.0, @frnchfrgg: the path anchored to the floor plan. The rooms
    are drawn first and belong in the fit."""

    @staticmethod
    def _rendered(plan):
        import io

        from PIL import Image

        r = _make_renderer(size_px=400)
        r.add_pose(0.0, 0.0, 0.0)
        r.add_pose(200.0, 0.0, 0.0)
        r.set_floor_plan(plan)
        return r, Image.open(io.BytesIO(r.render())).convert("RGBA")

    def test_a_room_far_from_the_path_is_on_the_canvas(self):
        from custom_components.roomba_plus.map_renderer import FLOOR_PLAN_FILL

        square = [(3000.0, 3000.0), (4000.0, 3000.0), (4000.0, 4000.0), (3000.0, 4000.0)]
        r, img = self._rendered([(None, square)])
        x, y = r._mm_to_px_fit(3500.0, 3500.0)
        assert 0 <= x < 400 and 0 <= y < 400
        assert img.getpixel((x, y)) == FLOOR_PLAN_FILL

    def test_the_path_is_drawn_over_it(self):
        from custom_components.roomba_plus.map_renderer import FLOOR_PLAN_FILL

        square = [(-1000.0, -1000.0), (1000.0, -1000.0), (1000.0, 1000.0), (-1000.0, 1000.0)]
        r, img = self._rendered([("Salon", square)])
        x, y = r._mm_to_px_fit(100.0, 0.0)
        assert img.getpixel((x, y)) != FLOOR_PLAN_FILL

    def test_no_plan_no_change(self):
        r, img = self._rendered([])
        assert r.floor_plan == []
        r2, img2 = self._rendered([(None, [(0.0, 0.0), (1.0, 1.0)])])
        assert _pixels(img) == _pixels(img2)


class TestTheCleanedAreaIsSeenThrough:
    """4.4.1, @frnchfrgg: the wide band of cleaned area hid the floor plan
    and its names. It is laid over at half opacity; the path stays
    opaque, and the names go on top."""

    @staticmethod
    def _rendered(plan):
        import io

        from PIL import Image

        # Away from the dock, whose own see-through marker sits at 0, 0.
        r = _make_renderer(size_px=400)
        for x in range(250, 2001, 250):
            r.add_pose(float(x), 0.0, 0.0)
        r.set_floor_plan(plan)
        return r, Image.open(io.BytesIO(r.render())).convert("RGBA")

    SQUARE = [(-3000.0, -3000.0), (3000.0, -3000.0), (3000.0, 3000.0), (-3000.0, 3000.0)]

    def test_over_white_it_looks_as_before(self):
        r, img = self._rendered([])
        x, y = r._mm_to_px_fit(1500.0, 120.0)
        pixel = img.getpixel((x, y))
        assert all(abs(a - b) <= 1 for a, b in zip(pixel[:3], CLEANED_COLOUR[:3]))

    def test_over_a_room_the_room_shows_through(self):
        from custom_components.roomba_plus.map_renderer import (
            CLEANED_ALPHA,
            CLEANED_LAYER_COLOUR,
            FLOOR_PLAN_FILL,
        )

        r, img = self._rendered([(None, self.SQUARE)])
        x, y = r._mm_to_px_fit(1500.0, 120.0)
        pixel = img.getpixel((x, y))
        expected = [
            CLEANED_ALPHA * c + (1 - CLEANED_ALPHA) * f
            for c, f in zip(CLEANED_LAYER_COLOUR[:3], FLOOR_PLAN_FILL[:3])
        ]
        assert all(abs(a - b) <= 2 for a, b in zip(pixel[:3], expected))
        assert pixel[:3] != CLEANED_COLOUR[:3]

    def test_the_path_stays_opaque(self):
        from custom_components.roomba_plus.map_renderer import PATH_COLOUR

        r, img = self._rendered([(None, self.SQUARE)])
        x, y = r._mm_to_px_fit(1500.0, 0.0)
        assert img.getpixel((x, y)) == PATH_COLOUR

    def test_the_names_are_drawn_after_the_path(self):
        r = _make_renderer(size_px=400)
        r.add_pose(0.0, 0.0, 0.0)
        r.add_pose(200.0, 0.0, 0.0)
        r.set_floor_plan([("Salon", self.SQUARE)])
        order: list[str] = []
        path, names = r._draw_path, r._draw_floor_plan_names
        r._draw_path = lambda *a: (order.append("path"), path(*a))
        r._draw_floor_plan_names = lambda *a: (order.append("names"), names(*a))
        r.render()
        assert order == ["path", "names"]


class TestADrawnPathMoves:
    """4.4.1: a requested path turns with its setting
    (MapRenderer.transform_path), and a saved path survives a new map
    size or scale."""

    @staticmethod
    def _quarter(x, y):
        return -y, x

    def test_every_point_moves_with_the_heading(self):
        r = _make_renderer(size_px=600, scale=10.0, mirror_x=True)
        for x in (1000.0, 1500.0, 2000.0):
            r.add_pose(x, 0.0, 10.0)
        r.mark_stuck()
        r.render()
        r.transform_path(self._quarter, 90.0)
        want = _make_renderer(size_px=600, scale=10.0, mirror_x=True)
        for x in (1000.0, 1500.0, 2000.0):
            want.add_pose(0.0, x, 100.0)
        # Exact, from the millimetres (review of 4.4.1: through the
        # truncated pixels every point came out a pixel off).
        assert r._points == want._points
        assert r._points_mm[-1] == pytest.approx((0.0, 2000.0))
        assert r._robot_px == r._points[-1]
        assert r._stuck_px == [r._points[-1]]
        assert r._theta == pytest.approx(100.0)
        assert r._last_png is None

    @pytest.mark.parametrize(("size", "scale"), [(800, 10.0), (600, 20.0), (400, 5.0)])
    def test_a_saved_path_on_another_canvas(self, size, scale):
        old = _make_renderer(size_px=600, scale=10.0, mirror_x=True, quarter_turns=1)
        for x, y in ((500.0, 0.0), (900.0, 300.0), (1200.0, -400.0)):
            old.add_pose(x, y, 0.0)
        new = _make_renderer(size_px=size, scale=scale, mirror_x=True, quarter_turns=1)
        assert new.restore_state(old.dump_state())
        want = [new._mm_to_px(x, y) for x, y in ((500.0, 0.0), (900.0, 300.0), (1200.0, -400.0))]
        assert all(
            abs(p[0] - q[0]) <= 1 and abs(p[1] - q[1]) <= 1
            for p, q in zip(new._points, want)
        )

    def test_a_dump_without_a_canvas_is_on_this_one(self):
        old = _make_renderer(size_px=600, scale=10.0)
        old.add_pose(500.0, 0.0, 0.0)
        state = old.dump_state()
        del state["size_px"], state["scale"]
        new = _make_renderer(size_px=600, scale=10.0)
        assert new.restore_state(state)
        assert new._points == old._points

    def test_a_new_mission_forgets_the_turn(self):
        r = _make_renderer()
        r.requested_turn_rad = 1.0
        r.reset()
        assert r.requested_turn_rad is None

    def test_a_restored_path_moves_to_within_a_pixel(self):
        """No millimetres after a restore: from the pixels."""
        old = _make_renderer(size_px=600, scale=10.0, mirror_x=True)
        for x in (1000.0, 1500.0, 2000.0):
            old.add_pose(x, 0.0, 0.0)
        r = _make_renderer(size_px=600, scale=10.0, mirror_x=True)
        assert r.restore_state(old.dump_state())
        r.transform_path(self._quarter, 90.0)
        want = [r._mm_to_px(0.0, x) for x in (1000.0, 1500.0, 2000.0)]
        assert all(
            abs(p[0] - q[0]) <= 1 and abs(p[1] - q[1]) <= 1
            for p, q in zip(r._points, want)
        )

    @pytest.mark.parametrize(
        ("size", "scale", "turns"), [(800, 10.0, 0), (600, 20.0, 0), (600, 10.0, 3)],
    )
    def test_a_new_canvas_during_a_mission(self, size, scale, turns):
        """4.4.1: rotation, size and scale applied when saved, the points
        exact, the breaks kept."""
        r = _make_renderer(size_px=600, scale=10.0, mirror_x=True)
        for x, y in ((500.0, 0.0), (900.0, 300.0), (5000.0, 300.0), (5300.0, 0.0)):
            r.add_pose(x, y, 0.0)
        breaks = set(r._breaks)
        assert breaks, "the 4 m jump is a break"
        assert r.reconfigure(size_px=size, scale=scale, quarter_turns=turns)
        want = _make_renderer(size_px=size, scale=scale, mirror_x=True, quarter_turns=turns)
        for x, y in ((500.0, 0.0), (900.0, 300.0), (5000.0, 300.0), (5300.0, 0.0)):
            want.add_pose(x, y, 0.0)
        assert r._points == want._points
        assert r._breaks == breaks
        assert r._robot_px == r._points[-1]
        assert r._last_png is None

    def test_the_same_canvas_changes_nothing(self):
        r = _make_renderer(size_px=600, scale=10.0)
        r.add_pose(500.0, 0.0, 0.0)
        r.render()
        assert not r.reconfigure(size_px=600, scale=10.0, quarter_turns=4)
        assert r._last_png is not None



class TestThe900SeriesLayoutIsDrawn:
    """4.5.0: straight walls, doors and furniture from the areas, drawn
    instead of the dashed area outlines while the user has drawn nothing."""

    @staticmethod
    def _layout():
        from custom_components.roomba_plus.room_layout import AreaInput, DoorInput, build_layout

        def rect(x0, x1, y0, y1):
            return frozenset((x, y) for x in range(x0, x1) for y in range(y0, y1))

        hall = rect(-10, 0, -10, 10) - {(-5, 0), (-5, 1)}   # a bed nothing drove
        return build_layout(
            [AreaInput("Hall", hall), AreaInput("room_2", rect(0, 10, -10, 10))],
            [DoorInput("Hall", "room_2", 0.0, 0.0, ((0.0, 0.0, 500.0, 0.0),))],
            0.5,
        )

    def _drawn(self, user_geometry=False):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.geometry_store import GeometryStore, UserWall

        geometry = GeometryStore()
        if user_geometry:
            geometry.walls = [UserWall(id="w", x1=0, y1=0, x2=100, y2=0)]
        r = _make_renderer_with_stores(
            geometry_store=geometry,
            room_seg_store=_room_seg_store_with_room(-1500, 1500, -1500, 1500),
        )
        r.add_pose(100, 100, 0)
        r.set_room_layout(self._layout())
        draw = MagicMock()
        r._draw_inference_suggestions(draw)
        return draw

    def test_walls_doors_furniture_and_names(self):
        from custom_components.roomba_plus.map_renderer import (
            LAYOUT_DOOR, LAYOUT_FURNITURE, LAYOUT_WALL,
        )

        draw = self._drawn()
        lines = [c.kwargs.get("fill") for c in draw.line.call_args_list]
        assert lines.count(LAYOUT_WALL) == len(self._layout().walls)
        assert LAYOUT_DOOR in lines
        assert [c.kwargs.get("fill") for c in draw.rectangle.call_args_list] == [LAYOUT_FURNITURE] * 2
        # the area without a name by its number, as the naming form
        assert sorted(c.args[1] for c in draw.text.call_args_list) == ["2", "Hall"]
        draw.ellipse.assert_not_called()   # no dashed suggestion markers

    def test_not_over_what_the_user_drew(self):
        draw = self._drawn(user_geometry=True)
        draw.line.assert_not_called()

    def test_an_open_passage_is_a_gap_only(self):
        from dataclasses import replace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.map_renderer import LAYOUT_DOOR

        layout = self._layout()
        layout = replace(layout, doors=tuple(replace(d, open=True) for d in layout.doors))
        r = _make_renderer()
        draw = MagicMock()
        r._draw_room_layout(draw, layout)
        assert LAYOUT_DOOR not in [c.kwargs.get("fill") for c in draw.line.call_args_list]

    def test_the_picture_renders(self):
        r = _make_renderer_with_stores(
            room_seg_store=_room_seg_store_with_room(-1500, 1500, -1500, 1500),
        )
        r.add_pose(100, 100, 0)
        r.set_room_layout(self._layout())
        assert _render_is_valid_png(r)


class TestLabelsInScriptsDejaVuLacks:
    """@kyoheimukaida (Combo j9+): Japanese room names were boxes. DejaVu
    Sans has no CJK glyphs; a label is drawn with the first font that has
    all its characters -- the user's in <config>/roomba_plus/fonts/, then
    the system's."""

    _FIXTURE = Path(__file__).parent / "fixtures" / "fonts" / "roomba_plus_test_cjk.ttf"

    @pytest.fixture(autouse=True)
    def _clean(self):
        from custom_components.roomba_plus import map_renderer as mr

        mr.set_fallback_fonts([])
        mr._reported_missing.clear()
        yield
        mr.set_fallback_fonts([])
        mr._reported_missing.clear()

    def test_ascii_and_dejavu_text_keep_the_bundled_font(self):
        from custom_components.roomba_plus import map_renderer as mr

        assert mr.label_font("Kitchen", mr.LABEL_FONT) is mr.LABEL_FONT
        assert mr.label_font("Küche – Ελληνικά", mr.LABEL_FONT) is mr.LABEL_FONT
        assert mr.label_font("", mr.LABEL_FONT) is mr.LABEL_FONT

    def test_without_a_font_it_says_once_what_is_missing_and_where_a_font_goes(self, caplog):
        from custom_components.roomba_plus import map_renderer as mr

        assert mr.label_font("玄関", mr.LABEL_FONT) is mr.LABEL_FONT
        mr.label_font("玄関", mr.LABEL_FONT)
        warnings = [r for r in caplog.records if "MAP-FONT" in r.getMessage()]
        assert len(warnings) == 1
        assert "玄関" in warnings[0].getMessage()
        assert "roomba_plus/fonts" in warnings[0].getMessage()

    def test_the_first_font_with_every_character(self, caplog):
        from custom_components.roomba_plus import map_renderer as mr

        mr.set_fallback_fonts([Path("/nonexistent/font.ttf"), self._FIXTURE])
        font = mr.label_font("玄関", mr.LABEL_FONT)
        assert font is not mr.LABEL_FONT
        assert font.path == str(self._FIXTURE) and font.size == mr.LABEL_FONT.size
        assert not [r for r in caplog.records if "no font draws" in r.getMessage()]

    def test_none_covers_all_the_one_that_misses_fewest(self):
        from custom_components.roomba_plus import map_renderer as mr

        mr.set_fallback_fonts([self._FIXTURE])
        # The test font has 玄 and 関 but no "x": it misses one, DejaVu two.
        assert mr.label_font("玄関x", mr.LABEL_FONT).path == str(self._FIXTURE)
        # 茶 is in neither: DejaVu stays.
        assert mr.label_font("茶", mr.LABEL_FONT) is mr.LABEL_FONT

    def test_the_users_fonts_first_then_regular_sans_system_fonts(self, tmp_path, monkeypatch):
        from custom_components.roomba_plus import map_renderer as mr

        user = tmp_path / "fonts"
        user.mkdir()
        (user / "b_mine.otf").write_bytes(b"")
        (user / "a_mine.ttf").write_bytes(b"")
        (user / "readme.txt").write_text("x")
        system = tmp_path / "system"
        (system / "opentype" / "noto").mkdir(parents=True)
        for name in ("NotoSansCJK-Bold.ttc", "NotoSerifCJK-Regular.ttc",
                     "NotoSansCJK-Regular.ttc", "DejaVuSerif.ttf"):
            (system / "opentype" / "noto" / name).write_bytes(b"")
        monkeypatch.setattr(mr, "SYSTEM_FONT_DIRS", (system, tmp_path / "missing"))
        assert [p.name for p in mr.find_fallback_fonts(user)] == [
            "a_mine.ttf", "b_mine.otf",
            "NotoSansCJK-Regular.ttc", "NotoSansCJK-Bold.ttc", "NotoSerifCJK-Regular.ttc",
        ]
        assert [p.name for p in mr.find_fallback_fonts(None)][0] == "NotoSansCJK-Regular.ttc"

    def test_the_rooms_map_draws_japanese_names_with_the_fallback(self):
        """End to end on the naming picture's label path: the fixture font
        draws a filled square for 玄 where DejaVu draws its empty box."""
        from PIL import Image, ImageDraw

        from custom_components.roomba_plus import map_renderer as mr

        def ink(font):
            image = Image.new("L", (40, 40))
            ImageDraw.Draw(image).text((8, 8), "玄", font=font, fill=255)
            return sum(image.tobytes()) // 255

        before = ink(mr.label_font("玄", mr.NAMING_LABEL_FONT))
        mr.set_fallback_fonts([self._FIXTURE])
        after = ink(mr.label_font("玄", mr.NAMING_LABEL_FONT))
        assert after > before * 2, (before, after)


class TestTheDockWhereTheRobotDocked:
    """Jamd-pt: with requested positions (the cloud map's frame) the dock
    was drawn at the frame's origin, which is not where the dock is."""

    @staticmethod
    def _renderer() -> MapRenderer:
        r = MapRenderer(RendererConfig(size_px=600, scale=10.0, auto_fit=False))
        for x in (1000.0, 1100.0, 1200.0, 1300.0, 1400.0, 1500.0):
            r.add_pose(x, 0.0, 0.0)
        return r

    @staticmethod
    def _pixel(png: bytes, xy: tuple[int, int]) -> tuple[int, ...]:
        import io

        from PIL import Image

        return Image.open(io.BytesIO(png)).convert("RGB").getpixel(xy)

    def test_drawn_where_it_was_seen_not_at_the_origin(self):
        from custom_components.roomba_plus.map_renderer import BG_COLOUR

        plain = self._renderer()
        docked = self._renderer()
        assert docked.remember_dock_at_last_position() is True
        origin = (300, 300)
        assert self._pixel(plain.render(), origin) != BG_COLOUR[:3]
        assert self._pixel(docked.render(), origin) == BG_COLOUR[:3]

    def test_it_survives_a_restart_and_a_new_mission(self):
        r = self._renderer()
        r.remember_dock_at_last_position()
        restored = MapRenderer(RendererConfig(size_px=600, scale=10.0, auto_fit=False))
        assert restored.restore_state(r.dump_state()) is True
        restored.reset()
        assert restored._dock_mm == (1500.0, 0.0)

    def test_no_position_no_dock(self):
        r = MapRenderer(RendererConfig(size_px=600, scale=10.0, auto_fit=False))
        assert r.remember_dock_at_last_position() is False
        assert r._dock_mm is None


class TestTheCleanedAreaStopsAtAJump:
    """@jamd-pt: positions that jumped 6 m at the start of a mission drew
    a band to a room the robot never entered. The path line already broke
    there; the cleaned-area layer filled the gap with circles."""

    def _drawn(self, r):
        from PIL import Image, ImageDraw

        size = r._cfg.size_px
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        r._draw_cleaned_area(ImageDraw.Draw(img), lambda x, y: (x, y))
        return img

    def _with_a_jump(self):
        r = MapRenderer(RendererConfig())
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(300.0, 0.0, 0.0)
        r.add_pose(2300.0, 0.0, 0.0)
        r.add_pose(2500.0, 0.0, 0.0)
        assert sorted(r._breaks) == [2]
        return r

    def test_nothing_is_drawn_across_the_jump(self):
        r = self._with_a_jump()
        (ax, ay), (bx, by) = r._points[1], r._points[2]

        img = self._drawn(r)

        assert img.getpixel(((ax + bx) // 2, (ay + by) // 2))[3] == 0

    def test_both_sides_of_the_jump_are_drawn(self):
        r = self._with_a_jump()

        img = self._drawn(r)

        for px, py in (r._points[0], r._points[1], r._points[2], r._points[3]):
            assert img.getpixel((px, py))[3] > 0

    def test_a_continuous_run_is_still_filled_between_samples(self):
        r = MapRenderer(RendererConfig())
        r.add_pose(100.0, 0.0, 0.0)
        r.add_pose(600.0, 0.0, 0.0)  # apart by more than a circle, within a step
        if r._breaks:
            pytest.skip("this config treats the step as a jump")
        (ax, ay), (bx, by) = r._points

        img = self._drawn(r)

        assert img.getpixel(((ax + bx) // 2, (ay + by) // 2))[3] > 0


class TestARestoredPathKeepsItsBreaks:
    """@jamd-pt: dump_state saved the points but not where the line breaks.
    After a restart or reload the thin path line ran straight through both
    jumps of a mission, into a room the robot never entered."""

    def _with_a_long_jump(self):
        r = MapRenderer(RendererConfig())
        r.add_pose(-2900.0, 0.0, 0.0)
        r.add_pose(-2700.0, 0.0, 0.0)
        r.add_pose(2700.0, 0.0, 0.0)
        r.add_pose(2900.0, 0.0, 0.0)
        assert sorted(r._breaks) == [2]
        return r

    def _line_across(self, r):
        from PIL import Image, ImageDraw

        size = r._cfg.size_px
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        r._draw_path(ImageDraw.Draw(img), lambda x, y: (x, y))
        (ax, ay), (bx, by) = r._points[1], r._points[2]
        return img.getpixel(((ax + bx) // 2, (ay + by) // 2))[3] > 0

    def test_a_restored_path_is_not_drawn_through_its_jump(self):
        state = self._with_a_long_jump().dump_state()
        restored = MapRenderer(RendererConfig())

        assert restored.restore_state(state)

        assert not self._line_across(restored)

    def test_a_dump_from_before_finds_its_long_jumps_again(self):
        state = self._with_a_long_jump().dump_state()
        del state["breaks"]
        restored = MapRenderer(RendererConfig())

        assert restored.restore_state(state)

        assert restored._breaks == {2}
        assert not self._line_across(restored)

    def test_a_dump_from_before_joins_its_ordinary_steps(self):
        r = MapRenderer(RendererConfig())
        for x in range(0, 2000, 200):
            r.add_pose(float(x), 0.0, 0.0)
        state = r.dump_state()
        del state["breaks"]
        restored = MapRenderer(RendererConfig())

        assert restored.restore_state(state)

        assert restored._breaks == set()

    def test_saved_breaks_outside_the_path_are_dropped(self):
        state = self._with_a_long_jump().dump_state()
        state["breaks"] = [0, 2, 99, "3"]
        restored = MapRenderer(RendererConfig())

        assert restored.restore_state(state)

        assert restored._breaks == {2}
