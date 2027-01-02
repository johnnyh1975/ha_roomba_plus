"""Tests for button.py.

No test_button.py existed before this; button.py had zero test coverage
across the project. Scoped here to the one class touched by the
ZoneStore -> RoomSegStore swap, not a full audit of every button class.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from tests.conftest import entry_tasks_via_hass, robot_mock
from tests.fake_classic_robot import FakeClassicRobot
from tests.mission_records import record_of
from tests.replay import Replay, smart_map

from custom_components.roomba_plus.button import FavoriteButton
from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom
from types import SimpleNamespace
from custom_components.roomba_plus import button as btn
from custom_components.roomba_plus import room_cleaning
from custom_components.roomba_plus.const import MAP_UPDATING_NOT_READY
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.roomba_plus import button_prime
from custom_components.roomba_plus.const import DOMAIN
from custom_components.roomba_plus.const import dock_recorded_signal
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from custom_components.roomba_plus.models import ConnectionType
import json
from pathlib import Path
from custom_components.roomba_plus.button import CleanBaseBagResetButton
from custom_components.roomba_plus.button import SideBrushResetButton
from custom_components.roomba_plus.button import _cloud_part_reset_buttons
from custom_components.roomba_plus.const import IROBOT_PART_ROLE_CLEAN_BASE_BAG
from custom_components.roomba_plus.const import IROBOT_PART_ROLE_SIDE_BRUSH
from custom_components.roomba_plus.maintenance_store import MaintenanceStore


class TestMaintenanceResetButtonCurrentHrNullRegression:
    """v3.4.2 NULL-REGRESSION — bbrun: null must not crash _current_hr(),
    same confirmed-real bug class as elsewhere in this codebase."""

    def test_explicit_null_bbrun_returns_zero(self):
        from custom_components.roomba_plus.button import FilterResetButton
        btn = object.__new__(FilterResetButton)
        btn.vacuum_state = {"bbrun": None}
        assert btn._current_hr() == 0


class TestDockButtonAvailability:
    """The rules come from the app's own res/raw availability specs.

    Until now this class had no `available` at all: every dock button was
    pressable whenever the capability existed. @chairstacker pressed Wash
    Pad with a tank removed, the robot spoke a complaint and the dock
    reported 671 -- the app would not have offered the button, because
    pw_state was not 601.
    """

    def _button(self, key, *, dock=None, cycle=None):
        from unittest.mock import MagicMock, PropertyMock, patch

        from roombapy_prime.models import CurrentStateShadow
        from roombapy_prime.models.shadow_state import CleanMissionStatus, DockStatus

        from custom_components.roomba_plus.button_prime import (
            PRIME_DOCK_COMMANDS,
            PrimeDockButton,
        )

        command = next(c for c in PRIME_DOCK_COMMANDS if c.key == key)
        button = PrimeDockButton.__new__(PrimeDockButton)
        button._command = command
        button._config_entry = MagicMock()
        state = CurrentStateShadow(
            dock=DockStatus(**dock) if dock is not None else None,
            clean_mission_status=CleanMissionStatus(cycle=cycle),
        )
        with patch.object(
            PrimeDockButton, "_current_state", new_callable=PropertyMock
        ) as current, patch.object(
            type(button).__mro__[1], "available", new_callable=PropertyMock
        ) as parent:
            current.return_value = state
            parent.return_value = True
            return button.available

    def test_wash_pad_only_when_the_dock_says_601(self):
        base = {"error": None, "pd_state": None}
        assert self._button("prime_wash_pad", dock={"pw_state": 601, **base}) is True
        # 671 is the state @chairstacker's dock reported with a tank out.
        assert self._button("prime_wash_pad", dock={"pw_state": 671, **base}) is False
        assert self._button("prime_wash_pad", dock={"pw_state": 602, **base}) is False

    def test_start_and_stop_drying_have_opposite_rules(self):
        """The one control where the app's rule inverts: stopping is
        offered while drying RUNS, starting while it does not."""
        base = {"error": None, "pw_state": None}
        assert self._button("prime_start_pad_dry", dock={"pd_state": 701, **base}) is True
        assert self._button("prime_stop_pad_dry", dock={"pd_state": 701, **base}) is False
        assert self._button("prime_stop_pad_dry", dock={"pd_state": 702, **base}) is True
        assert self._button("prime_start_pad_dry", dock={"pd_state": 702, **base}) is False

    def test_empty_bin_follows_the_evac_states(self):
        base = {"error": None, "pw_state": None, "pd_state": None}
        assert self._button("prime_empty_bin", dock={"state": 301, **base}) is True
        assert self._button("prime_empty_bin", dock={"state": 355, **base}) is True
        # 351-354 are the evac faults: bag missing, clog, seal, bag full.
        assert self._button("prime_empty_bin", dock={"state": 353, **base}) is False

    def test_a_dock_error_blocks_every_control(self):
        for key in ("prime_wash_pad", "prime_empty_bin", "prime_start_pad_dry"):
            assert self._button(
                key, dock={"error": 505, "pw_state": 601, "pd_state": 701, "state": 301}
            ) is False, key

    def test_a_running_mission_blocks_every_control(self):
        """The dock will not wash, dry or empty while the robot is out."""
        dock = {"error": None, "pw_state": 601, "pd_state": 701, "state": 301}
        for cycle in ("clean", "spot", "dock"):
            assert self._button("prime_wash_pad", dock=dock, cycle=cycle) is False, cycle
        assert self._button("prime_wash_pad", dock=dock, cycle="none") is True

    def test_unknown_means_available(self):
        """Deliberate. Taking function away from a working robot because
        a field is missing is the worse mistake, and this project has
        made it before by gating on a capability flag instead of on a
        field being present."""
        assert self._button("prime_wash_pad", dock=None) is True
        assert self._button(
            "prime_wash_pad", dock={"error": None, "pw_state": None}
        ) is True

    def test_an_int_enum_compares_like_its_value(self):
        """DockState is an IntEnum on the model and a plain int on older
        payloads. Both have to work."""
        from enum import IntEnum

        class FakeState(IntEnum):
            PAD_WASH_OKAY = 601

        assert self._button(
            "prime_wash_pad", dock={"error": None, "pw_state": FakeState.PAD_WASH_OKAY}
        ) is True


class TestClassicFavouritesAreFilteredToo:
    """@scenicsystemsllc (#80) has **three Classic robots** and saw the
    same favourites on all of them, including "Vacuum Everywhere" on a
    mop-only Braava.

    `/user/favorites` is an ACCOUNT endpoint — it returns every
    favourite in the household. The Classic setup built a button for
    each one on every robot.

    #80 was fixed once, in the Prime path. This one was never touched,
    so a fix that read as complete covered neither of the two paths
    that create his entities.
    """

    def test_the_classic_builder_filters(self):
        import inspect

        from custom_components.roomba_plus import button

        source = inspect.getsource(button.async_setup_entry)

        assert "_raw_favorite_is_for" in source, (
            "the Classic favourite loop must filter by robot -- "
            "/user/favorites is account-wide"
        )

    def test_both_builders_use_the_same_check(self):
        """One rule, two platforms. Two separate implementations is how
        #80 came to be fixed in one place and not the other."""
        import inspect

        from custom_components.roomba_plus import button, button_prime

        classic = inspect.getsource(button.async_setup_entry)
        prime = inspect.getsource(button_prime.build_prime_favorite_buttons)

        assert "_raw_favorite_is_for" in classic
        assert "_raw_favorite_is_for" in prime


# ============================================================================
# FAVOURITE BUTTONS
#
# Moved here from test_sensors.py (August 2026). This file's own header
# says button.py "had zero test coverage" -- it did have some, filed
# under sensors, where nobody looked.
#
# `_make_config_entry` and `_make_roomba` are COPIED, not moved: tests
# still in test_sensors.py use them. Two copies of a fixture beats a
# cross-file import between test modules.
# ============================================================================


def _make_config_entry(has_cloud: bool = False, favorites=None, pmaps=None):
    """Return a minimal mock config entry."""
    entry = MagicMock()
    entry.unique_id = "test_blid"
    entry.options = {}
    entry.data = {"blid": "test_blid"}

    cc = MagicMock()
    cc.data = {
        "pmaps": pmaps or [],
        "favorites": favorites or [],
        "mission_history": {},
    }
    cc.active_pmap_id = (pmaps[0].get("active_pmapv_details", {}).get("active_pmapv", {}).get("pmap_id") if pmaps else None)
    runtime = MagicMock()
    runtime.has_cloud = has_cloud
    runtime.cloud_coordinator = cc if has_cloud else None
    entry.runtime_data = runtime
    return entry


def _make_roomba():
    r = robot_mock()
    r.master_state = {"state": {"reported": {}}}
    return r


# The six CloudSmartZoneSelect classes that stood here moved to
# test_select.py (August 2026) -- they tested `select.py` from a file
# named for sensors. `_make_config_entry` and `_make_roomba` above stay:
# tests in this file still use them.



def _fav_button(favorite):
    entry = _make_config_entry(has_cloud=True)
    roomba = _make_roomba()
    return FavoriteButton(roomba, "test_blid", entry, favorite)


class TestFavoriteButton:

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())

    def test_name_from_favorite(self):
        btn = _fav_button({"favorite_id": "f1", "name": "Morning clean", "commanddefs": []})
        assert btn._attr_name == "Morning clean"

    def test_unique_id_includes_favorite_id(self):
        btn = _fav_button({"favorite_id": "fav42", "name": "X", "commanddefs": []})
        assert "fav42" in btn._attr_unique_id

    def test_visible_by_default_when_not_hidden(self):
        btn = _fav_button({"favorite_id": "f1", "name": "X", "commanddefs": [], "hidden": False})
        assert btn._attr_entity_registry_enabled_default is True

    def test_disabled_by_default_when_hidden(self):
        btn = _fav_button({"favorite_id": "f1", "name": "X", "commanddefs": [], "hidden": True})
        assert btn._attr_entity_registry_enabled_default is False

    def test_default_enabled_when_hidden_missing(self):
        btn = _fav_button({"favorite_id": "f1", "name": "X", "commanddefs": []})
        assert btn._attr_entity_registry_enabled_default is True

    def test_inherits_irobot_entity(self):
        """FavoriteButton must inherit IRobotEntity for correct device linkage."""
        from custom_components.roomba_plus.entity import IRobotEntity
        btn = _fav_button({"favorite_id": "f1", "name": "X", "commanddefs": []})
        assert isinstance(btn, IRobotEntity)

    def test_has_vacuum_attribute(self):
        """IRobotEntity provides .vacuum — used in async_press instead of config_entry."""
        btn = _fav_button({"favorite_id": "f1", "name": "X", "commanddefs": []})
        assert hasattr(btn, "vacuum")

    @pytest.mark.asyncio
    async def test_press_sends_command(self):
        entry = _make_config_entry(has_cloud=True)
        fav = {
            "favorite_id": "f1",
            "name": "Morning",
            "commanddefs": [{"command": "start", "pmap_id": "map1", "regions": [{"region_id": "3"}]}],
        }
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        await btn.async_press()

        # ASKS THE ROBOT: the command goes straight to `send_command`
        # since roombapy 2.x, so there is no executor call to inspect
        # and no bound method in position zero any more.
        btn.vacuum.send_command.assert_awaited_once()
        command, params = btn.vacuum.send_command.await_args[0]
        assert command == "start"
        assert params["pmap_id"] == "map1"

    @pytest.mark.asyncio
    async def test_press_no_commanddefs_logs_warning(self):
        entry = _make_config_entry(has_cloud=True)
        fav = {"favorite_id": "f1", "name": "Empty", "commanddefs": []}
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        with patch("custom_components.roomba_plus.button._LOGGER") as mock_log:
            with pytest.raises(HomeAssistantError) as exc_info:
                await btn.async_press()
            assert exc_info.value.translation_key == "favorite_has_no_commands"

        mock_log.warning.assert_called_once()
        btn.hass.async_add_executor_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_press_missing_commanddefs_key(self):
        """commanddefs key absent — should not raise, should warn."""
        entry = _make_config_entry(has_cloud=True)
        fav = {"favorite_id": "f1", "name": "NoCmd"}
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        with pytest.raises(HomeAssistantError) as exc_info:
            await btn.async_press()
        assert exc_info.value.translation_key == "favorite_has_no_commands"

        btn.hass.async_add_executor_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_press_multi_entry_commanddefs_logs_warning_and_uses_first(self):
        """Multi-entry commanddefs: warn about the dropped entries, still send entry 0."""
        entry = _make_config_entry(has_cloud=True)
        fav = {
            "favorite_id": "f3",
            "name": "Multi",
            "commanddefs": [
                {"command": "start", "pmap_id": "map1", "regions": [{"region_id": "1"}]},
                {"command": "start", "pmap_id": "map1", "regions": [{"region_id": "2"}]},
            ],
        }
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        with patch("custom_components.roomba_plus.button._LOGGER") as mock_log:
            await btn.async_press()

        mock_log.warning.assert_called_once()
        _command, params = btn.vacuum.send_command.await_args[0]
        assert params["regions"] == [{"region_id": "1"}]

    @pytest.mark.asyncio
    async def test_press_single_entry_commanddefs_no_warning(self):
        """Single-entry commanddefs: no warning should fire."""
        entry = _make_config_entry(has_cloud=True)
        fav = {
            "favorite_id": "f4",
            "name": "Single",
            "commanddefs": [{"command": "start", "pmap_id": "map1"}],
        }
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        with patch("custom_components.roomba_plus.button._LOGGER") as mock_log:
            await btn.async_press()

        mock_log.warning.assert_not_called()

    @pytest.mark.asyncio
    async def test_press_extracts_params_excluding_command_key(self):
        """All keys except 'command' become params."""
        entry = _make_config_entry(has_cloud=True)
        fav = {
            "favorite_id": "f2",
            "name": "Kitchen",
            "commanddefs": [{"command": "start", "pmap_id": "p1", "ordered": 1}],
        }
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        btn.hass.async_add_executor_job = AsyncMock()

        await btn.async_press()

        params = btn.vacuum.send_command.await_args[0][1]
        assert "command" not in params
        assert params["pmap_id"] == "p1"
        assert params["ordered"] == 1


# ── select.py: cloud vs MQTT routing in async_setup_entry ─────────────────────


# ── formerly tests/test_coverage_button.py ──────────────────────────────────────
#
# button.py — quality scale, test-coverage.
#
# The "clean zone" button finds the chosen zone among this robot's zone
# pickers, completes the map from the zone data or the last command, and
# starts. Whenever a piece is missing — no zone, the map mid-update, the
# zone's map gone after a retrain — it sends nothing and says why. Until
# 4.2.11 these returned silently: a press that did nothing, with no reason.

def _zone_button(monkeypatch, *, pickers=(), state=None, options=None, pmapv="v7"):
    from homeassistant.helpers import entity_platform as ep

    b = btn.SmartZoneButton.__new__(btn.SmartZoneButton)
    b.hass = MagicMock()
    b._blid = "B"
    b._config_entry = MagicMock()
    b._config_entry.options = options or {}
    b.vacuum = MagicMock(send_command=AsyncMock())
    b.vacuum_state = state or {}
    monkeypatch.setattr(btn.SmartZoneButton, "robot_unique_id", property(lambda _s: "roomba_B"))
    monkeypatch.setattr(ep, "async_get_platforms",
                        lambda _h, _d: [SimpleNamespace(entities={str(i): p for i, p in enumerate(pickers)})])
    monkeypatch.setattr(room_cleaning, "_resolve_pmapv_id", lambda _s, _p: pmapv)
    return b


def _picker(region, pmap=None, uid="roomba_B_smart_zone_select"):
    return SimpleNamespace(unique_id=uid, selected_region_id=region,
                           selected_pmap_info={"pmap_id": pmap} if pmap else {})


def _sent(b):
    cmd, params = b.vacuum.send_command.await_args.args
    assert cmd == "start"
    return params


class TestCleanZoneButton:

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    @pytest.mark.asyncio
    async def test_the_chosen_zone_starts_on_its_map_with_the_robots_pass_setting(self, monkeypatch):
        b = _zone_button(monkeypatch, pickers=[_picker("3", "p1")], state={"noAutoPasses": True, "twoPass": True})
        await b.async_press()
        p = _sent(b)
        assert p["pmap_id"] == "p1"
        # NOT pinned: whether user_pmapv_id is sent. This button omits it for
        # a `rid` command, citing a clean_room comment that no longer exists;
        # room_cleaning.py sends it for rooms (field rule v2.7.0: omit only
        # for pure zone commands, error 224). Open question, needs a robot.
        assert p["regions"][0]["region_id"] == "3"
        assert p["regions"][0]["params"] == {"noAutoPasses": True, "twoPass": True}

    @pytest.mark.asyncio
    async def test_another_robots_picker_is_ignored(self, monkeypatch):
        b = _zone_button(monkeypatch, pickers=[_picker("9", "p9", uid="roomba_OTHER_select")],
                         state={"lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "3"}]}})
        await b.async_press()
        assert _sent(b)["regions"][0]["region_id"] == "3"

    @pytest.mark.asyncio
    async def test_the_map_comes_from_the_zone_data_when_the_picker_has_none(self, monkeypatch):
        b = _zone_button(monkeypatch, pickers=[_picker("3")],
                         options={"smart_zone_data": {"3": {"pmap_id": "p2"}}})
        await b.async_press()
        assert _sent(b)["pmap_id"] == "p2"

    @pytest.mark.asyncio
    async def test_the_last_command_fills_what_is_missing(self, monkeypatch):
        b = _zone_button(monkeypatch, state={"lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "5"}]}})
        await b.async_press()
        p = _sent(b)
        assert (p["pmap_id"], p["regions"][0]["region_id"]) == ("p1", "5")

    @pytest.mark.parametrize("state,pmapv,key", [
        ({}, "v7", "no_zone_selected"),                                     # nothing to go on
        ({"lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "5"}]},
          "cleanMissionStatus": {"notReady": MAP_UPDATING_NOT_READY}}, "v7", "map_updating"),
    ], ids=["no_zone", "map_updating"])
    @pytest.mark.asyncio
    async def test_a_missing_piece_is_refused_with_a_reason_and_sends_nothing(self, monkeypatch, state, pmapv, key):
        """Until 4.2.11 these returned silently: the user pressed, nothing
        happened, nothing said why."""
        b = _zone_button(monkeypatch, state=state, pmapv=pmapv)
        with pytest.raises(ServiceValidationError) as exc_info:
            await b.async_press()
        assert exc_info.value.translation_key == key
        b.vacuum.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unresolvable_map_version_does_not_stop_the_press(self, monkeypatch):
        """lewis firmware reports no `pmaps` locally, so the version cannot
        be resolved when the last command named another map. The button
        refused with "the map no longer exists" about a map that did. The
        version is not sent anyway; the press goes out without it."""
        b = _zone_button(monkeypatch, pickers=[_picker("3", "p2")], pmapv=None,
                         state={"lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "5"}]}})
        await b.async_press()
        p = _sent(b)
        assert p["pmap_id"] == "p2" and p["regions"][0]["region_id"] == "3"
        assert "user_pmapv_id" not in p


class TestCloudPartReset:

    def _b(self, *, record, result=None, error=None):
        b = btn._CloudPartResetButton.__new__(btn._CloudPartResetButton)
        b._cloud_role = next(iter(btn.IROBOT_PART_ROLE_TO_STORE_SLOT))
        slot = btn.IROBOT_PART_ROLE_TO_STORE_SLOT[b._cloud_role]
        store = MagicMock()
        store.cloud_part_by_role.return_value = record
        cc = MagicMock()
        cc.api.set_robot_part_counter = AsyncMock(side_effect=error, return_value=result or {})
        cc.async_request_refresh = AsyncMock()
        b._config_entry = MagicMock()
        b._config_entry.runtime_data.cloud_coordinator = cc
        b._config_entry.runtime_data.blid = "B"
        b._maintenance_store = lambda: store
        b._current_hr = lambda: 321
        b._save = AsyncMock()
        return b, store, cc, slot

    @pytest.mark.asyncio
    async def test_a_confirmed_cloud_reset_resets_the_local_counter_too(self):
        b, store, cc, slot = self._b(record={"part_id": "p7"}, result={"num_parts": 1})
        await b.async_press()
        cc.api.set_robot_part_counter.assert_awaited_once_with("B", "p7", 0)
        getattr(store, f"reset_{slot}").assert_called_once_with(321)
        b._save.assert_awaited_once()
        cc.async_request_refresh.assert_awaited_once()

    @pytest.mark.parametrize("kw,key", [
        ({"record": None}, "cloud_part_unknown"),                                   # cloud knows no such part
        ({"record": {"part_id": ""}}, "cloud_part_unknown"),                        # part without an id
        ({"record": {"part_id": "p7"}, "error": RuntimeError()}, "cloud_part_reset_failed"),
        ({"record": {"part_id": "p7"}, "result": {"num_parts": 0}}, "cloud_part_reset_not_confirmed"),
    ], ids=["no_part", "no_id", "cloud_error", "not_confirmed"])
    @pytest.mark.asyncio
    async def test_without_confirmation_the_local_counter_is_left(self, kw, key):
        b, store, _cc, slot = self._b(**kw)
        with pytest.raises(HomeAssistantError) as exc_info:
            await b.async_press()
        assert exc_info.value.translation_key == key
        getattr(store, f"reset_{slot}").assert_not_called()
        b._save.assert_not_awaited()


class TestCloudPartResetSaysWhy:

    @pytest.mark.asyncio
    async def test_the_message_carries_the_reason_as_a_sentence(self, monkeypatch):
        """Until 4.3 the placeholder held the exception's class name --
        "RestServerError" in a German sentence."""
        from roombapy_prime import RestServerError

        from custom_components.roomba_plus import cloud_errors

        b, _store, _cc, _slot = TestCloudPartReset()._b(
            record={"part_id": "p7"}, error=RestServerError("x", 503)
        )
        seen = []

        async def reason_text(hass, exc):
            seen.append(exc)
            return "SENTENCE."

        monkeypatch.setattr(cloud_errors, "async_reason_text", reason_text)
        with pytest.raises(HomeAssistantError) as exc_info:
            await b.async_press()
        assert exc_info.value.translation_placeholders == {"reason": "SENTENCE."}
        assert isinstance(seen[0], RestServerError)


# What an i8 and a j7 report after a start for the whole house: null for what it did not say.
WHOLE_HOUSE = {
    "command": "start", "initiator": "localApp", "regions": None, "pmap_id": None,
    "user_pmapv_id": None, "ordered": None, "params": {"noAutoPasses": False, "twoPass": False},
}
KITCHEN = {
    "command": "start", "pmap_id": "map-1", "user_pmapv_id": "v1", "ordered": 1,
    "regions": [{"region_id": "1", "type": "rid"}], "robot_id": "ignored",
}


@pytest.mark.usefixtures("enable_custom_integrations")
class TestRepeatLastMission:

    async def _robot(self, hass, monkeypatch, last, records=()):
        replay = Replay(hass, monkeypatch)
        robot = FakeClassicRobot(replay.blid)
        await replay.setup(
            {"name": "R", "sku": "i755840", "batPct": 100, "cap": {"pose": 1, "pmaps": 4},
             "pmaps": [{"map-1": "260918T160000"}],
             "cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": 0, "notReady": 0},
             **({"lastCommand": last} if last else {})},
            robot=robot, cloud_pmaps=smart_map("map-1", [("1", "Kitchen", 300)]),
            platforms=("button",),
        )
        data = replay.entry.runtime_data
        data.mission_store._records[:] = [record_of(r) for r in records]
        (button,) = [s.entity_id for s in hass.states.async_all("button") if "repeat" in s.entity_id]

        async def _press():
            robot.commands.clear()
            await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
            return robot.commands

        return replay, _press

    async def test_rooms_are_repeated_with_a_fresh_map_version(self, hass, monkeypatch):
        monkeypatch.setattr(room_cleaning, "resolve_user_pmapv_id", lambda _s, _c, _p: "v9")
        _replay, press = await self._robot(hass, monkeypatch, KITCHEN)
        (sent,) = await press()
        assert sent["regions"][0]["region_id"] == "1" and sent["user_pmapv_id"] == "v9"
        assert "robot_id" not in sent

    async def test_a_whole_house_mission_is_repeated(self, hass, monkeypatch):
        _replay, press = await self._robot(hass, monkeypatch, WHOLE_HOUSE)
        (sent,) = await press()
        assert sent["command"] == "start" and "regions" not in sent and "pmap_id" not in sent

    async def test_a_favorite_keeps_its_id(self, hass, monkeypatch):
        _replay, press = await self._robot(hass, monkeypatch, {**WHOLE_HOUSE, "favorite_id": "fav"})
        (sent,) = await press()
        assert sent["favorite_id"] == "fav"

    async def test_after_a_dock_the_mission_before_it_counts(self, hass, monkeypatch):
        _replay, press = await self._robot(
            hass, monkeypatch, {"command": "dock", "regions": None, "pmap_id": None},
            [{"id": "m_1", "ended_at": "2026-12-30T10:00:00+00:00", "result": "completed",
              "scope": "whole_home"}],
        )
        assert [c["command"] for c in await press()] == ["start"]

    @pytest.mark.parametrize("last", [{"command": "dock"}, {"command": "stop"}])
    async def test_without_a_start_it_is_refused(self, hass, monkeypatch, last):
        replay, press = await self._robot(hass, monkeypatch, last)
        with pytest.raises(ServiceValidationError) as exc_info:
            await press()
        assert exc_info.value.translation_key == "no_last_mission"


class TestSkipRoomButton:
    """The skip button (4.4.4, #178) is the command, not a copy of it."""

    def _button(self, reported):
        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": reported}}
        return btn.SkipRoomButton(roomba, "test_blid", _make_config_entry())

    @pytest.mark.parametrize("cap,offered", [
        ({"mc": 2}, True), ({"mc": 3}, True), ({"mc": 1}, False), ({"mc": 0}, False),
        ({}, False), (None, False),
    ])
    def test_only_a_robot_that_offers_skip_gets_the_button(self, cap, offered):
        state = {} if cap is None else {"cap": cap}
        assert btn.robot_offers_skip(state) is offered

    @pytest.mark.parametrize("phase,available", [
        ("run", True), ("charge", False), ("stop", False), ("hmUsrDock", False), (None, False),
    ])
    def test_it_can_be_pressed_only_while_the_robot_cleans(self, phase, available, monkeypatch):
        button = self._button({"cleanMissionStatus": {"phase": phase}})
        monkeypatch.setattr("custom_components.roomba_plus.entity.is_locally_available",
                            lambda _blid: True)
        assert button.available is available

    @pytest.mark.asyncio
    async def test_pressing_it_sends_skip_through_the_vacuum(self, hass):
        """Through the vacuum entity's own path, which builds what the
        app sends, refuses with the reason and records the attempt."""
        button = self._button({"cleanMissionStatus": {"phase": "run"}})
        button.hass = hass
        er.async_get(hass).async_get_or_create(
            "vacuum", DOMAIN, button.robot_unique_id, suggested_object_id="robot",
        )
        calls = []

        async def send_command(call):
            calls.append(dict(call.data))

        hass.services.async_register("vacuum", "send_command", send_command)

        await button.async_press()

        assert calls == [{"entity_id": "vacuum.robot", "command": "skip"}]

    @pytest.mark.asyncio
    async def test_a_refusal_reaches_whoever_pressed_it(self, hass):
        button = self._button({"cleanMissionStatus": {"phase": "run"}})
        button.hass = hass
        er.async_get(hass).async_get_or_create(
            "vacuum", DOMAIN, button.robot_unique_id, suggested_object_id="robot",
        )

        async def refuse(_call):
            raise ServiceValidationError(translation_domain=DOMAIN,
                                         translation_key="skip_room_unknown")

        hass.services.async_register("vacuum", "send_command", refuse)

        with pytest.raises(ServiceValidationError) as exc_info:
            await button.async_press()
        assert exc_info.value.translation_key == "skip_room_unknown"


class TestClassicButtonSetup:

    @pytest.mark.asyncio
    async def test_buttons_follow_the_state_and_favourites_only_this_robots(self, hass, monkeypatch):
        state = {"lastCommand": {"command": "start"}, "cap": {"pmaps": 1}, "pmaps": [{"p1": "v1"}]}
        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": state}}
        entry = MagicMock()
        entry.options = {}
        # The favourite check runs on the entry (4.5.0); run what it hands.
        entry_tasks_via_hass(entry, hass)
        data = entry.runtime_data
        data.connection_type = ConnectionType.LOCAL_PUSH
        data.roomba, data.blid, data.has_cloud = roomba, "B", True
        data.cloud_coordinator.data = {"favorites": [
            {"favorite_id": "f1", "name": "Mine", "commanddefs": []},
            {"favorite_id": "f2", "name": "Other robot's", "commanddefs": []}]}
        # Imported by button.py from prime_favorites (4.5.0).
        monkeypatch.setattr(btn, "_raw_favorite_is_for", lambda fav, _b: fav["favorite_id"] == "f1")
        from custom_components.roomba_plus import repairs

        monkeypatch.setattr(repairs, "async_check_favorite_multi_command", AsyncMock())
        added = []
        await btn.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        await hass.async_block_till_done()
        names = [type(e).__name__ for e in added]
        assert "RepeatLastMissionButton" in names and "SmartZoneButton" in names
        assert names.count("FavoriteButton") == 1
        # No `cap.mc` in this state: the robot does not offer skipping.
        assert "SkipRoomButton" not in names

        state["cap"]["mc"] = 2
        added.clear()
        await btn.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        await hass.async_block_till_done()
        assert [type(e).__name__ for e in added].count("SkipRoomButton") == 1


class TestPrimeFavouriteSync:

    async def _setup(self, hass, monkeypatch, wanted_ids):
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "PB"})
        entry.add_to_hass(hass)
        coordinator = MagicMock(last_update_success=True)
        listeners = []
        coordinator.async_add_listener = lambda cb: listeners.append(cb) or (lambda: None)
        entry.runtime_data = SimpleNamespace(connection_type=ConnectionType.CLOUD_ONLY, blid="PB",
                                             prime_schedule_coordinator=coordinator)
        monkeypatch.setattr(button_prime, "async_build_prime_buttons", AsyncMock(return_value=[]))
        monkeypatch.setattr(button_prime, "build_prime_dock_buttons", lambda _e: [])
        from custom_components.roomba_plus import prime_coordinator

        monkeypatch.setattr(prime_coordinator, "add_prime_entities_when_available", lambda *a, **k: None)
        wanted = {"ids": list(wanted_ids)}
        monkeypatch.setattr(button_prime, "build_prime_favorite_buttons",
                            lambda _e: [SimpleNamespace(unique_id=f"roomba_plus_PB_favorite_{i}") for i in wanted["ids"]])
        monkeypatch.setattr(btn, "async_remove_stale_entities", lambda *a, **k: 0)
        added = []
        await btn.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        return entry, coordinator, listeners, wanted, added

    @pytest.mark.asyncio
    async def test_new_favourites_appear_and_vanished_ones_leave_the_registry(self, hass, monkeypatch):
        entry, coordinator, listeners, wanted, added = await self._setup(hass, monkeypatch, ["a"])
        reg = er.async_get(hass)
        stale = reg.async_get_or_create("button", DOMAIN, "roomba_plus_PB_favorite_old",
                                        config_entry=entry).entity_id
        wanted["ids"] = ["a", "b"]
        for cb in listeners:
            cb()
        assert {e.unique_id for e in added} >= {"roomba_plus_PB_favorite_a", "roomba_plus_PB_favorite_b"}
        assert reg.async_get(stale) is None

    @pytest.mark.asyncio
    async def test_after_a_failed_refresh_nothing_is_removed(self, hass, monkeypatch):
        """A failed cloud read returns no favourites; removing on that basis
        would delete every favourite button the user has."""
        entry, coordinator, listeners, wanted, _added = await self._setup(hass, monkeypatch, ["a"])
        reg = er.async_get(hass)
        kept = reg.async_get_or_create("button", DOMAIN, "roomba_plus_PB_favorite_old",
                                       config_entry=entry).entity_id
        coordinator.last_update_success = False
        wanted["ids"] = []
        for cb in listeners:
            cb()
        assert reg.async_get(kept) is not None


class TestMaintenanceResetButtons:

    @pytest.mark.asyncio
    async def test_the_pad_reset_records_the_runtime_and_fires_the_event(self, monkeypatch):
        from custom_components.roomba_plus import services

        fired = []
        monkeypatch.setattr(services, "_fire_maintenance_reset_event",
                            lambda _h, _e, part, hr: fired.append((part, hr)))
        b = btn.PadResetButton.__new__(btn.PadResetButton)
        store = MagicMock()
        b._maintenance_store = lambda: store
        b._current_hr = lambda: 222
        b._save = AsyncMock()
        b.hass, b._config_entry = MagicMock(), MagicMock()
        await b.async_press()
        store.reset_pad.assert_called_once_with(222)
        assert fired == [("pad", 222)]

    @pytest.mark.asyncio
    async def test_the_battery_reset_forgets_the_old_pack(self, monkeypatch):
        """4.4.1, @azrael: capacity retention read 573 % after a new pack.
        The store forgets its baseline (MaintenanceStore.reset_battery);
        the robot profile forgets the old pack's estCap series."""
        from custom_components.roomba_plus import services
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore

        monkeypatch.setattr(services, "_fire_maintenance_reset_event", lambda *a: None)
        b = btn.BatteryResetButton.__new__(btn.BatteryResetButton)
        store = MaintenanceStore()
        store.baseline_estcap = 436.0
        profile = RobotProfileStore()
        profile.last_estcap_mah = 436.0
        profile.async_save = AsyncMock()
        b._maintenance_store = lambda: store
        b._current_hr = lambda: 900
        b._save = AsyncMock()
        b.hass, b._config_entry = MagicMock(), MagicMock()
        b._config_entry.runtime_data.robot_profile_store = profile
        await b.async_press()
        assert store.baseline_estcap is None
        assert profile.last_estcap_mah is None
        profile.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_pad_reset_without_a_store_does_nothing(self):
        b = btn.PadResetButton.__new__(btn.PadResetButton)
        b._maintenance_store = lambda: None
        b._current_hr = lambda: 222
        b._save = AsyncMock()
        await b.async_press()
        b._save.assert_not_awaited()

    @pytest.mark.parametrize("store", [None, "store"])
    @pytest.mark.asyncio
    async def test_a_cleaning_task_reset(self, store):
        b = btn._CleaningTaskResetButton.__new__(btn._CleaningTaskResetButton)
        real = MagicMock() if store else None
        b._maintenance_store = lambda: real
        b._task = "bin"
        b._save = AsyncMock()
        b.entity_id = "button.robbie_bin_cleaned"
        if not store:
            with pytest.raises(HomeAssistantError) as exc_info:
                await b.async_press()
            assert exc_info.value.translation_key == "maintenance_store_unavailable"
        else:
            await b.async_press()
        if store:
            real.reset_bin_cleaning.assert_called_once()
            b._save.assert_awaited_once()
        else:
            b._save.assert_not_awaited()


class TestResetButtonsRefreshTheSensors:

    @pytest.mark.asyncio
    async def test_saving_signals_every_entity_of_the_robot(self, monkeypatch):
        """_save used to refresh only the button itself, so the sensors kept
        their old value until the next robot message."""
        from custom_components.roomba_plus.const import maintenance_changed_signal

        sent = []
        monkeypatch.setattr(btn, "async_dispatcher_send", lambda _h, signal: sent.append(signal))
        b = btn.FilterResetButton.__new__(btn.FilterResetButton)
        b._blid = "B"
        b.hass = MagicMock()
        b._config_entry = MagicMock()
        b._maintenance_store = lambda: MagicMock(async_save=AsyncMock())
        await b._save()
        assert sent == [maintenance_changed_signal("B")]


# ── formerly tests/test_button_cloud_parts.py ─────────────────────────
#
# Reset buttons for consumables that exist only as an iRobot cloud counter.
#
# The filter and main brushes have local MaintenanceStore slots; the edge
# brush and dust bag do not, so the cloud counter IS their state and these
# buttons write it directly. They are created only when the account actually
# reports the part, so a robot without a Clean Base gets no bag button
# rather than one that silently does nothing.
#
# Part payloads are a real capture from an i3+ — see
# tests/fixtures/irobot_parts_i3plus.json.

FIXTURES = Path(__file__).parent / "fixtures"


def _parts(exclude: set[str] | None = None) -> list[dict]:
    with open(FIXTURES / "irobot_parts_i3plus.json", encoding="utf-8") as f:
        parts = json.load(f)["parts"]
    return [p for p in parts if p["part_id"] not in (exclude or set())]


def _store(parts: list[dict] | None = None) -> MaintenanceStore:
    store = MaintenanceStore()
    store.hydrate_from_cloud_parts(_parts() if parts is None else parts, 300)
    store.async_save = AsyncMock()
    return store


def _entry(store: MaintenanceStore | None, *, cloud: bool = True) -> MagicMock:
    entry = MagicMock()
    data = entry.runtime_data
    data.blid = "BLID1"
    data.maintenance_store = store
    if cloud:
        data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            return_value={"num_parts": 1, "parts": [{"part_id": "36", "counter": 0}]}
        )
        data.cloud_coordinator.async_request_refresh = AsyncMock()
    else:
        data.cloud_coordinator = None
    return entry


def _robot(*, braava: bool = False, clean_base: bool = True) -> MagicMock:
    """A robot whose REPORTED STATE answers the capability questions.

    `_cloud_part_reset_buttons` now falls back to local capability when
    the cloud has no part record — a bare MagicMock would answer "yes"
    to every `.get()` and make that fallback untestable.
    """
    robot = MagicMock()
    state: dict = {"sku": "m612000" if braava else "i755840"}
    if clean_base:
        state["dock"] = {"fwVer": "1.0"}
    robot.master_state = {"state": {"reported": state}}
    return robot


def _button(cls, entry: MagicMock):
    button = cls.__new__(cls)
    button._config_entry = entry
    button._blid = "BLID1"          # set by the real constructor
    button.hass = MagicMock()
    button.vacuum = MagicMock()
    button.vacuum_state = {"bbrun": {"hr": 300}}
    button.schedule_update_ha_state = MagicMock()
    button._maintenance_store = lambda: entry.runtime_data.maintenance_store
    return button


class TestButtonCreationIsGatedOnTheReportedPart:
    def test_both_buttons_for_a_robot_reporting_both_parts(self):
        buttons = _cloud_part_reset_buttons(_robot(), "BLID1", _entry(_store()))
        assert {type(b).__name__ for b in buttons} == {
            "SideBrushResetButton",
            "CleanBaseBagResetButton",
        }

    def test_no_bag_button_when_the_robot_has_no_clean_base(self):
        """A dockless robot must not get a bag button."""
        store = _store(_parts(exclude={"139"}))
        buttons = _cloud_part_reset_buttons(
            _robot(clean_base=False), "BLID1", _entry(store)
        )
        assert [type(b).__name__ for b in buttons] == ["SideBrushResetButton"]

    def test_a_plain_dock_gets_no_bag_button_though_the_cloud_lists_a_bag(self):
        """#285 (@azrael-229): an i7 on a plain dock, with the cloud
        listing bag part 139, got a bag button for a base it does not have."""
        robot = _robot(clean_base=False)
        robot.master_state["state"]["reported"]["dock"] = {
            "known": True, "pn": None, "state": None, "id": None, "fwVer": None,
            "hwRev": None, "varID": None,
        }
        buttons = _cloud_part_reset_buttons(robot, "BLID1", _entry(_store()))
        assert [type(b).__name__ for b in buttons] == ["SideBrushResetButton"]

    def test_before_the_dock_has_spoken_the_cloud_part_counts(self):
        buttons = _cloud_part_reset_buttons(_robot(clean_base=False), "BLID1", _entry(_store()))
        assert "CleanBaseBagResetButton" in {type(b).__name__ for b in buttons}

    def test_no_side_brush_button_when_that_part_is_absent(self):
        store = _store(_parts(exclude={"36"}))
        buttons = _cloud_part_reset_buttons(
            _robot(braava=True), "BLID1", _entry(store)
        )
        assert [type(b).__name__ for b in buttons] == ["CleanBaseBagResetButton"]

    def test_local_capability_carries_the_gate_without_cloud(self):
        """Classic robots never get consumable_parts, even with a working
        cloud connection. Gating on a cloud record meant they could never
        reset these two counters at all — so the gate falls back to what
        the reported state says the robot has."""
        buttons = _cloud_part_reset_buttons(
            _robot(), "BLID1", _entry(_store(), cloud=False)
        )
        assert {type(b).__name__ for b in buttons} == {
            "SideBrushResetButton",
            "CleanBaseBagResetButton",
        }

    def test_a_braava_still_gets_no_side_brush_button(self):
        """The gate got a fallback, not a hole."""
        buttons = _cloud_part_reset_buttons(
            _robot(braava=True, clean_base=False),
            "BLID1",
            _entry(MaintenanceStore(), cloud=False),
        )
        assert buttons == []

    def test_no_buttons_without_a_maintenance_store(self):
        assert _cloud_part_reset_buttons(_robot(), "BLID1", _entry(None)) == []

    def test_unhydrated_cloud_falls_back_to_local_capability(self):
        """Before the parts endpoint answers — or forever, on Classic —
        the buttons still appear for a robot that has the parts. Their
        press writes the local store, which is what the countdown reads
        when there is no cloud counter."""
        buttons = _cloud_part_reset_buttons(
            _robot(), "BLID1", _entry(MaintenanceStore())
        )
        assert {type(b).__name__ for b in buttons} == {
            "SideBrushResetButton",
            "CleanBaseBagResetButton",
        }


class TestUniqueIdsAndRoles:
    def test_side_brush_identity(self):
        button = _button(SideBrushResetButton, _entry(_store()))
        assert button._attr_translation_key == "reset_side_brush"

    def test_bag_identity(self):
        button = _button(CleanBaseBagResetButton, _entry(_store()))
        assert button._attr_translation_key == "reset_clean_base_bag"

    def test_neither_carries_a_cloud_role_any_more(self):
        """`_cloud_role` belonged to `_CloudPartResetButton`, which put
        the cloud write first and returned before touching the local
        store if it failed. Both buttons now derive from
        `_MaintenanceResetButton`: local write, then a best-effort cloud
        report — the order FilterResetButton has always used."""
        for cls in (SideBrushResetButton, CleanBaseBagResetButton):
            assert not hasattr(cls, "_cloud_role")


class TestPressWritesTheCloudCounter:
    @pytest.mark.asyncio
    async def test_side_brush_press_zeroes_its_own_part_id(self):
        """counter 0 is "this part is new" — the same write the official
        app performs when you confirm a replacement."""
        entry = _entry(_store())
        await _button(SideBrushResetButton, entry).async_press()

        api = entry.runtime_data.cloud_coordinator.api
        api.set_robot_part_counter.assert_awaited_once_with("BLID1", "36", 0)
        entry.runtime_data.cloud_coordinator.async_request_refresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bag_press_zeroes_its_own_part_id(self):
        entry = _entry(_store())
        await _button(CleanBaseBagResetButton, entry).async_press()
        entry.runtime_data.cloud_coordinator.api.set_robot_part_counter.assert_awaited_once_with(
            "BLID1", "139", 0
        )

    @pytest.mark.asyncio
    async def test_press_refreshes_so_the_sensor_updates_immediately(self, monkeypatch):
        """Every entity of the robot re-renders -- not just this button, which
        is what schedule_update_ha_state() used to refresh."""
        from custom_components.roomba_plus import button as button_mod
        from custom_components.roomba_plus.const import maintenance_changed_signal

        sent = []
        monkeypatch.setattr(button_mod, "async_dispatcher_send", lambda _h, signal, *a: sent.append(signal))
        entry = _entry(_store())
        button = _button(SideBrushResetButton, entry)
        await button.async_press()
        assert sent == [maintenance_changed_signal("BLID1")]

    @pytest.mark.asyncio
    async def test_side_brush_press_also_writes_local_store_state(self):
        """A successful press must leave a local baseline behind too, so
        wear-rate/days-until-due survive a later cloud outage instead of
        depending on the next successful poll to re-hydrate them."""
        entry = _entry(_store())
        store = entry.runtime_data.maintenance_store
        await _button(SideBrushResetButton, entry).async_press()

        assert store.side_brush_reset_hr == 300
        assert store.side_brush_reset_at is not None
        store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bag_press_also_writes_local_store_state(self):
        entry = _entry(_store())
        store = entry.runtime_data.maintenance_store
        await _button(CleanBaseBagResetButton, entry).async_press()

        assert store.clean_base_bag_reset_hr == 300
        assert store.clean_base_bag_reset_at is not None
        store.async_save.assert_awaited_once()


class TestPressFailureHandling:
    """A cloud outage must not cost the user their local reset.

    The old contract was the reverse: `_CloudPartResetButton` recorded
    the replacement with iRobot FIRST and returned before touching the
    local store if that failed, warning "could not record replacement".
    That made the whole feature unavailable to Classic robots, which
    never receive consumable_parts at all.

    Both buttons now follow FilterResetButton: write locally, save, then
    report to the cloud best-effort. `_async_push_part_reset_to_cloud`
    catches its own exceptions, so a press never raises either way.
    """

    @pytest.mark.asyncio
    async def test_cloud_outage_still_records_the_reset_locally(self):
        entry = _entry(_store())
        entry.runtime_data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            side_effect=RuntimeError("cloud down")
        )
        store = entry.runtime_data.maintenance_store

        await _button(SideBrushResetButton, entry).async_press()

        assert store.side_brush_reset_hr == 300
        assert store.side_brush_reset_at is not None
        store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_press_never_raises_when_the_cloud_is_down(self):
        """A button press is a user action; an outage must not surface as
        a traceback."""
        entry = _entry(_store())
        entry.runtime_data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            side_effect=RuntimeError("cloud down")
        )
        await _button(CleanBaseBagResetButton, entry).async_press()


class TestTheZoneButtonSendsAZoneAsAZone:
    """@Hardy-196 (i7+): "Esstisch" selected in the cloud zone select, the
    button pressed, nothing cleaned -- every selection went out as `rid`."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    @pytest.mark.asyncio
    async def test_a_selected_zone_goes_out_as_zid(self, monkeypatch):
        picker = SimpleNamespace(
            unique_id="roomba_B_cloud_zone_p1", selected_region_id="31",
            selected_region_type="zid", selected_pmap_info={"pmap_id": "p1"},
        )
        b = _zone_button(monkeypatch, pickers=[picker])
        await b.async_press()
        region = _sent(b)["regions"][0]
        assert (region["region_id"], region["type"]) == ("31", "zid")

    @pytest.mark.asyncio
    async def test_a_room_and_an_older_picker_stay_rid(self, monkeypatch):
        b = _zone_button(monkeypatch, pickers=[_picker("3", "p1")])
        await b.async_press()
        assert _sent(b)["regions"][0]["type"] == "rid"


class TestTheZoneButtonGoesOnTheRecord:
    """@Hardy-196's diagnostics showed the service's region commands and
    not the button's, so his button test could not be told apart."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    @pytest.mark.asyncio
    async def test_the_press_is_recorded_with_its_type(self, monkeypatch):
        picker = SimpleNamespace(
            unique_id="roomba_B_cloud_zone_p1", selected_region_id="21",
            selected_region_type="zid", selected_pmap_info={"pmap_id": "p1"},
        )
        b = _zone_button(monkeypatch, pickers=[picker])
        b._config_entry.runtime_data.sent_commands = []
        await b.async_press()
        (entry,) = b._config_entry.runtime_data.sent_commands
        assert entry["verb"] == "start (zone button)"
        assert entry["payload"]["regions"] == ["21"]
        assert entry["payload"]["region_types"] == ["zid"]


# ── Reset buttons on a j-series: the hours the sensors read ──────────────
#
# @msva17, j9+/j7+: the reset buttons read `bbrun.hr`, which these robots
# do not carry, so every reset recorded 0 hours. See lifetime_hours() and
# its tests in tests/test_const.py.

_J_SERIES_STATE = {
    "bbrun": {"nStuck": 12, "nPanics": 3},
    "runtimeStats": {"hr": 512, "min": 7, "sqft": 1400},
}


def _j_entry(store: MaintenanceStore) -> MagicMock:
    entry = MagicMock()
    entry.runtime_data.blid = "BLID1"
    entry.runtime_data.maintenance_store = store
    # No cloud part record: the push must skip, as it does for these robots.
    entry.runtime_data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
        return_value={"num_parts": 0}
    )
    entry.runtime_data.cloud_coordinator.async_request_refresh = AsyncMock()
    return entry


def _j_button(cls: type, store: MaintenanceStore) -> object:
    button = cls.__new__(cls)
    button._config_entry = _j_entry(store)
    button._blid = "BLID1"
    button.hass = MagicMock()
    button.vacuum = MagicMock()
    button.vacuum_state = dict(_J_SERIES_STATE)
    button.schedule_update_ha_state = MagicMock()
    button._maintenance_store = lambda: store
    return button


class TestResetButtonsOnAJSeries:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cls", "slot", "role", "threshold"),
        [
            (btn.FilterResetButton, "filter", "filter", 60),
            (btn.BrushResetButton, "brush", "main_brush", 200),
            (btn.SideBrushResetButton, "side_brush", "side_brush", 150),
            (btn.CleanBaseBagResetButton, "clean_base_bag", "clean_base_bag", 30),
        ],
    )
    async def test_reset_restores_the_full_budget(
        self, monkeypatch, cls, slot, role, threshold
    ) -> None:
        monkeypatch.setattr(btn, "async_dispatcher_send", lambda *a, **k: None)
        store = MaintenanceStore()
        store.async_save = AsyncMock()
        # Seeded long ago: the part reads as used up before the press.
        setattr(store, f"{slot}_reset_hr", 0)
        assert store.remaining_hours(role, 512, threshold) == 0

        await _j_button(cls, store).async_press()

        assert getattr(store, f"{slot}_reset_hr") == 512
        assert store.remaining_hours(role, 512, threshold) == threshold


class TestCareCleaningButtons:
    """4.3.2 care reminders: four "cleaned" buttons, three of them not on
    a Braava, each recording into its own store field."""

    async def _names(self, hass, monkeypatch, sku, care=True):
        state = {"sku": sku}
        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": state}}
        entry = MagicMock()
        entry.options = {"care_reminders": True} if care else {}
        data = entry.runtime_data
        data.connection_type = ConnectionType.LOCAL_PUSH
        data.roomba, data.blid, data.has_cloud = roomba, "B", False
        added = []
        await btn.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        return [type(e).__name__ for e in added]

    @pytest.mark.asyncio
    async def test_a_vacuum_gets_all_four(self, hass, monkeypatch):
        names = await self._names(hass, monkeypatch, "R980040")
        for cls in ("FilterCleaningResetButton", "BrushesCleaningResetButton",
                    "SideBrushCleaningResetButton", "CliffSensorsCleaningResetButton"):
            assert cls in names

    @pytest.mark.asyncio
    async def test_without_the_option_there_are_none(self, hass, monkeypatch):
        """Opt-in: off by default, and off means no "cleaned" buttons."""
        names = await self._names(hass, monkeypatch, "R980040", care=False)
        for cls in ("FilterCleaningResetButton", "BrushesCleaningResetButton",
                    "SideBrushCleaningResetButton", "CliffSensorsCleaningResetButton"):
            assert cls not in names
        # The replacement and older cleaning buttons stay.
        assert "FilterResetButton" in names and "WheelCleaningResetButton" in names

    @pytest.mark.asyncio
    async def test_a_braava_gets_only_the_cliff_sensors(self, hass, monkeypatch):
        names = await self._names(hass, monkeypatch, "m611020")
        assert "CliffSensorsCleaningResetButton" in names
        for cls in ("FilterCleaningResetButton", "BrushesCleaningResetButton",
                    "SideBrushCleaningResetButton"):
            assert cls not in names

    @pytest.mark.parametrize(("cls", "field"), [
        (btn.FilterCleaningResetButton, "filter_cleaned_at"),
        (btn.BrushesCleaningResetButton, "brushes_cleaned_at"),
        (btn.SideBrushCleaningResetButton, "side_brush_cleaned_at"),
        (btn.CliffSensorsCleaningResetButton, "cliff_sensors_cleaned_at"),
    ])
    @pytest.mark.asyncio
    async def test_each_records_its_own_field_and_leaves_the_counter(self, cls, field):
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore

        store = MaintenanceStore(filter_reset_hr=10, brush_reset_hr=20, side_brush_reset_hr=30)
        b = cls.__new__(cls)
        b._maintenance_store = lambda: store
        b._save = AsyncMock()
        await b.async_press()
        assert getattr(store, field) is not None
        # Cleaning is not replacing: no replacement counter moved.
        assert (store.filter_reset_hr, store.brush_reset_hr, store.side_brush_reset_hr) == (10, 20, 30)
        b._save.assert_awaited_once()

    def test_unique_ids_do_not_collide(self):
        ids = set()
        for cls in (btn.FilterCleaningResetButton, btn.BrushesCleaningResetButton,
                    btn.SideBrushCleaningResetButton, btn.CliffSensorsCleaningResetButton,
                    btn.WheelCleaningResetButton, btn.FilterResetButton):
            with patch.object(btn._MaintenanceResetButton, "__init__", lambda self, *a: None), \
                 patch.object(btn._MaintenanceResetButton, "robot_unique_id", "rid"):
                ids.add(cls(MagicMock(), "B", MagicMock()).unique_id)
        assert len(ids) == 6


class TestPadButtonOnlyWithAPad:
    """4.5.0: "pad replaced" was on every Classic robot, a 980 included,
    and wrote the main-brush counter. Only a Braava gets it now, and a
    robot without a pad loses the one it has."""

    async def _names(self, hass, sku):
        state = {"sku": sku}
        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": state}}
        entry = MagicMock()
        entry.options = {}
        data = entry.runtime_data
        data.connection_type = ConnectionType.LOCAL_PUSH
        data.roomba, data.blid, data.has_cloud = roomba, "PADB", False
        added = []
        await btn.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        return [type(e).__name__ for e in added]

    @pytest.mark.asyncio
    async def test_a_braava_has_it_a_980_does_not(self, hass):
        assert "PadResetButton" in await self._names(hass, "m611020")
        assert "PadResetButton" not in await self._names(hass, "R980020")

    @pytest.mark.asyncio
    async def test_the_980s_old_button_leaves_the_registry(self, hass):
        from homeassistant.helpers import entity_registry as er

        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "PADB"})
        entry.add_to_hass(hass)
        registry = er.async_get(hass)
        registry.async_get_or_create(
            "button", DOMAIN, "roomba_plus_PADB_reset_pad", config_entry=entry,
        )
        await self._names(hass, "R980020")
        assert registry.async_get_entity_id("button", DOMAIN, "roomba_plus_PADB_reset_pad") is None


class TestStartButtonsAreWatched:
    """4.6.0: the zone, favourite and repeat buttons start missions and get
    the command watch."""

    @pytest.mark.asyncio
    async def test_favorite_and_repeat(self, monkeypatch):
        from custom_components.roomba_plus import services as svc
        from custom_components.roomba_plus.button import RepeatLastMissionButton

        watched = AsyncMock(side_effect=_through)
        monkeypatch.setattr(svc, "async_send_watched", watched)

        entry = _make_config_entry(has_cloud=True)
        fav = {"favorite_id": "f1", "name": "Morning", "commanddefs": [{"command": "start"}]}
        btn = FavoriteButton(_make_roomba(), "test_blid", entry, fav)
        btn.hass = MagicMock()
        await btn.async_press()
        assert watched.await_args.args[2] == "favorite"
        btn.vacuum.send_command.assert_awaited_once()

        repeat = RepeatLastMissionButton(_make_roomba(), "test_blid", entry)
        repeat.hass = MagicMock()
        repeat.vacuum_state = {"lastCommand": {"command": "start"}}
        await repeat.async_press()
        assert watched.await_args.args[2] == "repeat_last_mission"
        repeat.vacuum.send_command.assert_awaited()

class TestAFavouriteGetsTheMapsCurrentVersion:
    """Jamd-pt: after a map retrain, a favourite sent the version it was
    saved with; the robot took the start, ran nothing and raised error 224.
    Every room command has resolved the version since 4.2.13."""

    _FAV = {
        "favorite_id": "f1", "name": "Kitchen",
        "commanddefs": [{
            "command": "start", "robot_id": "test_blid", "pmap_id": "P1",
            "user_pmapv_id": "saved", "regions": [{"region_id": "3", "type": "rid"}],
        }],
    }

    @pytest.mark.asyncio
    async def test_the_button(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning as rc
        from custom_components.roomba_plus import services as svc

        monkeypatch.setattr(svc, "async_send_watched", AsyncMock(side_effect=_through))
        monkeypatch.setattr(rc, "resolve_user_pmapv_id", lambda state, cloud, pmap: "current")
        btn = FavoriteButton(_make_roomba(), "test_blid", _make_config_entry(has_cloud=True), self._FAV)
        btn.hass = MagicMock()
        await btn.async_press()
        command, params = btn.vacuum.send_command.await_args.args
        assert params["pmap_id"] == "P1" and params["user_pmapv_id"] == "current"
        # The favourite itself is not changed.
        assert self._FAV["commanddefs"][0]["user_pmapv_id"] == "saved"

    @pytest.mark.asyncio
    async def test_without_an_answer_the_saved_version_goes(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning as rc
        from custom_components.roomba_plus import services as svc

        monkeypatch.setattr(svc, "async_send_watched", AsyncMock(side_effect=_through))
        monkeypatch.setattr(rc, "resolve_user_pmapv_id", lambda state, cloud, pmap: None)
        btn = FavoriteButton(_make_roomba(), "test_blid", _make_config_entry(has_cloud=True), self._FAV)
        btn.hass = MagicMock()
        await btn.async_press()
        assert btn.vacuum.send_command.await_args.args[1]["user_pmapv_id"] == "saved"


async def _through(hass, entry, what, send):
    """An `async_send_watched` that only sends."""
    return await send()


class TestTheSmartZoneButtonIsWatched:
    """4.6.0: the Smart Map zone button starts a mission and is watched."""

    @pytest.mark.asyncio
    async def test_press(self, monkeypatch):
        from custom_components.roomba_plus import services as svc

        seen: list = []

        async def _record(hass, entry, what, send):
            seen.append(what)
            return await send()

        monkeypatch.setattr(svc, "async_send_watched", _record)
        await TestCleanZoneButton().test_the_chosen_zone_starts_on_its_map_with_the_robots_pass_setting(monkeypatch)
        assert seen == ["zone_button"]


class TestRecordDockButton:
    """@jamd-pt kept this as a local patch, lost with every update: the
    dock recorded where the robot stands, for a dock that was moved or a
    drive home the map missed."""

    def _button(self, phase, *, points=((1200.0, -300.0),)):
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        roomba = _make_roomba()
        roomba.master_state = {
            "state": {"reported": {"cleanMissionStatus": {"phase": phase}}}
        }
        entry = _make_config_entry()
        renderer = MapRenderer(RendererConfig())
        for x, y in points:
            renderer.add_pose(x, y, 0)
        entry.runtime_data.renderer = renderer
        entry.runtime_data.blid = "test_blid"
        return btn.RecordDockButton(roomba, "test_blid", entry), renderer

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phase", ["charge", "evac"])
    async def test_on_the_dock_it_records_where_the_robot_stands(self, phase, hass):
        button, renderer = self._button(phase)
        button.hass = hass
        heard = []
        async_dispatcher_connect(
            hass, dock_recorded_signal("test_blid"), lambda: heard.append(True)
        )

        await button.async_press()
        await hass.async_block_till_done()

        assert renderer._dock_mm == (1200.0, -300.0)
        assert heard == [True]  # the map draws it anew and keeps it

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phase", ["run", "hmUsrDock", "stop", None])
    async def test_off_the_dock_it_says_so_and_moves_nothing(self, phase):
        """Mid-room, the last position is the floor, not the dock."""
        button, renderer = self._button(phase)

        with pytest.raises(ServiceValidationError) as exc_info:
            await button.async_press()

        assert exc_info.value.translation_key == "record_dock_not_docked"
        assert renderer._dock_mm is None

    @pytest.mark.asyncio
    async def test_without_a_position_it_says_so(self):
        button, _renderer = self._button("charge", points=())

        with pytest.raises(ServiceValidationError) as exc_info:
            await button.async_press()

        assert exc_info.value.translation_key == "record_dock_no_position"


@pytest.mark.parametrize("key", ["evac", "locate"])
def test_everyday_buttons_have_no_category(key):
    """4.8-3: Empty bin and Find robot sit with the controls, as on Prime."""
    from custom_components.roomba_plus.button import COMMAND_BUTTONS

    assert next(d for d in COMMAND_BUTTONS if d.key == key).entity_category is None
