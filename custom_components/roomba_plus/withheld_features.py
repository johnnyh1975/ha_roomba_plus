"""Why a capability is not being offered.

@connormxy's `vacuum.clean_area` did not appear. Home Assistant filtered
his robot out of its own service picker, because our `supported_features`
did not include the flag -- **no error, no log line, nothing to search
for**. He uninstalled three integrations and reconfigured from scratch
to find out that one word in our code was wrong.

The decision to withhold a capability is usually right: a Braava has no
region segments to clean, an older Home Assistant has no `CLEAN_AREA` to
advertise. What is wrong is that a correct decision and a bug look
identical from outside -- both are simply an absent button.

SO THIS EXPLAINS RATHER THAN WARNS. It goes in the diagnostics download,
which comes with every report anyway and bothers nobody who never wanted
the capability. A repair issue would be louder and worse: a Braava owner
would carry a permanent notice about a feature their robot cannot have.

Each entry says what is missing and which condition withheld it. A
reader who disagrees with the reason has found either a bug in the
condition or a robot we misjudged, and both are worth a report.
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
    """Whether `vacuum.clean_area` is offered, and if not, why.

    THE SAME ANSWER THE VACUUM GIVES (4.7-4). Until 4.7 this module
    repeated the vacuum's conditions in its own order; now both read
    `capabilities.clean_area_offer`, so the explanation cannot disagree
    with the offer. Only the FIRST failing condition is reported -- a
    robot that is both a Braava and short of room data is a Braava, and
    saying so twice would suggest two problems.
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
