"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations


from tests.clients import classic_client
from tests.config_entries import make_entry
from dataclasses import replace
import asyncio
import datetime
import logging
import pytest
from unittest.mock import MagicMock
from unittest.mock import AsyncMock
from unittest.mock import patch
from custom_components.roomba_plus.robot_command import RobotCommand
from custom_components.roomba_plus.callbacks import make_mission_callback
from custom_components.roomba_plus.const import CLEANING_PHASES
from custom_components.roomba_plus.const import MISSION_END_PHASES
from custom_components.roomba_plus.maintenance_store import MaintenanceStore
from tests.mission_records import cloud_missions, record_of
from tests.mission_stubs import callback_env, callbacks_clock, phase_message, started_ago
from tests.runtime_data import runtime_data
from tests.mission_statuses import status_of


def _iso(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()


class TestAsyncRecordMissionNpicksDelta:
    """v3.2.0 ANOMALY-EXPLAIN — npicks_delta is passed through to the
    record as-is (unlike team_id, it's computed by the caller closure in
    _on_mission_message and passed in as a parameter, not derived inside
    async_record_mission itself — mirrors nstuck_delta's existing plumbing)."""

    def test_two_consecutive_missions_have_independent_npicks_delta(self):
        """v3.2.0 bug-hunt fix — npicks_at_start's mission-end reset was
        missing (nstuck_at_start's parallel reset existed, npicks_at_start's
        didn't). Verifies the practically-observable behaviour this
        defends: back-to-back missions each get npicks_delta computed
        against THEIR OWN start value, not bled over from the previous
        mission — mission 1 has no pickup (delta=0), mission 2 has one
        (delta>0), and the two must not interfere with each other."""
        from custom_components.roomba_plus.callbacks import make_mission_callback

        def _msg_with_picks(phase: str, npicks: int, mssn_strt_tm: int) -> dict:
            return {
                "state": {
                    "reported": {
                        "cleanMissionStatus": {
                            "phase": phase, "sqft": 100,
                            "mssnStrtTm": mssn_strt_tm,
                            "initiator": "schedule", "error": 0,
                        },
                        "bbrun": {"nStuck": 0, "nPicks": npicks, "hr": 10},
                    }
                }
            }

        hass, entry, _recorded, _store = callback_env()
        cb = make_mission_callback(hass, entry)
        captured: list[dict] = []

        async def _capture(*args, **kwargs):
            captured.append(dict(kwargs))

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            mock_record.side_effect = _capture
            # Mission 1: nPicks starts and stays at 5 (no pickup).
            cb(_msg_with_picks("run", 5, 1700000000))
            cb(_msg_with_picks("run", 5, 1700000000))
            cb(_msg_with_picks("charge", 5, 1700000000))
            cb(_msg_with_picks("charge", 5, 1700000000))
            # Mission 2: nPicks starts at 5, rises to 8 (a pickup event).
            cb(_msg_with_picks("run", 5, 1700010000))
            cb(_msg_with_picks("run", 8, 1700010000))
            cb(_msg_with_picks("charge", 8, 1700010000))
            cb(_msg_with_picks("charge", 8, 1700010000))
            hass.loop.run_until_complete(asyncio.sleep(0))

        assert len(captured) == 2
        assert captured[0].get("npicks_delta", 0) == 0
        assert captured[1].get("npicks_delta", 0) == 3


class TestANewMapVersionFromTheRobot:
    """The robot saves its map after every mission: read the cloud again,
    announce nothing (#286, @azrael-229)."""

    @staticmethod
    async def _send(hass, *versions, error=None):
        from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

        from custom_components.roomba_plus.callbacks import make_map_retrain_callback

        coordinator = MagicMock(async_request_refresh=AsyncMock(side_effect=error))
        events = [async_capture_events(hass, f"roomba_plus_map_retrain_{e}") for e in ("started", "completed")]
        send = make_map_retrain_callback(hass, coordinator, MockConfigEntry(domain="roomba_plus"))
        for version in versions:
            send({"state": {"reported": {"pmaps": [{"abc": version}]} if version else {}}})
        await hass.async_block_till_done()
        assert events == [[], []]
        return coordinator.async_request_refresh.await_count

    @pytest.mark.asyncio
    async def test_it_reads_the_cloud_and_announces_nothing(self, hass):
        assert await self._send(hass, "v1", "v2") == 1

    @pytest.mark.asyncio
    async def test_nothing_new_reads_nothing(self, hass):
        assert await self._send(hass, "v1", None, "v1") == 0

    @pytest.mark.asyncio
    async def test_a_cloud_that_does_not_answer_is_no_error(self, hass):
        assert await self._send(hass, "v1", "v2", error=RuntimeError("down")) == 1


class TestErrorContextFields:
    """Verify F8b fields are set correctly in the record dict.

    The full callbacks.py integration is covered in tests_integration/.
    These unit tests verify the field logic in isolation by constructing
    record dicts directly.
    """

    def test_error_position_present_when_error_and_pose(self):
        record = {
            "error_code": 17,
            "phase_at_error": "charge",
            "error_position_mm": {"x": 1200.0, "y": -800.0},
            "self_recovered": None,
        }
        assert record["error_position_mm"]["x"] == 1200.0
        assert record["phase_at_error"] == "charge"

    def test_self_recovered_true_on_stuck_and_resumed(self):
        result = "stuck_and_resumed"
        self_recovered = (
            True  if result == "stuck_and_resumed"   else
            False if result == "stuck_and_abandoned" else
            None
        )
        assert self_recovered is True

    def test_self_recovered_false_on_stuck_and_abandoned(self):
        result = "stuck_and_abandoned"
        self_recovered = (
            True  if result == "stuck_and_resumed"   else
            False if result == "stuck_and_abandoned" else
            None
        )
        assert self_recovered is False

    def test_self_recovered_none_on_completed(self):
        result = "completed"
        self_recovered = (
            True  if result == "stuck_and_resumed"   else
            False if result == "stuck_and_abandoned" else
            None
        )
        assert self_recovered is None

    def test_error_position_none_when_no_error_code(self):
        record = {
            "error_code": None,
            "error_position_mm": None,
            "phase_at_error": None,
        }
        assert record["error_position_mm"] is None
        assert record["phase_at_error"] is None

    def test_phase_at_error_none_when_no_error(self):
        # phase_at_error should only be set when error_code > 0
        error_code = 0
        phase = "run"
        phase_at_error = phase if error_code else None
        assert phase_at_error is None

    def test_error_position_float_conversion(self):
        # Verify x/y are stored as floats
        pose_point = {"x": "1200", "y": "-800"}
        error_position_mm = {
            "x": float(pose_point.get("x", 0)),
            "y": float(pose_point.get("y", 0)),
        }
        assert isinstance(error_position_mm["x"], float)
        assert error_position_mm["x"] == 1200.0


class TestCloudRoomFallback:
    """v2.10.1 CLOUD-ROOM-FALLBACK — current_room_idx structurally can
    never advance into the LAST planned room (AUTO-ADVANCE-ROOM's
    confidence gate requires cycle in (clean, quick), which flips to
    none/dock at exactly the moment the robot enters its last room).
    cloud_coordinator.cloud_missions' finEvents (already-cached, no new
    fetch) is checked as an opportunistic override before committing to
    the full 90s safety-cap wait.
    """

    def _run(
        self,
        phases_nstuck: list[tuple[str, int]],
        planned_rooms: list[str],
        planned_region_ids: list[str],
        cloud_room_events: list[dict] | None,
        current_room_idx: int = 1,
    ) -> list[dict]:
        hass, entry, recorded, _ = callback_env()
        mts = MagicMock()
        mts.planned_rooms = planned_rooms
        mts.current_room_idx = current_room_idx
        mts.room_estimates_sec = [600.0] * len(planned_rooms)
        mts.total_estimated_sec = 999.0
        entry.runtime_data.mission_timer_store = mts

        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {
            "state": {
                "reported": {
                    "lastCommand": {
                        "regions": [{"rid": rid} for rid in planned_region_ids],
                    },
                },
            },
        }

        cc = MagicMock()
        if cloud_room_events is None:
            cc.missions = cc.cloud_missions = cloud_missions([])
        else:
            cc.missions = cc.cloud_missions = cloud_missions([{
                "startTime": 1700000000,  # matches phase_message()'s fixed mssnStrtTm
                "timeline": {"finEvents": cloud_room_events},
            }])
        entry.runtime_data.cloud_coordinator = cc

        cb = make_mission_callback(hass, entry)
        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            captured_kwargs: list[dict] = []

            async def _capture(*args, **kwargs):
                captured_kwargs.append(kwargs)

            mock_record.side_effect = _capture
            for phase, nstuck in phases_nstuck:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))
        return captured_kwargs

    def test_cloud_confirms_all_rooms_done_overrides_stale_index(self):
        """current_room_idx=0 of 2 (looks like room 2 still unvisited --
        the realistic case, since the index can never reach the last
        room), but the cloud's finEvents already show BOTH rooms done --
        the mission must confirm immediately (within the normal 2s hold),
        not wait out the 90s cap."""
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=[
                {"type": "room", "room": {"rid": "19", "status": 0}},
                {"type": "room", "room": {"rid": "21", "status": 0}},
            ],
            current_room_idx=0,
        )
        assert len(captured) == 1, "must confirm without waiting for the 90s cap"

    def test_cloud_partial_completion_does_not_override(self):
        """Only one of two planned rooms shows done in the cloud data --
        must NOT override; falls through to the existing (unvisited)
        behaviour."""
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=[
                {"type": "room", "room": {"rid": "19", "status": 0}},
            ],
            current_room_idx=0,
        )
        assert len(captured) == 0, "must not confirm -- room 21 not yet done in cloud"

    def test_no_matching_cloud_record_falls_through(self):
        """No cloud record at all (e.g. no cloud credentials, or data not
        refreshed yet) -- must behave exactly as before this feature."""
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=None,
            current_room_idx=0,
        )
        assert len(captured) == 0

    def test_status_6_error_recovery_also_counts_as_done(self):
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=[
                {"type": "room", "room": {"rid": "19", "status": 0}},
                {"type": "room", "room": {"rid": "21", "status": 6}},
            ],
            current_room_idx=0,
        )
        assert len(captured) == 1

    def test_in_progress_status_1_does_not_count_as_done(self):
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=[
                {"type": "room", "room": {"rid": "19", "status": 0}},
                {"type": "room", "room": {"rid": "21", "status": 1}},  # in progress
            ],
            current_room_idx=0,
        )
        assert len(captured) == 0

    def test_index_already_on_last_room_does_not_need_cloud_at_all(self):
        """Sanity check: when the index-based check ALREADY says no
        unvisited rooms (idx at the last room), the cloud fallback is
        irrelevant and the mission confirms normally regardless of what
        cloud_missions contains."""
        captured = self._run(
            phases_nstuck=[("run", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Bedroom"],
            planned_region_ids=["19", "21"],
            cloud_room_events=None,
            current_room_idx=1,  # len(rooms)-1 == 1, so idx IS the last room
        )
        # current_room_idx=1 with 2 rooms means idx is already at the last
        # room (0-indexed: room 0, room 1) -- _has_unvisited_planned_rooms
        # should already return False via the plain index check.
        assert len(captured) == 1


class TestRoomIndexCorroboration:
    """v2.9.0 — ROOM-INDEX CORROBORATION.

    Reported by Thonno (i7+, lewis 22.52.10) on v2.8.3: the time gate alone
    confirmed a false mission end after the robot sat in an ambiguous end
    phase for ~12 seconds during a genuine inter-room transition — well
    past END_SIGNAL_MIN_HOLD_SECONDS (2.0s). The diagnostics snapshot from
    that exact run showed phase=="run" immediately afterwards, confirming
    the mission never actually ended. Fix: if MissionTimerStore still has
    unvisited planned rooms, an ambiguous end phase (charge/hmPostMsn) can
    never confirm a genuine end, regardless of how long the time gate has
    been satisfied.
    """

    def _run_phases_with_rooms(
        self,
        phases_nstuck: list[tuple[str, int]],
        planned_rooms: list[str] | None,
        current_room_idx: int = 0,
        room_estimates_sec: list | None = None,
        total_estimated_sec: float | None = 999.0,
    ) -> list[dict]:
        """Drive the callback with a MissionTimerStore that has a room plan.

        v2.9.0 — room_estimates_sec/total_estimated_sec default to
        "estimate data exists" (matching the common case where the
        room-index corroboration SHOULD apply). Must be explicitly set to
        None/[] to exercise the CONFIDENCE GUARD test scenarios (Auto-mode/
        no-estimate missions, where current_room_idx can never be trusted).
        An unconfigured MagicMock() attribute is technically "not None",
        which would silently bypass the confidence guard in either
        direction — explicit values are required for a real test.
        """
        hass, entry, recorded, _ = callback_env()
        mts = MagicMock()
        mts.planned_rooms = planned_rooms or []
        mts.current_room_idx = current_room_idx
        mts.room_estimates_sec = room_estimates_sec or []
        mts.total_estimated_sec = total_estimated_sec
        entry.runtime_data.mission_timer_store = mts
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():

            captured_kwargs: list[dict] = []

            async def _capture(*args, **kwargs):
                captured_kwargs.append(kwargs)

            mock_record.side_effect = _capture

            for phase, nstuck in phases_nstuck:
                cb(phase_message(phase, nstuck=nstuck))

            hass.loop.run_until_complete(asyncio.sleep(0))

        return captured_kwargs

    def test_ambiguous_end_suppressed_with_unvisited_rooms(self):
        """Mirrors Thonno's exact report: long hold time on an ambiguous
        phase must NOT confirm an end while rooms remain unvisited, even
        though the time gate alone would have been satisfied."""
        recorded = self._run_phases_with_rooms(
            [
                ("run", 0),
                ("charge", 0),   # streak=1
                ("charge", 0),   # streak=2, time gate now satisfied too
                ("charge", 0),   # would confirm under the OLD logic
            ],
            planned_rooms=["Kitchen", "Hallway", "Bedroom"],
            current_room_idx=0,  # 2 more rooms still ahead
        )
        assert len(recorded) == 0, (
            "Must not confirm mission end while rooms remain unvisited"
        )

    def test_ambiguous_end_confirms_on_last_planned_room(self):
        """When the robot IS on the last planned room, the existing
        time-based gate behaves exactly as before — no unvisited rooms left
        to suppress confirmation."""
        recorded = self._run_phases_with_rooms(
            [
                ("run", 0),
                ("charge", 0),
                ("charge", 0),
                ("charge", 0),
            ],
            planned_rooms=["Kitchen", "Hallway", "Bedroom"],
            current_room_idx=2,  # last room (index 2 of 3) — none left after
        )
        assert len(recorded) == 1, (
            "Must confirm normally once on the last planned room"
        )

    def test_unambiguous_terminal_phase_still_confirms_with_unvisited_rooms(self):
        """A genuinely unambiguous terminal phase (e.g. user-initiated
        'stop') must still confirm immediately even with rooms remaining —
        the room-index check is deliberately scoped to ambiguous phases
        only, since a manual early stop is a legitimate real end."""
        recorded = self._run_phases_with_rooms(
            [
                ("run", 0),
                ("stop", 0),
            ],
            planned_rooms=["Kitchen", "Hallway", "Bedroom"],
            current_room_idx=0,
        )
        assert len(recorded) == 1, (
            "Unambiguous stop must confirm even with unvisited rooms"
        )

    def test_no_room_plan_falls_back_to_time_gate_unchanged(self):
        """EPHEMERAL/whole-home missions with no room plan at all must
        behave exactly as before this fix — falls through to the existing
        time-based gate."""
        recorded = self._run_phases_with_rooms(
            [
                ("run", 0),
                ("charge", 0),
                ("charge", 0),
                ("charge", 0),
            ],
            planned_rooms=[],
            current_room_idx=0,
        )
        assert len(recorded) == 1, (
            "No room plan must not change existing time-gate behaviour"
        )

    def test_missing_mission_timer_store_falls_back_to_time_gate(self):
        """If mission_timer_store is None (default in callback_env),
        the corroboration check must be a no-op, not raise."""
        hass, entry, recorded, _ = callback_env()
        assert entry.runtime_data.mission_timer_store is None
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            captured_kwargs: list[dict] = []

            async def _capture(*args, **kwargs):
                captured_kwargs.append(kwargs)
            mock_record.side_effect = _capture

            for phase, nstuck in [("run", 0), ("charge", 0), ("charge", 0), ("charge", 0)]:
                cb(phase_message(phase, nstuck=nstuck))

            hass.loop.run_until_complete(asyncio.sleep(0))

        assert len(captured_kwargs) == 1

    def test_unvisited_rooms_safety_cap_prevents_permanent_hang(self):
        """v2.9.0 — reproduces the exact field regression reported by Thonno
        (i7+, lewis 22.52.10, 2026-06-19): a genuine, fully-completed
        mission never confirmed because current_room_idx never advanced
        past 0 (AUTO-ADVANCE-ROOM did not fire for this firmware/scenario).
        end_signal_streak reached 10, time_held reached 66+ seconds, yet
        unvisited_rooms stayed True the entire captured session — the
        mission was never recorded and MissionTimerStore was never cleared.

        UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS (90s) must eventually let
        confirmation through regardless of current_room_idx, so a real
        mission end can never hang forever.
        """
        recorded = self._run_phases_with_rooms(
            # _patch_callbacks_time advances monotonic by 10s per call —
            # need enough repeated ambiguous-phase messages for time_held
            # to cross the 90s safety cap while current_room_idx never
            # advances (mirrors the field log: streak kept climbing,
            # unvisited_rooms stayed True throughout).
            [("run", 0)] + [("charge", 0)] * 11,
            planned_rooms=["Corridoio", "Camera da letto"],
            current_room_idx=0,  # never advances — exactly what Thonno saw
        )
        assert len(recorded) == 1, (
            "A genuine mission end must eventually confirm even when "
            "current_room_idx never advances — must not hang forever"
        )

    def test_a_robot_sent_home_ends_with_rooms_left(self):
        """#257, @willfanguy's i4: sent home with rooms of the plan to go.
        The end was held for them, and a new run two minutes later was
        taken for the same mission."""
        recorded = self._run_phases_with_rooms(
            [("run", 0), ("hmUsrDock", 0), ("charge", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Hallway", "Bedroom"],
            current_room_idx=0,
        )
        assert len(recorded) == 1

    def test_a_robot_sent_home_and_resumed_keeps_its_plan(self):
        recorded = self._run_phases_with_rooms(
            [("run", 0), ("hmUsrDock", 0), ("run", 0), ("charge", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Kitchen", "Hallway", "Bedroom"],
            current_room_idx=0,
        )
        assert len(recorded) == 0

    def test_unvisited_rooms_suppression_still_works_within_cap(self):
        """Sanity check: the safety cap must not defeat the original fix
        for short, normal inter-room transitions well within 90s."""
        recorded = self._run_phases_with_rooms(
            [("run", 0), ("charge", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Corridoio", "Camera da letto"],
            current_room_idx=0,
        )
        assert len(recorded) == 0, (
            "Short ambiguous-phase bursts with unvisited rooms must still "
            "be suppressed — the safety cap should not defeat the original "
            "fix for the common case"
        )

    def test_confidence_guard_skips_suppression_with_no_estimates_at_all(self):
        """v2.9.0 CONFIDENCE GUARD — confirmed regression: when no room has
        ANY time estimate (e.g. every planned room uses Auto pass mode, or
        cloud TE1 data hasn't reached GOOD_CONFIDENCE for any of them),
        current_room_idx can never advance via AUTO-ADVANCE-ROOM, making
        unvisited_rooms permanently True for the entire mission. Without
        this guard, EVERY genuine end for such a mission (likely the
        majority — Auto is the default pass mode) would wait out the full
        90s safety cap instead of the normal 2s time gate. The guard must
        skip the room-index check entirely here, falling back to the plain
        time gate immediately.
        """
        recorded = self._run_phases_with_rooms(
            [("run", 0), ("charge", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Corridoio", "Camera da letto"],
            current_room_idx=0,  # never advanced — Auto mode, as expected
            room_estimates_sec=[None, None],  # Auto mode — no estimates at all
            total_estimated_sec=None,          # nothing to sum either
        )
        assert len(recorded) == 1, (
            "With zero estimate data anywhere, current_room_idx cannot be "
            "trusted — must confirm on the plain time gate (well within "
            "the short test burst), not wait for the 90s safety cap"
        )

    def test_confidence_guard_applies_normally_with_partial_estimates(self):
        """When at least ONE room has a real estimate (even if others
        don't), current_room_idx had at least a chance to be tracked —
        the room-index suppression should still apply normally."""
        recorded = self._run_phases_with_rooms(
            [("run", 0), ("charge", 0), ("charge", 0), ("charge", 0)],
            planned_rooms=["Corridoio", "Camera da letto"],
            current_room_idx=0,
            room_estimates_sec=[600, None],   # room 1 has an estimate
            total_estimated_sec=600.0,
        )
        assert len(recorded) == 0, (
            "Partial estimate data still means current_room_idx COULD be "
            "trusted — suppression should apply as normal"
        )


class TestRoomCompletedEvent:
    """v2.9.0 EVENT-BUS — roomba_plus_room_completed fires for the room the
    robot just LEFT when AUTO-ADVANCE-ROOM successfully advances
    current_room_idx (real MissionTimerStore, not a MagicMock double, since
    the event payload depends on actual post-advance state).
    """

    def _transition_msg(self, phase: str, cycle: str = "clean") -> dict:
        return {
            "state": {
                "reported": {
                    "cleanMissionStatus": {
                        "phase": phase,
                        "sqft": 100,
                        "mssnStrtTm": 1700000000,
                        "initiator": "schedule",
                        "error": 0,
                        "cycle": cycle,
                    },
                    "bbrun": {"nStuck": 0, "hr": 10},
                }
            }
        }

    def _make_real_mts(self, entry):
        """Real MissionTimerStore, pre-configured so AUTO-ADVANCE-ROOM's
        confidence check passes immediately on the first transition.
        _schedule_save is stubbed out — Store() needs real hass.storage
        plumbing the MagicMock hass from callback_env() doesn't have.
        """
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        mts = MissionTimerStore()
        blid = entry.data.get("blid", "")
        # Must match what callbacks.py computes so on_phase_run() does NOT
        # treat this as a brand-new mission and reset run_sec back to 0.
        mts.mission_id = f"{blid}_1700000000"
        mts.planned_rooms = ["Kitchen", "Hallway"]
        mts.current_room_idx = 0
        mts.room_estimates_sec = [10.0, 10.0]
        mts.total_estimated_sec = 20.0
        mts.run_sec = 20.0              # >> expected_room_sec(10.0) * 0.5
        mts.room_entered_run_sec = 0.0
        mts._schedule_save = lambda *a, **kw: None
        return mts

    def test_fires_for_room_just_left(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback
        from custom_components.roomba_plus.const import EVENT_ROOM_COMPLETED

        hass, entry, _, _ = callback_env()
        mts = self._make_real_mts(entry)
        entry.runtime_data.mission_timer_store = mts

        cb = make_mission_callback(hass, entry)
        cb(self._transition_msg("run"))
        cb(self._transition_msg("charge"))  # ambiguous inter-room transition
        hass.loop.run_until_complete(asyncio.sleep(0))

        assert mts.current_room_idx == 1, "advance_room() must have run for real"
        payloads = [
            c.args[1] for c in hass.bus.async_fire.call_args_list
            if c.args and c.args[0] == EVENT_ROOM_COMPLETED
        ]
        assert len(payloads) == 1
        payload = dict(payloads[0])
        # What room tracking measured for the room (4.2.21): run time
        # since it was entered, 20 s in this setup.
        assert payload.pop("duration_sec") == 20
        assert payload == {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "room_name": "Kitchen",
            "room_idx": 0,
            # B4 (4.6.0): always there, None without an area.
            "area_id": None,
            "area_name": None,
        }

    def test_no_event_when_already_on_last_room(self):
        """advance_room() returns False at the last planned room — no event."""
        from custom_components.roomba_plus.callbacks import make_mission_callback
        from custom_components.roomba_plus.const import EVENT_ROOM_COMPLETED

        hass, entry, _, _ = callback_env()
        mts = self._make_real_mts(entry)
        mts.current_room_idx = 1  # already on "Hallway", the last room
        entry.runtime_data.mission_timer_store = mts

        cb = make_mission_callback(hass, entry)
        cb(self._transition_msg("run"))
        cb(self._transition_msg("charge"))
        hass.loop.run_until_complete(asyncio.sleep(0))

        fired_events = [c.args[0] for c in hass.bus.async_fire.call_args_list]
        assert EVENT_ROOM_COMPLETED not in fired_events


class TestStuckBypassMissionCallback:
    """Bug A — make_mission_callback must fire for stuck → stop/charge."""

    def _run_phases(self, phases_nstuck: list[tuple[str, int]]) -> list[dict]:
        """Drive the callback through a phase sequence and return recorded missions."""
        hass, entry, recorded, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():

            captured_kwargs: list[dict] = []

            async def _capture(*args, **kwargs):
                captured_kwargs.append(kwargs)

            mock_record.side_effect = _capture

            for phase, nstuck in phases_nstuck:
                cb(phase_message(phase, nstuck=nstuck))

            # Drain the event loop so run_coroutine_threadsafe tasks execute.
            # Must be the SAME loop object stored on hass.loop (see
            # callback_env rationale) — not asyncio.get_event_loop().
            hass.loop.run_until_complete(asyncio.sleep(0))

        return captured_kwargs

    def test_stuck_then_stop_fires_mission_end(self):
        """run → stuck → stop must record mission (was bypassed before v2.6.3)."""
        recorded = self._run_phases([
            ("run", 0),
            ("stuck", 1),
            ("stop", 1),
        ])
        assert len(recorded) == 1, "Mission should be recorded for stuck → stop"

    def test_stuck_then_charge_fires_mission_end(self):
        """run → stuck → charge must record mission.

        v2.8.1: charge is debounced (ambiguous with inter-room transitions) —
        two consecutive charge messages are needed to confirm.
        """
        recorded = self._run_phases([
            ("run", 0),
            ("stuck", 1),
            ("charge", 1),
            ("charge", 1),
        ])
        assert len(recorded) == 1, "Mission should be recorded for stuck → charge"

    def test_normal_dock_still_fires(self):
        """run → hmPostMsn → charge must still record mission."""
        recorded = self._run_phases([
            ("run", 0),
            ("hmPostMsn", 0),
            ("charge", 0),
        ])
        assert len(recorded) == 1, "Normal dock sequence must record mission"

    def test_stuck_and_resumed_fires_once(self):
        """run → stuck → run → charge must record exactly one mission."""
        recorded = self._run_phases([
            ("run", 0),
            ("stuck", 1),
            ("run", 1),    # recovery
            ("hmPostMsn", 1),
            ("charge", 1),
        ])
        assert len(recorded) == 1, "Stuck-and-resumed must record exactly one mission"

    def test_each_time_it_gets_stuck_is_said(self):
        """#307: a j9+ was sent on with `resume` and stuck again 75 s
        later, in the same mission."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)
        said = []
        with patch("custom_components.roomba_plus.callbacks.fire_stuck") as fire:
            for phase in ("run", "stuck", "stuck", "run", "stuck", "stuck"):
                cb(phase_message(phase))
                said.append(fire.call_count)
        assert said == [0, 1, 1, 1, 2, 2]

    def test_no_mission_without_cleaning_phase(self):
        """charge → charge must not record a mission (no cleaning ever started)."""
        recorded = self._run_phases([
            ("charge", 0),
            ("charge", 0),
        ])
        assert len(recorded) == 0, "No mission without cleaning phase"


class TestFalseMissionRestartOnRecovery:
    """Bug D — stuck → run must not corrupt mission_start_ts or nstuck_at_start."""

    def test_mission_start_ts_preserved_after_stuck_recovery(self):
        """start_ts captured at first 'run' must survive stuck → run recovery."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        captured_start_ts: list[int] = []

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():

            async def _capture(*args, **kwargs):
                captured_start_ts.append(kwargs.get("start_ts", -1))

            mock_record.side_effect = _capture

            # Initial run — mssnStrtTm = 1700000000
            cb(phase_message("run", nstuck=0))
            # Gets stuck
            cb(phase_message("stuck", nstuck=1))
            # Recovers — firmware sends mssnStrtTm=0 in recovery message
            recovery = {
                "state": {
                    "reported": {
                        "cleanMissionStatus": {
                            "phase": "run",
                            "sqft": 80,
                            "mssnStrtTm": 0,   # firmware reset
                            "initiator": "schedule",
                            "error": 0,
                        },
                        "bbrun": {"nStuck": 1, "hr": 10},
                    }
                }
            }
            cb(recovery)
            # Mission ends normally (v2.8.1: charge is debounced — needs 2 messages,
            # v2.8.3: also needs END_SIGNAL_MIN_HOLD_SECONDS gap — provided by
            # callbacks_clock() which makes each monotonic() call 10 s later)
            cb(phase_message("charge", nstuck=1))
            cb(phase_message("charge", nstuck=1))

            hass.loop.run_until_complete(asyncio.sleep(0))

        assert len(captured_start_ts) == 1
        assert captured_start_ts[0] == 1700000000, (
            "start_ts must be the original value, not 0 from the recovery message"
        )

    def test_nstuck_at_start_not_rebased_on_recovery(self):
        """nstuck_at_start must stay at initial baseline, not rebased after stuck recovery."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        captured_nstuck_delta: list[int] = []

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():

            async def _capture(*args, **kwargs):
                captured_nstuck_delta.append(kwargs.get("nstuck_delta", -1))

            mock_record.side_effect = _capture

            cb(phase_message("run", nstuck=5))    # baseline = 5
            cb(phase_message("stuck", nstuck=6)) # nstuck_at_start should still be 5
            cb(phase_message("run", nstuck=6))   # recovery — must NOT reset baseline to 6
            # v2.8.1: charge is debounced — needs 2 consecutive messages
            # v2.8.3: also needs END_SIGNAL_MIN_HOLD_SECONDS gap (provided by patch)
            cb(phase_message("charge", nstuck=6))
            cb(phase_message("charge", nstuck=6))

            hass.loop.run_until_complete(asyncio.sleep(0))

        assert len(captured_nstuck_delta) == 1
        assert captured_nstuck_delta[0] == 1, (
            "nstuck_delta must be 1 (6-5), not 0 (6-6 due to false rebase)"
        )

    def test_had_stuck_event_not_reset_on_recovery(self):
        """had_stuck_event must remain True after stuck → run so result is stuck_and_resumed."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        captured_result_override: list = []

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record:

            async def _capture(*args, **kwargs):
                captured_result_override.append(kwargs.get("result_override"))

            mock_record.side_effect = _capture

            cb(phase_message("run", nstuck=0))
            cb(phase_message("stuck", nstuck=1))
            cb(phase_message("run", nstuck=1))   # recovery
            # v2.8.3: use _patch_callbacks_time so the time gate passes on charge messages.
            # (Previously used return_value=9999.0 which caused time_held=0 because
            # end_signal_first_ts was also 9999.0 — gap was 0, not 9999 s.)
            with callbacks_clock():
                # v2.8.1: charge is debounced — needs 2 consecutive messages
                cb(phase_message("charge", nstuck=1))
                cb(phase_message("charge", nstuck=1))

            hass.loop.run_until_complete(asyncio.sleep(0))

        # result_override should be "stuck_and_resumed" or "stuck_and_abandoned"
        # — definitely NOT None (which would mean had_stuck_event was False)
        assert len(captured_result_override) == 1
        assert captured_result_override[0] is not None, (
            "result_override must be set when had_stuck_event=True (not reset by recovery)"
        )


class TestEvacPhaseClassification:
    """Bug B1 — evac must be in CLEANING_PHASES, not MISSION_END_PHASES."""

    def test_evac_in_cleaning_phases(self):
        assert "evac" in CLEANING_PHASES, (
            "evac must be CLEANING_PHASES — i7+ self-emptying is mid-mission, not end"
        )

    def test_evac_not_in_mission_end_phases(self):
        assert "evac" not in MISSION_END_PHASES, (
            "evac in MISSION_END_PHASES prematurely triggers _handle_mission_end on i7+"
        )

    def test_hmPostMsn_in_mission_end_phases(self):
        """hmPostMsn (robot homing to dock) is correctly a mission end indicator."""
        assert "hmPostMsn" in MISSION_END_PHASES

    def test_run_in_cleaning_phases(self):
        assert "run" in CLEANING_PHASES

    def test_mission_callback_does_not_end_on_evac(self):
        """evac must not trigger mission end in make_mission_callback."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record:
            cb(phase_message("run", nstuck=0))
            cb(phase_message("evac", nstuck=0))  # self-empty bin — must NOT end mission
            # mission still running — no end yet
            hass.loop.run_until_complete(asyncio.sleep(0))
            assert mock_record.call_count == 0, (
                "evac must not trigger mission end recording"
            )

    def test_mission_callback_continues_after_evac(self):
        """Mission must be recorded correctly after evac → run → charge."""
        hass, entry, _, _ = callback_env()
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            cb(phase_message("run", nstuck=0))
            cb(phase_message("evac", nstuck=0))  # bin empty
            cb(phase_message("run", nstuck=0))   # resume cleaning
            # v2.8.1: charge is debounced — needs 2 consecutive messages
            # v2.8.3: also needs END_SIGNAL_MIN_HOLD_SECONDS gap (provided by patch)
            cb(phase_message("charge", nstuck=0))
            cb(phase_message("charge", nstuck=0))  # done

            hass.loop.run_until_complete(asyncio.sleep(0))
            assert mock_record.call_count == 1, (
                "Mission must be recorded once after evac → run → charge"
            )


# ═══════════════════════════════════════════════════════════════════════
# PARTIAL-MESSAGE-SAFE LOOKUP (v2.9.1) — Thonno's "stuck_and_resumed
# instead of completed" report. Root cause: the mission-start-triggering
# MQTT delta only updates cleanMissionStatus, NOT bbrun (a separate
# top-level key) — reported.get("bbrun", {}) on that exact message
# silently defaulted nstuck_at_start to 0 instead of the robot's true
# lifetime nStuck count, so the very next message carrying bbrun (any
# nonzero lifetime count) falsely looked like a brand-new stuck event.
#
# phase_message() always includes bbrun in every message — unlike real MQTT deltas
# — so this whole bug class was invisible to the rest of this test file.
# These tests build messages WITHOUT bbrun/lastCommand to actually
# exercise the fallback path.
# ═══════════════════════════════════════════════════════════════════════

def _msg_no_bbrun(phase: str, sqft: int = 100, last_command: dict | None = None) -> dict:
    """Build an MQTT message updating ONLY cleanMissionStatus — no bbrun,
    no lastCommand — mirroring a real delta that didn't happen to touch
    those separate top-level keys."""
    reported: dict = {
        "cleanMissionStatus": {
            "phase": phase,
            "sqft": sqft,
            "mssnStrtTm": 1700000000,
            "initiator": "schedule",
            "error": 0,
        },
    }
    if last_command is not None:
        reported["lastCommand"] = last_command
    return {"state": {"reported": reported}}


def _set_master_state(entry, **top_level_keys) -> None:
    """Configure entry.runtime_data.roomba.master_state with real dict
    values for the given top-level keys (e.g. bbrun=..., lastCommand=...),
    as if a PRIOR message had already populated the merged robot state."""
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.roomba.master_state = {
        "state": {"reported": dict(top_level_keys)}
    }


class TestNstuckBaselineSurvivesPartialStartMessage:
    """End-to-end via make_mission_callback: the exact scenario from
    Thonno's log (mission-start message with no bbrun, robot's true
    lifetime nStuck unrelated and nonzero, no real stuck event during
    the mission)."""

    def test_no_false_stuck_event_when_lifetime_nstuck_unchanged(self):
        hass, entry, _, _ = callback_env()
        # Robot's last known full state already has nStuck=12 (from past,
        # unrelated activity) BEFORE this mission even starts.
        _set_master_state(entry, bbrun={"nStuck": 12, "hr": 250})
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            cb(_msg_no_bbrun("run"))            # mission start — no bbrun in THIS message
            cb({"state": {"reported": {       # later message DOES carry bbrun —
                "cleanMissionStatus": {"phase": "run", "sqft": 100, "error": 0},
                "bbrun": {"nStuck": 12, "hr": 250},  # same value, nothing actually happened
            }}})
            cb(_msg_no_bbrun("charge"))
            cb(_msg_no_bbrun("charge"))

            hass.loop.run_until_complete(asyncio.sleep(0))

        assert mock_record.call_count == 1
        _, kwargs = mock_record.call_args
        assert kwargs["nstuck_delta"] == 0, (
            "nstuck_delta must be 0 when the lifetime nStuck counter never "
            "actually changed during the mission — with the bug, the "
            "baseline was wrongly read as 0 instead of 12, making this "
            "look like a brand-new stuck event."
        )

    def test_real_stuck_event_still_detected(self):
        """Sanity check: the fix must not mask a GENUINE stuck event."""
        hass, entry, _, _ = callback_env()
        _set_master_state(entry, bbrun={"nStuck": 12, "hr": 250})
        cb = make_mission_callback(hass, entry)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            cb(_msg_no_bbrun("run"))
            cb({"state": {"reported": {
                "cleanMissionStatus": {"phase": "run", "sqft": 100, "error": 0},
                "bbrun": {"nStuck": 13, "hr": 250},  # genuinely incremented
            }}})
            # roombapy's own master_state merge would already reflect this
            # by the time later messages arrive — update it the same way
            # for this test, since the fake roomba here is static otherwise.
            _set_master_state(entry, bbrun={"nStuck": 13, "hr": 250})
            cb(_msg_no_bbrun("run"))     # recovered, kept cleaning
            cb(_msg_no_bbrun("charge"))
            cb(_msg_no_bbrun("charge"))

            hass.loop.run_until_complete(asyncio.sleep(0))

        _, kwargs = mock_record.call_args
        assert kwargs["nstuck_delta"] == 1


class TestFullLifecycleSequenceToResult:
    """Real-data validation: drive the full make_mission_callback chain with
    realistic phase SEQUENCES (not single messages) and assert async_record_
    mission is invoked with the result the sequence should produce.

    Sequences mirror what a real 980 emits over MQTT:
      completed:  run → run → charge (debounced end)
      cancelled:  run → pause → stop (deliberate stop)
      error/stuck: run → stuck (nStuck increments)
    """

    def _run_sequence(self, phases_nstuck):
        """Feed (phase, nstuck) messages; return list of async_record_mission
        kwargs captured (one per genuine mission-end)."""
        hass, entry, _recorded, _store = callback_env()
        cb = make_mission_callback(hass, entry)
        captured: list[dict] = []

        async def _capture(*args, **kwargs):
            # async_record_mission(hass, entry, mission, reported, zones,
            #                       start_ts, nstuck_delta, ...)
            d = dict(kwargs)
            if len(args) >= 3:
                d["_mission_arg"] = args[2]
            if len(args) >= 7:
                d["_nstuck_delta"] = args[6]
            captured.append(d)

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            mock_record.side_effect = _capture
            for phase, nstuck in phases_nstuck:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))
        return captured

    def test_completed_sequence_fires_once(self):
        """run → run → charge → charge: a genuine end fires exactly one record."""
        captured = self._run_sequence([
            ("run", 0), ("run", 0), ("charge", 0), ("charge", 0),
        ])
        assert len(captured) == 1
        mission = captured[0]["_mission_arg"]
        # phase at end is charge (a MISSION_END_PHASE), error 0 → completed-class
        assert mission.phase in ("charge", "hmPostMsn", "stop")

    def test_cleaning_then_stop_fires_end(self):
        """run → stop (user stop): the chain registers a mission end."""
        captured = self._run_sequence([
            ("run", 0), ("run", 0), ("stop", 0), ("stop", 0),
        ])
        assert len(captured) == 1

    def test_stuck_sequence_carries_nstuck_delta(self):
        """run → stuck (nStuck increments) → charge: end record carries a
        positive nstuck_delta so the classifier can produce a stuck result."""
        captured = self._run_sequence([
            ("run", 0), ("stuck", 1), ("charge", 1), ("charge", 1),
        ])
        assert len(captured) == 1
        # nstuck_delta computed as end nStuck - start nStuck = 1 - 0,
        # passed as a keyword argument to async_record_mission.
        assert captured[0].get("nstuck_delta", 0) >= 1
        # the stuck-recovery classifier should have flagged this as a stuck
        # outcome (resumed or abandoned), proving the chain wired it through
        assert captured[0].get("result_override") in (
            "stuck_and_resumed", "stuck_and_abandoned",
        )

    def test_no_end_without_cleaning_phase(self):
        """charge → charge with no prior cleaning phase: must NOT fire an end
        (robot was just sitting on the dock, never ran a mission)."""
        captured = self._run_sequence([
            ("charge", 0), ("charge", 0),
        ])
        assert len(captured) == 0

    def test_pause_does_not_end_mission(self):
        """run → pause → run: a mid-mission pause must not register an end;
        the mission continues."""
        captured = self._run_sequence([
            ("run", 0), ("pause", 0), ("run", 0),
        ])
        assert len(captured) == 0


class TestPhaseTrackingReplayGuard:
    """A phase flipping back to run/hmMidMsn/evac under an mssnStrtTm that
    MissionStore already holds a terminal record for is a post-terminal
    replay pulse, not a genuine new mission start."""

    def test_replay_pulse_does_not_restart_timer_or_reopen_mission(self):
        hass, entry, _recorded, mission_store = callback_env()
        mts = MagicMock()
        mts.mission_id = None
        entry.runtime_data.mission_timer_store = mts
        cb = make_mission_callback(hass, entry)
        captured: list[dict] = []

        async def _capture(*args, **kwargs):
            captured.append(dict(kwargs))

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, \
             callbacks_clock():
            mock_record.side_effect = _capture
            for phase, nstuck in [
                ("run", 0), ("run", 0), ("charge", 0), ("charge", 0),
            ]:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))
            assert len(captured) == 1

            mission_store.records = [record_of({
                "id": "m_1700000000",
                "started_at": _iso(1700000000),
                "result": "completed",
            })]
            mts.reset_mock()

            for phase, nstuck in [("run", 0), ("charge", 0), ("charge", 0)]:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))

        assert len(captured) == 1
        mts.on_phase_run.assert_not_called()
        mts.clear.assert_not_called()

    def test_old_terminal_record_does_not_suppress_genuine_segment_resume(self):
        """980/900-series keeps mssnStrtTm across multi-recharge segments: a
        terminal record whose ended_at is far older than the re-delivery
        window is a real segment resume, so the phase guard must not treat
        it as a replay pulse."""
        hass, entry, _recorded, mission_store = callback_env()
        mts = MagicMock()
        mts.mission_id = None
        entry.runtime_data.mission_timer_store = mts
        cb = make_mission_callback(hass, entry)
        captured: list[dict] = []

        async def _capture(*args, **kwargs):
            captured.append(dict(kwargs))


        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record,              callbacks_clock():
            mock_record.side_effect = _capture
            for phase, nstuck in [
                ("run", 0), ("run", 0), ("charge", 0), ("charge", 0),
            ]:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))
            assert len(captured) == 1

            # Terminal record from LONG ago (started_at == ended_at, old timestamp).
            old_ts = 1700000000  # 2.7 years before the live clock — well outside window
            mission_store.records = [record_of({
                "id": "m_1700000000",
                "started_at": _iso(old_ts),
                "ended_at": _iso(old_ts),
                "result": "completed",
            })]
            mts.reset_mock()

            for phase, nstuck in [("run", 0), ("charge", 0), ("charge", 0)]:
                cb(phase_message(phase, nstuck=nstuck))
            hass.loop.run_until_complete(asyncio.sleep(0))

        # Genuine resume: a second mission record gets recorded and the timer
        # tracks the resumed segment.
        assert len(captured) == 2
        mts.on_phase_run.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 bug-hunt round 5 — glue paths with no direct test coverage yet
# ─────────────────────────────────────────────────────────────────────────────

class TestCrossCorrCaptureGlue:
    """v3.3.0 CROSS-CORR — the mission-start capture closure itself
    (hass.states read, robot_profile_store.record_correlation_snapshot
    call, async_save scheduling) was only ever exercised accidentally
    (as the source of the isinstance-guard fix); this exercises it on
    purpose, end to end through make_mission_callback."""

    def _msg(self, phase: str, mssn_strt_tm: int = 1700000000) -> dict:
        return {"state": {"reported": {"cleanMissionStatus": {
            "phase": phase, "sqft": 100, "mssnStrtTm": mssn_strt_tm,
            "initiator": "schedule", "error": 0,
        }}}}

    def test_snapshot_captured_and_saved_on_mission_start(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback
        hass, entry, _recorded, _store = callback_env()
        entry.options = {"correlation_entities": ["sensor.humidity"]}
        rps = MagicMock()
        entry.runtime_data.robot_profile_store = rps
        rps.async_save = AsyncMock()

        humid_state = MagicMock()
        humid_state.state = "63.5"
        hass.states.get.return_value = humid_state

        # callback_env's hass.async_create_task CLOSES the coroutine
        # (avoids "never awaited" warnings) instead of running it — so we
        # capture+run it ourselves to observe the actual async_save call,
        # same technique the fixture itself uses for _capture_append.
        created: list[Any] = []

        def _capture_task(_hass, coro, name=None, **_kw):
            created.append(coro)

        # On the entry since 4.5.0, so an unload waits for the save.
        entry.async_create_task = _capture_task

        cb = make_mission_callback(hass, entry)
        cb(self._msg("run"))
        # The capture runs via call_soon_threadsafe on hass.loop — drain it.
        hass.loop.run_until_complete(asyncio.sleep(0))

        rps.record_correlation_snapshot.assert_called_once()
        args = rps.record_correlation_snapshot.call_args[0]
        assert args[0] == {"sensor.humidity": 63.5}
        assert len(created) == 1
        hass.loop.run_until_complete(created[0])
        rps.async_save.assert_awaited_once_with(hass, entry.entry_id)

    def test_no_snapshot_when_not_configured(self):
        """Opt-in contract: no configured entities → hass.states never
        touched, robot_profile_store never called."""
        from custom_components.roomba_plus.callbacks import make_mission_callback
        hass, entry, _recorded, _store = callback_env()
        entry.options = {}
        rps = MagicMock()
        entry.runtime_data.robot_profile_store = rps

        cb = make_mission_callback(hass, entry)
        cb(self._msg("run"))
        hass.loop.run_until_complete(asyncio.sleep(0))

        rps.record_correlation_snapshot.assert_not_called()
        hass.states.get.assert_not_called()

    def test_unreadable_sensor_state_skipped_not_raised(self):
        """A configured entity in an unavailable/unknown state must not
        crash the mission-start path — it's just excluded from the
        snapshot."""
        from custom_components.roomba_plus.callbacks import make_mission_callback
        hass, entry, _recorded, _store = callback_env()
        entry.options = {"correlation_entities": ["sensor.broken"]}
        rps = MagicMock()
        entry.runtime_data.robot_profile_store = rps
        rps.async_save = AsyncMock()

        broken_state = MagicMock()
        broken_state.state = "unavailable"
        hass.states.get.return_value = broken_state

        cb = make_mission_callback(hass, entry)
        cb(self._msg("run"))  # must not raise
        hass.loop.run_until_complete(asyncio.sleep(0))

        # float("unavailable") fails → no values → nothing recorded/saved
        rps.record_correlation_snapshot.assert_not_called()
        rps.async_save.assert_not_awaited()


# ─────────────────────────────────────────────────────────────────────────────
# v3.4.0 GS-SMART-COVERAGE
# ─────────────────────────────────────────────────────────────────────────────

class TestTheTravelSignalIsReadDuringCleaning:
    """The travel read and its evaluation both sat inside the
    `phase != "run"` branch. Travel happens DURING `run`.

    So the field was only ever looked at in phases where it cannot be 1,
    `was_travelling` stayed False for whole missions, and the return
    edge could not fire once. @ScenicSystemsLLC captured nine unbroken
    seconds of `operatingMode: 1` at a confirmed room boundary and the
    display did not move.

    His Braava is the other half of the proof: she emits no travel
    signal at all, and her display advanced anyway -- late, through the
    phase route, which needs `hmPostMsn` and was correctly placed in
    that same branch. One misplacement, two opposite symptoms.
    """

    def test_a_run_phase_flip_is_an_edge(self) -> None:
        """His capture, reduced: cleaning, nine seconds of travel,
        cleaning again -- all while the phase never leaves `run`."""
        # THIS USED TO TEST ITSELF. It reimplemented the edge detection
        # inline -- `if was and not now: returns += 1` -- and asserted on
        # its own copy, so it passed whatever production did. Reintroducing
        # the very fault this class documents (the read moved into a
        # `phase != "run"` branch) left it green. It now drives the
        # production function, possible since Group 5 lifted it out.
        from custom_components.roomba_plus.callbacks import (
            _evaluate_travel_edge,
            _MissionState,
        )

        samples = [
            ("run", 2), ("run", 2), ("run", 1), ("run", 1),
            ("run", 1), ("run", 2), ("run", 2),
        ]

        ms = _MissionState()
        returns = 0
        for _phase, mode in samples:
            travelling = bool(mode & 1)
            if _evaluate_travel_edge(ms, travelling):
                returns += 1
            ms.was_travelling = travelling   # what the caller does next

        assert returns == 1, "one boundary crossing, one advance"

    def test_a_phase_that_never_leaves_run_still_yields_edges(self) -> None:
        """The `soho` case in one line: no phase ever changes, so the
        phase route contributes nothing and the travel route is the only
        one that can work."""
        phases = {p for p, _ in [("run", 2), ("run", 1), ("run", 2)]}

        from custom_components.roomba_plus.callbacks import (
            _ROOM_TRANSITION_CANDIDATE_PHASES,
        )

        assert not phases & set(_ROOM_TRANSITION_CANDIDATE_PHASES)


class TestTheRoomFloorAgainstARealMission:
    """@AlakazipLabs' i3 on `daredevil` 2.6.0, an ordered three-room run
    from the dock, recalled unfinished after 51 minutes. Their own stack,
    not this integration -- so the timeline is an independent check of
    the logic rather than of the code.

        mode 1  12 s      leaving the dock
        mode 2  4.8 min   room 1
        mode 1  11.3 min  drive to room 2
        mode 2  17.3 min  room 2
        mode 1  69 s      drive to room 3
        mode 2  16.2 min  room 3, cut short by the recall

    Phase stayed `run` throughout: zero non-run phases in 51 minutes. So
    on this firmware, as on the S9-series, the driving signal is the only
    boundary marker in the shadow.

    THE ONE-MINUTE FLOOR EARNS ITS PLACE HERE. The drive off the dock
    ends 12 seconds into the mission and is not a room change; every
    real boundary follows minutes of cleaning.

    AND IT SETTLES THAT DURATION IS USELESS as a discriminator -- an idea
    considered and dropped. Their drives ran 12 seconds, 69 seconds and
    **11.3 minutes**, the long one probably the robot re-finding itself
    on a cold map. Nothing separates a boundary from a reposition by how
    long the drive took.
    """

    #: (operatingMode, seconds, what it was)
    TIMELINE = [
        (1, 12, "leaving the dock"),
        (2, 288, "room 1"),
        (1, 678, "drive to room 2"),
        (2, 1037, "room 2"),
        (1, 69, "drive to room 3"),
        (2, 970, "room 3"),
    ]

    @classmethod
    def _advances(cls, floor_sec):
        was_travelling, in_room, out = False, 0.0, []
        for mode, duration, label in cls.TIMELINE:
            travelling = bool(mode & 1)
            if was_travelling and not travelling:
                advanced = in_room >= floor_sec
                out.append((label, in_room, advanced))
                if advanced:
                    in_room = 0.0
            if not travelling:
                in_room += duration
            was_travelling = travelling
        return out

    def test_the_dock_departure_is_not_a_room_change(self) -> None:
        from custom_components.roomba_plus.callbacks import (
            _ROOM_TRANSITION_MIN_SECONDS,
        )

        first = self._advances(_ROOM_TRANSITION_MIN_SECONDS)[0]

        assert first[0] == "room 1"
        assert first[2] is False, "12 s off the dock is not a boundary"

    def test_both_real_boundaries_advance(self) -> None:
        from custom_components.roomba_plus.callbacks import (
            _ROOM_TRANSITION_MIN_SECONDS,
        )

        advanced = [
            label
            for label, _elapsed, ok in self._advances(
                _ROOM_TRANSITION_MIN_SECONDS
            )
            if ok
        ]

        assert advanced == ["room 2", "room 3"]

    def test_an_eleven_minute_drive_is_still_one_edge(self) -> None:
        """Their longest drive was 11.3 minutes. However long it runs, a
        drive that ends is one boundary, not several."""
        from custom_components.roomba_plus.callbacks import (
            _ROOM_TRANSITION_MIN_SECONDS,
        )

        assert len(self._advances(_ROOM_TRANSITION_MIN_SECONDS)) == 3

    def test_no_floor_would_count_the_dock_departure(self) -> None:
        """Without a floor the mission starts one room ahead of itself,
        and stays wrong for the rest of the run."""
        first = self._advances(0)[0]

        assert first[2] is True, "this is what the floor exists to stop"


class TestTheRobotLearnsItsOwnRoomTimes:
    """@ScenicSystemsLLC watched his robot finish the Hallway and dock
    while the display still read Guest Bathroom -- the fourth run of the
    same two rooms, and the display never moved once.

    THREE FAULTS IN ONE CHAIN, and 4.2.4 fixed the least important of
    them.

    1. `cleaned_in_room` was declared, read in the confirmation
       condition, reset after an advance -- and assigned True NOWHERE.
       So `_returned_from_travel and cleaned_in_room` could never hold,
       the travel route was unreachable, and every transition fell
       through to the phase route.

    2. The phase route requires a per-room estimate, and his robot runs
       in auto pass mode, where the cloud offers none BY DESIGN -- the
       robot decides passes at runtime, so there is nothing to estimate.
       The fallback is a whole-house mean divided by this mission's room
       count: 5.9 hours per room, a threshold no real mission crosses.

    3. And we measured the real figure the whole time. The progress
       sensor shows `time_in_current_room_sec` every thirty seconds, and
       it was discarded at exactly the moment it became final.

    His question was the right one: four real runs, nothing learned.
    """

    def test_a_measured_room_time_is_written_and_found(self) -> None:
        """The write and the lookup have to agree on the key, or the
        measurement lands somewhere nobody reads -- which is the same
        shape of fault as the one above."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.sensor_rooms import (
            cached_room_seconds,
        )

        profile = SimpleNamespace(room_estimate_cache={})
        entry = SimpleNamespace(
            runtime_data=runtime_data(robot_profile_store=profile)
        )

        _remember_measured_room_time(entry, "Hallway", 989.8)

        assert cached_room_seconds(entry, "Hallway") == 989.8
        assert cached_room_seconds(entry, "Kitchen") is None

    def test_the_run_is_logged_with_the_record_id_of_its_mission(self) -> None:
        """So exclude_mission_from_learning finds it by the mission's id
        (B10); the record will be "m_<start>"."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.room_times import mission_keys

        profile = SimpleNamespace(room_estimate_cache={}, room_runs=[])
        entry = SimpleNamespace(runtime_data=runtime_data(robot_profile_store=profile))

        _remember_measured_room_time(entry, "Hallway", 989.8, mode=2, mission_start_ts=1_795_000_000)

        assert profile.room_runs == [{
            "mission": "id:m_1795000000", "room": "Hallway", "mode": "vacuum",
            "seconds": 989.8, "excluded": False,
        }]
        assert profile.room_runs[0]["mission"] in mission_keys(record_of({"id": "m_1795000000"}))

    def test_nothing_is_stored_for_a_zero_or_missing_time(self) -> None:
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )

        profile = SimpleNamespace(room_estimate_cache={})
        entry = SimpleNamespace(
            runtime_data=runtime_data(robot_profile_store=profile)
        )

        for bad in (None, 0, -5):
            _remember_measured_room_time(entry, "Hallway", bad)
        _remember_measured_room_time(entry, None, 100)

        assert profile.room_estimate_cache == {}


class TestLastCleanedRoomsReportsWhatWasCleaned:
    """The attribute named rooms that were cleaned and showed rooms that
    were requested -- or worse, rooms from a mission two runs back.

    THE COMPLETED-ROOM SOURCE IS PRIME-ONLY. `timeline.finEvents`
    carries real completions with a status; a Classic record has no
    timeline at all. So the resolution returned nothing every time, the
    vacuum entity kept its last successful answer, and
    @ScenicSystemsLLC saw all seven rooms of a whole-house run still
    listed after two separate two-room missions.

    The requested list was the obvious substitute and the wrong one: it
    is resolved at mission START, so a room the robot never reached --
    flat battery, stuck, cancelled -- is in it all the same. Naming a
    plan in a field called `last_cleaned_rooms` is worse than naming
    nothing.

    Room tracking confirms transitions from observations now, on both
    generations. The rooms it advanced through are rooms the robot
    worked in, which is the honest Classic answer and did not exist
    before this release.
    """

    @staticmethod
    def _observed(planned, index):
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import _observed_rooms

        return _observed_rooms(
            SimpleNamespace(
                runtime_data=runtime_data(
                    mission_timer_store=SimpleNamespace(
                        planned_rooms=planned, current_room_idx=index
                    )
                )
            )
        )

    def test_a_completed_run_lists_every_room(self) -> None:
        assert self._observed(["A", "B", "C"], 2) == ["A", "B", "C"]

    def test_the_current_room_counts_as_worked_in(self) -> None:
        """Advancing INTO a room is what confirms the previous one
        finished, so the room the tracker is showing has been worked
        in."""
        assert self._observed(["A", "B"], 1) == ["A", "B"]

    def test_a_mission_cut_short_lists_only_what_it_reached(self) -> None:
        """The whole point: a room the robot never got to must not be
        reported as cleaned."""
        assert self._observed(["Guest Bathroom", "Hallway"], 0) == [
            "Guest Bathroom"
        ]

    def test_nothing_tracked_yields_nothing(self) -> None:
        """None means "fall back to the requested list", which the
        caller handles -- not "no rooms were cleaned". Since 4.2.13 an
        empty list says the second (TestAReachedRoomIsNotACleanedRoom)."""
        assert self._observed([], 0) is None

    def test_an_index_past_the_end_does_not_overrun(self) -> None:
        assert self._observed(["A", "B"], 99) == ["A", "B"]


class TestMeasuredRoomTimesAverage:
    """Keeping only the latest measurement made the estimate swing with
    each run. @ScenicSystemsLLC's Guest Bathroom measured 232, 220, 197
    and 250 seconds across four missions -- a 25% spread the estimate
    followed exactly, and no sign of settling.

    PER CLEANING MODE, because a mop pass and a vacuum pass over the
    same floor are not the same room to a robot. Averaging them
    together produces a figure that describes neither, which is why the
    cloud keys its own estimates by parameters too.
    """

    @staticmethod
    def _store():
        from types import SimpleNamespace

        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore

        profile = RobotProfileStore()
        return profile, SimpleNamespace(
            runtime_data=runtime_data(robot_profile_store=profile)
        )

    def test_four_runs_average(self) -> None:
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )

        profile, entry = self._store()
        for seconds in (232.0, 220.0, 197.0, 250.0):
            _remember_measured_room_time(entry, "Guest Bathroom", seconds, mode=2)

        # The exact mean of the four, not a rounded running one:
        # rounding at each step compounded and produced 224.7.
        assert profile.room_estimate_cache[
            "Guest Bathroom|measured|vacuum"
        ] == 224.75
        assert profile.room_estimate_cache[
            "Guest Bathroom|measured|vacuum|count"
        ] == 4.0

    def test_each_figure_is_noted_for_the_mission(self) -> None:
        """B9 (4.6.0): what room tracking learned goes on the mission
        record, through the timer store."""
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        profile, entry = self._store()
        entry.runtime_data.mission_timer_store = MissionTimerStore()
        _remember_measured_room_time(entry, "Hall", 123.44, mode=2)
        assert entry.runtime_data.mission_timer_store.learned_rooms == [
            {"room": "Hall", "seconds": 123.4, "accepted": True, "reason": None},
        ]

    def test_modes_do_not_mix(self) -> None:
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )

        profile, entry = self._store()
        _remember_measured_room_time(entry, "Bath", 200.0, mode=2)
        _remember_measured_room_time(entry, "Bath", 900.0, mode=6)

        assert profile.room_estimate_cache["Bath|measured|vacuum"] == 200.0
        assert profile.room_estimate_cache["Bath|measured|vacuum_mop"] == 900.0

    def test_the_travel_bit_does_not_split_a_mode(self) -> None:
        """4.2.15: bit 0 of operatingMode is travel. Vacuuming while
        driving (3) and vacuuming (2) are the same job, and were two
        buckets."""
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )

        profile, entry = self._store()
        _remember_measured_room_time(entry, "Bath", 200.0, mode=2)
        _remember_measured_room_time(entry, "Bath", 300.0, mode=3)

        assert profile.room_estimate_cache["Bath|measured|vacuum"] == 250.0

    def test_the_count_is_not_read_as_a_duration(self) -> None:
        """Counts and durations share the room prefix, and the lookup
        takes the smallest value under it. Without a filter, a count of
        4 would be read as a four-second room and win outright."""
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.sensor_rooms import (
            cached_room_seconds,
        )

        profile, entry = self._store()
        for seconds in (232.0, 220.0, 197.0, 250.0):
            _remember_measured_room_time(entry, "Bath", seconds, mode=2)

        assert cached_room_seconds(entry, "Bath") == 224.75

    def test_an_unknown_mode_gets_its_own_bucket(self) -> None:
        """Folding it into a known mode is the mixing this avoids."""
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )

        profile, entry = self._store()
        _remember_measured_room_time(entry, "Bath", 200.0, mode=2)
        _remember_measured_room_time(entry, "Bath", 400.0, mode=None)

        assert profile.room_estimate_cache["Bath|measured|vacuum"] == 200.0
        assert profile.room_estimate_cache["Bath|measured|unknown"] == 400.0


class TestTravelEdgeDrivenThroughTheCallback:
    """The travel-end block of `_on_mission_message`, DRIVEN, not read.

    `soho` robots emit no phase change between rooms, so the room display
    sat on the first planned room for a whole mission (@ScenicSystemsLLC).
    Bit 0 of `operatingMode` is Traveling, and the robot is in the new
    room once the drive ENDS — so the return edge, travel → not-travel,
    is the boundary candidate.

    WHY THIS CLASS EXISTS. The neighbouring tests check the bit decoding
    in isolation, and `test_the_callback_uses_the_return_edge` searches
    the callback's SOURCE for the edge. None drove a message through it,
    so the block was uncovered — and it is the first block Group 5 plans
    to lift into its own method. Refactoring code no test executes is how
    it gets broken; this pins its behaviour first.
    """

    def _msg(self, *, travelling: bool, phase: str = "run") -> dict:
        return {
            "state": {
                "reported": {
                    "cleanMissionStatus": {
                        "phase": phase,
                        "sqft": 100,
                        "mssnStrtTm": 1700000000,
                        "initiator": "schedule",
                        "error": 0,
                        "cycle": "clean",
                        # bit 0 = Traveling
                        "operatingMode": 1 if travelling else 0,
                    },
                    "bbrun": {"nStuck": 0, "hr": 10},
                }
            }
        }

    def _setup(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        mts = TestRoomCompletedEvent()._make_real_mts(entry)
        entry.runtime_data.mission_timer_store = mts
        return hass, entry, mts, make_mission_callback(hass, entry)

    def test_a_travel_signal_is_remembered_for_the_record(self):
        """4.2.15: whether the robot ever reported travelling decides
        whether its recorded rooms are a guess (_rooms_are_guesses)."""
        hass, _entry, _mts, cb = self._setup()

        cb(self._msg(travelling=False))
        hass.loop.run_until_complete(asyncio.sleep(0))
        assert cb.state.saw_travelling is False
        cb(self._msg(travelling=True))
        cb(self._msg(travelling=False))
        hass.loop.run_until_complete(asyncio.sleep(0))
        assert cb.state.saw_travelling is True

    def test_a_departure_alone_does_not_advance(self):
        """Leaving is not arriving. The drive has only begun."""
        hass, _entry, mts, cb = self._setup()

        cb(self._msg(travelling=False))
        cb(self._msg(travelling=True))
        hass.loop.run_until_complete(asyncio.sleep(0))

        assert mts.current_room_idx == 0

    def test_the_return_edge_is_evaluated(self):
        """travel → not-travel reaches the boundary branch. Whether the
        room then advances also depends on the cleaned-here confirmation,
        so this pins that the branch RUNS, via its own logged decision,
        rather than asserting an outcome another gate may veto."""
        import logging

        hass, _entry, _mts, cb = self._setup()
        with _capture_log("custom_components.roomba_plus.callbacks", logging.DEBUG) as log:
            cb(self._msg(travelling=False))
            cb(self._msg(travelling=True))
            cb(self._msg(travelling=False))
            hass.loop.run_until_complete(asyncio.sleep(0))

        assert any("travel ended" in r for r in log), (
            "the return edge never reached the travel-end branch"
        )


import contextlib as _contextlib
from types import SimpleNamespace
from custom_components.roomba_plus import callbacks as cb
from custom_components.roomba_plus.callbacks import _MISSION_END_PHASES
from custom_components.roomba_plus.const import ROOM_TRANSITION_CANDIDATE_PHASES


@_contextlib.contextmanager
def _capture_log(name: str, level: int):
    """Collect formatted log messages from one logger for the block."""
    import logging

    gesammelt: list[str] = []

    class _Sammler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            gesammelt.append(record.getMessage())

    logger = logging.getLogger(name)
    handler = _Sammler(level)
    alt = logger.level
    logger.addHandler(handler)
    logger.setLevel(level)
    try:
        yield gesammelt
    finally:
        logger.removeHandler(handler)
        logger.setLevel(alt)


class TestEvaluateTravelEdgeDirectly:
    """`_evaluate_travel_edge`, tested as the unit it now is.

    Before Group 5 this logic sat inside a 1,230-line closure, reachable
    only by building a whole mission callback and feeding it a message
    sequence. Lifted out, each transition is one line of setup. That is
    the concrete payoff of the extraction, and why the remaining blocks
    are worth the same treatment.
    """

    def _ms(self, *, was_travelling: bool, started_at=None):
        from custom_components.roomba_plus.callbacks import _MissionState

        ms = _MissionState()
        ms.was_travelling = was_travelling
        ms.travel_started_at = started_at
        return ms

    def test_the_return_edge_with_a_known_start_is_a_boundary(self):
        from custom_components.roomba_plus.callbacks import _evaluate_travel_edge

        ms = self._ms(was_travelling=True, started_at=0.0)

        assert _evaluate_travel_edge(ms, False) is True
        assert ms.travel_started_at is None, "the drive is over"

    def test_the_return_edge_without_a_start_is_not(self):
        """A return with no recorded departure — e.g. after a restart
        mid-drive — cannot vouch for a boundary."""
        from custom_components.roomba_plus.callbacks import _evaluate_travel_edge

        ms = self._ms(was_travelling=True, started_at=None)

        assert _evaluate_travel_edge(ms, False) is False

    def test_a_departure_records_the_start_and_is_not_a_boundary(self):
        from custom_components.roomba_plus.callbacks import _evaluate_travel_edge

        ms = self._ms(was_travelling=False)

        assert _evaluate_travel_edge(ms, True) is False
        assert ms.travel_started_at is not None

    def test_no_operating_mode_fires_neither_edge(self):
        """`travelling is None` — the robot sent nothing usable."""
        from custom_components.roomba_plus.callbacks import _evaluate_travel_edge

        ms = self._ms(was_travelling=True, started_at=0.0)

        assert _evaluate_travel_edge(ms, None) is False
        assert ms.travel_started_at == 0.0, "an unknown mode must not clear it"

    def test_it_does_not_update_was_travelling_itself(self):
        """The caller does that, after using the result. If this ever
        started writing it, the caller's own update would run on a value
        already changed underneath it."""
        from custom_components.roomba_plus.callbacks import _evaluate_travel_edge

        ms = self._ms(was_travelling=True, started_at=0.0)
        _evaluate_travel_edge(ms, False)

        assert ms.was_travelling is True


class TestEndGateInvariant:
    """The assumption the end gate stands on, pinned.

    The end-of-mission decision and its diagnostic log both depend on
    `ms.end_signal_first_ts`. For an AMBIGUOUS end phase the time gate is
    measured from it — so it must be set by the time the streak reaches
    the debounce count. That is not enforced by the gate. It is set in a
    different block of the callback, when a streak starts.

    Until Group 5 the decision and the log each computed the gate on
    their own, and they disagreed exactly where this invariant would be
    broken: the log guarded `first_ts == 0` as "held for 0 s", the
    decision took `monotonic() - 0` as "held since boot". They agreed in
    practice only because this invariant held. Now they share one
    computation; this test is what keeps that safe if the streak logic
    is ever changed.
    """

    def test_a_running_ambiguous_streak_always_has_a_start_time(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        cb = make_mission_callback(hass, entry)

        cb(phase_message("run"))
        for _ in range(3):
            cb(phase_message("charge"))          # ambiguous end phase
            ms = cb.state
            if ms.end_signal_streak >= 1:
                assert ms.end_signal_first_ts > 0, (
                    "an ambiguous end streak is running with no start "
                    "time — the time gate would measure from zero"
                )

    def test_an_unambiguous_end_sets_the_streak_without_a_start_time(self):
        """The one case where first_ts stays 0 on purpose: an unambiguous
        terminal phase jumps straight to the debounce count. Safe only
        because the gate does not consult the time for unambiguous
        phases — pinned so that stays visible."""
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        cb = make_mission_callback(hass, entry)

        cb(phase_message("run"))
        # `stop` is the only end phase that is NOT a room-transition
        # candidate — `charge` and `hmPostMsn` both are, which is exactly
        # why they need the time gate. (First draft of this test used
        # hmPostMsn and failed: it is ambiguous.)
        cb(phase_message("stop"))
        # `stop` ends the mission, which schedules the record write; let
        # it finish rather than leave a pending task behind.
        hass.loop.run_until_complete(asyncio.sleep(0.05))

        assert cb.state.end_signal_first_ts == 0.0


class TestHandleMissionStartDemandOverride:
    """The non-obvious output of `_handle_mission_start`.

    When the DirtThresholdManager fired a start within the last 30 s, the
    mission's initiator is overridden to "demand" — on a COPY, returned
    to the caller, which records it. Every existing test set
    `demand_triggered_ts = None`, so this path was never exercised, and
    it is exactly the part the Group 5 extraction could break silently:
    if the caller dropped the return value, missions would be recorded
    with the robot's own initiator and nothing would fail.
    """

    def _call(self, *, demand_ts):
        import time

        from custom_components.roomba_plus.callbacks import (
            _handle_mission_start,
            _MissionState,
        )

        hass, entry, _, _ = callback_env()
        entry.runtime_data.demand_triggered_ts = (
            None if demand_ts is None else time.monotonic() - demand_ts
        )
        entry.runtime_data.presence_manager = None
        entry.options = {}
        mission = {"phase": "run", "initiator": "schedule", "cycle": "clean",
                   "mssnStrtTm": 1700000000}
        reported = {"cleanMissionStatus": mission, "bbrun": {"nStuck": 0}}
        ms = _MissionState()
        ergebnis = _handle_mission_start(
            ms, hass, entry,
            phase="run", reported=reported, mission=status_of(mission),
            candidate_cycle="clean", candidate_mission_start_ts=1700000000,
        )
        return ergebnis, mission, entry

    def test_a_recent_demand_start_overrides_the_initiator(self):
        ergebnis, original, entry = self._call(demand_ts=5.0)

        assert ergebnis.initiator == "demand"
        assert original["initiator"] == "schedule", (
            "the override must be on a copy — the reported state it came "
            "from is shared and must not be mutated"
        )
        assert entry.runtime_data.demand_triggered_ts is None, "consumed once"

    def test_a_stale_demand_start_is_ignored(self):
        """Older than 30 s: the start was the robot's own."""
        ergebnis, _original, _entry = self._call(demand_ts=45.0)

        assert ergebnis.initiator == "schedule"

    def test_no_demand_leaves_the_mission_untouched(self):
        ergebnis, original, _entry = self._call(demand_ts=None)

        assert ergebnis == status_of(original)


class TestTheStartIsAnEvent:
    """B2 (4.6.0): `_handle_mission_start` fires
    `roomba_plus_mission_started`, after the demand override, with the
    mission's scope and rooms."""

    def test_fires_once_with_the_demand_initiator(self):
        import time

        from custom_components.roomba_plus.callbacks import (
            _handle_mission_start,
            _MissionState,
        )
        from custom_components.roomba_plus.const import EVENT_MISSION_STARTED

        hass, entry, _, _ = callback_env()
        entry.runtime_data.demand_triggered_ts = time.monotonic() - 5.0
        entry.runtime_data.presence_manager = None
        entry.options = {}
        mission = {"phase": "run", "initiator": "schedule", "cycle": "clean",
                   "mssnStrtTm": 1700000000, "nMssn": 42}
        reported = {"cleanMissionStatus": mission, "bbrun": {"nStuck": 0}, "batPct": 97}
        ms = _MissionState()
        _handle_mission_start(
            ms, hass, entry,
            phase="run", reported=reported, mission=status_of(mission),
            candidate_cycle="clean", candidate_mission_start_ts=1700000000,
        )
        # A second message of the same mission is no new start.
        _handle_mission_start(
            ms, hass, entry,
            phase="run", reported=reported, mission=status_of(mission),
            candidate_cycle="clean", candidate_mission_start_ts=1700000000,
        )
        payloads = [
            c.args[1] for c in hass.bus.async_fire.call_args_list
            if c.args and c.args[0] == EVENT_MISSION_STARTED
        ]
        assert len(payloads) == 1
        payload = payloads[0]
        assert payload["entry_id"] == entry.entry_id
        assert payload["initiator"] == "demand"
        assert payload["scope"] == ms.current_mission_scope
        assert payload["rooms"] == list(ms.current_mission_zones)
        assert payload["mission_number"] == 42
        # B12 (4.6.0): the battery at the start is kept for the record.
        assert entry.runtime_data.mission_battery["start"] == 97


class TestEndGateRoomChecksDirectly:
    """The end gate's two room checks, tested as units.

    Until Group 5 both were closures inside `_on_mission_message`, reachable
    only through a whole mission callback. They decide whether an
    ambiguous end phase is a pause between rooms — the v2.9.0 fix Thonno
    prompted when a two-room mission was closed after the first room.
    Each case is now one line of setup.
    """

    START = 1789747781

    def _entry(self, *, records=None, planned=None, idx=0, estimates=None,
               regions=None, cloud=True):
        entry = make_entry()
        if cloud:
            entry.runtime_data.cloud_coordinator = MagicMock()
            entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions(records or [])
        else:
            entry.runtime_data.cloud_coordinator = None
        mts = MagicMock()
        mts.planned_rooms = planned if planned is not None else ["A", "B", "C"]
        mts.current_room_idx = idx
        mts.room_estimates_sec = estimates if estimates is not None else [600.0, 500.0, 900.0]
        mts.total_estimated_sec = 2000.0 if estimates is None else None
        entry.runtime_data.mission_timer_store = mts
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {"state": {"reported": {
            "lastCommand": {"regions": regions if regions is not None else [
                {"region_id": "1"}, {"region_id": "2"}, {"region_id": "3"}]},
        }}}
        return entry

    def _ms(self):
        from custom_components.roomba_plus.callbacks import _MissionState

        ms = _MissionState()
        ms.mission_start_ts = self.START
        return ms

    def _record(self, *, start=START, done=("1", "2", "3"), status=0):
        return {"startTime": start, "timeline": {"finEvents": [
            {"type": "room", "room": {"rid": rid, "status": status}} for rid in done
        ]}}

    # ── _cloud_confirms_all_rooms_done ──────────────────────────────────

    def test_the_cloud_confirms_when_every_planned_room_finished(self):
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record()])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is True

    def test_one_unfinished_room_is_not_a_confirmation(self):
        """`all()`, not `any()` — a partial finish must not close the mission."""
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(done=("1", "2"))])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is False

    def test_status_six_counts_as_finished_too(self):
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(status=6)])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is True

    @pytest.mark.parametrize("status", [3, 5, 7, 8])
    def test_a_closed_or_skipped_room_counts_too(self, status):
        """4.4.2, @Thonno's i7+: a room skipped on lewis ends on 3."""
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(status=status)])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is True

    def test_a_pass_with_more_to_follow_does_not(self):
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(status=1)])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is False

    def test_another_missions_record_is_not_evidence(self):
        """Matched by start time within 120 s. A record from a different
        mission must not vouch for this one."""
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(start=self.START + 121)])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is False

    def test_the_120_second_window_is_inclusive(self):
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(records=[self._record(start=self.START + 120)])
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is True

    def test_without_cloud_there_is_no_confirmation(self):
        from custom_components.roomba_plus.callbacks import _cloud_confirms_all_rooms_done

        entry = self._entry(cloud=False)
        assert _cloud_confirms_all_rooms_done(self._ms(), entry, ["1", "2", "3"]) is False

    # ── _has_unvisited_planned_rooms ────────────────────────────────────

    def test_rooms_ahead_of_the_index_are_unvisited(self):
        """The case the v2.9.0 fix exists for: first of three rooms, an
        end phase arrives — that is a pause, not the end."""
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        assert _has_unvisited_planned_rooms(self._ms(), self._entry(idx=0)) is True

    def test_on_the_last_room_nothing_is_unvisited(self):
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        assert _has_unvisited_planned_rooms(self._ms(), self._entry(idx=2)) is False

    def test_rooms_seen_by_position_count_in_any_order(self):
        """4.4.0: the last planned room first, then the others."""
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        entry = self._entry(idx=0)
        entry.runtime_data.mission_timer_store.visited_rooms = [2, 0]
        entry.runtime_data.mission_timer_store.rooms_from_positions = False
        assert _has_unvisited_planned_rooms(self._ms(), entry) is True
        entry.runtime_data.mission_timer_store.visited_rooms = [2, 0, 1]
        assert _has_unvisited_planned_rooms(self._ms(), entry) is False

    def test_a_whole_home_runs_rooms_are_no_plan(self):
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        entry = self._entry(idx=0)
        entry.runtime_data.mission_timer_store.rooms_from_positions = True
        assert _has_unvisited_planned_rooms(self._ms(), entry) is False

    def test_the_cloud_overrides_a_stale_room_index(self):
        """The index stopped early, but the cloud says every room
        finished. The cloud wins — otherwise the mission waits out the
        whole 90 s suppression cap for rooms that are already done."""
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        entry = self._entry(idx=0, records=[self._record()])
        assert _has_unvisited_planned_rooms(self._ms(), entry) is False

    def test_without_any_estimate_the_plan_is_not_trusted(self):
        """No per-room or total estimate means the plan cannot be
        tracked, so it must not hold a mission open."""
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        entry = self._entry(estimates=[None, None, None])
        assert _has_unvisited_planned_rooms(self._ms(), entry) is False

    def test_without_a_plan_nothing_is_unvisited(self):
        from custom_components.roomba_plus.callbacks import _has_unvisited_planned_rooms

        assert _has_unvisited_planned_rooms(self._ms(), self._entry(planned=[])) is False


class TestTheStuckTimeReachesTheClassifier:
    """The classifier counts only what happened AFTER the stuck; it needs the
    wall-clock time the mission callback saw it. Without it every call would
    get 0 and quietly fall back to the old elapsed-time test."""

    def test_the_wall_clock_time_of_the_stuck_is_passed(self):
        seen: list[float] = []

        def _spy(entry, mission, stuck_at):
            seen.append(stuck_at)
            return None

        with patch("custom_components.roomba_plus.callbacks._mission_recovered_after_stuck",
                   side_effect=_spy):
            # Stopped, not driven home: a robot that drove home itself is
            # resumed without asking the cloud (@msva17's Braava, #286).
            TestStuckBypassMissionCallback()._run_phases([
                ("run", 0), ("stuck", 1), ("run", 1), ("stop", 1), ("charge", 1),
            ])
        # _patch_callbacks_time makes time() return 1000.0.
        assert seen == [1000.0]


# ── formerly tests/test_coverage_callbacks.py ───────────────────────────────────
#
# callbacks.py — quality scale, test-coverage.
#
# Recording a finished mission also feeds the robot profile (relocation
# baseline, battery capacity, lifetime energy), resets the skip counter, and
# schedules the repair checks. None of that ran in a test: the existing
# fixtures never carried navigation or battery data, and no hass was
# 'running'.

def _seed_entry(store, hr=500):
    entry = make_entry()
    entry.runtime_data.maintenance_store = store
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.roomba.master_state = {"state": {"reported": {}}}
    # `hass` lives on runtime data. A ConfigEntry has no `hass`, and a
    # bare MagicMock answering one hid that the save never ran.
    entry.runtime_data.hass_ref = MagicMock()
    del entry.hass
    entry.entry_id = "e1"
    return entry, {"bbrun": {"hr": hr}}


class TestSeedMaintenanceBaselines:
    """A used robot added to HA: each part's baseline is its current
    runtime, so remaining life is not computed from zero hours."""

    def _store(self, **seeded):
        s = SimpleNamespace(
            async_save=MagicMock(return_value="save"),   # handed to a mock hass, never awaited
            note_hours=MagicMock(return_value=False),
        )
        for slot in ("filter", "brush", "side_brush", "clean_base_bag"):
            setattr(s, f"{slot}_baseline_seeded", seeded.get(slot, False))
            setattr(s, f"{slot}_reset_history", None)
            setattr(s, f"{slot}_reset_hr", 0)
        return s

    def test_unseeded_parts_start_at_the_current_runtime(self):
        store = self._store(brush=True)
        entry, reported = _seed_entry(store)
        cb._seed_maintenance_baselines(entry, reported)
        assert store.filter_reset_hr == 500 and store.filter_baseline_seeded is True
        assert store.brush_reset_hr == 0, "an already seeded part is left alone"
        # On the entry since 4.5.0, through the hass on the runtime data.
        entry.async_create_task.assert_called_once()
        assert entry.async_create_task.call_args.args[0] is entry.runtime_data.hass_ref

    def test_a_part_with_reset_history_is_not_reseeded(self):
        store = self._store()
        store.filter_reset_history = [{"hr": 100}]
        entry, reported = _seed_entry(store)
        cb._seed_maintenance_baselines(entry, reported)
        assert store.filter_reset_hr == 0

    def test_no_runtime_yet_seeds_nothing(self):
        store = self._store()
        entry, reported = _seed_entry(store, hr=0)
        cb._seed_maintenance_baselines(entry, reported)
        assert store.filter_baseline_seeded is False

    def test_the_hours_of_an_earlier_message_count(self):
        """A message carries only what changed."""
        store = self._store()
        entry, reported = _seed_entry(store)
        entry.runtime_data.roomba.master_state = {"state": {"reported": reported}}
        cb._seed_maintenance_baselines(entry, {"cleanMissionStatus": {"phase": "run"}})
        assert store.side_brush_reset_hr == 500

    def test_nothing_to_seed_saves_nothing(self):
        store = self._store(filter=True, brush=True, side_brush=True, clean_base_bag=True)
        entry, reported = _seed_entry(store)
        cb._seed_maintenance_baselines(entry, reported)
        entry.runtime_data.hass_ref.async_create_task.assert_not_called()

    def test_a_new_hour_on_the_meter_is_remembered_and_saved(self):
        """@tankdeer: a 600 does not send its hours again after a reconnect."""
        store = MaintenanceStore(
            filter_baseline_seeded=True, brush_baseline_seeded=True,
            side_brush_baseline_seeded=True, clean_base_bag_baseline_seeded=True,
        )
        store.async_save = MagicMock(return_value="save")   # handed to a mock, never awaited
        entry, reported = _seed_entry(store, hr=291)
        cb._seed_maintenance_baselines(entry, reported)
        assert store.last_known_hr == 291
        entry.async_create_task.assert_called_once()
        cb._seed_maintenance_baselines(entry, reported)
        entry.async_create_task.assert_called_once()


class TestMissionAlreadyTerminal:

    def _entry(self, records):
        entry = make_entry()
        entry.runtime_data.mission_store = SimpleNamespace(records=records)
        return entry

    def test_no_start_time_or_store_is_not_terminal(self):
        assert cb._mission_already_terminal(self._entry([]), 0) is False
        entry = make_entry()
        entry.runtime_data.mission_store = None
        assert cb._mission_already_terminal(entry, 1789975662) is False

    def test_a_recent_terminal_record_for_the_same_start_is_terminal(self):
        from homeassistant.util import dt as dt_util

        rec = record_of({"id": "m_1789975662", "result": "completed", "ended_at": dt_util.utcnow().isoformat()})
        assert cb._mission_already_terminal(self._entry([rec]), 1789975662) is True


class TestRecoveredAfterStuck:
    """Classifies 'got stuck but finished' from the cloud record; returns
    None whenever the record is not there, so the caller falls back."""

    def _entry(self, records=None, cc=True):
        entry = make_entry()
        entry.runtime_data.cloud_coordinator = SimpleNamespace(missions=cloud_missions(records or []), cloud_missions=cloud_missions(records or [])) if cc else None
        return entry

    def test_no_cloud_no_mission_id_or_no_timeline_is_unknown(self):
        assert cb._mission_recovered_after_stuck(self._entry(cc=False), status_of({"missionId": "x"}), 1.0) is None
        assert cb._mission_recovered_after_stuck(self._entry(), status_of({}), 1.0) is None
        records = [{"missionId": "other"}, {"missionId": "x", "timeline": "odd"}]
        assert cb._mission_recovered_after_stuck(self._entry(records), status_of({"missionId": "x"}), 1.0) is None


class TestCloudConfirmationEdges:

    def _ms(self):
        ms = cb._MissionState()
        ms.mission_start_ts = 1789975662
        return ms

    def test_no_record_near_the_start_confirms_nothing(self):
        entry = make_entry()
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions([{"startTime": 1}])
        assert cb._cloud_confirms_all_rooms_done(self._ms(), entry, ["3"]) is False

    def test_a_record_without_a_timeline_confirms_nothing(self):
        entry = make_entry()
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions([{"startTime": 1789975662, "timeline": None}])
        assert cb._cloud_confirms_all_rooms_done(self._ms(), entry, ["3"]) is False

    def test_non_room_events_are_ignored(self):
        entry = make_entry()
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions([{"startTime": 1789975662, "timeline": {
            "finEvents": [{"type": "travel"}, {"type": "room", "room": {"rid": "3", "status": 0}}]}}])
        assert cb._cloud_confirms_all_rooms_done(self._ms(), entry, ["3"]) is True


class TestSmallHelpers:

    def test_observed_rooms_are_the_planned_ones_up_to_the_current(self):
        entry = SimpleNamespace(runtime_data=runtime_data(
            mission_timer_store=SimpleNamespace(planned_rooms=["A", "B", "C"], current_room_idx=1)))
        assert cb._observed_rooms(entry) == ["A", "B"]

    def test_observed_rooms_survive_a_broken_store(self):
        """A broken store is "nothing tracked" -- None, so the record
        falls back to the requested rooms -- not "nothing cleaned"."""
        entry = SimpleNamespace(runtime_data=runtime_data(
            mission_timer_store=SimpleNamespace(planned_rooms=["A"], current_room_idx="x")))
        assert cb._observed_rooms(entry) is None

    @pytest.mark.parametrize("room,seconds", [(None, 60), ("Kitchen", 0), ("Kitchen", -5)])
    def test_no_room_or_no_time_is_not_remembered(self, room, seconds):
        profile = MagicMock()
        entry = SimpleNamespace(runtime_data=runtime_data(robot_profile_store=profile))
        cb._remember_measured_room_time(entry, room, seconds)
        profile.room_estimate_cache.__setitem__.assert_not_called()

    def test_a_broken_cache_does_not_break_the_mission(self):
        class _Bad(dict):
            def get(self, *_a):
                raise RuntimeError("corrupt")

        entry = SimpleNamespace(runtime_data=runtime_data(
            robot_profile_store=SimpleNamespace(room_estimate_cache=_Bad())))
        cb._remember_measured_room_time(entry, "Kitchen", 120)   # must not raise

# ── formerly tests/test_recharge_does_not_end_a_mission.py ────────────
#
# A recharge mid-mission is not the end of the mission.
#
# FROM A REAL RUN, and from an independent implementation making the
# opposite decision on the same data. @AlakazipLabs captured mission 519
# on an i3 (daredevil 2.6.0): 79 minutes of cleaning, a self-return at
# 20% battery, 58 minutes on the dock with the mission still open, a
# self-resume at 79%, 46 more minutes, then a genuine finish.
#
# His own from-scratch mission logger -- not Home Assistant, a separate
# SQLite table off the same shadow stream -- treated `phase: charge` as
# terminal and closed the row at the recharge: **81 minutes recorded of a
# 189-minute run**. Two implementations, the same trap, arrived at
# independently.
#
# WHAT SEPARATES THE TWO IS `cycle`, NOT `phase`. Both moments are
# `phase: charge`. The recharge carries `cycle: clean` -- the cleaning
# cycle is still open -- and the real end carries `cycle: none`. `nMssn`
# and `missionId` never change across the whole run, so neither can be
# used to tell them apart.
#
# This integration already reads it that way. Nothing here fixes
# anything; it pins a discriminator that had no test, on a sequence where
# getting it wrong costs two thirds of a mission.

#: Mission 519, verbatim: every phase or cycle change across the run.
#: Local time, missionId constant throughout.
_MISSION_519 = [
    ("07:55:25", "charge", "clean", 518),   # previous mission still closed
    ("07:55:29", "run", "clean", 519),
    ("09:14:28", "hmMidMsn", "clean", 519), # heading home to recharge
    ("09:16:39", "charge", "clean", 519),   # ON THE DOCK, mission still open
    ("10:15:15", "run", "clean", 519),      # resumed, 58 minutes later
    ("11:01:24", "hmPostMsn", "clean", 519),
    ("11:03:54", "evac", "clean", 519),
    ("11:04:09", "hmPostMsn", "clean", 519),
    ("11:04:10", "charge", "none", 519),    # THE END
]


def _looks_like_end(phase: str, cycle: str) -> bool:
    """The integration's own test, as `make_mission_callback` applies it.

    REIMPLEMENTED, AND THAT IS A WEAKNESS WORTH NAMING. The real
    expression lives inline in a closure inside `make_mission_callback`,
    which needs a Home Assistant instance and a live coordinator to
    reach. So this mirrors it -- and a mirror cannot catch the
    production code changing underneath it.

    Two things narrow the gap. `_MISSION_END_PHASES` is imported from
    the module rather than copied, so the phase half is real. And the
    test below reads the source for the cycle half, which fails if the
    check is removed or its wording changes.
    """
    return phase in _MISSION_END_PHASES and cycle not in ("clean", "quick")


#: The two sub-second phase bounces from the same run, as the robot sent
#: them. Millisecond receive times, one clock, missionId constant across
#: all eight -- the fields this integration reads, verbatim.
#:
#: These are what the debounce and hold-time machinery exists for, and
#: this project had never had a real one. A synthetic bounce proves only
#: that whoever wrote it understood the code they were testing.
_BOUNCE_AT_THE_RECHARGE = [
    # 13:16:38.841Z, four messages in 383 ms
    ("hmMidMsn", "clean", 15, 0),
    ("charge", "clean", 15, 1788619598),
    ("hmMidMsn", "clean", 15, 0),
    ("charge", "clean", 15, 1788619598),
]


_BOUNCE_AT_THE_RESUME = [
    # 14:15:15.807Z, four messages in 195 ms -- the first flap is 5 ms
    ("charge", "clean", 0, 1788619598),
    ("run", "clean", 0, 0),
    ("charge", "clean", 0, 1788619598),
    ("run", "clean", 0, 0),
]


class TestTheRechargeIsNotTheEnd:
    def test_the_recharge_does_not_look_like_an_end(self) -> None:
        """09:16:39 -- on the dock, charging, 20% battery, and the
        mission has 46 more minutes of cleaning ahead of it."""
        assert not _looks_like_end("charge", "clean")

    def test_the_real_end_does(self) -> None:
        """11:04:10 -- the same phase, and this time it is over."""
        assert _looks_like_end("charge", "none")

    def test_exactly_one_moment_in_the_run_ends_it(self) -> None:
        """The whole sequence, in order. A second end would mean a
        mission recorded twice; none would mean one never closed."""
        ends = [
            (at, phase)
            for at, phase, cycle, _n in _MISSION_519
            if _looks_like_end(phase, cycle)
        ]

        assert ends == [("11:04:10", "charge")], (
            f"exactly one end expected, got {ends}"
        )

    @pytest.mark.parametrize("phase", sorted(ROOM_TRANSITION_CANDIDATE_PHASES))
    def test_no_ambiguous_phase_ends_a_mission_while_cleaning(
        self, phase: str
    ) -> None:
        """`charge` and `hmPostMsn` both appear mid-run in this capture
        -- `hmPostMsn` twice, once 46 minutes before the finish. Neither
        may end a mission while the cleaning cycle is still open."""
        assert not _looks_like_end(phase, "clean")


class TestTheSubSecondBounces:
    """Real captured flapping, from @AlakazipLabs' archive.

    A phase-only end test has bounce 2 as its hard case: `charge` to
    `run` in FIVE milliseconds. Debounce counts and hold times are how
    such a thing is normally survived -- but they are timing
    heuristics, and timing heuristics fail on a machine under load.

    The cycle check does not need them. `cycle` is `clean` in all eight
    messages, so none of them can end a mission whatever the timing
    does. That is worth pinning: it means the guard is structural, not
    a race that happens to be won.
    """

    @pytest.mark.parametrize(
        ("phase", "cycle", "not_ready", "expire_tm"),
        _BOUNCE_AT_THE_RECHARGE + _BOUNCE_AT_THE_RESUME,
    )
    def test_no_message_in_either_bounce_ends_the_mission(
        self, phase: str, cycle: str, not_ready: int, expire_tm: int
    ) -> None:
        assert not _looks_like_end(phase, cycle)

    def test_the_expiry_timer_is_reported_per_phase(self) -> None:
        """Not once at the recharge, as this project's own comment said.

        Every `charge` message carries the deadline and every moving
        message carries 0, alternating inside a 383 ms bounce and again
        an hour later. The VALUE never changes -- recharge arrival plus
        5,399 seconds -- so a countdown must tick locally rather than
        wait to be told.
        """
        armed = {
            expire_tm
            for phase, _c, _n, expire_tm in _BOUNCE_AT_THE_RECHARGE + _BOUNCE_AT_THE_RESUME
            if phase == "charge"
        }
        moving = {
            expire_tm
            for phase, _c, _n, expire_tm in _BOUNCE_AT_THE_RECHARGE + _BOUNCE_AT_THE_RESUME
            if phase in ("run", "hmMidMsn")
        }

        assert armed == {1788619598}, "the deadline must be constant while charging"
        assert moving == {0}, "and absent while moving"


class TestADockedEvacuationIsNotAMission:
    """A `dock` command sent to an ALREADY DOCKED robot is not ignored.

    @AlakazipLabs ran the test: one publish to a robot on its dock at
    100%, nothing else sent for 125 s, every MQTT packet captured. The
    robot accepted it and ran an evacuation -- 22 seconds of bin-empty
    and dock handshake, then idle. No search, no mission, `nMssn`
    unchanged.

    THE HAZARD IS IN THE FIRST THREE SECONDS. Four cleanMissionStatus
    updates arrive in 317 ms alternating `charge` and `run`, with
    `cycle` staying `evac` throughout. The two `run` messages carry the
    `mssnStrtTm` and `missionId` of the LAST mission -- three days old
    in his capture.

    `phase` alone would open a mission on those. So would the
    replay-pulse guard, which only suppresses a terminal record from the
    last 120 seconds, deliberately, so that a genuinely resumed segment
    is not swallowed. Three days is far outside it.

    `cycle` is what holds -- the same discriminator his recharge capture
    established for the other end of a mission.
    """

    #: The burst at +3.3 s, as the robot sent it.
    _EVAC_BURST = [
        ("charge", "evac", 0),
        ("run", "evac", 1788609326),
        ("charge", "evac", 0),
        ("run", "evac", 1788609326),
    ]

    @pytest.mark.parametrize(("phase", "cycle", "mssn_strt_tm"), _EVAC_BURST)
    def test_no_message_in_the_burst_starts_a_mission(
        self, phase: str, cycle: str, mssn_strt_tm: int
    ) -> None:
        from custom_components.roomba_plus.callbacks import _NON_MISSION_CYCLES
        from custom_components.roomba_plus.const import CLEANING_PHASES

        # `run` and `evac` are both cleaning phases, so phase alone says
        # yes to half of these.
        looks_like_cleaning = phase in CLEANING_PHASES
        blocked_by_cycle = cycle in _NON_MISSION_CYCLES

        assert not (looks_like_cleaning and not blocked_by_cycle)

    def test_a_real_mission_start_is_untouched(self) -> None:
        """The negative control: `run` with `cycle: clean` must still
        open a mission, or this fix costs more than the bug."""
        from custom_components.roomba_plus.callbacks import _NON_MISSION_CYCLES
        from custom_components.roomba_plus.const import CLEANING_PHASES

        assert "run" in CLEANING_PHASES
        assert "clean" not in _NON_MISSION_CYCLES
        assert "quick" not in _NON_MISSION_CYCLES

    def test_an_absent_cycle_is_not_treated_as_a_refusal(self) -> None:
        """A missing key is no statement. Requiring the cycle to be
        present would suppress a genuine mission for a message that
        merely arrived thin -- cloud-derived state does not always carry
        everything the robot sends."""
        from custom_components.roomba_plus.callbacks import _NON_MISSION_CYCLES

        assert None not in _NON_MISSION_CYCLES
        assert "" not in _NON_MISSION_CYCLES


class TestAReachedRoomIsNotACleanedRoom:
    """4.2.13. A j7+ was sent to two rooms; the second one's door was
    closed. The robot finished the first and went home -- and the room
    tracker, which also advances on the phase the robot reports when it
    heads home, moved to the room behind the door. The mission record
    listed both rooms as cleaned. With a cloud account the cloud's room
    events replace that a few minutes later; without one it stayed in the
    room history for good.

    The last room reached now counts only if the robot RAN there after
    arriving.
    """

    @staticmethod
    def _entry(planned, index):
        return SimpleNamespace(runtime_data=runtime_data(
            mission_timer_store=SimpleNamespace(planned_rooms=planned, current_room_idx=index)))

    def test_the_last_room_needs_work_to_count(self):
        entry = self._entry(["Kitchen", "Office"], 1)
        assert cb._observed_rooms(entry, last_room_worked=False) == ["Kitchen"]
        assert cb._observed_rooms(entry, last_room_worked=True) == ["Kitchen", "Office"]

    def test_a_mission_that_worked_nowhere_records_no_rooms(self):
        """Not the requested list -- a 224 abort cleaned nothing."""
        assert cb._observed_rooms(self._entry(["Kitchen"], 0), last_room_worked=False) == []

    def test_no_plan_is_nothing_tracked(self):
        assert cb._observed_rooms(self._entry([], 0), last_room_worked=False) is None

    @staticmethod
    def _cb():
        from tests.conftest import entry_mock

        entry = entry_mock()
        entry.options = {}
        entry.runtime_data.cloud_coordinator = None
        entry.runtime_data.map_capability = None
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.prime_status_coordinator = None   # Classic
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        entry.runtime_data.mission_timer_store = MissionTimerStore()
        return cb.make_mission_callback(MagicMock(), entry)

    @staticmethod
    def _msg(phase, operating_mode=None):
        status = {"phase": phase, "cycle": "clean", "error": 0,
                  "mssnStrtTm": 1700000000, "nMssn": 7}
        if operating_mode is not None:
            status["operatingMode"] = operating_mode
        return {"state": {"reported": {"cleanMissionStatus": status, "bbrun": {"nStuck": 0}}}}

    def test_running_marks_the_room_worked(self):
        callback_ = self._cb()
        callback_(self._msg("run"))
        assert callback_.state.ran_in_room is True

    def test_driving_does_not_mark_it_where_the_robot_says_so(self):
        """operatingMode bit 0 is Traveling. A robot that reports it is
        only driving has not worked anywhere yet."""
        callback_ = self._cb()
        callback_(self._msg("run", operating_mode=1))
        assert callback_.state.ran_in_room is False
        callback_(self._msg("run", operating_mode=0))
        assert callback_.state.ran_in_room is True

    def test_the_mode_is_the_one_it_cleaned_in_not_the_drive(self):
        """@msva17's J9+ reports 2 (vacuum) while it vacuums and 1
        (travel) between rooms and home; every mission ended on 1, with
        no cleaning mode at all."""
        callback_ = self._cb()
        callback_(self._msg("run", operating_mode=2))
        callback_(self._msg("run", operating_mode=1))
        callback_(self._msg("hmPostMsn", operating_mode=1))
        assert callback_.state.operating_mode == 2

    # ── 4.5.0, @Thonno's suggestion (a): sent home is left, like a skip ──

    def test_sending_it_home_leaves_the_current_room(self):
        from unittest.mock import patch

        from custom_components.roomba_plus import callbacks as cb_mod
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        mts = MissionTimerStore()
        mts.mission_id = "B_7"
        mts.planned_rooms = ["Kitchen", "Office", "Hall"]
        mts.current_room_idx = 1
        entry = SimpleNamespace(entry_id="e", runtime_data=runtime_data(mission_timer_store=mts))
        with patch.object(MissionTimerStore, "_schedule_save"):
            cb_mod._leave_room_sent_home(MagicMock(), entry)
            cb_mod._leave_room_sent_home(MagicMock(), entry)   # the last room's pause + dock
        assert mts.skipped_rooms == ["Office"]
        assert mts.skipped_rids == []

    def test_no_planned_room_no_mission_nothing_to_leave(self):
        from custom_components.roomba_plus import callbacks as cb_mod
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        whole_home = MissionTimerStore()
        whole_home.mission_id = "B_7"
        no_mission = MissionTimerStore()
        no_mission.planned_rooms = ["Kitchen"]
        for mts in (whole_home, no_mission):
            entry = SimpleNamespace(entry_id="e", runtime_data=runtime_data(mission_timer_store=mts))
            cb_mod._leave_room_sent_home(MagicMock(), entry)
            assert mts.skipped_rooms == []
        cb_mod._leave_room_sent_home(
            MagicMock(), SimpleNamespace(entry_id="e", runtime_data=runtime_data())
        )

    def test_the_phase_sends_it_once_and_only_mid_mission(self):
        from unittest.mock import patch

        callback_ = self._cb()
        with patch.object(cb, "_leave_room_sent_home") as leave:
            callback_(self._msg("hmUsrDock"))      # a dock with no mission seen
            assert leave.call_count == 0
            callback_(self._msg("run"))
            callback_(self._msg("hmUsrDock"))
            callback_(self._msg("hmUsrDock"))
        assert leave.call_count == 1

    def test_heading_home_does_not_mark_it(self):
        callback_ = self._cb()
        callback_.state.had_cleaning_phase = True
        callback_.state.ran_in_room = False
        callback_(self._msg("hmPostMsn"))
        assert callback_.state.ran_in_room is False

    def test_a_new_mission_starts_with_no_room_worked(self):
        """A mission-start phase that is not `run` (hmMidMsn) must not
        inherit the previous mission's flag."""
        callback_ = self._cb()
        callback_.state.ran_in_room = True
        callback_.state.had_cleaning_phase = False
        callback_(self._msg("hmMidMsn"))
        assert callback_.state.had_cleaning_phase is True
        assert callback_.state.ran_in_room is False

    def test_arriving_in_the_next_room_starts_it_unworked(self):
        """The room the tracker moves INTO has not been worked in yet --
        the door-closed case depends on exactly this."""
        advanced = []
        mts = SimpleNamespace(
            planned_rooms=["Kitchen", "Office"], current_room_idx=0,
            time_in_current_room_sec=600.0, expected_room_sec=600.0,
            advance_room=lambda *_a: advanced.append(1) or True,
            current_room="Office",
        )
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        ms.cleaned_in_room = True
        ms.ran_in_room = True
        ms.last_phase = "run"
        entry = make_entry(entry_id="e", title="Roomba")
        entry.runtime_data.robot_profile_store = None

        cb._advance_room_on_drive_end(
            ms, MagicMock(), entry, mts_upd=mts, returned_from_travel=False,
            mission=status_of({"cycle": "clean", "error": 0}), phase="hmPostMsn",
        )

        assert advanced == [1]
        assert ms.ran_in_room is False

    def test_the_record_gets_the_rule(self, monkeypatch):
        """End to end at the point where the record is written: the flag
        reaches _observed_rooms, and the room behind the door stays out."""
        captured = {}

        def _record(*args, **kwargs):
            captured.update(kwargs)
            return MagicMock()

        monkeypatch.setattr(cb, "async_record_mission", _record)
        callback_ = self._cb()
        ms = callback_.state
        entry = SimpleNamespace(
            runtime_data=runtime_data(
                mission_timer_store=SimpleNamespace(
                    planned_rooms=["Kitchen", "Office"], current_room_idx=1,
                    skipped_rooms=[], skipped_rids=[], learned_rooms=[],
                    clear=lambda *_a: None,
                ),
                mission_store=None,
            ),
            async_create_task=lambda _hass, _coro, **_kw: None,
            entry_id="e",
        )
        ms.had_cleaning_phase = True
        ms.end_signal_streak = 99
        ms.ran_in_room = False
        cb._confirm_mission_end(
            ms, MagicMock(), entry, end_gate_passes=True, looks_like_end=True,
            mission=status_of({"phase": "charge", "cycle": "none", "error": 0}),
            phase="charge", reported={},
        )
        assert captured["observed_rooms"] == ["Kitchen"]
        assert ms.ran_in_room is False, "reset for the next mission"


class TestRoomsThatAreGuesses:
    """4.2.15: without a room-change signal the tracked rooms are a guess,
    and the cloud's room events are waited for."""

    @staticmethod
    def _entry(planned, cloud=True):
        from types import SimpleNamespace

        return SimpleNamespace(runtime_data=runtime_data(
            cloud_coordinator=object() if cloud else None,
            mission_timer_store=SimpleNamespace(planned_rooms=planned),
        ))

    def test_a_multi_room_run_without_a_travel_signal_is_a_guess(self):
        from custom_components.roomba_plus.callbacks import _rooms_are_guesses

        assert _rooms_are_guesses(self._entry(["A", "B"]), saw_travelling=False) is True

    def test_a_robot_that_reports_travel_is_not_guessing(self):
        from custom_components.roomba_plus.callbacks import _rooms_are_guesses

        assert _rooms_are_guesses(self._entry(["A", "B"]), saw_travelling=True) is False

    def test_one_room_needs_no_room_change(self):
        from custom_components.roomba_plus.callbacks import _rooms_are_guesses

        assert _rooms_are_guesses(self._entry(["A"]), saw_travelling=False) is False

    def test_without_a_cloud_account_the_guess_is_all_there_is(self):
        from custom_components.roomba_plus.callbacks import _rooms_are_guesses

        assert _rooms_are_guesses(self._entry(["A", "B"], cloud=False), saw_travelling=False) is False


class TestLiveRoomTimesOnlyWithoutACloudAccount:
    """4.2.15: with an account the cloud's room events teach every room
    after the mission; a live measurement as well would put two samples
    of one visit into one mean. Without one, the live figure is kept,
    under the mission's cleaning mode."""

    def _advance(self, cloud, state, op_mode):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus import callbacks as cb

        ms = cb._MissionState()
        ms.mission_start_ts = 1
        ms.last_phase = "run"
        mts = MagicMock(planned_rooms=["Kitchen", "Hall"], current_room_idx=0,
                        time_in_current_room_sec=600.0)
        mts.advance_room.return_value = True
        entry = make_entry(entry_id="e", title="Robot")
        entry.runtime_data = runtime_data(
            cloud_coordinator=object() if cloud else None,
            reported=state,
        )
        with patch.object(cb, "_room_transition_confidence_ok", return_value=True), \
             patch.object(cb, "_remember_measured_room_time") as remember:
            cb._advance_room_on_drive_end(
                ms, MagicMock(), entry, mts_upd=mts, returned_from_travel=False,
                mission=status_of({"operatingMode": op_mode, "phase": "charge"}), phase="charge",
            )
        return remember

    def test_with_an_account_nothing_is_measured_live(self):
        self._advance(True, {"sku": "i755840"}, 2).assert_not_called()

    def test_without_one_the_live_figure_carries_the_mode(self):
        remember = self._advance(False, {"sku": "i755840"}, 3)
        assert remember.call_args.kwargs["mode"] == "vacuum"

    def test_a_braava_reporting_no_mode_mops(self):
        remember = self._advance(False, {"sku": "m611020"}, 0)
        assert remember.call_args.kwargs["mode"] == "mop"


class TestTheMissionsOwnCommandIsHeld:
    """4.3.5: an S9+ reported `skip` as its last command mid-mission, and
    the mission's rooms were read from it: none. The last command that
    was not a pause, resume or skip is kept beside it."""

    _START = {"command": "start", "initiator": "localApp",
              "regions": [{"region_id": "21", "type": "rid"}]}

    def test_the_mission_callback_holds_it(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _recorded, _store = callback_env()
        entry.runtime_data.mission_command = None
        cb = make_mission_callback(hass, entry)
        cb({"state": {"reported": {"lastCommand": self._START}}})
        cb({"state": {"reported": {"lastCommand": {"command": "skip"}}}})
        assert entry.runtime_data.mission_command == RobotCommand.read(self._START)

    def test_after_a_restart_the_cached_start_is_held(self):
        """4.3.6: the robot reports its whole state when it connects,
        before the callback exists; a skip afterwards still had nothing
        to fall back on."""
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _recorded, _store = callback_env()
        entry.runtime_data.mission_command = None
        _set_master_state(entry, lastCommand=dict(self._START))

        make_mission_callback(hass, entry)

        assert entry.runtime_data.mission_command == RobotCommand.read(self._START)

    def test_a_cached_skip_is_not_held(self):
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _recorded, _store = callback_env()
        entry.runtime_data.mission_command = None
        _set_master_state(entry, lastCommand={"command": "skip"})

        make_mission_callback(hass, entry)

        assert entry.runtime_data.mission_command is None

    def test_a_message_without_a_command_fills_it_from_the_cache(self):
        """The robot may not have answered yet when the callback is made."""
        from custom_components.roomba_plus.callbacks import make_mission_callback

        hass, entry, _recorded, _store = callback_env()
        entry.runtime_data.mission_command = None
        _set_master_state(entry)
        cb = make_mission_callback(hass, entry)
        assert entry.runtime_data.mission_command is None

        _set_master_state(entry, lastCommand=dict(self._START))
        cb({"state": {"reported": {"batPct": 90}}})

        assert entry.runtime_data.mission_command == RobotCommand.read(self._START)

class TestRoomFromThePosition:
    """4.4.0, @frnchfrgg: confirmed rooms from the robot's position move
    the room display and fire room_completed for the room left; while
    positions arrive, phase changes do not move it."""

    @staticmethod
    def _entry(rooms):
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore
        from custom_components.roomba_plus.position_room import PositionRoomTracker

        mts = MissionTimerStore()
        mts.set_mission_plan("m1", list(rooms), None, MagicMock(), "e")
        entry = make_entry(entry_id="e", title="Roomba")
        entry.runtime_data.mission_timer_store = mts
        entry.runtime_data.cloud_coordinator = MagicMock()
        clock = {"t": 0.0}
        entry.runtime_data.position_room = PositionRoomTracker(clock=lambda: clock["t"])
        return entry, mts, clock

    @staticmethod
    def _ms():
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        return ms

    def test_the_room_left_is_reported_not_the_first_planned(self):
        entry, mts, _clock = self._entry(["Kitchen", "Hall", "Bath"])
        hass = MagicMock()
        ms = self._ms()
        cb._apply_position_room(ms, hass, entry, None, "Bath")
        hass.bus.async_fire.assert_not_called()
        mts.run_sec = 300.0
        cb._apply_position_room(ms, hass, entry, "Bath", "Kitchen")
        event, payload = hass.bus.async_fire.call_args.args
        assert event == cb.EVENT_ROOM_COMPLETED
        assert payload["room_name"] == "Bath"
        assert payload["room_idx"] == 2
        assert payload["duration_sec"] == 300
        assert mts.current_room == "Kitchen"

    def test_nothing_outside_a_mission(self):
        entry, mts, _clock = self._entry(["Kitchen"])
        hass = MagicMock()
        cb._apply_position_room(cb._MissionState(), hass, entry, None, "Kitchen")
        assert mts.visited_rooms == []

    def test_phase_changes_wait_while_positions_arrive(self):
        entry, mts, clock = self._entry(["Kitchen", "Office"])
        mts.room_estimates_sec = [600.0, 600.0]
        ms = self._ms()
        ms.cleaned_in_room = True
        ms.ran_in_room = True
        ms.last_phase = "run"
        entry.runtime_data.robot_profile_store = None
        entry.runtime_data.position_room.observe(None)
        cb._advance_room_on_drive_end(
            ms, MagicMock(), entry, mts_upd=mts, returned_from_travel=False,
            mission=status_of({"cycle": "clean", "error": 0}), phase="hmPostMsn",
        )
        assert mts.current_room_idx == 0
        clock["t"] += 61
        mts.run_sec = 700.0
        cb._advance_room_on_drive_end(
            ms, MagicMock(), entry, mts_upd=mts, returned_from_travel=False,
            mission=status_of({"cycle": "clean", "error": 0}), phase="hmPostMsn",
        )
        assert mts.current_room_idx == 1

    def test_the_mission_callback_listens(self):
        entry, mts, _clock = self._entry(["Kitchen"])
        tracker = entry.runtime_data.position_room
        cb.make_mission_callback(MagicMock(), entry)
        assert len(tracker._listeners) == 1


class TestDrivesThatAreNoRoomChange:
    """#257, @willfanguy's i4: of five drives in one run, two were room
    changes. The drive off the dock (61 s, on 2026-11-17) and the drive
    home (sent home from the Laundry Room) each moved the display on."""

    def _mts(self, advanced):
        return SimpleNamespace(
            planned_rooms=["Kitchen", "Living Room", "Hallway"], current_room_idx=0,
            time_in_current_room_sec=600.0, expected_room_sec=600.0,
            advance_room=lambda *_a: advanced.append(1) or True,
            current_room="Living Room",
        )

    def _drive_end(self, phase, drives=1):
        advanced: list[int] = []
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        ms.cleaned_in_room = True
        ms.ran_in_room = True
        ms.last_phase = phase
        entry = make_entry(entry_id="e", title="Roomba")
        entry.runtime_data.robot_profile_store = None
        entry.runtime_data.position_room = None
        for _ in range(drives):
            cb._advance_room_on_drive_end(
                ms, MagicMock(), entry, mts_upd=self._mts(advanced),
                returned_from_travel=True,
                mission=status_of({"cycle": "clean", "error": 0}), phase=phase,
            )
        return advanced

    def test_a_drive_into_a_room_advances(self):
        assert self._drive_end("run") == [1]

    def test_a_second_drive_without_work_in_between_does_not(self):
        """The robot went round an obstacle, or looked for its place."""
        assert self._drive_end("run", drives=2) == [1]

    @pytest.mark.parametrize(("seconds", "expected", "from_travel", "sure"), [
        # Seen driving: no estimate is asked for, only a minute in the room.
        (61, None, True, True), (61, 5000, True, True), (59, None, True, False),
        # A charge between rooms looks like one in a room: only time tells.
        (600, None, False, False), (600, 0, False, False), (600, 600, False, True),
    ])
    def test_what_makes_a_room_change_certain(self, seconds, expected, from_travel, sure):
        timer = SimpleNamespace(time_in_current_room_sec=seconds, expected_room_sec=expected)
        assert cb._room_transition_confidence_ok(
            status_of({"cycle": "clean", "error": 0}), timer, from_travel=from_travel) is sure

    def test_the_drive_home_does_not(self):
        assert self._drive_end("hmUsrDock") == []
        assert self._drive_end("hmMidMsn") == []

    def test_the_first_minute_is_the_drive_off_the_dock(self):
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        assert cb._is_drive_off_the_dock(ms, now=1700000017) is True
        assert cb._is_drive_off_the_dock(ms, now=1700000600) is False
        assert cb._is_drive_off_the_dock(cb._MissionState(), now=1700000017) is False

    @staticmethod
    def _msg(start, *, travelling):
        return {"state": {"reported": {
            "cleanMissionStatus": {
                "phase": "run", "sqft": 10, "mssnStrtTm": start,
                "initiator": "schedule", "error": 0, "cycle": "clean",
                "operatingMode": 3 if travelling else 2,
            },
            "bbrun": {"nStuck": 0, "hr": 10},
        }}}

    def _backing_off_then_driving(self, started_ago):
        import time as _time

        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        entry.runtime_data.mission_timer_store = TestRoomCompletedEvent()._make_real_mts(entry)
        callback_ = cb.make_mission_callback(hass, entry)
        start = int(_time.time()) - started_ago
        callback_(self._msg(start, travelling=False))   # backing off, or cleaning
        assert callback_.state.cleaned_in_room is True
        callback_(self._msg(start, travelling=True))
        hass.loop.run_until_complete(asyncio.sleep(0))
        return callback_.state.cleaned_in_room

    def test_backing_off_the_dock_is_no_work_in_a_room(self):
        assert self._backing_off_then_driving(10) is False

    def test_work_minutes_into_the_mission_still_counts(self):
        assert self._backing_off_then_driving(600) is True

    def _arrive(self, started_ago):
        """Back off, drive, arrive: what the advance saw on arrival."""
        import time as _time

        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        entry.runtime_data.mission_timer_store = TestRoomCompletedEvent()._make_real_mts(entry)
        callback_ = cb.make_mission_callback(hass, entry)
        start = int(_time.time()) - started_ago
        seen: list[tuple[bool, bool]] = []
        real = cb._advance_room_on_drive_end

        def spy(ms, *a, **kw):
            seen.append((kw["returned_from_travel"], ms.cleaned_in_room))
            return real(ms, *a, **kw)

        with patch.object(cb, "_advance_room_on_drive_end", spy):
            callback_(self._msg(start, travelling=False))
            callback_(self._msg(start, travelling=True))
            callback_(self._msg(start, travelling=False))
        hass.loop.run_until_complete(asyncio.sleep(0))
        return [cleaned for returned, cleaned in seen if returned]

    def test_arriving_from_the_dock_leaves_no_room(self):
        """4.6.3 on @willfanguy's i4: the message that ends the drive set
        the flag before the advance read it, so the Kitchen was reported
        done on arrival, 28 s off the dock."""
        assert self._arrive(10) == [False]

    def test_arriving_after_work_does(self):
        assert self._arrive(600) == [True]

    def test_no_room_change_while_heading_home(self):
        """4.6.3 on @willfanguy's i4, sent home: the room moved as it
        docked, through the phase route on `charge`."""
        advanced: list[int] = []
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        ms.last_phase = "stop"
        ms.heading_home = True
        entry = make_entry(entry_id="e", title="Roomba")
        entry.runtime_data.robot_profile_store = None
        entry.runtime_data.position_room = None
        with patch.object(cb, "_room_transition_confidence_ok", return_value=True):
            cb._advance_room_on_drive_end(
                ms, MagicMock(), entry, mts_upd=self._mts(advanced),
                returned_from_travel=False,
                mission=status_of({"cycle": "clean", "error": 0}), phase="charge",
            )
            assert advanced == []
            ms.heading_home = False
            cb._advance_room_on_drive_end(
                ms, MagicMock(), entry, mts_upd=self._mts(advanced),
                returned_from_travel=False,
                mission=status_of({"cycle": "clean", "error": 0}), phase="charge",
            )
        assert advanced == [1]

    def test_heading_home_lasts_until_the_robot_runs_again(self):
        hass, entry, _, _ = callback_env()
        entry.runtime_data.prime_status_coordinator = None
        callback_ = cb.make_mission_callback(hass, entry)

        def msg(phase):
            m = self._msg(1700000000, travelling=False)
            m["state"]["reported"]["cleanMissionStatus"]["phase"] = phase
            return m

        callback_(msg("run"))
        callback_(msg("hmMidMsn"))
        callback_(msg("charge"))
        assert callback_.state.heading_home is True
        callback_(msg("run"))
        assert callback_.state.heading_home is False


class TestA900SeriesRunRecordsTheRoomsItWentInto:
    """4.5.0. A 900-series run over the whole floor has no room plan, so it
    was recorded with every named room -- the rooms it was sent to. The
    maintainer's 980 was credited with the hall and a bedroom on a run
    that spent 86% of another room's floor and 1% of that bedroom's. Its
    position says which rooms it went into."""

    @staticmethod
    def _tracker():
        from custom_components.roomba_plus.position_room import PositionRoomTracker

        clock = {"t": 0.0}
        tracker = PositionRoomTracker(clock=lambda: clock["t"])

        def stay(room, seconds=20):
            for _ in range(4):
                tracker.observe(room)
                clock["t"] += seconds / 3

        return tracker, stay

    def test_the_tracker_keeps_each_room_it_confirmed_once(self):
        tracker, stay = self._tracker()
        for room in ("Hall", "Bedroom", "Hall", "Area 8"):
            stay(room)
        tracker.observe("Kitchen")  # passing through: never confirmed
        assert tracker.visited == ["Hall", "Bedroom", "Area 8"]
        tracker.reset()
        assert tracker.visited == []

    def test_named_rooms_it_went_into_not_the_ones_it_was_sent_to(self):
        tracker, stay = self._tracker()
        stay("Hall")
        stay("Area 8")
        entry = make_entry()
        entry.runtime_data.position_room = tracker
        entry.runtime_data.room_seg_store = MagicMock()
        assert cb._rooms_seen_by_position(entry, ["Hall", "Bedroom"]) == ["Hall"]

    def test_none_without_a_position_in_a_room_or_without_areas(self):
        tracker, _stay = self._tracker()
        tracker.observe(None)
        entry = make_entry()
        entry.runtime_data.position_room = tracker
        entry.runtime_data.room_seg_store = MagicMock()
        assert cb._rooms_seen_by_position(entry, ["Hall"]) is None
        entry.runtime_data.room_seg_store = None
        assert cb._rooms_seen_by_position(entry, ["Hall"]) is None

    def test_a_run_starts_from_no_room_on_a_900_series_only(self):
        tracker, stay = self._tracker()
        stay("Hall")
        entry = make_entry()
        entry.runtime_data.position_room = tracker
        entry.runtime_data.room_seg_store = None
        cb._start_position_rooms(entry)
        assert tracker.visited == ["Hall"]
        entry.runtime_data.room_seg_store = MagicMock()
        cb._start_position_rooms(entry)
        assert tracker.visited == []

    def test_the_mission_end_records_them(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        hass, entry, _recorded, _store = callback_env()
        seg = RoomSegStore()
        seg.rooms = {
            "room_1": SegRoom(id="room_1", cells={(0, 0)}, name="Hall", confirmed=True),
            "room_2": SegRoom(id="room_2", cells={(9, 9)}, name="Bedroom", confirmed=True),
        }
        entry.runtime_data.room_seg_store = seg
        tracker, stay = self._tracker()
        entry.runtime_data.position_room = tracker
        callback = make_mission_callback(hass, entry)
        captured: list[dict] = []

        async def _capture(*args, **kwargs):
            captured.append({"zones": args[4], **kwargs})

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as mock_record, callbacks_clock():
            mock_record.side_effect = _capture
            stay("Bedroom")  # the run before: reset at the start
            callback(phase_message("run"))
            stay("Hall")
            for phase in ("charge", "charge"):
                callback(phase_message(phase))
            hass.loop.run_until_complete(asyncio.sleep(0))
        assert captured[0]["zones"] == ["Hall", "Bedroom"]
        assert captured[0]["observed_rooms"] == ["Hall"]


class TestTheMeterInAMessageOfItsOwn:
    """#240 (4.6.0): `bbrun` arrives as its own delta. Remembered only
    beside a mission status, a 600 that docks, reports its hours and goes
    quiet kept the reading unremembered, and a restart reset the parts."""

    def _run(self, reported):
        hass, entry, _recorded, _store = callback_env()
        cb_ = make_mission_callback(hass, entry)
        with patch.object(cb, "_seed_maintenance_baselines") as seed:
            cb_({"state": {"reported": reported}})
        return seed

    def test_bbrun_alone_is_noted(self):
        seed = self._run({"bbrun": {"hr": 291, "min": 9}})
        seed.assert_called_once()
        assert seed.call_args.args[1] == {"bbrun": {"hr": 291, "min": 9}}

    def test_runtime_stats_alone_is_noted(self):
        self._run({"runtimeStats": {"hr": 12}}).assert_called_once()

    def test_another_delta_is_not(self):
        self._run({"batPct": 90}).assert_not_called()


class TestSilentFailuresSayWhichRobot:
    """4.7-10: a broad except in the mission path logs a debug line with
    the robot's name instead of passing in silence. A failure there was
    invisible in a log and in a mission replay alike."""

    @staticmethod
    def _entry(**runtime):
        from types import SimpleNamespace

        return SimpleNamespace(title="Upstairs", entry_id="e1", runtime_data=runtime_data(**runtime))

    def test_unreadable_room_tracking_falls_back_and_says_so(self, caplog):
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import _observed_rooms

        store = SimpleNamespace(planned_rooms=["Hall", "Kitchen"], current_room_idx="x")
        caplog.set_level(logging.DEBUG, logger="custom_components.roomba_plus.callbacks")
        assert _observed_rooms(self._entry(mission_timer_store=store)) is None
        assert "Upstairs: Rooms worked: room tracking unreadable" in caplog.text

    def test_a_room_time_that_cannot_be_kept_says_so(self, caplog):
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import _remember_measured_room_time

        profile = SimpleNamespace(room_estimate_cache=object())
        caplog.set_level(logging.DEBUG, logger="custom_components.roomba_plus.callbacks")
        _remember_measured_room_time(self._entry(robot_profile_store=profile), "Hall", 300.0)
        assert "Upstairs: AUTO-ADVANCE-ROOM: measured room time not kept" in caplog.text

class TestDrivesInsideARoomOnARobotWhoseTravelSignalDoesNotMatch:
    """#257, @willfanguy's i4: its travel signal also fires for a drive
    inside a room, so the display ran one room ahead. Once the cloud's
    timeline has shown that twice, the travel route stops moving the
    room on that robot; the phase route still does."""

    def _mts(self, advanced):
        return SimpleNamespace(
            planned_rooms=["Kitchen", "Living Room", "Hallway"], current_room_idx=0,
            time_in_current_room_sec=600.0, expected_room_sec=600.0,
            advance_room=lambda *_a: advanced.append(1) or True,
            current_room="Living Room",
        )

    def _drive_end(self, checks, *, phase="run", travel=True, last_phase=None):
        advanced: list[int] = []
        ms = cb._MissionState()
        ms.mission_start_ts = 1700000000
        ms.cleaned_in_room = True
        ms.ran_in_room = True
        ms.last_phase = last_phase or phase
        entry = make_entry(entry_id="e", title="Roomba")
        entry.runtime_data.robot_profile_store = SimpleNamespace(travel_checks=checks)
        entry.runtime_data.position_room = None
        cb._advance_room_on_drive_end(
            ms, MagicMock(), entry, mts_upd=self._mts(advanced),
            returned_from_travel=travel,
            mission=status_of({"cycle": "clean", "error": 0}), phase=phase,
        )
        return advanced, ms

    _OFF = [
        {"mission": "a", "travel": 6, "cloud": 2, "agrees": False},
        {"mission": "b", "travel": 5, "cloud": 2, "agrees": False},
    ]

    def test_a_drive_is_counted_and_moves_the_room_by_default(self):
        advanced, ms = self._drive_end([])
        assert advanced == [1]
        assert ms.travel_room_changes == 1

    def test_switched_off_the_drive_is_counted_but_moves_nothing(self):
        advanced, ms = self._drive_end(self._OFF)
        assert advanced == []
        assert ms.travel_room_changes == 1

    def test_the_phase_route_still_moves_the_room(self):
        advanced, ms = self._drive_end(self._OFF, phase="charge", travel=False, last_phase="run")
        assert advanced == [1]
        assert ms.travel_room_changes == 0

    def test_the_record_carries_the_count(self):
        import inspect

        assert "travel_room_changes" in inspect.signature(cb.async_record_mission).parameters

class TestARechargeIsTimedInCharge:
    """4.9-1 (S3): the i7, J7+ and J9+ report `rechrgM: 0` all through a
    recharge and charge in `charge` with the cycle open and `rechrgTm`
    set. That stretch is the recharge; a robot that gives its own figure
    for it is not counted twice."""

    START = {"cycle": "clean", "phase": "run", "mssnStrtTm": 1_789_747_781,
             "initiator": "localApp", "error": 0, "rechrgM": 0, "rechrgTm": 0}

    async def _setup(self, hass, monkeypatch, cycle: str = "clean", *, progress: bool = False):
        """`progress`: a Smart Map robot with the account, so mission
        progress (MissionTimerStore) is there."""
        from tests.replay import Replay, smart_map

        start = dict(self.START, cycle=cycle)
        replay = Replay(hass, monkeypatch)
        robot = {"cleanMissionStatus": dict(start, cycle="none", phase="charge"), "batPct": 100}
        if progress:
            robot |= {"cap": {"pmaps": 4}, "pmaps": [{"map-1": "260918T160000"}]}
        entry = await replay.setup(
            robot, cloud_pmaps=smart_map("map-1", [("1", "Kitchen", 600)]) if progress else None,
        )
        await replay.at(10, {"cleanMissionStatus": start, "batPct": 100})
        return replay, entry, start

    async def _recharge(self, replay, start, home: float, until: float, rechrg_m: int) -> None:
        """Home at `home`, `charge` with `rechrgTm` from 60 s later until
        `until`, then cleaning again."""
        await replay.at(home, {"cleanMissionStatus": dict(start, phase="hmMidMsn", rechrgM=rechrg_m)})
        t = home + 60
        while t < until:
            await replay.at(t, {"cleanMissionStatus": dict(
                start, phase="charge", rechrgM=rechrg_m, rechrgTm=1_789_750_000)})
            t += 60
        await replay.at(until, {"cleanMissionStatus": start})

    async def _end(self, replay, entry, start, at: float) -> dict:
        for t in (at, at + 30, at + 60, at + 90):
            await replay.at(t, {"cleanMissionStatus": dict(start, cycle="none", phase="charge"),
                                "bbmssn": {"nMssn": 42}})
        (record,) = entry.runtime_data.mission_store.records
        await replay.unload()
        return replace(record)

    async def _mission(self, hass, monkeypatch, rechrg_m: int, cycle: str = "clean") -> dict:
        replay, entry, start = await self._setup(hass, monkeypatch, cycle)
        # `charge` from 660 s to 2496 s: 30.6 minutes.
        await self._recharge(replay, start, 600, 2496, rechrg_m)
        return await self._end(replay, entry, start, 3000)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cycle", ["clean", "quick"])
    async def test_the_charge_stretch_is_the_recharge(self, hass, monkeypatch, enable_custom_integrations, cycle):
        record = await self._mission(hass, monkeypatch, rechrg_m=0, cycle=cycle)
        assert record.recharge_min == 31
        assert record.battery_recharged is True

    @pytest.mark.asyncio
    async def test_the_robots_own_figure_is_not_counted_twice(self, hass, monkeypatch, enable_custom_integrations):
        record = await self._mission(hass, monkeypatch, rechrg_m=31)
        assert record.recharge_min == 31

    @pytest.mark.asyncio
    async def test_the_next_recharge_is_counted_again(self, hass, monkeypatch, enable_custom_integrations):
        """The robot gave its minutes for the first recharge, none for the
        second (review of S3, C2): 31 of its own and 20 timed."""
        replay, entry, start = await self._setup(hass, monkeypatch)
        await self._recharge(replay, start, 600, 2496, rechrg_m=31)
        await self._recharge(replay, start, 3000, 4260, rechrg_m=0)
        record = await self._end(replay, entry, start, 5000)
        assert record.recharge_min == 51

    @pytest.mark.asyncio
    async def test_it_shows_while_the_robot_charges(self, hass, monkeypatch, enable_custom_integrations):
        """Mission progress counts the recharge as it runs (review of S3,
        C1), not only once the robot sets off again."""
        replay, entry, start = await self._setup(hass, monkeypatch, progress=True)
        await replay.at(600, {"cleanMissionStatus": dict(start, phase="hmMidMsn")})
        for t in range(660, 1920, 60):
            await replay.at(t, {"cleanMissionStatus": dict(
                start, phase="charge", rechrgTm=1_789_750_000)})
        assert entry.runtime_data.mission_timer_store.recharge_min == 20
        await replay.unload()


class TestTheLastRoomCompletes:
    """4.9-1 (S3): the room a mission ends in gets its `room_completed`
    at the end, as every other room does when the robot moves on -- when
    the robot ran there and it was not skipped."""

    def _fired(self, hass, *, ran: bool, skip: bool, cloud: object = None,
               learned: list | None = None, monkeypatch=None) -> list[dict]:
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import _complete_the_last_room
        from custom_components.roomba_plus.mission_flow import MissionState
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        mts = MissionTimerStore()
        mts._schedule_save = lambda *a, **kw: None
        mts.mission_id = "0123456789ABCDEF_1700000000"
        mts.planned_rooms = ["Kitchen", "Hallway"]
        mts.current_room_idx = 1
        mts.run_sec = 300.0
        mts.room_entered_run_sec = 120.0
        if skip:
            mts.mark_skipped(1, hass, "entry-1")
        ms = MissionState()
        ms.ran_in_room = ran
        entry = SimpleNamespace(
            entry_id="entry-1", title="Robbie", options={},
            runtime_data=runtime_data(
                mission_timer_store=mts, cloud_coordinator=cloud,
            ),
        )
        if monkeypatch is not None:
            from custom_components.roomba_plus import callbacks

            monkeypatch.setattr(
                callbacks, "_remember_measured_room_time",
                lambda _entry, room, seconds, **kw: learned.append((room, seconds, kw["mode"])),
            )
        fired: list[dict] = []
        hass.bus.async_listen("roomba_plus_room_completed", lambda e: fired.append(dict(e.data)))
        if learned is not None:
            from custom_components.roomba_plus.callbacks import _learn_the_last_room

            ms.operating_mode = 6
            _learn_the_last_room(entry, ms, status_of({"operatingMode": 0}))
        _complete_the_last_room(hass, entry, ms)
        return fired

    @pytest.mark.asyncio
    async def test_the_room_it_ended_in(self, hass):
        fired = self._fired(hass, ran=True, skip=False)
        await hass.async_block_till_done()
        assert [(e["room_name"], e["room_idx"], e["duration_sec"]) for e in fired] == [
            ("Hallway", 1, 180)
        ]
        # The same fields as the other `room_completed` paths (B4, 4.6.0).
        assert (fired[0]["area_id"], fired[0]["area_name"]) == (None, None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cloud", [None, object()], ids=["no-account", "account"])
    async def test_its_time_is_learned_without_the_account(self, hass, monkeypatch, cloud):
        """As a room's time is when the robot moves on (review of S3): by
        the robot without an account, from the cloud's room events with
        one. In the mode the mission cleaned in, not the end message's 0
        (review, C5)."""
        from custom_components.roomba_plus.room_times import cleaning_mode

        learned: list = []
        self._fired(hass, ran=True, skip=False, cloud=cloud, learned=learned,
                    monkeypatch=monkeypatch)
        assert learned == ([] if cloud else [("Hallway", 180.0, cleaning_mode(6))])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("ran", "skip"), [(False, False), (True, True)],
                             ids=["only-reached", "skipped"])
    async def test_not_a_room_it_did_not_clean(self, hass, ran, skip):
        fired = self._fired(hass, ran=ran, skip=skip)
        await hass.async_block_till_done()
        assert fired == []


class TestTheRecordSaysWhoStartedIt:
    """4.9-1: the record takes the initiator `mission_started` gave. A
    demand clean was named only in the event; the record kept what the
    robot reported at the end."""

    @pytest.mark.asyncio
    async def test_a_demand_clean(self, hass, monkeypatch, enable_custom_integrations):
        import time

        from tests.replay import Replay

        run = {"cycle": "clean", "phase": "run", "mssnStrtTm": 1_789_747_781,
               "initiator": "localApp", "error": 0}
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": dict(run, cycle="none", phase="charge"),
                                    "batPct": 100})
        started: list[str] = []
        hass.bus.async_listen("roomba_plus_mission_started",
                              lambda e: started.append(e.data["initiator"]))
        entry.runtime_data.demand_triggered_ts = time.monotonic()
        await replay.at(10, {"cleanMissionStatus": run})
        await replay.at(600, {"cleanMissionStatus": dict(run, phase="hmPostMsn")})
        for t in (700, 730, 760, 790):
            await replay.at(t, {"cleanMissionStatus": dict(run, cycle="none", phase="charge"),
                                "bbmssn": {"nMssn": 42}})
        (record,) = entry.runtime_data.mission_store.records
        await replay.unload()
        assert started == ["demand"]
        assert record.initiator == "demand"


class TestAMissionCarriesOnAfterARestart:
    """4.9-1: a mission Home Assistant restarts in is carried on, not
    opened again (the i7 recording covers that in test_recorded_missions);
    one that ended while Home Assistant was away is dropped."""

    @staticmethod
    def _cms(**kw):
        base = {"cycle": "clean", "phase": "run", "mssnStrtTm": 1_789_747_800,
                "initiator": "localApp", "error": 0, "nMssn": 10}
        base.update(kw)
        return base

    @pytest.mark.asyncio
    @pytest.mark.parametrize("restart", [False, True], ids=["no-restart", "restart"])
    async def test_a_robot_freed_before_the_restart_resumed(
        self, hass, monkeypatch, freezer, enable_custom_integrations, restart,
    ):
        """Stuck, freed, cleaning on, Home Assistant restarted, then home:
        `stuck_and_resumed` either way (review, S3)."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_completed",
                              lambda e: completed.append(e.data.get("result")))
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100, "bbrun": {"nStuck": 5, "nPicks": 0}})
        t = 0

        async def at(dt, reported):
            nonlocal t
            t += dt
            await replay.run_timers_until(t, freezer)
            await replay.at(t, reported)

        await at(20, {"cleanMissionStatus": cms()})
        await at(300, {"cleanMissionStatus": cms(), "bbrun": {"nStuck": 6, "nPicks": 0}})
        await at(10, {"cleanMissionStatus": cms(phase="stuck")})
        await at(120, {"cleanMissionStatus": cms(phase="run")})
        await at(60, {"cleanMissionStatus": cms(phase="run", sqft=10)})
        if restart:
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
        for _ in range(20):
            await at(60, {"cleanMissionStatus": cms(phase="run", sqft=20)})
        await at(60, {"cleanMissionStatus": cms(phase="hmPostMsn", sqft=30)})
        for _ in range(3):
            await at(30, {"cleanMissionStatus": cms(phase="charge", cycle="none", sqft=30)})
        (record,) = entry.runtime_data.mission_store.records
        await replay.unload()
        assert completed == ["stuck_and_resumed"]
        assert record.stuck_at_ts

    @pytest.mark.asyncio
    async def test_nothing_is_kept_once_the_mission_is_over(
        self, hass, hass_storage, monkeypatch, enable_custom_integrations,
    ):
        """After its end, a restart finds no mission to carry on, and the
        Clean Base emptying the bin with the same start time is not one
        (review, C6)."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        started: list = []
        hass.bus.async_listen("roomba_plus_mission_started", lambda e: started.append(1))
        await replay.at(10, {"cleanMissionStatus": cms()})
        await replay.at(600, {"cleanMissionStatus": cms(phase="hmPostMsn")})
        assert hass_storage[f"roomba_plus_mission_flow_{entry.entry_id}"]["data"]["mission"]
        for at in (700, 730, 760):
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="charge")})
        await hass.async_block_till_done()
        assert hass_storage[f"roomba_plus_mission_flow_{entry.entry_id}"]["data"]["mission"] is None
        await replay.at(800, {"cleanMissionStatus": cms(cycle="evac", phase="evac")})
        assert not entry.runtime_data.mission_flow.in_mission
        assert started == [1]
        await replay.unload()

    @pytest.mark.asyncio
    async def test_after_a_long_absence_the_next_mission_is_recorded_as_any(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """A mission recorded at the time it was last seen leaves nothing
        behind: the next one ends when it ends, with `mission_completed`
        (review of 4.9.0b5, C6)."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_completed", lambda e: completed.append(1))
        await replay.run_timers_until(10, freezer)
        await replay.at(10, {"cleanMissionStatus": cms(), "batPct": 100})
        await replay.run_timers_until(400, freezer)
        await replay.at(400, {"cleanMissionStatus": cms(), "batPct": 90})
        await replay.restart_at(4000, freezer, {"cleanMissionStatus": cms(cycle="none", phase="charge")})
        await replay.run_timers_until(4200, freezer)
        later = cms(mssnStrtTm=1_789_747_800 + 5000, nMssn=11)
        await replay.at(5000, {"cleanMissionStatus": later})
        await replay.run_timers_until(5600, freezer)
        await replay.at(5600, {"cleanMissionStatus": {**later, "phase": "hmPostMsn"}})
        for at in (5700, 5730, 5760):
            await replay.run_timers_until(at, freezer)
            await replay.at(at, {"cleanMissionStatus": {**later, "cycle": "none", "phase": "charge"}})
        quiet, second = entry.runtime_data.mission_store.records
        assert completed == [1]
        assert quiet.end_unknown is True and second.end_unknown is None
        assert second.duration_min >= 10
        await replay.unload()

    @pytest.mark.asyncio
    async def test_the_absence_is_counted_to_the_restart(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Back after a minute, but the robot's state arrives only 15
        minutes later: a short absence, recorded with the event (review
        of 4.9.0b5, S1)."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_completed", lambda e: completed.append(1))
        await replay.run_timers_until(10, freezer)
        await replay.at(10, {"cleanMissionStatus": cms(), "batPct": 100})
        await replay.run_timers_until(400, freezer)
        await replay.at(400, {"cleanMissionStatus": cms(), "batPct": 90})
        await replay.restart_at(460, freezer, not_yet=("cleanMissionStatus",))
        for at in (1300, 1330, 1360):
            await replay.run_timers_until(at, freezer)
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="charge")})
        (record,) = entry.runtime_data.mission_store.records
        assert completed == [1]
        assert record.end_unknown is None
        await replay.unload()

    @pytest.mark.asyncio
    async def test_a_mission_cleaning_on_after_a_long_absence_ends_as_any(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """After a long absence the robot first reports no cycle -- a
        blip between rooms -- then cleans on: its end is seen after all
        (review of 4.9.0b5, C1)."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_completed", lambda e: completed.append(1))
        await replay.run_timers_until(10, freezer)
        await replay.at(10, {"cleanMissionStatus": cms(), "batPct": 100})
        await replay.restart_at(4000, freezer, {"cleanMissionStatus": cms(cycle="none", phase="run")})
        await replay.at(4001, {"cleanMissionStatus": cms()})
        await replay.run_timers_until(4600, freezer)
        await replay.at(4600, {"cleanMissionStatus": cms(phase="hmPostMsn")})
        for at in (4700, 4730, 4760):
            await replay.run_timers_until(at, freezer)
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="charge")})
        (record,) = entry.runtime_data.mission_store.records
        assert completed == [1]
        assert record.end_unknown is None
        assert record.duration_min >= 76
        await replay.unload()

    @pytest.mark.asyncio
    async def test_one_over_after_a_long_absence_is_recorded_quietly(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Kept mission; Home Assistant away for an hour; the robot first
        says it is emptying its bin, then back on the dock (C8): recorded,
        ending when Home Assistant last saw it run, without an end battery
        level and without `mission_completed`."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        started: list = []
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_started", lambda e: started.append(1))
        hass.bus.async_listen("roomba_plus_mission_completed", lambda e: completed.append(1))
        await replay.run_timers_until(10, freezer)
        await replay.at(10, {"cleanMissionStatus": cms(), "batPct": 100})
        await replay.run_timers_until(400, freezer)
        await replay.at(400, {"cleanMissionStatus": cms(), "batPct": 90})
        await replay.restart_at(4000, freezer, {"cleanMissionStatus": cms(cycle="evac", phase="evac")})
        for at in (4100, 4130, 4160, 4190):
            await replay.run_timers_until(at, freezer)
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                 "batPct": 100})
        (record,) = entry.runtime_data.mission_store.records
        assert started == [1]
        assert completed == []
        # Last seen running at 400 s, when the five-minute write came
        # round: a mission of minutes, not of an hour and more.
        assert record.duration_min <= 7
        assert (record.battery_start_pct, record.battery_end_pct) == (100, None)
        assert entry.runtime_data.mission_flow.kept is None
        await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("before", "stop_cycle", "finished"), [
        ("hmPostMsn", "none", True), ("run", "clean", False),
    ], ids=["no-dock-end", "stopped-by-the-user"])
    async def test_a_stop_that_ends_the_mission_is_the_robots_end(
        self, hass, monkeypatch, enable_custom_integrations, before, stop_cycle, finished,
    ):
        """A robot without a dock ends in `stop` with the cycle closed,
        after its own `hmPostMsn`; a stop with the cycle open is the
        user's (review, C5)."""
        from custom_components.roomba_plus import callbacks
        from tests.replay import Replay

        reported: list = []
        monkeypatch.setattr(callbacks, "_complete_the_last_room",
                            lambda _hass, _entry, _ms: reported.append(1))
        cms = self._cms
        replay = Replay(hass, monkeypatch)
        await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                            "batPct": 100})
        await replay.at(10, {"cleanMissionStatus": cms()})
        await replay.at(600, {"cleanMissionStatus": cms(phase=before)})
        for at in (700, 730, 760):
            await replay.at(at, {"cleanMissionStatus": cms(cycle=stop_cycle, phase="stop")})
        for at in (800, 830, 860):
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="stop")})
        assert reported == ([1] if finished else [])
        await replay.unload()

    @pytest.mark.asyncio
    async def test_one_over_after_a_restart_is_closed_as_usual(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Home Assistant restarted as the mission ended (C8): closed as if
        it had not been away, with `mission_completed`, and the next
        mission is a new one."""
        from tests.replay import Replay

        cms = self._cms
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup({"cleanMissionStatus": cms(cycle="none", phase="charge"),
                                    "batPct": 100})
        started: list[int] = []
        completed: list = []
        hass.bus.async_listen("roomba_plus_mission_started",
                              lambda e: started.append(round(replay.elapsed)))
        hass.bus.async_listen("roomba_plus_mission_completed",
                              lambda e: completed.append(e.data["result"]))
        await replay.at(10, {"cleanMissionStatus": cms()})
        await replay.at(600, {"cleanMissionStatus": cms(phase="hmPostMsn")})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for at in (660, 690, 720):
            await replay.run_timers_until(at, freezer)
            await replay.at(at, {"cleanMissionStatus": cms(cycle="none", phase="charge")})
        assert completed == ["completed"]
        (record,) = entry.runtime_data.mission_store.records
        assert record.duration_min == 11
        await replay.run_timers_until(2000, freezer)
        await replay.at(2000, {"cleanMissionStatus": cms(mssnStrtTm=1_789_749_781, nMssn=11)})
        assert started == [10, 2000]
        await replay.unload()


class TestNoMissionStartFromTheMonotonicClock:
    """A start taken from `loop.time()` is seconds since boot: 0 for one
    second half an hour or an hour after a boot, and 0 is "no start".
    Two tests here failed now and then on a fresh machine for that."""

    def test_no_test_here_takes_a_start_from_it(self):
        import pathlib
        import re

        source = pathlib.Path(__file__).read_text(encoding="utf-8")
        assert not re.findall(r"int\(loop\.time\(\)\)\s*-", source)

    def test_a_start_is_in_epoch_seconds(self):
        """As the robot reports `mssnStrtTm`; never near 0, which is "no
        start" (callbacks, "NOT A MISSION")."""
        assert started_ago(3600) > 1_700_000_000


class TestALateCloudReportEndToEnd:
    """C12 through everything real: a room clean sent by the action, the
    fake robot's mission, its end, and iRobot's record arriving 1 000 s
    later at the fake cloud. Only the checkpoint 20 minutes after the end
    can find it; before C12 the asking stopped at 10 minutes and the
    record went to the next mission (@msva17)."""

    BLID = "0123456789ABCDEF"
    MAP = "D8MepS5KRD6DTWlG-g5IEw"
    VERSION = "251229T165154"

    def _record(self, number, started, ended):
        """iRobot's record of the mission: the shape of the i3+ capture
        (irobot_missionhistory_i3plus.json, mission 434), with this
        mission's number, times and map."""
        from tests.fake_irobot_cloud import load_fixture

        record = load_fixture("irobot_missionhistory_i3plus.json")[0]
        record.update({
            "nMssn": number, "startTime": started, "timestamp": ended,
            "pmaps": [{self.MAP: self.VERSION}], "pmaps_robot": [{self.MAP: self.VERSION}],
            "pmaps_info": [{"pmap_id": self.MAP, "pmapv_id": self.VERSION}],
            "cmd": {"time": started, "initiator": "localApp", "command": "start"},
        })
        record["timeline"].update({"nMssn": number, "cmd": record["cmd"]})
        return record

    @pytest.mark.asyncio
    async def test_the_record_found_at_twenty_minutes_is_reported(
        self, hass, monkeypatch, aioclient_mock, freezer, enable_custom_integrations,
    ):
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.fake_irobot_cloud import i3plus_cloud, idle_on_the_i3plus_map
        from tests.replay import Replay

        cloud = i3plus_cloud()
        cloud.install(aioclient_mock)
        state = idle_on_the_i3plus_map()
        robot = FakeClassicRobot(self.BLID)
        replay = Replay(hass, monkeypatch, blid=self.BLID)
        await replay.setup(state, cloud=cloud, robot=robot)
        reported = []
        hass.bus.async_listen("roomba_plus_mission_reported", lambda e: reported.append(e.data))
        completed = []
        hass.bus.async_listen("roomba_plus_mission_completed", lambda e: completed.append(e.data))
        try:
            # roombapy stamps a command with the wall clock; at home that
            # is the clock Home Assistant runs on, here the replay's.
            freezer.move_to(datetime.datetime.fromtimestamp(replay.clock.time(), datetime.UTC))
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                blocking=True,
            )
            await hass.async_block_till_done()
            started = int(replay.clock.time())
            status = dict(replay.client.master_state["state"]["reported"]["cleanMissionStatus"])
            assert status["nMssn"] == 811
            assert status["mssnStrtTm"] == started
            status["sqft"] = 78

            # Ten minutes in the kitchen, home, charging.
            await replay.run_timers_until(600, freezer)
            await replay.at(600, {"cleanMissionStatus": {**status, "phase": "hmPostMsn"}})
            # Docked and held there, as in the j9 recording (charge at
            # 2240 s, `none` at 2265 s): a burst would not end it.
            await replay.at(615, {"cleanMissionStatus": {**status, "phase": "charge"}})
            await replay.at(620, {"cleanMissionStatus": {**status, "cycle": "none", "phase": "charge"}})
            await replay.at(630, {"cleanMissionStatus": {**status, "cycle": "none", "phase": "charge"}})
            assert len(completed) == 1
            ended = int(replay.clock.time())

            # Asked at 90 s and 10 minutes after the end: nothing yet.
            await replay.run_timers_until(620 + 1000, freezer)
            assert reported == []
            asked = cloud.calls(rf"^/v1/{self.BLID}/missionhistory$")

            cloud.report_mission(self.BLID, self._record(811, started, ended))
            await replay.run_timers_until(620 + 1250, freezer)
            assert cloud.calls(rf"^/v1/{self.BLID}/missionhistory$") > asked
            (event,) = reported
            assert event["after_sec"] == 1200
            assert event["rooms"] == ["Kuchnia"]
            (record,) = replay.entry.runtime_data.mission_store.records
            assert event["mission_id"] == record.id
            assert record.number == 811
        finally:
            await replay.unload()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["times", "wifi", "nothing"])
async def test_what_a_cloud_refresh_adds_to_a_mission_is_stored(
    hass, monkeypatch, aioclient_mock, enable_custom_integrations, missing,
):
    """v2.9.0, @Thonno: a mission is filled in from the cloud at every
    refresh, not only once, and either half alone is written to disk: the
    times, or the fields only the cloud has. With nothing new there is
    nothing to write."""
    from tests.fake_classic_robot import FakeClassicRobot
    from tests.fake_irobot_cloud import I3PLUS_BLID, i3plus_cloud, idle_on_the_i3plus_map
    from tests.mission_records import record_of
    from tests.replay import Replay

    cloud = i3plus_cloud()
    cloud.install(aioclient_mock)
    replay = Replay(hass, monkeypatch, blid=I3PLUS_BLID)
    entry = await replay.setup(
        idle_on_the_i3plus_map(), cloud=cloud, robot=FakeClassicRobot(I3PLUS_BLID))
    try:
        coordinator = entry.runtime_data.cloud_coordinator
        store = entry.runtime_data.mission_store
        newest = coordinator.cloud_missions[0]
        ended = datetime.datetime.fromtimestamp(newest.end_ts, datetime.UTC).isoformat()
        began = datetime.datetime.fromtimestamp(newest.start_ts, datetime.UTC).isoformat()
        record = record_of({
            "id": f"m_{newest.start_ts}", "nMssn": newest.number, "started_at": began,
            "ended_at": ended, "duration_min": 10, "result": "completed",
        })
        store._records.append(record)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert record.wifi_bars == newest.wifi_bars, "filled in by the first refresh"

        saves = []
        real_save = store.async_save

        async def _save(*args, **kwargs):
            saves.append(1)
            await real_save(*args, **kwargs)

        monkeypatch.setattr(store, "async_save", _save)
        if missing == "times":
            # As a 980 leaves it: no start, so the end stands for both.
            record.started_at, record.duration_min = ended, 0
        elif missing == "wifi":
            record.wifi_bars = None
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert (record.started_at, record.duration_min) == (began, 10)
        assert record.wifi_bars == newest.wifi_bars
        assert len(saves) == (0 if missing == "nothing" else 1)
    finally:
        await replay.unload()


class TestNothingOfAMissionOutlivesIt:
    """Once a mission has ended, the entry's MissionState is a fresh one,
    but for what belongs to the robot or to the last command rather than
    to the mission. The next start resets the same fields, so a reset
    the end forgot shows only between missions: in what the entities
    read while the robot sits on its dock, and in a restart's resumed
    state. Played through the real setup (rule 11)."""

    #: Kept on purpose, each for its reason.
    KEPT = {
        "last_phase",          # the robot's last phase, which the next message compares with
        "plan_command_time",   # the room plan belongs to the last command, not to a mission
        "plan_built",
        "saw_travelling",      # read by the record write the end schedules; reset at the start
        "cleaned_in_room",
    }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", [
        "classic_i8_clean_base_two_recharges_bin_full.json",   # recharges, bin full
        "classic_i7_plain_dock_recharge_bin_full.json",        # recharge on a plain dock
        "classic_j7_clean_base_rooms_evac.json",                # rooms from HA
        "classic_j9_rooms_one_by_one_with_a_braava.json",       # several missions in a row
        "classic_combo_essential_ha_start_ends_low_battery.json",   # ends home for its battery
    ])
    async def test_the_state_after_the_end_is_fresh(
        self, hass, monkeypatch, freezer, enable_custom_integrations, name,
    ):
        import dataclasses

        from custom_components.roomba_plus.mission_flow import MissionState
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch, name, freezer=freezer)
        assert played.completed, "the recording ends a mission"
        fresh = dataclasses.asdict(MissionState())
        left = {k: v for k, v in played.state_after.items()
                if k not in self.KEPT and v != fresh[k]}
        assert left == {}
        # Nor the mission's room plan, on a robot that keeps one.
        if played.timer_after:
            assert played.timer_after == {"mission_id": None, "planned_rooms": [],
                                          "visited_rooms": []}


class TestHowAMissionEnds:
    """The result `_confirm_mission_end` hands the record, case by case.
    Decision logic on a MissionState, with the record write captured."""

    @classmethod
    def _end(cls, monkeypatch, *, error=0, stuck=False, nstuck=1, finished=False,
             recovered=None, cleared_ago=None, home_for_battery=False, error_code=0,
             counted=None):
        from types import SimpleNamespace

        from custom_components.roomba_plus import callbacks as cb

        captured = {}

        def _record(*args, **kwargs):
            captured.update(kwargs)
            return MagicMock()

        monkeypatch.setattr(cb, "async_record_mission", _record)
        monkeypatch.setattr(cb, "_mission_recovered_after_stuck", lambda *a: recovered)
        monkeypatch.setattr(cb._time_mod, "monotonic", lambda: 10_000.0)
        ms = cb._MissionState()
        ms.had_cleaning_phase = True
        ms.end_signal_streak = 99
        ms.mission_start_ts = 1700000000
        ms.had_stuck_event = stuck
        ms.finished_by_robot = finished
        ms.home_for_battery = home_for_battery
        ms.mission_error_code = error_code
        ms.stuck_cleared_ts = 10_000.0 - cleared_ago if cleared_ago is not None else 0.0
        entry = SimpleNamespace(
            runtime_data=runtime_data(mission_timer_store=None, mission_store=None,
                                         cloud_coordinator=None),
            async_create_task=lambda _hass, _coro, **_kw: None,
            entry_id="e",
        )
        cb._confirm_mission_end(
            ms, MagicMock(), entry, end_gate_passes=True, looks_like_end=True,
            mission=status_of({"phase": "charge", "cycle": "none", "error": error, "nMssn": 667}),
            phase="charge", reported={"bbrun": {"nStuck": nstuck, "nPicks": 0}},
            counters=cls._counters(counted),
        )
        return captured

    @staticmethod
    def _counters(counted):
        """The robot's counters, with mission 667 counted in `counted`."""
        from custom_components.roomba_plus.mission_counters import MissionCounters

        if counted is None:
            return None
        counters = MissionCounters()
        before = {"nMssn": 666, "nMssnOk": 528, "nMssnC": 25, "nMssnF": 113}
        counters.note(before)
        counters.note({**before, "nMssn": 667, counted: before[counted] + 1})
        return counters

    @pytest.mark.parametrize(("counted", "result"), [
        ("nMssnF", "stuck_and_abandoned"), ("nMssnOk", "stuck_and_resumed"),
    ])
    def test_a_failed_mission_did_not_resume(self, monkeypatch, counted, result):
        """@msva17's j7+ (#286): the way to the room was blocked, it drove
        home itself and counted the mission as failed."""
        captured = self._end(monkeypatch, stuck=True, finished=True, counted=counted)
        assert captured["result_override"] == result

    @pytest.mark.parametrize(("case", "done"), [
        ({"nstuck": 0}, [1]),
        ({"stuck": True}, [1]),
        # Counted only after the end, with no stuck seen on the way: the
        # record says `stuck` (@msva17's j7+, #286).
        ({}, []),
    ], ids=["plain", "resumed", "counted-at-the-end"])
    def test_the_last_room_is_done_only_where_the_mission_is(self, monkeypatch, case, done):
        from custom_components.roomba_plus import callbacks

        completed: list[int] = []
        monkeypatch.setattr(callbacks, "_complete_the_last_room",
                            lambda _hass, _entry, _ms: completed.append(1))
        self._end(monkeypatch, finished=True, **case)
        assert completed == done

    @pytest.mark.parametrize(("case", "result"), [
        ({}, None),
        # An empty battery (46) after a stuck: an error, not a recovery.
        ({"error": 46, "stuck": True}, "error"),
        # ... but only with a stuck the robot counted.
        ({"error": 46, "stuck": True, "nstuck": 0}, None),
        ({"stuck": True, "finished": True}, "stuck_and_resumed"),
        ({"stuck": True, "recovered": False}, "stuck_and_abandoned"),
        ({"stuck": True, "recovered": True}, "stuck_and_resumed"),
        # The cloud cannot say: freed more than five minutes before the end.
        ({"stuck": True, "cleared_ago": 301.0}, "stuck_and_resumed"),
        ({"stuck": True, "cleared_ago": 300.0}, "stuck_and_abandoned"),
        ({"stuck": True}, "stuck_and_abandoned"),
        ({"stuck": True, "nstuck": 0}, None),
        ({"home_for_battery": True}, "cancelled"),
        # Home for the battery, but the mission ended on an error.
        ({"home_for_battery": True, "error": 17}, None),
        ({"home_for_battery": True, "error_code": 17}, None),
        ({"home_for_battery": True, "error": 46}, None),
    ], ids=lambda v: v if isinstance(v, str) or v is None else ",".join(f"{k}={x}" for k, x in v.items()) or "plain")
    def test_the_result(self, monkeypatch, case, result):
        captured = self._end(monkeypatch, **case)
        assert captured["result_override"] == result
        assert captured["ended_by"] == ("low_battery" if result == "cancelled" else None)


class TestTheRecordSaysWhatWasAskedFor:
    """The record's scope comes from the start command in the recording:
    rooms when it named regions, the whole home when it named none."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("name", "scope"), [
        ("classic_j7_clean_base_rooms_evac.json", "rooms"),             # regions 7 and 8
        ("classic_i8_clean_base_two_recharges_bin_full.json", "whole_home"),  # no regions
    ])
    async def test_the_scope(self, hass, monkeypatch, freezer, enable_custom_integrations,
                             name, scope):
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch, name, freezer=freezer)
        (record,) = played.records
        assert record.scope == scope
        assert record.stuck_at_ts is None   # no stuck in either


class TestAStartLeavesNothingOfTheMissionBefore:
    """A start on a state the last mission left behind (it never ended:
    Home Assistant missed the end, or a new start came first) keeps none
    of it. Every field holds a stale value; after the start each is fresh
    or set from this start's message, but for those kept on purpose."""

    #: Not the start's to reset, each for its reason.
    KEPT = {
        "last_phase", "plan_command_time", "plan_built",   # the robot's and the last command's
        "was_travelling", "cleaned_in_room", "travel_started_at",   # room tracking resets them
        "end_signal_streak", "end_signal_first_ts",   # reset by the next message that is no end
        "ended_while_away_at",                        # reset by the next `run`
    }

    @staticmethod
    def _start(*, start_ts=1700000000, options=None, states=None, battery=None):
        import dataclasses

        from custom_components.roomba_plus import callbacks as cb
        from custom_components.roomba_plus.mission_flow import MissionState
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore
        from tests.conftest import entry_mock

        entry = entry_mock()
        entry.options = options or {}
        entry.runtime_data.cloud_coordinator = None
        entry.runtime_data.map_capability = None
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.prime_status_coordinator = None
        entry.runtime_data.mission_timer_store = MissionTimerStore()
        entry.runtime_data.presence_manager = MagicMock()
        entry.runtime_data.robot_profile_store = MagicMock()
        ms = MissionState()
        for field in dataclasses.fields(ms):
            stale = {bool: True, int: 7, float: 7.0, str: "x", list: ["Old room"]}
            setattr(ms, field.name, stale.get(type(getattr(ms, field.name)), "x"))
        ms.had_cleaning_phase = False   # what lets a start through
        status = {"cycle": "clean", "phase": "run", "nMssn": 5, "mssnStrtTm": start_ts,
                  "initiator": "localApp", "error": 0}
        reported = {"cleanMissionStatus": status, "bbrun": {"nStuck": 3, "nPicks": 4},
                    "lastCommand": {"command": "start", "initiator": "localApp",
                                    "time": 1700000000}}
        if battery is not None:
            reported["batPct"] = battery
        hass = MagicMock()
        hass.states.get = lambda eid: (states or {}).get(eid)
        cb._handle_mission_start(
            ms, hass, entry, phase="run", reported=reported, mission=status_of(status),
            candidate_cycle="clean", candidate_mission_start_ts=start_ts,
        )
        return ms, entry

    def test_the_state_after_a_start(self):
        import dataclasses

        from custom_components.roomba_plus.mission_flow import MissionState

        ms, _entry = self._start()
        fresh = dataclasses.asdict(MissionState())
        left = {k: v for k, v in dataclasses.asdict(ms).items()
                if k not in self.KEPT and v != fresh[k]}
        assert left == {
            "had_cleaning_phase": True,
            "mission_start_ts": 1700000000,
            "current_mission_scope": "whole_home",   # the command named no regions
            "nstuck_at_start": 3,                    # the counters at the start
            "npicks_at_start": 4,
            "start_initiator": "localApp",
        }

    @pytest.mark.parametrize("start_ts", [1700000000, 0])
    def test_presence_hears_of_the_start(self, start_ts, monkeypatch):
        """Pausing for presence counts cleanings by when they began: the
        robot's start time, or now when it gave none."""
        import datetime

        _ms, entry = self._start(start_ts=start_ts)
        (when,), _ = entry.runtime_data.presence_manager.record_clean_event.call_args
        if start_ts:
            assert when == datetime.datetime(2023, 11, 14, 22, 13, 20, tzinfo=datetime.timezone.utc)
        else:
            assert abs((datetime.datetime.now(datetime.timezone.utc) - when).total_seconds()) < 60

    def test_the_start_notes_its_battery_and_number(self):
        _ms, entry = self._start(battery=83)
        assert entry.runtime_data.mission_battery == {
            "number": 5, "start": 83, "last": 83, "recharged": False,
            "used_before": 0, "leg_start": 83, "dock": None, "legs": 0, "legs_known": True}

    def test_the_outside_sensors_are_noted_at_the_start(self):
        """Correlation (4.8-10): the numeric ones of the chosen sensors,
        each by its id; one without a state or a number is left out."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.const import CONF_CORRELATION_ENTITIES

        states = {"sensor.humidity": SimpleNamespace(state="61.5"),
                  "sensor.window": SimpleNamespace(state="open"),
                  "sensor.pollen": SimpleNamespace(state="3")}
        _ms, entry = self._start(
            options={CONF_CORRELATION_ENTITIES: [
                "sensor.humidity", "sensor.gone", "sensor.window", "sensor.pollen"]},
            states=states,
        )
        store = entry.runtime_data.robot_profile_store
        (values, at), _ = store.record_correlation_snapshot.call_args
        assert values == {"sensor.humidity": 61.5, "sensor.pollen": 3.0}
        assert at > 1_700_000_000


class TestAMissionCarriedOverARestart:
    """`_resume_kept_mission`, played through the real setup."""

    @pytest.mark.asyncio
    async def test_the_resumed_start_is_the_same_mission(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@azeiop's i7, restarted at 1500 s while it cleaned: the start
        announced again is the mission's own, with the phase it is in."""
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json",
                             freezer=freezer, reload_at=1500.0)
        first, again = [e for e in played.flow_events if type(e).__name__ == "MissionStarted"]
        assert first.start_ts == 1796718389
        assert (again.start_ts, again.initiator, again.scope, again.rooms, again.mission_number) == (
            first.start_ts, first.initiator, first.scope, first.rooms, first.mission_number)
        assert (first.phase, again.phase) == ("run", "run")

    @pytest.mark.asyncio
    async def test_away_in_the_second_recharge_until_after_the_end(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@travisboss's i8+, Home Assistant away from 12000 s (charging
        since 10761 s, last seen at 11707 s) to 20000 s, after its end at
        14668 s. The first recharge (3279 s to 7680 s, 73 min) stays, and
        the second counts to when it was last seen: 16 min. The mission
        ends there too: 195 min, end unknown, no mission_completed."""
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch, "classic_i8_clean_base_two_recharges_bin_full.json",
                             freezer=freezer, away=(12000.0, 20000.0))
        assert played.completed == []
        (record,) = played.records
        assert record.recharge_min == 73 + 16
        assert record.duration_min == 195
        assert record.end_unknown is True


class TestTheStartsCommandIsNoted:
    """The diagnostics keep, per start, the mission and the command that
    began it (`mission_start_commands`)."""

    @pytest.mark.asyncio
    async def test_the_note(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """@travisboss's i8+: the start command at 0.7 s (time
        1797177605), mission 846 running from 1.65 s, started at
        1797177606: one second after the command."""
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch,
                             "classic_i8_clean_base_two_recharges_bin_full.json",
                             freezer=freezer)
        (note,) = played.start_commands
        assert note["mission"] == {"initiator": "localApp", "cycle": "clean",
                                   "phase": "run", "nMssn": 846}
        assert note["command_age_sec"] == 1
        assert note["in_this_message"] is False   # it came in its own message before
        assert note["scope"] == "whole_home"


class TestWhatTheMessagesTell:
    """make_mission_callback: what single messages change on the entry."""

    @staticmethod
    def _feed(messages):
        """Feed (monotonic seconds, reported) pairs."""
        hass, entry, _recorded, _store = callback_env()
        entry.runtime_data.last_firmware_version = None
        entry.runtime_data.firmware_updated_at = None
        cb = make_mission_callback(hass, entry)
        captured: list[dict] = []
        now = [0.0]

        async def _capture(*args, **kwargs):
            captured.append(dict(kwargs))

        with patch("custom_components.roomba_plus.callbacks.async_record_mission",
                   new_callable=AsyncMock) as record, \
             patch("custom_components.roomba_plus.callbacks._time_mod") as tmock:
            record.side_effect = _capture
            tmock.monotonic.side_effect = lambda: now[0]
            tmock.time.return_value = 1000.0
            for at, message in messages:
                now[0] = at
                cb({"state": {"reported": message}})
            hass.loop.run_until_complete(asyncio.sleep(0))
        return entry.runtime_data, captured

    @staticmethod
    def _status(phase, cycle="clean", **extra):
        return {"cleanMissionStatus": {"cycle": cycle, "phase": phase, "sqft": 100,
                                       "mssnStrtTm": 1700000000, "initiator": "schedule",
                                       "error": 0, **extra},
                "bbrun": {"nStuck": 0, "nPicks": 0}}

    def test_a_new_firmware_is_noticed_once(self):
        """binary_sensor.*_firmware_updated: the first version seen is no
        update; a different one is, and the same one again is not."""
        idle = self._status("charge", cycle="none")
        data, _ = self._feed([(10.0, {**idle, "softwareVer": "v1"})])
        assert (data.last_firmware_version, data.firmware_updated_at) == ("v1", None)
        data, _ = self._feed([(10.0, {**idle, "softwareVer": "v1"}),
                              (20.0, {**idle, "softwareVer": "v1"})])
        assert data.firmware_updated_at is None
        data, _ = self._feed([(10.0, {**idle, "softwareVer": "v1"}),
                              (20.0, {**idle, "softwareVer": "v2"})])
        assert (data.last_firmware_version, data.firmware_updated_at) == ("v2", 1000.0)

    def _mission_with_a_stop_home(self, home, *, rechrgM=None):
        s = self._status
        extra = {} if rechrgM is None else {"rechrgM": rechrgM}
        return self._feed([
            (10.0, s("run")), (20.0, s("run")),
            (100.0, s("hmMidMsn", **extra)), (100.0 + home / 2, s("hmMidMsn", **extra)),
            (100.0 + home, s("run")), (110.0 + home, s("run")),
            (200.0 + home, s("charge", cycle="none")), (210.0 + home, s("charge", cycle="none")),
            (230.0 + home, s("charge", cycle="none")),
        ])

    def test_a_recharge_the_robot_does_not_count_is_timed(self):
        """A robot that reports no `rechrgM`: the minutes it spends home in
        the middle of the mission (`hmMidMsn`) are the recharge: 20 here.
        Exact, unlike the recordings, which allow two minutes either way
        and so would not notice a minute of 61 seconds."""
        _, captured = self._mission_with_a_stop_home(1200.0)
        (record,) = captured
        assert record["recharge_min"] == 20

    def test_a_recharge_the_robot_counts_is_taken(self):
        """With `rechrgM` the robot's own count of the leg is taken."""
        _, captured = self._mission_with_a_stop_home(1200.0, rechrgM=15)
        (record,) = captured
        assert record["recharge_min"] == 15

    @pytest.mark.asyncio
    async def test_the_recharge_shows_while_the_mission_runs(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@travisboss's i8+ stopped at 12000 s, in its second recharge
        (charging since 10761 s): the mission's timer shows the 73 min of
        the first and of the second at least up to its last message
        (11707 s, 16 min), at most up to 12000 s (21 min)."""
        from tests.test_recorded_missions import _play

        played = await _play(hass, monkeypatch,
                             "classic_i8_clean_base_two_recharges_bin_full.json",
                             freezer=freezer, until=12000.0)
        assert 73 + 16 <= played.live_recharge_min <= 73 + 21


@pytest.mark.asyncio
async def test_a_map_changed_in_the_app_is_announced_once(
    hass, monkeypatch, aioclient_mock, enable_custom_integrations,
):
    """#286 (@azrael-229): the retrain events came after every mission.
    They follow the version the USER made, in the cloud's own list."""
    from pytest_homeassistant_custom_component.common import async_capture_events

    from tests.fake_irobot_cloud import (
        I3PLUS_BLID, I3PLUS_MAP, i3plus_cloud, idle_on_the_i3plus_map,
    )
    from tests.replay import Replay

    cloud = i3plus_cloud()
    cloud.install(aioclient_mock)
    replay = Replay(hass, monkeypatch, blid=I3PLUS_BLID)
    await replay.setup(idle_on_the_i3plus_map(), cloud=cloud)
    started = async_capture_events(hass, "roomba_plus_map_retrain_started")
    completed = async_capture_events(hass, "roomba_plus_map_retrain_completed")
    refresh = replay.entry.runtime_data.cloud_coordinator.async_refresh
    [pmap] = [p for p in cloud.pmaps[I3PLUS_BLID] if p["pmap_id"] == I3PLUS_MAP]
    try:
        # Two rooms merged in the app, before the first refresh after setup.
        pmap["user_pmapv_id"] = "260106T080000"
        await refresh()
        await refresh()
        await hass.async_block_till_done()
        assert [e.data["pmap_id"] for e in started] == [I3PLUS_MAP]
        assert [e.data["pmap_id"] for e in completed] == [I3PLUS_MAP]

        # A mission: the robot's own version moves on, and the cloud makes
        # it the active one.
        pmap["robot_pmapv_id"] = pmap["active_pmapv_id"] = "260106T090000"
        pmap["active_pmapv_details"]["active_pmapv"].update(
            {"pmapv_id": "260106T090000", "creator": "robot"})
        await refresh()
        await hass.async_block_till_done()
        assert (len(started), len(completed)) == (1, 1)
    finally:
        await replay.unload()
