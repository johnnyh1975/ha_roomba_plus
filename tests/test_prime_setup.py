"""Tests for the V4/Prime setup/unload path in __init__.py:
_connection_type(), _async_setup_entry_prime(), and the CLOUD_ONLY
branch in async_unload_entry().

NEW (V4/Prime implementation). No existing test file covers
async_setup_entry()/async_unload_entry() or the phase functions
directly anywhere in this suite (confirmed before writing this file) --
those are tested indirectly, through the platform tests that construct
RoombaData by hand. This file establishes its own pattern for the new
CLOUD_ONLY path specifically, since it's a genuinely separate code path
from the existing 4-phase pipeline.
"""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typing import Any

from custom_components.roomba_plus import (
    _async_setup_entry_prime,
    _connection_type,
    async_unload_entry,
)
from custom_components.roomba_plus.const import (
    CONF_BLID,
    CONF_CONNECTION_TYPE,
    CONF_IROBOT_PASSWORD,
    CONF_IROBOT_USERNAME,
)
from custom_components.roomba_plus.models import ConnectionType, RoombaData
from tests.conftest import entry_mock, hass_mock
from roombapy_prime import (
    AuthConnectionError,
    AuthCredentialsError,
    AuthRateLimitedError,
)
from tests.mission_records import record_of


def _make_hass_and_entry() -> tuple[MagicMock, MagicMock]:
    hass = hass_mock()
    hass.config.country = "US"
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    config_entry = entry_mock()
    # Demand cleaning off, as on a new entry: the mock answers every
    # `.get()` with a truthy MagicMock, which since 4.5.0 builds the Prime
    # demand cleaning manager (its store needs a real hass).
    _any_option = MagicMock()
    config_entry.options = MagicMock()
    config_entry.options.get.side_effect = (
        lambda key, default=None: False
        if key in ("demand_cleaning_enabled", "presence_scheduling_enabled") else _any_option
    )
    config_entry.data = {
        CONF_CONNECTION_TYPE: ConnectionType.CLOUD_ONLY.value,
        CONF_BLID: "BLID123",
        CONF_IROBOT_USERNAME: "user@example.com",
        CONF_IROBOT_PASSWORD: "hunter2",
    }
    # Mirrors _make_coordinator()'s pattern in test_prime_coordinator.py --
    # avoids leaking an "coroutine was never awaited" warning for the
    # background task PrimeCoordinator.async_start() schedules.
    config_entry.async_create_background_task.side_effect = (
        lambda hass, coro, name, **kw: coro.close()
    )
    return hass, config_entry


@pytest.fixture(autouse=True)
def _no_presence_file():
    """The presence manager reads its pause state at every Prime setup
    (4.8.2); these mocked entries have no storage to read it from."""
    from custom_components.roomba_plus.presence_manager import PresenceManager

    with patch.object(PresenceManager, "async_load", new=AsyncMock()) as load:
        _CURRENT["presence_load"] = load
        yield


@pytest.fixture(autouse=True)
def _account():
    """The account login every Prime entry takes its first login from
    (cloud_account.async_acquire, 4.3). Replaced with one whose
    login_result is a marker, so a test can see it handed on."""
    account = MagicMock()
    account.login_result = MagicMock(name="shared_login_result")
    # The REST client (4.8-12): the test's robot stands in for it, as the
    # adapter keeps the robot's method names and the robot mocks take
    # the BLID the client is passed.
    account.prime_rest.side_effect = lambda: account.prime_robot.return_value
    _CURRENT["account"] = account
    with patch(
        "custom_components.roomba_plus.async_acquire",
        new=AsyncMock(return_value=account),
    ) as acquire:
        acquire.account = account
        yield acquire


#: The account the autouse fixture hands out. The robot is built by
#: its prime_robot() since 4.3.0b6, so that is what the tests replace.
_CURRENT: dict[str, Any] = {}


class TestConnectionType:
    def test_defaults_to_local_push_when_absent(self) -> None:
        config_entry = entry_mock()
        config_entry.data = {}
        assert _connection_type(config_entry) is ConnectionType.LOCAL_PUSH

    def test_reads_cloud_only_from_data(self) -> None:
        config_entry = entry_mock()
        config_entry.data = {CONF_CONNECTION_TYPE: "cloud_only"}
        assert _connection_type(config_entry) is ConnectionType.CLOUD_ONLY

    def test_reads_local_push_explicitly(self) -> None:
        config_entry = entry_mock()
        config_entry.data = {CONF_CONNECTION_TYPE: "local_push"}
        assert _connection_type(config_entry) is ConnectionType.LOCAL_PUSH


class TestAsyncSetupEntryPrime:
    """v4.0.0a0 MVP scope: login, MQTT connect, PrimeCoordinator running.
    Deliberately forwards NO platforms yet -- see the function's own
    docstring for why (vacuum.py would crash on a roomba=None entry)."""

    @pytest.mark.asyncio
    async def test_success_path_sets_runtime_data(self) -> None:
        from roombapy_prime.models import RobotSerialInfo

        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock()
        fake_prime_robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_household_id = AsyncMock(return_value="hh1")
        fake_serial_info = RobotSerialInfo(serial_number="SN1", sku="G185020")
        fake_prime_robot.get_serial_number_data = AsyncMock(return_value=fake_serial_info)

        async def _empty_named_shadows_updates():
            return
            yield  # pragma: no cover -- makes this an async generator

        fake_prime_robot.watch_named_shadows_updates = _empty_named_shadows_updates
        # A real dict, so "already registered?" has a real answer; a
        # MagicMock's .get() returns something truthy.
        hass.data = {}

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=fake_prime_robot),
        ) as mock_create:
            result = await _async_setup_entry_prime(hass, config_entry)

        assert result is True
        # Built by the account, so it renews through the account's login
        # (4.3.0b6) -- no credentials of its own.
        mock_create.assert_awaited_once_with("BLID123", auto_refresh=True, allow_classic=False)

        runtime_data: RoombaData = config_entry.runtime_data
        assert runtime_data.blid == "BLID123"
        assert runtime_data.roomba is None
        assert runtime_data.connection_type is ConnectionType.CLOUD_ONLY
        assert runtime_data.prime_robot is fake_prime_robot
        # 4.8-12: the REST calls go to the account's REST client, bound
        # to this robot, not through the robot's deprecated passthroughs.
        from custom_components.roomba_plus.prime_rest import PrimeRest

        assert isinstance(runtime_data.prime_rest, PrimeRest)
        assert runtime_data.prime_rest.blid == "BLID123"
        assert runtime_data.prime_coordinator is not None
        assert runtime_data.prime_status_coordinator is not None
        assert runtime_data.prime_household_id == "hh1"
        assert runtime_data.prime_serial_info is fake_serial_info
        fake_prime_robot.connect.assert_awaited_once()
        # THE REST API, which only the Classic setup registered: a
        # Prime-only household had no /api/roomba_plus/* routes (I1).
        registered = {
            type(c.args[0]).__name__
            for c in hass.http.register_view.call_args_list
        }
        assert "MissionHistoryView" in registered
        assert "DailyDigestView" in registered

    @staticmethod
    def _cloud_robot() -> MagicMock:
        robot = MagicMock()
        robot.connect = AsyncMock()
        robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        robot.get_household_id = AsyncMock(return_value="hh1")
        robot.get_serial_number_data = AsyncMock(return_value=None)

        async def _no_updates():
            return
            yield  # pragma: no cover -- makes this an async generator

        robot.watch_named_shadows_updates = _no_updates
        return robot

    @pytest.mark.asyncio
    async def test_a_classic_robot_set_up_over_the_cloud_keeps_running(self) -> None:
        """An Essential set up as Prime up to 4.6.5 worked for a user;
        4.6.6 and 4.6.7 refused the entry and it went unavailable. It runs
        as before now, with a repair issue that says how to move it."""
        import custom_components.roomba_plus.repairs as repairs

        hass, config_entry = _make_hass_and_entry()
        hass.data = {}
        _CURRENT["account"].generation.return_value = "classic"
        robot = self._cloud_robot()

        with patch.object(
            _CURRENT["account"], "prime_robot", new=AsyncMock(return_value=robot)
        ) as build, patch.object(
            repairs, "async_note_classic_on_cloud"
        ) as noted, patch.object(repairs, "async_clear_classic_on_cloud"):
            assert await _async_setup_entry_prime(hass, config_entry) is True

        assert build.await_args.kwargs["allow_classic"] is True
        noted.assert_called_once_with(hass, config_entry)
        status = config_entry.runtime_data.prime_status_coordinator
        assert status.classic_on_cloud is True

    @pytest.mark.asyncio
    async def test_a_prime_robot_clears_the_classic_issue(self) -> None:
        import custom_components.roomba_plus.repairs as repairs

        hass, config_entry = _make_hass_and_entry()
        hass.data = {}
        _CURRENT["account"].generation.return_value = "prime"

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=self._cloud_robot()),
        ) as build, patch.object(
            repairs, "async_note_classic_on_cloud"
        ) as noted, patch.object(repairs, "async_clear_classic_on_cloud") as cleared:
            assert await _async_setup_entry_prime(hass, config_entry) is True

        assert build.await_args.kwargs["allow_classic"] is False
        noted.assert_not_called()
        cleared.assert_called_once_with(hass, config_entry.entry_id)

    @pytest.mark.asyncio
    async def test_firmware_baseline_at_setup_and_changes_after(self) -> None:
        """`firmware_updated` on Prime (4.6.0): the version read at setup
        is the baseline, a different one pushed later is the update."""
        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock()
        fake_prime_robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {"softwareVer": "v1"}}})
        )
        fake_prime_robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_household_id = AsyncMock(return_value="hh1")
        fake_prime_robot.get_serial_number_data = AsyncMock(return_value=None)

        async def _empty_named_shadows_updates():
            return
            yield  # pragma: no cover -- makes this an async generator

        fake_prime_robot.watch_named_shadows_updates = _empty_named_shadows_updates
        hass.data = {}

        import custom_components.roomba_plus as pkg

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=fake_prime_robot),
        ), patch.object(pkg, "note_last_error") as noted:
            assert await _async_setup_entry_prime(hass, config_entry) is True
        # The last error from the stored missions, at setup (4.6.0).
        noted.assert_called_once_with(config_entry.runtime_data)

        data = config_entry.runtime_data
        assert data.last_firmware_version == "v1"
        assert data.firmware_updated_at is None
        coordinator = data.prime_status_coordinator
        coordinator.async_set_updated_data(
            {**coordinator.data, "rw-software": {"softwareVer": "v2"}}
        )
        assert data.last_firmware_version == "v2"
        assert data.firmware_updated_at is not None

    @pytest.mark.asyncio
    async def test_serial_info_failure_does_not_block_setup(self) -> None:
        """Same reasoning as test_household_id_failure_does_not_block_setup
        above -- a device page missing model/serial is a far better
        failure mode than blocking the entire V4/Prime setup over it."""
        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock()
        fake_prime_robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_household_id = AsyncMock(return_value="hh1")
        fake_prime_robot.get_serial_number_data = AsyncMock(side_effect=RuntimeError("simulated failure"))

        async def _empty_named_shadows_updates():
            return
            yield  # pragma: no cover -- makes this an async generator

        fake_prime_robot.watch_named_shadows_updates = _empty_named_shadows_updates

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=fake_prime_robot),
        ):
            result = await _async_setup_entry_prime(hass, config_entry)

        assert result is True
        runtime_data: RoombaData = config_entry.runtime_data
        assert runtime_data.prime_serial_info is None
        assert runtime_data.prime_robot is fake_prime_robot  # rest of setup unaffected

    @pytest.mark.asyncio
    async def test_household_id_failure_does_not_block_setup(self) -> None:
        """CONFIRMED DELIBERATE (this session): get_household_id()'s own
        response-shape handling isn't confirmed against every real
        account shape yet -- a failure here must degrade to "no
        schedule data", not fail the entire V4/Prime setup (battery/
        vacuum/etc., all already working, over one optional feature)."""
        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock()
        fake_prime_robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_household_id = AsyncMock(side_effect=RuntimeError("simulated failure"))

        async def _empty_named_shadows_updates():
            return
            yield  # pragma: no cover -- makes this an async generator

        fake_prime_robot.watch_named_shadows_updates = _empty_named_shadows_updates

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=fake_prime_robot),
        ):
            result = await _async_setup_entry_prime(hass, config_entry)

        assert result is True
        runtime_data: RoombaData = config_entry.runtime_data
        assert runtime_data.prime_household_id is None
        assert runtime_data.prime_robot is fake_prime_robot  # rest of setup unaffected

    @pytest.mark.asyncio
    async def test_credentials_error_raises_config_entry_auth_failed(self) -> None:
        from homeassistant.exceptions import ConfigEntryAuthFailed

        hass, config_entry = _make_hass_and_entry()

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(side_effect=AuthCredentialsError("wrong password")),
        ):
            with pytest.raises(ConfigEntryAuthFailed, match="BLID123"):
                await _async_setup_entry_prime(hass, config_entry)

    @pytest.mark.asyncio
    async def test_rate_limited_error_raises_config_entry_not_ready(self) -> None:
        from homeassistant.exceptions import ConfigEntryNotReady

        hass, config_entry = _make_hass_and_entry()

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(side_effect=AuthRateLimitedError("close the app")),
        ):
            with pytest.raises(ConfigEntryNotReady):
                await _async_setup_entry_prime(hass, config_entry)

    @pytest.mark.asyncio
    async def test_connection_error_raises_config_entry_not_ready(self) -> None:
        from homeassistant.exceptions import ConfigEntryNotReady

        hass, config_entry = _make_hass_and_entry()

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(side_effect=AuthConnectionError("dns failure")),
        ):
            with pytest.raises(ConfigEntryNotReady):
                await _async_setup_entry_prime(hass, config_entry)

    @pytest.mark.asyncio
    async def test_mqtt_connect_failure_raises_config_entry_not_ready(self) -> None:
        """Login succeeds, but PrimeCoordinator.async_start()'s own MQTT
        connect() fails -- must still map to ConfigEntryNotReady, via
        PrimeCoordinator's own translation, not this function's."""
        from homeassistant.exceptions import ConfigEntryNotReady
        from roombapy_prime import ShadowConnectionError

        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock(side_effect=ShadowConnectionError("mqtt unreachable"))

        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=fake_prime_robot),
        ):
            with pytest.raises(ConfigEntryNotReady):
                await _async_setup_entry_prime(hass, config_entry)


class TestPrimeTakesTheAccountLogin:
    """4.3: the first login of a Prime entry is the account's, shared
    with every other entry on it -- no login of its own."""

    @pytest.mark.asyncio
    async def test_the_account_login_is_handed_to_the_robot(self, _account) -> None:
        hass, config_entry = _make_hass_and_entry()
        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(side_effect=AuthConnectionError("stop here")),
        ) as create:
            with pytest.raises(Exception):
                await _async_setup_entry_prime(hass, config_entry)

        _account.assert_awaited_once_with(
            hass, config_entry.entry_id, "user@example.com", "hunter2",
            mqtt_blid="BLID123",
        )
        create.assert_awaited_once_with("BLID123", auto_refresh=True, allow_classic=False)

    @pytest.mark.asyncio
    async def test_the_share_is_released_on_unload(self, _account) -> None:
        """Registered before the login, so a setup that fails after it
        releases too: Home Assistant runs on_unload callbacks for a
        failed setup."""
        from custom_components.roomba_plus import cloud_account

        hass, config_entry = _make_hass_and_entry()
        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(side_effect=AuthConnectionError("stop here")),
        ):
            with pytest.raises(Exception):
                await _async_setup_entry_prime(hass, config_entry)

        registered = [c.args[0] for c in config_entry.async_on_unload.call_args_list]
        releases = [f for f in registered if getattr(f, "func", None) is cloud_account.async_release]
        assert len(releases) == 1
        assert releases[0].args == (hass, config_entry.entry_id)

    @pytest.mark.parametrize("error,exc_name,key", [
        (AuthCredentialsError("wrong"), "ConfigEntryAuthFailed", "cloud_credentials_rejected"),
        (AuthRateLimitedError("close the app"), "ConfigEntryNotReady", "cloud_too_many_sessions"),
        (AuthConnectionError("dns"), "ConfigEntryNotReady", "cloud_connection_failed"),
    ])
    @pytest.mark.asyncio
    async def test_a_failed_account_login_is_translated_by_reason(
        self, _account, error, exc_name, key
    ) -> None:
        """What the integration card shows comes from the error's reason,
        in the user's language -- no English library text in a German
        sentence any more."""
        from homeassistant import exceptions

        hass, config_entry = _make_hass_and_entry()
        _account.side_effect = error
        with pytest.raises(getattr(exceptions, exc_name)) as excinfo:
            await _async_setup_entry_prime(hass, config_entry)
        assert excinfo.value.translation_key == key
        assert excinfo.value.translation_placeholders == {}

    @pytest.mark.asyncio
    async def test_a_locked_account_asks_and_does_not_retry(self, _account) -> None:
        """A lockout stays ConfigEntryAuthFailed: zero automatic
        attempts against an account locked BECAUSE of attempts. The text
        is the lockout's own."""
        from homeassistant.exceptions import ConfigEntryAuthFailed
        from roombapy_prime import CloudErrorReason

        hass, config_entry = _make_hass_and_entry()
        _account.side_effect = AuthCredentialsError(
            "locked", reason=CloudErrorReason.ACCOUNT_LOCKED
        )
        with pytest.raises(ConfigEntryAuthFailed) as excinfo:
            await _async_setup_entry_prime(hass, config_entry)
        assert excinfo.value.translation_key == "cloud_account_locked"


class TestAsyncUnloadEntryCloudOnly:
    @pytest.mark.asyncio
    async def test_disconnects_prime_robot_and_forwards_no_platforms(self) -> None:
        hass = hass_mock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        config_entry = entry_mock()
        fake_prime_robot = MagicMock()
        fake_prime_robot.disconnect = AsyncMock()
        config_entry.runtime_data = RoombaData(
            blid="BLID123",
            roomba=None,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_robot=fake_prime_robot, prime_rest=fake_prime_robot,
        )

        result = await async_unload_entry(hass, config_entry)

        assert result is True
        fake_prime_robot.disconnect.assert_awaited_once()
        hass.config_entries.async_unload_platforms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_mission_timer_is_flushed(self) -> None:
        """The fix for the reload race (ARCHITECTURE "Known weaknesses")
        stood in the code with no test holding it: removing it left the
        suite green (independent review, mutation M3, 28.11.)."""
        hass = hass_mock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        config_entry = entry_mock()
        fake_prime_robot = MagicMock()
        fake_prime_robot.disconnect = AsyncMock()
        mts = MagicMock()
        mts.async_save = AsyncMock()
        config_entry.runtime_data = RoombaData(
            blid="BLID123",
            roomba=None,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_robot=fake_prime_robot, prime_rest=fake_prime_robot,
            mission_timer_store=mts,
        )

        await async_unload_entry(hass, config_entry)

        mts.async_save.assert_awaited_once_with(hass, config_entry.entry_id)

    @pytest.mark.asyncio
    async def test_handles_missing_prime_robot_gracefully(self) -> None:
        """Defensive: if setup failed before prime_robot was ever set
        (shouldn't happen given _async_setup_entry_prime()'s ordering,
        but this guards against a future refactor introducing that
        gap), unload must not crash."""
        hass = hass_mock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        config_entry = entry_mock()
        config_entry.runtime_data = RoombaData(
            blid="BLID123", roomba=None,
            connection_type=ConnectionType.CLOUD_ONLY, prime_robot=None, prime_rest=None,
        )

        result = await async_unload_entry(hass, config_entry)

        assert result is True

    @pytest.mark.asyncio
    async def test_does_not_disconnect_when_platform_unload_fails(self) -> None:
        """Mirrors the classic path's own convention (see the LOCAL_PUSH
        branch just below this one): only disconnect/cleanup if platform
        unloading actually succeeded."""
        hass = hass_mock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
        config_entry = entry_mock()
        fake_prime_robot = MagicMock()
        fake_prime_robot.disconnect = AsyncMock()
        config_entry.runtime_data = RoombaData(
            blid="BLID123", roomba=None,
            connection_type=ConnectionType.CLOUD_ONLY, prime_robot=fake_prime_robot, prime_rest=fake_prime_robot,
        )

        result = await async_unload_entry(hass, config_entry)

        assert result is False
        fake_prime_robot.disconnect.assert_not_called()



def _identifier_counts(base, *extra_dirs):
    """How often every identifier appears across the given source.

    ONE PASS, NOT ONE PER NAME. Both orphan guards below used to run a
    separate `re.findall` for each candidate over the whole 6 MB of
    source -- 574 constants and 400-odd private functions, each scanning
    everything. Together they took 178 of the suite's 245 seconds, 73%
    of the total, for two assertions.

    Counting every identifier once and looking names up in the result
    gives identical answers in 0.4 seconds. Verified against the
    per-name search rather than assumed: the counts match exactly.

    The bug was copied rather than invented -- the constants guard was
    written by following the function guard's shape without asking what
    it cost. Reviewing a pattern before reusing it is the cheaper habit.
    """
    import collections
    import re

    text = "".join(f.read_text() for f in base.glob("*.py"))
    for extra in extra_dirs:
        text += "".join(f.read_text() for f in extra.glob("*.py"))
    return collections.Counter(re.findall(r"\b\w+\b", text))


class TestNothingWasFetchingTheTimeEstimates:
    """`_async_fetch_prime_time_estimates` fills
    `runtime_data.prime_time_estimates`. The calendar reads it to give
    schedule occurrences a real duration instead of a flat hour, and
    `mission_progress` needs it for a denominator.

    **Nothing called it.** Both readers got `None` for the whole life of
    the feature.

    @utkjmitch traced `mission_progress` reading `unknown` on a robot
    with 50 imported missions and found the profile-store half of it
    (`hass_ref`, read twice and written never). This is the other half.

    Found by listing private functions whose name appears exactly once
    in the source — the same shape as `hass_ref` and as
    `_readable_part_name`, which was written and never called.
    """

    @pytest.mark.asyncio
    async def test_setup_calls_it(self):
        import custom_components.roomba_plus as pkg

        hass, config_entry = _make_hass_and_entry()
        hass.data = {}
        fetch = AsyncMock()
        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=TestAsyncSetupEntryPrime._cloud_robot()),
        ), patch.object(pkg, "_async_fetch_prime_time_estimates", fetch):
            assert await _async_setup_entry_prime(hass, config_entry) is True

        fetch.assert_awaited_once_with(config_entry)

    @pytest.mark.asyncio
    async def test_the_first_mission_sync_starts_with_runtime_data_in_place(self):
        """It ran before runtime_data existed and failed every time; the
        next try was six hours later (@utkjmitch)."""
        hass, config_entry = _make_hass_and_entry()
        hass.data = {}
        seen: dict[str, bool] = {}

        def _task(_hass, coro, name=None, **_kw):
            seen[name] = isinstance(config_entry.runtime_data, RoombaData)
            coro.close()

        config_entry.async_create_task = _task
        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=TestAsyncSetupEntryPrime._cloud_robot()),
        ):
            assert await _async_setup_entry_prime(hass, config_entry) is True

        assert seen["roomba_plus_prime_first_mission_sync"] is True

    @pytest.mark.asyncio
    async def test_the_room_names_are_restored_before_the_platforms(self):
        """After setup, every platform would start on numbers again (4.2.22)."""
        import custom_components.roomba_plus as pkg

        hass, config_entry = _make_hass_and_entry()
        hass.data = {}
        order: list[str] = []
        hass.config_entries.async_forward_entry_setups = AsyncMock(
            side_effect=lambda *_a: order.append("platforms"))
        restore = AsyncMock(side_effect=lambda *_a: order.append("room names"))
        with patch.object(
            _CURRENT["account"], "prime_robot",
            new=AsyncMock(return_value=TestAsyncSetupEntryPrime._cloud_robot()),
        ), patch.object(pkg, "async_restore_prime_room_names", restore):
            assert await _async_setup_entry_prime(hass, config_entry) is True

        assert order == ["room names", "platforms"]

    def test_no_private_helper_is_defined_and_never_named_again(self):
        """The check that found it, kept as a guard.

        A private function whose name appears once in the whole
        component is one nothing can reach — and three of those turned
        up in a single day, each costing a working feature."""
        import ast
        import pathlib

        # THE TESTS COUNT AS A CALLER.
        #
        # `_get_two_pass` is read by nothing in production -- `select.py`
        # reads the same preference itself -- but it has its own tests,
        # and deleting a tested helper to satisfy this check would trade
        # a harmless duplicate for a lost intent. What this guard is for
        # is a helper nothing anywhere reaches.
        base = pathlib.Path("custom_components/roomba_plus")
        counts = _identifier_counts(base, pathlib.Path("tests"))
        orphans = []
        for path in base.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                name = node.name
                if not name.startswith("_") or name.startswith("__"):
                    continue
                if counts[name] <= 1:
                    orphans.append(f"{path.name}:{name}")

        # THREE KNOWN, EACH A FEATURE NOTHING REACHES. Listed rather
        # than fixed in one pass: they are separate features and each
        # needs its own reasoning about where the call belongs.
        #
        #   image.py:_dock_position       the a26 "seen beats
        #       remembered" dock correction. @utkjmitch's map draws the
        #       dock where a treadmill now stands; he reported it as
        #       unreachable in the frozen-shadow state, and it is
        #       unreachable in every state.
        #   vacuum.py:_get_two_pass       reads twoPass from live state
        #   room_seg_store.py:_boundary_stability
        #
        # **Nothing may be added to this list.** It shrinks or the guard
        # has failed at its job.
        known = {
            "image.py:_dock_position",
            "vacuum.py:_get_two_pass",
            "room_seg_store.py:_boundary_stability",
        }
        new = sorted(set(orphans) - known)

        assert not new, (
            "defined and never named again anywhere -- nothing can reach "
            f"these: {new}"
        )
        assert set(orphans) <= known, "the known list is stale"

    def test_no_module_constant_is_defined_and_never_named_again(self):
        """The same shape one level over, and the guard above missed it.

        `CYCLE_LABELS` sat in const.py read by nothing, for as long as it
        had existed. The check above only walks private FUNCTIONS, so a
        public module CONSTANT went straight through it — the same
        failure the guard exists to prevent, in the one place the guard
        did not look.

        Constants are a weaker signal than functions: an unused label
        table costs a feature nobody built, not a feature that silently
        does nothing. The list below is therefore allowed to hold
        entries with a stated reason, unlike the function list.
        """
        import ast
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        counts = _identifier_counts(base, pathlib.Path("tests"))

        orphans = []
        for path in base.glob("*.py"):
            for node in ast.parse(path.read_text()).body:
                names: list[str] = []
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names = [node.target.id]
                for name in names:
                    if not name.isupper() or len(name) < 4:
                        continue
                    if counts[name] <= 1:
                        orphans.append(f"{path.name}:{name}")

        # KNOWN, EACH WITH ITS REASON.
        #
        #   (CONF_CERT / DEFAULT_CERT were listed here "for migration
        #   compatibility". Nothing read them, so an old entry's
        #   "certificate" key is only an unused key; removed in 4.5.0.)
        #   ROOMBA_CLEAN_WIDTH_MM           a physical constant, used by
        #       coverage maths that is currently disabled.
        #   MAP_UPDATING_NOT_READY_BIT      documents a notReady bit.
        #   BIN_LABELS / YES_NO_LABELS      display tables, same shape as
        #       CYCLE_LABELS: available for a caller, read by none yet.
        #   ZONE_TYPE_ICONS                 its one non-default entry was
        #       "furniture", which is not a zone_type any confirmed
        #       source produces -- unreachable AND wrong.
        #   ATTR_STATUS / ATTR_PAD_WETNESS  attribute names.
        #   SUPPORT_ROOMBA_CARPET_BOOST / SUPPORT_BRAAVA   legacy
        #       feature-flag combinations from before VacuumEntityFeature.
        #   _AUTO_CONFIRM_CONFIDENCE        threshold for a path not
        #       currently taken.
        #   CONFIG_SCHEMA                   read BY NAME by Home Assistant's
        #       loader, never by our code — required once an integration
        #       defines async_setup (quality scale: action-setup).
        #
        # CYCLE_LABELS IS DELIBERATELY NOT LISTED. It is the one this
        # guard was written for, and it stays visible until something
        # reads it.
        known = {
            "__init__.py:CONFIG_SCHEMA",
            "const.py:ROOMBA_CLEAN_WIDTH_MM",
            "const.py:MAP_UPDATING_NOT_READY_BIT",
            "const.py:BIN_LABELS",
            "const.py:YES_NO_LABELS",
            "const.py:ATTR_STATUS",
            "const.py:ATTR_PAD_WETNESS",
            "const.py:ZONE_TYPE_ICONS",
            "const.py:CYCLE_LABELS",
            "umf_aligner.py:_AUTO_CONFIRM_CONFIDENCE",
            "vacuum.py:SUPPORT_ROOMBA_CARPET_BOOST",
            "vacuum.py:SUPPORT_BRAAVA",
        }
        new = sorted(set(orphans) - known)

        assert not new, f"module constants nothing reaches: {new}"


class TestPartIdsFromAppThreeZero:
    """App 3.0.0 replaced numeric `part_id` values with speaking names.
    A server sending those would fall straight through the numeric
    lookup and the maintenance list would read "Replace main_brush" —
    the exact bug `_readable_part_name`'s docstring says it exists to
    avoid.
    """

    def test_both_vocabularies_resolve_to_the_same_translation(self):
        from custom_components.roomba_plus.sensor_prime import _KNOWN_PARTS

        pairs = [
            ("67", "side_brush"),
            ("71", "main_brush"),
            ("72", "filter"),
            ("147", "bag"),
            ("148", "pad"),
            ("213", "sensor"),
        ]
        for numeric, named in pairs:
            assert _KNOWN_PARTS[numeric] == _KNOWN_PARTS[named], named

    def test_the_two_washing_systems_are_not_pinned_to_202_or_212(self):
        """3.0.0 has two washing-system parts and this integration has
        two unnamed pad-wash counters. Suggestive, not evidence — which
        maps to which is unknown, and pairing them would print a coin
        flip as a fact."""
        from custom_components.roomba_plus.sensor_prime import _KNOWN_PARTS

        assert _KNOWN_PARTS["dock_washing_system"] != _KNOWN_PARTS["202"]
        assert _KNOWN_PARTS["dock_washing_system"] != _KNOWN_PARTS["212"]
        assert _KNOWN_PARTS["mop_washing_system"] != _KNOWN_PARTS["202"]
        assert _KNOWN_PARTS["mop_washing_system"] != _KNOWN_PARTS["212"]

    def test_the_untranslated_keys_still_read_as_words(self):
        """Three new keys have no locale entry on purpose: the fallback
        strips the prefix and title-cases, which already gives iRobot's
        own wording."""
        for key, expected in [
            ("prime_part_dock_washing_system", "Dock Washing System"),
            ("prime_part_mop_washing_system", "Mop Washing System"),
            ("prime_part_battery", "Battery"),
        ]:
            assert key.replace("prime_part_", "").replace("_", " ").title() == expected


class TestPhaseAndCycleLabelsCoverTheVendorsEnums:
    """`_phase_value()` falls back to the raw wire string, so a missing
    label showed "padWash" in the sensor instead of words — no crash, no
    failing test, and it looked deliberate.
    """

    def test_every_mission_phase_has_a_label(self):
        from custom_components.roomba_plus.const import PHASE_LABELS

        # MissionPhase, app 3.0.0. "unknown" serialises as "toPhase" and
        # is not a state a robot reports.
        vendor = {
            "charge", "chargingerror", "chgerr", "evac", "hmMidMsn",
            "hmPostMsn", "hmUsrChrg", "hmUsrDock", "mapupd", "padDry",
            "padWash", "refill", "run", "stop", "stuck",
        }

        assert not vendor - set(PHASE_LABELS)

    def test_every_mission_cycle_has_a_label(self):
        from custom_components.roomba_plus.const import CYCLE_LABELS

        vendor = {
            "clean", "dock", "dockupg", "evac", "manual", "monitor",
            "none", "quick", "spot", "tidy", "train",
        }

        assert not vendor - set(CYCLE_LABELS)

    def test_the_dock_phases_are_the_ones_that_mattered(self):
        """A combo robot spends real time washing and drying its pad at
        the end of every mop mission. Those three were the missing
        labels a user would actually have seen."""
        from custom_components.roomba_plus.const import PHASE_LABELS

        assert PHASE_LABELS["padWash"] == "washing_pad"
        assert PHASE_LABELS["padDry"] == "drying_pad"
        assert PHASE_LABELS["refill"] == "refilling_tank"


class TestDroppedFavouritesAreReported:
    """Seven favourites arriving and none becoming buttons looked
    exactly like an account with no favourites. That silence is why the
    bug survived several plausible fixes — none could be confirmed or
    ruled out.
    """

    def test_the_filter_still_drops_what_it_should(self):
        from custom_components.roomba_plus import prime_favorites  # the list moved there (4.5.0)

        assert "is_deleted" in inspect_source(prime_favorites)
        assert "is_hidden" in inspect_source(prime_favorites)

    def test_the_drop_is_logged_with_both_counts(self):
        """"7 of 7 not offered" is a next step; "no buttons" is a
        shrug."""
        from custom_components.roomba_plus import prime_favorites  # the list moved there (4.5.0)

        source = inspect_source(prime_favorites)

        assert "not offered as buttons" in source
        assert "unusable," in source and "total," in source


def inspect_source(module):
    import inspect

    return inspect.getsource(module)


class TestStopPadDrySurvivesTheAppsBlanketLock:
    """App 3.0.0's Dock Controls sheet greys out all three controls once
    any dock task starts — "Dock task in progress. Try again later". So
    a drying cycle cannot be stopped from the app once it has begun.

    `stoppaddry` sent from here during a running cycle works, confirmed
    on the same account and dock. The app's block is client-side, not a
    refusal from the robot.

    This test exists because the obvious "fix" would be to match the
    app, and matching it would remove a working capability.
    """

    def test_stop_is_available_exactly_while_drying_runs(self):
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        by_key = {c.key: c for c in PRIME_DOCK_COMMANDS}
        stop = by_key["prime_stop_pad_dry"]

        assert stop.ready_states == (702,)
        assert stop.state_attr == "pd_state"

    def test_start_and_stop_gate_on_opposite_states(self):
        """The one control whose rule inverts its counterpart's: you can
        start when it is not running and stop when it is."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        by_key = {c.key: c for c in PRIME_DOCK_COMMANDS}
        start = by_key["prime_start_pad_dry"]
        stop = by_key["prime_stop_pad_dry"]

        assert not set(start.ready_states) & set(stop.ready_states)

    def test_no_blanket_dock_task_lock_exists(self):
        """Nothing here disables a dock button because another dock task
        is running. If that ever appears, it should be because a robot
        refused the command — not because the app does."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        for command in PRIME_DOCK_COMMANDS:
            assert command.state_attr in ("state", "pw_state", "pd_state")
            assert command.ready_states


class TestStopPadDryStaysAvailableWhileDrying:
    """The one control where this integration deliberately does MORE
    than the iRobot app, at a tester's explicit request.

    App 3.0.0 greys out every Dock Control once a dock task starts —
    tapping any of them answers "Dock task in progress. Try again
    later". So a drying cycle cannot be stopped from the app once begun.
    @chairstacker calls that the big drawback of the new UI, and being
    able to stop it from Home Assistant the reason to keep ours as it
    is.

    The block is client-side: `stoppaddry` sent during a running dry
    cycle works, confirmed on the same account and the same dock.

    This test exists because "align with the app" is a plausible-sounding
    future change that would silently remove a working capability.
    """

    @staticmethod
    def _command(key):
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        return next(c for c in PRIME_DOCK_COMMANDS if c.key == key)

    def test_it_is_ready_exactly_while_drying_runs(self):
        """702 is the state that means the dry cycle is running — the
        one moment the app refuses to act."""
        stop = self._command("prime_stop_pad_dry")

        assert stop.ready_states == (702,)
        assert stop.state_attr == "pd_state"

    def test_it_is_the_inverse_of_the_start_button(self):
        """Start is offered at 701/703 (idle, finished) and stop at 702.
        No state offers both, and no state offers neither."""
        start = self._command("prime_start_pad_dry")
        stop = self._command("prime_stop_pad_dry")

        assert not set(start.ready_states) & set(stop.ready_states)
        assert 702 not in start.ready_states

    def test_no_blanket_dock_task_lock_exists(self):
        """The app's lock is cross-control: any running dock task
        disables all three. Ours is per-control and per-state, which is
        what makes stopping possible."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        state_attrs = {c.state_attr for c in PRIME_DOCK_COMMANDS}

        # Each control reads its OWN status field. A blanket lock would
        # need one shared "a task is running" gate; there is none.
        assert state_attrs == {"state", "pw_state", "pd_state"}

    def test_the_divergence_is_written_down_as_deliberate(self):
        import inspect

        from custom_components.roomba_plus import button_prime

        source = inspect.getsource(button_prime)

        assert "DO NOT IMPLEMENT THE APP'S LOCK HERE" in source


class TestClassicShapedReadsOnPrime:
    """`roomba_reported_state()` returns `{}` on a CLOUD_ONLY entry BY
    DESIGN. Every caller reading the Classic shape therefore gets an
    empty dict for the life of the entry, and any gate built on it is
    decided before the robot says anything.

    @utkjmitch found the first instance — `mission_progress` stayed
    `unknown` through a whole mission while its own attributes rendered
    the elapsed time and the estimate. Three more had the same shape,
    and two of them failed OPEN.
    """

    @staticmethod
    def _prime_entry(**shadows):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        data = MagicMock()
        data.roomba_reported_state.return_value = {}
        data.prime_status_coordinator = SimpleNamespace(data=shadows)
        return data

    def test_the_cycle_gate_no_longer_passes_while_cleaning(self):
        """`dirt_threshold`'s "robot must be docked" gate compared
        `cycle` against `"none"` and always matched on Prime — a gate
        that opens for a cleaning robot is worse than none."""
        from custom_components.roomba_plus.prime_coordinator import (
            prime_mission_cycle,
        )

        data = self._prime_entry(
            **{"ro-currentstate": {"cleanMissionStatus": {"cycle": "clean"}}}
        )

        assert prime_mission_cycle(data) == "clean"

    def test_classic_still_wins_and_the_fallback_is_untouched(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_coordinator import (
            prime_mission_cycle,
        )

        data = MagicMock()
        data.roomba_reported_state.return_value = {
            "cleanMissionStatus": {"cycle": "quick"}
        }
        data.prime_status_coordinator = None

        assert prime_mission_cycle(data) == "quick"

    def test_the_last_command_comes_from_rw_software_on_prime(self):
        """Prime carries it on a different shadow — confirmed from a
        real dump: `{"command": "stoppaddry", "initiator": "rmtApp"}`."""
        from custom_components.roomba_plus.prime_coordinator import (
            prime_last_command,
        )

        data = self._prime_entry(
            **{
                "rw-software": {
                    "lastCommand": {"command": "stoppaddry", "initiator": "rmtApp"}
                }
            }
        )

        assert prime_last_command(data)["command"] == "stoppaddry"

    def test_the_pass_settings_come_from_rw_settings_not_mission_status(self):
        """The first draft read them from `cleanMissionStatus`, mirroring
        the Classic shape. The library's `CleanMissionStatus` has no such
        fields — it would have returned two Nones and looked like "the
        robot reports nothing"."""
        from custom_components.roomba_plus.sensor_rooms import _prime_pass_settings

        data = self._prime_entry(
            **{"rw-settings": {"noAutoPasses": False, "twoPass": True}}
        )

        assert _prime_pass_settings(data) == {"noAutoPasses": False, "twoPass": True}

    def test_a_missing_shadow_yields_nothing_rather_than_a_default(self):
        """An absent setting must not read as `False` — the caller
        distinguishes "not reported" from "reported off"."""
        from custom_components.roomba_plus.sensor_rooms import _prime_pass_settings

        assert _prime_pass_settings(self._prime_entry()) == {}

    def test_every_remaining_classic_read_is_accounted_for(self):
        """A census rather than a spot check. `roomba_reported_state()`
        has 23 call sites; this asserts nobody adds a 24th without
        deciding whether Prime reaches it."""
        import pathlib
        import re

        base = pathlib.Path("custom_components/roomba_plus")
        count = sum(
            len(re.findall(r"roomba_reported_state\(\)", p.read_text()))
            for p in base.glob("*.py")
        )

        # 29 since ClassicRoomCleaning.where_the_robot_is().
        #
        # THE DECISION THIS GUARD ASKS FOR: no Prime entry reaches it.
        # `PrimeRoomCleaning` overrides `where_the_robot_is()` with its
        # own implementation reading `cleanMissionStatus.p2mapId`, so
        # the Classic-shaped read below is only ever executed by a
        # Classic backend. No Prime fallback is needed.
        # 31 since callbacks.learn_room_times_from_store() and the live
        # room-time measurement in _advance_room_on_drive_end (4.2.15).
        #
        # DECIDED: no Prime entry reaches either. The first runs from the
        # Classic cloud refresh callback, registered on the local path
        # only; the second from the Classic mission callback. Both read
        # the state for one thing -- whether the robot is a Braava or has
        # a pad -- and fall back to "unknown mode" when they get nothing.
        # 34 since the maintenance model (4.5.0): MaintenanceTracker's
        # compute(), _on_cloud_parts() and _async_replace_classic().
        # 35 with current_error(), which reads the Classic state only
        # after its Prime branch has returned.
        #
        # DECIDED: no Prime entry reaches them. compute() reads the
        # Classic state only after its Prime branch has returned; the
        # cloud-parts listener is attached on Classic only; a Prime
        # entry's parts are marked done through the cloud reset, never
        # the local replacement.
        # 38 with the care guides (4.5.0): the page's and the guide
        # form's drawing variant, and the guide form's Braava check.
        #
        # DECIDED: all three read the SKU only under `if not prime`; a
        # Prime robot draws the e/i/j underside.
        # 37 since the guides read one context (care_guides.context_for)
        # instead of the form reading the SKU itself.
        # 38 with the error recurrence check (4.5.0b2), for the SKU and the
        # Clean Base that pick the Classic app's wording.
        #
        # DECIDED: read only when the entry has no Prime robot; a Prime
        # entry takes the Prime app's text, which has no SKU variants.
        # 39 with image._mission_was_whole_home() (4.5.4): whether the
        # mission that just ended was sent to rooms, for the grid.
        #
        # DECIDED: no Prime entry reaches it. It runs only where the
        # entry has a GridStore, and the pose-derived stores are not
        # created for Prime.
        # 40 with mission_queries.reported_state() (4.6.0), the cleaning
        # mode for get_rooms' estimate quality and the area sensors.
        #
        # DECIDED: Prime reaches it, and has its fallback in place: the
        # read is `roomba_reported_state() or prime_reported_state()`.
        # 41 with repairs._smberr_text() (4.6.13), the SMBus count for the
        # dock and battery-contact repairs.
        #
        # DECIDED: no Prime entry reaches it. Both checks run from the
        # Classic mission callbacks; and if one did, the empty state
        # gives "–", which is what the text shows for "not reported".
        # 40 again with 4.8-11: the reset actions go through the
        # maintenance tracker, whose Classic replacement reads the hours
        # there; their own read went.
        # 41 with services._async_reset_in_store (review 4.8, C2): a
        # reset action for an entry the list does not show resets the
        # store as before 4.8, with the hour meter.
        #
        # DECIDED: Prime reaches it and reads its own meter first
        # (prime_runtime_hours); the Classic read is the else branch.
        # 42 with callbacks._complete_the_last_room (4.9-1, review of
        # S3): the cleaning mode the last room's time is learned for.
        #
        # DECIDED: no Prime entry reaches it -- the Classic mission
        # callback calls it -- and an empty state only loses the mode's
        # fallback, as at the room change beside it.
        # 43 with callbacks._async_resume_from_cached_state (review of
        # 4.9.0b5, S1): the robot's state at connect, for a mission kept
        # before the restart.
        #
        # DECIDED: no Prime entry reaches it -- the Classic setup calls
        # it on the Classic mission callback -- and an empty state reads
        # no mission, so nothing is resumed.
        # 44 with the stuck event in the Classic mission callback (#307):
        # the counter and the position it carries.
        #
        # DECIDED: no Prime entry reaches it -- Prime fires the event from
        # its status coordinator (_note_stuck) with these fields empty.
        # 45 with cloud_coordinator._robot_state() (#352): not a new read,
        # it was a `getattr` this count did not see.
        #
        # DECIDED: Prime reaches it only for a robot that has a Classic
        # cloud coordinator, and none has; an empty state falls back to
        # what setup seeded.
        assert count == 45, (
            f"{count} call sites, expected 45 — a new one needs a decision "
            "about whether a Prime entry reaches it, and a Prime fallback "
            "if it does. Four of the 39 are inside the fallback helpers "
            "themselves, which read Classic first on purpose."
        )


class TestThePrimeDiagnosticsBranchLosesNothingItNeeds:
    """The Prime path returns its own dict and never reaches the Classic
    code below. That early return exists for a real crash — this
    function used to touch `data.roomba`'s attributes unconditionally,
    which is None on every CLOUD_ONLY entry.

    Fixing the crash quietly decided that everything below was Classic,
    and that was never checked block by block. Four blocks were not:

      favourites            built for the favourites bug, unreachable
                            from the tier reporting it
      vendor_capabilities   its own docstring says "Empty for a Classic
                            robot" — written for Prime, placed where
                            Prime cannot see it
      never_succeeded       takes no arguments; a global record of what
                            has never once worked
      warnings              asks whether HA's core roomba integration
                            is also loaded, which is generation-blind
    """

    @staticmethod
    def _prime_keys():
        import inspect
        import re

        from custom_components.roomba_plus import diagnostics

        source = inspect.getsource(diagnostics)
        start = source.find("if data.connection_type is ConnectionType.CLOUD_ONLY:")
        end = source.find("\n    # ", start + 100)
        return set(re.findall(r'^\s{12}"([a-z_]+)":', source[start:end], re.M))

    def test_the_four_recovered_blocks_are_present(self):
        keys = self._prime_keys()

        for block in (
            "favourites",
            "vendor_capabilities",
            "never_succeeded",
            "warnings",
        ):
            assert block in keys, f"{block} is missing from the Prime branch"

    def test_the_favourites_block_carries_the_raw_response(self):
        """The count alone cannot separate "option off" from "list
        arrived empty" from "one entry failed to parse".

        Was a name check for `_prime_favorites_raw`, which the
        favourites rework folded into `_favourites_diagnostics` -- the
        old function reported only the Prime tier, and a Classic robot
        came back as zero favourites while the cloud section in the
        same download said six. Checked by calling it now, since a
        name check passes whether or not the raw response is there.
        """
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.diagnostics import _favourites_diagnostics

        robot = SimpleNamespace(
            get_favorites_raw=AsyncMock(return_value={"favorites": [{"n": 1}]})
        )
        result = asyncio.run(
            _favourites_diagnostics(
                SimpleNamespace(prime_robot=robot, prime_rest=robot, prime_favorites=[], blid="B"),
                SimpleNamespace(options={}),
            )
        )

        assert result["raw"] == {"favorites": [{"n": 1}]}

    def test_the_raw_fetch_never_breaks_the_download(self):
        """A diagnostics download that fails because one section failed
        is worse than a section that reports why."""
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.diagnostics import _favourites_diagnostics

        robot = SimpleNamespace(
            get_favorites_raw=AsyncMock(side_effect=RuntimeError("boom"))
        )
        result = asyncio.run(
            _favourites_diagnostics(
                SimpleNamespace(prime_robot=robot, prime_rest=robot, prime_favorites=[], blid="B"),
                SimpleNamespace(options={}),
            )
        )

        assert "RuntimeError" in result["raw"]["error"]

    def test_no_prime_entry_reaches_the_classic_block(self):
        """The guard this whole class rests on. If the early return ever
        goes away, these tests stop meaning anything — and the crash it
        prevents comes back."""
        import inspect

        from custom_components.roomba_plus import diagnostics

        source = inspect.getsource(diagnostics)

        assert "if data.connection_type is ConnectionType.CLOUD_ONLY:" in source


class TestRoomPreferencesReachTheDiagnostics:
    """The version plan carried "Reinigungsmodus und Saugstufe auf der
    Karte" as unverified since a29. It stayed unverified because nothing
    could answer it: the data lives on an entity attribute, and asking a
    tester to expand one is a worse question than reading it from a
    download they already send.

    Same shape as the favourites block, which sat in the Classic path
    while the question was about Prime.
    """

    def test_the_block_is_in_the_prime_branch(self):
        import inspect
        import re

        from custom_components.roomba_plus import diagnostics

        source = inspect.getsource(diagnostics)
        start = source.find("if data.connection_type is ConnectionType.CLOUD_ONLY:")
        end = source.find("\n    # ", start + 100)
        keys = set(re.findall(r'^\s{12}"([a-z_]+)":', source[start:end], re.M))

        assert "room_last_settings" in keys

    def test_it_reads_the_entity_rather_than_recomputing(self):
        """A recomputation could succeed where the entity fails and hide
        the gap this exists to find."""
        import inspect

        from custom_components.roomba_plus import diagnostics

        source = inspect.getsource(diagnostics._prime_room_last_settings)

        assert "hass.states.get" in source
        assert "room_last_settings" in source

    def test_an_empty_attribute_says_why(self):
        """"Empty" has two causes and they need different follow-ups:
        the robot reported no defaults, or no room carried a
        last_operating_mode to read them under."""
        import inspect

        from custom_components.roomba_plus import diagnostics

        source = inspect.getsource(diagnostics._prime_room_last_settings)

        assert "last_operating_mode" in source
        assert "no rooms map entity" in source


class TestDemandCleaningIsBuiltOnPrime:
    """4.5.0: the Prime branch of the demand cleaning manager was written
    and tested and never built, so nothing called it: `prime_clean_scores`
    stayed empty, and with it the mission sensor's `unfinished_rooms`."""

    async def _setup(self, options):
        from roombapy_prime.models import RobotSerialInfo

        hass, config_entry = _make_hass_and_entry()
        config_entry.options = options
        _CURRENT["entry"] = config_entry
        robot = MagicMock()
        robot.connect = AsyncMock()
        robot.get_named_shadow = AsyncMock(return_value=MagicMock(payload={"state": {"reported": {}}}))
        robot.get_state = AsyncMock(return_value=MagicMock(payload={"state": {"reported": {}}}))
        robot.get_household_id = AsyncMock(return_value="hh1")
        robot.get_serial_number_data = AsyncMock(
            return_value=RobotSerialInfo(serial_number="SN1", sku="G185020")
        )

        async def _no_updates():
            return
            yield  # pragma: no cover

        robot.watch_named_shadows_updates = _no_updates
        hass.data = {}
        from custom_components.roomba_plus.dirt_threshold_manager import (
            DirtThresholdManager,
        )

        import custom_components.roomba_plus as pkg

        # A real options dict reaches the entity-registry cleanup, which
        # this mocked hass has no registry for; it is not under test.
        with patch.object(_CURRENT["account"], "prime_robot", new=AsyncMock(return_value=robot)), \
                patch.object(pkg, "_remove_switched_off_optional_entities", new=MagicMock()), \
                patch.object(DirtThresholdManager, "async_load", new=AsyncMock()) as load:
            assert await _async_setup_entry_prime(hass, config_entry) is True
        return config_entry.runtime_data, load

    @pytest.mark.asyncio
    async def test_switched_on_it_is_there(self):
        from custom_components.roomba_plus.dirt_threshold_manager import (
            DirtThresholdManager,
        )

        data, load = await self._setup({"demand_cleaning_enabled": True})
        assert isinstance(data.dirt_threshold_manager, DirtThresholdManager)
        load.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_switched_off_it_is_not(self):
        data, load = await self._setup({})
        assert data.dirt_threshold_manager is None
        load.assert_not_awaited()


class TestPresenceSchedulingIsStartedOnPrime:
    """4.8.2: the Prime setup built the presence manager and never started
    it, so it listened to nobody and presence scheduling did nothing."""

    async def _setup(self, options, paused=False):
        from custom_components.roomba_plus.presence_manager import PresenceManager

        setup = TestDemandCleaningIsBuiltOnPrime()
        release = AsyncMock()
        with patch.object(PresenceManager, "holds_paused_schedules", new=paused), \
                patch.object(PresenceManager, "async_release", new=release):
            data, _load = await setup._setup(options)
        return data, release

    @pytest.mark.asyncio
    async def test_switched_on_it_listens(self):
        data, release = await self._setup({
            "presence_scheduling_enabled": True, "presence_entities": ["person.anna"],
        })
        assert data.presence_manager is not None
        assert data.presence_manager._cancel_listeners, "started: it listens to the people"
        release.assert_not_called()
        _CURRENT["presence_load"].assert_awaited()   # review R12: the pause is read back

    @pytest.mark.asyncio
    async def test_it_stops_with_the_entry(self):
        """4.8.3, review P1: the Prime unload never stopped it, and after
        each reload the old manager went on pausing beside the new one."""
        data, _release = await self._setup({
            "presence_scheduling_enabled": True, "presence_entities": ["person.anna"],
        })
        registered = [c.args[0] for c in _CURRENT["entry"].async_on_unload.call_args_list]
        assert data.presence_manager.cancel in registered

    @pytest.mark.parametrize("options", [
        {"presence_scheduling_enabled": True, "presence_entities": []},
        {"presence_scheduling_enabled": True, "presence_entities": ["person.anna"],
         "presence_mode": "always_ask"},
    ])
    @pytest.mark.asyncio
    async def test_a_pause_nobody_will_end_is_released(self, options):
        """4.8.3, review P6: no person to watch, or asking instead of
        resuming, and the paused schedules stayed off."""
        _data, release = await self._setup(options, paused=True)
        release.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_running_manager_keeps_its_pause(self):
        """Review R11: on, with people, resuming itself: no release."""
        _data, release = await self._setup(
            {"presence_scheduling_enabled": True, "presence_entities": ["person.anna"]}, paused=True)
        release.assert_not_called()

    @pytest.mark.asyncio
    async def test_switched_off_during_a_pause_it_switches_them_back_on(self):
        data, release = await self._setup({}, paused=True)
        assert data.presence_manager is None
        release.assert_called_once()

    @pytest.mark.asyncio
    async def test_switched_off_without_a_pause_nothing_runs(self):
        data, release = await self._setup({})
        release.assert_not_called()


class TestThePrimeMissionArchiveAtSetup:
    """4.6.0, A4: the archive is created, loaded and seeded from the store."""

    @pytest.mark.asyncio
    async def test_seeded_from_the_store(self) -> None:
        from custom_components.roomba_plus import mission_store as ms_mod

        hass, config_entry = _make_hass_and_entry()
        fake_prime_robot = MagicMock()
        fake_prime_robot.connect = AsyncMock()
        fake_prime_robot.get_named_shadow = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_state = AsyncMock(
            return_value=MagicMock(payload={"state": {"reported": {}}})
        )
        fake_prime_robot.get_household_id = AsyncMock(return_value="hh1")
        fake_prime_robot.get_serial_number_data = AsyncMock(return_value=None)

        async def _empty():
            return
            yield  # pragma: no cover

        fake_prime_robot.watch_named_shadows_updates = _empty
        hass.data = {}
        stored = [record_of({"id": "p_1", "nMssn": 1, "ended_at": "2026-01-01T00:00:00+00:00"})]

        async def _load(self, _hass, _entry_id):
            self._records = list(stored)

        from custom_components.roomba_plus import prime_mission_archive as pma

        saved = AsyncMock()
        with patch.object(
            _CURRENT["account"], "prime_robot", new=AsyncMock(return_value=fake_prime_robot),
        ), patch.object(ms_mod.MissionStore, "async_load", _load), patch.object(
            pma.PrimeMissionArchive, "async_load", AsyncMock(),
        ), patch.object(pma.PrimeMissionArchive, "async_save", saved):
            assert await _async_setup_entry_prime(hass, config_entry) is True
        saved.assert_awaited_once()

        archive = config_entry.runtime_data.prime_mission_archive
        assert archive is not None
        assert [r.id for r in archive.records] == ["p_1"]


@pytest.mark.asyncio
async def test_prime_setup_installs_the_prefix_change_reload() -> None:
    """The setup itself connects roombapy-prime's prefix-change signal to a
    reload of this entry, and detaches it on unload -- not only the helper
    in isolation (TestPrimePrefixReload in test_init.py)."""
    import functools

    from homeassistant.config_entries import ConfigEntryState

    hass, config_entry = _make_hass_and_entry()
    fake_prime_robot = MagicMock()
    fake_prime_robot.connect = AsyncMock()
    fake_prime_robot.get_named_shadow = AsyncMock(
        return_value=MagicMock(payload={"state": {"reported": {}}})
    )
    fake_prime_robot.get_state = AsyncMock(
        return_value=MagicMock(payload={"state": {"reported": {}}})
    )
    fake_prime_robot.get_household_id = AsyncMock(return_value="hh1")
    fake_prime_robot.get_serial_number_data = AsyncMock(return_value=None)

    async def _empty_named_shadows_updates():
        return
        yield  # pragma: no cover -- makes this an async generator

    fake_prime_robot.watch_named_shadows_updates = _empty_named_shadows_updates
    fake_prime_robot.topic_prefix_changed = False
    observers: list[Any] = []
    fake_prime_robot.set_topic_prefix_changed_callback = MagicMock(side_effect=observers.append)
    hass.data = {}

    with patch.object(
        _CURRENT["account"], "prime_robot", new=AsyncMock(return_value=fake_prime_robot),
    ):
        assert await _async_setup_entry_prime(hass, config_entry) is True

    assert len(observers) == 1 and callable(observers[0])
    assert config_entry.runtime_data.prime_robot is fake_prime_robot
    hass.config_entries.async_schedule_reload.assert_not_called()

    # The observer the setup installed reloads this entry, once it is loaded,
    # from outside the signal's own call.
    config_entry.state = ConfigEntryState.LOADED
    fake_prime_robot.topic_prefix_changed = True
    observers[0]()
    hass.config_entries.async_schedule_reload.assert_not_called()
    deferred = hass.loop.call_soon.call_args.args[0]
    deferred()
    hass.config_entries.async_schedule_reload.assert_called_once_with(config_entry.entry_id)

    # And the unload callbacks the setup registered detach it.
    detach = [
        cb for cb in (c.args[0] for c in config_entry.async_on_unload.call_args_list)
        if isinstance(cb, functools.partial)
        and cb.func is fake_prime_robot.set_topic_prefix_changed_callback
    ]
    assert len(detach) == 1
    detach[0]()
    assert observers[-1] is None
