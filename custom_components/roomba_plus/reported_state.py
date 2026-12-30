"""A config entry's runtime data and the robot's reported state (4.6.13).

A LEAF MODULE. `roomba_reported_state` used to live in `__init__.py`, and sixteen
modules imported it from the package -- which made the package the hub
of an import cycle through 33 modules (independent review, 28.11.).
Here it imports nothing from the integration, so every module can use
it without depending on the package. `__init__` still re-exports it for
anything that reads it from there.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .models import RoombaConfigEntry, RoombaData


def loaded_data(entry: RoombaConfigEntry | None) -> RoombaData | None:
    """The runtime data of this config entry; None while it is not set up
    (setup failed or still runs), or without an entry."""
    return cast("RoombaData | None", getattr(entry, "runtime_data", None))


def roomba_reported_state(roomba: Any) -> dict[str, Any]:
    """Return the 'reported' sub-dict from master_state.

    Uses ``or {}`` rather than a dict default so that an explicit JSON null
    (``{"state": null}``) — which a sparse or initial MQTT frame can produce —
    is coerced to an empty dict instead of raising AttributeError. A dict
    default (``.get("state", {})``) only guards against a *missing* key, not a
    present-but-null value.

    NEW (V4/Prime): roomba is None for CLOUD_ONLY entries -- returns {}
    rather than crashing, same reasoning as RoombaData.roomba_reported_state()
    (models.py): honest "no data available", not a fabricated guess. Every
    one of this function's 59+ call sites across the integration goes
    through here, so this single guard is what keeps all of them safe for
    a Prime entity without touching each call site individually.
    """
    if roomba is None:
        return {}
    return (roomba.master_state.get("state") or {}).get("reported") or {}


def merged_top_level(
    entry: RoombaConfigEntry,
    reported: dict[str, Any],
    key: str,
) -> dict[str, Any]:
    """Return reported[key], falling back to the cached master_state's
    same key when this message's `reported` doesn't carry it at all.

    MQTT messages are deltas — a message that updates cleanMissionStatus
    (e.g. a phase transition) is not guaranteed to also carry bbrun,
    runtimeStats, bbchg3, pose, or lastCommand, since those are separate
    top-level keys. Reading reported.get(key, {}) directly on exactly the
    message that triggered a phase-transition handler silently substitutes
    an empty/zero default for the robot's actual last-known value.

    Harmless for "this round only" reads that get a fresh chance on the
    next message. Wrong for BASELINE/SNAPSHOT reads — nStuck-at-start,
    zone names captured at mission start, or per-mission analytics
    recorded exactly once at mission end — where a wrong default becomes
    a permanent, never-self-correcting error (e.g. a clean mission
    misclassified as stuck_and_resumed because nStuck's baseline was
    wrongly read as 0 instead of the robot's true lifetime count).
    """
    value = reported.get(key)
    if value:
        return dict(value)
    roomba = entry.runtime_data.roomba
    master = getattr(roomba, "master_state", None) or {}
    return ((master.get("state") or {}).get("reported") or {}).get(key) or {}
