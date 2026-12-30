"""Repair notices for a setup that works, but not the way it was meant (4.9.2).

The setups that most often ended in an issue on GitHub:

- the robot refuses every room clean with error 224 ("Smart Map
  localization failed"): the log says why, and nobody looks there;
- an iRobot account is linked, and the rooms still have no names: the
  naming form is not offered to a robot with an account (4.3.3), so
  nothing said where a name can be given;
- a robot that can keep a Smart Map has none saved: there is no map
  entity, and nothing said why (#332).

A Classic robot set up over the cloud, has had its notice
since 4.6.8 (repairs.async_note_classic_on_cloud).

Nothing here changes what the robot does.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .capabilities import cap_number
from .const import CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED, DOMAIN
from .models import MapCapability
from .reported_state import roomba_reported_state
from .room_cleaning import _ERROR_LOCALIZATION_FAILED, smart_rooms_to_name

if TYPE_CHECKING:
    from roombapy import RoombaClient

    from .models import RoombaConfigEntry

LOCALIZATION_HELP_URL = (
    "https://github.com/johnnyh1975/ha_roomba_plus/blob/main/docs/troubleshooting/"
    "commands.md#the-robot-accepts-a-room-clean-then-sits-on-the-dock"
)
ROOM_NAMES_HELP_URL = (
    "https://github.com/johnnyh1975/ha_roomba_plus/blob/main/docs/troubleshooting/"
    "map-and-rooms.md#rooms-have-no-names-although-an-account-is-linked"
)
NO_MAP_HELP_URL = (
    "https://github.com/johnnyh1975/ha_roomba_plus/blob/main/docs/troubleshooting/"
    "map-and-rooms.md#no-map-entities-on-a-smart-map-robot"
)

#: A robot may report its map some time after it connected.
NO_MAP_AFTER_SEC = 600.0

#: This many room cleans in a row refused with 224 are a setup problem,
#: not one start from a spot the robot did not recognise.
REFUSED_IN_A_ROW = 3

#: A refused clean is over in under a second (mission_store, B1). One
#: that has run this long found its place on the map.
_LOCALISED_AFTER_SEC = 120


def refused_issue_id(entry_id: str) -> str:
    return f"room_cleans_refused_{entry_id}"


def room_names_issue_id(entry_id: str) -> str:
    return f"rooms_without_names_{entry_id}"


def no_map_issue_id(entry_id: str) -> str:
    return f"no_saved_map_{entry_id}"


@callback
def async_watch_for_a_map(
    hass: HomeAssistant, entry: RoombaConfigEntry, roomba: RoombaClient
) -> None:
    """Say why a robot that can keep a Smart Map shows none (#332).

    An i3 without a saved map got no map entity, no account menu and no
    word about it. A robot with a live path of its own has a map without
    a saved one, and is not asked. The notice goes when the map arrives;
    capabilities.make_classic_listener reloads the entry then."""
    data = entry.runtime_data
    if (
        data.capabilities is None
        or data.capabilities.map_tier is not MapCapability.NONE
        or not entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)
    ):
        return

    @callback
    def _check(_now: Any) -> None:
        reported = roomba_reported_state(roomba)
        # By `cap.pmaps`: a Combo Essential reports `cap.maps` 4 and keeps
        # no map of rooms.
        if reported.get("pmaps") or cap_number(reported.get("cap"), "pmaps") < 1:
            return
        ir.async_create_issue(
            hass, DOMAIN, no_map_issue_id(entry.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="no_saved_map",
            translation_placeholders={"name": entry.title},
            learn_more_url=NO_MAP_HELP_URL,
        )

    @callback
    def _on_message(_decoded: Any) -> None:
        if roomba_reported_state(roomba).get("pmaps"):
            ir.async_delete_issue(hass, DOMAIN, no_map_issue_id(entry.entry_id))

    entry.async_on_unload(async_call_later(hass, NO_MAP_AFTER_SEC, _check))
    entry.async_on_unload(roomba.register_on_message_callback(_on_message))


def make_refused_room_clean_callback(
    hass: HomeAssistant, entry: RoombaConfigEntry
) -> Callable[[Any], None]:
    """A message callback that counts room cleans refused with 224.

    COUNTED BY COMMAND, not by message: the robot repeats the error in
    every status until the next start. In memory only: a restart starts
    from the last command again, and the notice is gone with it.
    """
    last_counted: tuple[Any, Any] | None = None
    refused = 0

    @callback
    def _on_message(decoded: Any) -> None:
        nonlocal last_counted, refused
        delta = (decoded.get("state") or {}).get("reported") if isinstance(decoded, dict) else None
        if not isinstance(delta, Mapping) or "cleanMissionStatus" not in delta:
            return
        reported = roomba_reported_state(entry.runtime_data.roomba)
        status, command = reported.get("cleanMissionStatus"), reported.get("lastCommand")
        if not (
            isinstance(status, Mapping) and isinstance(command, Mapping)
            and command.get("pmap_id")
        ):
            return
        if status.get("error") == _ERROR_LOCALIZATION_FAILED:
            this = (command.get("time"), command.get("pmap_id"))
            if this == last_counted:
                return
            last_counted = this
            refused += 1
            if refused == REFUSED_IN_A_ROW:
                ir.async_create_issue(
                    hass, DOMAIN, refused_issue_id(entry.entry_id),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="room_cleans_refused",
                    translation_placeholders={"name": entry.title, "count": str(refused)},
                    learn_more_url=LOCALIZATION_HELP_URL,
                )
        elif refused and _found_its_place(status):
            refused = 0
            ir.async_delete_issue(hass, DOMAIN, refused_issue_id(entry.entry_id))

    return _on_message


def _found_its_place(status: Mapping[str, Any]) -> bool:
    """The robot has been cleaning for longer than a refused clean lasts."""
    started = status.get("mssnStrtTm")
    return (
        status.get("phase") == "run"
        and not status.get("error")
        and isinstance(started, int | float) and started > 0
        and dt_util.utcnow().timestamp() - started >= _LOCALISED_AFTER_SEC
    )


@callback
def async_check_room_names(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """With an account: name the rooms that have no name, or say that the
    account has no map for this robot. Called after each cloud refresh."""
    data = entry.runtime_data
    coordinator = data.cloud_coordinator
    if coordinator is None or not coordinator.last_update_success:
        # Unreachable is not "has none": what was said stays said.
        return
    issue_id = room_names_issue_id(entry.entry_id)
    placeholders = {"name": entry.title}
    if not (coordinator.data or {}).get("pmaps"):
        # Set up before the robot had a map, it never asked for any: the
        # reload the first map brings does (capabilities.py).
        if not coordinator.asks_for_maps or not roomba_reported_state(data.roomba).get("pmaps"):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            return
        key = "account_without_map"
    elif rooms := smart_rooms_to_name(data, entry.options):
        key = "rooms_without_names"
        placeholders |= {"count": str(len(rooms)), "rooms": ", ".join(rooms)}
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass, DOMAIN, issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=key,
        translation_placeholders=placeholders,
        learn_more_url=ROOM_NAMES_HELP_URL,
    )
