"""Tests for service_guard.py."""

from __future__ import annotations
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
import pytest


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

    def test_unknown_and_foreign_entities_are_left_to_the_handler(self, monkeypatch):
        """The guard only refuses Roomba+ entries that are not loaded; an
        unknown entity or another integration's entity is the handler's
        business, with its own message."""
        from custom_components.roomba_plus import service_guard

        foreign = MagicMock(config_entry_id="other")
        unknown = None
        regs = {"vacuum.unknown": unknown, "light.kitchen": foreign}
        monkeypatch.setattr(service_guard.er, "async_get",
                            lambda _h: MagicMock(async_get=lambda e: regs.get(e)))
        hass = MagicMock()
        hass.config_entries.async_get_entry.return_value = MagicMock(domain="hue")
        call = SimpleNamespace(data={"entity_id": ["vacuum.unknown", "light.kitchen"]},
                               service="clean_room")
        service_guard.raise_if_target_not_loaded(hass, call)   # must not raise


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
