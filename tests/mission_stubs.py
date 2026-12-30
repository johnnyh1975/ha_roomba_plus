"""A store, an entry and a Home Assistant small enough to record a mission.

For tests of what a mission becomes at its end, without a robot. Where the
way there matters, `tests/replay.py` plays a recording instead.
"""
from __future__ import annotations

import asyncio
import itertools
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from tests.conftest import TEST_CONFIG_DIR, entry_mock, hass_mock
from tests.mission_records import records_of
from tests.runtime_data import runtime_data, runtime_data as make_runtime_data


def started_ago(seconds_ago: int) -> int:
    """A mission start `seconds_ago`, as the robot reports it: epoch
    seconds (`mssnStrtTm`).

    These tests took it from `loop.time()`, which is the monotonic clock:
    seconds since the machine booted. Half an hour or an hour after a
    boot that is 0 for one second, and 0 means "no start known" -- a run
    with no area and no start is not recorded, and the test found no
    record. Two tests failed that way, now and then, on a fresh machine.
    """
    import time as _time_mod

    return int(_time_mod.time()) - seconds_ago


def at_second(offset_sec: int = 0) -> int:
    """Return a unix timestamp offset from a fixed base."""
    return 1700000000 + offset_sec


def make_store():
    from custom_components.roomba_plus.mission_store import MissionStore
    store = MissionStore()
    return store


def stub_entry(store, map_capability_val="none", room_seg_store=None,
                cloud_coordinator=None):
    """Build a minimal config entry stub for callback tests."""
    from custom_components.roomba_plus.models import MapCapability

    cap = MapCapability(map_capability_val)
    _room_seg_store = room_seg_store
    _cloud_coordinator = cloud_coordinator

    class _FakeMaintenanceStore:
        consecutive_skips = 0

    class _FakeEntry:
        runtime_data = runtime_data(
            mission_store=store,
            last_error_code=None,
            last_error_at=None,
            last_error_zone=None,
            map_capability=cap,
            maintenance_store=_FakeMaintenanceStore(),
            room_seg_store=_room_seg_store,
            cloud_coordinator=_cloud_coordinator,
        )
        entry_id     = "test_entry"
        title        = "Test Robot"  # v2.9.0 EVENT-BUS — used in event payloads

    return _FakeEntry()


def stub_hass(loop=None):
    """Minimal hass stub."""
    class _FakeHass:
        class _FakeConfig:
            config_dir = TEST_CONFIG_DIR
            components: set = set()
            def path(self, *parts: str) -> str:
                import os as _os
                p = _os.path.join(self.config_dir, *parts)
                _os.makedirs(_os.path.dirname(p), exist_ok=True)
                return p
        async def async_add_executor_job(self, fn, *args):
            # INLINE, NOT ON THE LOOP'S DEFAULT EXECUTOR: the tests close
            # their loop without waiting for it, and the executor's thread
            # outliving the test fails Home Assistant's thread check
            # whenever it is still alive (seen on HA 2026.10).
            return fn(*args)

        def async_create_task(self, coro, *args, **kwargs):
            # CLOSES IT rather than dropping it. Production launches
            # repair checks this way from synchronous callbacks; a stub
            # that ignores the argument leaves the coroutine to be
            # garbage-collected, and Python reports every one of them as
            # "was never awaited". That noise is indistinguishable from
            # a real missing await.
            import asyncio as _asyncio
            if _asyncio.iscoroutine(coro):
                coro.close()
        def verify_event_loop_thread(self, what):
            """The dispatcher's own thread check (4.2.15: a recorded
            mission sends a signal). The stub runs on its loop."""

        def __init__(self):
            self.loop = loop
            self.data = {}
            self.config = self._FakeConfig()
            self.bus = MagicMock()  # v2.9.0 EVENT-BUS — async_fire() target
            from homeassistant.core import CoreState
            self.state = CoreState.running
    return _FakeHass()


def callback_env():
    """Return (hass, entry, recorded_missions) for make_mission_callback tests."""
    hass = hass_mock()
    def _close_coro(*args, **kwargs):
        for a in args:
            if asyncio.iscoroutine(a):
                a.close()
    hass.async_create_task = _close_coro

    # v2.9.0 — pytest_homeassistant_custom_component installs its own
    # asyncio event loop policy (HassEventLoopPolicy) at import time, which
    # affects what asyncio.get_event_loop() returns globally for the whole
    # test session. Relying on it here made these tests fail under pytest
    # (while passing fine standalone) because the loop captured at hass.loop
    # assignment time and the loop used later to drain run_coroutine_threadsafe
    # calls were not reliably the same object. Creating and owning an
    # explicit, dedicated loop for this test environment sidesteps the
    # global policy entirely.
    hass.loop = asyncio.new_event_loop()
    hass.is_running = True

    mission_store = MagicMock()
    mission_store.async_append = AsyncMock()
    mission_store.async_save = AsyncMock()
    mission_store.consecutive_skips = 0
    mission_store.update_terminal_fields = MagicMock(return_value=False)
    mission_store.records = records_of([])

    runtime_data = make_runtime_data()
    runtime_data.mission_store = mission_store
    runtime_data.maintenance_store = None
    runtime_data.demand_triggered_ts = None
    runtime_data.mission_timer_store = None
    runtime_data.presence_manager = None
    runtime_data.room_seg_store = None
    runtime_data.map_capability = MagicMock()

    entry = entry_mock(schedule_on=hass)
    entry.runtime_data = runtime_data
    entry.entry_id = "test_entry"
    entry.data = {"blid": "TESTBLID"}

    recorded: list[dict] = []

    async def _capture_append(record):
        recorded.append(record)
        # As the real one: True when stored. A record that was not stored
        # ends async_record_mission there (4.3.1).
        return True

    mission_store.async_append.side_effect = _capture_append

    return hass, entry, recorded, mission_store


@contextmanager
def callbacks_clock():
    """Patch callbacks._time_mod so that monotonic() returns increasing values.

    Each call returns a value 10 s larger than the previous one, ensuring the
    END_SIGNAL_MIN_HOLD_SECONDS (2.0 s) time gate is always satisfied for
    genuine-end scenarios.  Tests that specifically require a rapid burst
    (time_held < 2 s) should supply their own side_effect instead.

    time() returns a constant 1000.0 (used only for last_mqtt_message_ts).
    """
    _c = itertools.count(1)
    with patch("custom_components.roomba_plus.callbacks._time_mod") as tmock:
        tmock.monotonic.side_effect = lambda: float(next(_c)) * 10.0
        tmock.time.return_value = 1000.0
        yield tmock


def phase_message(phase: str, nstuck: int = 0, sqft: int = 100) -> dict:
    """Build a minimal MQTT reported-state message for a given phase."""
    return {
        "state": {
            "reported": {
                "cleanMissionStatus": {
                    "phase": phase,
                    "sqft": sqft,
                    "mssnStrtTm": 1700000000,
                    "initiator": "schedule",
                    "error": 0,
                },
                "bbrun": {"nStuck": nstuck, "hr": 10},
            }
        }
    }
