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

A target that is not there, or belongs to another integration, is refused
here too: several handlers skipped the first in silence and failed with a
raw AttributeError on the second.
"""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable, Coroutine
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
import voluptuous as vol
from homeassistant.helpers import config_validation as cv, entity_registry as er

# Where Home Assistant keeps the target resolution moved in 2026.1 (to
# helpers.target, taking a TargetSelection instead of the call); before
# that it is helpers.service, taking the call.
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
    return _entity_ids_of(dict(call.data))


def raise_if_target_unusable(hass: HomeAssistant, call: ServiceCall) -> None:
    """Refuse a target that is unknown, not of Roomba+, or not loaded."""
    ent_reg = er.async_get(hass)
    for entity_id in _entity_ids(call):
        reg_entry = ent_reg.async_get(entity_id)
        if reg_entry is None:
            raise ServiceValidationError(
                f"Entity {entity_id} not found",
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        entry = hass.config_entries.async_get_entry(reg_entry.config_entry_id or "")
        if entry is None and reg_entry.platform == DOMAIN:
            raise ServiceValidationError(
                f"No config entry for {entity_id}",
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entity_id": entity_id},
            )
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(
                f"{entity_id} is not a Roomba+ entity",
                translation_domain=DOMAIN,
                translation_key="not_a_roomba_plus_vacuum",
                translation_placeholders={"entity_id": entity_id},
            )
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                f"{call.service}: the Roomba+ entry for {entity_id} is not "
                f"loaded ({entry.state.value})",
                translation_domain=DOMAIN,
                translation_key="entry_not_loaded",
                translation_placeholders={"entity_id": entity_id},
            )


def for_admins(handler: Handler) -> Handler:
    """Refuse a user who is no administrator; an automation has none and may."""

    @functools.wraps(handler)
    async def _wrapper(call: ServiceCall) -> ServiceResponse:
        if call.context.user_id:
            user = await call.hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized(context=call.context)
        return await handler(call)

    return _wrapper


def guarded(handler: Handler) -> Handler:
    """Wrap a service handler with the loaded-entry check."""

    @functools.wraps(handler)
    async def _wrapper(call: ServiceCall) -> ServiceResponse:
        raise_if_target_unusable(call.hass, call)
        return await handler(call)

    return _wrapper


#: What a device, area, floor or label stands for, per action (4.8-4,
#: review C4): the robot, or for these two its schedule's switch, told
#: from the robot's other switches by its translation key (review of
#: 1706010, F5).
_TARGET_KIND: dict[str, tuple[str, str | None]] = {
    "update_schedule": ("switch", "prime_schedule"),
    "delete_schedule": ("switch", "prime_schedule"),
}
_INDIRECT_KEYS = ("device_id", "area_id", "floor_id", "label_id")

#: A target's fields as Home Assistant spells them, lists throughout:
#: both lookups below read them as sets.
_TARGET_FIELDS = vol.Schema(dict(cv.TARGET_SERVICE_FIELDS), extra=vol.ALLOW_EXTRA)


def _referenced(hass: HomeAssistant, service: str, data: dict[str, Any]) -> set[str]:
    if _TARGET_HELPERS is not None and hasattr(_TARGET_HELPERS, "TargetSelection"):
        selected = _TARGET_HELPERS.async_extract_referenced_entity_ids(
            hass, _TARGET_HELPERS.TargetSelection(data)
        )
    else:
        selected = _SERVICE_HELPERS.async_extract_referenced_entity_ids(
            hass, ServiceCall(hass, DOMAIN, service, data)
        )
    return set(selected.referenced) | set(selected.indirectly_referenced)


def _target_kind(service: str, data: dict[str, Any]) -> tuple[str, str | None]:
    """What a device, area, floor or label stands for in this call. A
    schedule named by `schedule_id` belongs to the robot (4.9.0, Card
    I28): a Classic schedule has no switch."""
    if data.get("schedule_id"):
        return ("vacuum", None)
    return _TARGET_KIND.get(service, ("vacuum", None))


def resolve_target(hass: HomeAssistant, service: str, data: dict[str, Any]) -> list[str]:
    """The entity ids a target names: given ones as they are, and of a
    device, area, floor or label the Roomba+ entities the action takes."""
    return _matching(hass, service, data, *_target_kind(service, data))


def _matching(
    hass: HomeAssistant, service: str, data: dict[str, Any],
    domain: str, translation_key: str | None,
) -> list[str]:
    ent_reg = er.async_get(hass)
    named = set(_entity_ids_of(data))
    found = {
        entity_id for entity_id in _referenced(hass, service, data) - named
        if entity_id.split(".", 1)[0] == domain
        and (entry := ent_reg.async_get(entity_id)) is not None
        and entry.platform == DOMAIN
        and (translation_key is None or entry.translation_key == translation_key)
    }
    return sorted(named | found)


def _entity_ids_of(data: dict[str, Any]) -> list[str]:
    raw = data.get("entity_id")
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [e for e in raw if isinstance(e, str)]
    return []


def target_schema(
    hass: HomeAssistant, service: str, schema: vol.Schema, *, one: bool
) -> vol.Schema:
    """The action's schema, taking any target: a device, an area, a floor
    or a label becomes the Roomba+ entities in it, then the action's own
    schema checks the call.

    The action editor offers all of them, and Home Assistant hands them
    on as they are to an action that is not an entity service; a schema
    asking for `entity_id` refused them (review 4.8, C4). It is done in
    the schema, not the handler, so a caller that does not wait still
    hears that the call was refused (review of 1706010, F1, F6).

    `one`: the action acts on one robot (ONE_ROBOT), and a target with
    none or several is refused; otherwise at least one is needed.
    """
    def _resolve(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        _kind, translation_key = _target_kind(service, value)
        indirect = any(key in value for key in _INDIRECT_KEYS)
        if not indirect and not (one and isinstance(value.get("entity_id"), list)):
            return value
        data = _TARGET_FIELDS(dict(value))
        targets = resolve_target(hass, service, data)
        if (
            translation_key is not None and not targets
            and _matching(hass, service, data, "vacuum", None)
        ):
            # A robot without a schedule switch (review W8): a Classic
            # schedule is named by schedule_id, never by a switch.
            raise ServiceValidationError(
                "Name the schedule with schedule_id, as GET /schedules lists it.",
                translation_domain=DOMAIN, translation_key="schedule_id_required",
            )
        if translation_key is not None and len(targets) != 1:
            raise ServiceValidationError(
                f"{service}: choose exactly one Roomba+ schedule switch, not {len(targets)}",
                translation_domain=DOMAIN,
                translation_key="target_one_schedule",
                translation_placeholders={"count": str(len(targets))},
            )
        if one and len(targets) != 1:
            raise ServiceValidationError(
                f"{service}: choose exactly one Roomba+ robot, not {len(targets)}",
                translation_domain=DOMAIN,
                translation_key="target_one_robot",
                translation_placeholders={"count": str(len(targets))},
            )
        if not targets:
            raise ServiceValidationError(
                f"{service}: the target holds no Roomba+ robot",
                translation_domain=DOMAIN,
                translation_key="target_no_robot",
            )
        for key in _INDIRECT_KEYS:
            data.pop(key, None)
        data["entity_id"] = targets[0] if one else targets
        return data

    return vol.Schema(vol.All(_resolve, schema))


def register(
    hass: HomeAssistant, domain: str, service: str, handler: Handler, **kwargs: Any
) -> None:
    """`hass.services.async_register`, with the handler guarded; an
    action whose schema takes its robots as `entity_id` (ONE_ROBOT or
    `cv.entity_ids`) takes any target."""
    schema = kwargs.get("schema")
    if isinstance(schema, vol.Schema) and isinstance(schema.schema, dict):
        taken = next(
            (schema.schema[key] for key in schema.schema if str(key) == "entity_id"), None
        )
        if taken is ONE_ROBOT or taken is cv.entity_ids:
            kwargs["schema"] = target_schema(hass, service, schema, one=taken is ONE_ROBOT)
    hass.services.async_register(domain, service, guarded(handler), **kwargs)
