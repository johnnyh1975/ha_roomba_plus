"""Tests for mission_counters.py: the robot's own count of a mission (#339)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.roomba_plus.mission_counters import COUNTERS_WAIT_SEC, MissionCounters
from tests.replay import EPOCH, Replay, smart_map
from tests.mission_records import cloud_missions
from custom_components.roomba_plus.robot_counters import MissionCounts


def _counts(number: int, ok: int, cancelled: int, failed: int) -> dict[str, int]:
    return {"nMssn": number, "nMssnOk": ok, "nMssnC": cancelled, "nMssnF": failed}


def _read(counts: dict[str, int]) -> MissionCounts:
    return MissionCounts.of({"bbmssn": counts})


BEFORE = _counts(943, 785, 77, 80)


class TestFinished:
    @pytest.mark.parametrize(("after", "finished"), [
        (_counts(944, 786, 77, 80), True),
        (_counts(944, 785, 78, 80), False),
        (_counts(944, 785, 77, 81), False),
        (_counts(944, 785, 77, 80), None),
        (_counts(944, 786, 77, 81), None),
        # A mission in between was not heard.
        (_counts(945, 786, 77, 81), None),
    ])
    def test_the_counter_that_moved(self, after, finished):
        counters = MissionCounters()
        counters.note(_read(BEFORE))
        counters.note(_read(after))
        assert counters.finished(after["nMssn"]) is finished

    def test_not_from_the_mission_before(self):
        """A 600-series counts a mission minutes later, in the next one."""
        counters = MissionCounters()
        counters.note(_read(BEFORE))
        counters.note(_read(_counts(944, 785, 77, 81)))
        assert counters.finished(945) is None

    def test_a_robot_without_all_counters_says_nothing(self):
        """A Combo Essential has no `nMssnOk`."""
        counters = MissionCounters()
        for number in (450, 451):
            counters.note(MissionCounts(total=number, cancelled=12, failed=92))
        assert counters.finished(451) is None
        assert not counters.may_come(452)


class TestAPausedMissionGivenUp:
    """@BookCatKid's j7: paused after ten seconds, given up by the robot
    after 90 minutes. The times, phases and counters are the ones in #337
    and #339; the message shape is the j7+ recordings'."""

    async def _play(
        self, hass: Any, monkeypatch: Any, after: dict[str, int] | None,
    ) -> tuple[Replay, list[str], Any]:
        start = int(EPOCH)

        def status(cycle: str, phase: str, number: int = 944) -> dict[str, Any]:
            return {"cleanMissionStatus": {
                "cycle": cycle, "phase": phase, "error": 0, "notReady": 0,
                "mssnStrtTm": start, "nMssn": number, "initiator": "schedule"}}

        results: list[str] = []
        hass.bus.async_listen(
            "roomba_plus_mission_completed", lambda e: results.append(e.data["result"]))
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({
            **status("none", "charge", 943), "bbmssn": BEFORE,
            "bbrun": {"nStuck": 5, "nPicks": 5}, "batPct": 100, "sku": "j715020",
            "softwareVer": "lewis+24.29.3", "pmaps": [{"map-1": "260918T160000"}],
        }, cloud_pmaps=smart_map("map-1", [("1", "Kitchen", 600)]))
        await replay.at(1, status("clean", "run"))
        await replay.at(11, status("clean", "stop"))
        await replay.at(5411, status("clean", "run"))
        timer = entry.runtime_data.mission_timer_store
        assert timer.standing_sec == 5400
        await replay.at(5422, status("none", "stop"))
        assert results == [], "the robot has not said yet"
        if after is not None:
            await replay.at(5422.2, {"bbmssn": after})
        return replay, results, entry

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("after", "result"), [
        (_counts(944, 785, 77, 81), "cancelled"),
        (_counts(944, 786, 77, 80), "completed"),
    ])
    async def test_the_robots_count_decides(
        self, hass, monkeypatch, enable_custom_integrations, after, result,
    ):
        replay, results, entry = await self._play(hass, monkeypatch, after)
        assert results == [result]
        (record,) = entry.runtime_data.mission_store.records
        assert (record.result, record.duration_min) == (result, 90)
        await replay.unload()

    @pytest.mark.asyncio
    async def test_a_robot_that_does_not_say_is_not_waited_for_long(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        replay, results, _entry = await self._play(hass, monkeypatch, None)
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(days=365, seconds=COUNTERS_WAIT_SEC + 1))
        await hass.async_block_till_done()
        assert results == ["completed"]
        await replay.unload()

    @pytest.mark.asyncio
    async def test_an_unload_while_waiting_keeps_the_mission(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        replay, results, entry = await self._play(hass, monkeypatch, None)
        store = entry.runtime_data.mission_store
        await replay.unload()
        assert results == ["completed"]
        assert len(store.records) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("after", [None, _counts(944, 785, 77, 81)])
    async def test_a_late_run_while_waiting_is_the_same_mission(
        self, hass, monkeypatch, enable_custom_integrations, after,
    ):
        """The robot repeats `run` under the same start before its counters
        are there: one mission and one event, not two."""
        replay, results, entry = await self._play(hass, monkeypatch, None)
        start = int(EPOCH)
        for at, cycle, phase in ((5424, "clean", "run"), (5425, "none", "stop")):
            await replay.at(at, {"cleanMissionStatus": {
                "cycle": cycle, "phase": phase, "error": 0, "notReady": 0,
                "mssnStrtTm": start, "nMssn": 944, "initiator": "schedule"}})
        if after is not None:
            await replay.at(5425.2, {"bbmssn": after})
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(days=365, seconds=COUNTERS_WAIT_SEC + 1))
        await hass.async_block_till_done()
        assert results == ["completed" if after is None else "cancelled"]
        assert len(entry.runtime_data.mission_store.records) == 1
        assert entry.runtime_data.ended_missions_waiting == set()
        await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("counted_first", [True, False])
    async def test_the_cloud_corrects_what_the_count_decided(
        self, hass, monkeypatch, enable_custom_integrations, counted_first,
    ):
        """The counters say not finished; the cloud then says why."""
        start = int(EPOCH)

        def status(cycle: str, phase: str, number: int = 944) -> dict[str, Any]:
            return {"cleanMissionStatus": {
                "cycle": cycle, "phase": phase, "error": 0, "notReady": 0, "sqft": 300,
                "mssnStrtTm": start, "nMssn": number, "initiator": "schedule"}}

        failed = {"bbmssn": _counts(944, 785, 77, 81)}
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({
            **status("none", "charge", 943), "bbmssn": BEFORE,
            "bbrun": {"nStuck": 5, "nPicks": 5}, "batPct": 100, "sku": "j715020",
            "softwareVer": "lewis+24.29.3", "pmaps": [{"map-1": "260918T160000"}],
        }, cloud_pmaps=smart_map("map-1", [("1", "Kitchen", 600)]))
        await replay.at(1, status("clean", "run"))
        if counted_first:
            await replay.at(3599, failed)
        await replay.at(3600, status("none", "stop"))
        await replay.at(3600.2, failed)
        store = entry.runtime_data.mission_store
        assert [r.result for r in store.records] == ["cancelled"]
        store.backfill_from_cloud(cloud_missions([{
            "startTime": start, "timestamp": start + 3600, "done": "bat",
            "done_raw": "bat", "pauseId": 0, "runM": 55, "sqft": 300, "durationM": 60}]))
        assert [r.result for r in store.records] == ["error"]
        await replay.unload()
