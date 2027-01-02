"""Tests for service_guard.py."""

from __future__ import annotations
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
import pytest
from homeassistant.exceptions import ServiceValidationError


# ── formerly tests/test_coverage_small_gaps.py ──────────────────────────────────
#
# Small gaps in eight modules — quality scale, test-coverage (Silver).
#
# Mostly error branches and edge cases: a malformed input must not crash,
# must not return something wrong, and where the code logs, it must log.
# Each test pins what the branch is for, not only that it ran.

class TestServiceGuardEdges:

    def test_entity_id_as_a_single_string(self):
        from custom_components.roomba_plus.service_guard import _entity_ids

        assert _entity_ids(SimpleNamespace(data={"entity_id": "vacuum.r"})) == ["vacuum.r"]
        assert _entity_ids(SimpleNamespace(data={"entity_id": 5})) == []

    @pytest.mark.parametrize("target,key", [
        ("vacuum.unknown", "entity_not_found"), ("light.kitchen", "not_a_roomba_plus_vacuum"),
    ])
    def test_unknown_and_foreign_entities_are_refused(self, monkeypatch, target, key):
        from custom_components.roomba_plus import service_guard

        foreign = MagicMock(config_entry_id="other")
        unknown = None
        regs = {"vacuum.unknown": unknown, "light.kitchen": foreign}
        monkeypatch.setattr(service_guard.er, "async_get",
                            lambda _h: MagicMock(async_get=lambda e: regs.get(e)))
        hass = MagicMock()
        hass.config_entries.async_get_entry.return_value = MagicMock(domain="hue")
        call = SimpleNamespace(data={"entity_id": [target]}, service="run_favorite")
        with pytest.raises(ServiceValidationError) as refused:
            service_guard.raise_if_target_unusable(hass, call)
        assert refused.value.translation_key == key


def test_one_robot_takes_the_old_field_and_the_target():
    """4.8-4: `entity_id` as a field (a string, until 5.0) and as a
    target (a list) give the handler one id; two robots are refused."""
    import pytest
    import voluptuous as vol

    from custom_components.roomba_plus.service_guard import ONE_ROBOT

    assert ONE_ROBOT("vacuum.roomba") == "vacuum.roomba"
    assert ONE_ROBOT(["vacuum.roomba"]) == "vacuum.roomba"
    with pytest.raises(vol.Invalid):
        ONE_ROBOT(["vacuum.roomba", "vacuum.braava"])


class TestATargetCanBeTheRobotsDevice:
    """The action editor offers device, area, floor and label as a target
    too; an action that is no entity service gets them as they are. A
    device failed the action's schema (review 4.8, C4)."""

    @staticmethod
    async def _setup(hass, robots=1):
        import voluptuous as vol
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT, register

        devices = []
        for n in range(robots):
            from homeassistant.config_entries import ConfigEntryState

            entry = MockConfigEntry(domain=DOMAIN, data={"blid": f"B{n}"})
            entry.add_to_hass(hass)
            entry.mock_state(hass, ConfigEntryState.LOADED)
            device = dr.async_get(hass).async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"B{n}")},
            )
            reg = er.async_get(hass)
            reg.async_get_or_create("vacuum", DOMAIN, f"B{n}", device_id=device.id,
                                    config_entry=entry, suggested_object_id=f"robot_{n}")
            reg.async_get_or_create("sensor", DOMAIN, f"B{n}_battery", device_id=device.id,
                                    config_entry=entry, suggested_object_id=f"robot_{n}_battery")
            devices.append(device)
        got = []

        async def _handler(call):
            got.append(dict(call.data))

        register(hass, DOMAIN, "get_rooms", _handler,
                 schema=vol.Schema({vol.Required("entity_id"): ONE_ROBOT,
                                    vol.Optional("limit", default=3): int}))
        return devices, got

    @pytest.mark.asyncio
    async def test_the_device_stands_for_its_robot(self, hass):
        from custom_components.roomba_plus.const import DOMAIN

        devices, got = await self._setup(hass)
        await hass.services.async_call(DOMAIN, "get_rooms", {"device_id": devices[0].id},
                                       blocking=True)
        assert got == [{"entity_id": "vacuum.robot_0", "limit": 3}]

    @pytest.mark.asyncio
    async def test_the_old_field_still_works(self, hass):
        from custom_components.roomba_plus.const import DOMAIN

        _devices, got = await self._setup(hass)
        await hass.services.async_call(DOMAIN, "get_rooms", {"entity_id": "vacuum.robot_0"},
                                       blocking=True)
        await hass.services.async_call(DOMAIN, "get_rooms", {"entity_id": ["vacuum.robot_0"]},
                                       blocking=True)
        assert [g["entity_id"] for g in got] == ["vacuum.robot_0", "vacuum.robot_0"]

    @pytest.mark.asyncio
    async def test_two_robots_are_refused_with_a_translated_reason(self, hass):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.const import DOMAIN

        devices, got = await self._setup(hass, robots=2)
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, "get_rooms", {"device_id": [d.id for d in devices]}, blocking=True,
            )
        assert err.value.translation_key == "target_one_robot"
        assert got == []


class TestEveryActionTakesAnyTarget:
    """Review of 1706010: only the actions on one robot took a device or
    an area; the 22 that take several still refused them (F1), and
    `clean_overdue_rooms` and `auto_clean_dirty_rooms` had taken their
    robot as a field before 4.8. A schedule action counted every switch
    of the robot (F5). A refusal came only inside the handler, so a
    caller that did not wait never heard it (F6)."""

    @staticmethod
    async def _robot(hass, n=0, area_id=None, schedule=True, other_switches=0):
        from homeassistant.config_entries import ConfigEntryState
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN

        entry = MockConfigEntry(domain=DOMAIN, data={"blid": f"B{n}"})
        entry.add_to_hass(hass)
        entry.mock_state(hass, ConfigEntryState.LOADED)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"B{n}")},
        )
        if area_id:
            dr.async_get(hass).async_update_device(device.id, area_id=area_id)
        reg = er.async_get(hass)
        reg.async_get_or_create("vacuum", DOMAIN, f"B{n}", device_id=device.id,
                                config_entry=entry, suggested_object_id=f"robot_{n}")
        if schedule:
            reg.async_get_or_create("switch", DOMAIN, f"B{n}_schedule_s1", device_id=device.id,
                                    config_entry=entry, translation_key="prime_schedule",
                                    suggested_object_id=f"robot_{n}_schedule")
        for k in range(other_switches):
            reg.async_get_or_create("switch", DOMAIN, f"B{n}_other_{k}", device_id=device.id,
                                    config_entry=entry, suggested_object_id=f"robot_{n}_other_{k}")
        return device

    @staticmethod
    def _register(hass, service, schema):
        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import register

        got = []

        async def _handler(call):
            got.append(dict(call.data))

        register(hass, DOMAIN, service, _handler, schema=schema)
        return got

    @pytest.mark.asyncio
    async def test_no_registered_action_refuses_a_device(self, hass):
        """Every action whose target is in services.yaml, as registered."""
        import pathlib

        import voluptuous as vol
        import yaml
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.prime_schedule_services import (
            async_register_schedule_services,
        )
        from custom_components.roomba_plus.services import async_register_services

        async_register_services(hass)
        async_register_schedule_services(hass)
        device = await self._robot(hass)
        described = yaml.safe_load(pathlib.Path(
            "custom_components/roomba_plus/services.yaml").read_text())
        targeted = sorted(n for n, d in described.items() if "target" in (d or {}))
        registered = hass.services.async_services()[DOMAIN]
        refused = []
        for name in targeted:
            try:
                data = registered[name].schema({"device_id": [device.id]})
            except ServiceValidationError as err:
                refused.append((name, err.translation_key))
            except vol.Invalid as err:
                # A field the action needs may be missing; the device
                # itself must not be what is wrong.
                assert "device_id" not in str(err), (name, str(err))
            else:
                assert "device_id" not in data, name
                assert data["entity_id"] in ("vacuum.robot_0", ["vacuum.robot_0"],
                                             "switch.robot_0_schedule"), name
        assert len(targeted) == 36
        assert refused == []

    @pytest.mark.asyncio
    async def test_an_area_gives_an_action_on_several_robots_all_of_them(self, hass):
        import voluptuous as vol
        from homeassistant.helpers import area_registry as ar, config_validation as cv

        from custom_components.roomba_plus.const import DOMAIN

        area = ar.async_get(hass).async_create("Ground floor")
        await self._robot(hass, 0, area_id=area.id)
        await self._robot(hass, 1, area_id=area.id)
        got = self._register(hass, "clean_overdue_rooms", vol.Schema({
            vol.Required("entity_id"): cv.entity_ids, vol.Optional("max_rooms"): int}))
        await hass.services.async_call(DOMAIN, "clean_overdue_rooms",
                                       {"area_id": area.id, "max_rooms": 2}, blocking=True)
        assert got == [{"entity_id": ["vacuum.robot_0", "vacuum.robot_1"], "max_rooms": 2}]

    @pytest.mark.asyncio
    async def test_a_target_without_a_robot_is_refused_with_a_reason(self, hass):
        import voluptuous as vol
        from homeassistant.exceptions import ServiceValidationError
        from homeassistant.helpers import area_registry as ar, config_validation as cv

        from custom_components.roomba_plus.const import DOMAIN

        empty = ar.async_get(hass).async_create("Attic")
        got = self._register(hass, "clean_overdue_rooms", vol.Schema({
            vol.Required("entity_id"): cv.entity_ids}))
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, "clean_overdue_rooms",
                                           {"area_id": empty.id}, blocking=True)
        assert err.value.translation_key == "target_no_robot"
        assert got == []

    @pytest.mark.asyncio
    async def test_a_floor_and_a_label_stand_for_their_robot(self, hass):
        import voluptuous as vol
        from homeassistant.helpers import (
            area_registry as ar,
            entity_registry as er,
            floor_registry as fr,
            label_registry as lr,
        )

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        floor = fr.async_get(hass).async_create("Upstairs")
        area = ar.async_get(hass).async_create("Bedroom", floor_id=floor.floor_id)
        await self._robot(hass, area_id=area.id)
        label = lr.async_get(hass).async_create("Cleaners")
        er.async_get(hass).async_update_entity("vacuum.robot_0", labels={label.label_id})
        got = self._register(hass, "get_rooms", vol.Schema({vol.Required("entity_id"): ONE_ROBOT}))
        await hass.services.async_call(DOMAIN, "get_rooms", {"floor_id": floor.floor_id},
                                       blocking=True)
        await hass.services.async_call(DOMAIN, "get_rooms", {"label_id": label.label_id},
                                       blocking=True)
        assert got == [{"entity_id": "vacuum.robot_0"}] * 2

    @pytest.mark.asyncio
    async def test_a_schedule_action_counts_schedule_switches_only(self, hass):
        import voluptuous as vol

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        device = await self._robot(hass, other_switches=2)
        got = self._register(hass, "delete_schedule", vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT}))
        await hass.services.async_call(DOMAIN, "delete_schedule", {"device_id": device.id},
                                       blocking=True)
        assert got == [{"entity_id": "switch.robot_0_schedule"}]

    @pytest.mark.asyncio
    async def test_a_schedule_id_makes_the_robot_the_target(self, hass):
        """4.9.0, Card I28: a Classic schedule has no switch; with its
        schedule_id a device stands for the robot."""
        import voluptuous as vol
        from homeassistant.helpers import config_validation as cv

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        device = await self._robot(hass, other_switches=2)
        got = self._register(hass, "update_schedule", vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT, vol.Optional("schedule_id"): cv.string}))
        await hass.services.async_call(DOMAIN, "update_schedule",
                                       {"device_id": device.id, "schedule_id": "mon"},
                                       blocking=True)
        assert got == [{"entity_id": "vacuum.robot_0", "schedule_id": "mon"}]

    @pytest.mark.asyncio
    async def test_a_caller_that_does_not_wait_hears_the_refusal(self, hass):
        import voluptuous as vol

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        device = await self._robot(hass)
        got = self._register(hass, "get_rooms", vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT, vol.Optional("limit"): vol.Range(max=10)}))
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(DOMAIN, "get_rooms",
                                           {"device_id": device.id, "limit": 99}, blocking=False)
        await hass.async_block_till_done()
        assert got == []

    @pytest.mark.asyncio
    async def test_two_schedules_on_the_device_are_refused(self, hass):
        import voluptuous as vol
        from homeassistant.exceptions import ServiceValidationError
        from homeassistant.helpers import entity_registry as er

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        device = await self._robot(hass)
        entry_id = er.async_get(hass).async_get("vacuum.robot_0").config_entry_id
        er.async_get(hass).async_get_or_create(
            "switch", DOMAIN, "B0_schedule_s2", device_id=device.id,
            config_entry=hass.config_entries.async_get_entry(entry_id),
            translation_key="prime_schedule",
        )
        got = self._register(hass, "update_schedule", vol.Schema({
            vol.Required("entity_id"): ONE_ROBOT}))
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, "update_schedule", {"device_id": device.id},
                                           blocking=True)
        assert err.value.translation_key == "target_one_schedule"
        assert err.value.translation_placeholders == {"count": "2"}
        assert got == []

    @pytest.mark.asyncio
    async def test_a_robot_without_schedule_switches_asks_for_the_id(self, hass):
        """Review W8: a Classic robot as the target, no schedule_id, was
        asked to pick one of its 0 schedule switches."""
        import voluptuous as vol
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.service_guard import ONE_ROBOT

        device = await self._robot(hass, schedule=False)
        self._register(hass, "delete_schedule", vol.Schema({vol.Required("entity_id"): ONE_ROBOT}))
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, "delete_schedule", {"device_id": device.id},
                                           blocking=True)
        assert err.value.translation_key == "schedule_id_required"

    def test_data_that_is_no_mapping_is_refused_by_the_actions_schema(self, hass):
        import voluptuous as vol

        from custom_components.roomba_plus.service_guard import ONE_ROBOT, target_schema

        schema = target_schema(hass, "get_rooms", vol.Schema({vol.Required("entity_id"): ONE_ROBOT}),
                               one=True)
        with pytest.raises(vol.Invalid):
            schema(["vacuum.robot_0"])
