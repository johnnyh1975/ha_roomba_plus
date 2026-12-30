"""The runtime data of a config entry, for tests.

The real `RoombaData`, so that a test cannot hand the code a field that
does not exist, or miss that one was renamed. A field the test does not
name has the value a fresh setup gives it.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import re
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, NonCallableMock

from custom_components.roomba_plus import models
from custom_components.roomba_plus.models import ConnectionType, RoombaData
from tests.clients import calls_must_fit, classic_client, prime_client, set_by_constructor

BLID = "0123456789ABCDEF"


def runtime_data(*, reported: dict[str, Any] | None = None, **fields: Any) -> RoombaData:
    """`RoombaData` with these fields. `reported` is what a Classic robot
    reports, for a test that needs no more of the client than that."""
    if reported is not None:
        fields["roomba"] = SimpleNamespace(master_state={"state": {"reported": reported}})
    return RoombaData(**{"blid": BLID, **fields})


def prime_data(**fields: Any) -> RoombaData:
    """`RoombaData` of a Prime robot: its client and its coordinators, which
    answer nothing of their own."""
    robot = prime_client()
    return runtime_data(**{
        "connection_type": ConnectionType.CLOUD_ONLY,
        "prime_robot": robot, "prime_rest": robot, "hass_ref": MagicMock(),
        **{f"prime_{name}coordinator": MagicMock() for name in ("", "status_", "parts_", "schedule_")},
        **fields,
    })


def let_robot_report(data: RoombaData, reported: dict[str, Any]) -> None:
    """The Classic robot of `data` reports this from now on."""
    if data.roomba is None:
        data.roomba = classic_client()
    data.roomba.master_state = {"state": {"reported": reported}}


def set_cloud(data: RoombaData, on: bool) -> None:
    """The iRobot cloud of `data` has answered, or is not set up."""
    if not on:
        data.cloud_coordinator = None
    elif data.cloud_coordinator is None:
        data.cloud_coordinator = MagicMock(data={})


@functools.cache
def class_of_field(name: str) -> type | None:
    """The class of ours that this field of `RoombaData` holds."""
    for word in re.findall(r"\w+", str(RoombaData.__annotations__.get(name, ""))):
        for path in Path(models.__file__).parent.glob("*.py"):
            if re.search(rf"^class {word}\b", path.read_text(encoding="utf-8"), re.M):
                found: type = getattr(importlib.import_module(f"custom_components.roomba_plus.{path.stem}"), word)
                return found
    return None


def _knows_its_class(mock: Any, cls: type) -> None:
    """Give a plain mock the names and the methods' signatures of `cls`."""
    mock.mock_add_spec(sorted({*dir(cls), *set_by_constructor(cls)}))
    for name in dir(cls):
        method = inspect.getattr_static(cls, name)
        if inspect.isfunction(method) and not name.startswith("__"):
            if inspect.iscoroutinefunction(method) and name not in {*vars(mock), *mock._mock_children}:
                setattr(mock, name, AsyncMock(return_value=MagicMock()))
            child = getattr(mock, name)
            if isinstance(child, NonCallableMock):
                calls_must_fit(child, name, [inspect.signature(method)])


def mocks_know_their_class(monkeypatch: Any) -> None:
    """A mock put into `RoombaData` as a store or a coordinator answers
    what the real one answers."""
    def set_field(self: RoombaData, name: str, value: Any) -> None:
        if isinstance(value, NonCallableMock) and value._mock_methods is None:
            cls = class_of_field(name)
            if isinstance(cls, type) and not issubclass(cls, Enum):
                _knows_its_class(value, cls)
        object.__setattr__(self, name, value)

    monkeypatch.setattr(RoombaData, "__setattr__", set_field)
