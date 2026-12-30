"""v2.9.0 TRIGGER+ — device_trigger.py tests.

No tests existed for this file before TRIGGER+ (verified: zero references
to device_trigger anywhere in tests/ prior to this file). Coverage here
focuses on the 6 new v2.9.0 trigger types; the pre-existing ones
(cleaning_started, stuck, etc.) are exercised only via async_get_triggers()
smoke coverage, since reproducing their full state_trigger integration
behaviour would require the real-hass machinery this test suite
deliberately avoids (see conftest.py / mission_timer_store test comments
on async_test_home_assistant() event-loop corruption).
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from custom_components.roomba_plus.const import DOMAIN
from custom_components.roomba_plus.device_trigger import (
    TRIGGER_FIRMWARE_UPDATED,
    TRIGGER_HEALTH_SCORE_DROP,
    TRIGGER_MAINTENANCE_DUE,
    TRIGGER_MAP_RETRAIN_COMPLETED,
    TRIGGER_MAP_RETRAIN_STARTED,
    TRIGGER_ROOM_COMPLETED,
    TRIGGER_TYPES,
    _entry_id_for_device,
    async_attach_trigger,
    async_get_triggers,
)
from tests.replay import PrimeReplay
from types import SimpleNamespace


def _make_device(identifiers=None, primary_config_entry="entry_abc", config_entries=None):
    device = MagicMock()
    device.identifiers = identifiers or {(DOMAIN, "blid123")}
    device.primary_config_entry = primary_config_entry
    device.config_entries = config_entries or {primary_config_entry}
    return device


def _make_hass_with_device(device):
    hass = MagicMock()
    dev_reg = MagicMock()
    dev_reg.async_get.return_value = device
    with patch(
        "custom_components.roomba_plus.device_trigger.dr.async_get",
        return_value=dev_reg,
    ):
        yield hass


def _trigger_info(trigger_id: str = "trig1") -> dict:
    return {
        "trigger_data": {"id": trigger_id, "idx": "0", "alias": None},
        "variables": {},
    }


class TestEntryIdForDevice:
    async def test_a_real_device_names_its_entry_without_a_warning(self, hass, caplog):
        """Home Assistant 2026.10 wrote "is deprecated ... will stop
        working in Home Assistant 2027.10.0" for every trigger."""
        from homeassistant.helpers import device_registry as dr
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        entry = MockConfigEntry(domain=DOMAIN)
        entry.add_to_hass(hass)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, "blid1")})
        assert _entry_id_for_device(hass, device.id) == entry.entry_id
        assert "deprecated" not in caplog.text

    @pytest.mark.parametrize(("attributes", "expected"), [
        ({"primary_config_entry": "entry_abc", "config_entries": {"entry_abc"}}, "entry_abc"),
        ({"primary_config_entry": None, "config_entries": {"entry_xyz"}}, "entry_xyz"),
        ({"primary_config_entry": None, "config_entries": set()}, None),
        # From 2027.10 on.
        ({"config_entry_id": "entry_new"}, "entry_new"),
    ])
    def test_on_every_home_assistant(self, attributes, expected):
        device = SimpleNamespace(**attributes)
        with patch(
            "custom_components.roomba_plus.device_trigger.dr.async_get",
            return_value=MagicMock(async_get=lambda _id: device),
        ):
            assert _entry_id_for_device(MagicMock(), "dev1") == expected

    def test_returns_none_when_device_missing(self):
        dev_reg = MagicMock()
        dev_reg.async_get.return_value = None
        with patch(
            "custom_components.roomba_plus.device_trigger.dr.async_get",
            return_value=dev_reg,
        ):
            assert _entry_id_for_device(MagicMock(), "dev1") is None


class TestAsyncGetTriggers:
    @pytest.mark.asyncio
    async def test_v290_triggers_included(self):
        device = _make_device()
        dev_reg = MagicMock()
        dev_reg.async_get.return_value = device
        with patch(
            "custom_components.roomba_plus.device_trigger.dr.async_get",
            return_value=dev_reg,
        ), patch(
            "custom_components.roomba_plus.device_trigger._trigger_can_fire",
            return_value=True,
        ):
            triggers = await async_get_triggers(MagicMock(), "dev1")
        types = {t["type"] for t in triggers}
        assert {
            TRIGGER_ROOM_COMPLETED, TRIGGER_MAINTENANCE_DUE,
            TRIGGER_HEALTH_SCORE_DROP, TRIGGER_MAP_RETRAIN_STARTED,
            TRIGGER_MAP_RETRAIN_COMPLETED, TRIGGER_FIRMWARE_UPDATED,
        }.issubset(types)

    @pytest.mark.asyncio
    async def test_non_roomba_device_returns_empty(self):
        device = _make_device(identifiers={("other_domain", "x")})
        dev_reg = MagicMock()
        dev_reg.async_get.return_value = device
        with patch(
            "custom_components.roomba_plus.device_trigger.dr.async_get",
            return_value=dev_reg,
        ):
            triggers = await async_get_triggers(MagicMock(), "dev1")
        assert triggers == []

    def test_all_v290_types_are_registered(self):
        assert TRIGGER_ROOM_COMPLETED in TRIGGER_TYPES
        assert TRIGGER_MAINTENANCE_DUE in TRIGGER_TYPES
        assert TRIGGER_HEALTH_SCORE_DROP in TRIGGER_TYPES
        assert TRIGGER_MAP_RETRAIN_STARTED in TRIGGER_TYPES
        assert TRIGGER_MAP_RETRAIN_COMPLETED in TRIGGER_TYPES
        assert TRIGGER_FIRMWARE_UPDATED in TRIGGER_TYPES


class TestStateBasedV290Triggers:
    """maintenance_due / firmware_updated delegate to state_trigger, same
    shape as the pre-existing bin_full trigger."""

    @pytest.mark.asyncio
    async def test_maintenance_due_uses_correct_entity_and_state(self):
        from custom_components.roomba_plus import device_trigger as dt_mod

        with patch.object(dt_mod, "_find_entity", return_value="binary_sensor.x_maintenance_due"), \
             patch.object(dt_mod.state_trigger, "async_attach_trigger") as mock_attach:
            mock_attach.return_value = lambda: None
            await async_attach_trigger(
                MagicMock(),
                {"device_id": "dev1", "type": TRIGGER_MAINTENANCE_DUE},
                MagicMock(),
                _trigger_info(),
            )

        called_config = mock_attach.call_args[0][1]
        assert called_config["entity_id"] == ["binary_sensor.x_maintenance_due"]
        assert called_config["to"] == "on"

    @pytest.mark.asyncio
    async def test_firmware_updated_uses_correct_entity_and_state(self):
        from custom_components.roomba_plus import device_trigger as dt_mod

        with patch.object(dt_mod, "_find_entity", return_value="binary_sensor.x_firmware_updated"), \
             patch.object(dt_mod.state_trigger, "async_attach_trigger") as mock_attach:
            mock_attach.return_value = lambda: None
            await async_attach_trigger(
                MagicMock(),
                {"device_id": "dev1", "type": TRIGGER_FIRMWARE_UPDATED},
                MagicMock(),
                _trigger_info(),
            )

        called_config = mock_attach.call_args[0][1]
        assert called_config["entity_id"] == ["binary_sensor.x_firmware_updated"]
        assert called_config["to"] == "on"

    @pytest.mark.asyncio
    async def test_maintenance_due_no_entity_returns_noop(self):
        from custom_components.roomba_plus import device_trigger as dt_mod

        with patch.object(dt_mod, "_find_entity", return_value=None):
            detach = await async_attach_trigger(
                MagicMock(),
                {"device_id": "dev1", "type": TRIGGER_MAINTENANCE_DUE},
                MagicMock(),
                _trigger_info(),
            )
        assert detach() is None  # no-op detach callable, doesn't raise


class TestEventBasedV290Triggers:
    """room_completed / map_retrain_started / map_retrain_completed
    delegate to HA's built-in event trigger platform with an
    event_data={"entry_id": ...} exact-match filter."""

    @pytest.mark.asyncio
    async def test_room_completed_filters_by_entry_id(self, hass):
        from custom_components.roomba_plus import device_trigger as dt_mod
        from custom_components.roomba_plus.const import EVENT_ROOM_COMPLETED

        # HA 2026.x refuses to validate an event-trigger schema without a
        # hass registered in the current context -- `async_attach_trigger`
        # builds one through `TRIGGER_SCHEMA`. `async_set_hass` is what a
        # running instance does at startup.
        from homeassistant.helpers import config_validation as cv

        cv._hass.hass = hass
        with patch.object(dt_mod, "_entry_id_for_device", return_value="entry_abc"), \
             patch.object(dt_mod.event_trigger, "async_attach_trigger") as mock_attach:
            mock_attach.return_value = lambda: None
            await async_attach_trigger(
                hass,  # HA 2026.x validates trigger schemas against a
                # registered hass; a MagicMock is not one.
                {"device_id": "dev1", "type": TRIGGER_ROOM_COMPLETED},
                MagicMock(),
                _trigger_info(),
            )

        called_config = mock_attach.call_args[0][1]
        assert [t.template for t in called_config["event_type"]] == [EVENT_ROOM_COMPLETED]
        assert called_config["event_data"] == {"entry_id": "entry_abc"}

    @pytest.mark.asyncio
    async def test_map_retrain_started_filters_by_entry_id(self, hass):
        from custom_components.roomba_plus import device_trigger as dt_mod
        from custom_components.roomba_plus.const import EVENT_MAP_RETRAIN_STARTED

        # HA 2026.x refuses to validate an event-trigger schema without a
        # hass registered in the current context -- `async_attach_trigger`
        # builds one through `TRIGGER_SCHEMA`. `async_set_hass` is what a
        # running instance does at startup.
        from homeassistant.helpers import config_validation as cv

        cv._hass.hass = hass
        with patch.object(dt_mod, "_entry_id_for_device", return_value="entry_abc"), \
             patch.object(dt_mod.event_trigger, "async_attach_trigger") as mock_attach:
            mock_attach.return_value = lambda: None
            await async_attach_trigger(
                hass,  # HA 2026.x validates trigger schemas against a
                # registered hass; a MagicMock is not one.
                {"device_id": "dev1", "type": TRIGGER_MAP_RETRAIN_STARTED},
                MagicMock(),
                _trigger_info(),
            )

        called_config = mock_attach.call_args[0][1]
        assert [t.template for t in called_config["event_type"]] == [EVENT_MAP_RETRAIN_STARTED]

    @pytest.mark.asyncio
    async def test_no_entry_id_returns_noop(self):
        from custom_components.roomba_plus import device_trigger as dt_mod

        with patch.object(dt_mod, "_entry_id_for_device", return_value=None):
            detach = await async_attach_trigger(
                MagicMock(),
                {"device_id": "dev1", "type": TRIGGER_ROOM_COMPLETED},
                MagicMock(),
                _trigger_info(),
            )
        assert detach() is None


class TestHealthScoreDropTrigger:
    """v2.9.0 — custom listener (not the event trigger platform) since it
    needs the ordinal "did it get worse" check exact-match can't express.
    """

    async def _attach(self, hass, entry_id="entry_abc"):
        from custom_components.roomba_plus import device_trigger as dt_mod

        action = MagicMock()
        with patch.object(dt_mod, "_entry_id_for_device", return_value=entry_id):
            await async_attach_trigger(
                hass,
                {"device_id": "dev1", "type": TRIGGER_HEALTH_SCORE_DROP},
                action,
                _trigger_info(),
            )
        # Capture the listener registered on hass.bus.async_listen
        assert hass.bus.async_listen.call_count == 1
        registered_event_type, listener = hass.bus.async_listen.call_args[0][:2]
        return action, registered_event_type, listener

    @pytest.mark.asyncio
    async def test_fires_action_on_genuine_drop(self):
        from custom_components.roomba_plus.const import EVENT_HEALTH_CHANGE

        hass = MagicMock()
        action, event_type, listener = await self._attach(hass)
        assert event_type == EVENT_HEALTH_CHANGE

        event = MagicMock()
        event.data = {
            "entry_id": "entry_abc", "band": "critical",
            "previous_band": "healthy", "score": 30, "previous_score": 90,
        }
        listener(event)

        assert hass.async_run_hass_job.call_count == 1

    @pytest.mark.asyncio
    async def test_no_action_when_band_improves(self):
        hass = MagicMock()
        _, _, listener = await self._attach(hass)

        event = MagicMock()
        event.data = {
            "entry_id": "entry_abc", "band": "healthy",
            "previous_band": "critical", "score": 90, "previous_score": 30,
        }
        listener(event)

        hass.async_run_hass_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_action_when_band_unchanged(self):
        hass = MagicMock()
        _, _, listener = await self._attach(hass)

        event = MagicMock()
        event.data = {
            "entry_id": "entry_abc", "band": "healthy",
            "previous_band": "healthy", "score": 95, "previous_score": 90,
        }
        listener(event)

        hass.async_run_hass_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_ignores_events_for_other_robots(self):
        """Multi-robot install — a health_change event for a DIFFERENT
        entry_id must not fire this device's trigger."""
        hass = MagicMock()
        _, _, listener = await self._attach(hass, entry_id="entry_abc")

        event = MagicMock()
        event.data = {
            "entry_id": "some_other_robot", "band": "critical",
            "previous_band": "healthy", "score": 10, "previous_score": 90,
        }
        listener(event)

        hass.async_run_hass_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_entry_id_returns_noop(self):
        from custom_components.roomba_plus import device_trigger as dt_mod

        hass = MagicMock()
        with patch.object(dt_mod, "_entry_id_for_device", return_value=None):
            detach = await async_attach_trigger(
                hass,
                {"device_id": "dev1", "type": TRIGGER_HEALTH_SCORE_DROP},
                MagicMock(),
                _trigger_info(),
            )
        assert detach() is None
        hass.bus.async_listen.assert_not_called()


class TestAnEntityThatIsOff:

    @pytest.mark.parametrize("trigger_type", sorted(TRIGGER_TYPES))
    async def test_the_automation_loads_anyway(self, hass, trigger_type):
        """The entity may be disabled, the device gone."""
        detach = await async_attach_trigger(
            hass, {"type": trigger_type, "device_id": "d1"}, MagicMock(), _trigger_info())
        assert detach() is None


class TestDeviceTriggerLookups:

    def test_the_entity_is_found_by_its_translation_key(self, monkeypatch):
        from custom_components.roomba_plus import device_trigger as dt

        entries = [SimpleNamespace(domain="light", platform="hue", translation_key="phase", entity_id="light.x"),
                   SimpleNamespace(domain="sensor", platform="roomba_plus", translation_key="error", entity_id="sensor.e"),
                   SimpleNamespace(domain="sensor", platform="roomba_plus", translation_key="phase", entity_id="sensor.p")]
        monkeypatch.setattr(dt.er, "async_get", lambda _h: MagicMock())
        monkeypatch.setattr(dt.er, "async_entries_for_device", lambda _r, _d: entries)
        assert dt._find_entity(MagicMock(), "d1", "phase") == "sensor.p"
        assert dt._find_entity(MagicMock(), "d1", "bin_full") is None

    def test_an_unknown_device_has_no_entry_and_no_triggers(self, monkeypatch):
        import asyncio

        from custom_components.roomba_plus import device_trigger as dt

        monkeypatch.setattr(dt.dr, "async_get", lambda _h: MagicMock(async_get=lambda _d: None))
        assert dt._entry_id_for_device(MagicMock(), "gone") is None
        assert asyncio.run(dt.async_get_triggers(MagicMock(), "gone")) == []

    @pytest.mark.asyncio
    async def test_an_unknown_trigger_type_warns_and_never_fires(self, monkeypatch, caplog):
        from custom_components.roomba_plus import device_trigger as dt

        monkeypatch.setattr(dt, "_entry_id_for_device", lambda *_a: "e1")
        detach = await dt.async_attach_trigger(
            MagicMock(), {"type": "no_such_trigger", "device_id": "d1"}, MagicMock(), {})
        assert detach() is None
        (said,) = [r for r in caplog.records if "unknown trigger type" in r.message]
        assert said.levelname == "WARNING"


class TestTheStateTriggersFireOnTheSensorsValues:
    """4.5.0. The phase and error triggers compared with display words --
    "Running", "Charging", "Stuck", "None" -- while the sensors report
    `running`, `charging`, `stuck` and no value at all. None of them ever
    fired. Here in Home Assistant itself: a device automation, a state
    change of the sensor, and whether the action ran. The phase values are
    the ones both generations report (PHASE_LABELS)."""

    async def _automation(self, hass, trigger_type, key):
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from homeassistant.setup import async_setup_component
        from pytest_homeassistant_custom_component.common import (
            MockConfigEntry,
            async_mock_service,
        )

        entry = MockConfigEntry(domain=DOMAIN, title="Robo")
        entry.add_to_hass(hass)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, "blid1")},
        )
        sensor = er.async_get(hass).async_get_or_create(
            "sensor", DOMAIN, f"blid1_{key}", config_entry=entry, device_id=device.id,
            translation_key=key, suggested_object_id=f"robo_{key}",
        )
        hass.states.async_set(sensor.entity_id, "unavailable")
        calls = async_mock_service(hass, "test", "fired")
        assert await async_setup_component(hass, "automation", {"automation": {
            "trigger": {"platform": "device", "domain": DOMAIN,
                        "device_id": device.id, "type": trigger_type},
            "action": {"service": "test.fired"},
        }})
        await hass.async_block_till_done()
        return sensor.entity_id, calls

    async def _walk(self, hass, entity_id, states):
        for state in states:
            hass.states.async_set(entity_id, state)
            await hass.async_block_till_done()

    @pytest.mark.parametrize(("trigger_type", "key", "states", "fires"), [
        # Start of a mission; not the return from a mid-mission recharge.
        ("cleaning_started", "phase", ["charging", "running"], 1),
        ("cleaning_started", "phase", ["running", "charging_mid_mission", "running"], 0),
        ("cleaning_started", "phase", ["running"], 0),  # restart while cleaning
        # Back on the dock after the mission, or sent home.
        ("cleaning_finished", "phase", ["running", "returning_after_mission", "charging"], 1),
        ("cleaning_finished", "phase", ["running", "sent_home", "charging"], 1),
        ("cleaning_finished", "phase", ["running", "charging_mid_mission"], 0),
        ("stuck", "phase", ["running", "stuck"], 1),
        ("stuck", "phase", ["stuck"], 0),  # restart while stuck
        ("docked", "phase", ["returning_after_mission", "charging"], 1),
        ("docked", "phase", ["charging"], 0),  # restart on the dock
        # Review, 4.5.0: a docked robot reads idle at 100 % and charging at
        # 99 %; that is no docking. A Clean Base empties after docking.
        ("docked", "phase", ["returning_after_mission", "charging", "idle", "charging"], 1),
        ("cleaning_finished", "phase",
         ["running", "returning_after_mission", "emptying_bin", "charging"], 1),
        ("cleaning_started", "phase", ["charging", "emptying_bin", "charging"], 0),
        ("error", "error", ["unknown", "Error 48", "unknown", "Debris extractors stuck"], 2),
        ("error", "error", ["Error 48"], 0),  # restart with an error showing
    ])
    async def test_a_change_of_the_sensor_fires_the_trigger(
        self, hass, enable_custom_integrations, trigger_type, key, states, fires,
    ):
        entity_id, calls = await self._automation(hass, trigger_type, key)
        await self._walk(hass, entity_id, states)
        assert len(calls) == fires, (trigger_type, states)

    def test_the_phase_values_come_from_the_one_table(self):
        from custom_components.roomba_plus import device_trigger as dt
        from custom_components.roomba_plus.const import PHASE_LABELS

        labels = set(PHASE_LABELS.values())
        assert dt._CLEANING_PHASES | dt._ACTIVE_PHASES | {dt._DOCKED_PHASE, dt._STUCK_PHASE} <= labels


class TestOnlyTriggersThatCanFireAreOffered:
    """4.6.0, parity inventory. Every trigger was offered to every robot,
    and one whose entity the robot lacks attached to nothing: the
    automation saved and never fired. Five of thirteen on a Prime robot;
    `start_blocked` on every Classic robot, because it looked only for the
    Prime sensor. Here with Home Assistant's own registries and a real
    automation."""

    async def _device(self, hass, *, prime, keys):
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        entry = MockConfigEntry(
            domain=DOMAIN, title="Robo",
            data={"connection_type": "cloud_only" if prime else "local_push"},
        )
        entry.add_to_hass(hass)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, "blid1")},
        )
        ids = {}
        for platform, key in keys:
            ent = er.async_get(hass).async_get_or_create(
                platform, DOMAIN, f"blid1_{key}", config_entry=entry,
                device_id=device.id, translation_key=key,
                suggested_object_id=f"robo_{key}",
            )
            ids[key] = ent.entity_id
        return device, ids

    async def test_a_prime_robot_is_offered_only_live_triggers(self, hass):
        device, _ = await self._device(hass, prime=True, keys=[
            ("sensor", "phase"), ("sensor", "error"),
            ("binary_sensor", "prime_start_blocked"),
        ])
        types = {t["type"] for t in await async_get_triggers(hass, device.id)}
        assert types == {
            "cleaning_started", "cleaning_finished", "stuck", "docked",
            "error", "start_blocked", "room_completed",
        }

    async def test_a_classic_robot_keeps_its_triggers(self, hass):
        device, _ = await self._device(hass, prime=False, keys=[
            ("sensor", "phase"), ("sensor", "error"),
            ("binary_sensor", "bin_full"), ("binary_sensor", "maintenance_due"),
            ("binary_sensor", "firmware_updated"),
            ("sensor", "integration_health"),
        ])
        types = {t["type"] for t in await async_get_triggers(hass, device.id)}
        assert types == TRIGGER_TYPES - {"start_blocked"}

    @pytest.mark.parametrize(("trigger_type", "platform", "key", "states"), [
        # The states a robot goes through; the trigger fires at the last
        # and at none before.
        ("cleaning_started", "sensor", "phase", ("charging", "running")),
        ("cleaning_finished", "sensor", "phase", ("running", "sent_home", "charging")),
        ("docked", "sensor", "phase", ("running", "charging")),
        ("stuck", "sensor", "phase", ("running", "stuck")),
        ("error", "sensor", "error", ("unknown", "Brushes need cleaning")),
        ("bin_full", "binary_sensor", "bin_full", ("on", "off", "on")),
        ("maintenance_due", "binary_sensor", "maintenance_due", ("off", "on")),
        ("firmware_updated", "binary_sensor", "firmware_updated", ("off", "on")),
        ("start_blocked", "binary_sensor", "start_blocked", ("off", "on")),
        ("start_blocked", "binary_sensor", "prime_start_blocked", ("off", "on")),
    ])
    async def test_it_fires_when_its_entity_says_so(
        self, hass, enable_custom_integrations, trigger_type, platform, key, states,
    ):
        device, ids = await self._device(hass, prime=key.startswith("prime"), keys=[(platform, key)])
        hass.states.async_set(ids[key], states[0])
        calls = await self._automation(hass, device, trigger_type)
        for state in states[1:]:
            assert calls == []
            hass.states.async_set(ids[key], state)
            await hass.async_block_till_done()
        assert len(calls) == 1

    @pytest.mark.parametrize("trigger_type", [
        "room_completed", "map_retrain_started", "map_retrain_completed",
    ])
    async def test_it_fires_on_its_own_event_of_its_own_robot(
        self, hass, enable_custom_integrations, trigger_type,
    ):
        device, _ = await self._device(hass, prime=False, keys=[])
        calls = await self._automation(hass, device, trigger_type)
        (entry,) = hass.config_entries.async_entries(DOMAIN)
        events = ("room_completed", "map_retrain_started", "map_retrain_completed")
        fired = []
        for entry_id in ("another", entry.entry_id):
            for event in events:
                before = len(calls)
                hass.bus.async_fire(f"roomba_plus_{event}", {"entry_id": entry_id})
                await hass.async_block_till_done()
                fired += [(event, entry_id)] * (len(calls) - before)
        assert fired == [(trigger_type, entry.entry_id)]

    async def test_a_prime_robots_own_entities_carry_them(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """The triggers find their entity by its translation key. `phase`
        carries four of them and was missing on Prime: the editor did not
        offer "when the robot starts cleaning", without a word."""
        from homeassistant.helpers import device_registry as dr

        replay = PrimeReplay(hass, monkeypatch)
        entry = await replay.setup(
            {"ro-currentstate": {"batPct": 90}}, platforms=("sensor", "binary_sensor"))
        (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        types = {t["type"] for t in await async_get_triggers(hass, device.id)}
        assert types >= {
            "cleaning_started", "cleaning_finished", "stuck", "docked", "error", "start_blocked",
        }
        await replay.unload()

    @staticmethod
    async def _automation(hass, device, trigger_type):
        """The calls of a real automation with this trigger."""
        from homeassistant.setup import async_setup_component
        from pytest_homeassistant_custom_component.common import async_mock_service

        calls = async_mock_service(hass, "test", "fired")
        assert await async_setup_component(hass, "automation", {"automation": {
            "trigger": {"platform": "device", "domain": DOMAIN,
                        "device_id": device.id, "type": trigger_type},
            "action": {"service": "test.fired"},
        }})
        await hass.async_block_till_done()
        return calls
