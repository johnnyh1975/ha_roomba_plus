"""Cleanings that Home Assistant starts since the robot cannot keep them: a calendar event
in, a command to the robot out (docs/development/schedules.md)."""
import datetime as dt

import pytest
from freezegun import freeze_time
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from tests.classic_schedules import SchedulingRobot, quick_robot  # noqa: F401
from tests.replay import Replay, smart_map

REST = {"cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": 0, "notReady": 0}}
#: Monday at nine, every week.
EPHEMERAL = {"sku": "R980040", "cap": {"pose": 1}, "schedHold": False, "cleanSchedule": {
    "cycle": ["none", "start", *["none"] * 5], "h": [0, 9, 0, 0, 0, 0, 0], "m": [0] * 7}}
SMART = {"sku": "i755840", "cleanSchedule2": [], "schedHold": False,
         "pmaps": [{"map-1": "v1"}], "cap": {"pmaps": 5}}
#: A Saturday.
NOW = dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.UTC)


class Home:
    """Home Assistant with one robot, and its clock."""

    def __init__(self, hass, monkeypatch, freezer):
        self.hass, self._freezer = hass, freezer
        self._replay = Replay(hass, monkeypatch)
        self._replay.clock.epoch = NOW.timestamp()
        self.robot = SchedulingRobot(self._replay.blid)

    async def set_up(self, state):
        rooms = smart_map("map-1", [("1", "Kitchen", 300), ("2", "Hall", 300)]) if state is SMART else None
        self.entry = await self._replay.setup(
            {"name": "R", "batPct": 100, **REST, **state}, robot=self.robot,
            platforms=("calendar", "vacuum", "sensor"), cloud_pmaps=rooms)
        return self

    @property
    def calendar(self):
        (one,) = [e for e in self.hass.states.async_entity_ids("calendar") if "schedule" in e]
        return self.hass.data["calendar"].get_entity(one)

    async def events(self, days=30):
        """[(day of January, hour, title)] without the weekly ones."""
        found = await self.calendar.async_get_events(
            self.hass, NOW - dt.timedelta(days=1), NOW + dt.timedelta(days=days))
        return [one for one in found if one.rrule is None]

    async def until(self, moment):
        self._freezer.move_to(moment)
        self._replay.clock.move_to((moment - NOW).total_seconds())
        async_fire_time_changed(self.hass, moment)
        await self.hass.async_block_till_done()

    @property
    def started(self):
        return [one for one in self.robot.commands if one.get("command") == "start"]


@pytest.fixture
def home(hass, monkeypatch, quick_robot, enable_custom_integrations):  # noqa: F811
    # It goes on: the library waits for the robot's answer.
    with freeze_time(NOW, tick=True) as freezer:
        yield Home(hass, monkeypatch, freezer)


def _shown(events):
    return [(one.start.day, one.start.hour, one.summary) for one in events]


def _at(day, hour):
    return dt.datetime(2027, 1, day, hour, tzinfo=dt_util.get_default_time_zone())


async def test_a_robot_without_dates_cleans_once_on_the_day(home):
    """It knows one time for each weekday. It cleaned in every week from then on."""
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="Before the visit")
    assert home.robot.sent == [] and _shown(await home.events()) == [(12, 15, "Cleaning")]

    await home.until(_at(12, 15) - dt.timedelta(minutes=1))
    assert home.started == []
    await home.until(_at(12, 15))
    assert len(home.started) == 1
    # Still shown while it may run, as the robot's own are.
    assert home.calendar.event.start == _at(12, 15)
    await home.until(_at(19, 15))
    assert len(home.started) == 1


async def test_the_day_may_have_a_weekly_cleaning_too(home, hass):
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(4, 7), summary="x")
    assert home.robot.sent == []
    (sensor,) = [e for e in hass.states.async_entity_ids("sensor") if e.endswith("next_clean")]
    await hass.async_block_till_done()
    assert dt_util.parse_datetime(hass.states.get(sensor).state) == _at(4, 7)


async def test_a_date_out_of_the_robots_reach_keeps_its_rooms(home):
    """An i, s or j series robot knows only the coming week."""
    await home.set_up(SMART)
    await home.calendar.async_create_event(dtstart=_at(20, 9), summary="Cleaning: Hall, Kitchen")
    assert home.robot.sent == [] and _shown(await home.events()) == [(20, 9, "Cleaning: Hall, Kitchen")]
    await home.until(_at(20, 9))
    (command,) = home.started
    assert [one["region_id"] for one in command["regions"]] == ["2", "1"]


async def test_it_moves_and_goes(home):
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="x")
    (event,) = await home.events()
    as_sent = {"summary": event.summary, "description": event.description, "dtend": event.end}
    await home.calendar.async_update_event(event.uid, {**as_sent, "dtstart": _at(13, 8)})
    (moved,) = await home.events()
    assert _shown([moved]) == [(13, 8, "Cleaning")]

    with pytest.raises(ServiceValidationError) as refused:
        await home.calendar.async_update_event(moved.uid, {**as_sent, "dtstart": _at(1, 8)})
    assert refused.value.translation_key == "schedule_date_over"
    assert _shown(await home.events()) == [(13, 8, "Cleaning")]

    await home.calendar.async_delete_event(moved.uid)
    assert await home.events() == []
    await home.until(_at(13, 8))
    assert home.started == []


async def test_with_a_rule_it_becomes_the_robots(home):
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="x")
    (event,) = await home.events()
    await home.calendar.async_update_event(
        event.uid, {"dtstart": _at(12, 15), "summary": event.summary, "rrule": "FREQ=WEEKLY;BYDAY=TU"})
    assert await home.events() == []
    assert home.robot.sent[-1][1]["cycle"][1:3] == ["start", "start"]


async def test_the_robots_own_moved_out_of_its_reach_goes_to_home_assistant(home):
    await home.set_up({**SMART})
    home.robot.report({"cleanSchedule2": [{
        "enabled": True, "type": 1, "start": {"day": [1], "hour": 9, "min": 0},
        "cmd": {"command": "start", "pmap_id": "map-1", "regions": [{"region_id": "1", "type": "rid"}]}}]})
    (event,) = await home.events()
    await home.calendar.async_update_event(
        event.uid, {"dtstart": _at(20, 9), "summary": event.summary, "description": event.description})
    assert home.robot.sent[-1] == ("cleanSchedule2", [])
    assert [(one.start.day, one.summary.split(": ")[1:]) for one in await home.events()] == [
        (20, event.summary.split(": ")[1:])]


@pytest.mark.parametrize(("back", "starts"), [(dt.timedelta(minutes=10), 1), (dt.timedelta(hours=2), 0)])
async def test_home_assistant_was_off_at_the_time(home, hass, back, starts):
    """A little late it still cleans; hours later nobody expects it."""
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="x")
    assert await hass.config_entries.async_unload(home.entry.entry_id)
    await home.until(_at(12, 15) + back)
    assert await hass.config_entries.async_setup(home.entry.entry_id)
    await hass.async_block_till_done()
    assert home.started == []
    await home.until(_at(12, 15) + back + dt.timedelta(minutes=1))
    assert len(home.started) == starts


async def test_a_robot_that_was_away_is_tried_again(home):
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="x")
    home.robot.online = False
    await home.until(_at(12, 15))
    assert home.started == []
    home.robot.online = True
    await home.until(_at(12, 15) + dt.timedelta(minutes=1))
    assert len(home.started) == 1


@pytest.mark.parametrize("state", [
    {"schedHold": True},
    {"cleanMissionStatus": {"cycle": "clean", "phase": "run", "error": 0, "notReady": 0}}])
async def test_a_hold_or_a_running_cleaning_leaves_it_out(home, state):
    await home.set_up(EPHEMERAL)
    await home.calendar.async_create_event(dtstart=_at(12, 15), summary="x")
    home.robot.report(state)
    await home.until(_at(12, 15))
    home.robot.report({"schedHold": False, **REST})
    await home.until(_at(12, 15) + dt.timedelta(minutes=2))
    assert home.started == []


async def test_a_file_that_cannot_be_read_does_not_stop_the_setup(home, hass_storage):
    hass_storage["roomba_plus_single_cleanings_x"] = {}
    await home.set_up(EPHEMERAL)
    held = home.entry.runtime_data.single_cleanings
    hass_storage[f"roomba_plus_single_cleanings_{home.entry.entry_id}"] = {
        "version": 1, "key": "x", "data": {"cleanings": [{"uid": "once-1"}]}}
    await held.async_load()
    assert list(held) == []
