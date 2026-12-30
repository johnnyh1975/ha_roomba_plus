"""Unit tests for BlockingManager (v1.7.0 L5).

Tests the pure synchronous logic that doesn't require a live HA event loop.
Async paths (queue, timeout) are tested with AsyncMock where needed.
"""
from tests.config_entries import make_entry
import asyncio
import pytest

from tests.clients import classic_client, prime_client
from tests.conftest import EntryTasksViaHass, entry_tasks_via_hass
import types
import tests.conftest  # noqa: F401

from custom_components.roomba_plus.blocking_manager import (
    BlockingManager,
    EVENT_START_BLOCKED,
    EVENT_START_TIMEOUT,
    _ACTIVE_STATES,
    _UNUSABLE_STATES,
)
from custom_components.roomba_plus.const import (
    CONF_BLOCKING_BEHAVIOR,
    CONF_BLOCKING_SENSORS,
    CONF_BLOCKING_TIMEOUT_MIN,
    DEFAULT_BLOCKING_BEHAVIOR,
    DEFAULT_BLOCKING_TIMEOUT_MIN,
)
from custom_components.roomba_plus.models import ConnectionType
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError


# ── Helpers ───────────────────────────────────────────────────────────────────

class _FakeState:
    def __init__(self, state_str: str):
        self.state = state_str


class _FakeStates:
    def __init__(self, mapping: dict[str, str]):
        self._m = mapping

    def get(self, entity_id: str):
        s = self._m.get(entity_id)
        return _FakeState(s) if s is not None else None


class _FakeHass:
    def __init__(self, sensor_states: dict[str, str] | None = None):
        self._sensor_states = sensor_states or {}
        self.states = _FakeStates(self._sensor_states)
        self._fired_events: list[tuple[str, dict]] = []
        self._bus_listeners: list = []

    def bus_fire(self, event_type: str, data: dict) -> None:
        self._fired_events.append((event_type, data))

    @property
    def bus(self):
        class _Bus:
            def async_fire(inner_self, event_type, data=None):
                self._fired_events.append((event_type, data or {}))
            def async_listen(inner_self, event_type, callback, event_filter=None):
                unsub = lambda: None
                self._bus_listeners.append(unsub)
                return unsub
        return _Bus()

    def async_create_task(self, coro, name=None):
        # In tests, wrap coro so it can be inspected without running
        coro.close()
        return types.SimpleNamespace(done=lambda: True, cancel=lambda: None)

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _make_entry(sensors: list[str], behavior: str = "abort", timeout: int = 30):
    class _Entry(EntryTasksViaHass):
        options = {
            CONF_BLOCKING_SENSORS: sensors,
            CONF_BLOCKING_BEHAVIOR: behavior,
            CONF_BLOCKING_TIMEOUT_MIN: timeout,
        }
        entry_id = "test_entry"

        class runtime_data:
            # ACCURACY FIX (this session): was missing connection_type
            # entirely -- real RoombaData defaults to LOCAL_PUSH, and
            # _do_start() now branches on this field. Every existing
            # test using this fixture that patches _do_start() away
            # (see TestOverride) was unaffected either way, but any
            # future test exercising the real method needs this to be
            # accurate, not just absent-and-hope-nothing-reads-it.
            connection_type = ConnectionType.LOCAL_PUSH

            # ACCURACY FIX: `_do_start` now branches on `prime_robot`
            # rather than on `connection_type` -- the two agree, and
            # only the value narrows. A Classic entry has None here, and
            # a fixture that omits the field entirely does not describe
            # a Classic robot; it describes one that is neither.
            prime_robot = None

            class roomba:
                @staticmethod
                def start():
                    pass
            blid = "TEST1234"
    return _Entry()


def _make_prime_entry(sensors: list[str], behavior: str = "abort", timeout: int = 30):
    """NEW (this session) -- Prime/CLOUD_ONLY counterpart to
    _make_entry(), for the _do_start() branch that used to
    unconditionally assume a Classic entry and would crash for a real
    Prime config entry (data.roomba is None)."""

    class _Entry(EntryTasksViaHass):
        options = {
            CONF_BLOCKING_SENSORS: sensors,
            CONF_BLOCKING_BEHAVIOR: behavior,
            CONF_BLOCKING_TIMEOUT_MIN: timeout,
        }
        entry_id = "test_entry"

        class runtime_data:
            connection_type = ConnectionType.CLOUD_ONLY
            prime_robot = prime_client()
            blid = "TEST1234"
    return _Entry()


# ── Tests: blocking_entities property ────────────────────────────────────────

class TestBlockingEntities:
    def test_no_sensors_configured_returns_empty(self):
        hass = _FakeHass({})
        entry = _make_entry([])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_sensor_on_is_blocking(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"])
        bm = BlockingManager(hass, entry)
        assert "binary_sensor.door" in bm.blocking_entities

    def test_sensor_off_is_not_blocking(self):
        hass = _FakeHass({"binary_sensor.door": "off"})
        entry = _make_entry(["binary_sensor.door"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_sensor_unavailable_is_not_blocking(self):
        """Unavailable sensors must not block starts — treat as non-blocking."""
        hass = _FakeHass({"binary_sensor.door": "unavailable"})
        entry = _make_entry(["binary_sensor.door"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_sensor_unknown_is_not_blocking(self):
        hass = _FakeHass({"binary_sensor.door": "unknown"})
        entry = _make_entry(["binary_sensor.door"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_missing_sensor_entity_not_blocking(self):
        hass = _FakeHass({})  # sensor not in states
        entry = _make_entry(["binary_sensor.door"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_mixed_sensors(self):
        hass = _FakeHass({
            "binary_sensor.door": "off",
            "binary_sensor.motion": "on",
        })
        entry = _make_entry(["binary_sensor.door", "binary_sensor.motion"])
        bm = BlockingManager(hass, entry)
        blocking = bm.blocking_entities
        assert "binary_sensor.motion" in blocking
        assert "binary_sensor.door" not in blocking

    def test_home_state_counts_as_active(self):
        """Person state 'home' should block (for presence sensors)."""
        hass = _FakeHass({"person.alice": "home"})
        entry = _make_entry(["person.alice"])
        bm = BlockingManager(hass, entry)
        assert "person.alice" in bm.blocking_entities

    def test_true_string_counts_as_active(self):
        hass = _FakeHass({"input_boolean.test": "true"})
        entry = _make_entry(["input_boolean.test"])
        bm = BlockingManager(hass, entry)
        assert "input_boolean.test" in bm.blocking_entities


# ── Tests: is_queued / initial state ─────────────────────────────────────────

class TestInitialState:
    def test_not_queued_initially(self):
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        assert bm.is_queued is False

    def test_queued_since_none_initially(self):
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        assert bm.queued_since is None

    def test_timeout_at_none_initially(self):
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        assert bm.timeout_at is None


# ── Tests: cancel_queue ───────────────────────────────────────────────────────

class TestCancelQueue:
    def test_cancel_queue_is_idempotent(self):
        """cancel_queue must be safe to call multiple times."""
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        bm.cancel_queue()
        bm.cancel_queue()  # No exception
        assert bm.is_queued is False

    def test_cancel_queue_clears_state(self):
        """After cancel_queue, all queue state is cleared."""
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        # Manually inject some queue state
        bm._queued_since = "2025-01-01T09:00:00+00:00"
        bm._timeout_at = "2025-01-01T09:30:00+00:00"
        bm._cancel_listeners = [lambda: None]
        bm.cancel_queue()
        assert bm.is_queued is False
        assert bm.queued_since is None
        assert bm.timeout_at is None

    def test_cancel_queue_calls_unsub(self):
        """cancel_queue must call all stored unsubscribe callables."""
        called = []
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        bm._cancel_listeners = [lambda: called.append(1), lambda: called.append(2)]
        bm.cancel_queue()
        assert called == [1, 2]

    def test_cancel_queue_handles_failing_unsub_gracefully(self):
        """A failing unsub callable must not prevent the rest from being called."""
        called = []
        def _bad_unsub():
            raise RuntimeError("unsub failed")
        def _good_unsub():
            called.append(1)
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([]))
        bm._cancel_listeners = [_bad_unsub, _good_unsub]
        bm.cancel_queue()  # Must not raise
        assert 1 in called


# ── Tests: abort behavior ─────────────────────────────────────────────────────

class TestAbortBehavior:
    @pytest.mark.asyncio
    async def test_abort_fires_event_when_blocked(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="abort")
        bm = BlockingManager(hass, entry)
        await bm.check_and_start(rooms=None, override=False)
        assert any(evt[0] == EVENT_START_BLOCKED for evt in hass._fired_events)

    @pytest.mark.asyncio
    async def test_abort_does_not_queue(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="abort")
        bm = BlockingManager(hass, entry)
        await bm.check_and_start(rooms=None, override=False)
        assert bm.is_queued is False


# ── Tests: override ───────────────────────────────────────────────────────────

class TestOverride:
    @pytest.mark.asyncio
    async def test_override_bypasses_blocking_sensors(self):
        """override=True must start immediately even when sensors are ON."""
        started = []
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="abort")
        bm = BlockingManager(hass, entry)
        # Patch _do_start to track calls
        async def _fake_do_start(rooms):
            started.append(rooms)
        bm._do_start = _fake_do_start
        await bm.check_and_start(rooms=None, override=True)
        assert started == [None]
        assert not any(evt[0] == EVENT_START_BLOCKED for evt in hass._fired_events)


# ── Tests: queue behavior ─────────────────────────────────────────────────────

class TestQueueBehavior:
    def test_queue_sets_is_queued(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        bm._queue_start(rooms=None)
        assert bm.is_queued is True

    def test_queue_sets_queued_since(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        bm._queue_start(rooms=None)
        assert bm.queued_since is not None
        import datetime
        datetime.datetime.fromisoformat(bm.queued_since)

    def test_queue_sets_timeout_at(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue", timeout=15)
        bm = BlockingManager(hass, entry)
        bm._queue_start(rooms=None)
        assert bm.timeout_at is not None
        import datetime
        t_since = datetime.datetime.fromisoformat(bm.queued_since)
        t_timeout = datetime.datetime.fromisoformat(bm.timeout_at)
        delta = t_timeout - t_since
        # Should be ~15 minutes (within 1 second tolerance)
        assert abs(delta.total_seconds() - 15 * 60) < 2

    @pytest.mark.asyncio
    async def test_duplicate_queue_request_ignored(self):
        """Second check_and_start while already queued must be a no-op."""
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        # First call — queues the start
        await bm.check_and_start(rooms=None, override=False)
        assert bm.is_queued is True
        count_after_first = len(bm._cancel_listeners)
        # Second call — must be a no-op (is_queued guard in check_and_start)
        await bm.check_and_start(rooms=None, override=False)
        assert bm.is_queued is True
        count_after_second = len(bm._cancel_listeners)
        # No new listeners registered on second call
        assert count_after_first == count_after_second

    def test_queue_rooms_stored(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        bm._queue_start(rooms=["Kitchen", "Hallway"])
        assert bm._queued_rooms == ["Kitchen", "Hallway"]


# ── Tests: _ACTIVE_STATES / _UNUSABLE_STATES constants ───────────────────────

class TestStateConstants:
    def test_on_is_active(self):
        assert "on" in _ACTIVE_STATES

    def test_home_is_active(self):
        assert "home" in _ACTIVE_STATES

    def test_unavailable_is_unusable(self):
        assert "unavailable" in _UNUSABLE_STATES

    def test_unknown_is_unusable(self):
        assert "unknown" in _UNUSABLE_STATES

    def test_off_is_not_active(self):
        assert "off" not in _ACTIVE_STATES

    def test_off_is_not_unusable(self):
        assert "off" not in _UNUSABLE_STATES


class TestDoStartConnectionTypeBranching:
    """NEW (this session) -- _do_start()'s real body, not patched away
    (see TestOverride above, which patches it entirely and so never
    actually exercised any of this). Was Classic-only before this
    session: unconditionally called data.roomba.start, which is None
    on any real Prime config entry."""

    @pytest.mark.asyncio
    async def test_classic_whole_house_calls_roomba_start(self):
        hass = _FakeHass({})
        entry = _make_entry([])
        started = []
        # `send_command("start")`, because that is what roombapy has.
        # This fixture used to set `.start` on the mock -- an attribute
        # `roombapy.Roomba` does not define -- so the test supplied the
        # very thing the production path was missing.
        # And async, because roombapy 2.x made it a coroutine. A plain
        # lambda fails on the await -- which is the same class of
        # mismatch as the `.start` one above, caught the same way.
        async def _send(cmd):
            started.append(cmd)

        entry.runtime_data.roomba.send_command = _send
        bm = BlockingManager(hass, entry)

        await bm._do_start(None)

        assert started == ["start"]

    @pytest.mark.asyncio
    async def test_prime_whole_house_calls_send_simple_command(self):
        hass = _FakeHass({})
        entry = _make_prime_entry([])
        bm = BlockingManager(hass, entry)

        await bm._do_start(None)

        entry.runtime_data.prime_robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_prime_room_targeted_sends_nothing_and_does_not_crash(self):
        """REAL CRASH AVOIDED (this session): before this fix, a Prime
        entry reaching this branch at all (e.g. via a stale automation
        built before rooms were disallowed upstream) would hit
        AttributeError on data.roomba being None. Now it logs and
        returns cleanly -- consistent with services.py's own
        async_handle_smart_start() raising a clear ServiceValidationError
        one layer up, for the same underlying reason (Prime room-
        targeting isn't supported yet)."""
        hass = _FakeHass({})
        entry = _make_prime_entry([])
        bm = BlockingManager(hass, entry)

        await bm._do_start(["Kitchen"])

        entry.runtime_data.prime_robot.send_simple_command.assert_not_awaited()
        assert not any(
            call for call in hass._fired_events
        )  # nothing fired; no exception raised is the main assertion here


class TestNonBinarySensorBlockers:
    """@chairstacker blocks missions on "house state" -- vacation or
    guest mode -- which in Home Assistant is an `input_boolean`, not a
    sensor.

    The check reads `state.state` against {"on", "home", "true"} and
    never cared which domain produced it; only the config picker was
    limited to `binary_sensor`. These pin that the manager side works
    for the domains the picker now offers, so the two cannot drift
    apart.
    """

    def test_an_input_boolean_blocks(self):
        hass = _FakeHass({"input_boolean.vacation_mode": "on"})
        entry = _make_entry(["input_boolean.vacation_mode"])
        bm = BlockingManager(hass, entry)
        assert "input_boolean.vacation_mode" in bm.blocking_entities

    def test_an_input_boolean_off_does_not_block(self):
        hass = _FakeHass({"input_boolean.vacation_mode": "off"})
        entry = _make_entry(["input_boolean.vacation_mode"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []

    def test_a_person_at_home_blocks(self):
        """"home" is already in the active set -- "do not run while I
        am in" is the same question as "do not run while this is on"."""
        hass = _FakeHass({"person.chairstacker": "home"})
        entry = _make_entry(["person.chairstacker"])
        bm = BlockingManager(hass, entry)
        assert "person.chairstacker" in bm.blocking_entities

    def test_a_schedule_helper_blocks_while_on(self):
        hass = _FakeHass({"schedule.quiet_hours": "on"})
        entry = _make_entry(["schedule.quiet_hours"])
        bm = BlockingManager(hass, entry)
        assert "schedule.quiet_hours" in bm.blocking_entities

    def test_mixed_domains_work_together(self):
        """A real setup is not one domain: a door sensor and a mode
        toggle in the same list."""
        hass = _FakeHass({
            "binary_sensor.door": "off",
            "input_boolean.guest_mode": "on",
        })
        entry = _make_entry(["binary_sensor.door", "input_boolean.guest_mode"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == ["input_boolean.guest_mode"]

    def test_an_unavailable_helper_does_not_block(self):
        """Same rule as for sensors: an unusable entity must not wedge
        the robot -- it would be blocked with nothing to point at."""
        hass = _FakeHass({"input_boolean.vacation_mode": "unavailable"})
        entry = _make_entry(["input_boolean.vacation_mode"])
        bm = BlockingManager(hass, entry)
        assert bm.blocking_entities == []


# ── formerly tests/test_coverage_mid_gaps_3.py ──────────────────────────────────
#
# Mid-sized coverage gaps, third batch — quality scale, test-coverage.
#
# Prime schedules come from the cloud as nested, loosely typed structures.
# The readers must skip what they cannot read, never guess a day or a time,
# and never crash the switch that shows them.

def _bm(hass, **runtime):
    from custom_components.roomba_plus.blocking_manager import BlockingManager

    entry = make_entry()
    entry.entry_id = "e1"
    for k, v in runtime.items():
        setattr(entry.runtime_data, k, v)
    entry_tasks_via_hass(entry, hass)
    return BlockingManager(hass, entry)


class TestBlockingCallbacks:

    def test_a_failing_listener_does_not_stop_the_others(self, hass, caplog):
        m = _bm(hass)
        calls = []
        m.register_state_callback(MagicMock(side_effect=RuntimeError("bad")))
        m.register_state_callback(lambda: calls.append(1))
        caplog.set_level("DEBUG", logger="custom_components.roomba_plus.blocking_manager")
        m._notify_state_change()
        assert calls == [1]
        # 4.7-10: not in silence, and with the robot named.
        assert "entry …e1: BlockingManager: a state listener failed" in caplog.text

    def test_a_listener_that_cannot_be_cancelled_does_not_stop_the_unload(
        self, hass, caplog,
    ):
        m = _bm(hass)
        cancelled = []
        m._cancel_listeners.extend([
            MagicMock(side_effect=RuntimeError("gone")), lambda: cancelled.append(1),
        ])
        caplog.set_level("DEBUG", logger="custom_components.roomba_plus.blocking_manager")
        m.cancel_queue()
        assert cancelled == [1]
        assert "entry …e1: BlockingManager: a listener could not be cancelled" in caplog.text

    def test_unsubscribing_twice_is_harmless(self, hass):
        m = _bm(hass)
        unsub = m.register_state_callback(lambda: None)
        unsub()
        unsub()
        assert m._state_callbacks == []


class TestBlockingQueue:

    @pytest.mark.asyncio
    async def test_a_queued_start_runs_once_the_block_clears(self, hass):
        m = _bm(hass)
        m._cancel_listeners = [MagicMock()]
        m._queued_rooms = ["Kitchen"]
        m._do_start = AsyncMock()
        await m._trigger_queued_start()
        m._do_start.assert_awaited_once_with(["Kitchen"])
        assert m.is_queued is False

    @pytest.mark.asyncio
    async def test_nothing_queued_starts_nothing(self, hass):
        m = _bm(hass)
        m._do_start = AsyncMock()
        await m._trigger_queued_start()
        m._do_start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_timeout_gives_up_counts_a_skip_and_says_so(self, hass, monkeypatch):
        from custom_components.roomba_plus import mission_end
        from custom_components.roomba_plus.blocking_manager import EVENT_START_TIMEOUT

        store = MagicMock(consecutive_skips=2)
        store.async_save = AsyncMock()
        m = _bm(hass, maintenance_store=store)
        m._cancel_listeners = [MagicMock()]
        m._queued_since = "2026-12-11T10:00:00+01:00"
        monkeypatch.setattr(mission_end, "async_record_mission", AsyncMock())
        fired = []
        queued_when_told = []

        def _heard(event):
            fired.append(event)
            queued_when_told.append(m.queued_since)

        hass.bus.async_listen(EVENT_START_TIMEOUT, callback(_heard))

        await m._run_timeout(0)
        await hass.async_block_till_done()

        assert fired, "the timeout is announced"
        # Cleared before it is told, with the reason a cancel also gives
        # (review of I34, C1): the vacuum's `waiting_start` is empty then.
        assert queued_when_told == [None]
        assert fired[0].data["reason"] == "max_wait"
        assert m.is_queued is False
        assert store.consecutive_skips == 3

    @pytest.mark.asyncio
    async def test_a_cancelled_timeout_ends_quietly(self, hass):
        import asyncio

        m = _bm(hass)
        task = hass.async_create_task(m._run_timeout(3600))
        await asyncio.sleep(0)
        m._timeout_task = task
        m._cancel_listeners = [MagicMock()]
        m.cancel_queue()
        await asyncio.sleep(0)
        assert task.done()


class TestBlockingStart:

    @pytest.mark.asyncio
    async def test_rooms_on_a_prime_robot_are_refused(self, hass):
        from custom_components.roomba_plus.models import ConnectionType

        m = _bm(hass, connection_type=ConnectionType.CLOUD_ONLY, blid="B1")
        hass.services = MagicMock()
        await m._do_start(["Kitchen"])
        hass.services.async_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_rooms_on_a_classic_robot_go_through_clean_room(self, hass, monkeypatch):
        from homeassistant.helpers import entity_registry as er

        from custom_components.roomba_plus.models import ConnectionType

        m = _bm(hass, connection_type=ConnectionType.LOCAL_PUSH, blid="B1")
        reg = MagicMock()
        reg.async_get_entity_id.return_value = "vacuum.robbie"
        monkeypatch.setattr(er, "async_get", lambda _h: reg)
        calls = []

        async def _clean_room(call):
            calls.append(dict(call.data))

        hass.services.async_register("roomba_plus", "clean_room", _clean_room)
        await m._do_start(["Kitchen"])
        assert calls and calls[0]["entity_id"] == "vacuum.robbie"

    @pytest.mark.asyncio
    async def test_an_unresolvable_vacuum_starts_nothing(self, hass, monkeypatch):
        from homeassistant.helpers import entity_registry as er

        from custom_components.roomba_plus.models import ConnectionType

        m = _bm(hass, connection_type=ConnectionType.LOCAL_PUSH, blid="B1")
        monkeypatch.setattr(er, "async_get", lambda _h: MagicMock(async_get_entity_id=lambda *a: None))
        hass.services = MagicMock()
        await m._do_start(["Kitchen"])
        hass.services.async_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_whole_house_start_on_prime(self, hass):
        robot = prime_client()
        robot.send_simple_command = AsyncMock(return_value=True)
        m = _bm(hass, prime_robot=robot, sent_commands=[])
        await m._do_start(None)
        robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_a_paused_prime_mission_is_resumed(self, hass):
        """#379: a `start` would end it and begin a new one."""
        from custom_components.roomba_plus.models import ConnectionType

        robot = prime_client(send_simple_command=AsyncMock(return_value=True))
        m = _bm(
            hass, prime_robot=robot, roomba=None, sent_commands=[],
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=MagicMock(data={"ro-currentstate": {"cleanMissionStatus": {"phase": "stop", "cycle": "clean"}}}),
        )
        await m._do_start(None)
        robot.send_simple_command.assert_awaited_once_with("resume")

    @pytest.mark.asyncio
    async def test_an_unacknowledged_prime_start_is_said_not_raised(self, hass, caplog):
        """A timer start that never reached iRobot used to leave no trace
        beyond the command record (KONZEPT_4_7_BEFEHLSBAU, E5). Logged
        where a user looks; raised it would reach nobody."""
        robot = prime_client()
        robot.send_simple_command = AsyncMock(return_value=False)
        m = _bm(hass, prime_robot=robot, sent_commands=[])
        caplog.set_level("WARNING", logger="custom_components.roomba_plus.blocking_manager")
        await m._do_start(None)
        assert "not acknowledged" in caplog.text

    @pytest.mark.asyncio
    async def test_a_whole_house_start_on_classic(self, hass):
        roomba = classic_client()
        roomba.send_command = AsyncMock()
        m = _bm(hass, prime_robot=None, roomba=roomba, sent_commands=[])
        await m._do_start(None)
        roomba.send_command.assert_awaited_once_with("start")

def _watched(monkeypatch, module):
    """Replace `async_send_watched` in `module` by one that records `what`
    and sends."""
    seen: list = []

    async def _through(hass, entry, what, send):
        seen.append(what)
        return await send()

    monkeypatch.setattr(module, "async_send_watched", _through)
    return seen


class TestTheStartIsWatched:
    """4.6.0: a start the blocking manager lets through is watched."""

    @pytest.mark.asyncio
    async def test_whole_house_on_both_generations(self, hass, monkeypatch):
        from custom_components.roomba_plus import blocking_manager

        seen = _watched(monkeypatch, blocking_manager)
        robot = prime_client(send_simple_command=AsyncMock(return_value=True))
        await _bm(hass, prime_robot=robot, sent_commands=[])._do_start(None)
        roomba = classic_client(send_command=AsyncMock())
        await _bm(hass, prime_robot=None, roomba=roomba, sent_commands=[])._do_start(None)
        assert seen == ["smart_start", "smart_start"]
        robot.send_simple_command.assert_awaited_once_with("start")
        roomba.send_command.assert_awaited_once_with("start")


class TestTheEventsNameTheRobot:
    """4.6.0, A6: the blocking manager's events carry the robot, so an
    automation can tell which one, and the robot's command event entity
    (event.py) takes them."""

    @pytest.mark.asyncio
    async def test_start_blocked_and_timeout(self, hass):
        from custom_components.roomba_plus.blocking_manager import BlockingManager
        from custom_components.roomba_plus.const import (
            CONF_BLOCKING_BEHAVIOR,
            CONF_BLOCKING_SENSORS,
            EVENT_START_BLOCKED,
            EVENT_START_TIMEOUT,
        )

        from tests.conftest import entry_mock

        entry = entry_mock()
        entry.entry_id = "E1"
        entry.title = "Upstairs"
        entry.options = {CONF_BLOCKING_SENSORS: ["binary_sensor.door"], CONF_BLOCKING_BEHAVIOR: "abort"}
        hass.states.async_set("binary_sensor.door", "on")
        fired: list = []
        hass.bus.async_listen(EVENT_START_BLOCKED, lambda e: fired.append(e))
        hass.bus.async_listen(EVENT_START_TIMEOUT, lambda e: fired.append(e))
        manager = BlockingManager(hass, entry)
        await manager.check_and_start(["Kitchen"], False)
        await hass.async_block_till_done()
        assert fired[0].data == {
            "entry_id": "E1", "name": "Upstairs",
            "blocking_entities": ["binary_sensor.door"], "unreadable_entities": [],
            "rooms": ["Kitchen"],
        }

    @pytest.mark.asyncio
    async def test_timeout_names_the_robot(self, hass, monkeypatch):
        from tests.conftest import entry_mock

        from custom_components.roomba_plus import blocking_manager as bm_mod
        from custom_components.roomba_plus.blocking_manager import BlockingManager
        from custom_components.roomba_plus.const import EVENT_START_TIMEOUT

        entry = entry_mock()
        entry.entry_id = "E1"
        entry.title = "Upstairs"
        entry.options = {}
        fired: list = []
        hass.bus.async_listen(EVENT_START_TIMEOUT, lambda e: fired.append(e))
        manager = BlockingManager(hass, entry)
        monkeypatch.setattr(BlockingManager, "is_queued", property(lambda _s: True))
        monkeypatch.setattr(manager, "cancel_queue", lambda: None)
        monkeypatch.setattr(bm_mod.asyncio, "sleep", AsyncMock())
        await manager._run_timeout(5)
        await hass.async_block_till_done()
        assert fired[0].data["entry_id"] == "E1"
        assert fired[0].data["name"] == "Upstairs"
        assert fired[0].data["waited_sec"] == 5


# ── I34 (4.9): a queued start shown and cancelled ─────────────────────────────

class TestAQueuedStartCanBeCancelled:
    """Card I34: the card shows a start the blocking sensors hold back
    (`waiting_start` on the vacuum) and offers to cancel it."""

    @pytest.mark.asyncio
    async def test_cancel_drops_it_and_says_so(self):
        hass = _FakeHass({"binary_sensor.door": "on"})
        entry = _make_entry(["binary_sensor.door"], behavior="queue")
        bm = BlockingManager(hass, entry)
        await bm.check_and_start(rooms=["Kitchen"], override=False)
        assert bm.queued_rooms == ["Kitchen"]

        assert bm.cancel_by_request() is True

        assert bm.is_queued is False and bm.queued_since is None
        event_type, data = hass._fired_events[-1]
        assert event_type == EVENT_START_TIMEOUT
        assert data["reason"] == "cancelled"
        assert data["blocking_entities"] == ["binary_sensor.door"]
        assert isinstance(data["waited_sec"], int)

    def test_nothing_queued_is_no_error(self):
        hass = _FakeHass({})
        bm = BlockingManager(hass, _make_entry([], behavior="queue"))
        assert bm.cancel_by_request() is False
        assert hass._fired_events == []


class TestAnUnreadableSensorIsNamed:
    """L5, 4.9.2: a sensor that says nothing does not block, as before,
    but the start past it says which one it was."""

    SENSORS = ["binary_sensor.door", "binary_sensor.window", "binary_sensor.renamed"]

    def _manager(self, hass, **options):
        m = _bm(hass)
        m._entry.options = {CONF_BLOCKING_SENSORS: self.SENSORS, **options}
        m._do_start = AsyncMock()
        hass.states.async_set("binary_sensor.door", "off")
        hass.states.async_set("binary_sensor.window", "unavailable")
        return m

    @pytest.mark.asyncio
    async def test_the_start_goes_ahead_and_names_them(self, hass, caplog):
        m = self._manager(hass)
        assert m.unreadable_entities == ["binary_sensor.window", "binary_sensor.renamed"]
        await m.check_and_start(None, override=False)
        m._do_start.assert_awaited_once()
        assert "cannot be read: binary_sensor.window, binary_sensor.renamed" in caplog.text

    @pytest.mark.asyncio
    async def test_an_override_asked_for_none_of_them(self, hass, caplog):
        await self._manager(hass).check_and_start(None, override=True)
        assert "cannot be read" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_waiting_start_names_them_when_it_goes(self, hass, caplog):
        """The door sensor that held it back going offline releases it."""
        m = self._manager(hass)
        m._cancel_listeners = [MagicMock()]
        await m._trigger_queued_start()
        m._do_start.assert_awaited_once()
        assert "binary_sensor.window" in caplog.text

    @pytest.mark.asyncio
    async def test_the_event_and_the_sensor_carry_them(self, hass):
        from custom_components.roomba_plus.binary_sensor import RoombaStartBlocked
        from custom_components.roomba_plus.const import EVENT_START_BLOCKED

        m = self._manager(hass, **{CONF_BLOCKING_BEHAVIOR: "abort"})
        hass.states.async_set("binary_sensor.door", "on")
        fired = []
        hass.bus.async_listen(EVENT_START_BLOCKED, callback(lambda e: fired.append(e)))
        await m.check_and_start(None, override=False)
        await hass.async_block_till_done()
        assert fired[0].data["unreadable_entities"] == m.unreadable_entities
        m._entry.runtime_data.blocking_manager = m
        sensor = RoombaStartBlocked(MagicMock(), "B", m._entry)
        assert sensor.extra_state_attributes["unreadable_entities"] == m.unreadable_entities
