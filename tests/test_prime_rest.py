"""prime_rest.py: a Prime robot's REST calls on the account's REST
client (4.8-12)."""
from __future__ import annotations

import ast
import pathlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roomba_plus.prime_rest import PrimeRest, prime_rest

BLID = "0123456789ABCDEF"

#: The PrimeRobot methods roombapy-prime 1.0 deprecated for the REST client.
DEPRECATED = frozenset({
    "get_active_map_versions", "get_map_metadata", "get_map_region_names",
    "get_map_geojson_link", "download_map_bundle", "get_favorites",
    "get_favorites_raw", "get_mission_history", "get_schedules",
    "get_clean_score_raw", "get_schedules_raw", "create_schedules",
    "update_schedules", "delete_schedule", "get_dnd_settings",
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
        ("update_schedules", ("h1", "s1", []), ("h1", "s1", [])),
        ("set_dnd_settings", ("h1", {"on": 1}), ("h1", {"on": 1})),
        ("get_map_region_names", ("MAP-1", "V1"), ("MAP-1", "V1")),
        ("get_map_region_ids", ("MAP-1", "V1"), ("MAP-1", "V1")),
        ("get_map_geojson_link", ("MAP-1", "V1"), ("MAP-1", "V1")),
        ("download_map_bundle", ("https://example.invalid/b",), ("https://example.invalid/b",)),
        ("get_favorites", (), ()),
        ("get_favorites_raw", (), ()),
        ("get_schedules_raw", ("h1",), ("h1",)),
        ("create_schedules", ("h1", []), ("h1", [])),
        ("delete_schedule", ("h1", "s1"), ("h1", "s1")),
        ("get_dnd_settings", ("h1",), ("h1",)),
        ("get_clean_score_raw", ("MAP-1",), ("MAP-1",)),
    ],
)
async def test_each_call_reaches_the_client_with_this_robots_id(name, args, sent):
    client = MagicMock()
    setattr(client, name, AsyncMock(return_value=[]))

    await getattr(PrimeRest(client, BLID), name)(*args)

    getattr(client, name).assert_awaited_once_with(*sent)


def test_it_offers_every_deprecated_name():
    """The robot's names, so a call site moves by changing its receiver."""
    assert DEPRECATED <= set(dir(PrimeRest))


def test_none_without_one():
    assert prime_rest(object()) is None


def test_no_module_calls_them_on_the_robot():
    """THE MOVE IS COMPLETE: no call of a deprecated name on anything
    named after the robot, outside this adapter. A mocked robot never
    warns, so the warnings filter alone could not see one come back."""
    found = []
    for path in sorted(pathlib.Path("custom_components/roomba_plus").glob("*.py")):
        if path.name == "prime_rest.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in DEPRECATED
                and "robot" in ast.unparse(node.func.value)
            ):
                found.append(f"{path.name}:{node.lineno} {ast.unparse(node.func)}")
    assert found == []


def test_the_librarys_deprecation_is_an_error_here():
    """pyproject.toml turns roombapy-prime's 1.0 deprecations into
    failures, so a real PrimeRobot passthrough cannot creep back."""
    from roombapy_prime._deprecation import warn_deprecated

    with pytest.raises(DeprecationWarning):
        warn_deprecated("PrimeRobot.x()", "use y", stacklevel=1)
