"""Room times learned from the cloud's room events, per cleaning mode. A Braava m6 has
no pass setting for the cloud's estimates and sends no travel signal, so these are the
only times there are for it."""

from __future__ import annotations

from tests.config_entries import make_entry
from types import SimpleNamespace

import pytest

from custom_components.roomba_plus import room_times as rt
from custom_components.roomba_plus.mission_timeline import ROOM, ZONE, read_timeline
from tests.mission_records import iso, record_of, records_of
from tests.runtime_data import runtime_data


def _room(rid, ts, status=0, area=100, pass_area=80):
    return {"type": "room", "ts": ts, "ets": 99999,
            "room": {"rid": rid, "status": status, "area": area, "passArea": pass_area}}


def _travel(ts):
    return {"type": "travel", "ts": ts, "ets": 99999, "travel": {"dest": "room"}}


class TestCleaningMode:
    @pytest.mark.parametrize(
        ("value", "mode"),
        [(2, "vacuum"), (3, "vacuum"), (4, "mop"), (5, "mop"), (6, "vacuum_mop"),
         (32, "vacuum_mop"), (0, None), (1, None), (None, None), (True, None), ("2", None)],
    )
    def test_the_bits_not_the_number(self, value, mode):
        """Bit 0 is travel: vacuuming while driving is still vacuuming."""
        assert rt.cleaning_mode(value) == mode

    def test_a_braava_mops_when_its_status_says_nothing(self):
        state = {"sku": "m611020", "cleanMissionStatus": {"operatingMode": 0}}
        assert rt.current_cleaning_mode(state) == "mop"

    def test_the_status_wins(self):
        assert rt.current_cleaning_mode({"cleanMissionStatus": {"operatingMode": 3}}) == "vacuum"

    def test_a_region_can_carry_the_mode(self):
        state = {"lastCommand": {"regions": [{"params": {"operatingMode": 6}}]}}
        assert rt.current_cleaning_mode(state) == "vacuum_mop"

    def test_robot_defaults(self):
        assert rt.robot_default_mode({"sku": "m611020"}) == "mop"
        assert rt.robot_default_mode({"sku": "i755840"}) == "vacuum"
        assert rt.robot_default_mode({"sku": "c755020", "detectedPad": "reusable"}) is None


class TestTimelineRoomSeconds:
    def test_a_room_runs_until_the_next_room_or_drive(self):
        rec = {"ended_at": iso(3000), "timeline": {"finEvents": [
            {"type": "start", "ts": 0},
            _room("1", 100), _travel(700), _room("2", 760),
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"1": 600.0, "2": 2240.0}

    def test_events_newest_first_are_sorted(self):
        """The i3+ fixture lists its events newest first."""
        rec = {"ended_at": iso(3000), "timeline": {"finEvents": [
            _room("2", 760), _travel(700), _room("1", 100),
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"1": 600.0, "2": 2240.0}

    def test_ets_is_not_the_end_of_the_room(self):
        """`ets` is one mission-end value repeated on every event."""
        rec = {"ended_at": iso(1000), "timeline": {"finEvents": [_room("1", 100)]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"1": 900.0}

    def test_a_robot_that_is_stopped_leaves_the_room_when_it_says_so(self):
        """An i7+ stopped from the app closed its room and stood there for
        37 seconds until the mission ended; those are not cleaning time."""
        room = _room("4", 100) | {"ets": 154}
        rec = record_of({"ended_at": iso(191), "timeline": {"finEvents": [
            room, {"type": "pause", "ts": 145},
        ]}})
        assert rt.timeline_room_seconds(rec) == {"4": 54.0}
        assert rt.record_region_visits(rec)["4"]["seconds"] == 54.0

    def test_passes_over_one_room_add_up(self):
        rec = {"ended_at": iso(2000), "timeline": {"finEvents": [
            _room("1", 100, status=1), _room("1", 500, status=0), _travel(900),
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"1": 800.0}

    def test_only_a_finished_pass_teaches(self):
        """A room closed at a cancelled mission's end (5) is a fraction
        of a room: the learned-figures rule is a finished pass."""
        rec = {"ended_at": iso(2000), "timeline": {"finEvents": [_room("1", 100, status=5)]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {}

    def test_a_room_only_reached_into_teaches_nothing(self):
        rec = {"ended_at": iso(2000), "timeline": {"finEvents": [
            _room("3", 100, area=106, pass_area=4), _room("6", 200, area=160, pass_area=97),
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"6": 1800.0}

    def test_implausible_figures_are_dropped(self):
        rec = {"ended_at": iso(20000), "timeline": {"finEvents": [
            _room("1", 100), _room("2", 110), _travel(200),
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"2": 90.0}
        rec = {"ended_at": iso(5) * 3600, "timeline": {"finEvents": [_room("1", 0)]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {}

    def test_a_local_record_ends_at_ended_at(self):
        rec = record_of({"ended_at": "1970-01-01T00:16:40+00:00", "timeline": {"finEvents": [_room("1", 100)]}})
        assert rt.timeline_room_seconds(rec) == {"1": 900.0}

    def test_no_timeline_no_times(self):
        assert rt.timeline_room_seconds(record_of({})) == {}
        assert rt.timeline_room_seconds(record_of({"timeline": {"finEvents": [{"type": "room", "ts": "x"}]}})) == {}


class TestReadingTheTimes:
    def test_the_same_mode_first(self):
        """On a Combo, the vacuum time is not the mop estimate."""
        cache: dict[str, float] = {}
        rt.remember(cache, "Kitchen", 300, "vacuum")
        rt.remember(cache, "Kitchen", 900, "mop")
        assert rt.measured_room_seconds(cache, "Kitchen", "mop") == 900
        assert rt.measured_room_seconds(cache, "Kitchen", "vacuum") == 300

    def test_without_the_mode_the_smallest(self):
        cache: dict[str, float] = {}
        rt.remember(cache, "Kitchen", 300, "vacuum")
        rt.remember(cache, "Kitchen", 900, None)
        assert rt.measured_room_seconds(cache, "Kitchen", "mop") == 300
        assert rt.measured_room_seconds(cache, "Hall", "mop") is None

    def test_keys_from_4_2_14_are_read_by_their_bits(self):
        cache = {"Kitchen|measured|2": 300.0, "Kitchen|measured|2|count": 3.0}
        assert rt.measured_room_seconds(cache, "Kitchen", "vacuum") == 300.0

    def test_old_and_new_buckets_of_one_mode_are_averaged_not_raced(self):
        """Review: a 4.2.14 "2" bucket of 100 s would otherwise beat a new
        "vacuum" mean of 600 s forever."""
        cache = {"K|measured|2": 100.0, "K|measured|2|count": 1.0,
                 "K|measured|vacuum": 600.0, "K|measured|vacuum|count": 4.0}
        assert rt.measured_room_seconds(cache, "K", "vacuum") == 500.0

    def test_a_typical_room_in_the_same_mode(self):
        cache: dict[str, float] = {}
        rt.remember(cache, "A", 600, "mop")
        rt.remember(cache, "B", 1200, "mop")
        rt.remember(cache, "C", 100, "vacuum")
        assert rt.typical_room_seconds(cache, "mop") == 900
        assert rt.typical_room_seconds(cache, None) == pytest.approx(633.33, abs=0.01)
        assert rt.typical_room_seconds({}, "mop") is None


class TestLearning:
    @staticmethod
    def _rec(**extra):
        return {"id": "m_1", "ended_at": iso(3000), "timeline": {"finEvents": [
            _room("1", 100), _travel(700), _room("2", 760),
        ]}, **extra}

    def test_every_room_learned_once(self):
        cache: dict[str, float] = {}
        keys: list[str] = []
        rec = self._rec()
        names = {"1": "Office", "2": "Bath"}
        assert rt.learn_from_records(records_of([rec]), cache, keys, lambda _r: names, "mop") == (2, 1)
        assert cache["Office|measured|mop"] == 600.0
        assert rt.learn_from_records(records_of([rec]), cache, keys, lambda _r: names, "mop") == (0, 0)
        assert cache["Office|measured|mop|count"] == 1.0
        assert keys == ["id:m_1"]

    def test_the_start_command_names_the_mode(self):
        cache: dict[str, float] = {}
        rec = self._rec(cmd={"operatingMode": 2})
        rt.learn_from_records(records_of([rec]), cache, [], lambda _r: {"1": "O", "2": "B"}, "mop")
        assert "O|measured|vacuum" in cache

    def test_a_combo_region_names_the_mode(self):
        cache: dict[str, float] = {}
        rec = self._rec(cmd={"regions": [{"params": {"operatingMode": 4}}]})
        rt.learn_from_records(records_of([rec]), cache, [], lambda _r: {"1": "O", "2": "B"}, None)
        assert "O|measured|mop" in cache

    def test_unnamed_rooms_wait_for_the_map(self):
        cache: dict[str, float] = {}
        keys: list[str] = []
        rec = self._rec()
        assert rt.learn_from_records(records_of([rec]), cache, keys, lambda _r: {"1": "Office"}, None) == (0, 0)
        assert keys == []

    def test_a_record_without_rooms_is_remembered_so_it_is_not_read_again(self):
        keys: list[str] = []
        rec = {"missionId": "01ABC", "ended_at": iso(10), "timeline": {"finEvents": [_travel(5)]}}
        assert rt.learn_from_records(records_of([rec]), {}, keys, lambda _r: {}, None) == (0, 1)
        assert keys == ["missionId:01ABC"]

    def test_the_same_mission_under_a_new_record_is_not_counted_twice(self):
        """The key is the cloud's mission id: a record rebuilt without
        any mark (re-adopted, re-imported) is still the same mission."""
        cache: dict[str, float] = {}
        keys: list[str] = []
        names = {"1": "O", "2": "B"}
        rt.learn_from_records(records_of([self._rec(missionId="01X")]), cache, keys, lambda _r: names, None)
        rt.learn_from_records(records_of([self._rec(missionId="01X", id="m_other")]), cache, keys, lambda _r: names, None)
        assert cache["O|measured|unknown|count"] == 1.0

    def test_the_remembered_missions_are_bounded(self):
        keys = [f"id:{i}" for i in range(rt.MAX_LEARNED_KEYS)]
        rt.learn_from_records(records_of([self._rec(id="new")]), {}, keys, lambda _r: {"1": "O", "2": "B"}, None)
        assert len(keys) == rt.MAX_LEARNED_KEYS and keys[-1] == "id:new" and keys[0] == "id:1"

    @pytest.mark.parametrize("extra", [
        {"result": "stuck_and_resumed"}, {"result": "cancelled"},
        {"result": "error"}, {"pauseM": 12},
    ])
    def test_a_mission_whose_clock_ran_without_cleaning_teaches_nothing(self, extra):
        cache: dict[str, float] = {}
        assert rt.learn_from_records(records_of([self._rec(**extra)]), cache, [], lambda _r: {"1": "O", "2": "B"}, None) == (0, 1)
        assert cache == {}

    def test_a_pause_of_0_minutes_is_none(self):
        """The i3+ sends `pauseM: 0` with every normal mission."""
        cache: dict[str, float] = {}
        learned = rt.learn_from_records(
            records_of([self._rec(pauseM=0)]), cache, [], lambda _r: {"1": "O", "2": "B"}, None)
        assert learned != (0, 1) and cache

    def test_a_broken_store_does_not_stop_a_refresh(self):
        assert rt.learn_via(SimpleNamespace()) == (0, 0)
        assert rt.learn_via(SimpleNamespace(learn_room_times=lambda *a: "junk")) == (0, 0)
        assert rt.learn_via(SimpleNamespace(learn_room_times=lambda *a: (1, 2))) == (1, 2)


class TestTheMissionStoreLearns:
    def test_names_come_from_the_missions_own_map(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        rec = {"id": "m_1", "ended_at": iso(3000), "pmaps_info": [{"pmap_id": "up"}],
               "timeline": {"finEvents": [_room("1", 100), _travel(700)]}}
        store._records = records_of([rec])
        cache: dict[str, float] = {}
        assert store.learn_room_times(cache, [], {"1": "Kitchen"}, {"up": {"1": "Study"}}, "mop") == (1, 1)
        assert cache == {
            "Study|measured|mop": 600.0, "Study|measured|mop|count": 1.0,
            # The spread's sums (4.6.0, B11).
            "Study|measured|mop|sq_n": 1.0, "Study|measured|mop|sq_sum": 600.0,
            "Study|measured|mop|sq_sumsq": 360000.0,
        }


class TestTheEstimatesUseThem:
    """_compute_room_time_estimates: the mission's mode first, and a
    typical room where a room has no figure yet."""

    @staticmethod
    def _entry(cache, state):
        from custom_components.roomba_plus.const import CONF_BLID  # noqa: F401 - import check only

        cc = SimpleNamespace(regions=[])
        runtime = runtime_data(
            cloud_coordinator=cc,
            robot_profile_store=SimpleNamespace(room_estimate_cache=cache),
            reported=state,
            prime_status_coordinator=None,
        )
        return make_entry(runtime_data=runtime)

    def test_a_braava_gets_its_mop_times_and_a_typical_room(self):
        from custom_components.roomba_plus.sensor_rooms import _compute_room_time_estimates

        cache: dict[str, float] = {}
        rt.remember(cache, "Bedroom", 1800, "mop")
        rt.remember(cache, "Bedroom", 400, "vacuum")
        rt.remember(cache, "Hallway", 1200, "mop")
        entry = self._entry(cache, {"sku": "m611020", "cleanMissionStatus": {"operatingMode": 0}})

        assert _compute_room_time_estimates(entry, ["Bedroom", "Hallway", "Closet"]) == [1800, 1200, 1500]

    def test_without_any_measurement_nothing_is_invented(self):
        from custom_components.roomba_plus.sensor_rooms import _compute_room_time_estimates

        entry = self._entry({}, {"sku": "m611020"})
        assert _compute_room_time_estimates(entry, ["Bedroom"]) == [None]


class TestOddInput:
    """Every branch that guards against a malformed record or state."""

    def test_modes_from_odd_places(self):
        assert rt.current_cleaning_mode({"lastCommand": {"operatingMode": 4}}) == "mop"
        assert rt.current_cleaning_mode({"lastCommand": {"regions": ["x", {"params": {}}]}}) is None
        assert rt.current_cleaning_mode("junk") is None  # type: ignore[arg-type]
        assert rt.robot_default_mode("junk") is None  # type: ignore[arg-type]
        assert rt.record_cleaning_mode(record_of({"cmd": {"operatingMode": 0}}), "mop") == "mop"

    def test_odd_events_are_skipped(self):
        rec = {"ended_at": iso(1000), "timeline": {"finEvents": [
            "junk",
            {"type": "room", "ts": 1, "room": "junk"},
            {"type": "room", "ts": 2, "room": {"status": 0}},
            {"type": "room", "ts": 100, "room": {"rid": "1", "status": 0, "area": 100, "passArea": 80}},
        ]}}
        assert rt.timeline_room_seconds(record_of(rec)) == {"1": 900.0}

    def test_odd_records_are_skipped(self):
        assert rt.learn_from_records(records_of([{"id": "x"}]), {}, [], lambda _r: {}, None) == (0, 0)
        assert rt.learn_via(SimpleNamespace(learn_room_times=lambda *a: (True, 1))) == (0, 0)

    def test_odd_cache_entries_are_ignored(self):
        cache = {"A|measured|mop": True, "B|other": 5.0, "C|measured|nonsense": 50.0}
        assert rt.measured_room_seconds(cache, "A", "mop") is None
        assert rt.measured_room_seconds(cache, "C", "mop") == 50.0


class TestRegionVisits:
    """4.2.21: per room or zone of one mission -- time spent, whether it
    was cleaned, when the robot was done with it."""

    @staticmethod
    def _room(rid, ts, ets=None, status=0, kind="room"):
        key = "rid" if kind == "room" else "zid"
        ev = {"type": kind, "ts": ts, kind: {key: rid, "status": status}}
        if ets is not None:
            ev["ets"] = ets
        return ev

    def test_a_visit_ends_at_the_next_event_not_a_constant_ets(self):
        """The older capture stamps every event with the mission's end as
        `ets`; the next drive is where the room really ended."""
        from custom_components.roomba_plus.room_times import region_visits

        events = [
            {"type": "start", "ts": 1696660066},
            self._room("5", 1696660084, ets=1696662000),
            {"type": "travel", "ts": 1696660945, "ets": 1696662000},
        ]

        visit = region_visits(read_timeline({"finEvents": events}), 1696662000, ROOM, ZONE)["5"]
        assert visit["seconds"] == 861.0
        assert visit["ended_at"] == 1696660945.0

    def test_the_last_room_ends_at_its_own_ets_else_the_mission_end(self):
        from custom_components.roomba_plus.room_times import region_visits

        with_ets = region_visits(read_timeline({"finEvents": [self._room("5", 100, ets=400)]}), 900, ROOM, ZONE)["5"]
        without = region_visits(read_timeline({"finEvents": [self._room("5", 100)]}), 900, ROOM, ZONE)["5"]

        assert with_ets["ended_at"] == 400.0
        assert without["ended_at"] == 900.0

    def test_a_revisit_dates_the_room_by_its_last_visit(self):
        from custom_components.roomba_plus.room_times import region_visits

        events = [
            self._room("5", 100),
            {"type": "evac", "ts": 400},
            self._room("5", 500),
            {"type": "travel", "ts": 700},
        ]

        visit = region_visits(read_timeline({"finEvents": events}), 900, ROOM, ZONE)["5"]
        assert visit["seconds"] == 500.0
        assert visit["ended_at"] == 700.0

    def test_the_time_stuck_is_not_cleaning_time(self):
        """A 775 Combo got stuck in its fourth room, was lifted twice, freed and
        finished. iRobot reports the mission as "ok" and `pauseM` 0."""
        from custom_components.roomba_plus.room_times import region_visits

        events = [
            self._room("20", 224, status=None),
            {"type": "error", "ts": 261, "ets": 392, "error": {"value": 2}},
            {"type": "pause", "ts": 261, "ets": 392},
            {"type": "kidnap", "ts": 335, "ets": 344},
            {"type": "reloc", "ts": 393, "ets": 443},
            self._room("20", 441, ets=572),
            {"type": "travel", "ts": 573, "ets": 643, "travel": {"dest": "dock", "reason": 1}},
        ]

        visit = region_visits(read_timeline({"finEvents": events}), 932, ROOM, ZONE)["20"]
        assert visit["seconds"] == 348.0 - 131.0
        assert visit["ended_at"] == 572.0

    def test_a_zone_ends_the_room_before_it(self):
        from custom_components.roomba_plus.room_times import region_visits

        events = [self._room("5", 100), self._room("9", 300, kind="zone")]

        assert region_visits(read_timeline({"finEvents": events}), 900, ROOM, ZONE)["5"]["ended_at"] == 300.0

    def test_an_event_at_the_same_second_does_not_end_the_room(self):
        """The drive is stamped with the room's start second; it is the
        drive into it."""
        from custom_components.roomba_plus.room_times import region_visits

        events = [
            {"type": "travel", "ts": 100},
            self._room("5", 100),
            {"type": "travel", "ts": 400},
        ]

        assert region_visits(read_timeline({"finEvents": events}), 900, ROOM, ZONE)["5"]["seconds"] == 300.0

    def test_classic_reads_rooms_apart_from_zones_with_the_same_id(self):
        """Room 3 and zone 3 are different places on Classic."""
        from custom_components.roomba_plus.room_times import record_region_visits

        rec = record_of({"ended_at": "2026-09-28T17:00:00+00:00", "timeline": {"finEvents": [
            self._room("3", 0),
            {"type": "travel", "ts": 600},
            self._room("3", 700, kind="zone"),
            {"type": "travel", "ts": 900},
        ]}})

        visit = record_region_visits(rec)["3"]
        assert visit["seconds"] == 600.0
        assert visit["ended_at"] == 600.0


class TestWhyARoomTaughtNothing:
    """B9 (4.6.0): each room of a mission, and whether its time was
    learned -- by the rule the learning itself uses."""

    @staticmethod
    def _rec(*events, **extra):
        return {"id": "m_1", "ended_at": iso(20000), "timeline": {"finEvents": list(events)}, **extra}

    def test_each_reason(self):
        rec = self._rec(
            _room("1", 100), _travel(700),                     # 600 s: learned
            _room("2", 760), _travel(780),                     # 20 s: too short
            _room("3", 800, pass_area=5), _travel(1400),       # 5 %: passage
            _room("4", 1500, status=3), _travel(2000),         # not finished
            _room("5", 2100, status=3), _travel(2200),         # skipped by command
            _room("6", 2300), _travel(2300 + 4 * 3600),        # too long
            skipped_rids=["5"],
        )
        rows = {r["room_id"]: (r["accepted"], r["reason"]) for r in rt.room_learning(record_of(rec))}
        assert rows == {
            "1": (True, None),
            "2": (False, "too_short"),
            "3": (False, "passage"),
            "4": (False, "not_finished"),
            "5": (False, "skipped"),
            "6": (False, "too_long"),
        }

    def test_the_learned_figures_are_the_accepted_rooms(self):
        rec = self._rec(_room("1", 100), _travel(700), _room("2", 760), _travel(780))
        accepted = {r["room_id"]: r["seconds"] for r in rt.room_learning(record_of(rec)) if r["accepted"]}
        assert accepted == {"1": 600.0} == rt.timeline_room_seconds(record_of(rec))

    @pytest.mark.parametrize(("extra", "reason"), [
        ({"result": "stuck"}, "stuck"), ({"result": "cancelled"}, "cancelled"),
        ({"result": "error"}, "error"), ({"pauseM": 3}, "paused"),
    ])
    def test_a_mission_that_teaches_nothing_says_why(self, extra, reason):
        rec = self._rec(_room("1", 100), _travel(700), **extra)
        assert rt.room_learning(record_of(rec)) == [
            {"room_id": "1", "seconds": 600.0, "accepted": False, "reason": reason},
        ]

    def test_no_timeline_nothing(self):
        assert rt.room_learning(record_of({"id": "m_1"})) == []

    def test_the_prime_form(self):
        visits = {
            "10": {"seconds": 300.04, "cleaned": True},
            "11": {"seconds": 12.0, "cleaned": True},
            "12": {"seconds": 200.0, "cleaned": False},
        }
        assert rt.visit_learning(visits) == [
            {"room_id": "10", "seconds": 300.0, "accepted": True, "reason": None},
            {"room_id": "11", "seconds": 12.0, "accepted": False, "reason": "too_short"},
            {"room_id": "12", "seconds": 200.0, "accepted": False, "reason": "passage"},
        ]


class TestTheSpread:
    """B11 (4.6.0): the spread of a room's runs, beside its mean."""

    def test_the_spread_of_the_runs(self):
        cache: dict[str, float] = {}
        for value in (100.0, 200.0, 300.0):
            rt.remember(cache, "K", value, "vacuum")
        runs, spread = rt.room_spread(cache, "K", "vacuum")
        assert runs == 3
        assert spread == pytest.approx(100.0)
        # The mean is still the mean, and the sums are no measurement.
        assert rt.measured_room_seconds(cache, "K", "vacuum") == pytest.approx(200.0)
        assert rt.typical_room_seconds(cache, "vacuum") == pytest.approx(200.0)

    def test_one_run_has_no_spread(self):
        cache: dict[str, float] = {}
        rt.remember(cache, "K", 100.0, "vacuum")
        assert rt.room_spread(cache, "K", "vacuum") == (1, None)

    def test_an_old_mean_without_a_count_is_one_run(self):
        assert rt.room_spread({"K|measured|vacuum": 100.0}, "K", "vacuum") == (1, None)
        assert rt.room_spread({}, "K", "vacuum") == (0, None)


# ── One mission out of the learning, and back (B10) ─────────────────────────


def _mission(mission_id, seconds_by_room):
    """A cloud record whose rooms took these seconds, in order."""
    events, ts = [], 1000
    for rid, seconds in seconds_by_room.items():
        events.append(_room(rid, ts))
        ts += seconds
    return {"missionId": mission_id, "id": f"m_{mission_id}", "ended_at": iso(ts),
            "timeline": {"finEvents": events}}


NAMES = {"1": "Office", "2": "Bath"}


def _learn(records, cache=None, keys=None, runs=None):
    cache = {} if cache is None else cache
    keys = [] if keys is None else keys
    rt.learn_from_records(records_of(records), cache, keys, lambda _r: NAMES, None, runs)
    return cache, keys, runs


class TestOneMissionOutAndBack:
    def test_taken_out_it_is_as_if_never_learned(self):
        good = [_mission("A", {"1": 600, "2": 300}), _mission("B", {"1": 660, "2": 320})]
        outlier = _mission("X", {"1": 3000, "2": 310})
        without, _, _ = _learn(good)
        cache, _, runs = _learn([*good, outlier], runs=[])

        rooms = rt.set_excluded(cache, runs, rt.mission_keys(record_of(outlier)), True)

        assert cache == pytest.approx(without)
        office = next(r for r in rooms if r["room"] == "Office")
        assert (office["before"], office["after"], office["changed"]) == (1420.0, 630.0, True)

    def test_put_back_it_is_as_before(self):
        records = [_mission("A", {"1": 600}), _mission("X", {"1": 3000})]
        cache, _, runs = _learn(records, runs=[])
        before = dict(cache)

        rt.set_excluded(cache, runs, {"missionId:X"}, True)
        again = rt.set_excluded(cache, runs, {"missionId:X"}, True)
        rt.set_excluded(cache, runs, {"missionId:X"}, False)

        assert cache == pytest.approx(before)
        assert [r["changed"] for r in again] == [False]

    def test_the_only_run_takes_the_room_with_it(self):
        cache, _, runs = _learn([_mission("X", {"1": 600})], runs=[])

        rt.set_excluded(cache, runs, {"missionId:X"}, True)

        assert cache == {}

    def test_a_mission_without_logged_runs_is_none(self):
        cache, _, runs = _learn([_mission("A", {"1": 600})], runs=[])
        assert rt.set_excluded(cache, runs, {"missionId:other"}, True) is None

    def test_a_mean_that_would_not_add_up_is_left(self):
        cache = {"Office|measured|unknown": 100.0, "Office|measured|unknown|count": 2.0}
        runs = [{"mission": "id:m_1", "room": "Office", "mode": None,
                 "seconds": 500.0, "excluded": False}]

        rooms = rt.set_excluded(cache, runs, {"id:m_1"}, True)

        assert rooms[0]["changed"] is False and runs[0]["excluded"] is False
        assert cache["Office|measured|unknown"] == 100.0

    def test_the_log_keeps_the_last_missions(self, monkeypatch):
        monkeypatch.setattr(rt, "MAX_LEARNED_KEYS", 2)
        runs: list = []
        for mission in ("a", "b", "c"):
            rt.add_run(runs, mission, "Office", 600.0, None)
        assert [r["mission"] for r in runs] == ["b", "c"]


class TestRunsOfMissionsLearnedBefore:
    def test_they_are_worked_out_from_their_records(self):
        records = [_mission("A", {"1": 600, "2": 300}), _mission("B", {"1": 660})]
        cache, keys, _ = _learn(records)

        runs = rt.seed_runs(records_of(records), cache, keys, lambda _r: NAMES, None)

        assert sorted((r["mission"], r["room"], r["seconds"]) for r in runs) == [
            ("missionId:A", "Bath", 300.0), ("missionId:A", "Office", 600.0),
            ("missionId:B", "Office", 660.0),
        ]
        rt.set_excluded(cache, runs, {"missionId:B"}, True)
        assert cache["Office|measured|unknown"] == pytest.approx(600.0)

    def test_a_room_that_does_not_add_up_keeps_none(self):
        """More runs found than the mean counts: the records changed since."""
        records = [_mission("A", {"1": 600}), _mission("B", {"1": 660})]
        cache = {"Office|measured|unknown": 630.0}   # one run, from before counts
        runs = rt.seed_runs(records_of(records), cache, ["missionId:A", "missionId:B"],
                            lambda _r: NAMES, None)
        assert runs == []

    def test_only_learned_missions(self):
        records = [_mission("A", {"1": 600}), _mission("B", {"1": 660})]
        cache, keys, _ = _learn(records[:1])
        runs = rt.seed_runs(records_of(records), cache, keys, lambda _r: NAMES, None)
        assert {r["mission"] for r in runs} == {"missionId:A"}


class TestLearnInto:
    class _Store:
        def __init__(self, records):
            self.records = records_of(records)

        def learn_room_times(self, cache, keys, names, by_pmap, mode, runs=None):
            return rt.learn_from_records(self.records, cache, keys, lambda _r: names, mode, runs)

        def seed_room_runs(self, cache, keys, names, by_pmap, mode):
            return rt.seed_runs(self.records, cache, keys, lambda _r: names, mode)

    def _profile(self, records):
        cache, keys, _ = _learn(records)
        return SimpleNamespace(room_estimate_cache=cache, room_times_learned=keys,
                               room_runs=[], room_runs_seeded=False)

    def test_the_first_time_it_seeds_and_asks_for_a_save(self):
        old = [_mission("A", {"1": 600})]
        profile = self._profile(old)
        store = self._Store([*old, _mission("B", {"1": 700})])

        assert rt.learn_into(store, profile, NAMES, None, None) == (1, 2)
        assert profile.room_runs_seeded is True
        assert [r["mission"] for r in profile.room_runs] == ["missionId:A", "missionId:B"]
        assert rt.learn_into(store, profile, NAMES, None, None) == (0, 0)

    def test_without_names_it_waits(self):
        profile = self._profile([_mission("A", {"1": 600})])
        rt.learn_into(self._Store([]), profile, {}, None, None)
        assert profile.room_runs_seeded is False


class TestTrustedRoomSeconds:
    """4.9.0 (#286): our own figure counts over the cloud's once it rests
    on three runs."""

    def test_two_runs_are_not_enough(self):
        cache: dict[str, float] = {}
        for seconds in (1200.0, 1300.0):
            rt.remember(cache, "Kitchen", seconds, "vacuum")
        assert rt.trusted_room_seconds(cache, "Kitchen", "vacuum") is None

    def test_three_runs_in_this_mode(self):
        cache: dict[str, float] = {}
        for seconds in (1200.0, 1300.0, 1400.0):
            rt.remember(cache, "Kitchen", seconds, "vacuum")
        rt.remember(cache, "Kitchen", 600.0, "mop")
        assert rt.trusted_room_seconds(cache, "Kitchen", "vacuum") == 1300.0
        assert rt.trusted_room_seconds(cache, "Kitchen", "mop") is None

    def test_without_a_mode_the_one_it_is_cleaned_in_most(self):
        cache: dict[str, float] = {}
        for _ in range(3):
            rt.remember(cache, "Kitchen", 1200.0, "vacuum")
        rt.remember(cache, "Kitchen", 600.0, "mop")
        assert rt.trusted_room_seconds(cache, "Kitchen", None) == 1200.0


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

from hypothesis import given, strategies as st  # noqa: E402

_RUNS = st.lists(st.tuples(st.sampled_from(["vacuum", "mop", "vacuum_mop"]),
                           st.floats(min_value=30, max_value=7200)), max_size=12)


@given(runs=_RUNS, mode=st.sampled_from([None, "vacuum", "mop", "vacuum_mop"]))
def test_a_trusted_figure_rests_on_three_runs_of_one_mode(runs, mode):
    """Never a figure from fewer than three runs of the mode it stands for,
    and never one outside the times those runs took."""
    cache: dict[str, float] = {}
    for run_mode, seconds in runs:
        rt.remember(cache, "Kitchen", seconds, run_mode)

    value = rt.trusted_room_seconds(cache, "Kitchen", mode)

    candidates = [mode] if mode is not None else ["vacuum", "mop", "vacuum_mop"]
    backing = [[s for m, s in runs if m == c] for c in candidates]
    if value is None:
        if mode is not None:
            assert len(backing[0]) < rt.TRUSTED_RUNS
        else:
            assert max(len(b) for b in backing) < rt.TRUSTED_RUNS
    else:
        assert any(len(b) >= rt.TRUSTED_RUNS and min(b) - 1e-6 <= value <= max(b) + 1e-6 for b in backing)
