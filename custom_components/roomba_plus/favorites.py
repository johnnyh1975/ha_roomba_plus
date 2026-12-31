"""Starts a favorite, for the buttons and the action."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .expected_errors import CLOUD_ERRORS
from .models import RoombaConfigEntry
from .prime_favorites import _raw_favorite_is_for
from .reported_state import roomba_reported_state
from .robot_log import robot_logger
from .room_cleaning import refresh_command_version
from .structural_failures import record_failure, record_success
from .prime_rest import the_prime_rest

_LOGGER = logging.getLogger(__name__)


async def async_run_classic_favorite(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, favorite_id: str
) -> bool:
    """Start a favorite on a Classic robot. Whether it was sent.

    Why: docs/development/actions.md#a-favorite-is-called-by-its-id
    """
    data = config_entry.runtime_data
    roomba = data.roomba
    coordinator = data.cloud_coordinator
    if roomba is None or coordinator is None or coordinator.data is None:
        return False

    for favorite in coordinator.data.get("favorites", []) or []:
        if str(favorite.get("favorite_id", "")) != str(favorite_id):
            continue
        # Why: docs/development/controls.md#a-favorite-belongs-to-the-robot-it-names
        if not _raw_favorite_is_for(favorite, data.blid):
            continue
        command_defs = favorite.get("commanddefs") or []
        if not command_defs:
            return False
        if len(command_defs) > 1:
            # More than one command has never been seen; the first is sent.
            robot_logger(_LOGGER, config_entry).warning(
                "run_favorite: favourite %s has %d command definitions -- "
                "only the first is sent", favorite_id, len(command_defs),
            )
        await _send_favorite(hass, roomba, command_defs[0], config_entry)
        return True
    return False


async def _send_favorite(
    hass: HomeAssistant, roomba: Any, cmd: dict[str, Any],
    config_entry: RoombaConfigEntry, sender: str = "run_favorite",
) -> None:
    """Send one command as stored, with the current version of its map.

    `hass` is handed in: an entry has none.
    """
    params = {k: v for k, v in cmd.items() if k != "command"}
    refresh_command_version(
        params, roomba_reported_state(roomba), config_entry, sender
    )
    command = cmd.get("command", "start")
    _LOGGER.info("%s: sending %s params=%s", sender, command, params or "(none)")
    await roomba.send_command(command, params)


async def async_run_favorite(
    config_entry: RoombaConfigEntry, favorite_id: str
) -> bool:
    """Start a favorite by its id. Whether anything was sent.

    Why: docs/development/actions.md#a-favorite-is-called-by-its-id
    """
    robot = config_entry.runtime_data.prime_robot
    if robot is None:
        return False

    try:
        favorites = await the_prime_rest(config_entry.runtime_data).get_favorites()
        record_success("favourite list (run)")
    except CLOUD_ERRORS:
        record_failure("favourite list (run)", "reading favourites to run one")
        _LOGGER.debug("roomba_plus: could not read favorites", exc_info=True)
        return False

    for favorite in favorites or []:
        if str(favorite.favorite_id) != str(favorite_id):
            continue
        commands = list(favorite.command_defs or [])
        if not commands:
            return False
        for command in commands:
            await robot.send_routine_command_via_cmd_topic(command)
        return True
    return False

