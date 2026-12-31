"""`roomba_plus_stuck` (stuck.py). When it fires is tested where it is
fired: test_recorded_missions.py and test_binary_sensor.py."""
from __future__ import annotations

from tests.config_entries import make_entry
from types import SimpleNamespace

import pytest
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.roomba_plus.stuck import fire_stuck
from tests.runtime_data import runtime_data


@pytest.mark.parametrize("pose, position", [
    ({"point": {"x": 171, "y": -113}}, {
        "x": 171, "y": -113, "x_mm": 1710, "y_mm": -1130, "map_x_mm": -1130, "map_y_mm": 1710,
    }),
    ({"point": {"x": "left", "y": 2}}, {"x": "left", "y": 2}),  # passed on, not converted
    ({"point": {"x": 171}}, None),
    (None, None),
])
async def test_the_position_is_the_robots_own(hass, pose, position):
    events = async_capture_events(hass, "roomba_plus_stuck")
    entry = make_entry(
        entry_id="E1", title="Robbie", runtime_data=runtime_data(mission_timer_store=None),
    )
    fire_stuck(hass, entry, {"pose": pose, "cleanMissionStatus": {"error": 0}}, phase="stuck")
    await hass.async_block_till_done()
    [event] = events
    assert event.data["last_known_position"] == position
    assert event.data["error"] is None  # 0 is no error
