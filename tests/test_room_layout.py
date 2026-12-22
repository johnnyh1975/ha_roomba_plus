"""room_layout.py: the outline of a room of the 900-series layout (4.8)."""
from __future__ import annotations

import pytest

from custom_components.roomba_plus.room_layout import CELL_MM, cells_outlines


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
