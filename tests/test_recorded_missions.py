"""Field missions from discussion #286, played through the real setup.

WHY. 4.9 rebuilds how Roomba+ follows a Classic mission (4.9-1). Each
recording here is a mission as a robot reported it, message by message
(`tests/fixtures/recordings`, mission ids, the dock id and favorite ids
replaced). The rebuild has to decide as these tests expect, before and
after.

WHERE THE EXPECTATIONS COME FROM. From the field, not from a run of the
current code: what the tester described and what the robot itself
reported -- its phases, its `rechrgTm`, its mission number, the
`initiator` of each start. Where today's code decides otherwise, the
test is marked `xfail(strict=True)` with the reason; when a fix makes it
pass, the strict mark fails the run, and the mark comes off.

THE END OF A RECORDING. Several end a fraction of a second after the
robot reported `cycle: none`, before it said anything again. A robot
repeats its state while it charges, so `_play` sends the last
`cleanMissionStatus` three more times, 30 s apart; that is the only
message here a robot did not send.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.replay import Replay

RECORDINGS = Path(__file__).parent / "fixtures" / "recordings"

#: Known gaps, found by playing the recordings (8.12.).
RECHARGE_NOT_COUNTED = (
    "4.9-1: a recharge in the middle of a mission is not counted. These "
    "robots report `rechrgM: 0` throughout, which the counter takes as a "
    "value, and they charge in phase `charge` after `hmMidMsn` (the drive "
    "home), which is the phase it times."
)
LAST_ROOM_NEVER_COMPLETED = (
    "4.9-1: `room_completed` fires when the robot moves on to the next room; "
    "the last room of a mission never gets one."
)
RELOAD_RESTARTS_THE_MISSION = (
    "4.8.5: a Clean Base silent at setup answers when the robot docks to "
    "empty the bin; the entry reloads at once, and the reloaded entry "
    "reports the mission as started again."
)


class _Played:
    """What Home Assistant saw while a recording played."""

    def __init__(self) -> None:
        self.started: list[tuple[float, str | None]] = []
        self.completed: list[tuple[float, str | None]] = []
        self.rooms: list[str | None] = []
        self.records: list[dict[str, Any]] = []


async def _play(hass: Any, monkeypatch: pytest.MonkeyPatch, name: str) -> _Played:
    recording = json.loads((RECORDINGS / name).read_text(encoding="utf-8"))
    played = _Played()
    replay = Replay(hass, monkeypatch)
    bus = hass.bus
    bus.async_listen("roomba_plus_mission_started", lambda e: played.started.append(
        (replay.elapsed, e.data.get("initiator"))))
    bus.async_listen("roomba_plus_mission_completed", lambda e: played.completed.append(
        (replay.elapsed, e.data.get("result"))))
    bus.async_listen("roomba_plus_room_completed", lambda e: played.rooms.append(
        e.data.get("room_name")))
    entry = await replay.setup_from(recording)
    last = None
    for message in recording["messages"]:
        await replay.at(float(message["t"]), message["reported"])
        if "cleanMissionStatus" in message["reported"]:
            last = message["reported"]["cleanMissionStatus"]
    end = float(recording["messages"][-1]["t"])
    for repeat in (1, 2, 3):
        await replay.at(end + 30 * repeat, {"cleanMissionStatus": last})
    store = entry.runtime_data.mission_store
    played.records = [dict(r) for r in (store.records if store else [])]
    await replay.unload()
    return played


def _one_mission(played: _Played, initiator: str, result: str) -> dict[str, Any]:
    assert [i for _t, i in played.started] == [initiator]
    assert [r for _t, r in played.completed] == [result]
    (record,) = played.records
    assert record["result"] == result
    assert record["initiator"] == initiator
    return record


class TestAPlainDock:
    """@azeiop's i7 on a plain dock, both missions from an app favorite
    that names no map."""

    @pytest.mark.asyncio
    async def test_a_floor_without_a_dock(self, hass, monkeypatch, enable_custom_integrations):
        """Upstairs: hmPostMsn, then `stop` -- there is no dock to reach."""
        played = await _play(hass, monkeypatch, "classic_i7_app_favorite_no_map_no_dock.json")
        record = _one_mission(played, "rmtApp", "completed")
        assert record["duration_min"] == 31
        assert record["battery_recharged"] is False

    @pytest.mark.asyncio
    async def test_a_recharge_and_a_bin_full_return(self, hass, monkeypatch, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json")
        record = _one_mission(played, "rmtApp", "completed")
        assert record["duration_min"] == 147

    @pytest.mark.xfail(strict=True, reason=RECHARGE_NOT_COUNTED)
    @pytest.mark.asyncio
    async def test_the_recharge_is_counted(self, hass, monkeypatch, enable_custom_integrations):
        """`charge` from 2531 s to 5902 s, `rechrgTm` set: 56 minutes."""
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json")
        (record,) = played.records
        assert record["battery_recharged"] is True
        assert record["recharge_min"] == pytest.approx(56, abs=2)


class TestACleanBase:

    @pytest.mark.asyncio
    async def test_a_scheduled_run(self, hass, monkeypatch, enable_custom_integrations):
        """@djdelorie's j7+: four rooms on a schedule, the bin emptied."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json")
        record = _one_mission(played, "schedule", "completed")
        assert record["last_cleaned_rooms"] == ["Room 13", "Room 9", "Room 12", "Room 2"]
        assert played.rooms[:3] == ["Room 13", "Room 9", "Room 12"]

    @pytest.mark.xfail(strict=True, reason=LAST_ROOM_NEVER_COMPLETED)
    @pytest.mark.asyncio
    async def test_every_room_completes(self, hass, monkeypatch, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json")
        assert played.rooms == ["Room 13", "Room 9", "Room 12", "Room 2"]

    @pytest.mark.asyncio
    async def test_a_room_from_the_app(self, hass, monkeypatch, enable_custom_integrations):
        """@nareso's j7+: one region from the app."""
        played = await _play(hass, monkeypatch, "classic_j7_zone_app.json")
        record = _one_mission(played, "rmtApp", "completed")
        assert record["last_cleaned_rooms"] == ["Room 22"]

    @pytest.mark.asyncio
    async def test_a_recharge_then_the_rest(self, hass, monkeypatch, enable_custom_integrations):
        """@msva17's J7+, recorded from the drive home to recharge."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_recharge_evac.json")
        record = _one_mission(played, "localApp", "completed")
        assert record["duration_min"] == 70

    @pytest.mark.xfail(strict=True, reason=RECHARGE_NOT_COUNTED)
    @pytest.mark.asyncio
    async def test_its_recharge_is_counted(self, hass, monkeypatch, enable_custom_integrations):
        """`charge` from 279 s to 2844 s, `rechrgTm` set: 43 minutes."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_recharge_evac.json")
        (record,) = played.records
        assert record["recharge_min"] == pytest.approx(43, abs=2)

    @pytest.mark.asyncio
    async def test_three_bin_full_returns_and_a_recharge(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """@msva17's J9+: the Clean Base empties the bin three times in
        the mission and once at its end (the #283 case)."""
        played = await _play(hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json")
        record = _one_mission(played, "localApp", "completed")
        assert record["duration_min"] == 98

    @pytest.mark.xfail(strict=True, reason=RECHARGE_NOT_COUNTED)
    @pytest.mark.asyncio
    async def test_the_j9_recharge_is_counted(self, hass, monkeypatch, enable_custom_integrations):
        """`charge` with `rechrgTm` from 2531 s to 5129 s: 43 minutes."""
        played = await _play(hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json")
        (record,) = played.records
        assert record["recharge_min"] == pytest.approx(43, abs=2)

    @pytest.mark.asyncio
    async def test_stuck_then_a_manual_empty(self, hass, monkeypatch, enable_custom_integrations):
        """@charchess's j7+: error 1010 on the way home at 6 %, then put on
        the dock by hand. The button press is a mission of its own
        (`initiator: manual`) and leaves the failed one as it was."""
        played = await _play(hass, monkeypatch, "classic_j7_stuck_then_manual_evac.json")
        assert [i for _t, i in played.started] == ["localApp", "manual"]
        assert [r for _t, r in played.completed] == ["stuck_and_abandoned", "completed"]
        failed, manual = played.records
        assert (failed["result"], failed["error_code"]) == ("stuck_and_abandoned", 1010)
        assert manual["initiator"] == "manual"


class TestASilentCleanBase:
    """@chebedewel's J7+: two rooms from Home Assistant. The Clean Base
    reported every value empty at setup and answered at the bin run."""

    @pytest.mark.asyncio
    async def test_the_mission_completes(self, hass, monkeypatch, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_evac.json")
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record["last_cleaned_rooms"] == ["Room 7", "Room 8"]

    @pytest.mark.xfail(strict=True, reason=RELOAD_RESTARTS_THE_MISSION)
    @pytest.mark.asyncio
    async def test_it_starts_once(self, hass, monkeypatch, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_evac.json")
        assert [i for _t, i in played.started] == ["localApp"]
