"""Mission records for tests, through the entry stored records take."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from custom_components.roomba_plus.mission_record import MissionRecord


def record_of(stored: Any) -> Any:
    """`stored` as Home Assistant reads it from its file: a MissionRecord.
    One without an id gets a placeholder; a record or None stays itself."""
    if not isinstance(stored, Mapping):
        return stored
    return MissionRecord.from_dict({"id": "m_0", **stored})


def records_of(stored: Iterable[Any]) -> list[Any]:
    """`record_of()` for each."""
    return [record_of(entry) for entry in stored]


def iso(ts: float) -> str:
    """A Unix time as a record holds it."""
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()
