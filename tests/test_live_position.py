"""Live position for Classic robots that publish none (4.3).

The stream asks the robot where it is while it moves and the shadow
carries no `pose`, hands each answer to its listeners, and gives up for
the rest of a mission when asking is pointless.
"""

from __future__ import annotations

import asyncio
import math
import logging
from typing import Any

import pytest
from unittest.mock import MagicMock
from roombapy import RobotPosition, RrtpUnsupportedError

from custom_components.roomba_plus import live_position as lp
from custom_components.roomba_plus.live_position import LivePositionStream


class _Robot:
    """Enough of RoombaClient: a shadow, callbacks and a position stream."""

    def __init__(self) -> None:
        self.master_state: dict[str, Any] = {"state": {"reported": {}}}
        self.callbacks: list[Any] = []
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.streams_opened = 0
        self.streams_closed = 0
        #: roombapy 2.0.2's per-connection verdict: set when a stream
        #: ends in RrtpUnsupportedError, after which every stream is
        #: refused without asking until a reconnect clears it.
        self._position_unsupported = False
        self.refused = 0

    def register_on_message_callback(self, cb: Any) -> Any:
        self.callbacks.append(cb)
        return lambda: self.callbacks.remove(cb)

    async def watch_position(self) -> Any:
        if getattr(self, "_position_unsupported", False):
            self.refused += 1
            raise RrtpUnsupportedError("did not answer earlier in this connection")
        self.streams_opened += 1
        try:
            while True:
                item = await self.queue.get()
                if isinstance(item, RrtpUnsupportedError):
                    self._position_unsupported = True
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.streams_closed += 1

    def report(self, *, phase: str, cycle: str = "clean", pose: Any = None) -> None:
        reported: dict[str, Any] = {
            "cleanMissionStatus": {"phase": phase, "cycle": cycle}
        }
        if pose is not None:
            reported["pose"] = pose
        self.master_state = {"state": {"reported": reported}}
        for cb in list(self.callbacks):
            cb({"state": {"reported": reported}})


def _pos(x: float = 1.0, y: float = 2.0, source: str = "request") -> RobotPosition:
    return RobotPosition(
        x=x, y=y, theta=0.5, timestamp=1, source=source,  # type: ignore[arg-type]
        pmap_id="p" if source == "request" else None,
    )


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _stream(hass: Any, robot: _Robot, enabled: list[bool] | None = None) -> LivePositionStream:
    flag = enabled if enabled is not None else [True]
    stream = LivePositionStream(hass, robot, enabled=lambda: flag[0])
    stream.start()
    return stream


class TestWhenItAsks:
    @pytest.mark.asyncio
    async def test_no_stream_without_a_mission(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="charge", cycle="none")
        await _settle()
        assert robot.streams_opened == 0
        assert stream.status == lp.STATUS_IDLE
        stream.stop()

    @pytest.mark.asyncio
    async def test_positions_reach_listeners_while_cleaning(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)

        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos(1.0, 2.0))
        await _settle()

        assert robot.streams_opened == 1
        assert [p.x for p in seen] == [1.0]
        assert stream.latest is not None and stream.latest.y == 2.0
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_never_for_a_robot_that_publishes_its_pose(self, hass: Any) -> None:
        """A 900-series: its own pose is free and already drawn."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run", pose={"point": {"x": 1, "y": 2}, "theta": 0})
        await _settle()
        assert robot.streams_opened == 0
        assert stream.status == lp.STATUS_POSE_IN_SHADOW
        stream.stop()

    @pytest.mark.asyncio
    async def test_stops_when_the_robot_docks(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.report(phase="charge", cycle="none")
        await _settle()
        assert robot.streams_closed == 1
        assert stream.status == lp.STATUS_IDLE
        stream.stop()

    @pytest.mark.asyncio
    async def test_the_option_is_read_on_every_message(self, hass: Any) -> None:
        """Switching it on takes effect without a reload, as the other map
        options do."""
        robot = _Robot()
        flag = [False]
        stream = _stream(hass, robot, flag)
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 0
        assert stream.status == lp.STATUS_OFF

        flag[0] = True
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 1

        flag[0] = False
        robot.report(phase="run")
        await _settle()
        assert robot.streams_closed == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_stop_unsubscribes_and_closes_the_stream(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        stream.stop()
        await _settle()
        assert robot.callbacks == []
        assert robot.streams_closed == 1


class TestWhenItGivesUp:
    @pytest.mark.asyncio
    async def test_unsupported_is_not_asked_again_this_mission(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(RrtpUnsupportedError("silent"))
        await _settle()
        assert stream.status == lp.STATUS_UNSUPPORTED

        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 1

        # The next mission asks again: the robot may have been updated.
        robot.report(phase="charge", cycle="none")
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 2
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_no_fix_within_the_deadline(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Braava jet m6 answers without a fix for a whole run; the
        library's silence detection never fires for that."""
        monkeypatch.setattr(lp, "NO_FIX_GIVE_UP_S", 0.01)
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await asyncio.sleep(0.05)
        await _settle()
        assert stream.status == lp.STATUS_NO_FIX
        assert robot.streams_closed == 1
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_the_deadline_is_for_the_first_position_only(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(lp, "NO_FIX_GIVE_UP_S", 0.01)
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await asyncio.sleep(0.05)
        await _settle()
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_a_shadow_position_ends_it_and_is_not_handed_on(
        self, hass: Any
    ) -> None:
        """roombapy converts shadow poses as millimetres; this integration
        measured centimetres. The map reads the shadow itself."""
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos(source="shadow"))
        await _settle()
        assert seen == []
        assert stream.latest is None
        assert stream.status == lp.STATUS_POSE_IN_SHADOW
        stream.stop()

    @pytest.mark.asyncio
    async def test_an_error_restarts_on_the_next_message_then_gives_up(
        self, hass: Any
    ) -> None:
        """A dropped connection ends the stream; the robot's next message
        starts it again -- a bounded number of times."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        for _ in range(lp.MAX_RESTARTS_PER_MISSION):
            robot.queue.put_nowait(ConnectionError("gone"))
            await _settle()
            robot.report(phase="run")
            await _settle()
        assert robot.streams_opened == lp.MAX_RESTARTS_PER_MISSION
        assert stream.status == lp.STATUS_ERROR
        assert stream.last_error == "ConnectionError"
        stream.stop()

    @pytest.mark.asyncio
    async def test_a_failing_listener_does_not_end_the_stream(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []

        def _broken(_p: RobotPosition) -> None:
            raise RuntimeError("consumer bug")

        stream.add_listener(_broken)
        stream.add_listener(seen.append)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        robot.queue.put_nowait(_pos(3.0))
        await _settle()
        assert [p.x for p in seen] == [1.0, 3.0]
        stream.stop()
        await _settle()


class TestARobotThatHasAnsweredStalls:
    """4.3.4, @pk-1966: an i7+ answered for eight minutes, then left three
    requests unanswered for a minute and answered them all at once. The
    library's "does not implement rrtp" is a stall for a robot that has
    answered before."""

    @pytest.fixture(autouse=True)
    def _short_pauses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(lp, "STALL_RETRY_DELAYS_S", (0.02, 0.04))

    async def _stall(self, robot: _Robot) -> None:
        robot.queue.put_nowait(RrtpUnsupportedError("silent"))
        await _settle()

    @pytest.mark.asyncio
    async def test_it_asks_again_after_a_pause(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos(1.0))
        await _settle()
        await self._stall(robot)

        assert stream.status == lp.STATUS_STALLED
        assert stream.diagnostics()["given_up_this_mission"] is False
        # Not during the pause, however often the robot reports.
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 1

        await asyncio.sleep(0.05)
        await _settle()
        assert robot.streams_opened == 2
        assert robot.refused == 0
        robot.queue.put_nowait(_pos(5.0))
        await _settle()
        assert [p.x for p in seen] == [1.0, 5.0]
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_no_fix_from_a_robot_that_has_answered_is_asked_again(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """4.5.2, @nareso's j7+: after a zone clean it gave no position in
        the first two minutes, and the path stayed empty for the whole
        mission. A robot that has given positions before is asked again."""
        # Longer than the pauses (0.02 s), so the pause can be seen.
        monkeypatch.setattr(lp, "NO_FIX_GIVE_UP_S", 0.2)
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)
        # An earlier mission it answered in.
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos(1.0))
        await _settle()
        robot.report(phase="charge", cycle="none")
        await _settle()

        robot.report(phase="run")
        await asyncio.sleep(0.21)
        await _settle()
        assert stream.status == lp.STATUS_STALLED
        assert stream.diagnostics()["given_up_this_mission"] is False

        await asyncio.sleep(0.03)
        await _settle()
        assert robot.streams_opened == 3
        robot.queue.put_nowait(_pos(7.0))
        await _settle()
        assert [p.x for p in seen] == [1.0, 7.0]
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_a_robot_that_never_answered_is_still_given_up_on(
        self, hass: Any
    ) -> None:
        """An i3 on daredevil: 2,875 requests, no reply."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        await self._stall(robot)
        await asyncio.sleep(0.05)
        robot.report(phase="run")
        await _settle()
        assert stream.status == lp.STATUS_UNSUPPORTED
        assert robot.streams_opened == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_the_pauses_grow_and_the_stalls_are_bounded(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(lp, "MAX_STALLS_PER_MISSION", 2)
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()

        await self._stall(robot)
        await asyncio.sleep(0.03)
        await _settle()
        assert robot.streams_opened == 2
        await self._stall(robot)
        # The second pause is the longer one.
        await asyncio.sleep(0.03)
        await _settle()
        assert robot.streams_opened == 2
        await asyncio.sleep(0.03)
        await _settle()
        assert robot.streams_opened == 3

        with caplog.at_level(logging.WARNING, logger=lp.__name__):
            await self._stall(robot)
        assert stream.status == lp.STATUS_STALLED
        assert stream.diagnostics()["given_up_this_mission"] is True
        # #258: the stalls counted, not the limit, and the last one's cause.
        gave_up = [r.getMessage() for r in caplog.records if "gave up after" in r.getMessage()]
        assert len(gave_up) == 1
        assert "gave up after 3 stalls this mission (last: the robot " in gave_up[0]
        await asyncio.sleep(0.1)
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 3
        stream.stop()

    @pytest.mark.asyncio
    async def test_the_end_of_the_mission_cancels_the_pause(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        await self._stall(robot)
        robot.report(phase="charge", cycle="none")
        await _settle()
        assert stream.status == lp.STATUS_IDLE
        assert stream.diagnostics()["stalls_this_mission"] == 0
        await asyncio.sleep(0.05)
        await _settle()
        assert robot.streams_opened == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_a_pause_ending_at_a_recharge_leaves_it_idle(
        self, hass: Any
    ) -> None:
        """Back in the dock mid-mission when the pause ends: nothing is
        asked, and nothing is stalled either."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        await self._stall(robot)
        robot.report(phase="charge", cycle="clean")
        await asyncio.sleep(0.05)
        await _settle()
        assert stream.status == lp.STATUS_IDLE
        assert robot.streams_opened == 1
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 2
        stream.stop()
        await _settle()

    async def _give_up_after_stalls(
        self, robot: _Robot, stream: LivePositionStream
    ) -> None:
        """Answer once, then stall past a limit of one."""
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        await self._stall(robot)
        await asyncio.sleep(0.03)
        await _settle()
        await self._stall(robot)
        assert stream.diagnostics()["given_up_this_mission"] is True
        assert robot.streams_opened == 2

    @pytest.mark.asyncio
    async def test_a_recharge_gives_the_next_leg_a_new_budget(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#283, @cwar36: a j9+ ran out of stalls after recharging, and
        nothing was asked for the rest of a whole-home run. A long stop
        within the mission ends a leg; the next one is asked again."""
        monkeypatch.setattr(lp, "MAX_STALLS_PER_MISSION", 1)
        monkeypatch.setattr(lp, "NEW_LEG_AFTER_S", 0.05)
        robot = _Robot()
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)
        await self._give_up_after_stalls(robot, stream)

        robot.report(phase="charge", cycle="clean")
        await asyncio.sleep(0.06)
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 3
        assert stream.diagnostics()["given_up_this_mission"] is False
        assert stream.diagnostics()["stalls_this_mission"] == 0
        robot.queue.put_nowait(_pos(9.0))
        await _settle()
        assert seen[-1].x == 9.0
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_a_brief_stop_is_no_new_leg(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The `charge` bursts between rooms do not reset the budget."""
        monkeypatch.setattr(lp, "MAX_STALLS_PER_MISSION", 1)
        robot = _Robot()
        stream = _stream(hass, robot)
        await self._give_up_after_stalls(robot, stream)

        robot.report(phase="charge", cycle="clean")
        await _settle()
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 2
        assert stream.diagnostics()["given_up_this_mission"] is True
        stream.stop()

    @pytest.mark.asyncio
    async def test_a_robot_that_never_answered_keeps_its_verdict_after_a_recharge(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(lp, "NEW_LEG_AFTER_S", 0.0)
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        await self._stall(robot)
        assert stream.status == lp.STATUS_UNSUPPORTED
        robot.report(phase="charge", cycle="clean")
        await _settle()
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 1
        assert stream.diagnostics()["given_up_this_mission"] is True
        stream.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_the_pause(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        await self._stall(robot)
        stream.stop()
        await asyncio.sleep(0.05)
        await _settle()
        assert robot.streams_opened == 1
        assert stream.diagnostics()["waiting_to_ask_again"] is False

    @pytest.mark.asyncio
    async def test_switching_it_off_cancels_the_pause(self, hass: Any) -> None:
        robot = _Robot()
        flag = [True]
        stream = _stream(hass, robot, flag)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        await self._stall(robot)
        flag[0] = False
        robot.report(phase="run")
        await _settle()
        assert stream.diagnostics()["waiting_to_ask_again"] is False
        assert stream.status == lp.STATUS_OFF
        stream.stop()


class TestTheLibrarysVerdictDoesNotOutliveTheMission:
    """roombapy keeps "does not answer" until the connection drops and
    refuses every stream without asking. The next mission meant to ask
    again, and got the refusal."""

    @pytest.mark.asyncio
    async def test_the_next_mission_asks_the_robot(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(RrtpUnsupportedError("silent"))
        await _settle()
        assert robot._position_unsupported is True

        robot.report(phase="charge", cycle="none")
        robot.report(phase="run")
        await _settle()
        assert robot.refused == 0
        assert robot.streams_opened == 2
        robot.queue.put_nowait(_pos())
        await _settle()
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_a_client_without_the_attribute_is_left_alone(
        self, hass: Any
    ) -> None:
        robot = _Robot()
        del robot._position_unsupported
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        assert not hasattr(robot, "_position_unsupported")
        assert robot.streams_opened == 1
        assert stream.last_error is None
        stream.stop()
        await _settle()


class TestDiagnostics:
    @pytest.mark.asyncio
    async def test_counts_and_status_without_coordinates(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos(12.345, 67.891))
        await _settle()

        diag = stream.diagnostics()
        assert diag["positions_received"] == 1
        assert diag["status"] == lp.STATUS_STREAMING
        assert diag["has_map_id"] is True
        assert "12.345" not in repr(diag) and "67.891" not in repr(diag)
        stream.stop()
        await _settle()


class TestReviewFindings:
    """Found in the independent review of the first version."""

    @pytest.mark.asyncio
    async def test_cancelled_and_wanted_back_in_one_turn_restarts(self, hass: Any) -> None:
        """lewis sends brief `charge` bursts between rooms. Two messages in
        one loop turn cancelled the stream and found the dying task still
        "running", so nothing restarted it."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.report(phase="charge", cycle="none")
        robot.report(phase="run")
        await _settle()
        assert robot.streams_opened == 2
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_a_stream_that_cannot_open_is_counted(self, hass: Any) -> None:
        robot = _Robot()

        def _broken() -> Any:
            raise AttributeError("no watch_position on this client")

        robot.watch_position = _broken  # type: ignore[method-assign]
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        assert stream.last_error == "AttributeError"
        assert stream.status == lp.STATUS_IDLE
        stream.stop()

    @pytest.mark.asyncio
    async def test_drops_after_good_positions_do_not_use_up_the_budget(
        self, hass: Any
    ) -> None:
        """Flaky Wi-Fi on a long mission: each drop follows a working
        stream, so the live path must not be lost for the rest of it."""
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        for _ in range(lp.MAX_RESTARTS_PER_MISSION + 2):
            robot.queue.put_nowait(_pos())
            robot.queue.put_nowait(ConnectionError("blip"))
            await _settle()
            robot.report(phase="run")
            await _settle()
        assert stream.status == lp.STATUS_STREAMING
        stream.stop()
        await _settle()

    @pytest.mark.asyncio
    async def test_switched_off_forgets_the_last_position(self, hass: Any) -> None:
        robot = _Robot()
        flag = [True]
        stream = _stream(hass, robot, flag)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(_pos())
        await _settle()
        assert stream.latest is not None
        flag[0] = False
        robot.report(phase="run")
        await _settle()
        assert stream.latest is None
        stream.stop()


class TestEachAnswerSaysItsFrame:
    """#271: @Jamd-PT's j9+ answered positions near the frame's origin
    for about 35 s after refilling its tank, then jumped back to within a
    metre of its dock. Whether its answers say which frame they are in
    (map id, map version, robot time) is what this shows."""

    @staticmethod
    def _answer(x: float, y: float, ts: int, pmap: str | None, version: str | None) -> RobotPosition:
        return RobotPosition(
            x=x, y=y, theta=0.0, timestamp=ts, source="request",
            pmap_id=pmap, pmapv_id=version,
        )

    @pytest.mark.asyncio
    async def test_answers_without_a_map_and_changes_are_counted(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        for answer in (
            self._answer(-3.93, 5.23, 100, "p", "v1"),
            self._answer(-0.34, -0.01, 103, None, None),
            self._answer(-0.56, -0.02, 136, None, None),
            self._answer(-3.85, 4.36, 138, "p", "v1"),
            self._answer(-3.84, 4.35, 140, "p", "v2"),
        ):
            robot.queue.put_nowait(answer)
        await _settle()

        diag = stream.diagnostics()
        assert diag["positions_without_map_id"] == 2
        assert diag["map_id_changes"] == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_a_line_per_answer_without_coordinates(self, hass: Any, caplog: Any) -> None:
        import logging

        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        with caplog.at_level(logging.DEBUG, logger="custom_components.roomba_plus.live_position"):
            robot.queue.put_nowait(self._answer(-3.93, 5.23, 100, "p", "v1"))
            robot.queue.put_nowait(self._answer(-0.34, -0.01, 103, None, None))
            robot.queue.put_nowait(self._answer(-3.85, 4.36, 138, "p", "v1"))
            await _settle()

        lines = [r.getMessage() for r in caplog.records if "answer at robot time" in r.getMessage()]
        assert lines == [
            "Roomba+ live position: answer at robot time 100, map first, "
            "map version first, heading 0.00 rad, first of this stream",
            "Roomba+ live position: answer at robot time 103, map none, "
            "map version none, heading 0.00 rad, 6.35 m in 3 s robot time",
            "Roomba+ live position: answer at robot time 138, map changed, "
            "map version changed, heading 0.00 rad, 5.61 m in 35 s robot time",
        ]
        assert not any("3.93" in line or "4.36" in line for line in lines)
        stream.stop()

    @pytest.mark.asyncio
    async def test_the_counts_start_again_with_the_next_mission(self, hass: Any) -> None:
        robot = _Robot()
        stream = _stream(hass, robot)
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(self._answer(0.0, 0.0, 1, None, None))
        await _settle()
        robot.report(phase="charge", cycle="none")
        await _settle()

        assert stream.diagnostics()["positions_without_map_id"] == 0
        stream.stop()



#: @Jamd-PT's tracker extract of 30/11 (#271), metres: the answers after
#: the tank refill, in order. Two at the dock, then 22 near the origin of
#: a frame of the robot's own, then back on the map 0.9 m from the dock.
JAMD_30_11_AFTER_REFILL = [
    (-3.93, 5.23), (-3.93, 5.23),
    (-0.34, -0.01), (-0.45, -0.01), (-0.45, -0.02), (-0.45, -0.02), (-0.45, -0.02),
    (-0.45, -0.02), (-0.41, -0.02), (-0.26, -0.01), (-0.17, -0.01), (-0.10, -0.01),
    (-0.04, -0.01), (0.02, -0.01), (0.03, -0.01), (0.03, -0.01), (0.03, -0.01),
    (-0.05, -0.01), (-0.20, -0.01), (-0.37, -0.01), (-0.52, -0.01), (-0.56, -0.02),
    (-0.56, -0.02), (-0.56, -0.02),
    (-3.85, 4.36), (-3.85, 4.36), (-3.84, 4.35), (-3.41, 4.37), (-3.00, 4.59),
    (-2.60, 4.85), (-2.17, 4.91),
]
NEAR_ORIGIN = 22


class TestAnswersFromTheRobotsOwnFrame:
    """#271 (@Jamd-PT, Combo j9+ on topaz): after the tank refill the
    robot answered within a metre of the origin, in a frame of its own,
    keeping its map id, then jumped back onto its map next to the dock.
    Those answers drew a small false route in his kitchen."""

    @staticmethod
    def _answer(x: float, y: float) -> RobotPosition:
        return RobotPosition(x=x, y=y, theta=0.0, timestamp=1, source="request",
                             pmap_id="p", pmapv_id="v")

    @staticmethod
    def _clock(monkeypatch: Any) -> list[float]:
        now = [1000.0]
        monkeypatch.setattr(lp.time, "monotonic", lambda: now[0])
        return now

    async def _start(self, hass: Any, robot: _Robot) -> tuple[LivePositionStream, list[RobotPosition]]:
        stream = _stream(hass, robot)
        seen: list[RobotPosition] = []
        stream.add_listener(seen.append)
        robot.report(phase="run")
        await _settle()
        return stream, seen

    async def _refill(self, robot: _Robot) -> None:
        robot.report(phase="refill")
        await _settle()
        robot.report(phase="run")
        await _settle()

    async def _feed(self, robot: _Robot, points: list[tuple[float, float]]) -> None:
        for x, y in points:
            robot.queue.put_nowait(self._answer(x, y))
        await _settle()

    @pytest.mark.asyncio
    async def test_the_30_11_run_loses_only_the_answers_near_the_origin(self, hass: Any, monkeypatch: Any) -> None:
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        await self._feed(robot, [(-3.93, 5.23)])          # at the dock, before the refill
        await self._refill(robot)

        await self._feed(robot, JAMD_30_11_AFTER_REFILL)

        kept = [(p.x, p.y) for p in seen]
        assert kept == [(-3.93, 5.23), (-3.93, 5.23), (-3.93, 5.23), *JAMD_30_11_AFTER_REFILL[24:]]
        assert all(math.hypot(x, y) > 3 for x, y in kept)
        assert stream.diagnostics()["positions_dropped_off_map"] == NEAR_ORIGIN
        stream.stop()

    @pytest.mark.asyncio
    async def test_no_delay_for_the_answers_on_the_map(self, hass: Any, monkeypatch: Any) -> None:
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        await self._feed(robot, [(-3.93, 5.23)])
        await self._refill(robot)

        await self._feed(robot, [(-3.85, 4.36), (-3.41, 4.37)])

        assert [(p.x, p.y) for p in seen][-2:] == [(-3.85, 4.36), (-3.41, 4.37)]
        assert stream.diagnostics()["holding_off_map"] is False
        stream.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("known_before", [True, False])
    async def test_the_03_12_run_starts_in_the_robots_frame(
        self, hass: Any, monkeypatch: Any, known_before: bool
    ) -> None:
        """03/12: the refill came 2 s into the mission, so the restarted
        stream's first answer was already near the origin. The last
        answer known may be the previous mission's end at the dock, or
        none at all after a restart of Home Assistant."""
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        if known_before:
            await self._feed(robot, [(-3.93, 5.23)])
        await self._refill(robot)
        seen.clear()

        false_route = [(0.05 * i, 0.03 * i) for i in range(20)]   # ~1.1 m, small steps
        await self._feed(robot, [*false_route, (-3.90, 4.80), (-3.60, 4.60)])

        assert [(p.x, p.y) for p in seen] == [(-3.90, 4.80), (-3.60, 4.60)]
        stream.stop()

    @pytest.mark.asyncio
    async def test_a_robot_that_drives_to_the_origin_is_not_held(self, hass: Any, monkeypatch: Any) -> None:
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)

        route = [(3.0 - 0.5 * i, 0.0) for i in range(8)]   # 3 m out to 0.5 m beyond the origin
        await self._feed(robot, route)

        assert [(p.x, p.y) for p in seen] == route
        stream.stop()

    @pytest.mark.asyncio
    async def test_held_answers_without_a_jump_back_are_real_after_all(self, hass: Any, monkeypatch: Any) -> None:
        now = self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        await self._feed(robot, [(-3.93, 5.23)])
        await self._refill(robot)

        await self._feed(robot, [(0.1, 0.0), (0.3, 0.0)])
        assert len(seen) == 1
        now[0] += lp.OFF_MAP_HOLD_S
        await self._feed(robot, [(0.5, 0.0)])

        assert [(p.x, p.y) for p in seen][1:] == [(0.1, 0.0), (0.3, 0.0), (0.5, 0.0)]
        stream.stop()

    @pytest.mark.asyncio
    async def test_answers_held_when_the_stream_ends_are_dropped(self, hass: Any, monkeypatch: Any) -> None:
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        await self._feed(robot, [(-3.93, 5.23)])
        await self._refill(robot)
        await self._feed(robot, [(0.1, 0.0)])

        robot.report(phase="charge", cycle="none")
        await _settle()

        assert [(p.x, p.y) for p in seen] == [(-3.93, 5.23)]
        assert stream.diagnostics()["positions_dropped_off_map"] == 1
        stream.stop()

    @pytest.mark.asyncio
    async def test_unloading_hands_nothing_on(self, hass: Any, monkeypatch: Any) -> None:
        self._clock(monkeypatch)
        robot = _Robot()
        stream, seen = await self._start(hass, robot)
        await self._feed(robot, [(-3.93, 5.23)])
        await self._refill(robot)
        await self._feed(robot, [(0.1, 0.0)])

        stream.stop()
        await _settle()

        assert [(p.x, p.y) for p in seen] == [(-3.93, 5.23)]


class TestTheDrawnPathAfterTheRefill:
    """#271, the chain to the drawing: the stream feeds a real renderer
    as the cleaning map does (turn 0, no mirror). No point of the 30/11
    run may be drawn near the origin, and the path goes on from the dock
    without a break."""

    @pytest.mark.asyncio
    async def test_no_point_near_the_origin_is_drawn(self, hass: Any, monkeypatch: Any) -> None:
        from custom_components.roomba_plus.map_renderer import MapRenderer, RendererConfig

        monkeypatch.setattr(lp.time, "monotonic", lambda: 1000.0)
        renderer = MapRenderer(RendererConfig())
        robot = _Robot()
        stream = _stream(hass, robot)
        stream.add_listener(
            lambda p: renderer.add_pose(p.x * 1000.0, p.y * 1000.0, math.degrees(p.theta))
        )
        robot.report(phase="run")
        await _settle()
        robot.queue.put_nowait(TestAnswersFromTheRobotsOwnFrame._answer(-3.93, 5.23))
        await _settle()
        robot.report(phase="refill")
        await _settle()
        robot.report(phase="run")
        await _settle()
        for x, y in JAMD_30_11_AFTER_REFILL:
            robot.queue.put_nowait(TestAnswersFromTheRobotsOwnFrame._answer(x, y))
        await _settle()

        drawn = renderer._points_mm
        assert drawn and all(math.hypot(x, y) > 3000 for x, y in drawn)
        assert renderer._breaks == set()
        stream.stop()


def test_the_stream_and_the_cleaning_map_share_one_jump_length() -> None:
    """#271: the stream's jump into and out of a robot's own frame and the
    map's line break are the same statement -- no real step is this long
    -- and read the same constant."""
    from custom_components.roomba_plus.const import MAX_PLAUSIBLE_STEP_MM
    from custom_components.roomba_plus.map_renderer import MapRenderer

    assert lp.JUMP_M * 1000.0 == MAX_PLAUSIBLE_STEP_MM
    assert MapRenderer._MAX_STEP_CEILING_MM == MAX_PLAUSIBLE_STEP_MM


class TestARequestedPositionInMillimetres:
    """Card #38: one conversion for the cleaning map and the tracker."""

    def _pos(self, x: float, y: float):
        from roombapy import RobotPosition

        return RobotPosition(x=x, y=y, theta=0.0, timestamp=1, source="request")

    def test_metres_to_millimetres_without_swapping(self) -> None:
        from custom_components.roomba_plus.live_position import requested_position_mm

        assert requested_position_mm(self._pos(1.2, 0.45), None) == (1200.0, 450.0)
        assert requested_position_mm(self._pos(1.2, 0.45), 0.0) == (1200.0, 450.0)

    def test_turned_counter_clockwise(self) -> None:
        from custom_components.roomba_plus.live_position import requested_position_mm

        x, y = requested_position_mm(self._pos(1.0, 0.5), math.pi / 2)
        assert (x, y) == (pytest.approx(-500.0), pytest.approx(1000.0))

    def test_the_stream_starts_without_a_turn(self, hass) -> None:
        from custom_components.roomba_plus.live_position import LivePositionStream

        assert LivePositionStream(hass, MagicMock(), enabled=lambda: True).turn_rad is None
