"""A robot in its dock is disconnected so that it can sleep, and is there when needed."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from homeassistant.util import dt as dt_util
from roombapy import RoombaAuthError, RoombaClient, RoombaConnectionError

import custom_components.roomba_plus as integration
from custom_components.roomba_plus import dock_sleep as ds
from custom_components.roomba_plus.availability import is_locally_available
from custom_components.roomba_plus.command_watch import async_know_state
from custom_components.roomba_plus.const import CONF_SLEEP_IN_DOCK
from custom_components.roomba_plus.diagnostics import async_get_config_entry_diagnostics
from custom_components.roomba_plus.mission_recorder import MissionRecording, recordings
from custom_components.roomba_plus.mission_status import MissionStatus
from custom_components.roomba_plus.services import async_send_watched
from tests.fake_classic_robot import FakeClassicRobot
from tests.replay import BLID, Replay


def _mission(phase: str = "charge", cycle: str = "none", not_ready: int = 0) -> dict[str, Any]:
    return {"cleanMissionStatus": {
        "phase": phase, "cycle": cycle, "nMssn": 6, "notReady": not_ready,
    }}


class Robot(FakeClassicRobot):
    """A robot that counts who connects. It tells its whole state to whoever does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(BLID)
        self.state: dict[str, Any] = {"name": "Robbie", "sku": "R676020", "batPct": 100, **_mission()}
        self.connects = 0
        self.silent = False
        self.error: Exception | None = None
        robot = self

        async def connect(client: RoombaClient) -> None:
            robot.connects += 1
            if robot.error is not None:
                if isinstance(robot.error, RoombaAuthError):
                    client.auth_error = robot.error
                raise robot.error
            robot.attach(client)
            await client._notify_state(connected=True, error=None)
            if not robot.silent:
                robot.report(robot.state)

        async def disconnect(client: RoombaClient) -> None:
            client._connected = False
            client._client = None

        monkeypatch.setattr(RoombaClient, "connect", connect)
        monkeypatch.setattr(RoombaClient, "disconnect", disconnect)

    @property
    def connected(self) -> bool:
        assert self._client is not None
        return self._client.connected


class House:
    """The entry, set up through Home Assistant and the real connection phase."""

    def __init__(self, hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hass = hass
        self.robot = Robot(monkeypatch)
        self._monkeypatch = monkeypatch
        self.replay = Replay(hass, monkeypatch)

    async def setup(self, *, on: bool = True, platforms: tuple[str, ...] = (), **state: Any) -> House:
        self.robot.state |= state
        real_phase = integration._phase_connect
        original = self._monkeypatch.setattr

        def keep_the_real_phase(target: Any, name: Any, *rest: Any, **kw: Any) -> None:
            if target is integration and name == "_phase_connect":
                rest = (real_phase,)
            original(target, name, *rest, **kw)

        self._monkeypatch.setattr = keep_the_real_phase  # type: ignore[method-assign]
        original(integration, "_warm_tls_context", lambda: None)
        original(integration, "async_connect_or_timeout", _connect_at_once)
        try:
            await self.replay.setup(self.robot.state, options={CONF_SLEEP_IN_DOCK: on}, platforms=platforms)
        finally:
            self._monkeypatch.setattr = original  # type: ignore[method-assign]
        return self

    @property
    def entry(self) -> Any:
        return self.replay.entry

    @property
    def sleep(self) -> ds.DockSleep:
        found = self.entry.runtime_data.dock_sleep
        assert found is not None
        return found

    async def wait(self, seconds: float) -> None:
        """Let the time pass, tick by tick."""
        for _ in range(round(seconds / ds.TICK.total_seconds())):
            self.replay.clock.move_to(self.replay.clock.elapsed + ds.TICK.total_seconds())
            data = self.entry.runtime_data
            if data.dock_sleep is not None:
                data.dock_sleep._on_tick(dt_util.utcnow())
            await self.settle()

    async def settle(self) -> None:
        """Let the look or the disconnecting that a tick began come to its end."""
        for _ in range(10):
            await asyncio.sleep(0)
        await self.hass.async_block_till_done()

    async def until_asleep(self) -> None:
        await self.wait(ds.AFTER_COMMAND_SEC + 20)
        assert self.sleep.asleep and not self.robot.connected


async def _connect_at_once(_hass: Any, roomba: Any) -> dict[str, Any]:
    """Without the seconds the real one leaves the robot to say more."""
    await roomba.connect()
    return {"name": "Robbie"}


@pytest.fixture
async def house(hass, monkeypatch, enable_custom_integrations):
    made = House(hass, monkeypatch)
    yield made
    if made.entry is not None:
        await made.replay.unload()


@pytest.mark.asyncio
async def test_without_the_option_the_connection_stays(house):
    await house.setup(on=False)
    await house.wait(3600)
    assert type(house.entry.runtime_data.roomba) is RoombaClient
    assert house.robot.connected and house.robot.connects == 1


@pytest.mark.asyncio
async def test_it_sleeps_and_is_looked_at_every_five_minutes(house):
    await house.setup()
    await house.wait(ds.AFTER_COMMAND_SEC - 20)
    assert house.robot.connected
    await house.wait(40)
    assert house.sleep.asleep and not house.robot.connected

    connects, awake = house.robot.connects, 0
    for _ in range(360):
        await house.wait(10)
        awake += house.robot.connected
    assert 10 <= house.robot.connects - connects <= 12
    assert awake <= 24  # of 360: asleep more than nine tenths of an hour
    assert is_locally_available(BLID)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [
    _mission("run", "clean"), _mission("charge", "clean"), _mission("stop", "none"),
    _mission("evac", "none"), _mission("charge", "none", 39), _mission("charge", "none", 68),
])
async def test_it_stays_connected_while_something_goes_on(house, state):
    await house.setup(**state)
    await house.wait(1800)
    assert house.robot.connected and house.robot.connects == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("not_ready", [15, 16])
async def test_a_full_bin_does_not_keep_it_awake(house, not_ready):
    await house.setup(**_mission(not_ready=not_ready))
    await house.until_asleep()


@pytest.mark.asyncio
async def test_a_mission_found_by_a_look_is_followed_to_ten_minutes_after_its_end(house):
    await house.setup()
    await house.until_asleep()
    house.robot.state |= _mission("run", "clean")
    await house.wait(ds.ASLEEP_SEC)
    assert house.robot.connected
    await house.wait(1800)
    assert house.robot.connected
    house.robot.state |= _mission()
    house.robot.report(_mission())
    await house.wait(ds.AFTER_MISSION_SEC - 60)
    assert house.robot.connected
    await house.wait(120)
    assert house.sleep.asleep


@pytest.mark.asyncio
async def test_a_command_and_a_setting_wake_it(house):
    await house.setup()
    roomba = house.entry.runtime_data.roomba
    await house.until_asleep()
    await roomba.send_command("find")
    assert [c["command"] for c in house.robot.commands] == ["find"]
    assert house.robot.connected
    await house.until_asleep()
    await roomba.set_preference("binPause", True)
    assert house.robot.connected


@pytest.mark.asyncio
async def test_the_state_is_new_before_it_is_decided_by(house):
    await house.setup()
    await house.until_asleep()
    house.robot.state |= _mission("run", "clean")
    await async_know_state(house.entry)
    state = house.entry.runtime_data.roomba_reported_state()
    assert state["cleanMissionStatus"]["phase"] == "run"


@pytest.mark.asyncio
@pytest.mark.parametrize(("phase", "action", "first"), [
    ("stop", "start", "resume"), ("run", "return_to_base", "pause"),
])
async def test_an_action_goes_by_what_the_robot_does_now(house, phase, action, first):
    """Somebody started it by its button, and paused it, while it was not connected."""
    await house.setup(platforms=("vacuum",))
    await house.until_asleep()
    house.robot.state |= _mission(phase, "clean")
    [vacuum] = house.hass.data["entity_components"]["vacuum"].entities
    call = asyncio.create_task(getattr(vacuum, f"async_{action}")())
    while not house.robot.commands:
        await asyncio.sleep(0)
    house.robot.report(_mission("stop", "clean"))
    await asyncio.wait_for(call, 5)
    assert house.robot.commands[0]["command"] == first


@pytest.mark.asyncio
async def test_a_watched_start_goes_by_what_the_robot_does_now(house):
    await house.setup()
    await house.until_asleep()
    house.robot.state |= _mission("run", "clean")
    seen: list[str] = []

    async def send() -> None:
        seen.append(MissionStatus.of(house.entry.runtime_data.roomba_reported_state()).phase)

    await async_send_watched(house.hass, house.entry, "test", send)
    assert seen == ["run"]


@pytest.mark.asyncio
async def test_switching_the_option_sets_the_robot_up_again(house, monkeypatch):
    await house.setup(on=False)
    reloaded: list[str] = []

    async def reload(entry_id: str) -> None:
        reloaded.append(entry_id)

    monkeypatch.setattr(house.hass.config_entries, "async_reload", reload)
    house.hass.config_entries.async_update_entry(
        house.entry, options={**house.entry.options, CONF_SLEEP_IN_DOCK: True})
    await house.settle()
    assert reloaded == [house.entry.entry_id]


@pytest.mark.asyncio
async def test_a_robot_that_tells_nothing_gets_its_command_all_the_same(house, monkeypatch):
    await house.setup()
    await house.until_asleep()
    monkeypatch.setattr(ds, "STATE_TIMEOUT_SEC", 0.01)
    house.robot.silent = True
    await house.entry.runtime_data.roomba.send_command("find")
    assert len(house.robot.commands) == 1


@pytest.mark.asyncio
async def test_a_look_waits_for_the_state_but_not_for_ever(house):
    await house.setup()
    await house.until_asleep()
    house.robot.silent = True
    await house.wait(ds.ASLEEP_SEC)
    assert house.robot.connected
    await house.wait(ds.LOOK_MAX_SEC - 40)
    house.robot.report({"signal": {"rssi": -50}})
    assert house.robot.connected
    await house.wait(40)
    assert house.sleep.asleep


@pytest.mark.asyncio
async def test_a_waiting_start_and_a_recording_keep_it_awake(house, hass, monkeypatch):
    await house.setup()
    await house.until_asleep()
    waiting: dict[str, Any] = {"waiting_for": "battery"}
    monkeypatch.setattr(ds, "waiting_start", lambda _entry: waiting)
    await house.wait(20)
    assert house.robot.connected
    await house.wait(900)
    assert house.robot.connected
    monkeypatch.setattr(ds, "waiting_start", lambda _entry: None)
    await house.wait(20)
    assert house.sleep.asleep

    recording = MissionRecording((BLID,))
    recording.begin({}, {}, [])
    recordings(hass)[house.entry.entry_id] = recording
    await house.wait(20)
    assert house.robot.connected


@pytest.mark.asyncio
async def test_it_is_connected_before_its_own_schedule_begins(house):
    await house.setup()
    await house.until_asleep()
    begins = dt_util.now() + 4 * ds.AFTER_SCHEDULE
    day = (begins.weekday() + 1) % 7
    house.robot.state["cleanSchedule2"] = [{
        "enabled": True, "type": 0, "start": {"day": [day], "hour": begins.hour, "min": begins.minute},
        "cmd": {"command": "start"},
    }]
    begins = begins.replace(second=0, microsecond=0)
    while dt_util.now() < begins - ds.BEFORE_SCHEDULE + 2 * ds.TICK:
        await house.wait(10)
    while dt_util.now() < begins + ds.AFTER_SCHEDULE - ds.TICK:
        assert house.robot.connected, dt_util.now()
        await house.wait(10)
    await house.wait(60)
    assert house.sleep.asleep


@pytest.mark.asyncio
async def test_a_robot_that_is_gone_becomes_unavailable_and_comes_back(house, hass, monkeypatch):
    from datetime import timedelta

    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await house.setup()
    await house.until_asleep()
    house.robot.error = RoombaConnectionError("no route")
    with pytest.raises(RoombaConnectionError):
        await house.entry.runtime_data.roomba.send_command("start")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=3650))
    await hass.async_block_till_done()
    assert not is_locally_available(BLID)

    before = house.robot.connects
    await house.wait(300)
    assert 4 <= house.robot.connects - before <= 6  # asked again every minute
    house.robot.error = None
    await house.wait(70)
    assert is_locally_available(BLID)


@pytest.mark.asyncio
async def test_a_refused_password_is_told(house, caplog):
    await house.setup()
    await house.until_asleep()
    house.robot.error = RoombaAuthError("refused")
    await house.wait(ds.ASLEEP_SEC)
    assert "rejected its password" in caplog.text


@pytest.mark.asyncio
async def test_a_connection_that_hangs_ends_as_a_failed_one(house, monkeypatch):
    await house.setup()
    await house.until_asleep()
    monkeypatch.setattr(ds, "CONNECT_TIMEOUT_SEC", 0.01)

    async def hang(_client: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(RoombaClient, "connect", hang)
    with pytest.raises(RoombaConnectionError, match="did not answer"):
        await house.sleep.async_wake()
    await house.sleep.async_know_state()  # says nothing, the command will
    assert house.sleep.asleep


@pytest.mark.asyncio
async def test_a_command_that_comes_as_it_goes_to_sleep_wins(house):
    await house.setup()
    sleep = house.sleep
    await house.wait(ds.AFTER_COMMAND_SEC - 10)
    house.replay.clock.move_to(house.replay.clock.elapsed + 60)
    assert sleep._may_sleep()
    await asyncio.gather(house.entry.runtime_data.roomba.send_command("find"), sleep._async_sleep())
    assert house.robot.connected and len(house.robot.commands) == 1


@pytest.mark.asyncio
async def test_after_the_unload_nobody_connects(house):
    await house.setup()
    await house.until_asleep()
    sleep, connects = house.sleep, house.robot.connects
    await house.replay.unload()
    house.replay.clock.move_to(house.replay.clock.elapsed + 3600)
    sleep._on_tick(dt_util.utcnow())
    await sleep._async_look()
    await sleep.async_wake()
    await house.settle()
    assert house.robot.connects == connects


@pytest.mark.asyncio
async def test_the_diagnostics_tell_sleep_from_an_outage(house, hass):
    await house.setup()
    await house.until_asleep()
    connection = (await async_get_config_entry_diagnostics(hass, house.entry))["connection"]
    assert (connection["connected"], connection["asleep_in_dock"]) == (False, True)


@pytest.mark.asyncio
async def test_a_follower_that_left_is_not_told():
    client = ds.WakingClient("192.0.2.10", BLID, "password")
    told: list[str] = []
    leave = client.register_on_connection_state_callback(lambda state, _err: told.append(state))
    client.tell_unreachable("gone")
    leave()
    leave()
    client.tell_unreachable("gone")
    assert told == ["disconnected"]
