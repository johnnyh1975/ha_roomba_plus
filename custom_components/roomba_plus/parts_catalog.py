"""iRobot's links for parts and errors of this model.

Why: docs/development/maintenance.md#irobots-links-come-from-its-catalogue
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import error_help_id, maintenance_changed_signal, not_ready_help_id
from .expected_errors import CLOUD_ERRORS, FORM_ERRORS

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

CATALOGUE_URL = "https://content-prod.iot.irobotapi.com/v2/{lang}/{country}/{sku}/parts"
HELP_URL = "https://content-prod.iot.irobotapi.com/v2/help/{lang}/{country}/{sku}"
_TIMEOUT_SECONDS = 15


def catalogue_locale(hass: HomeAssistant) -> tuple[str, str]:
    """`("de-DE", "DE")` from Home Assistant's language and country.

    The path wants a language with region and a country. A bare
    language takes the installation's country as its region; with no
    country set at all, the catalogue's own default (US English).
    """
    language = str(hass.config.language or "en")
    country = str(hass.config.country or "").upper()
    if "-" in language:
        lang, _, region = language.partition("-")
        country = country or region.upper()
        return f"{lang.lower()}-{region.upper()}", country or "US"
    if not country:
        return "en-US", "US"
    return f"{language.lower()}-{country}", country


def parse_catalogue(payload: Any) -> dict[str, dict[str, str]]:
    """{part id: guide_url, buy_url, part_name, part_category}, what there is of them. Keys in both spellings."""
    parts = payload.get("parts") if isinstance(payload, dict) else None
    out: dict[str, dict[str, str]] = {}
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        part_id = part.get("part_id", part.get("partId"))
        if part_id is None:
            continue
        entry: dict[str, str] = {}
        for key, camel in (("guide_url", "guideUrl"), ("buy_url", "buyUrl")):
            link = part.get(key) or part.get(camel)
            if isinstance(link, str) and link.startswith("https://"):
                entry[key] = link
        for key, camel in (("part_name", "partName"), ("part_category", "partCategory")):
            text = part.get(key) or part.get(camel)
            if isinstance(text, str) and text:
                entry[key] = text
        if entry:
            out[str(part_id)] = entry
    return out


async def async_fetch_catalogue(
    hass: HomeAssistant, sku: str | None
) -> dict[str, dict[str, str]]:
    """The catalogue for one robot model, or `{}` on any failure."""
    if not sku:
        return {}
    lang, country = catalogue_locale(hass)
    url = CATALOGUE_URL.format(lang=lang, country=country, sku=sku)
    try:
        session = async_get_clientsession(hass)
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
        ) as resp:
            if resp.status != 200:
                _LOGGER.debug("parts catalogue %s: HTTP %s", sku, resp.status)
                return {}
            return parse_catalogue(await resp.json(content_type=None))
    except (*CLOUD_ERRORS, *FORM_ERRORS):  # links are enrichment, never a failure
        _LOGGER.debug("parts catalogue %s: could not be read", sku, exc_info=True)
        return {}


def help_key(help_id: Any) -> str:
    """A help id as compared: no case, no spaces ("Charging Error19")."""
    return "".join(str(help_id).split()).lower()


def parse_help(payload: Any) -> dict[str, str]:
    """`{help_key(id): url}` from the help catalogue's `otherContent`,
    https links only."""
    entries = payload.get("otherContent") if isinstance(payload, dict) else None
    out: dict[str, str] = {}
    for item in entries or []:
        if not isinstance(item, dict):
            continue
        help_id, link = item.get("id"), item.get("content")
        if isinstance(help_id, str) and isinstance(link, str) and link.startswith("https://"):
            out.setdefault(help_key(help_id), link)
    return out


async def async_fetch_help(hass: HomeAssistant, sku: str | None) -> dict[str, str]:
    """The help catalogue for one robot model, or `{}` on any failure.

    The language is the bare code (`de`), as the app asks; `track` is
    the month the app sends."""
    if not sku:
        return {}
    lang, country = catalogue_locale(hass)
    url = HELP_URL.format(lang=lang.split("-")[0], country=country, sku=sku)
    try:
        session = async_get_clientsession(hass)
        async with session.get(
            url,
            params={"track": dt_util.now().strftime("%Y.%m")},
            timeout=aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS),
        ) as resp:
            if resp.status != 200:
                _LOGGER.debug("help catalogue %s: HTTP %s", sku, resp.status)
                return {}
            return parse_help(await resp.json(content_type=None))
    except (*CLOUD_ERRORS, *FORM_ERRORS):  # links are enrichment, never a failure
        _LOGGER.debug("help catalogue %s: could not be read", sku, exc_info=True)
        return {}


def help_url_for(runtime_data: RoombaData | None, code: Any, *, prime: bool) -> str | None:
    """iRobot's article for an error code on this robot's model, if the
    catalogue has one."""
    help_id = error_help_id(code, prime=prime)
    if help_id is None:
        return None
    catalogue = (runtime_data.help_catalogue if runtime_data is not None else None) or {}
    return catalogue.get(help_key(help_id)) if isinstance(catalogue, dict) else None


def not_ready_help_url_for(runtime_data: RoombaData | None, raw: Any) -> str | None:
    """iRobot's article for a Classic robot's refusal to start
    ("Start-Refuse n", by the wire value), if the catalogue has one."""
    help_id = not_ready_help_id(raw)
    if help_id is None:
        return None
    catalogue = (runtime_data.help_catalogue if runtime_data is not None else None) or {}
    return catalogue.get(help_key(help_id)) if isinstance(catalogue, dict) else None


async def async_load_into(hass: HomeAssistant, runtime_data: RoombaData, sku: str | None) -> None:
    """Fetch and keep both catalogues on the entry's runtime data.

    The maintenance entries carry the parts links and are told
    when they arrive, which is after they were first built. The help
    links are read when an error is shown."""
    runtime_data.help_catalogue = await async_fetch_help(hass, sku)
    runtime_data.parts_catalogue = await async_fetch_catalogue(hass, sku)
    blid = runtime_data.blid
    if runtime_data.parts_catalogue and isinstance(blid, str):
        async_dispatcher_send(hass, maintenance_changed_signal(blid))


def guide_url_for(runtime_data: RoombaData, part_id: Any) -> str | None:
    """The guide link for a part id, if the catalogue has one."""
    if part_id is None:
        return None
    catalogue = runtime_data.parts_catalogue or {}
    entry = catalogue.get(str(part_id)) if isinstance(catalogue, dict) else None
    return entry.get("guide_url") if isinstance(entry, dict) else None

