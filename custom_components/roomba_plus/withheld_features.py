"""Why something is not offered, for the diagnostics.

An absent button looks the same whether the robot cannot do it or the code is wrong. Not a notice: a Braava would
carry one for good.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.vacuum import VacuumEntityFeature

from . import capabilities
from .room_cleaning import async_get_room_cleaning_backend

_LOGGER = logging.getLogger(__name__)


#: What each reason of `capabilities.clean_area_offer` means, for a reader.
_DETAIL: dict[str, str] = {
    "home_assistant_too_old": (
        "VacuumEntityFeature.CLEAN_AREA arrived in Home Assistant "
        "2026.3; this version does not have it."
    ),
    "braava": (
        "A Braava targets rooms through pad wetness rather than "
        "region segments, so there is nothing for clean_area to "
        "address."
    ),
    "no_persistent_map": (
        "This robot keeps no map between missions (900- or "
        "600-series, per its capability block: no cap.pmaps and "
        "at most one cap.maps), so it cannot be sent to a single "
        "room. No account, credentials or smart-zone data changes "
        "that. "
        "The rooms shown elsewhere in this download are derived "
        "from coverage, for display."
    ),
    "no_room_data": (
        "No list of ADDRESSABLE rooms is available. This is "
        "separate from the rooms the integration derives from "
        "coverage: those are for display, and the robot cannot be "
        "sent to one of them. A diagnostics download can show a "
        "dozen segmented rooms and this reason at the same time "
        "without either being wrong.\n\n"
        "On a locally-connected Classic "
        "robot the addressable list comes from the iRobot cloud "
        "login or from stored "
        "smart-zone data; the robot knowing its own rooms is not "
        "enough."
    ),
}


def clean_area_status(config_entry: Any, state: dict[str, Any]) -> dict[str, Any]:
    """Whether `vacuum.clean_area` is offered, else the first reason. The same answer as the vacuum gives.

    Why: docs/development/capabilities.md#one-answer-for-the-entity-and-the-diagnostics
    """
    try:
        backend = async_get_room_cleaning_backend(config_entry)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: could not evaluate room cleaning", exc_info=True)
        backend = None
    offer = capabilities.clean_area_offer(
        capabilities.of(config_entry, state), state,
        room_list=backend is not None,
        home_assistant_has_it=hasattr(VacuumEntityFeature, "CLEAN_AREA"),
    )
    if offer.offered:
        return {"offered": True}
    reason = offer.reason or "no_room_data"
    return {"offered": False, "reason": reason, "detail": _DETAIL[reason]}


def withheld_features(config_entry: Any, state: dict[str, Any]) -> dict[str, Any]:
    """Every capability this robot is not being offered, with its reason.

    Capabilities that ARE offered are left out. A list of everything
    working is a statistic; a list of what is missing is a lead.
    """
    result: dict[str, Any] = {}
    status = clean_area_status(config_entry, state)
    if not status.get("offered"):
        result["clean_area"] = status
    return result
