"""The battery level between two reports, for waiting starts and a mission's
use. The battery sensor keeps the reported value.

Why: docs/development/waiting-starts.md#the-level-between-two-reports
"""

from __future__ import annotations

from statistics import median
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from .models import RoombaData

#: Phases in which the battery drains, by the robot's use per minute.
DRAINING: Final = frozenset({"run", "hmMidMsn", "hmPostMsn", "hmUsrDock"})
#: The phase in which it charges.
CHARGING: Final = "charge"
#: Until the robot's missions have taught its own; j7+ 1.2, j9+ 0.75.
DEFAULT_DRAIN_PER_MIN: Final = 1.0
#: How far a report is carried forward.
MAX_CARRY_MIN: Final = 30.0
#: A charging interval shorter than this teaches no rate.
MIN_RATE_INTERVAL_SEC: Final = 60.0
#: Why: docs/development/waiting-starts.md#the-charging-rate-comes-from-below-90-percent
STEADY_LEVEL: Final = 90.0
#: How many charging intervals the rate is the median of.
RATES_KEPT: Final = 5
#: Why: docs/development/waiting-starts.md#only-a-robot-on-a-clock-is-carried-forward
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
        #: Percent per minute on the dock, of the newest intervals that
        #: ended by STEADY_LEVEL.
        self.charge_rates: list[float] = []
        #: The newest intervals between reports, in seconds.
        self.intervals: list[float] = []
        #: Seen reporting on a clock, kept across restarts.
        self.on_clock = False
        self._phase: Any = None

    @property
    def charge_per_min(self) -> float | None:
        """Percent per minute on the dock; None until it was measured."""
        return median(self.charge_rates) if self.charge_rates else None

    @property
    def regular(self) -> bool:
        """Whether this robot reports on a clock."""
        return self.on_clock

    def learned(self) -> dict[str, Any]:
        """What is kept per robot (RobotProfileStore.battery_clock)."""
        return {
            "on_clock": self.on_clock,
            "charge_per_min": (
                round(self.charge_per_min, 2) if self.charge_per_min else None
            ),
            "charge_rates": [round(rate, 2) for rate in self.charge_rates],
        }

    def restore(self, kept: Any) -> None:
        """Take back what learned() gave. An older store has one rate, no list."""
        if not isinstance(kept, dict):
            return
        self.on_clock = kept.get("on_clock") is True
        rates = kept.get("charge_rates")
        if not isinstance(rates, list):
            rates = [kept.get("charge_per_min")]
        self.charge_rates = [
            float(rate) for rate in rates
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and 0 < rate <= 10
        ][-RATES_KEPT:]

    def _learn(self) -> None:
        recent = self.intervals[-REGULAR_REPORTS:]
        if len(recent) < REGULAR_REPORTS:
            return
        if all(REGULAR_MIN_SEC <= i <= REGULAR_MAX_SEC for i in recent):
            self.on_clock = True
        elif all(i < REGULAR_MIN_SEC for i in recent):
            self.on_clock = False

    def note(self, now: float, *, level: Any = None, phase: Any = None) -> None:
        """A message: a report of the level, a phase, or both."""
        if phase is not None:
            self._phase = phase
        mode = _mode(self._phase)
        if isinstance(level, (int, float)) and not isinstance(level, bool) and 0 <= level <= 100:
            if (
                self.level is not None and self.at is not None
                and float(level) == self.level and now - self.at < REGULAR_MIN_SEC
            ):
                # Sent again after a reconnect, not a report.
                if self.segments and self.segments[-1][1] != mode:
                    self.segments.append((now, mode))
                return
            if (
                self.level is not None and self.at is not None
                and now - self.at >= MIN_RATE_INTERVAL_SEC
                and self.segments and all(m == "charge" for _t, m in self.segments)
                and self.level < level <= STEADY_LEVEL
            ):
                rate = (level - self.level) / ((now - self.at) / 60)
                self.charge_rates = [*self.charge_rates, rate][-RATES_KEPT:]
            if self.at is not None:
                self.intervals = [*self.intervals, now - self.at][-REGULAR_REPORTS:]
                self._learn()
            self.level, self.at = float(level), now
            self.segments = [(now, mode)]
            return
        if self.segments and self.segments[-1][1] != mode:
            self.segments.append((now, mode))

    def estimate(self, now: float, drain_per_min: float | None) -> float | None:
        """The level now, or None without a report."""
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
                level = max(level, min(STEADY_LEVEL, level + self.charge_per_min * minutes))
        return min(100.0, max(0.0, level))


def estimated_level(data: RoombaData, now: float, drain_per_min: float | None) -> int | None:
    """The carried-forward level of this robot, whole percent; None
    without a report."""
    value = data.battery_clock.estimate(now, drain_per_min)
    return round(value) if value is not None else None
