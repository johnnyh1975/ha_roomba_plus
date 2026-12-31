"""How the robot is set to clean, as it says so itself.

Only this module knows the keys. `RobotSettings.of(state)` reads the state of a Classic
robot or the `rw-settings` of a Prime robot. Imports nothing of the integration.
Why: docs/development/capabilities.md#the-settings-are-read-in-one-place
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Final

CHOSEN_PASSES_KEY: Final = "noAutoPasses"
TWO_PASSES_KEY: Final = "twoPass"
CARPET_BOOST_KEY: Final = "carpetBoost"
HIGH_SUCTION_KEY: Final = "vacHigh"
SCHEDULE_HOLD_KEY: Final = "schedHold"
MOP_OVERLAP_KEY: Final = "rankOverlap"

PASSES_KEYS: Final = (CHOSEN_PASSES_KEY, TWO_PASSES_KEY)
SUCTION_KEYS: Final = (CARPET_BOOST_KEY, HIGH_SUCTION_KEY)


class Passes(Enum):
    """How often the robot goes over the floor."""

    AUTO = "auto"           # the robot decides, more often where it is dirty
    ONE = "one"
    TWO = "two"


class Suction(Enum):
    """How hard a robot with carpet boost sucks."""

    AUTOMATIC = "automatic"     # more on carpet
    PERFORMANCE = "performance"
    ECO = "eco"


def _flag(value: Any) -> bool | None:
    return None if value is None else bool(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class RobotSettings:
    """What is set on the robot. None where it does not say."""

    chosen_passes: bool | None = None       # False: the robot decides
    two_passes: bool | None = None
    carpet_boost: bool | None = None
    high_suction: bool | None = None
    schedule_held: bool | None = None       # all schedules wait
    mop_overlap: int | None = None          # how far the lanes of a Braava overlap

    @classmethod
    def of(cls, state: Any) -> RobotSettings:
        raw = state if isinstance(state, Mapping) else {}
        overlap = raw.get(MOP_OVERLAP_KEY)
        return cls(
            chosen_passes=_flag(raw.get(CHOSEN_PASSES_KEY)),
            two_passes=_flag(raw.get(TWO_PASSES_KEY)),
            carpet_boost=_flag(raw.get(CARPET_BOOST_KEY)),
            high_suction=_flag(raw.get(HIGH_SUCTION_KEY)),
            schedule_held=_flag(raw.get(SCHEDULE_HOLD_KEY)),
            mop_overlap=overlap if isinstance(overlap, int) else None,
        )

    @property
    def passes(self) -> Passes | None:
        """The second value counts only where the robot does not decide itself."""
        if self.chosen_passes is None:
            return None
        if not self.chosen_passes:
            return Passes.AUTO
        if self.two_passes is None:
            return None
        return Passes.TWO if self.two_passes else Passes.ONE

    @property
    def suction(self) -> Suction | None:
        """The second value counts only without carpet boost."""
        if self.carpet_boost is None:
            return None
        if self.carpet_boost:
            return Suction.AUTOMATIC
        if self.high_suction is None:
            return None
        return Suction.PERFORMANCE if self.high_suction else Suction.ECO


def passes_sent(passes: Passes) -> dict[str, bool]:
    """Both values: the robot drops one that comes alone."""
    return {CHOSEN_PASSES_KEY: passes is not Passes.AUTO, TWO_PASSES_KEY: passes is Passes.TWO}


def suction_sent(suction: Suction) -> dict[str, bool]:
    """Both values: the robot drops one that comes alone."""
    return {
        CARPET_BOOST_KEY: suction is Suction.AUTOMATIC,
        HIGH_SUCTION_KEY: suction is Suction.PERFORMANCE,
    }
