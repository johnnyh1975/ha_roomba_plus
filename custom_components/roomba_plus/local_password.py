"""A Classic robot that rejects its stored password gets the account's (4.9.2).

A ROBOT GETS A NEW PASSWORD when it is reset or added to an iRobot
account again. The stored one is then refused for good, and Roomba+ said
no more than "Cannot connect to the robot": the same words as for a
robot that is switched off. The iRobot account names every robot's
current password in its login, and Reconfigure has taken it from there
since 4.4.4 -- for a user who knew that this was the cause.

AT SETUP the refused password is replaced by the account's and the
connection tried again. Without an account, or when the account has
the same password, the entry says what is wrong and what to do.

WHILE RUNNING roombapy does not try again after a refusal: it would not
fix itself, and the robot stayed gone until somebody reloaded the entry.
The entry is set up again after a minute, which leads to the step above.

FEW LOGINS. The login an entry holds anyway is asked first. A new one is
made at most once an hour per entry, and once a day after iRobot
rejected the credentials (an hour when it has locked the account, and
nobody is asked for a password then): iRobot locks an account after too
many attempts, and Home Assistant retries a failed setup every minute or so.

The password is never logged.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from roombapy_prime import AuthCredentialsError, CloudError

from . import cloud_errors
from .cloud_account import async_login, async_offer, async_peek, robot_password_of
from .const import CONF_BLID, CONF_IROBOT_PASSWORD, CONF_IROBOT_USERNAME, DOMAIN
from .robot_log import robot_logger

if TYPE_CHECKING:
    from roombapy import RoombaClient

    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: hass.data key: entry id -> time.monotonic() before which no new login
#: is made for a robot password. It has to outlive the failed setups.
_NEXT_LOGIN = f"{DOMAIN}_robot_password_logins"

#: Between two logins made for one entry's robot password.
LOGIN_INTERVAL_SEC = 3600.0
#: The same after iRobot rejected the account's credentials.
REJECTED_INTERVAL_SEC = 86400.0
#: From a refusal while running to the new setup. A robot that restarts
#: may refuse for a moment.
RELOAD_DELAY_SEC = 60.0


async def async_password_from_account(
    hass: HomeAssistant, entry: RoombaConfigEntry, refused: Collection[str]
) -> str | None:
    """The account's password for this robot, when it is none of `refused`.

    The login held anyway may be from before the robot's last reset: once
    its password is among them, a new login is asked."""
    username = entry.data.get(CONF_IROBOT_USERNAME)
    password = entry.data.get(CONF_IROBOT_PASSWORD)
    blid = str(entry.data.get(CONF_BLID) or "")
    if not (username and password and blid):
        return None
    known = robot_password_of(async_peek(hass, username, password), blid)
    if known and known not in refused:
        return known

    log = robot_logger(_LOGGER, entry)
    next_login: dict[str, float] = hass.data.setdefault(_NEXT_LOGIN, {})
    now = time.monotonic()
    if now < next_login.get(entry.entry_id, float("-inf")):
        return None
    next_login[entry.entry_id] = now + LOGIN_INTERVAL_SEC
    try:
        account = await async_login(hass, username, password)
    except AuthCredentialsError as exc:
        if cloud_errors.is_locked(exc):
            log.warning(
                "the robot rejected its stored password, and iRobot has "
                "locked the account for a while; asking it again in an hour",
            )
            return None
        next_login[entry.entry_id] = now + REJECTED_INTERVAL_SEC
        log.warning(
            "the robot rejected its stored password, and iRobot rejected the "
            "account's credentials (%s); Home Assistant asks for new ones", exc,
        )
        entry.async_start_reauth(hass)
        return None
    except (CloudError, aiohttp.ClientError, TimeoutError) as exc:
        log.warning(
            "the robot rejected its stored password, and the iRobot account "
            "could not be asked for the current one: %s: %s",
            type(exc).__name__, exc,
        )
        return None
    # The entry's setup takes this login instead of making another.
    async_offer(hass, account, username, password)
    current = robot_password_of(account, blid)
    return current if current not in refused else None


@callback
def async_forget(hass: HomeAssistant, entry_id: str) -> None:
    """The entry works again, or is gone: the next refusal may log in."""
    hass.data.get(_NEXT_LOGIN, {}).pop(entry_id, None)


@callback
def async_watch(hass: HomeAssistant, entry: RoombaConfigEntry, roomba: RoombaClient) -> None:
    """Set the entry up again when the robot refuses its password while
    running."""
    cancel: Any = None

    @callback
    def _reload(_now: Any) -> None:
        nonlocal cancel
        cancel = None
        if roomba.auth_error is not None:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    @callback
    def _on_state(state: str, _error: str | None = None) -> None:
        nonlocal cancel
        if state == "connected" or roomba.auth_error is None or cancel is not None:
            return
        robot_logger(_LOGGER, entry).warning(
            "the robot rejected its password; setting it up again in %d seconds",
            RELOAD_DELAY_SEC,
        )
        cancel = async_call_later(hass, RELOAD_DELAY_SEC, _reload)

    @callback
    def _cancel() -> None:
        if cancel is not None:
            cancel()

    entry.async_on_unload(roomba.register_on_connection_state_callback(_on_state))
    entry.async_on_unload(_cancel)
