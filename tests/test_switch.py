"""Tests for the switch platform (coverage bug-hunt — was 0% covered).

Covers the three config switches and especially their INVERTED logic:
EdgeClean and AlwaysFinish both negate the underlying robot preference
(openOnly / binPause), which is the most bug-prone part. Also covers
async_setup_entry gating (which switches appear for which robots) and the
turn_on/turn_off → set_preference command mapping.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import robot_mock

from custom_components.roomba_plus.switch import (
    EdgeCleanSwitch,
    AlwaysFinishSwitch,
    ScheduleHoldSwitch,
    ChildLockSwitch,
    EcoChargeSwitch,
    GentleModeSwitch,
    PrimeCarpetBoostSwitch,
    async_setup_entry,
)
from types import SimpleNamespace
from custom_components.roomba_plus import switch as sw
import datetime as _dt
from custom_components.roomba_plus import sensor_helpers as sh


def _make(cls, state):
    """Build a switch instance bypassing __init__, with vacuum_state set."""
    roomba = robot_mock()
    # THE ROBOT CLIENT IS ASYNC SINCE roombapy 2.x. A MagicMock answers a
    # coroutine call with a MagicMock, which cannot be awaited -- so these
    # have to be AsyncMock or every test that sends a command fails on the
    # await rather than on what it is testing.
    for _coro in ("send_command", "set_preference", "connect", "disconnect"):
        setattr(roomba, _coro, AsyncMock())
    roomba.master_state = {"state": {"reported": state}}
    s = cls.__new__(cls)
    s.vacuum = roomba
    s.vacuum_state = state
    s._blid = "test_blid"
    s.hass = MagicMock()
    s.hass.async_add_executor_job = AsyncMock()
    return s


# ── EdgeCleanSwitch: ON when openOnly is False (inverted) ────────────────────

class TestEdgeCleanSwitch:
    def test_on_when_openonly_false(self):
        s = _make(EdgeCleanSwitch, {"openOnly": False})
        assert s.is_on is True

    def test_off_when_openonly_true(self):
        s = _make(EdgeCleanSwitch, {"openOnly": True})
        assert s.is_on is False

    def test_default_on_when_key_missing(self):
        # .get("openOnly", False) → not False → True (edge clean on by default)
        s = _make(EdgeCleanSwitch, {})
        assert s.is_on is True

    @pytest.mark.asyncio
    async def test_turn_on_sends_openonly_false(self):
        s = _make(EdgeCleanSwitch, {"openOnly": True})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("openOnly", False
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_openonly_true(self):
        s = _make(EdgeCleanSwitch, {"openOnly": False})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("openOnly", True
        )

    def test_new_state_filter(self):
        s = _make(EdgeCleanSwitch, {})
        assert s.new_state_filter({"openOnly": True}) is True
        assert s.new_state_filter({"other": 1}) is False


# ── AlwaysFinishSwitch: ON when binPause is False (inverted) ─────────────────

class TestAlwaysFinishSwitch:
    def test_on_when_binpause_false(self):
        s = _make(AlwaysFinishSwitch, {"binPause": False})
        assert s.is_on is True

    def test_off_when_binpause_true(self):
        s = _make(AlwaysFinishSwitch, {"binPause": True})
        assert s.is_on is False

    def test_default_off_when_key_missing(self):
        # .get("binPause", True) → not True → False (pause by default)
        s = _make(AlwaysFinishSwitch, {})
        assert s.is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_sends_binpause_false(self):
        s = _make(AlwaysFinishSwitch, {"binPause": True})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("binPause", False
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_binpause_true(self):
        s = _make(AlwaysFinishSwitch, {"binPause": False})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("binPause", True
        )


# ── ScheduleHoldSwitch: ON when schedHold is True (NOT inverted) ─────────────

class TestScheduleHoldSwitch:
    def test_on_when_schedhold_true(self):
        s = _make(ScheduleHoldSwitch, {"schedHold": True})
        assert s.is_on is True

    def test_off_when_schedhold_false(self):
        s = _make(ScheduleHoldSwitch, {"schedHold": False})
        assert s.is_on is False

    def test_default_off_when_key_missing(self):
        s = _make(ScheduleHoldSwitch, {})
        assert s.is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_sends_schedhold_true(self):
        s = _make(ScheduleHoldSwitch, {"schedHold": False})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("schedHold", True
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_schedhold_false(self):
        s = _make(ScheduleHoldSwitch, {"schedHold": True})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("schedHold", False
        )


# ── ChildLockSwitch: ON when childLock is True (NOT inverted) ────────────────

class TestChildLockSwitch:
    def test_on_when_childlock_true(self):
        s = _make(ChildLockSwitch, {"childLock": True})
        assert s.is_on is True

    def test_off_when_childlock_false(self):
        s = _make(ChildLockSwitch, {"childLock": False})
        assert s.is_on is False

    def test_default_off_when_key_missing(self):
        s = _make(ChildLockSwitch, {})
        assert s.is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_sends_childlock_true(self):
        s = _make(ChildLockSwitch, {"childLock": False})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("childLock", True
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_childlock_false(self):
        s = _make(ChildLockSwitch, {"childLock": True})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("childLock", False
        )


# ── EcoChargeSwitch: ON when ecoCharge is True (NOT inverted) ────────────────

class TestEcoChargeSwitch:
    def test_on_when_ecocharge_true(self):
        s = _make(EcoChargeSwitch, {"ecoCharge": True})
        assert s.is_on is True

    def test_off_when_ecocharge_false(self):
        s = _make(EcoChargeSwitch, {"ecoCharge": False})
        assert s.is_on is False

    def test_default_off_when_key_missing(self):
        s = _make(EcoChargeSwitch, {})
        assert s.is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_sends_ecocharge_true(self):
        s = _make(EcoChargeSwitch, {"ecoCharge": False})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("ecoCharge", True
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_ecocharge_false(self):
        s = _make(EcoChargeSwitch, {"ecoCharge": True})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("ecoCharge", False
        )


# ── GentleModeSwitch: ON when gentle is True (NOT inverted) ─────────────────
# v3.4.3 GENTLE-MODE

class TestGentleModeSwitch:
    def test_on_when_gentle_true(self):
        s = _make(GentleModeSwitch, {"gentle": True})
        assert s.is_on is True

    def test_off_when_gentle_false(self):
        s = _make(GentleModeSwitch, {"gentle": False})
        assert s.is_on is False

    def test_default_off_when_key_missing(self):
        s = _make(GentleModeSwitch, {})
        assert s.is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_sends_gentle_true(self):
        s = _make(GentleModeSwitch, {"gentle": False})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with("gentle", True
        )

    @pytest.mark.asyncio
    async def test_turn_off_sends_gentle_false(self):
        s = _make(GentleModeSwitch, {"gentle": True})
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with("gentle", False
        )

    def test_new_state_filter_true_when_gentle_present(self):
        s = _make(GentleModeSwitch, {"gentle": True})
        assert s.new_state_filter({"gentle": False}) is True

    def test_new_state_filter_false_when_gentle_absent(self):
        s = _make(GentleModeSwitch, {"gentle": True})
        assert s.new_state_filter({"ecoCharge": False}) is False


# ── async_setup_entry: gating by capability key presence ────────────────────

class TestSwitchSetupGating:
    def _setup(self, reported_state):
        roomba = robot_mock()
        roomba.master_state = {"state": {"reported": reported_state}}
        entry = MagicMock()
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "blid123"
        added: list = []

        def _add(entities):
            added.extend(entities)

        hass = MagicMock()
        # Stub IRobotEntity.__init__ so the switch constructors don't try to
        # build DeviceInfo / read robot_unique_id from a MagicMock.
        with patch("custom_components.roomba_plus.switch.IRobotEntity.__init__",
                   return_value=None), \
             patch("custom_components.roomba_plus.entity.IRobotEntity.robot_unique_id",
                   new_callable=lambda: property(lambda self: "uid")):
            import asyncio
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, entry, _add)
            )
        return added

    def test_no_switches_when_no_keys(self):
        added = self._setup({})
        assert added == []

    def test_only_edge_clean_when_openonly_present(self):
        added = self._setup({"openOnly": False})
        assert len(added) == 1
        assert isinstance(added[0], EdgeCleanSwitch)

    def test_all_six_when_all_keys_present(self):
        added = self._setup({
            "openOnly": False,
            "binPause": True,
            "schedHold": False,
            "childLock": False,
            "ecoCharge": False,
            "gentle": False,
        })
        types = {type(e) for e in added}
        assert types == {
            EdgeCleanSwitch,
            AlwaysFinishSwitch,
            ScheduleHoldSwitch,
            ChildLockSwitch,
            EcoChargeSwitch,
            GentleModeSwitch,
        }

    def test_clean_base_model_gets_always_finish(self):
        added = self._setup({"binPause": True})
        assert len(added) == 1
        assert isinstance(added[0], AlwaysFinishSwitch)

    def test_only_child_lock_when_childlock_present(self):
        added = self._setup({"childLock": True})
        assert len(added) == 1
        assert isinstance(added[0], ChildLockSwitch)

    def test_only_eco_charge_when_ecocharge_present(self):
        added = self._setup({"ecoCharge": False})
        assert len(added) == 1
        assert isinstance(added[0], EcoChargeSwitch)

    def test_only_gentle_mode_when_gentle_present(self):
        added = self._setup({"gentle": False})
        assert len(added) == 1
        assert isinstance(added[0], GentleModeSwitch)


class TestPrimeCarpetBoostSwitch:
    """PrimeCarpetBoostSwitch: reads/writes RobotSettings.carpet_boost
    via the named shadow "rw-settings" -- a genuinely different data
    source and write mechanism from every other switch in this file
    (those all use roomba.set_preference() over local MQTT)."""

    def _make(self, rw_settings: dict | None) -> "PrimeCarpetBoostSwitch":
        from custom_components.roomba_plus.switch import PrimeCarpetBoostSwitch

        config_entry = MagicMock()
        config_entry.runtime_data.prime_status_coordinator.data = (
            {"rw-settings": rw_settings} if rw_settings is not None else None
        )
        config_entry.runtime_data.prime_robot = MagicMock()
        config_entry.runtime_data.prime_robot.set_setting = AsyncMock()
        with patch(
            "custom_components.roomba_plus.switch.IRobotEntity.__init__", return_value=None
        ), patch(
            "custom_components.roomba_plus.entity.IRobotEntity.robot_unique_id",
            new_callable=lambda: property(lambda self: "uid"),
        ):
            switch = PrimeCarpetBoostSwitch("BLID123", config_entry)
        switch._config_entry = config_entry
        return switch

    def test_is_on_reflects_real_captured_value(self):
        switch = self._make({"carpetBoost": True})
        assert switch.is_on is True

    def test_is_on_none_when_no_coordinator_data_yet(self):
        switch = self._make(None)
        assert switch.is_on is None

    @pytest.mark.asyncio
    async def test_turn_on_calls_set_setting_with_carpet_boost_true(self):
        switch = self._make({"carpetBoost": False})
        await switch.async_turn_on()
        switch._prime_robot.set_setting.assert_awaited_once_with("carpetBoost", True)

    @pytest.mark.asyncio
    async def test_turn_off_calls_set_setting_with_carpet_boost_false(self):
        switch = self._make({"carpetBoost": True})
        await switch.async_turn_off()
        switch._prime_robot.set_setting.assert_awaited_once_with("carpetBoost", False)


class TestPrimeCarpetBoostSwitchDeviceInfo:
    """End-to-end confirmation that config_entry actually flows through
    to IRobotEntity.__init__ for a real Prime entity class -- the
    other PrimeCarpetBoostSwitch tests above patch __init__ away
    entirely, which would not have caught a regression in this
    specific wiring (config_entry now passed to the base __init__,
    not just stored separately afterward)."""

    def test_device_info_uses_config_entry_title_and_serial_info(self):
        from roombapy_prime.models import RobotSerialInfo
        from custom_components.roomba_plus.switch import PrimeCarpetBoostSwitch

        config_entry = MagicMock()
        config_entry.title = "Bogdana"
        config_entry.runtime_data.prime_serial_info = RobotSerialInfo(
            serial_number="SN1", sku="G185020",
        )
        config_entry.runtime_data.prime_status_coordinator.data = {
            "rw-software": {"softwareVer": "p25-405+9.3.7"},
        }

        switch = PrimeCarpetBoostSwitch("BLID123", config_entry)

        assert switch._attr_device_info["name"] == "Bogdana"
        assert switch._attr_device_info["model"] == "G185020"
        assert switch._attr_device_info["serial_number"] == "SN1"
        assert switch._attr_device_info["sw_version"] == "p25-405+9.3.7"


class TestPrimeSwitchSetupCapabilityGating:
    """NEW (this session) -- PrimeCarpetBoostSwitch is now capability-
    gated on cap.carpetBoost. See get_prime_capability_flags()'s own
    docstring for the "None means unknown, only explicit 0 means
    absent" contract."""

    def _entry(self, cap: dict | None):
        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.prime_coordinator import PrimeStatusCoordinator

        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "BLID123"
        entry.runtime_data.prime_status_coordinator.data = (
            {PrimeStatusCoordinator.CLASSIC_SHADOW_KEY: {"cap": cap}} if cap is not None else None
        )
        return entry

    @pytest.mark.asyncio
    async def test_excluded_when_carpet_boost_is_zero(self):
        """REWORDED (this session): asserts on carpet boost specifically
        rather than on an empty list.

        The Prime branch now also creates setting switches -- child lock,
        eco charging, two-pass, extra suction -- so "nothing was added"
        stopped meaning "carpet boost was excluded". It fired the moment
        those arrived, which is the count assertion doing its job."""
        entry = self._entry({"carpetBoost": 0})
        added: list = []
        await async_setup_entry(MagicMock(), entry, lambda e: added.extend(e))
        assert not any(isinstance(e, PrimeCarpetBoostSwitch) for e in added)

    @pytest.mark.asyncio
    async def test_included_when_carpet_boost_is_nonzero(self):
        entry = self._entry({"carpetBoost": 3})
        added: list = []
        await async_setup_entry(MagicMock(), entry, lambda e: added.extend(e))
        assert any(isinstance(e, PrimeCarpetBoostSwitch) for e in added)

    @pytest.mark.asyncio
    async def test_included_when_capability_unknown(self):
        """Fail-open default -- no coordinator data yet."""
        entry = self._entry(None)
        added: list = []
        await async_setup_entry(MagicMock(), entry, lambda e: added.extend(e))
        # Fail-open: unknown capabilities must not cost the user their
        # switches. Both carpet boost and the setting switches appear.
        assert any(isinstance(e, PrimeCarpetBoostSwitch) for e in added)
        assert len(added) > 1


class TestPrimeSettingSwitches:
    """Four rw-settings booleans, exposed as switches.

    All four are recorded in the write-path test status as write ✅ /
    read-back ✅ -- the robot echoed the new value, which is the proof
    that it accepted it. childLock additionally has a confirmed physical
    effect: the robot announced it audibly.

    Built from one description-driven class rather than four copies of
    PrimeCarpetBoostSwitch, so the shadow name and read path exist in one
    place."""

    def _descriptions(self):
        from custom_components.roomba_plus.switch import PRIME_SETTING_SWITCHES

        return PRIME_SETTING_SWITCHES

    def test_only_settings_with_their_own_write_command_are_present(self):
        """An exact set, not a minimum, so that adding one is a
        deliberate act with a reason attached.

        padDryAllowed joined the four in a20, as the only AutoWash field
        with its own `SetPadDryAllowCommand` in app 2.2.4 -- the rest
        appeared to travel as a bundle, and writing one field of a
        bundle alone is how schedHold behaves: accepted, ignored.

        padWashAllowed joined after app 3.0.0 inverted that reading. Its
        settings handler writes 24 keys INDIVIDUALLY and padWashAllowed
        is among them, while padDryAllowed is not -- the field this
        project withheld turned out to be the writable one, and the
        field it shipped is the exception that needs its own command.

        @chairstacker asked for these controls in issue #46. Five
        shipped as selects in a33; this is the sixth."""
        assert {d.wire_key for d in self._descriptions()} == {
            "childLock", "ecoCharge", "noAutoPasses", "vacHigh",
            "padDryAllowed", "padWashAllowed",
        }

    def test_the_autowash_settings_are_selects_not_switches(self):
        """These were once withheld entirely, on the reading that app
        2.2.4 wrote them as a ten-boolean bundle whose grouping was not
        statically readable.

        App 3.0.0 settled it the other way: its settings handler writes
        24 keys individually. Five of the six became SELECTS in a33 —
        they carry values, not flags — and `padWashAllowed` is the sixth
        and is a switch.

        This test used to assert all six stayed out. It kept passing
        after five of them shipped, because they shipped as selects and
        it only looked at switches.
        """
        offered = {d.wire_key for d in self._descriptions()}

        # A flag, and now offered.
        assert "padWashAllowed" in offered

        # Values, so they belong in select_prime rather than here.
        for valued in ("padDryDur", "pwAreaInterval", "pwTimeInterval",
                       "pwReturn", "autoevacFreq"):
            assert valued not in offered

    def test_the_five_valued_settings_exist_somewhere(self):
        """The guard the old test could not give: asserting they are not
        switches says nothing about whether they exist at all."""
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        keys = {d.wire_key for d in PRIME_SELECTS}

        for valued in ("padDryDur", "pwAreaInterval", "pwTimeInterval",
                       "pwReturn", "autoevacFreq"):
            assert valued in keys

    def test_sched_hold_is_absent(self):
        """THE exclusion that matters. schedHold writes and reads back
        successfully and the robot ignores it entirely -- confirmed in
        the field. A switch the robot accepts and does nothing about is
        worse than no switch, because the UI would state something
        false."""
        assert "schedHold" not in {d.wire_key for d in self._descriptions()}

    def test_every_model_attribute_exists_on_RobotSettings(self):
        """The wire key and the read-back attribute differ, and assuming
        they match has produced false "field missing" reports in this
        project before -- swScrub/scrub, langs2/languages_raw. A typo
        here would make the switch permanently unavailable."""
        import dataclasses

        from roombapy_prime.models import RobotSettings

        fields = {f.name for f in dataclasses.fields(RobotSettings)}
        for description in self._descriptions():
            assert description.model_attr in fields, description.key

    def test_entity_id_slugs_are_locale_independent(self):
        """has_entity_name plus translation_key otherwise makes HA derive
        the entity_id from the TRANSLATED name."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import neutral_object_id
        from custom_components.roomba_plus.switch import PrimeSettingSwitch

        for description in self._descriptions():
            switch = PrimeSettingSwitch("B", MagicMock(), description)
            # 4.8-5: child lock and eco charge get the Classic ids.
            assert switch.suggested_object_id == neutral_object_id(description.key)

    def test_an_unread_setting_is_unavailable_not_off(self):
        """Rendering unknown as off would have someone believe child lock
        was disabled when it was on -- and toggling it would then write a
        value that was already set."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.switch import PrimeSettingSwitch

        switch = object.__new__(PrimeSettingSwitch)
        switch.entity_description = self._descriptions()[0]
        entry = MagicMock()
        entry.runtime_data.prime_status_coordinator = None
        switch._config_entry = entry

        assert switch.is_on is None

    def test_every_switch_is_translated_in_every_locale(self):
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        for locale_file in sorted((base / "translations").glob("*.json")):
            switches = json.loads(locale_file.read_text(encoding="utf-8"))["entity"]["switch"]
            for description in self._descriptions():
                assert description.translation_key in switches, (
                    f"{locale_file.name}: {description.translation_key}"
                )


class TestNoPadWetnessControlIsOffered:
    """Deliberately absent, and the reason is not the obvious one.

    The first reason given was that the robot picks which of the three
    pad categories applies, so a control would have to guess. An APK
    pass disproved that: the app reads the whole map, changes one entry
    and writes all three back -- the same read-modify-write shape as
    set_virtual_wall. Guessing was never required.

    The real blocker came from the deserializer side. MoppingAsset-
    Constants holds SEPARATE wetness tables:

        kPadWetnessMap      / kReversePadWetnessMap
        kPadPlateWetnessMap / kReversePadPlateWetnessMap

    with their own schema constants (kPadWetness,
    kPadWetnessPadPlateFieldName, kPadPlateWetnessLevel). A `1` under
    `disposable` may not mean what a `1` under `padPlate` means, and a
    control writing one level across all three would be wrong for at
    least one -- silently, because the robot accepts it.

    The tables are BSS constants, so their contents cannot be read
    statically. What settles it is an rw-settings capture with
    padWetness populated, which the shadow dump added in this release
    will produce from the next mopping-robot download."""

    def test_no_pad_wetness_switch(self):
        from custom_components.roomba_plus.switch import PRIME_SETTING_SWITCHES

        keys = {d.wire_key for d in PRIME_SETTING_SWITCHES}

        assert "padWetness" not in keys

    def test_no_pad_wetness_select(self):
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        keys = {d.wire_key for d in PRIME_SELECTS}

        assert "padWetness" not in keys

    def test_nothing_writes_the_field(self):
        """Stronger than checking the entity lists: a service or a
        coordinator could write it without an entity existing."""
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        for source_file in root.glob("*.py"):
            source = source_file.read_text(encoding="utf-8")
            # The Classic select writes disposable/reusable through its
            # own path and predates all of this; it is not the Prime
            # set_setting route this guards.
            assert not re.search(
                r'set_setting\(\s*["\']padWetness', source
            ), source_file.name


class TestSettingSwitchesGateOnTheDockToo:
    """`padDryAllowed` had no capability gate at all, so a robot on a
    plain charge dock was offered a pad-drying setting for a dock that
    cannot dry.

    The vendor's own gate table puts pad drying under `dock.cap.pd` — a
    DOCK property. Every description could only name a ROBOT capability
    until now, and `dock_cap` was already being fetched at the call site
    and thrown away into `_dock_cap`.
    """

    @staticmethod
    def _description(**kwargs):
        from custom_components.roomba_plus.switch import PrimeSettingSwitchDescription

        base = {
            "key": "x",
            "wire_key": "x",
            "model_attr": "x",
        }
        return PrimeSettingSwitchDescription(**{**base, **kwargs})

    def test_an_explicit_zero_on_the_dock_withholds_the_switch(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.switch import _capability_permits

        description = self._description(dock_cap_attr="pad_dry")
        dock_cap = SimpleNamespace(pad_dry=0)

        assert not _capability_permits(description, None, dock_cap)

    def test_unknown_still_means_offer(self):
        """The contract this project already had: None is not absent.
        A robot that has not reported its dock yet keeps the switch."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.switch import _capability_permits

        description = self._description(dock_cap_attr="pad_dry")

        assert _capability_permits(description, None, None)
        assert _capability_permits(description, None, SimpleNamespace())

    def test_a_capable_dock_gets_the_switch(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.switch import _capability_permits

        description = self._description(dock_cap_attr="pad_dry")

        assert _capability_permits(description, None, SimpleNamespace(pad_dry=1))

    def test_the_robot_gate_still_applies(self):
        """Both objects are consulted; neither replaces the other."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.switch import _capability_permits

        description = self._description(cap_attr="multi_pass")

        assert not _capability_permits(description, SimpleNamespace(multi_pass=0), None)
        assert _capability_permits(description, SimpleNamespace(multi_pass=2), None)

    def test_pad_dry_allowed_is_the_one_that_gained_a_gate(self):
        from custom_components.roomba_plus.switch import PRIME_SETTING_SWITCHES

        by_key = {d.key: d for d in PRIME_SETTING_SWITCHES}

        assert by_key["prime_pad_dry_allowed"].dock_cap_attr == "pad_dry"


class TestSettingSwitchesFollowKeyPresenceToo:
    """`available` on a setting switch is `is_on is not None`, so a
    switch whose key the robot does not report is created and then
    permanently unavailable.

    @ratpic83's `prime_vac_high` has been in that state since setup:
    `cap.suctionLvl` is 4 so the capability gate passes, and `vacHigh`
    is simply not among his rw-settings keys.

    The selects have used key presence since the six #46 controls.
    @utkjmitch's robot is why: `cap.autoevac` 1 with no `autoevacFreq`
    key. A capability says what the hardware can do; the key set says
    what this robot lets you configure.
    """

    @staticmethod
    def _created(keys):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus import switch
        from custom_components.roomba_plus.models import ConnectionType

        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "BLID123"
        made: list = []

        with patch.object(
            switch, "_settings_keys", return_value=keys
        ), patch.object(
            switch, "get_prime_capability_flags",
            return_value=(SimpleNamespace(suction_lvl=4, carpet_boost=3,
                                          multi_pass=1), None),
            create=True,
        ):
            try:
                asyncio.run(
                    switch.async_setup_entry(
                        MagicMock(), entry, lambda e: made.extend(e)
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        return {type(e).__name__ for e in made}

    def test_an_unreported_key_produces_no_switch(self):
        import inspect

        from custom_components.roomba_plus import switch

        source = inspect.getsource(switch)

        assert "description.wire_key in present" in source

    def test_an_unknown_key_set_still_offers_everything(self):
        """`None` means the shadow has not arrived. Fail open — the same
        contract the capability gate uses."""
        import inspect

        from custom_components.roomba_plus import switch

        source = inspect.getsource(switch)

        assert "present is None or description.wire_key in present" in source

    def test_quiet_hours_is_exempt(self):
        """It is a household setting with no rw-settings key at all, so
        a key-presence rule would withhold the one place a user can turn
        DND off."""
        import inspect

        from custom_components.roomba_plus import switch

        source = inspect.getsource(switch)
        idx = source.find("PrimeQuietHoursSwitch(data.blid")
        assert idx > 0
        assert "NOT CAPABILITY-GATED" in source[max(0, idx - 400):idx]


class TestPrimePadDrySwitch:
    """@chairstacker: the start/stop pad-dry buttons only ever appear
    together, and a switch is "one activity/log entry" he can show as a
    single colour-coded tile.

    The condition that usually blocks turning a button pair into a
    switch is met here: the dock reports PAD_DRY_IN_PROGRESS, so the
    switch shows what the dock is DOING rather than remembering what
    was last pressed.
    """

    @staticmethod
    def _switch(dock_state=None, has_dock=True):
        from unittest.mock import AsyncMock, MagicMock, patch

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        entry = MagicMock()
        coordinator = entry.runtime_data.prime_status_coordinator
        if has_dock:
            coordinator.data = {
                # `pdState` -- the field the switch reads. This helper
                # set `state` and the tests passed, because the code
                # read `state` too. Both were wrong the same way, which
                # is how a switch that could never be on shipped green.
                "ro-currentstate": {"dock": {"pdState": dock_state}}
            }
        else:
            coordinator.data = {"ro-currentstate": {}}
        coordinator.async_request_refresh = AsyncMock()
        entry.runtime_data.prime_robot.send_simple_command = AsyncMock()

        with patch.object(
            PrimePadDrySwitch, "robot_unique_id", "BLID1"
        ), patch(
            "custom_components.roomba_plus.switch.IRobotEntity.__init__",
            return_value=None,
        ):
            sw = PrimePadDrySwitch("BLID1", entry)
        sw._config_entry = entry
        return sw

    def test_it_is_on_while_the_dock_is_drying(self):
        from roombapy_prime.models.robot_info import DockState

        sw = self._switch(dock_state=int(DockState.PAD_DRY_IN_PROGRESS))

        assert sw.is_on is True

    def test_it_is_off_in_another_dock_state(self):
        sw = self._switch(dock_state=701)  # PAD_DRY_OKAY: idle

        assert sw.is_on is False

    def test_no_dock_report_is_unknown_not_off(self):
        """"Off" for a dock that might be running is a lie; unknown is
        the honest answer."""
        sw = self._switch(has_dock=False)

        assert sw.is_on is None

    @pytest.mark.asyncio
    async def test_turning_on_sends_drypad(self):
        sw = self._switch()

        await sw.async_turn_on()

        robot = sw._config_entry.runtime_data.prime_robot
        sw._config_entry.runtime_data.prime_rest = robot
        robot.send_simple_command.assert_awaited_once_with("drypad")

    @pytest.mark.asyncio
    async def test_a_dry_that_never_reached_irobot_is_an_error(self):
        """The switch threw the broker's answer away: a dry that was never
        delivered looked like one the dock ignored (E5)."""
        from homeassistant.exceptions import HomeAssistantError

        sw = self._switch()
        sw._config_entry.runtime_data.prime_robot.send_simple_command.return_value = False

        with pytest.raises(HomeAssistantError):
            await sw.async_turn_on()

    @pytest.mark.asyncio
    async def test_turning_off_sends_stoppaddry(self):
        """The iRobot app greys out dock controls once a task begins,
        so it cannot stop a drying cycle. That divergence predates this
        switch and is deliberate."""
        sw = self._switch()

        await sw.async_turn_off()

        robot = sw._config_entry.runtime_data.prime_robot
        sw._config_entry.runtime_data.prime_rest = robot
        robot.send_simple_command.assert_awaited_once_with("stoppaddry")


class TestPadDrySwitchDoesNotAskAPushCoordinatorToRefresh:
    """@chairstacker (#71): every press returned "Failed to perform the
    action switch/turn_on. Update method not implemented".

    The message came from the refresh request after the send, not from
    the send. `PrimeStatusCoordinator` is push-driven and has no
    `_async_update_data`, so `async_request_refresh()` falls through to
    Home Assistant's default and raises.

    The command had already gone out and the dock had already acted.
    The switch reported failure for work that succeeded — which is the
    worst shape a failure can take, because it invites pressing again.
    """

    @staticmethod
    def _switch():
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        sw = PrimePadDrySwitch.__new__(PrimePadDrySwitch)
        entry = MagicMock()
        robot = MagicMock()
        robot.send_simple_command = AsyncMock()
        entry.runtime_data.prime_robot = robot

        coordinator = MagicMock()
        coordinator.async_request_refresh = AsyncMock(
            side_effect=NotImplementedError("Update method not implemented")
        )
        entry.runtime_data.prime_status_coordinator = coordinator
        sw._config_entry = entry
        return sw, robot, coordinator

    @pytest.mark.asyncio
    async def test_turning_on_does_not_raise(self):
        sw, robot, _ = self._switch()

        await sw.async_turn_on()

        robot.send_simple_command.assert_awaited_once_with("drypad")

    @pytest.mark.asyncio
    async def test_turning_off_does_not_raise(self):
        sw, robot, _ = self._switch()

        await sw.async_turn_off()

        robot.send_simple_command.assert_awaited_once_with("stoppaddry")

    @pytest.mark.asyncio
    async def test_the_coordinator_is_left_alone(self):
        """A push coordinator has nothing to be asked for. The dock
        sends its state and the subscription writes it."""
        sw, _, coordinator = self._switch()

        await sw.async_turn_on()

        coordinator.async_request_refresh.assert_not_awaited()

    def test_no_entity_asks_this_coordinator_to_refresh(self):
        """A GUARD FOR THE CLASS. Any caller of
        `prime_status_coordinator.async_request_refresh()` raises the
        same way, and the failure surfaces as a broken action rather
        than as anything pointing at the coordinator.
        """
        import pathlib
        import re

        offenders = []
        for path in pathlib.Path("custom_components/roomba_plus").glob("*.py"):
            text = path.read_text()
            for match in re.finditer(
                r"prime_status_coordinator[\s\S]{0,200}?async_request_refresh",
                text,
            ):
                offenders.append(f"{path.name}: {match.group()[:40]}")

        assert not offenders, (
            f"PrimeStatusCoordinator is push-driven and has no "
            f"_async_update_data -- refreshing it raises: {offenders}"
        )


class TestPadDrySwitchReadsTheRightDockField:
    """@chairstacker (#71): the switch behaved as a momentary one — on
    briefly, then off, and turning it off did nothing.

    The dock reports three status fields in separate numeric bands:
    `state` for the dock itself (301 = DOCK_READY), `pw_state` for pad
    washing (601), `pd_state` for pad drying (701 = PAD_DRY_OKAY).

    `PAD_DRY_IN_PROGRESS` is 702 — a 700-band value, so it can only
    appear in `pd_state`. Reading `state` for it meant `is_on` was never
    true whatever the dock was doing: Home Assistant showed the switch
    on until the next state write, then it read 301 and reported off.

    The pad-dry status sensor beside it read `pd_state` correctly all
    along, which is why his screenshot showed "Pad dry in progress"
    while the switch showed off.
    """

    @staticmethod
    def _switch(dock_state=None, pd_state=None):
        """Raw shadow JSON, because that is what the switch parses."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        sw = PrimePadDrySwitch.__new__(PrimePadDrySwitch)
        entry = MagicMock()
        coordinator = MagicMock()
        coordinator.data = {
            "ro-currentstate": {
                "dock": {
                    "state": int(dock_state) if dock_state is not None else None,
                    "pdState": int(pd_state) if pd_state is not None else None,
                }
            }
        }
        entry.runtime_data.prime_status_coordinator = coordinator
        sw._config_entry = entry
        return sw, None

    def test_drying_in_pd_state_turns_it_on(self):
        from roombapy_prime.models.robot_info import DockState

        sw, _ = self._switch(
            dock_state=DockState.DOCK_READY,
            pd_state=DockState.PAD_DRY_IN_PROGRESS,
        )

        assert sw.is_on is True

    def test_an_idle_dock_is_off(self):
        from roombapy_prime.models.robot_info import DockState

        sw, _ = self._switch(
            dock_state=DockState.DOCK_READY,
            pd_state=DockState.PAD_DRY_OKAY,
        )

        assert sw.is_on is False

    def test_the_dock_state_field_is_not_consulted(self):
        """The regression itself: 702 in `state` is impossible, and
        reading it there is what made this a momentary switch."""
        from roombapy_prime.models.robot_info import DockState

        sw, _ = self._switch(
            dock_state=DockState.PAD_DRY_IN_PROGRESS,
            pd_state=DockState.PAD_DRY_OKAY,
        )

        assert sw.is_on is False, "pd_state decides, not state"


class TestOnlyKeysTheRobotAcceptsAreWritten:
    """Which preference keys land, measured on the wire.

    @AlakazipLabs wrote each one alone on a docked i3 (daredevil 2.6.0)
    and watched for the echo. Three are dropped in silence -- the write
    returns, nothing comes back, the switch snaps to its old value and
    no error appears anywhere:

        vacHigh, carpetBoost   accepted only as a pair with their
                               partner (fixed in 4.2)
        noPP                   dropped alone; no partner known

    `noPP` is not written anywhere in this integration, and this test
    is what keeps it that way. A switch for it would look entirely
    reasonable to write and would do nothing.

    n=1 robot, one firmware line. If another robot accepts these, this
    test is the place to record that -- with the capture that shows it.
    """

    #: Keys this robot ignored as single writes.
    _DROPPED_ALONE = ("vacHigh", "carpetBoost", "noPP")

    def test_none_of_them_is_written_as_a_single_key(self) -> None:
        import pathlib
        import re

        component = (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "roomba_plus"
        )
        offenders: list[str] = []
        for path in sorted(component.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for key in self._DROPPED_ALONE:
                if re.search(rf'set_preference\(\s*["\']{key}["\']', text):
                    offenders.append(f"{path.name}: {key}")

        assert not offenders, (
            "this robot drops these when they arrive alone, without an "
            f"error of any kind: {offenders}"
        )

    def test_every_switch_built_here_writes_an_accepted_key(self) -> None:
        """The other direction: each switch below is one of the five
        confirmed to echo on a single write."""
        import inspect

        from custom_components.roomba_plus import switch as switch_mod

        source = inspect.getsource(switch_mod)
        accepted = ("binPause", "openOnly", "ecoCharge", "schedHold", "childLock")

        for key in accepted:
            assert f'"{key}"' in source, f"{key} is no longer wired up"


class TestGentleModeAnswersToTwoNames:
    """The switch appeared only when a robot reported `gentle`.

    S9+ robots advertise the feature in their capabilities (`cap.gentle:
    1`) and carry it in state as **`gentleMode`**, so the switch was
    never created for them at all -- on a robot that supports it
    (@ScenicSystemsLLC, two S9+ units, identical key lists).

    Which name a robot uses is firmware-dependent, like `cleanSchedule`
    versus `cleanSchedule2` and `bbpanic` versus `bbrun.nPanics`.
    Accepting both is the only reading that works everywhere.
    """

    @pytest.mark.parametrize(("key", "off", "on"), [
        ("gentle", False, True), ("gentleMode", False, True), ("gentleMode", 0, 1),
    ])
    async def test_the_robot_gets_the_name_it_reports(
        self, hass, monkeypatch, enable_custom_integrations, key, off, on,
    ):
        """#354 (@paschaef, j9+): the switch went back to off by itself. It
        wrote `gentle` whatever the robot reports, and a message with
        `gentleMode` did not update it."""
        import json

        from tests.fake_classic_robot import FakeClassicRobot
        from tests.replay import Replay

        written = []

        class Robot(FakeClassicRobot):
            async def publish(self, topic, payload):
                if topic == "delta":
                    written.append(json.loads(payload)["state"])
                await super().publish(topic, payload)

        replay = Replay(hass, monkeypatch, blid="0123456789ABCDEF")
        await replay.setup(
            {"batPct": 100, key: off, "cleanMissionStatus": {
                "cycle": "none", "phase": "charge", "nMssn": 4, "error": 0, "notReady": 0}},
            robot=Robot("0123456789ABCDEF"), platforms=("switch",),
        )
        try:
            (entity_id,) = [e for e in hass.states.async_entity_ids("switch")
                            if e.endswith("gentle_mode")]
            assert hass.states.get(entity_id).state == "off"
            for action, value, state in (("turn_on", on, "on"), ("turn_off", off, "off")):
                await hass.services.async_call(
                    "switch", action, {"entity_id": entity_id}, blocking=True)
                assert written[-1] == {key: value}
                assert type(written[-1][key]) is type(off)
                replay.send(written[-1])
                await hass.async_block_till_done()
                assert hass.states.get(entity_id).state == state
        finally:
            await replay.unload()


# ── formerly tests/test_coverage_mid_gaps_4.py ──────────────────────────────────
#
# Coverage gaps, fourth batch — quality scale, test-coverage.
#
# switch.py: the Classic setting switches only react to their own key, and
# the Prime switches read cloud shadows that may be absent. A switch whose
# source is missing shows unknown, never a guessed on/off.

def _bare(cls, **attrs):
    e = cls.__new__(cls)
    e._config_entry = MagicMock()
    for k, v in attrs.items():
        setattr(e, k, v)
    return e


def _prime(cls, data=None, robot=None):
    e = _bare(cls)
    rt = e._config_entry.runtime_data
    rt.prime_status_coordinator = None if data is None else MagicMock(data=data)
    rt.prime_robot = robot
    e.async_write_ha_state = MagicMock()
    e.async_on_remove = MagicMock()
    return e


class TestClassicSwitchFilters:
    """Each Classic setting switch re-renders only when its own key arrives."""

    @pytest.mark.parametrize("cls,key", [
        (sw.AlwaysFinishSwitch, "binPause"),
        (sw.ScheduleHoldSwitch, "schedHold"),
        (sw.ChildLockSwitch, "childLock"),
        (sw.EcoChargeSwitch, "ecoCharge"),
    ])
    def test_only_its_own_key_counts(self, cls, key):
        e = _bare(cls)
        assert e.new_state_filter({key: 1}) is True
        assert e.new_state_filter({"batPct": 90}) is False

    def test_gentle_mode_reads_its_flag(self):
        e = _bare(sw.GentleModeSwitch, vacuum_state={"gentleMode": True})
        assert e.is_on is True


class TestPrimeSwitchesWithoutData:

    @pytest.mark.parametrize("cls", [sw.PrimeCarpetBoostSwitch, sw.PrimePadDrySwitch])
    def test_no_coordinator_or_shadow_is_unknown(self, cls):
        assert _prime(cls).is_on is None
        assert _prime(cls, data={}).is_on is None

    @pytest.mark.parametrize("cls", [sw.PrimeCarpetBoostSwitch, sw.PrimePadDrySwitch])
    @pytest.mark.asyncio
    async def test_they_follow_the_status_coordinator(self, cls, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        e = _prime(cls, data={})
        await e.async_added_to_hass()
        e._config_entry.runtime_data.prime_status_coordinator.async_add_listener.assert_called_once()


class TestPrimeSettingSwitch:

    def _switch(self, data=None, robot=None):
        e = _prime(sw.PrimeSettingSwitch, data=data, robot=robot)
        e.entity_description = SimpleNamespace(model_attr="eco_charge", wire_key="ecoCharge", key="eco")
        return e

    def test_without_settings_it_is_unknown_and_unavailable(self, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "available", property(lambda _s: True))
        e = self._switch(data={})
        assert e.is_on is None
        assert e.available is False

    @pytest.mark.asyncio
    async def test_turning_writes_the_setting_and_the_state(self):
        robot = MagicMock()
        robot.set_setting = AsyncMock()
        e = self._switch(data={}, robot=robot)
        await e.async_turn_on()
        robot.set_setting.assert_awaited_with("ecoCharge", True)
        await e.async_turn_off()
        robot.set_setting.assert_awaited_with("ecoCharge", False)
        assert e._attr_is_on is False

    @pytest.mark.asyncio
    async def test_without_a_robot_nothing_is_sent(self):
        e = self._switch(data={}, robot=None)
        await e._async_set(True)
        e.async_write_ha_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_follows_the_status_coordinator(self, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        e = self._switch(data={})
        await e.async_added_to_hass()
        e._config_entry.runtime_data.prime_status_coordinator.async_add_listener.assert_called_once()


class TestPrimeQuietHoursSwitch:

    @pytest.mark.asyncio
    async def test_on_and_off_send_the_dnd_commands(self, monkeypatch):
        sent = []
        monkeypatch.setattr(sw, "_send_confirmed", AsyncMock(side_effect=lambda r, c: sent.append(c)))
        e = _prime(sw.PrimeQuietHoursSwitch, robot=MagicMock())
        e._is_on = None
        await e.async_turn_on()
        assert e.is_on is True
        await e.async_turn_off()
        assert e.is_on is False
        assert sent == ["start_dnd", "stop_dnd"]

    @pytest.mark.asyncio
    async def test_without_a_cloud_connection_it_says_so(self):
        from homeassistant.exceptions import ServiceValidationError

        e = _prime(sw.PrimeQuietHoursSwitch, robot=None)
        with pytest.raises(ServiceValidationError):
            await e.async_turn_on()

    @pytest.mark.parametrize("last,erwartet", [("on", True), ("off", False), ("unavailable", None)])
    @pytest.mark.asyncio
    async def test_the_last_state_is_restored_after_a_restart(self, monkeypatch, last, erwartet):
        """The robot does not report quiet hours back; without restoring,
        the switch would read unknown after every restart."""
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        e = _prime(sw.PrimeQuietHoursSwitch)
        e._is_on = None
        e.async_get_last_state = AsyncMock(return_value=SimpleNamespace(state=last))
        await e.async_added_to_hass()
        assert e.is_on is erwartet
