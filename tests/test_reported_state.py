"""The robot's reported state (reported_state.py)."""
from __future__ import annotations

from custom_components.roomba_plus.reported_state import merged_top_level
from tests.clients import classic_client
from tests.conftest import entry_mock
from tests.runtime_data import runtime_data


def _set_master_state(entry, **top_level_keys) -> None:
    """Configure entry.runtime_data.roomba.master_state with real dict
    values for the given top-level keys (e.g. bbrun=..., lastCommand=...),
    as if a PRIOR message had already populated the merged robot state."""
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.roomba.master_state = {
        "state": {"reported": dict(top_level_keys)}
    }


class TestMergedTopLevelHelper:
    """Direct tests of merged_top_level()."""

    def _entry(self):
        entry = entry_mock()
        return entry

    def test_uses_message_value_when_present(self):
        entry = self._entry()
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"bbrun": {"nStuck": 99}}}
        }
        reported = {"bbrun": {"nStuck": 1}}
        assert merged_top_level(entry, reported, "bbrun") == {"nStuck": 1}

    def test_falls_back_to_master_state_when_absent_from_message(self):
        entry = self._entry()
        _set_master_state(entry, bbrun={"nStuck": 12, "hr": 250})
        reported = {"cleanMissionStatus": {"phase": "run"}}  # no bbrun
        assert merged_top_level(entry, reported, "bbrun") == {"nStuck": 12, "hr": 250}

    def test_empty_dict_when_absent_everywhere(self):
        entry = self._entry()
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {}
        assert merged_top_level(entry, {}, "bbrun") == {}

    def test_no_roomba_attribute_does_not_raise(self):
        """Some test/fake entries have no .roomba at all — must degrade to {}."""
        class _Entry:
            runtime_data = runtime_data()

        assert merged_top_level(_Entry(), {}, "bbrun") == {}
