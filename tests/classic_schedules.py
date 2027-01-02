"""A Classic robot that keeps its own schedule, behind the real roombapy client and the real
robot object of roombapy-prime."""
from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest
from roombapy import RoombaClient, RoombaConnectionError
from roombapy_prime import _classic_local

from custom_components.roomba_plus.classic_home import async_add_robot
from custom_components.roomba_plus.models import RoombaData
from tests.fake_classic_robot import FakeClassicRobot
from tests.runtime_data import BLID, runtime_data


@pytest.fixture
def quick_robot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The library waits half a second for the robot to fall silent, and ten for its answer."""
    monkeypatch.setattr(_classic_local, "_SILENCE", 0.001)
    monkeypatch.setattr(_classic_local, "_SCHEDULE_TIMEOUT", 0.1)


class SchedulingRobot(FakeClassicRobot):
    """Stores what it is sent and reports it, as `store` makes of it, after `delay` seconds.

    What a robot makes of a schedule no recording shows, so this is for tests of the write.
    """

    def __init__(
        self, blid: str = BLID, schedule: dict[str, Any] | None = None, *, store: Any = None,
        answers: bool = True, online: bool = True, delay: float = 0.0, state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(blid)
        self.schedule = schedule or {}
        #: What it reports beside its schedule. Only the i, s and j series keep a list of entries.
        self.state = {"sku": "i755840" if "cleanSchedule2" in self.schedule else "R980040", **(state or {})}
        self.store = store
        self.answers = answers
        self.online = online
        self.delay = delay
        #: (key, value) of every schedule it got.
        self.sent: list[tuple[str, Any]] = []

    async def publish(self, topic: str, payload: str) -> None:
        if not self.online:
            raise RoombaConnectionError("Not connected to Roomba at 192.0.2.10")
        await super().publish(topic, payload)
        if topic != "delta":
            return
        for key, value in json.loads(payload)["state"].items():
            self.sent.append((key, copy.deepcopy(value)))
            if self.answers:
                stored = self.store(value) if self.store else value
                asyncio.get_running_loop().call_later(self.delay, self.report, {key: stored})

    def stored(self) -> Any:
        """The schedule as the robot has reported it."""
        assert self._client is not None
        (key,) = self.schedule
        return self._client.reported[key]


async def data_of(robot: SchedulingRobot | None, **fields: Any) -> RoombaData:
    """Runtime data of an entry with this robot, connected and with its state reported."""
    if robot is None:
        return runtime_data(**fields)
    client = RoombaClient("192.0.2.10", robot.blid, "password")
    robot.attach(client)
    robot.report({
        "batPct": 100, "cleanMissionStatus": {"cycle": "none", "phase": "charge"}, **robot.state, **robot.schedule,
    })
    data = runtime_data(roomba=client, **fields)
    await async_add_robot(data, client, "Robbie")
    return data
