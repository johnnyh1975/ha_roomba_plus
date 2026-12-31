"""The state the robot reports, for everyone. Imports nothing of the integration, so that nothing goes in circles."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData


def loaded_data(entry: RoombaConfigEntry | None) -> RoombaData | None:
    """The runtime data of this config entry; None while it is not set up
    (setup failed or still runs), or without an entry."""
    return cast("RoombaData | None", getattr(entry, "runtime_data", None))


def roomba_reported_state(roomba: Any) -> dict[str, Any]:
    """What the robot reports. Empty on Prime, and for a message with `"state": null`.

    Always a dict and never an error, so nobody catches one around it.
    """
    if roomba is None:
        return {}
    master = roomba.master_state
    state = master.get("state") if isinstance(master, dict) else None
    reported = state.get("reported") if isinstance(state, dict) else None
    return reported if isinstance(reported, dict) else {}


def merged_top_level(
    entry: RoombaConfigEntry,
    reported: dict[str, Any],
    key: str,
) -> dict[str, Any]:
    """A key of this message, else the last value of it.

    A message has only what changed. For what is read once, as at the start and the end of a mission, an empty value
    would stay wrong for good.
    """
    value = reported.get(key)
    if value:
        return dict(value)
    roomba = entry.runtime_data.roomba
    master = getattr(roomba, "master_state", None) or {}
    return ((master.get("state") or {}).get("reported") or {}).get(key) or {}
