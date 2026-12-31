"""Tests for entity.py's IRobotEntity base class.

v3.4.2 NULL-REGRESSION — this base class had NO dedicated test file before
this addition, despite being the constructor every single entity in this
integration runs through. Found via the same systematic sweep that fixed
select.py/cloud_coordinator.py's active_pmapv_details null-guard gap:
`hwPartsRev`/`dock` sub-objects being explicitly `null` (not just absent)
in a robot's local MQTT state — the same confirmed-real class of bug as
`cleanMissionStatus: None`/`bbrun: None` elsewhere in this codebase — would
previously raise AttributeError right in DeviceInfo construction inside
__init__, before HA even finishes setting up the entity. A single affected
robot would have broken every entity's setup, not just one.
"""
from __future__ import annotations

from tests.config_entries import make_entry
from unittest.mock import MagicMock, patch

from custom_components.roomba_plus.entity import IRobotEntity
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from tests.clients import classic_client


def _make_roomba(reported: dict) -> MagicMock:
    r = MagicMock()
    r.master_state = {"state": {"reported": reported}}
    return r


class TestIRobotEntityInitNullGuards:
    def test_init_survives_explicit_null_hwpartsrev(self):
        """hwPartsRev: null must not crash DeviceInfo construction."""
        roomba = _make_roomba({"hwPartsRev": None, "sku": "i755840"})
        entity = IRobotEntity(roomba, "BLID123")
        assert entity._attr_device_info["serial_number"] is None

    def test_init_survives_missing_hwpartsrev(self):
        """hwPartsRev absent entirely — the pre-existing, already-safe case,
        kept here so both null and missing are covered side by side."""
        roomba = _make_roomba({"sku": "i755840"})
        entity = IRobotEntity(roomba, "BLID123")
        assert entity._attr_device_info["serial_number"] is None

    def test_init_survives_explicit_null_hwpartsrev_no_mac_fallback(self):
        """hwPartsRev: null with no top-level `mac` fallback either —
        mac_address resolution must not raise and should end up None."""
        roomba = _make_roomba({"hwPartsRev": None, "sku": "i755840"})
        entity = IRobotEntity(roomba, "BLID123")
        assert entity._attr_device_info.get("connections") in (None, set())

    def test_dock_tank_level_survives_explicit_null_dock(self):
        roomba = _make_roomba({"dock": None, "sku": "m611020"})
        entity = IRobotEntity(roomba, "BLID123")
        assert entity.dock_tank_level is None

    def test_dock_tank_level_normal_case_unaffected(self):
        roomba = _make_roomba({"dock": {"tankLvl": 42}, "sku": "m611020"})
        entity = IRobotEntity(roomba, "BLID123")
        assert entity.dock_tank_level == 42


class TestPrimeDeviceInfo:
    """REAL BUG FOUND AND FIXED (architecture review, not a field
    report): every Prime entity passes roomba=None (no roombapy Roomba
    object exists for a cloud-only device) -- IRobotEntity.__init__
    previously always built DeviceInfo from roomba_reported_state(None)
    == {}, regardless of connection type. Every Prime robot's device
    page showed a generic "Roomba XXXX" name, no model, no serial, no
    firmware version -- despite PrimeFirmwareVersionSensor and others
    already showing the SAME underlying data correctly as individual
    sensors. Device-level info and sensor-level info are entirely
    separate code paths; only the sensor one had ever been built
    correctly for Prime."""

    def _make_prime_config_entry(self, title="Bogdana", serial_info=None, software_shadow=None):
        config_entry = make_entry()
        config_entry.title = title
        config_entry.runtime_data.prime_serial_info = serial_info
        config_entry.runtime_data.prime_status_coordinator = MagicMock()
        config_entry.runtime_data.prime_status_coordinator.data = (
            {"rw-software": software_shadow} if software_shadow is not None else {}
        )
        return config_entry

    def test_name_comes_from_config_entry_title(self):
        """config_entry.title has ALWAYS correctly held the real robot
        name since this project's very first Prime release (set at
        onboarding time) -- no migration needed for already-configured
        installs, unlike model/serial/firmware below."""
        config_entry = self._make_prime_config_entry(title="Bogdana")

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["name"] == "Bogdana"

    def test_falls_back_to_blid_when_title_is_empty(self):
        config_entry = self._make_prime_config_entry(title="")

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["name"] == "Roomba D123"

    def test_model_and_serial_from_prime_serial_info(self):
        from roombapy_prime.models import RobotSerialInfo

        serial_info = RobotSerialInfo(serial_number="SN123456", sku="G185020", family="Roomba Combo")
        config_entry = self._make_prime_config_entry(serial_info=serial_info)

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["serial_number"] == "SN123456"
        assert entity._attr_device_info["model"] == "G185020"
        assert entity._attr_device_info["model_id"] == "G185020"

    def test_model_falls_back_to_family_when_sku_missing(self):
        from roombapy_prime.models import RobotSerialInfo

        serial_info = RobotSerialInfo(serial_number="SN123456", sku=None, family="Roomba Combo")
        config_entry = self._make_prime_config_entry(serial_info=serial_info)

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["model"] == "Roomba Combo"

    def test_missing_serial_info_degrades_gracefully_not_raises(self):
        config_entry = self._make_prime_config_entry(serial_info=None)

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["serial_number"] is None
        assert entity._attr_device_info["model"] is None

    def test_firmware_version_from_coordinator_data(self):
        config_entry = self._make_prime_config_entry(software_shadow={"softwareVer": "p25-405+9.3.7"})

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["sw_version"] == "p25-405+9.3.7"

    def test_missing_coordinator_data_degrades_gracefully_not_raises(self):
        config_entry = self._make_prime_config_entry()
        config_entry.runtime_data.prime_status_coordinator = None

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["sw_version"] is None

    def test_no_config_entry_at_all_falls_back_to_original_classic_behavior(self):
        """roomba=None with NO config_entry either (shouldn't happen in
        practice for a real Prime entity, but must not crash) -- same
        as the original, pre-fix behavior."""
        entity = IRobotEntity(None, "BLID123")

        assert entity._attr_device_info["name"] == "Roomba D123"
        assert entity._attr_device_info["model"] is None

    def test_manufacturer_is_always_irobot(self):
        config_entry = self._make_prime_config_entry()

        entity = IRobotEntity(None, "BLID123", config_entry)

        assert entity._attr_device_info["manufacturer"] == "iRobot"


class TestPrimeNeverRenamesItsOwnDevice:
    """`_async_update_device_name` resolves from `vacuum_state`, which is
    `{}` on a CLOUD_ONLY entry by design — so it fell through to
    `Roomba {blid[-4:]}` and overwrote the name
    `_build_prime_device_info` had just set from `config_entry.title`.

    Two sources for one name, and this one runs from EVERY entity's
    `async_added_to_hass`.

    @ratpic83 caught it from the far end: `friendly_name` flipping
    between "MalleHausMaus" and "Roomba 6099" across 72 entities at
    once, four times in an hour. Each flip is a 72-entity state burst,
    and every connected websocket client was dropped with "4096 pending
    messages" — a wall-mounted tablet and two browser sessions
    together, which is what ruled out a slow client.
    """

    def test_the_rename_is_skipped_without_a_classic_robot(self):
        import asyncio
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.entity import IRobotEntity

        entity = IRobotEntity.__new__(IRobotEntity)
        entity.vacuum = None
        entity.vacuum_state = {}
        entity._blid = "31B8091056099"
        entity.hass = MagicMock()

        with patch(
            "custom_components.roomba_plus.entity.dr.async_get"
        ) as registry:
            asyncio.run(entity._async_update_device_name())

        assert not registry.called, (
            "the device registry was touched on a Prime entry -- the name "
            "is decided once at config entry level and re-asserting a "
            "fallback over it is strictly destructive"
        )

    def test_classic_still_renames(self):
        """The method exists for a real reason: without it a Classic
        device keeps whatever HA stored at first setup, which may be the
        MAC address."""
        import asyncio
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.entity import IRobotEntity

        entity = IRobotEntity(
            _make_roomba({"name": "Kitchen bot", "sku": "i755840"}), "31B8091056099"
        )
        entity.hass = MagicMock()

        with patch(
            "custom_components.roomba_plus.entity.dr.async_get"
        ) as registry:
            registry.return_value.async_get_device.return_value = None
            asyncio.run(entity._async_update_device_name())

        assert registry.called

    def test_the_fallback_name_is_what_was_overwriting(self):
        """`_resolve_name({}, blid)` is where "Roomba 6099" came from —
        the last four characters of the BLID, which is exactly what
        appeared in his registry."""
        from custom_components.roomba_plus.entity import IRobotEntity

        assert IRobotEntity._resolve_name({}, "31B8091056099") == "Roomba 6099"


# ── Merged from test_entity_cleanup.py ───────────────────────────────
# Same module, and cleanup is entity behaviour rather than a topic of
# its own.
def _entry(unique_id, entity_id):
    return SimpleNamespace(unique_id=unique_id, entity_id=entity_id)


def _run(entries, *, prefix, live):
    from custom_components.roomba_plus.entity_cleanup import (
        async_remove_stale_entities,
    )

    registry = MagicMock()
    config_entry = make_entry()
    config_entry.entry_id = "abc"

    with patch(
        "homeassistant.helpers.entity_registry.async_get",
        return_value=registry,
    ), patch(
        "homeassistant.helpers.entity_registry."
        "async_entries_for_config_entry",
        return_value=entries,
    ):
        removed = async_remove_stale_entities(
            MagicMock(), config_entry, prefix=prefix, live_unique_ids=live
        )

    gone = {c.args[0] for c in registry.async_remove.call_args_list}
    return removed, gone


class TestOnlyTheOnesNoLongerReported:
    def test_a_deleted_favourite_is_removed(self):
        removed, gone = _run(
            [
                _entry("roomba_plus_B1_favorite_aaa", "button.fav_a"),
                _entry("roomba_plus_B1_favorite_bbb", "button.fav_b"),
            ],
            prefix="_favorite_",
            live={"roomba_plus_B1_favorite_aaa"},
        )

        assert removed == 1
        assert gone == {"button.fav_b"}

    def test_a_part_the_robot_stopped_reporting_goes(self):
        removed, gone = _run(
            [
                _entry("roomba_plus_B1_prime_part_71", "sensor.p71"),
                _entry("roomba_plus_B1_prime_part_72", "sensor.p72"),
            ],
            prefix="_prime_part_",
            live={"roomba_plus_B1_prime_part_71"},
        )

        assert gone == {"sensor.p72"}


class TestWhatMustNotBeTouched:
    def test_an_empty_list_removes_nothing(self):
        """A robot with no favourites and a favourites fetch that failed
        look identical from here. Deleting on the second would cost a
        user their dashboard on every disconnection."""
        removed, gone = _run(
            [_entry("roomba_plus_B1_favorite_aaa", "button.fav_a")],
            prefix="_favorite_",
            live=set(),
        )

        assert removed == 0
        assert gone == set()

    def test_other_kinds_are_left_alone(self):
        """A robot with no favourites must not lose its sensors because
        the favourites list came back empty of the ids they carry."""
        removed, gone = _run(
            [
                _entry("roomba_plus_B1_prime_part_71", "sensor.p71"),
                _entry("roomba_plus_B1_battery", "sensor.battery"),
                _entry("roomba_plus_B1_favorite_ccc", "button.fav_c"),
            ],
            prefix="_favorite_",
            live={"roomba_plus_B1_favorite_aaa"},
        )

        assert gone == {"button.fav_c"}

    def test_an_entity_with_no_unique_id_is_skipped(self):
        removed, gone = _run(
            [_entry(None, "sensor.odd")],
            prefix="_favorite_",
            live={"roomba_plus_B1_favorite_aaa"},
        )

        assert removed == 0


class TestTheEntityUsesItsOwnDeviceEntry:
    """4.1.3 looked the device up with a call written from a method's name
    and broke every entity on Home Assistant 2026.x (@ScenicSystemsLLC,
    @mcrath1201). `device_entry` is on every version supported."""

    @pytest.mark.parametrize("own", [True, False])
    async def test_the_name_goes_to_the_robots_device(self, hass, own) -> None:
        """Its own when Home Assistant has set it, else the registered one."""
        from homeassistant.helpers import device_registry as dr

        from custom_components.roomba_plus.const import DOMAIN

        entry = MockConfigEntry(domain=DOMAIN)
        entry.add_to_hass(hass)
        registry = dr.async_get(hass)
        entity = IRobotEntity(_make_roomba({"name": "Robbie"}), "BLID123", MagicMock())
        entity.hass = hass
        registered, other = (
            registry.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, identifier)}, name="Roomba")
            for identifier in (entity.robot_unique_id, "other")
        )
        entity.device_entry = other if own else None
        await entity._async_update_device_name()
        names = [registry.async_get(d.id).name for d in (registered, other)]
        assert names == (["Roomba", "Robbie"] if own else ["Robbie", "Roomba"])


# ── formerly tests/test_coverage_small_gaps.py ──────────────────────────────────
#
# Small gaps in eight modules — quality scale, test-coverage (Silver).
#
# Mostly error branches and edge cases: a malformed input must not crash,
# must not return something wrong, and where the code logs, it must log.
# Each test pins what the branch is for, not only that it ran.

BLID = "SMALLGAPS01"


def _bare_entity(vacuum_state=None, mission=None):
    from custom_components.roomba_plus.entity import IRobotEntity

    e = IRobotEntity.__new__(IRobotEntity)
    e.vacuum = classic_client()
    e.vacuum_state = vacuum_state or {}
    e._blid = BLID
    if mission is not None:
        e.vacuum_state["cleanMissionStatus"] = mission
    return e


class TestEntityEdges:

    def test_battery_stats_and_tank_level_read_the_reported_state(self):
        e = _bare_entity({"bbchg3": {"nAvail": 12}, "tankLvl": 80})
        stats = e.battery_stats
        assert stats == {"nAvail": 12}
        stats["nAvail"] = 0
        assert e.battery_stats == {"nAvail": 12}, "a copy, not the live state"
        assert e.tank_level == 80

    @pytest.mark.parametrize("ts,erwartet", [(0, None), (None, None)])
    def test_no_mission_start_is_no_last_mission(self, ts, erwartet):
        """900-series firmware reports mssnStrtTm 0 while docked."""
        e = _bare_entity(mission={"mssnStrtTm": ts} if ts is not None else {})
        assert e.last_mission is erwartet

    def test_a_mission_start_becomes_a_utc_time(self):
        import datetime

        e = _bare_entity(mission={"mssnStrtTm": 1789975662})
        assert e.last_mission == datetime.datetime.fromtimestamp(1789975662, datetime.timezone.utc)

    def test_an_entity_the_platform_marks_unavailable_stays_unavailable(self):
        e = _bare_entity()
        e._attr_available = False
        e._live_state = False
        assert e.available is False

    @pytest.mark.parametrize("state,schreiben", [
        ({"signal": {"rssi": -60}}, False),          # WiFi-only chatter
        ({"signal": {"rssi": -60}, "batPct": 90}, True),
        ({"batPct": 90}, True),
    ])
    def test_pure_signal_updates_are_not_written(self, state, schreiben):
        assert _bare_entity().new_state_filter(state) is schreiben

    @pytest.mark.asyncio
    async def test_a_device_the_user_renamed_keeps_its_name(self, hass, monkeypatch):
        """The iRobot app name must never overwrite a name set in HA."""
        from custom_components.roomba_plus import entity as entity_mod

        e = IRobotEntity(_make_roomba({"name": "Robbie", "sku": "i755840"}), BLID)
        e.hass = hass
        e.registry_entry = None
        device = SimpleNamespace(id="d1", name="Roomba X", name_by_user="Mein Sauger")
        registry = MagicMock()
        registry.async_get_device.return_value = device
        monkeypatch.setattr(entity_mod.dr, "async_get", lambda _h: registry)
        monkeypatch.setattr(type(e), "device_entry", property(lambda _s: None))
        monkeypatch.setattr(type(e), "robot_unique_id", property(lambda _s: "roomba_" + BLID))

        await e._async_update_device_name()

        registry.async_update_device.assert_not_called()


class TestMissionInProgress:
    """One definition for Mission active and the two mission-time sensors."""

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ({"cycle": "clean", "phase": "run"}, True),
            ({"cycle": "clean", "phase": "charge"}, True),  # mid-mission recharge
            ({"cycle": "clean", "phase": "stuck"}, True),
            ({"cycle": "none", "phase": "charge", "mssnStrtTm": 1_700_000_000}, False),
            ({"cycle": "clean", "phase": "stop"}, False),
            ({"cycle": "clean", "phase": "cancelled"}, False),
            ({"cycle": "none", "phase": "run"}, False),
            ({}, False),
        ],
    )
    def test_cycle_and_phase_decide_not_the_start_time(self, status, expected):
        from custom_components.roomba_plus.entity import mission_in_progress

        assert mission_in_progress(status) is expected


class TestPrimeOnlyEntitiesGoWhenTheRobotMovesLocal:
    """4.5.0: an entry Reconfigure moved from cloud-only to the local
    connection keeps what both paths create and loses only what the
    Prime path alone created -- by the `_prime_` naming."""

    @staticmethod
    def _sweep(entries, blid="0123456789ABCDEF"):
        from custom_components.roomba_plus.entity_cleanup import (
            async_remove_prime_only_entities,
        )

        registry = MagicMock()
        config_entry = make_entry()
        config_entry.entry_id = "abc"
        config_entry.data = {"blid": blid} if blid else {}
        with patch(
            "homeassistant.helpers.entity_registry.async_get", return_value=registry,
        ), patch(
            "homeassistant.helpers.entity_registry.async_entries_for_config_entry",
            return_value=entries,
        ):
            removed = async_remove_prime_only_entities(MagicMock(), config_entry)
        return removed, {c.args[0] for c in registry.async_remove.call_args_list}

    def test_only_the_prime_only_ones_go(self):
        removed, gone = self._sweep([
            _entry("roomba_plus_0123456789ABCDEF", "vacuum.combo"),
            _entry("roomba_plus_0123456789ABCDEF_battery", "sensor.combo_battery"),
            _entry("roomba_plus_0123456789ABCDEF_connected", "binary_sensor.combo_connected"),
            _entry("roomba_plus_0123456789ABCDEF_prime_error", "sensor.combo_prime_error"),
            _entry("roomba_plus_0123456789ABCDEF_prime_part_71", "sensor.combo_prime_part_71"),
            # Another robot's Prime entity is not this entry's to touch.
            _entry("roomba_plus_FEDCBA9876543210_prime_error", "sensor.other_prime_error"),
        ])
        assert removed == 2
        assert gone == {"sensor.combo_prime_error", "sensor.combo_prime_part_71"}

    def test_an_entry_without_a_blid_removes_nothing(self):
        removed, gone = self._sweep(
            [_entry("roomba_plus__prime_error", "sensor.x")], blid=""
        )
        assert (removed, gone) == (0, set())

class TestMaintenanceDiagnosticsHidden:
    """4.5.0 (E2): hide "last replaced", "wear rate" and "days until due"
    on request, and show them again -- never touching an entity the user
    switched off himself."""

    async def test_hide_and_show(self, hass):
        from homeassistant.helpers import entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.entity_cleanup import (
            async_set_maintenance_diagnostics_hidden,
        )

        entry = MockConfigEntry(domain="roomba_plus", data={})
        entry.add_to_hass(hass)
        registry = er.async_get(hass)
        wear = registry.async_get_or_create(
            "sensor", "roomba_plus", "roomba_plus_B_filter_wear_rate", config_entry=entry,
        )
        mine = registry.async_get_or_create(
            "sensor", "roomba_plus", "roomba_plus_B_brush_last_replaced", config_entry=entry,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        other = registry.async_get_or_create(
            "sensor", "roomba_plus", "roomba_plus_B_filter_remaining_hours", config_entry=entry,
        )
        assert async_set_maintenance_diagnostics_hidden(hass, entry, True) == 1
        assert registry.async_get(wear.entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert registry.async_get(mine.entity_id).disabled_by is er.RegistryEntryDisabler.USER
        assert registry.async_get(other.entity_id).disabled_by is None
        assert async_set_maintenance_diagnostics_hidden(hass, entry, False) == 1
        assert registry.async_get(wear.entity_id).disabled_by is None
        assert registry.async_get(mine.entity_id).disabled_by is er.RegistryEntryDisabler.USER


class TestANewInstallationIsLean:
    """4.5.0 (E2): created disabled on first registration; an existing
    installation keeps what it has."""

    def test_the_diagnostic_sensors(self):
        from custom_components.roomba_plus.const import MAINTENANCE_DIAGNOSTIC_KEYS
        from custom_components.roomba_plus.sensor_core import SENSORS

        lean = {d.key for d in SENSORS if not d.entity_registry_enabled_default}
        assert set(MAINTENANCE_DIAGNOSTIC_KEYS) <= lean
        assert "filter_remaining_hours" not in lean

    def test_the_rarely_used_buttons(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import button as btn

        entry = make_entry()
        buttons = [
            *(btn.PartResetButton(MagicMock(), "B", entry, d) for d in btn.PART_RESETS),
            *(btn.CleaningTaskButton(MagicMock(), "B", entry, d) for d in btn.CLEANING_TASKS),
        ]
        assert {b.translation_key for b in buttons if not b.entity_registry_enabled_default} == {
            "reset_battery", "reset_wheel_cleaning", "reset_contact_cleaning", "reset_bin_cleaning",
        }


class TestMaintenanceEntitiesFollowTheEntries:
    """4.5.0: an entity that shows maintenance entries re-renders when they
    are recomputed; the others do not listen -- the entries change with
    every hour run."""

    async def _signals(self, monkeypatch, shows):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import entity as entity_mod
        from custom_components.roomba_plus.binary_sensor import RoombaMaintenanceDue

        connected: list[str] = []
        monkeypatch.setattr(
            entity_mod, "async_dispatcher_connect",
            lambda _hass, signal, _target: connected.append(signal) or (lambda: None),
        )
        e = RoombaMaintenanceDue.__new__(RoombaMaintenanceDue)
        e.vacuum = None
        e._blid = "B"
        e.hass = MagicMock()
        e._shows_maintenance = shows
        e._async_update_device_name = AsyncMock()
        e.schedule_update_ha_state = MagicMock()
        e.async_on_remove = MagicMock()
        await entity_mod.IRobotEntity.async_added_to_hass(e)
        return connected

    async def test_only_those_that_show_them(self, monkeypatch):
        from custom_components.roomba_plus.const import maintenance_items_signal

        assert maintenance_items_signal("B") in await self._signals(monkeypatch, True)
        assert maintenance_items_signal("B") not in await self._signals(monkeypatch, False)


class TestDeviceInfoAsADataclass:
    """Home Assistant 2026.12 made DeviceInfo a dataclass. Setting a key on
    it (`device_info["connections"] = …`) or unpacking it (`**device_info`)
    warns and stops working in 2027.12; the user's own log showed both,
    from entity.py. The device info is now built once from a dict of
    fields, and a change rebuilds it from those fields.

    The stand-in is a keyword-only dataclass without item access, as the
    2026.12 one is once its mapping methods are gone; the test runs the
    same on the TypedDict versions CI tests against."""

    @staticmethod
    def _dataclass_device_info(monkeypatch):
        from dataclasses import dataclass

        from custom_components.roomba_plus import entity as entity_mod

        @dataclass(slots=True, kw_only=True)
        class StrictDeviceInfo:
            identifiers: set | None = None
            connections: set | None = None
            serial_number: str | None = None
            manufacturer: str | None = None
            model: str | None = None
            model_id: str | None = None
            name: str | None = None
            sw_version: str | None = None
            hw_version: str | None = None

        monkeypatch.setattr(entity_mod, "DeviceInfo", StrictDeviceInfo)
        return StrictDeviceInfo

    def test_a_classic_robot_with_its_mac(self, monkeypatch):
        cls = self._dataclass_device_info(monkeypatch)
        entity = IRobotEntity(
            _make_roomba({"sku": "i755840", "name": "Robbie",
                          "hwPartsRev": {"wlan0HwAddr": "aa:bb:cc:dd:ee:ff"}}),
            "0123456789ABCDEF",
        )
        info = entity._attr_device_info
        assert isinstance(info, cls)
        assert info.connections == {("mac", "aa:bb:cc:dd:ee:ff")}
        assert info.name == "Robbie"

    def test_the_rename_keeps_everything_else(self, monkeypatch):
        import asyncio

        self._dataclass_device_info(monkeypatch)
        roomba = _make_roomba({"sku": "i755840", "name": "Robbie",
                               "hwPartsRev": {"wlan0HwAddr": "aa:bb:cc:dd:ee:ff"}})
        entity = IRobotEntity(roomba, "0123456789ABCDEF")
        entity.hass = MagicMock()
        roomba.master_state["state"]["reported"]["name"] = "Kitchen bot"
        entity.vacuum_state = roomba.master_state["state"]["reported"]

        with patch("custom_components.roomba_plus.entity.dr.async_get") as registry:
            registry.return_value.async_get_device.return_value = None
            asyncio.run(entity._async_update_device_name())

        info = entity._attr_device_info
        assert info.name == "Kitchen bot"
        assert info.connections == {("mac", "aa:bb:cc:dd:ee:ff")}
        assert info.model == "i755840"

    def test_a_prime_robot(self, monkeypatch):
        cls = self._dataclass_device_info(monkeypatch)
        config_entry = make_entry()
        config_entry.title = "Robbie"
        config_entry.runtime_data.prime_serial_info = SimpleNamespace(
            serial_number=None, sku="V185020", family=None
        )
        config_entry.runtime_data.prime_status_coordinator = None

        entity = IRobotEntity(None, "0123456789ABCDEF", config_entry)

        assert isinstance(entity._attr_device_info, cls)
        assert entity._attr_device_info.name == "Robbie"
        assert entity._attr_device_info.model == "V185020"


class TestPrimeTwinsGetTheClassicId:
    """4.8-5: a new registration of a Prime entity with a Classic twin
    gets the Classic id; the unique id stays."""

    @pytest.mark.parametrize("key", sorted(__import__(
        "custom_components.roomba_plus.const", fromlist=["NEUTRAL_PRIME_KEYS"]
    ).NEUTRAL_PRIME_KEYS))
    def test_the_twins(self, key):
        from custom_components.roomba_plus.const import neutral_object_id

        assert neutral_object_id(key) == key.removeprefix("prime_")

    def test_other_prime_ids_keep_the_prefix(self):
        from custom_components.roomba_plus.const import neutral_object_id

        assert neutral_object_id("prime_suction_level") == "prime_suction_level"
        assert neutral_object_id("phase") == "phase"

    def test_the_phase_sensor_and_the_calendar(self):
        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar
        from custom_components.roomba_plus.sensor_prime import PrimePhaseSensor

        entry = make_entry()
        phase = PrimePhaseSensor("0123456789ABCDEF", entry)
        assert phase.unique_id == "roomba_plus_0123456789ABCDEF_prime_phase"
        assert phase.suggested_object_id == "phase"
        assert PrimeScheduleCalendar("0123456789ABCDEF", entry).suggested_object_id == "schedule"

    def test_the_child_lock_switch(self):
        from custom_components.roomba_plus.switch import (
            PRIME_SETTING_SWITCHES,
            PrimeSettingSwitch,
        )

        description = next(d for d in PRIME_SETTING_SWITCHES if d.key == "prime_child_lock")
        switch = PrimeSettingSwitch("B", MagicMock(), description)
        assert switch.suggested_object_id == "child_lock"
        assert switch.unique_id == "roomba_plus_B_prime_child_lock"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [
    "classic_i7_plain_dock_recharge_bin_full.json",
    "prime_combo_416_app_padwash_mid_mission.json",
])
async def test_every_entity_can_be_managed(
    hass, monkeypatch, enable_custom_integrations, name,
):
    """Without a unique id Home Assistant shows an entity and lets nobody
    rename, hide or move it."""
    from homeassistant.helpers import entity_platform

    from tests.entity_values import PRIME_SKUS, enable_every_entity, load_recording
    from tests.replay import PrimeReplay, Replay

    recording = load_recording(name)
    enable_every_entity(monkeypatch)
    platforms = ("binary_sensor", "button", "calendar", "device_tracker", "event", "image",
                 "select", "sensor", "switch", "todo", "vacuum")
    if recording["robot"]["generation"] == "prime":
        robot = PrimeReplay(hass, monkeypatch)
        await robot.setup_from(
            recording, sku=PRIME_SKUS[recording["robot"]["sku_prefix"].lower()], platforms=platforms)
    else:
        robot = Replay(hass, monkeypatch)
        await robot.setup_from(recording, platforms=platforms)
    entities = [entity for platform in entity_platform.async_get_platforms(hass, "roomba_plus")
                for entity in platform.entities.values()]
    without = [type(entity).__name__ for entity in entities if not entity.unique_id]
    await robot.unload()
    assert len(entities) > 100
    assert without == []
