"""The rooms that a schedule is given, by the action or in the text of a calendar event."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import ServiceValidationError
from hypothesis import given, strategies as st
from roombapy_prime.models import Room, Schedule

from custom_components.roomba_plus import schedule_actions, schedule_rooms
from tests.classic_schedules import SchedulingRobot, quick_robot  # noqa: F401
from tests.replay import Replay, smart_map

BLID = "0123456789ABCDEF"


def _home(monkeypatch, rooms, zones=None, bare_map=None):
    backend = SimpleNamespace(
        bare_map=bare_map, available_rooms=AsyncMock(return_value=rooms),
        zones_by_name=AsyncMock(return_value=zones or {}))
    monkeypatch.setattr(
        "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend", lambda *_a: backend)
    return backend


def _room(ref):
    map_id, local = ref.split("/")
    return Room(local.removeprefix("zid_"), None, local.startswith("zid_"), map_id, None)


ROOMS = {"Kids/Guest": "map1/5", "Hall": "map1/7"}


@pytest.mark.parametrize(("asked", "found"), [
    ("Kids/Guest", "map1/5"), (" hall ", "map1/7"), ("map1/9", "map1/9"), ("map1/zid_7", "map1/zid_7"),
    ("Sofa", "map1/zid_7"),
])
async def test_a_name_wins_over_an_id_and_an_id_needs_no_name(monkeypatch, asked, found):
    _home(monkeypatch, ROOMS, {"Sofa": "map1/zid_7"})
    assert await schedule_rooms.async_find(None, None, [asked], None) == {asked.strip(): _room(found)}


@pytest.mark.parametrize("asked", ["foo/bar", "Attic", "12"])
async def test_what_nobody_knows_is_refused_by_name(monkeypatch, asked):
    """A number alone is no room either, where no map says whose."""
    _home(monkeypatch, ROOMS)
    with pytest.raises(ServiceValidationError) as refused:
        await schedule_rooms.async_find(None, None, [asked, "Hall"], None)
    assert refused.value.translation_placeholders == {"rooms": asked, "known": "Hall, Kids/Guest"}


@pytest.mark.parametrize(("asked", "asks_for"), [("Hall", "map2"), ("map1/7", "map1")])
async def test_names_are_looked_up_on_the_schedules_map(monkeypatch, asked, asks_for):
    backend = _home(monkeypatch, ROOMS)
    await schedule_rooms.async_find(None, None, [asked], Schedule(rooms=[_room("map2/5")]))
    backend.available_rooms.assert_awaited_once_with(asks_for)


@given(st.lists(st.tuples(st.sampled_from(["map1", "map2"]), st.booleans(), st.integers(1, 99)),
                min_size=1, unique=True))
def test_every_id_that_a_schedule_shows_finds_its_room(rooms):
    """`map/zid_3`, `zid_3` and `3`: where a number is two, it is the room."""
    held = [Room(str(number), "a name", is_zone, map_id, None) for map_id, is_zone, number in rooms]
    found = schedule_rooms._by_id(Schedule(rooms=held))
    for one in held:
        local = f"{'zid_' if one.is_zone else ''}{one.room_id}"
        assert found[f"{one.map_id}/{local}"] == _room(f"{one.map_id}/{local}")
        assert found[local].is_zone is one.is_zone
        if not one.is_zone:
            assert not found[one.room_id].is_zone


@pytest.mark.parametrize(("summary", "more", "found"), [
    ("Cleaning: Hall", "", ["Hall"]), ("Morning", "", None), ("Morning", "hall, sofa", ["Hall", "Sofa"]),
    ("", "", None),
])
async def test_the_rooms_an_event_names(monkeypatch, summary, more, found):
    _home(monkeypatch, ROOMS, {"Sofa": "map1/zid_7"})
    assert await schedule_rooms.async_named_in(None, None, summary, f"{summary} {more}") == found


@pytest.mark.parametrize(("summary", "key"), [
    ("Cleaning: Haal", "calendar_room_not_found"), ("Bathroom", "schedule_change_rejected"),
])
async def test_an_event_that_names_no_room_or_two(monkeypatch, summary, key):
    _home(monkeypatch, {"Bathroom": "map1/1", "Bathroom (2)": "map2/2"})
    with pytest.raises(ServiceValidationError) as refused:
        await schedule_rooms.async_named_in(None, None, summary, summary)
    assert refused.value.translation_key == key


@pytest.mark.usefixtures("quick_robot", "enable_custom_integrations")
async def test_rooms_changed_in_a_schedule_reach_the_robot(hass, monkeypatch):
    """With the real list of rooms, from the action to the message that the robot gets: the room
    that stays keeps what the iRobot app set, with the new passes and gentle mode over it."""
    robot = SchedulingRobot(BLID)
    replay = Replay(hass, monkeypatch, blid=BLID)
    entry = await replay.setup(
        {"cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0, "nMssn": 5},
         "sku": "i755840", "batPct": 100, "cap": {"pmaps": 4}, "pmaps": [{"map-1": "260918T160000"}],
         "noAutoPasses": False, "twoPass": False, "cleanSchedule2": []}, robot=robot,
        cloud_pmaps=smart_map("map-1", [("3", "Foyer", 600), ("2", "Primary Bedroom", 600)]),
    )
    try:
        made = await schedule_actions.async_create(hass, entry, {
            "days": ["mon"], "time": dt.time(9, 0), "rooms": ["Foyer"]})
        assert made["confirmed"] is True and [one["name"] for one in made["rooms"]] == ["Foyer"]
        ((stored,),) = [robot.sent[-1][1]]
        assert [one["region_id"] for one in stored["cmd"]["regions"]] == ["3"]

        app = {"noAutoPasses": True, "twoPass": True, "operatingMode": 2, "gentleMode": 0}
        stored["cmd"]["regions"] = [
            {"region_id": "3", "type": "rid", "params": app},
            {"region_id": "2", "type": "zid", "params": {"operatingMode": 6}},
        ]
        robot.report({"cleanSchedule2": [stored]})
        await schedule_actions.async_update(hass, entry, {
            "rooms": ["Primary Bedroom", "Foyer"],
            "room_passes": [{"name": "Foyer", "two_pass": False, "gentle": True}]}, "mon")
        ((stored,),) = [robot.sent[-1][1]]
        bedroom, foyer = stored["cmd"]["regions"]
        assert (foyer["region_id"], foyer["params"]) == (
            "3", {"noAutoPasses": True, "twoPass": False, "operatingMode": 2, "gentleMode": 1})
        assert (bedroom["region_id"], bedroom["type"]) == ("2", "rid"), "zone 2 is not room 2"
    finally:
        await replay.unload()
