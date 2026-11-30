"""commands.py: one place builds every start and region command (4.7-5).

`tests/fixtures/command_payloads.json` was written by the code BEFORE
the command building moved into `commands.py`: every path that sends a
start or region command, driven by `tests/command_matrix.py` with the
same inputs. After the move each path must send the same, except where
`DECIDED` names a change on purpose (claude/KONZEPT_4_7_BEFEHLSBAU.md,
E1-E6), with the value it sends now.

To write the fixture again (only on purpose):
    ROOMBA_PLUS_WRITE_COMMAND_FIXTURE=1 pytest tests/test_commands.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.command_matrix import record_all

FIXTURE = Path(__file__).parent / "fixtures" / "command_payloads.json"

#: Scenario key -> what it sends now, for every change made on purpose.
DECIDED: dict[str, object] = {}


@pytest.mark.asyncio
async def test_every_path_sends_what_it_sent_before_or_what_was_decided(hass, monkeypatch):
    recorded = await record_all(hass, monkeypatch)
    if os.environ.get("ROOMBA_PLUS_WRITE_COMMAND_FIXTURE"):
        FIXTURE.write_text(json.dumps(recorded, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    before = json.loads(FIXTURE.read_text(encoding="utf-8"))
    expected = {**before, **DECIDED}
    assert sorted(recorded) == sorted(expected)
    changed = {k: (expected[k], recorded[k]) for k in expected if expected[k] != recorded[k]}
    assert changed == {}
