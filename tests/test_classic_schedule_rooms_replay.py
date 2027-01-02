"""Rule 11 for room-targeted Classic schedules.

The schedule writer builds its region command through the one tested path
`clean_room` uses -- the real `ClassicRoomCleaning`, resolving a real room
list. These tests stand the robot up for real with `tests/replay.py` and
`tests/fake_classic_robot.py`, feed it a cloud Smart Map, and let the
backend read that room list and build the command, rather than a hand-made
backend that could agree with a mistake.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest

from custom_components.roomba_plus import classic_schedule_actions as csa
from custom_components.roomba_plus.room_cleaning import (
    async_get_room_cleaning_backend,
)
from tests.fake_classic_robot import FakeClassicRobot
from tests.replay import Replay, smart_map

BLID = "0123456789ABCDEF"

#: A docked smart Classic robot: the `pmaps` cap and key make it a Smart
#: Map robot (ClassicRoomCleaning), `notReady: 0` keeps the map from
#: reading as updating, and auto passes are the robot's default.
REPORTED = {
    "cleanMissionStatus": {"cycle": "none", "phase": "charge", "notReady": 0, "nMssn": 5},
    "batPct": 100,
    "cap": {"pmaps": 4},
    "pmaps": [{"map-1": "260918T160000"}],
    "noAutoPasses": False,
    "twoPass": False,
}


async def _smart_classic(hass, monkeypatch):
    """A real smart Classic robot with Foyer (3) and Primary Bedroom (2)
    on its one map, set up through replay and the fake robot."""
    replay = Replay(hass, monkeypatch, blid=BLID)
    entry = await replay.setup(
        REPORTED,
        robot=FakeClassicRobot(BLID),
        cloud_pmaps=smart_map(
            "map-1", [("3", "Foyer", 600), ("2", "Primary Bedroom", 600)]
        ),
    )
    return replay, entry


@pytest.mark.asyncio
async def test_the_schedule_command_comes_from_the_real_room_list(
    hass, monkeypatch, caplog, enable_custom_integrations
):
    """The region command is built from the robot's actual cloud room
    list through the real backend: the rooms keep their order and gentle
    mode lands on the Foyer, the room that asked for it."""
    replay, entry = await _smart_classic(hass, monkeypatch)
    try:
        backend = async_get_room_cleaning_backend(entry, hass)
        assert backend is not None, "a smart Classic robot gets a room backend"
        available = await backend.available_rooms()
        assert "Foyer" in available and "Primary Bedroom" in available

        caplog.clear()
        with caplog.at_level("INFO"):
            cmd = await csa._room_cmd(
                hass,
                entry,
                {
                    "rooms": ["Foyer", "Primary Bedroom"],
                    "room_passes": [{"name": "Foyer", "gentle": True}],
                },
            )
        assert "clean_room:" not in caplog.text, "nothing starts, so nothing says so"
        assert cmd is not None
        ids = [r["region_id"] for r in cmd["regions"]]
        assert ids == ["3", "2"], f"rooms keep the order given; got {ids}"
        foyer, bedroom = cmd["regions"]
        assert foyer["params"].get("gentleMode") == 1, "gentle mode on the Foyer"
        assert "gentleMode" not in bedroom["params"], "none on the Primary Bedroom"
    finally:
        await replay.unload()


@pytest.mark.asyncio
async def test_an_option_naming_a_real_but_unscheduled_room_is_refused(
    hass, monkeypatch, enable_custom_integrations
):
    """Review S1, against the real room list: Primary Bedroom exists, but a
    Foyer-only schedule does not clean it, so an option for it is refused
    rather than dropped."""
    from homeassistant.exceptions import ServiceValidationError

    replay, entry = await _smart_classic(hass, monkeypatch)
    try:
        with pytest.raises(ServiceValidationError) as err:
            await csa._room_cmd(
                hass,
                entry,
                {
                    "rooms": ["Foyer"],
                    "room_passes": [{"name": "Primary Bedroom", "two_pass": True}],
                },
            )
        assert err.value.translation_key == "schedule_room_passes_unknown_room"
    finally:
        await replay.unload()


@pytest.mark.asyncio
async def test_a_staying_room_carries_its_whole_stored_params(
    hass, monkeypatch, enable_custom_integrations
):
    """Review U2.2 through the real backend: a kept room's stored params --
    a one-pass `noAutoPasses` and an `operatingMode` the app set -- survive
    an update, with only the newly named passes overlaid, while a new room
    keeps the freshly built command."""
    replay, entry = await _smart_classic(hass, monkeypatch)
    try:
        # The command as first built, to read the map and the Foyer's id as
        # the real backend stores it.
        base = await csa._room_cmd(hass, entry, {"rooms": ["Foyer", "Primary Bedroom"]})
        assert base is not None
        pmap = base["pmap_id"]
        foyer_region = base["regions"][0]
        stored = {
            (foyer_region["type"], foyer_region["region_id"]): {
                "noAutoPasses": True, "twoPass": False, "operatingMode": 2,
            }
        }
        cmd = await csa._room_cmd(
            hass,
            entry,
            {
                "rooms": ["Foyer", "Primary Bedroom"],
                "room_passes": [{"name": "Foyer", "two_pass": True}],
            },
            stored,
            pmap,
        )
        assert cmd is not None
        foyer, bedroom = cmd["regions"]
        assert foyer["params"]["operatingMode"] == 2, "the app setting is kept"
        assert foyer["params"]["twoPass"] is True, "the newly named passes win"
        assert "operatingMode" not in bedroom["params"], "a new room is built fresh"
        # Beside automatic passes the number would not count.
        assert foyer["params"]["noAutoPasses"] is True
        assert bedroom["params"]["noAutoPasses"] is False, "nothing named: the robot's own"
        one = await csa._room_cmd(
            hass, entry,
            {"rooms": ["Foyer"], "room_passes": [{"name": "Foyer", "two_pass": False}]},
            stored, pmap,
        )
        assert one is not None
        assert one["regions"][0]["params"] == {
            "noAutoPasses": True, "twoPass": False, "operatingMode": 2,
        }, "one pass is not automatic"
    finally:
        await replay.unload()


class _KeepsItsSchedule(FakeClassicRobot):
    """Reports a written schedule back as it was sent. What a robot stores
    of it no recording shows, so this belongs to the test."""

    def __init__(self, blid: str) -> None:
        super().__init__(blid)
        self.written: list[dict] = []

    async def publish(self, topic: str, payload: str) -> None:
        await super().publish(topic, payload)
        if topic == "delta":
            state = json.loads(payload)["state"]
            self.written.append(state)
            asyncio.get_running_loop().call_soon(self.report, state)


@pytest.mark.asyncio
async def test_rooms_changed_in_a_schedule_reach_the_robot(
    hass, monkeypatch, enable_custom_integrations
):
    """Create and update from the action to the message the robot gets: the
    room that stays keeps what the iRobot app set, with the new passes and
    gentle mode over it, and a zone keeps its own settings."""
    robot = _KeepsItsSchedule(BLID)
    replay = Replay(hass, monkeypatch, blid=BLID)
    entry = await replay.setup(
        {**REPORTED, "cleanSchedule2": []}, robot=robot,
        cloud_pmaps=smart_map("map-1", [("3", "Foyer", 600), ("2", "Primary Bedroom", 600)]),
    )
    try:
        made = await csa.async_create(hass, entry, {
            "days": ["mon"], "time": dt.time(9, 0), "rooms": ["Foyer"],
        })
        assert made["confirmed"] is True
        [stored] = robot.written[-1]["cleanSchedule2"]
        assert [r["region_id"] for r in stored["cmd"]["regions"]] == ["3"]

        app = {"noAutoPasses": True, "twoPass": True, "operatingMode": 2, "gentleMode": 0}
        stored["cmd"]["regions"] = [
            {"region_id": "3", "type": "rid", "params": app},
            {"region_id": "2", "type": "zid", "params": {"operatingMode": 6}},
        ]
        robot.report({"cleanSchedule2": [stored]})
        await csa.async_update(hass, entry, {
            "schedule_id": "mon", "rooms": ["Primary Bedroom", "Foyer"],
            "room_passes": [{"name": "Foyer", "two_pass": False, "gentle": True}],
        })
        [stored] = robot.written[-1]["cleanSchedule2"]
        bedroom, foyer = stored["cmd"]["regions"]
        assert (foyer["region_id"], foyer["params"]) == (
            "3", {"noAutoPasses": True, "twoPass": False, "operatingMode": 2, "gentleMode": 1},
        )
        assert "operatingMode" not in bedroom["params"], "zone 2 is not room 2"
        assert stored["start"] == {"day": [1], "hour": 9, "min": 0}
    finally:
        await replay.unload()
