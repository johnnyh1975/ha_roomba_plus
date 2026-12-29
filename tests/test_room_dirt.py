"""room_dirt.py: how dirty each room gets, for each map."""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st
import pytest

from custom_components.roomba_plus.const import SQFT_TO_M2
from custom_components.roomba_plus.mission_record import MissionRecord
from custom_components.roomba_plus.room_dirt import RoomDirt
from tests.mission_records import cloud_with_maps, iso, record_of

#: Ten square metres, as the cloud says it.
TEN_M2 = 10 / SQFT_TO_M2


def clean(day: float, map_id: str = "up", **passes: float) -> MissionRecord:
    """A mission that ended on `day` and finished the rooms r<id>=passes."""
    return record_of({
        "ended_at": iso(int(day * 86400)), "pmaps_info": [{"pmap_id": map_id}],
        "timeline": {"finEvents": [
            {"type": "room", "ts": 1, "room": {
                "rid": rid[1:], "status": 0, "passCount": count, "area": TEN_M2,
            }}
            for rid, count in passes.items()
        ]},
    })


def learned(*records: MissionRecord) -> RoomDirt:
    dirt = RoomDirt()
    dirt.learn(records, lambda record: record.map_id)
    return dirt


def test_a_mission_counts_once_however_often_the_cloud_is_asked():
    """Every refresh read the last mission again, a day long: one clean
    moved the figure as if the room had been cleaned at every refresh."""
    missions = [clean(1, r1=1, r2=1), clean(3, r1=3, r2=1)]
    dirt = learned(*missions)
    once = dirt.to_dict()
    assert once["up"]["1"]["index"] == pytest.approx(0.2 * 0.3 + 0.8 * 0.1)
    assert once["up"]["1"]["per_day"] == pytest.approx(0.3 / 2)
    assert dirt.learn(missions, lambda record: record.map_id) is False
    assert dirt.to_dict() == once


def test_both_records_of_one_mission_are_one_clean():
    """The archive and the mission store date its end up to 120 s apart."""
    dirt = learned(clean(1, r1=1))
    assert dirt.learn([clean(1 + 120 / 86400, r1=1)], lambda record: record.map_id) is False


def test_a_mission_whose_two_ends_lie_far_apart_is_one_clean():
    """A failed one: the robot reports its end, the cloud a later one."""
    first, again = clean(1, r1=1), clean(1 + 1800 / 86400, r1=1)
    first.started_at = again.started_at = iso(86400 - 3600)
    assert learned(first, again).to_dict() == learned(first).to_dict()


def test_a_mission_between_two_refreshes_counts_too():
    assert learned(clean(1, r1=1), clean(2, r1=2), clean(3, r1=1)).to_dict()["up"]["1"][
        "index"] == pytest.approx(0.2 * 0.1 + 0.8 * (0.2 * 0.2 + 0.8 * 0.1))


def test_two_cleans_within_hours_do_not_say_how_fast_it_gets_dirty():
    dirt = learned(clean(1, r1=2), clean(1.1, r1=2))
    assert dirt.to_dict()["up"]["1"]["per_day"] is None
    dirt.learn([clean(2.1, r1=1)], lambda record: record.map_id)
    assert dirt.to_dict()["up"]["1"]["per_day"] == pytest.approx(0.1), "since the last clean"


def test_room_1_of_two_floors_is_two_rooms():
    dirt = learned(clean(1, "down", r1=9, r2=1), clean(2, "up", r1=1, r2=1))
    assert dirt.relative("up") == {"1": 1.0, "2": 1.0}
    assert dirt.relative("down") == {"1": pytest.approx(1.8), "2": pytest.approx(0.2)}


def test_a_mission_with_an_unknown_map_counts_for_a_robot_with_one():
    mission = clean(1, r1=1)
    mission.pmaps_info = None
    for maps, known in ((("up",), "up"), (("up", "down"), None)):
        assert cloud_with_maps(*maps).map_id_of(mission) == known
    # The cloud was never reached: what the robot reports decides.
    for reported, known in (((), None), (("up",), "up"), (("up", "down"), None)):
        cloud = cloud_with_maps()
        cloud.data = None
        cloud.seed_pmap_id_from_local({"pmaps": [{m: "260101T000000"} for m in reported]})
        assert cloud.map_id_of(mission) == known
    assert not learned(mission)


def test_an_unfinished_room_or_one_without_size_teaches_nothing():
    for room in (
        {"rid": "1", "status": 1, "passCount": 1, "area": 90},
        {"rid": "1", "status": 0, "passCount": 1, "area": 0},
        {"rid": "1", "status": 0, "area": 90},
    ):
        mission = clean(1)
        mission.timeline = {"finEvents": [{"type": "room", "room": room}]}
        assert not learned(mission)


def test_a_mission_archived_without_its_timeline_has_the_same_figures():
    old = record_of({
        "ended_at": iso(86400), "pmaps_info": [{"pmap_id": "up"}],
        "rooms_completed": {"1": {"passes": 2, "area": TEN_M2}, "2": "bad"},
    })
    assert learned(old).to_dict() == learned(clean(1, r1=2)).to_dict()


def test_the_suggestion_is_when_the_room_is_as_dirty_as_usual():
    dirt = learned(
        clean(1, r1=1, r2=1, r3=1), clean(3, r1=1), clean(6, r2=1), clean(100, r3=1),
        clean(1, "down", r1=1), clean(2, "down", r1=1),
    )
    assert dirt.suggested_days() == {"up": {"1": 2.0, "2": 5.0, "3": 14.0}}, (
        "at most 14 days, and nothing for a map with one room"
    )


@pytest.mark.parametrize("stored", [
    None, [], {"up": None}, {"up": {"1": None}}, {"up": {"1": {"index": 1.0}}},
    {"up": {"1": {"index": "x", "counted_until": 1}}},
    {"up": {"1": {"index": 0, "counted_until": 1}}},
])
def test_what_does_not_fit_the_stored_form_is_left_out(stored):
    assert not RoomDirt.from_dict(stored)


@given(st.lists(st.tuples(
    st.floats(1, 60), st.sampled_from(["up", "down"]),
    st.dictionaries(st.sampled_from(["r1", "r2", "r3"]), st.integers(1, 6), min_size=1),
), max_size=12))
def test_the_figures_stay_plausible_and_survive_the_store(cleans: list[Any]):
    records = [clean(day, map_id, **rooms) for day, map_id, rooms in sorted(cleans, key=lambda c: c[0])]
    dirt = learned(*records)
    assert RoomDirt.from_dict(dirt.to_dict()).to_dict() == dirt.to_dict()
    for map_id in ("up", "down"):
        relative = dirt.relative(map_id).values()
        assert not relative or min(relative) <= 1.0 + 1e-9 <= max(relative) + 2e-9
    for rooms in dirt.suggested_days().values():
        assert all(1.0 <= days <= 14.0 for days in rooms.values())
