"""The one shape of a mission (mission_record.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypothesis import given, strategies as st
import pytest

from custom_components.roomba_plus.mission_record import (
    _ARCHIVE_KEYS, ATTRIBUTES, WIRE_KEYS, MissionRecord, read_records,
)
from tests.mission_records import record_of

_FIXTURE = Path("tests/fixtures/tester_980/missions.json")


class TestItsTimesAreInUtc:
    """The store sorts and compares the times as text, and a day began by the
    local clock for a time without a zone."""

    @pytest.mark.parametrize("given", [
        "2026-06-01T14:22:00+00:00", "2026-06-01T14:22:00", "2026-06-01T14:22:00Z",
        "2026-06-01T16:22:00+02:00", "2026-06-01 14:22:00",
    ])
    def test_whatever_they_were_given_in(self, given):
        for record in (MissionRecord(id="m_1", ended_at=given),
                       MissionRecord.from_dict({"id": "m_1", "ended_at": given})):
            assert record.ended_at == "2026-06-01T14:22:00+00:00"
            assert record.end_ts == 1_780_323_720

    def test_text_that_is_no_time_is_kept_and_read_by_nothing(self):
        record = MissionRecord.from_dict({"id": "m_1", "started_at": "yesterday"})
        assert (record.started_at, record.unread) == (None, {"started_at": "yesterday"})
        assert record.to_dict()["started_at"] == "yesterday"


class TestWhatIsStored:
    def test_a_testers_store_comes_back_as_it_was(self):
        """A 980's whole mission store: nothing is lost or renamed, only
        what was null is left out."""
        stored = json.loads(_FIXTURE.read_text(encoding="utf-8"))["records"]
        records = read_records(stored)
        assert [r.to_dict() for r in records] == [
            {k: v for k, v in entry.items() if v is not None} for entry in stored
        ]
        assert [r.unread for r in records] == [{}] * len(stored)

    def test_the_clouds_keys_have_plain_names(self):
        record = MissionRecord.from_dict({
            "id": "m_1", "nMssn": 118, "missionId": "01X", "pauseM": 3, "evacs": 1,
            "dockedAtStart": 0, "wlBars": [1, 2], "cmd": {"command": "start"},
        })
        assert (record.number, record.cloud_id, record.paused_min, record.evac_count) == (
            118, "01X", 3, 1)
        assert (record.docked_at_start, record.wifi_bars, record.command) == (
            0, [1, 2], {"command": "start"})
        assert record.to_dict()["pauseM"] == 3

    def test_a_prime_mission_keeps_the_keys_it_always_had(self):
        stored = {"id": "p_1", "paused_min": 3, "evacuations": 1, "docked_at_start": True}
        record = MissionRecord.from_dict(stored)
        assert (record.paused_min, record.evac_count, record.docked_at_start) == (3, 1, True)
        assert record.is_prime
        assert record.to_dict() == stored

    def test_what_nobody_reads_is_written_back(self):
        stored = {"id": "m_1", "from_a_later_version": [1], "duration_min": "long"}
        record = MissionRecord.from_dict(stored)
        assert record.duration_min is None, "a text is no duration"
        assert record.to_dict() == stored

    def test_a_number_from_an_old_store_is_text(self):
        assert MissionRecord.from_dict({"id": "m_1", "nMssn": "118"}).number == 118

    @pytest.mark.parametrize("record_id", [None, "", 42])
    def test_without_an_id_it_is_no_record(self, record_id):
        with pytest.raises(ValueError, match="string id"):
            MissionRecord.from_dict({"id": record_id})

    def test_one_bad_entry_costs_only_itself(self, caplog):
        assert [r.id for r in read_records(["junk", {"result": "error"}, {"id": "m_1"}])] == ["m_1"]
        assert caplog.text.count("A stored mission was left out") == 2

    def test_no_list_is_told_from_an_empty_one(self):
        assert read_records(None) == []
        with pytest.raises(TypeError):
            read_records(12345)


class TestTakenFromAnother:
    def test_only_what_is_not_known(self):
        record = MissionRecord(id="m_1", area_sqft=0, result="error")
        other = MissionRecord(id="m_2", area_sqft=90, dirt=4, result="completed", number=7)
        assert record.fill_from(other, keep=("number",))
        assert record == MissionRecord(id="m_1", area_sqft=0, result="error", dirt=4)

    def test_nothing_new_is_said_so(self):
        assert not MissionRecord(id="m_1", dirt=1).fill_from(MissionRecord(id="m_1", dirt=2))


_ANY = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=5),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner, max_size=3),
    max_leaves=5,
)


@given(
    prefix=st.sampled_from(["m_", "p_"]),
    stored=st.dictionaries(st.sampled_from(sorted(ATTRIBUTES)) | st.text(max_size=8), _ANY, max_size=12),
)
def test_no_stored_value_is_lost(prefix: str, stored: dict[str, Any]) -> None:
    """Whatever the file holds: reading and writing it, twice, loses no
    value. A key of the other generation comes back under this one's."""
    stored = {**stored, "id": f"{prefix}1"}
    record = MissionRecord.from_dict(stored)
    written = record.to_dict()
    assert MissionRecord.from_dict(written).to_dict() == written
    names = [ATTRIBUTES.get(key) for key in stored]
    for key, value in stored.items():
        name = ATTRIBUTES.get(key)
        if value is None or (name is not None and names.count(name) > 1):
            continue    # one mission's figure under both keys: the last counts
        if key in record.unread:
            assert written[key] == value
        elif name == "number" and isinstance(value, str):
            assert getattr(record, name) == int(value)
        else:
            assert name is not None and getattr(record, name) == value


@given(stored=st.dictionaries(
    st.sampled_from(sorted(_ARCHIVE_KEYS.values())) | st.text(max_size=8), _ANY, max_size=12,
))
def test_the_archives_form_is_stable(stored: dict[str, Any]) -> None:
    """Whatever the archive's file holds: what is kept is kept unchanged,
    and what was written reads the same again."""
    record = MissionRecord.from_archive(stored)
    written = record.to_archive()
    assert MissionRecord.from_archive(written) == record
    assert written.items() <= stored.items()


def test_every_attribute_has_a_key_of_its_own():
    assert len(set(WIRE_KEYS.values())) == len(WIRE_KEYS)


def test_the_events_are_those_of_the_timeline_it_has_now():
    """The cloud's timeline arrives minutes after the mission."""
    record = MissionRecord(id="m_1")
    assert record.events == ()
    for kind in ("room", "evac"):
        record.timeline = {"finEvents": [{"type": kind, "ts": 1}]}
        assert [event.kind for event in record.events] == [kind]


@pytest.mark.parametrize(("ended_at", "unix"), [
    ("2026-01-01T00:00:00", 1767225600), ("2026-01-01T01:00:00+01:00", 1767225600),
    ("not a date", None), (None, None),
])
def test_the_end_in_unix_seconds_takes_a_time_without_zone_as_utc(ended_at, unix):
    assert record_of({"ended_at": ended_at}).end_ts == unix
