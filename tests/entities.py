"""Entities for tests, built by their own constructors.

`object.__new__(SomeEntity)` skips `__init__`, so the entity lacks every
attribute the test did not think of. `built(SomeEntity)` runs the real
constructor on an idle robot; the test then replaces what it is about.
"""
from __future__ import annotations

import inspect
from typing import Any, TypeVar
from unittest.mock import MagicMock

from custom_components.roomba_plus.geometry_store import GeometryStore
from custom_components.roomba_plus.grid_store import GridStore
from custom_components.roomba_plus.map_renderer import RendererConfig
from custom_components.roomba_plus.models import MapCapability
from tests.clients import classic_client, prime_client, rest_client
from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.runtime_data import BLID, prime_data, runtime_data

EntityT = TypeVar("EntityT")


def _first_listed(cls: type, kind: str) -> Any:
    """The first description of this kind that the entity's module lists."""
    return next(
        value[0] for value in vars(inspect.getmodule(cls)).values()
        if isinstance(value, (tuple, list)) and value and type(value[0]).__name__ == kind
    )


def built(cls: type[EntityT], **given: Any) -> EntityT:
    """One entity. `given` names constructor arguments; the ones left out
    are a robot that reports nothing and an entry with empty options."""
    signature = inspect.signature(cls)
    data = given.get("data") or (
        prime_data() if cls.__name__.startswith("Prime")
        else runtime_data(roomba=classic_client(master_state={"state": {"reported": {}}}))
    )
    usual: dict[str, Any] = {
        "roomba": data.roomba,
        "blid": BLID,
        "config_entry": make_entry(runtime_data=data, title="Robot", entry_id="entry"),
        "data": data,
        "prime_robot": prime_client(),
        "rest": rest_client(),
        "coordinator": MagicMock(data=None),
        "grid_store": GridStore(),
        "config": RendererConfig(),
        "renderer": None,
        "map_capability": MapCapability.NONE,
        "hass": hass_mock(),
        "points2d": [], "regions": [], "geometry_store": GeometryStore(),
        "pmap_id": "M1", "region_id": "3", "region_name": "Kitchen",
        "part_id": "1", "favorite_id": "f1", "name": "Name",
        "container_id": "c1", "schedule_id": "s1",
    }
    for name in ("description", "command"):
        if name in signature.parameters and name not in given:
            usual[name] = _first_listed(cls, str(signature.parameters[name].annotation))
    wanted = [
        name for name, parameter in signature.parameters.items()
        if parameter.default is parameter.empty
        or name in ("config_entry", *given)
    ]
    return cls(**{name: given[name] if name in given else usual[name] for name in wanted})
