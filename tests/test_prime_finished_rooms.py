"""Tests for prime_finished_rooms.py: which finished rooms are announced.

The reports are built through the library's own parser. Statuses, reasons
and orders are those of the recordings in tests/fixtures/recordings
(played in full by test_recorded_missions.py) and of @tmendo's report on
his Roomba Mini of 24 December 2026 (stop 5, skip 7, two passes 0 and 0).
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st
from roombapy_prime.models import MissionTimelineReport

from custom_components.roomba_plus.prime_finished_rooms import FinishedRooms

SETUP = 1_000.0


def _room(rid, status, start, end):
    event = {"type": "room", "ts": start, "room": {"rid": rid}}
    if end is not None:
        event["ets"] = end
    if status is not None:
        event["room"]["status"] = status
    return event


def _dock(reason, start=5_000, end=5_100):
    return {"type": "travel", "ts": start, "ets": end, "travel": {"dest": "dock", "reason": reason}}


def _report(*finished, live=None, mission="M1"):
    """The robot sends the newest finished event first."""
    return MissionTimelineReport.from_json({
        "mission_id": mission, "event": [live] if live else [],
        "finEvents": list(reversed(finished)),
    })


FIN = {"type": "fin", "ts": 6_000}


def _announced(rooms, report, robot_in):
    return [(r.region_id, r.duration_sec) for r in rooms.update(report, robot_in)]


def test_a_finished_room_is_announced_once():
    rooms = FinishedRooms(SETUP)
    report = _report(_room("10", 0, 2_000, 2_600))
    assert _announced(rooms, report, "11") == [("10", 600)]
    assert _announced(rooms, report, "11") == []


def test_stopped_and_skipped_rooms_are_not():
    rooms = FinishedRooms(SETUP)
    for status in (5, 7):
        assert _announced(
            rooms, _report(_room(str(status), status, 2_000, 2_045)), None) == []


def test_two_passes_are_one_room():
    """Each pass is an event with status 0; the robot is still there
    after the first."""
    rooms = FinishedRooms(SETUP)
    first, second = _room("13", 0, 2_000, 2_180), _room("13", 0, 2_180, 2_370)
    assert _announced(rooms, _report(first), "13") == []
    assert _announced(rooms, _report(first, second), None) == [("13", 370)]


def test_a_pass_after_the_announcement_is_the_same_visit():
    """A drive to the dock between two passes, for a reason not seen in a
    recording yet: announced then, and not again for the second pass. A
    visit after another room is a new one."""
    rooms = FinishedRooms(SETUP)
    first, second = _room("13", 0, 2_000, 2_180), _room("13", 0, 2_400, 2_500)
    other, again = _room("14", 0, 2_600, 2_700), _room("13", 0, 2_800, 2_900)
    assert _announced(rooms, _report(first), None) == [("13", 180)]
    assert _announced(rooms, _report(first, second), "14") == []
    assert _announced(rooms, _report(first, second, other), "13") == [("14", 100)]
    assert _announced(rooms, _report(first, second, other, again), None) == [("13", 100)]


def test_a_pad_wash_in_the_room_counts_its_time():
    """Status 1 at the drive to the wash, 0 at the end (@tar-gezed)."""
    rooms = FinishedRooms(SETUP)
    before, after = _room("13", 1, 2_000, 2_281), _room("13", 0, 2_282, 2_530)
    assert _announced(rooms, _report(before), "13") == []
    assert _announced(rooms, _report(before, after), None) == [("13", 281 + 248)]


def test_after_a_restart_only_what_finishes_from_then_on():
    """The first report after a restart lists the whole mission."""
    rooms = FinishedRooms(SETUP)
    before, now = _room("1", 0, 100, 900), _room("0", 0, 900, 1_500)
    assert _announced(rooms, _report(before, now), "6") == [("0", 600)]


def test_a_room_left_open_counts_when_the_mission_ran_to_its_end():
    """@LasseBSJ's robot never closed room 12: no status, no end time."""
    open_room = _room("12", None, 2_000, None)
    rooms = FinishedRooms(SETUP)
    assert _announced(rooms, _report(open_room, _dock(1)), None) == []   # not over yet
    assert _announced(rooms, _report(open_room, _dock(1), live=FIN), None) == [("12", None)]
    sent_home = FinishedRooms(SETUP)
    assert _announced(sent_home, _report(open_room, _dock(6), live=FIN), None) == []


def test_the_end_of_the_mission_leaves_the_last_room():
    """The end announces it wherever the last entry put the robot."""
    rooms = FinishedRooms(SETUP)
    assert _announced(rooms, _report(_room("10", 0, 2_000, 2_600), live=FIN), "10") == [("10", 600)]


def test_a_room_whose_end_was_missed_comes_with_the_next_mission():
    rooms = FinishedRooms(SETUP)
    first = _report(_room("10", 0, 2_000, 2_600))
    assert _announced(rooms, first, "10") == []
    (room,) = rooms.update(_report(_room("10", 0, 7_000, 7_100), mission="M2"), "10")
    assert (room.region_id, room.mission_id) == ("10", "M1")
    # A late report of the first mission repeats nothing.
    assert _announced(rooms, first, None) == [("10", 100)]
    assert _announced(rooms, first, None) == []


def test_times_that_make_no_sense_give_no_figure():
    rooms = FinishedRooms(SETUP)
    assert _announced(rooms, _report(_room("10", 0, 2_600, 2_600)), None) == [("10", None)]
    assert _announced(rooms, _report(_room("11", 0, 3_000, 3_000 + 5 * 3600)), None) == [("11", None)]


_VISITS = st.lists(
    st.tuples(st.sampled_from("0123"), st.sampled_from([0, 1, 5, 7]), st.integers(1, 3)),
    max_size=8,
)


@given(visits=_VISITS, skipped_reports=st.sets(st.integers(0, 23)))
def test_every_finished_visit_once_however_many_reports_arrive(visits, skipped_reports):
    """Property: whatever the statuses, the passes and the reports that
    never arrive, a visit is announced once if its last pass is done, and
    never otherwise. Neighbouring visits differ in their room, as a robot
    does not leave a room to go to it."""
    visits = [v for i, v in enumerate(visits) if i == 0 or v[0] != visits[i - 1][0]]
    rooms, events, got, clock, n = FinishedRooms(SETUP), [], [], 2_000, 0
    for rid, status, passes in visits:
        for number in range(passes):
            closed = status if number == passes - 1 else 1
            events.append(_room(rid, closed, clock, clock + 60))
            clock += 60
            if n not in skipped_reports:
                got += [r.region_id for r in rooms.update(_report(*events), rid)]
            n += 1
    got += [r.region_id for r in rooms.update(_report(*events, live=FIN), None)]
    expected = [rid for rid, status, _ in visits if status == 0]
    assert set(got) == set(expected)
    if not skipped_reports:
        # The same room twice with only skipped rooms in between is one.
        merged = [r for i, r in enumerate(expected) if i == 0 or r != expected[i - 1]]
        assert got == merged
