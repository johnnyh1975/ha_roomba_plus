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

    # From the first mutmut round (docs/MUTATION_TESTING.md).

    async def test_what_the_last_release_wrote_is_read(self, hass, hass_storage):
        """The file as 4.9.0b7 writes it, version 1: a mission running
        through the update to the next release is carried on."""
        import time

        hass_storage["roomba_plus_mission_flow_entry-1"] = {
            "version": 1, "minor_version": 1, "key": "roomba_plus_mission_flow_entry-1",
            "data": {"mission": {"mission_start_ts": 1796730000, "saved_at": time.time()}},
        }
        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        assert flow.resumable(1796730000) is not None

    async def test_a_kept_mission_that_is_no_object_is_dropped(self, hass, hass_storage):
        hass_storage["roomba_plus_mission_flow_entry-1"] = {
            "version": 1, "minor_version": 1, "key": "roomba_plus_mission_flow_entry-1",
            "data": {"mission": ["not", "a", "mission"]},
        }
        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        assert flow.kept is None

    async def test_a_battery_that_is_no_object_is_no_number(self, hass, hass_storage):
        import time

        hass_storage["roomba_plus_mission_flow_entry-1"] = {
            "version": 1, "minor_version": 1, "key": "roomba_plus_mission_flow_entry-1",
            "data": {"mission": {"mission_start_ts": 1, "battery": "7", "saved_at": time.time()}},
        }
        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        assert flow.resumable(0, 7, over=True) is None

    async def test_no_stuck_before_the_restart_no_stuck_after(self, hass):
        again = await self._kept(hass, mission_start_ts=1796730000, stuck_cleared_ts=0.0)
        again.restore(again.resumable(1796730000))
        assert again.state.stuck_cleared_ts == 0.0

    async def test_a_change_is_written_at_once(self, hass):
        """Not only every five minutes: a recharge or a freed robot is
        kept the moment it happens."""
        import time

        flow = MissionFlow()
        await flow.async_load(hass, self._entry(hass))
        flow.state.mission_start_ts = 1796730000
        flow.keep(None)
        flow.state.recharge_min_accumulator = 5
        flow.keep(None)
        assert flow.kept["recharge_min_accumulator"] == 5
        flow.state.stuck_cleared_ts = time.monotonic()
        flow.keep(None)
        assert flow.kept["stuck_cleared_at"] > 0

    async def test_still_resumed_at_exactly_a_day(self, hass, monkeypatch):
        """Older than RESUME_MAX_AGE_SEC is not resumed; exactly that old
        still is."""
        from custom_components.roomba_plus import mission_flow

        again = await self._kept(hass, mission_start_ts=1796730000)
        saved = again.kept["saved_at"]
        monkeypatch.setattr(mission_flow.time, "time", lambda: saved + mission_flow.RESUME_MAX_AGE_SEC)
        assert again.resumable(1796730000) is not None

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


# ── Generated missions (Hypothesis) ─────────────────────────────────────
#
# Missions made up from the moves the Classic recordings show
# (tests/fixtures/recordings): a start from the dock, then any of a stuck
# robot freed, a recharge mid-mission, an evacuation, a pause and resume,
# and an end either way a robot ends one -- home by itself, or stopped
# and sent home. Each example plays them through a freshly set up entry
# (tests/replay.py: the real setup and roombapy client) and checks what
# the entry's MissionFlow announced. A Hypothesis state machine with a
# Home Assistant of its own per example was not used: in this suite a
# second Home Assistant per test broke the event loop of later tests
# (test_outline_store.py).

import os  # noqa: E402
from datetime import datetime  # noqa: E402

import pytest  # noqa: E402
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

_MOVES = ("stuck", "recharge", "evac", "pause")
_mission = st.tuples(
    st.lists(st.sampled_from(_MOVES), max_size=4),
    st.sampled_from(("home", "sent_home")),
)
#: A few dozen per push; the nightly profile plays two thousand.
_EXAMPLES = 2000 if os.environ.get("HYPOTHESIS_PROFILE") == "nightly" else 25


class _Robot:
    """Sends a mission's messages on the replay's clock."""

    def __init__(self, replay, freezer, status) -> None:
        self.replay, self.freezer = replay, freezer
        self.status = dict(status)
        self.t = 0.0

    async def say(self, after: float, **change) -> None:
        self.t += after
        self.status.update(change)
        await self.replay.run_timers_until(self.t, self.freezer)
        await self.replay.at(self.t, {"cleanMissionStatus": dict(self.status)})

    async def mission(self, moves, end) -> int:
        number = self.status["nMssn"] + 1
        started = int(self.replay.clock.time()) + 5
        await self.say(5, cycle="clean", phase="run", nMssn=number, mssnStrtTm=started,
                       initiator="rmtApp", error=0, notReady=0, rechrgTm=0)
        for move in moves:
            if move == "stuck":
                await self.say(120, phase="stuck", error=1)
                await self.say(60, phase="run", error=0)
            elif move == "recharge":
                await self.say(300, phase="hmMidMsn")
                await self.say(90, phase="charge", rechrgTm=int(self.replay.clock.time()) + 1800)
                await self.say(1800, phase="run", rechrgTm=0)
            elif move == "evac":
                await self.say(200, phase="evac")
                await self.say(15, phase="run")
            else:
                await self.say(150, phase="stop")
                await self.say(40, phase="run")
        if end == "home":
            await self.say(400, phase="hmPostMsn")
        else:
            await self.say(400, phase="stop")
            await self.say(20, phase="hmUsrDock")
        await self.say(60, phase="charge")
        for _ in range(3):   # a docked robot repeats its state
            await self.say(10, cycle="none", phase="charge")
        await self.say(120)
        return number


# Every mission a robot can run, as far as the recordings show its
# moves, starts once and ends once, in order.
@pytest.mark.asyncio
@settings(max_examples=_EXAMPLES, deadline=None, suppress_health_check=[
    HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(missions=st.lists(_mission, min_size=1, max_size=3))
async def test_each_mission_starts_once_and_ends_once(
    hass, monkeypatch, freezer, enable_custom_integrations, missions,
):
    from tests.fake_irobot_cloud import idle_on_the_i3plus_map
    from tests.replay import Replay

    replay = Replay(hass, monkeypatch)
    state = idle_on_the_i3plus_map()
    entry = await replay.setup(state)
    heard = []
    entry.runtime_data.mission_flow.add_listener(heard.append)
    robot = _Robot(replay, freezer, state["cleanMissionStatus"])
    try:
        numbers = [await robot.mission(moves, end) for moves, end in missions]
        records = list(entry.runtime_data.mission_store.records)
    finally:
        await replay.unload()

    kinds = [type(e).__name__ for e in heard]
    assert kinds == ["MissionStarted", "MissionEnded"] * len(missions), (missions, kinds)
    started = [e for e in heard if isinstance(e, MissionStarted)]
    assert [e.mission_number for e in started] == numbers
    ended = [e for e in heard if isinstance(e, MissionEnded)]
    assert [e.start_ts for e in ended] == [e.start_ts for e in started]
    # One record per mission, at its start (the store keeps the time,
    # as `started_at`, not the mission number).
    assert len(records) == len(missions), (missions, records)
    assert sorted(
        int(datetime.fromisoformat(r["started_at"]).timestamp()) for r in records
    ) == [e.start_ts for e in started]
