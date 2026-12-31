"""favorites.py: running a saved favourite on either generation.

Moved here with the code (4.7-7) from test_button.py and
test_button_prime.py: the runners are not entity code, and the
run_favorite action reaches them without a platform module.
"""

from __future__ import annotations

from roombapy_prime import CloudError
from tests.config_entries import make_entry
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.clients import classic_client, prime_client
from tests.runtime_data import runtime_data


def _favorite(fav_id="f1", name="Evening", commands=None, robot="BLID"):
    """A Prime favourite as roombapy-prime parses it, for robot `robot`."""
    if commands is None:
        commands = [MagicMock(asset_id=robot)] if robot else []
    favorite = MagicMock(favorite_id=fav_id, command_defs=commands,
                         is_deleted=False, is_hidden=False)
    favorite.name = name
    return favorite


def _entry(favorites=None):
    entry = make_entry()
    entry.runtime_data.blid = "BLID"
    entry.runtime_data.prime_rest = prime_client()
    entry.runtime_data.prime_rest.get_favorites = AsyncMock(return_value=favorites or [])
    entry.runtime_data.prime_robot = prime_client()
    entry.runtime_data.prime_robot.send_routine_command_via_cmd_topic = AsyncMock(return_value=True)
    return entry


def _make_roomba():
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {}}}
    return roomba


_CLASSIC_FAV = {
    "favorite_id": "f1", "name": "Kitchen",
    "commanddefs": [{
        "command": "start", "robot_id": "test_blid", "pmap_id": "P1",
        "user_pmapv_id": "saved", "regions": [{"region_id": "3", "type": "rid"}],
    }],
}


class TestPrimeFavorites:

    @pytest.mark.asyncio
    async def test_running_by_id_sends_the_commands(self):
        from custom_components.roomba_plus.favorites import async_run_favorite

        command = MagicMock()
        entry = _entry([_favorite("f1", commands=[command])])

        assert await async_run_favorite(entry, "f1") is True
        entry.runtime_data.prime_robot.send_routine_command_via_cmd_topic \
            .assert_awaited_once_with(command)

    @pytest.mark.asyncio
    async def test_an_unknown_id_reports_failure(self):
        """Rather than silently doing nothing. The service turns this
        into an error the user sees -- a favourite that quietly does not
        run is the failure this whole feature was shaped to avoid."""
        from custom_components.roomba_plus.favorites import async_run_favorite

        assert await async_run_favorite(_entry([_favorite("f1")]), "f9") is False

    @pytest.mark.asyncio
    async def test_a_favourite_with_no_commands_reports_failure(self):
        from custom_components.roomba_plus.favorites import async_run_favorite

        assert await async_run_favorite(_entry([_favorite("f1", commands=[])]), "f1") is False


    @pytest.mark.asyncio
    async def test_running_a_favorite_without_a_robot_reports_failure(self):
        from custom_components.roomba_plus.favorites import async_run_favorite

        entry = make_entry(runtime_data=runtime_data(prime_robot=None, prime_rest=None))
        assert await async_run_favorite(entry, "Kitchen") is False

    @pytest.mark.asyncio
    async def test_an_unreadable_favorite_list_reports_failure(self):
        from custom_components.roomba_plus.favorites import async_run_favorite

        robot = prime_client()
        robot.get_favorites = AsyncMock(side_effect=CloudError("cloud down"))
        entry = make_entry(runtime_data=runtime_data(prime_robot=robot, prime_rest=robot))
        assert await async_run_favorite(entry, "Kitchen") is False




class TestClassicFavorites:

    @pytest.mark.asyncio
    async def test_the_run_favorite_action(self, monkeypatch):
        from types import SimpleNamespace

        from custom_components.roomba_plus import room_cleaning as rc
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        monkeypatch.setattr(rc, "resolve_user_pmapv_id", lambda state, cloud, pmap: "current")
        roomba = _make_roomba()
        entry = make_entry(runtime_data=runtime_data(
            roomba=roomba, blid="test_blid",
            cloud_coordinator=SimpleNamespace(data={"favorites": [_CLASSIC_FAV]}),
        ))
        assert await async_run_classic_favorite(MagicMock(), entry, "f1") is True
        _command, params = roomba.send_command.await_args.args
        assert params["user_pmapv_id"] == "current"


    @staticmethod
    def _entry(roomba, favorites):
        return make_entry(runtime_data=runtime_data(
            roomba=roomba, blid="test_blid",
            cloud_coordinator=SimpleNamespace(
                data=None if favorites is None else {"favorites": favorites}),
        ))

    @pytest.mark.asyncio
    async def test_without_the_cloud_list_nothing_is_sent(self):
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        roomba = _make_roomba()
        assert await async_run_classic_favorite(MagicMock(), self._entry(roomba, None), "f1") is False
        roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_favourite_without_commands_sends_nothing(self):
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        roomba = _make_roomba()
        favorites = [{"favorite_id": "f0", "commanddefs": [{"command": "start"}]},
                     {"favorite_id": "f1", "commanddefs": []}]
        assert await async_run_classic_favorite(MagicMock(), self._entry(roomba, favorites), "f1") is False
        roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_only_the_first_of_several_commands_is_sent(self, monkeypatch, caplog):
        from custom_components.roomba_plus import room_cleaning as rc
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        monkeypatch.setattr(rc, "resolve_user_pmapv_id", lambda state, cloud, pmap: "current")
        roomba = _make_roomba()
        second = dict(_CLASSIC_FAV["commanddefs"][0], pmap_id="P2")
        favorite = dict(_CLASSIC_FAV, commanddefs=[*_CLASSIC_FAV["commanddefs"], second])
        with caplog.at_level("WARNING"):
            assert await async_run_classic_favorite(
                MagicMock(), self._entry(roomba, [favorite]), "f1") is True
        roomba.send_command.assert_awaited_once()
        assert roomba.send_command.await_args.args[1]["pmap_id"] == "P1"
        assert "only the first is sent" in caplog.text

    @pytest.mark.asyncio
    async def test_another_robots_favourite_is_not_run(self):
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        roomba = _make_roomba()
        theirs = dict(_CLASSIC_FAV, commanddefs=[
            dict(_CLASSIC_FAV["commanddefs"][0], robot_id="0123456789ABCDEF")])
        assert await async_run_classic_favorite(MagicMock(), self._entry(roomba, [theirs]), "f1") is False
        roomba.send_command.assert_not_awaited()
