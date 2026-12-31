"""Asks a Classic robot that sends no position where it is, while it drives in a
mission, and hands each answer to the cleaning map and the tracker. Keeps nothing.

Why: docs/development/positions.md#asking-for-a-position
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import math
import time
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .mission_status import MissionStatus
from .const import MAX_PLAUSIBLE_STEP_MM
from .const import MOVING_PHASES
from .const import reports_local_pose

# Without roombapy the import must not fail here: a repair names the conflict.
try:
    from roombapy import RrtpUnsupportedError
except ImportError:  # pragma: no cover - environment

    class RrtpUnsupportedError(Exception):  # type: ignore[no-redef]
        """Never raised: without roombapy there is no stream."""

if TYPE_CHECKING:
    from roombapy import RobotPosition

_LOGGER = logging.getLogger(__name__)


#: How long a robot may answer without a position before it is not asked any
#: more: enough for one that leaves its dock to find its place.
NO_FIX_GIVE_UP_S: Final = 120.0

#: How often a stream may fail in one mission. A lost connection ends it once or
#: twice; more is a loop.
MAX_RESTARTS_PER_MISSION: Final = 5

#: Pauses before asking a robot again that has gone silent; the last one repeats.
#: Answers to requests sent meanwhile would arrive late and all at once.
STALL_RETRY_DELAYS_S: Final[tuple[float, ...]] = (30.0, 60.0, 120.0)

#: How often a robot may go silent in one leg of a mission before asking stops.
MAX_STALLS_PER_MISSION: Final = 10

#: A stop this long, such as a recharge, starts the count of stalls and failures
#: anew. The `charge` phases between rooms last seconds.
NEW_LEG_AFTER_S: Final = 300.0

#: An answer within ORIGIN_M of the origin, reached by a jump of JUMP_M or more, is
#: held until the next jump, or for OFF_MAP_HOLD_S.
#: Why: docs/development/positions.md#after-a-stop-a-robot-can-be-lost-for-half-a-minute
ORIGIN_M: Final = 1.0
JUMP_M: Final = MAX_PLAUSIBLE_STEP_MM / 1000.0
OFF_MAP_HOLD_S: Final = 120.0

#: `status` values, for diagnostics.
STATUS_OFF: Final = "off"
STATUS_IDLE: Final = "idle"
STATUS_STREAMING: Final = "streaming"
STATUS_POSE_IN_SHADOW: Final = "pose_in_shadow"
STATUS_UNSUPPORTED: Final = "unsupported"
#: Has answered before, silent now; asked again after a pause.
STATUS_STALLED: Final = "stalled"
STATUS_NO_FIX: Final = "no_fix"
STATUS_ERROR: Final = "error"


def requested_position_mm(position: Any, turn_rad: float | None) -> tuple[float, float]:
    """A requested position in the iRobot map's coordinates, in mm. The robot answers in
    metres on the map as the app turned it: `turn_rad` takes that back.

    Why: docs/development/positions.md#nothing-of-it-is-stored
    """
    x, y = float(position.x) * 1000.0, float(position.y) * 1000.0
    if turn_rad:
        cos_t, sin_t = math.cos(turn_rad), math.sin(turn_rad)
        x, y = x * cos_t - y * sin_t, x * sin_t + y * cos_t
    return x, y


class LivePositionStream:
    """One per entry. Each message of the robot decides whether a stream should run.
    `enabled` is asked each time, so the option works without a reload.
    """

    def __init__(
        self, hass: HomeAssistant, roomba: Any, *, enabled: Callable[[], bool]
    ) -> None:
        self._hass = hass
        self._roomba = roomba
        self._enabled = enabled
        self._task: asyncio.Task[None] | None = None
        self._unsub_message: Callable[[], None] | None = None
        self._listeners: list[Callable[[RobotPosition], None]] = []
        #: Not asked any more in this mission.
        self._given_up = False
        self._restarts = 0
        #: Whether the robot has ever answered: then silence is only a stall.
        self._has_answered = False
        #: Stalls in this mission, and the timer to ask again.
        self._stalls = 0
        self._retry_cancel: Callable[[], None] | None = None
        self.status: str = STATUS_IDLE
        #: The last answer. Kept after the mission: the tracker shows where the robot
        #: stopped.
        self.latest: RobotPosition | None = None
        #: The turn the cleaning map gave this mission's answers, for the tracker. None
        #: until it has turned one.
        self.turn_rad: float | None = None
        self.positions_received = 0
        self.streams_started = 0
        #: Exception class name only: a message may carry the address.
        self.last_error: str | None = None
        #: The answer before, for the log; none at the start of a stream.
        self._previous: RobotPosition | None = None
        #: This mission's answers without a map id, and changes of the map or its version
        #: between two answers.
        self.positions_without_map_id = 0
        self.map_id_changes = 0
        #: Whether a stream ran in this mission, whether the robot stood still since,
        #: and whether this stream is the first after that.
        self._streamed_this_mission = False
        self._stood_still = False
        self._after_stop = False
        #: When the robot stopped in this mission (monotonic).
        self._stopped_since: float | None = None
        #: Answers held back, and since when (monotonic).
        self._held: list[RobotPosition] = []
        self._holding_since: float | None = None
        #: Answers dropped in this mission.
        self.positions_dropped_off_map = 0


    def start(self) -> None:
        """Subscribe to the robot's messages and evaluate the state now."""
        unsub = self._roomba.register_on_message_callback(self._on_message)
        self._unsub_message = unsub if callable(unsub) else None
        self._evaluate()

    @callback
    def stop(self) -> None:
        """Unsubscribe and cancel the stream; may be called again. The stream closes its
        watcher itself, which ends the requests.
        """
        if self._unsub_message is not None:
            self._unsub_message()
            self._unsub_message = None
        # Answers still held must not reach a map that is being removed.
        self._held = []
        self._holding_since = None
        self._cancel_retry()
        self._cancel_soon()

    @callback
    def add_listener(
        self, listener: Callable[[RobotPosition], None]
    ) -> Callable[[], None]:
        """Call `listener` with each position. Returns the remover."""
        self._listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove


    @callback
    def _on_message(self, _json_data: dict[str, Any]) -> None:
        self._evaluate()

    def _state(self) -> dict[str, Any]:
        state = getattr(self._roomba, "master_state", None) or {}
        reported = (state.get("state") or {}).get("reported")
        return reported if isinstance(reported, dict) else {}

    @callback
    def _evaluate(self) -> None:
        """Start or stop the stream to match what the robot reports."""
        if not self._enabled():
            self.status = STATUS_OFF
            # Switched off means no position, not the last one for ever.
            self.latest = None
            self._cancel_retry()
            self._cancel_soon()
            return
        state = self._state()
        mission = MissionStatus.of(state)
        cycle, phase = mission.cycle or "none", mission.phase

        if cycle == "none" and phase not in MOVING_PHASES:
            # The next mission starts afresh: the robot may have been updated, and asking
            # costs three requests.
            self._given_up = False
            self._restarts = 0
            self._stalls = 0
            self.positions_without_map_id = 0
            self.map_id_changes = 0
            self.positions_dropped_off_map = 0
            self._streamed_this_mission = False
            self._stood_still = False
            self._stopped_since = None
            self._cancel_retry()
            if self.status == STATUS_STALLED:
                self.status = STATUS_IDLE

        if reports_local_pose(state):
            # The robot sends its position itself.
            self.status = STATUS_POSE_IN_SHADOW
            self._cancel_soon()
            return

        if (
            cycle != "none"
            and phase not in MOVING_PHASES
            and self._streamed_this_mission
        ):
            # After a stop the next answers may be off the map.
            self._stood_still = True
            if self._stopped_since is None:
                self._stopped_since = time.monotonic()
        elif phase in MOVING_PHASES and self._stopped_since is not None:
            self._new_leg_after(time.monotonic() - self._stopped_since)

        wanted = (
            phase in MOVING_PHASES
            and not self._given_up
            and self._retry_cancel is None
        )
        # A task being cancelled does not run any more. Two messages at once, a short
        # `charge` and back, would else leave no stream until the next message.
        running = (
            self._task is not None
            and not self._task.done()
            and not self._task.cancelling()
        )
        if wanted and not running:
            self._task = self._hass.async_create_background_task(
                self._async_run(), name="roomba_plus_live_position"
            )
        elif not wanted and running:
            self._cancel_soon()
        if not wanted and self.status in (STATUS_STREAMING, STATUS_OFF) and (
            self._retry_cancel is None
        ):
            self.status = STATUS_IDLE


    async def _async_run(self) -> None:
        """Run one stream until it ends, is cancelled, or gives up."""
        self.streams_started += 1
        self.status = STATUS_STREAMING
        received_this_stream = 0
        stream: Any = None
        # Inside the try: a stream that cannot be opened counts as a failed one.
        self._streamed_this_mission = True
        self._after_stop, self._stood_still = self._stood_still, False
        self._held, self._holding_since = [], None
        try:
            self._forget_library_verdict()
            stream = self._roomba.watch_position()
            while True:
                # Only for the first position. Later gaps are for roombapy to judge.
                deadline = NO_FIX_GIVE_UP_S if received_this_stream == 0 else None
                try:
                    async with asyncio.timeout(deadline):
                        position = await anext(stream)
                except StopAsyncIteration:
                    # A new connection brings a full message, which starts a stream.
                    self.status = STATUS_IDLE
                    return
                if position.source != "request":
                    # The robot sends its position itself now, and the map reads that. Not handed
                    # on: roombapy takes it for mm, but it is in cm.
                    self.status = STATUS_POSE_IN_SHADOW
                    return
                received_this_stream += 1
                self.positions_received += 1
                self._note_answer(position, first=received_this_stream == 1)
                if self._stalls and received_this_stream == 1:
                    _LOGGER.info(
                        "Roomba+ live position: the robot answers again "
                        "(after %d stall(s) this mission)",
                        self._stalls,
                    )
                self._has_answered = True
                # A stream that worked and then lost its connection does not count: a long
                # mission on weak Wi-Fi would use the count up.
                self._restarts = 0
                for released in self._on_the_map(position):
                    self._hand_on(released)
                self._after_stop = False
        except TimeoutError:
            if self._has_answered:
                # A stall for a robot that has given positions before.
                # Why: docs/development/positions.md#a-robot-that-has-answered-once-is-asked-again
                self._stalled(f"gave no position within {NO_FIX_GIVE_UP_S:.0f} s")
            else:
                self._give_up(STATUS_NO_FIX)
                _LOGGER.info(
                    "Roomba+ live position: no position within %.0f s; not "
                    "asking again until the next mission",
                    NO_FIX_GIVE_UP_S,
                )
        except RrtpUnsupportedError:
            if self._has_answered:
                self._stalled()
            else:
                self._give_up(STATUS_UNSUPPORTED)
                _LOGGER.info(
                    "Roomba+ live position: the robot does not answer position "
                    "requests; not asking again until the next mission"
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a dropped connection lands here
            self.last_error = type(exc).__name__
            self._restarts += 1
            if self._restarts >= MAX_RESTARTS_PER_MISSION:
                self._give_up(STATUS_ERROR)
                _LOGGER.warning(
                    "Roomba+ live position: stream failed %d times (%s); "
                    "not asking again until the next mission",
                    self._restarts, self.last_error,
                )
            else:
                # The robot's next message starts it again.
                self.status = STATUS_IDLE
                _LOGGER.debug(
                    "Roomba+ live position: stream ended (%s)", self.last_error
                )
        finally:
            # Held answers came by a jump to the origin: a short gap costs less than a
            # wrong path.
            if self._holding_since is not None:
                self.positions_dropped_off_map += len(self._held)
                self._held, self._holding_since = [], None
            if stream is not None:
                await stream.aclose()

    def _hand_on(self, position: RobotPosition) -> None:
        """Make `position` the latest and give it to every listener."""
        self.latest = position
        for listener in list(self._listeners):
            try:
                listener(position)
            except Exception:  # noqa: BLE001 - one consumer must not end the stream
                _LOGGER.exception("Roomba+ live position: listener failed")

    def _on_the_map(self, position: RobotPosition) -> list[RobotPosition]:
        """The answers to hand on now, if any. The first answer after a stop has nothing
        before it to measure a jump from, and is held if it is near the origin.

        Why: docs/development/positions.md#after-a-stop-a-robot-can-be-lost-for-half-a-minute
        """
        if self._holding_since is not None:
            jump = math.hypot(position.x - self._held[-1].x, position.y - self._held[-1].y)
            if jump >= JUMP_M:
                _LOGGER.debug(
                    "Roomba+ live position: %d answer(s) near the origin dropped, "
                    "back on the map with a jump of %.2f m",
                    len(self._held), jump,
                )
                self.positions_dropped_off_map += len(self._held)
                self._held, self._holding_since = [], None
                return [position]
            self._held.append(position)
            if time.monotonic() - self._holding_since < OFF_MAP_HOLD_S:
                return []
            _LOGGER.debug(
                "Roomba+ live position: %d answer(s) near the origin handed on, "
                "no jump back within %.0f s",
                len(self._held), OFF_MAP_HOLD_S,
            )
            held, self._held, self._holding_since = self._held, [], None
            return held
        if math.hypot(position.x, position.y) >= ORIGIN_M:
            return [position]
        before = self.latest
        if before is not None:
            jump = math.hypot(position.x - before.x, position.y - before.y)
            if jump < JUMP_M:
                return [position]
        elif not self._after_stop:
            return [position]
        else:
            jump = float("nan")
        _LOGGER.debug(
            "Roomba+ live position: answer near the origin after a jump of "
            "%.2f m; held as off the map",
            jump,
        )
        self._held, self._holding_since = [position], time.monotonic()
        return []

    def _note_answer(self, position: RobotPosition, *, first: bool) -> None:
        """Count for the diagnostics, and log, what an answer says about its map: none, the
        same or another one, and how far it is from the last. No coordinates.
        """
        previous = None if first else self._previous
        self._previous = position
        if not position.pmap_id:
            self.positions_without_map_id += 1
        elif (
            previous is not None
            and previous.pmap_id
            and (position.pmap_id, position.pmapv_id)
            != (previous.pmap_id, previous.pmapv_id)
        ):
            self.map_id_changes += 1
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return

        def compared(now: str | None, before: str | None) -> str:
            if not now:
                return "none"
            if previous is None:
                return "first"
            return "as before" if now == before else "changed"

        moved = (
            "first of this stream"
            if previous is None
            else (
                f"{math.hypot(position.x - previous.x, position.y - previous.y):.2f} m "
                f"in {position.timestamp - previous.timestamp} s robot time"
            )
        )
        _LOGGER.debug(
            "Roomba+ live position: answer at robot time %s, map %s, "
            "map version %s, heading %.2f rad, %s",
            position.timestamp,
            compared(position.pmap_id, previous.pmap_id if previous else None),
            compared(position.pmapv_id, previous.pmapv_id if previous else None),
            position.theta,
            moved,
        )

    def _new_leg_after(self, stopped_s: float) -> None:
        """The robot moves again after `stopped_s`. After a long stop one that has answered
        starts with a new count; one that never did stays given up.
        """
        self._stopped_since = None
        if stopped_s < NEW_LEG_AFTER_S or not self._has_answered:
            return
        if self._given_up or self._stalls or self._restarts:
            _LOGGER.info(
                "Roomba+ live position: the robot moves again after %.0f min "
                "standing still in this mission; asking again (%d stall(s) "
                "before the stop)",
                stopped_s / 60, self._stalls,
            )
        self._given_up = False
        self._stalls = 0
        self._restarts = 0
        self._cancel_retry()

    def _give_up(self, status: str) -> None:
        self._given_up = True
        self.status = status

    def _stalled(self, what: str = "stopped answering position requests") -> None:
        """Silent, or without a position, after answers before: pause, then ask again."""
        self._stalls += 1
        if self._stalls > MAX_STALLS_PER_MISSION:
            self._give_up(STATUS_STALLED)
            # Earlier stalls may have had other causes, so the message names the last one
            # as the last.
            _LOGGER.warning(
                "Roomba+ live position: gave up after %d stalls this mission "
                "(last: the robot %s); not asking again until the next mission",
                self._stalls, what,
            )
            return
        delay = STALL_RETRY_DELAYS_S[
            min(self._stalls, len(STALL_RETRY_DELAYS_S)) - 1
        ]
        self.status = STATUS_STALLED
        _LOGGER.info(
            "Roomba+ live position: the robot %s; asking again in %.0f s",
            what, delay,
        )
        self._cancel_retry()
        self._retry_cancel = async_call_later(self._hass, delay, self._retry)

    @callback
    def _retry(self, _now: Any) -> None:
        self._retry_cancel = None
        # The robot may be at its dock by now, where nothing is stalled.
        if self.status == STATUS_STALLED:
            self.status = STATUS_IDLE
        self._evaluate()

    @callback
    def _cancel_retry(self) -> None:
        if self._retry_cancel is not None:
            self._retry_cancel()
            self._retry_cancel = None

    def _forget_library_verdict(self) -> None:
        """Clear roombapy's "does not answer", which it keeps for the whole connection and
        which would refuse every later stream. A private attribute of the pinned version.
        """
        if getattr(self._roomba, "_position_unsupported", False):
            self._roomba._position_unsupported = False  # noqa: SLF001

    @callback
    def _cancel_soon(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


    def diagnostics(self) -> dict[str, Any]:
        """State of the stream, without coordinates."""
        return {
            "enabled": self._enabled(),
            "status": self.status,
            "streams_started": self.streams_started,
            "positions_received": self.positions_received,
            "given_up_this_mission": self._given_up,
            "has_answered": self._has_answered,
            "stalls_this_mission": self._stalls,
            "waiting_to_ask_again": self._retry_cancel is not None,
            "last_error": self.last_error,
            "has_map_id": bool(self.latest is not None and self.latest.pmap_id),
            "positions_without_map_id": self.positions_without_map_id,
            "map_id_changes": self.map_id_changes,
            "holding_off_map": self._holding_since is not None,
            "positions_dropped_off_map": self.positions_dropped_off_map,
        }
