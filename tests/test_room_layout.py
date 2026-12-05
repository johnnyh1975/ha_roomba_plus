"""room_layout.py: the outline of a room of the 900-series layout (4.8)."""
from __future__ import annotations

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
