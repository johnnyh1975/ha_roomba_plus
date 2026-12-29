"""local_password.py: a robot that rejects its stored password (L11, 4.9.2).

Against the real login (tests/fake_irobot_cloud.py) and a client that is
RoombaClient with only its connect replaced: no recording shows a
refusal on the wire, roombapy's RoombaAuthError is what it makes of one.
"""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from roombapy import RoombaAuthError, RoombaClient, RoombaConnectionError

import custom_components.roomba_plus as integration
from custom_components.roomba_plus import _SetupContext, cloud_account, local_password
from tests.fake_irobot_cloud import I3PLUS_BLID, FakeIRobotCloud

OLD, NEW = "stored-password", "fake-robot-password"


class _Robot:
    """Accepts one password; keeps every one it was offered."""

    def __init__(self, accepts: str | None, *, away_with: str | None = None) -> None:
        self.accepts = accepts
        self.away_with = away_with
        self.offered: list[str] = []

    def client(self, host: str, blid: str, password: str) -> RoombaClient:
        client = RoombaClient(host, blid, password)

        async def _connect() -> None:
            self.offered.append(password)
            if password == self.away_with:
                raise RoombaConnectionError("no route")
            if password != self.accepts:
                client.auth_error = RoombaAuthError("rejected the credentials")
                raise client.auth_error
            client._connected = True

        client.connect = _connect  # type: ignore[method-assign]
        client._handle_message(
            f"$aws/things/{blid}/shadow/update", b'{"state": {"reported": {"name": "Robbie"}}}')
        return client


@pytest.fixture
def account(aioclient_mock: Any) -> FakeIRobotCloud:
    cloud = FakeIRobotCloud()
    cloud.add_classic_robot(I3PLUS_BLID)
    cloud.robots[I3PLUS_BLID]["password"] = NEW
    cloud.install(aioclient_mock)
    return cloud


def _entry(hass: Any, *, username: str | None = "user@example.com", password: str = "") -> MockConfigEntry:
    data = {"blid": I3PLUS_BLID, "host": "192.0.2.11", "password": OLD}
    if username:
        data |= {"irobot_username": username, "irobot_password": password}
    entry = MockConfigEntry(domain="roomba_plus", version=25, data=data, options={"continuous": True})
    entry.add_to_hass(hass)
    return entry


async def _connect(hass: Any, entry: MockConfigEntry, robot: _Robot) -> _SetupContext:
    ctx = _SetupContext(hass=hass, config_entry=entry)
    with (
        patch.object(integration, "RoombaClient", robot.client),
        patch.object(integration.asyncio, "sleep", new=_no_sleep),
    ):
        assert await integration._phase_connect(ctx)
    return ctx


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_the_accounts_password_replaces_a_rejected_one(hass, account):
    entry = _entry(hass, password=account.password)
    robot = _Robot(NEW)
    ctx = await _connect(hass, entry, robot)
    assert robot.offered == [OLD, NEW]
    assert ctx.roomba.connected
    assert entry.data["password"] == NEW


@pytest.mark.asyncio
async def test_a_robot_out_of_reach_costs_no_login(hass, account):
    entry = _entry(hass, password=account.password)
    with pytest.raises(ConfigEntryNotReady) as error:
        await _connect(hass, entry, _Robot(NEW, away_with=OLD))
    assert error.value.translation_key == "cannot_connect_local"
    assert account.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_with_no_other_password_the_entry_says_what_is_wrong(hass, account, linked):
    """No account, or one that names the password the robot rejected."""
    account.robots[I3PLUS_BLID]["password"] = OLD
    entry = _entry(hass, username="user@example.com" if linked else None, password=account.password)
    robot = _Robot(NEW)
    for _retry in range(3):
        with pytest.raises(ConfigEntryNotReady) as error:
            await _connect(hass, entry, robot)
        assert error.value.translation_key == "local_password_rejected"
    assert robot.offered == [OLD] * 3
    # Home Assistant retries every minute or so: one login, not three.
    assert account.calls(r"^/v2/login$") == (1 if linked else 0)


@pytest.mark.asyncio
async def test_a_password_rejected_as_well_is_not_kept(hass, account):
    entry = _entry(hass, password=account.password)
    with pytest.raises(ConfigEntryNotReady) as error:
        await _connect(hass, entry, _Robot("a third one"))
    assert error.value.translation_key == "local_password_rejected"
    assert entry.data["password"] == OLD


@pytest.mark.asyncio
async def test_a_new_password_is_kept_when_the_robot_then_goes_away(hass, account):
    entry = _entry(hass, password=account.password)
    with pytest.raises(ConfigEntryNotReady) as error:
        await _connect(hass, entry, _Robot(NEW, away_with=NEW))
    assert error.value.translation_key == "cannot_connect_local"
    assert entry.data["password"] == NEW


@pytest.mark.asyncio
async def test_rejected_credentials_ask_for_new_ones_and_are_not_tried_again(hass, account):
    entry = _entry(hass, password="wrong")
    with patch.object(MockConfigEntry, "async_start_reauth") as reauth:
        for _retry in range(3):
            with pytest.raises(ConfigEntryNotReady):
                await _connect(hass, entry, _Robot(NEW))
    assert account.rejected_logins == 1
    reauth.assert_called_once()


@pytest.mark.asyncio
async def test_a_locked_account_asks_nobody_for_a_password(hass, account, caplog):
    """It clears by itself (review of 4.9.2); a wrong one waits a day."""
    account.locked = True
    entry = _entry(hass, password=account.password)
    robot = _Robot(NEW)
    with patch.object(MockConfigEntry, "async_start_reauth") as reauth:
        for _retry in range(3):
            with pytest.raises(ConfigEntryNotReady):
                await _connect(hass, entry, robot)
        assert account.locked_logins == 1
        assert "locked the account" in caplog.text
        account.locked = False
        later = time.monotonic() + local_password.LOGIN_INTERVAL_SEC + 1
        with patch.object(local_password.time, "monotonic", return_value=later):
            await _connect(hass, entry, robot)
    reauth.assert_not_called()
    assert entry.data["password"] == NEW


@pytest.mark.asyncio
async def test_a_login_from_before_the_last_reset_is_not_the_last_word(hass, account):
    """Another entry's login names the password before this one: it was
    offered forever, and no new login made (review of 4.9.2)."""
    account.robots[I3PLUS_BLID]["password"] = "older still"
    await cloud_account.async_acquire(hass, "other", "user@example.com", account.password)
    account.robots[I3PLUS_BLID]["password"] = NEW
    entry = _entry(hass, password=account.password)
    robot = _Robot(NEW)
    await _connect(hass, entry, robot)
    assert robot.offered == [OLD, "older still", NEW]
    assert entry.data["password"] == NEW


@pytest.mark.asyncio
async def test_an_unreachable_account_leaves_the_old_password(hass, account, caplog):
    account.unreachable = True
    entry = _entry(hass, password=account.password)
    with pytest.raises(ConfigEntryNotReady):
        await _connect(hass, entry, _Robot(NEW))
    assert entry.data["password"] == OLD
    assert "could not be asked" in caplog.text
    assert OLD not in caplog.text and NEW not in caplog.text


class TestWhileRunning:
    """roombapy stops for good after a refusal; the entry starts over."""

    @staticmethod
    def _watched(hass: Any) -> tuple[RoombaClient, MockConfigEntry, MagicMock]:
        entry = _entry(hass)
        client = RoombaClient("192.0.2.11", I3PLUS_BLID, OLD)
        reload = MagicMock()
        hass.config_entries.async_schedule_reload = reload
        local_password.async_watch(hass, entry, client)
        return client, entry, reload

    @staticmethod
    async def _later(hass: Any) -> None:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()

    @pytest.mark.asyncio
    async def test_a_refusal_sets_the_entry_up_again_once(self, hass):
        client, entry, reload = self._watched(hass)
        client.auth_error = RoombaAuthError("rejected")
        await client._notify_auth_failure(client.auth_error, was_connected=False)
        await client._notify_auth_failure(client.auth_error, was_connected=False)
        reload.assert_not_called()
        await self._later(hass)
        reload.assert_called_once_with(entry.entry_id)

    @pytest.mark.asyncio
    async def test_setup_watches_its_client(
        self, hass, monkeypatch, enable_custom_integrations, freezer,
    ):
        from tests.fake_irobot_cloud import idle_on_the_i3plus_map
        from tests.replay import Replay

        replay = Replay(hass, monkeypatch)
        entry = await replay.setup(idle_on_the_i3plus_map())
        try:
            reload = MagicMock()
            monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
            replay.client.auth_error = RoombaAuthError("rejected")
            await replay.client._notify_auth_failure(replay.client.auth_error, was_connected=False)
            await replay.run_timers_until(61, freezer)
            reload.assert_called_once_with(entry.entry_id)
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_lost_connection_does_not(self, hass):
        """roombapy reconnects on its own."""
        client, _entry_, reload = self._watched(hass)
        await client._notify_state(connected=False, error="lost")
        await self._later(hass)
        reload.assert_not_called()

    @pytest.mark.asyncio
    async def test_nor_does_an_entry_unloaded_meanwhile(self, hass):
        client, entry, reload = self._watched(hass)
        client.auth_error = RoombaAuthError("rejected")
        await client._notify_auth_failure(client.auth_error, was_connected=False)
        await entry._async_process_on_unload(hass)
        await self._later(hass)
        reload.assert_not_called()
