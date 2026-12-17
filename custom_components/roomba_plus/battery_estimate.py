"""The battery between two reports (4.9.0, #286).

CLASSIC REPORTS THE LEVEL ABOUT EVERY 12 MINUTES. The i- and j-series and
the Braava jet m6 send `batPct` every 724 to 830 seconds whether it
changed or not. A start that waits for a level, and a mission's use from
its start and end level, read a figure up to 12 minutes old: @msva17's
room 0 started on a reported 42 % that had been 33 % for minutes, and
went home to recharge in the middle of the room (#286); while charging,
a start could come up to 12 minutes late.

ONLY FOR A ROBOT THAT REPORTS ON A CLOCK. The Combo Essential reports
each point as it changes (every ~3 minutes, one point apart), and the
600 series in steps of ten at no fixed time: no report there says the
level has not moved a point, or nothing that a clock could carry. So a
robot is carried forward once its last REGULAR_REPORTS intervals all lay
between REGULAR_MIN_SEC and REGULAR_MAX_SEC.

SO THE LEVEL IS CARRIED FORWARD from the last report through what the
robot has done since: cleaning or driving takes the robot's own use per
minute, charging adds the rate its last two reports on the dock showed.
Without a measured charging rate nothing is added, so a start never
comes earlier than the reports allow. Past MAX_CARRY_MIN without a report
the last one stands: something else is wrong then.

The battery sensor keeps the reported value. This is for the waiting
start (`min_battery`) and a mission's battery use.
"""

from __future__ import annotations

from typing import Any, Final

#: Phases in which the battery drains, by the robot's use per minute.
DRAINING: Final = frozenset({"run", "hmMidMsn", "hmPostMsn", "hmUsrDock"})
#: The phase in which it charges.
CHARGING: Final = "charge"
#: The use per minute until the robot's missions have taught its own:
#: between @msva17's j9+ (0.75) and j7+ (1.2).
DEFAULT_DRAIN_PER_MIN: Final = 1.0
#: How far a report is carried forward.
MAX_CARRY_MIN: Final = 30.0
#: A charging interval shorter than this teaches no rate.
MIN_RATE_INTERVAL_SEC: Final = 60.0
#: A robot reporting on a clock: its last REGULAR_REPORTS intervals all
#: in this range (724 to 878 s across the i-, j- and m6 recordings).
REGULAR_MIN_SEC: Final = 600.0
REGULAR_MAX_SEC: Final = 900.0
REGULAR_REPORTS: Final = 2


def _mode(phase: Any) -> str:
    if phase in DRAINING:
        return "drain"
    if phase == CHARGING:
        return "charge"
    return "idle"


class BatteryClock:
    """The last reported level and what the robot did since."""

    def __init__(self) -> None:
        self.level: float | None = None
        self.at: float | None = None
        #: (since, mode) from the report on, in order.
        self.segments: list[tuple[float, str]] = []
        #: Percent per minute on the dock, from the last two reports
        #: while charging.
        self.charge_per_min: float | None = None
        #: The newest intervals between reports, in seconds.
        self.intervals: list[float] = []
        self._phase: Any = None

    @property
    def regular(self) -> bool:
        """Whether this robot reports on a clock (see the module text)."""
        recent = self.intervals[-REGULAR_REPORTS:]
        return len(recent) == REGULAR_REPORTS and all(
            REGULAR_MIN_SEC <= i <= REGULAR_MAX_SEC for i in recent
        )

    def note(self, now: float, *, level: Any = None, phase: Any = None) -> None:
        """A message: a report of the level, a phase, or both."""
        if phase is not None:
            self._phase = phase
        mode = _mode(self._phase)
        if isinstance(level, (int, float)) and not isinstance(level, bool) and 0 <= level <= 100:
            if (
                self.level is not None and self.at is not None
                and now - self.at >= MIN_RATE_INTERVAL_SEC
                and self.segments and all(m == "charge" for _t, m in self.segments)
                and level > self.level
            ):
                self.charge_per_min = (level - self.level) / ((now - self.at) / 60)
            if self.at is not None:
                self.intervals = [*self.intervals, now - self.at][-REGULAR_REPORTS:]
            self.level, self.at = float(level), now
            self.segments = [(now, mode)]
            return
        if self.segments and self.segments[-1][1] != mode:
            self.segments.append((now, mode))

    def estimate(self, now: float, drain_per_min: float | None) -> float | None:
        """The level now, carried forward from the last report; None
        without one."""
        if self.level is None or self.at is None:
            return None
        if not self.regular or now - self.at > MAX_CARRY_MIN * 60:
            return self.level
        drain = drain_per_min if drain_per_min and drain_per_min > 0 else DEFAULT_DRAIN_PER_MIN
        level = self.level
        for index, (since, mode) in enumerate(self.segments):
            until = self.segments[index + 1][0] if index + 1 < len(self.segments) else now
            minutes = max(0.0, until - since) / 60
            if mode == "drain":
                level -= drain * minutes
            elif mode == "charge" and self.charge_per_min:
                level += self.charge_per_min * minutes
        return min(100.0, max(0.0, level))


def estimated_level(data: Any, now: float, drain_per_min: float | None) -> int | None:
    """The carried-forward level of this robot, whole percent; None
    without a report."""
    clock = getattr(data, "battery_clock", None)
    if not isinstance(clock, BatteryClock):
        return None
    value = clock.estimate(now, drain_per_min)
    return round(value) if value is not None else None
