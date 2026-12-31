"""The errors that belong to an operation, to be caught by name, and `log_unexpected`
for any other.

Why: docs/development/errors.md#what-is-caught
"""

from __future__ import annotations

import logging
from typing import Any, Final

import aiohttp
from homeassistant.exceptions import HomeAssistantError
from roombapy_prime import CloudError

#: iRobot's cloud did not answer, or not as it should.
CLOUD_ERRORS: Final = (CloudError, aiohttp.ClientError, TimeoutError)

#: A file of Home Assistant's storage could not be read or written.
STORE_ERRORS: Final = (HomeAssistantError, OSError, NotImplementedError)

#: Data from outside, or from an older version, that does not have the expected form.
FORM_ERRORS: Final = (AttributeError, LookupError, TypeError, ValueError)

#: A stored file that cannot be read, or not understood.
RESTORE_ERRORS: Final = (*STORE_ERRORS, *FORM_ERRORS)

_logged: set[tuple[str, str]] = set()


def log_unexpected(
    logger: logging.Logger | logging.LoggerAdapter[Any], message: str, *args: object
) -> None:
    """Log the error being handled: a fault of ours that must not stop what goes on around it.

    With its traceback, as an error the first time and at debug after that.
    """
    name = logger.logger.name if isinstance(logger, logging.LoggerAdapter) else logger.name
    first = (name, message) not in _logged
    _logged.add((name, message))
    logger.log(logging.ERROR if first else logging.DEBUG, message, *args, exc_info=True)
