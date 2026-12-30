"""Dirt against outside sensors on Prime (4.8-10).

The pairing itself lives in RobotProfileStore: a snapshot of the chosen
sensors when a mission starts, paired with the mission's dirt detects
once its record is in. Classic takes the snapshot on its MQTT thread
(callbacks.py) and pairs after the cloud merge. These are the two halves
for Prime, which sees the start in its status coordinator and the record
in its mission sync, both on the event loop.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from .mission_record import MissionRecord
from .const import CONF_CORRELATION_ENTITIES
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)


def _profile_store(entry: RoombaConfigEntry) -> Any:
    data = loaded_data(entry)
    return data.robot_profile_store if data is not None else None


def capture_snapshot(hass: HomeAssistant, entry: Any) -> None:
    """Keep the chosen sensors' values at the start of a mission."""
    entity_ids = entry.options.get(CONF_CORRELATION_ENTITIES) or []
    store = _profile_store(entry)
    if not isinstance(entity_ids, (list, tuple)) or not entity_ids or store is None:
        return
    values: dict[str, float] = {}
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        if state is None:
            continue
        try:
            values[entity_id] = float(state.state)
        except (TypeError, ValueError):
            continue
    if not values:
        return
    store.record_correlation_snapshot(values, time.time())
    entry.async_create_task(
        hass, _async_save(hass, entry, store), name="roomba_plus_corr_snapshot_save",
    )


def pair_with_record(entry: Any, record: MissionRecord) -> bool:
    """Pair the snapshot with a stored mission's dirt detects.

    True when samples were added; the caller saves the profile store.
    """
    store = _profile_store(entry)
    dirt = record.dirt
    if store is None or dirt is None:
        return False
    return bool(store.finalize_correlation(record.started_at, float(dirt)))


async def _async_save(hass: HomeAssistant, entry: Any, store: Any) -> None:
    try:
        await store.async_save(hass, entry.entry_id)
    except Exception:  # noqa: BLE001 -- a lost snapshot only delays the statistic
        _LOGGER.debug("roomba_plus: could not save the correlation snapshot", exc_info=True)
