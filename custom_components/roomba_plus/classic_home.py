"""The robot object of roombapy-prime for a robot on the local network.

It uses the connection that Roomba+ has: a Classic robot takes only one.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from roombapy_prime import Home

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
    data.home = Home()
    data.classic_robot = await data.home.add_local(client=client, sku=sku, name=name)
