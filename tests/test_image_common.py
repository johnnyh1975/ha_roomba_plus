"""image_common.py: the local layout as the rooms map draws it (4.8)."""
from __future__ import annotations

import io

from PIL import Image

from custom_components.roomba_plus.image_common import (
    ROOMS_MAP_DOOR,
    draw_local_layout_png,
)
from custom_components.roomba_plus.room_layout import LayoutDoor, RoomLayout


def test_a_door_is_drawn_across_its_gap_and_an_open_passage_is_not():
    layout = RoomLayout(
        rooms={"Hall": frozenset((x, y) for x in range(4) for y in range(4))},
        walls=(),
        doors=(
            LayoutDoor(cx=300.0, cy=100.0, along_x=True, width_mm=200.0,
                       open=False, room_a="Hall", room_b="Bed"),
            LayoutDoor(cx=100.0, cy=300.0, along_x=False, width_mm=200.0,
                       open=False, room_a="Hall", room_b="Bath"),
            LayoutDoor(cx=500.0, cy=500.0, along_x=True, width_mm=200.0,
                       open=True, room_a="Hall", room_b="Hall"),
        ),
        furniture=frozenset(),
        axis_share=0.5,
    )
    png = Image.open(io.BytesIO(draw_local_layout_png(
        layout, {}, lambda x, y: (int(x), int(y)), 600, 1.0,
    )))

    assert png.getpixel((300, 100))[:3] == ROOMS_MAP_DOOR
    assert png.getpixel((100, 300))[:3] == ROOMS_MAP_DOOR
    assert png.getpixel((500, 500))[:3] != ROOMS_MAP_DOOR
