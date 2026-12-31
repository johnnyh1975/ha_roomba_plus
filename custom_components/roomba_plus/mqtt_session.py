"""Two corrections to roombapy 2.0.2, for as long as the installed one lacks them.

Why: docs/development/classic-robots.md#two-repairs-to-roombapy
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import types
from typing import Any, Self

import aiomqtt

_LOGGER = logging.getLogger(__name__)

# Attempts a caller stopped waiting for, until each is closed. The loop
# holds tasks weakly; without this one could be collected mid-connect.
_ABANDONED: set[asyncio.Future[Any]] = set()


#: How long a subscription waits for the robot's SUBACK before carrying
#: on without it. One that answers does so in milliseconds.
SUBSCRIBE_ACK_TIMEOUT = 3.0


class ClosingClient(aiomqtt.Client):
    """An aiomqtt client with the fixes roombapy 2.0.2 lacks.

    Each is switched by a class attribute, so a roombapy that carries one
    of them gets only the other (`ensure_installed`).
    """

    #: Close the socket of an enter that fails or is abandoned.
    close_abandoned = True
    #: Carry on when the robot does not acknowledge a subscription.
    tolerate_missing_suback = True

    async def __aenter__(self) -> Self:
        """Connect, and close the socket when that fails.

        A caller that gives up returns at once; the attempt is closed when it ends. Not `asyncio.shield`, which would log
        its timeout as an error.
        """
        if not self.close_abandoned:
            return await super().__aenter__()
        entering = asyncio.ensure_future(super().__aenter__())
        try:
            await asyncio.wait({entering})
        except asyncio.CancelledError:
            _ABANDONED.add(entering)
            entering.add_done_callback(
                lambda done: _close_abandoned(self, done)
            )
            raise
        try:
            return entering.result()
        except BaseException:
            _close_socket(self)
            raise

    async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        """Subscribe, and carry on when the robot does not answer. Any other error ends the session.

        Why: docs/development/classic-robots.md#two-repairs-to-roombapy
        """
        if not self.tolerate_missing_suback:
            return await super().subscribe(*args, **kwargs)
        try:
            async with asyncio.timeout(SUBSCRIBE_ACK_TIMEOUT):
                return await super().subscribe(
                    *args, **{**kwargs, "timeout": math.inf}
                )
        except TimeoutError:
            _LOGGER.debug(
                "The robot did not acknowledge the subscription within %.0fs; "
                "carrying on without it",
                SUBSCRIBE_ACK_TIMEOUT,
            )
            return None


def _close_abandoned(
    client: aiomqtt.Client, entering: asyncio.Future[Any]
) -> None:
    """Close an attempt its caller stopped waiting for.

    Its outcome is retrieved first: nobody else will, and asyncio would
    otherwise log a timeout nobody asked about as never retrieved.
    """
    _ABANDONED.discard(entering)
    if not entering.cancelled():
        entering.exception()
    _close_socket(client)


def _close_socket(client: aiomqtt.Client) -> None:
    """Close the socket of a session that never began.

    aiomqtt has no way to do it, only paho itself. This also ends its reader and its keepalive.
    """
    with contextlib.suppress(Exception):
        client._client._sock_close()  # noqa: SLF001


class _AiomqttView(types.ModuleType):
    """aiomqtt as roombapy sees it: everything the same but ``Client``."""

    def __init__(self, client: type[aiomqtt.Client]) -> None:
        super().__init__("aiomqtt")
        self.Client = client

    def __getattr__(self, name: str) -> Any:
        """Hand every other name through, so ``MqttError`` stays the class."""
        return getattr(aiomqtt, name)


def ensure_installed() -> bool:
    """Give roombapy the fixes it lacks, unless it lacks none.

    Returns whether the view is in place. Idempotent; called before every
    local connect rather than at import, so loading the integration has no
    effect on a library another integration may already be using.
    """
    try:
        from roombapy import roomba as roomba_module  # noqa: PLC0415
    except ImportError:
        return False
    close_abandoned = not hasattr(roomba_module, "_open_session")
    tolerate_missing_suback = not hasattr(roomba_module, "SUBSCRIBE_ACK_TIMEOUT")
    if not (close_abandoned or tolerate_missing_suback):
        # roombapy does both itself.
        return False
    current = getattr(roomba_module, "aiomqtt", None)
    if isinstance(current, _AiomqttView):
        return True
    if current is not aiomqtt:
        # Not the layout this was written for. Leave it alone rather than
        # replace something unknown.
        _LOGGER.debug(
            "roomba_plus: roombapy does not use aiomqtt as expected; "
            "its connect fixes are not applied"
        )
        return False
    client = type(
        "ClosingClient",
        (ClosingClient,),
        {
            "close_abandoned": close_abandoned,
            "tolerate_missing_suback": tolerate_missing_suback,
        },
    )
    roomba_module.aiomqtt = _AiomqttView(client)  # type: ignore[attr-defined]
    return True
