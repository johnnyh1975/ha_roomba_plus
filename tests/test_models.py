"""Tests for custom_components.roomba_plus.models.

NEW (V4/Prime prep). Previously models.py had no dedicated test file --
MapCapability was only ever exercised inline within other test files.
ConnectionType gets its own small file since it's genuinely new, not
yet referenced anywhere else to piggyback tests onto."""

from __future__ import annotations


from custom_components.roomba_plus.models import ConnectionType, MapCapability
from unittest.mock import MagicMock
import pytest
from tests.runtime_data import runtime_data


class TestConnectionType:
    """ConnectionType — NEW (V4/Prime prep, July 2026). Deliberately not
    yet referenced by RoombaData or any runtime code -- see the enum's
    own docstring for why that's a separate, later step."""

    def test_local_push_value(self):
        assert ConnectionType.LOCAL_PUSH.value == "local_push"

    def test_cloud_only_value(self):
        assert ConnectionType.CLOUD_ONLY.value == "cloud_only"

    def test_exactly_two_members(self):
        """Guard against an accidental third value being added without
        updating the places that will eventually branch on this enum."""
        assert set(ConnectionType) == {ConnectionType.LOCAL_PUSH, ConnectionType.CLOUD_ONLY}

    def test_is_independent_of_map_capability(self):
        """Orthogonal dimensions, deliberately -- a value here says
        nothing about map/room richness, and vice versa."""
        assert not issubclass(ConnectionType, MapCapability)
        assert not issubclass(MapCapability, ConnectionType)


class TestRoombaDataHasNoDeadFields:
    """Guards against scaffolding outliving the feature it served.

    v3.5.0 removed the F6a/F6b Repair Issues and left four fields
    behind. Two were never written again; two were recomputed on every
    cloud update -- including a median over ten mission records, in two
    separate places -- for a consumer that had not existed for two
    minor versions.

    What made it survive: a comment claiming "this now only maintains
    the cached values other code reads". An assertion that a consumer
    exists is exactly what stops anyone looking for one.

    scripts/check_package_rules.py does the looking."""

    def _fields(self):
        import dataclasses

        from custom_components.roomba_plus.models import RoombaData

        return {f.name for f in dataclasses.fields(RoombaData)}

    def test_the_four_removed_fields_stay_removed(self):
        gone = {
            "consecutive_declining_speed", "consecutive_battery_warn",
            "dirt_density_rising", "recharge_fraction_value",
        }

        assert not (gone & self._fields())

    def test_the_two_that_are_still_read_are_still_there(self):
        """The other half of the guard: this must not become an excuse
        to delete fields that something depends on."""
        kept = {"cleaning_speed_trend_value", "battery_retention_value"}

        assert kept <= self._fields()


# ── formerly tests/test_coverage_mission_archive.py ─────────────────────────────
#
# mission_archive.py — quality scale, test-coverage.
#
# The archive is filled once from the cloud's mission history, page by page
# backwards, and then grows mission by mission. It must stop cleanly on a
# failing or empty page, never store a mission twice, and classify every
# mission from the record's own fields.

class TestModelAccessors:

    def test_silence_reference_falls_back_to_setup(self):
        from custom_components.roomba_plus.models import RoombaData

        d = RoombaData.__new__(RoombaData)
        d.last_mqtt_message_ts, d.setup_ts = None, 123.0
        assert d.silence_reference_ts == 123.0
        d.last_mqtt_message_ts = 456.0
        assert d.silence_reference_ts == 456.0

    def test_no_local_robot_has_no_reported_state(self):
        from custom_components.roomba_plus.models import RoombaData

        d = RoombaData.__new__(RoombaData)
        d.roomba = None
        assert d.roomba_reported_state() == {}

    def test_a_lost_region_names_the_past_and_is_gone_for_the_rest(self):
        """#300: a merged room often keeps one of the two names."""

        from custom_components.roomba_plus.models import (
            prime_names_for_history, prime_rooms_gone,
        )

        data = runtime_data(
            prime_room_names={"10": "Kitchen", "18": "Hall"},
            prime_former_room_names={"18": "Old hall", "19": "Raum1", "20": "Kitchen"},
        )
        assert prime_names_for_history(data) == {
            "10": "Kitchen", "18": "Hall", "19": "Raum1", "20": "Kitchen",
        }
        assert prime_rooms_gone(data) == {"18", "Old hall", "19", "Raum1", "20"}
        assert prime_rooms_gone(runtime_data()) == set()

    def test_history_names_a_deleted_maps_rooms_by_that_map(self):

        from custom_components.roomba_plus.models import (
            prime_names_for_history, prime_rooms_gone,
        )

        data = runtime_data(
            prime_room_names={"10": "Bedroom"}, prime_room_map_ids={"10": "NEW"},
            prime_room_names_by_map={"NEW": {"10": "Bedroom"}},
            prime_former_room_names={"OLD/10": "Kitchen", "OLD/12": "Den"},
        )
        assert {"Kitchen", "Den", "12"} <= prime_rooms_gone(data)
        assert "10" not in prime_rooms_gone(data)
        assert prime_names_for_history(data, "OLD")["10"] == "Kitchen"
        assert prime_names_for_history(data, "NEW")["10"] == "Bedroom"

    def test_asking_for_a_cloud_that_is_not_there_is_a_bug_not_none(self):
        from custom_components.roomba_plus.models import RoombaData

        d = RoombaData.__new__(RoombaData)
        d.cloud_coordinator = None
        with pytest.raises(RuntimeError, match="has_cloud"):
            _ = d.cloud


class TestNamesOnSeveralPrimeMaps:
    """#321: a region id is a room of each map that has it."""

    @staticmethod
    def _data(on_map=None, remembered=None, **shadow):
        from custom_components.roomba_plus.models import RoombaData

        data = RoombaData(blid="0123456789ABCDEF")
        data.prime_room_names_by_map = {
            "M1": {"10": "Dining Room", "12": "Kitchen"}, "M2": {"10": "Master Bedroom"}}
        data.prime_room_names = {"10": "Dining Room", "12": "Kitchen", "9": "Rug"}
        data.prime_room_map_ids = {"10": "M1", "12": "M1"}
        data.last_known_map_id = remembered
        if on_map:
            data.prime_status_coordinator = MagicMock(
                data={"ro-currentstate": {"cleanMissionStatus": {"p2mapId": on_map}}})
        return data

    def test_a_map_has_its_own_names_and_those_of_no_known_map(self):
        from custom_components.roomba_plus.models import prime_names_on_map

        data = self._data()
        assert prime_names_on_map(data, "M2") == {"10": "Master Bedroom", "9": "Rug"}
        assert prime_names_on_map(data, None) == data.prime_room_names

    @pytest.mark.parametrize(("where", "name", "region_map"), [
        ({"on_map": "M2"}, "Master Bedroom", "M2"),
        ({"remembered": "M2"}, "Master Bedroom", "M2"),
        ({"on_map": "M1"}, "Dining Room", "M1"),
        ({}, "Dining Room", None),  # two maps, and the robot says nothing
    ])
    def test_a_mission_is_named_by_the_map_the_robot_is_on(self, where, name, region_map):
        from custom_components.roomba_plus.models import prime_names_here, prime_region_map

        data = self._data(**where)
        assert prime_names_here(data)["10"] == name
        assert prime_names_here(data)["12"] == "Kitchen"
        assert prime_region_map(data, "10") == region_map
        assert prime_region_map(data, "12") == "M1"

    def test_one_map_needs_none(self):
        from custom_components.roomba_plus.models import prime_region_map

        data = self._data(on_map="M1")
        del data.prime_room_names_by_map["M2"]
        assert prime_region_map(data, "10") is None
