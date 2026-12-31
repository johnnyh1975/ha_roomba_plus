"""The suction level a Prime start from Home Assistant carries (4.8-13)."""

from __future__ import annotations

from tests.config_entries import make_entry
from tests.conftest import hass_mock
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roomba_plus import prime_start_choice as choice
from custom_components.roomba_plus.models import RoombaData
from tests.clients import classic_client

BLID = "0123456789ABCDEF"


def _entry(last_command=None, pick=None, shadows=True):
    data = RoombaData(blid=BLID, prime_suction_pick=pick)
    if shadows:
        body = {}
        if last_command is not None:
            body["rw-software"] = {"lastCommand": last_command}
        data.prime_status_coordinator = SimpleNamespace(data=body)
    return make_entry(runtime_data=data)


class TestTheLastStart:
    def test_only_a_start_counts(self):
        assert choice.last_start_command(_entry({"command": "washpad"})) is None
        assert choice.last_start_command(_entry({"command": "start", "time": 1})).time == 1

    def test_a_classic_robot_keeps_it_in_its_state(self):
        entry = _entry(shadows=False)
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"lastCommand": {"command": "start", "time": 3}}}}
        assert choice.start_marker(entry) == 3

    def test_a_start_without_a_time_is_told_apart_by_its_whole_command(self):
        marker = choice.start_marker(_entry({"command": "start", "params": {"suctionLevel": 2}}))
        assert marker == '{"command": "start", "params": {"suctionLevel": 2}}'
        assert choice.start_marker(_entry(None)) is None


class TestTheLevel:
    def test_the_top_of_the_params_first_then_the_first_region(self):
        assert choice.suction_from_last_start(_entry(
            {"command": "start", "params": {"suctionLevel": 3}, "regions": [
                {"params": {"suctionLevel": 4}}]})) == 3
        assert choice.suction_from_last_start(_entry(
            {"command": "start", "regions": [{"params": {"suctionLevel": 4}}]})) == 4

    @pytest.mark.parametrize("value", [None, 0, True, "3"])
    def test_no_usable_level_is_none(self, value):
        assert choice.suction_from_last_start(_entry(
            {"command": "start", "params": {"suctionLevel": value}})) is None
        assert choice.suction_from_last_start(_entry(None)) is None

    def test_a_pick_holds_until_the_robot_starts_again(self):
        entry = _entry({"command": "start", "time": 1, "params": {"suctionLevel": 4}})
        choice.set_prime_suction_pick(None, entry, 2)
        assert choice.prime_suction_choice(entry) == 2

        entry.runtime_data.prime_status_coordinator.data["rw-software"] = {
            "lastCommand": {"command": "start", "time": 2, "params": {"suctionLevel": 3}}}
        assert choice.prime_suction_choice(entry) == 3

    def test_a_pick_tells_the_select_and_the_fan_speed(self):
        entry = _entry({"command": "start", "time": 1})
        with patch.object(choice, "async_dispatcher_send") as send:
            choice.set_prime_suction_pick(MagicMock(), entry, 4)
        assert send.call_args.args[1] == f"roomba_plus_suction_pick_{BLID}"


class TestAPickIsSentOnlyWhereItCan:
    def test_the_last_starts_level_is_shown_not_sent(self):
        """Review before 4.8.0 (F2)."""
        entry = _entry({"command": "start", "time": 1, "params": {"suctionLevel": 4}})
        assert choice.prime_suction_choice(entry) == 4
        assert choice.prime_suction_pick_level(entry) is None

    @pytest.mark.parametrize("count", [0, 1])
    def test_a_robot_without_suction_levels_carries_none(self, count):
        """Review before 4.8.0 (F8): the app sends none there. One level
        is no choice either (independent review 8.12., finding 2)."""
        entry = _entry({"command": "start", "time": 1}, pick=(3, 1))
        with patch.object(choice, "get_prime_capability_flags",
                   return_value=(SimpleNamespace(suction_lvl=count), None)):
            assert choice.prime_suction_pick_level(entry) is None
        assert choice.prime_suction_pick_level(entry) == 3


class TestARestartKeepsThePick:
    """The select stores the pick and the start it was made after."""

    def _select(self, entry):
        from custom_components.roomba_plus import select_prime as sp

        description = next(d for d in sp.PRIME_SELECTS if d.key == "prime_suction_level")
        entry.entry_id = "e"
        entry.title = "Robot"
        return sp.PrimeSuctionLevelSelect(BLID, entry, description)

    def test_the_pick_is_stored_with_its_start(self):
        entry = _entry({"command": "start", "time": 9}, pick=(3, 9))
        assert self._select(entry).extra_restore_state_data.as_dict() == {
            "level": 3, "choice_base": 9}
        assert self._select(_entry(None)).extra_restore_state_data is None

    @pytest.mark.asyncio
    async def test_a_restored_pick_is_picked_again(self):
        from homeassistant.helpers.restore_state import RestoredExtraData

        entry = _entry({"command": "start", "time": 9})
        entry.runtime_data.prime_status_coordinator.async_add_listener = MagicMock()
        select = self._select(entry)
        select.hass = hass_mock()
        with (
            patch("custom_components.roomba_plus.entity.IRobotEntity.async_added_to_hass",
                  new=AsyncMock()),
            patch.object(type(select), "async_get_last_extra_data",
                         new=AsyncMock(return_value=RestoredExtraData(
                             {"level": 4, "choice_base": 9}))),
            patch("homeassistant.helpers.dispatcher.async_dispatcher_connect",
                  return_value=lambda: None),
        ):
            await select.async_added_to_hass()

        assert entry.runtime_data.prime_suction_pick == (4, 9)
        assert select.current_option == "deep"


def _wet_entry(last_command=None, pick=None, pp_wet_lvl=3):
    from custom_components.roomba_plus.models import ConnectionType

    entry = _entry(last_command)
    entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
    entry.runtime_data.prime_wetness_pick = pick
    entry.runtime_data.prime_status_coordinator.data["classic"] = {"cap": {"ppWetLvl": pp_wet_lvl}}
    return entry


class TestTheWetnessPick:
    """4.9.0b3: the pad wetness is a pick sent with the next start, as
    the suction level; the select no longer writes rw-settings."""

    def test_the_last_start_s_wetness_at_the_top_then_in_a_room(self):
        assert choice.wetness_from_last_start(_wet_entry(
            {"command": "start", "params": {"padWetness": {"reusable": 2}}})) == 2
        assert choice.wetness_from_last_start(_wet_entry(
            {"command": "start", "regions": [
                {"params": {"suctionLevel": 2}}, {"params": {"padWetness": {"padPlate": 3}}}]})) == 3
        assert choice.wetness_from_last_start(_wet_entry(
            {"command": "start", "params": {"padWetness": {"padPlate": True}}})) is None

    def test_a_pick_holds_until_the_robot_starts_again(self):
        entry = _wet_entry({"command": "start", "time": 1})
        choice.set_prime_wetness_pick(None, entry, 2)
        assert choice.prime_wetness_pick_level(entry) == 2
        assert choice.prime_wetness_choice(entry) == 2

        entry.runtime_data.prime_status_coordinator.data["rw-software"] = {"lastCommand": {
            "command": "start", "time": 2, "params": {"padWetness": {"padPlate": 1}}}}
        assert choice.prime_wetness_pick_level(entry) is None
        assert choice.prime_wetness_choice(entry) == 1

    @pytest.mark.parametrize(("pp_wet_lvl", "pick", "sent"), [
        (None, 2, None), (1, 2, None), (2, 3, None), (2, 2, 2), (3, 3, 3),
    ])
    def test_only_a_level_the_robot_has_is_sent(self, pp_wet_lvl, pick, sent):
        entry = _wet_entry({"command": "start", "time": 1}, pick=(pick, 1), pp_wet_lvl=pp_wet_lvl)
        assert choice.prime_wetness_pick_level(entry) == sent

    def test_a_pick_tells_the_select(self):
        entry = _wet_entry({"command": "start", "time": 1})
        with patch.object(choice, "async_dispatcher_send") as send:
            choice.set_prime_wetness_pick(MagicMock(), entry, 1)
        assert send.call_args.args[1] == f"roomba_plus_wetness_pick_{BLID}"
