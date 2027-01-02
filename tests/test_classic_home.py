"""The robot object of roombapy-prime over the connection that Roomba+ has."""
from __future__ import annotations

from typing import Any

import pytest
from roombapy_prime import ClassicEphemeralRobot, ClassicSmartRobot

from custom_components.roomba_plus.models import MapCapability
from tests.classic_schedules import SchedulingRobot, data_of
from tests.replay import Replay


@pytest.mark.parametrize(("state", "maps", "kind"), [
    ({"sku": "R980040"}, MapCapability.EPHEMERAL, ClassicEphemeralRobot),
    ({"sku": "i755840"}, MapCapability.SMART, ClassicSmartRobot),
    # It has not told its part number yet.
    ({"sku": None}, MapCapability.EPHEMERAL, ClassicEphemeralRobot),
    ({"sku": None}, MapCapability.SMART, ClassicSmartRobot),
])
async def test_the_kind_of_robot(state: dict[str, Any], maps: MapCapability, kind: type) -> None:
    data = await data_of(SchedulingRobot(schedule=state), map_capability=maps)
    assert type(data.classic_robot) is kind
    assert data.home is not None and data.home.robots == [data.classic_robot]
    assert data.classic_robot.name == "Robbie"


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_makes_it_and_unload_ends_it(hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the client of the entry, which sends nothing for it and stays connected."""
    replay = Replay(hass, monkeypatch)
    robot = SchedulingRobot(replay.blid)
    entry = await replay.setup({"sku": "R980040", "batPct": 100}, robot=robot)
    home, made = entry.runtime_data.home, entry.runtime_data.classic_robot
    assert made.blid == replay.blid and await made.is_online()
    assert robot.commands == [] and robot.sent == []
    await replay.unload()
    with pytest.raises(Exception, match="closed"):
        await home.add_local(client=replay.client, sku="R980040")
