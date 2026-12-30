"""The picture of the map in the forms that ask for room names: without it nobody can
tell which room a number is.

An `<img>` in a form sends no login, so the form holds a signed path to a view
that needs one. The view draws the rooms map of a Smart Map robot, or the
numbered areas of a 900-series.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from aiohttp import web
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.image import DATA_COMPONENT as IMAGE_COMPONENT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .api_views import RoombaPlusView
from .const import DOMAIN
from .models import MapCapability, RoombaConfigEntry
from .reported_state import loaded_data

NAMING_MAP_URL = "/api/roomba_plus/{entry_id}/naming_map.png"

#: Time to read the form and type a dozen names. Opening it again makes a new
#: link.
LINK_LIFETIME = timedelta(minutes=30)


def _map_unique_id(entry: RoombaConfigEntry) -> str | None:
    data = loaded_data(entry)
    blid = data.blid if data is not None else None
    if not blid:
        return None
    capability = data.map_capability if data is not None else None
    if capability == MapCapability.SMART:
        return f"roomba_plus_{blid}_rooms_map"
    if capability == MapCapability.EPHEMERAL:
        return f"roomba_plus_{blid}_map"
    return None


def _map_entity(hass: HomeAssistant, entry: Any) -> Any | None:
    """The robot's image entity for naming, if it exists and is running."""
    unique_id = _map_unique_id(entry)
    if unique_id is None:
        return None
    entity_id = er.async_get(hass).async_get_entity_id("image", DOMAIN, unique_id)
    if entity_id is None:
        return None
    component = hass.data.get(IMAGE_COMPONENT)
    # Disabled entities are in the registry only.
    return component.get_entity(entity_id) if component is not None else None


def naming_map_markdown(hass: HomeAssistant, entry: Any) -> str | None:
    """A Markdown image of the robot's map for a form, or None."""
    if _map_entity(hass, entry) is None:
        return None
    path = async_sign_path(
        hass, NAMING_MAP_URL.format(entry_id=entry.entry_id), LINK_LIFETIME
    )
    return f"![map]({path})"


async def async_naming_map_png(hass: HomeAssistant, entry: Any) -> bytes | None:
    entity = _map_entity(hass, entry)
    if entity is None:
        return None
    naming = getattr(entity, "async_naming_image", None)
    if naming is not None:
        result: bytes | None = await naming()
        return result
    image: bytes | None = await entity.async_image()
    return image


class NamingMapView(RoombaPlusView):
    """GET /api/roomba_plus/{entry_id}/naming_map.png, with a login or a signed path: no
    token ever stands in a form.
    """

    url = NAMING_MAP_URL
    name = "api:roomba_plus:naming_map"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            return self.json_message("Unknown entry", status_code=404)
        png = await async_naming_map_png(hass, entry)
        if png is None:
            return self.json_message("No map for this robot", status_code=404)
        return web.Response(
            body=png,
            content_type="image/png",
            headers={"Cache-Control": "no-store"},
        )
