"""What the robot itself counted its last mission as : done, cancelled or failed.

Only when the mission number fits, and not waited for long: a 600 sends it minutes later.
Why: docs/development/missions.md#the-robots-own-count-decides-a-quiet-stop
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from .robot_counters import MissionCounts

#: How long a mission's record waits for the counters.
COUNTERS_WAIT_SEC: Final = 5.0

_Counts = tuple[int, int, int, int]


class MissionCounters:
    """The robot's mission counters, now and one mission ago."""

    def __init__(self) -> None:
        self._last = MissionCounts()
        self._now: _Counts | None = None
        self._before: _Counts | None = None
        #: The mission whose counters are waited for, and what then.
        self._waiting: tuple[int, Callable[[], None]] | None = None
        self._cancel: list[Callable[[], None]] = []

    def note(self, message: MissionCounts) -> None:
        """The counters as a message reported them."""
        last = self._last = self._last.updated(message)
        if last.total is None or last.done is None or last.cancelled is None or last.failed is None:
            return
        counts: _Counts = (last.total, last.done, last.cancelled, last.failed)
        if counts == self._now:
            return
        if self._now is not None and counts[0] != self._now[0]:
            self._before = self._now
        self._now = counts
        if self._waiting is not None and not self.may_come(self._waiting[0]):
            self.flush()

    def finished(self, number: Any) -> bool | None:
        """Whether the robot counts mission `number` as done.

        None when the counters do not say: not this mission's yet, the
        ones before it not seen, or not exactly one of them moved.
        """
        now, before = self._now, self._before
        if now is None or before is None or now[0] != number or before[0] != number - 1:
            return None
        moved = tuple(n - b for n, b in zip(now[1:], before[1:], strict=True))
        if sorted(moved) != [0, 0, 1]:
            return None
        return moved[0] == 1

    def may_come(self, number: Any) -> bool:
        """Whether this mission's counters can still arrive: the robot
        sends all of them, and the last ones are the mission before's."""
        return (
            isinstance(number, int) and self._now is not None
            and self._now[0] == number - 1
        )

    def when_known(
        self, hass: HomeAssistant, number: Any, then: Callable[[], None],
    ) -> None:
        """Call `then` once the counters are mission `number`'s, or after
        COUNTERS_WAIT_SEC, or when Home Assistant stops: a mission is
        never lost to the wait."""
        if self._waiting is not None or not self.may_come(number):
            then()
            return
        self._waiting = (number, then)
        self._cancel = [
            async_call_later(hass, COUNTERS_WAIT_SEC, self._time_is_up),
            hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._time_is_up),
        ]

    @callback
    def _time_is_up(self, _now_or_event: Any) -> None:
        self.flush()

    @callback
    def flush(self) -> None:
        """Stop waiting: go by what the counters say now."""
        waiting, self._waiting = self._waiting, None
        cancel, self._cancel = self._cancel, []
        for unsubscribe in cancel:
            unsubscribe()
        if waiting is not None:
            waiting[1]()
