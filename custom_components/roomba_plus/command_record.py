"""What Roomba+ has sent, the last few, for the diagnostics.

Why: docs/development/diagnostics.md#what-it-knows-from-before
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from .expected_errors import log_unexpected
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Enough to see a pattern, short enough to read at a glance.
MAX_ENTRIES = 12

_KEEP = (
    "command", "pmap_id", "p2map_id", "user_pmapv_id", "map_id",
    "regions", "region_ids", "ordered", "initiator", "favorite_id",
)


def _summarise(payload: Any) -> dict[str, Any]:
    """What tells the command, by a list of allowed fields: a new one cannot bring a password in."""
    if not isinstance(payload, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _KEEP:
        if key not in payload:
            continue
        value = payload[key]
        if key in ("regions", "region_ids") and isinstance(value, list):
            out[key] = [
                r.get("region_id") if isinstance(r, dict) else r
                for r in value
            ]
            # A room and a zone can have the same number.
            types = [r.get("type") for r in value if isinstance(r, dict)]
            if any(types):
                out["region_types"] = types
        else:
            out[key] = value
    return out


def record_command(
    entry: RoombaConfigEntry | None, verb: str, payload: Any = None, *, ok: bool | None = None
) -> None:
    """Note one outgoing command. Never raises."""
    try:
        data = loaded_data(entry)
        log = data.sent_commands if data is not None else None
        if log is None:
            return
        log.append({
            "at": time.time(),
            "verb": verb,
            "ok": ok,
            "payload": _summarise(payload),
        })
        # Ring: keep the newest, drop from the front.
        del log[:-MAX_ENTRIES]
    except Exception:  # noqa: BLE001
        # A diagnostic aid must never be the reason a command fails.
        log_unexpected(_LOGGER, "Roomba+: the command %s was not noted", verb)
