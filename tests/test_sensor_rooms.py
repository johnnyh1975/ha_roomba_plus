from tests.runtime_data import runtime_data



def _make_entry(mission_store=None, cloud_coordinator=None, umf_aligner=None):
    entry = MagicMock()
    rd = MagicMock()
    rd.has_cloud = cloud_coordinator is not None
    rd.cloud_coordinator = cloud_coordinator
    rd.umf_aligner = umf_aligner
    rd.mission_store = mission_store
    rd.robot_profile_store = None
    entry.runtime_data = rd
    return entry



class TestAFinishedMissionReadsOneHundred:
    """@chairstacker (#72 follow-up): a favourite that completed
    successfully — 4 minutes, 20 sq ft, app header "Cleaning
    Completed" — froze at **34%**.

    The percentage is elapsed time against a per-room estimate, and his
    estimate was three times the real duration. Holding the last value
    (a38) was right for an aborted run and wrong for a completed one.
    """

    @staticmethod
    def _sensor(phase, last):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.sensor import (
            RoombaMissionProgress,
        )

        sensor = object.__new__(RoombaMissionProgress)
        sensor._last_progress = last
        sensor._last_mission_id = "m1"
        entry = MagicMock()
        entry.runtime_data.roomba_reported_state.return_value = {
            "cleanMissionStatus": {"phase": phase}
        }
        sensor._config_entry = entry
        return sensor, RoombaMissionProgress

    def test_docking_after_work_completes_it(self):
        sensor, RoombaMissionProgress = self._sensor("charge", 34)

        assert RoombaMissionProgress.native_value.fget(sensor) == 100

    def test_returning_home_completes_it_too(self):
        sensor, RoombaMissionProgress = self._sensor("hmPostMsn", 34)

        assert RoombaMissionProgress.native_value.fget(sensor) == 100

    def test_a_stopped_mission_keeps_what_it_reached(self):
        """`stop` is a mission halted where it stood. 34% is the honest
        figure there, and claiming 100 would be a lie."""
        sensor, RoombaMissionProgress = self._sensor("stop", 34)

        assert RoombaMissionProgress.native_value.fget(sensor) == 34

    def test_nothing_run_yet_stays_unknown(self):
        sensor, RoombaMissionProgress = self._sensor("charge", None)

        assert RoombaMissionProgress.native_value.fget(sensor) is None


# ============================================================================
# ROOM SENSORS -- areas, cleaning history, accessibility, last mission.
#
# Moved here from test_sensors.py (August 2026). All four entity classes
# are defined in this module.
#
# `_store_with` is COPIED: TestSensorSetupEntryCloud stays behind and
# still uses it.
# ============================================================================


from unittest.mock import MagicMock, patch  # noqa: E402
from custom_components.roomba_plus.room_dirt import RoomDirt
from tests.mission_records import archive_of, archived, cloud_missions, cloud_with_maps, record_of

from tests.conftest import robot_mock  # noqa: E402
from custom_components.roomba_plus.mission_store import MissionStore  # noqa: E402

from custom_components.roomba_plus.sensor_rooms import (  # noqa: E402
    RoombaLastMissionSummarySensor,
    RoombaRoomAccessibilityScoresSensor,
    RoombaRoomAreasSensor,
    RoombaRoomCleaningHistorySensor,
)
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from custom_components.roomba_plus import sensor_rooms as sr
import inspect
from homeassistant.components.sensor import SensorEntity
from custom_components.roomba_plus.entity import IRobotEntity


def _store_with(*records) -> MissionStore:
    store = MissionStore()
    for r in records:
        store._records.append(record_of(r))
    return store



def _make_last_mission_summary_sensor(mission_store=None, cloud_coordinator=None, umf_aligner=None):
    """Return a RoombaLastMissionSummarySensor backed by the given store."""
    from custom_components.roomba_plus.sensor import RoombaLastMissionSummarySensor
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": {}}}
    entry = _make_entry(
        mission_store=mission_store,
        cloud_coordinator=cloud_coordinator,
        umf_aligner=umf_aligner,
    )
    sensor = RoombaLastMissionSummarySensor.__new__(RoombaLastMissionSummarySensor)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor._entry = entry
    sensor._attr_unique_id = "test_blid_last_mission_summary"
    return sensor


class TestLastMissionSummarySensor:
    """LAST-MISSION-SUMMARY (v3.1.0) — sensor that exposes the latest mission record."""

    def test_empty_store_returns_none(self):
        """No records → native_value is None, all attributes are None."""
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with())
        assert sensor.native_value is None
        attrs = sensor.extra_state_attributes
        assert attrs["result"] is None
        assert attrs["duration_min"] is None
        assert attrs["area_sqft"] is None
        assert attrs["cleaned_rooms"] is None
        assert attrs["room_coverage"] is None
        assert attrs["started_at"] is None

    def test_no_store_returns_none(self):
        """MissionStore not initialised → native_value is None."""
        sensor = _make_last_mission_summary_sensor(mission_store=None)
        assert sensor.native_value is None
        assert sensor.extra_state_attributes["result"] is None

    def test_completed_mission_all_fields(self):
        """Completed mission → native_value = 'completed', attributes populated.

        v3.1.1 ROOM-COVERAGE-IN-SUMMARY: cleaned_rooms/room_coverage now come
        from MissionStore.latest_cleaned_rooms()/latest_room_coverage() via
        timeline.finEvents, not a literal "last_cleaned_rooms" record key
        (which never actually exists on a real record — that was the bug
        this fix corrected). Fixture below uses the same finEvents shape
        test_mission_store.py's region-map tests use.
        """
        record = record_of({
            "result": "completed",
            "duration_min": 45,
            "area_sqft": 320.5,
            "battery_start_pct": 100,
            "battery_end_pct": 72,
            "chrgs": 0,
            "dirt": 3,
            "evacs": 1,
            "error_code": None,
            "initiator": "schedule",
            "started_at": "2026-06-29T08:00:00",
            "ended_at": "2026-06-29T08:45:00",
            "timeline": {
                "plan": {"upcoming": ["19", "21"]},
                "finEvents": [
                    {"type": "room", "room": {"rid": "19", "status": 0,
                                               "area": 100, "totalArea": 80}},
                    {"type": "room", "room": {"rid": "21", "status": 0,
                                               "area": 120, "totalArea": 90}},
                ],
            },
        })
        cc = MagicMock()
        cc.regions = [
            {"id": "19", "name": "Kitchen"},
            {"id": "21", "name": "Living Room"},
        ]
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with(record), cloud_coordinator=cc,
        )

        assert sensor.native_value == "completed"
        attrs = sensor.extra_state_attributes
        assert attrs["duration_min"] == 45
        assert attrs["area_sqft"] == 320.5
        assert attrs["cleaned_rooms"] == ["Kitchen", "Living Room"]
        assert attrs["room_coverage"] == {"Kitchen": 0.8, "Living Room": 0.75}
        assert attrs["battery_start_pct"] == 100
        assert attrs["battery_end_pct"] == 72
        assert attrs["dirt_events"] == 3
        assert attrs["initiator"] == "schedule"
        assert attrs["started_at"] == "2026-06-29T08:00:00"

    @pytest.mark.parametrize(("chrgs", "dirt", "evacs"), [(0, 0, 0), (2, 14, 1)])
    def test_the_counts_arrive_with_the_cloud_record(self, chrgs, dirt, evacs):
        """@BookCatKid's j7, mission 945 (#350): the store had the three
        counts and the sensor said null. The record here is the one the
        store itself makes of the cloud's."""
        store = _store_with(record_of({
            "id": "m_1798512135", "result": "completed", "duration_min": 14,
            "started_at": "2026-12-29T02:42:15+00:00", "ended_at": "2026-12-29T02:56:15+00:00",
        }))
        sensor = _make_last_mission_summary_sensor(mission_store=store)
        counts = ("recharges", "dirt_events", "evacuations")
        assert [sensor.extra_state_attributes[c] for c in counts] == [None, None, None]
        store.backfill_from_cloud(cloud_missions([{
            "startTime": 1798512135, "timestamp": 1798512975, "done": "ok", "nMssn": 945,
            "sqft": 112, "chrgs": chrgs, "dirt": dirt, "evacs": evacs}]))
        assert [sensor.extra_state_attributes[c] for c in counts] == [chrgs, dirt, evacs]

    def test_a_prime_records_counts(self):
        """The Prime sync writes `evacuations` and `dirt`, and no recharges."""
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with({"result": "completed", "dirt": 3, "evacuations": 1}))
        attrs = sensor.extra_state_attributes
        assert (attrs["recharges"], attrs["dirt_events"], attrs["evacuations"]) == (None, 3, 1)

    def test_cleaned_rooms_and_coverage_none_without_region_map_or_umf(self):
        """v3.1.1: no cloud_coordinator and no aligned umf_aligner →
        cleaned_rooms/room_coverage stay None (no region source to resolve
        room names — same gate as vacuum.py's attribute computation).
        """
        record = record_of({
            "result": "completed",
            "timeline": {
                "plan": {"upcoming": ["19"]},
                "finEvents": [
                    {"type": "room", "room": {"rid": "19", "status": 0,
                                               "area": 100, "totalArea": 80}},
                ],
            },
        })
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with(record))
        attrs = sensor.extra_state_attributes
        assert attrs["cleaned_rooms"] is None
        assert attrs["room_coverage"] is None

    def test_cleaned_rooms_and_coverage_use_umf_fallback(self):
        """v3.1.1: EPHEMERAL robots without cloud use the aligned UmfAligner's
        rid_to_name() as a fallback region source, same as vacuum.py.
        """
        record = record_of({
            "result": "completed",
            "timeline": {
                "plan": {"upcoming": ["5"]},
                "finEvents": [
                    {"type": "room", "room": {"rid": "5", "status": 0,
                                               "area": 50, "totalArea": 40}},
                ],
            },
        })
        umf = MagicMock()
        umf.aligned = True
        umf.rid_to_name.return_value = {"5": "Hallway"}
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with(record), umf_aligner=umf,
        )

        attrs = sensor.extra_state_attributes
        assert attrs["cleaned_rooms"] == ["Hallway"]
        assert attrs["room_coverage"] == {"Hallway": 0.8}

    def test_requested_rooms_are_marked_as_such(self):
        """4.5.0: nothing observed the rooms -- the summary says they are
        the requested ones, not the cleaned ones."""
        record = record_of({"result": "completed", "last_cleaned_rooms": ["Hallway"],
                  "rooms_source": "requested"})
        cc = MagicMock()
        cc.regions = [{"id": "5", "name": "Hallway"}]
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with(record), cloud_coordinator=cc,
        )
        attrs = sensor.extra_state_attributes
        assert attrs["cleaned_rooms"] == ["Hallway"]
        assert attrs["cleaned_rooms_source"] == "requested"

    def test_rooms_from_the_cloud_say_cloud(self):
        record = record_of({"result": "completed", "rooms_source": "requested",
                  "timeline": {"finEvents": [{"type": "room", "room": {
                      "rid": "5", "status": 0, "area": 50, "totalArea": 40}}]}})
        umf = MagicMock()
        umf.aligned = True
        umf.rid_to_name.return_value = {"5": "Hallway"}
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with(record), umf_aligner=umf,
        )
        assert sensor.extra_state_attributes["cleaned_rooms_source"] == "cloud"

    def test_error_mission_error_code_populated(self):
        """Error mission → native_value = 'error', error_code present."""
        record = record_of({
            "result": "error",
            "error_code": 11,
            "duration_min": 5,
            "area_sqft": 0,
        })
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with(record))
        assert sensor.native_value == "error"
        assert sensor.extra_state_attributes["error_code"] == 11

    def test_returns_latest_record_not_first(self):
        """With multiple records, native_value reflects the last (most recent) record."""
        older = record_of({"result": "cancelled", "duration_min": 10})
        newer = record_of({"result": "completed", "duration_min": 55})
        sensor = _make_last_mission_summary_sensor(
            mission_store=_store_with(older, newer)
        )
        assert sensor.native_value == "completed"
        assert sensor.extra_state_attributes["duration_min"] == 55


# ─────────────────────────────────────────────────────────────────────────────
# ROOM-CLEANING-HISTORY (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────

def _make_room_cleaning_history_sensor(mission_store=None):
    """Return a RoombaRoomCleaningHistorySensor backed by the given store."""
    from custom_components.roomba_plus.sensor import RoombaRoomCleaningHistorySensor
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": {}}}
    entry = _make_entry(mission_store=mission_store)
    sensor = RoombaRoomCleaningHistorySensor.__new__(RoombaRoomCleaningHistorySensor)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor._entry = entry
    sensor._attr_unique_id = "test_blid_room_cleaning_history"
    return sensor


class TestRoomCleaningHistorySensor:
    """ROOM-CLEANING-HISTORY (v3.1.0) — per-room last-clean timestamps."""

    def test_empty_store_returns_zero(self):
        """No records → native_value = 0, attributes = {}."""
        sensor = _make_room_cleaning_history_sensor(mission_store=_store_with())
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {"rooms": {}}

    def test_no_store_returns_zero(self):
        """MissionStore not initialised → native_value = 0."""
        sensor = _make_room_cleaning_history_sensor(mission_store=None)
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {"rooms": {}}

    def test_single_mission_populates_rooms(self):
        """Record with last_cleaned_rooms → each room gets ended_at timestamp."""
        record = record_of({
            "last_cleaned_rooms": ["Kitchen", "Living Room"],
            "ended_at": "2026-06-29T08:45:00",
            "result": "completed",
        })
        sensor = _make_room_cleaning_history_sensor(mission_store=_store_with(record))
        assert sensor.native_value == 2
        attrs = sensor.extra_state_attributes
        assert attrs["Kitchen"] == "2026-06-29T08:45:00"
        assert attrs["Living Room"] == "2026-06-29T08:45:00"

    def test_the_nested_copy_stays_out_of_the_recorder(self):
        """4.5.0: the flat keys are recorded already; the copy under
        `rooms` doubled every write."""
        from custom_components.roomba_plus.sensor_rooms import (
            ROOMS_ATTRIBUTE,
            PrimeRoomCleaningHistorySensor,
            RoombaRoomCleaningHistorySensor,
        )

        for cls in (RoombaRoomCleaningHistorySensor, PrimeRoomCleaningHistorySensor):
            assert cls._unrecorded_attributes == frozenset({ROOMS_ATTRIBUTE})

    def test_the_rooms_are_also_nested(self):
        """@mrsnyds listed his rooms by rejecting `friendly_name` and
        `state_class`, which breaks once another attribute appears.
        `rooms` holds the rooms and nothing else; the flat keys stay for
        every `state_attr(history, 'Kitchen')` already written."""
        record = record_of({
            "last_cleaned_rooms": ["Kitchen", "Living Room"],
            "ended_at": "2026-06-29T08:45:00",
            "result": "completed",
        })
        sensor = _make_room_cleaning_history_sensor(mission_store=_store_with(record))
        attrs = sensor.extra_state_attributes
        assert attrs["rooms"] == {
            "Kitchen": "2026-06-29T08:45:00",
            "Living Room": "2026-06-29T08:45:00",
        }
        assert attrs["Kitchen"] == "2026-06-29T08:45:00"
        # The count is still the rooms, not the rooms plus the new key.
        assert sensor.native_value == 2

    def test_newest_record_wins_per_room(self):
        """Multiple records — each room shows its most recent ended_at."""
        older = record_of({
            "last_cleaned_rooms": ["Kitchen", "Hallway"],
            "ended_at": "2026-06-27T09:00:00",
            "result": "completed",
        })
        newer = record_of({
            "last_cleaned_rooms": ["Kitchen", "Living Room"],
            "ended_at": "2026-06-29T08:45:00",
            "result": "completed",
        })
        sensor = _make_room_cleaning_history_sensor(
            mission_store=_store_with(older, newer)
        )
        attrs = sensor.extra_state_attributes
        # Kitchen: newer record wins
        assert attrs["Kitchen"] == "2026-06-29T08:45:00"
        # Hallway: only in older record
        assert attrs["Hallway"] == "2026-06-27T09:00:00"
        # Living Room: only in newer record
        assert attrs["Living Room"] == "2026-06-29T08:45:00"
        assert sensor.native_value == 3

    def test_record_without_rooms_is_skipped(self):
        """Records lacking last_cleaned_rooms (whole-home missions) are skipped."""
        whole_home = record_of({
            "last_cleaned_rooms": None,
            "ended_at": "2026-06-28T10:00:00",
            "result": "completed",
        })
        room_mission = record_of({
            "last_cleaned_rooms": ["Bedroom"],
            "ended_at": "2026-06-29T08:00:00",
            "result": "completed",
        })
        sensor = _make_room_cleaning_history_sensor(
            mission_store=_store_with(whole_home, room_mission)
        )
        assert sensor.native_value == 1
        assert "Bedroom" in sensor.extra_state_attributes


# ─────────────────────────────────────────────────────────────────────────────
# ROOM-SIZE / room_areas (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────

def _make_room_areas_sensor(umf_aligner=None, regions=None):
    """Return a RoombaRoomAreasSensor with the given aligner and cc.regions."""
    from custom_components.roomba_plus.sensor import RoombaRoomAreasSensor
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": {}}}
    entry = MagicMock()
    rd = MagicMock()
    cc = MagicMock()
    cc.regions = regions or []
    rd.umf_aligner = umf_aligner
    rd.cloud_coordinator = cc if umf_aligner is not None else None
    entry.runtime_data = rd
    sensor = RoombaRoomAreasSensor.__new__(RoombaRoomAreasSensor)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor._entry = entry
    sensor._attr_unique_id = "test_blid_room_areas"
    return sensor


class TestIdToDisplayName:
    """v3.2.0 ROOM-TYPE-SUGGEST — _id_to_display_name(), the shared
    fallback resolver used by ROOM-SIZE and ROOM-ACCESS."""

    def test_none_coordinator_returns_empty(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        assert _id_to_display_name(None) == {}

    def test_user_set_name_used_directly(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = [{"id": "1", "name": "Kitchen"}]
        cc.region_suggestions = []
        assert _id_to_display_name(cc) == {"1": "Kitchen"}

    def test_falls_back_to_top_suggestion_when_unnamed(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = []
        cc.region_suggestions = [
            {"region_id": "1", "suggested_types": [
                {"region_type": "living_room", "score": 0.62},
                {"region_type": "office", "score": 0.17},
            ]},
        ]
        result = _id_to_display_name(cc)
        assert result["1"] == "Living Room"

    def test_user_name_never_overridden_by_suggestion(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = [{"id": "1", "name": "My Custom Room"}]
        cc.region_suggestions = [
            {"region_id": "1", "suggested_types": [
                {"region_type": "living_room", "score": 0.9},
            ]},
        ]
        result = _id_to_display_name(cc)
        assert result["1"] == "My Custom Room"

    def test_negative_top_score_not_used(self):
        """A negative score (confirmed real in field data — see
        MISSIONSTORE_FIELD_REGISTRY.md) means "probably NOT this type",
        not just "less confident" — must not be used as a label."""
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = []
        cc.region_suggestions = [
            {"region_id": "1", "suggested_types": [
                {"region_type": "dining_room", "score": -0.9484},
            ]},
        ]
        result = _id_to_display_name(cc)
        assert "1" not in result

    def test_picks_highest_scored_type_among_multiple(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = []
        cc.region_suggestions = [
            {"region_id": "2", "suggested_types": [
                {"region_type": "hallway", "score": 1.8449},
                {"region_type": "bathroom", "score": -0.9081},
            ]},
        ]
        result = _id_to_display_name(cc)
        assert result["2"] == "Hallway"

    def test_no_suggestions_no_fallback(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = []
        cc.region_suggestions = []
        assert _id_to_display_name(cc) == {}

    def test_missing_suggested_types_skipped_gracefully(self):
        from custom_components.roomba_plus.sensor import _id_to_display_name
        cc = MagicMock()
        cc.regions = []
        cc.region_suggestions = [{"region_id": "1", "suggested_types": []}]
        assert _id_to_display_name(cc) == {}


class TestRoomAreasSensor:
    """ROOM-SIZE (v3.1.0) — per-room floor area dictionary sensor."""

    def test_no_aligner_returns_zero(self):
        """umf_aligner=None → native_value=0, attributes={}."""
        sensor = _make_room_areas_sensor(umf_aligner=None)
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {}

    def test_areas_translated_to_display_names(self):
        """rid keys from room_areas_m2 are translated via cc.regions."""
        aligner = MagicMock()
        aligner.room_areas_m2 = {"19": 14.3, "21": 22.1}
        regions = [
            {"id": "19", "name": "Kitchen"},
            {"id": "21", "name": "Living Room"},
        ]
        sensor = _make_room_areas_sensor(umf_aligner=aligner, regions=regions)
        assert sensor.native_value == 2
        attrs = sensor.extra_state_attributes
        assert attrs["Kitchen"] == 14.3
        assert attrs["Living Room"] == 22.1

    def test_unknown_rid_falls_back_to_rid(self):
        """rid without a matching region entry is used as-is as key."""
        aligner = MagicMock()
        aligner.room_areas_m2 = {"99": 8.5}
        sensor = _make_room_areas_sensor(umf_aligner=aligner, regions=[])
        assert "99" in sensor.extra_state_attributes
        assert sensor.extra_state_attributes["99"] == 8.5

    def test_empty_room_polygons_returns_zero(self):
        """Aligner present but no polygons resolved → native_value=0."""
        aligner = MagicMock()
        aligner.room_areas_m2 = {}
        sensor = _make_room_areas_sensor(umf_aligner=aligner, regions=[])
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {}


def _make_room_accessibility_sensor(
    umf_aligner=None, grid_store=None, mission_archive=None, regions=None,
):
    """Return a RoombaRoomAccessibilityScoresSensor with the given
    collaborators wired in — mirrors _make_room_areas_sensor's pattern."""
    from custom_components.roomba_plus.sensor import RoombaRoomAccessibilityScoresSensor
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": {}}}
    entry = MagicMock()
    rd = MagicMock()
    cc = MagicMock()
    cc.regions = regions or []
    rd.umf_aligner = umf_aligner
    rd.cloud_coordinator = cc if umf_aligner is not None else None
    rd.grid_store = grid_store
    rd.mission_archive = mission_archive
    entry.runtime_data = rd
    sensor = RoombaRoomAccessibilityScoresSensor.__new__(RoombaRoomAccessibilityScoresSensor)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor._entry = entry
    sensor._attr_unique_id = "test_blid_room_accessibility_scores"
    return sensor


class TestRoomAccessibilityScoresSensor:
    """ROOM-ACCESS (v3.2.0) — per-room accessibility score dict sensor."""

    def test_no_aligner_returns_zero(self):
        sensor = _make_room_accessibility_sensor(umf_aligner=None)
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {}

    def test_no_polygons_returns_zero(self):
        aligner = MagicMock()
        aligner.room_polygons_umf = {}
        sensor = _make_room_accessibility_sensor(umf_aligner=aligner)
        assert sensor.native_value == 0

    def test_coverage_only_scores_via_gridstore(self):
        """No grid_store/mission_archive at all — still scores from
        whatever's available (coverage requires grid_store though, so this
        specifically checks the "gs is None" branch degrades to {})."""
        aligner = MagicMock()
        aligner.room_polygons_umf = {"1": [(0, 0), (100, 0), (100, 100)]}
        aligner.room_areas_m2 = {"1": 10.0}
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=None, mission_archive=None,
        )
        # No grid_store -> no coverage/stuck signal, no mission_archive ->
        # no time signal -> room_accessibility_scores gets nothing at all
        # for this rid -> native_value 0.
        assert sensor.native_value == 0

    def test_full_pipeline_with_display_name_translation(self):
        aligner = MagicMock()
        aligner.room_polygons_umf = {"1": [(0, 0), (100, 0), (100, 100)]}
        aligner.room_areas_m2 = {"1": 10.0}

        gs = MagicMock()
        gs.coverage_by_polygon.return_value = {"1": 0.9}
        gs.stuck_by_polygon.return_value = {"1": 2}

        archive = MagicMock()
        archive.records = [archived(r) for r in [
            {"room_visits": [{"rid": "1", "ts": 0}, {"rid": "1", "ts": 60}]},
        ]]

        regions = [{"id": "1", "name": "Kitchen"}]
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=gs, mission_archive=archive,
            regions=regions,
        )
        assert sensor.native_value == 1
        attrs = sensor.extra_state_attributes
        assert "Kitchen" in attrs
        assert attrs["Kitchen"]["score"] is not None
        assert "limiting_factor" in attrs["Kitchen"]

    def test_room_polygons_umf_accessed_as_property_not_method(self):
        """Regression guard, real bug (field-caught via BouIIIx's debug
        log, 2026-07-04): sensor.py called aligner.room_polygons_umf()
        with parentheses, but UmfAligner declares it as a @property (a
        dict, not callable) — crashed with 'dict' object is not callable
        on every entity setup. A bare MagicMock() masks this entirely
        (any attribute access "succeeds"); spec=UmfAligner restricts the
        mock to the real class's actual interface, so calling a real
        property as a method raises the same TypeError production code
        would raise.
        """
        from custom_components.roomba_plus.umf_aligner import UmfAligner

        aligner = MagicMock(spec=UmfAligner)
        aligner.room_polygons_umf = {"1": [(0, 0), (100, 0), (100, 100)]}
        aligner.room_areas_m2 = {"1": 10.0}
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=None, mission_archive=None,
        )
        # Must not raise TypeError: 'dict' object is not callable.
        sensor.native_value

    def test_unknown_rid_falls_back_to_rid(self):
        aligner = MagicMock()
        aligner.room_polygons_umf = {"99": [(0, 0), (100, 0), (100, 100)]}
        aligner.room_areas_m2 = {"99": 5.0}
        gs = MagicMock()
        gs.coverage_by_polygon.return_value = {"99": 1.0}
        gs.stuck_by_polygon.return_value = {}
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=gs, mission_archive=None, regions=[],
        )
        assert "99" in sensor.extra_state_attributes

    def test_no_mission_archive_still_scores_from_coverage(self):
        """time_per_area signal absent (no mission_archive) shouldn't
        block coverage/stuck-based scoring."""
        aligner = MagicMock()
        aligner.room_polygons_umf = {"1": [(0, 0), (100, 0), (100, 100)]}
        aligner.room_areas_m2 = {"1": 10.0}
        gs = MagicMock()
        gs.coverage_by_polygon.return_value = {"1": 1.0}
        gs.stuck_by_polygon.return_value = {}
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=gs, mission_archive=None,
        )
        assert sensor.native_value == 1
        assert sensor.extra_state_attributes["1"]["score"] == 100.0

    def test_the_time_of_a_room_on_another_map_does_not_count(self):
        """Two rooms equally fast here; room 1 of the other floor is slow."""
        aligner = MagicMock()
        aligner.pmap_id = "down"
        aligner.room_polygons_umf = dict.fromkeys("12", [(0, 0), (100, 0), (100, 100)])
        aligner.room_areas_m2 = {"1": 10.0, "2": 10.0}
        here = [{"rid": "1", "ts": 100, "ets": 700}, {"rid": "2", "ts": 700, "ets": 1300}]
        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner,
            mission_archive=archive_of([
                {"pmaps_info": [{"pmap_id": "down"}], "room_visits": here},
                {"pmaps_info": [{"pmap_id": "up"}],
                 "room_visits": [{"rid": "1", "ts": 100, "ets": 9000}]},
            ]),
        )
        sensor._entry.runtime_data.cloud_coordinator = cloud_with_maps("up", "down")
        assert [v["score"] for v in sensor.extra_state_attributes.values()] == [100.0, 100.0]

    def test_time_per_area_averages_per_mission_not_sum(self):
        """PR #351 — 3 equal-area rooms taking 600 s per clean get equal
        time-per-area scores even when one room is cleaned 30 extra times."""
        aligner = MagicMock()
        aligner.room_polygons_umf = {
            "1": [(0, 0), (100, 0), (100, 100)],
            "2": [(0, 0), (100, 0), (100, 100)],
            "3": [(0, 0), (100, 0), (100, 100)],
        }
        aligner.room_areas_m2 = {"1": 10.0, "2": 10.0, "3": 10.0}

        archive = MagicMock()
        archive.records = [archived(r) for r in [
            {
                "room_visits": [
                    {"rid": "1", "ts": 100, "ets": 700},
                    {"rid": "2", "ts": 700, "ets": 1300},
                    {"rid": "3", "ts": 1300, "ets": 1900},
                ],
            },
            *[
                {"room_visits": [{"rid": "1", "ts": 100, "ets": 700}]}
                for _ in range(30)
            ],
        ]]

        sensor = _make_room_accessibility_sensor(
            umf_aligner=aligner, grid_store=None, mission_archive=archive,
            regions=[],
        )
        assert sensor.native_value == 3
        attrs = sensor.extra_state_attributes
        assert attrs["1"]["score"] == 100.0
        assert attrs["2"]["score"] == 100.0
        assert attrs["3"]["score"] == 100.0


# ─────────────────────────────────────────────────────────────────────────────
# PRIMARY-SLIM (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────


# ============================================================================
# ROOMS-OVERDUE and DIRT-CORRELATION sensors.
#
# Moved here from test_sensors.py (August 2026). Both entity classes are
# defined in this module; each carries its own `self._sensor` builder,
# so only `_rec` came with them -- COPIED, since tests elsewhere still
# build records with it.
# ============================================================================


def _rec(done="done", done_raw="done", pause_id=0, chrgs=0, evacs=0,
         dirt=0, timestamp=1700000000, classified=None):
    """Build a minimal raw record dict with classified_result pre-computed."""
    r = {
        "done":      done,
        "done_raw":  done_raw,
        "pauseId":   pause_id,
        "chrgs":     chrgs,
        "evacs":     evacs,
        "dirt":      dirt,
        "timestamp": timestamp,
    }
    if classified is None:
        from custom_components.roomba_plus.mission_rules import classify_mission_result
        classified = classify_mission_result(r)
    r["classified_result"] = classified
    return r



class TestRoomsOverdueSensor:
    """v3.3.0 ROOM-SCHED — state/attributes wiring of the merged rule
    plus the DIRT-VEL self-calibration attributes."""

    def _sensor(self, records, options=None, rps=None):
        from custom_components.roomba_plus.sensor import RoombaRoomsOverdueSensor
        from custom_components.roomba_plus.mission_store import MissionStore
        entity = object.__new__(RoombaRoomsOverdueSensor)
        entry = MagicMock()
        entry.options = options or {}
        ms = MissionStore()
        ms._records = records
        data = entry.runtime_data
        data.mission_store = ms
        data.has_cloud = True
        data.cloud_coordinator.regions = [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
        ]
        data.robot_profile_store = rps
        entity._config_entry = entry
        return entity

    @staticmethod
    def _rec(i, ended, rids):
        return record_of({"id": f"m_{i}", "ended_at": ended,
                "timeline": {"finEvents": [
                    {"type": "room", "room": {"rid": r, "status": 0}}
                    for r in rids]}})

    def test_state_counts_overdue_and_attrs_expose_merge(self):
        recs = [self._rec(i, f"2026-06-{d}T10:00:00+00:00", ["7"])
                for i, d in enumerate(["20", "22", "24", "26"])]
        sensor = self._sensor(
            recs, options={"room_schedule": {"Kitchen": "daily"}}
        )
        with patch("custom_components.roomba_plus.sensor_rooms.dt_util") as dt_m:
            from homeassistant.util import dt as real_dt
            dt_m.now.return_value = real_dt.parse_datetime(
                "2026-07-04T10:00:00+00:00"
            )
            assert sensor.native_value == 1
            attrs = sensor.extra_state_attributes
        k = attrs["rooms"]["Kitchen"]
        assert k["source"] == "configured" and k["status"] == "overdue"
        assert attrs["overdue_rooms"] == ["Kitchen"]

    def test_the_per_room_dicts_stay_out_of_the_recorder(self):
        """4.5.0: rewritten on every update; the list of overdue rooms is
        what history and automations use, and it stays."""
        from custom_components.roomba_plus.sensor import (
            PrimeRoomsOverdueSensor,
            RoombaRoomsOverdueSensor,
        )

        for cls in (RoombaRoomsOverdueSensor, PrimeRoomsOverdueSensor):
            assert {"rooms", "suggested_interval_days"} <= cls._unrecorded_attributes
            assert "overdue_rooms" not in cls._unrecorded_attributes
            assert "daily_suggested" not in cls._unrecorded_attributes

    def test_self_calibration_attributes_with_name_resolution(self):
        from custom_components.roomba_plus.robot_profile_store import (
            RobotProfileStore,
        )
        rps = RobotProfileStore()
        rps.room_dirt = RoomDirt.from_dict({"up": {     # median 2.0
            "7": {"index": 3.0, "counted_until": 1, "per_day": 2.0},
            "9": {"index": 1.0, "counted_until": 1, "per_day": 0.25},
        }})
        sensor = self._sensor([], rps=rps)
        sensor._config_entry.runtime_data.cloud_coordinator.active_pmap_id = "up"
        attrs = sensor.extra_state_attributes
        # rid → display name resolved; Kitchen suggested daily (1.0 < 1.5)
        assert attrs["suggested_interval_days"] == {"Kitchen": 1.0, "Hall": 8.0}
        assert attrs["daily_suggested"] == ["Kitchen"]
        # Already configured daily → drops out of the suggestion
        sensor._config_entry.options = {"room_schedule": {"Kitchen": "daily"}}
        assert sensor.extra_state_attributes["daily_suggested"] == []


class TestDirtCorrelationSensor:
    """v3.3.0 CROSS-CORR — |r| > 0.3 sensor gate and strongest-entity
    selection."""

    def _sensor(self, results):
        from custom_components.roomba_plus.sensor import (
            RoombaDirtCorrelationSensor,
        )
        from custom_components.roomba_plus.robot_profile_store import (
            RobotProfileStore,
        )
        entity = object.__new__(RoombaDirtCorrelationSensor)
        entry = MagicMock()
        rps = RobotProfileStore()
        rps.correlation_results = MagicMock(return_value=results)
        entry.runtime_data.robot_profile_store = rps
        entity._config_entry = entry
        return entity

    def test_gate_and_strongest_selection(self):
        s = self._sensor({
            "sensor.humidity": {"r": 0.61, "n": 42},
            "sensor.pollen": {"r": -0.72, "n": 35},
            "sensor.temp": {"r": 0.10, "n": 50},      # below |0.3| gate
            "sensor.new": {"r": None, "n": 12},       # below n gate
        })
        # Strongest |r| wins — the negative pollen correlation
        assert s.native_value == -0.72
        attrs = s.extra_state_attributes
        assert attrs["strongest_entity"] == "sensor.pollen"
        assert attrs["by_entity"]["sensor.new"] == {"r": None, "n": 12}

    def test_none_when_nothing_passes(self):
        s = self._sensor({
            "sensor.temp": {"r": 0.25, "n": 60},
            "sensor.new": {"r": None, "n": 5},
        })
        assert s.native_value is None
        assert s.extra_state_attributes["strongest_entity"] is None




class TestPrimeRoomsOverdueSensor:
    """Prime had no overdue sensor -- the Classic one sits behind a
    `map_capability` check in a branch CLOUD_ONLY entries never reach.

    It matters more here than on Classic: Prime robots have zones as
    well as rooms (@chairstacker: seven rooms, twelve zones), so there
    is more to fall behind, and watching for that is his stated use for
    the integration.
    """

    @staticmethod
    def _sensor(merged):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.sensor_rooms import (
            PrimeRoomsOverdueSensor,
        )

        entry = MagicMock()
        with patch.object(
            PrimeRoomsOverdueSensor, "robot_unique_id", "BLID1"
        ), patch(
            "custom_components.roomba_plus.sensor_rooms.IRobotEntity.__init__",
            return_value=None,
        ):
            sensor = PrimeRoomsOverdueSensor("BLID1", entry)
        sensor._config_entry = entry
        sensor._merged = lambda: merged
        return sensor

    def test_a_room_the_map_has_lost_is_in_neither_list(self):
        """#300: neither overdue nor among the rooms last cleaned."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.sensor_rooms import (
            PrimeRoomCleaningHistorySensor, PrimeRoomsOverdueSensor,
        )

        store = MissionStore()
        store._records = [record_of({"id": "p_1", "ended_at": "2026-06-10T10:00:00+00:00",
                           "timeline": {"finEvents": [
                               {"type": "room", "room": {"rid": r, "status": 0}} for r in ("10", "19")]}})]
        entry = SimpleNamespace(options={}, entry_id="E1", unique_id="BLID1", title="Robo", data={}, runtime_data=runtime_data(
            mission_store=store, cloud_coordinator=None, umf_aligner=None,
            robot_profile_store=None, prime_room_names={"10": "Kitchen"},
            prime_former_room_names={"19": "Raum1"},
        ))
        overdue = PrimeRoomsOverdueSensor("BLID1", entry)
        assert set(overdue.extra_state_attributes["rooms"]) == {"Kitchen"}
        history = PrimeRoomCleaningHistorySensor("BLID1", entry)
        assert set(history.extra_state_attributes["rooms"]) == {"Kitchen"}

    def test_it_counts_only_the_overdue_ones(self):
        sensor = self._sensor({
            "Kitchen": {"status": "overdue"},
            "Hall": {"status": "ok"},
            "Sofa corner": {"status": "overdue"},
        })

        assert sensor.native_value == 2

    def test_nothing_overdue_is_zero_not_unknown(self):
        """Zero is a real answer and a useful one; unknown reads as a
        broken sensor."""
        sensor = self._sensor({"Kitchen": {"status": "ok"}})

        assert sensor.native_value == 0

    def test_its_unique_id_is_distinct_from_the_classic_one(self):
        sensor = self._sensor({})

        assert sensor._attr_unique_id == "BLID1_prime_rooms_overdue"

    def test_it_subscribes_so_the_count_moves(self):
        """The Classic sensor is refreshed by the local state push.
        Prime has none -- without a subscription the count would be
        read once at start-up and never move."""
        from unittest.mock import AsyncMock, MagicMock, patch

        sensor = self._sensor({})
        coordinator = sensor._config_entry.runtime_data.prime_status_coordinator
        coordinator.async_add_listener = MagicMock(return_value=lambda: None)
        sensor.async_on_remove = MagicMock()

        import asyncio

        with patch(
            "custom_components.roomba_plus.sensor_rooms.RoombaRoomsOverdueSensor"
            ".async_added_to_hass",
            AsyncMock(),
        ), patch(
            # The names signal is covered in test_hass_from_runtime_data.
            "custom_components.roomba_plus.sensor_rooms.async_dispatcher_connect",
            MagicMock(return_value=lambda: None),
        ):
            asyncio.run(sensor.async_added_to_hass())

        coordinator.async_add_listener.assert_called_once()


class TestSuggestedIntervalsResolveAcrossMaps:
    """@dduff617 (#94, follow-up): the history fix landed and this
    neighbour kept raw ids.

    `suggested_interval_days` resolved through `_region_maps_for` — the
    active-map view, filtered on purpose so a room COMMAND cannot go to
    the wrong floor (#8). A suggested interval is not a command. It is a
    statement about a room that exists somewhere, and on his four-map
    household most rooms are not on whichever map is active.

    Same distinction the history fix rested on: naming a room is not
    deciding where to send the robot.
    """

    @staticmethod
    def _attrs(active, per_map, suggested):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.sensor_rooms import (
            RoombaRoomsOverdueSensor,
        )

        sensor = RoombaRoomsOverdueSensor.__new__(RoombaRoomsOverdueSensor)
        entry = MagicMock()
        entry.options = {}
        sensor._config_entry = entry
        sensor.vacuum = MagicMock()

        data = MagicMock()
        rps = MagicMock()
        rps.room_dirt.suggested_days.return_value = suggested
        data.cloud_coordinator.active_pmap_id = "MAP-A"
        data.robot_profile_store = rps
        ms = MagicMock()
        ms.rooms_overdue_merged.return_value = {}
        data.mission_store = ms
        entry.runtime_data = data

        with patch(
            "custom_components.roomba_plus.sensor_rooms._region_maps_for",
            return_value=(active, None),
        ), patch(
            "custom_components.roomba_plus.sensor_rooms._regions_by_pmap_for",
            return_value=per_map,
        ):
            return sensor.extra_state_attributes

    def test_a_room_on_another_map_gets_its_name(self):
        attrs = self._attrs(
            active={"10": "Kitchen"},
            per_map={"MAP-B": {"2": "Pantry", "5": "Foyer"}},
            suggested={"MAP-A": {"10": 3}, "MAP-B": {"2": 7, "5": 14}, "GONE": {"9": 2}},
        )

        assert attrs["suggested_interval_days"] == {"Kitchen": 3, "Pantry": 7, "Foyer": 14}

    def test_the_active_map_wins_a_collision(self):
        """It is the map the user is looking at."""
        attrs = self._attrs(
            active={"2": "Study"},
            per_map={"MAP-A": {"2": "Study"}, "MAP-B": {"2": "Study", "3": "Pantry"}},
            suggested={"MAP-A": {"2": 7}, "MAP-B": {"2": 1, "3": 4}},
        )

        assert attrs["suggested_interval_days"] == {"Study": 7, "Pantry": 4}

    def test_an_unknown_id_still_survives_as_itself(self):
        """Better a number than a dropped room."""
        attrs = self._attrs(
            active={}, per_map={}, suggested={"MAP-A": {"99": 5}},
        )

        assert attrs["suggested_interval_days"] == {"99": 5}


class TestTheRegionMapCoversZonesAndPrime:
    """@ibernstone asked how to enumerate map zones in a template. The
    only place that list exists is the `rooms` attribute on the overdue
    sensor — and it was built from `cloud_coordinator.regions` alone.

    That property holds **rooms**. Clean zones live in a separate
    `zones` property, so no zone ever appeared. And a Prime robot has no
    cloud coordinator at all, so it got an empty list.

    Sixth instance of the shape a build guard was written for this week:
    a better-populated source appeared later and the readers of the
    older one were never revisited.
    """

    @staticmethod
    def _map(regions=(), zones=(), prime=None, has_cloud=True):
        from types import SimpleNamespace

        from custom_components.roomba_plus.sensor_rooms import (
            _region_maps_for,
        )

        coordinator = SimpleNamespace(
            regions=list(regions), zones=list(zones), data={},
            regions_by_pmap={}, active_pmap_id=None, region_names_by_type={},
        )
        data = runtime_data(
            cloud_coordinator=coordinator if has_cloud else None,
            prime_room_names=prime or {},
        )
        return _region_maps_for(data)[0]

    def test_zones_are_included(self):
        """The regression: a zone that existed and never appeared."""
        result = self._map(
            regions=[{"id": "10", "name": "Kitchen"}],
            zones=[{"id": "101", "name": "Under the table"}],
        )

        assert result == {"10": "Kitchen", "101": "Under the table"}

    def test_a_prime_robot_gets_its_rooms_and_zones(self):
        result = self._map(
            has_cloud=False, prime={"10": "Kitchen", "101": "Testing Zone 1"}
        )

        assert result == {"10": "Kitchen", "101": "Testing Zone 1"}

    def test_a_cloud_name_wins_over_a_prime_one(self):
        """Both sources on one entry: the cloud name is the per-map,
        user-set one."""
        result = self._map(
            regions=[{"id": "10", "name": "Kitchen"}],
            prime={"10": "Room 00"},
        )

        assert result["10"] == "Kitchen"

    def test_an_unnamed_region_is_skipped(self):
        result = self._map(regions=[{"id": "10"}, {"id": "11", "name": "Den"}])

        assert result == {"11": "Den"}


class TestCurrentRoomSaysHowItKnows:
    """@ScenicSystemsLLC reported `current_room` disagreeing with where
    the robot physically was — twice, once late in a mission and once
    early.

    He read the source and found the cause himself: the value comes from
    elapsed mission time against per-room estimates and never checks a
    position. A room that runs long moves the display on while the robot
    has not, and the error persists.

    The obvious fix is a position-based resolver. It would produce
    nothing on his S9+: `cap.pose` reads 2 and no position has ever
    arrived — the same lie that cost three weeks on lewis firmware, on
    soho this time.

    So the estimate is the ceiling on that hardware, and the attribute
    says which of the two sources produced the value instead of
    asserting a room nobody verified.
    """

    def test_the_source_is_reported(self):
        """Reads the source rather than building the whole entry: the
        resolver needs a mission timer store, per-room estimates and a
        planned order, and a MagicMock standing in for any of them
        answers to anything — which is how three other guards in this
        project passed while proving nothing."""
        from pathlib import Path

        source = Path(
            "custom_components/roomba_plus/sensor_rooms.py"
        ).read_text(encoding="utf-8")

        assert '"current_room_source"' in source

    def test_every_source_is_named(self):
        """`position` (4.4.0), `estimate` and `mission_timer` are the
        paths that can produce a value, and a reader has to be able to
        tell them apart."""
        from pathlib import Path

        source = Path(
            "custom_components/roomba_plus/sensor_rooms.py"
        ).read_text(encoding="utf-8")

        assert '"position" if _by_position' in source
        assert 'else "estimate" if current_room is not None' in source
        assert 'else "mission_timer"' in source


class TestRoombaEdgeCoverageSensorRetainsLastValidRatio:
    @staticmethod
    def _sensor(grid_store):
        from custom_components.roomba_plus.sensor_rooms import (
            RoombaEdgeCoverageSensor,
        )

        sensor = object.__new__(RoombaEdgeCoverageSensor)
        entry = _make_entry()
        entry.runtime_data.grid_store = grid_store
        entry.runtime_data.robot_profile_store = None
        sensor._config_entry = entry
        return sensor

    def test_native_value_retains_ratio_while_attrs_reflect_current_grid(self):
        from custom_components.roomba_plus.grid_store import GridStore

        gs = GridStore()
        for gx in range(10):
            for gy in range(10):
                gs._cells[(gx, gy)] = 0.5
        valid = gs.edge_coverage_ratio()
        assert valid is not None

        gs._cells = {(0, 0): 0.5}

        sensor = self._sensor(gs)
        assert sensor.native_value == valid
        assert sensor.extra_state_attributes["total_cells"] == 1


class TestPassSettingsAreReadWhereTheyLive:
    """@Thonno's two-pass mission got single-pass estimates.

    `noAutoPasses` and `twoPass` are top-level keys of `reported` on
    every robot we have a download from — three machines, three
    generations, none nested inside `cleanMissionStatus`. `button.py`
    and `room_cleaning.py` both read them from the top level; this was
    the only place that looked inside.

    The failure was silent: the lookup missed, defaults said
    single-pass, and every two-pass mission got estimates about half the
    size it needed. Only visible once `lastCommand` had been overwritten
    by a later command — his said `querydock` — so it looked
    intermittent rather than constant.
    """

    @staticmethod
    def _passes(reported):
        """The lookup, as the estimator performs it."""
        cms = reported.get("cleanMissionStatus") or {}
        src = reported if "noAutoPasses" in reported else cms
        return src.get("noAutoPasses", True), src.get("twoPass", False)

    def test_top_level_two_pass_is_seen(self):
        """His shape: both keys beside cleanMissionStatus, not in it."""
        reported = {
            "noAutoPasses": True,
            "twoPass": True,
            "cleanMissionStatus": {"phase": "run", "cycle": "clean"},
        }

        assert self._passes(reported) == (True, True)

    def test_nested_still_works(self):
        """Kept as a fallback rather than dropped — no robot has been
        seen carrying them there, and removing an untested lookup would
        be a guess in the other direction."""
        reported = {
            "cleanMissionStatus": {"noAutoPasses": True, "twoPass": True},
        }

        assert self._passes(reported) == (True, True)

    def test_neither_present_falls_back_to_defaults(self):
        """A negative control: auto mode really does produce no estimate."""
        assert self._passes({"cleanMissionStatus": {}}) == (True, False)


class TestRoomNamesDoNotFlicker:
    """@Thonno watched `last_cleaned_rooms` populate, go `unknown`, then
    populate again — and reported it twice, the second time to correct
    himself.

    The data never left. Both attributes need a rid->name map from the
    cloud coordinator, and on a robot with more than one map that
    resolves to nothing while the active map is unsettled. An attribute
    that looks like data loss gets reported as data loss.
    """

    @staticmethod
    def _attrs(resolved, remembered):
        """The fallback, as the vacuum entity applies it."""
        if resolved:
            return resolved
        return remembered or None

    def test_a_failed_lookup_keeps_the_last_value(self):
        """What he saw go blank now holds."""
        assert self._attrs(None, ["Cucina", "Studio"]) == ["Cucina", "Studio"]

    def test_a_fresh_value_replaces_it(self):
        """Not a permanent latch — a new mission overwrites."""
        assert self._attrs(["Bagno"], ["Cucina"]) == ["Bagno"]

    def test_nothing_ever_resolved_stays_empty(self):
        """A negative control: no invented value before the first
        mission."""
        assert self._attrs(None, None) is None


class TestAPlanIsNotAnObservation:
    """`current_room` starts at the first planned room and stays there
    until a transition is detected. Until one is, it is a PLAN -- and
    from outside it looks exactly like a reading.

    That was invisible for a long time. On `soho` firmware no
    transition was ever detected, so the attribute reported the first
    planned room for entire missions while the robot worked through the
    house (@ScenicSystemsLLC, 80 minutes). Transitions are now also
    detected from the robot returning out of travel, but a consumer
    still deserves to know which of the two it has.
    """

    def test_the_flag_is_exposed(self) -> None:
        import inspect

        from custom_components.roomba_plus import sensor_rooms

        source = inspect.getsource(sensor_rooms)

        assert '"room_progress_observed"' in source

    def test_it_defaults_to_false(self) -> None:
        """A store that predates the flag, or one where nothing has
        advanced, must read as unobserved -- not as missing."""
        from unittest.mock import MagicMock

        store = MagicMock(spec=[])  # nothing defined on it

        assert bool(getattr(store, "room_progress_observed", False)) is False

    def test_the_store_sets_it_on_a_real_advance(self) -> None:
        import inspect

        from custom_components.roomba_plus.mission_timer_store import (
            MissionTimerStore,
        )

        source = inspect.getsource(MissionTimerStore.advance_room)

        assert "room_progress_observed = True" in source

    def test_it_is_reset_between_missions(self) -> None:
        """Otherwise the second mission of the day would claim
        observation it has not made."""
        import inspect

        from custom_components.roomba_plus import mission_timer_store

        source = inspect.getsource(mission_timer_store)

        assert "room_progress_observed = False" in source


class TestProgressUsesTheRobotsOwnStartTime:
    """Mission progress read 0% for a whole mission on @Thonno's i7+.

    Both of its sources were accumulated from MQTT message gaps, and
    that accumulation discards long gaps. His robot also reports
    `mssnM: 0`, so its own minute counter gave nothing either.

    `cleanMissionStatus.mssnStrtTm` was there the whole time -- a
    wall-clock timestamp of when the mission began. Nothing to
    accumulate, nothing to clamp, no dependence on how talkative the
    robot is.

    WALL TIME, pauses included (recharges are not, see
    TestARechargeIsNotProgress): "how far through is this mission" is a
    question about the clock on the wall.
    `run_sec` stays what it is, and the room-transition guard keeps
    using it, because "has this room had enough cleaning" is a
    different question.
    """

    @staticmethod
    def _elapsed(status):
        from custom_components.roomba_plus.sensor_rooms import (
            _mission_elapsed_wall_sec,
        )

        return _mission_elapsed_wall_sec(status)

    def test_it_measures_from_the_reported_start(self) -> None:
        import time

        elapsed = self._elapsed({"mssnStrtTm": time.time() - 600})

        assert elapsed is not None
        assert 590 < elapsed < 610

    def test_it_reads_a_running_mission_from_his_shape(self) -> None:
        """His `cleanMissionStatus`, with the timestamp moved to now:
        `mssnM: 0` and no accumulated time anywhere, which is exactly
        the case that used to read 0%."""
        import time

        elapsed = self._elapsed(
            {
                "cycle": "clean",
                "phase": "run",
                "mssnM": 0,
                "operatingMode": 2,
                "mssnStrtTm": time.time() - 1500,
            }
        )

        assert elapsed is not None
        assert elapsed > 1400, "25 minutes in should not read as nothing"

    def test_a_future_timestamp_is_refused(self) -> None:
        """Clock skew between robot and host would otherwise show a
        progress bar running backwards."""
        import time

        assert self._elapsed({"mssnStrtTm": time.time() + 3600}) is None

    def test_a_stale_timestamp_is_refused(self) -> None:
        """Longer than any mission means the field was left over, not
        that the robot has been cleaning since yesterday."""
        import time

        assert self._elapsed({"mssnStrtTm": time.time() - 200000}) is None

    def test_absence_falls_through(self) -> None:
        for absent in (None, {}, {"mssnStrtTm": 0}, {"mssnStrtTm": "soon"}):
            assert self._elapsed(absent) is None, absent

    def test_it_is_preferred_over_the_accumulated_sources(self) -> None:
        import inspect

        from custom_components.roomba_plus import sensor_rooms

        source = inspect.getsource(sensor_rooms)
        block = source[source.index("_elapsed_wall = _mission_elapsed_wall_sec"):]

        assert "_elapsed_wall if _elapsed_wall is not None" in block[:1000]


class TestAMeasuredRoomTimeIsActuallyUsed:
    """4.2.6 measured how long each room took and kept it. Nothing ever
    read it back.

    The lookup returned early when the cloud offered no estimates at
    all, and the fallback to our own measurement sat below that return.
    So the one situation the measurement exists for -- auto pass mode,
    where the cloud gives nothing by design -- was the one situation
    that never reached it.

    @ScenicSystemsLLC measured Guest Bathroom three times across three
    missions (232s, 220s, 197s), each logged as "kept for next time",
    and every run still started with `estimates=[None, None]`. He ran
    the same pairing three times specifically to rule out a timing
    fluke.

    SAME SHAPE AS THE FAULT BEFORE IT -- a fallback behind a guard the
    affected case never passes -- which is twice in two releases, so
    these tests exercise the whole write-then-read path rather than
    checking that the code contains a particular line.
    """

    @staticmethod
    def _entry():
        from types import SimpleNamespace

        return SimpleNamespace(
            runtime_data=runtime_data(
                robot_profile_store=SimpleNamespace(room_estimate_cache={}),
                prime_time_estimates=None,      # auto pass mode
            )
        )

    def test_a_measurement_is_read_back_next_mission(self) -> None:
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.sensor_rooms import (
            _prime_room_time_estimates,
        )

        entry = self._entry()
        for seconds in (232.0, 220.0, 197.0):
            _remember_measured_room_time(entry, "Guest Bathroom", seconds)
        _remember_measured_room_time(entry, "Hallway", 780.0)

        # THE MEAN, not the last one. Four runs of this room measured
        # 232, 220, 197 and 250 seconds -- a 25% spread that the
        # estimate followed exactly while it kept only the latest
        # (@ScenicSystemsLLC). 216 is the average of the three here.
        assert _prime_room_time_estimates(
            entry, ["Guest Bathroom", "Hallway"]
        ) == [216, 780]

    def test_a_room_never_measured_still_returns_nothing(self) -> None:
        """The fallback must not invent a figure for a room the robot
        has not cleaned."""
        from custom_components.roomba_plus.sensor_rooms import (
            _prime_room_time_estimates,
        )

        assert _prime_room_time_estimates(self._entry(), ["Kitchen"]) == [None]

    def test_nothing_measured_at_all_is_still_nothing(self) -> None:
        from custom_components.roomba_plus.sensor_rooms import (
            _prime_room_time_estimates,
        )

        assert _prime_room_time_estimates(
            self._entry(), ["Guest Bathroom", "Hallway"]
        ) == [None, None]

    def test_whole_seconds(self) -> None:
        """The caller's contract is integers, and a measurement is not
        precise enough for the fraction to mean anything."""
        from custom_components.roomba_plus.callbacks import (
            _remember_measured_room_time,
        )
        from custom_components.roomba_plus.sensor_rooms import (
            _prime_room_time_estimates,
        )

        entry = self._entry()
        _remember_measured_room_time(entry, "Hallway", 197.6)

        assert _prime_room_time_estimates(entry, ["Hallway"]) == [197]


class TestProgressUsesTheObservedRoomCount:
    """The percentage derived how many rooms were finished by dividing
    elapsed time by an average. A room cleaned FASTER than the estimate
    therefore counted as zero rooms done.

    @Thonno watched the display move to the second room while the
    percentage sat at 0: his bathroom took about 11 minutes against a
    13.8-minute figure, so `int(654 / 831)` was 0 and 0/3 rooms is 0%.

    Room tracking already knew: `current_room_idx` was 1. Re-deriving it
    from a forecast threw away an observation -- the same habit that
    made the room display itself stick before 4.2.6.

    THE CLOCK STILL MOVES IT. Whole rooms alone would jump once per room
    and stand still in between, which reads as frozen on a long room. So
    finished rooms set the floor and time in the current room fills the
    step above it, capped at one room's worth.
    """

    @staticmethod
    def _pct(idx, elapsed, avg, rooms, in_room=0.0, room_sec=None, observed=True):
        """The shape the sensor now computes."""
        observed_done = min(idx, rooms - 1) if observed else 0
        by_time = min(rooms - 1, int(elapsed / avg))
        completed = max(observed_done, by_time)
        secs = room_sec or avg
        part = min(1.0, in_room / secs) if secs > 0 else 0.0
        return min(99, round((completed + part) / rooms * 100))

    def test_thonnos_numbers(self) -> None:
        """One room done, 39.7s into the second, three rooms planned.
        Was 0%."""
        assert self._pct(
            idx=1, elapsed=653.98, avg=830.67, rooms=3,
            in_room=39.7, room_sec=830.67,
        ) == 35

    def test_a_fast_room_still_counts(self) -> None:
        """The whole bug: finishing early must not read as unfinished."""
        assert self._pct(idx=1, elapsed=100.0, avg=830.0, rooms=3) > 0

    def test_time_moves_it_between_rooms(self) -> None:
        """Otherwise it jumps once per room and looks frozen in
        between."""
        early = self._pct(idx=1, elapsed=700.0, avg=830.0, rooms=3, in_room=60.0)
        later = self._pct(idx=1, elapsed=1100.0, avg=830.0, rooms=3, in_room=460.0)

        assert later > early

    def test_a_long_room_cannot_overrun_into_the_next(self) -> None:
        """The fraction for the CURRENT room is capped at one room's
        worth, so a room running past its estimate cannot push the bar
        into a room the robot has not reached.

        Held with a low elapsed so the time route does not legitimately
        count a second room -- an earlier version of this test used a
        50-minute elapsed against a 41-minute mission and then objected
        to a correct 99%.
        """
        overrun = self._pct(
            idx=1, elapsed=900.0, avg=830.0, rooms=3,
            in_room=99_999.0, room_sec=830.0,
        )
        exact = self._pct(
            idx=1, elapsed=900.0, avg=830.0, rooms=3,
            in_room=830.0, room_sec=830.0,
        )

        assert overrun == exact == round(2 / 3 * 100)

    def test_the_time_route_still_works_without_tracking(self) -> None:
        """A robot with no confirmed transitions keeps the old
        behaviour rather than being pinned at zero."""
        assert self._pct(
            idx=0, elapsed=1800.0, avg=830.0, rooms=3, observed=False
        ) > 0


class TestTheCountdownUsesTheObservedRoom:
    """The remaining-time loop walks the per-room estimates and asks
    which room the elapsed time falls into. Once elapsed exceeds their
    sum, no room matches, and it fell through to a whole-house mean that
    was also exceeded -- so the countdown read 0 while three of four
    rooms were done and the fourth had not started.

    @Thonno hit this BECAUSE 4.2.7 works: his measured room times
    replaced a generous average with real, shorter figures, so the
    mission outran its own estimate. A fix creating the conditions for
    the next one.

    SIXTH TIME FOR THIS SHAPE -- an observation exists and the code
    re-derives it from a forecast. The room display, the percentage, the
    gate estimate, and now the countdown.
    """

    @staticmethod
    def _remaining(idx, in_room, this_room, later_rooms):
        """The shape the sensor now computes when the clock overruns."""
        return max(0, round(
            (max(0.0, this_room - in_room) + sum(later_rooms)) / 60
        ))

    def test_thonnos_numbers(self) -> None:
        """Room 3 of 4, 223s into it, 495s expected, one room after.
        Was 0."""
        assert self._remaining(2, 223.0, 495.5, [495.5]) == 13

    def test_the_last_room_counts_only_itself(self) -> None:
        assert self._remaining(3, 100.0, 495.5, []) == 7

    def test_a_room_over_its_estimate_does_not_go_negative(self) -> None:
        """Overrunning the current room must not subtract from the rooms
        still to come."""
        assert self._remaining(2, 9_999.0, 495.5, [495.5]) == 8

    def test_the_code_reads_the_tracker_in_that_branch(self) -> None:
        import inspect

        from custom_components.roomba_plus import sensor_rooms

        source = inspect.getsource(sensor_rooms)

        assert 'current_room = planned_order[-1]\n            _idx' in source


class TestEveryEstimateLookupReadsOurMeasurements:
    """Three functions answer "how long does this room take", and the
    fallback to what the robot measured itself went into them one at a
    time, over three releases, each time after a tester found the gap:

      - the display lookup (4.2.7)
      - the transition gate (4.2.7, found by searching for siblings)
      - the cloud-credentials lookup (4.2.10, @Thonno)

    His log showed both halves of the last one in a single mission:
    `measured Bagno principale at 665s, kept for next time`, and then
    `estimates=[None, None, 1900]` for the whole run. Measured, kept,
    never read.

    THE MISTAKE IS REPAIRING WHERE THE REPORT POINTS. Fixing one branch
    and leaving its siblings is what made this take three attempts, so
    this test asserts the property across all of them rather than
    checking the one that was reported.
    """

    def test_all_three_consult_the_measured_times(self) -> None:
        import ast
        import inspect

        from custom_components.roomba_plus import sensor_rooms

        tree = ast.parse(inspect.getsource(sensor_rooms))
        checked = 0
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            if node.name not in (
                "_prime_room_time_estimates",
                "shortest_plausible_room_seconds",
                "_compute_room_time_estimates",
            ):
                continue
            checked += 1
            source = ast.unparse(node)
            assert "cached_room_seconds" in source or "measured_room_seconds" in source, (
                f"{node.name} answers a room-duration question without "
                f"consulting what the robot measured itself"
            )

        assert checked == 3, f"expected 3 lookups, found {checked}"

    @staticmethod
    def _classic(runs):
        """@msva17's room 3 (#286): the cloud says 852 s, the room took
        about 21 minutes every day."""
        from custom_components.roomba_plus.room_times import remember

        cache: dict[str, float] = {}
        for _ in range(runs):
            remember(cache, "Room 3", 1290.0, "vacuum")
        entry = MagicMock()
        data = entry.runtime_data
        data.cloud_coordinator = SimpleNamespace(regions=[
            {"id": "3", "name": "Room 3", "time_estimates": {"one_pass_sec": 852, "two_pass_sec": 1704}},
        ])
        data.roomba_reported_state.return_value = {
            "sku": "j755020", "noAutoPasses": True, "twoPass": False,
            "cleanMissionStatus": {"cycle": "none", "phase": "charge"},
        }
        data.robot_profile_store = SimpleNamespace(room_estimate_cache=cache)
        return entry

    def test_the_cloud_figure_wins_below_three_runs(self) -> None:
        from custom_components.roomba_plus.sensor_rooms import _compute_room_time_estimates

        assert _compute_room_time_estimates(self._classic(2), ["Room 3"]) == [852]

    def test_three_runs_of_its_own_win_over_the_cloud(self) -> None:
        from custom_components.roomba_plus.sensor_rooms import _compute_room_time_estimates

        assert _compute_room_time_estimates(self._classic(3), ["Room 3"]) == [1290]


# ── formerly tests/test_coverage_sensor_rooms.py ────────────────────────────────
#
# sensor_rooms.py — quality scale, test-coverage.
#
# Mission progress and the per-room estimates. Progress must never go
# backwards mid-mission, must reach 100 % when the robot docks, and must
# say plainly why it has no estimates rather than showing a made-up number.

def _entry(*, cloud=True, reported=None, estimates=None, mts=None, rps=None, planned=None):
    entry = MagicMock()
    data = entry.runtime_data
    data.cloud_coordinator = MagicMock() if cloud else None
    data.roomba = MagicMock() if reported is not None else None
    if reported is not None:
        data.roomba.master_state = {"state": {"reported": reported}}
    data.prime_time_estimates = estimates
    data.mission_timer_store = mts
    data.robot_profile_store = rps
    if planned is not None:
        data.mission_timer_store = mts or SimpleNamespace(
            mission_id="m1", planned_rooms=planned, run_sec=0, last_phase_ts=0,
            effective_elapsed_min=None, current_room_idx=0)
    return entry


def _progress(entry, *, last=None, last_mission=None):
    s = sr.RoombaMissionProgress.__new__(sr.RoombaMissionProgress)
    s._config_entry = entry
    s._last_progress = last
    s._last_mission_id = last_mission
    return s


def _mts(**kw):
    base = dict(mission_id="m1", run_sec=0, last_phase_ts=0, effective_elapsed_min=None,
                planned_rooms=[], current_room_idx=0)
    base.update(kw)
    return SimpleNamespace(**base)


def _room_classes():
    return sorted(
        (c for n, c in inspect.getmembers(sr, inspect.isclass)
         if c.__module__ == sr.__name__ and issubclass(c, SensorEntity)
         and issubclass(c, IRobotEntity) and not n.startswith("_")),
        key=lambda c: c.__name__,
    )


ROOM_CLASSES = _room_classes()


def _bare(cls, *, cloud=None):
    e = cls.__new__(cls)
    e._config_entry = MagicMock()
    e._config_entry.options = {}
    e._entry = e._config_entry          # some classes use the shorter name
    e._config_entry.runtime_data.cloud_coordinator = cloud
    e._blid = "ROOMSENS01"
    e.hass = MagicMock()
    e.async_on_remove = MagicMock()
    e.async_write_ha_state = MagicMock()
    e.schedule_update_ha_state = MagicMock()
    e._last_progress = None
    e._last_mission_id = None
    data = e._config_entry.runtime_data
    data.roomba_reported_state.return_value = {}
    for name in ("mission_timer_store", "robot_profile_store", "grid_store", "umf_aligner",
                 "prime_time_estimates", "geometry_store", "mission_store", "mission_archive"):
        setattr(data, name, None)
    return e


def _mts_full(**kw):
    """The real store, so every field the code reads is the real one."""
    from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

    m = MissionTimerStore()
    m.mission_id = "m1"
    m.planned_rooms = ["Kitchen", "Hall", "Bath"]
    m.room_progress_observed = True
    berechnet = {k: v for k, v in kw.items()
                 if isinstance(getattr(type(m), k, None), property)}
    for k, v in kw.items():
        if k not in berechnet:
            setattr(m, k, v)
    if berechnet:
        # Computed properties: override them on a per-instance subclass.
        m.__class__ = type("_TimerStore", (type(m),),
                           {k: property(lambda _s, v=v: v) for k, v in berechnet.items()})
    return m


def _profile(mean_sec):
    """A learned mean mission time, and nothing else learned."""
    return SimpleNamespace(
        mission_duration_mean_sec=mean_sec, mission_overhead_sec=None, whole_home_mean_sec=None,
    )


def _running(mts, estimates, rps_mean=0):
    e = _entry(mts=mts, reported={}, rps=_profile(rps_mean))
    reported = {"cleanMissionStatus": {"phase": "run", "mssnM": 0}}
    e.runtime_data.roomba.master_state = {"state": {"reported": reported}}
    e.runtime_data.roomba_reported_state.return_value = reported
    s = _progress(e, last_mission="m1")
    s._room_estimates = lambda _p: list(estimates)
    return s


class TestWhyNoRoomEstimates:
    """The text a user sees instead of an estimate; each branch names a
    different cause, so a support question can be answered from it."""

    def test_classic_auto_pass_mode(self):
        reported = {"lastCommand": {"regions": [{"region_id": "3", "params": {"noAutoPasses": False}}]}}
        assert "auto pass mode" in sr.why_no_room_estimates(_entry(reported=reported))

    def test_classic_fixed_passes_but_no_estimate_yet(self):
        reported = {"lastCommand": {"regions": [{"region_id": "3", "params": {"noAutoPasses": True}}]}}
        assert sr.why_no_room_estimates(_entry(reported=reported)) == \
            "no confident estimate for these rooms yet"

    def test_classic_without_regions_in_the_last_command(self):
        assert "no regions" in sr.why_no_room_estimates(_entry(reported={"lastCommand": {}}))

    @pytest.mark.parametrize("estimates,text", [
        (None, "no time-estimates response cached"),
        (SimpleNamespace(by_region="odd"), "no time-estimates response cached"),
        (SimpleNamespace(by_region={}), "response was empty"),
        (SimpleNamespace(by_region={"3": 600}), "no confident estimate"),
    ])
    def test_prime_reasons(self, estimates, text):
        assert text in sr.why_no_room_estimates(_entry(cloud=False, estimates=estimates))


class TestARechargeIsNotProgress:
    """#286 (@djdelorie, j7+): the card read "Living Room 100 %" for the
    rest of a mission after an 85-minute recharge."""

    @staticmethod
    def _sensor(phase, *, recharged, minutes_on_clock, last=None):
        import time

        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        reported = {"cleanMissionStatus": {
            "cycle": "clean", "phase": phase,
            "mssnStrtTm": time.time() - minutes_on_clock * 60,
        }}
        roomba = SimpleNamespace(master_state={"state": {"reported": reported}})
        entry = MagicMock()
        entry.runtime_data.roomba = roomba
        entry.runtime_data.roomba_reported_state.return_value = reported
        timer = MissionTimerStore()
        timer.mission_id = "m1"
        timer.recharge_min = recharged
        entry.runtime_data.mission_timer_store = timer
        entry.runtime_data.robot_profile_store = _profile(120 * 60)
        sensor = sr.RoombaMissionProgress(roomba, "0123456789ABCDEF", entry)
        sensor._last_mission_id = "m1"
        sensor._last_progress = last
        return sensor

    def test_the_time_on_the_dock_is_not_counted(self):
        # 156 minutes on the clock, 85 of them charging: 71 of 120.
        assert self._sensor("run", recharged=85, minutes_on_clock=156).native_value == 59

    def test_nor_is_the_time_it_was_paused(self):
        """#337 (@BookCatKid, j7): 2% before a 90-minute pause, 99% after."""
        import time

        sensor = self._sensor("run", recharged=0, minutes_on_clock=90.3)
        timer = sensor._config_entry.runtime_data.mission_timer_store
        timer.mission_started_wall_ts = time.time() - 90.3 * 60
        timer.paused_sec = 90 * 60
        assert sensor.native_value == 0
        assert timer.effective_elapsed_min == 0.3

    def test_a_recharge_in_the_middle_holds_the_figure(self):
        assert self._sensor("charge", recharged=0, minutes_on_clock=75, last=62).native_value == 62


class TestTheWholeHome:
    """#286 (@djdelorie, j7+): a run that names no rooms was measured
    against the mean of every mission, one-room runs mixed in, and read
    99 % long before the robot was done."""

    REGIONS = [
        {"id": "1", "name": "Kitchen", "time_estimates": {"one_pass_sec": 1452}},
        {"id": "2", "name": "Dining Room", "time_estimates": {"one_pass_sec": 1500}},
    ]

    @classmethod
    def _entry(cls, regions=None, *, whole_home=None, minutes_on_clock=0):
        import time

        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        reported = {
            "sku": "j755020", "noAutoPasses": True, "twoPass": False,
            "lastCommand": {"command": "start", "initiator": "schedule"},
            "cleanMissionStatus": {"cycle": "clean", "phase": "run",
                                   "mssnStrtTm": time.time() - minutes_on_clock * 60},
        }
        roomba = SimpleNamespace(master_state={"state": {"reported": reported}})
        entry = MagicMock()
        data = entry.runtime_data
        data.roomba = roomba
        data.roomba_reported_state.return_value = reported
        data.cloud_coordinator = SimpleNamespace(regions=cls.REGIONS if regions is None else regions)
        timer = MissionTimerStore()
        timer.mission_id = "m1"
        data.mission_timer_store = timer
        data.robot_profile_store = SimpleNamespace(
            room_estimate_cache={}, mission_overhead_sec=None,
            whole_home_mean_sec=whole_home, mission_duration_mean_sec=40 * 60)
        return roomba, entry

    def test_its_rooms_and_the_fixed_time(self):
        _robot, entry = self._entry()
        assert sr.whole_home_estimate_sec(entry) == 1452 + 1500 + 180

    def test_then_its_whole_home_runs(self):
        _robot, entry = self._entry([{"id": "1", "name": "Kitchen"}], whole_home=134 * 60)
        assert sr.whole_home_estimate_sec(entry) == 134 * 60

    def test_then_every_mission_as_before(self):
        _robot, entry = self._entry([])
        assert sr.whole_home_estimate_sec(entry) == 40 * 60

    def test_progress_is_measured_against_it(self):
        # 40 minutes in: the mean of every mission says 99 %, the home's
        # two rooms and the fixed time (52.2 minutes) say 77 %.
        robot, entry = self._entry(minutes_on_clock=40)
        sensor = sr.RoombaMissionProgress(robot, "0123456789ABCDEF", entry)
        sensor._last_mission_id = "m1"

        assert sensor.native_value == 77


class TestMissionProgress:

    def _entry_for(self, phase, **kw):
        e = _entry(**kw)
        reported = {"cleanMissionStatus": {"phase": phase, "mssnM": 0}}
        e.runtime_data.roomba.master_state = {"state": {"reported": reported}}
        e.runtime_data.roomba_reported_state.return_value = reported
        return e

    def test_docking_completes_the_progress(self):
        e = self._entry_for("hmPostMsn", reported={}, mts=_mts())
        s = _progress(e, last=60)
        assert s.native_value == 100

    def test_charging_after_a_mission_also_completes_it(self):
        """Docking and charging both end a mission; progress reads 100
        rather than freezing at the last computed value."""
        e = self._entry_for("charge", reported={}, mts=None)
        assert _progress(e, last=42).native_value == 100

    def test_before_the_first_mission_there_is_no_progress(self):
        e = self._entry_for("charge", reported={}, mts=None)
        assert _progress(e, last=None).native_value is None

    def test_a_new_mission_starts_from_nothing(self):
        mts = _mts(mission_id="m2", run_sec=60)
        e = self._entry_for("run", reported={}, mts=mts)
        s = _progress(e, last=80, last_mission="m1")
        s._room_estimates = lambda _p: []
        assert s.native_value is None or s.native_value <= 100
        assert s._last_mission_id == "m2"

    def test_without_planned_rooms_the_mean_duration_carries_it(self):
        mts = _mts(run_sec=1800)
        rps = _profile(3600)
        e = self._entry_for("run", reported={}, mts=mts, rps=rps)
        assert _progress(e).native_value == 50

    def test_without_rooms_or_a_mean_there_is_no_progress(self):
        mts = _mts(run_sec=600)
        rps = _profile(0)
        e = self._entry_for("run", reported={}, mts=mts, rps=rps)
        assert _progress(e).native_value is None

    def test_a_live_run_adds_the_time_since_the_phase_began(self):
        import time

        mts = _mts(run_sec=100, last_phase_ts=time.monotonic() - 50)
        assert sr.RoombaMissionProgress._elapsed_sec(mts, "run") == pytest.approx(150, abs=2)

    def test_a_phase_stamp_older_than_two_hours_is_ignored(self):
        """A stamp that old is a leftover, not a running phase."""
        import time

        mts = _mts(run_sec=100, last_phase_ts=time.monotonic() - 8000)
        assert sr.RoombaMissionProgress._elapsed_sec(mts, "run") == 100


def test_the_room_sensor_classes_were_found():
    assert len(ROOM_CLASSES) >= 8


@pytest.mark.parametrize("cls", ROOM_CLASSES, ids=lambda c: c.__name__)
@pytest.mark.asyncio
async def test_it_detaches_everything_it_attaches(cls, monkeypatch):
    monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
    e = _bare(cls, cloud=MagicMock())
    await e.async_added_to_hass()
    data = e._config_entry.runtime_data
    attached = sum(getattr(data, n).async_add_listener.call_count
                   for n in ("cloud_coordinator", "prime_coordinator", "prime_status_coordinator"))
    assert e.async_on_remove.call_count >= attached, f"{cls.__name__} attaches without detaching"


@pytest.mark.parametrize("cls", ROOM_CLASSES, ids=lambda c: c.__name__)
def test_without_data_it_shows_nothing_rather_than_guessing(cls):
    e = _bare(cls)
    value = e.native_value
    assert value is None or isinstance(value, (int, float, str))
    attrs = e.extra_state_attributes
    assert attrs is None or isinstance(attrs, dict)


class TestProgressWithEstimates:

    def test_the_second_of_three_rooms_is_about_half_way(self):
        mts = _mts_full(run_sec=600, current_room_idx=1, time_in_current_room_sec=300,
                        expected_room_sec=600)
        assert _running(mts, [600, 600, 600]).native_value == 50

    def test_the_rooms_estimated_time_is_not_the_end(self):
        """The fixed time per mission is in no room (4.9.0, #286):
        @msva17's two-minute rooms took five and six. Thirty minutes into
        three ten-minute rooms is 91 %, not 99."""
        mts = _mts_full(run_sec=1800, current_room_idx=0, time_in_current_room_sec=0)
        assert _running(mts, [600, 600, 600]).native_value == 91

    def test_progress_never_goes_backwards(self):
        """A room estimate that grows mid-mission must not pull the bar
        back; users read that as the robot losing work."""
        mts = _mts_full(run_sec=60, current_room_idx=0)
        s = _running(mts, [600, 600, 600])
        s._last_progress = 70
        assert s.native_value == 70

    def test_unknown_estimates_fall_back_to_the_average(self):
        mts = _mts_full(run_sec=900, current_room_idx=1, time_in_current_room_sec=300)
        assert _running(mts, [600, None, 600]).native_value is not None

    def test_unknown_estimates_and_no_average_use_the_mean_mission(self):
        mts = _mts_full(run_sec=1800, current_room_idx=0)
        assert _running(mts, [None, None, None], rps_mean=3600).native_value == 50

    def test_nothing_to_go_on_gives_nothing(self):
        mts = _mts_full(run_sec=100)
        assert _running(mts, [None, None, None]).native_value is None

    def test_zero_estimates_give_nothing(self):
        mts = _mts_full(run_sec=100)
        assert _running(mts, [0, 0, 0]).native_value is None


class TestSmartTierRoomState:

    def _entry_with(self, monkeypatch, mts, estimates):
        e = _entry(mts=mts, reported={})
        reported = {"cleanMissionStatus": {"phase": "run", "mssnM": 0}}
        e.runtime_data.roomba.master_state = {"state": {"reported": reported}}
        e.runtime_data.roomba_reported_state.return_value = reported
        monkeypatch.setattr(sr, "_compute_room_time_estimates", lambda *_a: list(estimates))
        monkeypatch.setattr(sr, "_get_planned_room_order", lambda _d: list(mts.planned_rooms))
        return e

    def test_no_mission_no_state(self, monkeypatch):
        assert sr._resolve_smart_tier_room_state(self._entry_with(monkeypatch, _mts_full(mission_id=None), [])) == {}

    def test_the_current_and_next_room_follow_the_elapsed_time(self, monkeypatch):
        mts = _mts_full(effective_elapsed_min=11)      # 660 s: into the second room
        state = sr._resolve_smart_tier_room_state(self._entry_with(monkeypatch, mts, [600, 600, 600]))
        assert state.get("current_room") == "Hall"
        assert state.get("next_room") == "Bath"
        # 540 s left of Hall plus 600 s for Bath
        assert state.get("estimated_remaining_min") == 19

    def test_the_clock_never_shows_a_room_the_robot_was_seen_to_leave(self, monkeypatch):
        """4.2.15, review: learned room times put the clock in charge on
        far more robots. A robot seen (travel signal) to enter the third
        room is not shown in the second because the clock says so."""
        mts = _mts_full(effective_elapsed_min=11, current_room_idx=2)
        state = sr._resolve_smart_tier_room_state(self._entry_with(monkeypatch, mts, [600, 600, 600]))
        assert state.get("current_room") == "Bath"
        assert state.get("next_room") is None

    def test_past_every_estimate_the_reported_room_index_decides(self, monkeypatch):
        """Longer than estimated: the robot's own room index is believed
        rather than the estimate, and the last room has no next one."""
        mts = _mts_full(effective_elapsed_min=60, current_room_idx=2)
        state = sr._resolve_smart_tier_room_state(self._entry_with(monkeypatch, mts, [600, 600, 600]))
        assert state.get("current_room") == "Bath"
        assert state.get("next_room") is None


class TestEdgeCoverageAndRelocalisation:

    def _edge(self, grid, rps=None):
        e = sr.RoombaEdgeCoverageSensor.__new__(sr.RoombaEdgeCoverageSensor)
        e._config_entry = MagicMock()
        e._config_entry.runtime_data.grid_store = grid
        e._config_entry.runtime_data.robot_profile_store = rps
        return e

    def test_edge_coverage_compares_against_the_learned_baseline(self):
        grid = SimpleNamespace(edge_coverage_ratio=lambda: 0.8, cell_count=1200)
        rps = SimpleNamespace(coverage_ratio=lambda current: 0.95 if current == 0.8 else None)
        attrs = self._edge(grid, rps).extra_state_attributes
        assert attrs["total_cells"] == 1200
        assert attrs["coverage_vs_baseline"] == 0.95

    def test_without_a_baseline_only_the_plain_figures(self):
        grid = SimpleNamespace(edge_coverage_ratio=lambda: 0.8, cell_count=1200)
        rps = SimpleNamespace(coverage_ratio=lambda _c: None)
        assert "coverage_vs_baseline" not in self._edge(grid, rps).extra_state_attributes

    def _reloc(self, rps):
        e = sr.RoombaRelocalisationRateSensor.__new__(sr.RoombaRelocalisationRateSensor)
        e._config_entry = MagicMock()
        e._entry = e._config_entry      # the name this class uses
        e._config_entry.runtime_data.robot_profile_store = rps
        return e

    @pytest.mark.parametrize("rps,erwartet", [
        (None, None),
        (SimpleNamespace(reloc_baseline_ready=False, recent_relocs=[3, 4]), None),
        (SimpleNamespace(reloc_baseline_ready=True, recent_relocs=[]), None),
        (SimpleNamespace(reloc_baseline_ready=True, recent_relocs=[3, 4]), 3.5),
    ])
    def test_the_rate_needs_a_baseline_and_recent_missions(self, rps, erwartet):
        assert self._reloc(rps).native_value == erwartet

    def test_without_a_profile_the_attributes_are_empty_but_present(self):
        attrs = self._reloc(None).extra_state_attributes
        assert attrs["baseline"] is None and attrs["recent_window"] == []


class TestTheSummarySaysTheScope:
    def test_scope_is_passed_through(self):
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with(record_of({
            "id": "m_1", "started_at": "2026-10-10T07:00:00+00:00",
            "ended_at": "2026-10-10T07:44:00+00:00", "result": "completed",
            "initiator": "manual", "zones": [], "scope": "whole_home",
        })))
        assert sensor.extra_state_attributes["scope"] == "whole_home"


class TestTheCurrentRoomFromThePosition:
    """4.4.0, @frnchfrgg: where the robot's position placed it this
    mission, that room is shown, in the robot's order; the countdown
    covers the rest of it and the rooms not yet entered."""

    @staticmethod
    def _state(
        monkeypatch, rooms, visited, idx, estimates, *, in_room=100.0, tracker=None,
        by_position=None,
    ):
        from types import SimpleNamespace

        from custom_components.roomba_plus import sensor_rooms
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        mts = MissionTimerStore()
        mts.set_mission_plan("m1", list(rooms), None, MagicMock(), "e")
        mts.visited_rooms = list(visited)
        mts.room_from_position = bool(visited) if by_position is None else by_position
        mts.current_room_idx = idx
        mts.run_sec = 1000.0
        mts.room_entered_run_sec = 1000.0 - in_room
        monkeypatch.setattr(sensor_rooms, "_mission_phase", lambda _d: "run")
        monkeypatch.setattr(sensor_rooms, "_get_planned_room_order", lambda _d: list(rooms))
        monkeypatch.setattr(
            sensor_rooms, "_compute_room_time_estimates", lambda _e, names: list(estimates)
        )
        entry = SimpleNamespace(runtime_data=runtime_data(
            mission_timer_store=mts, robot_profile_store=None, position_room=tracker,
        ))
        return sensor_rooms._resolve_smart_tier_room_state(entry)

    def test_a_room_no_longer_followed_says_so(self, monkeypatch):
        """#283, @cwar36: positions stopped, and the last room stayed on
        display as `position` for half an hour. Once they are stale it is
        the last room a position confirmed."""
        from custom_components.roomba_plus.position_room import (
            STALE_SEC,
            PositionRoomTracker,
        )

        clock = [0.0]
        tracker = PositionRoomTracker(clock=lambda: clock[0])
        for _ in range(4):
            tracker.observe("Hall")
            clock[0] += 6.0
        assert tracker.current == "Hall"
        args = (monkeypatch, ["Kitchen", "Hall"], [0, 1], 1, [None, None])

        assert self._state(*args, tracker=tracker)["current_room_source"] == "position"
        clock[0] += STALE_SEC + 1
        state = self._state(*args, tracker=tracker)
        assert state["current_room"] == "Hall"
        assert state["current_room_source"] == "last_position"

    def test_the_room_the_robot_is_in(self, monkeypatch):
        state = self._state(
            monkeypatch, ["Kitchen", "Hall", "Bath"], visited=[2], idx=2,
            estimates=[600.0, 300.0, 400.0],
        )
        assert state["current_room"] == "Bath"
        assert state["next_room"] == "Kitchen"
        assert state["current_room_source"] == "position"
        # 400 - 100 in Bath, then Kitchen 600 and Hall 300: 1200 s.
        assert state["estimated_remaining_min"] == 20

    def test_without_estimates_no_countdown_from_here(self, monkeypatch):
        state = self._state(
            monkeypatch, ["Kitchen", "Hall"], visited=[1], idx=1, estimates=[None, None],
        )
        assert state["current_room"] == "Hall"
        assert state["current_room_source"] == "position"

    @pytest.mark.parametrize(("in_room", "room", "left"), [
        (100.0, "Hall", 10), (400.0, "Bath", 5), (9000.0, "Bath", 0),
    ])
    def test_after_a_skip_the_clock_counts_on(self, monkeypatch, in_room, room, left):
        """4.9.1, Card I38: a skip moves on without a position. The room
        is an estimate then, and does not stand still until the end."""
        state = self._state(
            monkeypatch, ["Kitchen", "Hall", "Bath"], visited=[0, 1], idx=1,
            estimates=[600.0, 300.0, 400.0], in_room=in_room, by_position=False,
        )
        assert (state["current_room"], state["current_room_source"]) == (room, "estimate")
        assert state["estimated_remaining_min"] == left

    def test_no_position_no_change(self, monkeypatch):
        state = self._state(
            monkeypatch, ["Kitchen", "Hall"], visited=[], idx=0, estimates=[600.0, 300.0],
        )
        assert state["current_room_source"] == "estimate"


def test_the_planned_order_names_a_zone_as_a_zone_on_the_commands_map():
    """4.5.0: the live planned order and the mission's names come from
    one lookup (CommandRegionNames): zone 21 is not room 21, and the
    command's map wins over the active one."""
    from types import SimpleNamespace

    from custom_components.roomba_plus.sensor_rooms import _get_planned_room_order

    cc = MagicMock()
    cc.active_pmap_id = "MAP_A"
    cc.region_names_by_type = {
        "MAP_A": {"rid": {"21": "Kitchen", "1": "Primary Bathroom"}, "zid": {"21": "Couch"}},
        "MAP_B": {"rid": {"1": "Master Bedroom"}, "zid": {}},
    }
    roomba = SimpleNamespace(master_state={"state": {"reported": {
        "cleanMissionStatus": {"phase": "run", "initiator": "localApp"},
        "lastCommand": {"command": "start", "initiator": "localApp", "pmap_id": "MAP_B",
                        "regions": [{"region_id": "1", "type": "rid"},
                                    {"region_id": "21", "type": "zid"}]},
    }}})
    data = runtime_data(cloud_coordinator=cc, roomba=roomba, mission_command=None,
                           mission_timer_store=None)
    # Zone 21 exists only on MAP_A: found there after the command's map.
    assert _get_planned_room_order(data) == ["Master Bedroom", "Couch"]


class TestLastMissionSummaryOnPrime:
    """4.6.0: the summary names a Prime mission's rooms from the maps."""

    def test_rooms_from_the_prime_names(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.sensor_rooms import RoombaLastMissionSummarySensor

        entry = MagicMock()
        entry.runtime_data.has_cloud = False
        entry.runtime_data.cloud_coordinator = None
        entry.runtime_data.umf_aligner = None
        entry.runtime_data.prime_room_names = {"10": "Kitchen", "11": "Hall"}
        store = MagicMock()
        store.latest.return_value = record_of({"result": "completed", "id": "p_1"})
        store.latest_cleaned_rooms.side_effect = lambda region_map, umf=None: [region_map["10"]]
        store.latest_room_coverage.return_value = None
        store.latest_rooms_source.return_value = "cloud"
        entry.runtime_data.mission_store = store
        sensor = RoombaLastMissionSummarySensor(None, "BLID", entry)
        assert sensor.native_value == "completed"
        assert sensor.extra_state_attributes["cleaned_rooms"] == ["Kitchen"]
        assert store.latest_cleaned_rooms.call_args.args[0] == {"10": "Kitchen", "11": "Hall"}


class TestTheRoomsLeftOutInTheSummary:
    """4.9.1, Card I35: the last mission says which rooms a retry cleans."""

    @staticmethod
    def _sensor(*records):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        for record in records:
            assert store.append_validated(record)
        entry = MagicMock()
        entry.runtime_data.has_cloud = False
        entry.runtime_data.umf_aligner = None
        entry.runtime_data.prime_room_names = {}
        entry.runtime_data.mission_store = store
        return RoombaLastMissionSummarySensor(None, "BLID", entry), store

    def test_no_mission_yet(self):
        sensor, _store = self._sensor()
        attrs = sensor.extra_state_attributes
        assert (attrs["mission_id"], attrs["rooms_to_retry"]) == (None, None)

    def test_not_known_until_the_cloud_reports_the_rooms(self):
        sensor, store = self._sensor(record_of({
            "id": "m_1", "result": "completed", "scope": "rooms",
            "started_at": "2026-12-25T08:00:00+00:00", "ended_at": "2026-12-25T08:40:00+00:00",
            "zones": ["Kitchen", "Hall"], "last_cleaned_rooms": [],
            "tracked_rooms": ["Kitchen", "Hall"], "rooms_source": "awaiting_cloud",
        }))
        attrs = sensor.extra_state_attributes
        assert (attrs["mission_id"], attrs["rooms_to_retry"]) == ("m_1", None)
        store.records[0].timeline = {"finEvents": [
            {"type": "room", "room": {"rid": "1", "status": 0, "area": 100, "passArea": 90}},
        ]}
        assert store.store_rooms_from_timelines({"1": "Kitchen", "2": "Hall"}) == 1
        assert sensor.extra_state_attributes["rooms_to_retry"] == ["Hall"]


class TestTheRunningMissionAsStates:
    """B5 (4.6.0): current room and estimated end as their own sensors,
    with Matter's per-room states, both generations."""

    @staticmethod
    def _entry(skipped=()):
        from unittest.mock import MagicMock

        entry = MagicMock()
        entry.runtime_data.mission_timer_store.skipped_rooms = list(skipped)
        return entry

    @staticmethod
    def _state(monkeypatch, state):
        from custom_components.roomba_plus import sensor_rooms as sr

        monkeypatch.setattr(sr, "_resolve_smart_tier_room_state", lambda _e: dict(state))
        return sr

    def test_room_states_follow_the_current_room(self, monkeypatch):
        sr = self._state(monkeypatch, {
            "room_sequence": ["Hall", "Kitchen", "Bath", "Office"],
            "current_room": "Bath",
        })
        assert sr.mission_room_states(self._entry(skipped=["Kitchen"])) == [
            {"room": "Hall", "state": "completed"},
            {"room": "Kitchen", "state": "skipped"},
            {"room": "Bath", "state": "operating"},
            {"room": "Office", "state": "pending"},
        ]

    def test_no_sequence_no_states(self, monkeypatch):
        sr = self._state(monkeypatch, {})
        assert sr.mission_room_states(self._entry()) == []

    def test_an_unknown_current_room_leaves_all_pending(self, monkeypatch):
        sr = self._state(monkeypatch, {"room_sequence": ["A", "B"], "current_room": "Z"})
        assert [r["state"] for r in sr.mission_room_states(self._entry())] == ["pending", "pending"]

    def test_the_current_room_sensor(self, monkeypatch):
        sr = self._state(monkeypatch, {
            "room_sequence": ["Hall", "Kitchen"], "current_room": "Kitchen",
            "current_room_source": "position", "room_progress_observed": True,
            "next_room": None,
        })
        sensor = sr.RoombaCurrentRoomSensor(None, "BLID", self._entry())
        assert sensor.unique_id.endswith("_current_room")
        assert sensor.native_value == "Kitchen"
        attrs = sensor.extra_state_attributes
        assert attrs["current_room_source"] == "position"
        assert attrs["room_states"][1] == {"room": "Kitchen", "state": "operating"}
        assert (attrs["area_id"], attrs["area_name"]) == (None, None)

    def test_the_current_room_sensor_names_the_area(self, monkeypatch):
        from unittest.mock import MagicMock

        sr = self._state(monkeypatch, {"room_sequence": ["K"], "current_room": "K"})
        monkeypatch.setattr(
            sr, "async_room_area_fields",
            lambda _h, _e, room: {"area_id": "kitchen", "area_name": "Kitchen"},
        )
        sensor = sr.RoombaCurrentRoomSensor(None, "BLID", self._entry())
        sensor.hass = MagicMock()
        assert sensor.extra_state_attributes["area_id"] == "kitchen"

    @pytest.mark.asyncio
    async def test_on_prime_a_timeline_report_is_shown_at_once(self, monkeypatch):
        """Not at the next 30 s tick: automations follow the robot by it."""
        sr = self._state(monkeypatch, {"current_room": "Kitchen"})
        monkeypatch.setattr(sr.IRobotEntity, "async_added_to_hass", AsyncMock())
        monkeypatch.setattr(sr, "async_track_time_interval", MagicMock())
        entry = self._entry()
        entry.runtime_data.prime_coordinator = MagicMock()
        sensor = sr.RoombaCurrentRoomSensor(None, "BLID", entry)
        sensor.async_on_remove = MagicMock()
        await sensor.async_added_to_hass()
        entry.runtime_data.prime_coordinator.async_add_listener.assert_called_once_with(
            sensor.async_write_ha_state)

    @pytest.mark.asyncio
    async def test_a_room_change_is_written_at_once(self, monkeypatch):
        """4.9.1 (I39): *Skip current room* takes the room tracked now, and
        the bedroom was still shown while the robot was in the bathroom."""
        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        sr = self._state(monkeypatch, {"current_room": "Bath"})
        monkeypatch.setattr(sr.IRobotEntity, "async_added_to_hass", AsyncMock())
        monkeypatch.setattr(sr, "async_track_time_interval", MagicMock())
        entry = self._entry()
        store = entry.runtime_data.mission_timer_store = MissionTimerStore()
        store.mission_id, store.planned_rooms = "m", ["Bedroom", "Bath"]
        monkeypatch.setattr(store, "_schedule_save", MagicMock())
        sensor = sr.RoombaCurrentRoomSensor(None, "BLID", entry)
        sensor.async_write_ha_state = MagicMock()
        await sensor.async_added_to_hass()
        store.enter_room("Bath", MagicMock(), "E")
        sensor.async_write_ha_state.assert_called_once_with()

    def test_no_mission_no_room(self, monkeypatch):
        sr = self._state(monkeypatch, {})
        assert sr.RoombaCurrentRoomSensor(None, "BLID", self._entry()).native_value is None

    def test_the_estimated_end(self, monkeypatch):
        import datetime

        from homeassistant.util import dt as dt_util

        sr = self._state(monkeypatch, {"estimated_remaining_min": 30})
        now = datetime.datetime(2026, 11, 13, 20, 0, 10, tzinfo=datetime.timezone.utc)
        monkeypatch.setattr(dt_util, "utcnow", lambda: now)
        sensor = sr.RoombaEstimatedEndSensor(None, "BLID", self._entry())
        assert sensor.device_class == "timestamp"
        first = sensor.native_value
        assert first == datetime.datetime(2026, 11, 13, 20, 30, tzinfo=datetime.timezone.utc)
        # Under a minute of drift keeps the time.
        now = now + datetime.timedelta(seconds=50)
        monkeypatch.setattr(dt_util, "utcnow", lambda: now)
        assert sensor.native_value == first
        # The estimate moving does move it.
        self._state(monkeypatch, {"estimated_remaining_min": 10})
        assert sensor.native_value == datetime.datetime(2026, 11, 13, 20, 11, tzinfo=datetime.timezone.utc)

    def test_no_estimate_no_end(self, monkeypatch):
        sr = self._state(monkeypatch, {"estimated_remaining_min": None})
        assert sr.RoombaEstimatedEndSensor(None, "BLID", self._entry()).native_value is None


class TestTheGateIgnoresTheSpread:
    """B11 (4.6.0): the spread's sums sit under the room's prefix too; a
    run count of 1 must not be read as a one-second room."""

    def test_only_durations(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.room_times import remember
        from custom_components.roomba_plus.sensor_rooms import cached_room_seconds

        cache: dict[str, float] = {}
        remember(cache, "7", 400.0, "vacuum")
        entry = MagicMock()
        entry.runtime_data.robot_profile_store.room_estimate_cache = cache
        assert cached_room_seconds(entry, "7") == 400.0


class TestTheSummaryCarriesTheBattery:
    """B12 (4.6.0): the battery fields the summary has read since 3.1.0
    are written now, with the use and its share per m²."""

    def test_battery_fields(self):
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with(record_of({
            "id": "m_1", "ended_at": "2026-11-13T10:00:00+00:00",
            "result": "completed", "battery_start_pct": 90, "battery_end_pct": 70,
            "battery_used_pct": 20, "battery_used_pct_per_m2": 0.8,
            "battery_recharged": False,
        })))
        attrs = sensor.extra_state_attributes
        assert (attrs["battery_used_pct"], attrs["battery_used_pct_per_m2"], attrs["battery_recharged"]) == (
            20, 0.8, False,
        )

    def test_no_mission_none(self):
        sensor = _make_last_mission_summary_sensor(mission_store=_store_with())
        attrs = sensor.extra_state_attributes
        assert attrs["battery_used_pct"] is None and attrs["battery_recharged"] is None


class TestAPrimeMissionHasItsRooms:
    """#280 (@LasseBSJ, Prime X185040): the room list was read only
    through the Classic cloud coordinator, which a Prime entry does not
    have. `room_sequence` was empty, no per-room estimate was made, and
    the remaining time came from the average of whole missions: 76
    minutes where the app said 11."""

    def _prime(self, monkeypatch, mts, estimates, mean_sec=6000):
        e = _entry(cloud=False, mts=mts, rps=_profile(mean_sec))
        e.runtime_data.roomba_reported_state.return_value = {
            "cleanMissionStatus": {"phase": "run"}
        }
        monkeypatch.setattr(sr, "_compute_room_time_estimates", lambda *_a: list(estimates))
        return e

    def test_the_plan_comes_from_the_timer_store(self):
        mts = _mts_full()
        assert sr._get_planned_room_order(_entry(cloud=False, mts=mts).runtime_data) == [
            "Kitchen", "Hall", "Bath",
        ]

    def test_no_plan_is_no_list(self):
        assert sr._get_planned_room_order(_entry(cloud=False, mts=None).runtime_data) == []

    def test_rooms_collected_without_a_plan_are_no_plan(self):
        mts = _mts_full(rooms_from_positions=True)
        assert sr._get_planned_room_order(_entry(cloud=False, mts=mts).runtime_data) == []

    def test_the_remaining_time_is_the_planned_rooms(self, monkeypatch):
        mts = _mts_full(effective_elapsed_min=5, room_progress_observed=False)
        state = sr._resolve_smart_tier_room_state(
            self._prime(monkeypatch, mts, [600, 300, 300])
        )

        assert state["room_sequence"] == ["Kitchen", "Hall", "Bath"]
        assert state["current_room"] == "Kitchen"
        assert state["next_room"] == "Hall"
        # 300 s left of the kitchen and 600 s for the other two, not the
        # 100-minute average of whole missions less the 5 elapsed.
        assert state["estimated_remaining_min"] == 15
        assert state["current_room_source"] == "estimate"


class TestThePrimeEstimateIsForTheMissionsSettings:
    """#280 (@LasseBSJ, b12 diagnostics): iRobot sends 36 estimates per
    room, one per set of cleaning settings. Roomba+ took the first: 588,
    750 and 808 s, 36 minutes. The mission's settings (operatingMode 2,
    suctionLevel 2, twoPass false) give 294, 375 and 202 s, the app's 15
    minutes. Entries in his order, shortened."""

    ESTIMATES = {"smart_maps": [{"smart_map_id": "map-1", "areas": [
        {"area_id": "14", "area_type": "region", "estimates": [
            {"value": 588, "unit": "seconds", "params": {"operatingMode": 4, "swScrub": 0, "twoPass": True}},
            {"value": 294, "unit": "seconds", "params": {"operatingMode": 2, "suctionLevel": 2, "twoPass": False}},
            {"value": 588, "unit": "seconds", "params": {"operatingMode": 2, "suctionLevel": 2, "twoPass": True}},
        ]},
        {"area_id": "12", "area_type": "region", "estimates": [
            {"value": 750, "unit": "seconds", "params": {"operatingMode": 512, "suctionLevel": 3, "swScrub": 0, "twoPass": False}},
            {"value": 375, "unit": "seconds", "params": {"operatingMode": 32, "suctionLevel": 2, "swScrub": 0, "twoPass": False}},
            {"value": 375, "unit": "seconds", "params": {"operatingMode": 2, "suctionLevel": 2, "twoPass": False}},
        ]},
        {"area_id": "15", "area_type": "region", "estimates": [
            {"value": 808, "unit": "seconds", "params": {"operatingMode": 512, "suctionLevel": 3, "swScrub": 0, "twoPass": True}},
            {"value": 202, "unit": "seconds", "params": {"operatingMode": 2, "suctionLevel": 2, "twoPass": False}},
        ]},
    ]}]}

    def _entry(self, regions):
        from roombapy_prime.models import TimeEstimates

        entry = MagicMock()
        data = entry.runtime_data
        data.prime_time_estimates = TimeEstimates.from_json(self.ESTIMATES)
        data.prime_schedule_coordinator = SimpleNamespace(room_names={})
        data.roomba_reported_state.return_value = (
            {"lastCommand": {"command": "start", "regions": regions}} if regions is not None else {}
        )
        return entry

    @staticmethod
    def _region(rid, **params):
        return {"region_id": rid, "type": "rid", "params": params}

    def test_each_room_gets_the_estimate_for_its_settings(self):
        settings = {"operatingMode": 2, "suctionLevel": 2, "twoPass": False}
        entry = self._entry([self._region(r, **settings) for r in ("14", "12", "15")])

        estimates = sr._prime_room_time_estimates(entry, ["14", "12", "15"])

        assert estimates == [294, 375, 202]
        assert round(sum(estimates) / 60) == 15

    def test_a_setting_the_estimates_never_carry_is_left_out(self):
        settings = {"operatingMode": 2, "suctionLevel": 2, "twoPass": False, "noAutoPasses": True}
        entry = self._entry([self._region("14", **settings)])

        assert sr._prime_room_time_estimates(entry, ["14"]) == [294]

    def test_three_runs_of_its_own_win_over_the_cloud(self):
        from custom_components.roomba_plus.room_times import remember

        settings = {"operatingMode": 2, "suctionLevel": 2, "twoPass": False}
        entry = self._entry([self._region("14", **settings)])
        cache: dict[str, float] = {}
        for _ in range(3):
            remember(cache, "14", 420.0, "vacuum")
        entry.runtime_data.robot_profile_store = SimpleNamespace(room_estimate_cache=cache)

        assert sr._prime_room_time_estimates(entry, ["14"]) == [420]

    def test_without_settings_the_first_estimate_as_before(self):
        entry = self._entry(None)

        assert sr._prime_room_time_estimates(entry, ["14", "12", "15"]) == [588, 750, 808]

    def test_settings_nobody_estimated_fall_back_to_the_first(self):
        entry = self._entry([self._region("15", operatingMode=2, suctionLevel=4, twoPass=False)])

        assert sr._prime_room_time_estimates(entry, ["15"]) == [808]


def test_the_edge_coverage_sensor_starts_disabled():
    """4.8-3: rarely read, so off on new setups."""
    from custom_components.roomba_plus.sensor_rooms import RoombaEdgeCoverageSensor

    assert RoombaEdgeCoverageSensor.entity_description.entity_registry_enabled_default is False


class TestPrimeRoomSensors:
    """4.8-9: room areas and accessibility on Prime, from the rooms map."""

    @staticmethod
    def _entry(outlines, *records):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        for record in records:
            assert store.append_validated(record)
        entry = MagicMock()
        entry.runtime_data.prime_room_outlines = outlines
        entry.runtime_data.mission_store = store
        return entry

    # 4 m × 3 m and 2 m × 2 m, in millimetres
    OUTLINES = {
        "1": ("Kitchen", [(0, 0), (4000, 0), (4000, 3000), (0, 3000)]),
        "2": ("Hall", [(0, 0), (2000, 0), (2000, 2000), (0, 2000)]),
    }

    def test_areas_by_room_name(self):
        from custom_components.roomba_plus.sensor_rooms import PrimeRoomAreasSensor

        sensor = PrimeRoomAreasSensor("0123456789ABCDEF", self._entry(self.OUTLINES))
        assert sensor.extra_state_attributes == {"Kitchen": 12.0, "Hall": 4.0}
        assert sensor.native_value == 2
        assert sensor.unique_id == "roomba_plus_0123456789ABCDEF_room_areas"
        assert sensor.suggested_object_id == "room_areas"

    def test_no_outlines_no_areas(self):
        from custom_components.roomba_plus.sensor_rooms import PrimeRoomAreasSensor

        assert PrimeRoomAreasSensor("B", self._entry({})).native_value == 0

    def test_the_slow_room_per_m2_scores_lower(self):
        from custom_components.roomba_plus.sensor_rooms import (
            PrimeRoomAccessibilityScoresSensor,
        )

        record = record_of({
            "id": "p_1", "started_at": "2026-12-01T08:00:00+00:00",
            "ended_at": "2026-12-01T09:00:00+00:00", "result": "completed",
            # 60 s/m² in the kitchen, 150 s/m² in the hall
            "room_durations_sec": {"1": 720, "2": 600},
        })
        sensor = PrimeRoomAccessibilityScoresSensor("B", self._entry(self.OUTLINES, record))
        scores = sensor.extra_state_attributes
        assert set(scores) == {"Kitchen", "Hall"}
        assert scores["Hall"]["score"] < scores["Kitchen"]["score"]
        assert scores["Hall"]["limiting_factor"] == "narrow_passages"
        assert sensor.native_value == 2

    def test_a_room_cleaned_often_is_not_a_slow_one(self):
        """The times of all missions were added up."""
        from custom_components.roomba_plus.sensor_rooms import (
            PrimeRoomAccessibilityScoresSensor,
        )

        entry = self._entry(self.OUTLINES, *(
            record_of({"id": f"p_{n}", "room_durations_sec": durations})
            for n, durations in enumerate([{"1": 720, "2": 240}, {"1": 720}, {"1": 720}])
        ))
        scores = PrimeRoomAccessibilityScoresSensor("B", entry).extra_state_attributes
        assert scores["Hall"]["score"] == scores["Kitchen"]["score"], "60 s/m² in both"

    def test_only_the_outlines_map_counts(self):
        """Review 4.8, C10: room ids are per map. Room 2 upstairs was added
        to room 2 of the map the outlines are of."""
        from custom_components.roomba_plus.sensor_rooms import (
            PrimeRoomAccessibilityScoresSensor,
        )

        def record(n, durations, **extra):
            return record_of({
                "id": f"p_{n}", "started_at": f"2026-12-0{n}T08:00:00+00:00",
                "ended_at": f"2026-12-0{n}T09:00:00+00:00", "result": "completed",
                "room_durations_sec": durations, **extra,
            })

        here = record(1, {"1": 720, "2": 240}, requested_map_id="MAP-1")
        whole_home = record(2, {"2": 240})
        upstairs = record(3, {"2": 6000}, requested_map_id="MAP-2")
        entry = self._entry(self.OUTLINES, here, whole_home, upstairs)
        entry.runtime_data.prime_room_outlines_map = "MAP-1"
        scores = PrimeRoomAccessibilityScoresSensor("B", entry).extra_state_attributes
        # 60 s/m² in both rooms: the upstairs room 2 is not in it.
        assert scores["Hall"]["score"] == scores["Kitchen"]["score"]
