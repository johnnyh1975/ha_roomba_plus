"""Entities for tests, built by their own constructors.

`object.__new__(SomeEntity)` skips `__init__`, so the entity lacks every
attribute the test did not think of. `built(SomeEntity)` runs the real
constructor on an idle robot; the test then replaces what it is about.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any, TypeVar
from unittest.mock import MagicMock

from custom_components.roomba_plus.models import MapCapability
from tests.runtime_data import BLID, runtime_data

EntityT = TypeVar("EntityT")


def built(cls: type[EntityT], **given: Any) -> EntityT:
    """One entity. `given` names constructor arguments; the ones left out
    are a robot that reports nothing and an entry with empty options."""
    usual: dict[str, Any] = {
        "roomba": SimpleNamespace(master_state={"state": {"reported": {}}}),
        "blid": BLID,
        "config_entry": SimpleNamespace(
            runtime_data=runtime_data(), options={}, data={}, title="Robot", entry_id="entry"
        ),
        "renderer": None,
        "map_capability": MapCapability.NONE,
        "hass": MagicMock(),
    }
    wanted = [
        name for name, parameter in inspect.signature(cls).parameters.items()
        if parameter.default is parameter.empty
        or name in ("config_entry", *given)
    ]
    return cls(**{name: given[name] if name in given else usual[name] for name in wanted})
