"""Service actions registered once, refusing targets that are not loaded.

QUALITY SCALE, action-setup. Services used to be registered when an entry
loaded and removed when the last one unloaded, so an automation calling
one could not even be validated while the integration was down. They are
now registered in `async_setup` and exist for the whole run.

That moves a check into the handlers: a call can now name a robot whose
config entry is not loaded — disabled, failed to set up, still retrying.
Its `runtime_data` does not exist then, and every handler reaches for it.
Rather than add the same test to fifteen inline entry lookups — the twin
pattern the architecture review kept finding — every handler is wrapped
once, here, at registration. The wrapper refuses the call with a
translated ServiceValidationError before the handler runs.

Targets that are not Roomba+ entities, or not found at all, are left to
the handlers, which already reject them with their own messages.
"""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable, Coroutine
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.exceptions import ServiceValidationError
import voluptuous as vol
from homeassistant.helpers import config_validation as cv, entity_registry as er

# Where Home Assistant keeps the target resolution moved in 2025.8 (to
# helpers.target, taking a TargetSelection instead of the call).
try:
    _TARGET_HELPERS: Any = importlib.import_module("homeassistant.helpers.target")
except ImportError:
    _TARGET_HELPERS = None
_SERVICE_HELPERS: Any = importlib.import_module("homeassistant.helpers.service")

from .const import DOMAIN

Handler = Callable[[ServiceCall], Coroutine[Any, Any, ServiceResponse]]

#: The robot of an action that acts on one, as its target (4.8-4). A
#: target arrives as a list, the field `entity_id` it replaces as a
#: string; both are taken until 5.0, and the handler gets the one id.
ONE_ROBOT = vol.All(
    cv.entity_ids,
    vol.Length(min=1, max=1, msg="target exactly one Roomba+ vacuum"),
    lambda ids: ids[0],
)


def _entity_ids(call: ServiceCall) -> list[str]:
    raw = call.data.get("entity_id")
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [e for e in raw if isinstance(e, str)]
    return []


def raise_if_target_not_loaded(hass: HomeAssistant, call: ServiceCall) -> None:
    """Refuse a call aimed at a Roomba+ robot whose entry is not loaded."""
    ent_reg = er.async_get(hass)
    for entity_id in _entity_ids(call):
        reg_entry = ent_reg.async_get(entity_id)
        if reg_entry is None or reg_entry.config_entry_id is None:
            continue  # the handler reports unknown entities itself
        entry = hass.config_entries.async_get_entry(reg_entry.config_entry_id)
        if entry is None or entry.domain != DOMAIN:
            continue
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                f"{call.service}: the Roomba+ entry for {entity_id} is not "
                f"loaded ({entry.state.value})",
                translation_domain=DOMAIN,
                translation_key="entry_not_loaded",
                translation_placeholders={"entity_id": entity_id},
            )


def guarded(handler: Handler) -> Handler:
    """Wrap a service handler with the loaded-entry check."""

    @functools.wraps(handler)
    async def _wrapper(call: ServiceCall) -> ServiceResponse:
        raise_if_target_not_loaded(call.hass, call)
        return await handler(call)

    return _wrapper


#: What a device, area, floor or label stands for, per action (4.8-4,
#: review C4): the robot, or for these two its schedule's switch.
_TARGET_DOMAIN = {"update_schedule": "switch", "delete_schedule": "switch"}
_INDIRECT_KEYS = ("device_id", "area_id", "floor_id", "label_id")


def _referenced(hass: HomeAssistant, call: ServiceCall) -> set[str]:
    if _TARGET_HELPERS is not None and hasattr(_TARGET_HELPERS, "TargetSelection"):
        selected = _TARGET_HELPERS.async_extract_referenced_entity_ids(
            hass, _TARGET_HELPERS.TargetSelection(dict(call.data))
        )
    else:
        selected = _SERVICE_HELPERS.async_extract_referenced_entity_ids(hass, call)
    return set(selected.referenced) | set(selected.indirectly_referenced)


def resolve_target(hass: HomeAssistant, call: ServiceCall, domain: str) -> list[str]:
    """The entity ids a target names: given ones as they are, and of a
    device, area, floor or label the Roomba+ entities of `domain`."""
    ent_reg = er.async_get(hass)
    named = set(_entity_ids(call))
    found = {
        entity_id for entity_id in _referenced(hass, call) - named
        if entity_id.split(".", 1)[0] == domain
        and (entry := ent_reg.async_get(entity_id)) is not None
        and entry.platform == DOMAIN
    }
    return sorted(named | found)


def one_target(schema: vol.Schema, service: str, handler: Handler) -> Handler:
    """An action whose target is one robot (or one schedule switch).

    A target from the action editor can be a device, an area, a floor
    or a label, and Home Assistant hands it on as it is to an action
    that is not an entity service. Its schema asked for `entity_id`
    and refused the rest, so choosing the robot's device failed
    (review 4.8, C4). The target is resolved first, then the action's
    own schema checks the call.
    """
    domain = _TARGET_DOMAIN.get(service, "vacuum")

    @functools.wraps(handler)
    async def _wrapper(call: ServiceCall) -> ServiceResponse:
        data = dict(call.data)
        if any(key in data for key in _INDIRECT_KEYS) or isinstance(data.get("entity_id"), list):
            targets = resolve_target(call.hass, call, domain)
            if len(targets) != 1 and domain == "switch":
                raise ServiceValidationError(
                    f"{service}: choose exactly one Roomba+ schedule switch, not {len(targets)}",
                    translation_domain=DOMAIN,
                    translation_key="target_one_schedule",
                    translation_placeholders={"count": str(len(targets))},
                )
            if len(targets) != 1:
                raise ServiceValidationError(
                    f"{service}: choose exactly one Roomba+ robot, not {len(targets)}",
                    translation_domain=DOMAIN,
                    translation_key="target_one_robot",
                    translation_placeholders={"count": str(len(targets))},
                )
            for key in _INDIRECT_KEYS:
                data.pop(key, None)
            data["entity_id"] = targets[0]
        resolved = ServiceCall(
            call.hass, call.domain, call.service, schema(data), call.context,
            call.return_response,
        )
        return await handler(resolved)

    return _wrapper


#: What the registry checks of a one-target action before its own
#: schema runs in the wrapper: the target's fields, everything else
#: passed on.
_TARGET_FIELDS = vol.Schema(dict(cv.TARGET_SERVICE_FIELDS), extra=vol.ALLOW_EXTRA)


def register(
    hass: HomeAssistant, domain: str, service: str, handler: Handler, **kwargs: Any
) -> None:
    """`hass.services.async_register`, with the handler guarded; an
    action whose schema takes one robot (ONE_ROBOT) takes any target."""
    schema = kwargs.get("schema")
    if isinstance(schema, vol.Schema) and any(
        str(key) == "entity_id" and schema.schema[key] is ONE_ROBOT for key in schema.schema
    ):
        kwargs["schema"] = _TARGET_FIELDS
        hass.services.async_register(
            domain, service, one_target(schema, service, guarded(handler)), **kwargs
        )
        return
    hass.services.async_register(domain, service, guarded(handler), **kwargs)
