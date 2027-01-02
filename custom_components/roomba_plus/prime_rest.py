"""The calls of one Prime robot to the account, under the names the robot had for them.

From `RoombaData.prime_rest`.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from roombapy_prime.models import parse_map_version_region_ids, parse_map_version_regions
from roombapy_prime.models.schedules_dnd import HouseholdSchedule, ScheduleOptions

if TYPE_CHECKING:
    from roombapy_prime.models.favorites import FavoriteV1
    from roombapy_prime.models.parts import RobotPartsInfo, RobotSerialInfo
    from roombapy_prime.models.schedules_dnd import (
        DNDStatusResponse, Schedule, SchedulesResponse,
    )
    from roombapy_prime.rest.prime import PrimeRestClient

    from roombapy_prime.models.p2map_info import P2MapData
    from .models import RoombaData

__all__ = ["PrimeRest", "as_sent", "prime_rest"]

#: Map versions whose document is kept (`PrimeRest.get_map_version`).
_VERSIONS_KEPT = 16

#: The library lets the changes through one login wait for each other. Two robots of a household
#: can have two logins, for a moment after a new password or for good with two accounts.
_HOUSEHOLD_LOCKS: WeakValueDictionary[str | None, asyncio.Lock] = WeakValueDictionary()


def _household_lock(schedule: Schedule) -> asyncio.Lock:
    return _HOUSEHOLD_LOCKS.setdefault(schedule.household_id, asyncio.Lock())


def as_sent(schedule: Schedule) -> HouseholdSchedule:
    """A schedule that the library sent, as an entry of its container."""
    # A dict is how a Classic robot keeps one.
    assert isinstance(schedule.stored, ScheduleOptions)
    return HouseholdSchedule(schedule.schedule_id, schedule.stored)


class PrimeRest:
    """The REST calls of one robot, by the names `PrimeRobot` used."""

    def __init__(self, client: PrimeRestClient, blid: str) -> None:
        self._client = client
        self.blid = blid
        self._versions: dict[tuple[str, str], dict[str, Any]] = {}

    async def get_active_map_versions(self) -> list[dict[str, Any]]:
        return list(await self._client.get_active_map_versions(self.blid))

    async def get_map_metadata(self, p2map_id: str) -> P2MapData:
        return await self._client.get_map_metadata(p2map_id)

    async def get_map_version(self, map_id: str, map_version: str) -> dict[str, Any]:
        """A version of a map, read once: it never changes, an edit makes a new one.

        A request that failed is not kept.
        """
        key = (map_id, map_version)
        if key not in self._versions:
            document = dict(await self._client.get_map_version(map_id, map_version))
            if len(self._versions) >= _VERSIONS_KEPT:
                self._versions.pop(next(iter(self._versions)))
            self._versions[key] = document
        return self._versions[key]

    async def get_map_region_names(self, map_id: str, map_version: str) -> dict[str, str]:
        """{region id: name}, named regions only."""
        return parse_map_version_regions(await self.get_map_version(map_id, map_version))

    async def get_map_region_ids(self, map_id: str, map_version: str) -> list[str]:
        """Every region id, named or not."""
        return parse_map_version_region_ids(await self.get_map_version(map_id, map_version))

    async def get_map_geojson_link(self, map_id: str, map_version: str) -> dict[str, Any]:
        return dict(await self._client.get_map_geojson_link(map_id, map_version))

    async def download_map_bundle(self, url: Any) -> bytes:
        return bytes(await self._client.download_map_bundle(url))

    async def get_favorites(self) -> list[FavoriteV1]:
        return await self._client.get_favorites()

    async def get_favorites_raw(self) -> Any:
        return await self._client.get_favorites_raw()

    async def get_mission_history(self, blid: str | None = None, **kwargs: Any) -> Any:
        return await self._client.get_mission_history(blid or self.blid, **kwargs)

    async def get_schedules(self, household_id: str) -> SchedulesResponse:
        return await self._client.get_schedules(household_id)

    async def get_schedules_raw(self, household_id: str) -> Any:
        return await self._client.get_schedules_raw(household_id)

    async def copy_schedule(
        self, schedule: Schedule, edit: Callable[[ScheduleOptions], ScheduleOptions]
    ) -> Schedule:
        """Adds one made by `edit` from this one. Returns it with its ids."""
        return await self._client.copy_schedule(schedule, edit)

    async def edit_schedule(
        self, schedule: Schedule, edit: Callable[[ScheduleOptions], ScheduleOptions]
    ) -> HouseholdSchedule:
        """`edit` gets the schedule as it is now. Nothing is sent when it raises. Returns the
        schedule as it was sent."""
        async with _household_lock(schedule):
            return as_sent(await self._client.edit_schedule(schedule, edit))

    async def remove_schedule(self, schedule: Schedule) -> None:
        async with _household_lock(schedule):
            await self._client.remove_schedule(schedule)

    async def get_dnd_settings(self, household_id: str) -> DNDStatusResponse:
        return await self._client.get_dnd_settings(household_id)

    async def set_dnd_settings(self, household_id: str, settings: dict[str, Any]) -> Any:
        return await self._client.set_dnd_settings(household_id, settings)

    async def get_clean_score_raw(self, p2map_id: str) -> Any:
        return await self._client.get_clean_score_raw(p2map_id)

    async def get_robot_parts(self) -> RobotPartsInfo:
        return await self._client.get_robot_parts(self.blid)

    async def reset_robot_parts(
        self, part_ids: Sequence[str], counters: Mapping[str, int] | None = None
    ) -> Any:
        return await self._client.reset_robot_parts(self.blid, part_ids, counters)

    async def get_serial_number_data(self) -> RobotSerialInfo:
        return await self._client.get_serial_number_data(self.blid)

    async def get_time_estimates(self) -> dict[str, Any]:
        return await self._client.get_time_estimates(self.blid)


def prime_rest(data: RoombaData | None) -> PrimeRest | None:
    """The robot's REST calls, or None where it has none (Classic)."""
    return data.prime_rest if data is not None else None


def the_prime_rest(data: RoombaData) -> PrimeRest:
    """The same where a Prime robot is certain."""
    if data.prime_rest is None:
        raise RuntimeError("This robot has no REST calls")
    return data.prime_rest
