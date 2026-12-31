"""Tells what fails once from what has never worked.

Why: docs/development/diagnostics.md#what-has-never-worked-is-a-fault
"""

from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: Two: the first try can fail while everything starts.
_ESCALATE_AFTER = 2

#: site -> [failures since the last success, ever succeeded, reported]
_STATE: dict[str, list[Any]] = {}


def reset_for_tests() -> None:
    """Forgets everything. Only for tests, which must not leak into
    each other through module state."""
    _STATE.clear()


def record_success(site: str) -> None:
    """This code path works, so future failures here are transient."""
    entry = _STATE.setdefault(site, [0, False, False])
    entry[0] = 0
    entry[1] = True


def record_failure(site: str, detail: str = "") -> bool:
    """Records a failure and says whether it looks structural.

    Returns True exactly once per site, on the failure that crosses the
    threshold while the site has never succeeded. Once is deliberate:
    the point is to be noticed, not to fill a log.
    """
    entry = _STATE.setdefault(site, [0, False, False])
    entry[0] += 1
    if entry[1] or entry[2] or entry[0] < _ESCALATE_AFTER:
        return False
    entry[2] = True
    _LOGGER.warning(
        "roomba_plus: %s has failed %d times and has never once succeeded. "
        "That is not a hiccup -- it is a code path that cannot work, and it "
        "will look like missing data rather than an error. Please report this "
        "with a diagnostics download.%s",
        site, entry[0], f" Detail: {detail}" if detail else "",
    )
    return True


def diagnostic_info() -> dict[str, dict[str, Any]]:
    """What has never worked, for a diagnostics download.

    Only the sites that have failed and never succeeded -- a healthy
    install produces an empty dict, and anything listed here is a lead.
    """
    return {
        site: {"failures": entry[0], "ever_succeeded": entry[1]}
        for site, entry in _STATE.items()
        if entry[0] and not entry[1]
    }
