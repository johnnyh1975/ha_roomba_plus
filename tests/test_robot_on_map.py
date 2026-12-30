"""robot_on_map.py: the robot in the rooms map's frame (L15, 4.9.2).

NO RECORDING HAS A HEADING, so what is checked is that heading and
position agree: a robot that drives straight on must move, on the map,
the way its heading there points. That holds for both sources by what
the firmware's frame is (map_renderer.map_mm_to_view); whether a robot's
own heading is right is not something these tests can say.
"""
from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given, strategies as st
from roombapy import RobotPosition

from custom_components.roomba_plus.live_position import LivePositionStream
from custom_components.roomba_plus.robot_on_map import robot_on_map, vacuum_position
from custom_components.roomba_plus.umf_aligner import UmfAligner
from tests.runtime_data import runtime_data

metres = st.floats(-20, 20, allow_nan=False)
angle = st.floats(-math.pi, math.pi, allow_nan=False)


def _entry(*, latest: Any = None, turn: float | None = 0.0, aligner: Any = None,
           shown: str | None = None) -> Any:
    live = LivePositionStream(None, None, enabled=lambda: True)  # type: ignore[arg-type]
    live.latest, live.turn_rad = latest, turn
    return SimpleNamespace(options={}, runtime_data=runtime_data(
        live_position=live, umf_aligner=aligner, path_turn=None,
        cloud_coordinator=SimpleNamespace(umf_data={"pmap_id": shown} if shown else {}),
    ))


def _position(x: float, y: float, theta: float, pmap_id: str | None = None) -> RobotPosition:
    return RobotPosition(x=x, y=y, theta=theta, timestamp=0, source="request", pmap_id=pmap_id)


def _aligned(rotation: float, tx: float, ty: float) -> UmfAligner:
    aligner = UmfAligner([], [], SimpleNamespace(door_markers=[]))
    aligner._aligned, aligner._transform = True, (rotation, tx, ty)
    return aligner


def _assert_drives_where_it_faces(before: Any, after: Any) -> None:
    moved = math.atan2(after.y_mm - before.y_mm, after.x_mm - before.x_mm)
    apart = math.degrees(moved) - before.heading_deg
    assert abs((apart + 180) % 360 - 180) < 0.1
    assert 0 <= before.heading_deg < 360


@given(metres, metres, angle, angle, st.none() | st.tuples(angle, metres, metres))
def test_a_requested_heading_points_where_the_robot_drives(x, y, theta, turn, alignment):
    aligner = None if alignment is None else _aligned(
        alignment[0], alignment[1] * 1000, alignment[2] * 1000)
    before, after = (
        robot_on_map(_entry(latest=_position(px, py, theta), turn=turn, aligner=aligner), {})
        for px, py in ((x, y), (x + math.cos(theta), y + math.sin(theta)))
    )
    assert before.frame == ("cloud_map" if aligner is None else "pose")
    assert before.requested
    _assert_drives_where_it_faces(before, after)


@given(metres, metres, st.integers(-180, 180))
def test_a_published_heading_points_where_the_robot_drives(x, y, theta):
    rad = math.radians(theta)
    before, after = (
        robot_on_map(_entry(), {"pose": {"theta": theta, "point": {"x": px * 100, "y": py * 100}}})
        for px, py in ((x, y), (x + math.cos(rad), y + math.sin(rad)))
    )
    assert before.frame == "pose" and not before.requested
    _assert_drives_where_it_faces(before, after)


@pytest.mark.parametrize("pose", [
    None, {}, {"point": None}, {"point": {"x": 1}}, {"point": {"x": "1", "y": 2}},
    {"point": {"x": float("nan"), "y": 2}},
])
def test_a_pose_without_a_place_is_none(pose):
    assert robot_on_map(_entry(), {"pose": pose}) is None


def test_a_place_without_a_heading_is_still_a_place():
    assert vacuum_position(_entry(), {"pose": {"point": {"x": 12, "y": 3}}}, "pose") == {
        "x": 30.0, "y": 120.0}


class TestOnlyWhereItBelongs:
    def test_not_in_another_frame(self):
        """The rooms map before it is aligned is the cloud map's, a
        published position the robot's own: nothing relates the two."""
        state = {"pose": {"theta": 0, "point": {"x": 100, "y": 0}}}
        assert vacuum_position(_entry(), state, "cloud_map") is None
        assert vacuum_position(_entry(), state, "pose") == {"x": 0.0, "y": 1000.0, "a": 90.0}

    @pytest.mark.parametrize(("of", "shown", "there"), [
        ("up", "up", True), ("up", "down", False), (None, "down", True), ("up", None, True),
    ])
    def test_not_on_another_saved_map(self, of, shown, there):
        entry = _entry(latest=_position(1.0, 2.0, 0.0, of), shown=shown)
        position = vacuum_position(entry, {}, "cloud_map")
        assert position == ({"x": 1000.0, "y": 2000.0, "a": 0.0} if there else None)
