"""Stand-ins for the libraries' clients that know what the clients can do.

A `MagicMock` answers any name and any argument, so a method that was
renamed, or called with an argument it does not take, passes. These have
only the names of the real classes, coroutines are awaited, and a call
must fit the real signature.

    robot = classic_client(master_state=...)
    robot = prime_client(get_dnd_settings=AsyncMock(return_value="dnd"))
    api = cloud_client()

For how the parts work together there are the fakes that answer like a
robot: `tests/replay.py` and `tests/fake_irobot_cloud.py`.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock, NonCallableMock

from roombapy import RoombaClient
from roombapy_prime import ClassicRestClient, PrimeRestClient, PrimeRobot


@functools.cache
def set_by_constructor(cls: type) -> frozenset[str]:
    """The names every instance has although the class has not."""
    names: set[str] = set()
    for base in cls.__mro__:
        names |= set(getattr(base, "__annotations__", ()))
        # `_reset()` stands in for a constructor in some stores.
        for made in ("__init__", "_reset"):
            method = vars(base).get(made)
            if inspect.isfunction(method):
                names |= set(method.__code__.co_names)
    return frozenset(names)


class ClientStandIn:
    """One client with the names of `classes`."""

    def __init__(self, *classes: type, **given: Any) -> None:
        self.__dict__["_classes"] = classes
        for name, value in given.items():
            setattr(self, name, value)

    def _real(self, name: str) -> list[Any]:
        """What the real clients have by this name; empty for a value their
        constructor sets."""
        found = [inspect.getattr_static(cls, name) for cls in self._classes if hasattr(cls, name)]
        if found or any(name in set_by_constructor(cls) for cls in self._classes):
            return found
        raise AttributeError(f"{' or '.join(c.__name__ for c in self._classes)} has no {name!r}")

    @property
    def mock_calls(self) -> list[Any]:
        """Every call the client got, method by method."""
        return [
            (name, *call) for name, value in self.__dict__.items()
            if isinstance(value, NonCallableMock) for call in value.mock_calls
        ]

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        real = self._real(name)
        # An AsyncMock's own answer would have coroutines for methods.
        value: Any = (
            AsyncMock(return_value=MagicMock()) if any(map(inspect.iscoroutinefunction, real))
            else MagicMock()
        )
        setattr(self, name, value)
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        real = self._real(name)
        methods = [member for member in real if inspect.isfunction(member)]
        if methods and isinstance(value, NonCallableMock):
            if inspect.iscoroutinefunction(methods[0]) and not isinstance(value, AsyncMock):
                raise TypeError(f"{name}() is a coroutine: give it an AsyncMock")
            calls_must_fit(value, name, [inspect.signature(method) for method in methods])
        self.__dict__[name] = value


def calls_must_fit(mock: Any, name: str, signatures: list[inspect.Signature]) -> None:
    """Refuse a call that no real method takes, as `create_autospec` does."""
    def check(_mock: Any, /, *args: Any, **kwargs: Any) -> None:
        refused = None
        for signature in signatures:
            try:
                signature.bind(None, *args, **kwargs)
            except TypeError as err:
                refused = err
            else:
                return
        raise TypeError(f"{name}(): {refused}")

    type(mock)._mock_check_sig = check


def classic_client(**given: Any) -> Any:
    """roombapy's client of one Classic robot."""
    return ClientStandIn(RoombaClient, **given)


def prime_client(**given: Any) -> Any:
    """roombapy-prime's robot and REST client in one: most tests use one
    object for both."""
    return ClientStandIn(PrimeRobot, PrimeRestClient, **given)


def rest_client(**given: Any) -> Any:
    """roombapy-prime's REST client of the Prime cloud alone."""
    return ClientStandIn(PrimeRestClient, **given)


def cloud_client(**given: Any) -> Any:
    """roombapy-prime's REST client of the Classic cloud."""
    return ClientStandIn(ClassicRestClient, **given)
