"""travel_rooms.py: whether a robot's travel signal marks a room change (#257)."""

from custom_components.roomba_plus import travel_rooms as tr
from tests.mission_records import record_of


def _timeline(*rids):
    return {"finEvents": [
        {"type": "room", "ts": 100 + i * 10, "room": {"rid": rid}} for i, rid in enumerate(rids)
    ] + [{"type": "travel", "ts": 5, "room": {"rid": "9"}}]}


class TestRoomChangesInTheTimeline:
    def test_willfanguys_run_on_the_18th(self):
        """Rooms 18, 17, 5, back to 5 after the recharge, 16, 4, 3."""
        rec = {"timeline": _timeline("18", "17", "5", "5", "16", "4", "3")}
        assert tr.room_changes_in_timeline(record_of(rec)) == 5

    def test_out_of_order_events_are_sorted(self):
        rec = {"timeline": {"finEvents": [
            {"type": "room", "ts": 30, "room": {"rid": "1"}},
            {"type": "room", "ts": 10, "room": {"rid": "2"}},
        ]}}
        assert tr.room_changes_in_timeline(record_of(rec)) == 1

    def test_no_room_events_is_no_answer(self):
        assert tr.room_changes_in_timeline(record_of({})) is None
        assert tr.room_changes_in_timeline(record_of({"timeline": {"finEvents": [
            {"type": "travel", "ts": 1}, "junk",
            {"type": "room", "ts": True, "room": {"rid": "1"}},
            {"type": "room", "ts": 2, "room": "x"},
            {"type": "room", "ts": 3, "room": {"rid": ""}},
        ]}})) is None


class TestCheck:
    def test_a_mission_with_both_counts_is_checked_once(self):
        recs = [
            record_of({"id": "m_1", "travel_room_changes": 7, "timeline": _timeline("2", "1", "3")}),
            record_of({"id": "m_2", "travel_room_changes": 2, "timeline": _timeline("2", "1", "3")}),
        ]
        checks = tr.check(recs, [])
        assert checks == [
            {"mission": "m_1", "travel": 7, "cloud": 2, "agrees": False},
            {"mission": "m_2", "travel": 2, "cloud": 2, "agrees": True},
        ]
        assert tr.check(recs, checks) is None

    def test_one_extra_change_still_agrees(self):
        recs = [record_of({"id": "m", "travel_room_changes": 3, "timeline": _timeline("2", "1", "3")})]
        assert tr.check(recs, [])[0]["agrees"] is True

    def test_missions_without_both_counts_wait(self):
        recs = [
            record_of({"id": "m_1", "travel_room_changes": 3}),
            record_of({"id": "m_2", "timeline": _timeline("1", "2")}),
            record_of({"id": "m_3", "travel_room_changes": True, "timeline": _timeline("1", "2")}),
        ]
        assert tr.check(recs, []) is None

    def test_a_run_with_one_room_counts_only_when_it_disagrees(self):
        """@willfanguy's run of 2026-12-14: cut short after 8 minutes, one
        room in the timeline, 1 drive against 0. It could not disagree,
        and still broke the streak of the 5 against 1 before it."""
        recs = [
            record_of({"id": "m_1", "travel_room_changes": 5, "timeline": _timeline("2", "1")}),
            record_of({"id": "m_2", "travel_room_changes": 1, "timeline": _timeline("2")}),
            record_of({"id": "m_3", "travel_room_changes": 4, "timeline": _timeline("2")}),
        ]
        checks = tr.check(recs, [])
        assert [c["mission"] for c in checks] == ["m_1", "m_3"]
        assert tr.trusted(checks) is False
        assert tr.check(recs, checks) is None

    def test_only_the_newest_are_kept(self):
        recs = [
            record_of({"id": f"m_{i}", "travel_room_changes": 1, "timeline": _timeline("1", "2")})
            for i in range(tr.KEPT + 3)
        ]
        checks = tr.check(recs, [])
        assert len(checks) == tr.KEPT
        assert checks[-1]["mission"] == f"m_{tr.KEPT + 2}"


def _c(*agrees):
    return [{"mission": str(i), "travel": 0, "cloud": 0, "agrees": a} for i, a in enumerate(agrees)]


class TestTrusted:
    def test_trusted_until_two_disagree_in_a_row(self):
        assert tr.trusted([]) is True
        assert tr.trusted(_c(False)) is True
        assert tr.trusted(_c(False, True, False)) is True
        assert tr.trusted(_c(False, False)) is False

    def test_one_agreeing_mission_does_not_switch_it_back(self):
        assert tr.trusted(_c(False, False, True)) is False

    def test_two_agreeing_in_a_row_do(self):
        assert tr.trusted(_c(False, False, True, True)) is True


class TestValidChecks:
    def test_odd_entries_are_dropped_and_agreement_recomputed(self):
        raw = [
            {"mission": "a", "travel": 5, "cloud": 1, "agrees": True},
            {"mission": "b", "travel": True, "cloud": 1},
            {"mission": 3, "travel": 1, "cloud": 1},
            "junk",
        ]
        assert tr.valid_checks(raw) == [{"mission": "a", "travel": 5, "cloud": 1, "agrees": False}]
        assert tr.valid_checks(None) == []

    def test_a_stored_run_with_one_room_is_dropped_unless_it_disagrees(self):
        raw = [
            {"mission": "a", "travel": 5, "cloud": 1, "agrees": False},
            {"mission": "b", "travel": 1, "cloud": 0, "agrees": True},
            {"mission": "c", "travel": 2, "cloud": 0, "agrees": False},
        ]
        assert [c["mission"] for c in tr.valid_checks(raw)] == ["a", "c"]
