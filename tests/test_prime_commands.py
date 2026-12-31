"""Tests for prime_commands.py."""

from __future__ import annotations

from tests.config_entries import make_entry
from types import SimpleNamespace

import pytest

from custom_components.roomba_plus.models import ConnectionType
from custom_components.roomba_plus.prime_commands import paused_mission, start_verb
from tests.runtime_data import runtime_data


def _entry(status, connection_type=ConnectionType.CLOUD_ONLY):
    shadows = {} if status is None else {"ro-currentstate": {"cleanMissionStatus": status}}
    return make_entry(runtime_data=runtime_data(
        connection_type=connection_type, roomba=None, prime_robot=None,
        prime_status_coordinator=SimpleNamespace(data=shadows),
        prime_stopped_mission=None,
    ))


class TestAPausedMissionIsResumed:
    """#379: a `start` ends a paused Prime mission and begins a new one."""

    @pytest.mark.parametrize(("phase", "cycle"), [
        ("stop", "clean"),    # paused, prime_mini_ha_room_stopped_sent_home
        ("charge", "clean"),  # charging mid-mission: where the app resumed
    ])
    def test_standing_still_in_an_open_mission(self, phase, cycle):
        entry = _entry({"phase": phase, "cycle": cycle, "operatingMode": 2})
        assert paused_mission(entry).operating_mode == 2
        assert start_verb(entry) == "resume"

    @pytest.mark.parametrize("status", [
        {"phase": "stop", "cycle": "none"},       # stopped: nothing is left
        {"phase": "charge", "cycle": "none"},     # on its dock
        {"phase": "run", "cycle": "clean"},       # cleaning
        {"phase": "stuck", "cycle": "clean"},     # an error, not a pause
        {"phase": "hmUsrDock", "cycle": "dock"},  # on its way home
        {"phase": "evac", "cycle": "evac"},
        {"cycle": "clean"},
        {},
        None,
    ])
    def test_everything_else_starts(self, status):
        assert start_verb(_entry(status)) == "start"
