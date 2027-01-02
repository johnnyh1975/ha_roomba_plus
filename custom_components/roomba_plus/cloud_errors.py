"""Why the cloud failed, in the user's language.

`exceptions.cloud_<reason>` for a failed setup, `config.error` and `options.error` for the
login dialogs.
Why: docs/development/account.md#the-reason-is-a-text-not-the-librarys-words
"""
from __future__ import annotations

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations
from roombapy_prime import CloudError, CloudErrorReason

from .const import DOMAIN

#: Reasons only an open MQTT connection can produce. A login form never
#: sees them, so the forms carry no text for them.
MQTT_REASONS: frozenset[CloudErrorReason] = frozenset({
    CloudErrorReason.NOT_CONNECTED,
    CloudErrorReason.CONNECT_REFUSED,
    CloudErrorReason.PUBLISH_NOT_DELIVERED,
    CloudErrorReason.SUBSCRIPTION_NOT_SENT,
    CloudErrorReason.SUBSCRIPTION_REJECTED,
    CloudErrorReason.SHADOW_REJECTED,
})

#: Reasons about one robot, which a login cannot have.
ROBOT_REASONS: frozenset[CloudErrorReason] = frozenset({
    CloudErrorReason.NOT_SUPPORTED,
    CloudErrorReason.ROBOT_DID_NOT_REACT,
    CloudErrorReason.LOCAL_PASSWORD_REJECTED,
    CloudErrorReason.ROOM_UNKNOWN,
    CloudErrorReason.FAVORITE_UNKNOWN,
    CloudErrorReason.SCHEDULE_UNKNOWN,
    CloudErrorReason.SCHEDULE_DAY_TAKEN,
    CloudErrorReason.SCHEDULE_TOO_CLOSE,
    CloudErrorReason.SCHEDULES_FULL,
    CloudErrorReason.ROBOT_OFFLINE,
    CloudErrorReason.INVALID_ARGUMENT,
})

#: Reasons a login form can show.
FLOW_REASONS: frozenset[CloudErrorReason] = (
    frozenset(CloudErrorReason) - MQTT_REASONS - ROBOT_REASONS)


def reason_of(exc: BaseException) -> CloudErrorReason:
    """The reason of a CloudError. The library wraps its own transport
    failures, but a caller's own `asyncio.timeout()` or a bare aiohttp
    error can still arrive here, and those have an obvious reason too.
    UNKNOWN for anything else, and for a reason this integration has no
    text for yet (a newer library)."""
    if isinstance(exc, CloudError):
        try:
            return CloudErrorReason(exc.reason)
        except ValueError:
            return CloudErrorReason.UNKNOWN
    if isinstance(exc, TimeoutError):
        return CloudErrorReason.TIMEOUT
    if isinstance(exc, aiohttp.ClientError):
        return CloudErrorReason.CONNECTION_FAILED
    return CloudErrorReason.UNKNOWN


def is_locked(exc: BaseException) -> bool:
    """iRobot has locked the account for a while. The library raises the
    same class as for a wrong password; this one clears by itself, and
    entering the password again extends it."""
    return reason_of(exc) is CloudErrorReason.ACCOUNT_LOCKED


def translation_key(exc: BaseException) -> str:
    """`exceptions.<key>` for this error."""
    return f"cloud_{reason_of(exc).value}"


def translation_placeholders(exc: BaseException) -> dict[str, str]:
    """What the message needs: nothing. An error does not carry the HTTP status, so no text may
    name it.
    """
    del exc
    return {}


def flow_error(exc: BaseException) -> str:
    """`config.error.<key>` / `options.error.<key>` for a failed login."""
    reason = reason_of(exc)
    if reason not in FLOW_REASONS:
        reason = CloudErrorReason.UNKNOWN
    return f"cloud_{reason.value}"


async def async_reason_text(hass: HomeAssistant, exc: BaseException) -> str:
    """The reason as a sentence, for a message that says more than it.

    A translated message cannot contain another, so it goes into the `{reason}` placeholder. The
    reason's name when no text loads; never raises.
    """
    key = f"component.{DOMAIN}.exceptions.{translation_key(exc)}.message"
    table = await async_get_translations(
        hass, hass.config.language, "exceptions", {DOMAIN}
    )
    return table.get(key) or reason_of(exc).value
