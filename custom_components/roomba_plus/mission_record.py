"""One mission in one form, wherever it comes from: the robot, the cloud, the Prime history, a file.

Read its attributes: mypy finds a wrong name. The stored file and the API keep their keys (`WIRE_KEYS`), which an
older version still reads.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
import logging
from typing import Any, Final

from .const import SQFT_TO_M2
from .mission_timeline import TimelineEvent, read_timeline

_LOGGER = logging.getLogger(__name__)

#: The id prefix of a Prime mission (prime_mission_sync).
PRIME_ID_PREFIX = "p_"


#: The robot finished the mission, on its own or after getting stuck.
FINISHED_RESULTS: Final = frozenset({"completed", "stuck_and_resumed"})
#: The results of a mission that failed on the way, as the store names them.
ERROR_RESULTS: Final = frozenset({
    "error", "stuck", "stuck_and_resumed", "stuck_and_abandoned"
})


@dataclass(slots=True, kw_only=True)
class MissionRecord:
    """One mission. None says that nothing is known, never zero or empty."""

    # Which mission, and how it ended
    id: str
    started_at: str | None = None       # ISO 8601 in UTC, whatever it was given in
    ended_at: str | None = None         # the same
    duration_min: float | None = None
    result: str | None = None
    initiator: str | None = None
    error_code: int | None = None
    number: int | None = None           # the robot's own mission count
    cloud_id: str | None = None
    source: str | None = None           # "cloud": no local record was written
    ended_by: str | None = None
    end_unknown: bool | None = None     # ended while Home Assistant was away
    result_from_counters: bool | None = None
    result_corrected_from_cloud: bool | None = None
    self_recovered: bool | None = None
    stuck_at_ts: int | None = None
    phase_at_error: str | None = None
    error_position_mm: dict[str, Any] | None = None
    npicks_delta: int | None = None
    team_id: str | None = None

    # What it was asked to do
    scope: str | None = None            # "rooms" or "whole_home"
    zones: list[str] | None = None      # room names (Classic)
    requested_region_ids: list[str] | None = None
    requested_zone_ids: list[str] | None = None
    requested_map_id: str | None = None
    command: dict[str, Any] | None = None
    coverage_strategy: Any = None

    # The rooms
    last_cleaned_rooms: list[str] | None = None     # names (Classic)
    rooms_cleaned: list[str] | None = None          # region ids (Prime)
    rooms_source: str | None = None
    tracked_rooms: list[str] | None = None
    skipped_rooms: list[str] | None = None
    skipped_rids: list[str] | None = None
    room_ended_at: dict[str, Any] | None = None
    room_durations_sec: dict[str, float] | None = None
    room_learning: list[dict[str, Any]] | None = None
    room_visits: list[dict[str, Any]] | None = None
    rooms_completed: dict[str, dict[str, Any]] | None = None    # passes and size (archive)
    travel_room_changes: int | None = None
    timeline: dict[str, Any] | None = None
    pmaps_info: list[dict[str, Any]] | None = None

    # What it measured
    area_sqft: float | None = None
    sqft: float | None = None           # as the cloud reports it
    dirt: int | None = None
    run_min: float | None = None
    cloud_duration_min: float | None = None
    paused_min: float | None = None
    recharge_min: float | None = None
    cloud_recharge_min: float | None = None
    recharge_count: int | None = None
    evac_count: int | None = None
    docked_at_start: bool | None = None
    ended_on_dock: bool | None = None
    wifi_bars: list[Any] | None = None
    wifi_channel: int | None = None
    estimated_duration_min: float | None = None

    # The battery, and the robot's counters at the end
    battery_start_pct: float | None = None
    battery_end_pct: float | None = None
    battery_used_pct: float | None = None
    battery_used_pct_per_m2: float | None = None
    battery_recharged: bool | None = None
    battery_cycles: int | None = None
    bbrun_hr: float | None = None

    #: Stored keys no attribute stands for, or with a value of another
    #: type. Written back as they came, read by nothing.
    unread: dict[str, Any] = field(default_factory=dict)

    #: `events`, and the timeline they were read from.
    _read: tuple[Any, tuple[TimelineEvent, ...]] = field(
        default=(None, ()), init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self.started_at = in_utc(self.started_at)
        self.ended_at = in_utc(self.ended_at)

    @property
    def is_prime(self) -> bool:
        """Whether the mission comes from a Prime robot's history."""
        return self.id.startswith(PRIME_ID_PREFIX)

    @property
    def start_ts(self) -> int | None:
        """When it started, as Unix seconds."""
        return _unix_seconds(self.started_at)

    @property
    def end_ts(self) -> int | None:
        """When it ended, as Unix seconds."""
        return _unix_seconds(self.ended_at)

    @property
    def events(self) -> tuple[TimelineEvent, ...]:
        """What happened in it, oldest first; empty without a timeline."""
        # Kept: the sensors for each room go through all missions on every update.
        if self._read[0] is not self.timeline:
            self._read = (self.timeline, read_timeline(self.timeline))
        return self._read[1]

    @property
    def finished(self) -> bool:
        """Whether the robot finished it, on its own or after getting stuck."""
        return self.result in FINISHED_RESULTS

    @property
    def cleaning_min(self) -> float | None:
        """The minutes it cleaned; the whole duration where only that is known."""
        return self.duration_min if self.run_min is None else self.run_min

    @property
    def dirt_per_m2(self) -> float | None:
        """Dirt events per square metre; None without a count or an area."""
        if self.dirt is None or not self.sqft or self.sqft <= 0:
            return None
        return self.dirt / (self.sqft * SQFT_TO_M2)

    @property
    def map_id(self) -> str | None:
        """The map the mission ran on. Its region ids are only unique there."""
        first = self.pmaps_info[0] if self.pmaps_info else None
        map_id = first.get("pmap_id") if isinstance(first, dict) else None
        return str(map_id) if map_id else None

    @property
    def has_cloud_figures(self) -> bool:
        """Whether the cloud's record of the mission was merged into it."""
        return any(
            v is not None for v in (self.dirt, self.cloud_recharge_min, self.wifi_bars)
        )

    @classmethod
    def from_dict(cls, stored: Mapping[str, Any]) -> MissionRecord:
        """A stored or imported record.

        Raises ValueError without a string id: nothing could tell it from
        another. A value of the wrong type is kept in `unread`, so one bad
        field of an import costs that field and not every reader.
        """
        record_id = stored.get("id")
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("a mission record needs a string id")
        record = cls(id=record_id)
        for key, value in stored.items():
            if key != "id" and value is not None and not record.take(key, value):
                record.unread[key] = value
        return record

    def take(self, key: str, value: Any) -> bool:
        """Set the attribute stored as `key`; False, and nothing set, for a
        key no attribute stands for or a value of another type."""
        name = ATTRIBUTES.get(key)
        if name == "number" and isinstance(value, str) and value.isdecimal():
            value = int(value)      # stores from before 3.2 hold text
        if name is None or not _FITS[name](value):
            return False
        if name in ("started_at", "ended_at") and (value := in_utc(value)) is None:
            return False
        setattr(self, name, value)
        return True

    def to_dict(self) -> dict[str, Any]:
        """The stored form: what is known, under the keys the file has."""
        keys = _PRIME_KEYS if self.is_prime else WIRE_KEYS
        stored = {
            key: value for name, key in keys.items()
            if (value := getattr(self, name)) is not None
        }
        return {**self.unread, **stored}

    @classmethod
    def from_archive(cls, stored: Mapping[str, Any]) -> MissionRecord:
        """A mission of the Classic archive's file (mission_archive.py).

        What an older version extracted from the timeline and a value of
        another type are left out. A mission number or an error code of 0 is none.
        """
        known = {
            name: stored[key] for name, key in _ARCHIVE_KEYS.items()
            if stored.get(key) is not None and _FITS[name](stored[key])
        }
        for name in ("number", "error_code"):
            if not known.get(name):
                known.pop(name, None)
        record = cls(id="c_0", **known)
        record.id = f"c_{record.start_ts or record.end_ts or 0}"
        return record

    def to_archive(self) -> dict[str, Any]:
        """The form the Classic archive's file has: what is known."""
        return {
            key: value for name, key in _ARCHIVE_KEYS.items()
            if (value := getattr(self, name)) is not None
        }

    def fill_from(self, other: MissionRecord, *, keep: Iterable[str] = ()) -> bool:
        """Take from `other` what this record does not know, except the
        attributes named in `keep`. Returns whether anything was taken."""
        left = set(keep)
        took = False
        for name in WIRE_KEYS:
            if name in left or getattr(self, name) is not None:
                continue
            value = getattr(other, name)
            if value is not None:
                setattr(self, name, value)
                took = True
        return took


def in_utc(iso: str | None) -> str | None:
    """A time as ISO text in UTC, so that two of them compare as text as well. One without
    a zone is UTC; text that is no time is None.
    """
    if not iso or iso.endswith("+00:00"):
        return iso or None
    try:
        moment = datetime.fromisoformat(iso)
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        return None


def _unix_seconds(iso: str | None) -> int | None:
    try:
        return int(datetime.fromisoformat(iso or "").timestamp())
    except ValueError:
        return None


def read_records(stored: Any) -> list[MissionRecord]:
    """The records of a stored list; what is no record is left out.

    Raises TypeError when it is no list at all."""
    if stored is None:
        return []
    if not isinstance(stored, list):
        raise TypeError(f"the missions are no list but {type(stored).__name__}")
    records: list[MissionRecord] = []
    for entry in stored:
        try:
            records.append(MissionRecord.from_dict(entry))
        except (AttributeError, ValueError) as exc:
            _LOGGER.warning("A stored mission was left out: %s", exc)
    return records


_NOT_STORED = frozenset({"unread", "_read"})

#: The stored key of each attribute. Most are the attribute's own name;
#: the others are the cloud's, under which they were always stored.
_CLOUD_KEYS = {
    "number": "nMssn",
    "cloud_id": "missionId",
    "command": "cmd",
    "run_min": "runM",
    "cloud_duration_min": "durationM",
    "paused_min": "pauseM",
    "cloud_recharge_min": "chrgM",
    "recharge_count": "chrgs",
    "evac_count": "evacs",
    "docked_at_start": "dockedAtStart",
    "wifi_bars": "wlBars",
}
WIRE_KEYS: dict[str, str] = {
    f.name: _CLOUD_KEYS.get(f.name, f.name)
    for f in fields(MissionRecord) if f.name not in _NOT_STORED
}
#: A Prime record was always stored under these.
_PRIME_KEYS: dict[str, str] = {
    **WIRE_KEYS,
    "paused_min": "paused_min",
    "evac_count": "evacuations",
    "docked_at_start": "docked_at_start",
}
ATTRIBUTES: dict[str, str] = {
    key: name for keys in (WIRE_KEYS, _PRIME_KEYS) for name, key in keys.items()
}

#: What the Classic archive keeps of a mission, and the key in its file.
_ARCHIVE_KEYS: dict[str, str] = {
    "number": "nMssn",
    "started_at": "start_ts",
    "ended_at": "end_ts",
    "error_code": "pause_id",
    **{name: _CLOUD_KEYS.get(name, name) for name in (
        "cloud_id", "paused_min", "cloud_recharge_min", "wifi_bars", "pmaps_info", "timeline",
        "docked_at_start", "command",
    )},
    **{
        name: name for name in (
            "duration_min", "run_min", "sqft", "dirt", "wifi_channel", "result",
            "initiator", "recharge_count", "evac_count", "rooms_completed",
            "room_visits",
        )
    },
}


def _text(value: Any) -> bool:
    return isinstance(value, str)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _flag(value: Any) -> bool:
    return isinstance(value, (bool, int))   # Prime's ended_on_dock is 0 or 1


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _mapping(value: Any) -> bool:
    return isinstance(value, dict)


def _list(value: Any) -> bool:
    return isinstance(value, list)


def _anything(_value: Any) -> bool:
    return True


#: By the start of the annotation, the check a stored value has to pass.
_CHECKS: tuple[tuple[str, Callable[[Any], bool]], ...] = (
    ("str", _text), ("bool", _flag), ("int", _number), ("float", _number),
    ("list[str]", _names), ("list", _list), ("dict", _mapping), ("Any", _anything),
)
_FITS: dict[str, Callable[[Any], bool]] = {
    f.name: next(check for start, check in _CHECKS if str(f.type).startswith(start))
    for f in fields(MissionRecord) if f.name not in _NOT_STORED
}
