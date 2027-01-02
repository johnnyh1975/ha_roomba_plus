"""What the calendar of a Classic robot does to its schedule, through the entity."""
from __future__ import annotations

import datetime as dt

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from roombapy_prime.models import Schedule
from hypothesis import given, strategies as st

from custom_components.roomba_plus import classic_calendar_events as events
from tests.classic_schedules import SchedulingRobot, quick_robot  # noqa: F401
from tests.replay import Replay, smart_map

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "quick_robot")


def _entry(days, hour, *rooms, **extra):
    cmd = {"command": "start"}
    if rooms:
        cmd |= {
            "ordered": 1, "pmap_id": "map-1", "user_pmapv_id": "v",
            "regions": [{"region_id": r, "type": "rid", "params": {"twoPass": True}} for r in rooms],
        }
    return {"enabled": True, "type": 0, "start": {"day": days, "hour": hour, "min": 0}, "cmd": cmd, **extra}


KITCHEN = _entry([1, 3, 5], 9, "1")          # Monday, Wednesday, Friday
HALL = _entry([1], 15, "2")                  # Monday afternoon
MODERN = {"sku": "i755840", "cap": {"pose": 1, "pmaps": 4}, "pmaps": [{"map-1": "260918T160000"}]}
LEGACY = {
    "sku": "R980040", "cap": {"pose": 1},
    "cleanSchedule": {
        "cycle": ["none", "start", "none", "start", "none", "none", "none"],
        "h": [0, 9, 0, 9, 0, 0, 0], "m": [0] * 7,
    },
}


async def _calendar(hass, monkeypatch, robot, schedule=None):
    replay = Replay(hass, monkeypatch)
    fake = SchedulingRobot(replay.blid)
    state = {"name": "R", "batPct": 100, **robot,
             "cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": 0, "notReady": 0}}
    if schedule is not None:
        state["cleanSchedule2"] = schedule
    await replay.setup(
        state, robot=fake, platforms=("calendar",),
        cloud_pmaps=smart_map("map-1", [("1", "Kitchen", 300), ("2", "Hall", 300)]) if schedule is not None else None,
    )
    (entity_id,) = [e for e in hass.states.async_entity_ids("calendar") if "schedule" in e]
    return hass.data["calendar"].get_entity(entity_id), fake.sent


async def _shown(hass, calendar):
    now = dt_util.now().replace(hour=0, minute=0) + dt.timedelta(days=1)
    return await calendar.async_get_events(hass, now, now + dt.timedelta(days=7))


async def _event(hass, calendar, weekday, hour):
    """The event on a Python weekday, Monday 0."""
    (found,) = [e for e in await _shown(hass, calendar)
                if (e.start.weekday(), e.start.hour) == (weekday, hour)]
    return found


def _edited(event, **changes):
    return {"dtstart": event.start, "dtend": event.end, "summary": event.summary,
            "rrule": event.rrule, **changes}


async def test_moving_an_event_keeps_its_rooms_and_the_others(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [KITCHEN, HALL])
    event = await _event(hass, calendar, 0, 9)
    assert event.summary == "Cleaning: Kitchen"
    await calendar.async_update_event(event.uid, _edited(event, dtstart=event.start.replace(hour=10)))
    assert [value for _key, value in written] == [[
        {**KITCHEN, "start": {"day": [3, 5], "hour": 9, "min": 0}},
        {**KITCHEN, "start": {"day": [1], "hour": 10, "min": 0}},
        HALL,
    ]]


async def test_repeat_on_another_day_wins_over_the_start_date(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [HALL])
    event = await _event(hass, calendar, 0, 15)
    await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=TU,TH"))
    assert [value for _key, value in written] == [[{**HALL, "start": {"day": [2, 4], "hour": 15, "min": 0}}]]


@pytest.mark.parametrize(("title", "regions"), [
    ("Cleaning: Hall", ["2"]), ("Cleaning", None), ("Before lunch", ["1"]),
])
async def test_a_new_title_can_change_the_rooms(hass, monkeypatch, title, regions):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [_entry([1], 9, "1")])
    event = await _event(hass, calendar, 0, 9)
    await calendar.async_update_event(event.uid, _edited(
        event, summary=title, dtstart=event.start.replace(hour=10)))
    cmd = written[0][1][0]["cmd"]
    assert [r["region_id"] for r in cmd["regions"]] == regions if regions else "regions" not in cmd


async def test_a_move_too_close_to_another_clean_is_refused(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [KITCHEN, HALL])
    event = await _event(hass, calendar, 0, 9)
    with pytest.raises(ServiceValidationError) as refused:
        await calendar.async_update_event(event.uid, _edited(event, dtstart=event.start.replace(hour=14)))
    assert refused.value.translation_key == "schedule_too_close" and not written


@pytest.mark.parametrize(("rrule", "stored"), [(None, 1), ("FREQ=WEEKLY;BYDAY=MO", 0)])
async def test_a_one_time_cleaning_is_one_event_without_a_rule(hass, monkeypatch, rrule, stored):
    """It was shown in every week, as a weekly one. An edit keeps it a
    one-time one unless a rule is set."""
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [_entry([1], 9, "1", type=1)])
    now = dt_util.now()
    (event,) = await calendar.async_get_events(
        hass, now - dt.timedelta(days=30), now + dt.timedelta(days=30))
    assert event.rrule is None
    assert calendar.event.rrule is None
    await calendar.async_update_event(
        event.uid, _edited(event, dtstart=event.start.replace(hour=10), rrule=rrule))
    assert [(e["type"], e["start"]["hour"]) for e in written[0][1]] == [(stored, 10)]


async def test_deleting_one_of_two_on_a_day_keeps_the_other(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [KITCHEN, HALL])
    await calendar.async_delete_event((await _event(hass, calendar, 0, 9)).uid)
    assert [value for _key, value in written] == [[{**KITCHEN, "start": {"day": [3, 5], "hour": 9, "min": 0}}, HALL]]


async def test_an_event_that_is_gone_is_refused(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [KITCHEN])
    for uid in ("weekday-1-0800-1", "weekday-7-0900-1", "hh_abc_s_AE3C"):
        with pytest.raises(ServiceValidationError) as refused:
            await calendar.async_delete_event(uid)
        assert refused.value.translation_key == "schedule_entry_unknown"
        with pytest.raises(ServiceValidationError):
            await calendar.async_update_event(uid, {"dtstart": dt_util.now()})
    assert not written


@pytest.mark.parametrize(("title", "regions"), [("Cleaning: Kitchen", ["1"]), ("Morning", None)])
async def test_a_new_event_cleans_the_rooms_it_names(hass, monkeypatch, title, regions):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [HALL])
    monday = (await _event(hass, calendar, 0, 15)).start
    await calendar.async_create_event(
        dtstart=monday.replace(hour=9), dtend=monday, summary=title, rrule="FREQ=WEEKLY;BYDAY=MO,WE")
    kept, new = written[0][1]
    assert kept == HALL and new["start"] == {"day": [1, 3], "hour": 9, "min": 0}
    assert [r["region_id"] for r in new["cmd"].get("regions", [])] == (regions or [])


async def test_an_unknown_room_is_refused(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [])
    with pytest.raises(ServiceValidationError) as refused:
        await calendar.async_create_event(dtstart=dt_util.now(), summary="Cleaning: Kitchn")
    assert refused.value.translation_key == "calendar_room_not_found" and not written


async def test_a_rule_that_is_not_weekly_is_refused(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [KITCHEN])
    event = await _event(hass, calendar, 0, 9)
    with pytest.raises(ServiceValidationError):
        await calendar.async_create_event(dtstart=event.start, summary="x", rrule="FREQ=MONTHLY")
    with pytest.raises(ServiceValidationError):
        await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=DAILY"))
    assert not written


async def test_two_rooms_of_one_name_are_refused(hass, monkeypatch):
    calendar, written = await _calendar(hass, monkeypatch, MODERN, [])
    monkeypatch.setattr(events, "match_rooms", lambda *_a: (_ for _ in ()).throw(
        events.AmbiguousRoomError("bath", ["Bath 1", "Bath 2"])))
    with pytest.raises(ServiceValidationError):
        await calendar.async_create_event(dtstart=dt_util.now(), summary="bath")
    assert not written


class TestOneCleaningPerDay:
    """`cleanSchedule` of a 900-series: Monday and Wednesday at nine."""

    async def test_an_event_moves(self, hass, monkeypatch):
        calendar, written = await _calendar(hass, monkeypatch, LEGACY)
        event = await _event(hass, calendar, 0, 9)
        await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=FR"))
        assert [d for d, on in enumerate(written[0][1]["cycle"]) if on == "start"] == [3, 5]
        assert written[0][1]["h"][5] == 9

    async def test_a_day_that_is_taken_is_not_overwritten(self, hass, monkeypatch):
        calendar, written = await _calendar(hass, monkeypatch, LEGACY)
        event = await _event(hass, calendar, 0, 9)
        wednesday = (await _event(hass, calendar, 2, 9)).start.replace(hour=11)
        with pytest.raises(ServiceValidationError) as refused:
            await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=WE"))
        assert refused.value.translation_key == "schedule_day_taken"
        with pytest.raises(ServiceValidationError):
            await calendar.async_create_event(dtstart=wednesday, summary="Morning")
        assert not written

    async def test_an_event_is_deleted(self, hass, monkeypatch):
        calendar, written = await _calendar(hass, monkeypatch, LEGACY)
        await calendar.async_delete_event((await _event(hass, calendar, 0, 9)).uid)
        assert [d for d, on in enumerate(written[0][1]["cycle"]) if on == "start"] == [3]


@given(st.integers(0, 6), st.integers(0, 23), st.integers(0, 59), st.lists(st.from_regex(r"[0-9]{1,3}", fullmatch=True)))
def test_an_events_identity_finds_its_entry(day, hour, minute, rooms):
    def _stored(at):
        entry = _entry([day], at, *rooms)
        return Schedule(weekdays=[(day - 1) % 7], start=dt.time(at, minute), enabled=True, stored=entry)

    uid = events.event_uid(day, hour, minute, rooms)
    assert events._find([_stored((hour + 1) % 24), _stored(hour)], uid) == (1, (day - 1) % 7)
