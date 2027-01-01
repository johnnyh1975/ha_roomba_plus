"""What the robot does now, in one form for Classic and Prime.

Read its attributes: mypy finds a wrong name. Only this module knows the robot's own keys.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from .const import MISSION_STOPPED_PHASES
from .reported_state import merged_top_level
from .robot_command import Region, read_regions

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData

#: The key of the robot's state. What is in it is read here only.
MISSION_KEY: Final = "cleanMissionStatus"
_PRIME_SHADOW: Final = "ro-currentstate"
#: A robot in one of these keeps sending the error of the mission before.
_AT_REST: Final = frozenset({"charge", "stop", "idle", ""})
#: 1 January 2020. A 405 whose clock was not set gave a start in 1970 (#438).
_EARLIEST_START: Final = 1_577_836_800


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


@dataclass(frozen=True, slots=True, kw_only=True)
class MissionStatus:
    """What the robot does now. None, or an empty phase or cycle: it has not said."""

    phase: str = ""
    cycle: str = ""                     # "none" without an open mission
    error: int | None = None            # 0 without one
    not_ready: int | None = None        # why it refuses a start, 0 when it does not
    initiator: str | None = None
    number: int | None = None           # the robot's own count of its missions
    mission_id: str | None = None
    operating_mode: int | None = None
    map_id: str | None = None           # Prime only
    #: The regions of its command, which some robots repeat here.
    regions: tuple[Region, ...] = ()

    started_ts: int | None = None       # Unix time; kept after the mission
    minutes: int | None = None
    sqft: int | None = None
    # Until when it charges, and when a paused mission is given up. Old firmware has only the minutes.
    recharge_ts: int | None = None
    recharge_minutes: int | None = None
    expire_ts: int | None = None
    expire_minutes: int | None = None

    battery: int | None = None          # percent; the robot sends it beside the mission

    @classmethod
    def of(cls, state: Any) -> MissionStatus:
        """From a state or a message of the robot. One without a mission has said nothing."""
        state = state if isinstance(state, Mapping) else {}
        battery = _int(state.get("batPct"))
        raw = state.get(MISSION_KEY)
        if not isinstance(raw, Mapping):
            return cls(battery=battery)
        command = raw.get("cmd")
        return cls(
            phase=_text(raw.get("phase")) or "",
            cycle=_text(raw.get("cycle")) or "",
            error=_int(raw.get("error")),
            not_ready=_int(raw.get("notReady")),
            initiator=_text(raw.get("initiator")),
            number=_int(raw.get("nMssn")),
            mission_id=_text(raw.get("missionId")),
            operating_mode=_int(raw.get("operatingMode")),
            map_id=_text(raw.get("p2mapId") or raw.get("p2map_id")),
            regions=read_regions(command.get("regions")) if isinstance(command, Mapping) else (),
            started_ts=_int(raw.get("mssnStrtTm")),
            minutes=_int(raw.get("mssnM")),
            sqft=_int(raw.get("sqft")),
            recharge_ts=_int(raw.get("rechrgTm")),
            recharge_minutes=_int(raw.get("rechrgM")),
            expire_ts=_int(raw.get("expireTm")),
            expire_minutes=_int(raw.get("expireM")),
            battery=battery,
        )

    @classmethod
    def of_prime(cls, data: RoombaData) -> MissionStatus:
        """From what a Prime robot said last."""
        return cls.of(prime_shadow(data))

    @classmethod
    def now(cls, data: RoombaData) -> MissionStatus:
        """Of either kind of robot."""
        state = data.roomba_reported_state()
        return cls.of(state) if tells_mission(state) else cls.of_prime(data)

    @classmethod
    def merged(cls, entry: RoombaConfigEntry, message: dict[str, Any]) -> MissionStatus:
        """From this message, else what the robot said last."""
        return cls.of({MISSION_KEY: merged_top_level(entry, message, MISSION_KEY)})

    @property
    def is_open(self) -> bool:
        """Whether a mission is open, also paused or charging in between."""
        return self.cycle not in ("", "none")

    @property
    def in_progress(self) -> bool:
        """Whether a mission runs, charging in between included.

        Not by `started_ts`, which the robot keeps after the mission.
        """
        return self.is_open and self.phase not in MISSION_STOPPED_PHASES

    @property
    def start_time(self) -> int | None:
        """`started_ts` as a time to show or count from, None where it cannot be right.

        `started_ts` itself also tells one mission from the next, so a wrong one stays.
        """
        ts = self.started_ts
        return None if ts is None or ts < _EARLIEST_START else ts

    @property
    def is_recharging(self) -> bool:
        """Whether it charges in the middle of its mission."""
        return self.phase == "charge" and self.is_open

    @property
    def error_is_stale(self) -> bool:
        """Whether the error is left from a mission that is over. The firmware does not
        reset it on the dock.
        """
        return self.cycle == "none" and self.phase in _AT_REST

    @property
    def active_error(self) -> int | None:
        """The error now."""
        return None if self.error_is_stale else self.error or None


def prime_shadow(data: RoombaData) -> Mapping[str, Any]:
    """`ro-currentstate` as the robot sent it; empty without one."""
    coordinator = data.prime_status_coordinator
    shadows = coordinator.data if coordinator is not None else None
    current = shadows.get(_PRIME_SHADOW) if isinstance(shadows, Mapping) else None
    return current if isinstance(current, Mapping) else {}


def tells_mission(message: Mapping[str, Any]) -> bool:
    """Whether a message, or a state, says anything about the mission."""
    return MISSION_KEY in message


def as_reported(state: Mapping[str, Any]) -> dict[str, Any]:
    """The robot's own object, for the diagnostics: also the fields that nobody reads."""
    raw = state.get(MISSION_KEY)
    return dict(raw) if isinstance(raw, Mapping) else {}


def without_a_mission(state: dict[str, Any]) -> dict[str, Any]:
    """The same state with no mission open."""
    return {**state, MISSION_KEY: {**as_reported(state), "cycle": "none"}} if tells_mission(state) else state
