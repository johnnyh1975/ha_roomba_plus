"""Removes entities of things the robot no longer has.

Why: docs/development/home-assistant.md#an-entity-goes-only-when-a-list-arrived-without-it
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import MAINTENANCE_DIAGNOSTIC_KEYS

_LOGGER = logging.getLogger(__name__)


@callback
def async_remove_stale_entities(
    hass: HomeAssistant,
    config_entry: Any,
    *,
    prefix: str,
    live_unique_ids: set[str],
) -> int:
    """Remove the entities under `prefix` that are not in the list. How many.

    None for an empty list.
    Why: docs/development/home-assistant.md#an-entity-goes-only-when-a-list-arrived-without-it
    """
    if not live_unique_ids:
        return 0

    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(
        registry, config_entry.entry_id
    )

    removed = 0
    for entry in entries:
        unique_id = entry.unique_id or ""
        if prefix not in unique_id:
            continue
        if unique_id in live_unique_ids:
            continue
        _LOGGER.debug(
            "roomba_plus: removing %s -- %r is no longer reported",
            entry.entity_id, unique_id,
        )
        registry.async_remove(entry.entity_id)
        removed += 1

    if removed:
        _LOGGER.info(
            "roomba_plus: removed %d stale %s entit%s",
            removed, prefix.strip("_"), "y" if removed == 1 else "ies",
        )
    return removed


@callback
def async_remove_entities_by_suffix(
    hass: HomeAssistant,
    config_entry: Any,
    suffixes: dict[str, str],
    reason: str,
) -> int:
    """Remove entities whose id ends in the suffix, {domain: suffix}. The caller knows that the
    robot does not have them, from data that arrived.
    """
    registry = er.async_get(hass)
    removed = 0
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        suffix = suffixes.get(entry.domain)
        if suffix and (entry.unique_id or "").endswith(f"_{suffix}"):
            _LOGGER.info("roomba_plus: removing %s -- %s", entry.entity_id, reason)
            registry.async_remove(entry.entity_id)
            removed += 1
    return removed


@callback
def async_remove_prime_only_entities(hass: HomeAssistant, config_entry: Any) -> int:
    """Remove the entities only a Prime entry has, when it changes to the local connection.

    They have `_prime_` in the id. The others stay the same, with name and history. How many.
    """
    blid = str((getattr(config_entry, "data", None) or {}).get("blid") or "")
    if not blid:
        return 0
    prefix = f"roomba_plus_{blid}_prime_"
    registry = er.async_get(hass)
    removed = 0
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        if (entry.unique_id or "").startswith(prefix):
            _LOGGER.info(
                "roomba_plus: removing %s -- the robot moved to the local connection",
                entry.entity_id,
            )
            registry.async_remove(entry.entity_id)
            removed += 1
    return removed


@callback
def async_set_maintenance_diagnostics_hidden(
    hass: HomeAssistant, config_entry: Any, hidden: bool,
) -> int:
    """Switch the maintenance diagnostics off or on. How many changed.

    What the user switched off stays off.
    """
    suffixes = tuple(f"_{key}" for key in MAINTENANCE_DIAGNOSTIC_KEYS)
    registry = er.async_get(hass)
    changed = 0
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        unique_id = entry.unique_id if isinstance(entry.unique_id, str) else ""
        if entry.domain != "sensor" or not unique_id.endswith(suffixes):
            continue
        if hidden and entry.disabled_by is None:
            registry.async_update_entity(
                entry.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION,
            )
            changed += 1
        elif not hidden and entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
            registry.async_update_entity(entry.entity_id, disabled_by=None)
            changed += 1
    return changed
