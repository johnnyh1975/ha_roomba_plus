"""The cloud's report of a mission is asked for (cloud_catch_up.py)."""
from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roomba_plus import cloud_catch_up
from tests.conftest import entry_mock, hass_mock
from tests.mission_records import record_of
from tests.mission_stubs import callbacks_clock, phase_message


def _flow_events():
    from custom_components.roomba_plus.mission_flow import MissionEnded, MissionStarted
    started = MissionStarted(
        start_ts=1700000000, initiator="schedule", scope=None, rooms=(), mission_number=1,
    )
    ended = MissionEnded(start_ts=1700000000, phase="charge", result_override=None)
    return started, ended


@contextlib.contextmanager
def _local_zone(name: str):
    """The process's local time zone set to `name` for the block."""
    import os
    import time

    before = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def _catch_ups_after(phases, *, timeline=None, repeat=2, rechecks=0):
    """Feed `phases` to a real mission callback and its MissionFlow, with
    the cloud catch-up listening (4.9-1): how many refreshes ran once
    every scheduled checkpoint fired. Each message is sent twice, as a
    robot repeats its state, so an ambiguous end passes the debounce.

    A real MissionStore: the record a mission end writes is what tells
    MissionFlow that a later evacuation belongs to the finished mission.
    `timeline` is the cloud data the record has when the catch-up looks."""
    from custom_components.roomba_plus.callbacks import make_mission_callback
    from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
    from custom_components.roomba_plus.mission_store import MissionStore
    from homeassistant.util import dt as dt_util

    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock(return_value=None)
    hass = hass_mock()
    hass.loop = asyncio.new_event_loop()
    entry = entry_mock(schedule_on=hass)
    entry.runtime_data.mission_flow = None
    entry.runtime_data.mission_timer_store = None
    store = MissionStore()
    entry.runtime_data.mission_store = store

    async def _record(_hass, _entry, mission, *_args, **_kwargs):
        store._records.append(record_of({
            "id": f"m_{mission.get('mssnStrtTm')}", "result": "completed",
            "ended_at": dt_util.utcnow().isoformat(), "timeline": timeline,
        }))

    captured: list = []

    def _fake_later(hass_, delay, action):
        captured.append(action)
        return MagicMock()

    try:
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                   side_effect=_fake_later), \
             patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new=_record), \
             callbacks_clock():
            mission_cb = make_mission_callback(hass, entry)
            make_mission_complete_callback(hass, coordinator, entry)
            for message in phases:
                msg = phase_message(message) if isinstance(message, str) else message
                for _ in range(repeat):
                    mission_cb(msg)
                hass.loop.run_until_complete(asyncio.sleep(0))
            # The robot falls silent about its mission; the 30 s recheck
            # replays the state it last reported.
            entry.runtime_data.roomba_reported_state = lambda: msg["state"]["reported"]
            for _ in range(rechecks):
                mission_cb.recheck_stuck_end_state()
                hass.loop.run_until_complete(asyncio.sleep(0))
            while captured:
                hass.loop.run_until_complete(captured.pop(0)(None))
        return coordinator.async_request_refresh.call_count
    finally:
        hass.loop.close()


class TestMissionCompleteCallback:
    """F4b/CLOUD-CATCHUP (v2.9.1) -- cloud refresh scheduled at mission-end
    via two fixed checkpoints (delayed first attempt + one fallback),
    replacing the original immediate single-shot refresh."""

    def _msg(self, phase: str) -> dict:
        return {"state": {"reported": {"cleanMissionStatus": {"phase": phase}}}}

    @pytest.fixture(autouse=True)
    def _close_the_loops(self):
        """Each test makes its own loop; close it after the test. Left to
        the garbage collector, Python 3.14 closed one in `__del__` at a
        moment of its choosing and reported the error against whichever
        test was being set up (4.5.0)."""
        self._loops: list[asyncio.AbstractEventLoop] = []
        yield
        for loop in self._loops:
            if not loop.is_closed():
                loop.close()

    def _new_loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.new_event_loop()
        self._loops.append(loop)
        return loop

    def _setup(self, latest_record=None):
        cc = MagicMock()
        cc.async_request_refresh = AsyncMock()
        hass = hass_mock()
        hass.loop = self._new_loop()
        entry = entry_mock(schedule_on=hass)
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.latest.return_value = record_of(latest_record)
        # The timeline is what a Smart Map robot waits for.
        from custom_components.roomba_plus.models import MapCapability
        entry.runtime_data.map_capability = MapCapability.SMART
        return cc, hass, entry

    def _drain(self, hass) -> None:
        hass.loop.run_until_complete(asyncio.sleep(0))

    def _fake_later(self, captured: list) -> Any:
        def _impl(hass_, delay, action):
            captured.append((delay, action))
            return MagicMock()  # cancel handle
        return _impl

    def test_refresh_is_scheduled_not_immediate(self):
        """The first attempt must be delayed, not fired synchronously on
        the mission-end message (that was the original bug)."""
        from custom_components.roomba_plus.cloud_catch_up import (
            make_mission_complete_callback,
            CLOUD_CATCHUP_FIRST_DELAY_SEC,
        )
        cc, hass, entry = self._setup(latest_record={"timeline": {}})
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)

            assert len(captured) == 1
            assert captured[0][0] == CLOUD_CATCHUP_FIRST_DELAY_SEC
            cc.async_request_refresh.assert_not_called()  # only scheduled so far

    def test_no_refresh_without_prior_cleaning_phase(self):
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup()
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later") as mock_later:
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[0])   # a start is no end
            self._drain(hass)
            mock_later.assert_not_called()

    def test_first_checkpoint_succeeding_does_not_schedule_second(self):
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup(latest_record={"timeline": {"finEvents": []}})
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            assert len(captured) == 1

            # Simulate the first checkpoint firing: cloud already caught up.
            hass.loop.run_until_complete(captured[0][1](None))

            cc.async_request_refresh.assert_awaited_once()
            assert len(captured) == 1, "must not schedule a second checkpoint once caught up"

    def test_first_checkpoint_failing_schedules_second(self):
        from custom_components.roomba_plus.cloud_catch_up import (
            make_mission_complete_callback,
            CLOUD_CATCHUP_SECOND_DELAY_SEC,
        )
        cc, hass, entry = self._setup(latest_record={"timeline": None})
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            assert len(captured) == 1

            hass.loop.run_until_complete(captured[0][1](None))  # checkpoint 1: still no timeline

            assert len(captured) == 2
            assert captured[1][0] == CLOUD_CATCHUP_SECOND_DELAY_SEC

    def test_the_last_checkpoint_failing_gives_up_and_logs(self, caplog):
        """Asked 90 s, 11.5, 20, 30 and 45 min after the end (C12); then
        the 24 h idle poll is the backstop."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup(latest_record={"timeline": None})
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)

            with caplog.at_level("WARNING"):
                for index in range(5):
                    hass.loop.run_until_complete(captured[index][1](None))

        assert [delay for delay, _ in captured] == [90, 600, 510, 600, 900]
        assert any("giving up" in r.message.lower() for r in caplog.records)
        assert "2700s" in caplog.text
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.parametrize("phase, cycle", [("evac", "none"), ("run", "evac")])
    def test_a_bin_emptied_after_the_end_does_not_start_it_again(self, phase, cycle):
        """4.5.2: the Clean Base's evacuation after docking is not a
        cleaning phase; it restarted the catch-up for the same mission.
        Through MissionFlow's own rule since 4.9-1."""
        evac = {"state": {"reported": {"cleanMissionStatus": {
            "phase": phase, "cycle": cycle, "mssnStrtTm": 1700000000,
        }}}}
        # One catch-up: its five checkpoints, as the record has no timeline.
        assert _catch_ups_after(["run", "charge", evac, "charge"], timeline=None) == 5

    def _setup_without_smart_map(self, record):
        from custom_components.roomba_plus.models import MapCapability
        cc, hass, entry = self._setup()
        entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        state = {"latest": None}
        entry.runtime_data.mission_store.latest.side_effect = lambda: state["latest"]
        return cc, hass, entry, state

    def test_a_robot_without_smart_map_is_done_when_the_cloud_record_is_merged(self, caplog):
        """The maintainer's 980 (4.5.1): iRobot's history has an empty
        timeline for every one of its missions, so waiting for one gave
        up with a warning after every run. Its mission is caught up once
        the cloud's `durationM` is merged into the record."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        record = record_of({"id": "m_980", "timeline": None})
        cc, hass, entry, state = self._setup_without_smart_map(record)
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            state["latest"] = record          # recorded after the end
            record.cloud_duration_min = 390         # the cloud's history merged
            with caplog.at_level("INFO"):
                hass.loop.run_until_complete(captured[0][1](None))
        assert len(captured) == 1, "caught up: no second checkpoint"
        assert not any("giving up" in r.message for r in caplog.records)

    def test_a_robot_without_smart_map_waits_for_its_cloud_record_without_a_warning(self, caplog):
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        record = record_of({"id": "m_980", "timeline": None})
        cc, hass, entry, state = self._setup_without_smart_map(record)
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            state["latest"] = record
            hass.loop.run_until_complete(captured[0][1](None))
            assert len(captured) == 2, "nothing merged yet: second checkpoint"
            with caplog.at_level("INFO"):
                for index in range(1, 5):
                    hass.loop.run_until_complete(captured[index][1](None))
        assert not [r for r in caplog.records if r.levelname == "WARNING"]
        assert any("has not arrived" in r.message for r in caplog.records)

    # ── C12 (4.9.0): asked until the report is in, and said so ──────────

    def _late_report(self, arrives_at_checkpoint):
        """The cloud's report arrives at the given checkpoint (1-based);
        returns the delays asked and what the bus heard."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        record = record_of({"id": "m_new", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        cc, hass, entry = self._setup()
        entry.title = "Test Roomba"
        state = {"latest": None}
        store = entry.runtime_data.mission_store
        store.latest.side_effect = lambda: state["latest"]
        store.latest_cleaned_rooms.return_value = ["Dining Room"]
        store.latest_room_coverage.return_value = {"Dining Room": 0.92}
        store.latest_rooms_source.return_value = "cloud"
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)), \
             patch("custom_components.roomba_plus.cloud_catch_up.region_names_across_maps",
                   return_value={"4": "Dining Room"}):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            state["latest"] = record          # recorded after the end
            index = 0
            while index < len(captured):
                if index + 1 == arrives_at_checkpoint:
                    record.timeline = {"finEvents": []}
                hass.loop.run_until_complete(captured[index][1](None))
                index += 1
        return [delay for delay, _ in captured], hass.bus.async_fire.call_args_list

    def test_a_report_after_ten_minutes_still_reaches_the_room_sensors(self):
        """@msva17, cleaning room by room: a report the cloud filed after
        the 10-minute checkpoint reached the sensors only after the next
        mission. Asked again at 20 min, it arrives with this mission."""
        delays, fired = self._late_report(arrives_at_checkpoint=3)
        assert delays == [90, 600, 510]
        assert len(fired) == 1

    def test_scripts_hear_when_the_report_is_in(self):
        """`roomba_plus_mission_reported`: in place of polling for
        `last_cleaned_rooms_source` to say `cloud`."""
        from custom_components.roomba_plus.const import EVENT_MISSION_REPORTED

        _delays, fired = self._late_report(arrives_at_checkpoint=4)
        event_type, data = fired[0].args
        assert event_type == EVENT_MISSION_REPORTED
        assert data["mission_id"] == "m_new"
        # A script filters on the robot's name (the guide's example).
        assert data["name"] == "Test Roomba"
        assert data["ended_at"] == "2026-12-11T10:00:00+00:00"
        assert data["rooms"] == ["Dining Room"]
        assert data["room_coverage"] == {"Dining Room": 0.92}
        assert data["rooms_source"] == "cloud"
        assert data["after_sec"] == 1800

    def test_a_report_that_never_comes_says_nothing(self):
        delays, fired = self._late_report(arrives_at_checkpoint=99)
        assert delays == [90, 600, 510, 600, 900]
        assert fired == []

    def _two_missions(self):
        """Mission A ends; while it is still asked for, mission B ends.
        Returns the pieces to drive it."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup()
        state = {"latest": None}
        store = entry.runtime_data.mission_store
        store.latest.side_effect = lambda: state["latest"]
        captured: list = []
        fake = self._fake_later(captured)
        patcher = patch("custom_components.roomba_plus.cloud_catch_up.async_call_later", side_effect=fake)
        patcher.start()
        self._patchers = getattr(self, "_patchers", []) + [patcher]
        cb = make_mission_complete_callback(hass, cc, entry)
        return cb, cc, hass, entry, state, captured

    @pytest.fixture(autouse=True)
    def _stop_patchers(self):
        yield
        for patcher in getattr(self, "_patchers", []):
            patcher.stop()
        self._patchers = []

    def test_a_mission_ending_during_a_refresh_keeps_its_own_asks(self):
        """B ends while A's attempt awaits its refresh: A's attempt must
        leave B's sequence alone. It rescheduled with A's spacing and
        cancelled B's 90 s ask (review of C12, B1)."""
        cb, cc, hass, entry, state, captured = self._two_missions()
        record_a = record_of({"id": "m_a", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        cb(_flow_events()[1])
        self._drain(hass)
        state["latest"] = record_a
        hass.loop.run_until_complete(captured[0][1](None))   # A at 90 s: missing

        async def _b_ends_during_the_refresh():
            cb(_flow_events()[1])

        cc.async_request_refresh.side_effect = _b_ends_during_the_refresh
        hass.loop.run_until_complete(captured[1][1](None))   # A at 11.5 min
        delays = [delay for delay, _ in captured]
        assert delays == [90, 600, 90], "B's own first ask, nothing after it from A"

    def test_a_mission_cut_short_is_said_when_its_report_comes(self):
        """A's asks end when B ends; A's report comes through B's asks,
        and A is said then (review of C12, S1)."""
        from custom_components.roomba_plus.const import EVENT_MISSION_REPORTED

        cb, cc, hass, entry, state, captured = self._two_missions()
        record_a = record_of({"id": "m_a", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        record_b = record_of({"id": "m_b", "timeline": None, "ended_at": "2026-12-11T10:40:00+00:00"})
        cb(_flow_events()[1])
        self._drain(hass)
        state["latest"] = record_a
        hass.loop.run_until_complete(captured[0][1](None))   # A: missing
        cb(_flow_events()[1])                                 # B ends
        self._drain(hass)
        state["latest"] = record_b
        record_a.timeline = {"finEvents": []}              # A's report arrives
        hass.loop.run_until_complete(captured[2][1](None))   # B at 90 s
        said = [c.args[1]["mission_id"] for c in hass.bus.async_fire.call_args_list
                if c.args[0] == EVENT_MISSION_REPORTED]
        assert said == ["m_a"]
        record_b.timeline = {"finEvents": []}
        hass.loop.run_until_complete(captured[3][1](None))   # B at 11.5 min
        said = [c.args[1]["mission_id"] for c in hass.bus.async_fire.call_args_list
                if c.args[0] == EVENT_MISSION_REPORTED]
        assert said == ["m_a", "m_b"]

    def test_a_mission_cut_short_says_how_long_its_report_took(self, monkeypatch):
        """A ended at 10:00, its report is read with B's first ask at
        10:41:30: the event says 2490 s."""
        import datetime

        from custom_components.roomba_plus.const import EVENT_MISSION_REPORTED

        clock = [datetime.datetime(2026, 12, 11, 10, 0, tzinfo=datetime.timezone.utc).timestamp()]
        monkeypatch.setattr(cloud_catch_up.time, "time", lambda: clock[0])
        cb, cc, hass, entry, state, captured = self._two_missions()
        record_a = record_of({"id": "m_a", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        record_b = record_of({"id": "m_b", "timeline": None, "ended_at": "2026-12-11T10:40:00+00:00"})
        cb(_flow_events()[1])                                 # A ends at 10:00
        self._drain(hass)
        state["latest"] = record_a
        hass.loop.run_until_complete(captured[0][1](None))
        clock[0] += 40 * 60
        cb(_flow_events()[1])                                 # B ends at 10:40
        self._drain(hass)
        state["latest"] = record_b
        record_a.timeline = {"finEvents": []}
        clock[0] += 90
        hass.loop.run_until_complete(captured[2][1](None))   # B's ask at 10:41:30
        (data,) = [c.args[1] for c in hass.bus.async_fire.call_args_list
                   if c.args[0] == EVENT_MISSION_REPORTED]
        assert (data["mission_id"], data["after_sec"]) == ("m_a", 2490)

    @pytest.mark.parametrize(("ended_at", "said"), [
        ("2026-12-11T10:00:30+00:00", True),    # recorded 30 s after the end: this mission
        ("2026-12-11T10:00:30", True),          # the same, written without a zone
        ("2026-12-11T09:58:00+00:00", True),    # 120 s before: still this one
        ("2026-12-11T09:57:59+00:00", False),   # 121 s before: the mission before
        ("", False),
    ])
    def test_a_record_there_at_the_end_is_this_mission_only_if_it_ends_with_it(
        self, monkeypatch, ended_at, said,
    ):
        """The newest record at the end of a mission may already be this
        mission's (recorded first) or still the one before. Within two
        minutes of the end it is this one, and its report is said."""
        import contextlib
        import datetime

        from custom_components.roomba_plus.const import EVENT_MISSION_REPORTED

        end = datetime.datetime(2026, 12, 11, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
        monkeypatch.setattr(cloud_catch_up.time, "time", lambda: end)
        # Written without a zone, the time is UTC: checked where the host's
        # zone is not, as the CI runners are UTC themselves.
        naive = bool(ended_at) and "+" not in ended_at
        with _local_zone("America/New_York") if naive else contextlib.nullcontext():
            cb, cc, hass, entry, state, captured = self._two_missions()
            record = record_of({"id": "m_x", "timeline": None, "ended_at": ended_at})
            state["latest"] = record                              # there before the end
            cb(_flow_events()[1])
            self._drain(hass)
            record.timeline = {"finEvents": []}
            hass.loop.run_until_complete(captured[0][1](None))
        fired = [c.args[1]["mission_id"] for c in hass.bus.async_fire.call_args_list
                 if c.args[0] == EVENT_MISSION_REPORTED]
        assert fired == (["m_x"] if said else [])

    def test_nothing_is_asked_or_said_after_unload(self):
        """An attempt whose refresh outlives the unload schedules nothing
        and says nothing (review of C12, C1)."""
        cb, cc, hass, entry, state, captured = self._two_missions()
        record = record_of({"id": "m_a", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        cb(_flow_events()[1])
        self._drain(hass)
        state["latest"] = record
        unload = entry.async_on_unload.call_args_list[-1].args[0]

        async def _unloaded_during_the_refresh():
            unload()
            record.timeline = {"finEvents": []}

        cc.async_request_refresh.side_effect = _unloaded_during_the_refresh
        hass.loop.run_until_complete(captured[0][1](None))
        assert len(captured) == 1
        hass.bus.async_fire.assert_not_called()

    def test_an_aligned_floor_plan_names_the_rooms(self):
        """Without cloud room names the vacuum takes them from the aligned
        floor plan; the event does the same (review of C12, S2)."""
        cb, cc, hass, entry, state, captured = self._two_missions()
        store = entry.runtime_data.mission_store
        store.latest_cleaned_rooms.side_effect = (
            lambda names, umf: list((umf or names).values())
        )
        entry.runtime_data.umf_aligner = SimpleNamespace(
            aligned=True, rid_to_name=lambda: {"4": "Dining Room"},
        )
        record = record_of({"id": "m_a", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        cb(_flow_events()[1])
        self._drain(hass)
        state["latest"] = record
        record.timeline = {"finEvents": []}
        with patch("custom_components.roomba_plus.cloud_catch_up.region_names_across_maps",
                   return_value={}):
            hass.loop.run_until_complete(captured[0][1](None))
        assert hass.bus.async_fire.call_args.args[1]["rooms"] == ["Dining Room"]

    def test_a_robot_without_smart_map_is_said_without_rooms(self):
        """The 980's report is its `durationM`; it names no rooms."""
        from custom_components.roomba_plus.models import MapCapability

        cb, cc, hass, entry, state, captured = self._two_missions()
        entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        entry.runtime_data.umf_aligner = None
        record = record_of({"id": "m_980", "timeline": None, "ended_at": "2026-12-11T10:00:00+00:00"})
        cb(_flow_events()[1])
        self._drain(hass)
        state["latest"] = record
        record.cloud_duration_min = 39
        with patch("custom_components.roomba_plus.cloud_catch_up.region_names_across_maps",
                   return_value={}):
            hass.loop.run_until_complete(captured[0][1](None))
        data = hass.bus.async_fire.call_args.args[1]
        assert (data["mission_id"], data["rooms"], data["room_coverage"]) == ("m_980", None, None)

    def test_an_older_mission_already_reported_is_not_announced(self):
        """Nothing new recorded, and the newest record is an older
        mission's that had its report before: that is no report of
        this mission."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup(latest_record=record_of({
            "id": "m_old", "timeline": {"finEvents": []}, "ended_at": "2020-01-01T00:00:00+00:00",
        }))
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            hass.loop.run_until_complete(captured[0][1](None))
        hass.bus.async_fire.assert_not_called()

    def test_no_mission_store_treated_as_nothing_to_wait_for(self):
        """If mission_store isn't set up at all, don't schedule a pointless
        second checkpoint — there's nothing that could ever populate."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup()
        entry.runtime_data.mission_store = None
        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            hass.loop.run_until_complete(captured[0][1](None))
            assert len(captured) == 1

    def test_pending_checkpoint_cancelled_on_unload(self):
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback
        cc, hass, entry = self._setup()
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later"):
            make_mission_complete_callback(hass, cc, entry)
        entry.async_on_unload.assert_called_once()

    def test_v2_10_1_unrelated_backfill_of_old_record_does_not_fool_checkpoint_1(self):
        """Regression test for Thonno's v2.9.1 retest report: an unrelated
        backfill pass enriching the OLD (previous mission's) record in
        place, at almost exactly the moment checkpoint 1 runs its
        done-check, must not be mistaken for OUR mission's own record
        being ready -- checkpoint 2 must still get scheduled, and must
        correctly still report "not done" if the real mission's record
        hasn't itself been enriched yet by the time checkpoint 2 runs.

        Mirrors the exact sequence from the real log: old_record (a prior
        stuck-and-abandoned mission) has NO timeline when checkpoint 1 is
        scheduled, gains one via an unrelated in-place mutation before
        checkpoint 1's done-check runs (simulating the coincidental
        12:30:13-style backfill), while the real mission's own record
        (new_record) isn't appended until checkpoint 2 is already pending.
        """
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback

        old_record = record_of({"id": "m_old", "timeline": None})
        new_record = record_of({"id": "m_new", "timeline": None})
        state = {"latest": old_record}

        cc = MagicMock()
        cc.async_request_refresh = AsyncMock()
        hass = hass_mock()
        hass.loop = self._new_loop()
        entry = entry_mock(schedule_on=hass)
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.latest.side_effect = lambda: state["latest"]
        from custom_components.roomba_plus.models import MapCapability
        entry.runtime_data.map_capability = MapCapability.SMART

        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)
            assert len(captured) == 1

            # Unrelated backfill enriches the OLD record in place, BEFORE
            # checkpoint 1's done-check runs -- this is the exact moment
            # that fooled the pre-fix logic.
            old_record.timeline = {"finEvents": []}

            # Checkpoint 1 fires: old_record now superficially "has a
            # timeline", but it is NOT a new record -- must not be
            # mistaken for success.
            hass.loop.run_until_complete(captured[0][1](None))
            assert len(captured) == 2, (
                "checkpoint 2 must still be scheduled -- an unrelated "
                "record's in-place enrichment must not look like success"
            )

            # The real mission finally gets recorded as a genuinely NEW
            # object, still without a timeline of its own yet.
            state["latest"] = new_record

            # Checkpoint 2 fires before the real backfill catches up:
            # must correctly still report "not done" and ask again
            # later (C12), not crash.
            with patch("custom_components.roomba_plus.cloud_catch_up._LOGGER") as mock_logger:
                hass.loop.run_until_complete(captured[1][1](None))
                mock_logger.warning.assert_not_called()
            assert len(captured) == 3

    def test_v2_10_1_real_mission_succeeds_via_checkpoint_2(self):
        """Same scenario as above, but the real backfill DOES catch up by
        checkpoint 2 -- this must be recognized as success."""
        from custom_components.roomba_plus.cloud_catch_up import make_mission_complete_callback

        old_record = record_of({"id": "m_old", "timeline": None})
        new_record = record_of({"id": "m_new", "timeline": None})
        state = {"latest": old_record}

        cc = MagicMock()
        cc.async_request_refresh = AsyncMock()
        hass = hass_mock()
        hass.loop = self._new_loop()
        entry = entry_mock(schedule_on=hass)
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.latest.side_effect = lambda: state["latest"]
        from custom_components.roomba_plus.models import MapCapability
        entry.runtime_data.map_capability = MapCapability.SMART

        captured: list = []
        with patch("custom_components.roomba_plus.cloud_catch_up.async_call_later",
                    side_effect=self._fake_later(captured)):
            cb = make_mission_complete_callback(hass, cc, entry)
            cb(_flow_events()[1])
            self._drain(hass)

            old_record.timeline = {"finEvents": []}  # unrelated enrichment
            hass.loop.run_until_complete(captured[0][1](None))  # checkpoint 1
            assert len(captured) == 2

            # Real mission recorded AND backfilled by the time checkpoint
            # 2 runs.
            new_record.timeline = {"finEvents": [{"type": "room"}]}
            state["latest"] = new_record

            with patch("custom_components.roomba_plus.cloud_catch_up._LOGGER") as mock_logger:
                hass.loop.run_until_complete(captured[1][1](None))
                mock_logger.warning.assert_not_called()


class TestStuckBypassCloudRefreshCallback:
    """Bug A — make_mission_complete_callback must fire cloud refresh for stuck → stop/charge.

    v2.9.1 CLOUD-CATCHUP — refresh is now scheduled (first checkpoint),
    not fired synchronously, so these count how many times the checkpoint
    is SCHEDULED (i.e. async_call_later calls), then fire that checkpoint
    once to confirm async_request_refresh actually runs.
    """

    def _run_phases_refresh(self, phases: list[str]) -> int:
        """Refreshes after `phases`, through MissionFlow (4.9-1)."""
        return _catch_ups_after(phases, timeline={"finEvents": []})

    def test_stuck_then_stop_triggers_refresh(self):
        """run → stuck → stop must trigger cloud refresh."""
        count = self._run_phases_refresh(["run", "stuck", "stop"])
        assert count == 1, "Cloud refresh must fire for stuck → stop"

    def test_stuck_then_charge_triggers_refresh(self):
        """run → stuck → charge must trigger cloud refresh."""
        count = self._run_phases_refresh(["run", "stuck", "charge"])
        assert count == 1, "Cloud refresh must fire for stuck → charge"

    def test_normal_mission_triggers_refresh(self):
        """run → hmPostMsn → charge must still trigger cloud refresh."""
        count = self._run_phases_refresh(["run", "hmPostMsn", "charge"])
        assert count == 1

    def test_no_refresh_without_cleaning_phase(self):
        """charge alone must not trigger refresh (no mission started)."""
        count = self._run_phases_refresh(["charge"])
        assert count == 0

    def test_no_double_refresh_on_multiple_end_phases(self):
        """run → hmPostMsn → charge: only one refresh even with multiple end phases."""
        count = self._run_phases_refresh(["run", "hmPostMsn", "charge"])
        assert count == 1


class TestCloudCatchUpBetweenRooms:
    """BUG-15: lewis firmware shows charge/hmPostMsn between rooms with the
    cycle still `clean`; the cloud catch-up runs once, at the genuine end.
    Through MissionFlow's end rule since 4.9-1 (moved from test_edge_cases)."""

    def _msg(self, phase: str, cycle: str) -> dict:
        msg = phase_message(phase)
        msg["state"]["reported"]["cleanMissionStatus"]["cycle"] = cycle
        return msg

    @pytest.mark.parametrize("phase, cycle", [
        ("charge", "clean"), ("hmPostMsn", "clean"), ("charge", "quick"),
    ])
    def test_no_catch_up_between_rooms(self, phase, cycle):
        assert _catch_ups_after(
            [self._msg("run", cycle), self._msg(phase, cycle)],
            timeline={"finEvents": []},
        ) == 0

    @pytest.mark.parametrize("phase", ["charge", "stop"])
    def test_a_genuine_end_catches_up(self, phase):
        assert _catch_ups_after(
            [self._msg("run", "clean"), self._msg(phase, "none")],
            timeline={"finEvents": []},
        ) == 1

    def test_a_mission_the_recheck_ends_catches_up(self):
        """The robot reports `charge` once and then only its battery: the
        30 s recheck ends the mission. The catch-up read its own phases
        and never ran for such a mission (4.9-1, S2)."""
        assert _catch_ups_after(
            [self._msg("run", "none"), self._msg("charge", "none")],
            timeline={"finEvents": []}, repeat=1, rechecks=1,
        ) == 1

    def test_once_per_mission_of_three_rooms(self):
        assert _catch_ups_after([
            self._msg("run", "clean"),
            self._msg("charge", "clean"),
            self._msg("run", "clean"),
            self._msg("hmPostMsn", "clean"),
            self._msg("run", "clean"),
            self._msg("charge", "none"),
        ], timeline={"finEvents": []}) == 1
