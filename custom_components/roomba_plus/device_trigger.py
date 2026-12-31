"""The triggers of a robot in the automation editor.

Most watch an entity, the others an event of Roomba+.
Why: docs/development/notices.md#a-device-trigger-is-offered-only-where-it-can-fire
"""
from __future__ import annotations

from typing import Any, cast

import logging

import voluptuous as vol

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.components.homeassistant.triggers import state as state_trigger
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_ENTITY_ID,
    CONF_PLATFORM,
    CONF_TYPE,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CONNECTION_TYPE,
    DOMAIN,
    EVENT_HEALTH_CHANGE,
    EVENT_MAP_RETRAIN_COMPLETED,
    EVENT_MAP_RETRAIN_STARTED,
    EVENT_ROOM_COMPLETED,
    HEALTH_BAND_RANK,
    PHASE_LABELS,
)
from .models import ConnectionType

_LOGGER = logging.getLogger(__name__)


TRIGGER_CLEANING_STARTED  = "cleaning_started"
TRIGGER_CLEANING_FINISHED = "cleaning_finished"
TRIGGER_STUCK             = "stuck"
TRIGGER_BIN_FULL          = "bin_full"
#: The robot refuses to start, or a start is held back. Not an error during a mission.
TRIGGER_START_BLOCKED     = "start_blocked"
TRIGGER_DOCKED            = "docked"
TRIGGER_ERROR             = "error"
TRIGGER_ROOM_COMPLETED        = "room_completed"
TRIGGER_MAINTENANCE_DUE       = "maintenance_due"
TRIGGER_HEALTH_SCORE_DROP     = "health_score_drop"
TRIGGER_MAP_RETRAIN_STARTED   = "map_retrain_started"
TRIGGER_MAP_RETRAIN_COMPLETED = "map_retrain_completed"
TRIGGER_FIRMWARE_UPDATED      = "firmware_updated"

TRIGGER_TYPES = {
    TRIGGER_CLEANING_STARTED,
    TRIGGER_CLEANING_FINISHED,
    TRIGGER_STUCK,
    TRIGGER_BIN_FULL,
    TRIGGER_START_BLOCKED,
    TRIGGER_DOCKED,
    TRIGGER_ERROR,
    TRIGGER_ROOM_COMPLETED,
    TRIGGER_MAINTENANCE_DUE,
    TRIGGER_HEALTH_SCORE_DROP,
    TRIGGER_MAP_RETRAIN_STARTED,
    TRIGGER_MAP_RETRAIN_COMPLETED,
    TRIGGER_FIRMWARE_UPDATED,
}

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): vol.In(TRIGGER_TYPES)}
)

# The sensor's own values, not the words shown for them. Going on after a recharge is no start.
# Why: docs/development/notices.md#a-device-trigger-is-offered-only-where-it-can-fire
_CLEANING_PHASES = {PHASE_LABELS["run"]}

# Emptying the bin during a mission is not among them.
_RETURNING_PHASES = {PHASE_LABELS["hmPostMsn"], PHASE_LABELS["hmUsrDock"]}

#: Charging during a mission is a pause.
_DOCKED_PHASE = PHASE_LABELS["charge"]
_STUCK_PHASE  = PHASE_LABELS["stuck"]

# What a mission can end from.
_ACTIVE_PHASES = _CLEANING_PHASES | {PHASE_LABELS["hmMidMsn"]} | _RETURNING_PHASES

_NO_ERROR_STATES = ["unknown", "unavailable"]

#: After a restart nothing has happened.
_RESTART_STATES = ["unavailable", "unknown"]


def _find_entity(
    hass: HomeAssistant, device_id: str, translation_key: str
) -> str | None:
    """The entity with this translation key, or None."""
    ent_reg = er.async_get(hass)
    for entry in er.async_entries_for_device(ent_reg, device_id):
        if entry.domain == DOMAIN or entry.platform == DOMAIN:
            if entry.translation_key == translation_key:
                return entry.entity_id
    return None


#: {trigger: the entities it can watch}. `start_blocked` has two: the robot refuses, or a sensor blocks.
#: Why: docs/development/notices.md#a-device-trigger-is-offered-only-where-it-can-fire
_TRIGGER_ENTITY_KEYS: dict[str, tuple[str, ...]] = {
    TRIGGER_CLEANING_STARTED: ("phase",),
    TRIGGER_CLEANING_FINISHED: ("phase",),
    TRIGGER_STUCK: ("phase",),
    TRIGGER_DOCKED: ("phase",),
    TRIGGER_ERROR: ("error",),
    TRIGGER_BIN_FULL: ("bin_full",),
    TRIGGER_START_BLOCKED: ("prime_start_blocked", "start_blocked"),
    TRIGGER_MAINTENANCE_DUE: ("maintenance_due",),
    TRIGGER_FIRMWARE_UPDATED: ("firmware_updated",),
    # This sensor fires the event.
    TRIGGER_HEALTH_SCORE_DROP: ("integration_health",),
}

_CLASSIC_ONLY_EVENT_TRIGGERS = frozenset({
    TRIGGER_MAP_RETRAIN_STARTED,
    TRIGGER_MAP_RETRAIN_COMPLETED,
})


def _find_entities(
    hass: HomeAssistant, device_id: str, translation_keys: tuple[str, ...]
) -> list[str]:
    """All entities with one of these keys."""
    found = (_find_entity(hass, device_id, key) for key in translation_keys)
    return [entity_id for entity_id in found if entity_id]


def _device_is_classic(hass: HomeAssistant, device_id: str) -> bool:
    """Whether it is a Classic robot, also when it is not set up. Yes if the entry is not found."""
    entry_id = _entry_id_for_device(hass, device_id)
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    if entry is None:
        return True
    return entry.data.get(CONF_CONNECTION_TYPE) != ConnectionType.CLOUD_ONLY.value


def _trigger_can_fire(hass: HomeAssistant, device_id: str, trigger_type: str) -> bool:
    """Whether this robot has what the trigger watches."""
    keys = _TRIGGER_ENTITY_KEYS.get(trigger_type)
    if keys is not None:
        return bool(_find_entities(hass, device_id, keys))
    if trigger_type in _CLASSIC_ONLY_EVENT_TRIGGERS:
        return _device_is_classic(hass, device_id)
    return True


def _entry_id_for_device(hass: HomeAssistant, device_id: str) -> str | None:
    """The entry of the device, to know the events of this robot.

    Newer versions of Home Assistant have `config_entry_id`; the older attributes go in 2027.10.
    """
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get(device_id)
    if device is None:
        return None
    if entry_id := getattr(device, "config_entry_id", None):
        return cast(str, entry_id)
    if device.primary_config_entry:
        return device.primary_config_entry
    for entry_id in device.config_entries:
        return entry_id
    return None


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, Any]]:
    """The triggers of this robot."""
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get(device_id)
    if device is None:
        return []

    if not any(ident[0] == DOMAIN for ident in device.identifiers):
        return []

    base = {
        CONF_PLATFORM: "device",
        CONF_DOMAIN: DOMAIN,
        CONF_DEVICE_ID: device_id,
    }
    offered = (
        TRIGGER_CLEANING_STARTED,
        TRIGGER_CLEANING_FINISHED,
        TRIGGER_STUCK,
        TRIGGER_BIN_FULL,
        TRIGGER_START_BLOCKED,
        TRIGGER_DOCKED,
        TRIGGER_ERROR,
        TRIGGER_ROOM_COMPLETED,
        TRIGGER_MAINTENANCE_DUE,
        TRIGGER_HEALTH_SCORE_DROP,
        TRIGGER_MAP_RETRAIN_STARTED,
        TRIGGER_MAP_RETRAIN_COMPLETED,
        TRIGGER_FIRMWARE_UPDATED,
    )
    # Why: docs/development/notices.md#a-device-trigger-is-offered-only-where-it-can-fire
    return [
        {**base, CONF_TYPE: trigger_type}
        for trigger_type in offered
        if _trigger_can_fire(hass, device_id, trigger_type)
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach it. Returns the way to detach it."""
    trigger_type = config[CONF_TYPE]
    device_id = config[CONF_DEVICE_ID]

    if trigger_type == TRIGGER_CLEANING_STARTED:
        entity_id = _find_entity(hass, device_id, "phase")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": sorted(_CLEANING_PHASES),
                "not_from": [
                    PHASE_LABELS["hmMidMsn"], "charging_mid_mission", PHASE_LABELS["evac"],
                    *_RESTART_STATES,
                ],
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_CLEANING_FINISHED:
        entity_id = _find_entity(hass, device_id, "phase")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                # A Clean Base empties after docking, and a mission can end during a recharge.
                "from": sorted(
                    _ACTIVE_PHASES | {PHASE_LABELS["evac"], "charging_mid_mission"}
                ),
                "to": _DOCKED_PHASE,
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_STUCK:
        entity_id = _find_entity(hass, device_id, "phase")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": _STUCK_PHASE,
                "not_from": _RESTART_STATES,
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_START_BLOCKED:
        entity_ids = _find_entities(
            hass, device_id, _TRIGGER_ENTITY_KEYS[TRIGGER_START_BLOCKED]
        )
        if not entity_ids:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_ids,
                "to": "on",
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_BIN_FULL:
        entity_id = _find_entity(hass, device_id, "bin_full")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": "on",
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_DOCKED:
        entity_id = _find_entity(hass, device_id, "phase")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": _DOCKED_PHASE,
                # Not from `idle`: a full robot goes to 99 % and charges again.
                "not_from": [*_RESTART_STATES, "idle"],
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_ERROR:
        entity_id = _find_entity(hass, device_id, "error")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "not_to": _NO_ERROR_STATES,
                "not_from": ["unavailable"],
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_MAINTENANCE_DUE:
        entity_id = _find_entity(hass, device_id, "maintenance_due")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": "on",
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_FIRMWARE_UPDATED:
        entity_id = _find_entity(hass, device_id, "firmware_updated")
        if not entity_id:
            return lambda: None
        state_config = state_trigger.TRIGGER_STATE_SCHEMA(
            {
                CONF_PLATFORM: "state",
                CONF_ENTITY_ID: entity_id,
                "to": "on",
            }
        )
        return await state_trigger.async_attach_trigger(
            hass, state_config, action, trigger_info, platform_type="device"
        )

    if trigger_type in (
        TRIGGER_ROOM_COMPLETED,
        TRIGGER_MAP_RETRAIN_STARTED,
        TRIGGER_MAP_RETRAIN_COMPLETED,
    ):
        # Events of this entry only.
        entry_id = _entry_id_for_device(hass, device_id)
        if not entry_id:
            return lambda: None
        # A stored automation can name a kind that is gone.
        event_type = {
            TRIGGER_ROOM_COMPLETED: EVENT_ROOM_COMPLETED,
            TRIGGER_MAP_RETRAIN_STARTED: EVENT_MAP_RETRAIN_STARTED,
            TRIGGER_MAP_RETRAIN_COMPLETED: EVENT_MAP_RETRAIN_COMPLETED,
        }.get(trigger_type)
        if event_type is None:   # unreachable: the three keys are the branch
            return lambda: None
        event_config = event_trigger.TRIGGER_SCHEMA(
            {
                CONF_PLATFORM: "event",
                "event_type": event_type,
                "event_data": {"entry_id": entry_id},
            }
        )
        return await event_trigger.async_attach_trigger(
            hass, event_config, action, trigger_info, platform_type="device"
        )

    if trigger_type == TRIGGER_HEALTH_SCORE_DROP:
        # A listener of its own: only when it gets worse, which the event trigger cannot ask.
        entry_id = _entry_id_for_device(hass, device_id)
        if not entry_id:
            return lambda: None

        from homeassistant.core import HassJob


        trigger_data = trigger_info["trigger_data"]
        job = HassJob(action, f"health_score_drop device trigger {trigger_info}")

        @callback
        def _handle_health_change(event: Event) -> None:
            if event.data.get("entry_id") != entry_id:
                return
            new_rank = HEALTH_BAND_RANK.get(event.data.get("band", ""), -1)
            old_rank = HEALTH_BAND_RANK.get(event.data.get("previous_band", ""), -1)
            if new_rank >= old_rank:
                return  # not a drop — same band, or improved
            hass.async_run_hass_job(
                job,
                {
                    "trigger": {
                        **trigger_data,
                        "platform": "device",
                        "event": event,
                        "description": f"event '{event.event_type}'",
                    }
                },
                event.context,
            )

        return hass.bus.async_listen(EVENT_HEALTH_CHANGE, _handle_health_change)

    # A kind nobody knows: say so.
    _LOGGER.warning(
        "roomba_plus: automation uses unknown trigger type %r -- "
        "it will never fire. Recreate the trigger.",
        trigger_type,
    )
    return lambda: None
