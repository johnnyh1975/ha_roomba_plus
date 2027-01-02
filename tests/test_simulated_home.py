"""Roomba+ in Home Assistant with the simulated robots and the simulated iRobot cloud
of roombapy-prime-tools: both real libraries, real connections, no network.

What this proves: docs/development/tests.md#the-simulated-home"""
import asyncio
import os
import ssl
from datetime import timedelta
from unittest.mock import MagicMock, patch

import aiohttp.resolver
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.roomba_plus import availability
from custom_components.roomba_plus.const import (
    CONF_BLID,
    CONF_CONNECTION_TYPE,
    CONF_IROBOT_PASSWORD,
    CONF_IROBOT_USERNAME,
    DOMAIN,
)
from custom_components.roomba_plus.models import ConnectionType
from custom_components.roomba_plus.schedules import schedules_payload

simulator = pytest.importorskip("roombapy_prime_tools.simulator")

MODELS = ["600", "980", "essential", "i7", "i8", "j7", "j9", "m6",
          "mini", "combo", "combo-plus", "max", "775"]
#: 40 seconds each. One of each kind with a pull request, every model at night.
WHOLE_MISSIONS = MODELS if os.environ.get("SIMULATED_MISSIONS") == "all" else ["980", "i7", "max"]


class _Resolver(aiohttp.resolver.ThreadedResolver):
    async def real_close(self) -> None:
        """Home Assistant's own resolver has it."""


@pytest.fixture
async def simulated(hass, enable_custom_integrations, socket_enabled, request):
    """The simulated home with one robot. Home Assistant asks a name server itself and
    keeps its own certificates; here both lead to the simulated home."""
    hass.http = MagicMock()
    async with simulator.SimulatedHome([request.param], speed=60) as home:
        trusted = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
        client = "homeassistant.helpers.aiohttp_client"
        with (
            patch("homeassistant.util.ssl.client_context", lambda *_a, **_k: trusted),
            patch(f"{client}._async_make_resolver", lambda _hass: _Resolver()),
        ):
            yield home


@pytest.fixture
async def vacuum(hass, simulated):
    """The vacuum of the simulated robot, set up as its dialog does."""
    robot = simulated.robots[0]
    data = {CONF_BLID: robot.blid, CONF_IROBOT_USERNAME: simulated.username,
            CONF_IROBOT_PASSWORD: simulated.password}
    if robot.blid in simulated.addresses:
        data |= {CONF_HOST: simulated.address(robot), CONF_PASSWORD: robot.password}
    else:
        data[CONF_CONNECTION_TYPE] = ConnectionType.CLOUD_ONLY.value
    entry = MockConfigEntry(
        domain=DOMAIN, version=25, unique_id=robot.blid, title=robot.name, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    yield next(one.entity_id for one in er.async_entries_for_config_entry(
        er.async_get(hass), entry.entry_id) if one.domain == "vacuum")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def _becomes(hass, entity_id, *states):
    try:
        async with asyncio.timeout(20):
            while hass.states.get(entity_id).state not in states:
                await asyncio.sleep(0.05)
    except TimeoutError:
        pytest.fail(f"{hass.states.get(entity_id).state}, not {states}")


@pytest.mark.parametrize("simulated", MODELS, indirect=True)
async def test_it_cleans_gets_stuck_and_goes_home(hass, simulated, vacuum):
    robot = simulated.robots[0]
    await _becomes(hass, vacuum, "docked")

    await hass.services.async_call("vacuum", "start", {"entity_id": vacuum}, blocking=True)
    await _becomes(hass, vacuum, "cleaning")

    robot.get_stuck(error=9)
    await _becomes(hass, vacuum, "error")

    await hass.services.async_call(
        "vacuum", "return_to_base", {"entity_id": vacuum}, blocking=True)
    await _becomes(hass, vacuum, "returning", "docked")
    await _becomes(hass, vacuum, "docked")


@pytest.mark.parametrize("simulated", MODELS, indirect=True)
async def test_a_robot_that_goes_off_comes_back(hass, simulated, vacuum, monkeypatch):
    monkeypatch.setattr(availability, "LOCAL_UNAVAILABLE_GRACE_SEC", 1)
    await _becomes(hass, vacuum, "docked")
    simulated.robots[0].offline = True
    await _becomes(hass, vacuum, "unavailable")
    simulated.robots[0].offline = False
    await _becomes(hass, vacuum, "docked")


@pytest.mark.parametrize("simulated", WHOLE_MISSIONS, indirect=True)
async def test_a_whole_mission_gets_its_result(hass, simulated, vacuum):
    robot = simulated.robots[0]
    await _becomes(hass, vacuum, "docked")
    over = next(at for at, said in robot.profile.course
                if said.get("cleanMissionStatus", {}).get("cycle") == "none")
    # Why: docs/development/missions.md#a-short-run-that-did-nothing-is-not-a-mission
    simulated.clock.speed = over / 35

    await hass.services.async_call("vacuum", "start", {"entity_id": vacuum}, blocking=True)
    await _becomes(hass, vacuum, "cleaning")
    async with asyncio.timeout(60):
        while robot.mission is not None:
            await asyncio.sleep(0.1)
    # Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
    await asyncio.sleep(2.1)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))

    await _becomes(hass, vacuum, "docked")
    sensor = vacuum.replace("vacuum.", "sensor.")
    # Recorded: the Essential went home with an empty battery and gave up.
    result = "cancelled" if robot.profile.model == "essential" else "completed"
    await _becomes(hass, f"{sensor}_last_mission_result", result)


@pytest.mark.parametrize("simulated", ["max", "775"], indirect=True)
async def test_a_prime_schedule_is_changed_switched_and_removed(hass, simulated, vacuum):
    """Two in one group, as the app makes them: a write sends both, and the other stays."""
    def weekly(hour):
        return {"schedule_id": f"at-{hour}", "options": {
            "enabled": True, "frequency": "WEEKLY", "start": {"day": [1], "hour": hour, "min": 0}}}

    async def act(name, **data):
        return await hass.services.async_call(
            DOMAIN, name, {"entity_id": vacuum, "schedule_id": "at-9", **data},
            blocking=True, return_response=True)

    def in_the_cloud():
        return {one["schedule_id"]: (one["options"]["enabled"], one["options"]["start"]["hour"])
                for group in simulated.cloud.schedules for one in group["schedules"]}

    simulated.cloud.schedules.append(
        {"household_schedule_id": "app", "schedules": [weekly(9), weekly(11)]})

    answer = await act("update_schedule", time="10:00:00")
    assert in_the_cloud() == {"at-9": (True, 10), "at-11": (True, 11)}

    await hass.async_block_till_done()
    both = [answer["switch"], answer["switch"].replace("at_9", "at_11")]
    await hass.services.async_call("switch", "turn_off", {"entity_id": both}, blocking=True)
    assert in_the_cloud() == {"at-9": (False, 10), "at-11": (False, 11)}
    assert [hass.states.get(one).state for one in both] == ["off", "off"]

    await act("delete_schedule")
    assert in_the_cloud() == {"at-11": (False, 11)}


def _schedule_calendar(hass, simulated):
    registry = er.async_get(hass)
    (entity_id,) = [one for kind in ("schedule", "prime_schedule") if (one := registry.async_get_entity_id(
        "calendar", DOMAIN, f"roomba_plus_{simulated.robots[0].blid}_{kind}"))]
    return hass.data["calendar"].get_entity(entity_id)


@pytest.mark.parametrize("simulated", ["max", "775", "i7"], indirect=True)
async def test_rooms_are_planned_the_same_on_every_robot_with_maps(hass, simulated, vacuum):
    """By the action and by the calendar; the answer lists what the robot or the account holds."""
    rooms = (await hass.services.async_call(
        DOMAIN, "get_rooms", {"entity_id": vacuum}, blocking=True, return_response=True))["rooms"]
    first, second = [room["name"] for room in rooms][:2]

    made = await hass.services.async_call(
        DOMAIN, "create_schedule",
        {"entity_id": vacuum, "days": ["fri"], "time": "11:00:00", "rooms": [first]},
        blocking=True, return_response=True)
    assert made["confirmed"]

    start = (dt_util.now() + timedelta(days=2)).replace(hour=15, minute=0, second=0, microsecond=0)
    await _schedule_calendar(hass, simulated).async_create_event(
        summary=second, dtstart=start, dtend=start + timedelta(hours=1), rrule="FREQ=WEEKLY")

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    listed = schedules_payload(hass, entry)
    assert [(one["time"][:5], [room["name"] for room in one["rooms"]]) for one in listed["schedules"]] == [
        ("11:00", [first]), ("15:00", [second])]


@pytest.mark.parametrize("simulated", ["980"], indirect=True)
async def test_a_robot_without_maps_refuses_a_plan_with_rooms(hass, simulated, vacuum):
    before = dict(simulated.robots[0].state["cleanSchedule"])
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "create_schedule",
            {"entity_id": vacuum, "days": ["fri"], "time": "11:00:00", "rooms": ["Kitchen"]},
            blocking=True, return_response=True)
    assert simulated.robots[0].state["cleanSchedule"] == before


@pytest.mark.parametrize("simulated", ["980"], indirect=True)
async def test_a_single_event_starts_a_robot_that_knows_no_dates(hass, simulated, vacuum):
    await _becomes(hass, vacuum, "docked")
    before = dict(simulated.robots[0].state["cleanSchedule"])
    # Soon: a jump of days would also run out the connection's own timers.
    start = (dt_util.now() + timedelta(seconds=65)).replace(second=0, microsecond=0)
    await _schedule_calendar(hass, simulated).async_create_event(
        summary="Before the visit", dtstart=start, dtend=start + timedelta(hours=1))
    assert simulated.robots[0].state["cleanSchedule"] == before
    async_fire_time_changed(hass, start)
    await _becomes(hass, vacuum, "cleaning")


@pytest.mark.parametrize("simulated", ["max", "775"], indirect=True)
async def test_a_prime_plan_for_the_whole_home_follows_the_one_from_the_app(hass, simulated, vacuum):
    async def create():
        return await hass.services.async_call(
            DOMAIN, "create_schedule",
            {"entity_id": vacuum, "days": ["fri"], "time": "11:00:00", "frequency": "monthly"},
            blocking=True, return_response=True)

    with pytest.raises(ServiceValidationError):
        await create()

    whole = [{"command": {"command": "start", "select_all": True}}]
    first = {"schedule_id": "at-9", "options": {
        "robot_id": simulated.robots[0].blid, "name": "First", "enabled": True,
        "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
        "commands": whole, "created_time": "then"}}
    simulated.cloud.schedules.append({"household_schedule_id": "app", "schedules": [first]})
    made = await create()

    kept, new = [one for group in simulated.cloud.schedules for one in group["schedules"]]
    assert kept == first
    assert made["confirmed"] and made["id"] == new["schedule_id"]
    options = new["options"]
    assert (options["frequency"], options["start"], options["commands"]) == (
        "MONTHLY", {"day": [5], "hour": 11, "min": 0}, whole)
    assert "created_time" not in options


@pytest.mark.parametrize("simulated", ["980", "i7"], indirect=True)
async def test_a_classic_schedule_is_made_moved_and_removed(hass, simulated, vacuum):
    """By the actions and the calendar. The 980 has one time a day, the i7 a list of entries."""
    async def act(name, **data):
        return await hass.services.async_call(
            DOMAIN, name, {"entity_id": vacuum, **data}, blocking=True, return_response=True)

    def on_the_robot():
        """{robot weekday: hour}, 0 is Sunday."""
        state = simulated.robots[0].state
        if "cleanSchedule2" in state:
            return {day: one["start"]["hour"]
                    for one in state["cleanSchedule2"] for day in one["start"]["day"]}
        week = state["cleanSchedule"]
        return {day: week["h"][day] for day, what in enumerate(week["cycle"]) if what == "start"}

    made = await act("create_schedule", days=["tue", "thu"], time="08:00:00")
    assert made["confirmed"] and on_the_robot() == {2: 8, 4: 8}

    moved = await act("update_schedule", schedule_id=made["id"], time="10:30:00")
    assert moved["confirmed"] and on_the_robot()[2] == 10

    calendar = hass.data["calendar"].get_entity(er.async_get(hass).async_get_entity_id(
        "calendar", DOMAIN, f"roomba_plus_{simulated.robots[0].blid}_schedule"))
    now = dt_util.now().replace(hour=0, minute=0) + timedelta(days=1)
    (event,) = [one for one in await calendar.async_get_events(hass, now, now + timedelta(days=7))
                if one.start.weekday() == 1]
    await calendar.async_delete_event(event.uid)
    assert list(on_the_robot()) == [4]
