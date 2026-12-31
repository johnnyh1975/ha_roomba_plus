"""The last log lines, for the diagnostics. Cleaned when they are read.

The level stays as the user has it, and is in the file.
Why: docs/development/diagnostics.md#what-it-knows-from-before
"""
from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, quote_plus

from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .debug_capture import LOGGERS, MAX_LINE_CHARS, REDACTED, format_record, redact_text

#: Lines of any level, and different warnings and errors.
MAX_LINES = 300
MAX_PROBLEMS = 50

#: Entry values that never belong in a download, whatever they look like.
_ENTRY_VALUES = ("host", "password", "irobot_username", "irobot_password")

_OURS = tuple(LOGGERS)


@dataclass
class _Problem:
    """One warning or error, and how often it came."""

    first: str
    last: str
    line: str
    count: int = 1


def _is_ours(name: str) -> bool:
    return any(name == own or name.startswith(f"{own}.") for own in _OURS)


def _as_logged(value: str) -> set[str]:
    """A value as a line may have it: itself, in a URL, and inside a
    printed dict or JSON, where quotes and backslashes are escaped."""
    return {
        value, quote(value, safe=""), quote_plus(value),
        repr(value)[1:-1], json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1],
    }


class LogRing(logging.Handler):
    """Keeps the last lines. On the root logger: see the module text."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self._lines: deque[str] = deque(maxlen=MAX_LINES)
        self._problems: OrderedDict[tuple[Any, ...], _Problem] = OrderedDict()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._keep(record)
        except Exception:  # noqa: BLE001 -- a log handler must never raise
            self.handleError(record)

    def _keep(self, record: logging.LogRecord) -> None:
        ours = _is_ours(record.name)
        if not ours and record.levelno < logging.WARNING:
            return
        # Twice what is shown: cut before redacting, a secret at the end
        # could lose the part it is recognised by.
        line = format_record(record)[:MAX_LINE_CHARS * 2]
        if not ours and not any(own in line for own in (DOMAIN, *_OURS)):
            return
        self._lines.append(line)
        if record.levelno < logging.WARNING:
            return
        when = line[:19]
        kind = record.exc_info[0] if record.exc_info else None
        key = (record.name, record.lineno, str(record.msg)[:200], kind)
        known = self._problems.pop(key, None)
        if known is None:
            known = _Problem(first=when, last=when, line=line)
        else:
            known.last, known.line = when, line
            known.count += 1
        self._problems[key] = known
        if len(self._problems) > MAX_PROBLEMS:
            self._problems.popitem(last=False)

    def report(self, hass: HomeAssistant) -> dict[str, Any]:
        """For the diagnostics download, redacted."""
        robot_ids: list[str] = []
        private: set[str] = set()
        for entry in hass.config_entries.async_entries(DOMAIN):
            blid = entry.data.get("blid")
            if isinstance(blid, str):
                robot_ids.append(blid)
            private.update(
                form for key in _ENTRY_VALUES
                if isinstance(value := entry.data.get(key), str) and len(value) > 3
                for form in _as_logged(value)
            )
        values = re.compile(
            "|".join(
                rf"(?<!\w){re.escape(v)}(?!\w)" for v in sorted(private, key=len, reverse=True)
            ) or r"(?!)"
        )

        def _clean(line: str) -> str:
            return redact_text(values.sub(REDACTED, line), robot_ids)[:MAX_LINE_CHARS]

        self.acquire()
        try:
            lines = list(self._lines)
            problems = [
                (p.count, p.first, p.last, p.line) for p in self._problems.values()
            ]
        finally:
            self.release()
        return {
            "levels": {
                name: logging.getLevelName(logging.getLogger(name).getEffectiveLevel())
                for name in LOGGERS
            },
            "problems": [
                {"count": count, "first": first, "last": last, "line": _clean(line)}
                for count, first, last, line in problems
            ],
            "lines": [_clean(line) for line in lines],
        }


#: One for the process, as the loggers are.
_RING = LogRing()


@callback
def async_install() -> None:
    """Start keeping lines. Safe to call again."""
    root = logging.getLogger()
    if _RING not in root.handlers:
        root.addHandler(_RING)


def report(hass: HomeAssistant) -> dict[str, Any]:
    """The kept lines, redacted, for the diagnostics download."""
    return _RING.report(hass)
