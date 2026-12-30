"""A config entry, for tests.

A `MagicMock` in its place answers any name and hands out runtime data
with every field filled, so code that asks for a field the robot does not
have, or that a renamed one, passes. This one has the names of the real
`ConfigEntry` only, no options, and the real `RoombaData`.

    entry = make_entry()
    entry = make_entry(options={...}, runtime_data=prime_data())
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntry

from tests.clients import set_by_constructor
from tests.conftest import close_entry_tasks
from tests.runtime_data import BLID, runtime_data as real_runtime_data


def make_entry(**given: Any) -> Any:
    entry = MagicMock()
    entry.mock_add_spec(sorted({*dir(ConfigEntry), *set_by_constructor(ConfigEntry)}))
    close_entry_tasks(entry)  # a task handed to it is not left unawaited
    for name, value in {"options": {}, "data": {"blid": BLID}, "runtime_data": None, **given}.items():
        setattr(entry, name, value)
    if entry.runtime_data is None:
        entry.runtime_data = real_runtime_data()
    return entry
