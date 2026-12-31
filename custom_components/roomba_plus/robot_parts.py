"""What the robot says about its parts and its dock, and what it says it can do.

Only this module knows the keys. `Something.of(state)` reads the state of a Classic
robot or one shadow of a Prime robot. Imports nothing of the integration.
Why: docs/development/capabilities.md#the-parts-are-read-in-one-place
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

ABILITIES_KEY: Final = "cap"
DOCK_KEY: Final = "dock"
BIN_KEY: Final = "bin"
MOP_KEY: Final = "mopReady"
PAD_WETNESS_KEY: Final = "padWetness"

#: The dock's state on a robot that sends none.
NO_DOCK_STATE: Final = -2


def _block(state: Any, key: str) -> Mapping[str, Any]:
    value = state.get(key) if isinstance(state, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def _number(value: Any) -> int | None:
    """Some firmware sends null, and true is no number."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return str(value) if value else None


def _flag(value: Any) -> bool | None:
    return None if value is None else bool(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class Abilities:
    """What the robot says it can do, `cap`. None where it does not say."""

    #: It says anything at all; a 600 does not.
    told: bool = False
    position: int | None = None         # 1 and more: it sends its position, or claims to
    maps: int | None = None
    room_maps: int | None = None        # maps with rooms
    carpet_boost: int | None = None
    dock_talks: int | None = None       # 1: the dock takes commands
    operating_modes: int | None = None
    scrub: int | None = None
    pad_wetness: int | None = None      # how many levels of wetness
    mission_control: int | None = None

    @classmethod
    def of(cls, state: Any) -> Abilities:
        raw = _block(state, ABILITIES_KEY)
        return cls(
            told=bool(raw),
            position=_number(raw.get("pose")),
            maps=_number(raw.get("maps")),
            room_maps=_number(raw.get("pmaps")),
            carpet_boost=_number(raw.get("carpetBoost")),
            dock_talks=_number(raw.get("dockComm")),
            operating_modes=_number(raw.get("oMode")),
            scrub=_number(raw.get("scrub")),
            pad_wetness=_number(raw.get("ppWetLvl")),
            mission_control=_number(raw.get("mc")),
        )

    @property
    def claims_position(self) -> bool:
        return (self.position or 0) >= 1

    @property
    def keeps_maps(self) -> bool:
        """Whether it says that it keeps maps."""
        return (self.room_maps or 0) > 0 or (self.maps or 0) > 1

    @property
    def skips_rooms(self) -> bool:
        """As the app asks."""
        return self.mission_control in (2, 3)


def operating_modes(state: Any, shadows: Any) -> int | None:
    """The modes the robot has: from its state, else from the first shadow that says it."""
    bodies = shadows.values() if isinstance(shadows, Mapping) else ()
    told = (Abilities.of(source).operating_modes for source in (state, *bodies))
    return next((modes for modes in told if modes is not None), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class RobotDock:
    """What the robot says about its dock."""

    told: bool = False
    #: Whether the robot sees its dock at this moment.
    known: bool | None = None
    state: int | None = NO_DOCK_STATE
    tank_level: int | None = None
    firmware: str | None = None         # empty for a dock without its own
    part_number: str | None = None
    hardware: int | None = None
    variant: int | None = None
    #: What the dock can do: 0 where it says that it cannot.
    abilities: Mapping[str, Any] = field(default_factory=dict)
    #: It is there and says nothing else.
    silent: bool = False

    @classmethod
    def of(cls, state: Any) -> RobotDock:
        raw = _block(state, DOCK_KEY)
        told = isinstance(state, Mapping) and isinstance(state.get(DOCK_KEY), Mapping)
        return cls(
            told=told,
            known=_flag(raw.get("known")),
            state=_number(raw.get("state", NO_DOCK_STATE)),
            tank_level=_number(raw.get("tankLvl")),
            firmware=None if raw.get("fwVer") is None else str(raw["fwVer"]),
            part_number=_text(raw.get("pn")),
            hardware=raw.get("hwRev"),
            variant=raw.get("varID"),
            abilities=_block(raw, ABILITIES_KEY),
            silent=told and _empty(v for k, v in raw.items() if k != "known"),
        )

    @property
    def answers_as_clean_base(self) -> bool:
        """With a firmware version or a part number.

        Why: docs/development/classic-robots.md#a-clean-base-is-known-by-its-firmware-or-part-number
        """
        return bool(self.firmware or self.part_number)


def _empty(values: Iterable[Any]) -> bool:
    return all(
        value is None or (isinstance(value, Mapping) and _empty(value.values()))
        for value in values
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Bin:
    """The dust bin. None where the robot does not say."""

    full: bool | None = None
    present: bool | None = None

    @classmethod
    def of(cls, state: Any) -> Bin:
        raw = _block(state, BIN_KEY)
        return cls(full=_flag(raw.get("full")), present=_flag(raw.get("present")))


@dataclass(frozen=True, slots=True, kw_only=True)
class MopTank:
    """Whether a Braava can mop. None where it does not say, which counts as fine."""

    present: bool | None = None
    lid_closed: bool | None = None
    fill_required: bool = False

    @classmethod
    def of(cls, state: Any) -> MopTank | None:
        """None for a robot without a mop."""
        raw = state.get(MOP_KEY) if isinstance(state, Mapping) else None
        if not isinstance(raw, Mapping):
            return None
        return cls(
            present=_flag(raw.get("tankPresent")),
            lid_closed=_flag(raw.get("lidClosed")),
            fill_required=bool(raw.get("fillRequired")),
        )

    @property
    def missing(self) -> bool:
        return self.present is False

    @property
    def lid_open(self) -> bool:
        return self.lid_closed is False


@dataclass(frozen=True, slots=True, kw_only=True)
class PadWetness:
    """How wet a Braava mops, by kind of pad."""

    disposable: int | None = None
    reusable: int | None = None

    @classmethod
    def of(cls, state: Any) -> PadWetness:
        raw = _block(state, PAD_WETNESS_KEY)
        if not raw and isinstance(state, Mapping):
            level = _number(state.get(PAD_WETNESS_KEY))     # one level for every pad
            return cls(disposable=level, reusable=level)
        return cls(
            disposable=_number(raw.get("disposable")), reusable=_number(raw.get("reusable")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Battery:
    """What the battery says about itself. i and s series only."""

    charge_cycles: int | None = None
    maker: str | None = None
    made_on: str | None = None          # "2020-1-31"

    @classmethod
    def of(cls, state: Any) -> Battery | None:
        raw = state.get("batInfo") if isinstance(state, Mapping) else None
        if not isinstance(raw, Mapping):
            return None
        return cls(
            charge_cycles=_number(raw.get("cCount")),
            maker=_text(raw.get("mName")),
            made_on=_text(raw.get("mDate")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSignal:
    """The robot's reception, in dBm and dB."""

    strength: int | None = None
    noise: int | None = None
    to_noise: int | None = None

    @classmethod
    def of(cls, state: Any) -> WifiSignal:
        raw = _block(state, "signal")
        return cls(
            strength=_number(raw.get("rssi")), noise=_number(raw.get("noise")),
            to_noise=_number(raw.get("snr")),
        )
