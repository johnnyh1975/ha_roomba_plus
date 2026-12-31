"""A command to the robot, in one form for Classic and Prime: the last one it got, the one
in a schedule, or the one kept in a mission record.

Read its attributes: mypy finds a wrong name. Only this module knows the robot's own keys.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from .const import extract_region_id
from .reported_state import merged_top_level

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData

#: The key of the robot's state. What is in it is read here only.
COMMAND_KEY: Final = "lastCommand"
_SCHEDULE_KEY: Final = "cleanSchedule2"
_PRIME_SHADOW: Final = "rw-software"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mode(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _level(value: Any) -> int | None:
    """A level counts from 1."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _wetness(value: Any) -> int | None:
    """The level itself, or that of the first pad that has one."""
    if isinstance(value, Mapping):
        levels = (_level(value.get(pad)) for pad in ("padPlate", "reusable", "disposable"))
        return next((level for level in levels if level is not None), None)
    return _level(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class CleanSettings:
    """How to clean: for a whole command, or for one of its regions."""

    operating_mode: int | None = None
    suction: int | None = None
    pad_wetness: int | None = None
    no_auto_passes: bool = False        # the user chose the passes
    two_passes: bool = False
    team_id: str | None = None          # several robots started together
    #: As sent, to send it again or to compare it as a whole.
    sent: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def read(cls, raw: Any) -> CleanSettings:
        raw = _mapping(raw)
        return cls(
            operating_mode=_mode(raw.get("operatingMode")),
            suction=_level(raw.get("suctionLevel")),
            pad_wetness=_wetness(raw.get("padWetness")),
            no_auto_passes=bool(raw.get("noAutoPasses")),
            two_passes=bool(raw.get("twoPass")),
            team_id=_mapping(raw.get("team")).get("team_id"),
            sent=dict(raw),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Region:
    """A room or a zone of a command."""

    id: str = ""                        # "" when the command does not say
    type: str | None = None             # "rid" a room, "zid" a zone
    name: str | None = None             # Prime only
    settings: CleanSettings = CleanSettings()

    @classmethod
    def read(cls, raw: Any) -> Region:
        """From an object of the robot, the app or the cloud, or from a bare id."""
        if not isinstance(raw, Mapping):
            return cls(id=extract_region_id(raw))
        kind, name = raw.get("type"), raw.get("region_name")
        return cls(
            id=extract_region_id(raw) or str(raw.get("id") or ""),
            type=kind if isinstance(kind, str) else None,
            name=str(name) if name else None,
            settings=CleanSettings.read(raw.get("params")),
        )


def read_regions(raw: Any) -> tuple[Region, ...]:
    """A list of regions; empty for anything else."""
    return tuple(Region.read(region) for region in raw) if isinstance(raw, list) else ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RobotCommand:
    """One command. None: it does not say."""

    command: str | None = None
    initiator: str | None = None
    time: int | float | None = None     # Unix time
    map_id: str | None = None
    map_version: str | None = None
    #: At the top, where the app writes it for a whole mission.
    operating_mode: int | None = None
    ordered: bool = False               # the regions in this order
    regions: tuple[Region, ...] = ()
    settings: CleanSettings = CleanSettings()
    #: As sent, to send it again or to compare it as a whole.
    sent: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def read(cls, raw: Any) -> RobotCommand:
        """From one command object. Anything else is a command that says nothing."""
        raw = _mapping(raw)
        sent_at = raw.get("time")
        map_id, version = raw.get("pmap_id") or raw.get("p2map_id"), raw.get("user_pmapv_id")
        command, initiator = raw.get("command"), raw.get("initiator")
        return cls(
            command=str(command) if command else None,
            initiator=str(initiator) if initiator else None,
            time=sent_at if isinstance(sent_at, int | float) and not isinstance(sent_at, bool) else None,
            map_id=str(map_id) if map_id else None,
            map_version=str(version) if version else None,
            operating_mode=_mode(raw.get("operatingMode")),
            ordered=raw.get("ordered") in (1, True),
            regions=read_regions(raw.get("regions")),
            settings=CleanSettings.read(raw.get("params")),
            sent=dict(raw),
        )

    @classmethod
    def of(cls, state: Any) -> RobotCommand:
        """The last command in a state or a message of the robot."""
        return cls.read(_mapping(state).get(COMMAND_KEY))

    @classmethod
    def last(cls, data: RoombaData) -> RobotCommand:
        """The last command either kind of robot got; Prime keeps it in a shadow of its own."""
        last = cls.of(data.roomba_reported_state())
        if last.sent:
            return last
        coordinator = data.prime_status_coordinator
        shadow = _mapping(_mapping(coordinator.data if coordinator is not None else None).get(_PRIME_SHADOW))
        return cls.of(_mapping(shadow.get("state")).get("reported") if "state" in shadow else shadow)

    @classmethod
    def merged(cls, entry: RoombaConfigEntry, message: dict[str, Any]) -> RobotCommand:
        """From this message, else what the robot said last."""
        return cls.read(merged_top_level(entry, message, COMMAND_KEY))


def tells_command(message: Mapping[str, Any]) -> bool:
    """Whether a message, or a state, has the last command."""
    return COMMAND_KEY in message


def tells_regions(message: Mapping[str, Any]) -> bool:
    """Whether a message can name rooms or zones: in the last command or in a schedule."""
    return COMMAND_KEY in message or _SCHEDULE_KEY in message


def scheduled_commands(state: Mapping[str, Any]) -> list[RobotCommand]:
    """The commands of the schedules, in their order."""
    entries = state.get(_SCHEDULE_KEY)
    return [
        RobotCommand.read(_mapping(entry).get("cmd"))
        for entry in (entries if isinstance(entries, list) else [])
    ]


def commands_in(state: Mapping[str, Any]) -> list[RobotCommand]:
    """The last command, then those of the schedules."""
    return [RobotCommand.of(state), *scheduled_commands(state)]


def region_ids_in(state: Mapping[str, Any]) -> set[str]:
    """Every room and zone the robot's commands name."""
    return {region.id for command in commands_in(state) for region in command.regions if region.id}


def command_with_map(state: Mapping[str, Any]) -> RobotCommand | None:
    """The first of `commands_in` that names a map."""
    return next((command for command in commands_in(state) if command.map_id), None)


def map_in_use(state: Mapping[str, Any]) -> str:
    """The map in use as far as the state says: a command's, else the first one stored."""
    command = command_with_map(state)
    if command is not None and command.map_id:
        return command.map_id
    pmaps = state.get("pmaps") or []
    return next(iter(pmaps[0]), "") if pmaps else ""
