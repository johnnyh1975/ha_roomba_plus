"""The runtime data of a config entry, for tests.

The real `RoombaData`, so that a test cannot hand the code a field that
does not exist, or miss that one was renamed. A field the test does not
name has the value a fresh setup gives it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from custom_components.roomba_plus.models import RoombaData

BLID = "0123456789ABCDEF"


def runtime_data(*, reported: dict[str, Any] | None = None, **fields: Any) -> RoombaData:
    """`RoombaData` with these fields. `reported` is what a Classic robot
    reports, for a test that needs no more of the client than that."""
    if reported is not None:
        fields["roomba"] = SimpleNamespace(master_state={"state": {"reported": reported}})
    return RoombaData(**{"blid": BLID, **fields})
