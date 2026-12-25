"""room_layout.py: the outline of a room of the 900-series layout (4.8)."""
from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.room_layout import (
    CELL_MM,
    MIN_PIECE_MM,
    PolygonOpening,
    PolygonWall,
    PolygonWalls,
    cells_outlines,
    join_floor_plan_walls,
    join_polygon_walls,
    polygon_walls,
)


@given(step=st.integers(min_value=1, max_value=int(MIN_PIECE_MM) - 1))
def test_vector_perimeter_preserves_short_vertices(step):
    ring = [(0, 0), (1000, 0), (1000, 1000), (step, 1000), (0, 1000)]
    found = polygon_walls({"room": ring}, keep_short_walls=True)
    assert join_polygon_walls(found) == [[*ring, ring[0]]]
    assert not found.openings


@given(gap=st.integers(min_value=1, max_value=200), protected=st.booleans(), reverse=st.booleans())
def test_detailed_wall_join_keeps_openings_and_non_aligned_ends(gap, protected, reverse):
    left = [(0, 0), (1000, 0)]
    right = [(1000 + gap, 0), (2000, 0), (2000, 800)]
    neighbor = [(1000, 40), (2000, 40)]
    openings = [PolygonOpening(left[-1], right[0], "a", "b", True)] if protected else []

    joined = join_floor_plan_walls([left, right[::-1] if reverse else right, neighbor], openings)
    assert neighbor in joined
    if gap < MIN_PIECE_MM and not protected:
        assert joined[0] == [left[0], (1000 + gap / 2, 0), *right[1:]]
        assert len(joined) == 2
    else:
        assert len(joined) == 3


@given(gap=st.integers(min_value=1, max_value=2 * int(MIN_PIECE_MM)), passage=st.booleans())
def test_inferred_wall_join_bridges_short_gaps_but_preserves_openings(gap, passage):
    corner = (1000, 0)
    next_end = (1000, gap)
    walls = (
        PolygonWall((0, 0), corner),
        PolygonWall((1000, gap + 1000), next_end),
    )
    found = PolygonWalls(walls, (), 150, 800)
    if gap < MIN_PIECE_MM:
        assert join_polygon_walls(found) == [[(0, 0), (1000, gap / 2), (1000, gap + 1000)]]
    else:
        assert join_polygon_walls(found) == [[wall.a, wall.b] for wall in walls]

    opening = PolygonOpening(corner, next_end, "a", "b", passage)
    assert join_polygon_walls(PolygonWalls(walls, (opening,), 150, 800)) == [
        [wall.a, wall.b] for wall in walls
    ]


def test_inferred_wall_join_leaves_junctions_intact():
    junction = (0, 0)
    walls = tuple(PolygonWall(junction, end) for end in [(1000, 0), (0, 1000), (-1000, 0)])
    assert join_polygon_walls(PolygonWalls(walls, (), 150, 800)) == [
        [wall.a, wall.b] for wall in walls
    ]


def test_an_l_keeps_its_corners_only():
    cells = {(0, 0), (1, 0), (2, 0), (0, 1), (0, 2)}
    (outline,) = cells_outlines(cells)
    assert sorted(outline) == sorted(
        (x * CELL_MM, y * CELL_MM)
        for x, y in [(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3)]
    )


def test_two_pieces_touching_at_a_corner_stay_two():
    assert len(cells_outlines({(0, 0), (1, 1)})) == 2


def test_a_hole_is_filled_over():
    ring = {(x, y) for x in range(3) for y in range(3)} - {(1, 1)}
    assert cells_outlines(ring) == [[(0.0, 0.0), (450.0, 0.0), (450.0, 450.0), (0.0, 450.0)]]


def test_the_largest_piece_first():
    big = {(x, y) for x in range(4) for y in range(4)}
    outlines = cells_outlines(big | {(9, 9)})
    assert len(outlines) == 2
    assert max(x for x, _ in outlines[0]) == 4 * CELL_MM


class TestTheHeadingOfARobotThatReportsSeldom:
    """#290 (@bebo-creator): a 980 that reports its position every 4-6 s
    covers up to about 1.5 m between two reports on a straight lane."""

    def test_its_straight_lanes_count(self):
        from custom_components.roomba_plus.room_layout import axis_share

        # Lanes along x in 1.2 m steps, with turns in short diagonal steps.
        paths = []
        for row in range(10):
            y = row * 300.0
            lane = [(float(x), y) for x in range(0, 12_000, 1200)]
            turn = [(lane[-1][0] + i * 100.0, y + i * 100.0) for i in range(1, 4)]
            paths.append(lane + turn)
        assert axis_share(paths) > 0.8

    def test_a_gap_in_the_reports_still_does_not(self):
        """The drive home without position reports jumps 2.8 m and more."""
        from custom_components.roomba_plus.room_layout import axis_share

        lane = [(float(x), 0.0) for x in range(0, 30_000, 1000)]
        jump = [(lane[-1][0] + 2_800.0, 0.0)]
        diagonal = [(jump[0][0] + i * 100.0, i * 100.0) for i in range(1, 400)]
        with_jump = axis_share([lane + jump + diagonal])
        without = axis_share([lane, jump + diagonal])
        assert with_jump == pytest.approx(without)
