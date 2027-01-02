"""The robot object of roombapy-prime for a robot on the local network.

It uses the connection that Roomba+ has: a Classic robot takes only one.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from roombapy_prime import ClassicRobot, CloudAccount, Home

from .const import model_number
from .models import MapCapability, RoombaData
from .reported_state import roomba_reported_state

if TYPE_CHECKING:
    from roombapy import RoombaClient


async def async_add_robot(data: RoombaData, client: RoombaClient, name: str) -> None:
    """Give a set-up robot its home and its object. Sends nothing."""
    # It may not have said its part number yet. The first letter tells lasting maps from none.
    sku = model_number(roomba_reported_state(client)) or (
        "i" if data.map_capability is MapCapability.SMART else "R"
    )
    # The account knows the names of its rooms and the newest version of its maps.
    data.home = Home(_account_of(data))
    data.classic_robot = await data.home.add_local(client=client, sku=sku, name=name)


def _account_of(data: RoombaData) -> CloudAccount | None:
    return data.cloud_coordinator.account if data.cloud_coordinator is not None else None


async def async_classic_robot(data: RoombaData) -> ClassicRobot | None:
    """The robot, with the account as soon as there is one: the first login can come later than
    the robot."""
    before, client = data.home, data.roomba
    if before and client and not before.has_account and _account_of(data):
        await async_add_robot(data, client, data.classic_robot.name if data.classic_robot else "")
        await before.close()
    return data.classic_robot
