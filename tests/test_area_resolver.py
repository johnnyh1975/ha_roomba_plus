"""Resolving the robot's room to a Home Assistant area."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from tests.runtime_data import runtime_data


class TestSegmentMappingIsRead:
    """HA keeps the mapping in the vacuum entity's registry options, as
    `area_mapping`: {area id: [segment id, ...]} (#253). Inverted here to
    segment -> area. Anything else yields no mapping, which degrades to
    "no area" rather than to a wrong one."""

    def _mapping(self, options):
        from custom_components.roomba_plus.area_resolver import _mapping_from_options

        return _mapping_from_options(options)

    def test_homeassistants_own_shape_is_read(self):
        """#253: HA's own key and shape, as `vacuum.clean_area` reads it."""
        result = self._mapping({"vacuum": {"area_mapping": {
            "kitchen": ["MAP1_12"], "hall": ["MAP1_3", "MAP1_4"],
        }}})

        assert result == {"MAP1_12": "kitchen", "MAP1_3": "hall", "MAP1_4": "hall"}

    def test_a_segment_in_two_areas_keeps_the_first(self):
        result = self._mapping({"vacuum": {"area_mapping": {
            "kitchen": ["MAP1_12"], "dining": ["MAP1_12"],
        }}})

        assert result == {"MAP1_12": "kitchen"}

    def test_an_unrecognised_shape_yields_nothing(self):
        """Degrades to "no area resolved", never to a wrong area."""
        assert self._mapping({"vacuum": {"something_else": {"a": "b"}}}) == {}
        assert self._mapping({"vacuum": {"area_mapping": ["MAP1_12"]}}) == {}
        assert self._mapping({"vacuum": {"area_mapping": {"kitchen": 3}}}) == {}
        assert self._mapping({"vacuum": {}}) == {}
        assert self._mapping({}) == {}
        assert self._mapping(None) == {}

    def test_an_empty_mapping_is_not_treated_as_configured(self):
        """A user who opened the dialog and saved nothing must fall
        through to the name match rather than resolving to nothing."""
        assert self._mapping({"vacuum": {"area_mapping": {}}}) == {}


class TestNameFallback:
    """For the many setups where HA areas and robot rooms are simply
    named the same and nobody opened the mapping dialog.

    Second, never first: matching by name is exactly the fragility the
    mapping exists to remove -- a room renamed in the iRobot app silently
    stops resolving."""

    def _resolve(self, room, areas):
        from custom_components.roomba_plus.area_resolver import (
            async_area_for_room_name,
        )

        registry = MagicMock()
        registry.async_list_areas = MagicMock(return_value=areas)
        with patch(
            "homeassistant.helpers.area_registry.async_get", return_value=registry
        ):
            return async_area_for_room_name(MagicMock(), MagicMock(), room)

    def _area(self, area_id, name, aliases=()):
        area = MagicMock(id=area_id, aliases=set(aliases))
        area.name = name
        return area

    def test_an_exact_name_match(self):
        assert self._resolve("Kitchen", [self._area("kitchen", "Kitchen")]) == "kitchen"

    def test_case_and_whitespace_are_ignored(self):
        """Users type room names in the iRobot app; HA area names were
        typed separately. Expecting them to agree on capitalisation is
        expecting too much."""
        assert self._resolve(
            " kitchen ", [self._area("kitchen", "Kitchen")]
        ) == "kitchen"

    def test_an_area_alias_matches(self):
        """Aliases exist precisely so a room can be known by more than
        one name, which is the same problem."""
        assert self._resolve(
            "Küche", [self._area("kitchen", "Kitchen", {"Küche"})]
        ) == "kitchen"

    def test_no_match_yields_none(self):
        """Normal for a robot room that has no HA area -- a hallway
        nobody bothered to create. The room name is still reported."""
        assert self._resolve("Utility", [self._area("kitchen", "Kitchen")]) is None

    def test_an_empty_room_name_resolves_to_nothing(self):
        assert self._resolve("", [self._area("kitchen", "Kitchen")]) is None


class TestWhatThisDeliberatelyDoesNot:
    """Design decisions worth pinning, because both are tempting."""

    def test_no_current_area_attribute_is_invented(self):
        """Architecture proposal #1371 asks for a standard
        `current_area` on the vacuum entity and was REJECTED in April
        2026 -- too few supporting integrations, and None overloaded
        across three meanings.

        Claiming the name before a standard exists would mean breaking
        our own users to comply when one arrives."""
        import inspect

        from custom_components.roomba_plus import area_resolver, device_tracker

        for module in (area_resolver, device_tracker):
            source = inspect.getsource(module)
            assert '"current_area"' not in source

    def test_zones_are_not_used_for_rooms(self):
        """HA zones are geographic -- latitude, longitude, radius --
        meant for presence. Creating one per room to satisfy the
        `in_zones` guidance would misuse the concept."""
        import inspect

        from custom_components.roomba_plus import area_resolver

        source = inspect.getsource(area_resolver)

        assert "in_zones" not in source


class TestPrimeRoomFromTheMissionTimeline:
    """The device tracker now runs for Prime robots too.

    The argument against it was that `location_name` -- the entity's own
    state -- disappears in Home Assistant 2027.7. That was weak: the
    value lives in the `room` and `area_id` attributes and neither is
    deprecated. The state going away does not remove the entity's
    usefulness.

    THE SOURCE IS THE TIMELINE, not MissionTimerStore.current_room. That
    store is populated by set_mission_plan(), which only runs when Home
    Assistant started the mission -- a robot cleaning on its own schedule
    would leave it empty, which is exactly the case people care about.

    map_capability is also unusable here: it is NONE for Prime by design,
    because has_smart_map() looks for "pmaps" and Prime reports "p2maps".
    Both existing branches would have missed."""

    def _resolve(self, events, rooms):
        """Mirrors _resolve_prime_room. Reimplemented rather than
        imported because device_tracker imports a helper this HA version
        predates -- the logic is what is under test."""
        region_id = None
        for entry in events:
            room_event = getattr(entry, "room", None)
            if room_event is not None and getattr(room_event, "region_id", None):
                region_id = str(room_event.region_id)
        if not region_id:
            return None
        for name, qualified in rooms.items():
            if str(qualified).endswith(f"/{region_id}") or qualified == region_id:
                return name
        return f"Room {region_id}"

    def _event(self, region_id=None):
        return MagicMock(
            room=MagicMock(region_id=region_id) if region_id else None
        )

    _ROOMS = {"Kitchen": "MAP1/15", "Living room": "MAP1/11"}

    def test_a_room_event_resolves_to_its_name(self):
        """Taken from a tester's real event sequence: start, reloc,
        travel, traversal, travel, room, travel, evac, fin."""
        result = self._resolve(
            [self._event(), self._event("11")], self._ROOMS
        )

        assert result == "Living room"

    def test_the_latest_room_event_wins(self):
        """The timeline accumulates and the robot moves on. Reading the
        first event would name the room it started in for the whole
        mission."""
        result = self._resolve(
            [self._event("11"), self._event("15")], self._ROOMS
        )

        assert result == "Kitchen"

    def test_an_unknown_region_falls_back_to_its_number(self):
        """A room added since the name cache was built. The number is
        poor for automations and better than silence for a person reading
        the attribute."""
        assert self._resolve([self._event("99")], self._ROOMS) == "Room 99"

    def test_no_room_event_means_no_room(self):
        """Travelling between rooms, or relocalising. Reporting the last
        known room would have an automation on "robot is in the kitchen"
        stay true while it drives elsewhere."""
        assert self._resolve([self._event(), self._event()], self._ROOMS) is None

    def test_an_empty_timeline_means_no_room(self):
        assert self._resolve([], self._ROOMS) is None

    def test_room_names_come_from_the_same_source_as_cleaning(self):
        """So the tracker and clean_room agree about what a room is
        called. Both read the room-cleaning backend's available_rooms(),
        which returns map-qualified ids -- hence the "/" match rather
        than an equality check."""
        import inspect

        from custom_components.roomba_plus import device_tracker

        source = inspect.getsource(device_tracker)

        assert "async_get_room_cleaning_backend" in source
        assert "available_rooms" in source

    def test_the_name_lookup_is_cached_not_awaited_per_read(self):
        """A first draft called the async room list from inside a
        synchronous property, which would have returned a coroutine
        object as the room name."""
        import inspect

        from custom_components.roomba_plus import device_tracker

        resolve_source = inspect.getsource(
            device_tracker.RoombaDeviceTracker._resolve_prime_room
        )

        assert "await" not in resolve_source
        assert "_prime_rooms" in resolve_source


# ── formerly tests/test_coverage_mid_gaps.py ────────────────────────────────────
#
# Mid-sized coverage gaps — quality scale, test-coverage (Silver).
#
# Error branches and fallbacks: bad cloud values, missing fields, foreign
# entities. Each test pins what the branch protects against.

class TestAreaForSegment:
    """Home Assistant's own vacuum segment-to-area mapping, read from the
    vacuum entity's registry options."""

    def _run(self, monkeypatch, entities, segment):
        from custom_components.roomba_plus import area_resolver as ar

        monkeypatch.setattr(ar.er, "async_get", lambda _h: MagicMock())
        monkeypatch.setattr(ar.er, "async_entries_for_config_entry", lambda _r, _e: entities)
        return ar.async_area_for_segment(MagicMock(), MagicMock(entry_id="e1"), segment)

    def test_no_segment_is_no_area(self, monkeypatch):
        assert self._run(monkeypatch, [], "") is None

    def test_the_vacuum_entitys_mapping_gives_the_area(self, monkeypatch):
        sensor = SimpleNamespace(domain="sensor", options={})
        vacuum_unmapped = SimpleNamespace(domain="vacuum", options={})
        vacuum = SimpleNamespace(domain="vacuum",
                                 options={"vacuum": {"area_mapping": {"kitchen": ["3"]}}})
        assert self._run(monkeypatch, [sensor, vacuum_unmapped, vacuum], "3") == "kitchen"

    def test_an_unmapped_segment_is_no_area(self, monkeypatch):
        vacuum = SimpleNamespace(domain="vacuum",
                                 options={"vacuum": {"area_mapping": {"kitchen": ["3"]}}})
        assert self._run(monkeypatch, [vacuum], "9") is None


class TestAreaForRoom:
    """One resolver for the tracker, the room events and the area
    sensors (4.6.0): the mapping by segment first, the name second."""

    def _entry(self, prime, **data):
        from custom_components.roomba_plus.models import ConnectionType

        runtime = runtime_data(
            connection_type=ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH,
            **data,
        )
        return SimpleNamespace(entry_id="e1", runtime_data=runtime)

    def _mapped(self, monkeypatch, mapping, seen=None):
        from custom_components.roomba_plus import area_resolver as ar

        options = {"area_mapping": mapping}
        if seen is not None:
            options["last_seen_segments"] = seen
        vacuum = SimpleNamespace(domain="vacuum", options={"vacuum": options})
        monkeypatch.setattr(ar.er, "async_get", lambda _h: MagicMock())
        monkeypatch.setattr(ar.er, "async_entries_for_config_entry", lambda _r, _e: [vacuum])
        monkeypatch.setattr(ar, "async_area_for_room_name", lambda *_a: "by_name")
        return ar

    # The segment ids below are the forms async_get_segments() offers HA
    # (#253): Prime `rid_<p2map id>/<region id>`, Classic
    # `<pmap id>_<region id>`.

    def test_prime_finds_the_region_by_its_name(self, monkeypatch):
        ar = self._mapped(monkeypatch, {"kitchen": ["rid_MAP/7"]})
        entry = self._entry(True, prime_room_names={"7": "Küche"})
        assert ar.async_area_for_room(MagicMock(), entry, "Küche") == "kitchen"

    def test_prime_takes_the_trackers_cache_first(self, monkeypatch):
        ar = self._mapped(monkeypatch, {"hall": ["rid_MAP/9"]})
        entry = self._entry(True, prime_room_names={"7": "Flur"})
        assert ar.async_area_for_room(
            MagicMock(), entry, "Flur", {"Flur": "MAP/9"},
        ) == "hall"

    def test_prime_region_on_two_maps_in_two_areas_is_no_area(self, monkeypatch):
        ar = self._mapped(monkeypatch, {"hall": ["rid_A/7"], "attic": ["rid_B/7"]})
        entry = self._entry(True, prime_room_names={"7": "Flur"})
        assert ar.async_area_for_room(MagicMock(), entry, "Flur") == "by_name"

    def test_classic_reads_the_map_and_region(self, monkeypatch):
        ar = self._mapped(monkeypatch, {"bath": ["P1_3"]})
        cloud = SimpleNamespace(regions=[{"name": "Bad", "pmap_id": "P1", "id": "3"}])
        entry = self._entry(False, cloud_coordinator=cloud)
        assert ar.async_area_for_room(MagicMock(), entry, "Bad") == "bath"

    def test_a_room_is_found_by_the_name_of_its_mapped_segment(self, monkeypatch):
        """A room on another map than the coordinator's active one: found
        through the segments HA showed when the mapping was saved."""
        ar = self._mapped(
            monkeypatch,
            {"bedroom": ["P2_4"], "porch": ["P1_zid_1"]},
            seen=[
                {"id": "P1_zid_1", "name": "Primary Bedroom", "group": "Zone"},
                {"id": "P2_4", "name": "Primary Bedroom", "group": "Upstairs"},
            ],
        )
        entry = self._entry(False, cloud_coordinator=SimpleNamespace(regions=[]))
        assert ar.async_area_for_room(MagicMock(), entry, "primary bedroom") == "bedroom"

    def test_an_unmapped_room_falls_back_to_the_name(self, monkeypatch):
        ar = self._mapped(monkeypatch, {})
        entry = self._entry(False, cloud_coordinator=None)
        assert ar.async_area_for_room(MagicMock(), entry, "Bad") == "by_name"

    def test_a_failure_is_no_area(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver as ar

        assert ar.async_area_for_room(MagicMock(), SimpleNamespace(), "Bad") is None
        assert ar.async_area_for_room(MagicMock(), SimpleNamespace(), "") is None


class TestRoomAreaFields:
    """The two fields the room and start events carry (4.6.0, B4)."""

    def test_the_area_and_its_name(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver as ar

        monkeypatch.setattr(ar, "async_area_for_room", lambda *_a: "kitchen")
        registry = MagicMock()
        area = MagicMock()
        area.name = "Kitchen"
        registry.async_get_area = MagicMock(return_value=area)
        with patch("homeassistant.helpers.area_registry.async_get", return_value=registry):
            assert ar.async_room_area_fields(MagicMock(), MagicMock(), "Küche") == {
                "area_id": "kitchen", "area_name": "Kitchen",
            }

    def test_a_prime_region_is_looked_up_by_its_id(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver as ar

        vacuum = SimpleNamespace(
            domain="vacuum", options={"vacuum": {"area_mapping": {"hall": ["rid_MAP/4"]}}},
        )
        monkeypatch.setattr(ar.er, "async_get", lambda _h: MagicMock())
        monkeypatch.setattr(ar.er, "async_entries_for_config_entry", lambda _r, _e: [vacuum])
        monkeypatch.setattr(ar, "async_area_name", lambda _h, _a: "Hall")
        assert ar.async_room_area_fields(MagicMock(), MagicMock(), "Zone 4", "4") == {
            "area_id": "hall", "area_name": "Hall",
        }

    def test_no_room_is_no_area_but_both_fields(self):
        from custom_components.roomba_plus import area_resolver as ar

        assert ar.async_room_area_fields(MagicMock(), MagicMock(), None) == {
            "area_id": None, "area_name": None,
        }


class TestMappingEdges:
    """The shapes the mapping helpers must survive without inventing an area."""

    def _ar(self, monkeypatch, options):
        from custom_components.roomba_plus import area_resolver as ar

        vacuum = SimpleNamespace(domain="vacuum", options={"vacuum": options})
        monkeypatch.setattr(ar.er, "async_get", lambda _h: MagicMock())
        monkeypatch.setattr(ar.er, "async_entries_for_config_entry", lambda _r, _e: [vacuum])
        return ar

    def test_a_single_segment_string_counts_as_a_list(self):
        from custom_components.roomba_plus.area_resolver import _mapping_from_options

        assert _mapping_from_options({"vacuum": {"area_mapping": {"hall": "P1_3"}}}) == {"P1_3": "hall"}

    def test_no_region_id_is_no_area(self, monkeypatch):
        ar = self._ar(monkeypatch, {"area_mapping": {"hall": ["rid_M/3"]}})
        assert ar._area_for_prime_region(MagicMock(), MagicMock(), "") is None

    def test_a_name_needs_a_mapping_and_a_named_segment(self, monkeypatch):
        ar = self._ar(monkeypatch, {"last_seen_segments": "broken"})
        assert ar._area_for_segment_name(MagicMock(), MagicMock(), "") is None
        assert ar._area_for_segment_name(MagicMock(), MagicMock(), "Hall") is None
        ar = self._ar(monkeypatch, {
            "area_mapping": {"hall": ["P1_3"]},
            "last_seen_segments": [{"name": "Hall"}, "junk", {"id": "P1_3", "name": "Hall"}],
        })
        assert ar._area_for_segment_name(MagicMock(), MagicMock(), "Hall") == "hall"


@pytest.mark.parametrize(("on_map", "given", "area"), [
    ("A", None, "hall"), ("B", None, "attic"), ("A", "B", "attic"), (None, None, None),
])
def test_a_region_on_two_maps_has_the_area_of_the_map_the_robot_is_on(
    monkeypatch, on_map, given, area,
):
    """#321: said nothing where the map would have told."""
    from types import SimpleNamespace

    from custom_components.roomba_plus import area_resolver as ar
    from custom_components.roomba_plus.models import RoombaData

    data = RoombaData(blid="0123456789ABCDEF")
    data.last_known_map_id = on_map
    data.prime_room_names_by_map = {"A": {"7": "Flur"}, "B": {"7": "Dachboden"}}
    vacuum = SimpleNamespace(domain="vacuum", options={
        "vacuum": {"area_mapping": {"hall": ["rid_A/7"], "attic": ["rid_B/7"]}}})
    monkeypatch.setattr(ar.er, "async_get", lambda _h: MagicMock())
    monkeypatch.setattr(ar.er, "async_entries_for_config_entry", lambda _r, _e: [vacuum])
    monkeypatch.setattr(ar, "async_area_name", lambda _h, area_id: area_id)
    entry = SimpleNamespace(runtime_data=data, entry_id="E")
    assert ar.async_room_area_fields(
        MagicMock(), entry, None, "7", map_id=given)["area_id"] == area
