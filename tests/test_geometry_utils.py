"""Tests for geometry_utils.py — the shapes and frames the stores share."""

from __future__ import annotations

from custom_components.roomba_plus.geometry_utils import (
    pose_point_to_map_mm,
    raw_pose_mm_to_map,
)


def test_raw_pose_mm_to_map_swaps_the_axes():
    assert raw_pose_mm_to_map(500.0, 3000.0) == (3000.0, 500.0)


def test_pose_point_to_map_mm_converts_and_swaps():
    # Firmware centimetres, x then y; maps take millimetres, y then x.
    assert pose_point_to_map_mm({"x": 120, "y": 45}) == (450.0, 1200.0)


def test_pose_point_missing_axis_reads_as_zero():
    assert pose_point_to_map_mm({"x": 12}) == (0.0, 120.0)


class TestRoomOfZone:
    """#256: a zone goes to the room its middle lies in; both
    generations use this one rule."""

    _ROOMS = {
        "1": [(0, 0), (10, 0), (10, 10), (0, 10)],
        "2": [(10, 0), (20, 0), (20, 10), (10, 10)],
    }

    def test_the_middle_decides(self):
        from custom_components.roomba_plus.geometry_utils import room_of_zone

        assert room_of_zone([(8, 2), (14, 2), (14, 4), (8, 4)], self._ROOMS) == "2"

    def test_a_corner_where_the_middle_is_in_no_room(self):
        from custom_components.roomba_plus.geometry_utils import room_of_zone

        zone = [(5, 5), (30, 5), (30, 40), (5, 40)]
        assert room_of_zone(zone, self._ROOMS) == "1"

    def test_a_zone_in_no_room_is_left_out(self):
        from custom_components.roomba_plus.geometry_utils import room_of_zone

        assert room_of_zone([(50, 50), (60, 50), (60, 60)], self._ROOMS) is None
        assert room_of_zone([], self._ROOMS) is None


class TestLabelPoint:
    """4.8, card I24: a room's name sits inside it."""

    def test_the_mean_where_it_is_inside(self):
        from custom_components.roomba_plus.geometry_utils import label_point

        assert label_point([(0, 0), (4, 0), (4, 2), (0, 2)]) == (2, 1)

    def test_inside_an_l_and_a_u(self):
        from custom_components.roomba_plus.geometry_utils import label_point, point_in_polygon

        l_shape = [(0, 0), (90, 0), (90, 10), (10, 10), (10, 90), (0, 90)]
        u_shape = [(0, 0), (30, 0), (30, 30), (20, 30), (20, 10), (10, 10), (10, 30), (0, 30)]
        for poly in (l_shape, u_shape):
            assert point_in_polygon(*label_point(poly), poly)


class TestPointInPolygon:
    def test_it_still_answers_the_obvious_cases(self):
        from custom_components.roomba_plus.geometry_utils import point_in_polygon

        square = [(0, 0), (10, 0), (10, 10), (0, 10)]

        assert point_in_polygon(5, 5, square) is True
        assert point_in_polygon(15, 5, square) is False
