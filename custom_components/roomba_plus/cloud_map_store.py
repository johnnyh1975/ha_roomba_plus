"""The rooms and maps of a Classic robot's iRobot account, kept locally, so that a
restart while the cloud cannot be reached still has rooms.

Holds what the cloud said last, with the time: maps, rooms, versions, favourites
and the floor plan. Not the history (the mission store has it), part counters or
automations: old ones would pass for current ones. Removed with the entry, or when
it has no account any more.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_cloud_maps"

#: Home Assistant's own file version: stays 1, see outline_store.py.
_HA_STORE_VERSION = 1

#: Ours. Another version is ignored and written anew with the next read.
PAYLOAD_VERSION = 1


@dataclass(frozen=True)
class StoredMaps:
    """What the cloud said about the maps, and when."""

    read_at: datetime
    pmaps: list[dict[str, Any]]
    favorites: list[dict[str, Any]]
    umf: dict[str, Any]


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")


def _records(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def parse(raw: Any, blid: str) -> StoredMaps | None:
    """A stored payload, or None when it is not usable: another version,
    another robot's, no time, or no maps."""
    if not isinstance(raw, dict) or raw.get("version") != PAYLOAD_VERSION:
        return None
    if raw.get("blid") != blid:
        return None
    read_at = raw.get("read_at")
    when = dt_util.parse_datetime(read_at) if isinstance(read_at, str) else None
    pmaps = _records(raw.get("pmaps"))
    if when is None or when.tzinfo is None or not pmaps:
        return None
    umf = raw.get("umf")
    return StoredMaps(
        read_at=when,
        pmaps=pmaps,
        favorites=_records(raw.get("favorites")),
        umf=umf if isinstance(umf, dict) else {},
    )


async def async_load(hass: HomeAssistant, entry_id: str, blid: str) -> StoredMaps | None:
    """The maps stored for this entry, or None. Never raises: without
    them the entry starts as one that has never reached the cloud."""
    try:
        raw = await _store(hass, entry_id).async_load()
    except Exception:  # noqa: BLE001 -- an unreadable file is no maps
        _LOGGER.warning(
            "Roomba+ cloud: the stored rooms and maps could not be read; they "
            "come from the cloud again", exc_info=True,
        )
        return None
    return parse(raw, blid)


async def async_save(
    hass: HomeAssistant, entry_id: str, blid: str, data: dict[str, Any], read_at: datetime,
) -> None:
    """Keep what this refresh read. Never raises: a full disk must not
    make a good refresh a failed one."""
    try:
        await _store(hass, entry_id).async_save({
            "version": PAYLOAD_VERSION,
            "blid": blid,
            "read_at": read_at.isoformat(),
            "pmaps": data.get("pmaps") or [],
            "favorites": data.get("favorites") or [],
            "umf": data.get("umf") or {},
        })
    except Exception:  # noqa: BLE001
        _LOGGER.warning(
            "Roomba+ cloud: the rooms and maps could not be stored; a restart "
            "without the cloud starts from the last stored ones", exc_info=True,
        )


async def async_remove(hass: HomeAssistant, entry_id: str) -> None:
    """Forget the stored maps: the entry has no account any more."""
    try:
        await _store(hass, entry_id).async_remove()
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Roomba+ cloud: stored maps could not be removed", exc_info=True)
