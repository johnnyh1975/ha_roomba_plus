"""Live position for Classic robots that do not publish one (4.3).

A 900-series puts its position into its own shadow as it drives, and the
cleaning map has drawn from that since v1. Newer Classic robots -- an i7
or S9+ on lewis, an i3 on daredevil -- keep it to themselves: the shadow
never carries `pose`, and the map fell back to the cloud's record of the
last finished mission. lewis answers when asked (rrtp: publish to `req`,
the reply arrives on `data`), which roombapy 2.0 implements as
`RoombaClient.watch_position()`.

daredevil does not, on the one i3 measured (2.6.0, @AlakazipLabs): no
reply to 2,875 requests at 1 Hz over a 51-minute driving spell. An
earlier version of this note counted it among the robots that answer;
nothing on record supports that. It gets the same treatment as a
j-series, which has not been tried: three unanswered requests and this
module stops asking until the next mission.

This module asks, and only while it is worth asking: during a mission,
while the robot is moving, and only when the shadow carries no position
of its own. It hands each position to whoever listens -- the cleaning
map and the device tracker -- and keeps nothing.

WHAT IT DELIBERATELY DOES NOT DO. The positions feed the live picture
only, not the stores that learn from positions (coverage grid, door
markers, trajectories). Those stores were built on the 900-series frame,
and for these robots they are filled from the cloud's coverage record
in the aligner's frame instead. roombapy documents the requested frame
as the shadow's (metres from the dock, x along the docked heading); that
has not been compared against a cloud map on any robot, and a wrong
assumption written into a persistent store does not wash out. Drawing
it costs nothing to get wrong; storing it would.

WHAT IT COSTS. One request per second while the robot moves, over the
local connection the integration already holds. Verified at 2 Hz (100
of 100 answered) on an i7+, for fifty seconds -- never across a whole
mission. That is why giving up is built in: on a robot that never
answers (`RrtpUnsupportedError`), and on one that answers without ever
having a fix (a Braava jet m6 did that for a whole run).

A ROBOT THAT HAS ANSWERED IS NOT ONE THAT CANNOT (4.3.4, @pk-1966). An
i7+ answered for eight minutes of a mission, then left three requests
unanswered for a minute and answered all three at once, 61 to 69 s
late. roombapy reads three silent requests as "does not implement
rrtp" and raises RrtpUnsupportedError, and this module gave up for the
rest of the mission. It now tells the two apart: from a robot that has
answered before, the same error is a stall, and the stream is opened
again after a pause (30 s, then 60, then every 120 s; at most
`MAX_STALLS_PER_MISSION` times). Only a robot that has never answered
is given up on.

roombapy also keeps its verdict for the rest of the CONNECTION, and
refuses every later stream with the same error without asking -- the
next mission's included, although this module meant to ask again then.
The verdict is cleared before each stream this module opens: when to
ask is decided here, per mission.

A RECHARGE STARTS A NEW BUDGET (4.8.1, #283, @cwar36). A j9+ on a
whole-home run stalled ten times, recharged for an hour and a half,
answered for ten minutes after it set off again and then stalled once
more: the eleventh stall of the mission, and nothing was asked for the
rest of the run. A stop of `NEW_LEG_AFTER_S` or longer within a mission
-- a recharge, a long refill -- ends a leg, and the next leg gets the
stalls and restarts a mission gets. A robot that has never answered
keeps its verdict until the next mission; the brief `charge` bursts a
robot sends between rooms are shorter than a leg's end.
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

from .const import MAX_PLAUSIBLE_STEP_MM
from .const import MOVING_PHASES
from .const import reports_local_pose

# GUARDED, as in __init__.py: this module is imported at the top of it,
# and a missing roombapy must reach the repair that names the conflict
# rather than fail the import here.
try:
    from roombapy import RrtpUnsupportedError
except ImportError:  # pragma: no cover - environment

    class RrtpUnsupportedError(Exception):  # type: ignore[no-redef]
        """Never raised: without roombapy there is no stream."""

if TYPE_CHECKING:
    from roombapy import RobotPosition

_LOGGER = logging.getLogger(__name__)

#: Phases in which a position is worth asking for: const.MOVING_PHASES.

#: How long a stream may run without a single position before it stops
#: for the rest of the mission. A robot that answers "no fix" is not
#: silent, so the library's own give-up never fires for it; a Braava jet
#: m6 answered like that for a whole run. Two minutes is long enough for
#: a robot leaving its dock to localise.
NO_FIX_GIVE_UP_S: Final = 120.0

#: How often a stream may end on an error and start again in one
#: mission. A dropped connection ends it and the next shadow message
#: starts it again, which is right once or twice and a loop beyond that.
MAX_RESTARTS_PER_MISSION: Final = 5

#: Pauses before asking again after a robot that has answered falls
#: silent. The last one repeats. The stall that prompted this lasted a
#: little over a minute; asking every second through it would only queue
#: requests the robot answers late, all at once.
STALL_RETRY_DELAYS_S: Final[tuple[float, ...]] = (30.0, 60.0, 120.0)

#: How many stalls one mission may have before this module stops asking.
#: At the 120 s pause a robot that stays silent costs three requests
#: every two minutes until then.
MAX_STALLS_PER_MISSION: Final = 10

#: How long a robot must stand still within a mission before moving on
#: counts as a new leg, with a new budget of stalls and restarts (#283).
#: A mid-mission recharge takes an hour or more; the `charge` bursts
#: between rooms last seconds.
NEW_LEG_AFTER_S: Final = 300.0

#: ANSWERS FROM A FRAME OF THE ROBOT'S OWN (#271, @Jamd-PT, Combo j9+ on
#: topaz). After the tank refill at the start of a mission the robot
#: answered for 30 to 40 seconds in a frame whose origin is where it
#: restarted, so the answers sat within a metre of (0, 0) -- the map's
#: origin, in his kitchen -- while the robot was at or just off its
#: dock, 6.5 m away. It kept its map id throughout. Then it found its
#: map and its answers jumped back to within a metre of the dock.
#:
#: Such an answer is recognised by where it lands: within ORIGIN_M of
#: the origin, reached by a jump of JUMP_M or more from the last answer
#: handed on (a robot covers about 0.7 m between two answers). From
#: there answers are held until the jump back, which drops them, or
#: for OFF_MAP_HOLD_S, after which they are taken to be real after all.
ORIGIN_M: Final = 1.0
JUMP_M: Final = MAX_PLAUSIBLE_STEP_MM / 1000.0
OFF_MAP_HOLD_S: Final = 120.0

#: `status` values, for diagnostics.
STATUS_OFF: Final = "off"
STATUS_IDLE: Final = "idle"
STATUS_STREAMING: Final = "streaming"
STATUS_POSE_IN_SHADOW: Final = "pose_in_shadow"
STATUS_UNSUPPORTED: Final = "unsupported"
#: A robot that has answered before stopped answering; asking again
#: after a pause.
STATUS_STALLED: Final = "stalled"
STATUS_NO_FIX: Final = "no_fix"
STATUS_ERROR: Final = "error"


def requested_position_mm(position: Any, turn_rad: float | None) -> tuple[float, float]:
    """A requested position in the cloud map's frame, in millimetres.

    The robot answers in metres, in its map as the iRobot app turned it
    (4.3.3, 4.3.4): turned back by `turn_rad`, x and y NOT swapped. The
    cleaning map draws these points and the tracker publishes them, both
    through here (card #38: the tracker swapped them as if they were the
    robot's own pose).
    """
    x, y = float(position.x) * 1000.0, float(position.y) * 1000.0
    if turn_rad:
        cos_t, sin_t = math.cos(turn_rad), math.sin(turn_rad)
        x, y = x * cos_t - y * sin_t, x * sin_t + y * cos_t
    return x, y


class LivePositionStream:
    """Ask a Classic robot where it is while it cleans.

    One per config entry. `start()` subscribes to the robot's messages
    and decides on each one whether a stream should be running;
    `stop()` ends everything (registered as an unload hook).

    `enabled` is asked on every decision rather than read once, so the
    option takes effect on the robot's next message without a reload --
    the same as the other map options, which are read per render.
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
        #: Set when this mission is not worth asking about any more --
        #: cleared when the robot reports no mission.
        self._given_up = False
        self._restarts = 0
        #: Whether the robot has ever answered a request. Once it has, it
        #: implements them, and silence is a stall rather than a verdict.
        self._has_answered = False
        #: Stalls in this mission, and the pending "ask again" timer.
        self._stalls = 0
        self._retry_cancel: Callable[[], None] | None = None
        self.status: str = STATUS_IDLE
        #: The newest requested position. Kept after the mission so the
        #: tracker can say where the robot stopped; never a shadow pose.
        self.latest: RobotPosition | None = None
        #: The turn the cleaning map applies to this mission's answers
        #: (image._live_position_turn), so the tracker turns `latest` the
        #: same way. None until the map has turned one, or without a map.
        self.turn_rad: float | None = None
        self.positions_received = 0
        self.streams_started = 0
        #: Exception class name only: a message may carry the address.
        self.last_error: str | None = None
        #: The answer before, for the line per answer (#271); none at the
        #: start of a stream.
        self._previous: RobotPosition | None = None
        #: This mission's answers without a map id, and its changes of
        #: map or map version between two answers (#271).
        self.positions_without_map_id = 0
        self.map_id_changes = 0
        #: Whether a stream ran in this mission, whether the robot has
        #: stood still since (a refill, a recharge, a pause), and whether
        #: the running stream is the first after such a stop (#271).
        self._streamed_this_mission = False
        self._stood_still = False
        self._after_stop = False
        #: When the robot stopped within this mission (monotonic), until
        #: it moves again (#283).
        self._stopped_since: float | None = None
        #: Answers held as off the map, and since when (monotonic).
        self._held: list[RobotPosition] = []
        self._holding_since: float | None = None
        #: Answers dropped as off the map, this mission.
        self.positions_dropped_off_map = 0

    # ── Lifecycle ────────────────────────────────────────────────────────

    def start(self) -> None:
        """Subscribe to the robot's messages and evaluate the state now."""
        unsub = self._roomba.register_on_message_callback(self._on_message)
        # roombapy 2.0 returns the unsubscribe handle; a test double may not.
        self._unsub_message = unsub if callable(unsub) else None
        self._evaluate()

    @callback
    def stop(self) -> None:
        """Unsubscribe and cancel the stream. Safe to call more than once.

        Synchronous, as an unload hook should be: the cancelled stream
        closes its position watcher on its way out, which stops
        roombapy's poller once nobody listens.
        """
        if self._unsub_message is not None:
            self._unsub_message()
            self._unsub_message = None
        # Unloading: answers still held go nowhere. Handed on from the
        # cancelled stream, they would reach a map being removed.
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

    # ── Decision ─────────────────────────────────────────────────────────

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
            # The tracker reads `latest`; switched off means no position
            # from here, not the last one held indefinitely.
            self.latest = None
            self._cancel_retry()
            self._cancel_soon()
            return
        state = self._state()
        mission = state.get("cleanMissionStatus") or {}
        cycle = mission.get("cycle") or "none"
        phase = mission.get("phase") or ""

        if cycle == "none" and phase not in MOVING_PHASES:
            # No mission: the next one starts with a clean slate. A
            # robot that could not answer last time may have been
            # updated, and asking costs three requests.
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
            # The robot publishes after all. Its own pose is free and
            # the map already draws it; asking as well would only add
            # traffic.
            self.status = STATUS_POSE_IN_SHADOW
            self._cancel_soon()
            return

        if (
            cycle != "none"
            and phase not in MOVING_PHASES
            and self._streamed_this_mission
        ):
            # STOOD STILL IN A MISSION (#271): the next stream's answers
            # are held back until the robot has found its map again.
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
        # A TASK BEING CANCELLED IS NOT RUNNING. lewis sends brief
        # `charge` bursts between rooms; two messages in one loop turn
        # cancel the stream and want it back before the cancellation has
        # landed, and counting the dying task as running left the map
        # without positions until the robot's next message.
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

    # ── Stream ───────────────────────────────────────────────────────────

    async def _async_run(self) -> None:
        """Run one stream until it ends, is cancelled, or gives up."""
        self.streams_started += 1
        self.status = STATUS_STREAMING
        received_this_stream = 0
        stream: Any = None
        # Opened inside the try: a failure to open the stream must be
        # counted like any other, not leave the status at "streaming"
        # while every later message starts another failing task.
        self._streamed_this_mission = True
        self._after_stop, self._stood_still = self._stood_still, False
        self._held, self._holding_since = [], None
        try:
            self._forget_library_verdict()
            stream = self._roomba.watch_position()
            while True:
                # A DEADLINE FOR THE FIRST POSITION ONLY. Once one has
                # arrived the robot has a fix, and later gaps are the
                # library's to judge.
                deadline = NO_FIX_GIVE_UP_S if received_this_stream == 0 else None
                try:
                    async with asyncio.timeout(deadline):
                        position = await anext(stream)
                except StopAsyncIteration:
                    # The connection closed for good; a new one brings a
                    # full shadow, whose message starts a new stream.
                    self.status = STATUS_IDLE
                    return
                if position.source != "request":
                    # The shadow started carrying a pose, which the map
                    # reads directly. Shadow poses are not handed on:
                    # roombapy converts them as millimetres, and this
                    # integration measured centimetres (POSE_POINT_CM_TO_MM).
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
                # The budget is for streams that fail, not for a stream
                # that worked and then lost the connection: a long
                # mission on flaky Wi-Fi would otherwise use it up.
                self._restarts = 0
                for released in self._on_the_map(position):
                    self._hand_on(released)
                self._after_stop = False
        except TimeoutError:
            if self._has_answered:
                # A ROBOT THAT HAS GIVEN POSITIONS IS ASKED AGAIN (4.5.2,
                # @nareso's j7+). After a zone clean from Home Assistant it
                # gave none in the first two minutes, this module stopped
                # asking for the rest of the mission, and the cleaning
                # path stayed empty -- the map showed iRobot's coverage
                # dots instead. Started from a favourite, the same robot
                # answered at once. Two minutes without a fix is not "this
                # robot cannot": it is asked again after a pause, as for a
                # stall. A robot that has never given a position (a Braava
                # jet m6) is still given up on.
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
                # The next message from the robot -- which after a
                # reconnect is the full shadow -- starts it again.
                self.status = STATUS_IDLE
                _LOGGER.debug(
                    "Roomba+ live position: stream ended (%s)", self.last_error
                )
        finally:
            # A stream that ends while answers are held as off the map
            # drops them: they arrived by a jump to the origin, and a
            # short gap in the path costs less than a false route.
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
        """The answers to hand on now; held or dropped if off the map (#271).

        See ORIGIN_M. Held answers end in one of three ways: a jump of
        JUMP_M or more drops them and hands on the answer after it; after
        OFF_MAP_HOLD_S they are handed on; the stream ending drops them.
        Without a previous answer to measure a jump from, the first answer
        of a stream after a stop within ORIGIN_M of the origin is held.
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
        """What each answer says about its own frame (#271).

        @Jamd-PT's j9+ came back from refilling its tank, answered
        positions near the frame's origin for about 35 seconds, and then
        jumped back to within a metre of its dock. Each answer is the
        robot's own: roombapy hands on replies only and this module
        keeps none to repeat. The reply also carries the map it is in
        (`pmap_id`, `pmapv_id`) and the robot's own time, and those may
        tell an answer before the robot found itself on its map from one
        after. Counted for the diagnostics; at debug level a line per
        answer: robot time, map and version against the answer before,
        and the distance from it. No coordinates.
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
        """The robot moves again after standing still for `stopped_s`.

        After a stop of NEW_LEG_AFTER_S or longer, a robot that has
        answered gets the budget of a new mission (#283). One that never
        answered keeps its verdict.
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
        """A robot that has answered before fell silent, or gives no
        position: pause, ask again."""
        self._stalls += 1
        if self._stalls > MAX_STALLS_PER_MISSION:
            self._give_up(STATUS_STALLED)
            # THE COUNT AND THE CAUSE AS THEY WERE (#258, @cburrell16): the
            # limit is passed, not reached, and a stall can also be a robot
            # that answers without a position. Earlier stalls may have had
            # other causes, so the last one is named as the last.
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
        # Idle until a stream starts: the robot may be docked mid-mission
        # to recharge, and "stalled" would then describe nothing.
        if self.status == STATUS_STALLED:
            self.status = STATUS_IDLE
        self._evaluate()

    @callback
    def _cancel_retry(self) -> None:
        if self._retry_cancel is not None:
            self._retry_cancel()
            self._retry_cancel = None

    def _forget_library_verdict(self) -> None:
        """Clear roombapy's "does not answer" verdict before asking.

        roombapy 2.0.2 keeps it for the whole connection (cleared only
        on a reconnect) and then refuses every stream without sending a
        request. This module decides per mission and per stall, so the
        verdict must not outlast the stream that produced it. A private
        attribute of the pinned version; absent, there is nothing to
        clear.
        """
        if getattr(self._roomba, "_position_unsupported", False):
            self._roomba._position_unsupported = False  # noqa: SLF001

    @callback
    def _cancel_soon(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()

    # ── Diagnostics ──────────────────────────────────────────────────────

    def diagnostics(self) -> dict[str, Any]:
        """State of the stream. No coordinates: diagnostics are shared."""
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
