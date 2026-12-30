"""prime_rest.py -- one Prime robot's REST calls (4.8-12).

roombapy-prime 1.0 moved the REST calls from `PrimeRobot` to the REST
client, `account.prime_rest()`, and left the robot's own methods as
deprecated passthroughs. This class is those passthroughs on our side:
the same names and arguments, bound to the robot's BLID, calling the
REST client. Call sites read it from `RoombaData.prime_rest`, which the
setup builds beside the robot, and no longer call the robot for REST.

Keeping the robot's names makes the move one line per call site, and
lets a test hand the same stand-in for both.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from roombapy_prime.models import parse_map_version_region_ids, parse_map_version_regions

if TYPE_CHECKING:
    from .models import RoombaData

__all__ = ["PrimeRest", "prime_rest"]

#: Map versions whose document is kept (`PrimeRest.get_map_version`).
_VERSIONS_KEPT = 16


class PrimeRest:
    """The REST calls of one robot, by the names `PrimeRobot` used."""

    def __init__(self, client: Any, blid: str) -> None:
        self._client = client
        self.blid = blid
        self._versions: dict[tuple[str, str], dict[str, Any]] = {}

    async def get_active_map_versions(self) -> list[dict[str, Any]]:
        return list(await self._client.get_active_map_versions(self.blid))

    async def get_map_metadata(self, p2map_id: str) -> Any:
        return await self._client.get_map_metadata(p2map_id)

    async def get_map_version(self, map_id: str, map_version: str) -> dict[str, Any]:
        """One map version's document, KEPT PER (MAP, VERSION).

        A version never changes once written; an edit in the app makes a
        new one. So the document is read once for as long as the
        integration runs, and the region names and ids below are two
        views of the one request (review 4.8.0b4, F2/F3: they were two
        requests for it, on every listing). A failed request is not kept.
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

    async def get_favorites(self) -> Any:
        return await self._client.get_favorites()

    async def get_favorites_raw(self) -> Any:
        return await self._client.get_favorites_raw()

    async def get_mission_history(self, blid: str | None = None, **kwargs: Any) -> Any:
        return await self._client.get_mission_history(blid or self.blid, **kwargs)

    async def get_schedules(self, household_id: str) -> Any:
        return await self._client.get_schedules(household_id)

    async def get_schedules_raw(self, household_id: str) -> Any:
        return await self._client.get_schedules_raw(household_id)

    async def create_schedules(self, household_id: str, schedules: list[Any]) -> Any:
        return await self._client.create_schedules(household_id, schedules)

    async def update_schedules(
        self, household_id: str, household_schedule_id: str, schedules: list[Any]
    ) -> Any:
        return await self._client.update_schedules(
            household_id, household_schedule_id, schedules
        )

    async def delete_schedule(self, household_id: str, household_schedule_id: str) -> Any:
        return await self._client.delete_schedule(household_id, household_schedule_id)

    async def get_dnd_settings(self, household_id: str) -> Any:
        return await self._client.get_dnd_settings(household_id)

    async def set_dnd_settings(self, household_id: str, settings: dict[str, Any]) -> Any:
        return await self._client.set_dnd_settings(household_id, settings)

    async def get_clean_score_raw(self, p2map_id: str) -> Any:
        return await self._client.get_clean_score_raw(p2map_id)

    async def get_robot_parts(self) -> Any:
        return await self._client.get_robot_parts(self.blid)

    async def reset_robot_parts(
        self, part_ids: Sequence[str], counters: Mapping[str, int] | None = None
    ) -> Any:
        return await self._client.reset_robot_parts(self.blid, part_ids, counters)

    async def get_serial_number_data(self) -> Any:
        return await self._client.get_serial_number_data(self.blid)

    async def get_time_estimates(self) -> Any:
        return await self._client.get_time_estimates(self.blid)


def prime_rest(data: RoombaData | None) -> Any:
    """The robot's REST calls, or None where it has none (Classic)."""
    return data.prime_rest if data is not None else None
