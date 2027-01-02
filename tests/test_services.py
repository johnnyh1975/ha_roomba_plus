"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



from dataclasses import replace
import json
from pathlib import Path

import pytest
from tests.mission_records import cloud_missions, record_of


@pytest.fixture(autouse=True)
def _instant_command_watch_sleep(monkeypatch):
    """The command watch polls and, since 4.6.0, watches for a late start
    for minutes; in tests every wait returns at once."""
    from custom_components.roomba_plus import command_watch

    async def _no_wait(_seconds):
        return None

    monkeypatch.setattr(command_watch, "sleep", _no_wait)

from tests.conftest import entry_mock, hass_mock, robot_mock
from unittest.mock import AsyncMock, MagicMock, patch


def _make_entity_registry_entry(config_entry_id: str) -> MagicMock:
    e = MagicMock()
    e.config_entry_id = config_entry_id
    return e


def _make_config_entry(entry_id="entry1", title="Test Robot", maintenance_store=None):
    entry = MagicMock()
    entry.entry_id = entry_id
    entry.title = title
    entry.runtime_data.maintenance_store = maintenance_store or MagicMock()
    entry.runtime_data.maintenance_store.async_save = AsyncMock()
    entry.runtime_data.roomba_reported_state.return_value = {
        "bbrun": {"hr": 42}, "runtimeStats": {},
    }
    return entry


class TestServicesRegistration:
    """async_register_services and async_remove_services behave correctly."""

    def _make_hass(self):
        """Minimal hass stub tracking registered/removed services."""
        registered = {}

        class _Services:
            def has_service(self, domain, name):
                return (domain, name) in registered

            def async_register(self, domain, name, handler, schema=None,
                               supports_response=None):
                registered[(domain, name)] = handler

            def async_remove(self, domain, name):
                registered.pop((domain, name), None)

        class _FakeHass:
            services = _Services()
            #: Background work async_setup starts (4.6.0: the blueprint
            #: copy); closed here, it is tested in test_blueprint_install.
            tasks: list[str] = []

            def async_create_background_task(self, coro, name):
                coro.close()
                self.tasks.append(name)

        return _FakeHass(), registered

    def test_registers_all_expected_services(self):
        from custom_components.roomba_plus.services import async_register_services
        from custom_components.roomba_plus.const import DOMAIN

        hass, registered = self._make_hass()
        async_register_services(hass)

        expected = {
            (DOMAIN, "clean_room"),
            # @chairstacker: zone-on-demand, replacing the zone
            # favourites the app removed.
            (DOMAIN, "clean_zone"),
            (DOMAIN, "set_quiet_hours"),
            (DOMAIN, "smart_start"),
            (DOMAIN, "cancel_waiting_start"),
            (DOMAIN, "clean_sequence"),
            (DOMAIN, "reset_filter"),
            (DOMAIN, "reset_brush"),
            (DOMAIN, "reset_battery"),
            (DOMAIN, "reset_pad"),
            # IA74-MAINT (v2.7.0)
            (DOMAIN, "reset_wheel_cleaning"),
            (DOMAIN, "reset_contact_cleaning"),
            (DOMAIN, "reset_bin_cleaning"),
            (DOMAIN, "reset_robot_profile"),
            # ADVANCE-ROOM-V2 (v2.8.0)
            (DOMAIN, "advance_room"),
            (DOMAIN, "run_favorite"),
            # v3.2.0 ANOMALY-EXPLAIN
            (DOMAIN, "explain_mission"),
            (DOMAIN, "exclude_mission_from_learning"),
            # 4.6.0 A5
            (DOMAIN, "retry_missed_rooms"),
            # 4.6.0 B6, B8 -- response actions
            (DOMAIN, "get_rooms"),
            (DOMAIN, "get_missions"),
            (DOMAIN, "get_mission"),
            (DOMAIN, "plan_clean"),
            # 4.6.0 A1
            (DOMAIN, "debug_capture_start"),
            (DOMAIN, "debug_capture_stop"),
            (DOMAIN, "debug_capture_get"),
            # 4.7.0 -- mission recording
            (DOMAIN, "mission_recording_start"),
            (DOMAIN, "mission_recording_stop"),
            (DOMAIN, "mission_recording_get"),
            # v3.3.0 ROOM-SCHED
            (DOMAIN, "clean_overdue_rooms"),
            # v3.3.0 SMART-ORDER
            (DOMAIN, "auto_clean_dirty_rooms"),
            # v3.5.0 FULL-BACKUP
            (DOMAIN, "create_backup"),
            (DOMAIN, "restore_backup"),
            # v4.0.0a23 -- Prime schedule writes, contributed in #49.
            # Registered from prime_schedule_services.py rather than
            # here: they share the read-modify-write-under-lock
            # discipline with prime_schedule_switch.py.
            (DOMAIN, "create_schedule"),
            (DOMAIN, "update_schedule"),
            (DOMAIN, "delete_schedule"),
            # 4.5.0 -- the maintenance entries, both generations
            (DOMAIN, "maintenance_done"),
            (DOMAIN, "maintenance_snooze"),
            (DOMAIN, "maintenance_forget_learned"),
        }
        assert expected == set(registered.keys())

    def test_register_is_idempotent(self):
        """Calling register twice does not duplicate or error."""
        from custom_components.roomba_plus.services import async_register_services
        from custom_components.roomba_plus.const import DOMAIN

        hass, registered = self._make_hass()
        async_register_services(hass)
        first_handler = registered[(DOMAIN, "clean_room")]
        async_register_services(hass)
        # Handler not replaced on second call
        assert registered[(DOMAIN, "clean_room")] is first_handler
        assert len(registered) == 39

    # THE REMOVAL TESTS ARE GONE WITH THE REMOVAL (4.2.11, quality scale:
    # action-setup). Services used to disappear when the last entry
    # unloaded; they are now registered once in async_setup and stay for
    # the whole run. What replaces the old contract is below and in
    # TestServiceGuard.

    def test_async_setup_registers_the_services_before_any_entry(self):
        """So an automation can be validated while no robot is loaded."""
        import asyncio

        from custom_components.roomba_plus import async_setup
        from custom_components.roomba_plus.const import DOMAIN

        hass, registered = self._make_hass()
        assert asyncio.run(async_setup(hass, {})) is True
        assert (DOMAIN, "clean_room") in registered
        assert len(registered) == 39


class TestConfCleanDelayMin:
    def test_constant_defined(self):
        from custom_components.roomba_plus.const import CONF_CLEAN_DELAY_MIN
        assert CONF_CLEAN_DELAY_MIN == "clean_delay_min"

    def test_default_is_zero(self):
        from custom_components.roomba_plus.const import DEFAULT_CLEAN_DELAY_MIN
        assert DEFAULT_CLEAN_DELAY_MIN == 0


class TestCleanSequenceSchema:
    def test_schema_requires_entity_id(self):
        import voluptuous as vol
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        with pytest.raises(vol.error.MultipleInvalid):
            _CLEAN_SEQUENCE_SCHEMA({"target_entity_id": "vacuum.b"})

    def test_schema_requires_target_entity_id(self):
        import voluptuous as vol
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        with pytest.raises(vol.error.MultipleInvalid):
            _CLEAN_SEQUENCE_SCHEMA({"entity_id": "vacuum.a"})

    def test_schema_defaults_require_completed_true(self):
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        result = _CLEAN_SEQUENCE_SCHEMA({
            "entity_id": "vacuum.a",
            "target_entity_id": "vacuum.b",
        })
        assert result["require_completed"] is True

    def test_schema_defaults_delay_zero(self):
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        result = _CLEAN_SEQUENCE_SCHEMA({
            "entity_id": "vacuum.a",
            "target_entity_id": "vacuum.b",
        })
        assert result["delay_minutes"] == 0

    def test_schema_accepts_require_completed_false(self):
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        result = _CLEAN_SEQUENCE_SCHEMA({
            "entity_id": "vacuum.a",
            "target_entity_id": "vacuum.b",
            "require_completed": False,
        })
        assert result["require_completed"] is False

    def test_schema_accepts_delay_minutes(self):
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        result = _CLEAN_SEQUENCE_SCHEMA({
            "entity_id": "vacuum.a",
            "target_entity_id": "vacuum.b",
            "delay_minutes": 15,
        })
        assert result["delay_minutes"] == 15

    def test_delay_clamped_at_60(self):
        import voluptuous as vol
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        with pytest.raises(vol.error.MultipleInvalid):
            _CLEAN_SEQUENCE_SCHEMA({
                "entity_id": "vacuum.a",
                "target_entity_id": "vacuum.b",
                "delay_minutes": 61,
            })

    def test_delay_min_is_zero(self):
        from custom_components.roomba_plus.services import _CLEAN_SEQUENCE_SCHEMA
        result = _CLEAN_SEQUENCE_SCHEMA({
            "entity_id": "vacuum.a",
            "target_entity_id": "vacuum.b",
            "delay_minutes": 0,
        })
        assert result["delay_minutes"] == 0


class TestCleanSequenceConstant:
    def test_service_constant_defined(self):
        from custom_components.roomba_plus.const import SERVICE_CLEAN_SEQUENCE
        assert SERVICE_CLEAN_SEQUENCE == "clean_sequence"

    def test_service_in_services_module(self):
        # Verify the handler and schema are importable
        from custom_components.roomba_plus.services import (
            _CLEAN_SEQUENCE_SCHEMA,
            async_handle_clean_sequence,
        )
        assert callable(async_handle_clean_sequence)
        assert _CLEAN_SEQUENCE_SCHEMA is not None


class TestFireMaintenanceResetEvent:
    """v2.9.0 LOGBOOK — _fire_maintenance_reset_event() shared helper."""

    def test_payload_with_hours(self):
        from custom_components.roomba_plus.services import _fire_maintenance_reset_event
        from custom_components.roomba_plus.const import EVENT_MAINTENANCE_RESET

        hass = hass_mock()
        entry = _make_config_entry(entry_id="e1", title="Roomba 980")

        _fire_maintenance_reset_event(hass, entry, "filter", 142)

        hass.bus.async_fire.assert_called_once_with(
            EVENT_MAINTENANCE_RESET,
            {"entry_id": "e1", "name": "Roomba 980", "component": "filter", "hours": 142},
        )

    def test_payload_without_hours(self):
        """Calendar-based inspect resets (wheel/contact/bin) have no hr baseline."""
        from custom_components.roomba_plus.services import _fire_maintenance_reset_event

        hass = hass_mock()
        entry = _make_config_entry()

        _fire_maintenance_reset_event(hass, entry, "wheel", None)

        payload = hass.bus.async_fire.call_args[0][1]
        assert payload["hours"] is None
        assert payload["component"] == "wheel"


class TestHandleSmartStartConnectionTypeBranching:
    """NEW (this session) -- async_handle_smart_start() used to
    unconditionally call data.roomba.start whenever no blocking_manager
    was configured for the entry, regardless of tier -- a real crash
    (AttributeError) for any Prime entry with no CONF_BLOCKING_SENSORS
    set, which is the common case (blocking sensors are opt-in)."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    def _make_call(self, hass, rooms=None, override=False):
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.test"]}
        if rooms is not None:
            call.data["rooms"] = rooms
        if override:
            call.data["override_blocking"] = override
        return call

    def _patch_entity_registry(self, config_entry_id="entry1"):
        ent_reg = MagicMock()
        ent_reg.async_get.return_value = _make_entity_registry_entry(config_entry_id)
        return patch(
            "custom_components.roomba_plus.services.er.async_get",
            return_value=ent_reg,
        )

    @pytest.mark.asyncio
    async def test_prime_no_blocking_manager_calls_send_simple_command(self):
        """THE crash fix itself."""
        from custom_components.roomba_plus.services import async_handle_smart_start
        from custom_components.roomba_plus.models import ConnectionType

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blocking_manager = None
        entry.runtime_data.prime_robot = AsyncMock()
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
        hass.config_entries.async_get_entry.return_value = entry

        with self._patch_entity_registry("entry1"):
            await async_handle_smart_start(self._make_call(hass))

        entry.runtime_data.prime_robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_a_paused_prime_mission_is_resumed(self):
        """#379: a `start` would end it and begin a new one."""
        from custom_components.roomba_plus.services import async_handle_smart_start
        from custom_components.roomba_plus.models import ConnectionType

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        data = entry.runtime_data
        data.connection_type, data.roomba = ConnectionType.CLOUD_ONLY, None
        data.blocking_manager, data.sent_commands = None, []
        data.prime_robot = AsyncMock()
        data.prime_status_coordinator.data = {"ro-currentstate": {"cleanMissionStatus": {"phase": "stop", "cycle": "clean"}}}
        hass.config_entries.async_get_entry.return_value = entry
        with self._patch_entity_registry("entry1"):
            await async_handle_smart_start(self._make_call(hass))
        data.prime_robot.send_simple_command.assert_awaited_once_with("resume")
        assert [c["verb"] for c in data.sent_commands] == ["resume"]

    @pytest.mark.asyncio
    async def test_a_prime_start_the_broker_did_not_take_is_an_error(self):
        """The result was recorded and nothing else: the service returned
        as if the robot had been told (KONZEPT_4_7_BEFEHLSBAU, E5)."""
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.services import async_handle_smart_start

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blocking_manager = None
        entry.runtime_data.prime_robot = AsyncMock()
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
        entry.runtime_data.prime_robot.send_simple_command.return_value = False
        hass.config_entries.async_get_entry.return_value = entry
        with self._patch_entity_registry("entry1"), pytest.raises(HomeAssistantError):
            await async_handle_smart_start(self._make_call(hass))

    @pytest.mark.asyncio
    async def test_classic_no_blocking_manager_still_calls_roomba_start(self):
        """Unaffected by the fix -- the pre-existing Classic path."""
        from custom_components.roomba_plus.services import async_handle_smart_start
        from custom_components.roomba_plus.models import ConnectionType

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        entry.runtime_data.blocking_manager = None
        started = []
        # `send_command("start")`, because that is what roombapy has.
        # This fixture used to set `.start` on the mock -- an attribute
        # `roombapy.Roomba` does not define -- so the test supplied the
        # very thing the production path was missing.
        # And async, because roombapy 2.x made it a coroutine.
        async def _send(cmd):
            started.append(cmd)

        entry.runtime_data.roomba.send_command = _send
        hass.config_entries.async_get_entry.return_value = entry
        hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *a: fn(*a)
        )

        with self._patch_entity_registry("entry1"):
            await async_handle_smart_start(self._make_call(hass))

        assert started == ["start"]

    @pytest.mark.asyncio
    async def test_prime_with_rooms_now_delegates_instead_of_refusing(self):
        """REVERSED (this session). This test used to assert a
        Prime-specific refusal whose stated reason was that region
        commands "have had zero effect in two live field tests".

        That was true when written and is not any more: region cleaning
        is confirmed working on real Prime hardware, from a saved
        favorite and built from scratch. The blocker was a missing
        `initiator` field and two wrong wire keys, not the transport.

        A refusal justified by a finding is only as good as the finding.
        A Prime robot with a backend now goes through to clean_room like
        any other."""
        from custom_components.roomba_plus.services import async_handle_smart_start
        from custom_components.roomba_plus.models import ConnectionType
        from homeassistant.exceptions import ServiceValidationError

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.prime_robot = MagicMock()
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
        # No blocking manager: sends smart_start down the delegating
        # branch, which is the one this test is about.
        entry.runtime_data.blocking_manager = None
        hass.config_entries.async_get_entry.return_value = entry
        hass.services.async_call = AsyncMock()

        with self._patch_entity_registry("entry1"):
            await async_handle_smart_start(self._make_call(hass, rooms=["Kitchen"]))

        # Delegated to clean_room rather than refused. What happens
        # after that is clean_room's business, and it has its own tests.
        assert hass.services.async_call.await_args is not None

    @pytest.mark.asyncio
    async def test_blocking_manager_present_delegates_regardless_of_tier(self):
        """Untouched by this session's fix -- confirms the existing
        blocking_manager delegation path still works exactly as before."""
        from custom_components.roomba_plus.services import async_handle_smart_start
        from custom_components.roomba_plus.models import ConnectionType

        hass = hass_mock()
        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blocking_manager = AsyncMock()
        hass.config_entries.async_get_entry.return_value = entry

        with self._patch_entity_registry("entry1"):
            await async_handle_smart_start(self._make_call(hass, override=True))

        entry.runtime_data.blocking_manager.check_and_start.assert_awaited_once_with(None, True)


class TestTheResetActionsAreMaintenanceDone:
    """4.8-11: `reset_*` are aliases of `maintenance_done` where the list
    has the entry. The bin has no care task, the wheels and contacts have
    one only with care reminders on: those still reset in the store, as
    before 4.8 (review 4.8, C2). A real tracker, not a mock -- the mock
    is what let the failing aliases through."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("care", [False, True])
    @pytest.mark.parametrize("part", ["filter", "brush", "battery", "pad", "wheel", "contact", "bin"])
    async def test_every_alias_resets_and_announces(self, hass, part, care):
        from datetime import timedelta

        from homeassistant.util import dt as dt_util

        from custom_components.roomba_plus.const import EVENT_MAINTENANCE_RESET
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore
        from tests.test_maintenance_store import _tracker

        store = MaintenanceStore(care_since=(dt_util.now() - timedelta(days=40)).isoformat())
        tracker = _tracker(hass, store=store, options={"care_reminders": care})
        await tracker.async_refresh()
        data = tracker.config_entry.runtime_data
        data.maintenance = tracker
        data.maintenance_store = store
        entry = tracker.config_entry
        heard = []
        hass.bus.async_listen(EVENT_MAINTENANCE_RESET, heard.append)
        call = SimpleNamespace(hass=hass, service=f"reset_{part}",
                               data={"entity_id": ["vacuum.robo"]})
        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=entry), patch(
            "custom_components.roomba_plus.maintenance_model._async_push_part_reset_to_cloud",
            AsyncMock(),
        ), patch.object(svc, "async_forget_old_battery", AsyncMock()), patch(
            "custom_components.roomba_plus.maintenance_model.async_forget_old_battery", AsyncMock(),
        ):
            await svc._handle_reset_service(hass, call, part)
        await hass.async_block_till_done()
        assert [e.data["component"] for e in heard] == [part], (part, care)

    @pytest.mark.asyncio
    async def test_an_entry_the_list_has_goes_through_the_tracker(self):
        tracker = MagicMock()
        tracker.item.return_value = SimpleNamespace(id="replace.filter")
        tracker.async_done = AsyncMock()
        entry = SimpleNamespace(domain=DOMAIN, runtime_data=SimpleNamespace(maintenance=tracker))
        call = SimpleNamespace(hass=MagicMock(), service="reset_filter",
                               data={"entity_id": ["vacuum.robo"]})
        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=entry):
            await svc._handle_reset_service(call.hass, call, "filter")
        tracker.async_done.assert_awaited_once_with("replace.filter", via="action")


    @pytest.mark.asyncio
    @pytest.mark.parametrize("brushes,outcome", [
        (("69",), "reset"), (("69", "71"), "refused"),
    ])
    async def test_a_prime_brush_is_reset_at_iRobot_or_the_action_says_which(
        self, hass, brushes, outcome,
    ):
        """Two Prime parts of one role are listed by number; the action
        reset the local store only and said it was done (review of
        1706010, F4)."""
        from homeassistant.exceptions import ServiceValidationError

        from tests.test_maintenance_store import _prime_part, _tracker

        robot = MagicMock()
        robot.reset_robot_parts = AsyncMock(return_value={"num_parts": 1})
        tracker = _tracker(hass, prime=True, robot=robot,
                           parts={pid: _prime_part(pid, used=10, left=0) for pid in brushes})
        await tracker.async_refresh()
        tracker.config_entry.runtime_data.maintenance = tracker
        call = SimpleNamespace(hass=hass, service="reset_brush",
                               data={"entity_id": ["vacuum.robo"]})
        with patch.object(svc, "_resolve_config_entry_from_entity",
                          return_value=tracker.config_entry):
            if outcome == "reset":
                await svc._handle_reset_service(hass, call, "brush")
                robot.reset_robot_parts.assert_awaited_once_with(["69"])
            else:
                with pytest.raises(ServiceValidationError) as err:
                    await svc._handle_reset_service(hass, call, "brush")
                assert err.value.translation_key == "reset_ambiguous"
                robot.reset_robot_parts.assert_not_awaited()


class TestTheBatteryResetActionForgetsTheOldPack:
    """4.4.1, @azrael: the action and the button reset the same way."""

    @pytest.mark.asyncio
    async def test_the_profile_forgets_and_is_saved(self):
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
        from custom_components.roomba_plus.services import async_forget_old_battery

        profile = RobotProfileStore()
        profile.last_estcap_mah = 436.0
        profile.async_save = AsyncMock()
        entry = MagicMock()
        entry.runtime_data.robot_profile_store = profile
        await async_forget_old_battery(MagicMock(), entry)
        assert profile.last_estcap_mah is None
        profile.async_save.assert_awaited_once()
        entry.runtime_data.robot_profile_store = None
        await async_forget_old_battery(MagicMock(), entry)   # nothing to forget


# ── CLEAN-ROOM-PER-ROOM-PASSES (v2.9.0) ──────────────────────────────────────

class TestCleanRoomTwoPassSchema:
    """Bugfix found while implementing CLEAN-ROOM-PER-ROOM-PASSES: two_pass
    was documented in services.yaml and read by the handler, but missing
    from the registered voluptuous schema entirely — any caller going
    through real schema validation (YAML automations, Developer Tools UI)
    was rejected with 'extra keys not allowed @ data[\"two_pass\"]'.
    """

    def _captured_schema(self):
        """Register services against a hass stub that records the real
        schema objects, so we can validate payloads against them directly."""
        from custom_components.roomba_plus.services import async_register_services
        from custom_components.roomba_plus.const import DOMAIN

        schemas = {}

        class _Services:
            def has_service(self, domain, name):
                return (domain, name) in schemas

            def async_register(self, domain, name, handler, schema=None,
                               supports_response=None):
                schemas[(domain, name)] = schema

        class _FakeHass:
            services = _Services()

        async_register_services(_FakeHass())
        return schemas[(DOMAIN, "clean_room")]

    def test_two_pass_accepted_by_real_schema(self):
        schema = self._captured_schema()
        # Must not raise — this is the exact payload shape services.yaml
        # has always documented as valid.
        result = schema({
            "entity_id": "vacuum.test",
            "room_name": "Kitchen",
            "two_pass": True,
        })
        assert result["two_pass"] is True

    def test_room_passes_accepted_by_real_schema(self):
        schema = self._captured_schema()
        result = schema({
            "entity_id": "vacuum.test",
            "room_passes": [
                {"name": "Kitchen", "two_pass": True},
                {"name": "Hallway"},
            ],
        })
        assert result["room_passes"][0]["name"] == "Kitchen"
        assert result["room_passes"][0]["two_pass"] is True
        assert "two_pass" not in result["room_passes"][1]

    def test_room_name_no_longer_required_at_schema_level(self):
        """room_passes is now a valid alternative to room_name."""
        schema = self._captured_schema()
        result = schema({
            "entity_id": "vacuum.test",
            "room_passes": [{"name": "Kitchen"}],
        })
        assert "room_name" not in result


def _make_clean_room_call(hass, entity_id="vacuum.test", **data):
    """Build a minimal ServiceCall-like object for async_handle_clean_room."""
    call = MagicMock()
    call.hass = hass
    call.data = {"entity_id": [entity_id], "ordered": True, **data}
    return call


def _make_smart_config_entry(*, zone_data, two_pass_state=False, global_two_pass=None):
    from custom_components.roomba_plus.models import MapCapability

    config_entry = entry_mock()
    config_entry.options = {"smart_zone_data": zone_data}
    data = config_entry.runtime_data
    data.map_capability = MapCapability.SMART
    data.has_cloud = False
    data.roomba_reported_state.return_value = {
        "lastCommand": {"pmap_id": "map_a", "user_pmapv_id": "ts1"},
        "cleanMissionStatus": {"notReady": 0},
        "noAutoPasses": False,
        "twoPass": two_pass_state,
    }
    data.roomba.send_command = AsyncMock()
    return config_entry


class TestCleanRoomPerRoomPasses:
    """End-to-end coverage for the room_passes per-room two_pass resolution,
    exercised against the real async_handle_clean_room handler."""

    ZONE_DATA = {
        "3": {"name": "Kitchen", "pmap_id": "map_a"},
        "5": {"name": "Hallway", "pmap_id": "map_a"},
    }

    def _make_hass(self, config_entry):
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = config_entry

        async def _run_executor(func, *args):
            return func(*args)
        hass.async_add_executor_job = AsyncMock(side_effect=_run_executor)
        return hass

    @pytest.mark.asyncio
    async def test_room_name_and_room_passes_conflict_raises(self):
        from custom_components.roomba_plus.services import async_handle_clean_room

        hass = hass_mock()
        call = _make_clean_room_call(
            hass, room_name="Kitchen",
            room_passes=[{"name": "Hallway"}],
        )
        with pytest.raises(Exception) as exc_info:
            await async_handle_clean_room(call)
        assert "room_name_and_room_passes_conflict" in str(
            getattr(exc_info.value, "translation_key", "")
        ) or "room_name" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_neither_room_name_nor_room_passes_raises(self):
        from custom_components.roomba_plus.services import async_handle_clean_room

        hass = hass_mock()
        call = _make_clean_room_call(hass)
        with pytest.raises(Exception) as exc_info:
            await async_handle_clean_room(call)
        assert "room_name_or_room_passes_required" in str(
            getattr(exc_info.value, "translation_key", "")
        ) or "room_name" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_empty_room_passes_raises_no_rooms_resolved(self):
        """room_passes=[] passes the 'exactly one of' checks but yields no rooms.

        Bug-hunt regression: an empty array is not None, so it slips past both
        'provide either' guards and room_names becomes [], which name
        matching returns as [] without raising (it only raises on *unknown*
        names). The explicit guard must raise no_rooms_resolved instead of
        an IndexError on the empty list.
        """
        from custom_components.roomba_plus.services import async_handle_clean_room

        config_entry = _make_smart_config_entry(zone_data=self.ZONE_DATA, two_pass_state=False)
        hass = self._make_hass(config_entry)
        ent_reg_entry = MagicMock()
        ent_reg_entry.config_entry_id = "ce1"

        call = _make_clean_room_call(hass, room_passes=[])
        with patch("custom_components.roomba_plus.services.er.async_get") as mock_er:
            mock_er.return_value.async_get.return_value = ent_reg_entry
            with pytest.raises(Exception) as exc_info:
                await async_handle_clean_room(call)
        # Must be the guarded validation error, NOT an IndexError
        assert not isinstance(exc_info.value, IndexError)
        assert "no_rooms_resolved" in str(
            getattr(exc_info.value, "translation_key", "")
        ) or "room" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_per_room_two_pass_applied_independently(self):
        from custom_components.roomba_plus.services import async_handle_clean_room

        config_entry = _make_smart_config_entry(zone_data=self.ZONE_DATA, two_pass_state=False)
        hass = self._make_hass(config_entry)
        ent_reg_entry = MagicMock()
        ent_reg_entry.config_entry_id = "ce1"

        call = _make_clean_room_call(
            hass,
            room_passes=[
                {"name": "Kitchen", "two_pass": True},
                {"name": "Hallway"},
            ],
        )
        with patch("custom_components.roomba_plus.services.er.async_get") as mock_er:
            mock_er.return_value.async_get.return_value = ent_reg_entry
            await async_handle_clean_room(call)

        sent_params = config_entry.runtime_data.roomba.send_command.await_args[0][1]
        regions_by_id = {r["region_id"]: r for r in sent_params["regions"]}
        assert regions_by_id["3"]["params"]["twoPass"] is True   # Kitchen — explicit override
        assert regions_by_id["5"]["params"]["twoPass"] is False  # Hallway — falls back to robot state

    @pytest.mark.asyncio
    async def test_global_two_pass_fallback_when_room_omits_override(self):
        from custom_components.roomba_plus.services import async_handle_clean_room

        config_entry = _make_smart_config_entry(zone_data=self.ZONE_DATA, two_pass_state=False)
        hass = self._make_hass(config_entry)
        ent_reg_entry = MagicMock()
        ent_reg_entry.config_entry_id = "ce1"

        call = _make_clean_room_call(
            hass,
            two_pass=True,  # global override
            room_passes=[{"name": "Kitchen"}, {"name": "Hallway"}],
        )
        with patch("custom_components.roomba_plus.services.er.async_get") as mock_er:
            mock_er.return_value.async_get.return_value = ent_reg_entry
            await async_handle_clean_room(call)

        sent_params = config_entry.runtime_data.roomba.send_command.await_args[0][1]
        for region in sent_params["regions"]:
            assert region["params"]["twoPass"] is True

    @pytest.mark.asyncio
    async def test_per_room_override_takes_priority_over_global(self):
        from custom_components.roomba_plus.services import async_handle_clean_room

        config_entry = _make_smart_config_entry(zone_data=self.ZONE_DATA, two_pass_state=False)
        hass = self._make_hass(config_entry)
        ent_reg_entry = MagicMock()
        ent_reg_entry.config_entry_id = "ce1"

        call = _make_clean_room_call(
            hass,
            two_pass=True,  # global override says True...
            room_passes=[{"name": "Kitchen", "two_pass": False}],  # ...but Kitchen explicitly says False
        )
        with patch("custom_components.roomba_plus.services.er.async_get") as mock_er:
            mock_er.return_value.async_get.return_value = ent_reg_entry
            await async_handle_clean_room(call)

        sent_params = config_entry.runtime_data.roomba.send_command.await_args[0][1]
        assert sent_params["regions"][0]["params"]["twoPass"] is False


class TestCleanRoomSmartGateMessage:
    """The non-SMART rejection must name the Braava jet m6 and point at the
    real condition (a finalized Smart Map), not just an i7/s9/j model list.

    Regression guard for the misleading message that omitted the m6 — the exact
    model a field user (KingAnt) reported with. SMART capability is detected
    from persistent pmaps, not a hardcoded model list, so a finalized m6 map
    qualifies and the user-facing text must reflect that.
    """

    def _make_non_smart_call(self, hass, capability):
        from custom_components.roomba_plus.models import MapCapability

        config_entry = entry_mock()
        config_entry.options = {"smart_zone_data": {}}
        data = config_entry.runtime_data
        data.map_capability = capability
        hass.config_entries.async_get_entry.return_value = config_entry

        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.test"], "room_name": "Kitchen",
                     "ordered": True}
        return call

    @pytest.mark.asyncio
    @pytest.mark.parametrize("capability_name", ["NONE", "EPHEMERAL"])
    async def test_message_mentions_m6_and_finalized_map(self, capability_name):
        from custom_components.roomba_plus.services import async_handle_clean_room
        from custom_components.roomba_plus.models import MapCapability

        capability = getattr(MapCapability, capability_name)
        hass = hass_mock()
        call = self._make_non_smart_call(hass, capability)

        with pytest.raises(Exception) as exc_info:
            await async_handle_clean_room(call)

        msg = str(exc_info.value)
        # The corrected message names the m6 and the real precondition.
        assert "m6" in msg, f"message should mention Braava jet m6: {msg!r}"
        assert "Smart Map" in msg
        # And keeps the stable translation key for localized clients.
        assert getattr(exc_info.value, "translation_key", "") == "not_smart_map"


# ── Local reference implementations ──────────────────────────────────────────
# These mirror the production helpers so we can test logic in isolation.
# The TestResolveRoomsProduction class tests the real implementation directly.

def _mission_record(
    id="m_1", duration_min=60, area_sqft=200.0, recharge_min=0, dirt=10,
    npicks_delta=0, error_code=None,
):
    from datetime import datetime, timezone
    return record_of({
        "id": id, "duration_min": duration_min, "area_sqft": area_sqft,
        "recharge_min": recharge_min, "dirt": dirt,
        "npicks_delta": npicks_delta, "error_code": error_code,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "result": "completed",
    })


def _make_mission_store(records):
    from custom_components.roomba_plus.mission_store import MissionStore
    store = MissionStore()
    store._records = records
    return store


class TestExplainMission:
    """v3.2.0 ANOMALY-EXPLAIN — async_handle_explain_mission."""

    def _make_call(self, entity_id="sensor.x_health_score", mission_id=None):
        call = MagicMock()
        data = {"entity_id": entity_id}
        if mission_id is not None:
            data["mission_id"] = mission_id
        call.data = data
        return call

    async def _run(self, mission_store, mission_id=None,
                    entity_id="sensor.x_health_score"):
        from custom_components.roomba_plus.services import async_handle_explain_mission
        entry = _make_config_entry(entry_id="e1")
        entry.runtime_data.mission_store = mission_store
        call = self._make_call(entity_id=entity_id, mission_id=mission_id)
        call.hass.config_entries.async_get_entry.return_value = entry

        ent_reg = MagicMock()
        ent_reg.async_get.return_value = _make_entity_registry_entry("e1")
        with patch(
            "custom_components.roomba_plus.services.er.async_get",
            return_value=ent_reg,
        ):
            return await async_handle_explain_mission(call)

    @pytest.mark.asyncio
    async def test_entity_not_found_raises(self):
        from custom_components.roomba_plus.services import async_handle_explain_mission
        from homeassistant.exceptions import ServiceValidationError
        call = self._make_call()
        with patch(
            "custom_components.roomba_plus.services.er.async_get",
        ) as mock_er:
            mock_er.return_value.async_get.return_value = None
            with pytest.raises(ServiceValidationError):
                await async_handle_explain_mission(call)

    @pytest.mark.asyncio
    async def test_no_mission_store_raises(self):
        from homeassistant.exceptions import ServiceValidationError
        with pytest.raises(ServiceValidationError):
            await self._run(mission_store=None)

    @pytest.mark.asyncio
    async def test_mission_id_not_found_raises(self):
        from homeassistant.exceptions import ServiceValidationError
        store = _make_mission_store([_mission_record(id="m_1")])
        with pytest.raises(ServiceValidationError):
            await self._run(store, mission_id="m_nonexistent")

    @pytest.mark.asyncio
    async def test_defaults_to_latest_when_no_mission_id(self):
        store = _make_mission_store([
            _mission_record(id="m_1"), _mission_record(id="m_2"),
        ])
        result = await self._run(store)
        assert result["mission_id"] == "m_2"

    @pytest.mark.asyncio
    async def test_explicit_mission_id_used(self):
        store = _make_mission_store([
            _mission_record(id="m_1"), _mission_record(id="m_2"),
        ])
        result = await self._run(store, mission_id="m_1")
        assert result["mission_id"] == "m_1"

    @pytest.mark.asyncio
    async def test_cloud_only_id_resolves_via_raw_records(self):
        """v3.3.1 bug-hunt fix — the service must resolve "c_{ts}" ids the
        same way the REST view (ExplainMissionView) does; previously only
        the REST view got this capability, contradicting the contract's
        "both delegate to the same logic" claim."""
        from custom_components.roomba_plus.services import async_handle_explain_mission
        store = _make_mission_store([])  # no local records
        entry = _make_config_entry(entry_id="e1")
        entry.runtime_data.mission_store = store
        entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions([
            {"startTime": 1700000000, "timestamp": 1700003600,
             "durationM": 42, "sqft": 300.0, "dirt": 5},
        ])
        call = self._make_call(mission_id="c_1700000000")
        call.hass.config_entries.async_get_entry.return_value = entry
        ent_reg = MagicMock()
        ent_reg.async_get.return_value = _make_entity_registry_entry("e1")
        with patch(
            "custom_components.roomba_plus.services.er.async_get",
            return_value=ent_reg,
        ):
            result = await async_handle_explain_mission(call)
        assert result["mission_id"] == "c_1700000000"

    @pytest.mark.asyncio
    async def test_cloud_only_id_no_match_raises(self):
        from custom_components.roomba_plus.services import async_handle_explain_mission
        from homeassistant.exceptions import ServiceValidationError
        store = _make_mission_store([])
        entry = _make_config_entry(entry_id="e1")
        entry.runtime_data.mission_store = store
        entry.runtime_data.cloud_coordinator.missions = entry.runtime_data.cloud_coordinator.cloud_missions = cloud_missions([])
        call = self._make_call(mission_id="c_9999999999")
        call.hass.config_entries.async_get_entry.return_value = entry
        ent_reg = MagicMock()
        ent_reg.async_get.return_value = _make_entity_registry_entry("e1")
        with patch(
            "custom_components.roomba_plus.services.er.async_get",
            return_value=ent_reg,
        ):
            with pytest.raises(ServiceValidationError):
                await async_handle_explain_mission(call)

    @pytest.mark.asyncio
    async def test_not_anomalous_when_stats_unavailable(self):
        """Fewer than 20 missions and no archive baseline → stats is None
        → anomaly_reason gracefully skipped, not an error."""
        store = _make_mission_store([_mission_record()])
        result = await self._run(store)
        assert result["is_anomalous"] is False
        assert result["anomaly_reason"] is None
        assert result["recommended_action"] is None

    @pytest.mark.asyncio
    async def test_anomaly_reason_and_recommendation_populated(self):
        """20 normal missions establish stats, the 21st is a clear
        obstacle_or_blockage case — full round-trip through real
        compute_rolling_stats(), not a stubbed stats dict."""
        normal = [
            _mission_record(id=f"m_{i}", duration_min=60, area_sqft=200.0)
            for i in range(20)
        ]
        anomalous = _mission_record(id="m_last", duration_min=200, area_sqft=30.0)
        store = _make_mission_store(normal + [anomalous])
        result = await self._run(store, mission_id="m_last")
        assert result["is_anomalous"] is True
        assert result["anomaly_reason"] == "obstacle_or_blockage"
        assert result["recommended_action"] is not None

    @pytest.mark.asyncio
    async def test_robot_lifted_true_when_npicks_delta_positive(self):
        store = _make_mission_store([_mission_record(npicks_delta=1)])
        result = await self._run(store)
        assert result["robot_lifted"] is True

    @pytest.mark.asyncio
    async def test_robot_lifted_false_when_npicks_delta_zero(self):
        store = _make_mission_store([_mission_record(npicks_delta=0)])
        result = await self._run(store)
        assert result["robot_lifted"] is False

    @pytest.mark.asyncio
    async def test_robot_lifted_false_when_npicks_delta_missing(self):
        """Older records recorded before ANOMALY-EXPLAIN shipped won't have
        this field at all — must default safely to False, not crash."""
        record = _mission_record()
        record.npicks_delta = None
        store = _make_mission_store([record])
        result = await self._run(store)
        assert result["robot_lifted"] is False

    @pytest.mark.asyncio
    async def test_error_code_passed_through(self):
        store = _make_mission_store([_mission_record(error_code=17)])
        result = await self._run(store)
        assert result["error_code"] == 17

    @pytest.mark.asyncio
    async def test_error_code_and_anomaly_reason_are_independent(self):
        """A mission can have both an error_code AND an anomaly_reason —
        neither should suppress the other."""
        normal = [
            _mission_record(id=f"m_{i}", duration_min=60, area_sqft=200.0)
            for i in range(20)
        ]
        both = _mission_record(
            id="m_last", duration_min=200, area_sqft=30.0, error_code=224,
        )
        store = _make_mission_store(normal + [both])
        result = await self._run(store, mission_id="m_last")
        assert result["anomaly_reason"] == "obstacle_or_blockage"
        assert result["error_code"] == 224


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 ROOM-SCHED — clean_overdue_rooms service
# ─────────────────────────────────────────────────────────────────────────────

from custom_components.roomba_plus.models import MapCapability
import datetime as dt
from types import SimpleNamespace

from freezegun import freeze_time
from homeassistant.exceptions import ServiceValidationError as ServiceValidationError_m
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.roomba_plus import services as svc
from custom_components.roomba_plus.const import DOMAIN
from pytest_homeassistant_custom_component.common import async_mock_service
from custom_components.roomba_plus.models import ConnectionType


class TestCleanOverdueRooms:
    """v3.3.0 ROOM-SCHED — SMART-only guard, no-op semantics, worst-first
    delegation to clean_room (shared merge rule with the sensor)."""

    def _entry(self, tier, records=None, options=None):
        from custom_components.roomba_plus.mission_store import MissionStore
        entry = MagicMock()
        entry.options = options or {}
        data = entry.runtime_data
        data.map_capability = tier
        ms = MissionStore()
        ms._records = records or []
        data.mission_store = ms
        data.has_cloud = True
        data.cloud_coordinator.regions = [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
        ]
        # v3.3.0 SMART-ORDER routing — explicit None: an auto-MagicMock
        # aligner would engage the route optimizer with mock garbage.
        data.umf_aligner = None
        return entry

    def _call(self, hass, entry, **extra):
        hass.config_entries.async_get_entry.return_value = entry
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.test"], **extra}
        return call

    @staticmethod
    def _rec(i, ended, rids):
        return record_of({"id": f"m_{i}", "ended_at": ended,
                "timeline": {"finEvents": [
                    {"type": "room", "room": {"rid": r, "status": 0}}
                    for r in rids]}})

    @pytest.mark.asyncio
    async def test_ephemeral_raises_clear_error(self):
        from custom_components.roomba_plus.services import (
            async_handle_clean_overdue_rooms,
        )
        entry = self._entry(MapCapability.EPHEMERAL)
        hass = hass_mock()
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            with pytest.raises(Exception) as exc:
                await async_handle_clean_overdue_rooms(call)
        assert "not_smart_map" in str(getattr(exc.value, "translation_key", ""))
        hass.services.async_call.assert_not_called()

    @pytest.mark.asyncio
    async def test_nothing_overdue_is_noop_not_error(self):
        from custom_components.roomba_plus.services import (
            async_handle_clean_overdue_rooms,
        )
        # Single visit per room → insufficient_data → never overdue
        entry = self._entry(MapCapability.SMART, records=[
            self._rec(1, "2026-07-03T10:00:00+00:00", ["7", "9"]),
        ])
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            await async_handle_clean_overdue_rooms(call)  # must not raise
        hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_overdue_rooms_delegated_worst_first(self):
        from custom_components.roomba_plus.services import (
            async_handle_clean_overdue_rooms,
        )
        # Kitchen: 4-day cadence, 12d since last → factor 3 (configured daily→12)
        # Hall: regular 2-day cadence, 5d since last
        recs = []
        for i, d in enumerate(["06-10", "06-14", "06-18", "06-22"]):
            recs.append(self._rec(i, f"2026-{d}T10:00:00+00:00", ["7"]))
        for i, d in enumerate(["06-23", "06-25", "06-27", "06-29"]):
            recs.append(self._rec(10 + i, f"2026-{d}T10:00:00+00:00", ["9"]))
        entry = self._entry(
            MapCapability.SMART, records=recs,
            options={"room_schedule": {"Kitchen": "daily", "Hall": "every_2_days"}},
        )
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
             patch("custom_components.roomba_plus.services.dt_util") as dt_m:
            from homeassistant.util import dt as real_dt
            dt_m.now.return_value = real_dt.parse_datetime(
                "2026-07-04T10:00:00+00:00"
            )
            er_m.return_value.async_get.return_value = ent
            await async_handle_clean_overdue_rooms(call)
        hass.services.async_call.assert_awaited_once()
        args = hass.services.async_call.call_args
        payload = args[0][2]
        # Worst-first: Kitchen (factor 12) before Hall (factor 2.5)
        assert payload["room_name"] == ["Kitchen", "Hall"]

    @pytest.mark.asyncio
    @freeze_time("2026-07-04 10:00:00")
    async def test_a_room_the_map_has_lost_is_not_started(self):
        """#300: it is never cleaned again, so it stayed overdue, and the
        start with it was refused."""
        from custom_components.roomba_plus.services import async_handle_clean_overdue_rooms

        entry = self._entry(MapCapability.NONE, records=[
            record_of({"id": f"p_{i}", "ended_at": f"2026-06-{day}T10:00:00+00:00",
             "timeline": {"finEvents": [{"type": "room", "room": {"rid": r, "status": 0}} for r in ("10", "19")]}})
            for i, day in enumerate((10, 12, 14, 16))
        ])
        data = entry.runtime_data
        data.has_cloud, data.cloud_coordinator = False, None
        data.connection_type = ConnectionType.CLOUD_ONLY
        data.prime_room_names = {"10": "Kitchen"}
        data.prime_former_room_names = {"19": "Raum1"}
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = SimpleNamespace(config_entry_id="ce1")
            await async_handle_clean_overdue_rooms(self._call(hass, entry))
        assert hass.services.async_call.call_args.args[2]["room_name"] == ["Kitchen"]

    @pytest.mark.asyncio
    async def test_max_rooms_caps_worst_first(self):
        from custom_components.roomba_plus.services import (
            async_handle_clean_overdue_rooms,
        )
        recs = []
        for i, d in enumerate(["06-10", "06-14", "06-18", "06-22"]):
            recs.append(self._rec(i, f"2026-{d}T10:00:00+00:00", ["7"]))
        for i, d in enumerate(["06-23", "06-25", "06-27", "06-29"]):
            recs.append(self._rec(10 + i, f"2026-{d}T10:00:00+00:00", ["9"]))
        entry = self._entry(
            MapCapability.SMART, records=recs,
            options={"room_schedule": {"Kitchen": "daily", "Hall": "daily"}},
        )
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry, max_rooms=1)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
             patch("custom_components.roomba_plus.services.dt_util") as dt_m:
            from homeassistant.util import dt as real_dt
            dt_m.now.return_value = real_dt.parse_datetime(
                "2026-07-04T10:00:00+00:00"
            )
            er_m.return_value.async_get.return_value = ent
            await async_handle_clean_overdue_rooms(call)
        payload = hass.services.async_call.call_args[0][2]
        assert payload["room_name"] == ["Kitchen"]


class TestAutoCleanDirtyRooms:
    """v3.3.0 SMART-ORDER — trust gate, whole-house fallback, dirtiest-
    first ordering, below-average exclusion."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    def _entry(self, records, dirt_index=None, velocity=None):
        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.robot_profile_store import (
            RobotProfileStore,
        )
        from custom_components.roomba_plus.room_dirt import RoomDirt
        entry = MagicMock()
        entry.options = {}
        data = entry.runtime_data
        # A CLASSIC entry: `prime_robot` is None, not a MagicMock.
        #
        # These tests assert on `roomba.start`, so they describe a local
        # robot -- but a bare MagicMock() answers truthy to every
        # attribute, so `if data.prime_robot is not None` took the Prime
        # branch and awaited a Mock. The fixture was describing a robot
        # that is both generations at once.
        data.prime_robot = None
        data.prime_rest = data.prime_robot
        # And the local client is awaited since roombapy 2.x -- the same
        # kind of mismatch as the one above, one layer down.
        data.roomba = robot_mock()
        data.map_capability = MapCapability.SMART
        ms = MissionStore(); ms._records = records
        data.mission_store = ms
        rps = RobotProfileStore()
        rps.room_dirt = RoomDirt.from_dict({"up": {
            rid: {"index": index, "counted_until": 1.0}
            for rid, index in (dirt_index or {}).items()
        }})
        data.cloud_coordinator.active_pmap_id = "up"
        data.robot_profile_store = rps
        data.has_cloud = True
        data.cloud_coordinator.regions = [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
        ]
        # v3.3.0 SMART-ORDER routing — explicit None: an auto-MagicMock
        # aligner would engage the route optimizer with mock garbage.
        data.umf_aligner = None
        return entry

    @staticmethod
    def _recs(rid, n):
        return [record_of({"id": f"m_{rid}_{i}", "ended_at": f"2026-06-{10+i:02d}T10:00:00+00:00",
                 "timeline": {"finEvents": [
                     {"type": "room", "room": {"rid": rid, "status": 0}}]}})
                for i in range(n)]

    def _call(self, hass, entry, **extra):
        hass.config_entries.async_get_entry.return_value = entry
        call = MagicMock(); call.hass = hass
        call.data = {"entity_id": ["vacuum.test"], **extra}
        return call

    @pytest.mark.asyncio
    async def test_ephemeral_raises(self):
        from custom_components.roomba_plus.services import (
            async_handle_auto_clean_dirty_rooms,
        )
        entry = self._entry([])
        entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        hass = hass_mock()
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            with pytest.raises(Exception) as exc:
                await async_handle_auto_clean_dirty_rooms(call)
        assert "not_smart_map" in str(getattr(exc.value, "translation_key", ""))

    @pytest.mark.asyncio
    async def test_thin_data_falls_back_to_whole_house(self):
        """Kitchen is the dirtiest room but has only 5 recorded cleanings
        — below the 10-mission trust gate → whole-house start, no
        room-targeted call."""
        from custom_components.roomba_plus.services import (
            async_handle_auto_clean_dirty_rooms,
        )
        entry = self._entry(
            self._recs("7", 5) + self._recs("9", 5),
            dirt_index={"7": 4.0, "9": 1.0},
        )
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        async def _run(func, *a): return func(*a)
        hass.async_add_executor_job = AsyncMock(side_effect=_run)
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            await async_handle_auto_clean_dirty_rooms(call)
        entry.runtime_data.roomba.send_command.assert_called_once_with("start")
        hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dirty_rooms_targeted_dirtiest_first(self):
        from custom_components.roomba_plus.services import (
            async_handle_auto_clean_dirty_rooms,
        )
        # Both rooms above average is impossible with 2 rooms unless equal;
        # use 3 rooms: two above average, one below.
        entry = self._entry(
            self._recs("7", 12) + self._recs("9", 12) + self._recs("4", 12),
            dirt_index={"7": 4.0, "9": 3.0, "4": 0.5},
        )
        entry.runtime_data.cloud_coordinator.regions = [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
            {"id": "4", "name": "Bedroom"},
        ]
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            await async_handle_auto_clean_dirty_rooms(call)
        payload = hass.services.async_call.call_args[0][2]
        # avg index = 2.5 → Kitchen (4.0) and Hall (3.0) qualify, desc order;
        # Bedroom (0.5, below average) excluded despite 12 visits
        assert payload["room_name"] == ["Kitchen", "Hall"]
        entry.runtime_data.roomba.start.assert_not_called()

    @pytest.mark.asyncio
    async def test_max_rooms_caps_dirtiest_first(self):
        from custom_components.roomba_plus.services import (
            async_handle_auto_clean_dirty_rooms,
        )
        entry = self._entry(
            self._recs("7", 12) + self._recs("9", 12) + self._recs("4", 12),
            dirt_index={"7": 4.0, "9": 3.0, "4": 0.5},
        )
        entry.runtime_data.cloud_coordinator.regions = [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
            {"id": "4", "name": "Bedroom"},
        ]
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry, max_rooms=1)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            await async_handle_auto_clean_dirty_rooms(call)
        assert hass.services.async_call.call_args[0][2]["room_name"] == ["Kitchen"]

    async def _prime(self, scores, where=None, shadows=None, **extra):
        """4.5.0: on Prime the Classic dirt index never qualified a room,
        so every call cleaned the whole house."""
        from custom_components.roomba_plus import services as svc_mod

        entry = self._entry([])
        robot = MagicMock()
        robot.get_clean_score_raw = AsyncMock(return_value=scores)
        robot.send_simple_command = AsyncMock(return_value=True)
        entry.runtime_data.prime_robot = robot
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
        if shadows is not None:
            from custom_components.roomba_plus.models import ConnectionType
            entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
            entry.runtime_data.roomba = None
            entry.runtime_data.prime_status_coordinator = MagicMock(data=shadows)
        entry.runtime_data.prime_selected_map_id = "M1"
        backend = MagicMock()
        backend.clean_rooms = AsyncMock()
        backend.where_the_robot_is = AsyncMock(return_value=where or (None, False))
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        call = self._call(hass, entry, **extra)
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
                patch.object(svc_mod, "async_get_room_cleaning_backend", return_value=backend):
            er_m.return_value.async_get.return_value = ent
            await svc_mod.async_handle_auto_clean_dirty_rooms(call)
        return backend, robot, hass

    @staticmethod
    def _scores(*pairs):
        return {"clean_score_ranges": [0.7],
                "regions": [{"region_id": r, "clean_score": v} for r, v in pairs]}

    @pytest.mark.asyncio
    async def test_prime_cleans_the_rooms_the_robot_rates_dirty(self):
        backend, robot, hass = await self._prime(self._scores(("10", 0.75), ("12", 0.95), ("4", 0.1)))
        robot.get_clean_score_raw.assert_awaited_once_with("M1")
        # Qualified with the map the scores were read for (4.5.0).
        backend.clean_rooms.assert_awaited_once_with(["M1/12", "M1/10"])
        hass.services.async_call.assert_not_awaited()
        robot.send_simple_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_prime_max_rooms_caps_them(self):
        backend, _r, _h = await self._prime(
            self._scores(("10", 0.75), ("12", 0.95)), max_rooms=1
        )
        backend.clean_rooms.assert_awaited_once_with(["M1/12"])

    @pytest.mark.asyncio
    async def test_prime_reads_the_floor_the_robot_is_on(self):
        """The map select is what somebody last looked at; the robot's
        own location comes first."""
        backend, robot, _h = await self._prime(
            self._scores(("12", 0.95)), where=("DOWNSTAIRS", True)
        )
        robot.get_clean_score_raw.assert_awaited_once_with("DOWNSTAIRS")
        backend.clean_rooms.assert_awaited_once_with(["DOWNSTAIRS/12"])

    @pytest.mark.asyncio
    async def test_prime_with_nothing_dirty_cleans_the_house(self):
        backend, robot, _h = await self._prime(self._scores(("4", 0.1)))
        backend.clean_rooms.assert_not_awaited()
        robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_prime_with_nothing_dirty_resumes_a_paused_mission(self):
        """#379, as smart_start does."""
        backend, robot, _h = await self._prime(self._scores(("4", 0.1)), shadows={"ro-currentstate": {"cleanMissionStatus": {"phase": "stop", "cycle": "clean"}}})
        backend.clean_rooms.assert_not_awaited()
        robot.send_simple_command.assert_awaited_once_with("resume")


class TestRouteOptimizeOrder:
    """v3.3.0 SMART-ORDER routing — greedy NN from the dock over UMF room
    centroids; selection stays dirt-/overdue-driven, only the ORDER of
    the selected set changes; graceful fallback without alignment."""

    def _aligner(self, centroids, dock=(0.0, 0.0)):
        a = MagicMock()
        a.aligned = True
        a.room_centroids_umf.return_value = centroids
        a.pose_to_umf.return_value = dock
        return a

    def test_nearest_neighbour_from_dock(self):
        from custom_components.roomba_plus.services import _route_optimize_order
        data = MagicMock()
        # Dock at (0,0); Hall nearest, then Kitchen, then Bedroom —
        # input order is dirt-sorted the other way around.
        data.umf_aligner = self._aligner({
            "7": (9000.0, 0.0),    # Kitchen — far
            "9": (1000.0, 0.0),    # Hall — nearest to dock
            "4": (10000.0, 500.0), # Bedroom — next to Kitchen
        })
        region_map = {"7": "Kitchen", "9": "Hall", "4": "Bedroom"}
        out = _route_optimize_order(
            data, ["Bedroom", "Kitchen", "Hall"], region_map
        )
        assert out == ["Hall", "Kitchen", "Bedroom"]

    def test_fallback_keeps_input_order(self):
        from custom_components.roomba_plus.services import _route_optimize_order
        region_map = {"7": "Kitchen", "9": "Hall"}
        # No aligner
        data = MagicMock(); data.umf_aligner = None
        assert _route_optimize_order(data, ["Kitchen", "Hall"], region_map) == [
            "Kitchen", "Hall"]
        # Aligner present but not aligned
        data.umf_aligner = MagicMock(); data.umf_aligner.aligned = False
        assert _route_optimize_order(data, ["Kitchen", "Hall"], region_map) == [
            "Kitchen", "Hall"]
        # Aligned but dock unmappable
        data.umf_aligner = self._aligner({"7": (1.0, 1.0), "9": (2.0, 2.0)},
                                         dock=None)
        assert _route_optimize_order(data, ["Kitchen", "Hall"], region_map) == [
            "Kitchen", "Hall"]

    def test_rooms_without_centroid_appended_in_order(self):
        from custom_components.roomba_plus.services import _route_optimize_order
        data = MagicMock()
        data.umf_aligner = self._aligner({
            "7": (5000.0, 0.0), "9": (1000.0, 0.0),
        })
        region_map = {"7": "Kitchen", "9": "Hall", "4": "Bedroom"}
        out = _route_optimize_order(
            data, ["Bedroom", "Kitchen", "Hall"], region_map
        )
        # Bedroom has no centroid → keeps its slot at the END; the two
        # positioned rooms are NN-ordered from the dock.
        assert out == ["Hall", "Kitchen", "Bedroom"]


class TestSeamSensorService:
    """Bug-hunt round 4 — sensor and service must resolve room names
    identically, incl. the UMF fallback when cloud regions are empty."""

    @pytest.mark.asyncio
    async def test_overdue_service_uses_umf_fallback_like_sensor(self):
        from custom_components.roomba_plus.services import (
            async_handle_clean_overdue_rooms,
        )
        from custom_components.roomba_plus.mission_store import MissionStore
        entry = MagicMock()
        entry.options = {"room_schedule": {"Kitchen": "daily"}}
        data = entry.runtime_data
        data.map_capability = MapCapability.SMART
        ms = MissionStore()
        # Kitchen (rid 7): 4 visits, 5 days since last → overdue at daily
        ms._records = [
            record_of({"id": f"m_{i}", "ended_at": f"2026-06-{20+i*2:02d}T10:00:00+00:00",
             "timeline": {"finEvents": [
                 {"type": "room", "room": {"rid": "7", "status": 0}}]}})
            for i in range(4)
        ]
        data.mission_store = ms
        # Cloud regions EMPTY (degraded window) — UMF aligner resolves
        data.has_cloud = True
        data.cloud_coordinator.regions = []
        data.umf_aligner.aligned = True
        data.umf_aligner.rid_to_name.return_value = {"7": "Kitchen"}
        hass = hass_mock()
        hass.services.async_call = AsyncMock()
        hass.config_entries.async_get_entry.return_value = entry
        call = MagicMock(); call.hass = hass
        call.data = {"entity_id": ["vacuum.test"]}
        ent = MagicMock(); ent.config_entry_id = "ce1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
             patch("custom_components.roomba_plus.services.dt_util") as dt_m:
            from homeassistant.util import dt as real_dt
            dt_m.now.return_value = real_dt.parse_datetime(
                "2026-07-04T10:00:00+00:00")
            er_m.return_value.async_get.return_value = ent
            await async_handle_clean_overdue_rooms(call)
        # Without the fix: merged rooms keyed by raw rid, config key
        # "Kitchen" never matches → learned/insufficient → no-op.
        hass.services.async_call.assert_awaited_once()
        assert hass.services.async_call.call_args[0][2]["room_name"] == ["Kitchen"]


# ── v3.5.0 FULL-BACKUP ────────────────────────────────────────────────────────


def _make_backup_hass(tmp_path):
    """A hass double whose async_add_executor_job really runs the blocking
    fn against a real (tmp_path-backed) filesystem — the ZIP read/write
    logic is exercised for real, not mocked away."""
    hass = hass_mock()
    # Any number of parts, as the real one: HA 2026.11's Store asks for
    # config.path(".storage", key) when it is built.
    hass.config.path.side_effect = lambda *parts: str(tmp_path.joinpath(*parts))

    async def _run_executor(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = AsyncMock(side_effect=_run_executor)
    return hass


def _make_backup_config_entry(entry_id="e1", blid="ABC123"):
    entry = MagicMock()
    entry.entry_id = entry_id
    entry.runtime_data.blid = blid
    entry.runtime_data.map_capability.value = "EPHEMERAL"
    return entry


def _wire_entity_lookup(hass, config_entry):
    ent = MagicMock()
    ent.config_entry_id = config_entry.entry_id
    er_patcher = patch(
        "custom_components.roomba_plus.services.er.async_get",
        return_value=MagicMock(async_get=MagicMock(return_value=ent)),
    )
    hass.config_entries.async_get_entry.return_value = config_entry
    return er_patcher


class TestCreateBackup:
    """These handlers take `call` alone and read `call.hass`, like the
    other eleven. They used to take `(hass, call)` — which Home
    Assistant never passes, so the actions raised TypeError on every
    invocation. These tests called them directly with both arguments
    and so never went through the registry that would have failed."""

    @pytest.mark.asyncio
    async def test_writes_zip_with_available_stores(self, tmp_path):
        from custom_components.roomba_plus.services import async_handle_create_backup

        hass = _make_backup_hass(tmp_path)
        entry = _make_backup_config_entry()

        store_data = {
            "roomba_plus_missions_e1": {"records": [1, 2, 3]},
            "roomba_plus_grid_e1": {"cells": {}},
        }

        async def fake_load(self):
            return store_data.get(self.key)

        with _wire_entity_lookup(hass, entry), patch(
            "custom_components.roomba_plus.services.Store.async_load", fake_load
        ):
            call = MagicMock()
            call.hass = hass
            call.data = {"entity_id": "vacuum.test"}
            result = await async_handle_create_backup(call)

        assert "mission_store" in result["included_stores"]
        assert "grid_store" in result["included_stores"]
        assert "maintenance_store" in result["excluded_stores_no_data"]
        assert Path(result["path"]).is_file()

        import zipfile
        with zipfile.ZipFile(result["path"]) as zf:
            names = set(zf.namelist())
            assert "manifest.json" in names
            assert "roomba_plus_missions.json" in names
            assert "roomba_plus_maintenance.json" not in names
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["robot"]["blid"] == "ABC123"

    @pytest.mark.asyncio
    async def test_unknown_entity_raises(self, tmp_path):
        from custom_components.roomba_plus.services import async_handle_create_backup
        from homeassistant.exceptions import ServiceValidationError

        hass = _make_backup_hass(tmp_path)
        with patch(
            "custom_components.roomba_plus.services.er.async_get",
            return_value=MagicMock(async_get=MagicMock(return_value=None)),
        ):
            call = MagicMock()
            call.hass = hass
            call.data = {"entity_id": "vacuum.nonexistent"}
            with pytest.raises(ServiceValidationError):
                await async_handle_create_backup(call)


class TestRestoreBackup:
    @pytest.mark.asyncio
    async def test_restores_and_reloads_live_stores(self, tmp_path):
        from custom_components.roomba_plus.services import (
            async_handle_create_backup,
            async_handle_restore_backup,
        )

        hass = _make_backup_hass(tmp_path)
        entry = _make_backup_config_entry()

        store_data = {"roomba_plus_missions_e1": {"records": [1, 2, 3]}}

        async def fake_load(self):
            return store_data.get(self.key)

        saved: dict[str, dict] = {}

        async def fake_save(self, data):
            saved[self.key] = data

        with _wire_entity_lookup(hass, entry), patch(
            "custom_components.roomba_plus.services.Store.async_load", fake_load
        ), patch(
            "custom_components.roomba_plus.services.Store.async_save", fake_save
        ):
            create_call = MagicMock()
            create_call.hass = hass
            create_call.data = {"entity_id": "vacuum.test"}
            created = await async_handle_create_backup(create_call)

            entry.runtime_data.mission_store = MagicMock()
            entry.runtime_data.mission_store.async_load = AsyncMock()

            restore_call = MagicMock()
            restore_call.hass = hass
            restore_call.data = {
                "entity_id": "vacuum.test",
                "path": created["path"],
            }
            result = await async_handle_restore_backup(restore_call)

        assert "mission_store" in result["restored_stores"]
        assert "roomba_plus_missions_e1" in saved
        assert saved["roomba_plus_missions_e1"] == {"records": [1, 2, 3]}
        entry.runtime_data.mission_store.async_load.assert_awaited_once_with(
            hass, "e1"
        )

    @pytest.mark.asyncio
    async def test_missing_file_raises(self, tmp_path):
        from custom_components.roomba_plus.services import async_handle_restore_backup
        from homeassistant.exceptions import HomeAssistantError

        hass = _make_backup_hass(tmp_path)
        entry = _make_backup_config_entry()
        with _wire_entity_lookup(hass, entry):
            call = MagicMock()
            call.hass = hass
            call.data = {
                "entity_id": "vacuum.test",
                "path": str(tmp_path / "does_not_exist.zip"),
            }
            with pytest.raises(HomeAssistantError):
                await async_handle_restore_backup(call)

    @pytest.mark.asyncio
    async def test_corrupt_zip_raises(self, tmp_path):
        from custom_components.roomba_plus.services import async_handle_restore_backup
        from homeassistant.exceptions import HomeAssistantError

        bad_zip = tmp_path / "corrupt.zip"
        bad_zip.write_bytes(b"not actually a zip file")

        hass = _make_backup_hass(tmp_path)
        entry = _make_backup_config_entry()
        with _wire_entity_lookup(hass, entry):
            call = MagicMock()
            call.hass = hass
            call.data = {"entity_id": "vacuum.test", "path": str(bad_zip)}
            with pytest.raises(HomeAssistantError):
                await async_handle_restore_backup(call)


@pytest.mark.usefixtures("enable_custom_integrations")
class TestABackupBelongsToItsRobotAndToAdministrators:

    async def _robots(self, hass, monkeypatch, tmp_path):
        from tests.replay import Replay

        monkeypatch.setattr(hass.config, "path", lambda *parts: str(tmp_path.joinpath(*parts)))
        found = []
        for title, kwargs in (("A", {}), ("B", {"blid": "FEDCBA9876543210", "host": "192.0.2.11"})):
            replay = Replay(hass, monkeypatch, **kwargs)
            await replay.setup(
                {"name": title, "sku": "R980040", "batPct": 100, "cleanMissionStatus": {
                    "cycle": "none", "phase": "charge", "error": 0, "notReady": 0}}, title=title)
            found.append(replay)
        await found[0].entry.runtime_data.mission_store.async_save(hass, found[0].entry.entry_id)
        return found

    @staticmethod
    async def _call(hass, action, robot, context=None, **data):
        return await hass.services.async_call(
            "roomba_plus", action, {"entity_id": robot.vacuum_entity_id, **data},
            blocking=True, return_response=True, context=context)

    async def test_it_goes_back_into_its_own_robot_only(self, hass, monkeypatch, tmp_path):
        from homeassistant.exceptions import ServiceValidationError

        a, b = await self._robots(hass, monkeypatch, tmp_path)
        path = (await self._call(hass, "create_backup", a))["path"]
        assert "mission_store" in (await self._call(hass, "restore_backup", a, path=path))["restored_stores"]
        with pytest.raises(ServiceValidationError) as refused:
            await self._call(hass, "restore_backup", b, path=path)
        assert refused.value.translation_key == "backup_other_robot"

    @pytest.mark.parametrize("content", ["[1, 2]", "{broken"])
    async def test_a_damaged_part_restores_nothing(self, hass, monkeypatch, tmp_path, content):
        import zipfile

        from homeassistant.exceptions import HomeAssistantError

        a, _b = await self._robots(hass, monkeypatch, tmp_path)
        path = tmp_path / "damaged.zip"
        with zipfile.ZipFile(path, "w") as file:
            file.writestr("manifest.json", "{}")
            file.writestr("roomba_plus_missions.json", content)
        with pytest.raises(HomeAssistantError) as refused:
            await self._call(hass, "restore_backup", a, path=str(path))
        assert refused.value.translation_key == "backup_corrupt"

    @pytest.mark.parametrize("action", ["create_backup", "restore_backup"])
    async def test_a_user_who_is_no_administrator_is_refused(self, hass, monkeypatch, tmp_path, action):
        from homeassistant.core import Context
        from homeassistant.exceptions import Unauthorized

        a, _b = await self._robots(hass, monkeypatch, tmp_path)
        await hass.auth.async_create_user("owner", group_ids=["system-admin"])
        guest = await hass.auth.async_create_user("guest", group_ids=["system-users"])
        with pytest.raises(Unauthorized):
            await self._call(hass, action, a, Context(user_id=guest.id),
                             **({"path": "x.zip"} if action == "restore_backup" else {}))


class TestEveryStoreIsDecidedForTheBackup:
    """4.5.2: create_backup left the mission archive and the learned path
    turn out. Every store the entry persists (the list removed with the
    entry) is now either in the backup or deliberately not."""

    def test_every_store_of_the_entry_is_in_one_list(self):
        from custom_components.roomba_plus import _STORAGE_KEYS_TO_REMOVE
        from custom_components.roomba_plus.services import (
            _BACKUP_STORES,
            _NOT_BACKED_UP,
        )

        persisted = {
            template.removesuffix("_{entry_id}") for _label, template in _STORAGE_KEYS_TO_REMOVE
        }
        backed_up = {prefix for _attr, prefix in _BACKUP_STORES}
        assert persisted - backed_up - _NOT_BACKED_UP == set()
        assert backed_up & _NOT_BACKED_UP == set()

    @pytest.mark.parametrize("attr", ["mission_archive", "path_turn"])
    def test_the_two_that_were_missing_are_in_it(self, attr):
        from custom_components.roomba_plus.services import _BACKUP_STORES

        assert attr in {a for a, _prefix in _BACKUP_STORES}


class TestTheRemovalListMatchesWhatIsRegistered:
    """The comment beside async_remove_services says "a test asserts that
    the two lists agree". None did, in the direction that matters.

    `test_removes_all_registered_services` checks that removal empties
    the registry -- it says nothing about names in the removal list that
    were never registered. Three of them sat there unnoticed:
    create_schedule, update_schedule and delete_schedule, from a feature
    proposal, with no handler, no schema and no services.yaml entry.

    A name that is only ever removed is either a leftover or a feature
    someone forgot to finish, and both are worth a failing test.
    """

    def _names(self, source: str, function: str) -> set[str]:
        import ast

        tree = ast.parse(source)
        found: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name != function:
                continue
            for inner in ast.walk(node):
                if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                    found.add(inner.value)
        return found

    def test_every_removed_service_is_also_registered(self):
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services)
        hass, registered = TestServicesRegistration()._make_hass()
        services.async_register_services(hass)
        live = {name for _domain, name in registered}

        removed = self._names(source, "async_remove_services")
        # The removal list holds bare strings and constants alike; only
        # compare the ones that look like service names.
        candidates = {n for n in removed if n.replace("_", "").isalnum()}

        orphans = {n for n in candidates if n in live or "_" in n} - live
        assert not orphans, (
            f"named in async_remove_services but never registered: {sorted(orphans)}"
        )


class TestPrimeBackupsCaptureTheCloud:
    """Prime keeps its data in iRobot's cloud, so the local stores find
    almost nothing and a backup would be an empty promise.

    "It is already in the cloud" is not a reason to skip it. A cloud can
    change its API, retire a version, or lose an account -- this project
    has spent weeks reverse-engineering one that did exactly the first.
    """

    def _entry(self, robot=None, household="HH"):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        entry = MagicMock()
        entry.runtime_data = SimpleNamespace(
            prime_robot=robot, prime_rest=robot, prime_household_id=household
        )
        return entry

    def _robot(self, **overrides):
        from unittest.mock import AsyncMock

        robot = AsyncMock()
        robot.get_active_map_versions.return_value = [{"p2map_id": "M1"}]
        robot.get_favorites_raw.return_value = [{"favoriteid": "F1"}]
        robot.get_schedules.return_value = {"schedules": []}
        for name, value in overrides.items():
            getattr(robot, name).side_effect = value
        return robot

    @pytest.mark.asyncio
    async def test_a_classic_robot_snapshots_nothing(self):
        from custom_components.roomba_plus.services import _async_prime_snapshot

        assert await _async_prime_snapshot(self._entry()) == {}

    @pytest.mark.asyncio
    async def test_all_three_pieces_are_captured(self):
        from custom_components.roomba_plus.services import _async_prime_snapshot

        snapshot = await _async_prime_snapshot(self._entry(self._robot()))

        assert set(snapshot) == {"map_versions", "favorites", "schedules"}

    @pytest.mark.asyncio
    async def test_one_failure_does_not_cost_the_others(self):
        """A schedule list that could not be read should not cost the
        room names that could."""
        from custom_components.roomba_plus.services import _async_prime_snapshot

        robot = self._robot(get_schedules=RuntimeError("cloud down"))
        snapshot = await _async_prime_snapshot(self._entry(robot))

        assert "map_versions" in snapshot
        assert snapshot["incomplete"] == ["schedules"]

    @pytest.mark.asyncio
    async def test_what_is_missing_is_named_in_the_file(self):
        """So a restore knows what it does not have, rather than
        discovering it as an absence."""
        from custom_components.roomba_plus.services import _async_prime_snapshot

        robot = self._robot(
            get_favorites_raw=RuntimeError("x"), get_schedules=RuntimeError("y")
        )
        snapshot = await _async_prime_snapshot(self._entry(robot))

        assert snapshot["incomplete"] == ["favorites", "schedules"]

    @pytest.mark.asyncio
    async def test_without_a_household_schedules_are_skipped_silently(self):
        """No household id is not a failure -- there is nothing to ask
        for, and listing it as incomplete would suggest one."""
        from custom_components.roomba_plus.services import _async_prime_snapshot

        snapshot = await _async_prime_snapshot(
            self._entry(self._robot(), household=None)
        )

        assert "schedules" not in snapshot
        assert "incomplete" not in snapshot


class TestEveryHandlerMatchesWhatHomeAssistantCalls:
    """`ServiceRegistry._execute_service` calls `await
    target(service_call)` — one argument.

    Three handlers took `(hass, call)`: clean_sequence, create_backup
    and restore_backup. Invoking any of those actions raised TypeError,
    for as long as they had existed.

    Nothing caught it. The tests called them directly with both
    arguments, so they never went through the registry that would have
    failed — and mypy flagged the registration as an `arg-type` error
    that nobody had run mypy to see.
    """

    def test_no_registered_handler_takes_hass(self):
        import inspect

        from custom_components.roomba_plus import services

        offenders = []
        for name in dir(services):
            if not name.startswith("async_handle_"):
                continue
            func = getattr(services, name)
            if not inspect.iscoroutinefunction(func):
                continue
            params = list(inspect.signature(func).parameters)
            if params[:1] != ["call"]:
                offenders.append(f"{name}{tuple(params)}")

        assert not offenders, (
            f"handlers Home Assistant cannot call: {offenders} -- it "
            f"passes the ServiceCall alone, so read hass from call.hass"
        )

    def test_there_are_handlers_to_check(self):
        """A guard that silently checks nothing is worse than none."""
        import inspect

        from custom_components.roomba_plus import services

        found = [
            n for n in dir(services)
            if n.startswith("async_handle_")
            and inspect.iscoroutinefunction(getattr(services, n))
        ]

        assert len(found) >= 10


class TestCleanZoneService:
    """@chairstacker: the app stopped allowing zone favourites, leaving
    no way to send the robot to a zone on demand. He was about to build
    a calendar workaround for it.

    The backend has sent zones since v2.7.0 -- `clean_rooms` recognises
    the `zid_` prefix. Nothing exposed it.
    """

    def _setup(self, zone_names=None):
        """A hass/entry pair wired the way the handler walks it."""
        backend = MagicMock()
        backend.clean_rooms = AsyncMock()

        runtime = MagicMock()
        runtime.prime_room_names = zone_names or {}
        # Prime: these tests are about the Prime name sources. Classic
        # resolves names from the cloud zones -- see the class below.
        from custom_components.roomba_plus.models import ConnectionType

        runtime.connection_type = ConnectionType.CLOUD_ONLY

        config_entry = entry_mock()
        config_entry.runtime_data = runtime

        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = config_entry
        return hass, backend

    def _call(self, hass, **data):
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.x"], **data}
        return call

    @pytest.mark.asyncio
    async def test_zone_ids_are_prefixed_for_the_backend(self):
        """`clean_rooms` splits rooms from zones on the `zid_` prefix.
        A bare id would clean the ROOM with that number instead."""
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, backend = self._setup()
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"):
            await async_handle_clean_zone(self._call(hass, zone_id=["100", "101"]))

        assert backend.clean_rooms.await_args.args[0] == ["zid_100", "zid_101"]

    @pytest.mark.asyncio
    async def test_the_run_settings_reach_every_zone(self):
        """The lists are per zone: one value reached the first of two
        zones only (the fault @tar-gezed found in vacuum.start)."""
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, backend = self._setup()
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"), patch(
            "custom_components.roomba_plus.services._modes_for_backend",
            return_value={"vacuum_and_mop": 32},
        ):
            await async_handle_clean_zone(self._call(
                hass, zone_id=["100", "101"], cleaning_mode="vacuum_and_mop",
                smart_scrub=True, pad_wetness="2", two_pass=False,
            ))

        kwargs = backend.clean_rooms.await_args.kwargs
        assert kwargs["operating_mode"] == [32, 32]
        assert kwargs["smart_scrub"] == [True, True]
        assert kwargs["pad_wetness"] == [2, 2]
        assert kwargs["two_pass"] == [False, False]

    @pytest.mark.asyncio
    async def test_a_suction_level_reaches_every_zone(self, monkeypatch):
        """Card I33: as the room start, one level for every zone."""
        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning
        from custom_components.roomba_plus.services import async_handle_clean_zone

        monkeypatch.setattr(services, "suction_levels",
                            lambda _entry: {1: "low", 2: "light", 3: "normal"})
        hass, _plain = self._setup()
        backend = MagicMock(spec=PrimeRoomCleaning)
        backend.clean_rooms = AsyncMock()
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"):
            await async_handle_clean_zone(self._call(
                hass, zone_id=["100", "101"], suction_level="normal",
            ))
        assert backend.clean_rooms.await_args.kwargs["suction_level"] == [3, 3]

    @pytest.mark.asyncio
    async def test_a_name_resolves_to_its_id(self):
        """Names come from the bundle's cleanZones layer -- where
        @chairstacker's turned out to live after five rounds."""
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, backend = self._setup({"100": "Clean Kitchen"})
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"):
            await async_handle_clean_zone(self._call(hass, zone_name=["Clean Kitchen"]))

        assert backend.clean_rooms.await_args.args[0] == ["zid_100"]

    @pytest.mark.asyncio
    async def test_an_unknown_name_refuses_rather_than_dropping_it(self):
        """A partial clean looks like success. Silently skipping a
        misspelled zone is worse than refusing the call."""
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, backend = self._setup({"100": "Clean Kitchen"})
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"), pytest.raises(
            Exception
        ) as exc_info:
            await async_handle_clean_zone(self._call(hass, zone_name=["Kitchen"]))

        assert "zone_name_not_found" in str(
            getattr(exc_info.value, "translation_key", "")
        )
        backend.clean_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_both_arguments_is_an_error(self):
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, _ = self._setup()
        with pytest.raises(Exception) as exc_info:
            await async_handle_clean_zone(
                self._call(hass, zone_name=["A"], zone_id=["100"])
            )
        assert "zone_name_and_zone_id_conflict" in str(
            getattr(exc_info.value, "translation_key", "")
        )

    @pytest.mark.asyncio
    async def test_neither_argument_is_an_error(self):
        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, _ = self._setup()
        with pytest.raises(Exception) as exc_info:
            await async_handle_clean_zone(self._call(hass))
        assert "zone_name_or_zone_id_required" in str(
            getattr(exc_info.value, "translation_key", "")
        )


class TestCleanZoneCleaningMode:
    """@chairstacker asked for vac-only / mop-only / vac & mop /
    vac-then-mop on a zone, so he can build the few ad-hoc scripts he
    wants instead of getting a button per zone per mode.

    Every piece already existed: `clean_rooms` takes `operating_mode`
    and `clean_room` has passed it for a long time. `clean_zone` simply
    never did.
    """

    @staticmethod
    def _setup(names=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.models import ConnectionType

        backend = MagicMock()
        backend.clean_rooms = AsyncMock()
        backend.available_zones = AsyncMock(return_value=names or {})
        # EXPLICIT TIER. The mode table differs by generation, so a
        # test that leaves it to a MagicMock is asserting whichever
        # branch the mock happens to fall into.
        backend._data.connection_type = ConnectionType.CLOUD_ONLY
        config_entry = entry_mock()
        config_entry.runtime_data.prime_room_names = names or {}
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = config_entry
        return hass, backend

    @staticmethod
    def _call(hass, **data):
        from unittest.mock import MagicMock

        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": "vacuum.robot", **data}
        return call

    async def _run(self, **data):
        from unittest.mock import patch

        from custom_components.roomba_plus.services import async_handle_clean_zone

        hass, backend = self._setup()
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"):
            await async_handle_clean_zone(self._call(hass, **data))
        return backend

    @pytest.mark.asyncio
    async def test_each_mode_reaches_the_backend(self):
        """The four values are confirmed twice: observed in captures
        (2=vacuum, 4=mop) and recorded from the robot's own answer
        before the select shipped (32 -> status 6, 512 -> status 4)."""
        for name, value in (
            ("vacuum", 2), ("mop", 4),
            ("vacuum_and_mop", 32), ("vacuum_then_mop", 512),
        ):
            backend = await self._run(zone_id=["100"], cleaning_mode=name)
            assert backend.clean_rooms.await_args.kwargs["operating_mode"] == [value], name

    @pytest.mark.asyncio
    async def test_no_mode_leaves_the_selector_in_charge(self):
        """Omitting the field must not override the everyday default --
        that is the whole point of it being optional."""
        backend = await self._run(zone_id=["100"])

        assert backend.clean_rooms.await_args.kwargs["operating_mode"] is None

    @pytest.mark.asyncio
    async def test_an_unknown_mode_name_is_ignored_not_guessed(self):
        """A typo must not become a mode. Falling back to the selector
        beats sending a number nobody asked for."""
        backend = await self._run(zone_id=["100"], cleaning_mode="scrub")

        assert backend.clean_rooms.await_args.kwargs["operating_mode"] is None


class TestCleaningModeIsTierAware:
    """"Vacuum and mop" is 32 on Prime and 6 on Classic.

    32 is field-verified on Prime -- the robot answered `command 32 ->
    status 6`. 6 is what the iRobot app itself sends on a mopping
    Classic robot (a user's capture on roomba_rest980's issue tracker,
    `operatingMode: 6` alongside
    `padWetness`). Resolving against the wrong table would send a value
    that generation has never been seen to accept, on the field that
    decides whether water goes on the floor.
    """

    @staticmethod
    def _backend(cloud_only: bool):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType

        backend = MagicMock()
        backend._data.connection_type = (
            ConnectionType.CLOUD_ONLY if cloud_only else ConnectionType.LOCAL_PUSH
        )
        return backend

    def test_prime_uses_32_for_vacuum_and_mop(self):
        from custom_components.roomba_plus.services import _modes_for_backend

        assert _modes_for_backend(self._backend(True))["vacuum_and_mop"] == 32

    def test_classic_uses_6_for_vacuum_and_mop(self):
        from custom_components.roomba_plus.services import _modes_for_backend

        assert _modes_for_backend(self._backend(False))["vacuum_and_mop"] == 6

    def test_the_other_three_agree(self):
        """Only the combined mode differs; treating the tables as
        wholly separate would invite them drifting apart."""
        from custom_components.roomba_plus.services import _modes_for_backend

        prime = _modes_for_backend(self._backend(True))
        classic = _modes_for_backend(self._backend(False))

        for name in ("vacuum", "mop", "vacuum_then_mop"):
            assert prime[name] == classic[name], name

    def test_both_offer_the_same_four_names(self):
        """A mode a user can pick on one generation and not the other
        would be a worse surprise than a value difference they never
        see."""
        from custom_components.roomba_plus.services import _modes_for_backend

        assert set(_modes_for_backend(self._backend(True))) == set(
            _modes_for_backend(self._backend(False))
        )


class TestASwallowedCommandIsReported:
    """@Young9898 documented three routes to the same signature on one
    i3+ in a single day: a command accepted into `lastCommand`, with
    `notReady: 0` and `error: 0`, and nothing happening.

    A stale `user_pmapv_id`. A region start sent off the dock — 6/6
    from the dock, 0/2 mid-floor. And `notReady: 1` after a false cliff
    reading on a dark rug, which swallows every motion command until
    the robot is physically moved.

    Enumerating causes does not scale: the first was diagnosed and
    written down, and the other two are indistinguishable from it
    without a capture. Watching for the symptom covers all three.
    """

    @staticmethod
    async def _run(status, caplog):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import (
            _async_warn_if_swallowed,
        )

        entry = MagicMock()
        entry.runtime_data.roomba = MagicMock()
        with patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state",
            return_value={"cleanMissionStatus": status},
        ), patch(
            "custom_components.roomba_plus.services."
            "_SWALLOWED_COMMAND_GRACE_SEC",
            0,
        ):
            await _async_warn_if_swallowed(MagicMock(), entry, "clean_room")
        return caplog.text

    @staticmethod
    def _prime_entry(status, battery=90, options=None):
        from collections import deque
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.command_watch import FrozenStateDetector
        from custom_components.roomba_plus.models import ConnectionType

        entry = MagicMock()
        entry.entry_id = "E1"
        entry.title = "Robo"
        entry.options = options or {}
        entry.runtime_data.roomba = None
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.command_watches = deque(maxlen=20)
        entry.runtime_data.frozen_state = FrozenStateDetector()
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": status, "batPct": battery},
        }
        return entry

    @staticmethod
    async def _watch(entry, resend=None):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import _async_warn_if_swallowed

        hass = MagicMock()
        with patch(
            "custom_components.roomba_plus.services._SWALLOWED_COMMAND_GRACE_SEC", 0,
        ), patch(
            "custom_components.roomba_plus.services._PRIME_SWALLOWED_COMMAND_GRACE_SEC", 0,
        ):
            await _async_warn_if_swallowed(hass, entry, "clean_room", None, resend)
        return hass

    @pytest.mark.asyncio
    async def test_a_prime_robot_is_watched_from_its_cloud_state(self, caplog):
        """4.6.0. 4.5.2 took Prime out because the check read the local
        state, which Prime does not have. Prime reports the same mission
        status in `ro-currentstate`, and a confirmed command that never
        reached the robot is in the field (Combo 105, 4.5.3)."""
        entry = self._prime_entry({"cycle": "none", "phase": "charge", "notReady": 0, "error": 0})
        hass = await self._watch(entry)
        assert "no mission started" in caplog.text
        hass.bus.async_fire.assert_called_once()
        event, payload = hass.bus.async_fire.call_args.args
        assert event == "roomba_plus_command_not_delivered"
        assert payload["entry_id"] == "E1"
        assert payload["command"] == "clean_room"
        assert payload["resent"] is False
        (rec,) = entry.runtime_data.command_watches
        assert rec["generation"] == "prime"
        assert rec["outcome"] == "not_delivered"

    @pytest.mark.asyncio
    async def test_a_prime_start_that_shows_is_recorded_and_not_reported(self, caplog):
        """No false alarm after every Prime room clean (the 4.5.2 bug), and
        the time it took is kept: nobody has measured it yet."""
        entry = self._prime_entry({"cycle": "clean", "phase": "run", "notReady": 0, "error": 0})
        hass = await self._watch(entry)
        assert "no mission started" not in caplog.text
        hass.bus.async_fire.assert_not_called()
        (rec,) = entry.runtime_data.command_watches
        assert rec["outcome"] == "started"
        assert "waited_sec" in rec

    @pytest.mark.asyncio
    async def test_it_is_sent_once_more_and_then_reported(self, caplog):
        """A3: once, only when nothing explains the refusal."""
        from unittest.mock import AsyncMock

        entry = self._prime_entry({"cycle": "none", "phase": "charge", "notReady": 0, "error": 0})
        resend = AsyncMock()
        hass = await self._watch(entry, resend)
        resend.assert_awaited_once()
        hass.bus.async_fire.assert_called_once()
        assert hass.bus.async_fire.call_args.args[1]["resent"] is True
        assert [r["outcome"] for r in entry.runtime_data.command_watches] == [
            "resent", "not_delivered",
        ]

    @pytest.mark.asyncio
    async def test_a_resent_command_that_starts_is_not_reported(self):
        from unittest.mock import AsyncMock

        entry = self._prime_entry({"cycle": "none", "phase": "charge", "notReady": 0, "error": 0})
        coordinator = entry.runtime_data.prime_status_coordinator

        async def _starts() -> None:
            coordinator.data = {"ro-currentstate": {
                "cleanMissionStatus": {"cycle": "clean", "phase": "run"}, "batPct": 90,
            }}

        resend = AsyncMock(side_effect=_starts)
        hass = await self._watch(entry, resend)
        hass.bus.async_fire.assert_not_called()
        assert [r["outcome"] for r in entry.runtime_data.command_watches] == [
            "resent", "started",
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [
        {"cycle": "none", "phase": "stop", "notReady": 1, "error": 0},
        {"cycle": "none", "phase": "stop", "notReady": 0, "error": 15},
    ])
    async def test_a_robot_with_a_reason_is_not_asked_again(self, status):
        from unittest.mock import AsyncMock

        entry = self._prime_entry(status)
        resend = AsyncMock()
        hass = await self._watch(entry, resend)
        resend.assert_not_awaited()
        hass.bus.async_fire.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_frozen_state_is_not_asked_again(self):
        """@utkjmitch's Y351020: 61 hours of ignored commands; only a power
        cycle helped. Sending again into that changes nothing."""
        from unittest.mock import AsyncMock

        entry = self._prime_entry({"cycle": "none", "phase": "charge", "notReady": 0, "error": 0})
        entry.runtime_data.frozen_state.reported = True
        resend = AsyncMock()
        await self._watch(entry, resend)
        resend.assert_not_awaited()

    @pytest.mark.parametrize(("options", "kept"), [
        ({}, True),
        ({"resend_swallowed_command": True}, True),
        ({"resend_swallowed_command": False}, False),
    ])
    def test_the_option_turns_sending_again_off(self, options, kept):
        from types import MappingProxyType
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus import services

        entry = MagicMock()
        entry.options = MappingProxyType(options)
        resend = MagicMock()
        with patch.object(services, "_async_warn_if_swallowed", MagicMock()) as watch:
            services.watch_for_swallowed_command(MagicMock(), entry, "start", None, resend)
        assert (watch.call_args.args[4] is resend) is kept

    @pytest.mark.asyncio
    async def test_a_start_into_an_open_mission_is_recorded(self, caplog):
        """4.3.2: the paused-robot blind spot. No accepted case has ever
        been seen, so before and after go into the diagnostics."""
        import logging
        from collections import deque
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import _async_warn_if_swallowed

        entry = MagicMock()
        entry.runtime_data.region_starts_in_open_cycle = deque(maxlen=10)
        before = {"cycle": "clean", "phase": "stop", "nMssn": 488}
        after = {
            "cleanMissionStatus": {"cycle": "clean", "phase": "run", "nMssn": 488},
            "lastCommand": {"command": "start", "initiator": "localApp", "time": 1},
        }
        caplog.set_level(logging.INFO)
        with patch(
            "custom_components.roomba_plus.services.roomba_reported_state",
            return_value=after,
        ), patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state",
            return_value=after,
        ), patch(
            "custom_components.roomba_plus.services._SWALLOWED_COMMAND_GRACE_SEC", 0,
        ):
            await _async_warn_if_swallowed(MagicMock(), entry, "clean_room", before)

        (rec,) = entry.runtime_data.region_starts_in_open_cycle
        assert rec["before"] == before
        assert rec["after"]["phase"] == "run"
        assert rec["after"]["lastCommand"]["command"] == "start"
        assert "mission was open" in caplog.text
        assert "no mission started" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_running_mission_without_a_before_is_not_recorded(self):
        from collections import deque
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import _async_warn_if_swallowed

        entry = MagicMock()
        entry.runtime_data.region_starts_in_open_cycle = deque(maxlen=10)
        with patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state",
            return_value={"cleanMissionStatus": {"cycle": "clean", "phase": "run"}},
        ), patch(
            "custom_components.roomba_plus.services._SWALLOWED_COMMAND_GRACE_SEC", 0,
        ):
            await _async_warn_if_swallowed(MagicMock(), entry, "clean_room", None)
        assert not entry.runtime_data.region_starts_in_open_cycle

    def test_the_snapshot_holds_no_position_and_survives_no_state(self):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import _mission_snapshot

        reported = {
            "cleanMissionStatus": {"cycle": "clean", "phase": "stop", "notReady": 0},
            "lastCommand": {"command": "pause", "initiator": "rmtApp", "time": 5},
            "pose": {"point": {"x": 1, "y": 2}},
        }
        with patch(
            "custom_components.roomba_plus.services.roomba_reported_state", return_value=reported,
        ), patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state", return_value=reported,
        ):
            snap = _mission_snapshot(MagicMock())
        assert snap["phase"] == "stop"
        assert snap["lastCommand"] == {"command": "pause", "initiator": "rmtApp", "time": 5}
        assert "pose" not in snap
        with patch(
            "custom_components.roomba_plus.services.roomba_reported_state",
            side_effect=RuntimeError,
        ), patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state",
            side_effect=RuntimeError,
        ):
            assert _mission_snapshot(MagicMock()) is None

    @pytest.mark.asyncio
    async def test_no_cycle_after_the_grace_window_warns(self, caplog):
        text = await self._run(
            {"cycle": "none", "phase": "stop", "notReady": 0, "error": 0},
            caplog,
        )

        assert "no mission started" in text

    @pytest.mark.asyncio
    async def test_a_running_cycle_says_nothing(self, caplog):
        """The command worked. Silence is the whole point."""
        text = await self._run(
            {"cycle": "clean", "phase": "run", "notReady": 0}, caplog
        )

        assert "no mission started" not in text

    @pytest.mark.asyncio
    async def test_the_readiness_value_is_in_the_message(self, caplog):
        """His cliff case: notReady 1 is the answer, and a user reading
        the log should not have to go looking for it."""
        text = await self._run(
            {"cycle": "none", "phase": "stop", "notReady": 1, "error": 0},
            caplog,
        )

        assert "notReady=1" in text

    @pytest.mark.asyncio
    async def test_no_reason_says_so_and_how_to_tell_whose_side(self, caplog):
        """#264: notReady 0 and error 0 on a docked robot was read as a
        cliff sensor or a stale map from the list of causes. The robot
        had simply stopped taking commands, from the iRobot app too."""
        text = await self._run(
            {"cycle": "none", "phase": "charge", "notReady": 0, "error": 0},
            caplog,
        )

        assert "The robot gave no reason." in text
        assert "the iRobot app cannot start it either" in text
        assert "pressing CLEAN" in text

    @pytest.mark.asyncio
    async def test_a_reason_points_at_it_not_at_a_list(self, caplog):
        text = await self._run(
            {"cycle": "none", "phase": "charge", "notReady": 1, "error": 0},
            caplog,
        )

        assert "The robot's reason is in notReady and error" in text
        assert "gave no reason" not in text

    @pytest.mark.asyncio
    async def test_the_numbers_are_named(self, caplog):
        """@Thonno's i7+ (error 224, notReady 68) had to ask what the
        numbers meant. The lookup meant to name them read a table whose
        entries had changed shape and never added anything (4.6.0)."""
        text = await self._run(
            {"cycle": "none", "phase": "stop", "notReady": 1, "error": 224},
            caplog,
        )
        assert "Error 224 is 'Smart Map problem'" in text
        assert "while detecting a cliff" in text

    @pytest.mark.asyncio
    async def test_an_unreadable_state_does_not_raise(self, caplog):
        """This runs in a background task after the service returned.
        Anything it raises surfaces as an unretrieved task exception
        pointing at nothing the user can act on."""
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import (
            _async_warn_if_swallowed,
        )

        entry = MagicMock()
        with patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state",
            side_effect=RuntimeError("no state"),
        ), patch(
            "custom_components.roomba_plus.services."
            "_SWALLOWED_COMMAND_GRACE_SEC",
            0,
        ):
            await _async_warn_if_swallowed(MagicMock(), entry, "clean_room")


class TestAServicePromisingAResponseReturnsOne:
    """`clean_room` was registered `SupportsResponse.OPTIONAL` while its
    handler is typed `-> None` and returns nothing.

    The robot cleaned, the service finished, and Home Assistant then
    rejected the empty result:

        Failed to process the returned action response data, expected a
        dictionary, but got <class 'NoneType'>

    An error in the log after a command that visibly worked, which is
    about the most confusing shape a bug can take (@mrsnyds, who filed
    it as low priority for exactly that reason and asked what he had
    left out -- nothing; the answer was not on his side at all).

    OPTIONAL does not mean "may return nothing". It means the CALLER
    may ask for a response, and the handler must then produce one.
    """

    @staticmethod
    def _promising_services():
        """(handler name, response mode) for every registration that
        promises a response."""
        import ast
        import pathlib
        import re

        found = []
        component = (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "roomba_plus"
        )
        for path in sorted(component.glob("*.py")):
            src = path.read_text(encoding="utf-8")
            if "SupportsResponse" not in src:
                continue
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for kw in node.keywords:
                    if kw.arg != "supports_response":
                        continue
                    mode = ast.unparse(kw.value).rsplit(".", 1)[-1]
                    if mode == "NONE":
                        continue
                    # The handler is the first positional-ish argument
                    # that names a coroutine in the same file.
                    names = [
                        ast.unparse(a) for a in node.args
                        if isinstance(a, ast.Name)
                    ]
                    found.append((path.name, names, mode))
        return found

    def test_every_such_handler_returns_a_dict(self) -> None:
        import ast
        import pathlib

        component = (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "roomba_plus"
        )
        offenders = []
        for path_name, handler_names, mode in self._promising_services():
            tree = ast.parse(
                (component / path_name).read_text(encoding="utf-8")
            )
            for node in ast.walk(tree):
                if not isinstance(node, ast.AsyncFunctionDef):
                    continue
                if node.name not in handler_names:
                    continue
                returns_value = any(
                    isinstance(x, ast.Return) and x.value is not None
                    for x in ast.walk(node)
                )
                if not returns_value:
                    offenders.append(f"{path_name}: {node.name} ({mode})")

        assert not offenders, (
            "registered as returning a response but returns nothing; "
            "Home Assistant rejects the call after it has already "
            f"succeeded: {offenders}"
        )

    def test_clean_room_no_longer_promises_one(self) -> None:
        import pathlib

        src = (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "roomba_plus"
            / "services.py"
        ).read_text(encoding="utf-8")

        # The registration block, not the first mention -- the constant
        # appears several times before it.
        start = src.index("has_service(DOMAIN, SERVICE_CLEAN_ROOM)")
        block = src[start : src.index("SERVICE_CLEAN_ZONE", start)]

        assert "SupportsResponse.NONE" in block
        assert "SupportsResponse.OPTIONAL" not in block


class TestCleanZoneDoesNotAcceptRoomNames:
    """The mirror image of the zone-sent-as-a-room bug.

    `clean_zone` resolves names against `prime_room_names`, which is
    flat: every region on the map with no type attached. A ROOM name
    resolved there too, and its id went out with a `zid_` prefix -- a
    zone id that does not exist, which is the same dead end from the
    other direction.

    `discovered_zone_ids` is the only thing that tells the two apart
    from names alone. An entry with none recorded keeps the old
    behaviour rather than refusing everything.
    """

    def test_the_service_filters_by_recorded_zones(self) -> None:
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services.async_handle_clean_zone)

        assert "discovered_zone_ids" in source
        assert 'str(zid).rsplit("/", 1)[-1] in _zone_only' in source

    def test_an_entry_without_recorded_zones_is_not_crippled(self) -> None:
        """Filtering on an empty set would reject every name, which is
        worse than the fault being fixed."""
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services.async_handle_clean_zone)

        assert "if _zone_only:" in source

    def test_the_filter_runs_before_the_name_index(self) -> None:
        """Building the index first and filtering after would leave the
        error message listing rooms as 'known zones'."""
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services.async_handle_clean_zone)

        assert source.index("_zone_only") < source.index("names_to_ids = {")


class TestAListThatArrivedAsText:
    """`room_name: '{{ room_list }}'` renders the template to text, and a
    list rendered to text is its Python repr:

        ["['Master Closet', 'Hallway', 'Great Room']"]

    One element, and no robot has a room by that name.

    @mnsnyds reported this three times across as many releases, each
    time correctly saying the rooms exist. His own error message proved
    it and neither of us read it: the message joins its list with
    `', '.join(...)`, so the brackets and quotes he could see were
    INSIDE a single string. All three "unknown" rooms were in the
    "known rooms" list printed beside them.

    THE TEMPLATE IS NOT WRONG. Quoting a template in YAML is how they
    are written, and most survive as native types. This one does not.
    """

    @staticmethod
    def _unwrap(names):
        from custom_components.roomba_plus.services import (
            _unwrap_stringified_list,
        )

        return _unwrap_stringified_list(names)

    def test_his_exact_input(self) -> None:
        assert self._unwrap(
            ["['Master Closet', 'Hallway', 'Great Room']"]
        ) == ["Master Closet", "Hallway", "Great Room"]

    def test_double_quoted_too(self) -> None:
        assert self._unwrap(['["Hallway", "Kitchen"]']) == [
            "Hallway", "Kitchen"
        ]

    def test_a_normal_list_is_untouched(self) -> None:
        for names in (["Hallway"], ["Hallway", "Kitchen"], []):
            assert self._unwrap(names) == names

    def test_a_room_actually_called_that_survives(self) -> None:
        """Somebody's room really is named `[Attic]`. Parsing it away
        would break a working setup to fix a broken one."""
        assert self._unwrap(["[Attic]"]) == ["[Attic]"]

    def test_a_bracketed_list_of_non_strings_is_untouched(self) -> None:
        """Room names are strings. A list of numbers is something else,
        and guessing at it would be worse than passing it through."""
        assert self._unwrap(["[1, 2, 3]"]) == ["[1, 2, 3]"]

    def test_unparseable_brackets_are_untouched(self) -> None:
        assert self._unwrap(["[not, python]"]) == ["[not, python]"]

    def test_an_empty_rendered_list_becomes_no_rooms(self) -> None:
        """`'{{ room_list }}'` with an empty helper. Zero rooms is the
        honest reading, and the caller already refuses that."""
        assert self._unwrap(["[]"]) == []

    def test_several_entries_are_never_reinterpreted(self) -> None:
        """Only a single entry can be a whole list that lost its type."""
        names = ["['a', 'b']", "Hallway"]

        assert self._unwrap(names) == names

    def test_both_services_unwrap_at_the_entry_point(self) -> None:
        """Rooms and zones take names the same way, so they take the
        same handling -- and doing it where the data arrives means one
        place rather than one per consumer."""
        import inspect

        from custom_components.roomba_plus import services

        for handler in (
            services.async_handle_clean_room,
            services.async_handle_clean_zone,
        ):
            source = inspect.getsource(handler)
            assert "_unwrap_stringified_list" in source, handler.__name__


class TestRunFavoriteIsNotPrimeOnly:
    """`run_favorite` carried "V4/Prime only" in its docstring for
    several releases while its Classic branch sat twenty lines below,
    and `docs/FEATURES.md` described the service without qualification.

    A stale restriction is worse than no comment: it sends the next
    reader looking for a feature that already exists, and it tells a
    Classic user the service is not for them.
    """

    def test_the_handler_has_a_classic_branch(self) -> None:
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services.async_handle_run_favorite)

        assert "async_run_classic_favorite" in source

    def test_the_docstring_no_longer_claims_otherwise(self) -> None:
        import inspect

        from custom_components.roomba_plus import services

        doc = inspect.getdoc(services.async_handle_run_favorite) or ""

        assert "Prime only" not in doc
        assert "either generation" in doc

    def test_no_module_still_says_prime_only_about_favourites(self) -> None:
        """The vacuum attribute carried the same claim, and there it was
        describing a real gap rather than a fact -- Classic favourites
        exist, that attribute just does not read them."""
        import pathlib
        import re

        for path in pathlib.Path("custom_components/roomba_plus").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                if "favorite" not in line.lower():
                    continue
                assert not re.search(
                    r"Prime only\s*--\s*Classic has no", line
                ), f"{path.name}: {line.strip()[:70]}"


class TestRoomsAndZonesTakeTheSameOptions:
    """`clean_room` offered `two_pass`; `clean_zone` offered
    `smart_scrub` and `pad_wetness`. One field, `cleaning_mode`, was
    common to both -- and only after it had been repaired.

    @theChef613 asked the obvious question after hitting two of the
    gaps: why not all of them on both?

    THERE WAS NEVER A TECHNICAL REASON. Both services reach the robot
    through `clean_rooms()`, which takes every one of these. The split
    came from the two being extended at different times with nobody
    comparing them afterwards -- the same shape as the `cleaning_mode`
    gap, and as `two_pass` missing from a schema before that.

    A field is only useful when all three agree: documented in
    services.yaml so the UI offers it, accepted by the schema so Home
    Assistant does not refuse the call, and read by the handler so it
    reaches the robot. Each of those three has been the broken one at
    least once.
    """

    SHARED = ("cleaning_mode", "two_pass", "smart_scrub", "pad_wetness")

    @staticmethod
    def _documented():
        import pathlib

        import yaml

        data = yaml.safe_load(
            pathlib.Path(
                "custom_components/roomba_plus/services.yaml"
            ).read_text(encoding="utf-8")
        )
        return (
            set(data["clean_room"]["fields"]),
            set(data["clean_zone"]["fields"]),
        )

    def test_both_services_document_every_shared_option(self) -> None:
        room, zone = self._documented()

        for field in self.SHARED:
            assert field in room, f"clean_room is missing {field}"
            assert field in zone, f"clean_zone is missing {field}"

    def test_the_descriptions_are_the_same_text(self) -> None:
        """A field that means the same thing must not be explained two
        different ways -- that is how they drift apart again."""
        import pathlib

        import yaml

        data = yaml.safe_load(
            pathlib.Path(
                "custom_components/roomba_plus/services.yaml"
            ).read_text(encoding="utf-8")
        )
        room = data["clean_room"]["fields"]
        zone = data["clean_zone"]["fields"]

        for field in ("two_pass", "smart_scrub", "pad_wetness"):
            assert room[field] == zone[field], field

    def test_both_schemas_accept_every_shared_option(self) -> None:
        """Documented but not accepted is the worst of the three: the UI
        offers the field and Home Assistant refuses the call before any
        of our code runs."""
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services)
        for constant in (
            "ATTR_CLEANING_MODE", "ATTR_TWO_PASS",
            "ATTR_SMART_SCRUB", "ATTR_RUN_PAD_WETNESS", "ATTR_RUN_SUCTION_LEVEL",
        ):
            assert source.count(f"vol.Optional({constant})") >= 2, constant

    def test_both_handlers_pass_them_to_the_backend(self) -> None:
        """Accepted but ignored is the quiet one: no error, no effect."""
        import inspect

        from custom_components.roomba_plus import services

        # The room path delegates to a shared helper; the zone path
        # builds its call in place. Both ends are checked where the call
        # is actually made.
        for fn in (
            services._async_clean_rooms_via_backend,
            services.async_handle_clean_zone,
        ):
            source = inspect.getsource(fn)
            for kwarg in ("smart_scrub=", "pad_wetness=", "two_pass="):
                assert kwarg in source, f"{fn.__name__}: {kwarg}"


class TestPerRoomOptionsCoverAllFour:
    """`room_passes` let a caller set the pass count per room and
    nothing else, while `clean_rooms()` had always taken four parallel
    lists -- passes, cleaning mode, smart scrub, pad wetness. Three of
    them were filled with one value spread across every room.

    So a quarter of an existing capability was reachable. @theChef613
    asked for per-area options after finding three separate gaps of
    this shape; this is the fourth.

    PRECEDENCE IS UNCHANGED and applies to all four: an explicit
    per-room value, else the call-level field, else None meaning "leave
    the robot's own setting alone".
    """

    def test_the_schema_accepts_all_four_per_room(self) -> None:
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services)
        entry = source[source.index("vol.Optional(ATTR_ROOM_PASSES)"):]
        entry = entry[:entry.index("]),")]

        for constant in (
            "ATTR_TWO_PASS", "ATTR_CLEANING_MODE",
            "ATTR_SMART_SCRUB", "ATTR_RUN_PAD_WETNESS",
        ):
            assert constant in entry, constant

    def test_the_documentation_describes_all_four(self) -> None:
        import pathlib

        import json

        # The text is in strings.json since 4.6.0: one source.
        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )
        text = data["services"]["clean_room"]["fields"]["room_passes"]["description"]

        for field in (
            "two_pass", "cleaning_mode", "smart_scrub", "pad_wetness",
        ):
            assert field in text, field

    def test_a_per_room_value_beats_the_call_level_one(self) -> None:
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services._async_clean_rooms_via_backend)

        assert "_per_room_or_global" in source
        assert "values[i] if i < len(values) and values[i] is not None" in source

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("connection", "expected"),
        [("cloud_only", [4, 32]), ("local_push", [4, 6])],
    )
    async def test_a_per_room_mode_reaches_the_robot_as_its_number(
        self, connection: str, expected: list[int],
    ) -> None:
        """`room_passes` sent each room's mode as the name itself, so a
        Plus 406 Combo got `"operatingMode": "mop"` and stayed docked,
        while the same rooms with a call-level mode started
        (@kjdagg-1984)."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.models import ConnectionType

        backend = MagicMock()
        backend._data.connection_type = ConnectionType(connection)
        backend.available_rooms = AsyncMock(
            return_value={"Schlafzimmer": "11", "Badezimmer": "13"},
        )
        backend.clean_rooms = AsyncMock()
        call = MagicMock()
        call.hass = MagicMock()
        call.data = {}

        with patch.object(services, "watch_for_swallowed_command"), \
             patch.object(services, "_mission_snapshot", return_value=None):
            await services._async_clean_rooms_via_backend(
                backend, "vacuum.roomba", ["Schlafzimmer", "Badezimmer"],
                True, [None, None], call,
                per_room_extras={"cleaning_mode": ["mop", "vacuum_and_mop"]},
            )

        assert backend.clean_rooms.await_args.kwargs["operating_mode"] == expected

    @pytest.mark.asyncio
    async def test_an_unknown_per_room_mode_leaves_the_robot_alone(self) -> None:
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.models import ConnectionType

        backend = MagicMock()
        backend._data.connection_type = ConnectionType.CLOUD_ONLY
        backend.available_rooms = AsyncMock(return_value={"Schlafzimmer": "11"})
        backend.clean_rooms = AsyncMock()
        call = MagicMock()
        call.hass = MagicMock()
        call.data = {}

        with patch.object(services, "watch_for_swallowed_command"), \
             patch.object(services, "_mission_snapshot", return_value=None):
            await services._async_clean_rooms_via_backend(
                backend, "vacuum.roomba", ["Schlafzimmer"], True, [None], call,
                per_room_extras={"cleaning_mode": ["mopp"]},
            )

        assert backend.clean_rooms.await_args.kwargs["operating_mode"] is None

    def test_no_value_anywhere_leaves_the_robot_alone(self) -> None:
        """Returning a list of Nones would overwrite the robot's own
        settings with nothing; returning None leaves them be."""
        import inspect

        from custom_components.roomba_plus import services

        source = inspect.getsource(services._async_clean_rooms_via_backend)

        assert "if any(v is not None for v in resolved) else None" in source


class TestServiceGuard:
    """A call for a robot whose entry is not loaded is refused, translated,
    before the handler runs (service_guard.py). Services exist for the
    whole run now, so the handlers can no longer assume a loaded entry."""

    def _hass_with(self, state):
        from homeassistant.config_entries import ConfigEntryState

        from custom_components.roomba_plus.const import DOMAIN

        hass = MagicMock()
        entry = MagicMock()
        entry.domain = DOMAIN
        entry.state = getattr(ConfigEntryState, state)
        hass.config_entries.async_get_entry.return_value = entry
        reg_entry = MagicMock()
        reg_entry.config_entry_id = "e1"
        return hass, reg_entry

    def _call(self, hass):
        call = MagicMock()
        call.hass = hass
        call.service = "clean_room"
        call.data = {"entity_id": ["vacuum.roomba"]}
        return call

    @pytest.mark.parametrize("state", ["NOT_LOADED", "SETUP_RETRY", "SETUP_ERROR"])
    def test_a_target_whose_entry_is_not_loaded_is_refused(self, state, monkeypatch):
        import asyncio
        from unittest.mock import AsyncMock

        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import service_guard

        hass, reg_entry = self._hass_with(state)
        monkeypatch.setattr(service_guard.er, "async_get",
                            lambda _h: MagicMock(async_get=lambda _e: reg_entry))
        handler = AsyncMock()

        with pytest.raises(ServiceValidationError) as exc:
            asyncio.run(service_guard.guarded(handler)(self._call(hass)))

        assert exc.value.translation_key == "entry_not_loaded"
        handler.assert_not_awaited()

    def test_a_loaded_target_reaches_the_handler(self, monkeypatch):
        import asyncio
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import service_guard

        hass, reg_entry = self._hass_with("LOADED")
        monkeypatch.setattr(service_guard.er, "async_get",
                            lambda _h: MagicMock(async_get=lambda _e: reg_entry))
        handler = AsyncMock(return_value=None)
        call = self._call(hass)

        asyncio.run(service_guard.guarded(handler)(call))

        handler.assert_awaited_once_with(call)

    def test_every_roomba_plus_service_goes_through_the_guard(self):
        """A service registered around the guard would bypass the check."""
        import ast
        import pathlib

        roh = []
        for f in ("services.py", "prime_schedule_services.py"):
            tree = ast.parse(pathlib.Path(
                f"custom_components/roomba_plus/{f}").read_text(encoding="utf-8"))
            roh += [f"{f}:{n.lineno}" for n in ast.walk(tree)
                    if isinstance(n, ast.Call)
                    and ast.unparse(n.func) == "hass.services.async_register"]
        assert not roh, f"registered without the loaded-entry guard: {roh}"

    def test_the_message_is_translated_in_every_language(self):
        import json
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        for f in [base / "strings.json", *sorted((base / "translations").glob("*.json"))]:
            d = json.loads(f.read_text(encoding="utf-8"))
            assert "entry_not_loaded" in d.get("exceptions", {}), f.name


# ── formerly tests/test_coverage_services.py ────────────────────────────────────
#
# services.py — quality scale, test-coverage.
#
# Quiet hours on a Prime robot take exactly one of two shapes: a daily
# window (start AND end) or a one-off end (ends_at). Anything else is a
# clear refusal before the cloud is touched. Real registry and entries.

def _robot_entity(hass, *, prime=True):
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "PB"})
    entry.add_to_hass(hass)
    robot = MagicMock(set_dnd_settings=AsyncMock())
    entry.runtime_data = SimpleNamespace(prime_robot=robot, prime_rest=robot if prime else None,
                                         prime_household_id="h1" if prime else None)
    eid = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, "PB_vac", config_entry=entry,
                                                 suggested_object_id="robbie").entity_id
    return eid, robot


def _call(hass, **data):
    return SimpleNamespace(hass=hass, service="test", data=data)


def _two_vacuums(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    a = reg.async_get_or_create("vacuum", DOMAIN, "A_vac", config_entry=entry, suggested_object_id="downstairs").entity_id
    b = reg.async_get_or_create("vacuum", DOMAIN, "B_vac", config_entry=entry, suggested_object_id="upstairs").entity_id
    return a, b


def _fav_entity(hass, *, kind, has_cloud=True):
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(
        connection_type=ConnectionType.CLOUD_ONLY if kind == "prime" else ConnectionType.LOCAL_PUSH,
        has_cloud=has_cloud)
    eid = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, f"{kind}_vac", config_entry=entry,
                                                 suggested_object_id=kind).entity_id
    return eid, entry


_HANDLERS = [
    ("smart_start", lambda c: svc.async_handle_smart_start(c)),
    ("clean_overdue_rooms", lambda c: svc.async_handle_clean_overdue_rooms(c)),
    ("auto_clean_dirty_rooms", lambda c: svc.async_handle_auto_clean_dirty_rooms(c)),
    ("reset_filter", lambda c: svc._handle_reset_service(c.hass, c, "filter")),
    ("inspect_reset", lambda c: svc._handle_inspect_reset_service(c.hass, c, "wheels")),
]


def _maint_entity(hass, *, prime, store=True, hours=None):
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
    entry.add_to_hass(hass)
    maint = MagicMock(async_save=AsyncMock()) if store else None
    data = SimpleNamespace(
        connection_type=ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH,
        maintenance_store=maint, blid="B",
        # The shapes the robots send (4.5.0b4): the fixture used to build
        # `ro-stats.runtimeStats.hours`, the key the code wrongly read, and
        # so passed while every real Prime reset was booked at 0.
        prime_status_coordinator=SimpleNamespace(data={
            "ro-currentstate": {"runtimeStats": {"hr": hours, "min": 12}},
            "ro-stats": {"runtimestats": {"hr": 7, "min": 57}, "bbsys": {"hr": 7354, "min": 0}},
        }),
        roomba_reported_state=lambda: {"bbrun": {"hr": hours}})
    entry.runtime_data = data
    eid = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, "B_vac", config_entry=entry,
                                                 suggested_object_id="robbie").entity_id
    return eid, maint


class TestQuietHours:

    @pytest.mark.parametrize("data", [
        {"start": dt.time(22, 0)},                                              # start without end
        {"start": dt.time(22, 0), "end": dt.time(7, 0), "ends_at": dt.datetime(2026, 9, 24, 7)},  # both
        {},                                                                     # neither
    ], ids=["start_only", "both_shapes", "neither"])
    @pytest.mark.asyncio
    async def test_exactly_one_shape_is_accepted(self, hass, data):
        eid, robot = _robot_entity(hass)
        with pytest.raises(ServiceValidationError_m):
            await svc.async_handle_set_quiet_hours(_call(hass, entity_id=eid, **data))
        robot.set_dnd_settings.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_daily_window_is_sent_in_minutes_since_midnight(self, hass):
        eid, robot = _robot_entity(hass)
        await svc.async_handle_set_quiet_hours(_call(hass, entity_id=eid, start=dt.time(22, 30), end=dt.time(6, 15)))
        household, body = robot.set_dnd_settings.await_args.args
        assert household == "h1"
        assert body == {"dailyStart": 22 * 60 + 30, "dailyEnd": 6 * 60 + 15}

    @pytest.mark.asyncio
    async def test_a_one_off_end_is_sent_in_utc_milliseconds(self, hass):
        from homeassistant.util import dt as dt_util

        eid, robot = _robot_entity(hass)
        when = dt.datetime(2026, 9, 24, 7, 0, tzinfo=dt.UTC)
        await svc.async_handle_set_quiet_hours(_call(hass, entity_id=[eid], ends_at=when))
        _h, body = robot.set_dnd_settings.await_args.args
        assert body == {"endsAt": int(when.timestamp() * 1000)}

    @pytest.mark.asyncio
    async def test_an_unknown_entity_is_refused(self, hass):
        with pytest.raises(ServiceValidationError_m):
            await svc.async_handle_set_quiet_hours(_call(hass, entity_id="vacuum.nobody", start=dt.time(22), end=dt.time(6)))

    @pytest.mark.asyncio
    async def test_a_classic_robot_is_refused(self, hass):
        eid, _robot = _robot_entity(hass, prime=False)
        with pytest.raises(ServiceValidationError_m):
            await svc.async_handle_set_quiet_hours(_call(hass, entity_id=eid, start=dt.time(22), end=dt.time(6)))


class TestCleanSequence:

    @pytest.mark.asyncio
    async def test_the_second_starts_once_the_first_has_docked(self, hass):
        a, b = _two_vacuums(hass)
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b))
        hass.states.async_set(a, "returning")
        await hass.async_block_till_done()
        assert starts == []
        hass.states.async_set(a, "docked")
        await hass.async_block_till_done()
        assert [c.data["entity_id"] for c in starts] == [b]
        # One-shot: a later docking does not start it again.
        hass.states.async_set(a, "cleaning")
        hass.states.async_set(a, "docked")
        await hass.async_block_till_done()
        assert len(starts) == 1

    @pytest.mark.asyncio
    async def test_an_error_counts_only_when_completion_is_not_required(self, hass):
        a, b = _two_vacuums(hass)
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b, require_completed=True))
        hass.states.async_set(a, "error")
        await hass.async_block_till_done()
        assert starts == []

    @pytest.mark.asyncio
    async def test_with_completion_not_required_an_error_also_hands_over(self, hass):
        a, b = _two_vacuums(hass)
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b, require_completed=False))
        hass.states.async_set(a, "error")
        await hass.async_block_till_done()
        assert len(starts) == 1

    @pytest.mark.asyncio
    async def test_a_delay_waits_before_starting(self, hass, monkeypatch):
        import asyncio

        waited = []
        real_sleep = asyncio.sleep

        async def _sleep(s, *a, **k):
            waited.append(s)
            await real_sleep(0)   # still yield: HA's own waiting relies on it

        monkeypatch.setattr(asyncio, "sleep", _sleep)
        a, b = _two_vacuums(hass)
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b, delay_minutes=3))
        hass.states.async_set(a, "docked")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert 180 in waited and len(starts) == 1

    @pytest.mark.asyncio
    async def test_an_unload_ends_the_sequence(self, hass):
        """4.5.0: the listener outlived an unload or reload, and robot B
        could still be started by an integration that was gone."""
        a, b = _two_vacuums(hass)
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b))
        await entry._async_process_on_unload(hass)
        hass.states.async_set(a, "docked")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert starts == []

    @pytest.mark.asyncio
    async def test_a_finished_sequence_leaves_nothing_behind(self, hass):
        """Review, 4.5.0: every call added its own unload callback to both
        entries, kept until the next reload. One per entry now, and a
        finished sequence leaves it empty."""
        a, b = _two_vacuums(hass)
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        starts = async_mock_service(hass, "vacuum", "start")
        before = len(entry._on_unload or [])
        for _ in range(3):
            hass.states.async_set(a, "cleaning")
            await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b))
            hass.states.async_set(a, "docked")
            await hass.async_block_till_done(wait_background_tasks=True)
        assert len(starts) == 3
        assert len(entry._on_unload or []) - before <= 1
        assert svc._SEQUENCE_ENDS.get(entry.entry_id) == set()

    @pytest.mark.asyncio
    async def test_an_unload_cancels_a_waiting_start(self, hass, monkeypatch):
        import asyncio

        gate = asyncio.Event()
        real_sleep = asyncio.sleep

        async def _sleep(s, *a, **k):
            if s >= 60:
                await gate.wait()   # the delay: until the test says so
            else:
                await real_sleep(s, *a, **k)

        monkeypatch.setattr(asyncio, "sleep", _sleep)
        a, b = _two_vacuums(hass)
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        starts = async_mock_service(hass, "vacuum", "start")
        hass.states.async_set(a, "cleaning")
        await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id=b, delay_minutes=5))
        hass.states.async_set(a, "docked")
        # Not async_block_till_done: it would wait for the gated start
        # itself if that ever went back onto hass, and hang, not fail.
        for _ in range(5):
            await real_sleep(0)
        await entry._async_process_on_unload(hass)
        gate.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert starts == []

    @pytest.mark.asyncio
    async def test_a_foreign_entity_is_refused_with_a_translated_message(self, hass):
        a, _b = _two_vacuums(hass)
        with pytest.raises(ServiceValidationError_m) as exc:
            await svc.async_handle_clean_sequence(_call(hass, entity_id=a, target_entity_id="vacuum.other_brand"))
        assert exc.value.translation_key == "not_a_roomba_plus_vacuum"
        assert exc.value.translation_placeholders == {"entity_id": "vacuum.other_brand"}


class TestRunFavorite:

    @pytest.mark.asyncio
    async def test_a_prime_favourite_runs_through_the_cloud(self, hass, monkeypatch):
        run = AsyncMock(return_value=True)
        monkeypatch.setattr(svc, "async_run_favorite", run)
        eid, entry = _fav_entity(hass, kind="prime")
        await svc.async_handle_run_favorite(_call(hass, entity_id=[eid], favorite_id="f1"))
        run.assert_awaited_once_with(entry, "f1")

    @pytest.mark.asyncio
    async def test_a_classic_favourite_needs_the_cloud_account(self, hass, monkeypatch):
        run = AsyncMock(return_value=True)
        monkeypatch.setattr(svc, "async_run_classic_favorite", run)
        eid, _entry = _fav_entity(hass, kind="classic", has_cloud=False)
        with pytest.raises(ServiceValidationError_m):
            await svc.async_handle_run_favorite(_call(hass, entity_id=[eid], favorite_id="f1"))
        run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_classic_favourite_with_the_account_runs(self, hass, monkeypatch):
        run = AsyncMock(return_value=True)
        monkeypatch.setattr(svc, "async_run_classic_favorite", run)
        eid, entry = _fav_entity(hass, kind="classic")
        await svc.async_handle_run_favorite(_call(hass, entity_id=[eid], favorite_id="f1"))
        run.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_favourite_that_did_not_run_is_reported(self, hass, monkeypatch):
        monkeypatch.setattr(svc, "async_run_favorite", AsyncMock(return_value=False))
        eid, _entry = _fav_entity(hass, kind="prime")
        with pytest.raises(ServiceValidationError_m):
            await svc.async_handle_run_favorite(_call(hass, entity_id=[eid], favorite_id="nope"))

    @pytest.mark.asyncio
    async def test_an_unknown_entity_is_skipped(self, hass):
        await svc.async_handle_run_favorite(_call(hass, entity_id=["vacuum.nobody"], favorite_id="f1"))


class TestResetRobotProfile:

    @pytest.mark.asyncio
    async def test_each_robot_with_a_profile_is_reset_others_are_skipped(self, hass):
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
        entry.add_to_hass(hass)
        rps = MagicMock(async_reset=AsyncMock())
        entry.runtime_data = SimpleNamespace(robot_profile_store=rps)
        eid = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, "B_vac", config_entry=entry,
                                                     suggested_object_id="robbie").entity_id
        entry2 = MockConfigEntry(domain=DOMAIN, data={"blid": "C"})
        entry2.add_to_hass(hass)
        entry2.runtime_data = SimpleNamespace(robot_profile_store=None)
        eid2 = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, "C_vac", config_entry=entry2,
                                                      suggested_object_id="other").entity_id
        await svc.async_handle_reset_robot_profile(_call(hass, entity_id=[eid, eid2, "vacuum.nobody"]))
        rps.async_reset.assert_awaited_once_with(hass, entry.entry_id)

    @pytest.mark.asyncio
    async def test_a_single_entity_id_string_is_accepted(self, hass):
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
        entry.add_to_hass(hass)
        rps = MagicMock(async_reset=AsyncMock())
        entry.runtime_data = SimpleNamespace(robot_profile_store=rps)
        eid = er.async_get(hass).async_get_or_create("vacuum", DOMAIN, "B_vac", config_entry=entry,
                                                     suggested_object_id="robbie").entity_id
        await svc.async_handle_reset_robot_profile(_call(hass, entity_id=eid))
        rps.async_reset.assert_awaited_once()


class TestMaintenanceChangeReachesTheEntities:
    """After a reset, the sensors must show the NEW value at once.

    The old path wrote each chosen sensor's CURRENT state back with a new
    timestamp -- the old value -- and the reset buttons refreshed only
    themselves. The new value appeared with the robot's next message."""

    @pytest.mark.asyncio
    async def test_an_entity_re_renders_its_new_value_on_the_signal(self, hass, monkeypatch):
        from homeassistant.components.sensor import SensorEntity

        from custom_components.roomba_plus.entity import IRobotEntity

        store = {"hours": 120}

        class _Remaining(IRobotEntity, SensorEntity):
            _attr_unique_id = "roomba_plus_B_filter_remaining_hours"
            _attr_has_entity_name = False
            _attr_name = "filter remaining"

            @property
            def native_value(self):
                return store["hours"]

        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": {}}}
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
        entry.add_to_hass(hass)
        entry.runtime_data = SimpleNamespace(blid="B")
        e = _Remaining(roomba, "B")
        e._config_entry = entry
        monkeypatch.setattr(IRobotEntity, "_async_update_device_name", AsyncMock())
        from homeassistant.helpers.entity_platform import EntityPlatform

        platform = EntityPlatform(hass=hass, logger=MagicMock(), domain="sensor", platform_name=DOMAIN,
                                  platform=None, scan_interval=__import__("datetime").timedelta(seconds=30),
                                  entity_namespace=None)
        await platform.async_add_entities([e])
        await hass.async_block_till_done()
        assert hass.states.get(e.entity_id).state == "120"

        store["hours"] = 150          # the reset wrote the store
        svc._async_signal_maintenance_changed(hass, entry)
        await hass.async_block_till_done()
        assert hass.states.get(e.entity_id).state == "150"


@pytest.mark.parametrize("name,handler", _HANDLERS, ids=[n for n, _ in _HANDLERS])
@pytest.mark.asyncio
async def test_an_unknown_robot_given_as_a_string_is_refused_with_a_translated_message(hass, name, handler):
    with pytest.raises(ServiceValidationError_m) as exc:
        await handler(_call(hass, entity_id="vacuum.nobody"))
    assert exc.value.translation_key, f"{name}: refusal without a translation key"
    assert exc.value.translation_domain == DOMAIN


class TestRouteOrder:
    """Room order by nearest neighbour from the dock. Routing is a bonus:
    anything missing or failing keeps the user's order."""

    def _data(self, *, centroids=None, dock=(0.0, 0.0), error=None):
        aligner = MagicMock(aligned=True)
        aligner.room_centroids_umf = MagicMock(side_effect=error, return_value=centroids or {})
        aligner.pose_to_umf.return_value = dock
        return SimpleNamespace(umf_aligner=aligner)

    def test_nearest_room_first(self):
        data = self._data(centroids={"1": (9.0, 0.0), "2": (1.0, 0.0), "3": (5.0, 0.0)})
        out = svc._route_optimize_order(data, ["Far", "Near", "Mid"], {"1": "Far", "2": "Near", "3": "Mid"})
        assert out == ["Near", "Mid", "Far"]

    @pytest.mark.parametrize("kw", [{"error": RuntimeError("map")}, {"centroids": {}}, {"dock": None}],
                             ids=["failing_aligner", "no_centroids", "no_dock"])
    def test_anything_missing_keeps_the_users_order(self, kw):
        order = ["Far", "Near"]
        assert svc._route_optimize_order(self._data(**kw), order, {"1": "Far", "2": "Near"}) == order


class TestUnwrapStringifiedList:

    @pytest.mark.parametrize("names,known,out", [
        (["Kitchen, Hall"], {"Kitchen", "Hall"}, ["Kitchen", "Hall"]),      # comma list of known rooms
        (["Dining, Living"], {"Dining, Living"}, ["Dining, Living"]),       # a room whose name has a comma
        (["['Kitchen', 'Hall']"], set(), ["Kitchen", "Hall"]),              # a stringified list
        (["[not python"], set(), ["[not python"]),                          # unparseable stays as given
        (["[1, 2]"], set(), ["[1, 2]"]),                                    # not a list of names
        (["A", "B"], set(), ["A", "B"]),                                    # already a list
    ])
    def test_cases(self, names, known, out):
        assert svc._unwrap_stringified_list(names, known) == out



class TestCleanZoneOnClassic:
    """@Hardy-196 (i7+, 4.2.18): the zone select listed "Esstisch", and
    `clean_zone` with that name answered "not found" -- it read only
    Prime's name sources, and kept only ids from `discovered_zone_ids`,
    which on his robot held two of the four zones."""

    def _setup(self, *, zones, options=None):
        from custom_components.roomba_plus.models import ConnectionType

        backend = MagicMock()
        backend.clean_rooms = AsyncMock()
        runtime = MagicMock()
        runtime.connection_type = ConnectionType.LOCAL_PUSH
        runtime.cloud_coordinator.data = {"pmaps": []}
        runtime.cloud_coordinator.zones = zones
        config_entry = entry_mock()
        config_entry.runtime_data = runtime
        config_entry.options = {"discovered_zone_ids": ["16", "21"], **(options or {})}
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = config_entry
        return hass, backend

    async def _run(self, hass, backend, names):
        from custom_components.roomba_plus.services import async_handle_clean_zone

        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.roomba"], "zone_name": names}
        with patch(
            "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch("custom_components.roomba_plus.services.er.async_get"):
            await async_handle_clean_zone(call)
        return backend.clean_rooms.await_args.args[0]

    ZONES = [
        {"id": "16", "name": "Insel"}, {"id": "21", "name": "Couch"},
        {"id": "30", "name": "Toilette"}, {"id": "31", "name": "Esstisch"},
    ]

    @pytest.mark.asyncio
    async def test_a_cloud_zone_name_resolves(self):
        hass, backend = self._setup(zones=self.ZONES)
        assert await self._run(hass, backend, ["Esstisch"]) == ["zid_31"]

    @pytest.mark.asyncio
    async def test_case_and_accents_do_not_matter(self):
        hass, backend = self._setup(zones=[{"id": "5", "name": "Küche Insel"}])
        assert await self._run(hass, backend, ["kuche insel"]) == ["zid_5"]

    @pytest.mark.asyncio
    async def test_a_renamed_zone_answers_to_both_names(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        for name in ("Tisch", "Esstisch"):
            hass, backend = self._setup(
                zones=self.ZONES, options={CONF_SMART_ZONE_ALIASES: {"31": "Tisch"}}
            )
            assert await self._run(hass, backend, [name]) == ["zid_31"]

    @pytest.mark.asyncio
    async def test_a_zone_start_is_watched_like_a_room_start(self):
        """4.5.2: a zone start is the same region command as a room
        start and is swallowed the same ways; only rooms were watched."""
        hass, backend = self._setup(zones=self.ZONES)
        with patch(
            "custom_components.roomba_plus.services.watch_for_swallowed_command"
        ) as watch:
            await self._run(hass, backend, ["Esstisch"])
        entry = hass.config_entries.async_get_entry.return_value
        watch.assert_called_once()
        assert watch.call_args.args[1:3] == (entry, "clean_zone")

    @pytest.mark.asyncio
    async def test_an_unknown_name_lists_the_known_ones(self):
        from homeassistant.exceptions import ServiceValidationError

        hass, backend = self._setup(zones=self.ZONES)
        with pytest.raises(ServiceValidationError, match="Esstisch"):
            await self._run(hass, backend, ["Balkon"])
        backend.clean_rooms.assert_not_awaited()


class TestMaintenanceActions:
    """4.5.0: maintenance_done and maintenance_snooze reach the robot's
    maintenance entries, and refuse an entity that is not a robot's."""

    def _call(self, hass, service, **data):
        return SimpleNamespace(
            hass=hass, service=service, data={"entity_id": ["vacuum.robo"], **data},
        )

    def _entry(self, tracker, domain=DOMAIN):
        return SimpleNamespace(domain=domain, runtime_data=SimpleNamespace(maintenance=tracker))

    @pytest.mark.asyncio
    async def test_done_and_snooze_reach_the_tracker_once_per_robot(self):
        tracker = MagicMock()
        tracker.async_done = AsyncMock()
        tracker.async_snooze = AsyncMock()
        hass = MagicMock()
        with patch.object(svc, "_resolve_config_entry_from_entity",
                          return_value=self._entry(tracker)):
            call = self._call(hass, "maintenance_done", item="replace.filter", action="clean")
            call.data["entity_id"] = ["vacuum.robo", "sensor.robo_maintenance"]
            await svc.async_handle_maintenance_done(call)
            await svc.async_handle_maintenance_snooze(
                self._call(hass, "maintenance_snooze", item="replace.filter", days=2)
            )
        tracker.async_done.assert_awaited_once_with("replace.filter", "clean", via="action")
        tracker.async_snooze.assert_awaited_once_with("replace.filter", 2.0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("entry", [
        SimpleNamespace(domain="other", runtime_data=SimpleNamespace(maintenance=object())),
        SimpleNamespace(domain=DOMAIN, runtime_data=SimpleNamespace(maintenance=None)),
    ])
    async def test_an_entity_without_maintenance_is_refused(self, entry):
        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=entry):
            with pytest.raises(ServiceValidationError_m) as err:
                await svc.async_handle_maintenance_done(
                    self._call(MagicMock(), "maintenance_done", item="replace.filter")
                )
        assert err.value.translation_key == "maintenance_store_unavailable"


class TestForgetLearnedAction:

    @pytest.mark.asyncio
    async def test_it_reaches_the_tracker(self):
        tracker = MagicMock()
        tracker.async_forget_learned = AsyncMock(return_value=[])
        entry = SimpleNamespace(domain=DOMAIN, runtime_data=SimpleNamespace(maintenance=tracker))
        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=entry):
            await svc.async_handle_maintenance_forget_learned(SimpleNamespace(
                hass=MagicMock(), service="maintenance_forget_learned",
                data={"entity_id": ["vacuum.r"], "item": ["replace.filter"]},
            ))
            await svc.async_handle_maintenance_forget_learned(SimpleNamespace(
                hass=MagicMock(), service="maintenance_forget_learned",
                data={"entity_id": ["vacuum.r"], "item": []},
            ))
        assert [c.args for c in tracker.async_forget_learned.await_args_list] == [
            (["replace.filter"],), ((),),
        ]


from homeassistant.exceptions import ServiceValidationError as HAServiceValidationError  # noqa: E402


class TestRetryMissedRooms:
    """4.6.0 (A5, #178): clean the rooms a mission skipped or did not
    reach, through clean_room, in the order the mission asked."""

    @staticmethod
    def _call(records, data):
        from unittest.mock import AsyncMock, MagicMock

        call = MagicMock()
        call.data = data
        reg_entry = MagicMock(config_entry_id="E1")
        store = MagicMock()
        store.latest.return_value = records[-1] if records else None
        store.find_by_id.side_effect = lambda mid: next(
            (r for r in records if r.id == mid), None
        )
        config_entry = MagicMock()
        config_entry.runtime_data.mission_store = store
        call.hass.config_entries.async_get_entry.return_value = config_entry
        call.hass.services.async_call = AsyncMock()
        return call, reg_entry

    @staticmethod
    def _record(mid, **fields):
        rec = {
            "id": mid, "result": "completed", "scope": "rooms",
            "zones": ["Kitchen", "Hall", "Bath"],
            "last_cleaned_rooms": ["Kitchen", "Hall", "Bath"], "skipped_rooms": [],
        }
        rec.update(fields)
        return record_of(rec)

    async def _run(self, call, reg_entry):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.services import async_handle_retry_missed_rooms

        reg = MagicMock()
        reg.async_get.return_value = reg_entry
        with patch("custom_components.roomba_plus.services.er.async_get", return_value=reg):
            await async_handle_retry_missed_rooms(call)

    @pytest.mark.asyncio
    async def test_the_latest_missions_rooms_go_to_clean_room(self):
        call, reg_entry = self._call(
            [self._record("m_2", skipped_rooms=["Bath"], last_cleaned_rooms=["Hall"])],
            {"entity_id": "vacuum.robo"},
        )
        await self._run(call, reg_entry)
        call.hass.services.async_call.assert_awaited_once_with(
            "roomba_plus", "clean_room",
            {"entity_id": "vacuum.robo", "room_name": ["Kitchen", "Bath"], "ordered": True},
            blocking=True,
        )

    @pytest.mark.asyncio
    async def test_a_named_mission(self):
        call, reg_entry = self._call(
            [self._record("m_1", skipped_rooms=["Hall"], last_cleaned_rooms=["Kitchen", "Bath"]),
             self._record("m_2")],
            {"entity_id": "vacuum.robo", "mission_id": "m_1"},
        )
        await self._run(call, reg_entry)
        assert call.hass.services.async_call.await_args.args[2]["room_name"] == ["Hall"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("records", "data", "key"), [
        ([], {"entity_id": "vacuum.robo"}, "mission_not_found"),
        ([record_of({"id": "m_1", "result": "completed"})], {"entity_id": "vacuum.robo"}, "nothing_to_retry"),
        ([], {"entity_id": "vacuum.robo", "mission_id": "m_9"}, "mission_not_found"),
    ])
    async def test_nothing_to_do_is_said(self, records, data, key):
        call, reg_entry = self._call(records, data)
        with pytest.raises(HAServiceValidationError) as err:
            await self._run(call, reg_entry)
        assert err.value.translation_key == key
        call.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unknown_entity_and_missing_history(self):
        call, _ = self._call([], {"entity_id": "vacuum.nope"})
        with pytest.raises(HAServiceValidationError) as err:
            await self._run(call, None)
        assert err.value.translation_key == "entity_not_found"
        call, reg_entry = self._call([], {"entity_id": "vacuum.robo"})
        call.hass.config_entries.async_get_entry.return_value.runtime_data.mission_store = None
        with pytest.raises(HAServiceValidationError) as err:
            await self._run(call, reg_entry)
        assert err.value.translation_key == "no_mission_history"


class TestSendWatched:
    """4.6.0: every other start path is watched like start, room and zone."""

    @staticmethod
    def _closed():
        return {"cycle": "none", "phase": "charge"}

    @pytest.mark.asyncio
    async def test_a_start_from_a_closed_cycle_is_watched(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus import services as svc

        watch = MagicMock()
        monkeypatch.setattr(svc, "watch_for_swallowed_command", watch)
        monkeypatch.setattr(svc, "_mission_snapshot", lambda _e: self._closed())
        send = AsyncMock(return_value=True)
        hass, entry = MagicMock(), MagicMock()
        assert await svc.async_send_watched(hass, entry, "favorite", send) is True
        send.assert_awaited_once()
        assert watch.call_args.args == (hass, entry, "favorite", self._closed(), send)

    @pytest.mark.asyncio
    async def test_not_into_an_open_mission_not_when_nothing_was_sent(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus import services as svc

        watch = MagicMock()
        monkeypatch.setattr(svc, "watch_for_swallowed_command", watch)
        monkeypatch.setattr(
            svc, "_mission_snapshot", lambda _e: {"cycle": "clean", "phase": "run"}
        )
        await svc.async_send_watched(MagicMock(), MagicMock(), "x", AsyncMock())
        monkeypatch.setattr(svc, "_mission_snapshot", lambda _e: self._closed())
        assert await svc.async_send_watched(
            MagicMock(), MagicMock(), "x", AsyncMock(return_value=False)
        ) is False
        send = AsyncMock()
        await svc.async_send_watched(MagicMock(), None, "x", send)
        send.assert_awaited_once()
        watch.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_favorite_is_watched_on_both_generations(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus import services as svc
        from custom_components.roomba_plus.models import ConnectionType

        watched = AsyncMock(return_value=True)
        monkeypatch.setattr(svc, "async_send_watched", watched)
        monkeypatch.setattr(svc, "async_run_favorite", AsyncMock(return_value=True))
        monkeypatch.setattr(svc, "async_run_classic_favorite", AsyncMock(return_value=True))
        for connection in (ConnectionType.CLOUD_ONLY, ConnectionType.LOCAL_PUSH):
            config_entry = MagicMock()
            config_entry.runtime_data.connection_type = connection
            config_entry.runtime_data.has_cloud = True
            call = MagicMock()
            call.data = {"favorite_id": "f1", "entity_id": ["vacuum.r"]}
            call.hass.config_entries.async_get_entry.return_value = config_entry
            reg = MagicMock()
            reg.async_get.return_value = MagicMock(config_entry_id="E1")
            monkeypatch.setattr(svc.er, "async_get", lambda _h, reg=reg: reg)
            await svc.async_handle_run_favorite(call)
            assert watched.await_args.args[2] == "run_favorite"
        assert watched.await_count == 2

def _watched(monkeypatch, module):
    """Replace `async_send_watched` in `module` by one that records `what`
    and sends."""
    seen: list = []

    async def _through(hass, entry, what, send):
        seen.append(what)
        return await send()

    monkeypatch.setattr(module, "async_send_watched", _through)
    return seen


class TestTheOtherStartsAreWatched:
    """4.6.0: smart_start without blocking sensors and auto_clean_dirty_rooms
    go through the command watch as well."""

    @pytest.mark.asyncio
    async def test_smart_start_on_both_generations(self, monkeypatch):
        from custom_components.roomba_plus import services as svc

        seen = _watched(monkeypatch, svc)
        cases = TestHandleSmartStartConnectionTypeBranching()
        await cases.test_prime_no_blocking_manager_calls_send_simple_command()
        await cases.test_classic_no_blocking_manager_still_calls_roomba_start()
        assert seen == ["smart_start", "smart_start"]

    @pytest.mark.asyncio
    async def test_auto_clean_dirty_rooms_rooms_and_fallback(self, monkeypatch):
        from custom_components.roomba_plus import services as svc

        seen = _watched(monkeypatch, svc)
        cases = TestAutoCleanDirtyRooms()
        await cases.test_prime_cleans_the_rooms_the_robot_rates_dirty()
        await cases.test_prime_with_nothing_dirty_cleans_the_house()
        assert seen == ["auto_clean_dirty_rooms", "auto_clean_dirty_rooms"]


class TestALateStartIsMeasured:
    """4.6.0: a command reported as not delivered is watched a few minutes
    longer; a mission that begins then is recorded with its time, which is
    the measurement the Prime grace waits for."""

    @pytest.mark.asyncio
    async def test_started_late_is_recorded_once(self, monkeypatch):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import command_watch
        from custom_components.roomba_plus import services as svc

        closed = {"cycle": "none", "phase": "charge", "notReady": 0, "error": 0}
        opened = {"cycle": "clean", "phase": "run", "notReady": 0, "error": 0}
        states = iter([closed] * 40 + [opened] * 5)
        monkeypatch.setattr(command_watch, "mission_status", lambda _e: next(states))
        entry = TestASwallowedCommandIsReported._prime_entry(closed)
        hass = MagicMock()
        await svc._async_warn_if_swallowed(hass, entry, "start", None, None)
        outcomes = [w["outcome"] for w in entry.runtime_data.command_watches]
        assert outcomes == ["not_delivered", "started_late"]
        late = entry.runtime_data.command_watches[-1]
        assert late["waited_sec"] > svc._PRIME_SWALLOWED_COMMAND_GRACE_SEC
        assert late["phase"] == "run"
        # Only the one event: a late start is recorded, not announced.
        assert hass.bus.async_fire.call_count == 1

    @pytest.mark.asyncio
    async def test_the_late_watch_ends(self, monkeypatch):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import command_watch
        from custom_components.roomba_plus import services as svc

        closed = {"cycle": "none", "phase": "charge", "notReady": 0, "error": 0}
        calls = []
        monkeypatch.setattr(command_watch, "mission_status", lambda _e: calls.append(1) or closed)
        entry = TestASwallowedCommandIsReported._prime_entry(closed)
        await svc._async_warn_if_swallowed(MagicMock(), entry, "start", None, None)
        assert [w["outcome"] for w in entry.runtime_data.command_watches] == ["not_delivered"]
        assert len(calls) < 100


class TestThePrimeArchiveIsInTheBackup:
    """4.6.0, A4: the Prime mission archive goes into a backup and comes
    back with a restore, as the Classic archive does since 4.5.2."""

    def test_listed(self):
        from custom_components.roomba_plus.prime_mission_archive import STORAGE_KEY_PREFIX
        from custom_components.roomba_plus.services import _BACKUP_STORES

        assert ("prime_mission_archive", STORAGE_KEY_PREFIX) in _BACKUP_STORES


class TestTheResponseActions:
    """B6, B8 (4.6.0): get_rooms, get_missions, get_mission, plan_clean
    answer from mission_queries for the robot of the entity."""

    @staticmethod
    def _call(**data):
        from types import SimpleNamespace

        return SimpleNamespace(hass=MagicMock(), data={"entity_id": "vacuum.r", **data})

    @staticmethod
    def _entry(runtime=True):
        entry = MagicMock()
        if not runtime:
            entry.runtime_data = None
        return entry

    @pytest.mark.asyncio
    async def test_each_answers(self):
        from custom_components.roomba_plus import services as svc

        entry = self._entry()
        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=entry), \
                patch.object(svc.mission_queries, "rooms_of", return_value=[{"id": "1"}]), \
                patch.object(svc.mission_queries, "missions_of", return_value=[{"id": "m"}]) as missions, \
                patch.object(svc.mission_queries, "find_mission", return_value={"id": "m"}), \
                patch.object(svc.mission_queries, "mission_detail", return_value={"id": "m", "x": 1}), \
                patch.object(svc.mission_queries, "plan_clean", return_value={"total_sec": 1}) as plan:
            assert await svc.async_handle_get_rooms(self._call()) == {
                "rooms": [{"id": "1"}], "read_at": None,
            }
            assert await svc.async_handle_get_missions(self._call(limit=5, days=3)) == {
                "missions": [{"id": "m"}],
            }
            assert missions.call_args.kwargs == {"limit": 5, "days": 3}
            assert await svc.async_handle_get_mission(self._call()) == {"id": "m", "x": 1}
            assert await svc.async_handle_plan_clean(self._call(room_name="Kitchen")) == {"total_sec": 1}
            assert plan.call_args.args[2] == ["Kitchen"]
            await svc.async_handle_plan_clean(self._call())
            assert plan.call_args.args[2] is None

    @pytest.mark.asyncio
    async def test_an_unknown_mission_is_an_error(self):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services as svc

        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=self._entry()), \
                patch.object(svc.mission_queries, "find_mission", return_value=None):
            with pytest.raises(ServiceValidationError):
                await svc.async_handle_get_mission(self._call(mission_id="nope"))

    @pytest.mark.asyncio
    async def test_a_robot_not_loaded_is_an_error(self):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services as svc

        with patch.object(svc, "_resolve_config_entry_from_entity", return_value=self._entry(False)):
            with pytest.raises(ServiceValidationError):
                await svc.async_handle_get_rooms(self._call())


@pytest.mark.asyncio
async def test_prefix_change_during_the_command_watch_never_resends(monkeypatch):
    from custom_components.roomba_plus import command_watch, services
    entry = TestASwallowedCommandIsReported._prime_entry(
        {'cycle': 'none', 'phase': 'charge', 'notReady': 0, 'error': 0})
    entry.runtime_data.prime_robot.topic_prefix_changed = False
    resend = AsyncMock()
    hass = MagicMock()

    async def prefix_changes_while_waiting(_seconds):
        entry.runtime_data.prime_robot.topic_prefix_changed = True

    monkeypatch.setattr(command_watch, 'sleep', prefix_changes_while_waiting)
    await services._async_warn_if_swallowed(hass, entry, 'start', None, resend)
    resend.assert_not_awaited()
    hass.bus.async_fire.assert_not_called()


@pytest.mark.asyncio
async def test_entry_unload_cancels_the_old_command_watch_without_replay(hass, monkeypatch):
    import asyncio
    from homeassistant.config_entries import ConfigEntryState
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.roomba_plus import command_watch, services
    from custom_components.roomba_plus.const import DOMAIN

    observed = TestASwallowedCommandIsReported._prime_entry(
        {'cycle': 'none', 'phase': 'charge', 'notReady': 0, 'error': 0})
    observed.runtime_data.prime_robot.topic_prefix_changed = False
    entry = MockConfigEntry(domain=DOMAIN, state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    entry.runtime_data = observed.runtime_data
    sleeping = asyncio.Event()

    async def wait_for_unload(_seconds):
        sleeping.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(command_watch, 'sleep', wait_for_unload)
    resend = AsyncMock()
    task = entry.async_create_background_task(
        hass, services._async_warn_if_swallowed(hass, entry, 'start', None, resend),
        'prefix-change-watch-test')
    await asyncio.wait_for(sleeping.wait(), 1)
    entry.runtime_data.prime_robot.topic_prefix_changed = True
    await entry._async_process_on_unload(hass)
    assert task.cancelled()
    resend.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('after_resend', [False, True])
async def test_a_watch_ended_by_a_prefix_change_records_why(monkeypatch, caplog, after_resend):
    """Ended for a known prefix change: recorded as such, not as not delivered,
    and no resend is decided after the signal."""
    import logging

    from custom_components.roomba_plus import command_watch, services
    entry = TestASwallowedCommandIsReported._prime_entry(
        {'cycle': 'none', 'phase': 'charge', 'notReady': 0, 'error': 0})
    entry.runtime_data.prime_robot.topic_prefix_changed = False
    hass = MagicMock()

    async def resend():
        entry.runtime_data.prime_robot.topic_prefix_changed = True

    async def no_wait(_seconds):
        if not after_resend:
            entry.runtime_data.prime_robot.topic_prefix_changed = True

    monkeypatch.setattr(command_watch, 'sleep', no_wait)
    resend_mock = AsyncMock(side_effect=resend)
    caplog.set_level(logging.INFO, logger='custom_components.roomba_plus.services')
    await services._async_warn_if_swallowed(hass, entry, 'start', None, resend_mock)

    outcomes = [(w['outcome'], w['resent']) for w in entry.runtime_data.command_watches]
    if after_resend:
        assert outcomes == [('resent', False), ('prefix_changed', True)]
        resend_mock.assert_awaited_once()
    else:
        assert outcomes == [('prefix_changed', False)]
        resend_mock.assert_not_awaited()
    hass.bus.async_fire.assert_not_called()
    assert 'topic prefix changed while this command was watched' in caplog.text


class TestExcludeMissionFromLearning:
    """B10: one mission's room times out of the learning, and back."""

    async def _run(self, mission_id, excluded=True, records=()):
        from custom_components.roomba_plus import room_times as rt
        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
        from custom_components.roomba_plus.services import (
            async_handle_exclude_mission_from_learning,
        )

        store = MissionStore()
        for rec in records:
            await store.async_append(rec)
        profile = RobotProfileStore()
        profile.async_save = AsyncMock()
        for mission, seconds in (("missionId:A", 600.0), ("missionId:X", 3000.0)):
            rt.remember(profile.room_estimate_cache, "Office", seconds, "mop")
            rt.add_run(profile.room_runs, mission, "Office", seconds, "mop")
        entry = _make_config_entry(entry_id="e1")
        entry.runtime_data.mission_store = store
        entry.runtime_data.robot_profile_store = profile
        call = MagicMock()
        call.data = {"entity_id": "vacuum.robbie", "mission_id": mission_id, "excluded": excluded}
        call.hass.config_entries.async_get_entry.return_value = entry
        ent_reg = MagicMock()
        ent_reg.async_get.return_value = _make_entity_registry_entry("e1")
        with patch("custom_components.roomba_plus.services.er.async_get", return_value=ent_reg):
            result = await async_handle_exclude_mission_from_learning(call)
        return result, profile

    @pytest.mark.asyncio
    async def test_the_mission_is_found_by_its_record_id_and_saved(self):
        record = replace(_mission_record(id="m_1795000000"), cloud_id="X")
        result, profile = await self._run("m_1795000000", records=[record])

        assert result["rooms"] == [{"room": "Office", "mode": "mop", "before": 1800.0,
                                    "after": 600.0, "changed": True}]
        assert profile.room_estimate_cache["Office|measured|mop"] == pytest.approx(600.0)
        profile.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_mission_without_learned_runs_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError) as err:
            await self._run("m_nothing")
        assert err.value.translation_key == "mission_not_in_learning"


class TestCleanRoomTakesPrimeZones:
    """4.8-17 (card I19): a Prime zone that `rooms_metadata` does not list
    was refused with "is a zone rather than a room". It now goes with the
    rooms, typed as a zone."""

    @staticmethod
    def _backend():
        from types import SimpleNamespace

        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        kitchen = MagicMock(room_id="12", region_type="rid")
        kitchen.name = "Kitchen"
        map_data = MagicMock(rooms_metadata=[kitchen], zones_metadata=[])
        robot = MagicMock()
        robot.get_active_map_versions = AsyncMock(return_value=[{"p2map_id": "MAP-1"}])
        robot.get_map_metadata = AsyncMock(return_value=map_data)
        robot.get_map_region_names = AsyncMock(return_value={})
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        # Known only by name, as on @chairstacker's robot.
        data.prime_room_names = {"12": "Kitchen", "100": "Foyer Zone"}
        data.prime_room_map_ids = {"100": "MAP-1"}
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))
        backend.clean_rooms = AsyncMock()
        return backend

    @pytest.mark.asyncio
    async def test_a_zone_goes_with_the_rooms_in_order(self) -> None:
        from custom_components.roomba_plus import services

        backend = self._backend()
        call = MagicMock(data={})

        with patch.object(services, "watch_for_swallowed_command"), \
             patch.object(services, "_mission_snapshot", return_value=None):
            await services._async_clean_rooms_via_backend(
                backend, "vacuum.roomba", ["Foyer Zone", "Kitchen"],
                True, [None, None], call,
            )

        assert backend.clean_rooms.await_args.args[0] == ["MAP-1/zid_100", "MAP-1/12"]

    @pytest.mark.asyncio
    async def test_an_unknown_name_is_still_refused(self) -> None:
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services

        backend = self._backend()

        with pytest.raises(ServiceValidationError) as err:
            await services._async_clean_rooms_via_backend(
                backend, "vacuum.roomba", ["Attic"], True, [None], MagicMock(data={}),
            )

        assert err.value.translation_key == "unknown_rooms"
        backend.clean_rooms.assert_not_awaited()


def test_every_action_on_a_robot_takes_it_as_its_target():
    """4.8-4: the robot is the action's target, picked from Roomba+
    vacuums only, never a field of its own (explain_mission offered every
    vacuum, clean_sequence too)."""
    import yaml

    actions = yaml.safe_load(
        Path("custom_components/roomba_plus/services.yaml").read_text(encoding="utf-8")
    )
    for name, action in actions.items():
        fields = (action or {}).get("fields") or {}
        assert "entity_id" not in fields, name
        target = (action or {}).get("target")
        if target is not None:
            assert target["entity"]["integration"] == "roomba_plus", name


class TestASuctionLevelForOneRun:
    """Card I33: `suction_level` on `clean_room` and `clean_zone`, sent
    with the start; the select's pick is not touched, so a refused start
    leaves nothing behind for the next one."""

    @staticmethod
    def _prime_backend(monkeypatch):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        monkeypatch.setattr(services, "suction_levels",
                            lambda _entry: {1: "low", 2: "light"})
        backend = MagicMock(spec=PrimeRoomCleaning)
        backend._config_entry = MagicMock()
        backend._data = MagicMock()
        backend.available_rooms = AsyncMock(return_value={"Kitchen": "11", "Hall": "13"})
        backend.clean_rooms = AsyncMock()
        return backend

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("given", "level"), [("light", 2), ("1", 1)])
    async def test_a_room_start_carries_it(self, monkeypatch, given, level) -> None:
        from custom_components.roomba_plus import services

        backend = self._prime_backend(monkeypatch)
        call = MagicMock()
        call.hass = MagicMock()
        call.data = {"suction_level": given}
        with patch.object(services, "watch_for_swallowed_command"), \
             patch.object(services, "_mission_snapshot", return_value=None):
            await services._async_clean_rooms_via_backend(
                backend, "vacuum.roomba", ["Kitchen", "Hall"], True, [None, None], call,
            )
        assert backend.clean_rooms.await_args.kwargs["suction_level"] == [level, level]

    @pytest.mark.parametrize("given", ["deep", "7", "strong"])
    def test_a_level_the_robot_has_not_is_refused(self, monkeypatch, given) -> None:
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services

        backend = self._prime_backend(monkeypatch)
        with pytest.raises(ServiceValidationError) as err:
            services._run_suction_level(backend, backend._config_entry, given)
        assert err.value.translation_key == "not_a_suction_level"

    def test_a_classic_robot_refuses_it(self) -> None:
        """No suction per run on Classic; asked for, it says so."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        with pytest.raises(ServiceValidationError) as err:
            services._run_suction_level(MagicMock(spec=ClassicRoomCleaning), MagicMock(), "normal")
        # In its own words (review of 4.9.0b5, C5).
        assert err.value.translation_key == "suction_level_prime_only"
        assert services._run_suction_level(MagicMock(spec=ClassicRoomCleaning), MagicMock(), None) is None


class TestGentleModePerRoom:
    """`gentle` in `room_passes` (#354), from the action to the robot."""

    @pytest.mark.asyncio
    async def test_a_classic_robot_gets_it_for_the_rooms_that_name_it(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.replay import Replay, smart_map

        replay = Replay(hass, monkeypatch)
        robot = FakeClassicRobot(replay.blid)
        await replay.setup(
            {"cap": {"pmaps": 5}, "pmaps": [{"P": "260920T080000"}], "batPct": 100,
             "cleanMissionStatus": {"cycle": "none", "phase": "charge", "nMssn": 4, "error": 0,
                                    "notReady": 0, "mssnStrtTm": 0, "initiator": "none"}},
            cloud_pmaps=smart_map("P", [("2", "Kitchen", 300), ("3", "Playroom", 300),
                                        ("4", "Hall", 300)]),
            robot=robot,
        )
        try:
            before = len(robot.commands)
            await hass.services.async_call("roomba_plus", "clean_room", {
                "entity_id": replay.vacuum_entity_id,
                "room_passes": [{"name": "Playroom", "gentle": True}, {"name": "Hall"},
                                {"name": "Kitchen", "gentle": False}],
            }, blocking=True)
            await hass.async_block_till_done()
            # The fake does not start, so the start goes out once more.
            sent = robot.commands[before:]
            assert len(sent) == 2
            for command in sent:
                assert [(r["region_id"], r["params"].get("gentleMode"))
                        for r in command["regions"]] == [("3", 1), ("4", None), ("2", 0)]
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra", [{}, {"min_battery": 50}])
    @pytest.mark.parametrize("gentle", [True, False])
    async def test_a_prime_robot_refuses_it_at_once(
        self, hass, monkeypatch, enable_custom_integrations, gentle, extra,
    ):
        """Also a start that would wait for the battery first."""
        from homeassistant.exceptions import ServiceValidationError
        from tests.replay import PrimeReplay

        replay = PrimeReplay(hass, monkeypatch)
        await replay.setup({"ro-currentstate": {"batPct": 20}})
        try:
            with pytest.raises(ServiceValidationError) as err:
                await hass.services.async_call("roomba_plus", "clean_room", {
                    "entity_id": replay.vacuum_entity_id,
                    "room_passes": [{"name": "Kitchen", "gentle": gentle}], **extra,
                }, blocking=True)
            assert err.value.translation_key == "gentle_classic_only"
        finally:
            await replay.unload()


class TestAStartWaitsForTheBattery:
    """C11: `min_battery` on clean_room and smart_start. The waiting
    itself is BatteryWait's (test_battery_wait); here, what reaches it."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """The start runs after `_run`; the watch after it is tested
        elsewhere and would leave a coroutine behind on a MagicMock."""
        from custom_components.roomba_plus import services as svc_mod

        monkeypatch.setattr(svc_mod, "watch_for_swallowed_command", MagicMock())

    @staticmethod
    def _records():
        def mission(room, minutes, used):
            return record_of({
                "scope": "rooms", "zones": [room], "duration_min": minutes,
                "battery_used_pct": used, "battery_recharged": False,
                "recharge_min": None, "skipped_rooms": [], "result": "completed",
            })
        # @msva17's J9+: Room 3 used 37 %.
        return [mission("Room 1", 37, 25), mission("Room 3", 48, 37)]

    @staticmethod
    def _backend():
        backend = MagicMock()
        backend.available_rooms = AsyncMock(return_value={"Room 1": "1", "Room 3": "3"})
        backend.zones_by_name = AsyncMock(return_value={})
        backend.bare_map = None
        backend.clean_rooms = AsyncMock()
        return backend

    async def _run(
        self, handler, data, *, records=(), backend=None, cloud=None, prime=False, setup=None,
    ):
        from custom_components.roomba_plus import services as svc_mod
        from custom_components.roomba_plus.models import ConnectionType

        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.connection_type = (
            ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH
        )
        entry.runtime_data.blocking_manager = None
        entry.runtime_data.battery_wait = None
        entry.runtime_data.mission_store.records = list(records)
        entry.runtime_data.roomba.send_command = AsyncMock()
        entry.runtime_data.cloud_coordinator = cloud
        entry.options = {}
        if setup is not None:
            setup(entry)
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = entry
        hass.services.async_call = AsyncMock()
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.test"], "ordered": True, **data}
        wait = MagicMock()
        wait.async_start_when_charged = AsyncMock(return_value=False)
        ent = MagicMock(); ent.config_entry_id = "entry1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
                patch.object(svc_mod, "BatteryWait", return_value=wait), \
                patch.object(svc_mod, "async_get_room_cleaning_backend",
                             return_value=backend or self._backend()):
            er_m.return_value.async_get.return_value = ent
            await getattr(svc_mod, handler)(call)
        return wait, entry, hass

    @pytest.mark.parametrize(("given", "taken"), [
        (50, 50), ("60", 60), ("auto", "auto"), ("AUTO", "auto"), (100, 100),
    ])
    def test_a_percentage_or_auto(self, given, taken):
        from custom_components.roomba_plus.services import _MIN_BATTERY

        assert _MIN_BATTERY(given) == taken

    @pytest.mark.parametrize("given", [0, 101, "half", ""])
    def test_anything_else_is_refused(self, given):
        import voluptuous as vol

        from custom_components.roomba_plus.services import _MIN_BATTERY

        with pytest.raises(vol.Invalid):
            _MIN_BATTERY(given)

    @pytest.mark.asyncio
    async def test_smart_start_hands_its_start_to_the_wait(self):
        wait, entry, _ = await self._run(
            "async_handle_smart_start", {"min_battery": 60, "max_wait": 120, "after_max_wait": "cancel"},
        )
        needed, max_wait, after, rooms, start = wait.async_start_when_charged.await_args.args
        assert (needed, max_wait, after, rooms) == (60, 120, "cancel", None)
        assert entry.runtime_data.battery_wait is wait
        entry.runtime_data.roomba.send_command.assert_not_awaited()
        await start()
        entry.runtime_data.roomba.send_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_without_min_battery_nothing_waits(self):
        wait, entry, _ = await self._run("async_handle_smart_start", {})
        wait.async_start_when_charged.assert_not_awaited()
        entry.runtime_data.roomba.send_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_auto_is_worked_out_for_the_rooms_as_the_robot_names_them(self):
        """`room 3` is the robot's Room 3, which used 37 %: 15 + 37 × 1.15
        is 57.55, so 58 %."""
        wait, _, hass = await self._run(
            "async_handle_smart_start", {"min_battery": "auto", "rooms": ["room 3"]},
            records=self._records(),
        )
        needed, _, _, rooms, start = wait.async_start_when_charged.await_args.args
        assert (needed, rooms) == (58, ["Room 3"])
        await start()
        assert hass.services.async_call.await_args.args[2]["room_name"] == ["room 3"]

    @pytest.mark.asyncio
    async def test_auto_reads_a_classic_room_by_the_accounts_name(self):
        """Missions record the account's name of a region; the room asked
        for by a name given in Roomba+ found another room's missions, or
        none (review, B2)."""
        from types import SimpleNamespace

        backend = self._backend()
        backend.available_rooms = AsyncMock(return_value={"Küche": "3", "Room 3": "3"})
        cloud = SimpleNamespace(
            region_names_by_type={"P1": {"rid": {"3": "Room 3"}}}, active_pmap_id="P1",
        )
        wait, _, _ = await self._run(
            "async_handle_smart_start", {"min_battery": "auto", "rooms": ["kuche"]},
            records=self._records(), backend=backend, cloud=cloud,
        )
        needed, _, _, rooms, _ = wait.async_start_when_charged.await_args.args
        assert (needed, rooms) == (58, ["Küche"])

    @pytest.mark.asyncio
    async def test_auto_reads_a_prime_room_by_its_region(self):
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        backend = MagicMock(spec=PrimeRoomCleaning)
        backend.available_rooms = AsyncMock(return_value={"Flur": "7"})
        backend.zones_by_name = AsyncMock(return_value={})
        backend.bare_map = None
        records = [record_of({
            "scope": "rooms", "requested_region_ids": ["7"], "duration_min": 30,
            "battery_used_pct": 20, "battery_recharged": False, "recharge_min": None,
            "skipped_rooms": [], "result": "completed",
        })]
        wait, _, _ = await self._run(
            "async_handle_smart_start", {"min_battery": "auto", "rooms": ["Flur"]},
            records=records, backend=backend,
        )
        # 15 + 20 × 1.15 = 38
        assert wait.async_start_when_charged.await_args.args[0] == 38

    @pytest.mark.asyncio
    async def test_clean_zone_waits_too(self):
        """Card I34: the card starts zones through clean_zone. A Classic
        zone's missions record it by the account's name."""
        from types import SimpleNamespace

        backend = self._backend()
        cloud = SimpleNamespace(
            region_names_by_type={"P1": {"zid": {"7": "Window"}}}, active_pmap_id="P1",
        )
        records = [record_of({
            "scope": "rooms", "zones": ["Window"], "duration_min": 20,
            "battery_used_pct": 37, "battery_recharged": False, "recharge_min": None,
            "skipped_rooms": [], "result": "completed",
        })]
        wait, _, _ = await self._run(
            "async_handle_clean_zone", {"zone_id": ["7"], "min_battery": "auto"},
            records=records, backend=backend, cloud=cloud,
        )
        needed, _, _, rooms, start = wait.async_start_when_charged.await_args.args
        assert (needed, rooms) == (58, ["7"])
        backend.clean_rooms.assert_not_awaited()
        await start()
        assert backend.clean_rooms.await_args.args[0] == ["zid_7"]

    @pytest.mark.asyncio
    async def test_a_prime_zone_by_name_is_found_by_its_region(self):
        """Prime zones by name: shown by the name asked for, found in the
        records by their id (review of I34, C3)."""
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        backend = MagicMock(spec=PrimeRoomCleaning)
        backend.clean_rooms = AsyncMock()
        records = [record_of({
            "scope": "rooms", "requested_region_ids": ["7"], "duration_min": 20,
            "battery_used_pct": 20, "battery_recharged": False, "recharge_min": None,
            "skipped_rooms": [], "result": "completed",
        })]

        def _names(entry):
            entry.runtime_data.prime_room_names = {"7": "Window"}

        wait, _, _ = await self._run(
            "async_handle_clean_zone", {"zone_name": ["Window"], "min_battery": "auto"},
            records=records, backend=backend, prime=True, setup=_names,
        )
        needed, _, _, rooms, _ = wait.async_start_when_charged.await_args.args
        # 15 + 20 × 1.15 = 38
        assert (needed, rooms) == (38, ["Window"])

    @pytest.mark.asyncio
    async def test_clean_zone_takes_the_snapshot_when_the_start_goes(self, monkeypatch):
        """A snapshot taken when a waiting start was asked would be hours
        old by the time it goes (review of I34, S1)."""
        from custom_components.roomba_plus import services as svc_mod

        snapshots: list[str] = []
        monkeypatch.setattr(svc_mod, "_mission_snapshot", lambda _e: snapshots.append("x") or "snap")
        watch = MagicMock()
        monkeypatch.setattr(svc_mod, "watch_for_swallowed_command", watch)
        wait, _, _ = await self._run(
            "async_handle_clean_zone", {"zone_id": ["7"], "min_battery": 50},
        )
        start = wait.async_start_when_charged.await_args.args[4]
        assert snapshots == []
        await start()
        assert snapshots == ["x"]
        assert watch.call_args.args[3] == "snap"

    @pytest.mark.asyncio
    async def test_clean_room_checks_its_suction_level_before_it_waits(self):
        """What the start would refuse hours later is refused now (review,
        S3): a Classic robot takes no suction level per run."""
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError) as err:
            await self._run(
                "async_handle_clean_room",
                {"room_name": ["Room 3"], "min_battery": 50, "suction_level": "deep"},
            )
        assert err.value.translation_key == "suction_level_prime_only"

    @pytest.mark.asyncio
    async def test_auto_without_missions_is_refused_at_once(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError) as err:
            await self._run(
                "async_handle_smart_start", {"min_battery": "auto", "rooms": ["Room 3"]},
            )
        assert err.value.translation_key == "min_battery_unknown"

    @pytest.mark.asyncio
    async def test_clean_room_checks_its_names_before_it_waits(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError) as err:
            await self._run(
                "async_handle_clean_room", {"room_name": ["Attic"], "min_battery": 50},
            )
        assert err.value.translation_key == "unknown_rooms"

    @pytest.mark.asyncio
    async def test_clean_room_hands_its_start_to_the_wait(self):
        backend = self._backend()
        wait, _, _ = await self._run(
            "async_handle_clean_room", {"room_name": ["Room 3"], "min_battery": "auto"},
            records=self._records(), backend=backend,
        )
        needed, _, _, rooms, start = wait.async_start_when_charged.await_args.args
        assert (needed, rooms) == (58, ["Room 3"])
        backend.clean_rooms.assert_not_awaited()
        await start()
        backend.clean_rooms.assert_awaited_once()


class TestCancelAWaitingStart:
    """Card I34: `cancel_waiting_start` drops a start waiting for the
    battery, else one the blocking sensors hold back."""

    async def _cancel(self, wait, blocking):
        from custom_components.roomba_plus import services as svc_mod

        entry = _make_config_entry(entry_id="entry1")
        entry.runtime_data.battery_wait = wait
        entry.runtime_data.blocking_manager = blocking
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = entry
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.test"]}
        ent = MagicMock(); ent.config_entry_id = "entry1"
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = ent
            await svc_mod.async_handle_cancel_waiting_start(call)

    @pytest.mark.asyncio
    async def test_the_battery_wait_first(self):
        wait = MagicMock(); wait.cancel_by_request.return_value = True
        blocking = MagicMock()
        await self._cancel(wait, blocking)
        wait.cancel_by_request.assert_called_once()
        blocking.cancel_by_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_then_the_blocking_sensors(self):
        wait = MagicMock(); wait.cancel_by_request.return_value = False
        blocking = MagicMock()
        await self._cancel(wait, blocking)
        blocking.cancel_by_request.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_robot_without_either_is_no_error(self):
        await self._cancel(None, None)

    @pytest.mark.asyncio
    async def test_an_unknown_entity_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import services as svc_mod

        call = MagicMock()
        call.hass = hass_mock()
        call.data = {"entity_id": ["vacuum.gone"]}
        with patch("custom_components.roomba_plus.services.er.async_get") as er_m:
            er_m.return_value.async_get.return_value = None
            with pytest.raises(ServiceValidationError) as err:
                await svc_mod.async_handle_cancel_waiting_start(call)
        assert err.value.translation_key == "entity_not_found"


class TestAZoneStartOfSeveralRobotsWaitsForEach:
    @pytest.mark.asyncio
    async def test_each_robot_starts_its_own_zones(self, monkeypatch):
        """clean_zone on two robots, both waiting: the first robot's start
        reached the second robot's backend, and the first never started
        (review of I34, B1)."""
        from custom_components.roomba_plus import services as svc_mod
        from custom_components.roomba_plus.models import ConnectionType

        monkeypatch.setattr(svc_mod, "watch_for_swallowed_command", MagicMock())
        entries, backends, waits = {}, {}, {}
        for name in ("a", "b"):
            entry = _make_config_entry(entry_id=f"entry_{name}")
            entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
            entry.runtime_data.battery_wait = None
            entry.runtime_data.cloud_coordinator = None
            entry.options = {}
            entries[f"entry_{name}"] = entry
            backend = MagicMock()
            backend.clean_rooms = AsyncMock()
            backends[f"entry_{name}"] = backend
            wait = MagicMock()
            wait.async_start_when_charged = AsyncMock(return_value=False)
            waits[f"entry_{name}"] = wait
        hass = hass_mock()
        hass.config_entries.async_get_entry.side_effect = lambda eid: entries[eid]
        call = MagicMock()
        call.hass = hass
        call.data = {"entity_id": ["vacuum.a", "vacuum.b"], "zone_id": ["7"], "min_battery": 50}

        def _reg(entity_id):
            return SimpleNamespace(config_entry_id=f"entry_{entity_id[-1]}")

        with patch("custom_components.roomba_plus.services.er.async_get") as er_m, \
                patch.object(svc_mod, "BatteryWait", side_effect=lambda _h, e: waits[e.entry_id]), \
                patch.object(svc_mod, "async_get_room_cleaning_backend",
                             side_effect=lambda e, _h=None: backends[e.entry_id]):
            er_m.return_value.async_get.side_effect = _reg
            await svc_mod.async_handle_clean_zone(call)

        start_a = waits["entry_a"].async_start_when_charged.await_args.args[4]
        await start_a()
        backends["entry_a"].clean_rooms.assert_awaited_once()
        backends["entry_b"].clean_rooms.assert_not_awaited()


class TestNoNamedRoomsSaysWhatToCheck:
    """#294: users see strings.json's text, which still told them to start
    a room clean in the app and name the rooms in the options -- the
    instruction the code's own text had dropped after @utkjmitch, whose
    rooms were named and only unreadable."""

    @pytest.mark.asyncio
    async def test_the_robot_is_named_in_the_message(self):
        backend = MagicMock()
        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={})
        with pytest.raises(HAServiceValidationError) as raised:
            await svc._matched_rooms(backend, "vacuum.test", ["Kitchen"])
        assert raised.value.translation_key == "no_rooms_configured"
        assert raised.value.translation_placeholders == {"entity_id": "vacuum.test"}

    def test_every_language_points_to_the_app_and_diagnostics(self):
        root = Path(__file__).parent.parent / "custom_components" / "roomba_plus"
        files = [root / "strings.json", *sorted((root / "translations").glob("*.json"))]
        for path in files:
            text = json.loads(path.read_text(encoding="utf-8"))[
                "exceptions"]["no_rooms_configured"]["message"]
            assert "{entity_id}" in text, path.name
            assert "(1)" not in text, path.name
            assert "Roomba+" in text, path.name


class TestAZoneTakesNothingSetForARoom:
    """`clean_zone` by name on Classic: room 4's alias is the room's, so
    it names no zone 4 (@FJSoninC: a room and a zone can share a number)."""

    @staticmethod
    def _entry(**options):
        from types import SimpleNamespace

        coordinator = SimpleNamespace(
            data={}, regions=[{"id": "4", "name": "Kuchnia"}], zones=[{"id": "4", "name": "Rug"}])
        return SimpleNamespace(
            runtime_data=SimpleNamespace(cloud_coordinator=coordinator), options=options)

    def test_the_zone_goes_by_its_own_name(self):
        from custom_components.roomba_plus.services import _classic_zone_ids

        assert _classic_zone_ids(self._entry(smart_zone_aliases={"4": "Küche"}), ["Rug"]) == ["4"]

    def test_the_room_s_alias_is_no_zone_name(self):
        from homeassistant.exceptions import ServiceValidationError
        from custom_components.roomba_plus.services import _classic_zone_ids

        with pytest.raises(ServiceValidationError):
            _classic_zone_ids(self._entry(smart_zone_aliases={"4": "Küche"}), ["Küche"])


@pytest.mark.parametrize(("on_map", "names", "sent"), [
    # Both floors have a zone "Rug": the one on the robot's floor.
    ("M2", ["Rug"], ["M2/zid_101"]),
    ("M1", ["Rug"], ["M1/zid_100"]),
    # The other floor's by its name, and one no map is known for.
    ("M1", ["Mat"], ["M2/zid_100"]),
    ("M1", ["Sofa"], ["M1/zid_102"]),
    # The robot says nothing, one zone's map is unknown: left to clean_rooms.
    (None, ["Mat", "Sofa"], ["zid_100", "zid_102"]),
])
async def test_a_zone_is_sent_with_its_map(on_map, names, sent):
    """#321: zone 100 is another zone on the other floor."""
    from custom_components.roomba_plus.models import ConnectionType, RoombaData
    from custom_components.roomba_plus.services import async_handle_clean_zone

    data = RoombaData(blid="0123456789ABCDEF", connection_type=ConnectionType.CLOUD_ONLY)
    data.last_known_map_id = on_map
    data.prime_room_names_by_map = {"M1": {"100": "Rug"}, "M2": {"100": "Mat", "101": "Rug"}}
    data.prime_room_names = {"100": "Rug", "101": "Rug", "102": "Sofa"}
    entry = entry_mock(options={"discovered_zone_ids": ["100", "101", "102"]})
    entry.runtime_data = data
    hass = hass_mock()
    hass.config_entries.async_get_entry.return_value = entry
    backend = MagicMock(clean_rooms=AsyncMock())
    call = MagicMock(hass=hass, data={"entity_id": ["vacuum.x"], "zone_name": names})
    with patch(
        "custom_components.roomba_plus.services.async_get_room_cleaning_backend",
        return_value=backend,
    ), patch("custom_components.roomba_plus.services.er.async_get"):
        await async_handle_clean_zone(call)
    assert backend.clean_rooms.await_args.args[0] == sent


class TestRetryOnTheMissionsMap:
    """4.9.1 (I39): a "Bath" left out upstairs was cleaned downstairs."""

    @staticmethod
    def _classic():
        from custom_components.roomba_plus.models import RoombaData

        data = RoombaData(blid="0123456789ABCDEF")
        data.cloud_coordinator = MagicMock(active_pmap_id="DOWN", region_names_by_type={
            "DOWN": {"rid": {"1": "Bath"}, "zid": {}},
            "UP": {"rid": {"4": "Bath", "5": "Office"}, "zid": {"4": "Litter"}},
        })
        return data

    @staticmethod
    async def _asked(data, **record):
        record = record_of({"id": "m", "result": "completed", "scope": "rooms", **record})
        call, reg_entry = TestRetryMissedRooms._call([record], {"entity_id": "vacuum.robo"})
        data.mission_store = MagicMock(latest=MagicMock(return_value=record))
        call.hass.config_entries.async_get_entry.return_value.runtime_data = data
        await TestRetryMissedRooms()._run(call, reg_entry)
        return call.hass.services.async_call.await_args.args[2]["room_name"]

    @pytest.mark.parametrize(("where", "asked"), [
        ({"requested_map_id": "UP"}, ["UP/4", "UP/zid_4"]),
        # A record from before 4.9.1, with the map the cloud gave it.
        ({"pmaps_info": [{"pmap_id": "UP"}]}, ["UP/4", "UP/zid_4"]),
        # No map in the record: only one has all the mission's rooms (4.9.2).
        ({}, ["UP/4", "UP/zid_4"]),
        ({"requested_map_id": "DOWN"}, ["Bath", "Litter"]),
    ])
    async def test_classic(self, where, asked):
        assert await self._asked(
            self._classic(), zones=["Office", "Bath", "Litter"],
            last_cleaned_rooms=["Office"], **where) == asked

    @pytest.mark.parametrize(("rooms", "asked"), [
        (["Hall", "Bath"], None),          # on both maps: which was it?
        (["Hall", "Attic"], None),         # on neither
        (["Hall", "Kitchen", "Bath"], ["Kitchen", "Bath"]),   # only on the active one
    ])
    async def test_classic_without_a_map_is_asked_not_guessed(self, rooms, asked):
        """4.9.2: a "Bath" left out upstairs was cleaned downstairs when
        the record did not say where the mission ran."""
        data = self._classic()
        maps = data.cloud_coordinator.region_names_by_type
        maps["DOWN"]["rid"] |= {"2": "Kitchen", "3": "Hall"}
        maps["UP"]["rid"]["6"] = "Hall"
        cleaned = ["Hall"]
        if asked:
            assert await self._asked(data, zones=rooms, last_cleaned_rooms=cleaned) == asked
            return
        with pytest.raises(HAServiceValidationError) as err:
            await self._asked(data, zones=rooms, last_cleaned_rooms=cleaned)
        assert err.value.translation_key == "retry_other_map"

    async def test_a_room_its_map_no_longer_has_is_refused(self):
        with pytest.raises(HAServiceValidationError) as err:
            await self._asked(
                self._classic(), zones=["Office", "Den"],
                last_cleaned_rooms=["Office"], requested_map_id="UP")
        assert err.value.translation_key == "unknown_rooms"
        assert err.value.translation_placeholders["rooms"] == "Den"

    @pytest.mark.parametrize(("by_map", "asked"), [
        ({"M1": {"10": "Kitchen"}, "M2": {"10": "Bath", "3": "Rug"}}, ["M2/10", "M2/zid_3"]),
        ({"M2": {"10": "Bath", "3": "Rug"}}, ["Bath", "Rug"]),
        # Two rooms of one name: the name says only the first.
        ({"M2": {"9": "Bath", "10": "Bath", "3": "Rug"}}, ["M2/10", "M2/zid_3"]),
    ])
    async def test_prime(self, by_map, asked):
        from custom_components.roomba_plus.models import ConnectionType, RoombaData

        data = RoombaData(blid="0123456789ABCDEF", connection_type=ConnectionType.CLOUD_ONLY)
        data.prime_room_names_by_map = by_map
        assert await self._asked(
            data, requested_region_ids=["10", "3"], requested_zone_ids=["3"],
            requested_map_id="M2", rooms_cleaned=[]) == asked

    @staticmethod
    def _prime(by_map):
        from custom_components.roomba_plus.models import ConnectionType, RoombaData

        data = RoombaData(blid="0123456789ABCDEF", connection_type=ConnectionType.CLOUD_ONLY)
        data.prime_room_names_by_map = by_map
        return data

    WHOLE_HOME = {
        "scope": "whole_home",
        "rooms_cleaned": ["11"],
        "skipped_rooms": ["10"],
    }

    @pytest.mark.parametrize(("by_map", "asked"), [
        # Only one of the maps has the room.
        ({"M1": {"11": "Hall"}, "M2": {"10": "Bath", "11": "Hall"}}, ["M2/10"]),
        ({"M1": {"10": "Den"}, "M2": {"10": "Bath", "11": "Hall"}}, ["M2/10"]),
        # The mission's floor does not name the room it skipped.
        ({"M1": {"10": "Den"}, "M2": {"11": "Hall"}}, None),
        ({"M2": {"10": "Bath", "11": "Hall"}}, ["Bath"]),
        ({}, ["10"]),
        ({"M1": {"10": "Kitchen", "11": "Den"}, "M2": {"10": "Bath", "11": "Hall"}}, None),
    ])
    async def test_a_prime_whole_home_mission_names_no_map(self, by_map, asked):
        """Review of 4.9.1b8: the room of that number on either floor."""
        if asked:
            data = self._prime(by_map)
            data.prime_room_names = by_map.get("M2", {})
            assert await self._asked(data, **self.WHOLE_HOME) == asked
            return
        with pytest.raises(HAServiceValidationError) as err:
            await self._asked(self._prime(by_map), **self.WHOLE_HOME)
        assert err.value.translation_key == "retry_other_map"

    async def test_a_twin_before_its_map_was_read_goes_by_its_id(self):
        """Names kept from before 4.9.1b7, per number only."""
        data = self._prime({})
        data.prime_room_names = {"10": "Bath", "13": "Bath"}
        data.prime_room_map_ids = {"10": "M", "13": "M"}
        assert await self._asked(
            data, requested_region_ids=["13"], requested_map_id="M", rooms_cleaned=[],
        ) == ["M/13"]

    @pytest.mark.parametrize(("key", "told"), [
        ("unknown_rooms", "retry_other_map"), ("rooms_different_floors", "rooms_different_floors"),
    ])
    async def test_a_room_of_a_map_not_offered_is_told_by_name(self, key, told):
        """The error said "M2/10"."""
        record = record_of({"id": "m", "result": "completed", "scope": "rooms", "rooms_cleaned": [],
                  "requested_region_ids": ["10"], "requested_map_id": "M2"})
        call, reg_entry = TestRetryMissedRooms._call([record], {"entity_id": "vacuum.robo"})
        data = self._prime({"M1": {"10": "Kitchen"}, "M2": {"10": "Bath"}})
        data.mission_store = MagicMock(latest=MagicMock(return_value=record))
        call.hass.config_entries.async_get_entry.return_value.runtime_data = data
        call.hass.services.async_call.side_effect = HAServiceValidationError(
            translation_domain="roomba_plus", translation_key=key)
        with pytest.raises(HAServiceValidationError) as err:
            await TestRetryMissedRooms()._run(call, reg_entry)
        assert err.value.translation_key == told
        if told == "retry_other_map":
            assert err.value.translation_placeholders == {"rooms": "Bath"}

    async def test_the_robot_is_sent_to_the_mission_map(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """Through the real room list and roombapy: downstairs is the
        active map, the mission was upstairs."""
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.replay import Replay, smart_map

        robot = FakeClassicRobot("0123456789ABCDEF")
        replay = Replay(hass, monkeypatch, blid="0123456789ABCDEF")
        maps = [
            *smart_map("DOWN", [("1", "Bath", 300), ("2", "Kitchen", 300)]),
            *smart_map("UP", [("4", "Bath", 300), ("5", "Office", 300)]),
        ]
        entry = await replay.setup({
            "cap": {"pmaps": 5}, "pmaps": [{"DOWN": "260918T160000"}, {"UP": "260918T160000"}],
            "batPct": 100,
            "cleanMissionStatus": {"cycle": "none", "phase": "charge", "nMssn": 4, "error": 0,
                                   "notReady": 0, "mssnStrtTm": 0, "initiator": "none"},
            "lastCommand": {"command": "start", "pmap_id": "UP", "time": 1},
        }, cloud_pmaps=maps, robot=robot)
        try:
            data = entry.runtime_data
            assert data.cloud_coordinator.active_pmap_id == "DOWN"
            data.mission_store._records.append(record_of({
                "id": "m", "result": "completed", "scope": "rooms", "zones": ["Office", "Bath"],
                "last_cleaned_rooms": ["Office"], "requested_map_id": "UP"}))
            await hass.services.async_call(
                "roomba_plus", "retry_missed_rooms",
                {"entity_id": replay.vacuum_entity_id}, blocking=True)
            await hass.async_block_till_done()
            sent = replay.client.master_state["state"]["reported"]["lastCommand"]
            assert sent["pmap_id"] == "UP"
            assert [r["region_id"] for r in sent["regions"]] == ["4"]
        finally:
            await replay.unload()


@pytest.mark.usefixtures("enable_custom_integrations")
class TestStartsReachTheRightRobotAtTheRightTime:
    """The robots answer through roombapy; a deaf one takes a start and does nothing."""

    IDLE = {
        "name": "R", "sku": "i755840", "batPct": 100, "cap": {"pose": 1, "pmaps": 4, "maps": 3},
        "pmaps": [{"map-1": "260918T160000"}],
        "cleanMissionStatus": {
            "cycle": "none", "phase": "charge", "error": 0, "notReady": 0, "nMssn": 5},
    }
    ROOMS = [("1", "Kitchen", 300), ("2", "Hall", 300)]

    @staticmethod
    async def _drain(rounds=300):
        import asyncio

        for _ in range(rounds):
            await asyncio.sleep(0)

    async def _two(self, hass, monkeypatch, robot_class, **setup):
        from tests.replay import Replay, smart_map

        found = []
        for title, kwargs in (("A", {}), ("B", {"blid": "FEDCBA9876543210", "host": "192.0.2.11"})):
            replay = Replay(hass, monkeypatch, **kwargs)
            robot = robot_class(replay.blid)
            await replay.setup(
                self.IDLE, robot=robot, cloud_pmaps=smart_map("map-1", self.ROOMS),
                title=title, **setup)
            robot.commands.clear()
            found += [replay, robot]
        return found

    @staticmethod
    def _deaf():
        from tests.fake_classic_robot import FakeClassicRobot

        class _Deaf(FakeClassicRobot):
            def _docked(self):
                return False

        return _Deaf

    @pytest.mark.parametrize("halt", ["stop", "return_to_base"])
    async def test_a_halt_ends_the_wait_for_a_start(self, hass, monkeypatch, halt):
        import asyncio

        from custom_components.roomba_plus import command_watch
        from tests.replay import Replay

        waiting = asyncio.Event()
        rounds = []

        async def _sleep(_seconds):
            rounds.append(1)
            if len(rounds) == 3:
                await waiting.wait()
            await asyncio.sleep(0)

        monkeypatch.setattr(command_watch, "sleep", _sleep)
        replay = Replay(hass, monkeypatch)
        robot = self._deaf()(replay.blid)
        await replay.setup(self.IDLE, robot=robot, platforms=("vacuum",))
        target = {"entity_id": hass.states.async_entity_ids("vacuum")[0]}
        await hass.services.async_call("vacuum", "start", target, blocking=True)
        await self._drain()
        await hass.services.async_call("vacuum", halt, target, blocking=True)
        sent = [c["command"] for c in robot.commands]
        waiting.set()
        await self._drain()
        assert sent[0] == "start" and [c["command"] for c in robot.commands] == sent
        assert replay.entry.runtime_data.command_watches[-1]["outcome"] == "halted"

    async def test_each_robot_gets_its_own_start_again(self, hass, monkeypatch):
        import asyncio

        from custom_components.roomba_plus import command_watch

        real_sleep = asyncio.sleep
        monkeypatch.setattr(command_watch, "sleep", lambda _seconds: real_sleep(0))
        a, robot_a, b, robot_b = await self._two(hass, monkeypatch, self._deaf())
        await hass.services.async_call(
            "roomba_plus", "auto_clean_dirty_rooms",
            {"entity_id": [a.vacuum_entity_id, b.vacuum_entity_id]}, blocking=True)
        await self._drain()
        assert (len(robot_a.commands), len(robot_b.commands)) == (2, 2)

    async def test_the_second_waits_until_the_first_has_been_out(self, hass, monkeypatch):
        from homeassistant.helpers import entity_registry as er

        from tests.fake_classic_robot import FakeClassicRobot

        a, _robot_a, b, robot_b = await self._two(
            hass, monkeypatch, FakeClassicRobot, platforms=("vacuum",),
            options={"resend_swallowed_command": False})
        ids = [er.async_get(hass).async_get_entity_id("vacuum", "roomba_plus", f"roomba_plus_{r.blid}")
               for r in (a, b)]
        await hass.services.async_call(
            "roomba_plus", "clean_sequence",
            {"entity_id": ids[0], "target_entity_id": ids[1]}, blocking=True)

        async def _reports(**status):
            a.send({"batPct": 98, "cleanMissionStatus": {**self.IDLE["cleanMissionStatus"], **status}})
            await hass.async_block_till_done()
            await self._drain()
            return [c["command"] for c in robot_b.commands]

        assert await _reports(mssnM=3) == []            # still on the dock, only an attribute moved
        assert await _reports(cycle="clean", phase="run") == []
        assert await _reports() == ["start"]
