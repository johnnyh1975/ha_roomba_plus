"""Tests for mission_flow.py: who hears of a mission's start and end."""

from __future__ import annotations

import logging

from custom_components.roomba_plus.mission_flow import MissionEnded, MissionFlow, MissionStarted

STARTED = MissionStarted(
    start_ts=1796730000, initiator="rmtApp", scope="rooms", rooms=("Kitchen",), mission_number=7,
)
ENDED = MissionEnded(start_ts=1796730000, phase="charge", result_override=None)


def test_every_listener_hears_each_decision_in_order():
    flow = MissionFlow()
    first, second = [], []
    flow.add_listener(first.append)
    flow.add_listener(second.append)
    flow.announce(STARTED)
    flow.announce(ENDED)
    assert first == second == [STARTED, ENDED]


def test_a_removed_listener_hears_nothing_more():
    flow = MissionFlow()
    heard = []
    remove = flow.add_listener(heard.append)
    flow.announce(STARTED)
    remove()
    remove()
    flow.announce(ENDED)
    assert heard == [STARTED]


def test_a_failing_listener_does_not_silence_the_others(caplog):
    """The mission's own bookkeeping must not depend on a listener."""
    flow = MissionFlow()
    heard = []

    def _fails(_event):
        raise RuntimeError("listener")

    flow.add_listener(_fails)
    flow.add_listener(heard.append)
    with caplog.at_level(logging.ERROR):
        flow.announce(ENDED)
    assert heard == [ENDED]
    assert "MissionEnded" in caplog.text


def test_in_mission_follows_the_state():
    flow = MissionFlow()
    assert flow.in_mission is False
    flow.state.had_cleaning_phase = True
    assert flow.in_mission is True


class TestAMissionKeptForARestart:
    """4.9-1: what a mission needs after Home Assistant restarts in it."""

    @staticmethod
    def _entry(hass):
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        entry = MockConfigEntry(domain="roomba_plus", entry_id="entry-1")
        entry.add_to_hass(hass)
        return entry

    async def _kept(self, hass, **state) -> MissionFlow:
        entry = self._entry(hass)
        flow = MissionFlow()
        await flow.async_load(hass, entry)
        for name, value in state.items():
            setattr(flow.state, name, value)
        flow.keep({"number": 7, "start": 56, "last": 40, "recharged": False})
        await hass.async_block_till_done()
        again = MissionFlow()
        await again.async_load(hass, entry)
        return again

    async def test_it_comes_back_after_a_restart(self, hass):
        import time

        again = await self._kept(
            hass, mission_start_ts=1796730000, start_initiator="schedule",
            current_mission_zones=["Kitchen"], recharge_min_accumulator=12,
            charge_stretch_started=time.time() - 600, charge_stretch_recharging=True,
            # Not further back than the machine has run (its monotonic
            # clock started with it).
            stuck_cleared_ts=time.monotonic() - min(100.0, time.monotonic() / 2),
        )
        kept = again.resumable(1796730000)
        assert kept is not None
        battery = again.restore(kept)
        st = again.state
        assert (st.start_initiator, st.current_mission_zones, st.recharge_min_accumulator) == (
            "schedule", ["Kitchen"], 12,
        )
        assert battery == {"number": 7, "start": 56, "last": 40, "recharged": False}
        # The recharge under way, on the wall clock (a reboot of the host
        # starts the monotonic one again; review, S1).
        assert st.charge_stretch_recharging is True
        assert 598 <= time.time() - st.charge_stretch_started <= 602
        # The robot freed after a stuck, as long ago as before, on the
        # new monotonic clock (review, S3).
        ago = min(100.0, (time.monotonic() - 1) / 2)
        assert ago - 3 <= time.monotonic() - st.stuck_cleared_ts <= ago + 3

    async def test_not_for_another_mission(self, hass):
        again = await self._kept(hass, mission_start_ts=1796730000)
        assert again.resumable(1796739999) is None
        assert again.resumable(0) is None

    async def test_not_without_a_start_time(self, hass):
        """A robot that reports no start time cannot tell its missions
        apart, so none is carried on (review, C6)."""
        again = await self._kept(hass, mission_start_ts=0)
        assert again.resumable(0) is None

    async def test_by_the_start_time_the_robot_reports_now(self, hass):
        """A Combo Essential moves its start time 14 s in (review, S2)."""
        again = await self._kept(hass, mission_start_ts=1796730000, robot_start_ts=1796730014)
        assert again.resumable(1796730014) is not None
        assert again.resumable(1796730000) is not None

    async def test_not_a_day_later(self, hass, monkeypatch):
        import time

        from custom_components.roomba_plus import mission_flow

        again = await self._kept(hass, mission_start_ts=1796730000)
        later = time.time() + mission_flow.RESUME_MAX_AGE_SEC + 1
        monkeypatch.setattr(mission_flow.time, "time", lambda: later)
        assert again.resumable(1796730000) is None

    async def test_written_at_least_every_five_minutes(self, hass, monkeypatch):
        """While it runs unchanged, so the last write says when Home
        Assistant last saw it running (C8)."""
        import time

        from custom_components.roomba_plus import mission_flow

        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        flow.state.mission_start_ts = 1796730000
        flow.keep(None)
        first = flow.kept["saved_at"]
        flow.keep(None)
        assert flow.kept["saved_at"] == first
        later = time.time() + mission_flow.KEEP_HEARTBEAT_SEC + 1
        monkeypatch.setattr(mission_flow.time, "time", lambda: later)
        flow.keep(None)
        assert flow.kept["saved_at"] == later

    async def test_a_mission_over_is_found_by_its_number(self, hass):
        """A 600-series clears its start time once the mission is over;
        its mission number is the kept one or the next (C8)."""
        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        flow.state.mission_start_ts = 1796730000
        flow.keep({"number": 320, "start": 100, "last": 100, "recharged": False})
        assert flow.resumable(0, 321, over=True) is not None
        assert flow.resumable(0, 320, over=True) is not None
        assert flow.resumable(0, 322, over=True) is None
        assert flow.resumable(0, 321) is None

    async def test_forgotten_once_it_ends(self, hass):
        entry = self._entry(hass)
        flow = MissionFlow()
        await flow.async_load(hass, entry)
        flow.state.mission_start_ts = 1796730000
        flow.keep(None)
        flow.forget()
        await hass.async_block_till_done()
        again = MissionFlow()
        await again.async_load(hass, entry)
        assert again.resumable(1796730000) is None
