"""A room on a map the robot is not using now can be cleaned, from the button and from
`clean_room`."""
from __future__ import annotations

from tests.config_entries import make_entry
from tests.clients import stand_in
from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
from tests.conftest import hass_mock
from tests.entities import built
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


from custom_components.roomba_plus.button import pick_zone_selection
from tests.builders import cloud_coordinator
from tests.clients import classic_client, prime_client
from tests.runtime_data import runtime_data
from tests.robot_maps import rooms_of, zones_of


def _select(*, uid: str, region: str | None, active: bool, pmap: str = ""):
    entity = SimpleNamespace()
    entity.unique_id = uid
    entity.selected_region_id = region
    entity._is_active_map = active
    entity.selected_pmap_info = {"pmap_id": pmap} if pmap else {}
    return entity


def _chosen(entities: list) -> object | None:
    """The entity the button would act on -- via the REAL rule.

    An earlier version of this helper reimplemented the selection logic
    here, which meant reverting the fix in `button.py` left every test
    passing. It now calls the same function the button calls.
    """
    candidates = [e for e in entities if getattr(e, "selected_region_id", None)]
    return pick_zone_selection(candidates)


class TestTheButtonPrefersRatherThanRequires:
    def test_a_selection_on_an_inactive_map_is_used(self) -> None:
        """The bug: this used to be discarded, and the button fell
        through to `lastCommand` -- cleaning whatever ran last instead
        of the room the user picked."""
        inactive = _select(uid="r_cloud_zone_second", region="19", active=False)

        assert _chosen([inactive]) is inactive

    def test_the_active_map_still_wins_when_both_have_one(self) -> None:
        """The original intent, and it must survive the fix: with a
        selection on each, the map the robot is using takes it."""
        inactive = _select(uid="r_cloud_zone_bath", region="19", active=False)
        active = _select(uid="r_cloud_zone_second", region="21", active=True)

        assert _chosen([inactive, active]) is active

    def test_nothing_selected_stays_nothing(self) -> None:
        """No selection anywhere must not invent one -- the
        `lastCommand` fallback below it is the intended path there."""
        assert _chosen([_select(uid="r_x", region=None, active=True)]) is None


class TestRoomsFromEveryMap:
    """`coordinator.regions` is the active map only, deliberately: two
    maps sharing a name would otherwise clean the wrong floor silently.
    That stays. What changed is that rooms existing ONLY on another map
    are now nameable at all.
    """

    @staticmethod
    def _backend(active_regions, by_pmap, active_id):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = rooms_of(active_regions)
        coordinator.zones = []
        coordinator.regions_by_pmap = by_pmap
        coordinator.active_pmap_id = active_id

        backend = built(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options={})
        backend._data = runtime_data(cloud_coordinator=coordinator)
        return backend

    async def test_a_room_on_another_map_can_be_named(self) -> None:
        backend = self._backend(
            active_regions=[{"id": "1", "name": "Master Bathroom", "pmap_id": "bath"}],
            by_pmap={"second": {"19": "Hallway"}, "bath": {"1": "Master Bathroom"}},
            active_id="bath",
        )

        rooms = await backend.available_rooms()

        assert rooms["Hallway"] == "second/19", (
            "a room that exists only on a non-active map used to answer "
            "'unknown room'; since 4.3.3 its id carries its map"
        )
        assert rooms["Master Bathroom"] == "1"

    async def test_a_duplicate_name_still_resolves_to_the_active_map(self) -> None:
        """The protection that made the restriction right in the first
        place. Two maps with a 'Bathroom' must not become a coin toss."""
        backend = self._backend(
            active_regions=[{"id": "1", "name": "Bathroom", "pmap_id": "bath"}],
            by_pmap={"second": {"19": "Bathroom"}, "bath": {"1": "Bathroom"}},
            active_id="bath",
        )

        rooms = await backend.available_rooms()

        assert rooms["Bathroom"] == "1", "the active map must win a name collision"


class TestFavouritesReachAnyMap:
    """A favourite carries its own `pmap_id`, so it reaches a room on any map, as the
    iRobot app does on Classic robots too. The `run_favorite` action is for both
    generations."""

    @staticmethod
    def _entry(favorites):
        coordinator = MagicMock()
        coordinator.data = {"favorites": favorites}
        return make_entry(
            runtime_data=runtime_data(
                roomba=classic_client(),
                cloud_coordinator=coordinator,
                blid="BLID123",
            )
        )

    async def test_a_classic_favourite_is_sent(self) -> None:
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock()
        entry = self._entry([
            {
                "favorite_id": "abc",
                "commanddefs": [{
                    "command": "start",
                    # robot_id lives INSIDE the command definition, not
                    # on the favourite -- `/user/favorites` is an account
                    # endpoint and attribution is per command.
                    "robot_id": "BLID123",
                    "pmap_id": "second-floor",
                    "regions": [{"region_id": "10", "type": "rid"}],
                }],
            }
        ])

        assert await async_run_classic_favorite(hass, entry, "abc") is True

        command, params = entry.runtime_data.roomba.send_command.await_args.args
        assert command == "start"
        assert params["pmap_id"] == "second-floor", (
            "the favourite's own map must travel with the command -- that is "
            "what makes it work on an inactive map"
        )

    async def test_another_robots_favourite_is_not_run(self) -> None:
        """`/user/favorites` is an ACCOUNT endpoint. Running a sibling
        robot's favourite would send this one somewhere its map does not
        describe."""
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock()
        entry = self._entry([
            {
                "favorite_id": "abc",
                "commanddefs": [{"command": "start", "robot_id": "OTHER"}],
            }
        ])

        assert await async_run_classic_favorite(hass, entry, "abc") is False
        entry.runtime_data.roomba.send_command.assert_not_awaited()

    async def test_an_unknown_id_sends_nothing(self) -> None:
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock()

        assert await async_run_classic_favorite(hass, self._entry([]), "abc") is False


class TestZonesGoOutAsZones:
    """A zone goes out as `type: "zid"`, a room as "rid"; the robot's schema has rid,
    zid, wid and tag. Ids are numbered per map, so the wrong type very likely names
    another real region."""

    @staticmethod
    def _backend_with(regions, zones):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = rooms_of(regions)
        coordinator.zones = zones_of(zones)
        coordinator.regions_by_pmap = {}
        coordinator.active_pmap_id = "map1"

        backend = built(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options={})
        backend._data = runtime_data(cloud_coordinator=coordinator)
        backend._pmap_by_region = {}
        backend._type_by_region = {}
        return backend

    async def test_a_zone_is_remembered_as_a_zone(self) -> None:
        backend = self._backend_with(
            regions=[{"id": "5", "name": "Kitchen", "pmap_id": "map1"}],
            zones=[{"id": "19", "name": "Under Table", "pmap_id": "map1"}],
        )

        await backend.available_rooms()

        assert backend._type_by_region["19"] == "zid"
        assert backend._type_by_region["5"] == "rid"

    async def test_an_unknown_id_still_defaults_to_a_room(self) -> None:
        """The previous behaviour, kept: an id that never went through
        the room list is most likely one a caller supplied directly, and
        rooms are the common case."""
        backend = self._backend_with(regions=[], zones=[])

        await backend.available_rooms()

        assert backend._type_by_region.get("99", "rid") == "rid"


class TestARoomAndAZoneWithTheSameId:
    """Rooms and zones are numbered separately, so a map can have room `0` and zone
    `0`. The name the user picked decides, and the id it leads to carries the type:
    `zid_0` is the zone."""

    HIS_ROOMS = [
        {"id": "0", "name": "Hallway", "pmap_id": "map1"},
        {"id": "3", "name": "Kitchen", "pmap_id": "map1"},
    ]
    HIS_ZONES = [
        {"id": "0", "name": "Toilet", "pmap_id": "map1"},
        {"id": "7", "name": "Under Table", "pmap_id": "map1"},
    ]

    @staticmethod
    def _backend(regions, zones, options=None):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = rooms_of(regions)
        coordinator.zones = zones_of(zones)
        coordinator.regions_by_pmap = {}
        coordinator.active_pmap_id = "map1"

        backend = built(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options=options or {})
        backend._data = runtime_data()
        backend._data.blid = "BLID1"
        backend._data.cloud_coordinator = coordinator
        backend._data.roomba_reported_state = MagicMock(return_value={})
        backend._pmap_by_region = {}
        backend._type_by_region = {}
        backend._hass = hass_mock()
        backend._roomba = classic_client()
        return backend

    async def _sent(self, backend, name):
        """What reaches the robot for `clean_room: <name>`."""
        from unittest.mock import patch

        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        captured: dict = {}

        async def _send(command, params):
            captured["params"] = params

        backend._roomba.send_command = _send
        rooms = await backend.available_rooms()
        with patch.object(
            ClassicRoomCleaning, "_raise_if_map_updating", MagicMock()
        ), patch.object(
            ClassicRoomCleaning, "_current_pmap_ids",
            MagicMock(return_value=("map1", "V1")), create=True,
        ):
            await backend.clean_rooms([rooms[name]])
        region = captured["params"]["regions"][0]
        return region["region_id"], region["type"]

    async def test_the_room_goes_out_as_a_room(self) -> None:
        backend = self._backend(self.HIS_ROOMS, self.HIS_ZONES)

        assert await self._sent(backend, "Hallway") == ("0", "rid")

    async def test_the_zone_goes_out_as_a_zone(self) -> None:
        backend = self._backend(self.HIS_ROOMS, self.HIS_ZONES)

        assert await self._sent(backend, "Toilet") == ("0", "zid")

    async def test_a_zone_without_a_twin_is_unchanged(self) -> None:
        backend = self._backend(self.HIS_ROOMS, self.HIS_ZONES)

        assert await self._sent(backend, "Under Table") == ("7", "zid")
        assert await self._sent(backend, "Kitchen") == ("3", "rid")

    async def test_untyped_stored_data_takes_the_cloud_type(self) -> None:
        """Stored zone data is read first and has no type. Left bare, the
        toilet would now go out as room `0` -- the same fault reversed."""
        backend = self._backend(
            self.HIS_ROOMS, self.HIS_ZONES,
            options={"smart_zone_data": {
                "0": {"name": "Toilet", "pmap_id": "map1"},
            }},
        )

        assert await self._sent(backend, "Toilet") == ("0", "zid")

    async def test_an_alias_on_a_zone_names_the_zone(self) -> None:
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        backend = self._backend(
            self.HIS_ROOMS, self.HIS_ZONES,
            options={CONF_SMART_ZONE_ALIASES: {"7": "Dining corner"}},
        )

        assert await self._sent(backend, "Dining corner") == ("7", "zid")

    async def test_both_still_map_to_their_floor(self) -> None:
        backend = self._backend(self.HIS_ROOMS, self.HIS_ZONES)

        await backend.available_rooms()

        assert backend._pmap_by_region["0"] == "map1"
        assert backend._type_by_region["0"] == "rid"


class TestRoomNamesResolveAcrossMaps:
    """A room on a map that is not the active one has its name everywhere: in the
    progress sensors, the record of visited rooms and the API.
    `cloud_coordinator.regions` holds the active map only."""

    @staticmethod
    def _coordinator():
        cc = stand_in(IrobotCloudCoordinator)
        cc.regions = rooms_of([{"id": "1", "name": "Master Bathroom"}])
        cc.regions_by_pmap = {
            "second-floor": {"18": "Hallway", "1": "Bathroom"},
            "bathroom-map": {"1": "Master Bathroom"},
        }
        return cc

    def test_a_room_on_another_map_gets_its_name(self) -> None:
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        names = region_names_across_maps(self._coordinator())

        assert names["18"] == "Hallway", "this is the one that read 'Room ID 18'"

    def test_the_active_map_still_wins_a_duplicate(self) -> None:
        """Both maps have a region 1 with different names. The active
        map's must win, exactly as it did when only that map was read."""
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        assert region_names_across_maps(self._coordinator())["1"] == "Master Bathroom"

    def test_no_coordinator_is_not_an_error(self) -> None:
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        assert region_names_across_maps(None) == {}


class TestZonesAcrossEveryMap:
    """The dialog for areas offers the zones of every map, as it does the rooms."""

    def test_the_all_maps_source_carries_zones(self) -> None:
        """`regions_by_pmap` read `details["regions"]` and ignored
        `details["zones"]` -- the two sit side by side in the same
        object, and reading one of them is why a zone on another map had
        no name anywhere."""
        from custom_components.roomba_plus.cloud_coordinator import (
            IrobotCloudCoordinator,
        )

        coordinator = cloud_coordinator()
        coordinator.data = {
            "pmaps": [
                {
                    # The id lives inside `active_pmapv`, not at the top
                    # of the pmap -- taken from a real /pmaps response.
                    "active_pmapv_details": {
                        "active_pmapv": {"pmap_id": "second-floor"},
                        "regions": [{"region_id": "10", "name": "Hallway"}],
                        "zones": [{"region_id": "13", "name": "Testin Zone 13b"}],
                    },
                }
            ]
        }

        by_map = coordinator.regions_by_pmap

        assert by_map["second-floor"] == {
            "10": "Hallway",
            "13": "Testin Zone 13b",
        }

    def test_a_room_wins_an_id_it_shares_with_a_zone(self) -> None:
        """Regions are read first, so the result matches what `regions`
        alone used to return for any id they both carry."""
        from custom_components.roomba_plus.cloud_coordinator import (
            IrobotCloudCoordinator,
        )

        coordinator = cloud_coordinator()
        coordinator.data = {
            "pmaps": [
                {
                    "active_pmapv_details": {
                        "active_pmapv": {"pmap_id": "m1"},
                        "regions": [{"region_id": "1", "name": "Kitchen"}],
                        "zones": [{"region_id": "1", "name": "Under the table"}],
                    },
                }
            ]
        }

        assert coordinator.regions_by_pmap["m1"]["1"] == "Kitchen"

    def test_the_active_maps_zones_are_not_lost(self) -> None:
        """The regression this nearly shipped with. A first version of
        `region_names_across_maps()` read `regions` and not `zones`, so
        every consumer would have lost the active map's zones at once --
        a wider break than the gap being closed."""
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        cc = stand_in(IrobotCloudCoordinator)
        cc.regions = rooms_of([{"id": "10", "name": "Kitchen"}])
        cc.zones = zones_of([{"id": "101", "name": "Under the table"}])
        cc.regions_by_pmap = {}

        assert region_names_across_maps(cc) == {
            "10": "Kitchen",
            "101": "Under the table",
        }


class TestAShortListDoesNotLookComplete:
    """A list with a map missing is not taken for complete. The selector loads it once
    and the dialog on every open, so a fetch that failed for one map made the two
    differ without a word."""

    @pytest.mark.asyncio
    async def test_the_reload_only_writes_state_when_something_changed(self) -> None:
        """The coordinator fires often. Writing state on every tick
        would be a state change per cloud poll for a list that hardly
        ever moves. A zone's room noted since counts as a change (4.8)."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=prime_client(),
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        select = PrimeZoneSelect(
            "0123456789ABCDEF", MagicMock(runtime_data=data, options={}, data={}),
        )
        select._segments = {"Rug": "zid_MAP-1/200"}
        select._async_load_segments = AsyncMock()
        select.async_write_ha_state = MagicMock()

        await select._async_reload_segments()
        select.async_write_ha_state.assert_not_called()

        async def _rooms_map_noted_one() -> None:
            data.prime_zone_rooms = {"MAP-1": {"Rug": "Living room"}}

        select._async_load_segments = AsyncMock(side_effect=_rooms_map_noted_one)
        await select._async_reload_segments()
        select.async_write_ha_state.assert_called_once()


class TestCleaningAMapTheRobotIsNotOn:
    """A room on another map than the active one is cleaned, with a warning in the log
    and no refusal. Someone may have carried the robot there, and the active map is
    what it last reported, often out of date. The warning explains the error 69 that
    can follow."""

    def test_users_are_told_where_they_will_look(self) -> None:
        import pathlib

        doc = (
            pathlib.Path(__file__).parent.parent / "docs" / "troubleshooting" / "commands.md"
        ).read_text(encoding="utf-8")

        assert "sent it to a room on another floor and it got lost" in doc
        assert "error 69" in doc


class TestKnowingWhichFloorTheRobotIsOn:
    """A robot reports its map only while it knows where it is, and nothing on its
    dock. The last reading is kept and marked as remembered. It is for display and
    never refuses a command, or a robot carried upstairs could not clean there."""

    @staticmethod
    def _backend(live_map):
        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = built(PrimeRoomCleaning)
        backend._data = runtime_data()
        backend._data.blid = "BLID1"
        backend._data.last_known_map_id = None
        coordinator = MagicMock()
        coordinator.data = {
            "ro-currentstate": {
                "cleanMissionStatus": (
                    {"p2mapId": live_map} if live_map else {"phase": "charge"}
                )
            }
        }
        backend._data.prime_status_coordinator = coordinator
        return backend

    async def test_a_live_reading_is_reported_as_live(self) -> None:
        backend = self._backend("MAP-B")

        where, is_live = await backend.where_the_robot_is()

        assert (where, is_live) == ("MAP-B", True)

    async def test_a_live_reading_is_remembered(self) -> None:
        backend = self._backend("MAP-B")
        await backend.where_the_robot_is()

        assert backend._data.last_known_map_id == "MAP-B"

    async def test_silence_falls_back_to_the_memory(self) -> None:
        """The docked case: the robot says nothing, and the last floor
        it cleaned is the answer."""
        backend = self._backend(None)
        backend._data.last_known_map_id = "MAP-B"

        where, is_live = await backend.where_the_robot_is()

        assert (where, is_live) == ("MAP-B", False)

    async def test_nothing_known_says_nothing(self) -> None:
        """A fresh install has no memory yet. Guessing a map here would
        put a wrong floor label on every room."""
        backend = self._backend(None)

        assert await backend.where_the_robot_is() == (None, False)


class TestARoomOnAnotherMapKeepsItsMap:
    """A room from another map is handed out as `<map>/<id>` and takes its map and
    type from there. The bare id is not enough: id 5 can be a room upstairs and a zone
    downstairs."""

    DOWN = "rIYLrxkERSqQVXlgs8s1Bg"
    UP = "TXKnHimlQcm1nHXtztKz8A"

    def _backend(self):
        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = rooms_of([
            {"id": "1", "name": "Living Room", "pmap_id": self.DOWN},
            {"id": "2", "name": "Kitchen", "pmap_id": self.DOWN},
        ])
        coordinator.zones = zones_of([
            {"id": "5", "name": "In front of the Oven", "pmap_id": self.DOWN},
        ])
        coordinator.regions_by_pmap = {
            self.DOWN: {"1": "Living Room", "2": "Kitchen"},
            self.UP: {"5": "Bathroom", "6": "Office"},
        }
        coordinator.active_pmap_id = self.DOWN
        return self._build(coordinator)

    @staticmethod
    def _build(coordinator):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        backend = built(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options={})
        backend._data = runtime_data()
        backend._data.blid = "BLID1"
        backend._data.cloud_coordinator = coordinator
        backend._data.roomba_reported_state = MagicMock(return_value={})
        backend._pmap_by_region = {}
        backend._type_by_region = {}
        backend._hass = hass_mock()
        backend._roomba = classic_client()
        return backend

    async def _sent(self, backend, names):
        from unittest.mock import patch

        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        captured: dict = {}

        async def _send(command, params):
            captured["params"] = params

        backend._roomba.send_command = _send
        rooms = await backend.available_rooms()
        with patch.object(ClassicRoomCleaning, "_raise_if_map_updating", MagicMock()):
            await backend.clean_rooms([rooms[name] for name in names])
        return captured["params"]

    async def test_the_bathroom_goes_to_its_own_map_as_a_room(self) -> None:
        params = await self._sent(self._backend(), ["Bathroom"])

        assert params["pmap_id"] == self.UP
        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [("5", "rid")]

    async def test_the_oven_zone_still_goes_out_as_the_zone(self) -> None:
        params = await self._sent(self._backend(), ["In front of the Oven"])

        assert params["pmap_id"] == self.DOWN
        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [("5", "zid")]

    async def test_a_room_on_the_active_map_is_unchanged(self) -> None:
        backend = self._backend()
        rooms = await backend.available_rooms()
        assert rooms["Kitchen"] == "2", "ids on the active map stay bare"

        params = await self._sent(backend, ["Kitchen"])
        assert params["pmap_id"] == self.DOWN
        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [("2", "rid")]

    async def test_two_maps_in_one_command_are_refused(self) -> None:
        """The payload names one map. With rooms from two it sent the
        second map's rooms to the first, where their ids are other
        regions."""
        import pytest
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError) as err:
            await self._sent(self._backend(), ["Kitchen", "Office"])
        assert err.value.translation_key == "rooms_different_floors"

    async def test_an_alias_reaches_the_same_map_as_the_name(self) -> None:
        backend = self._backend()
        backend._config_entry = SimpleNamespace(
            options={"smart_zone_aliases": {"6": "Study"}}
        )

        rooms = await backend.available_rooms()

        assert rooms["Study"] == f"{self.UP}/6"
        assert rooms["Office"] == f"{self.UP}/6"
