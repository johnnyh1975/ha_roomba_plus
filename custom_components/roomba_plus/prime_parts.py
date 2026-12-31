"""Which parts of a Prime robot are due, and what they are. Imports nothing of Home Assistant."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from .reported_state import loaded_data

if TYPE_CHECKING:
    from .models import RoombaConfigEntry


#: {part: what the dock has to be able to do}, from the app.
_PART_REQUIRES_DOCK_CAP: dict[str, str] = {
    "147": "evac",   # dust bag -- needs an evacuating dock
    "202": "pw",     # pad wash cleaning
    "212": "pw",     # pad wash replacement
}


def parts_the_robot_cannot_have(config_entry: RoombaConfigEntry) -> set[str]:
    """Parts the dock says it cannot have. A missing answer is no "no"."""
    data = loaded_data(config_entry)
    coordinator = data.prime_status_coordinator if data is not None else None
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        return set()
    caps: dict[str, Any] = {}
    for body in shadows.values():
        dock = body.get("dock") if isinstance(body, dict) else None
        if isinstance(dock, dict) and isinstance(dock.get("cap"), dict):
            caps.update(dock["cap"])
    if not caps:
        return set()
    return {
        part_id
        for part_id, flag in _PART_REQUIRES_DOCK_CAP.items()
        if caps.get(flag) == 0
    }


def needs_attention(part: Any) -> bool:
    """Whether the part is due.

    Why: docs/development/maintenance.md#zero-means-two-things
    """
    category = str(getattr(part, "counter_category", "") or "").lower()
    if category == "maintenance":
        return False
    remaining = getattr(part, "count_remaining", None)
    return isinstance(remaining, (int, float)) and remaining <= 0


def prime_parts_due(config_entry: RoombaConfigEntry) -> list[str]:
    """The ids of the parts that are due, sorted. For everyone who asks."""
    data = loaded_data(config_entry)
    coordinator = data.prime_parts_coordinator if data is not None else None
    parts = coordinator.data if coordinator is not None else None
    if not isinstance(parts, dict):
        return []
    absent = parts_the_robot_cannot_have(config_entry)
    return sorted(
        str(part_id)
        for part_id, part in parts.items()
        if str(part_id) not in absent and needs_attention(part)
    )


#: The app's own words, in its order: the first that is in the name counts.
PRIME_ROLE_KEYWORDS: tuple[str, ...] = (
    "mop_washing_system",
    "dock_washing_system",
    "main_brush",
    "side_brush",
    "detergent",
    "filter",
    "pad",
    "bag",
    "roller",
    "sensor",
)

#: Compared with the app, so they come before the name. Nobody has found 202 and 212 there.
#: Why: docs/development/maintenance.md#a-prime-robots-parts-count-themselves
_PRIME_NUMERIC_ROLES: dict[str, str] = {
    "67": "side_brush",
    "69": "main_brush",
    "71": "main_brush",
    "68": "filter",
    "72": "filter",
    "147": "bag",
    "148": "pad",
    "149": "pad",
    "213": "sensor",
}


def _name_key(text: Any) -> str:
    """"Main Brush" and "main-brush" as "main_brush"."""
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def prime_part_role(part_id: Any, part_name: Any = None) -> str | None:
    """What the part is: by its known id, else by the words in its id, then in its name. None if unknown."""
    pid = str(part_id or "").strip()
    if pid in _PRIME_NUMERIC_ROLES:
        return _PRIME_NUMERIC_ROLES[pid]
    for text in (pid, part_name):
        key = _name_key(text)
        if not key:
            continue
        for keyword in PRIME_ROLE_KEYWORDS:
            if keyword in key:
                return keyword
    return None


def part_count_in_display_unit(part: Any, count: int | None) -> int | None:
    """The count in the unit that is shown: minutes as hours. For everyone who shows one."""
    if count is None:
        return None
    if (getattr(part, "count_type", "") or "").lower() == "minutes":
        return round(count / 60)
    return count
