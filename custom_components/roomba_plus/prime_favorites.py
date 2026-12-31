"""The favorites of a Prime robot. Imports neither the coordinator nor the buttons, which need it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .structural_failures import record_failure, record_success
from .robot_log import robot_logger
from .prime_rest import prime_rest

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)


def _raw_favorite_is_for(favorite: dict[str, Any], blid: str) -> bool:
    """Whether it is for this robot, from the unread dict. As `_favorite_is_for`."""
    attributed = [
        str(command.get("robot_id") or "")
        for command in (favorite.get("commanddefs")
                        or favorite.get("command_defs") or [])
        if isinstance(command, dict)
    ]
    attributed = [value for value in attributed if value]
    if not attributed:
        return True
    return blid in attributed


#: {entry id: (unusable, all)} of the last warning.
_UNUSABLE_WARNED: dict[str, tuple[int, int]] = {}


def _is_internal_favorite_name(name: str) -> bool:
    """Whether the firmware made the name: those begin with an underscore, which the app does not allow."""
    return name.startswith("_")


def _favorite_is_for(favorite: Any, blid: str) -> bool:
    """Whether it is for this robot. The cloud sends those of the whole account.

    Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
    """
    commands = getattr(favorite, "command_defs", None) or []
    attributed = [
        str(getattr(command, "asset_id", "") or "")
        for command in commands
    ]
    attributed = [value for value in attributed if value]
    if not attributed:
        return True
    return blid in attributed


async def async_favorites_attribute(
    config_entry: RoombaConfigEntry,
) -> list[dict[str, Any]]:
    """[{id, name}] for the attributes of the vacuum. By the id an automation survives a new name."""
    rest = prime_rest(config_entry.runtime_data)
    if rest is None:
        return []
    try:
        favorites = await rest.get_favorites()
        record_success("favourite list")
    except Exception:  # noqa: BLE001
        # Not silent: an empty list would look like an empty account.
        record_failure("favourite list", "reading favourites")
        _LOGGER.debug("roomba_plus: could not read favorites", exc_info=True)
        return []

    kept: list[dict[str, Any]] = []
    unusable = 0
    expected: dict[str, int] = {}
    for f in favorites or []:
        name = getattr(f, "name", "") or ""
        if not getattr(f, "favorite_id", None):
            unusable += 1
            continue
        reason = (
            "deleted" if getattr(f, "is_deleted", False)
            else "hidden" if getattr(f, "is_hidden", False)
            else "internal" if _is_internal_favorite_name(name)
            else "other robot" if not _favorite_is_for(f, config_entry.runtime_data.blid)
            else None
        )
        if reason is not None:
            expected[reason] = expected.get(reason, 0) + 1
            continue
        kept.append({"id": str(f.favorite_id), "name": name})

    # A warning only for one without id, and once per count. Deleted, hidden and other robots' ones are
    # left out on purpose.
    total = len(favorites or [])
    if expected:
        _LOGGER.debug(
            "Roomba+ Prime: favourites not offered here, as intended: %s",
            ", ".join(f"{count} {why}" for why, count in sorted(expected.items())),
        )
    entry_id = getattr(config_entry, "entry_id", "")
    if unusable and _UNUSABLE_WARNED.get(entry_id) != (unusable, total):
        robot_logger(_LOGGER, config_entry).warning(
            "Roomba+ Prime: %d of %d favourite(s) carry no usable id and were "
            "not offered as buttons. Enable debug logging for roombapy_prime "
            "to see which",
            unusable,
            total,
        )
    _UNUSABLE_WARNED[entry_id] = (unusable, total)
    return kept
