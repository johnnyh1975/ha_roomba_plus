"""The Classic switches. EdgeClean and AlwaysFinish show the opposite of the robot's
setting (openOnly, binPause). Also which switches a robot gets, and what turning one
on or off sends with set_preference."""
from __future__ import annotations

from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.entities import built
from tests.runtime_data import prime_data
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from roombapy_prime import ShadowConnectionError
from tests.clients import classic_client, prime_client
from tests.replay import FakePrimeRobot, PrimeReplay


from custom_components.roomba_plus.switch import (
    GentleModeSwitch,
    PrimeCarpetBoostSwitch,
    async_setup_entry,
)
from types import SimpleNamespace
from custom_components.roomba_plus import switch as sw


def _make(cls, state):
    """Build a switch instance bypassing __init__, with vacuum_state set."""
    roomba = classic_client()
    # The client is async, so these are AsyncMock: a MagicMock cannot be awaited.
    for _coro in ("send_command", "set_preference", "connect", "disconnect"):
        setattr(roomba, _coro, AsyncMock())
    roomba.master_state = {"state": {"reported": state}}
    s = built(cls)
    s.vacuum = roomba
    s.vacuum_state = state
    s._blid = "test_blid"
    s.hass = hass_mock()
    s.hass.async_add_executor_job = AsyncMock()
    return s


# ── SettingSwitch: on, off and missing, and what a turn sends ───────────────

def _setting(key, state, roomba=None):
    """The switch of `SETTING_SWITCHES` with this key on a robot with `state`."""
    roomba = roomba or classic_client(set_preference=AsyncMock())
    roomba.master_state = {"state": {"reported": state}}
    [description] = [d for d in sw.SETTING_SWITCHES if d.key == key]
    return sw.SettingSwitch(roomba, "test_blid", description)


@pytest.mark.parametrize(("key", "preference", "value_when_on", "on_when_missing"), [
    ("edge_clean", "openOnly", False, True),
    ("always_finish", "binPause", False, False),
    ("schedule_hold", "schedHold", True, False),
    ("child_lock", "childLock", True, False),
    ("eco_charge", "ecoCharge", True, False),
])
class TestSettingSwitches:
    def test_shows_what_the_robot_reports(self, key, preference, value_when_on, on_when_missing):
        assert _setting(key, {preference: value_when_on}).is_on is True
        assert _setting(key, {preference: not value_when_on}).is_on is False
        assert _setting(key, {}).is_on is on_when_missing

    @pytest.mark.asyncio
    async def test_a_turn_sends_the_robots_value(self, key, preference, value_when_on, on_when_missing):
        s = _setting(key, {})
        await s.async_turn_on()
        s.vacuum.set_preference.assert_awaited_once_with(preference, value_when_on)
        s.vacuum.set_preference.reset_mock()
        await s.async_turn_off()
        s.vacuum.set_preference.assert_awaited_once_with(preference, not value_when_on)

    def test_only_its_own_key_counts(self, key, preference, value_when_on, on_when_missing):
        s = _setting(key, {})
        assert s.new_state_filter({preference: 1}) is True
        assert s.new_state_filter({"batPct": 90}) is False

    def test_id_name_and_place(self, key, preference, value_when_on, on_when_missing):
        s = _setting(key, {})
        assert s.unique_id == f"{s.robot_unique_id}_{key}"
        assert (s.translation_key, s.entity_category) == (key, "config")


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
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": reported_state}}
        entry = make_entry()
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "blid123"
        added: list = []

        def _add(entities):
            added.extend(entities)

        hass = hass_mock()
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
        assert added[0].translation_key == "edge_clean"

    def test_all_six_when_all_keys_present(self):
        added = self._setup({
            "openOnly": False,
            "binPause": True,
            "schedHold": False,
            "childLock": False,
            "ecoCharge": False,
            "gentle": False,
        })
        assert {e.translation_key for e in added} == {
            "edge_clean", "always_finish", "schedule_hold", "child_lock", "eco_charge",
            "gentle_mode",
        }

    def test_clean_base_model_gets_always_finish(self):
        added = self._setup({"binPause": True})
        assert len(added) == 1
        assert added[0].translation_key == "always_finish"

    def test_only_child_lock_when_childlock_present(self):
        added = self._setup({"childLock": True})
        assert len(added) == 1
        assert added[0].translation_key == "child_lock"

    def test_only_eco_charge_when_ecocharge_present(self):
        added = self._setup({"ecoCharge": False})
        assert len(added) == 1
        assert added[0].translation_key == "eco_charge"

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

        config_entry = make_entry()
        config_entry.runtime_data.prime_status_coordinator = MagicMock()
        config_entry.runtime_data.prime_status_coordinator.data = (
            {"rw-settings": rw_settings} if rw_settings is not None else None
        )
        config_entry.runtime_data.prime_robot = prime_client()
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

        config_entry = make_entry()
        config_entry.title = "Bogdana"
        config_entry.runtime_data.prime_serial_info = RobotSerialInfo(
            serial_number="SN1", sku="G185020",
        )
        config_entry.runtime_data.prime_status_coordinator = MagicMock()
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

        entry = make_entry()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "BLID123"
        entry.runtime_data.prime_status_coordinator = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = (
            {PrimeStatusCoordinator.CLASSIC_SHADOW_KEY: {"cap": cap}} if cap is not None else None
        )
        return entry

    @pytest.mark.asyncio
    async def test_excluded_when_carpet_boost_is_zero(self):
        """No carpet boost. The list is not empty, as the branch also makes the
        setting switches."""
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
    """Four yes-or-no settings of rw-settings as switches. The robot sent the new
    value back for all of them, and childLock it announced aloud. One class with
    descriptions, so the shadow's name and the way to read it are in one place."""

    def _descriptions(self):
        from custom_components.roomba_plus.switch import PRIME_SETTING_SWITCHES

        return PRIME_SETTING_SWITCHES

    def test_only_settings_with_their_own_write_command_are_present(self):
        """An exact set, so that a switch is added on purpose. A field is only offered
        when it can be written by itself: padDryAllowed has a command of its own, and
        padWashAllowed is among the 24 keys the app's settings write one by one."""
        assert {d.wire_key for d in self._descriptions()} == {
            "childLock", "ecoCharge", "noAutoPasses", "vacHigh",
            "padDryAllowed", "padWashAllowed",
        }

    def test_the_autowash_settings_are_selects_not_switches(self):
        """The five AutoWash settings with values are selects, not switches.
        `padWashAllowed` is yes or no and is a switch."""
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

        from custom_components.roomba_plus.switch import PrimeSettingSwitch

        switch = built(PrimeSettingSwitch)
        switch.entity_description = self._descriptions()[0]
        entry = make_entry()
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
    """No pad wetness here. The app has separate tables for the kinds of pad
    (kPadWetnessMap, kPadPlateWetnessMap), so 1 under `disposable` may not mean what 1
    under `padPlate` means. One level written to all three could be wrong for one, and
    the robot would take it."""

    def test_no_pad_wetness_switch(self):
        from custom_components.roomba_plus.switch import PRIME_SETTING_SWITCHES

        keys = {d.wire_key for d in PRIME_SETTING_SWITCHES}

        assert "padWetness" not in keys

    def test_no_pad_wetness_select(self):
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        keys = {d.wire_key for d in PRIME_SELECTS}

        assert "padWetness" not in keys


class TestSettingSwitchesGateOnTheDockToo:
    """A setting can depend on the dock too: `padDryAllowed` is offered only when
    `dock.cap.pd` says that the dock can dry."""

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
    """A capability says what the hardware can do, the keys of the
    settings what this robot lets you configure. @ratpic83's robot reports
    a suction level and no `vacHigh`: its switch was unavailable for good."""

    @pytest.mark.parametrize(("settings", "made"), [
        ({"childLock": False}, {"prime_child_lock"}),
        ({"childLock": False, "ecoCharge": True}, {"prime_child_lock", "prime_eco_charge"}),
        # Not reported yet: offered, as the capabilities are.
        (None, {"prime_child_lock", "prime_eco_charge"}),
    ])
    async def test_a_switch_for_each_setting_reported(
        self, hass, monkeypatch, enable_custom_integrations, settings, made,
    ):
        from homeassistant.helpers import entity_registry as er

        replay = PrimeReplay(hass, monkeypatch)
        answer = FakePrimeRobot.get_named_shadow

        async def get_named_shadow(robot, name):
            if name == "rw-settings" and settings is None:
                raise ShadowConnectionError("no answer")
            return await answer(robot, name)

        monkeypatch.setattr(FakePrimeRobot, "get_named_shadow", get_named_shadow)
        entry = await replay.setup({"rw-settings": settings or {}}, platforms=("switch",))
        keys = {
            e.translation_key for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        }
        assert keys & {"prime_child_lock", "prime_eco_charge"} == made
        # A setting of the household, not of the robot.
        assert "prime_quiet_hours_active" in keys
        await replay.unload()


class TestPrimePadDrySwitch:
    """One switch starts and stops the drying of the pad. It shows what the dock does
    (PAD_DRY_IN_PROGRESS), not what was pressed last."""

    @staticmethod
    def _switch(dock_state=None, has_dock=True):
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        entry = make_entry(runtime_data=prime_data())
        coordinator = entry.runtime_data.prime_status_coordinator
        if has_dock:
            coordinator.data = {
                # `pdState`, the field the switch reads.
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
    """The switch asks for no refresh after sending. `PrimeStatusCoordinator` gets its
    data pushed and has no `_async_update_data`, so `async_request_refresh()` would
    raise, and a command that worked would be shown as failed."""

    @staticmethod
    def _switch():
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        sw = built(PrimePadDrySwitch)
        entry = make_entry()
        robot = prime_client()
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


class TestPadDrySwitchReadsTheRightDockField:
    """The switch reads `pd_state`. The dock has three numbers in ranges of their own:
    `state` for itself (301 ready), `pw_state` for washing (601), `pd_state` for
    drying (701 done, 702 in progress). In `state` 702 never appears."""

    @staticmethod
    def _switch(dock_state=None, pd_state=None):
        """Raw shadow JSON, because that is what the switch parses."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.switch import PrimePadDrySwitch

        sw = built(PrimePadDrySwitch)
        entry = make_entry()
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


class TestGentleModeAnswersToTwoNames:
    """A robot names the setting `gentle` or `gentleMode`, depending on the firmware,
    and both give the switch. An S9+ has `cap.gentle: 1` and `gentleMode`."""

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


# ── Switches whose source is missing ── Classic setting switches react to their own key
# only, and a Prime shadow may be absent. The switch is then unknown, never a guess.

def _bare(cls, **attrs):
    e = built(cls)
    e._config_entry = make_entry()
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
        robot = prime_client()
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
        e = _prime(sw.PrimeQuietHoursSwitch, robot=prime_client())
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
