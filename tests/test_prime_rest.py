"""prime_rest.py: a Prime robot's REST calls on the account's REST
client (4.8-12)."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from roombapy_prime import Schedule

from custom_components.roomba_plus.prime_rest import PrimeRest, prime_rest
from tests.clients import rest_client
from tests.prime_household import PrimeHousehold
from tests.runtime_data import runtime_data

BLID = "0123456789ABCDEF"

#: The PrimeRobot methods roombapy-prime 1.0 deprecated for the REST client, as far as used.
DEPRECATED = frozenset({
    "get_active_map_versions", "get_map_metadata", "get_map_region_names",
    "get_map_geojson_link", "download_map_bundle", "get_favorites",
    "get_favorites_raw", "get_mission_history", "get_schedules",
    "get_clean_score_raw", "get_schedules_raw",
    "get_dnd_settings",
    "set_dnd_settings", "get_robot_parts", "reset_robot_parts",
    "get_serial_number_data", "get_time_estimates",
})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "args", "sent"),
    [
        ("get_active_map_versions", (), (BLID,)),
        ("get_robot_parts", (), (BLID,)),
        ("get_serial_number_data", (), (BLID,)),
        ("get_time_estimates", (), (BLID,)),
        ("reset_robot_parts", (["p1"],), (BLID, ["p1"], None)),
        ("get_mission_history", (), (BLID,)),
        ("get_mission_history", ("OTHER",), ("OTHER",)),
        ("get_map_metadata", ("MAP-1",), ("MAP-1",)),
        ("get_schedules", ("h1",), ("h1",)),
        ("set_dnd_settings", ("h1", {"on": 1}), ("h1", {"on": 1})),
        ("get_map_geojson_link", ("MAP-1", "V1"), ("MAP-1", "V1")),
        ("download_map_bundle", ("https://example.invalid/b",), ("https://example.invalid/b",)),
        ("get_favorites", (), ()),
        ("get_favorites_raw", (), ()),
        ("get_schedules_raw", ("h1",), ("h1",)),
        ("get_dnd_settings", ("h1",), ("h1",)),
        ("get_clean_score_raw", ("MAP-1",), ("MAP-1",)),
    ],
)
async def test_each_call_reaches_the_client_with_this_robots_id(name, args, sent):
    client = rest_client()
    setattr(client, name, AsyncMock(return_value=[]))

    await getattr(PrimeRest(client, BLID), name)(*args)

    getattr(client, name).assert_awaited_once_with(*sent)


_DOCUMENT = {"geojson_details": {"regions": [
    {"id": "4", "name": "Hallway"}, {"id": "5"}, {"id": "4", "name": "Hallway"},
]}}


@pytest.mark.asyncio
async def test_names_and_ids_are_two_views_of_one_version_read_once():
    """Review 4.8.0b4 (F2): both read GET /p2maps/{map}/versions/{v};
    a version never changes, so it is read once while the robot runs."""
    client = rest_client(get_map_version=AsyncMock(return_value=_DOCUMENT))
    rest = PrimeRest(client, BLID)

    assert await rest.get_map_region_names("MAP-1", "V1") == {"4": "Hallway"}
    assert await rest.get_map_region_ids("MAP-1", "V1") == ["4", "5"]
    assert await rest.get_map_region_ids("MAP-1", "V1") == ["4", "5"]

    client.get_map_version.assert_awaited_once_with("MAP-1", "V1")


@pytest.mark.asyncio
async def test_a_failed_read_is_not_kept():
    client = rest_client(get_map_version=AsyncMock(side_effect=[RuntimeError("boom"), _DOCUMENT]))
    rest = PrimeRest(client, BLID)

    with pytest.raises(RuntimeError):
        await rest.get_map_region_ids("MAP-1", "V1")
    assert await rest.get_map_region_ids("MAP-1", "V1") == ["4", "5"]


@pytest.mark.asyncio
async def test_the_kept_versions_are_bounded(monkeypatch):
    import importlib

    module = importlib.import_module("custom_components.roomba_plus.prime_rest")

    monkeypatch.setattr(module, "_VERSIONS_KEPT", 2)
    client = rest_client(get_map_version=AsyncMock(return_value=_DOCUMENT))
    rest = PrimeRest(client, BLID)
    for version in ("V1", "V2", "V3"):
        await rest.get_map_version("MAP-1", version)

    assert list(rest._versions) == [("MAP-1", "V2"), ("MAP-1", "V3")]


def test_it_offers_every_deprecated_name():
    """The robot's names, so a call site moves by changing its receiver."""
    assert DEPRECATED <= set(dir(PrimeRest))


def test_none_without_one():
    assert prime_rest(runtime_data()) is None
    assert prime_rest(None) is None


def test_the_librarys_deprecation_is_an_error_here():
    """pyproject.toml turns roombapy-prime's 1.0 deprecations into
    failures, so a real PrimeRobot passthrough cannot creep back."""
    from roombapy_prime._deprecation import warn_deprecated

    with pytest.raises(DeprecationWarning):
        warn_deprecated("PrimeRobot.x()", "use y", stacklevel=1)


def _weekly(schedule_id):
    return {"schedule_id": schedule_id, "options": {
        "enabled": True, "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0}}}


@pytest.mark.parametrize("logins", ["one", "two"])
@pytest.mark.asyncio
async def test_writes_to_one_household_wait_for_each_other(logins):
    """A write replaces the whole container, so each has to read what the other wrote, also when
    two robots of the household logged in separately."""
    home = PrimeHousehold([("C1", [_weekly("S1"), _weekly("S2"), _weekly("S3")])])
    home.latency = 0.01
    other = home.second_login() if logins == "two" else home.rest

    def of(schedule_id):
        return Schedule(
            schedule_id=schedule_id, household_schedule_id="C1", household_id="HH")

    _, changed = await asyncio.gather(
        home.rest.edit_schedule(of("S1"), lambda now: replace(now, name="First")),
        other.edit_schedule(of("S2"), lambda now: replace(now, enabled=False)),
    )

    assert (home.enabled, home.options("S1")["name"]) == ({"S1": True, "S2": False, "S3": True}, "First")
    assert (changed.schedule_id, changed.options.enabled) == ("S2", False)
