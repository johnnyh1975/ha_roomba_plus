"""Running a saved favourite: Classic over the local connection, Prime over
the cloud command topic.

Not a platform module (4.7-7): the `run_favorite` action and the
favourite buttons both run favourites from here, so `services` reaches
no entity module to do it. The payload rules (the map's current
version) are commands.py's, through room_cleaning.refresh_command_version.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .models import RoombaConfigEntry
from .prime_favorites import _raw_favorite_is_for
from .reported_state import roomba_reported_state
from .robot_log import robot_logger
from .room_cleaning import refresh_command_version
from .structural_failures import record_failure, record_success
from .prime_rest import prime_rest

_LOGGER = logging.getLogger(__name__)


async def async_run_classic_favorite(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, favorite_id: str
) -> bool:
    """Run a saved favourite on a Classic robot. Sent, or not.

    THE SAME PAYLOAD THE FAVOURITE BUTTON SENDS, reachable from an
    automation. The button has always worked here; only the
    `run_favorite` service was scoped to Prime, so a Classic household
    could press a favourite by hand and not from a script.

    WHY THIS MATTERS BEYOND CONVENIENCE. A favourite carries its own
    `pmap_id` and `region_id`, fixed when it was created. It therefore
    reaches a room on a map the robot is NOT currently using -- which is
    the one thing neither the zone button nor `clean_room` could do.

    Field-captured off the wire (@ScenicSystemsLLC): the iRobot app
    sent `command: start` with `favorite_id`, the inactive map's
    `pmap_id` and one region, and the Classic robot drove straight to
    that room. So cross-map region commands are not a hardware limit at
    all -- something this project had assumed without checking.
    """
    data = config_entry.runtime_data
    roomba = getattr(data, "roomba", None)
    coordinator = getattr(data, "cloud_coordinator", None)
    if roomba is None or coordinator is None or coordinator.data is None:
        return False

    for favorite in coordinator.data.get("favorites", []) or []:
        if str(favorite.get("favorite_id", "")) != str(favorite_id):
            continue
        # PER ROBOT, NOT PER ACCOUNT. `/user/favorites` returns the whole
        # household, and running another robot's favourite on this one
        # would send it somewhere its map does not describe.
        if not _raw_favorite_is_for(favorite, data.blid):
            continue
        command_defs = favorite.get("commanddefs") or []
        if not command_defs:
            return False
        if len(command_defs) > 1:
            # Same limitation as the button, and the same reasoning:
            # real app sample data expresses multi-region cleaning as one
            # entry with a nested `regions` array, so a second entry is
            # unconfirmed territory rather than a normal case.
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
    """Publish one favourite command definition as saved, with its map's
    current version. The button and `run_favorite` both send through
    here: the button carried its own copy until 4.7.0b4.

    HASS IS PASSED IN, not read off the config entry. `ConfigEntry` has
    no `hass` attribute; reading one raises AttributeError on a real
    entry, and a version of the room-cleaning factory did exactly that
    -- the vacuum entity vanished for a tester because the exception
    landed in a property Home Assistant evaluates while registering it.
    A guard test in this repository caught the same mistake here before
    it shipped.
    """
    params = {k: v for k, v in cmd.items() if k != "command"}
    refresh_command_version(
        params, roomba_reported_state(roomba), config_entry, sender
    )
    command = cmd.get("command", "start")
    _LOGGER.info("%s: sending %s params=%s", sender, command, params or "(none)")
    await roomba.send_command(command, params)


#: READ ONCE, AT SETUP, AND NEVER AGAIN.
#:
#: `__init__.py` calls this during entry setup and nothing refreshes it.
#: A favourite created in the iRobot app after Home Assistant started
#: therefore does not appear until the entry is reloaded -- which is not
#: obvious to anyone testing, and has already produced a report that
#: read as "favourites are broken".
#:
#: @chairstacker's sequence on a33: check (absent), delete both in the
#: app, create a new one, check again (absent). The second check could
#: not have found anything regardless of whether this path works,
#: because nothing re-read the list.
#:
#: AND THE READ PATH DOES WORK ON AT LEAST ONE ROBOT. @jouwdan's Max 705
#: returns its favourites through this same code. So "favourites are
#: broken on Prime" is too broad a claim: something about one account's
#: data differs, and a reload-then-look is the test that separates the
#: two.
#:
#: NOT FIXED BY POLLING. Schedules are refreshed by a coordinator
#: because they drive entities that appear and disappear; favourites
#: drive buttons that would do the same, so the honest fix is a
#: coordinator here too rather than a timer bolted on. That is a change
#: worth making deliberately, not as a side effect of a bug report.
async def async_run_favorite(
    config_entry: RoombaConfigEntry, favorite_id: str
) -> bool:
    """Runs one favourite by ID. Returns whether anything was sent.

    BY ID, not by name. A name is what the user typed in the iRobot app
    and can change there at any time; an automation keyed on it breaks
    silently when it does.
    """
    robot = getattr(config_entry.runtime_data, "prime_robot", None)
    if robot is None:
        return False

    try:
        favorites = await prime_rest(config_entry.runtime_data).get_favorites()
        record_success("favourite list (run)")
    except Exception:  # noqa: BLE001
        record_failure("favourite list (run)", "reading favourites to run one")
        _LOGGER.debug("roomba_plus: could not read favorites", exc_info=True)
        return False

    for favorite in favorites or []:
        if str(getattr(favorite, "favorite_id", "")) != str(favorite_id):
            continue
        commands = list(getattr(favorite, "command_defs", None) or [])
        if not commands:
            return False
        for command in commands:
            await robot.send_routine_command_via_cmd_topic(command)
        return True
    return False

