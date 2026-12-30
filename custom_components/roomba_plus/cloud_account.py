"""One login per iRobot account, shared by every robot on it.

Why: docs/development/account.md
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from roombapy_prime import CloudAccount, CloudError

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

#: hass.data key of the registry.
DATA_KEY = f"{DOMAIN}_cloud_accounts"

#: Only for a dialog that was abandoned halfway.
OFFER_TTL_SECONDS = 600.0

#: How long a failed login answers for the same credentials.
FAILURE_REUSE_SECONDS = 30.0

#: Its own renewal starts five minutes before the end.
PRIME_TOKEN_MARGIN_SECONDS = 600.0


def cloud_country(hass: HomeAssistant) -> str:
    """The country iRobot's endpoint discovery is asked for.

    iRobot splits its backend by region, and the wrong one answers with
    empty data for EU accounts. Home Assistant's own country setting is
    the best guess; "US" when none is set."""
    return (hass.config.country or "US").upper()


def new_app_id() -> str:
    """The app id of one login: the iOS app's form. Classic's mission
    history sends it again with every request, so the account keeps it."""
    return f"IOS-{uuid.uuid4()}"


def _key(username: str, password: str, country: str) -> str:
    raw = "\0".join((username.strip().casefold(), password, country.upper()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    account: CloudAccount | None = None
    entries: set[str] = field(default_factory=set)
    #: Who is waiting or working. `Lock.locked()` is False for the moment the lock passes from
    #: one to the next.
    busy: int = 0
    offered_at: float | None = None
    #: When the account last logged in, as far as this module knows --
    #: for a token that carries no expiry.
    login_at: float = 0.0
    failure: CloudError | None = None
    failed_at: float = 0.0

    def recent_failure(self, now: float) -> CloudError | None:
        if self.failure is not None and now - self.failed_at < FAILURE_REUSE_SECONDS:
            return self.failure
        return None

    def offered_recently(self, now: float) -> bool:
        return self.offered_at is not None and now - self.offered_at < OFFER_TTL_SECONDS


def _slots(hass: HomeAssistant) -> dict[str, _Slot]:
    slots: dict[str, _Slot] = hass.data.setdefault(DATA_KEY, {})
    return slots


def _prune(slots: dict[str, _Slot], now: float) -> None:
    """Drops accounts nobody holds: offered and never taken, or left
    behind by the last entry. A slot someone is using or waiting on
    stays, and so does a failure that still answers for others."""
    for key in list(slots):
        slot = slots[key]
        if slot.entries or slot.busy or slot.lock.locked():
            continue
        if not slot.offered_recently(now) and slot.recent_failure(now) is None:
            del slots[key]


async def async_login(
    hass: HomeAssistant, username: str, password: str
) -> CloudAccount:
    """A fresh login, outside the registry -- for the config flow, which
    must check the credentials the user just typed rather than reuse
    anything. Raises the library's CloudError subclasses."""
    account = await CloudAccount.login(
        async_get_clientsession(hass),
        username,
        password,
        cloud_country(hass),
        app_id=new_app_id(),
    )
    _log_login(account)
    return account


@callback
def async_peek(
    hass: HomeAssistant, username: str, password: str
) -> CloudAccount | None:
    """The account an entry or the config flow already holds for these
    credentials, without logging in -- None when there is none. For the
    config flow, to read a robot's details from a login that exists
    anyway."""
    slot = _slots(hass).get(_key(username, password, cloud_country(hass)))
    return slot.account if slot is not None else None


@callback
def async_offer(
    hass: HomeAssistant, account: CloudAccount, username: str, password: str
) -> None:
    """Hand a login the config flow has just made to the entries that start next.

    Always taken, as the newest there is: after a new password or saved options, the entry would
    log in again seconds later. An entry that holds the older one keeps it.
    """
    now = time.monotonic()
    slots = _slots(hass)
    _prune(slots, now)
    slot = slots.setdefault(_key(username, password, cloud_country(hass)), _Slot())
    if slot.account is not account:
        # A login the slot already holds (the config flow read a robot
        # from it) keeps its age -- the age decides whether a token
        # without an expiry is renewed before a Prime robot uses it.
        slot.account = account
        slot.login_at = now
    slot.offered_at = now
    slot.failure = None


async def async_acquire(
    hass: HomeAssistant,
    entry_id: str,
    username: str,
    password: str,
    *,
    mqtt_blid: str | None = None,
) -> CloudAccount:
    """The account for these credentials; logs in only when nobody holds it.

    `mqtt_blid`: a Prime robot whose token must be valid for PRIME_TOKEN_MARGIN_SECONDS more.
    Raises the library's CloudError subclasses. Release with async_release().
    Why: docs/development/account.md#one-login-for-all-robots
    """
    slots = _slots(hass)
    _prune(slots, time.monotonic())
    slot = slots.setdefault(_key(username, password, cloud_country(hass)), _Slot())
    slot.busy += 1
    try:
        async with slot.lock:
            account = await _async_account(hass, slot, entry_id, username, password)
            if mqtt_blid is not None:
                await _async_fresh_for_mqtt(slot, account, mqtt_blid)
            slot.entries.add(entry_id)
            slot.offered_at = None
            return account
    finally:
        slot.busy -= 1


async def _async_account(
    hass: HomeAssistant, slot: _Slot, entry_id: str, username: str, password: str
) -> CloudAccount:
    """The slot's account, logging in if it has none. Called under the
    slot's lock."""
    if slot.account is not None:
        others = len(slot.entries - {entry_id})
        _LOGGER.debug(
            "iRobot cloud: %s shares the login of %d other entr%s",
            entry_id, others, "y" if others == 1 else "ies",
        )
        return slot.account
    _raise_recent_failure(slot, entry_id)
    try:
        account = await CloudAccount.login(
            async_get_clientsession(hass),
            username,
            password,
            cloud_country(hass),
            app_id=new_app_id(),
        )
    except CloudError as exc:
        _remember_failure(slot, exc)
        raise
    slot.account = account
    slot.login_at = time.monotonic()
    slot.failure = None
    _log_login(account)
    return account


async def _async_fresh_for_mqtt(slot: _Slot, account: CloudAccount, blid: str) -> None:
    """Log in again when the token for `blid` is about to expire. Under the slot's lock.

    A token without an expiry is judged by the login's age. A failure answers for the others
    like a failed login.
    """
    remaining = account.login_result.token_for_blid(blid).seconds_until_expiry()
    if remaining is None:
        age = time.monotonic() - slot.login_at
        if age < PRIME_TOKEN_MARGIN_SECONDS:
            return
        why = f"no expiry, login {age:.0f} s old"
    elif remaining >= PRIME_TOKEN_MARGIN_SECONDS:
        return
    else:
        why = f"{remaining:.0f} s left"
    _raise_recent_failure(slot, blid)
    _LOGGER.debug("iRobot cloud: MQTT token for %s: %s; logging in again", blid, why)
    try:
        await account.relogin()
    except CloudError as exc:
        _remember_failure(slot, exc)
        raise
    slot.login_at = time.monotonic()
    slot.failure = None


def _raise_recent_failure(slot: _Slot, who: str) -> None:
    failure = slot.recent_failure(time.monotonic())
    if failure is None:
        return
    _LOGGER.debug(
        "iRobot cloud: login for %s failed %.0f s ago (%s); not trying again yet",
        who, time.monotonic() - slot.failed_at, failure.reason,
    )
    # A fresh traceback each time: the same exception object is raised
    # for every entry that asks, and would otherwise collect them all.
    raise failure.with_traceback(None)


def _remember_failure(slot: _Slot, exc: CloudError) -> None:
    slot.failure = exc
    slot.failed_at = time.monotonic()


@callback
def async_release(hass: HomeAssistant, entry_id: str) -> None:
    """The entry no longer uses its account. The last entry out drops it
    and the next one to start logs in again -- unless somebody is about
    to take it, or the config flow has just handed it over."""
    now = time.monotonic()
    slots = _slots(hass)
    for slot in slots.values():
        if entry_id not in slot.entries:
            continue
        slot.entries.discard(entry_id)
        if not slot.entries and not slot.busy and not slot.offered_recently(now):
            slot.account = None
    _prune(slots, now)


@callback
def async_diagnostics(hass: HomeAssistant, entry_id: str) -> dict[str, Any]:
    """This entry's share of its account, for the diagnostics.

    Why: docs/development/account.md#never-written-down
    """
    now = time.monotonic()
    for slot in _slots(hass).values():
        if entry_id not in slot.entries:
            continue
        failure = slot.recent_failure(now)
        robots = _robot_count(slot.account)
        return {
            "shares_login": True,
            "entries_sharing": len(slot.entries),
            "login_age_s": round(now - slot.login_at) if slot.login_at else None,
            "robots_on_account": robots,
            "ownership_conflicts_on_account": _conflict_count(slot.account),
            "acquire_in_progress": slot.busy,
            "recent_failure_reason": str(failure.reason) if failure is not None else None,
            "recent_failure_age_s": round(now - slot.failed_at) if failure is not None else None,
        }
    return {"shares_login": False}


def robot_password_of(account: CloudAccount | None, blid: str) -> str | None:
    """The local password of one robot, as the login names it. None when
    the login does not list the robot or has none for it."""
    if account is None:
        return None
    robots: Any = account.login_result.raw.get("robots")
    info = robots.get(blid) if isinstance(robots, dict) else None
    password = info.get("password") if isinstance(info, dict) else None
    return password if isinstance(password, str) and password else None


def _robot_count(account: CloudAccount | None) -> int | None:
    if account is None:
        return None
    robots: Any = account.login_result.raw.get("robots")
    return len(robots) if isinstance(robots, dict) else None


def _conflict_count(account: CloudAccount | None) -> int | None:
    """How many robots the login names as owned by another account. Never their ids."""
    if account is None:
        return None
    conflicted: Any = getattr(account.login_result, "conflicted_robots", ())
    return len(conflicted) if isinstance(conflicted, tuple) else None


def _log_login(account: CloudAccount) -> None:
    """Which robots and which fields came back, never the values.

    Why: docs/development/account.md#never-written-down
    """
    robots: Any = account.login_result.raw.get("robots", {})
    if not isinstance(robots, dict):
        robots = {}
    _first: Any = next(iter(robots.values()), {})
    _LOGGER.info("iRobot cloud: logged in, %d robot(s) on the account", len(robots))
    _LOGGER.debug(
        "iRobot cloud: robots -- keys=%s  first_robot_fields=%s",
        sorted(robots),
        sorted(_first) if isinstance(_first, dict) else type(_first).__name__,
    )
