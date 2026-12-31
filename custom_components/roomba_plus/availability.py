"""Whether a robot is reachable, for the entities that show what it does now.

A module-level table by robot id: many Classic entities have no entry to ask.
Why: docs/development/vacuum.md#only-what-is-true-now-becomes-unavailable
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from itertools import chain, repeat
from typing import TYPE_CHECKING, Any

from roombapy_prime.models import ConnectionStatusShadow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN
from .expected_errors import CLOUD_ERRORS

if TYPE_CHECKING:
    from .prime_coordinator import PrimeCoordinator, PrimeStatusCoordinator

_LOGGER = logging.getLogger(__name__)

#: Longer than a short loss of Wi-Fi.
LOCAL_UNAVAILABLE_GRACE_SEC = 60

_SIGNAL = f"{DOMAIN}_local_availability_{{blid}}"

_AVAILABLE: dict[str, bool] = {}


def local_availability_signal(blid: str) -> str:
    """The signal for one robot."""
    return _SIGNAL.format(blid=blid)


def is_locally_available(blid: str) -> bool:
    """Whether its live values are current. A robot nobody watches counts as available."""
    return _AVAILABLE.get(blid, True)


class LocalAvailabilityWatcher:
    """For a Classic robot: from the state of its local connection."""

    def __init__(self, hass: HomeAssistant, roomba: Any, blid: str) -> None:
        self._hass = hass
        self._roomba = roomba
        self._blid = blid
        self._cancel_timer: Callable[[], None] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._stopped = False

    def start(self) -> None:
        """Follow the connection."""
        _AVAILABLE[self._blid] = True
        register = getattr(self._roomba, "register_on_connection_state_callback", None)
        if register is None:
            # Without it, everything stays available.
            _LOGGER.debug(
                "Roomba+: client has no connection-state callback; "
                "live entities will not follow the local connection"
            )
            return
        self._unsubscribe = register(self._on_connection_state)

    @callback
    def stop(self) -> None:
        """Stop, and forget the robot. Can be called twice."""
        self._stopped = True
        self._cancel_pending()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        _AVAILABLE.pop(self._blid, None)

    @callback
    def _on_connection_state(self, state: str, _error: str | None = None) -> None:
        """roombapy calls this in the event loop."""
        if self._stopped:
            return
        if state == "connected":
            self._cancel_pending()
            if not _AVAILABLE.get(self._blid, True):
                _LOGGER.info("Roomba+: %s reconnected; live state is current again", self._blid)
                self._set(True)
            return
        # A second message must not start the minute again.
        if self._cancel_timer is None and _AVAILABLE.get(self._blid, True):
            self._cancel_timer = async_call_later(
                self._hass, LOCAL_UNAVAILABLE_GRACE_SEC, self._grace_expired
            )

    @callback
    def _grace_expired(self, _now: Any) -> None:
        self._cancel_timer = None
        if self._stopped or self._currently_connected():
            return
        _LOGGER.info(
            "Roomba+: %s unreachable for %ss; marking live state unavailable",
            self._blid, LOCAL_UNAVAILABLE_GRACE_SEC,
        )
        self._set(False)

    def _currently_connected(self) -> bool:
        """Asked when the minute is over."""
        return bool(getattr(self._roomba, "connected", False))

    @callback
    def _cancel_pending(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _set(self, available: bool) -> None:
        _AVAILABLE[self._blid] = available
        async_dispatcher_send(self._hass, local_availability_signal(self._blid), available)


class PrimeAvailabilityWatcher(LocalAvailabilityWatcher):
    """For a Prime robot: our own connection and the robot's, both must stand.

    While it is unavailable its shadows are read again, less and less often.
    Why: docs/development/prime-robots.md#after-an-outage-the-state-is-read-again
    """

    #: Seconds before each reading. The last one repeats.
    REREAD_DELAYS_SEC = (0, 60, 120, 240, 480, 900)
    #: After this a reading has failed.
    REREAD_TIMEOUT_SEC = 120

    def __init__(
        self,
        hass: HomeAssistant,
        blid: str,
        prime_coordinator: PrimeCoordinator | None,
        status_coordinator: PrimeStatusCoordinator | None,
    ) -> None:
        super().__init__(hass, None, blid)
        self._prime = prime_coordinator
        self._status = status_coordinator
        self._listeners: list[Callable[[], None]] = []
        self._reread_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Follow both coordinators."""
        _AVAILABLE[self._blid] = True
        for coordinator in (self._prime, self._status):
            if coordinator is not None:
                self._listeners.append(coordinator.async_add_listener(self._evaluate))
        self._evaluate()

    @callback
    def stop(self) -> None:
        for remove in self._listeners:
            remove()
        self._listeners.clear()
        self._stop_rereading()
        super().stop()

    @callback
    def _set(self, available: bool) -> None:
        super()._set(available)
        self._stop_rereading()
        if not available and self._status is not None:
            self._reread_task = self._hass.async_create_background_task(
                self._async_reread(), f"roomba_plus_prime_reread_{self._blid}"
            )

    @callback
    def _stop_rereading(self) -> None:
        task, self._reread_task = self._reread_task, None
        # A reading that finds the robot back ends here by itself.
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _async_reread(self) -> None:
        """Read the state again until the robot is available."""
        status = self._status
        if status is None:
            return
        task = asyncio.current_task()
        for delay in chain(self.REREAD_DELAYS_SEC, repeat(self.REREAD_DELAYS_SEC[-1])):
            await asyncio.sleep(delay)
            try:
                async with asyncio.timeout(self.REREAD_TIMEOUT_SEC):
                    answered = await status.async_reread()
            except TimeoutError:
                answered = False
            except CLOUD_ERRORS:  # the next attempt may work
                _LOGGER.warning(
                    "Roomba+: re-reading the state of %s failed", self._blid, exc_info=True
                )
                answered = False
            if answered and self._prime is not None:
                self._prime.note_connection_works()
            if self._reread_task is not task:
                return

    def _currently_connected(self) -> bool:
        if self._prime is not None and not self._prime.last_update_success:
            return False
        data = self._status.data if self._status is not None else None
        raw = data.get("rw-constatus") if isinstance(data, dict) else None
        if raw is None:
            return True
        try:
            connected = ConnectionStatusShadow.from_json(raw).connected
        except (TypeError, ValueError, KeyError, AttributeError):
            return True
        # None is unknown. Only False is an outage.
        return connected is not False

    @callback
    def _evaluate(self) -> None:
        self._on_connection_state(
            "connected" if self._currently_connected() else "disconnected"
        )
