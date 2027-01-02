"""The schedules of a Prime household, kept as iRobot's cloud keeps them, behind the real
REST client of roombapy-prime.

A group is replaced whole and its last schedule takes it along, as roombapy-prime has it
recorded (its protocol page on settings).
"""
from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Iterable
from typing import Any

from roombapy_prime import RestConnectionError
from roombapy_prime.auth import CloudCredentials
from roombapy_prime.models.schedules_dnd import HouseholdSchedule
from roombapy_prime.rest.prime import PrimeRestClient

from custom_components.roomba_plus.prime_rest import PrimeRest

#: (container id, its schedules), as `async_read_schedule_containers()` gives them.
Groups = Iterable[tuple[str, Iterable[Any]]]


class _Client(PrimeRestClient):
    """The real client; only the request itself is answered here."""

    def __init__(self, household: PrimeHousehold) -> None:
        super().__init__(
            None, "https://example.invalid",  # type: ignore[arg-type]
            CloudCredentials(access_key_id="A", secret_key="B", session_token="C", cognito_id="D"))
        self._household = household

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        return await self._household.answer(method, url, kwargs.get("body"))


class PrimeHousehold:
    """Give it the groups; `rest` is what `runtime_data.prime_rest` holds."""

    def __init__(self, groups: Groups = (), blid: str = "BLID") -> None:
        self.groups: dict[str, list[dict[str, Any]]] = {}
        self.keeps(groups)
        self.rest = PrimeRest(_Client(self), blid)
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
