"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



import asyncio
import datetime
import pytest

from tests.conftest import EntryTasksViaHass, entry_tasks_via_hass

from tests.conftest import robot_mock
from tests.fake_classic_robot import FakeClassicRobot
from tests.replay import Replay
from pytest_homeassistant_custom_component.common import async_capture_events
import sys
import types
from custom_components.roomba_plus import presence_manager
from custom_components.roomba_plus.presence_manager import PresenceManager
from homeassistant.util import dt as dt_util
from datetime import UTC
from datetime import datetime as datetime_v240_scheduling
from datetime import timedelta
from unittest.mock import MagicMock
from collections import defaultdict
from datetime import datetime as datetime_v250_presence
from unittest.mock import patch
from datetime import datetime as datetime_v260_learning
from datetime import timezone
from unittest.mock import AsyncMock
import tests.conftest
from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
from custom_components.roomba_plus.mission_timer_store import MissionTimerStore
from custom_components.roomba_plus.maintenance_store import MaintenanceStore
import time
from types import SimpleNamespace


_selector = types.ModuleType("homeassistant.helpers.selector")
_selector.EntitySelector = lambda *a, **kw: None
_selector.EntitySelectorConfig = lambda **kw: None
_selector.SelectSelector = lambda *a, **kw: None
_selector.SelectSelectorConfig = lambda **kw: None
_selector.NumberSelector = lambda *a, **kw: None
_selector.NumberSelectorConfig = lambda **kw: None
_selector.SelectSelectorMode = types.SimpleNamespace(LIST="list")
_selector.NumberSelectorMode = types.SimpleNamespace(SLIDER="slider")


def _make_manager(
    person_states: dict,
    options: dict | None = None,
    sched_hold: bool = False,
    phase: str = "charge",
) -> tuple[PresenceManager, _FakeHass]:
    if options is None:
        options = {
            "presence_entities": list(person_states.keys()),
            "away_delay_min": 0,
            "presence_mode": "away_only",
        }
    hass = _FakeHass(person_states)
    entry = _FakeEntry(options, sched_hold=sched_hold, phase=phase)
    manager = PresenceManager(hass, entry)
    return manager, hass


class _FakeState:
    def __init__(self, state: str):
        self.state = state


class _FakeStates:
    def __init__(self, states: dict):
        self._states = states

    def get(self, entity_id):
        s = self._states.get(entity_id)
        return _FakeState(s) if s is not None else None


class _FakeTask:
    def __init__(self, coro):
        self._coro = coro
        self._cancelled = False
        self._done = False

    def cancel(self):
        self._cancelled = True

    def done(self):
        return self._done


class _FakeBus:
    def __init__(self):
        self.fired: list[str] = []
        self.payloads: list = []
        self._listeners: list = []

    def async_listen(self, event_type, callback):
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback)

    def async_fire(self, event_type, data):
        self.fired.append(event_type)
        self.payloads.append((event_type, data))


class _FakeHass:
    def __init__(self, person_states: dict):
        self.states = _FakeStates(person_states)
        self.bus = _FakeBus()
        self._tasks: list = []
        self._executor_calls: list = []

    def async_create_task(self, coro, name=None):
        import inspect
        if inspect.iscoroutine(coro):
            coro.close()  # prevent "coroutine never awaited" warning
        task = _FakeTask(coro)
        self._tasks.append(task)
        return task

    async def async_add_executor_job(self, fn, *args):
        self._executor_calls.append((fn, args))


class _FakeRoomba:
    def __init__(self, sched_hold=False, phase="charge"):
        self.preference_calls: list[tuple[str, object]] = []
        self.master_state = {
            "state": {
                "reported": {
                    "schedHold": sched_hold,
                    "cleanMissionStatus": {"phase": phase},
                }
            }
        }

    async def set_preference(self, key, value):
        # ASYNC SINCE roombapy 2.x. A fake that stays synchronous fails
        # on the await rather than on what the test is checking.
        #
        # RECORDS ITS CALLS, because the assertions used to count
        # `hass._executor_calls` -- the transport, not the effect. With
        # the call going straight to the client there is no executor to
        # count, and asking the robot what it was told is the better
        # question anyway.
        self.preference_calls.append((key, value))
        self.master_state["state"]["reported"][key] = value


class _FakeRuntimeData:
    def __init__(self, sched_hold=False, phase="charge"):
        self.roomba = _FakeRoomba(sched_hold=sched_hold, phase=phase)
        self.presence_manager = None


class _FakeEntry(EntryTasksViaHass):
    def __init__(self, options: dict, sched_hold=False, phase="charge"):
        self.options = options
        self.entry_id = "e1"
        self.title = "Upstairs"
        self.runtime_data = _FakeRuntimeData(sched_hold=sched_hold, phase=phase)


def _make_pm(person_ids: list[str] | None = None) -> PresenceManager:
    hass = MagicMock()
    entry = MagicMock()
    entry.options = {
        "presence_entities": person_ids if person_ids is not None else ["person.alice"],
        "away_delay_min": 5,
        "presence_mode": "away_only",
    }
    entry.entry_id = "test_pm"
    entry_tasks_via_hass(entry, hass)
    return PresenceManager(hass, entry)


def _dt(days_ago: int = 0, hour: int = 10, weekday_offset: int = 0) -> datetime_v240_scheduling:
    """Return a UTC datetime_v240_scheduling offset from now."""
    base = datetime_v240_scheduling.now(UTC).replace(hour=hour, minute=0, second=0, microsecond=0)
    base -= timedelta(days=days_ago)
    return base


def _make_manager_v250_presence() -> PresenceManager:
    """Build a PresenceManager with minimal mocks."""
    hass = MagicMock()
    entry = MagicMock()
    entry.options = {"presence_entities": ["person.alice"]}
    return PresenceManager(hass, entry)


def _utc(year: int = 2026, month: int = 1, day: int = 5, hour: int = 10) -> datetime_v250_presence:
    return datetime_v250_presence(year, month, day, hour, 0, 0, tzinfo=UTC)


def _recent_monday() -> datetime_v250_presence:
    """Return a Monday datetime_v250_presence that is within the last 30 days from now."""
    now = datetime_v250_presence.now(UTC)
    # Walk back up to 6 days to find a Monday (weekday=0)
    day = now - timedelta(days=now.weekday())  # this week's Monday
    if (now - day).days > 25:
        # If this Monday is too old, use last week's but still recent
        day = day + timedelta(weeks=-1)
    return day.replace(hour=10, minute=0, second=0, microsecond=0)


def _utcnow() -> datetime_v260_learning:
    return datetime_v260_learning.now(timezone.utc)


def _make_hass() -> MagicMock:
    hass = MagicMock()
    # `hass.async_create_task` is left to hass_mock(): it records
    # calls AND closes the coroutine; a bare MagicMock drops it.
    return hass


class TestAllAwayDetection:
    def test_all_away_when_all_not_home(self):
        manager, hass = _make_manager({"person.alice": "not_home"})
        # Internal check: all persons not in _HOME_STATES
        from custom_components.roomba_plus.presence_manager import _HOME_STATES
        states = [hass.states.get("person.alice")]
        all_away = all(s is not None and s.state not in _HOME_STATES for s in states)
        assert all_away is True

    def test_not_all_away_when_someone_home(self):
        manager, hass = _make_manager({
            "person.alice": "not_home",
            "person.bob": "home",
        })
        from custom_components.roomba_plus.presence_manager import _HOME_STATES
        person_ids = ["person.alice", "person.bob"]
        all_away = all(
            (st := hass.states.get(eid)) is not None and st.state not in _HOME_STATES
            for eid in person_ids
        )
        assert all_away is False

    def test_home_states_include_on_and_true(self):
        from custom_components.roomba_plus.presence_manager import _HOME_STATES
        assert "home" in _HOME_STATES
        assert "on" in _HOME_STATES
        assert "true" in _HOME_STATES

    def test_away_states_not_in_home_states(self):
        from custom_components.roomba_plus.presence_manager import _HOME_STATES
        for state in ("not_home", "off", "false", "unknown", "unavailable"):
            assert state not in _HOME_STATES


class TestIsManagedHold:
    def test_starts_false(self):
        manager, _ = _make_manager({"person.alice": "home"})
        assert manager.is_managed_hold is False


class TestCancel:
    def test_cancel_clears_listeners(self, monkeypatch):
        monkeypatch.setattr(presence_manager, "async_track_state_change_event", MagicMock())
        manager, hass = _make_manager({"person.alice": "home"})
        manager.start()
        assert len(manager._cancel_listeners) > 0
        manager.cancel()
        assert len(manager._cancel_listeners) == 0

    def test_cancel_idempotent(self):
        manager, _ = _make_manager({"person.alice": "home"})
        manager.cancel()
        manager.cancel()  # should not raise

    def test_cancel_cancels_away_task(self):
        manager, hass = _make_manager({"person.alice": "not_home"})
        # Manually set a fake away task
        fake_task = _FakeTask(None)
        manager._away_task = fake_task
        manager.cancel()
        assert fake_task._cancelled is True
        assert manager._away_task is None


class TestStartNoEntities:
    def test_start_without_entities_does_not_register_listeners(self):
        manager, hass = _make_manager({}, options={
            "presence_entities": [],
            "away_delay_min": 0,
            "presence_mode": "away_only",
        })
        manager.start()
        assert len(manager._cancel_listeners) == 0


class TestHandleAllAway:
    @pytest.mark.asyncio
    async def test_sets_sched_hold_false_in_away_only_mode(self):
        manager, hass = _make_manager(
            {"person.alice": "not_home"},
            options={
                "presence_entities": ["person.alice"],
                "away_delay_min": 0,
                "presence_mode": "away_only",
            },
            sched_hold=True,
        )
        await manager._away_delay(0)
        # Should have set the preference on the robot
        assert manager._entry.runtime_data.roomba.preference_calls == [("schedHold", False)]

    @pytest.mark.asyncio
    async def test_fires_event_in_always_ask_mode(self):
        manager, hass = _make_manager(
            {"person.alice": "not_home"},
            options={
                "presence_entities": ["person.alice"],
                "away_delay_min": 0,
                "presence_mode": "always_ask",
            },
        )
        await manager._away_delay(0)
        from custom_components.roomba_plus.const import EVENT_ALL_AWAY
        assert EVENT_ALL_AWAY in hass.bus.fired
        # Which robot (4.6.13): one manager per robot, the events came alike.
        assert (EVENT_ALL_AWAY, {"entry_id": "e1", "name": "Upstairs"}) in hass.bus.payloads

    @pytest.mark.asyncio
    async def test_cancelled_delay_does_not_set_hold(self):
        manager, hass = _make_manager(
            {"person.alice": "not_home"},
            options={
                "presence_entities": ["person.alice"],
                "away_delay_min": 1,
                "presence_mode": "away_only",
            },
        )
        # Create and immediately cancel the delay
        task_coro = manager._away_delay(3600)
        import asyncio
        task = asyncio.ensure_future(task_coro)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        # Nothing was written, since the task was cancelled
        assert manager._entry.runtime_data.roomba.preference_calls == []


class TestHandleSomeoneHome:
    @pytest.mark.asyncio
    async def test_cancels_pending_away_task_on_arrival(self):
        manager, hass = _make_manager({"person.alice": "home"})
        fake_task = _FakeTask(None)
        manager._away_task = fake_task
        await manager._handle_someone_home()
        assert fake_task._cancelled is True
        assert manager._away_task is None

    @pytest.mark.asyncio
    async def test_no_sched_hold_write_when_task_cancelled(self):
        manager, hass = _make_manager({"person.alice": "home"})
        fake_task = _FakeTask(None)
        manager._away_task = fake_task
        await manager._handle_someone_home()
        # Nothing was written — we only cancelled the task
        assert manager._entry.runtime_data.roomba.preference_calls == []

    @pytest.mark.asyncio
    async def test_sets_sched_hold_true_when_unfrozen(self):
        """When schedule is currently unfrozen AND PM did the unfreeze, re-freeze on arrival."""
        manager, hass = _make_manager(
            {"person.alice": "home"},
            sched_hold=False,   # currently unfrozen
        )
        # Simulate that PM previously performed the unfreeze
        manager._managed_hold = False
        manager._did_unfreeze = True
        await manager._handle_someone_home()
        assert manager._entry.runtime_data.roomba.preference_calls == [("schedHold", True)]

    @pytest.mark.asyncio
    async def test_does_not_refreeze_when_pm_did_not_unfreeze(self):
        """PM must not claim ownership of a manual or pre-existing hold release."""
        manager, hass = _make_manager(
            {"person.alice": "home"},
            sched_hold=False,   # unfrozen, but NOT by PM
        )
        # _did_unfreeze is False (default) — PM never performed an unfreeze
        await manager._handle_someone_home()
        # Should NOT call set_preference
        assert manager._entry.runtime_data.roomba.preference_calls == []

    @pytest.mark.asyncio
    async def test_fires_person_detected_event_during_clean(self):
        manager, hass = _make_manager(
            {"person.alice": "home"},
            sched_hold=False,
            phase="run",   # robot is actively cleaning
        )
        # Simulate that PM previously performed the unfreeze
        manager._did_unfreeze = True
        await manager._handle_someone_home()
        from custom_components.roomba_plus.const import EVENT_PERSON_DETECTED_DURING_CLEAN
        assert EVENT_PERSON_DETECTED_DURING_CLEAN in hass.bus.fired
        assert (
            EVENT_PERSON_DETECTED_DURING_CLEAN, {"entry_id": "e1", "name": "Upstairs"}
        ) in hass.bus.payloads

    @pytest.mark.asyncio
    async def test_explicit_null_clean_mission_status_does_not_raise(self):
        """v3.4.2 NULL-REGRESSION — cleanMissionStatus: null must not crash
        the event-fire check, same confirmed-real bug class as bbrun/bin/cap
        elsewhere (see test_edge_cases.py)."""
        manager, hass = _make_manager(
            {"person.alice": "home"}, sched_hold=False,
        )
        manager._entry.runtime_data.roomba.master_state["state"]["reported"][
            "cleanMissionStatus"
        ] = None
        manager._did_unfreeze = True
        await manager._handle_someone_home()  # must not raise
        from custom_components.roomba_plus.const import EVENT_PERSON_DETECTED_DURING_CLEAN
        assert EVENT_PERSON_DETECTED_DURING_CLEAN not in hass.bus.fired


class TestSchedHoldNotSupported:
    @pytest.mark.asyncio
    async def test_no_write_when_sched_hold_not_in_state(self):
        """Robot without schedHold: set_preference is never called."""
        manager, hass = _make_manager({"person.alice": "home"})
        # Remove schedHold from state
        manager._entry.runtime_data.roomba.master_state["state"]["reported"].pop(
            "schedHold", None
        )
        await manager._set_sched_hold(False)
        assert manager._entry.runtime_data.roomba.preference_calls == []


class TestRecordCleanEvent:

    def test_creates_clean_events_dict(self):
        # R1 (v2.5.0): _clean_events is initialised in __init__, not lazily.
        pm = _make_pm()
        assert hasattr(pm, "_clean_events"), "_clean_events must exist after __init__"
        assert len(pm._clean_events) == 0, "Must be empty before any events recorded"
        pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        assert hasattr(pm, "_clean_events")
        assert len(pm._clean_events) == 1, "One slot after recording one event"

    def test_records_event_in_correct_slot(self):
        pm = _make_pm()
        dt = datetime_v240_scheduling.now(UTC).replace(hour=9)
        local = dt_util.as_local(dt)
        expected_slot = (local.weekday(), local.hour)
        pm.record_clean_event(dt)
        assert expected_slot in pm._clean_events
        assert len(pm._clean_events[expected_slot]) == 1

    def test_multiple_events_accumulate(self):
        pm = _make_pm()
        dt = datetime_v240_scheduling.now(UTC).replace(hour=9)
        for _ in range(5):
            pm.record_clean_event(dt)
        local = dt_util.as_local(dt)
        slot = (local.weekday(), local.hour)
        assert len(pm._clean_events[slot]) == 5

    def test_prunes_events_older_than_90_days(self):
        # P5 (v2.5.0): prune only fires when total > 500 events.
        # With just 2 events (well below threshold), old events are NOT pruned.
        # This is intentional — the overhead of pruning 2 events would exceed
        # the cost of storing them; prune only matters at scale.
        pm = _make_pm()
        old_dt = datetime_v240_scheduling.now(UTC) - timedelta(days=95)
        fresh_dt = datetime_v240_scheduling.now(UTC)
        pm.record_clean_event(old_dt)
        pm.record_clean_event(fresh_dt)
        total = sum(len(v) for v in pm._clean_events.values())
        # Both events remain — threshold not reached
        assert total == 2, "Below-threshold: both events kept (P5 change)"

    def test_events_within_90_days_kept(self):
        pm = _make_pm()
        dt = datetime_v240_scheduling.now(UTC) - timedelta(days=89)
        pm.record_clean_event(dt)
        pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        total = sum(len(v) for v in pm._clean_events.values())
        assert total == 2


class TestPresenceWindows:

    def test_empty_when_no_events(self):
        pm = _make_pm()
        assert pm.presence_windows() == {}

    def test_empty_when_fewer_than_5_events(self):
        pm = _make_pm()
        dt = datetime_v240_scheduling.now(UTC)
        for _ in range(4):
            pm.record_clean_event(dt)
        assert pm.presence_windows() == {}

    def test_returns_dict_with_5_events(self):
        pm = _make_pm()
        dt = datetime_v240_scheduling.now(UTC)
        for _ in range(5):
            pm.record_clean_event(dt)
        windows = pm.presence_windows()
        assert isinstance(windows, dict)
        assert len(windows) >= 1

    def test_slots_are_weekday_hour_tuples(self):
        pm = _make_pm()
        for i in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        windows = pm.presence_windows()
        for key in windows:
            assert isinstance(key, tuple)
            wd, hr = key
            assert 0 <= wd <= 6
            assert 0 <= hr <= 23

    def test_scores_are_between_0_and_1(self):
        pm = _make_pm()
        for _ in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        windows = pm.presence_windows()
        for score in windows.values():
            assert 0.0 <= score <= 1.0

    def test_empty_when_no_person_ids(self):
        pm = _make_pm(person_ids=[])
        for _ in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        assert pm.presence_windows() == {}


class TestPreferredWindow:

    def test_none_when_no_history(self):
        pm = _make_pm()
        assert pm.preferred_window() is None

    def test_none_when_insufficient_events(self):
        pm = _make_pm()
        for _ in range(4):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        assert pm.preferred_window() is None

    def test_returns_weekday_hour_tuple(self):
        pm = _make_pm()
        for _ in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC))
        result = pm.preferred_window()
        if result is not None:
            assert isinstance(result, tuple)
            wd, hr = result
            assert 0 <= wd <= 6
            assert 0 <= hr <= 23

    def test_filters_to_today_weekday(self):
        """preferred_window must only consider today's weekday.

        TODAY IN HOME ASSISTANT'S TIME ZONE, as the code reads it
        (dt_util.now(), R2), and the events in it too. The machine's own
        clock and a UTC timestamp disagree on the date for part of every
        day wherever the local date is not UTC's, and the test failed
        there (reported by @JoshHobbs, #213).
        """
        pm = _make_pm()
        now = dt_util.now()
        today = now.weekday()
        # Record 5 events today, at 10:00 local
        for _ in range(5):
            pm.record_clean_event(now.replace(hour=10, minute=0))
        result = pm.preferred_window()
        if result is not None:
            assert result[0] == today


class TestRoombaOptimalCleanWindow:

    def _make_sensor(self, pm=None):
        from custom_components.roomba_plus.sensor import RoombaOptimalCleanWindow
        roomba = robot_mock()
        roomba.master_state = {"state": {"reported": {}}}
        entry = MagicMock()
        entry.runtime_data.presence_manager = pm
        entry.runtime_data.blid = "BLID"
        roomba.address = "192.0.2.10"
        sensor = object.__new__(RoombaOptimalCleanWindow)
        sensor.vacuum = roomba
        sensor.vacuum_state = {}
        sensor._config_entry = entry
        sensor._attr_unique_id = "test_optimal"
        return sensor

    def test_native_value_none_when_no_pm(self):
        sensor = self._make_sensor(pm=None)
        assert sensor.native_value is None

    def test_native_value_none_when_no_history(self):
        pm = _make_pm()
        sensor = self._make_sensor(pm=pm)
        assert sensor.native_value is None

    def test_native_value_is_datetime_when_window_available(self):
        pm = _make_pm()
        for _ in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC).replace(hour=10))
        sensor = self._make_sensor(pm=pm)
        val = sensor.native_value
        if val is not None:
            import datetime as _dt
            assert isinstance(val, _dt.datetime)

    def test_extra_attrs_empty_when_no_pm(self):
        sensor = self._make_sensor(pm=None)
        assert sensor.extra_state_attributes == {}

    def test_extra_attrs_has_windows_key(self):
        pm = _make_pm()
        for _ in range(5):
            pm.record_clean_event(datetime_v240_scheduling.now(UTC).replace(hour=10))
        sensor = self._make_sensor(pm=pm)
        attrs = sensor.extra_state_attributes
        assert "windows" in attrs
        assert "preferred_slot" in attrs

    def test_new_state_filter_always_false(self):
        sensor = self._make_sensor(pm=None)
        assert sensor.new_state_filter({"cleanMissionStatus": {}}) is False


class TestDaySummaryDirtDensity:

    def test_dirt_density_field_defaults_none(self):
        from custom_components.roomba_plus.mission_store import DaySummary
        from datetime import date
        s = DaySummary(date=date.today(), total=1, completed=1, stuck=0,
                       area_sqft=100.0, result="completed")
        assert s.dirt_density is None

    def test_dirt_density_can_be_set(self):
        from custom_components.roomba_plus.mission_store import DaySummary
        from datetime import date
        s = DaySummary(date=date.today(), total=1, completed=1, stuck=0,
                       area_sqft=100.0, result="completed", dirt_density=1.23)
        assert s.dirt_density == 1.23


class TestTotalEnergyConsumed:

    def test_sensor_description_exists(self):
        from custom_components.roomba_plus.sensor import SENSORS
        keys = [s.key for s in SENSORS]
        assert "total_energy_consumed" in keys

    def test_sensor_device_class_is_energy(self):
        from custom_components.roomba_plus.sensor import SENSORS
        from homeassistant.components.sensor import SensorDeviceClass
        desc = next(s for s in SENSORS if s.key == "total_energy_consumed")
        assert desc.device_class == SensorDeviceClass.ENERGY

    def test_energy_formula_no_profile(self):
        """Falls back to 14.8V when robot_profile is None (non-9-series)."""
        from custom_components.roomba_plus.sensor import SENSORS
        desc = next(s for s in SENSORS if s.key == "total_energy_consumed")
        entity = MagicMock()
        entity.battery_stats = {"estCap": 2500, "nLithChrg": 100}
        entity._config_entry.runtime_data.robot_profile = None
        entity._config_entry.runtime_data.robot_profile_store = RobotProfileStore()
        entity.hass = None  # no save task for the rise from the empty floor
        # 2500 mAh × 14.8 V × 100 cycles = 3.7 kWh
        result = desc.value_fn(entity)
        assert result is not None
        assert abs(result - 3.7) < 0.01

    def test_energy_formula_9series_liion_scale(self):
        """9-series Li-ion: raw estCap ÷ 3.73 before energy calculation."""
        from custom_components.roomba_plus.sensor import _total_energy_consumed_kwh
        from custom_components.roomba_plus.const import ROBOT_PROFILES
        entity = MagicMock()
        # raw estCap 12311 ÷ 3.73 ≈ 3300 mAh; × 14.4V × 1 cycle
        entity.battery_stats = {
            "estCap": 12311,
            "nLithChrg": 1,
            "nNimhChrg": 0,
        }
        entity._config_entry.runtime_data.robot_profile = ROBOT_PROFILES["9"]
        entity._config_entry.runtime_data.robot_profile_store = RobotProfileStore()
        entity.hass = None  # no save task for the rise from the empty floor
        result = _total_energy_consumed_kwh(entity)
        assert result is not None
        # 3300 mAh × 14.4V × 1 cycle / 1_000_000 ≈ 0.0475 kWh
        assert abs(result - round(3300 * 14.4 * 1 / 1_000_000, 3)) < 0.002

    def test_energy_formula_9series_nimh_aftermarket(self):
        """9-series NiMH aftermarket: raw estCap ÷ 1.87."""
        from custom_components.roomba_plus.sensor import _total_energy_consumed_kwh
        from custom_components.roomba_plus.const import ROBOT_PROFILES
        entity = MagicMock()
        # raw ≈ 3300 × 1.87 = 6171 for NiMH pack
        entity.battery_stats = {
            "estCap": 6171,
            "nLithChrg": 0,
            "nNimhChrg": 1,
        }
        entity._config_entry.runtime_data.robot_profile = ROBOT_PROFILES["9"]
        entity._config_entry.runtime_data.robot_profile_store = RobotProfileStore()
        entity.hass = None  # no save task for the rise from the empty floor
        result = _total_energy_consumed_kwh(entity)
        assert result is not None
        # 3300 mAh × 14.4V × 1 cycle / 1_000_000
        assert abs(result - round(3300 * 14.4 * 1 / 1_000_000, 3)) < 0.005

    def test_energy_formula_9series_nimh_after_battery_swap(self):
        """NiMH detection must work even when nLithChrg > 0 from the OEM period.

        When a user replaces OEM Li-ion with NiMH aftermarket, nLithChrg stays
        at the OEM cycle count (lifetime counter, never resets). The old check
        'nNimhChrg > 0 and nLithChrg == 0' always evaluated to False in this
        case, silently applying the Li-ion scale.  Fixed in v2.5.0: use NiMH
        scale whenever nNimhChrg > 0, regardless of nLithChrg.
        """
        from custom_components.roomba_plus.sensor import _total_energy_consumed_kwh
        from custom_components.roomba_plus.const import ROBOT_PROFILES
        entity = MagicMock()
        # OEM had 163 Li-ion cycles; user then installed NiMH (1 cycle so far)
        entity.battery_stats = {
            "estCap": 6171,       # raw ≈ 3300 × 1.87 (NiMH new pack)
            "nLithChrg": 163,     # OEM period — still > 0 after swap
            "nNimhChrg": 1,       # first NiMH cycle
        }
        entity._config_entry.runtime_data.robot_profile = ROBOT_PROFILES["9"]
        entity._config_entry.runtime_data.robot_profile_store = RobotProfileStore()
        entity.hass = None  # no save task for the rise from the empty floor
        result = _total_energy_consumed_kwh(entity)
        assert result is not None
        # Must use NiMH scale (÷ 1.87), not Li-ion (÷ 3.73)
        # 3300 mAh × 14.4V × 1 cycle / 1_000_000
        assert abs(result - round(3300 * 14.4 * 1 / 1_000_000, 3)) < 0.005

    def test_energy_never_decreases_below_high_water_mark(self):
        from custom_components.roomba_plus.sensor import _total_energy_consumed_kwh
        entity = MagicMock()
        entity.battery_stats = {"estCap": 2500, "nLithChrg": 10}
        entity._config_entry.runtime_data.robot_profile = None
        store = RobotProfileStore()
        store.lifetime_energy_kwh_high_water = 5.0
        entity._config_entry.runtime_data.robot_profile_store = store
        # 2500 mAh × 14.8 V × 10 cycles / 1_000_000 = 0.37 kWh, below the
        # stored high-water mark.
        result = _total_energy_consumed_kwh(entity)
        assert result == 5.0
        assert store.lifetime_energy_kwh_high_water == 5.0

    def test_energy_floor_advances_on_rise_so_later_dip_is_clamped(self):
        """Post-mission charge cycle raises the value; estCap then re-settles lower."""
        from custom_components.roomba_plus.sensor import _total_energy_consumed_kwh
        entity = MagicMock()
        entity._config_entry.runtime_data.robot_profile = None
        store = RobotProfileStore()
        store.async_save = MagicMock(return_value=None)
        entity._config_entry.runtime_data.robot_profile_store = store

        # Floor after mission end: 3000 mAh x 14.8 V x 100 cycles.
        mission_end = round(3000 * 14.8 * 100 / 1_000_000, 3)
        store.update_energy_high_water(mission_end)

        # Charge cycle +1: raw value rises above the floor.
        entity.battery_stats = {"estCap": 3000, "nLithChrg": 101}
        risen = _total_energy_consumed_kwh(entity)
        assert risen > mission_end
        # On the entry since 4.5.0, so an unload waits for the save.
        entity._config_entry.async_create_task.assert_called_once()
        store.async_save.assert_called_once_with(
            entity.hass, entity._config_entry.entry_id
        )
        assert store.lifetime_energy_kwh_high_water == risen

        # estCap re-settles: raw falls, still above the mission-end value.
        entity.battery_stats = {"estCap": 2950, "nLithChrg": 101}
        entity.hass.async_create_task.reset_mock()
        settled = _total_energy_consumed_kwh(entity)
        assert settled == risen
        entity.hass.async_create_task.assert_not_called()

    def test_returns_none_when_no_cycles(self):
        from custom_components.roomba_plus.sensor import SENSORS
        desc = next(s for s in SENSORS if s.key == "total_energy_consumed")
        entity = MagicMock()
        entity.battery_stats = {"estCap": 2500}   # no nLithChrg
        entity._config_entry.runtime_data.robot_profile = None
        assert desc.value_fn(entity) is None

    def test_filter_passes_when_estcap_present(self):
        """Filter passes for any robot with estCap regardless of batteryType."""
        from custom_components.roomba_plus.sensor import SENSORS
        desc = next(s for s in SENSORS if s.key == "total_energy_consumed")
        # batteryType is a part number, not "nimh" — filter must pass
        state = {"bbchg3": {"estCap": 2500}, "batteryType": "F12432712"}
        assert desc.filter_fn(state)

    def test_filter_blocks_when_estcap_absent(self):
        from custom_components.roomba_plus.sensor import SENSORS
        desc = next(s for s in SENSORS if s.key == "total_energy_consumed")
        assert not desc.filter_fn({"bbchg3": {}})


class TestRecordCleanEventWiring:

    def test_callbacks_py_calls_record_clean_event(self):
        """callbacks.py must invoke presence_manager.record_clean_event() at mission start.

        Without this wire, _clean_events is never populated and presence_windows()
        always returns {}, making optimal_clean_window permanently None.
        """
        import inspect
        from custom_components.roomba_plus import callbacks
        src = inspect.getsource(callbacks)
        assert 'record_clean_event' in src, (
            "callbacks.py must call presence_manager.record_clean_event() at mission start. "
            "Without this, F12a presence_windows() is never populated."
        )

    def test_a_mission_start_records_a_clean_event_at_its_start_time(self):
        """Drives a mission start and checks the presence manager hears it.

        Replaces a check that measured, in characters, how far apart two
        strings stood in callbacks.py. It had to be widened four times for
        renames that changed no behaviour, and would have passed with the call
        moved anywhere within reach.
        """
        import datetime
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.callbacks import _handle_mission_start, _MissionState
        from tests.test_callbacks import _make_callback_env

        hass, entry, _, _ = _make_callback_env()
        pm = MagicMock()
        entry.runtime_data.presence_manager = pm
        entry.runtime_data.demand_triggered_ts = None
        entry.options = {}
        mission = {"phase": "run", "initiator": "schedule", "cycle": "clean", "mssnStrtTm": 1700000000}
        _handle_mission_start(
            _MissionState(), hass, entry,
            phase="run", reported={"cleanMissionStatus": mission, "bbrun": {"nStuck": 0}},
            mission=mission, candidate_cycle="clean", candidate_mission_start_ts=1700000000,
        )
        pm.record_clean_event.assert_called_once_with(
            datetime.datetime.fromtimestamp(1700000000, tz=datetime.timezone.utc)
        )


class TestCleanEventsInit:
    def test_clean_events_present_immediately_after_init(self):
        """_clean_events must exist on a fresh instance without calling any method."""
        mgr = _make_manager_v250_presence()
        assert hasattr(mgr, "_clean_events"), "_clean_events should be set in __init__"
        assert isinstance(mgr._clean_events, defaultdict)

    def test_clean_events_empty_on_fresh_instance(self):
        mgr = _make_manager_v250_presence()
        assert len(mgr._clean_events) == 0

    def test_presence_windows_works_without_prior_record_call(self):
        """presence_windows must not raise when called before any records added."""
        mgr = _make_manager_v250_presence()
        result = mgr.presence_windows()
        assert result == {}

    def test_preferred_window_works_without_prior_record_call(self):
        mgr = _make_manager_v250_presence()
        result = mgr.preferred_window()
        assert result is None


class TestPreferredWindowTimezone:
    def test_preferred_window_uses_ha_timezone(self):
        """preferred_window should use dt_util.now() weekday, not datetime_v250_presence.now()."""
        mgr = _make_manager_v250_presence()

        # Seed 6 events on a recent Monday at 10:00 UTC so recent_count > 0
        monday_utc = _recent_monday()
        assert monday_utc.weekday() == 0, "Fixture must be a Monday"
        for _ in range(6):
            mgr.record_clean_event(monday_utc)

        # Mock dt_util.now() to return that same Monday
        with patch(
            "custom_components.roomba_plus.presence_manager.dt_util.now",
            return_value=monday_utc,
        ):
            result = mgr.preferred_window()

        assert result is not None
        weekday, hour = result
        assert weekday == 0, "Should be Monday (weekday=0)"

    def test_preferred_window_no_results_for_different_day(self):
        """Events recorded on Monday should not appear for Tuesday."""
        mgr = _make_manager_v250_presence()

        monday_utc = _recent_monday()
        for _ in range(6):
            mgr.record_clean_event(monday_utc)

        # Mock dt_util.now() to return Tuesday (day after the Monday)
        mock_tuesday = monday_utc + timedelta(days=1)
        with patch(
            "custom_components.roomba_plus.presence_manager.dt_util.now",
            return_value=mock_tuesday,
        ):
            result = mgr.preferred_window()

        # Tuesday has no events, so result should be None
        assert result is None


class TestRecordCleanEventPrune:
    def test_prune_not_triggered_below_threshold(self):
        """Below 500 total events, prune loop should not run."""
        mgr = _make_manager_v250_presence()

        # Add 10 old events (older than 90 days)
        old_dt = datetime_v250_presence(2020, 1, 1, 10, 0, tzinfo=UTC)
        for _ in range(10):
            mgr.record_clean_event(old_dt)

        # Total is 10 — well below 500. Old events must NOT be pruned.
        total = sum(len(v) for v in mgr._clean_events.values())
        assert total == 10, "Should have 10 events — prune threshold not reached"

    def test_prune_triggered_above_threshold(self):
        """Above 500 total events, old events (> 90 days) must be pruned."""
        mgr = _make_manager_v250_presence()

        # Fill up to 501 events, half old, half recent
        old_dt = datetime_v250_presence(2020, 1, 1, 10, 0, tzinfo=UTC)
        recent_dt = datetime_v250_presence(2026, 5, 1, 10, 0, tzinfo=UTC)

        # 250 old events across different slots
        for i in range(250):
            slot_dt = old_dt.replace(hour=i % 24)
            mgr._clean_events[(i % 7, i % 24)].append(slot_dt)

        # 251 recent events to push over 500
        for i in range(251):
            slot_dt = recent_dt.replace(hour=i % 24)
            mgr._clean_events[(i % 7, i % 24)].append(slot_dt)

        assert sum(len(v) for v in mgr._clean_events.values()) == 501

        # Trigger via record_clean_event (total=501 > 500 triggers prune)
        with patch(
            "custom_components.roomba_plus.presence_manager.dt_util.utcnow",
            return_value=datetime_v250_presence(2026, 6, 1, 12, 0, tzinfo=UTC),
        ):
            mgr.record_clean_event(recent_dt)

        # Old events should have been pruned; recent ones preserved (plus the new one)
        remaining = sum(len(v) for v in mgr._clean_events.values())
        assert remaining <= 252, f"Expected at most 252 recent events, got {remaining}"
        assert remaining >= 251, "Recent events must be preserved"


class TestPresenceWindowsALG1:

    def _make_manager(self, person_ids: list[str], states: dict[str, str]):
        """Build a PresenceManager with mocked hass.states."""
        from custom_components.roomba_plus.presence_manager import PresenceManager
        from custom_components.roomba_plus.const import CONF_PRESENCE_ENTITIES

        entry = MagicMock()
        entry.options = {CONF_PRESENCE_ENTITIES: person_ids}
        entry.runtime_data = MagicMock()

        hass = MagicMock()
        hass.states.get = lambda eid: (
            MagicMock(state=states.get(eid, "home")) if eid in states else None
        )
        return PresenceManager(hass, entry)

    def test_record_clean_event_stores_tuple(self):
        """record_clean_event stores (datetime_v260_learning, was_all_away) tuples."""
        from custom_components.roomba_plus.presence_manager import PresenceManager
        pm = self._make_manager(["person.alice"], {"person.alice": "not_home"})
        dt = _utcnow()
        pm.record_clean_event(dt)
        all_events = [item for items in pm._clean_events.values() for item in items]
        assert len(all_events) == 1
        item = all_events[0]
        assert isinstance(item, tuple)
        assert isinstance(item[0], datetime_v260_learning)
        assert item[1] is True  # person was away

    def test_record_clean_event_away_false_when_home(self):
        """was_all_away=False when a person is home."""
        pm = self._make_manager(["person.alice"], {"person.alice": "home"})
        pm.record_clean_event(_utcnow())
        events = [i for items in pm._clean_events.values() for i in items]
        assert events[0][1] is False

    def test_presence_windows_scores_away_fraction(self):
        """presence_windows returns away_count/total_count per slot."""
        pm = self._make_manager(["person.alice"], {"person.alice": "not_home"})
        # Seed 5 events: 3 away, 2 home — all in same slot
        now = _utcnow()
        slot_dt = now.replace(hour=9)
        from homeassistant.util import dt as dt_util
        with patch("custom_components.roomba_plus.presence_manager.dt_util") as mock_dt:
            mock_dt.utcnow.return_value = now
            mock_dt.as_local.return_value = slot_dt
            mock_dt.now.return_value = now
            for away in [True, True, True, False, False]:
                pm._clean_events[(slot_dt.weekday(), 9)].append((slot_dt, away))

        with patch("custom_components.roomba_plus.presence_manager.dt_util") as mock_dt:
            mock_dt.utcnow.return_value = now
            windows = pm.presence_windows()

        # Should have one slot with score 3/5 = 0.6
        assert len(windows) == 1
        score = list(windows.values())[0]
        assert abs(score - 0.6) < 0.01

    def test_presence_windows_slot_with_fewer_than_3_excluded(self):
        """Slots with < 3 recent events are excluded from windows."""
        pm = self._make_manager(["person.alice"], {"person.alice": "not_home"})
        now = _utcnow()
        # Only 2 events — should be excluded
        slot_dt = now.replace(hour=10)
        for _ in range(2):
            pm._clean_events[(slot_dt.weekday(), 10)].append((slot_dt, True))

        with patch("custom_components.roomba_plus.presence_manager.dt_util") as mock_dt:
            mock_dt.utcnow.return_value = now
            windows = pm.presence_windows()

        assert windows == {}

    def test_presence_windows_empty_below_5_total(self):
        """Returns {} when fewer than 5 total events recorded."""
        pm = self._make_manager(["person.alice"], {"person.alice": "not_home"})
        now = _utcnow()
        for _ in range(4):
            pm._clean_events[(0, 9)].append((_utcnow(), True))
        with patch("custom_components.roomba_plus.presence_manager.dt_util") as mock_dt:
            mock_dt.utcnow.return_value = now
            result = pm.presence_windows()
        assert result == {}


class TestWindowIsToday:

    def test_window_is_today_true(self):
        """window_is_today returns True when preferred_window is today."""
        from custom_components.roomba_plus.presence_manager import PresenceManager
        pm = MagicMock(spec=PresenceManager)
        today = datetime_v260_learning.now().weekday()
        pm.preferred_window.return_value = (today, 10)
        pm.window_is_today = PresenceManager.window_is_today.fget(pm)
        with patch(
            "custom_components.roomba_plus.presence_manager.dt_util"
        ) as mock_dt:
            mock_dt.now.return_value = MagicMock(weekday=lambda: today)
            result = PresenceManager.window_is_today.fget(pm)
        assert result is True

    def test_window_is_today_false_when_none(self):
        """window_is_today returns False when no preferred window."""
        from custom_components.roomba_plus.presence_manager import PresenceManager
        pm = MagicMock(spec=PresenceManager)
        pm.preferred_window.return_value = None
        result = PresenceManager.window_is_today.fget(pm)
        assert result is False


class TestGateBlocked:

    def _make_dtm(self, options: dict, state_overrides: dict | None = None):
        from custom_components.roomba_plus.dirt_threshold_manager import DirtThresholdManager
        entry = MagicMock()
        entry.options = {"demand_cleaning_enabled": True, **options}
        data = MagicMock()
        reported = {"cleanMissionStatus": {"cycle": "none"}, **(state_overrides or {})}
        data.roomba_reported_state.return_value = reported
        data.presence_manager = None
        data.blocking_manager = None
        entry.runtime_data = data
        dtm = DirtThresholdManager.__new__(DirtThresholdManager)
        dtm._entry = entry
        dtm._hass = MagicMock()
        return dtm

    def test_gate_blocked_false_when_all_clear(self):
        dtm = self._make_dtm({})
        blocked, reason = dtm.gate_blocked()
        assert blocked is False
        assert reason == ""

    def test_gate_blocked_true_when_disabled(self):
        dtm = self._make_dtm({})
        dtm._entry.options["demand_cleaning_enabled"] = False
        blocked, reason = dtm.gate_blocked()
        assert blocked is True
        assert reason == "demand_cleaning_disabled"

    def test_gate_blocked_true_when_robot_busy(self):
        dtm = self._make_dtm(
            {},
            {"cleanMissionStatus": {"cycle": "quick"}}
        )
        blocked, reason = dtm.gate_blocked()
        assert blocked is True
        assert "robot_busy" in reason

    def test_gate_blocked_true_when_a_blocking_sensor_is_on(self):
        """4.5.0: only a QUEUED start blocked. With the behaviour "abort"
        nothing is ever queued, so an active sensor let demand cleaning
        start the robot."""
        dtm = self._make_dtm({})
        dtm._entry.runtime_data.blocking_manager = MagicMock()
        dtm._entry.runtime_data.blocking_manager.is_queued = False
        dtm._entry.runtime_data.blocking_manager.blocking_entities = ["binary_sensor.door"]
        blocked, reason = dtm.gate_blocked()
        assert blocked is True
        assert reason == "blocking_sensor_active"

    def test_gate_blocked_true_when_blocking_manager_queued(self):
        dtm = self._make_dtm({})
        dtm._entry.runtime_data.blocking_manager = MagicMock()
        dtm._entry.runtime_data.blocking_manager.blocking_entities = []
        dtm._entry.runtime_data.blocking_manager.is_queued = True
        blocked, reason = dtm.gate_blocked()
        assert blocked is True
        assert reason == "blocking_sensor_queued"


class TestPresenceUnavailable:
    """PM: unavailable/unknown person entities treated as 'might be home'."""

    def _all_away(self, states: dict) -> bool:
        from custom_components.roomba_plus.presence_manager import (
            _HOME_STATES, _PRESENCE_UNUSABLE
        )
        return all(
            (st := states.get(eid)) is not None
            and st not in _PRESENCE_UNUSABLE
            and st not in _HOME_STATES
            for eid in states
        )

    def test_away_state_triggers_all_away(self):
        assert self._all_away({"person.alice": "away"}) is True

    def test_home_state_blocks_all_away(self):
        assert self._all_away({"person.alice": "home"}) is False

    def test_unavailable_state_blocks_all_away(self):
        """unavailable → might be home → NOT all_away."""
        assert self._all_away({"person.alice": "unavailable"}) is False

    def test_unknown_state_blocks_all_away(self):
        """unknown → might be home → NOT all_away."""
        assert self._all_away({"person.alice": "unknown"}) is False

    def test_mixed_away_and_unavailable_blocks(self):
        """One away + one unavailable → NOT all_away (safe default)."""
        assert self._all_away({
            "person.alice": "away",
            "person.bob": "unavailable",
        }) is False


class TestTheCleanDelayIsHonoured:
    """`CONF_CLEAN_DELAY_MIN` existed as an option, was offered in the
    dialog, was stored -- and no code read it.

    The two delays answer different questions: the away delay waits to
    be sure everyone has really gone (somebody walking to the postbox
    should not start a mission), and this one waits before cleaning,
    because a car still on the drive is not a reason to send the robot
    out. Somebody who set both got only the first.
    """

    def _manager(self, clean_delay):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.presence_manager import PresenceManager

        manager = PresenceManager(MagicMock(), MagicMock())
        entry = MagicMock()
        entry.options = {
            "clean_delay_min": clean_delay,
            "presence_mode": "away_only",
        }
        entry.runtime_data = SimpleNamespace(roomba=MagicMock())
        manager._entry = entry
        manager._hass = MagicMock()
        manager._away_task = None
        manager._managed_hold = False
        manager._did_unfreeze = False
        manager._set_sched_hold = AsyncMock()
        return manager

    @pytest.mark.asyncio
    async def test_the_configured_minutes_are_waited(self):
        from unittest.mock import AsyncMock, patch

        manager = self._manager(15)
        with patch(
            "custom_components.roomba_plus.presence_manager.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            await manager._away_delay(0)

        assert (15 * 60) in [call.args[0] for call in sleep.await_args_list]

    @pytest.mark.asyncio
    async def test_zero_waits_only_once(self):
        """The away delay still runs; the clean delay simply adds
        nothing when it is not configured."""
        from unittest.mock import AsyncMock, patch

        manager = self._manager(0)
        with patch(
            "custom_components.roomba_plus.presence_manager.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            await manager._away_delay(0)

        assert sleep.await_count == 1

    @pytest.mark.asyncio
    async def test_an_arrival_during_the_clean_delay_stops_it(self):
        """Cleaning must not start after somebody came home."""
        import asyncio
        from unittest.mock import AsyncMock, patch

        manager = self._manager(15)
        with patch(
            "custom_components.roomba_plus.presence_manager.asyncio.sleep",
            new_callable=AsyncMock,
            side_effect=[None, asyncio.CancelledError()],
        ):
            await manager._away_delay(0)

        manager._set_sched_hold.assert_not_awaited()


class TestPrimePausesSchedulesInsteadOfHolding:
    """`schedHold` is Classic's way of holding a schedule without
    changing it. A Prime robot carries the field, accepts a write, reads
    it back changed, **and runs anyway** — APK research 10 found it
    appears once in the Prime app, with no serialisation annotation and
    no consumer across 3801 classes. Inherited plumbing, not a control.

    What Prime offers instead is `enabled` per schedule, which the app
    itself uses.
    """

    def _manager(self, schedules):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.presence_manager import PresenceManager

        mgr = PresenceManager(MagicMock(), MagicMock())
        robot = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.runtime_data = SimpleNamespace(
            prime_robot=robot, prime_rest=robot, prime_household_id="HH"
        )
        mgr._entry = entry
        mgr._hass = MagicMock()
        mgr._set_sched_hold = AsyncMock()
        return mgr, robot, schedules

    def _schedule(self, sid, enabled=True, deleted=False):
        """The library's own schedule, frozen as it is in the field: the
        namespaces these tests used took the assignment that raised there."""
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        return HouseholdSchedule.from_json({"schedule_id": sid, "options": {
            "enabled": enabled, "deleted": deleted, "frequency": "WEEKLY",
            "start": {"day": [1], "hour": 9, "min": 0},
        }})

    async def _pause(self, mgr, schedules, paused):
        from unittest.mock import AsyncMock, patch

        # The import is local inside the method, so the patch has to sit
        # on the module it comes FROM, not on presence_manager.
        with patch(
            "custom_components.roomba_plus.prime_schedule_switch."
            "async_read_schedule_containers",
            AsyncMock(return_value=[("C1", schedules)]),
        ):
            await mgr._set_schedules_paused(paused)

    @staticmethod
    def _written(robot):
        return {s.schedule_id: s.options.enabled for s in robot.update_schedules.await_args.args[2]}

    @pytest.mark.asyncio
    async def test_pausing_disables_an_enabled_schedule(self):
        schedules = [self._schedule("S1")]
        mgr, robot, _ = self._manager(schedules)

        await self._pause(mgr, schedules, True)

        assert self._written(robot) == {"S1": False}
        robot.update_schedules.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_resuming_re_enables_only_what_we_paused(self):
        """Turning everything back on would enable a schedule the user
        had deliberately switched off before leaving — the robot would
        run on a day they had opted out of, and nothing in Home
        Assistant would explain why."""
        mgr, robot, _ = self._manager([])

        await self._pause(mgr, [self._schedule("S1"), self._schedule("S2", enabled=False)], True)
        await self._pause(mgr, [self._schedule("S1", enabled=False), self._schedule("S2", enabled=False)], False)

        assert self._written(robot) == {"S1": True, "S2": False}

    @pytest.mark.asyncio
    async def test_a_deleted_schedule_is_left_alone(self):
        deleted = self._schedule("S1", deleted=True)
        mgr, robot, _ = self._manager([deleted])

        await self._pause(mgr, [deleted], True)

        robot.update_schedules.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_it_writes_under_the_container_lock(self):
        """Review 4.9.0b1, S13: a switch or an action writing the same
        container meanwhile was undone by a write from the earlier read."""
        from custom_components.roomba_plus.prime_schedule_switch import _container_lock

        mgr, robot, _ = self._manager([])
        seen = []
        robot.update_schedules.side_effect = lambda *_a: seen.append(_container_lock("e1", "C1").locked())

        await self._pause(mgr, [self._schedule("S1")], True)

        assert seen == [True]

    @pytest.mark.asyncio
    async def test_a_classic_robot_still_uses_sched_hold(self):
        """The field works there, and a paused Classic schedule still
        looks scheduled in the app — which a disabled Prime one does
        not."""
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.presence_manager import PresenceManager

        mgr = PresenceManager(MagicMock(), MagicMock())
        entry = MagicMock()
        entry.runtime_data = SimpleNamespace(prime_robot=None, prime_rest=None)
        mgr._entry = entry
        mgr._set_sched_hold = AsyncMock()

        await PresenceManager._set_schedules_paused(mgr, True)

        mgr._set_sched_hold.assert_awaited_once_with(True)


class TestPresenceOnPrimeDoesNotReachForALocalRobot:
    """`_set_schedules_paused` branches on `prime_robot` correctly and
    never touches `data.roomba` on a Prime entry. `_handle_someone_home`
    did not: it read `data.roomba.master_state` to decide whether to
    re-freeze, before the branch that would have protected it.

    `data.roomba` is None on every CLOUD_ONLY entry by design, so a Prime
    user with presence scheduling on got an AttributeError the first
    time somebody came home.

    Found by mypy. No test built a Prime entry with presence enabled,
    and the field question about presence on Prime had been open in the
    tester notes for a week with no answer.
    """

    @staticmethod
    def _manager(did_unfreeze):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.presence_manager import (
            PresenceManager,
        )

        manager = PresenceManager(MagicMock(), MagicMock())
        manager._hass = MagicMock()
        manager._away_task = None
        manager._did_unfreeze = did_unfreeze
        manager._managed_hold = False
        manager._entry = SimpleNamespace(
            runtime_data=SimpleNamespace(roomba=None, prime_robot=object())
        )
        manager._set_schedules_paused = AsyncMock()
        return manager

    @pytest.mark.asyncio
    async def test_a_prime_entry_does_not_raise(self):
        manager = self._manager(did_unfreeze=False)

        await manager._handle_someone_home()

        manager._set_schedules_paused.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_it_still_refreezes_what_it_unfroze(self):
        """The ownership check `schedHold` provides on Classic —
        without a shadow field to read."""
        manager = self._manager(did_unfreeze=True)

        await manager._handle_someone_home()

        manager._set_schedules_paused.assert_awaited_once_with(True)
        assert manager._did_unfreeze is False


# ── formerly tests/test_coverage_mid_gaps.py ────────────────────────────────────
#
# Mid-sized coverage gaps — quality scale, test-coverage (Silver).
#
# Error branches and fallbacks: bad cloud values, missing fields, foreign
# entities. Each test pins what the branch protects against.

def _presence(hass, options):
    from custom_components.roomba_plus.presence_manager import PresenceManager

    entry = MagicMock()
    entry.options = options
    entry_tasks_via_hass(entry, hass)
    return PresenceManager(hass, entry)


class TestPresenceManagerFlow:

    @pytest.mark.asyncio
    async def test_a_tracked_persons_change_triggers_an_evaluation(self, hass):
        from custom_components.roomba_plus.const import CONF_PRESENCE_ENTITIES

        pm = _presence(hass, {CONF_PRESENCE_ENTITIES: ["person.anna"]})
        pm._evaluate_presence = AsyncMock()
        pm.start()
        await hass.async_block_till_done()
        pm._evaluate_presence.reset_mock()

        hass.states.async_set("person.anna", "not_home")
        hass.states.async_set("person.other", "home")   # not tracked
        await hass.async_block_till_done()

        assert pm._evaluate_presence.await_count == 1
        pm.cancel()

    @pytest.mark.asyncio
    async def test_evaluation_without_tracked_people_does_nothing(self, hass):
        pm = _presence(hass, {})
        pm._handle_all_away, pm._handle_someone_home = AsyncMock(), AsyncMock()
        await pm._evaluate_presence()
        pm._handle_all_away.assert_not_awaited()
        pm._handle_someone_home.assert_not_awaited()

    @pytest.mark.parametrize("states,away", [(("not_home", "not_home"), True),
                                             (("not_home", "home"), False)])
    @pytest.mark.asyncio
    async def test_everyone_away_versus_someone_home(self, hass, states, away):
        from custom_components.roomba_plus.const import CONF_PRESENCE_ENTITIES

        pm = _presence(hass, {CONF_PRESENCE_ENTITIES: ["person.a", "person.b"]})
        hass.states.async_set("person.a", states[0])
        hass.states.async_set("person.b", states[1])
        pm._handle_all_away, pm._handle_someone_home = AsyncMock(), AsyncMock()
        await pm._evaluate_presence()
        assert pm._handle_all_away.await_count == (1 if away else 0)
        assert pm._handle_someone_home.await_count == (0 if away else 1)

    @pytest.mark.asyncio
    async def test_a_running_away_delay_is_not_started_twice(self, hass):
        import asyncio

        pm = _presence(hass, {})
        haengt = asyncio.Event()

        async def _still_waiting(_seconds):
            await haengt.wait()

        pm._away_delay = _still_waiting
        await pm._handle_all_away()
        first = pm._away_task
        await pm._handle_all_away()
        assert pm._away_task is first
        pm.cancel()

    @pytest.mark.asyncio
    async def test_a_cancelled_away_delay_ends_quietly(self, hass):
        import asyncio

        pm = _presence(hass, {})
        pm._set_schedules_paused = AsyncMock()
        task = hass.async_create_task(pm._away_delay(3600))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert task.done() and not task.cancelled(), "returns instead of propagating"
        pm._set_schedules_paused.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sched_hold_on_a_robot_without_local_state_is_skipped(self, hass):
        pm = _presence(hass, {})
        pm._entry.runtime_data.roomba = None
        await pm._set_sched_hold(True)   # must not raise

    def test_cancel_survives_a_failing_unsubscribe(self, hass):
        pm = _presence(hass, {})
        pm._cancel_listeners = [MagicMock(side_effect=RuntimeError("gone")), MagicMock()]
        pm.cancel()
        assert pm._cancel_listeners == []


class TestRobotUnreachable:
    """A write to an unreachable robot must not escape the presence tasks
    (PR #208, @mdarocha), and is tried again (4.3.6)."""

    @staticmethod
    def _fail_writes(manager):
        from roombapy import RoombaConnectionError

        manager._entry.runtime_data.roomba.set_preference = AsyncMock(
            side_effect=RoombaConnectionError("not connected")
        )

    @staticmethod
    def _timer(monkeypatch):
        """async_call_later, recorded instead of scheduled."""
        from custom_components.roomba_plus import presence_manager as pm_mod

        calls = []
        cancel = MagicMock()

        def _later(_hass, delay, action):
            calls.append((delay, action))
            return cancel

        monkeypatch.setattr(pm_mod, "async_call_later", _later)
        return calls, cancel

    @pytest.mark.asyncio
    async def test_away_delay_logs_and_keeps_flags(self, caplog, monkeypatch):
        calls, _cancel = self._timer(monkeypatch)
        manager, _hass = _make_manager({"person.alice": "not_home"}, sched_hold=True)
        self._fail_writes(manager)
        manager._away_task = object()

        await manager._away_delay(0)

        assert "robot unreachable" in caplog.text
        assert manager._away_task is None
        assert manager._did_unfreeze is False
        assert manager._managed_hold is False
        assert [delay for delay, _ in calls] == [60]

        # The next attempt retries and succeeds once the robot is back.
        roomba = manager._entry.runtime_data.roomba
        roomba.set_preference = _FakeRoomba.set_preference.__get__(roomba)
        await manager._away_delay(0)
        assert roomba.preference_calls == [("schedHold", False)]
        assert manager._did_unfreeze is True
        assert manager._failed_attempts == 0

    @pytest.mark.asyncio
    async def test_arrival_logs_and_keeps_flags(self, caplog, monkeypatch):
        self._timer(monkeypatch)
        manager, _hass = _make_manager({"person.alice": "home"})
        self._fail_writes(manager)
        manager._did_unfreeze = True

        await manager._evaluate_presence()

        assert "robot unreachable" in caplog.text
        assert manager._did_unfreeze is True
        assert manager._managed_hold is False

    @pytest.mark.asyncio
    async def test_the_retry_resumes_without_waiting_the_delays_again(
        self, monkeypatch
    ):
        """4.3.6: with everyone away all day, one missed write left the
        schedules paused until somebody came home."""
        calls, _cancel = self._timer(monkeypatch)
        manager, _hass = _make_manager({"person.alice": "not_home"}, sched_hold=True)
        self._fail_writes(manager)
        await manager._away_delay(0)
        assert manager._did_unfreeze is False

        roomba = manager._entry.runtime_data.roomba
        roomba.set_preference = _FakeRoomba.set_preference.__get__(roomba)
        sleep = AsyncMock()
        monkeypatch.setattr(
            "custom_components.roomba_plus.presence_manager.asyncio.sleep", sleep
        )
        await manager._retry()

        assert roomba.preference_calls == [("schedHold", False)]
        assert manager._did_unfreeze is True
        sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_pauses_grow_and_only_the_first_failure_warns(
        self, caplog, monkeypatch
    ):
        import logging

        calls, _cancel = self._timer(monkeypatch)
        manager, _hass = _make_manager({"person.alice": "not_home"}, sched_hold=True)
        self._fail_writes(manager)
        with caplog.at_level(logging.DEBUG):
            for _ in range(6):
                await manager._retry()

        assert [delay for delay, _ in calls] == [60, 300, 900, 1800, 1800, 1800]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    @pytest.mark.asyncio
    async def test_a_classic_robot_that_reconnects_is_tried_at_once(
        self, monkeypatch
    ):
        _calls, cancel = self._timer(monkeypatch)
        manager, hass = _make_manager({"person.alice": "not_home"}, sched_hold=True)
        hass.async_create_task = MagicMock(side_effect=lambda coro, **_kw: coro.close())
        manager._robot_unreachable("test", RuntimeError("x"))

        manager._on_connection_state("disconnected")
        hass.async_create_task.assert_not_called()

        manager._on_connection_state("connected")
        cancel.assert_called_once()
        hass.async_create_task.assert_called_once()

    def test_start_listens_for_the_reconnect(self, monkeypatch):
        monkeypatch.setattr(presence_manager, "async_track_state_change_event", MagicMock())
        manager, hass = _make_manager({"person.alice": "home"})
        hass.async_create_task = MagicMock(side_effect=lambda coro, **_kw: coro.close())
        hass.bus = MagicMock()
        roomba = manager._entry.runtime_data.roomba
        roomba.register_on_connection_state_callback = MagicMock(return_value="unsub")

        manager.start()

        roomba.register_on_connection_state_callback.assert_called_once_with(
            manager._on_connection_state
        )
        assert "unsub" in manager._cancel_listeners

    def test_cancel_stops_a_waiting_attempt(self, monkeypatch):
        _calls, cancel = self._timer(monkeypatch)
        manager, _hass = _make_manager({"person.alice": "home"})
        manager._robot_unreachable("test", RuntimeError("x"))

        manager.cancel()

        cancel.assert_called_once()
        assert manager._cancel_retry_timer is None


class TestPrimeSchedulesAfterAFailure:
    """4.3.6: the Prime path of what PR #208 fixed for Classic."""

    @staticmethod
    def _manager(read):
        from types import SimpleNamespace

        manager = PresenceManager(MagicMock(), MagicMock())
        robot = AsyncMock()
        manager._entry.entry_id = "e1"
        manager._entry.runtime_data = SimpleNamespace(
            roomba=None, prime_robot=robot, prime_rest=robot, prime_household_id="HH"
        )
        manager._entry.options = {"presence_mode": "away_only", "clean_delay_min": 0}
        manager._robot_unreachable = MagicMock()
        return manager, robot, read

    @staticmethod
    def _schedule(sid, enabled):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        return HouseholdSchedule.from_json({"schedule_id": sid, "options": {
            "enabled": enabled, "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
        }})

    @pytest.mark.asyncio
    async def test_a_fresh_manager_can_resume_and_pause(self, monkeypatch):
        """The set used to appear only after the first away cycle had
        finished, which needed the set: AttributeError on every Prime
        robot (found by @mdarocha)."""
        from custom_components.roomba_plus import prime_schedule_switch

        sched = self._schedule("s1", True)
        monkeypatch.setattr(
            prime_schedule_switch, "async_read_schedule_containers",
            AsyncMock(return_value=[("c1", [sched])]),
        )
        manager, robot, _ = self._manager(None)

        await manager._set_schedules_paused(False)
        await manager._set_schedules_paused(True)

        assert manager._paused_schedule_ids == {"s1"}
        assert robot.update_schedules.await_args.args[2][0].options.enabled is False

    @pytest.mark.asyncio
    async def test_a_pause_shows_at_once_also_when_a_later_write_fails(self, hass, monkeypatch):
        """@tmendo (#314): the next clean showed a paused schedule until
        the coordinator's next read. Two containers, the second write
        fails: the first is switched off, and that is what shows."""
        from pytest_homeassistant_custom_component.common import MockConfigEntry
        from roombapy_prime import RestConnectionError

        from custom_components.roomba_plus import prime_schedule_switch
        from custom_components.roomba_plus.prime_coordinator import PrimeScheduleCoordinator

        containers = [("c1", [self._schedule("s1", True)]), ("c2", [self._schedule("s2", True)])]
        monkeypatch.setattr(
            prime_schedule_switch, "async_read_schedule_containers",
            AsyncMock(return_value=containers),
        )
        manager, robot, _ = self._manager(None)
        robot.update_schedules.side_effect = [None, RestConnectionError("offline")]
        coordinator = PrimeScheduleCoordinator(
            hass, robot, "B", MockConfigEntry(domain="roomba_plus"))
        manager._entry.runtime_data.prime_schedule_coordinator = coordinator

        with pytest.raises(RestConnectionError):
            await manager._set_schedules_paused(True)

        assert [(cid, s.schedule_id, s.options.enabled)
                for cid, items in coordinator.data for s in items] == [
            ("c1", "s1", False), ("c2", "s2", True)]
        await coordinator.async_shutdown()

    @pytest.mark.asyncio
    async def test_a_failed_read_is_not_a_resume(self, monkeypatch):
        from custom_components.roomba_plus import prime_schedule_switch

        monkeypatch.setattr(
            prime_schedule_switch, "async_read_schedule_containers",
            AsyncMock(return_value=None),
        )
        manager, _robot, _ = self._manager(None)

        await manager._away_delay(0)

        assert manager._did_unfreeze is False
        manager._robot_unreachable.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_failed_write_keeps_what_is_to_be_resumed(self, monkeypatch):
        from roombapy_prime import RestConnectionError

        from custom_components.roomba_plus import prime_schedule_switch

        sched = self._schedule("s1", False)
        monkeypatch.setattr(
            prime_schedule_switch, "async_read_schedule_containers",
            AsyncMock(return_value=[("c1", [sched])]),
        )
        manager, robot, _ = self._manager(None)
        manager._paused_schedule_ids = {"s1"}
        robot.update_schedules.side_effect = RestConnectionError("offline")

        await manager._away_delay(0)

        assert manager._paused_schedule_ids == {"s1"}
        assert manager._did_unfreeze is False
        manager._robot_unreachable.assert_called_once()

        robot.update_schedules.side_effect = None
        await manager._away_delay(0)
        assert manager._paused_schedule_ids == set()
        assert manager._did_unfreeze is True


class TestTheAwayDelayEndsWithTheEntry:
    """4.5.0: the away delay ran on `hass` and outlived an unload, so a
    robot could be started by an integration that was gone."""

    @pytest.mark.asyncio
    async def test_an_unload_cancels_a_waiting_away_delay(self, hass):
        import asyncio

        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.presence_manager import PresenceManager

        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"}, options={"away_delay_min": 30})
        entry.add_to_hass(hass)
        pm = PresenceManager(hass, entry)
        acted = AsyncMock()
        pm._act_on_all_away = acted
        await pm._handle_all_away()
        task = pm._away_task
        await asyncio.sleep(0)
        assert not task.done()

        await entry._async_process_on_unload(hass)
        await asyncio.sleep(0)

        assert task.done()
        acted.assert_not_awaited()


class TestTheLogNamesTheRobot:
    """4.6.13: with several robots a warning has to say which one."""

    def test_no_presence_entities_names_the_robot(self, caplog):
        manager, _hass = _make_manager({}, options={"presence_entities": []})
        with caplog.at_level("WARNING"):
            manager.start()
        assert "Upstairs: PresenceManager: no presence entities configured" in caplog.text


class TestThePauseOutlivesARestart:
    """4.8.2: which Prime schedules the manager switched off was kept in
    memory only. A restart during a pause -- an update, a changed option --
    lost it, and nothing ever switched those schedules back on."""

    @staticmethod
    def _schedule(sid, enabled=True):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        return HouseholdSchedule.from_json({"schedule_id": sid, "options": {
            "enabled": enabled, "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
        }})

    async def _manager(self, hass, robot):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.presence_manager import PresenceManager

        entry = MagicMock()
        entry.entry_id = "e1"
        entry.runtime_data = SimpleNamespace(
            roomba=None, prime_robot=robot, prime_rest=robot, prime_household_id="HH"
        )
        manager = PresenceManager(hass, entry)
        await manager.async_load()
        return manager

    @staticmethod
    async def _apply(manager, schedules, paused):
        from unittest.mock import AsyncMock, patch

        with patch(
            "custom_components.roomba_plus.prime_schedule_switch.async_read_schedule_containers",
            AsyncMock(return_value=[("C1", schedules)]),
        ):
            await manager._set_schedules_paused(paused)

    @pytest.mark.asyncio
    async def test_a_new_manager_resumes_what_the_old_one_paused(self, hass):
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        before = await self._manager(hass, robot)
        before._did_unfreeze = True
        await self._apply(before, [self._schedule("S1"), self._schedule("S2", enabled=False)], True)
        assert before.holds_paused_schedules

        after = await self._manager(hass, robot)
        assert after.holds_paused_schedules
        await self._apply(after, [self._schedule("S1", enabled=False), self._schedule("S2", enabled=False)], False)
        written = {s.schedule_id: s.options.enabled for s in robot.update_schedules.await_args.args[2]}
        assert written == {"S1": True, "S2": False}
        assert not (await self._manager(hass, robot)).holds_paused_schedules, "forgotten once resumed"

    @pytest.mark.asyncio
    async def test_the_flags_come_back_too(self, hass):
        """`hold` shows the pause after a restart, and an arrival after
        a restart pauses what was resumed before it."""
        from unittest.mock import AsyncMock

        before = await self._manager(hass, AsyncMock())
        before._managed_hold, before._did_unfreeze = True, False
        await before._async_save()
        after = await self._manager(hass, AsyncMock())
        assert after.is_managed_hold is True and after._did_unfreeze is False

    @pytest.mark.asyncio
    async def test_release_switches_back_on_and_forgets(self, hass):
        """Presence scheduling switched off during a pause."""
        from unittest.mock import AsyncMock, patch

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        await self._apply(manager, [self._schedule("S1")], True)
        with patch(
            "custom_components.roomba_plus.prime_schedule_switch.async_read_schedule_containers",
            AsyncMock(return_value=[("C1", [self._schedule("S1", enabled=False)])]),
        ):
            await manager.async_release()
        assert robot.update_schedules.await_args.args[2][0].options.enabled is True
        assert not (await self._manager(hass, robot)).holds_paused_schedules

    @pytest.mark.asyncio
    async def test_a_release_that_fails_keeps_them_for_the_next_start(self, hass):
        from unittest.mock import AsyncMock, patch

        manager = await self._manager(hass, AsyncMock())
        await self._apply(manager, [self._schedule("S1")], True)
        manager._managed_hold = True
        await manager._async_save()
        with patch(
            "custom_components.roomba_plus.prime_schedule_switch.async_read_schedule_containers",
            AsyncMock(return_value=None),
        ):
            await manager.async_release()   # must not raise: a background task
        again = await self._manager(hass, AsyncMock())
        assert again.holds_paused_schedules and again.is_managed_hold




class TestReview483:
    """Review of 4.8.2 (P2, P3, P5, P7, P11 and the mutations it found
    surviving)."""

    @staticmethod
    def _schedule(sid, enabled=True, robot=None, end=None, deleted=False):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        options = {"enabled": enabled, "deleted": deleted, "frequency": "WEEKLY",
                   "start": {"day": [1], "hour": 9, "min": 0}}
        if robot:
            options["robot_id"] = robot
        if end:
            options["end"] = {"day": [1], "hour": 7, "min": 0}
        return HouseholdSchedule.from_json({"schedule_id": sid, "options": options})

    @staticmethod
    async def _manager(hass, robot, *, blid="A", options=None):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.presence_manager import PresenceManager

        entry = MagicMock()
        entry.entry_id = "e1"
        entry.options = options or {}
        entry.runtime_data = SimpleNamespace(
            roomba=None, prime_robot=robot, prime_rest=robot, prime_household_id="HH", blid=blid,
        )
        manager = PresenceManager(hass, entry)
        await manager.async_load()
        return manager

    @staticmethod
    def _reads(*reads):
        from unittest.mock import AsyncMock, patch

        return patch(
            "custom_components.roomba_plus.prime_schedule_switch.async_read_schedule_containers",
            AsyncMock(side_effect=list(reads)),
        )

    @staticmethod
    def _written(robot):
        return {s.schedule_id: s.options.enabled for s in robot.update_schedules.await_args.args[2]}

    @pytest.mark.asyncio
    async def test_quiet_hours_are_left_alone(self, hass):
        """P2: they carry an end; a pause switched them off too."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        items = [self._schedule("S1"), self._schedule("Q1", end=True)]
        with self._reads([("C1", items)], [("C1", items)]):
            await manager._set_schedules_paused(True)
        assert self._written(robot) == {"S1": False, "Q1": True}

    @pytest.mark.parametrize(("schedules", "expected"), [
        ((("A1", "A"), ("B1", "B"), ("H1", None)), {"A1": False, "B1": True, "H1": False}),
        # One robot's id, not this one's: a household of one robot whose
        # ids may not compare.
        ((("B1", "B"), ("H1", None)), {"B1": False, "H1": False}),
        # Two robots, neither this one: only the household's.
        ((("B1", "B"), ("C1", "C"), ("H1", None)), {"B1": True, "C1": True, "H1": False}),
    ])
    @pytest.mark.asyncio
    async def test_another_robots_schedules_are_its_own(self, hass, schedules, expected):
        """P3: robot A's presence paused robot B's schedules."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot, blid="a")
        items = [self._schedule(sid, robot=owner) for sid, owner in schedules]
        with self._reads([("C1", items)], [("C1", items)]):
            await manager._set_schedules_paused(True)
        assert self._written(robot) == expected

    @pytest.mark.asyncio
    async def test_the_pause_asks_the_rule_the_schedule_list_shows(self, hass, monkeypatch):
        """Card I30: the pause, the templates, GET /schedules and the
        schedule actions decide whose a schedule is by one rule."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import schedule_ownership as so

        calls = []
        real = so.schedule_owner

        def spy(schedules, blid):
            calls.append(blid)
            return real(schedules, blid)

        monkeypatch.setattr(so, "schedule_owner", spy)
        robot = AsyncMock()
        manager = await self._manager(hass, robot, blid="a")
        items = [self._schedule("A1", robot="A"), self._schedule("B1", robot="B")]
        with self._reads([("C1", items)], [("C1", items)]):
            await manager._set_schedules_paused(True)
        assert calls == ["a"]
        assert self._written(robot) == {"A1": False, "B1": True}

    @pytest.mark.asyncio
    async def test_a_schedule_deleted_during_the_pause_is_forgotten(self, hass):
        """P5: it stayed "paused" for good."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        items = [self._schedule("S1"), self._schedule("S2")]
        with self._reads([("C1", items)], [("C1", items)]):
            await manager._set_schedules_paused(True)
        left = [self._schedule("S1", enabled=False)]
        with self._reads([("C1", left)], [("C1", left)]):
            await manager._set_schedules_paused(False)
        assert not (await self._manager(hass, AsyncMock())).holds_paused_schedules

    @pytest.mark.asyncio
    async def test_a_container_made_between_the_reads_is_not_written(self, hass):
        """P11: written without its lock it could undo a change."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.presence_manager import SchedulesUnavailable

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        with self._reads([("C1", [self._schedule("S1")])],
                         [("C1", [self._schedule("S1")]), ("C2", [self._schedule("S2")])]):
            with pytest.raises(SchedulesUnavailable):
                await manager._set_schedules_paused(True)
        robot.update_schedules.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_write_comes_from_the_read_under_the_lock(self, hass):
        """Review R1: a switch that turned S2 on between the reads."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        with self._reads([("C1", [self._schedule("S1"), self._schedule("S2", enabled=False)])],
                         [("C1", [self._schedule("S1"), self._schedule("S2")])]):
            await manager._set_schedules_paused(True)
        assert self._written(robot) == {"S1": False, "S2": False}

    @pytest.mark.asyncio
    async def test_a_deleted_schedule_stays_in_the_written_container(self, hass):
        """Review R9: the container is written whole."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        items = [self._schedule("S1"), self._schedule("D1", deleted=True)]
        with self._reads([("C1", items)], [("C1", items)]):
            await manager._set_schedules_paused(True)
        assert set(self._written(robot)) == {"S1", "D1"}

    @pytest.mark.asyncio
    async def test_the_resume_and_the_arrival_pause_are_kept(self, hass):
        """Review R2–R4: `did_unfreeze` saved after a resume and restored,
        and the pause after an arrival saved with its flags."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot, options={"presence_mode": "away_only"})
        hass.states.async_set("person.anna", "not_home")
        manager._entry.options["presence_entities"] = ["person.anna"]
        with self._reads([("C1", [self._schedule("S1")])], [("C1", [self._schedule("S1")])]):
            await manager._act_on_all_away()
        after = await self._manager(hass, AsyncMock())
        assert after._did_unfreeze is True and after.is_managed_hold is False

        with self._reads([("C1", [self._schedule("S1")])], [("C1", [self._schedule("S1")])]):
            await manager._handle_someone_home()
        after = await self._manager(hass, AsyncMock())
        assert after._did_unfreeze is False and after.is_managed_hold is True
        assert after.holds_paused_schedules

    @pytest.mark.asyncio
    async def test_an_arrival_during_the_resume_write_pauses_again(self, hass):
        """P7: cancelled mid-write, the resume reached the cloud and was
        not noted, so nothing paused the schedules while someone was home."""
        import asyncio
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        writes: list[dict[str, bool]] = []

        async def slow_write(_hh, _cid, schedules):
            await asyncio.sleep(0.02)
            writes.append({s.schedule_id: s.options.enabled for s in schedules})

        robot.update_schedules.side_effect = slow_write
        manager = await self._manager(hass, robot, options={
            "presence_mode": "away_only", "presence_entities": ["person.anna"]})
        hass.states.async_set("person.anna", "not_home")
        manager._paused_schedule_ids = {"S1"}
        off = [("C1", [self._schedule("S1", enabled=False)])]
        on = [("C1", [self._schedule("S1")])]
        with self._reads(off, off, on, on):
            manager._away_task = asyncio.ensure_future(manager._act_on_all_away())
            await asyncio.sleep(0.005)
            hass.states.async_set("person.anna", "home")
            await manager._handle_someone_home()   # cancels the away task
            for _ in range(20):
                await asyncio.sleep(0.01)
        assert writes == [{"S1": True}, {"S1": False}]
        assert manager.is_managed_hold is True

    @pytest.mark.asyncio
    async def test_release_ends_the_pause_flags(self, hass):
        """Review R5."""
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        manager = await self._manager(hass, robot)
        manager._managed_hold, manager._paused_schedule_ids = True, {"S1"}
        with self._reads([("C1", [self._schedule("S1", enabled=False)])],
                         [("C1", [self._schedule("S1", enabled=False)])]):
            await manager.async_release()
        after = await self._manager(hass, AsyncMock())
        assert after.is_managed_hold is False and not after.holds_paused_schedules

    @pytest.mark.asyncio
    async def test_a_store_that_fails_is_logged_not_raised(self, hass, caplog):
        """Review R6, R7: the presence tasks must not die on the file."""
        from unittest.mock import AsyncMock, patch

        from homeassistant.exceptions import HomeAssistantError
        from homeassistant.helpers.storage import Store

        with patch.object(Store, "async_load", AsyncMock(side_effect=HomeAssistantError("bad"))):
            manager = await self._manager(hass, AsyncMock())
        assert not manager.holds_paused_schedules
        with patch.object(Store, "async_save", AsyncMock(side_effect=OSError("full"))):
            await manager._async_save()
        assert "unreadable" in caplog.text and "not stored" in caplog.text

    @pytest.mark.parametrize(("options", "resumes"), [
        ({"presence_scheduling_enabled": True, "presence_entities": ["person.a"]}, True),
        ({"presence_scheduling_enabled": True, "presence_entities": []}, False),
        ({"presence_scheduling_enabled": True, "presence_entities": ["person.a"],
          "presence_mode": "always_ask"}, False),
        ({}, False),
    ])
    @pytest.mark.asyncio
    async def test_who_resumes_a_pause(self, hass, options, resumes):
        """P6: a pause nobody will end is released at setup."""
        from unittest.mock import AsyncMock

        manager = await self._manager(hass, AsyncMock(), options=options)
        assert manager.will_resume is resumes


@pytest.mark.usefixtures("enable_custom_integrations")
class TestOneDepartureIsOne:
    """A person who is away moves on, and each new position is a state change too."""

    async def _away(self, hass, monkeypatch, mode):
        replay = Replay(hass, monkeypatch)
        hass.states.async_set("person.a", "home")
        await replay.setup(
            {"name": "R", "sku": "R980040", "batPct": 100, "schedHold": True,
             "cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": 0, "notReady": 0}},
            robot=FakeClassicRobot(replay.blid),
            options={"presence_scheduling_enabled": True, "presence_entities": ["person.a"],
                     "presence_mode": mode, "away_delay_min": 0},
        )
        written = []

        async def _write(key, value):
            written.append((key, value))
            replay.send({key: value})

        monkeypatch.setattr(replay.client, "set_preference", _write)
        return replay, written

    async def _move(self, hass, *states):
        for number, state in enumerate(states):
            hass.states.async_set("person.a", state, {"latitude": number})
            await hass.async_block_till_done(wait_background_tasks=True)

    async def test_the_event_comes_once_for_each(self, hass, monkeypatch):
        await self._away(hass, monkeypatch, "always_ask")
        said = async_capture_events(hass, "roomba_plus_all_away")
        await self._move(hass, "not_home", "not_home", "Work", "not_home")
        assert len(said) == 1
        await self._move(hass, "home", "not_home")
        assert len(said) == 2

    async def test_a_hold_the_user_sets_meanwhile_stays(self, hass, monkeypatch):
        replay, written = await self._away(hass, monkeypatch, "away_only")
        await self._move(hass, "not_home")
        assert written == [("schedHold", False)]
        replay.send({"schedHold": True})
        await self._move(hass, "not_home", "Work")
        assert written == [("schedHold", False)]
