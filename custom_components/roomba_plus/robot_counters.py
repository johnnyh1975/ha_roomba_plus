"""What the robot has counted in its life: hours, missions, charges, restarts.

Only this module knows the keys. `Something.of(state)` reads the state of a Classic
robot or one shadow of a Prime robot. None where the robot does not count something.
Why: docs/development/figures.md#the-robots-counters-are-read-in-one-place
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any, Final

RUN_KEY: Final = "bbrun"
RUNTIME_KEY: Final = "runtimeStats"
MISSIONS_KEY: Final = "bbmssn"
BATTERY_KEY: Final = "bbchg3"
CONTACTS_KEY: Final = "bbchg"
#: Both hold figures of `RunCounters`.
RUN_KEYS: Final = (RUN_KEY, RUNTIME_KEY)


def _block(state: Any, key: str) -> Mapping[str, Any]:
    value = state.get(key) if isinstance(state, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def _count(value: Any) -> int | None:
    """Some firmware sends its counters as text."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCounters:
    """What it did in all its missions."""

    hours: int | None = None
    area: int | None = None             # in units of 100 square feet
    stuck: int | None = None
    lifted: int | None = None
    panics: int | None = None
    cliffs_front: int | None = None
    cliffs_rear: int | None = None
    scrubs: int | None = None
    optical_dirt: int | None = None
    piezo_dirt: int | None = None
    orientations: int | None = None

    @classmethod
    def of(cls, state: Any) -> RunCounters:
        """From both blocks: a 900 counts in the first, the lewis robots in the second.

        Why: docs/development/classic-robots.md#the-running-time-stands-in-one-of-two-places
        """
        runtime, run = _block(state, RUNTIME_KEY), _block(state, RUN_KEY)
        raw = {**run, **runtime}
        told = [hours for block in (runtime, run) if (hours := _count(block.get("hr"))) is not None]
        return cls(
            hours=next((hours for hours in told if hours > 0), told[0] if told else None),
            area=_count(raw.get("sqft")),
            stuck=_count(raw.get("nStuck")),
            lifted=_count(raw.get("nPicks")),
            panics=_count(raw.get("nPanics")),
            cliffs_front=_count(raw.get("nCliffsF")),
            cliffs_rear=_count(raw.get("nCliffsR")),
            scrubs=_count(raw.get("nScrubs")),
            optical_dirt=_count(raw.get("nOpticalDD")),
            piezo_dirt=_count(raw.get("nPiezoDD")),
            orientations=_count(raw.get("nOrients")),
        )


def lifetime_hours(state: Any) -> int:
    """The hours the robot has run in its life; 0 when it does not say."""
    return max(0, RunCounters.of(state).hours or 0)


@dataclass(frozen=True, slots=True, kw_only=True)
class MissionCounts:
    """Its missions, by how they ended."""

    total: int | None = None
    done: int | None = None
    cancelled: int | None = None
    failed: int | None = None
    average_min: int | None = None
    average_cycle_min: int | None = None

    @classmethod
    def of(cls, state: Any) -> MissionCounts:
        raw = _block(state, MISSIONS_KEY)
        return cls(
            total=_count(raw.get("nMssn")),
            done=_count(raw.get("nMssnOk")),
            cancelled=_count(raw.get("nMssnC")),
            failed=_count(raw.get("nMssnF")),
            average_min=_count(raw.get("aMssnM")),
            average_cycle_min=_count(raw.get("aCycleM")),
        )

    def updated(self, message: MissionCounts) -> MissionCounts:
        """After a message, which has only what changed."""
        told = {f.name: getattr(message, f.name) for f in fields(message)}
        return replace(self, **{name: value for name, value in told.items() if value is not None})


@dataclass(frozen=True, slots=True, kw_only=True)
class BatteryCounters:
    """Capacity and charges."""

    #: As sent: a 900 scales it (`estcap_to_mah`).
    capacity: int | None = None
    lithium_charges: int | None = None
    nimh_charges: int | None = None
    available: int | None = None

    @classmethod
    def of(cls, state: Any) -> BatteryCounters:
        raw = _block(state, BATTERY_KEY)
        return cls(
            capacity=_count(raw.get("estCap")),
            lithium_charges=_count(raw.get("nLithChrg")),
            nimh_charges=_count(raw.get("nNimhChrg")),
            available=_count(raw.get("nAvail")),
        )

    @property
    def active_charges(self) -> int | None:
        """Charges of the battery that is in the robot now, or None.

        Why: docs/development/classic-robots.md#the-batterys-capacity-is-scaled-on-a-900
        """
        if (self.nimh_charges or 0) > 0:
            return self.nimh_charges
        return self.lithium_charges or self.available or None


@dataclass(frozen=True, slots=True, kw_only=True)
class ContactCounters:
    """The contacts to the dock and to the battery."""

    chatters: int | None = None         # contact lost for a moment
    knockoffs: int | None = None        # pushed off the dock
    aborts: int | None = None           # charging broken off
    bus_errors: int | None = None       # between the robot and the chip in the battery

    @classmethod
    def of(cls, state: Any) -> ContactCounters:
        raw = _block(state, CONTACTS_KEY)
        return cls(
            chatters=_count(raw.get("nChatters")),
            knockoffs=_count(raw.get("nKnockoffs")),
            aborts=_count(raw.get("nAborts")),
            bus_errors=_count(raw.get("smberr")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RestartCounters:
    """How often the robot restarted itself, by cause."""

    navigation: int | None = None
    mobility: int | None = None
    safety: int | None = None
    safety_causes: Any = None
    memory: int | None = None           # j series only

    @classmethod
    def of(cls, state: Any) -> RestartCounters:
        raw = _block(state, "bbrstinfo")
        return cls(
            navigation=_count(raw.get("nNavRst")),
            mobility=_count(raw.get("nMobRst")),
            safety=_count(raw.get("nSafRst")),
            safety_causes=raw.get("safCauses"),
            memory=_count(raw.get("nOomRst")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NavigationCounters:
    """How well a 900 finds its way."""

    tracking: float | None = None
    good_landmarks: int | None = None

    @classmethod
    def of(cls, state: Any) -> NavigationCounters:
        raw = _block(state, "bbnav")
        return cls(tracking=raw.get("aMtrack"), good_landmarks=_count(raw.get("nGoodLmrks")))


@dataclass(frozen=True, slots=True, kw_only=True)
class MissionTracking:
    """How well it kept its place in one mission, sent after it."""

    landmark_quality: int | None = None
    relocalisations: int | None = None
    #: Some robots send every figure as 0 at all times. A real report has landmarks.
    real: bool = False

    @classmethod
    def of(cls, state: Any) -> MissionTracking:
        raw = _block(state, "mssnNavStats")
        return cls(
            landmark_quality=_count(raw.get("l_squal")),
            relocalisations=_count(raw.get("reLc")),
            real=any(raw.get(key) for key in ("gLmk", "lmk", "mTrk")),
        )
