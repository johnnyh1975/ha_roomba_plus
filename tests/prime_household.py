"""The schedules of a Prime household, kept as iRobot's cloud keeps them, behind the real
REST client of roombapy-prime.

A group is replaced whole and its last schedule takes it along, as roombapy-prime has it
recorded (its protocol page on settings).
"""
from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Iterable, Mapping
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from roombapy_prime import PrimeRobot, RestConnectionError
from roombapy_prime.auth import CloudCredentials
from roombapy_prime.models.schedules_dnd import HouseholdSchedule
from roombapy_prime.rest.prime import PrimeRestClient

from custom_components.roomba_plus.prime_rest import PrimeRest
from custom_components.roomba_plus.prime_schedule_switch import async_read_schedule_containers
from tests.config_entries import make_entry
from tests.runtime_data import prime_data

#: (container id, its schedules), as `async_read_schedule_containers()` gives them.
Groups = Iterable[tuple[str, Iterable[Any]]]


class _Client(PrimeRestClient):
    """The real client; only the request itself is answered here."""

    def __init__(self, household: PrimeHousehold) -> None:
        super().__init__(
            None, "https://example.invalid",  # type: ignore[arg-type]
            CloudCredentials(access_key_id="A", secret_key="B", session_token="C", cognito_id="D"))
        self._fake = household

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        path = url.partition("/v1/")[2].strip("/").split("/")
        if path[0] in ("user", "p2maps"):
            return self._fake.about_the_home(path)
        return await self._fake.answer(method, url, kwargs.get("body"))


class PrimeHousehold:
    """Give it the groups; `rest` is what `runtime_data.prime_rest` holds, and `robot` what
    `prime_robot` does. `maps`: the names of the rooms by map and id, a zone as `zid_3`."""

    def __init__(
        self, groups: Groups = (), blid: str = "BLID", maps: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self.groups: dict[str, list[dict[str, Any]]] = {}
        self.keeps(groups)
        self.blid = blid
        self.maps = maps or {}
        client = _Client(self)
        self.rest = PrimeRest(client, blid)
        self.robot = PrimeRobot(blid, None, client)
        self.reads = 0
        #: (method, container id), in the order they came.
        self.writes: list[tuple[str, str]] = []
        #: The options of each new schedule as they came, and what the cloud makes of the next.
        self.created: list[dict[str, Any]] = []
        self.cloud_changes: dict[str, Any] = {}
        #: Called with the number of each reading before it is answered: another app at work.
        self.meanwhile: Callable[[int], None] | None = None
        self.reading_fails = False
        #: These containers cannot be written.
        self.unwritable: set[str] = set()
        #: Seconds every answer takes.
        self.latency = 0.0

    def keeps(self, groups: Groups) -> None:
        """What is in the cloud now."""
        self.groups = {
            container_id: [
                copy.deepcopy(one.to_json() if isinstance(one, HouseholdSchedule) else one)
                for one in schedules
            ]
            for container_id, schedules in groups
        }

    def second_login(self) -> PrimeRest:
        """Another robot of the household, whose entry logged in by itself."""
        return PrimeRest(_Client(self), "OTHER")

    def options(self, schedule_id: str) -> dict[str, Any]:
        """One schedule as the cloud has it."""
        return next(
            one["options"] for items in self.groups.values() for one in items
            if one["schedule_id"] == schedule_id)

    @property
    def enabled(self) -> dict[str, Any]:
        """Which schedules are on."""
        return {
            one["schedule_id"]: one["options"].get("enabled")
            for items in self.groups.values() for one in items
        }

    def about_the_home(self, path: list[str]) -> Any:
        """The household of the robot, and the maps that it has."""
        if path[0] == "user":
            return [{"household_id": "h1", "household_robots": [{"robot_id": self.blid}]}]
        maps = {map_id: {
            "p2map_id": map_id, "active_p2mapv_id": f"{map_id}-v1", "state": "active", "visible": True,
            "rooms_metadata": [
                {"room_id": ref.removeprefix("zid_"), "room_metadata": {
                    "name": name, "region_type": "zid" if ref.startswith("zid_") else "rid"}}
                for ref, name in rooms.items()],
        } for map_id, rooms in self.maps.items()}
        if len(path) == 1:
            return list(maps.values())
        if len(path) == 2:
            return maps[path[1]]
        return {"p2map_id": path[1], "p2mapv_id": path[3], "geojson_details": {"regions": [
            {"id": ref.removeprefix("zid_"), "name": name} for ref, name in self.maps[path[1]].items()
            if not ref.startswith("zid_")]}}

    async def answer(self, method: str, url: str, body: Any) -> Any:
        """What the cloud does with a request."""
        await asyncio.sleep(self.latency)
        container_id = url.rsplit("/settings/schedule", 1)[1].strip("/")
        if method == "GET":
            self.reads += 1
            if self.meanwhile is not None:
                self.meanwhile(self.reads)
            if self.reading_fails:
                raise RestConnectionError("offline")
            return {"household_schedules": [
                {"household_schedule_id": cid, "schedules": copy.deepcopy(items)}
                for cid, items in self.groups.items()
            ]}
        if container_id in self.unwritable:
            raise RestConnectionError("offline")
        self.writes.append((method, container_id))
        if method == "DELETE":
            del self.groups[container_id]
            return {}
        if method == "PUT":
            self.groups[container_id] = copy.deepcopy(body["schedules"])
            return {}
        if method == "POST":
            (new,) = copy.deepcopy(body["schedules"])
            self.created.append(new["options"])
            # As recorded in schedule_create_confirmed.json: the cloud adds these.
            made = {"schedule_id": "NEW_1", "options": {
                **new["options"], "created_time": "now", "is_smart_clean_fav": False, **self.cloud_changes}}
            self.groups["NEW"] = [made]
            return {"household_schedule_id": "NEW", "schedules": [copy.deepcopy(made)]}
        raise AssertionError(f"{method} {url}: nobody asked for this yet")


def prime_schedule(schedule_id: str, day: int, hour: int, *rooms: str, **options: Any) -> dict[str, Any]:
    """A weekly one of the cloud. `rooms`: ids on map1, as the app writes them."""
    command: dict[str, Any] = {"command": "start", "robot_id": "BLID", "p2map_id": "map1"}
    if rooms:
        command |= {"ordered": 1, "regions": [
            {"region_id": one, "type": "rid", "params": {"operatingMode": 2, "twoPass": False}}
            for one in rooms]}
    else:
        command["select_all"] = True
    return {"schedule_id": schedule_id, "options": {
        "robot_id": "BLID", "name": "Mine", "enabled": True, "frequency": "WEEKLY",
        "start": {"day": [day], "hour": hour, "min": 0}, "commands": [{"command": command}], **options}}


ROOMS = {"map1": {"12": "Kitchen", "7": "Hall", "3": "Bath", "zid_3": "Sofa"}, "map2": {"12": "Attic"}}


class SchedulingPrime:
    """A Prime robot with one schedule, S1: the Kitchen on Mondays at 9:00."""

    first = "S1"

    def __init__(self, *schedules: dict[str, Any]) -> None:
        self.home = PrimeHousehold(
            [("C1", schedules or [prime_schedule("S1", 1, 9, "12")])], maps=ROOMS)
        coordinator = SimpleNamespace(
            data=None, room_names={}, quiet_hours=None,
            room_names_by_map={"map1": {"12": "Kitchen", "7": "Hall", "3": "Bath"}, "map2": {"12": "Attic"}})
        coordinator.async_set_updated_data = lambda new: setattr(coordinator, "data", new)
        self.entry = make_entry(entry_id="e1", runtime_data=prime_data(
            blid="BLID", prime_robot=self.home.robot, prime_rest=self.home.rest, prime_household_id="h1",
            prime_schedule_coordinator=coordinator, prime_status_coordinator=MagicMock(data={})))

    def planned(self) -> list[tuple[list[int], int, list[tuple[str, str, Any]]]]:
        """(days, hour, rooms with their type and passes) of each, 0 is Sunday."""
        return [
            (one["options"]["start"]["day"], one["options"]["start"]["hour"], [
                (region["type"], region["region_id"], (region.get("params") or {}).get("twoPass"))
                for command in one["options"]["commands"] for region in command["command"].get("regions") or []])
            for group in self.home.groups.values() for one in group]

    async def refresh(self) -> None:
        """Read the cloud, as the coordinator does."""
        self.entry.runtime_data.prime_schedule_coordinator.data = await async_read_schedule_containers(
            self.entry)
