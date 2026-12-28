"""setup_hints.py: notices for a setup that does not work as meant (4.9.2)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.roomba_plus import _async_clear_repair_issues
from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES, DOMAIN
from custom_components.roomba_plus.models import RoombaData
from tests.fake_irobot_cloud import load_fixture
from custom_components.roomba_plus.setup_hints import (
    NO_MAP_AFTER_SEC,
    async_check_room_names,
    make_refused_room_clean_callback,
    no_map_issue_id,
    refused_issue_id,
    room_names_issue_id,
)

CLASSIC_RECORDINGS = sorted(
    path.name for path in (Path(__file__).parent / "fixtures/recordings").glob("classic_*.json"))


def _entry(hass: Any, *, pmaps: list[Any] | None = None, options: Any = None,
           on_robot: bool = True) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Upstairs", options=options or {})
    entry.add_to_hass(hass)
    reported = {"pmaps": [{"MAP-A": "V1"}]} if on_robot else {}
    entry.runtime_data = RoombaData(
        blid="0123456789ABCDEF",
        roomba=SimpleNamespace(master_state={"state": {"reported": reported}}),
    )
    entry.runtime_data.cloud_coordinator = SimpleNamespace(
        last_update_success=True, asks_for_maps=True, data={"pmaps": pmaps or []},
        regions=[], zones=[], active_pmap_id="MAP-A",
        regions_by_pmap={"MAP-A": {"1": "Kitchen"}},
    )
    entry.runtime_data.umf_aligner = MagicMock(
        room_polygons_umf={"1": [], "21": [], "22": []},
        rid_to_name=lambda: {"1": "Kitchen", "21": "21", "22": "22"},
    )
    return entry


def _issue(hass: Any, issue_id: str) -> Any:
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


class TestRefusedRoomCleans:
    """No recording has a 224 (fake_classic_robot): the messages here have
    what the field reports show, the error beside the command it is for."""

    def _robot(self, hass: Any) -> tuple[Any, Any]:
        entry = _entry(hass)
        listen = make_refused_room_clean_callback(hass, entry)

        def _report(**delta: Any) -> None:
            entry.runtime_data.roomba.master_state["state"]["reported"].update(delta)
            listen({"state": {"reported": delta}})

        return entry, _report

    @staticmethod
    def _refuse(report: Any, at: int, **command: Any) -> None:
        report(lastCommand={"command": "start", "time": at, "pmap_id": "MAP-A", **command})
        for _ in range(3):   # the robot repeats it in every status
            report(cleanMissionStatus={"error": 224, "phase": "charge", "mssnStrtTm": at})

    async def test_three_in_a_row_are_said_once_and_until_one_works(self, hass):
        entry, report = self._robot(hass)
        issue_id = refused_issue_id(entry.entry_id)
        self._refuse(report, 100)
        self._refuse(report, 200)
        assert _issue(hass, issue_id) is None
        self._refuse(report, 300)
        issue = _issue(hass, issue_id)
        assert issue.translation_key == "room_cleans_refused"
        assert issue.translation_placeholders == {"name": "Upstairs", "count": "3"}

        # The next start: on its way for a second it proves nothing.
        now = dt_util.utcnow().timestamp()
        report(cleanMissionStatus={"error": 0, "phase": "run", "mssnStrtTm": now})
        assert _issue(hass, issue_id) is not None
        report(cleanMissionStatus={"error": 0, "phase": "run", "mssnStrtTm": now - 180})
        assert _issue(hass, issue_id) is None
        self._refuse(report, 400)
        assert _issue(hass, issue_id) is None, "it counts from the start again"

    async def test_a_clean_that_worked_in_between_starts_the_count_again(self, hass):
        entry, report = self._robot(hass)
        started = dt_util.utcnow().timestamp() - 600
        for at in (100, 200):
            self._refuse(report, at)
        report(cleanMissionStatus={"error": 0, "phase": "run", "mssnStrtTm": started})
        self._refuse(report, 300)
        assert _issue(hass, refused_issue_id(entry.entry_id)) is None

    @pytest.mark.parametrize("message", [
        None, {}, {"state": None}, {"state": {"reported": {"batPct": 5}}},
        {"state": {"reported": {"cleanMissionStatus": None}}},
    ])
    async def test_other_messages_are_left_alone(self, hass, message):
        entry = _entry(hass)
        make_refused_room_clean_callback(hass, entry)(message)
        assert not ir.async_get(hass).issues

    async def test_a_clean_without_a_map_is_no_room_clean(self, hass):
        entry, report = self._robot(hass)
        for at in (1, 2, 3):
            self._refuse(report, at, pmap_id=None)
        assert _issue(hass, refused_issue_id(entry.entry_id)) is None


class TestRoomNames:
    async def test_the_rooms_without_a_name_are_listed_until_they_have_one(self, hass):
        entry = _entry(hass, pmaps=[{}])
        async_check_room_names(hass, entry)
        issue = _issue(hass, room_names_issue_id(entry.entry_id))
        assert issue.translation_key == "rooms_without_names"
        assert issue.translation_placeholders == {
            "name": "Upstairs", "count": "2", "rooms": "21, 22"}
        hass.config_entries.async_update_entry(
            entry, options={CONF_SMART_ZONE_ALIASES: {"21": "Hall", "22": "Bath"}})
        async_check_room_names(hass, entry)
        assert _issue(hass, room_names_issue_id(entry.entry_id)) is None

    async def test_an_account_without_this_robots_map(self, hass):
        entry = _entry(hass)
        async_check_room_names(hass, entry)
        issue = _issue(hass, room_names_issue_id(entry.entry_id))
        assert issue.translation_key == "account_without_map"
        # An account that cannot be asked says nothing about its maps.
        entry.runtime_data.cloud_coordinator.last_update_success = False
        entry.runtime_data.cloud_coordinator.data = {"pmaps": [{}]}
        async_check_room_names(hass, entry)
        assert _issue(hass, room_names_issue_id(entry.entry_id)) is issue

    async def test_a_start_without_the_cloud_claims_nothing(self, hass):
        entry = _entry(hass)
        entry.runtime_data.cloud_coordinator.last_update_success = False
        async_check_room_names(hass, entry)
        assert not ir.async_get(hass).issues

    async def test_a_robot_without_a_saved_map_misses_nothing(self, hass):
        entry = _entry(hass, on_robot=False)
        async_check_room_names(hass, entry)
        assert not ir.async_get(hass).issues

    async def test_without_an_account_the_naming_form_asks(self, hass):
        entry = _entry(hass)
        entry.runtime_data.cloud_coordinator = None
        async_check_room_names(hass, entry)
        assert not ir.async_get(hass).issues

    async def test_unloading_takes_the_notices_along(self, hass):
        entry = _entry(hass)
        async_check_room_names(hass, entry)
        _async_clear_repair_issues(hass, entry)
        assert not ir.async_get(hass).issues


@pytest.mark.asyncio
async def test_a_set_up_robot_raises_both(
    hass, monkeypatch, aioclient_mock, enable_custom_integrations,
):
    """The wiring: setup and refresh for the account, messages for 224."""
    from tests.fake_irobot_cloud import i3plus_cloud, idle_on_the_i3plus_map
    from tests.replay import Replay

    cloud = i3plus_cloud()
    cloud.install(aioclient_mock)
    replay = Replay(hass, monkeypatch)
    entry = await replay.setup(idle_on_the_i3plus_map(), cloud=cloud)
    names = room_names_issue_id(entry.entry_id)
    try:
        assert _issue(hass, names) is None
        pmaps, cloud.pmaps[entry.data["blid"]] = cloud.pmaps[entry.data["blid"]], []
        await entry.runtime_data.cloud_coordinator.async_refresh()
        await hass.async_block_till_done()
        assert _issue(hass, names).translation_key == "account_without_map"

        # A reload clears it, and finds it again.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert _issue(hass, names).translation_key == "account_without_map"
        cloud.pmaps[entry.data["blid"]] = pmaps

        for at in (100, 200, 300):
            replay.send({"lastCommand": {"command": "start", "time": at, "pmap_id": "MAP-A"}})
            replay.send({"cleanMissionStatus": {"error": 224, "phase": "charge", "cycle": "none"}})
        assert _issue(hass, refused_issue_id(entry.entry_id)) is not None
    finally:
        await replay.unload()


class TestNoSavedMap:
    """#332: an i3 without a saved map had no map entity and no word why."""

    I3 = {
        "cap": {"maps": 3, "pmaps": 6}, "batPct": 100,
        "cleanMissionStatus": {"cycle": "none", "phase": "charge", "nMssn": 4, "error": 0,
                               "notReady": 0, "mssnStrtTm": 0, "initiator": "none"},
    }

    async def _set_up(self, hass, monkeypatch, state, freezer, **options):
        from tests.replay import Replay

        replay = Replay(hass, monkeypatch)
        entry = await replay.setup(state, options=options)
        await replay.run_timers_until(NO_MAP_AFTER_SEC + 1, freezer)
        return replay, entry, no_map_issue_id(entry.entry_id)

    @pytest.mark.asyncio
    async def test_it_is_said_and_the_first_map_reloads_once(
        self, hass, monkeypatch, enable_custom_integrations, freezer,
    ):
        replay, entry, issue_id = await self._set_up(hass, monkeypatch, self.I3, freezer)
        try:
            assert _issue(hass, issue_id).translation_key == "no_saved_map"
            runtime = entry.runtime_data
            assert not runtime.capabilities.has_smart_map
            replay.send({"pmaps": [{"MAP-A": "260918T160000"}]})
            assert _issue(hass, issue_id) is None
            await replay.run_timers_until(NO_MAP_AFTER_SEC + 600, freezer)
            assert entry.runtime_data is runtime, "not before it has been docked for 15 minutes"
            await replay.run_timers_until(NO_MAP_AFTER_SEC + 1000, freezer)
            assert entry.runtime_data is not runtime
            assert entry.runtime_data.map_capability.value == "smart"
            assert _issue(hass, issue_id) is None
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_reload_without_the_map_option_takes_it_away(
        self, hass, monkeypatch, enable_custom_integrations, freezer,
    ):
        replay, entry, issue_id = await self._set_up(hass, monkeypatch, self.I3, freezer)
        try:
            assert _issue(hass, issue_id) is not None
            hass.config_entries.async_update_entry(entry, options={"map_enabled": False})
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert _issue(hass, issue_id) is None
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("state", "options"), [
        ({"cap": {"pose": 1, "pmaps": 4}}, {}),     # has a live map without one
        ({"cap": {"maps": 1, "pmaps": 0}}, {}),     # cannot keep a map
        ({"cap": {"pmaps": None}}, {}),
        ({"cap": {"maps": 4}}, {}),                 # Combo Essential
        ({}, {"map_enabled": False}),               # switched off by the user
        ({"pmaps": [{"MAP-A": "260918T160000"}]}, {}),
    ])
    async def test_others_are_not_asked(
        self, hass, monkeypatch, enable_custom_integrations, freezer, state, options,
    ):
        replay, _entry_, issue_id = await self._set_up(
            hass, monkeypatch, {**self.I3, **state}, freezer, **options)
        try:
            assert _issue(hass, issue_id) is None
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", CLASSIC_RECORDINGS)
    async def test_no_recorded_robot_is_told_to_save_a_map(
        self, hass, monkeypatch, enable_custom_integrations, freezer, name,
    ):
        """They have one, or keep none: the Combo Essential was asked
        (review of 4.9.2)."""
        state = load_fixture(f"recordings/{name}")["initial"]
        replay, _entry_, issue_id = await self._set_up(hass, monkeypatch, state, freezer)
        try:
            assert _issue(hass, issue_id) is None
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_the_account_is_not_blamed_for_maps_it_was_not_asked_for(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """A first map saved after setup: until the reload the coordinator
        asks for none (review of 4.9.2)."""
        from tests.fake_irobot_cloud import i3plus_cloud, idle_on_the_i3plus_map
        from tests.replay import Replay

        cloud = i3plus_cloud()
        cloud.install(aioclient_mock)
        state = idle_on_the_i3plus_map()
        first_map = state.pop("pmaps")
        state["cap"] = {**state["cap"], "pose": 1}
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup(state, cloud=cloud)
        try:
            replay.send({"pmaps": first_map})
            await entry.runtime_data.cloud_coordinator.async_refresh()
            await hass.async_block_till_done()
            assert entry.runtime_data.cloud_coordinator.last_update_success
            assert cloud.calls(r"/pmaps$") == 0
            assert _issue(hass, room_names_issue_id(entry.entry_id)) is None
        finally:
            await replay.unload()
