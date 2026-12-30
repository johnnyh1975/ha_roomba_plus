"""Targeting a room that lives on a map the robot is not currently using.

@ScenicSystemsLLC trained a bathroom-only map for spot cleaning. After
using it, every room on his real Second Floor map became unreachable --
from the button AND from `clean_room`, for two unrelated reasons. He
found both by testing, after being told the room list was already
map-independent. It was not.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import robot_mock

from custom_components.roomba_plus.button import pick_zone_selection
from tests.runtime_data import runtime_data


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
        coordinator.regions = active_regions
        coordinator.zones = []
        coordinator.regions_by_pmap = by_pmap
        coordinator.active_pmap_id = active_id

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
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
    """A favourite carries its own `pmap_id`, fixed when it was created.

    That is why it reaches a room on a map the robot is not using --
    the one thing neither the zone button nor `clean_room` managed.
    @ScenicSystemsLLC captured the iRobot app doing exactly this on a
    CLASSIC robot, with the inactive map's id, and the robot drove
    straight there. The buttons here have always worked; only the
    `run_favorite` service was scoped to Prime, for no structural
    reason anyone had written down.
    """

    @staticmethod
    def _entry(favorites):
        coordinator = MagicMock()
        coordinator.data = {"favorites": favorites}
        return SimpleNamespace(
            runtime_data=runtime_data(
                roomba=robot_mock(),
                cloud_coordinator=coordinator,
                blid="BLID123",
            )
        )

    async def test_a_classic_favourite_is_sent(self) -> None:
        from custom_components.roomba_plus.favorites import async_run_classic_favorite

        hass = MagicMock()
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

        hass = MagicMock()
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

        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock()

        assert await async_run_classic_favorite(hass, self._entry([]), "abc") is False


class TestZonesGoOutAsZones:
    """A zone is `type: "zid"` on the wire, not `"rid"`.

    The robot's own command schema enumerates
    `["rid", "zid", "wid", "tag"]` (ruby firmware), so sending a zone as
    a room contradicts the vendor contract rather than merely differing
    from the Prime path. And ids are numbered per map, so the wrong type
    very likely names a real but different region.

    `clean_zone` routes through `clean_rooms`, which hardcoded "rid".
    The Prime backend had the same bug and was fixed when the service
    was first wired -- the fourth repair in this project to reach one of
    two sibling classes and not the other.
    """

    @staticmethod
    def _backend_with(regions, zones):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = regions
        coordinator.zones = zones
        coordinator.regions_by_pmap = {}
        coordinator.active_pmap_id = "map1"

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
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
    """`clean_room: Hallway` cleaned a 9 sq ft toilet zone (@FJSoninC, j7+).

    Rooms and zones are numbered separately, so his map has room `0`
    (Hallway, about 305 sq ft) and zone `0` (Toilet). The type was kept
    by bare id, rooms first and zones second, so the zone overwrote the
    room and the command went out as `{"region_id": "0", "type": "zid"}`
    -- twice in a row, three minutes each. Deleting the zone in the
    iRobot app made the same call clean the hallway.

    The name is what the user picked, so the id the name resolves to has
    to carry the type: `zid_0`, the marker `clean_zone` already uses.
    """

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
        coordinator.regions = regions
        coordinator.zones = zones
        coordinator.regions_by_pmap = {}
        coordinator.active_pmap_id = "map1"

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options=options or {})
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._data.cloud_coordinator = coordinator
        backend._data.roomba_reported_state = MagicMock(return_value={})
        backend._pmap_by_region = {}
        backend._type_by_region = {}
        backend._hass = MagicMock()
        backend._roomba = MagicMock()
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


class TestThePrimeZoneSelectorLoadsItsList:
    """It shipped in 4.1.0 permanently unavailable (@chairstacker).

    The list was loaded in `async_update()`. `IRobotEntity` sets
    `_attr_should_poll = False`, so Home Assistant never calls it: the
    segment dict stayed empty, `available` returned False, and the
    companion button had nothing to act on. Both entities existed and
    neither worked.

    Loading in `async_added_to_hass()` is what `PrimeMapSelect` next
    door already did, for the same reason -- the list comes from the
    cloud, so nothing pushes it.
    """

    def test_the_list_is_loaded_when_the_entity_is_added(self) -> None:
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        assert hasattr(PrimeZoneSelect, "async_added_to_hass"), (
            "nothing loads the segment list"
        )
        source = inspect.getsource(PrimeZoneSelect.async_added_to_hass)
        assert "_async_load_segments" in source

    def test_it_does_not_rely_on_polling(self) -> None:
        """The specific trap: an `async_update()` that never runs."""
        import inspect

        from custom_components.roomba_plus.entity import IRobotEntity
        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        # Read from the source: `_attr_should_poll` resolves to a
        # property object on the class, so comparing it to False checks
        # the descriptor rather than the value.
        assert "_attr_should_poll = False" in inspect.getsource(IRobotEntity)
        assert not hasattr(PrimeZoneSelect, "async_update"), (
            "polling is off for these entities, so async_update() is never "
            "called -- load in async_added_to_hass() instead"
        )


class TestRoomNamesResolveAcrossMaps:
    """`current_room` showed "Room ID 18" instead of "Hallway".

    @ScenicSystemsLLC ran a favourite that cleaned a room on a map the
    robot was not currently using -- possible for the first time in
    4.1.0 -- and the robot went to the right room while the sensor
    displayed a raw id.

    `cloud_coordinator.regions` returns the ACTIVE map only. 4.1.0
    lifted that for `clean_room`'s lookup and left three other consumers
    reading the same property: the mission-progress sensors, the
    callbacks that name visited rooms, and the API view. All four built
    the same dict by hand.
    """

    @staticmethod
    def _coordinator():
        cc = MagicMock()
        cc.regions = [{"id": "1", "name": "Master Bathroom"}]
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

    def test_no_consumer_builds_the_lookup_by_hand(self) -> None:
        """The guard. Four copies of one dict comprehension is how three
        of them kept the restriction after the fourth lost it."""
        import pathlib
        import re

        pattern = re.compile(r'r\["id"\]:\s*r\["name"\]')
        offenders = [
            path.name
            for path in sorted(
                (
                    pathlib.Path(__file__).parent.parent
                    / "custom_components"
                    / "roomba_plus"
                ).glob("*.py")
            )
            if pattern.search(path.read_text(encoding="utf-8"))
            and path.name != "room_cleaning.py"
        ]

        assert not offenders, (
            "these build the region-name lookup themselves instead of calling "
            f"region_names_across_maps(), and will read the active map only: "
            f"{offenders}"
        )


class TestZonesAcrossEveryMap:
    """@chairstacker on 4.1.0: rooms from every map appeared in the
    area-mapping dialog, zones only from the one being drawn.

    "Master Bathroom" showed up under Rooms and not under Zones;
    "Testing Zone 13d" showed up because a command had named it;
    "Testin Zone 13b" appeared nowhere at all.

    Two causes, fixed separately below.
    """

    def test_the_all_maps_source_carries_zones(self) -> None:
        """`regions_by_pmap` read `details["regions"]` and ignored
        `details["zones"]` -- the two sit side by side in the same
        object, and reading one of them is why a zone on another map had
        no name anywhere."""
        from custom_components.roomba_plus.cloud_coordinator import (
            IrobotCloudCoordinator,
        )

        coordinator = IrobotCloudCoordinator.__new__(IrobotCloudCoordinator)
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

        coordinator = IrobotCloudCoordinator.__new__(IrobotCloudCoordinator)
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

        cc = MagicMock()
        cc.regions = [{"id": "10", "name": "Kitchen"}]
        cc.zones = [{"id": "101", "name": "Under the table"}]
        cc.regions_by_pmap = {}

        assert region_names_across_maps(cc) == {
            "10": "Kitchen",
            "101": "Under the table",
        }


class TestAShortListDoesNotLookComplete:
    """@chairstacker: 18 entries in the selector, 17 in the area-mapping
    dialog, and nothing in the log about the difference.

    Both read the same backend method. They read it at different times:
    the selector loaded once at startup, the dialog reads live on every
    open. A per-map fetch that failed in one of those calls produced a
    shorter list that looks exactly like a complete one.

    Two separate faults, fixed separately below.
    """

    def test_a_failed_map_is_logged_as_a_warning(self) -> None:
        """It was `debug`, so nothing appeared in a normal log. The
        message has to say the list is incomplete, because a shorter
        list is otherwise indistinguishable from a full one."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning._named_regions_across_maps)

        assert "_LOGGER.warning" in source
        assert "_LOGGER.debug" not in source
        assert "missing from the room/zone list" in source

    def test_the_selector_reloads_rather_than_freezing(self) -> None:
        """Loading once at `async_added_to_hass` left the list frozen
        until the next restart -- a map retrained in the app, or a zone
        renamed, would never show up."""
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        added = inspect.getsource(PrimeZoneSelect.async_added_to_hass)
        assert "async_add_listener" in added

        reload_src = inspect.getsource(PrimeZoneSelect._async_reload_segments)
        assert "_async_load_segments" in reload_src

    @pytest.mark.asyncio
    async def test_the_reload_only_writes_state_when_something_changed(self) -> None:
        """The coordinator fires often. Writing state on every tick
        would be a state change per cloud poll for a list that hardly
        ever moves. A zone's room noted since counts as a change (4.8)."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=MagicMock(),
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

    def test_the_reload_does_not_run_inside_the_callback(self) -> None:
        """Coordinator listeners are called synchronously. Reading the
        cloud in one holds up every listener behind it."""
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        source = inspect.getsource(PrimeZoneSelect._schedule_segment_reload)

        assert "async_create_background_task" in source


class TestTheSelectorWaitsForTheMapNames:
    """@theChef163's zone "Litter" (region 100) was in the integration's
    own `region_names` and absent from the selector.

    The tell was in his report: Home Assistant's area-mapping dialog
    found the zone, and cleaning through it worked. That dialog reads
    the backend live. The selector read it once at
    `async_added_to_hass` -- before any map had been drawn, and zone
    names only arrive when the map image builds a floor plan.

    `SIGNAL_PRIME_ROOM_NAMES` already existed for this exact shape of
    problem: the per-region sensors were created only when a map
    happened to be built before the sensor platform set up
    (@chairstacker, #84). The selector now listens to the same signal
    instead of a second mechanism being invented for it.
    """

    def test_it_listens_for_the_names_arriving(self) -> None:
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        source = inspect.getsource(PrimeZoneSelect.async_added_to_hass)

        assert "SIGNAL_PRIME_ROOM_NAMES" in source
        assert "async_dispatcher_connect" in source

    def test_the_signal_is_the_one_the_map_sends(self) -> None:
        """Both sides must agree on the name, and nothing checks a
        dispatcher signal at runtime -- a typo is silent."""
        import inspect

        from custom_components.roomba_plus import prime_room_map
        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        sent = inspect.getsource(prime_room_map)
        listened = inspect.getsource(PrimeZoneSelect.async_added_to_hass)

        assert "async_dispatcher_send" in sent
        assert prime_room_map.SIGNAL_PRIME_ROOM_NAMES.format("x") == (
            "roomba_plus_prime_room_names_x"
        )
        assert "SIGNAL_PRIME_ROOM_NAMES.format(" in listened

    def test_the_map_coordinator_is_still_watched_too(self) -> None:
        """The names signal covers zones appearing. A retrained map
        changes the rooms themselves, which it does not cover."""
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        source = inspect.getsource(PrimeZoneSelect.async_added_to_hass)

        assert "async_add_listener" in source


class TestCleaningAMapTheRobotIsNotOn:
    """@chairstacker sent the robot to a room on his secondary map while
    it stood downstairs. It accepted, wandered about three minutes, then
    stopped with "Roomba is a little lost" and error 69.

    NOT A BUG TO FIX, and the reason is worth writing down because the
    obvious fix is wrong. A robot is on one floor at a time; cleaning
    another map's room means someone carried it there. Blocking the
    command would mean trusting the "active map" this integration knows
    -- which is what the robot last reported and is routinely stale.

    @ScenicSystemsLLC's favourite went to a map we did not consider
    active and worked, because the robot was physically on that floor
    whatever the flag said. A refusal on that flag blocks missions that
    work; a warning costs nothing and connects an unexplained navigation
    error to the command that caused it.
    """

    def test_a_mismatch_is_warned_about_and_not_blocked(self) -> None:
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.clean_rooms)
        after = source[source.index("_on_map"):]

        assert "_LOGGER.warning" in after
        assert "raise" not in after.split("_LOGGER.warning")[0]

    def test_the_warning_names_both_maps(self) -> None:
        """"Wrong map" without saying which two is not actionable."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.clean_rooms)

        assert "p2map_id," in source
        assert "self._data.blid," in source
        assert "_on_map," in source

    def test_reading_the_current_map_cannot_break_the_command(self) -> None:
        """The map read is a courtesy. If it raises, the clean must
        still go out -- it worked without this check for two releases."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.clean_rooms)
        block = source[source.index("_on_map, _is_live = await"):]

        assert "except Exception" in block[:300]

    def test_users_are_told_where_they_will_look(self) -> None:
        import pathlib

        doc = (
            pathlib.Path(__file__).parent.parent / "docs" / "troubleshooting" / "commands.md"
        ).read_text(encoding="utf-8")

        assert "sent it to a room on another floor and it got lost" in doc
        assert "error 69" in doc


class TestKnowingWhichFloorTheRobotIsOn:
    """The robot reports its map only while it knows where it is.

    Parked on its dock it reports nothing — and that is exactly when
    somebody opens a dashboard and presses a button. @theChef163's
    diagnostics show it plainly: `phase: charge, cycle: none`, and no
    `p2mapId` anywhere.

    So a live reading is remembered and offered again later, flagged as
    a memory. A dock does not move: the floor the robot last cleaned is
    where it still is, unless a person carried it — and a person who
    carried it knows they did.

    FOR LABELLING, NEVER FOR GATING. Refusing a command on a remembered
    value would block the carried-upstairs case, which is the only
    reason anyone cleans another map's room in the first place.
    """

    @staticmethod
    def _backend(live_map):
        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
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

    def test_it_is_never_used_to_refuse(self) -> None:
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.clean_rooms)
        after = source[source.index("where_the_robot_is"):]
        upto_warning = after.split("_LOGGER.warning")[0]

        assert "raise" not in upto_warning


class TestARoomOnAnotherMapKeepsItsMap:
    """@catongates, i7+ with an upstairs and a downstairs map, 4.3.2:
    `clean_room: Bathroom` (upstairs) went out as

        start  pmap_id: <downstairs>  regions: ["5"]  region_types: ["zid"]

    -- the downstairs zone "In front of the Oven", whose id is also 5.
    The map and the type were looked up by the bare id, and the active
    map's zones were read before the other maps' rooms. The robot,
    upstairs, wandered looking for a zone on a map it was not on.

    Since 4.3.3 a room from another map is handed out as `<map>/<id>`
    and takes its map and its type from there.
    """

    DOWN = "rIYLrxkERSqQVXlgs8s1Bg"
    UP = "TXKnHimlQcm1nHXtztKz8A"

    def _backend(self):
        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = [
            {"id": "1", "name": "Living Room", "pmap_id": self.DOWN},
            {"id": "2", "name": "Kitchen", "pmap_id": self.DOWN},
        ]
        coordinator.zones = [
            {"id": "5", "name": "In front of the Oven", "pmap_id": self.DOWN},
        ]
        coordinator.regions_by_pmap = {
            self.DOWN: {"1": "Living Room", "2": "Kitchen"},
            self.UP: {"5": "Bathroom", "6": "Office"},
        }
        coordinator.active_pmap_id = self.DOWN
        return self._build(coordinator)

    @staticmethod
    def _build(coordinator):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(options={})
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._data.cloud_coordinator = coordinator
        backend._data.roomba_reported_state = MagicMock(return_value={})
        backend._pmap_by_region = {}
        backend._type_by_region = {}
        backend._hass = MagicMock()
        backend._roomba = MagicMock()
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
