"""Prime room polygons, built the way Classic builds them."""

from __future__ import annotations

from tests.builders import pixels_of
from tests.config_entries import make_entry
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import asyncio

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus import prime_room_map

from tests.clients import prime_client
from tests.entities import built
from tests.conftest import hass_mock
from tests.runtime_data import prime_data, runtime_data


def _geometry(ring):
    return MagicMock(coordinates=[ring])


def _room(room_id, name, ring, simplified=None):
    room = MagicMock(
        room_id=room_id,
        properties=MagicMock(
            simplified_geometry=_geometry(simplified) if simplified else None,
            geometry=_geometry(ring),
        ),
    )
    room.name = name
    return room


def _entry(rooms=None, raises=False):
    entry = make_entry(runtime_data=prime_data())
    robot = entry.runtime_data.prime_robot
    entry.runtime_data.prime_rest = robot
    if raises:
        robot.get_map_metadata = AsyncMock(side_effect=RuntimeError("boom"))
    else:
        robot.get_map_metadata = AsyncMock(
            return_value=MagicMock(rooms_metadata=rooms or [])
        )
    return entry


class TestPolygonsAndNamesAreSeparate:
    """The room polygons are in the picture, the names in the attributes: the map card
    draws its own labels from them. Fill colours in turn tell neighbouring rooms
    apart."""

    _KITCHEN = [(0.0, 0.0), (3.0, 0.0), (3.0, 4.0), (0.0, 4.0)]

    @pytest.mark.asyncio
    async def test_polygons_and_names_come_back_keyed_alike(self):
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        polygons, names, _prefs = await async_build_prime_room_polygons(
            _entry([_room("1", "Kitchen", self._KITCHEN)]), "MAP-1"
        )

        assert set(polygons) == set(names) == {"1"}
        assert names["1"] == "Kitchen"

    @pytest.mark.asyncio
    async def test_coordinates_are_converted_to_millimetres(self):
        """THE conversion worth a test of its own: Prime reports metres,
        the renderer works in millimetres. Getting it wrong collapses
        every room into a few pixels -- a map that looks broken rather
        than empty, which is harder to attribute."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        polygons, _, _p = await async_build_prime_room_polygons(
            _entry([_room("1", "Kitchen", self._KITCHEN)]), "MAP-1"
        )

        xs = [x for x, _ in polygons["1"]]
        assert max(xs) == 3000.0

    @pytest.mark.asyncio
    async def test_simplified_geometry_is_preferred(self):
        """The app's own reduced outline: fewer points, and it keeps our
        rendering closer to what the user sees in the iRobot app."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        polygons, _, _p = await async_build_prime_room_polygons(
            _entry([_room(
                "1", "Kitchen",
                ring=[(0.0, 0.0), (9.0, 0.0), (9.0, 9.0), (0.0, 9.0)],
                simplified=[(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)],
            )]),
            "MAP-1",
        )

        assert max(x for x, _ in polygons["1"]) == 2000.0

    @pytest.mark.asyncio
    async def test_a_concave_room_keeps_all_its_vertices(self):
        """L-shaped and open-plan rooms are ordinary. Polygons are drawn
        as given, so unlike the cell-based path there is nothing to get
        wrong about concavity -- but a silent vertex loss would still
        square off the room."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        ell = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0), (2.0, 4.0), (0.0, 4.0)]
        polygons, _, _p = await async_build_prime_room_polygons(
            _entry([_room("1", "L-room", ell)]), "MAP-1"
        )

        assert len(polygons["1"]) == 6

    @pytest.mark.asyncio
    async def test_negative_coordinates_survive(self):
        """A Prime map's origin is wherever the robot first docked, so
        roughly half of a typical map is negative."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        polygons, _, _p = await async_build_prime_room_polygons(
            _entry([_room("1", "Salon", [(-2.0, -2.0), (0.0, -2.0), (0.0, 0.0), (-2.0, 0.0)])]),
            "MAP-1",
        )

        assert min(x for x, _ in polygons["1"]) == -2000.0


class TestRoomsThatCannotBeDrawn:
    """Omitted rather than kept: an entry with no outline would appear
    in the card's room list with nothing to highlight."""

    @pytest.mark.asyncio
    async def test_a_two_point_ring_is_omitted(self):
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        polygons, names, _prefs = await async_build_prime_room_polygons(
            _entry([_room("1", "Broken", [(0.0, 0.0), (1.0, 1.0)])]), "MAP-1"
        )

        assert polygons == {} and names == {}

    @pytest.mark.asyncio
    async def test_a_room_without_an_id_is_omitted(self):
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        room = _room(None, "Nameless", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)])
        polygons, _, _p = await async_build_prime_room_polygons(_entry([room]), "MAP-1")

        assert polygons == {}

    @pytest.mark.asyncio
    async def test_a_failing_cloud_call_yields_nothing(self):
        """A map is enrichment, not a hard dependency."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        assert await async_build_prime_room_polygons(_entry(raises=True), "M") == ({}, {}, {})

    @pytest.mark.asyncio
    async def test_a_classic_entry_yields_nothing(self):
        """There is no prime_robot on a Classic entry, and this must not
        raise -- it is reachable from shared code paths."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        entry = make_entry()
        entry.runtime_data.prime_robot = None
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot

        assert await async_build_prime_room_polygons(entry, "M") == ({}, {}, {})


class TestXvmcAttributes:
    """The xiaomi-vacuum-map-card contract, for Prime.

    Same keys and same coordinate convention as the Classic rooms map,
    so a card configuration written for one robot works for the other."""

    _POLYGONS = {
        "1": [(0.0, 0.0), (3000.0, 0.0), (3000.0, 4000.0), (0.0, 4000.0)],
        "2": [(4000.0, 0.0), (7000.0, 0.0), (7000.0, 4000.0), (4000.0, 4000.0)],
    }

    def _points(self, polygons=None):
        from custom_components.roomba_plus.prime_room_map import prime_calibration_points

        return prime_calibration_points(
            polygons if polygons is not None else self._POLYGONS,
            lambda x, y: (int(x / 10), int(y / 10)),
        )

    def test_three_anchors_are_returned(self):
        """The card needs exactly three pairs for its affine transform."""
        assert len(self._points()) == 3

    def test_each_anchor_pairs_vacuum_millimetres_with_image_pixels(self):
        for point in self._points():
            assert set(point) == {"vacuum", "map"}
            assert set(point["vacuum"]) == {"x", "y"}
            assert set(point["map"]) == {"x", "y"}

    def test_anchors_are_bounding_box_corners_not_the_origin(self):
        """The anchors are the corners of what is drawn, not the origin. The origin is
        the dock, often against a wall, which can lie outside the picture and would
        spoil the card's calibration."""
        offset = {
            "1": [(-5000.0, -5000.0), (-2000.0, -5000.0), (-2000.0, -1000.0)],
        }
        anchors = [(p["vacuum"]["x"], p["vacuum"]["y"]) for p in self._points(offset)]

        assert (0.0, 0.0) not in anchors
        assert (-5000.0, -5000.0) in anchors

    def test_anchors_span_every_room_not_just_the_first(self):
        """With two rooms side by side the transform has to cover both,
        or the card highlights land on the wrong room."""
        anchors = [(p["vacuum"]["x"], p["vacuum"]["y"]) for p in self._points()]

        assert max(x for x, _ in anchors) == 7000.0

    def test_no_rooms_means_no_calibration(self):
        """Returning anchors for an empty map would give the card a
        degenerate transform rather than telling it to wait."""
        assert self._points({}) is None


class TestTheRoomMapIsRefreshedOnlyWhenItChanges:
    """The room map is read again when the map's version changes, which the robot
    raises with the geometry. The version is in the shadow that is read anyway. A
    request to the cloud on every shadow or every picture would never end on an open
    dashboard."""

    def _entity(self, version=None, rendered_for=None, *, maps=None,
                reported_map=None, rendered_map="M1"):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = PrimeRoomsImage("BLID", MagicMock(), hass_mock())
        entity.hass = hass_mock()
        entity.hass = hass_mock()
        entity._png = b"CACHED"
        entity._rendered_for_map_version = rendered_for
        entity._rendered_map_id = rendered_map
        entity._blid = "BLID"
        entry = make_entry()
        if maps is None:
            maps = (
                [{"p2map_id": "M1", "active_p2mapv_id": version}] if version else []
            )
        state = {"p2maps": maps}
        if reported_map is not None:
            state["cleanMissionStatus"] = {"p2mapId": reported_map}
        entry.runtime_data.prime_status_coordinator = MagicMock(
            data={"ro-currentstate": state} if maps else {}
        )
        entity._config_entry = entry
        entity._async_refresh_rooms = AsyncMock()
        return entity

    @pytest.mark.asyncio
    async def test_an_unchanged_map_version_makes_no_cloud_call(self):
        """The common case, and the whole point: an open dashboard must
        not poll iRobot's servers."""
        entity = self._entity(version="V1", rendered_for="V1")

        await entity._async_refresh_if_map_changed()

        entity._async_refresh_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_changed_map_version_triggers_a_refresh(self):
        """A retrain, a room renamed, rooms split or merged -- all bump
        the version."""
        entity = self._entity(version="V2", rendered_for="V1")

        await entity._async_refresh_if_map_changed()

        entity._async_refresh_rooms.assert_awaited_once()
        assert entity._rendered_for_map_version == "V2"

    @pytest.mark.asyncio
    async def test_the_first_request_refreshes(self):
        """Nothing rendered yet, so there is nothing to compare against."""
        entity = self._entity(version="V1", rendered_for=None)

        await entity._async_refresh_if_map_changed()

        entity._async_refresh_rooms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_unreadable_version_still_refreshes(self):
        """Early in startup the shadow may carry no p2maps yet. Refusing
        to refresh would leave the map permanently blank; refreshing is
        the safe direction, and it settles once a version appears."""
        entity = self._entity(version=None, rendered_for=None)

        await entity._async_refresh_if_map_changed()

        entity._async_refresh_rooms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_empty_post_mission_refresh_keeps_the_last_map(self):
        """Max 705 metadata has no geometry, so a transient bundle miss
        must not make an already rendered Rooms Map unavailable."""
        from unittest.mock import patch

        from custom_components.roomba_plus.image import PrimeRoomsImage
        entity = PrimeRoomsImage("BLID", MagicMock(), hass_mock())
        entity.hass = hass_mock()
        entity.hass = hass_mock()
        entity._polygons = {"room": [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]}
        entity._names = {"room": "Kitchen"}
        entity._last_settings = {"room": {"suction_level": 2}}
        entity._floor_plan = SimpleNamespace(borders=[[(0.0, 0.0)]])
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data.prime_rest = prime_client()
        entity._config_entry.runtime_data.prime_rest.get_active_map_versions = AsyncMock(
            return_value=[]
        )
        backend = MagicMock()
        backend._all_map_ids = AsyncMock(return_value=["MAP-1"])
        backend._current_map_id = AsyncMock(return_value="MAP-1")

        with patch(
            "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend",
            return_value=backend,
        ), patch(
            "custom_components.roomba_plus.prime_room_map.async_build_prime_room_polygons",
            new=AsyncMock(return_value=({}, {}, {})),
        ):
            await entity._async_refresh_rooms()

        assert entity._polygons == {"room": [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]}




class TestRoomsWithoutNames:
    """Some robots give no name for a room in the map's metadata. The room is then
    "Room 15" and not an empty label."""

    @pytest.mark.asyncio
    async def test_a_room_without_a_name_falls_back_to_its_id(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        room = MagicMock(
            room_id="15",
            properties=MagicMock(
                simplified_geometry=None,
                geometry=_geometry([(0.0, 0.0), (3.0, 0.0), (3.0, 3.0)]),
            ),
        )
        # A capture without the field: getattr returns "" rather than a
        # name. Set explicitly, because a MagicMock would happily invent
        # one and hide the case.
        room.name = ""

        _polygons, names, _prefs = await async_build_prime_room_polygons(
            _entry([room]), "MAP-1"
        )

        assert names["15"] == "Room 15"

    @pytest.mark.asyncio
    async def test_a_named_room_keeps_its_name(self):
        """Verbatim from the other capture."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        _polygons, names, _prefs = await async_build_prime_room_polygons(
            _entry([_room("10", "Salon", [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0)])]),
            "MAP-1",
        )

        assert names["10"] == "Salon"

    @pytest.mark.asyncio
    async def test_accented_names_survive(self):
        """"Salle d'eau" and "Mattéo " came back in a real capture --
        including the trailing space, which is the user's own typing and
        not ours to trim."""
        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_room_polygons,
        )

        _polygons, names, _prefs = await async_build_prime_room_polygons(
            _entry([_room("11", "Mattéo ", [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0)])]),
            "MAP-1",
        )

        assert names["11"] == "Mattéo "


class TestFloorPlanFromTheMapBundle:
    """Walls, carpet and dock from the map bundle, in the shapes real captures have."""

    def _plan(self, parsed):
        from unittest.mock import AsyncMock, patch

        import asyncio

        entry = make_entry()
        robot = entry.runtime_data.prime_robot
        entry.runtime_data.prime_rest = robot
        robot.get_map_geojson_link = AsyncMock(return_value={"map_url": "https://x"})
        robot.download_map_bundle = AsyncMock(return_value=b"tgz")

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        with patch(
            "roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed
        ):
            return asyncio.get_event_loop().run_until_complete(
                async_build_prime_floor_plan(entry, "MAP-1", "V1")
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_interior", [False, True])
    async def test_borders_are_read_as_multipolygons(self, include_interior):
        """Confirmed from the capture: borders.geojson carries
        MultiPolygon, which nests one level deeper than Polygon. Reading
        it as Polygon would take the first RING as a coordinate pair and
        produce nonsense."""
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        interior = [[0.6, 0.2], [0.8, 0.2], [0.8, 0.4], [0.6, 0.2]]
        parsed = {"borders": {"features": [{
            "geometry": {
                "type": "MultiPolygon",
                "coordinates": [[[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]]],
            },
        }]}}
        if include_interior:
            parsed["borders"]["features"][0]["geometry"]["coordinates"][0].append(interior)
        entry = make_entry()
        entry.runtime_data.prime_rest = prime_client()
        entry.runtime_data.prime_rest.get_map_geojson_link = AsyncMock(
            return_value={"map_url": "https://x"}
        )
        entry.runtime_data.prime_rest.download_map_bundle = AsyncMock(return_value=b"x")

        with patch(
            "roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed
        ):
            plan = await async_build_prime_floor_plan(entry, "MAP-1", "V1")

        assert len(plan.borders) == (2 if include_interior else 1)
        assert plan.borders[0][1] == (1000.0, 0.0)
        if include_interior:
            assert plan.borders[1] == [(x * 1000, y * 1000) for x, y in interior]

    @pytest.mark.asyncio
    async def test_only_carpet_features_are_taken(self):
        """The wire key is `type`, not `floor_type` — a GeoJSON feature
        already has three other `type` keys around it. And filtered
        rather than taking everything: colouring hard floor as carpet is
        worse than drawing nothing."""
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        ring = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]
        parsed = {"floorTypes": {"features": [
            {"geometry": {"type": "Polygon", "coordinates": [ring]},
             "properties": {"type": "carpet"}},
            {"geometry": {"type": "Polygon", "coordinates": [ring]},
             "properties": {"type": "hardfloor"}},
        ]}}
        entry = make_entry()
        entry.runtime_data.prime_rest = prime_client()
        entry.runtime_data.prime_rest.get_map_geojson_link = AsyncMock(
            return_value={"map_url": "https://x"}
        )
        entry.runtime_data.prime_rest.download_map_bundle = AsyncMock(return_value=b"x")

        with patch(
            "roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed
        ):
            plan = await async_build_prime_floor_plan(entry, "MAP-1", "V1")

        assert len(plan.carpet) == 1

    @pytest.mark.asyncio
    async def test_the_dock_carries_an_orientation(self):
        """Confirmed from the capture's key list. Means a rendered dock
        can point the right way rather than being a dot."""
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        parsed = {"dockPose": {"features": [{
            "geometry": {"type": "Point", "coordinates": [1.5, -2.0]},
            "properties": {"orientation": 1.57},
        }]}}
        entry = make_entry()
        entry.runtime_data.prime_rest = prime_client()
        entry.runtime_data.prime_rest.get_map_geojson_link = AsyncMock(
            return_value={"map_url": "https://x"}
        )
        entry.runtime_data.prime_rest.download_map_bundle = AsyncMock(return_value=b"x")

        with patch(
            "roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed
        ):
            plan = await async_build_prime_floor_plan(entry, "MAP-1", "V1")

        assert plan.dock == (1500.0, -2000.0, 1.57)

    @pytest.mark.asyncio
    async def test_a_bundle_failure_costs_only_the_floor_plan(self):
        """It is a second cloud call, separate from the room polygons on
        purpose: the rooms are what the map is for."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        entry = make_entry()
        entry.runtime_data.prime_rest = prime_client()
        entry.runtime_data.prime_rest.get_map_geojson_link = AsyncMock(
            side_effect=RuntimeError("boom")
        )

        plan = await async_build_prime_floor_plan(entry, "MAP-1", "V1")

        assert plan.borders == [] and plan.carpet == [] and plan.dock is None


class TestRoomLabelOption:
    """Labels in the picture are off by default: the map card draws its own from the
    `rooms` attribute, and both together would double them. The option is for a plain
    picture card, which shows nothing but the image."""

    def test_the_default_is_off(self):
        from custom_components.roomba_plus.const import (
            DEFAULT_MAP_ROOM_LABELS,
        )

        assert DEFAULT_MAP_ROOM_LABELS is False

    def test_it_is_translated_everywhere(self):
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        for locale_file in sorted((base / "translations").glob("*.json")):
            data = json.loads(locale_file.read_text(encoding="utf-8"))
            fields = data["options"]["step"]["settings"]["data"]
            assert "map_room_labels" in fields, locale_file.name


class TestRoomLabelsApplyToBothGenerations:
    """The label option is about maps and so for both generations: a Classic user with
    a plain picture card needs the names in the picture as well."""

    @pytest.mark.asyncio
    async def test_both_options_forms_offer_it(self):
        """Prime and Classic have schemas of their own in this step, and both offer
        the option. The schemas are asked."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import CONF_MAP_ROOM_LABELS
        from custom_components.roomba_plus.models import ConnectionType

        from .test_config_flow import _make_options_flow

        for connection_type in (ConnectionType.CLOUD_ONLY, ConnectionType.LOCAL_PUSH):
            flow = _make_options_flow()
            flow.config_entry.runtime_data.connection_type = connection_type
            flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

            result = await flow.async_step_settings(None)
            schema_keys = {str(k) for k in result["data_schema"].schema}

            assert any(CONF_MAP_ROOM_LABELS in k for k in schema_keys), (
                f"{connection_type} settings form does not offer "
                f"{CONF_MAP_ROOM_LABELS}"
            )

    def test_the_key_is_generation_neutral(self):
        """It controls both maps, so it should not name one of them."""
        from custom_components.roomba_plus.const import CONF_MAP_ROOM_LABELS

        assert CONF_MAP_ROOM_LABELS == "map_room_labels"
        assert "prime" not in CONF_MAP_ROOM_LABELS


class TestRoomLastSettings:
    """What each room was last cleaned with (@tmendo, 4.9.1b5).

    READ ONLY: Roomba+ does not write a room's settings to the map."""

    def _room(self, room_id, mode, defaults):
        """As roombapy-prime reads it from the map's answer. A mock with
        dicts in it hid that no robot ever had the attribute (4.9.1)."""
        from roombapy_prime.models.p2map_info import RoomMetadataEntry

        return RoomMetadataEntry.from_json({"room_id": room_id, "room_metadata": {
            "last_operating_mode": mode, "operating_mode_defaults": defaults,
        }})

    def _prefs(self, rooms):
        from custom_components.roomba_plus.prime_room_map import (
            room_last_settings,
        )

        return room_last_settings(rooms)

    def test_the_settings_of_the_last_clean_without_the_profile(self):
        """From a real capture. The profile stays out: a Mini said `light`
        for every room, beside suction 4 and two passes."""
        prefs = self._prefs([self._room("11", 2, {
            "2": {"profile": "light", "suctionLevel": 4, "twoPass": True,
                  "carpetBoost": True, "swScrub": 0},
        })])

        assert prefs["11"] == {
            "suction_level": 4, "two_pass": True,
            "carpet_boost": True, "scrub": 0, "operating_mode": 2,
        }

    def test_other_modes_are_not_reported(self):
        """A room stores defaults for several modes.
        last_operating_mode says which one it is actually in; reading any
        other would report a setting that does not currently apply."""
        prefs = self._prefs([self._room("15", 2, {
            "2": {"profile": "normal", "suctionLevel": 3},
            "512": {"profile": "deep", "suctionLevel": 4},
        })])

        assert prefs["15"]["suction_level"] == 3

    def test_absent_keys_are_omitted_not_defaulted(self):
        """An absent key means the robot did not report it, which is
        different from a zero."""
        prefs = self._prefs([self._room("13", 2, {"2": {"suctionLevel": 3}})])

        assert "carpet_boost" not in prefs["13"]
        assert "two_pass" not in prefs["13"]

    def test_a_room_with_no_defaults_is_skipped(self):
        assert self._prefs([self._room("18", 2, {})]) == {}


class TestTheTrailIsClearedPerMission:
    """The trail starts anew with each mission. A cap on the number of points alone
    would keep several missions' paths on the map."""

    def _coordinator(self, mission_id, positions, previous=None):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_coordinator import (
            PrimeStatusCoordinator,
        )

        coordinator = PrimeStatusCoordinator(hass_mock(), MagicMock(), "PRIME", MagicMock())
        coordinator.hass = hass_mock()
        coordinator._trail_mission_id = previous
        entry = make_entry()
        entry.entry_id = "e1"
        entry.runtime_data.prime_positions = positions
        entry.runtime_data.mission_timer_store = MagicMock()
        coordinator.config_entry = entry
        # Mission-end work goes onto the entry (4.5.0); a bare mock
        # would leave its coroutine unawaited.
        from tests.conftest import close_entry_tasks
        close_entry_tasks(entry)
        coordinator.entry = entry
        shadows = {
            "ro-currentstate": {
                "cleanMissionStatus": {"phase": "run", "nMssn": mission_id}
            }
        }
        return coordinator, shadows

    def test_a_new_mission_clears_the_trail(self):
        positions = [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0)]
        coordinator, shadows = self._coordinator(2, positions, previous="1")

        coordinator._note_phase_for_timer(shadows)

        assert positions == []

    def test_the_same_mission_keeps_it(self):
        """A robot that pauses and resumes re-enters "run" with the same
        mission id. Clearing on phase rather than on id would erase the
        trail every time somebody picked the robot up."""
        positions = [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0)]
        coordinator, shadows = self._coordinator(1, positions, previous="1")

        coordinator._note_phase_for_timer(shadows)

        assert len(positions) == 2

    def test_the_first_mission_after_startup_starts_clean(self):
        """previous is None after a restart, so the first run clears --
        which is right: whatever is in the list came from before the
        reload and belongs to no mission this coordinator knows."""
        positions = [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0)]
        coordinator, shadows = self._coordinator(1, positions, previous=None)

        coordinator._note_phase_for_timer(shadows)

        assert positions == []


class TestBareGeoJsonFeature:
    """Some robots send a layer as a bare Feature, not as a FeatureCollection. Reading
    only `features` would give a map without walls and no error."""

    def test_a_bare_feature_is_read(self):
        from custom_components.roomba_plus.prime_room_map import rings_mm

        bare = {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]],
            },
        }

        assert len(rings_mm(bare)) == 1

    def test_a_feature_collection_still_works(self):
        from custom_components.roomba_plus.prime_room_map import rings_mm

        collection = {
            "type": "FeatureCollection",
            "features": [{
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]],
                },
            }],
        }

        assert len(rings_mm(collection)) == 1

    def test_a_bare_multipolygon_feature_is_read(self):
        """Borders are MultiPolygon, so the two quirks combine on exactly
        the layer where they were found."""
        from custom_components.roomba_plus.prime_room_map import rings_mm

        bare = {
            "type": "Feature",
            "geometry": {
                "type": "MultiPolygon",
                "coordinates": [[[[0.0, 0.0], [2.0, 0.0], [2.0, 2.0]]]],
            },
        }

        rings = rings_mm(bare)

        assert len(rings) == 1
        assert rings[0][1] == (2000.0, 0.0)


class TestLiveBundleUpdatesTheRoomsMap:
    """The rooms map is drawn anew during a mission, from the bundle behind
    `livemap_url`. A signal carries it over: PrimeMapImage follows the stream and
    draws nothing, PrimeRoomsImage draws and does not see the stream."""

    def test_live_updates_mark_the_image_dirty_without_rendering(self, hass):
        """The dispatcher path must not spend CPU when nobody is viewing."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entry = make_entry()
        entry.runtime_data.prime_positions = []
        entry.runtime_data.prime_trail_started_at = None
        entity = PrimeRoomsImage("PB", entry, hass)
        entity._live_dirty = False
        entity._last_live_state_write = float("inf")
        entity.async_write_ha_state = MagicMock()

        entity._on_live_bundle(MagicMock())

        assert entity._live_dirty
        entity.async_write_ha_state.assert_not_called()

    def test_live_state_updates_are_throttled(self):
        """A dashboard should not refetch the image for every pose packet."""
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity._live_dirty = False
        entity._last_live_state_write = 0.0
        entity.async_write_ha_state = MagicMock()

        with patch("custom_components.roomba_plus.image._time_mod.monotonic", side_effect=(10.0, 11.0, 12.0)):
            entity._on_live_position()
            entity._on_live_position()
            entity._on_live_position()

        assert entity._live_dirty
        assert entity.async_write_ha_state.call_count == 2

    def test_live_layers_are_rendered_without_changing_the_room_fit(self):
        """The live bundle is a layer, not a second coordinate system."""
        import io

        from PIL import Image

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity._renderer = None
        entity._polygons = {
            "room": [
                (0.0, 0.0),
                (2000.0, 0.0),
                (2000.0, 2000.0),
                (0.0, 2000.0),
            ]
        }
        entity._floor_plan = SimpleNamespace(carpet=[], borders=[], dock=None)
        entity._live_bundle = {
            "coverage": {
                "features": [{
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[0.5, 0.5], [1.5, 0.5], [1.5, 1.5], [0.5, 1.5]]
                        ],
                    }
                }]
            },
            "trajectories": {
                "features": [{
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[0.25, 0.25], [0.75, 0.25]],
                    }
                }]
            },
            "hazard": {
                "features": [{
                    "geometry": {"type": "Point", "coordinates": [1.75, 1.75]}
                }]
            },
        }
        entity._config_entry = SimpleNamespace(
            runtime_data=runtime_data(prime_positions=[]), options={}
        )

        image = Image.open(io.BytesIO(entity._render_png())).convert("RGB")
        coverage_px = entity._renderer._mm_to_px_fit(1000.0, 1000.0)  # noqa: SLF001
        trajectory_px = entity._renderer._mm_to_px_fit(500.0, 250.0)  # noqa: SLF001
        hazard_px = entity._renderer._mm_to_px_fit(1750.0, 1750.0)  # noqa: SLF001

        assert image.getpixel(tuple(map(round, coverage_px))) == (120, 190, 145)
        assert image.getpixel(tuple(map(round, trajectory_px))) == (80, 150, 235)
        assert image.getpixel(tuple(map(round, hazard_px))) == (240, 150, 60)


class TestPolygonVerticesAreNotPoses:
    """The corners of a room do not go through `add_pose`, whose 500 mm limit is for a
    driving robot: a room of 4 x 4 m would lose three of its four corners, and the map
    would be fitted to the rest."""

    def _fitted(self, rings):
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        renderer = MapRenderer(RendererConfig(), None, None)
        renderer._points = [
            renderer._mm_to_px(x, y) for ring in rings for x, y in ring
        ]
        _, _, _, scale, cx, cy = renderer._compute_fit()
        renderer._fit_scale, renderer._fit_cx, renderer._fit_cy = scale, cx, cy
        return renderer, [
            renderer._mm_to_px_fit(x, y) for ring in rings for x, y in ring
        ]

    def test_every_corner_survives(self):
        """The regression in one line: four in, four out."""
        room = [(0.0, 0.0), (4000.0, 0.0), (4000.0, 4000.0), (0.0, 4000.0)]

        renderer, _ = self._fitted([room])

        assert len(renderer._points) == 4

    def test_add_pose_would_have_dropped_them(self):
        """Asserting the premise, so this test explains itself if the
        renderer's filter ever changes."""
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        renderer = MapRenderer(RendererConfig(), None, None)
        for x, y in [(0, 0), (4000, 0), (4000, 4000), (0, 4000)]:
            renderer.add_pose(x, y, 0.0)

        assert renderer.point_count < 4

    def test_the_room_fills_the_canvas(self):
        room = [(0.0, 0.0), (4000.0, 0.0), (4000.0, 4000.0), (0.0, 4000.0)]

        renderer, points = self._fitted([room])
        size = renderer._cfg.size_px
        xs = [p[0] for p in points]

        # Inside the canvas, and using most of it rather than a corner.
        assert 0 <= min(xs) and max(xs) <= size
        assert (max(xs) - min(xs)) > size * 0.5

    def test_borders_outside_the_rooms_still_fit(self):
        """The fit uses rooms, carpet AND borders. A wall beyond every
        room would otherwise be drawn off-canvas."""
        room = [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0)]
        border = [(-2000.0, -2000.0), (3000.0, -2000.0), (3000.0, 3000.0)]

        renderer, points = self._fitted([room, border])
        size = renderer._cfg.size_px

        assert all(0 <= x <= size and 0 <= y <= size for x, y in points)


class TestTheFitChangeDoesNotTouchClassic:
    """The fit fix writes `_points` directly on a MapRenderer, which is
    the same class Classic robots use for their coverage map.

    Worth checking rather than assuming: bypassing a filter is exactly
    the kind of change that works for the case it was written for and
    breaks the one it was not."""

    def test_the_two_paths_use_separate_renderer_instances(self):
        """Classic builds its renderer during setup; PrimeRoomsImage
        builds its own. Neither can see the other's points."""
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        classic = MapRenderer(RendererConfig(), None, None)
        for x in range(0, 1000, 100):
            classic.add_pose(x, 0, 0.0)
        before = classic.point_count

        prime = MapRenderer(RendererConfig(), None, None)
        prime._points = [prime._mm_to_px(x, y) for x, y in [(0, 0), (4000, 4000)]]

        assert classic.point_count == before

    def test_add_pose_still_filters_for_telemetry(self):
        """The filter is right for a driving robot and must stay. This
        change removes it from the polygon path only."""
        from custom_components.roomba_plus.map_renderer import (
            MapRenderer,
            RendererConfig,
        )

        renderer = MapRenderer(RendererConfig(), None, None)
        renderer.add_pose(0, 0, 0.0)
        renderer.add_pose(9000, 9000, 0.0)

        assert renderer.point_count == 1


class TestTheRobotMarkerIsActuallyVisible:
    """The robot's marker stands out from the trail it is at the end of. Checked on
    the pixels: drawn in nearly the trail's colour it is there and cannot be seen."""

    def _render(self, dock_at_end=False):
        import io
        from types import SimpleNamespace

        from PIL import Image

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity._renderer = None
        entity._polygons = {"r": [(0.0, 0.0), (4000.0, 0.0),
                                  (4000.0, 3000.0), (0.0, 3000.0)]}
        entity._names = {}
        entity._live_bundle = None
        positions = [(500.0 + i * 30, 1500.0, 0.0) for i in range(100)]
        entity._floor_plan = SimpleNamespace(
            carpet=[], borders=[],
            dock=(*positions[-1][:2], 0.0) if dock_at_end else None,
            room_names={}, room_polygons={},
        )
        entity._config_entry = SimpleNamespace(
            runtime_data=runtime_data(prime_positions=positions), options={}
        )
        image = Image.open(io.BytesIO(entity._render_png())).convert("RGB")
        return image, entity, positions

    @staticmethod
    def _distance(a, b):
        return sum(abs(x - y) for x, y in zip(a, b))

    def test_the_marker_is_big_enough_to_survive_scaling(self):
        """The marker is large enough on a card, where a picture of 600 pixels is
        shown at about a third of its size."""
        image, entity, positions = self._render()

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        width = image.size[0]
        # Sample outwards until the marker ends.
        radius = next(
            offset for offset in range(1, 40)
            if image.getpixel((round(px), round(py) + offset))
            == image.getpixel((round(px), round(py) + 39))
        )
        assert radius >= 10, "marker radius shrank"
        # Roughly nine pixels on a 250-pixel dashboard card.
        assert (radius * 2) / width * 250 >= 8

    def test_the_dock_is_a_square_not_a_second_circle(self):
        """Both used to be circles within two pixels of each other, so a
        viewer who spotted one dot still could not tell which marker it
        was. Shape says it now, independently of size and colour."""
        image, entity, positions = self._render(dock_at_end=True)

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        # A square's diagonal corner is filled; a circle's is background.
        corner = image.getpixel((round(px) + 6, round(py) + 6))
        assert corner != image.getpixel((round(px) + 30, round(py) + 30))

    def test_the_marker_stands_out_from_the_trail(self):
        image, entity, positions = self._render()

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        tx, ty = entity._renderer._mm_to_px_fit(*positions[50][:2])
        trail = image.getpixel((round(tx), round(ty)))
        body = image.getpixel((round(px), round(py) + 4))

        # The old marker scored 90 here and was invisible to two people.
        assert self._distance(body, trail) > 180

    def test_a_white_ring_separates_it_from_whatever_is_underneath(self):
        """The ring is what makes this robust. A hue chosen to contrast
        with the trail would still vanish on a coverage fill or a room
        of the wrong colour; a white outline does not."""
        image, entity, positions = self._render()

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        # At the marker's edge -- radius 11 since the size fix, so -7
        # now lands in the fill rather than on the ring.
        assert image.getpixel((round(px), round(py) - 11)) == (255, 255, 255)

    def test_the_dock_also_carries_a_ring(self):
        """The dock reads clearly against the trail (245) and much less
        so against a cleaned area (145): yellow on the coverage green.
        Not the 90 that made the robot invisible, but a marker whose
        legibility depends on whether its own room has been cleaned yet
        is worth making unconditional."""
        image, entity, positions = self._render(dock_at_end=True)

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        # The robot sits on the dock here and is drawn last, so probe
        # the dock's ring where the robot's own circle does not reach.
        assert (255, 255, 255) in [
            image.getpixel((round(px) + dx, round(py)))
            for dx in (-8, 8)
        ]

    def test_a_docked_robot_is_not_hidden_by_the_dock(self):
        """The dock used to be drawn after the robot, so a robot sitting
        on it disappeared underneath."""
        image, entity, positions = self._render(dock_at_end=True)

        px, py = entity._renderer._mm_to_px_fit(*positions[-1][:2])
        assert image.getpixel((round(px), round(py) + 4)) == (20, 110, 220)


class TestTrailCountersMeasureSurvival:
    """The counters say how many samples became points of the trail, not only how many
    came in: one without a `point`, or without x and y, is skipped."""

    def _feed(self, samples):
        from types import SimpleNamespace

        from custom_components.roomba_plus.image import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        data = runtime_data(
            prime_positions=[],
            live_map_stats={"position_points": 0},
        )
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data = data
        entity._feed_trail(SimpleNamespace(updates=samples))
        return data

    @staticmethod
    def _sample(x=None, y=None, with_point=True):
        """A tuple, as the library gives it."""
        from types import SimpleNamespace

        point = None if not with_point else (x, y)
        return SimpleNamespace(point=point, orientation=0.0)

    def test_good_samples_are_counted_as_added(self):
        data = self._feed([self._sample(1.0, 2.0), self._sample(1.1, 2.1)])

        assert data.live_map_stats["trail_points_added"] == 2
        assert len(data.prime_positions) == 2

    def test_a_sample_without_a_point_is_counted_as_skipped(self):
        data = self._feed([self._sample(with_point=False)])

        assert data.live_map_stats["trail_skipped_no_point"] == 1
        assert data.live_map_stats.get("trail_points_added", 0) == 0
        assert data.prime_positions == []

    def test_a_point_without_coordinates_is_counted_separately(self):
        """Two different failures deserve two different numbers: a
        missing point means the sample is shaped differently than
        expected, a missing x/y means the point is."""
        data = self._feed([self._sample(None, 2.0), self._sample(1.0, None)])

        assert data.live_map_stats["trail_skipped_no_xy"] == 2
        assert data.prime_positions == []

    def test_the_three_counters_account_for_every_sample(self):
        """The property that makes them useful: added plus the two skips
        equals what arrived, so a shortfall has exactly one place to
        hide."""
        samples = [
            self._sample(1.0, 2.0),
            self._sample(with_point=False),
            self._sample(None, 5.0),
            self._sample(1.1, 2.2),
        ]
        stats = self._feed(samples).live_map_stats

        total = (
            stats.get("trail_points_added", 0)
            + stats.get("trail_skipped_no_point", 0)
            + stats.get("trail_skipped_no_xy", 0)
        )
        assert total == len(samples)


class TestWatcherFailuresReachDiagnostics:
    """An error that starts the watcher again is in `last_error` too. Otherwise a
    download with all counters at zero does not tell "nothing arrived" from "crashing
    since the setup"."""

    def _entity(self):
        from custom_components.roomba_plus.image import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity._blid = "BLID"
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data = runtime_data(
            live_map_stats={"watch_failures": 0}
        )
        return entity

    def test_a_failure_is_counted_and_named(self):
        entity = self._entity()

        entity._record_watch_failure("ConnectionResetError()", 20.0)

        stats = entity._config_entry.runtime_data.live_map_stats
        assert stats["watch_failures"] == 1
        assert stats["last_watch_error"] == "ConnectionResetError()"
        assert stats["watch_retry_backoff_s"] == 20.0

    def test_repeated_failures_accumulate(self):
        """The count matters as much as the message: one failure at
        startup is noise, forty is the whole story."""
        entity = self._entity()

        for _ in range(40):
            entity._record_watch_failure("boom", 300.0)

        assert entity._config_entry.runtime_data.live_map_stats["watch_failures"] == 40

    def test_the_backoff_is_recorded_so_the_gap_is_explainable(self):
        """A four-minute gap between map updates is a grown backoff seen
        from the outside. Recording it turns a tester's impression into
        a number."""
        entity = self._entity()

        entity._record_watch_failure("boom", 300.0)

        assert entity._config_entry.runtime_data.live_map_stats[
            "watch_retry_backoff_s"
        ] == 300.0

    def test_missing_stats_do_not_raise(self):
        """This runs inside a background task -- an exception here would
        kill the very loop that is already failing."""

        from custom_components.roomba_plus.image import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity._blid = "B"
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data = runtime_data(live_map_stats=None)

        entity._record_watch_failure("boom", 5.0)


class TestTheVersionCheckWatchesTheMapOnScreen:
    """The version that is watched is that of the map on screen, not that of the first
    in the list. `_async_refresh_rooms()` shows the map the robot is on, and with two
    maps the two differ."""

    _MAPS = [
        {"p2map_id": "WHOLE_HOUSE", "active_p2mapv_id": "v1"},
        {"p2map_id": "BATHROOM", "active_p2mapv_id": "v9"},
    ]

    async def _refresh(self, *, reported, rendered_map, rendered_version, maps=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = PrimeRoomsImage("BLID", MagicMock(), hass_mock())
        entity.hass = hass_mock()
        entity._blid = "B"
        entity._rendered_for_map_version = rendered_version
        entity._rendered_map_id = rendered_map
        entity._async_refresh_rooms = AsyncMock()
        entry = make_entry()
        entry.runtime_data.prime_status_coordinator = MagicMock(
            data={"ro-currentstate": {
                "p2maps": self._MAPS if maps is None else maps,
                "cleanMissionStatus": {"p2mapId": reported},
            }}
        )
        entity._config_entry = entry

        await entity._async_refresh_if_map_changed()
        return entity

    @pytest.mark.asyncio
    async def test_a_change_to_the_second_map_is_noticed(self):
        """The bug. Rendering the bathroom map, its version moves, and
        the old check compared Whole House's version instead."""
        entity = await self._refresh(
            reported="BATHROOM", rendered_map="BATHROOM", rendered_version="v8"
        )

        entity._async_refresh_rooms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_change_to_a_map_not_on_screen_is_ignored(self):
        """The other half. Editing Whole House while the bathroom map is
        shown used to force a re-render for nothing."""
        maps = [
            {"p2map_id": "WHOLE_HOUSE", "active_p2mapv_id": "SOMETHING_NEW"},
            {"p2map_id": "BATHROOM", "active_p2mapv_id": "v9"},
        ]
        entity = await self._refresh(
            reported="BATHROOM", rendered_map="BATHROOM",
            rendered_version="v9", maps=maps,
        )

        entity._async_refresh_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_moving_between_floors_refreshes_even_at_the_same_version(self):
        """Neither map's version moves when the robot changes floors --
        only which one is rendered. Comparing the id is what catches
        it."""
        entity = await self._refresh(
            reported="BATHROOM", rendered_map="WHOLE_HOUSE", rendered_version="v9"
        )

        entity._async_refresh_rooms.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_unknown_reported_map_falls_back_to_the_first(self):
        """Same fallback the renderer uses -- parked or freshly booted,
        the robot reports no map at all."""
        entity = await self._refresh(
            reported=None, rendered_map="WHOLE_HOUSE", rendered_version="v1"
        )

        entity._async_refresh_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_single_map_account_is_unaffected(self):
        maps = [{"p2map_id": "ONLY", "active_p2mapv_id": "v3"}]
        entity = await self._refresh(
            reported="ONLY", rendered_map="ONLY", rendered_version="v3", maps=maps
        )

        entity._async_refresh_rooms.assert_not_awaited()


class TestTrailPointsAreActuallyAppended:
    """A sample becomes a point of the trail. `PositionSample.point` is a plain `(x,
    y)` tuple; read by attribute, every sample would be skipped, and without a trail
    there is no marker of the robot."""

    def _feed(self, cur_path):
        from roombapy_prime.models.livemap import PositionUpdateMessage

        from custom_components.roomba_plus.image import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        data = runtime_data(prime_positions=[], live_map_stats={})
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data = data
        entity._trail_mission_id = None
        entity._feed_trail(PositionUpdateMessage.from_json({"cur_path": cur_path}))
        return data

    def test_a_real_message_produces_real_points(self):
        """Parsed by the library's own from_json, not hand-built -- the
        hand-built fixture is exactly what would have agreed with the
        bug."""
        data = self._feed([1, 1.5, 2.5, 0.0, 2.0, 3.5, 4.5, 0.1, 2.0, 1700000000])

        assert len(data.prime_positions) == 2
        assert data.live_map_stats["trail_points_added"] == 2

    def test_metres_become_millimetres(self):
        data = self._feed([1, 1.5, 2.5, 0.0, 2.0, 1700000000])

        x_mm, y_mm, _heading = data.prime_positions[0]
        assert (x_mm, y_mm) == (1500.0, 2500.0)

    def test_nothing_is_skipped_for_a_well_formed_message(self):
        """The counters have to add up: every arriving sample either
        lands in the trail or is counted as skipped, and a healthy
        message skips none."""
        data = self._feed([1, 1.5, 2.5, 0.0, 2.0, 3.5, 4.5, 0.1, 2.0, 1700000000])

        assert data.live_map_stats.get("trail_skipped_no_point", 0) == 0
        assert data.live_map_stats.get("trail_skipped_no_xy", 0) == 0

    def test_a_malformed_point_is_counted_rather_than_raising(self):
        """Still runs inside a coordinator callback -- a shape that
        cannot be unpacked must be counted, not thrown."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.image import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        data = runtime_data(prime_positions=[], live_map_stats={})
        entity._config_entry = make_entry()
        entity._config_entry.runtime_data = data
        entity._trail_mission_id = None

        entity._feed_trail(SimpleNamespace(updates=[
            SimpleNamespace(point="nonsense", orientation=0.0),
            SimpleNamespace(point=(1.0,), orientation=0.0),
        ]))

        assert data.prime_positions == []
        assert data.live_map_stats["trail_skipped_no_xy"] == 2


class TestTheImageFollowsTheSelection:
    """The map chosen in the select is used for both, the drawing and the check of its
    version."""

    def _entity(self, selected):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = PrimeRoomsImage("BLID", MagicMock(), hass_mock())
        entity.hass = hass_mock()
        entity._blid = "B"
        entry = make_entry()
        entry.runtime_data = runtime_data(prime_selected_map_id=selected)
        entity._config_entry = entry
        return entity

    @pytest.mark.asyncio
    async def test_the_version_check_watches_the_selected_map(self):
        from unittest.mock import AsyncMock, MagicMock

        entity = self._entity("M_BATH")
        entity._rendered_for_map_version = "v1"
        entity._rendered_map_id = "M_BATH"
        entity._async_refresh_rooms = AsyncMock()
        coordinator = MagicMock()
        coordinator.data = {"ro-currentstate": {
            "p2maps": [
                {"p2map_id": "M_HOUSE", "active_p2mapv_id": "v1"},
                {"p2map_id": "M_BATH", "active_p2mapv_id": "v2"},
            ],
            # The robot says it is on the house map; the user chose the
            # bathroom one, and the choice wins.
            "cleanMissionStatus": {"p2mapId": "M_HOUSE"},
        }}
        entity._config_entry.runtime_data.prime_status_coordinator = coordinator

        await entity._async_refresh_if_map_changed()

        entity._async_refresh_rooms.assert_awaited_once()
        assert entity._rendered_map_id == "M_BATH"


class TestTheTrailClearsOnANewMissionNumber:
    """The trail also ends when the mission number changes. A Prime robot may report
    its state only around the ends of a mission, so the start itself can go unseen."""

    def _coordinator(self, points=5):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_coordinator import (
            PrimeStatusCoordinator,
        )

        coordinator = PrimeStatusCoordinator(hass_mock(), MagicMock(), "PRIME", MagicMock())
        coordinator._trail_mission_id = None
        coordinator.hass = hass_mock()
        entry = make_entry()
        entry.entry_id = "E"
        entry.runtime_data = runtime_data(
            prime_positions=[(1.0, 2.0, 0.0)] * points,
            mission_timer_store=MagicMock(),
        )
        coordinator.config_entry = entry
        # Mission-end work goes onto the entry (4.5.0); a bare mock
        # would leave its coroutine unawaited.
        from tests.conftest import close_entry_tasks
        close_entry_tasks(entry)
        coordinator.entry = entry
        return coordinator

    @staticmethod
    def _shadow(phase, nmssn):
        return {
            "ro-currentstate": {
                "cleanMissionStatus": {"phase": phase, "nMssn": nmssn}
            }
        }

    def _positions(self, coordinator):
        return coordinator.config_entry.runtime_data.prime_positions

    def test_a_new_mission_clears_even_while_charging(self):
        """The case that was broken. Both captures around a mission read
        `charge`, and the number moved in between."""
        coordinator = self._coordinator()
        coordinator._note_phase_for_timer(self._shadow("charge", 306))
        self._positions(coordinator).extend([(1.0, 2.0, 0.0)] * 5)

        coordinator._note_phase_for_timer(self._shadow("charge", 307))

        assert self._positions(coordinator) == []

    def test_the_same_mission_keeps_its_trail(self):
        coordinator = self._coordinator()
        coordinator._note_phase_for_timer(self._shadow("run", 306))
        self._positions(coordinator).extend([(1.0, 2.0, 0.0)] * 5)

        coordinator._note_phase_for_timer(self._shadow("charge", 306))

        assert len(self._positions(coordinator)) == 5

    def test_a_robot_reporting_no_number_never_clears(self):
        """The fallback is inert on purpose: with no number the value
        never changes, which is the old behaviour rather than a trail
        that clears at random."""
        coordinator = self._coordinator()
        for phase in ("run", "charge", "run"):
            coordinator._note_phase_for_timer(
                {"ro-currentstate": {"cleanMissionStatus": {"phase": phase}}}
            )
            self._positions(coordinator).extend([(1.0, 2.0, 0.0)])

        assert len(self._positions(coordinator)) > 5

    def test_four_missions_leave_only_the_last(self):
        """His case, end to end."""
        coordinator = self._coordinator(points=0)
        for number in (306, 307, 308, 309):
            self._positions(coordinator).extend([(1.0, 2.0, 0.0)] * 10)
            coordinator._note_phase_for_timer(self._shadow("charge", number))

        assert self._positions(coordinator) == []


class TestTheDockIsDrawnWhereItWasSeen:
    """The dock is drawn where the robot last stood while charging. The bundle's
    `dockPose` is where it was when the map was made, and nothing corrects it when the
    dock moves."""

    def _image(self, *, observed=None, bundle=(1000.0, 2000.0, 0.0)):
        from types import SimpleNamespace

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entry = make_entry()
        entry.runtime_data = runtime_data(prime_observed_dock=observed)
        entity._config_entry = entry
        entity._floor_plan = SimpleNamespace(dock=bundle)
        return entity

    def test_an_observation_wins_over_the_bundle(self):
        assert self._image(observed=(500.0, 600.0))._dock_position() == (500.0, 600.0)

    def test_the_bundle_is_the_fallback_not_a_last_resort(self):
        """Available immediately, on every account, without waiting for
        a mission to end. A remembered dock in roughly the right place
        beats no dock at all."""
        assert self._image()._dock_position() == (1000.0, 2000.0)

    def test_no_source_draws_nothing(self):
        assert self._image(bundle=None)._dock_position() is None

    def test_a_malformed_observation_falls_back(self):
        for bad in ((1.0,), "nope", 7):
            assert self._image(observed=bad)._dock_position() == (1000.0, 2000.0)


class TestTheDockIsLearnedWhileCharging:
    """Read at `charge` rather than at the end of the mission: the trail
    is cleared when the NEXT mission starts, so it is still intact here,
    and `charge` is the one phase where the robot is unambiguously on
    the dock rather than on its way to it."""

    def _coordinator(self, positions, phase="charge"):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_coordinator import (
            PrimeStatusCoordinator,
        )

        coordinator = PrimeStatusCoordinator(hass_mock(), MagicMock(), "PRIME", MagicMock())
        coordinator._trail_mission_id = "m1"
        coordinator.hass = hass_mock()
        entry = make_entry()
        entry.entry_id = "E"
        entry.runtime_data = runtime_data(
            prime_positions=positions,
            prime_observed_dock=None,
            mission_timer_store=MagicMock(),
        )
        coordinator.config_entry = entry
        # Mission-end work goes onto the entry (4.5.0); a bare mock
        # would leave its coroutine unawaited.
        from tests.conftest import close_entry_tasks
        close_entry_tasks(entry)
        coordinator.entry = entry
        shadows = {"ro-currentstate": {
            "cleanMissionStatus": {"phase": phase, "nMssn": 1}
        }}
        coordinator._note_phase_for_timer(shadows)
        return entry.runtime_data

    def test_the_last_point_while_charging_becomes_the_dock(self):
        data = self._coordinator([(10.0, 20.0, 0.0), (700.0, 800.0, 1.5)])

        assert data.prime_observed_dock == (700.0, 800.0)

    def test_a_running_robot_teaches_nothing(self):
        """It is somewhere in the middle of the floor."""
        data = self._coordinator([(700.0, 800.0, 0.0)], phase="run")

        assert data.prime_observed_dock is None

    def test_an_empty_trail_teaches_nothing(self):
        """A robot docked since startup has no positions, and the bundle
        value stands -- which is the behaviour this had all along."""
        data = self._coordinator([])

        assert data.prime_observed_dock is None


class TestStaticPrimeRoomsMap:
    def test_live_variant_has_a_non_colliding_entity_slug(self):
        """The existing raw image already owns ``cleaning_map`` on upgrades."""
        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity._include_live = True

        assert entity.suggested_object_id == "prime_cleaning_map"

    def test_card_source_includes_live_coverage(self):
        """The static Rooms Map is also the card's live map source."""
        import io

        from PIL import Image

        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity._include_live = False
        entity._show_live_overlay = True
        entity._renderer = None
        entity._polygons = {
            "room": [(0.0, 0.0), (2000.0, 0.0), (2000.0, 2000.0), (0.0, 2000.0)]
        }
        entity._floor_plan = SimpleNamespace(
            floor_plan=[], furniture=[], carpet=[], borders=[], dock=None
        )
        entity._live_bundle = {
            "coverage": {"features": [{"geometry": {"type": "Polygon", "coordinates": [
                [[0.5, 0.5], [1.5, 0.5], [1.5, 1.5], [0.5, 1.5]]
            ]}}]}
        }
        entity._config_entry = SimpleNamespace(
            runtime_data=runtime_data(prime_positions=[]), options={}
        )

        image = Image.open(io.BytesIO(entity._render_png())).convert("RGB")

        assert image.getpixel((300, 300)) == (120, 190, 145)


class TestZonesHaveNamesToo:
    """Zones have names as well, in the `name` of `CleanZoneFeatureProperties`, in
    another layer than the rooms."""

    @staticmethod
    def _layer(features):
        return {"cleanZones": {"features": features}}

    def test_a_named_zone_is_found(self):
        from custom_components.roomba_plus.prime_room_map import (
            _zone_names_from_bundle,
        )

        names = _zone_names_from_bundle(self._layer([
            {"properties": {"id": "13", "name": "Under the sofa"}},
        ]))

        assert names == {"13": "Under the sofa"}

    def test_an_unnamed_zone_is_left_alone(self):
        """An ad-hoc zone is a rectangle drawn for one run and has no
        name to find. Falling back to `Zone {id}` is right for it."""
        from custom_components.roomba_plus.prime_room_map import (
            _zone_names_from_bundle,
        )

        assert _zone_names_from_bundle(self._layer([
            {"properties": {"id": "14"}},
            {"properties": {"id": "15", "name": ""}},
        ])) == {}

    def test_the_id_can_sit_on_the_feature(self):
        from custom_components.roomba_plus.prime_room_map import (
            _zone_names_from_bundle,
        )

        names = _zone_names_from_bundle(self._layer([
            {"id": "16", "properties": {"name": "Hallway corner"}},
        ]))

        assert names == {"16": "Hallway corner"}

    def test_a_missing_layer_is_not_an_error(self):
        """The bundle's file list varies by robot — three testers, three
        different sets. Absent means empty."""
        from custom_components.roomba_plus.prime_room_map import (
            _zone_names_from_bundle,
        )

        assert _zone_names_from_bundle({}) == {}
        assert _zone_names_from_bundle(None) == {}
        assert _zone_names_from_bundle({"cleanZones": None}) == {}


class TestTheRobotIsDrawnOnlyOnItsOwnMap:
    """The robot and its trail are drawn only on the map it is on, not on another one
    that was chosen."""

    @staticmethod
    def _image(plan_id, live_id):
        from types import SimpleNamespace

        from custom_components.roomba_plus.image import PrimeRoomsImage

        image = built(PrimeRoomsImage)
        image._floor_plan = SimpleNamespace(p2map_id=plan_id)
        image._config_entry = make_entry()
        # On the entity: nothing writes a live bundle to runtime_data.
        image._live_bundle = (
            {"manifest": {"pmap_id": live_id}} if live_id else None
        )
        return image

    def test_a_different_map_hides_the_robot(self):
        assert not self._image("MAP_A", "MAP_B")._live_position_belongs_here()

    def test_the_driving_map_shows_it(self):
        assert self._image("MAP_A", "MAP_A")._live_position_belongs_here()

    def test_no_live_bundle_counts_as_matching(self):
        """One map is the common case, and its positions are always the
        right ones. A single-map household must not lose its live
        position to fix a multi-map one."""
        assert self._image("MAP_A", None)._live_position_belongs_here()

    def test_a_plan_without_an_id_counts_as_matching(self):
        assert self._image(None, "MAP_B")._live_position_belongs_here()


class TestZoneNamesReachTheRenderedMap:
    """The picture has the names of `runtime.prime_room_names`, which is made of the
    rooms layer, the `cleanZones` layer and the names in the last command. From the
    rooms layer alone it would have no names of zones."""

    @staticmethod
    def _plan(*, rooms_layer, stored_names):
        import asyncio
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.prime_room_map import (
            async_build_prime_floor_plan,
        )

        entry = make_entry(runtime_data=prime_data())
        entry.runtime_data.prime_room_names = stored_names
        robot = entry.runtime_data.prime_robot
        entry.runtime_data.prime_rest = robot
        robot.get_map_geojson_link = AsyncMock(return_value={"map_url": "https://x"})
        robot.download_map_bundle = AsyncMock(return_value=b"tgz")

        parsed = {"rooms": rooms_layer}
        with patch(
            "roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed
        ):
            return asyncio.get_event_loop().run_until_complete(
                async_build_prime_floor_plan(entry, "MAP-1", "V1")
            )

    def test_a_zone_name_the_rooms_layer_lacks_still_reaches_the_plan(self):
        """Zone 101's name lives in the merged store, not in `rooms`.
        Before the fix it never left the builder."""
        plan = self._plan(
            rooms_layer={"features": []},
            stored_names={"101": "Sofa corner"},
        )

        assert plan.room_names.get("101") == "Sofa corner"

    def test_the_rooms_layer_still_wins_a_collision(self):
        """A name typed into the map editor beats one carried along by
        whichever command last cleaned the region -- the same ranking
        the merge above already applies."""
        plan = self._plan(
            rooms_layer={
                "features": [
                    {
                        "properties": {"id": "10", "name": "Kitchen"},
                        "geometry": {"type": "Polygon", "coordinates": [[]]},
                    }
                ]
            },
            stored_names={"10": "Stale name from a command"},
        )

        assert plan.room_names.get("10") == "Kitchen"

    def test_no_stored_names_is_not_an_error(self):
        """A first build, before anything has been merged."""
        plan = self._plan(rooms_layer={"features": []}, stored_names=None)

        assert plan.room_names == {}


class TestWhatTheFloorPlanKeepsOfTheBundle:
    @staticmethod
    async def _read(parsed):
        entry = SimpleNamespace(entry_id="E", title="P", options={}, data={}, runtime_data=runtime_data())
        rest = prime_client(
            get_map_geojson_link=AsyncMock(return_value={"map_url": "https://x"}),
            download_map_bundle=AsyncMock(return_value=b"tgz"),
        )
        entry.runtime_data.prime_robot = entry.runtime_data.prime_rest = rest
        with (
            patch("roombapy_prime.models.map_bundle.parse_map_bundle", return_value=parsed),
            patch.object(prime_room_map, "_async_current_regions", AsyncMock(return_value=None)),
        ):
            plan = await prime_room_map.async_build_prime_floor_plan(entry, "MAP-1", "V1")
        return plan, entry.runtime_data

    @pytest.mark.asyncio
    async def test_all_three_zone_files_for_the_map_of_an_idle_robot(self):
        layers = {
            name: {"features": [{"id": name, "properties": {}}]}
            for name in ("cleanZones", "adHocCleanZones", "policyZones")
        }
        plan, _data = await self._read({"rooms": {"features": []}, **layers})

        assert plan.zone_layers == layers

    @pytest.mark.asyncio
    async def test_a_room_keeps_its_name_under_a_zone_with_the_same_number(self):
        """The room's name is the one the user set on purpose, and every
        list in Home Assistant reads it from the runtime data."""
        _plan, data = await self._read({
            "rooms": {"features": [{"properties": {"id": "10", "name": "Kitchen"}}]},
            "cleanZones": {"features": [
                {"properties": {"id": "10", "name": "Sofa"}},
                {"properties": {"id": "11", "name": "Rug"}},
            ]},
        })

        assert data.prime_room_names == {"10": "Kitchen", "11": "Rug"}


class TestZonesReachTheMap:
    """A zone's outline is read as well as its name: a `CleanZoneFeature` has a
    Polygon beside the name. The `map_clean_zones` option decides whether it is drawn."""

    @staticmethod
    def _bundle():
        return {
            "rooms": {"features": [{
                "id": "10",
                "geometry": {"type": "Polygon", "coordinates": [[
                    [0, 0], [3, 0], [3, 3], [0, 3],
                ]]},
                "properties": {"name": "Kitchen"},
            }]},
            "cleanZones": {"features": [{
                "id": "101",
                "geometry": {"type": "Polygon", "coordinates": [[
                    [1, 1], [2, 1], [2, 2], [1, 2],
                ]]},
                "properties": {"name": "Guest Access Zone"},
            }]},
        }

    def test_a_zone_gets_a_polygon(self):
        from custom_components.roomba_plus.prime_room_map import (
            _room_polygons_from_bundle,
        )

        polys = _room_polygons_from_bundle(self._bundle()["cleanZones"])

        assert "101" in polys
        assert len(polys["101"]) >= 3

    def test_zones_are_kept_apart_from_rooms(self):
        """A zone sits inside a room. Merged into one set it would be
        filled over the room it belongs to."""
        from custom_components.roomba_plus.prime_room_map import (
            _room_polygons_from_bundle,
        )

        rooms = _room_polygons_from_bundle(self._bundle()["rooms"])
        zones = _room_polygons_from_bundle(self._bundle()["cleanZones"])

        assert set(rooms) == {"10"}
        assert set(zones) == {"101"}

    def test_a_bundle_without_zones_is_fine(self):
        from custom_components.roomba_plus.prime_room_map import (
            _room_polygons_from_bundle,
        )

        assert _room_polygons_from_bundle(None) == {}


class TestZonesAreActuallyDrawn:
    """The zones are in the picture: a PNG is made and its pixels are looked at."""

    @staticmethod
    def _rendered(zone_polygons):
        import io

        from PIL import Image

        from custom_components.roomba_plus.image import PrimeRoomsImage
        from custom_components.roomba_plus.prime_room_map import PrimeFloorPlan

        entity = built(PrimeRoomsImage)
        entity._renderer = None
        entity._names = {}
        entity._last_settings = {}
        entity._config_entry = make_entry()
        entity._config_entry.options = {}
        # Explicit empties: a MagicMock returns a Mock for every
        # attribute, and the renderer unpacks these.
        entity._config_entry.runtime_data.prime_positions = []
        # A room to give the canvas an extent, so the zone is drawn
        # inside a fitted image rather than defining the fit alone.
        entity._polygons = {
            "10": [(0.0, 0.0), (4000.0, 0.0), (4000.0, 4000.0), (0.0, 4000.0)]
        }
        entity._zone_polygons = zone_polygons
        entity._live_bundle = None
        entity._robot_pose = None
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons={}, floor_plan=[], borders=[],
            carpet=[], furniture=[], dock=None,
        )
        return Image.open(io.BytesIO(entity._render_png())).convert("RGB")

    def test_a_zone_changes_the_image(self):
        """The assertion that would have caught a silent no-op."""
        without = self._rendered({})
        with_zone = self._rendered({
            "101": [
                (1000.0, 1000.0), (3000.0, 1000.0),
                (3000.0, 3000.0), (1000.0, 3000.0),
            ]
        })

        assert pixels_of(without) != pixels_of(with_zone)

    def test_the_zone_outline_is_its_own_colour(self):
        """Blue, so it reads as a marked-out part of a room rather than
        another room. A fill would hide the room it belongs to."""
        img = self._rendered({
            "101": [
                (1000.0, 1000.0), (3000.0, 1000.0),
                (3000.0, 3000.0), (1000.0, 3000.0),
            ]
        })

        assert (120, 190, 255) in set(pixels_of(img))

    def test_no_zones_renders_nothing_extra(self):
        """A robot with no saved zones must not gain stray lines."""
        img = self._rendered({})

        assert (120, 190, 255) not in set(pixels_of(img))


# ── A map bundle that is not always shaped the same ── A bare Feature instead of a
# collection, rings that are none, a dock without numbers: take what can be read, skip
# the rest, invent no geometry.

def _sq(x=0.0, y=0.0, s=1.0):
    return [[[x, y], [x + s, y], [x + s, y + s], [x, y + s], [x, y]]]


def _feature(fid, name=None, coords=None, kind="Polygon", props=None):
    p = dict(props or {})
    if name:
        p["name"] = name
    return {"type": "Feature", "id": fid, "properties": p,
            "geometry": {"type": kind, "coordinates": coords if coords is not None else _sq()}}


class TestMapBundleParsing:

    def test_a_ring_that_is_not_coordinates_is_empty(self):
        from custom_components.roomba_plus.prime_room_map import _ring_mm

        assert _ring_mm(SimpleNamespace(coordinates=[["a", "b"]])) == []
        assert _ring_mm(SimpleNamespace(coordinates=[[1, 2, 3]])) == []

    def test_a_bare_feature_is_read_like_a_collection(self):
        from custom_components.roomba_plus import prime_room_map as prm

        f = _feature("3", "Kitchen")
        assert prm._room_names_from_bundle(f) == {"3": "Kitchen"}
        assert "3" in prm._room_polygons_from_bundle(f)
        assert len(prm.rings_mm(f)) == 1

    def test_a_room_without_an_id_has_no_polygon(self):
        from custom_components.roomba_plus.prime_room_map import _room_polygons_from_bundle

        f = _feature(None, "Nameless")
        assert _room_polygons_from_bundle({"features": [f]}) == {}

    def test_zone_layers_skip_what_is_not_a_feature(self):
        from custom_components.roomba_plus.prime_room_map import _zone_names_from_bundle

        layers = {"cleanZones": {"features": ["junk", {"properties": {"id": "z1", "name": "Rug"}}]}}
        assert _zone_names_from_bundle(layers) == {"z1": "Rug"}

    def test_a_broken_ring_is_skipped_and_the_rest_kept(self):
        from custom_components.roomba_plus.prime_room_map import rings_mm

        bad = _feature("1", coords=[[["x", "y"], [1, 1], [2, 2]]])
        good = _feature("2")
        assert len(rings_mm({"features": [bad, good]})) == 1

    @pytest.mark.parametrize("kind,coords,erwartet", [
        ("LineString", [[0, 0], [1, 0]], 1),
        ("MultiLineString", [[[0, 0], [1, 0]], [[0, 1], [1, 1]]], 2),
        ("Polygon", _sq(), 1),
        ("MultiPolygon", [_sq(), _sq(5, 5)], 2),
    ])
    def test_lines_of_every_geometry_kind(self, kind, coords, erwartet):
        from custom_components.roomba_plus.prime_room_map import lines_mm

        assert len(lines_mm(_feature("b", coords=coords, kind=kind))) == erwartet

    def test_a_dock_point_without_numbers_is_skipped(self):
        from custom_components.roomba_plus.prime_room_map import METRES_TO_MM, _dock_from

        features = {"features": [
            {"geometry": {"coordinates": [1]}},                    # too short
            {"geometry": {"coordinates": ["a", "b"]}},             # not numbers
            {"geometry": {"coordinates": [1.0, 2.0]}, "properties": {"orientation": 90}},
        ]}
        assert _dock_from(features) == (1.0 * METRES_TO_MM, 2.0 * METRES_TO_MM, 90.0)


class TestFloorPlanBuild:

    @pytest.mark.asyncio
    async def test_no_robot_gives_an_empty_plan(self):
        from custom_components.roomba_plus.prime_room_map import async_build_prime_floor_plan

        entry = SimpleNamespace(runtime_data=runtime_data(prime_robot=None, prime_rest=None))
        plan = await async_build_prime_floor_plan(entry, "m", "v")
        assert plan.room_names == {} and plan.floor_plan == []

    @pytest.mark.asyncio
    async def test_a_link_without_a_url_gives_an_empty_plan(self):
        from custom_components.roomba_plus.prime_room_map import async_build_prime_floor_plan

        robot = prime_client()
        robot.get_map_geojson_link = AsyncMock(return_value={"expires": 3600})
        entry = SimpleNamespace(runtime_data=runtime_data(prime_robot=robot, prime_rest=robot))
        plan = await async_build_prime_floor_plan(entry, "m", "v")
        assert plan.room_polygons == {}
        robot.download_map_bundle.assert_not_called()


class TestAMapOptionSavedIsAMapRedrawn:
    """Switching "Draw room names" on changed nothing on the Prime rooms
    map until the robot re-versioned its map: the image is rendered when
    the map version moves (found answering a tester, #189). The polygons
    are already loaded, so the redraw needs no cloud call."""

    @pytest.mark.asyncio
    async def test_an_options_change_redraws_and_announces_a_new_picture(self, hass):
        from unittest.mock import AsyncMock, MagicMock, patch

        from custom_components.roomba_plus.entity import IRobotEntity
        from custom_components.roomba_plus.image import PrimeRoomsImage

        entity = built(PrimeRoomsImage)
        entity._refresh_lock = asyncio.Lock()  # set by __init__ (#284)
        entity._undrawn, entity._retry_undrawn_at, entity._refresh_generation = (None, None), 0.0, 0
        entity.hass = hass
        entity._show_live_overlay = False
        entity._polygons = {"r1": [(0, 0), (10, 0), (10, 10)]}
        entity._png = b"OLD"
        entity._render_png = MagicMock(return_value=b"NEW")
        entity._async_refresh_rooms = AsyncMock()
        entity.async_on_remove = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity._attr_image_last_updated = None
        listeners: list = []
        entry = make_entry()
        entry.add_update_listener = lambda cb: listeners.append(cb) or (lambda: None)
        entity._config_entry = entry

        with patch.object(IRobotEntity, "async_added_to_hass", AsyncMock()):
            await entity.async_added_to_hass()
        assert len(listeners) == 1

        await listeners[0](hass, entry)

        assert entity._png == b"NEW"
        assert entity._attr_image_last_updated is not None
        entity.async_write_ha_state.assert_called_once()


class TestThePrimeRoomsMapMarksDoors:
    """4.5.0: doors where two rooms' polygons meet; walls from the polygons
    only when the bundle has no floor plan of its own."""

    ROOM = [(0.0, 0.0), (3000.0, 0.0), (3000.0, 3000.0), (0.0, 3000.0)]
    HALL = [(0.0, -1500.0), (6000.0, -1500.0), (6000.0, -150.0), (2000.0, -150.0),
            (2000.0, 0.0), (1100.0, 0.0), (1100.0, -150.0), (0.0, -150.0)]

    def _image(self, floor_plan=()):
        from custom_components.roomba_plus.image import PrimeRoomsImage
        from custom_components.roomba_plus.prime_room_map import PrimeFloorPlan

        entity = built(PrimeRoomsImage)
        entity._renderer = None
        entity._names = {}
        entity._last_settings = {}
        entity._config_entry = make_entry()
        entity._config_entry.options = {}
        entity._config_entry.runtime_data.prime_positions = []
        entity._polygons = {"1": self.ROOM, "2": self.HALL}
        import io

        from PIL import Image
        entity._zone_polygons = {}
        entity._live_bundle = None
        entity._robot_pose = None
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons={}, floor_plan=list(floor_plan), borders=[],
            carpet=[], furniture=[], dock=None,
        )
        image = Image.open(io.BytesIO(entity._render_png())).convert("RGB")
        return entity, image

    def _at(self, entity, x, y):
        return tuple(map(round, entity._renderer._mm_to_px_fit(x, y)))  # noqa: SLF001

    def test_the_door_and_walls_without_a_floor_plan(self):
        from custom_components.roomba_plus.image_common import ROOMS_MAP_DOOR, ROOMS_MAP_WALL

        entity, image = self._image()
        assert image.getpixel(self._at(entity, 1500, 0)) == ROOMS_MAP_DOOR
        assert image.getpixel(self._at(entity, 2500, -75)) == ROOMS_MAP_WALL

    def test_with_a_floor_plan_its_walls_stay_iRobots(self):
        from custom_components.roomba_plus.image_common import ROOMS_MAP_DOOR, ROOMS_MAP_WALL

        entity, image = self._image(floor_plan=[[(-500.0, 3500.0), (6500.0, 3500.0)]])
        assert image.getpixel(self._at(entity, 1500, 0)) == ROOMS_MAP_DOOR
        assert image.getpixel(self._at(entity, 2500, -75)) != ROOMS_MAP_WALL


class TestARoomTheMapHasLost:
    """#300 (@KarstenHecker111, 415 Combo): a room merged into another in
    the app stayed in the room select, as a zone, across restarts."""

    MAP = "MAP-1"

    def _entry(self, hass, regions, *, names=None, map_ids=None, former=None, command=None,
               by_map=None):
        from custom_components.roomba_plus.prime_rest import PrimeRest

        class Cloud:
            """The account's client: what the calls of one map build need."""

            async def get_map_geojson_link(self, map_id, map_version):
                return {"map_url": "https://x"}

            async def get_map_version(self, map_id, map_version):
                assert (map_id, map_version) == ("MAP-1", "V2")
                if regions is None:
                    raise OSError("cloud away")
                return {"geojson_details": {"regions": [
                    {"id": rid, "name": name} for rid, name in regions.items()
                ]}}

        rest = PrimeRest(Cloud(), "BLID1")
        rest.download_map_bundle = AsyncMock(return_value=b"tgz")
        return SimpleNamespace(entry_id="E300", runtime_data=runtime_data(
            prime_robot=prime_client(), prime_rest=rest, hass_ref=hass,
            prime_room_names=dict(names or {}), prime_room_map_ids=dict(map_ids or {}),
            prime_former_room_names=dict(former or {}),
            prime_room_names_by_map=dict(by_map or {}), prime_map_versions={}, prime_names_read={},
            reported={"lastCommand": command or {}},
        ))

    async def _build(self, entry, rooms, zones=None):
        from unittest.mock import patch

        from custom_components.roomba_plus.prime_room_map import async_build_prime_floor_plan

        def layer(named):
            return {"features": [
                {"id": rid, "properties": {"name": name}} for rid, name in named.items()
            ]}

        with patch("roombapy_prime.models.map_bundle.parse_map_bundle",
                   return_value={"rooms": layer(rooms), "cleanZones": layer(zones or {})}):
            return await async_build_prime_floor_plan(entry, self.MAP, "V2")

    OLD = {"10": "Kitchen", "18": "Hall", "19": "Raum1"}
    ON_MAP_1 = {"10": "MAP-1", "18": "MAP-1", "19": "MAP-1"}
    NOW = {"10": "Kitchen", "18": "Hall"}

    async def test_it_goes_and_stays_away_after_a_restart(self, hass):
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        from custom_components.roomba_plus.prime_room_map import (
            SIGNAL_PRIME_ROOM_NAMES, async_restore_prime_room_names,
        )

        told = []
        async_dispatcher_connect(
            hass, SIGNAL_PRIME_ROOM_NAMES.format("E300"), lambda: told.append(1),
        )
        entry = self._entry(hass, self.NOW, names=self.OLD, map_ids=self.ON_MAP_1)
        plan = await self._build(entry, self.NOW)
        await hass.async_block_till_done()

        data = entry.runtime_data
        assert data.prime_room_names == plan.room_names == self.NOW
        assert data.prime_room_map_ids == {"10": "MAP-1", "18": "MAP-1"}
        assert data.prime_former_room_names == {"19": "Raum1"}
        assert told == [1]  # the select reads its list again

        await self._build(entry, self.NOW)
        await hass.async_block_till_done()
        assert told == [1]  # once, not on every map read

        after = self._entry(hass, self.NOW)
        await async_restore_prime_room_names(hass, after)
        assert after.runtime_data.prime_room_names == self.NOW
        assert after.runtime_data.prime_former_room_names == {"19": "Raum1"}

    async def test_a_second_merge_keeps_the_first_lost_name(self, hass):
        """Past missions name both rooms."""
        entry = self._entry(hass, {"10": "Kitchen"}, names=self.NOW, former={"19": "Raum1"},
                            map_ids={"10": "MAP-1", "18": "MAP-1"})
        await self._build(entry, {"10": "Kitchen"})
        assert entry.runtime_data.prime_former_room_names == {"18": "Hall", "19": "Raum1"}

    async def test_saved_when_a_name_changed_and_only_then(self, hass, monkeypatch):
        """Every map read passes here; the disk is written for a change."""
        from custom_components.roomba_plus import prime_room_map

        saved = AsyncMock()
        monkeypatch.setattr(prime_room_map, "_async_save_prime_room_names", saved)
        entry = self._entry(hass, self.NOW, names=self.NOW, former={"19": "Raum1"},
                            map_ids={"10": "MAP-1", "18": "MAP-1"}, by_map={"MAP-1": self.NOW})
        await self._build(entry, self.NOW)
        saved.assert_not_awaited()
        await self._build(entry, {"10": "Kitchen", "18": "Hallway"})
        saved.assert_awaited_once()

    async def test_the_last_command_does_not_bring_it_back(self, hass):
        command = {"command": "start", "regions": [{"region_id": "19", "region_name": "Raum1"}]}
        entry = self._entry(hass, self.NOW, names=self.OLD, map_ids=self.ON_MAP_1, command=command)
        await self._build(entry, self.NOW)
        assert entry.runtime_data.prime_room_names == self.NOW

    async def test_a_region_that_is_back_is_offered_again(self, hass):
        entry = self._entry(hass, self.OLD, names=self.NOW, former={"19": "Raum1"},
                            map_ids={"10": "MAP-1", "18": "MAP-1"})
        await self._build(entry, self.OLD)
        assert entry.runtime_data.prime_room_names == self.OLD
        assert entry.runtime_data.prime_former_room_names == {}

    @pytest.mark.parametrize("regions, map_ids, zones", [
        # A zone only the version document lists (@chairstacker).
        ({**NOW, "19": None}, ON_MAP_1, {}),
        # A zone only the bundle lists.
        (NOW, ON_MAP_1, {"19": "Raum1"}),
        # The document could not be read, or lists nothing.
        (None, ON_MAP_1, {}),
        ({}, ON_MAP_1, {}),
        # A region of another map, and one no map is known for.
        (NOW, {**ON_MAP_1, "19": "MAP-2"}, {}),
        (NOW, {"10": "MAP-1", "18": "MAP-1"}, {}),
    ])
    async def test_nothing_goes_without_evidence(self, hass, regions, map_ids, zones):
        entry = self._entry(hass, regions, names=self.OLD, map_ids=map_ids)
        await self._build(entry, self.NOW, zones)
        assert entry.runtime_data.prime_room_names == self.OLD
        assert entry.runtime_data.prime_former_room_names == {}


_ids = st.sampled_from([str(n) for n in range(10, 20)])


@given(
    kept=st.dictionaries(_ids, st.sampled_from(["MAP-1", "MAP-2"])),
    current=st.sets(_ids),
)
def test_only_this_maps_missing_regions_are_gone(kept, current):
    from custom_components.roomba_plus.prime_room_map import regions_gone_from_map

    gone = regions_gone_from_map(kept, "MAP-1", current)
    assert all(kept[rid] == "MAP-1" for rid in gone)
    assert not gone & current
    # What is left of this map is on the map, unless the map said nothing.
    left = {rid for rid, mid in kept.items() if mid == "MAP-1"} - gone
    assert left <= current or (not current and not gone)


class TestTwoMapsWithTheSameNumbers:
    """#321 (@arielgr): two floors, both with rooms 10, 11 and 13. One
    name per number gave the first floor the second floor's names."""

    FIRST = {"10": "Dining Room", "11": "Living Room", "12": "Kitchen", "13": "Bathroom"}
    SECOND = {"10": "Master Bedroom", "11": "Hallway", "13": "Master Bathroom", "14": "Office"}
    VERSIONS = [
        {"p2map_id": "MAP-1", "active_p2mapv_id": "V1"},
        {"p2map_id": "MAP-2", "active_p2mapv_id": "V1"},
    ]

    def _entry(self, hass, maps=None):
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.prime_rest import PrimeRest

        maps = maps or {"MAP-1": self.FIRST, "MAP-2": self.SECOND}
        cloud = SimpleNamespace(
            get_map_geojson_link=AsyncMock(return_value={"map_url": "https://x"}),
            get_map_version=AsyncMock(side_effect=lambda map_id, _version: {
                "geojson_details": {"regions": [
                    {"id": rid, "name": name} for rid, name in maps[map_id].items()
                ]}}),
        )
        rest = PrimeRest(cloud, "0123456789ABCDEF")
        rest.download_map_bundle = AsyncMock(return_value=b"tgz")
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=prime_client(), prime_rest=rest,
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        data.hass_ref = hass
        return SimpleNamespace(
            entry_id="E321", title="Prime", runtime_data=data, options={}, data={}), cloud

    async def _build(self, entry, map_id, rooms, version="V1"):
        from unittest.mock import patch

        from custom_components.roomba_plus.prime_room_map import async_build_prime_floor_plan

        layer = {"features": [
            {"id": rid, "properties": {"name": name}} for rid, name in rooms.items()
        ]}
        with patch("roombapy_prime.models.map_bundle.parse_map_bundle",
                   return_value={"rooms": layer}):
            return await async_build_prime_floor_plan(entry, map_id, version)

    async def test_each_map_keeps_its_own_names(self, hass):
        from custom_components.roomba_plus.prime_room_map import async_restore_prime_room_names

        entry, _cloud = self._entry(hass)
        await self._build(entry, "MAP-1", self.FIRST)
        plan = await self._build(entry, "MAP-2", self.SECOND)

        data = entry.runtime_data
        both = {"MAP-1": self.FIRST, "MAP-2": self.SECOND}
        assert data.prime_room_names_by_map == both
        assert plan.room_names == self.SECOND  # no Kitchen on the second floor
        # The flat view: a name and its map belong together.
        assert data.prime_room_names == {**self.SECOND, **self.FIRST}
        assert data.prime_room_map_ids == {**dict.fromkeys(self.FIRST, "MAP-1"), "14": "MAP-2"}

        after, _cloud = self._entry(hass)
        await async_restore_prime_room_names(hass, after)
        assert after.runtime_data.prime_room_names_by_map == both

    async def test_names_mixed_by_an_earlier_version_go(self, hass):
        """What 4.9.0 kept, and a map whose bundle does not name room 13."""
        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        data.prime_map_versions = {"MAP-1": "V1", "MAP-2": "V1"}
        data.prime_room_names = {**self.FIRST, **self.SECOND}
        data.prime_room_map_ids = {**dict.fromkeys(self.FIRST, "MAP-1"), "14": "MAP-2"}

        named = {rid: name for rid, name in self.FIRST.items() if rid != "13"}
        await self._build(entry, "MAP-1", named)
        assert data.prime_room_names_by_map == {"MAP-1": named}
        assert data.prime_room_names == {**named, "14": "Office"}

    async def test_kept_names_stay_where_the_cloud_gives_none(self, hass):
        """The version document lists MAP-2's rooms without names: what
        4.9.0 kept for it stays until its bundle names them."""
        from custom_components.roomba_plus.models import prime_names_on_map
        from custom_components.roomba_plus.prime_room_map import async_read_prime_map_names

        entry, _cloud = self._entry(
            hass, {"MAP-1": {"10": "Kitchen"}, "MAP-2": {"20": None, "21": None}})
        data = entry.runtime_data
        data.prime_map_versions = {"MAP-1": "V1", "MAP-2": "V1"}
        data.prime_room_names = {"10": "Kitchen", "20": "Office", "21": "Mixed up"}
        data.prime_room_map_ids = {"10": "MAP-1", "20": "MAP-2", "21": "MAP-2"}

        await async_read_prime_map_names(entry, self.VERSIONS)
        assert prime_names_on_map(data, "MAP-2") == {"20": "Office", "21": "Mixed up"}
        assert prime_names_on_map(data, "MAP-1") == {"10": "Kitchen"}

        await self._build(entry, "MAP-2", {"20": "Study"})
        assert prime_names_on_map(data, "MAP-2") == {"20": "Study"}

    async def test_a_number_lost_on_one_map_stays_on_the_other(self, hass):
        from custom_components.roomba_plus.models import prime_rooms_gone

        maps = {"MAP-1": dict(self.FIRST), "MAP-2": self.SECOND}
        entry, _cloud = self._entry(hass, maps)
        await self._build(entry, "MAP-1", self.FIRST)
        await self._build(entry, "MAP-2", self.SECOND)
        del maps["MAP-1"]["13"]
        await self._build(entry, "MAP-1", maps["MAP-1"], "V2")

        data = entry.runtime_data
        assert data.prime_room_names["13"] == "Master Bathroom"
        assert data.prime_room_map_ids["13"] == "MAP-2"
        assert data.prime_former_room_names == {"MAP-1/13": "Bathroom"}
        assert "13" not in prime_rooms_gone(data)

    async def test_the_map_not_on_screen_is_named_too_once_per_version(self, hass):
        from custom_components.roomba_plus.prime_room_map import async_read_prime_map_names

        entry, cloud = self._entry(hass)
        await async_read_prime_map_names(entry, self.VERSIONS[:1])
        cloud.get_map_version.assert_not_awaited()  # one map: nothing asked

        await async_read_prime_map_names(entry, self.VERSIONS)
        await async_read_prime_map_names(entry, self.VERSIONS)
        assert entry.runtime_data.prime_room_names_by_map == {
            "MAP-1": self.FIRST, "MAP-2": self.SECOND}
        assert cloud.get_map_version.await_count == 2

    async def test_a_map_that_cannot_be_read_is_asked_again(self, hass):
        from custom_components.roomba_plus.prime_room_map import async_read_prime_map_names

        entry, cloud = self._entry(hass)
        answer = cloud.get_map_version.side_effect
        cloud.get_map_version.side_effect = OSError("cloud away")
        await async_read_prime_map_names(entry, self.VERSIONS)
        assert entry.runtime_data.prime_room_names_by_map == {}
        cloud.get_map_version.side_effect = answer
        await async_read_prime_map_names(entry, self.VERSIONS)
        assert set(entry.runtime_data.prime_room_names_by_map) == {"MAP-1", "MAP-2"}

    async def test_a_deleted_map_goes_with_its_names(self, hass):
        """Review of 4.9.1b8: a home mapped again after deleting its map
        numbers its rooms from the start. "Kitchen" was the bedroom."""
        from custom_components.roomba_plus.prime_room_map import async_read_prime_map_names

        entry, cloud = self._entry(hass)
        data = entry.runtime_data
        await self._build(entry, "MAP-1", self.FIRST)
        await async_read_prime_map_names(entry, [])  # nothing listed: no evidence
        await async_read_prime_map_names(entry, None)
        assert data.prime_room_names == self.FIRST

        data.prime_map_versions = {"MAP-1": "V1"}  # what the last read left
        asked = cloud.get_map_version.await_count
        await async_read_prime_map_names(entry, self.VERSIONS[1:])
        assert cloud.get_map_version.await_count == asked + 1
        await async_read_prime_map_names(entry, self.VERSIONS[1:])
        assert cloud.get_map_version.await_count == asked + 1  # only when one went
        assert data.prime_room_names_by_map == {"MAP-2": self.SECOND}
        # Under its map only: the bare number is the new map's.
        assert data.prime_former_room_names == {
            f"MAP-1/{rid}": name for rid, name in self.FIRST.items()}
        assert data.prime_room_names == self.SECOND
        assert set(data.prime_room_map_ids.values()) == {"MAP-2"}

    async def test_a_map_without_a_version_is_not_deleted(self, hass):
        """Setup keeps no version for it; only a listing says what is gone."""
        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        data.prime_room_names_by_map = {"MAP-2": dict(self.SECOND)}
        data.prime_map_versions = {"MAP-1": "V1"}
        await self._build(entry, "MAP-1", self.FIRST)
        assert data.prime_room_names_by_map["MAP-2"] == self.SECOND

    async def test_the_new_maps_zone_takes_its_name_from_the_command(self, hass):
        """The deleted map had a zone of that number."""
        from custom_components.roomba_plus.prime_room_map import async_read_prime_map_names

        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        data.prime_room_names_by_map = {"MAP-1": {"100": "Rug"}}
        data.prime_status_coordinator = SimpleNamespace(data={"rw-software": {"lastCommand": {
            "p2map_id": "MAP-2", "regions": [{"region_id": "100", "region_name": "Litter"}]}}})
        await async_read_prime_map_names(entry, self.VERSIONS[1:])
        await self._build(entry, "MAP-2", self.SECOND)
        assert data.prime_room_names["100"] == "Litter"

    async def test_the_last_command_does_not_name_a_deleted_maps_zone(self, hass):
        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        data.prime_map_versions = {"MAP-2": "V1"}
        data.prime_status_coordinator = SimpleNamespace(data={"rw-software": {"lastCommand": {
            "p2map_id": "MAP-1", "regions": [{"region_id": "101", "region_name": "Rug"}]}}})
        await self._build(entry, "MAP-2", self.SECOND)
        assert "101" not in data.prime_room_names

    async def test_a_zone_the_command_names_is_its_maps(self, hass):
        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        await self._build(entry, "MAP-1", self.FIRST)
        await self._build(entry, "MAP-2", self.SECOND)
        data.prime_status_coordinator = SimpleNamespace(data={"rw-software": {"lastCommand": {
            "p2map_id": "MAP-2", "regions": [{"region_id": "101", "region_name": "Rug"}]}}})
        await self._build(entry, "MAP-1", self.FIRST)
        assert data.prime_room_names_by_map["MAP-2"]["101"] == "Rug"
        assert "101" not in data.prime_room_names_by_map["MAP-1"]

    async def test_the_outlines_change_with_the_picture(self, hass, monkeypatch):
        """The second floor's rooms stayed drawn over the first floor: the
        picture was new, the attributes a card draws from were not."""
        from custom_components.roomba_plus import image_prime as ip

        entry, _cloud = self._entry(hass)
        data = entry.runtime_data
        data.prime_rest.get_active_map_versions = AsyncMock(return_value=self.VERSIONS)
        data.prime_status_coordinator = SimpleNamespace(data={"ro-currentstate": {"p2maps": [
            {"p2map_id": "MAP-1", "p2mapv_id": "V1"}, {"p2map_id": "MAP-2", "p2mapv_id": "V1"}]}})
        ring = [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0)]

        async def polygons(_entry, map_id):
            names = self.FIRST if map_id == "MAP-1" else self.SECOND
            return dict.fromkeys(names, ring), dict(names), {}

        async def plan(_entry, map_id, _version):
            return ip.PrimeFloorPlan(
                room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[],
                furniture=[], dock=None, p2map_id=map_id)

        monkeypatch.setattr(ip, "async_build_prime_room_polygons", polygons)
        monkeypatch.setattr(ip, "async_build_prime_floor_plan", plan)
        entity = ip.PrimeRoomsImage("0123456789ABCDEF", entry, hass)
        entity.hass = hass
        written = []
        monkeypatch.setattr(
            entity, "async_write_ha_state",
            lambda: written.append(sorted(entity.extra_state_attributes["rooms"])))

        data.prime_selected_map_id = "MAP-2"
        await entity.async_image()
        data.prime_selected_map_id = "MAP-1"
        await entity.async_image()
        assert written == [sorted(self.SECOND), sorted(self.FIRST)]
        await entity.async_image()
        assert len(written) == 2  # a write makes the browser ask again


_names = st.dictionaries(
    st.sampled_from(["10", "11", "12", "13"]), st.sampled_from(["Bath", "Hall", "Den"]))


@given(reads=st.lists(st.tuples(st.sampled_from(["MAP-1", "MAP-2", "MAP-3"]), _names), max_size=8))
async def test_a_flat_name_is_always_the_one_its_map_gives(reads):
    """#321, over any order of map reads: each map holds what was last read
    from it, and the flat view never pairs a name with another map."""
    from custom_components.roomba_plus.models import RoombaData
    from custom_components.roomba_plus.prime_room_map import _async_note_map_names

    data = RoombaData(blid="0123456789ABCDEF")
    entry = SimpleNamespace(entry_id="E", runtime_data=data)
    last = {}
    for map_id, names in reads:
        await _async_note_map_names(entry, {map_id: names}, {map_id: {*names, "99"}})
        # A first reading without names says nothing once there are several maps.
        if names or map_id in last or not last:
            last[map_id] = names
    assert data.prime_room_names_by_map == last
    assert set(data.prime_room_names) == {rid for names in last.values() for rid in names}
    for rid, name in data.prime_room_names.items():
        assert last[data.prime_room_map_ids[rid]][rid] == name


@given(
    reads=st.lists(st.tuples(st.sampled_from(["MAP-1", "MAP-2", "MAP-3"]), _names), max_size=6),
    listed=st.sets(st.sampled_from(["MAP-1", "MAP-2", "MAP-3"]), min_size=1),
)
async def test_no_name_of_a_map_that_is_not_listed_stays(reads, listed):
    from custom_components.roomba_plus.models import RoombaData
    from custom_components.roomba_plus.prime_room_map import _async_note_map_names

    data = RoombaData(blid="0123456789ABCDEF")
    entry = SimpleNamespace(entry_id="E", runtime_data=data)
    for map_id, names in reads:
        await _async_note_map_names(entry, {map_id: names}, {map_id: {*names, "99"}})
    kept = {m: n for m, n in data.prime_room_names_by_map.items() if m in listed}
    await _async_note_map_names(entry, {}, {}, listed)
    assert data.prime_room_names_by_map == kept
    assert set(data.prime_room_map_ids.values()) <= listed
    assert set(data.prime_room_names) == {rid for names in kept.values() for rid in names}
    for rid, name in data.prime_room_names.items():
        assert kept[data.prime_room_map_ids[rid]][rid] == name
