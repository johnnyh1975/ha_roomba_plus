"""What a robot says about its mission, for tests that begin behind the message."""

from __future__ import annotations

from typing import Any

from custom_components.roomba_plus.mission_status import MISSION_KEY, MissionStatus


def status_of(raw: Any) -> MissionStatus:
    """The mission as the integration reads it from the robot's own object."""
    return MissionStatus.of({MISSION_KEY: raw})
