"""Mission records for tests, through the entry stored records take."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
from custom_components.roomba_plus.mission_archive import MissionArchive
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


def archived(stored: Any) -> Any:
    """`stored` as the Classic archive reads it from its file."""
    return MissionRecord.from_archive(stored) if isinstance(stored, Mapping) else stored


def archive_of(stored: Iterable[Any], *, loaded: bool = True) -> MissionArchive:
    """An archive of these missions, given oldest first in the file's form."""
    archive = MissionArchive(archived(entry) for entry in stored)
    archive._initial_load_done = loaded
    return archive


def cloud_with_maps(*pmap_ids: str) -> IrobotCloudCoordinator:
    """A cloud coordinator that knows these maps, the last the active one.
    Each has a region "1" of its own."""
    cloud = IrobotCloudCoordinator(
        MagicMock(), MagicMock(), "0123456789ABCDEF", "user@example.com", "", has_pmaps=True,
    )
    cloud.data = {"pmaps": [
        {"active_pmapv_details": {
            "active_pmapv": {"pmap_id": pmap_id, "last_user_pmapv_id": f"26010{n}T000000"},
            "regions": [{"id": "1", "name": f"Room on {pmap_id}"}],
        }} for n, pmap_id in enumerate(pmap_ids, 1)
    ]}
    return cloud
