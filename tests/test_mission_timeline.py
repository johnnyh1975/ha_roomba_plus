"""What happened in a mission, in one form. Both real Classic timelines are newest
first: the i3+ fixture and that of a Braava m6 (roomba_plus_export_braava_m6.json:
Guest Bathroom, rid 10, then Bedroom 2, rid 16)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypothesis import given
from hypothesis import strategies as st
import pytest
from roombapy_prime.models import MissionHistoryEntry

from custom_components.roomba_plus.mission_archive import MissionArchive, mission_from_history
from custom_components.roomba_plus.mission_store import MissionStore
from custom_components.roomba_plus.mission_timeline import (
    ROOM,
    ZONE,
    RegionReport,
    TimelineEvent,
    read_timeline,
    recovered_after_stuck,
    reports,
    room_changes,
    visit_end,
    visits,
)
from custom_components.roomba_plus.room_times import timeline_room_seconds
from tests.mission_records import record_of

FIXTURES = Path(__file__).parent / "fixtures"
NAMES = {"10": "Guest Bathroom", "16": "Bedroom 2"}


def _eva() -> dict:
    return json.loads((FIXTURES / "roomba_plus_export_braava_m6.json").read_text())


def _i3plus_records() -> list[dict]:
    return json.loads((FIXTURES / "irobot_missionhistory_i3plus.json").read_text())


def test_both_captures_really_are_newest_first():
    """The premise, pinned to the data: if a capture ever arrives in
    order, this is the test that says so."""
    for timeline in [_eva()["timeline"]] + [
        r["timeline"] for r in _i3plus_records() if isinstance(r.get("timeline"), dict)
    ]:
        stamps = [e["ts"] for e in timeline["finEvents"] if "ts" in e]
        assert stamps[0] > stamps[-1]


def test_events_come_back_oldest_first():
    events = read_timeline(_eva()["timeline"])
    stamps = [e.start for e in events]
    assert stamps == sorted(stamps)
    assert events[0].kind == "start"
    assert [room.region_id for room in reports(events, ROOM)] == ["10", "16"]


def test_events_without_a_time_keep_their_place_after_the_rest():
    timeline = {"finEvents": [{"type": "b", "ts": 5}, {"type": "x"}, "junk", {"type": "a", "ts": 1}, {"type": "y", "ts": True}]}
    assert [e.kind for e in read_timeline(timeline)] == ["a", "b", "x", "y"]
    assert read_timeline(None) == ()
    assert read_timeline({"finEvents": None}) == ()


def test_cleaned_rooms_are_listed_in_the_order_they_were_cleaned():
    """The export listed "Bedroom 2", "Guest Bathroom" -- the reverse."""
    store = MissionStore()
    assert store._record_room_names(record_of(_eva()), NAMES) == ["Guest Bathroom", "Bedroom 2"]
    assert MissionStore.record_region_ids(record_of(_eva())) == ["10", "16"]


def test_archived_visits_are_in_order_and_time_per_room_is_filled():
    derived = mission_from_history({**_eva(), "startTime": 1790615250})
    assert [v["rid"] for v in derived.room_visits] == ["10", "16"]
    # Uses each room's own ets - ts (matches timeline_room_seconds below).
    assert MissionArchive.time_per_room(derived.room_visits) == {"10": 233, "16": 742}
    assert [p["rid"] for p in MissionArchive.mission_path(derived.room_visits)] == ["10", "16"]


def test_visits_archived_newest_first_before_4_2_16_still_count():
    stored = [{"rid": "16", "ts": 1790615534}, {"rid": "10", "ts": 1790615283}]
    assert MissionArchive.time_per_room(stored) == {"10": 251}
    assert [p["rid"] for p in MissionArchive.mission_path(stored)] == ["10", "16"]


def test_room_times_from_the_braava_capture():
    """ts to the next drive: 233 s and 742 s -- in this capture exactly
    each event's own `ets`, which (unlike the PyRoomba sample) is not a
    constant mission end here."""
    assert timeline_room_seconds(record_of(_eva())) == {"10": 233.0, "16": 742.0}


def _events(*raw: dict[str, Any]) -> tuple[TimelineEvent, ...]:
    return read_timeline({"finEvents": list(raw)})


def _report(room: dict[str, Any]) -> RegionReport:
    """What a room event with this payload says."""
    (report,) = reports(_events({"type": "room", "room": {"rid": "1", **room}}), ROOM)
    return report


class TestTheCleanedRule:

    @pytest.mark.parametrize("status", [0, 1])
    def test_a_completed_pass_counts_even_without_area(self, status):
        """0 = last pass done, 1 = a pass done with more to follow (firmware:
        CleanStatus 3, `get_remaining_sub_clean_zone_passes`). Either way
        the robot drove and cleaned the room."""
        assert _report({"rid": "1", "status": status}).cleaned is True

    @pytest.mark.parametrize("status", [3, 4, 5, 6])
    def test_any_other_status_counts_with_cleaned_floor(self, status):
        """@Thonno's Kitchen: the app showed it cleaned. 5 and 6 are rooms
        still open when the mission ended, 4 a robot picked up — cleaned as
        far as they got."""
        assert _report({"rid": "1", "status": status, "passArea": 58}).cleaned is True

    @pytest.mark.parametrize("status", [3, 4, 5, 6])
    def test_any_other_status_without_cleaned_floor_does_not(self, status):
        """Without an area the room was never driven, so it is not cleaned, whatever
        the status. That includes 6, although it is in ROOM_EVENT_DONE_STATUSES: the
        end gate asks whether the room is done, the history whether floor was cleaned."""
        assert _report({"rid": "1", "status": status}).cleaned is False
        assert _report({"rid": "1", "status": status, "passArea": 0}).cleaned is False

    def test_an_event_without_status_counts_by_its_area(self):
        """`status` is optional in the firmware schema."""
        assert _report({"rid": "1", "passArea": 12}).cleaned is True
        assert _report({"rid": "1"}).cleaned is False

    def test_nonsense_is_not_a_clean(self):
        assert _report({"rid": "1", "passArea": True}).cleaned is False
        assert _report({"rid": "1", "passArea": "58"}).cleaned is False


class TestStuckRecoveryRule:
    """mission_timeline.recovered_after_stuck(): the one rule for "did the robot work
    on after being stuck?", at mission end and when the cloud's record
    arrives later (4.4.0)."""

    STUCK = 1_000.0

    @staticmethod
    def _room(status, ets):
        return {"type": "room", "ts": ets - 60, "ets": ets, "room": {"rid": "1", "status": status}}

    @pytest.mark.parametrize("status", [0, 1])
    def test_a_pass_finished_after_the_stuck(self, status):
        assert recovered_after_stuck(_events(self._room(status, 1_100)), self.STUCK) is True

    @pytest.mark.parametrize("status", [5, 6])
    def test_a_room_closed_at_mission_end_does_not_count(self, status):
        assert recovered_after_stuck(_events(self._room(status, 1_100)), self.STUCK) is False

    def test_a_pass_before_the_stuck_does_not_count(self):
        assert recovered_after_stuck(_events(self._room(0, 900)), self.STUCK) is False

    def test_driving_home_after_the_stuck(self):
        home = {"type": "travel", "ts": 1_200, "travel": {"dest": "dock"}}
        assert recovered_after_stuck(_events(home), self.STUCK) is True
        assert recovered_after_stuck(_events({**home, "ts": 900}), self.STUCK) is False

    def test_no_stuck_time_or_no_events_is_no(self):
        home = [{"type": "travel", "ts": 1_200, "travel": {"dest": "dock"}}]
        for stuck in (None, 0):
            assert recovered_after_stuck(_events(*home), stuck) is False
        assert recovered_after_stuck((), self.STUCK) is False


class TestARoomOnlyReachedIntoIsNotCleaned:
    """4.2.15, @FJSoninC's second closed-door test (door verified shut):
    the cloud reported the bathroom as finished with 4 of 106 sq ft,
    the doorway strip, and room history counted it as cleaned."""

    OFFICE = {"rid": "6", "status": 0, "area": 160, "passArea": 97}
    BATHROOM = {"rid": "3", "status": 0, "area": 106, "passArea": 4}

    def test_the_doorway_strip_is_not_a_cleaned_room(self):
        assert _report(self.BATHROOM).cleaned is False

    def test_the_office_still_is(self):
        assert _report(self.OFFICE).cleaned is True

    def test_the_line_itself_counts(self):
        from custom_components.roomba_plus.const import MIN_CLEANED_ROOM_SHARE
        assert _report({"status": 0, "area": 100, "passArea": 100 * MIN_CLEANED_ROOM_SHARE}).cleaned

    def test_the_union_of_passes_is_the_covered_floor(self):
        """totalArea exists only from the second pass on; it wins then."""
        assert _report({"area": 100, "passArea": 5, "totalArea": 60}).share == 0.6

    def test_without_area_figures_the_status_decides_as_before(self):
        assert _report({"status": 0}).share is None
        assert _report({"status": 0}).cleaned is True
        assert _report({"status": 5, "passArea": 3}).cleaned is True   # no room size known

    def test_nonsense_figures_are_no_share(self):
        assert _report({"area": 0, "passArea": 4}).share is None
        assert _report({"area": True, "passArea": 4}).share is None
        assert _report({"area": 100, "passArea": "4"}).share is None

    def test_room_history_and_the_stored_list_leave_it_out(self):

        rec = record_of({
            "id": "m_1", "ended_at": "2026-09-26T08:00:00+00:00",
            "last_cleaned_rooms": ["Bathroom", "Office"],
            "timeline": {"finEvents": [
                {"type": "room", "room": self.OFFICE},
                {"type": "room", "room": self.BATHROOM},
            ]},
        })
        store = MissionStore()
        store._records = [rec]
        names = {"6": "Office", "3": "Bathroom"}
        assert store.store_rooms_from_timelines(names) == 1
        assert rec.last_cleaned_rooms == ["Office"]
        assert set(store.room_cleaning_history(names)) == {"Office"}

    def test_a_mission_to_the_closed_room_alone_cleaned_nothing(self):
        """Review: with only the closed room in the timeline, nothing
        counted -- and the tracker's "Bathroom" came back as the answer.
        Room events present means the cloud's answer stands, even empty."""

        rec = record_of({
            "id": "m_2", "ended_at": "2026-09-26T09:00:00+00:00",
            "last_cleaned_rooms": ["Bathroom"],
            "timeline": {"finEvents": [{"type": "room", "room": self.BATHROOM}]},
        })
        store = MissionStore()
        store._records = [rec]
        names = {"3": "Bathroom"}
        assert store.store_rooms_from_timelines(names) == 1
        assert rec.last_cleaned_rooms == []
        assert store.room_cleaning_history(names) == {}
        assert store.latest_cleaned_rooms(names) == []

    def test_a_whole_home_mission_keeps_the_tracked_rooms(self):

        rec = record_of({
            "id": "m_3", "ended_at": "2026-09-26T10:00:00+00:00",
            "last_cleaned_rooms": ["Office"],
            "timeline": {"finEvents": [{"type": "evac"}]},
        })
        store = MissionStore()
        store._records = [rec]
        assert store.store_rooms_from_timelines({"6": "Office"}) == 0
        assert rec.last_cleaned_rooms == ["Office"]


class TestVisitEnd:
    """When a visit to a room or zone is over, for every reader (4.9.3)."""

    @pytest.mark.parametrize(("own_end", "boundaries", "mission_end", "end"), [
        (154, [], 191, 154),          # stopped in the room, which it closed
        (900, [700], 900, 700),       # the mission's end on every event
        (359, [363], 900, 359),       # finds its position before it drives on
        (100, [315], 900, 315),       # closed in the second it began
        (None, [100, 315], 900, 315),  # the drive into the room
        (None, [], 900, 900),
        (None, [], 50, None),
    ])
    def test_the_earliest_that_comes_after_the_start(self, own_end, boundaries, mission_end, end):
        assert visit_end(100, own_end, boundaries, mission_end) == end


class TestRoomChanges:
    def test_willfanguys_run_on_the_18th(self):
        """Rooms 18, 17, 5, back to 5 after the recharge, 16, 4, 3."""
        rooms = ("18", "17", "5", "5", "16", "4", "3")
        assert room_changes(_events(*(
            {"type": "room", "ts": 100 + i, "room": {"rid": rid}} for i, rid in enumerate(rooms)
        ), {"type": "travel", "ts": 5, "travel": {"rid": "9"}})) == 5

    def test_no_room_events_is_no_answer(self):
        assert room_changes(_events(
            {"type": "travel", "ts": 1},
            {"type": "room", "ts": True, "room": {"rid": "1"}},
            {"type": "room", "ts": 2, "room": "x"},
            {"type": "room", "ts": 3, "room": {"rid": ""}},
        )) is None


_JUNK = st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=3)
_KINDS = ["room", "zone", "travel", "charge", "evac", "pause", "disc", "error"]


class TestWhateverTheCloudSends:
    @given(st.lists(_JUNK | st.fixed_dictionaries({}, optional={
        "type": st.sampled_from(_KINDS) | _JUNK,
        "ts": st.integers(0, 500) | _JUNK,
        "ets": st.integers(0, 600) | _JUNK,
        **{
            kind: _JUNK | st.dictionaries(
                st.sampled_from(["rid", "zid", "status", "area", "passArea", "totalArea",
                                 "passCount", "dest", "reason", "value"]), _JUNK,
            )
            for kind in ("room", "zone", "travel", "error")
        },
    })), st.none() | st.integers(0, 600))
    def test_it_is_read_and_no_visit_reaches_into_the_next(self, raw, mission_end):
        events = _events(*raw)
        starts = [ev.start for ev in events if ev.start is not None]
        assert starts == sorted(starts)
        ends_one = [ev.start for ev in events if ev.start is not None
                    and ev.kind in ("room", "zone", "travel", "charge", "evac")]
        for visit in visits(events, mission_end, ROOM, ZONE):
            later = [start for start in ends_one if start > visit.start]
            if visit.end is None:
                assert not later
            else:
                assert visit.end > visit.start
                assert 0 <= visit.paused <= visit.end - visit.start
                assert all(visit.end <= start for start in later)
        for report in reports(events, ROOM, ZONE):
            assert report.region_id
            assert report.share is None or 0 <= report.share <= 1
        recovered_after_stuck(events, 100.0)
        room_changes(events)

    def test_a_prime_history_reads_like_the_stored_timeline(self):
        """The library's events and the cloud's own object say the same."""
        raw = _eva()
        entry = MissionHistoryEntry.from_json(raw)
        assert entry.timeline
        assert read_timeline(entry.timeline) == read_timeline(raw["timeline"])

    @pytest.mark.parametrize(("pauses", "seconds"), [
        ([(150, 170)], 180),
        ([(50, 120), (290, 400)], 170),     # only the part in the room
        ([(150, 170), (160, 180)], 170),    # overlapping ones count once
        ([(250, None)], 200),               # no end: nobody knows how long
        ([(310, 330)], 200),                # in the next room
    ])
    def test_pauses_are_taken_off_the_visit(self, pauses, seconds):
        events = _events(
            {"type": "room", "ts": 100, "room": {"rid": "3"}},
            {"type": "travel", "ts": 300},
            *({"type": "pause", "ts": ts, "ets": ets} for ts, ets in pauses),
        )
        (visit,) = visits(events, 900, ROOM)
        assert visit.seconds == seconds

    def test_classic_rooms_are_read_apart_from_zones(self):
        """Room 3 and zone 3 are different places on Classic."""
        events = _events(
            {"type": "room", "ts": 100, "room": {"rid": "3"}},
            {"type": "zone", "ts": 200, "zone": {"zid": "3"}},
        )
        assert [(v.region_id, v.start, v.end) for v in visits(events, 900, ROOM)] == [("3", 100, 200)]
        assert [v.kind for v in visits(events, 900, ROOM, ZONE)] == ["room", "zone"]
