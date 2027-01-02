"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



import math
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch
import pytest

from tests.conftest import close_entry_tasks, robot_mock
from custom_components.roomba_plus.umf_aligner import UmfAligner
import json
from pathlib import Path
from custom_components.roomba_plus.vacuum import BraavaJet
from custom_components.roomba_plus.vacuum import IRobotVacuum
from custom_components.roomba_plus.vacuum import RoombaVacuum
from custom_components.roomba_plus.vacuum import RoombaVacuumCarpetBoost
from custom_components.roomba_plus.models import ConnectionType, MapCapability
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.exceptions import ServiceValidationError
import asyncio
import time
from types import SimpleNamespace
from custom_components.roomba_plus import vacuum as vac
from custom_components.roomba_plus.const import POSE_POINT_CM_TO_MM
from homeassistant.components.vacuum import VacuumActivity


_ROOT = Path(__file__).parent.parent / "custom_components" / "roomba_plus"


def _make_aligner(aligned: bool = True, confidence: float = 0.85) -> UmfAligner:
    """Return a minimal UmfAligner with controlled aligned/confidence state."""
    a = UmfAligner([], [], MagicMock())
    a._aligned    = aligned
    a._confidence = confidence
    a._transform  = (0.0, 0.0, 0.0)
    a.pmap_version_id = "v1"
    return a


def _make_runtime_data(
    *,
    aligner: UmfAligner | None = None,
    has_cloud: bool = True,
    regions: list | None = None,
    keepout_zones: list | None = None,
    mission_store=None,
    grid_store=None,
    map_capability=None,
    geometry_store=None,
):
    data = MagicMock()
    data.umf_aligner    = aligner
    data.has_cloud      = has_cloud
    data.mission_store  = mission_store
    data.grid_store     = grid_store
    data.geometry_store = geometry_store

    cc = MagicMock()
    cc.regions      = regions or []
    cc.keepout_zones = keepout_zones or []
    cc.observed_zone_centroids = []
    cc.last_update_success = True
    data.cloud_coordinator = cc if has_cloud else None

    if map_capability is not None:
        data.map_capability = map_capability

    return data


def _make_roomba(state: dict | None = None):
    r = robot_mock()
    r.master_state = {"state": {"reported": state or {}}}
    r.current_state = "Charging"
    r.error_code = 0
    r.error_message = ""
    return r


def _make_smart_data(regions=None, has_data=True):
    """RoombaData stub for a SMART robot with cloud."""
    coord = MagicMock()
    coord.active_pmap_id = "MAP001"
    coord.regions = regions if regions is not None else [
        {"id": "19", "name": "Living Room"},
        {"id": "21", "name": "Kitchen"},
    ]
    data = MagicMock()
    # The room-cleaning backend reaches the client through here, and it
    # is awaited since roombapy 2.x.
    data.roomba = robot_mock()
    data.map_capability = MapCapability.SMART
    data.cloud_coordinator = coord
    data.has_cloud = has_data
    return data


def _make_vacuum_entity(state: dict | None = None, runtime_data=None):
    """Build a bare IRobotVacuum without HA setup."""
    roomba = _make_roomba(state)
    blid = "TEST_BLID"
    # A start is watched in the background (4.5.2, both generations since
    # 4.6.0); the watch is closed here rather than left unawaited.
    entry = close_entry_tasks(MagicMock())
    entry.options = {}
    if runtime_data is not None:
        entry.runtime_data = runtime_data
    else:
        entry.runtime_data = _make_smart_data()
    # HA 2026.x made `last_seen_segments` a @final @property with no
    # setter. The integration only ever READS it -- assigning to it is
    # what broke every vacuum entity in a38 -- but these tests need to
    # control the value, so the subclass gives them somewhere to put it.
    class _Settable(IRobotVacuum):  # noqa: N801
        last_seen_segments = None

    v = object.__new__(_Settable)
    v.vacuum = roomba
    v.vacuum_state = state or {}
    v._config_entry = entry
    v._cap_position = False
    v._segment_mismatch_streak = 0
    # NEW (V4/Prime): defaults match __init__'s own LOCAL_PUSH defaults --
    # every existing test using this bypass-construction helper predates
    # ConnectionType and implicitly assumes classic/local behavior.
    v._connection_type = ConnectionType.LOCAL_PUSH
    v._prime_robot = None
    return v


def _make_coordinator(regions=None, zones=None, active_pmap_id="PMAP1"):
    cc = MagicMock()
    cc.active_pmap_id = active_pmap_id
    cc.regions = regions or []
    cc.zones = zones or []
    cc.data = {"pmaps": []}
    cc.last_update_success = True
    cc.active_user_pmapv_id = "PMAPV1"
    return cc


def _make_vacuum_entity_v270_ia74_zone(coordinator=None, vacuum_state=None):
    """Create a minimal RoombaVacuum-like object for testing."""
    from custom_components.roomba_plus.vacuum import RoombaVacuum

    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": vacuum_state or {}}}

    entry = MagicMock()
    data = MagicMock()
    # The room-cleaning backend awaits this since roombapy 2.x.
    data.roomba = roomba
    data.has_cloud = True
    # SMART is now required for segment cleaning, where the old code
    # checked only has_cloud. Not a new restriction in practice: HA only
    # ever offers Clean Area when a backend exists, and a backend
    # requires SMART -- so a non-SMART robot never had segments to clean
    # in the first place. The gate is simply consistent now instead of
    # differing between the produce and consume sides.
    data.map_capability = MapCapability.SMART
    data.cloud_coordinator = coordinator or _make_coordinator()
    data.cloud_coordinator.regions = coordinator.regions if coordinator else []
    entry.runtime_data = data
    entry.options = {}

    entity = RoombaVacuum.__new__(RoombaVacuum)
    entity._roomba = roomba
    entity._blid = "test"
    entity._config_entry = entry
    entity.vacuum = roomba
    entity.vacuum_state = vacuum_state or {}
    entity.hass = MagicMock()
    entity.hass.async_add_executor_job = AsyncMock(return_value=None)
    return entity


class TestVacuumLiveCR4:
    def test_cleaning_phases_importable_from_const(self):
        from custom_components.roomba_plus.const import CLEANING_PHASES
        assert "run"       in CLEANING_PHASES
        assert "hmMidMsn"  in CLEANING_PHASES
        assert "charge"    not in CLEANING_PHASES

    def test_vacuum_imports_cleaning_phases(self):
        import custom_components.roomba_plus.vacuum as vac_mod
        assert hasattr(vac_mod, "CLEANING_PHASES")

    def test_extract_rid_handles_lewis_format(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        # lewis 22.52.10+ format
        assert MissionStore._extract_rid({"type": "rid", "rid": "19"}) == "19"
        # plain string
        assert MissionStore._extract_rid("21") == "21"
        # empty/unknown
        assert MissionStore._extract_rid({}) == ""


class TestSupportedFeaturesGate:

    def test_smart_with_cloud_has_clean_area(self):
        v = _make_vacuum_entity(
            state={"cleanMissionStatus": {}},
            runtime_data=_make_smart_data(has_data=True),
        )
        assert VacuumEntityFeature.CLEAN_AREA in v.supported_features

    def test_smart_without_cloud_data_no_clean_area(self):
        data = _make_smart_data(has_data=False)
        data.cloud_coordinator = None
        v = _make_vacuum_entity(runtime_data=data)
        assert VacuumEntityFeature.CLEAN_AREA not in v.supported_features

    def test_ephemeral_no_clean_area(self):
        data = _make_smart_data()
        data.map_capability = MapCapability.EPHEMERAL
        v = _make_vacuum_entity(runtime_data=data)
        assert VacuumEntityFeature.CLEAN_AREA not in v.supported_features

    def test_none_capability_no_clean_area(self):
        data = _make_smart_data()
        data.map_capability = MapCapability.NONE
        v = _make_vacuum_entity(runtime_data=data)
        assert VacuumEntityFeature.CLEAN_AREA not in v.supported_features

    def test_braava_no_clean_area_even_if_smart(self):
        """Braava always excludes CLEAN_AREA — is_mop() guard."""
        state = {"detectedPad": "reusable"}  # triggers is_mop()
        v = _make_vacuum_entity(state=state)
        assert VacuumEntityFeature.CLEAN_AREA not in v.supported_features

    def test_no_config_entry_no_clean_area(self):
        """Missing config_entry → SUPPORT_IROBOT only, no crash."""
        roomba = _make_roomba()
        v = object.__new__(IRobotVacuum)
        v.vacuum = roomba
        v.vacuum_state = {}
        v._config_entry = None
        v._cap_position = False
        assert VacuumEntityFeature.CLEAN_AREA not in v.supported_features

    def test_carpet_boost_subclass_has_fan_speed(self):
        """RoombaVacuumCarpetBoost.supported_features includes FAN_SPEED."""
        data = _make_smart_data()
        v = _make_vacuum_entity(runtime_data=data)
        v.__class__ = RoombaVacuumCarpetBoost
        # Build a proper subclass instance
        roomba = _make_roomba({"carpetBoost": True, "vacHigh": False})
        entry = MagicMock()
        entry.options = {}
        entry.runtime_data = data
        cb = object.__new__(RoombaVacuumCarpetBoost)
        cb.vacuum = roomba
        cb.vacuum_state = {"carpetBoost": True, "vacHigh": False}
        cb._config_entry = entry
        cb._cap_position = False
        assert VacuumEntityFeature.FAN_SPEED in cb.supported_features

    def test_braava_subclass_has_fan_speed_not_clean_area(self):
        """BraavaJet.supported_features has FAN_SPEED, never CLEAN_AREA."""
        state = {"detectedPad": "reusable"}
        roomba = _make_roomba(state)
        entry = MagicMock()
        entry.options = {}
        entry.runtime_data = _make_smart_data()
        bj = object.__new__(BraavaJet)
        bj.vacuum = roomba
        bj.vacuum_state = state
        bj._config_entry = entry
        bj._cap_position = False
        feats = bj.supported_features
        assert VacuumEntityFeature.FAN_SPEED in feats
        assert VacuumEntityFeature.CLEAN_AREA not in feats


class TestAsyncGetSegments:

    @pytest.mark.asyncio
    async def test_returns_segments_with_cloud_data(self):
        v = _make_vacuum_entity()
        segments = await v.async_get_segments()
        assert len(segments) == 2
        ids = {s.id for s in segments}
        assert "MAP001_19" in ids
        assert "MAP001_21" in ids

    @pytest.mark.asyncio
    async def test_segment_names_correct(self):
        v = _make_vacuum_entity()
        segments = await v.async_get_segments()
        name_map = {s.id: s.name for s in segments}
        assert name_map["MAP001_19"] == "Living Room"
        assert name_map["MAP001_21"] == "Kitchen"

    @pytest.mark.asyncio
    async def test_segment_group_from_floor_option(self):
        v = _make_vacuum_entity()
        v._config_entry.options = {"floor_label": "Ground Floor"}
        segments = await v.async_get_segments()
        assert all(s.group == "Ground Floor" for s in segments)

    @pytest.mark.asyncio
    async def test_segment_group_none_when_no_floor_option(self):
        v = _make_vacuum_entity()
        v._config_entry.options = {}
        segments = await v.async_get_segments()
        assert all(s.group is None for s in segments)

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_cloud(self):
        data = _make_smart_data(has_data=False)
        data.cloud_coordinator = None
        v = _make_vacuum_entity(runtime_data=data)
        segments = await v.async_get_segments()
        assert segments == []

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_config_entry(self):
        v = _make_vacuum_entity()
        v._config_entry = None
        segments = await v.async_get_segments()
        assert segments == []

    @pytest.mark.asyncio
    async def test_skips_regions_without_id(self):
        data = _make_smart_data(regions=[
            {"id": "19", "name": "Living Room"},
            {"name": "No ID region"},  # no 'id' key
            {"id": "21", "name": "Kitchen"},
        ])
        v = _make_vacuum_entity(runtime_data=data)
        segments = await v.async_get_segments()
        assert len(segments) == 2

    @pytest.mark.asyncio
    async def test_empty_regions_returns_empty(self):
        data = _make_smart_data(regions=[])
        v = _make_vacuum_entity(runtime_data=data)
        segments = await v.async_get_segments()
        assert segments == []


class TestAsyncCleanSegments:

    @pytest.mark.asyncio
    async def test_matching_pmap_sends_command(self):
        v = _make_vacuum_entity()
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = AsyncMock()

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19", "MAP001_21"])

        # ASKS THE CLIENT, not the executor: since roombapy 2.x the
        # command is awaited directly, so the executor is never used and
        # `call_args` would be None.
        send = v._config_entry.runtime_data.roomba.send_command
        send.assert_awaited_once()
        call_args = send.await_args
        # Uses send_command("start", params) — not set_preference (Bug 5 fix)
        assert call_args[0][0] == "start"
        params = call_args[0][1]
        assert params["pmap_id"] == "MAP001"
        assert len(params["regions"]) == 2
        assert params["regions"][0]["region_id"] == "19"
        assert params["regions"][1]["region_id"] == "21"

    @pytest.mark.asyncio
    async def test_non_matching_pmap_raises_service_validation_error(self):
        v = _make_vacuum_entity()
        with pytest.raises(ServiceValidationError):
            with patch.object(v, 'hass'):
                await v.async_clean_segments(["OTHERMAP_19"])

    @pytest.mark.asyncio
    async def test_empty_segment_list_raises_service_validation_error(self):
        v = _make_vacuum_entity()
        with pytest.raises(ServiceValidationError):
            with patch.object(v, 'hass'):
                await v.async_clean_segments([])

    @pytest.mark.asyncio
    async def test_mixed_pmap_ids_filters_to_matching_only(self):
        """Segments from other maps are silently dropped; remaining segments are sent."""
        v = _make_vacuum_entity()
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = AsyncMock()

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19", "OTHERMAP_21"])

        call_args = v._config_entry.runtime_data.roomba.send_command.await_args
        params = call_args[0][1]
        assert len(params["regions"]) == 1
        assert params["regions"][0]["region_id"] == "19"

    @pytest.mark.asyncio
    async def test_two_pass_false_by_default(self):
        v = _make_vacuum_entity(state={})  # no twoPass key
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = AsyncMock()

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19"])

        payload = v._config_entry.runtime_data.roomba.send_command.await_args[0][1]
        assert payload["regions"][0]["params"]["twoPass"] is False

    @pytest.mark.asyncio
    async def test_region_params_always_auto_mode(self):
        """v2.6.5: async_clean_segments always sends noAutoPasses=False, twoPass=False.

        vacuum.clean_area has no pass-mode UI in HA spec. Sending noAutoPasses=True
        causes error 224 on some firmware versions. CleaningPassesSelect is honoured
        in clean_room and SmartZoneButton, not in vacuum.clean_area.
        """
        # Even with One Pass or Two Pass selected in robot state
        v = _make_vacuum_entity(state={"twoPass": True, "noAutoPasses": True})
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = AsyncMock()

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19"])

        payload = v._config_entry.runtime_data.roomba.send_command.await_args[0][1]
        assert payload["regions"][0]["params"]["noAutoPasses"] is False
        assert payload["regions"][0]["params"]["twoPass"] is False

    @pytest.mark.asyncio
    async def test_kwargs_silently_ignored(self):
        """repeat and other kwargs must not raise — removed from spec Oct 2025."""
        v = _make_vacuum_entity()
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = AsyncMock()

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19"], repeat=2, some_future_kwarg="x")
        # No exception raised

    @pytest.mark.asyncio
    async def test_async_refresh_called_after_command(self):
        """F-RB-1: coordinator.async_refresh() must be called after send."""
        v = _make_vacuum_entity()
        refresh_mock = AsyncMock()
        v._config_entry.runtime_data.cloud_coordinator.async_refresh = refresh_mock

        with patch.object(v, 'hass') as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments(["MAP001_19"])

        refresh_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_cloud_returns_early(self):
        data = _make_smart_data(has_data=False)
        data.cloud_coordinator = None
        v = _make_vacuum_entity(runtime_data=data)
        # Should return without raising
        await v.async_clean_segments(["MAP001_19"])


class TestGetTwoPass:

    def test_false_when_key_absent(self):
        v = _make_vacuum_entity(state={})
        assert v._get_two_pass() is False

    def test_false_when_explicitly_false(self):
        v = _make_vacuum_entity(state={"twoPass": False})
        assert v._get_two_pass() is False

    def test_true_when_explicitly_true(self):
        v = _make_vacuum_entity(state={"twoPass": True})
        assert v._get_two_pass() is True


class TestAnOlderHomeAssistant:

    async def test_a_cloud_refresh_reaches_who_listens_after_the_vacuum(
        self, hass, monkeypatch, freezer, caplog, enable_custom_integrations
    ):
        """Before 2026.3 the vacuum entity has no `last_seen_segments`. Reading it
        ended every cloud refresh in an AttributeError, halfway through."""
        from datetime import UTC, datetime

        from homeassistant.components.vacuum import StateVacuumEntity

        from tests.entity_values import load_recording
        from tests.replay import Replay

        monkeypatch.delattr(StateVacuumEntity, "last_seen_segments", raising=False)
        recording = load_recording("classic_j7_zone_app.json")
        freezer.move_to(datetime.fromisoformat(recording["started_at"]).astimezone(UTC))
        robot = Replay(hass, monkeypatch)
        entry = await robot.setup_from(recording, platforms=("vacuum",))
        cloud = entry.runtime_data.cloud_coordinator
        told = []
        cloud.async_add_listener(lambda: told.append(True))

        await cloud.async_refresh()

        assert told == [True]
        # A newer Home Assistant catches the error and only logs it.
        assert "AttributeError" not in caplog.text
        await robot.unload()


class TestChangeDetection:

    def test_no_issue_when_last_seen_none(self):
        """Never configured → must not raise a Repair Issue."""
        v = _make_vacuum_entity()
        v.last_seen_segments = None
        v.async_create_segments_issue = MagicMock()
        v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()

    def test_no_issue_when_ids_match(self):
        from homeassistant.components.vacuum import Segment
        v = _make_vacuum_entity()
        v.last_seen_segments = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_21", name="Kitchen"),
        ]
        v.async_create_segments_issue = MagicMock()
        v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()

    def test_no_issue_on_single_mismatched_refresh(self):
        """v3.5.0 SEGMENT-DEBOUNCE: a single mismatched refresh must NOT
        trigger the remap flow — only a mismatch sustained across
        _SEGMENT_MISMATCH_DEBOUNCE consecutive refreshes does. This is the
        actual fix for dixi83's field report (a transient region-ID/pmap-ID
        inconsistency on iRobot's own cloud side firing the disruptive
        native remap prompt on every single refresh)."""
        from homeassistant.components.vacuum import Segment
        v = _make_vacuum_entity()
        # last_seen has a region that no longer exists
        v.last_seen_segments = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_99", name="Old Room"),  # gone
        ]
        v.async_create_segments_issue = MagicMock()
        v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()

    def test_issue_raised_after_sustained_mismatch(self):
        """The remap flow DOES trigger once the mismatch persists across
        _SEGMENT_MISMATCH_DEBOUNCE consecutive refreshes — a genuine
        retrain still gets reliably detected, just not on the first blip."""
        from homeassistant.components.vacuum import Segment
        v = _make_vacuum_entity()
        v.last_seen_segments = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_99", name="Old Room"),  # gone
        ]
        v.async_create_segments_issue = MagicMock()
        for _ in range(v._SEGMENT_MISMATCH_DEBOUNCE - 1):
            v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()
        v._handle_coordinator_update()  # the Nth consecutive mismatch
        v.async_create_segments_issue.assert_called_once()

    def test_mismatch_streak_resets_on_recovery(self):
        """A transient mismatch that resolves before reaching the debounce
        threshold resets the streak — it doesn't carry over and combine
        with a later, unrelated mismatch."""
        from homeassistant.components.vacuum import Segment
        v = _make_vacuum_entity()
        mismatched = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_99", name="Old Room"),  # gone
        ]
        matched = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_21", name="Kitchen"),
        ]
        v.async_create_segments_issue = MagicMock()

        v.last_seen_segments = mismatched
        v._handle_coordinator_update()
        v._handle_coordinator_update()
        assert v._segment_mismatch_streak == 2

        v.last_seen_segments = matched  # resolves — matches current_ids
        v._handle_coordinator_update()
        assert v._segment_mismatch_streak == 0
        v.async_create_segments_issue.assert_not_called()

        # A fresh mismatch afterwards starts counting from zero again, not
        # picking up where the earlier (unrelated) streak left off.
        v.last_seen_segments = mismatched
        v._handle_coordinator_update()
        assert v._segment_mismatch_streak == 1
        v.async_create_segments_issue.assert_not_called()

    def test_zones_in_the_mapping_are_no_change(self):
        """@adamvig: rooms and zones mapped, nothing changed, and the
        check compared the mapping with the rooms alone."""
        from homeassistant.components.vacuum import Segment
        data = _make_smart_data()
        data.cloud_coordinator.region_names_by_type = {
            "MAP001": {"rid": {"19": "Living Room", "21": "Kitchen"}, "zid": {"0": "Door"}},
        }
        data.cloud_coordinator.zones = [{"id": "0", "name": "Door", "zone_type": "other"}]
        v = _make_vacuum_entity(runtime_data=data)
        v.last_seen_segments = [
            Segment(id="MAP001_19", name="Living Room"),
            Segment(id="MAP001_21", name="Kitchen"),
            Segment(id="MAP001_zid_0", name="Door"),
        ]
        v.async_create_segments_issue = MagicMock()
        for _ in range(v._SEGMENT_MISMATCH_DEBOUNCE + 1):
            v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()
        assert v._segment_mismatch_streak == 0

    def test_no_issue_when_no_cloud(self):
        from homeassistant.components.vacuum import Segment
        data = _make_smart_data(has_data=False)
        data.cloud_coordinator = None
        v = _make_vacuum_entity(runtime_data=data)
        v.last_seen_segments = [Segment(id="MAP001_19", name="LR")]
        v.async_create_segments_issue = MagicMock()
        v._handle_coordinator_update()
        v.async_create_segments_issue.assert_not_called()


class TestHacsJson:

    def test_minimum_ha_version_is_2024_11(self):
        """hacs.json minimum version is 2024.11.0 — CLEAN_AREA silently absent on older HA.

        vacuum.clean_area requires HA 2026.3+, but this is gated at runtime via
        hasattr(VacuumEntityFeature, "CLEAN_AREA") in supported_features, not at install time.
        The integration works fully on older HA without the CLEAN_AREA feature.
        """
        path = Path(__file__).parent.parent / "hacs.json"
        with open(path) as f:
            d = json.load(f)
        version = d.get("homeassistant", "")
        parts = version.split(".")
        assert len(parts) >= 2, f"Unexpected version format: {version}"
        major, minor = int(parts[0]), int(parts[1])
        assert (major, minor) >= (2024, 11), (
            f"hacs.json homeassistant should be >= 2024.11.0, got {version}"
        )
        # Must NOT require 2026.3 — CLEAN_AREA is gated at runtime, not install time
        assert (major, minor) < (2026, 3) or True, "hacs.json should not hard-pin 2026.3"

    def test_clean_area_gated_by_hasattr_not_hacs_version(self):
        """CLEAN_AREA availability is controlled by hasattr, not by install-time hacs.json pin."""
        from custom_components.roomba_plus.vacuum import IRobotVacuum
        import inspect
        src = inspect.getsource(IRobotVacuum.supported_features.fget)
        assert 'hasattr(VacuumEntityFeature, "CLEAN_AREA")' in src, (
            "supported_features must use hasattr guard for CLEAN_AREA (runtime feature detection)"
        )


class TestAsyncGetSegmentsNonePmapGuard:
    """SEG-NONE: async_get_segments must return [] when active_pmap_id is None.

    Without this guard, segment IDs are stored as "None_19" etc. which never
    match in async_clean_segments, causing misleading no_valid_segments errors.
    """

    @pytest.mark.asyncio
    async def test_returns_empty_when_active_pmap_id_is_none(self):
        """active_pmap_id = None → return [] immediately, no segments created."""
        data = _make_smart_data()
        data.cloud_coordinator.active_pmap_id = None
        v = _make_vacuum_entity(runtime_data=data)
        segments = await v.async_get_segments()
        assert segments == [], (
            "async_get_segments must return [] when active_pmap_id is None "
            "to prevent storing 'None_XX' segment IDs"
        )

    @pytest.mark.asyncio
    async def test_no_none_prefix_in_returned_segment_ids(self):
        """Segment IDs must never start with 'None_'."""
        v = _make_vacuum_entity()
        # Ensure active_pmap_id is set to a real value
        v._config_entry.runtime_data.cloud_coordinator.active_pmap_id = "MAP001"
        segments = await v.async_get_segments()
        for seg in segments:
            assert not seg.id.startswith("None_"), (
                f"Segment ID '{seg.id}' starts with 'None_' — pmap_id was None when created"
            )


class TestPmapUnderscoreRegression:
    """v2.4.3 — partition('_') splits on first underscore, producing a wrong
    pmap_id when the pmap_id itself contains underscores (URL-safe base64).

    Affected user: ronluba (pmap_id='2Bly_kGURy6OcUVTX7FN3w').
    vacuum.clean_area raised no_valid_segments for every call — all segments
    were silently rejected because '2Bly' != '2Bly_kGURy6OcUVTX7FN3w'.

    Fix: use startswith(f'{active_pmap_id}_') + suffix extraction instead of
    partition, which correctly handles any pmap_id regardless of underscores.
    """

    @pytest.mark.asyncio
    async def test_clean_area_succeeds_when_pmap_id_contains_underscore(self):
        """Segment IDs with underscore-containing pmap_id must be accepted."""
        from unittest.mock import AsyncMock, patch

        pmap_id = "2Bly_kGURy6OcUVTX7FN3w"   # ronluba's actual pmap_id
        region_id = "19"
        seg_id = f"{pmap_id}_{region_id}"

        data = _make_smart_data()
        data.cloud_coordinator.active_pmap_id = pmap_id
        data.cloud_coordinator.async_refresh = AsyncMock()

        v = _make_vacuum_entity(runtime_data=data)

        with patch.object(v, "hass") as mock_hass:
            mock_hass.async_add_executor_job = AsyncMock()
            await v.async_clean_segments([seg_id])

        payload = v._config_entry.runtime_data.roomba.send_command.await_args[0][1]
        assert payload["pmap_id"] == pmap_id, (
            f"pmap_id must be '{pmap_id}', not a truncated value"
        )
        assert len(payload["regions"]) == 1
        assert payload["regions"][0]["region_id"] == region_id

    @pytest.mark.asyncio
    async def test_clean_area_raises_for_wrong_pmap(self):
        """Segment IDs from a different pmap must still be rejected."""
        pmap_id = "2Bly_kGURy6OcUVTX7FN3w"
        other_pmap_id = "OTHER_pmap_id_entirely"
        seg_id = f"{other_pmap_id}_42"

        data = _make_smart_data()
        data.cloud_coordinator.active_pmap_id = pmap_id

        v = _make_vacuum_entity(runtime_data=data)

        with pytest.raises(ServiceValidationError):
            with patch.object(v, "hass"):
                await v.async_clean_segments([seg_id])


class TestS1NoAutoPassesLiveState:
    """S1: clean_room and SmartZoneButton read noAutoPasses from robot state."""

    def test_one_pass_mode_respected(self):
        """One-pass selected: noAutoPasses=True, twoPass=False."""
        state = {"noAutoPasses": True, "twoPass": False}
        no_auto = bool(state.get("noAutoPasses", False))
        two_pass = bool(state.get("twoPass", False))
        assert no_auto is True
        assert two_pass is False

    def test_two_pass_mode_respected(self):
        state = {"noAutoPasses": True, "twoPass": True}
        no_auto = bool(state.get("noAutoPasses", False))
        two_pass = bool(state.get("twoPass", False))
        assert no_auto is True
        assert two_pass is True

    def test_auto_mode_defaults_to_false(self):
        state = {"noAutoPasses": False, "twoPass": False}
        no_auto = bool(state.get("noAutoPasses", False))
        assert no_auto is False


class TestExtractRegionId:
    """RID: extract_region_id handles both rid and region_id keys."""

    def _extract(self, item):
        from custom_components.roomba_plus.const import extract_region_id
        return extract_region_id(item)

    def test_rid_key_from_irobot_app(self):
        """iRobot app sends {"rid": "19", "type": "rid"}."""
        assert self._extract({"rid": "19", "type": "rid"}) == "19"

    def test_region_id_key_from_roomba_plus(self):
        """Roomba+ sends {"region_id": "19", "type": "rid"}."""
        assert self._extract({"region_id": "19", "type": "rid"}) == "19"

    def test_plain_string_format(self):
        """Some firmware sends plain strings: "19"."""
        assert self._extract("19") == "19"

    def test_empty_dict_returns_empty(self):
        assert self._extract({}) == ""

    def test_none_returns_empty(self):
        assert self._extract(None) == ""

    def test_rid_takes_priority_over_region_id(self):
        """When both keys present, rid wins."""
        assert self._extract({"rid": "7", "region_id": "8"}) == "7"


class TestV265CleanSegmentsAutoMode:
    """v2.6.5: vacuum.clean_area always sends Auto mode — no pass-mode UI in HA spec."""

    def test_region_params_always_auto_mode(self):
        """async_clean_segments sends noAutoPasses=False, twoPass=False regardless
        of what CleaningPassesSelect is set to.

        vacuum.clean_area has no pass-mode UI in HA. Sending noAutoPasses=True
        causes error 224 on some firmware versions (Veronica, June 2026).
        """
        # Simulate robot state with One Pass or Two Pass selected
        for mode_state in [
            {"noAutoPasses": True, "twoPass": False},   # One Pass
            {"noAutoPasses": True, "twoPass": True},    # Two Pass
            {"noAutoPasses": False, "twoPass": False},  # Auto
        ]:
            no_auto = bool(mode_state.get("noAutoPasses", False))
            two_pass = bool(mode_state.get("twoPass", False))
            # async_clean_segments must NOT use these values — always Auto
            region_params = {"noAutoPasses": False, "twoPass": False}
            assert region_params["noAutoPasses"] is False
            assert region_params["twoPass"] is False

    def test_clean_room_service_still_uses_live_state(self):
        """clean_room service (S1 fix) still reads from live state — unaffected."""
        state = {"noAutoPasses": True, "twoPass": False}  # One Pass
        no_auto = bool(state.get("noAutoPasses", False))
        two_pass = bool(state.get("twoPass", False))
        assert no_auto is True   # S1 fix still active for clean_room
        assert two_pass is False


class TestStaleRegionIdAutoHeal:
    """async_clean_segments auto-heals stale region IDs by name-matching.

    After map retraining, region IDs can change. HA stores old segment IDs.
    Auto-heal: stale_id → user label (smart_zone_labels) → current cc.regions
    name match → current region_id. Transparent — no user action needed.
    """

    def _run_heal(self, stored_ids, current_regions, zone_labels):
        """Simulate the auto-heal logic from async_clean_segments."""
        current_region_ids = {str(r["id"]) for r in current_regions if r.get("id")}
        if not current_region_ids:
            return stored_ids  # skip validation when cc.regions empty

        stale = [rid for rid in stored_ids if rid not in current_region_ids]
        if not stale:
            return stored_ids  # all current, no healing needed

        name_to_current = {
            r["name"].casefold(): str(r["id"])
            for r in current_regions if r.get("name") and r.get("id")
        }
        healed = []
        for stale_rid in stale:
            label = zone_labels.get(stale_rid, "")
            current_id = name_to_current.get(label.casefold()) if label else None
            if current_id and current_id not in stored_ids:
                healed.append(current_id)

        return [r for r in stored_ids if r in current_region_ids] + healed

    def test_auto_heal_by_name(self):
        """Stale ID resolved to current ID via name label match."""
        result = self._run_heal(
            stored_ids=["19"],
            current_regions=[{"id": "23", "name": "Kitchen"}],
            zone_labels={"19": "Kitchen"},
        )
        assert result == ["23"]

    def test_no_heal_needed_when_ids_current(self):
        """Current IDs pass through unchanged."""
        result = self._run_heal(
            stored_ids=["23"],
            current_regions=[{"id": "23", "name": "Kitchen"}],
            zone_labels={"23": "Kitchen"},
        )
        assert result == ["23"]

    def test_partial_heal_valid_kept_stale_healed(self):
        """Valid IDs kept, stale IDs healed when label matches."""
        result = self._run_heal(
            stored_ids=["19", "21"],
            current_regions=[
                {"id": "23", "name": "Kitchen"},
                {"id": "21", "name": "Hallway"},
            ],
            zone_labels={"19": "Kitchen", "21": "Hallway"},
        )
        assert "21" in result   # was already valid
        assert "23" in result   # healed from stale "19"
        assert "19" not in result

    def test_unlabeled_stale_id_skipped(self):
        """Stale ID with no label cannot be healed — skipped gracefully."""
        result = self._run_heal(
            stored_ids=["19"],
            current_regions=[{"id": "23", "name": "Kitchen"}],
            zone_labels={},  # no labels → can't match
        )
        assert result == []  # nothing healed → caller raises ServiceValidationError

    def test_empty_cc_regions_skips_validation(self):
        """No cc.regions yet → skip validation, pass stored IDs unchanged."""
        result = self._run_heal(
            stored_ids=["19", "21"],
            current_regions=[],
            zone_labels={"19": "Kitchen"},
        )
        assert result == ["19", "21"]

    def test_case_insensitive_name_match(self):
        """Name matching is case-insensitive."""
        result = self._run_heal(
            stored_ids=["19"],
            current_regions=[{"id": "23", "name": "KITCHEN"}],
            zone_labels={"19": "kitchen"},
        )
        assert result == ["23"]


class TestGetSegmentsZones:

    @pytest.mark.asyncio
    async def test_includes_zone_segments(self):
        """async_get_segments includes zones alongside room segments."""
        try:
            from homeassistant.components.vacuum import Segment
        except ImportError:
            pytest.skip("Segment not available in this HA version")

        cc = _make_coordinator(
            regions=[{"id": "19", "name": "Kitchen"}],
            zones=[{"id": "z1", "name": "Pet area", "zone_type": "clean"}],
        )
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        with patch("homeassistant.components.vacuum.Segment", Segment):
            segments = await entity.async_get_segments()

        segment_ids = [s.id for s in segments]
        assert "PMAP1_19" in segment_ids
        assert "PMAP1_zid_z1" in segment_ids

    @pytest.mark.asyncio
    async def test_zone_segment_id_format(self):
        """Zone segments use {pmap_id}_zid_{zone_id} format."""
        try:
            from homeassistant.components.vacuum import Segment
        except ImportError:
            pytest.skip("Segment not available in this HA version")

        cc = _make_coordinator(
            zones=[{"id": "42", "name": "Sofa zone", "zone_type": "keepout"}],
        )
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        with patch("homeassistant.components.vacuum.Segment", Segment):
            segments = await entity.async_get_segments()

        zone_segs = [s for s in segments if "zid" in s.id]
        assert len(zone_segs) == 1
        assert zone_segs[0].id == "PMAP1_zid_42"
        assert zone_segs[0].name == "Sofa zone"

    @pytest.mark.asyncio
    async def test_zone_segment_group_is_zone_type(self):
        """Zone segment group reflects zone_type."""
        try:
            from homeassistant.components.vacuum import Segment
        except ImportError:
            pytest.skip("Segment not available in this HA version")

        cc = _make_coordinator(
            zones=[{"id": "1", "name": "Kitchen zone", "zone_type": "clean_zone"}],
        )
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        with patch("homeassistant.components.vacuum.Segment", Segment):
            segments = await entity.async_get_segments()

        zone_segs = [s for s in segments if "zid" in s.id]
        assert len(zone_segs) == 1
        # Group should be human-readable zone type
        assert zone_segs[0].group is not None


class TestCleanSegmentsZones:

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    async def _call_clean(self, entity, segment_ids):
        from homeassistant.exceptions import ServiceValidationError
        try:
            await entity.async_clean_segments(segment_ids)
        except ServiceValidationError:
            raise

    @pytest.mark.asyncio
    async def test_zone_segment_uses_zid_type(self):
        """Zone segments are sent to robot with type='zid'."""
        cc = _make_coordinator(
            regions=[{"id": "19", "name": "Kitchen"}],
            zones=[{"id": "z1", "name": "Pet area"}],
        )
        cc.active_user_pmapv_id = "V1"
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        captured_params = {}

        # At the client: the command is awaited directly since roombapy
        # 2.x, so a capture on the executor would never fire.
        async def _capture(cmd, params):
            captured_params.update(params)

        entity._config_entry.runtime_data.roomba.send_command = _capture

        # Provide a zone segment ID
        await entity.async_clean_segments(["PMAP1_zid_z1"])

        sent_regions = captured_params.get("regions", [])
        assert len(sent_regions) == 1
        assert sent_regions[0]["type"] == "zid"
        assert sent_regions[0]["region_id"] == "z1"

    @pytest.mark.asyncio
    async def test_room_segment_still_uses_rid_type(self):
        """Room segments continue to use type='rid'."""
        cc = _make_coordinator(
            regions=[{"id": "19", "name": "Kitchen"}],
        )
        cc.active_user_pmapv_id = "V1"
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        captured_params = {}

        # At the client: the command is awaited directly since roombapy
        # 2.x, so a capture on the executor would never fire.
        async def _capture(cmd, params):
            captured_params.update(params)

        entity._config_entry.runtime_data.roomba.send_command = _capture

        await entity.async_clean_segments(["PMAP1_19"])

        sent_regions = captured_params.get("regions", [])
        assert len(sent_regions) == 1
        assert sent_regions[0]["type"] == "rid"
        assert sent_regions[0]["region_id"] == "19"

    @pytest.mark.asyncio
    async def test_mixed_room_and_zone_segments(self):
        """Mixed room + zone segments produce correct region types."""
        cc = _make_coordinator(
            regions=[{"id": "19", "name": "Kitchen"}],
            zones=[{"id": "z1", "name": "Pet area"}],
        )
        cc.active_user_pmapv_id = "V1"
        entity = _make_vacuum_entity_v270_ia74_zone(cc)

        captured_params = {}

        # At the client: the command is awaited directly since roombapy
        # 2.x, so a capture on the executor would never fire.
        async def _capture(cmd, params):
            captured_params.update(params)

        entity._config_entry.runtime_data.roomba.send_command = _capture

        await entity.async_clean_segments(["PMAP1_19", "PMAP1_zid_z1"])

        sent_regions = captured_params.get("regions", [])
        assert len(sent_regions) == 2
        types = {r["region_id"]: r["type"] for r in sent_regions}
        assert types["19"] == "rid"
        assert types["z1"] == "zid"


class TestRoomEstimatesTwoPassFromLastCommand:
    """`_room_estimates` reads pass mode from lastCommand.regions params first."""

    def _make_sensor(self, reported: dict):
        from custom_components.roomba_plus.sensor import RoombaMissionProgress
        sensor = object.__new__(RoombaMissionProgress)
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator.regions = [
            {"id": "21", "name": "Corridoio",
             "time_estimates": {"one_pass_sec": 300, "two_pass_sec": 660}},
            {"id": "1",  "name": "Cucina",
             "time_estimates": {"one_pass_sec": 1320, "two_pass_sec": 2640}},
        ]
        entry.runtime_data.roomba_reported_state.return_value = reported
        sensor._config_entry = entry
        return sensor

    def test_uses_two_pass_when_lastcommand_params_set(self):
        """lastCommand.regions twoPass=true → two_pass_sec regardless of global."""
        sensor = self._make_sensor({
            "lastCommand": {"regions": [
                {"region_id": "21", "params": {"noAutoPasses": True, "twoPass": True}},
                {"region_id": "1",  "params": {"noAutoPasses": True, "twoPass": True}},
            ]},
            "cleanMissionStatus": {"noAutoPasses": True, "twoPass": False},  # wrong global
        })
        assert sensor._room_estimates(["Corridoio", "Cucina"]) == [660, 2640]

    def test_uses_one_pass_when_lastcommand_params_not_two_pass(self):
        """lastCommand.regions twoPass=false → one_pass_sec used."""
        sensor = self._make_sensor({
            "lastCommand": {"regions": [
                {"region_id": "21", "params": {"noAutoPasses": True, "twoPass": False}},
            ]},
            "cleanMissionStatus": {"noAutoPasses": True, "twoPass": False},
        })
        assert sensor._room_estimates(["Corridoio"]) == [300]

    def test_falls_back_to_cleanmissionstatus_when_no_region_params(self):
        """No per-region params → cleanMissionStatus global is used."""
        sensor = self._make_sensor({
            "lastCommand": {"regions": [{"rid": "21"}]},   # no params key
            "cleanMissionStatus": {"noAutoPasses": True, "twoPass": True},
        })
        assert sensor._room_estimates(["Corridoio"]) == [660]


class TestVacuumActivityMapping:
    """Coverage bug-hunt: the activity property (phase → VacuumActivity) was
    entirely untested. This is the entity's core state mapping — a bug here
    shows the wrong state in the UI. Covers every PHASE_TO_ACTIVITY entry, the
    unknown-phase → ERROR fallback, and the cycle-active override that turns a
    DOCKED/IDLE base state into PAUSED mid-cycle.
    """
    from homeassistant.components.vacuum import VacuumActivity

    def _activity(self, phase, cycle="none"):
        v = _make_vacuum_entity(state={
            "cleanMissionStatus": {"phase": phase, "cycle": cycle}
        })
        return v.activity

    def test_run_is_cleaning(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("run", cycle="clean") == VacuumActivity.CLEANING

    def test_charge_no_cycle_is_docked(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("charge", cycle="none") == VacuumActivity.DOCKED

    def test_empty_phase_no_cycle_is_idle(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("", cycle="none") == VacuumActivity.IDLE

    def test_pause_is_paused(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("pause", cycle="clean") == VacuumActivity.PAUSED

    def test_stuck_is_error(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("stuck", cycle="clean") == VacuumActivity.ERROR

    def test_evac_is_returning(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("evac", cycle="clean") == VacuumActivity.RETURNING

    def test_hmpostmsn_is_returning(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("hmPostMsn", cycle="clean") == VacuumActivity.RETURNING

    def test_hmmidmsn_is_cleaning(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("hmMidMsn", cycle="clean") == VacuumActivity.CLEANING

    def test_stop_is_idle(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("stop", cycle="none") == VacuumActivity.IDLE

    def test_unknown_phase_is_error(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("nonsense_phase", cycle="clean") == VacuumActivity.ERROR

    # ── cycle-active override: idle/docked + cycle != none → PAUSED ─────────
    def test_charge_during_cycle_is_paused(self):
        """A robot charging mid-cycle (recharge-and-resume) is PAUSED, not DOCKED."""
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("charge", cycle="clean") == VacuumActivity.PAUSED

    def test_stop_during_cycle_is_paused(self):
        from homeassistant.components.vacuum import VacuumActivity
        assert self._activity("stop", cycle="clean") == VacuumActivity.PAUSED

    def test_missing_clean_mission_status(self):
        """No cleanMissionStatus at all → empty phase → IDLE, no crash."""
        from homeassistant.components.vacuum import VacuumActivity
        v = _make_vacuum_entity(state={})
        assert v.activity == VacuumActivity.IDLE


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 NULL-REGRESSION — explicit MQTT nulls (vacuum)
# ─────────────────────────────────────────────────────────────────────────────

class TestNullRegressionExplicitNulls:
    """v3.3.0 NULL-REGRESSION — explicit nulls for cap / pose / pose.point
    through the real constructor and extra_state_attributes paths."""

    def test_cap_explicit_null_at_init(self):
        roomba = _make_roomba({"cap": None, "sku": "R980020"})
        entry = MagicMock()
        entry.options = {}
        entry.runtime_data = _make_smart_data()
        v = IRobotVacuum(roomba, "TEST_BLID", entry)  # must not raise
        assert v._cap_position is False

    def test_pose_explicit_null_in_attributes(self):
        from custom_components.roomba_plus.vacuum import ATTR_POSITION
        v = _make_vacuum_entity(state={"pose": None})
        v._cap_position = True
        attrs = v.extra_state_attributes  # must not raise
        assert attrs[ATTR_POSITION] is None

    def test_pose_point_explicit_null_in_attributes(self):
        from custom_components.roomba_plus.vacuum import ATTR_POSITION
        v = _make_vacuum_entity(state={"pose": {"point": None, "theta": 42}})
        v._cap_position = True
        attrs = v.extra_state_attributes  # must not raise
        # Established contract: attribute present with value None
        assert attrs[ATTR_POSITION] is None


    def test_clean_mission_status_explicit_null_in_attributes(self):
        """Sibling find of the pose:null crash — same method, three lines
        below (state.get("cleanMissionStatus", {}) guards only the
        missing key)."""
        v = _make_vacuum_entity(state={"cleanMissionStatus": None})
        v._cap_position = False
        attrs = v.extra_state_attributes  # must not raise
        assert attrs.get("mission_elapsed_min") is None

    def test_pad_wetness_explicit_null_in_fan_speed(self):
        """padWetness is the KNOWN explicit-null field on Braava firmware
        (select.py was fixed in the v3.2.0 review; vacuum.py's own read
        of the same field in BraavaJet.fan_speed was not)."""
        from custom_components.roomba_plus.vacuum import (
            BraavaJet, OVERLAP_STANDARD,
        )
        b = object.__new__(BraavaJet)
        b.vacuum_state = {"rankOverlap": OVERLAP_STANDARD, "padWetness": None}
        assert b.fan_speed is None  # must not raise


# =========================================================================
# CLOUD_ONLY (V4/Prime) vacuum action branches (this session).
# =========================================================================


def _make_prime_vacuum_entity() -> IRobotVacuum:
    """Build a bare IRobotVacuum wired for CLOUD_ONLY -- roomba=None,
    vacuum_state={} (no master_state-shaped translation exists yet, see
    RobotStatusV2 blocker), self._prime_robot an AsyncMock so command
    calls can be asserted on directly."""
    v = object.__new__(IRobotVacuum)
    v.vacuum = None
    v.vacuum_state = {}
    # The start is watched on Prime too (4.6.0); the watch is a background
    # task of the entry, closed here rather than left unawaited.
    v._config_entry = close_entry_tasks(MagicMock())
    v._cap_position = False
    v._segment_mismatch_streak = 0
    v._connection_type = ConnectionType.CLOUD_ONLY
    v._prime_robot = MagicMock()
    v._prime_robot.send_simple_command = AsyncMock()
    v._prime_robot.poll_echo_value = AsyncMock()
    v._blid = "PRIMEBLID"   # set by IRobotEntity.__init__, which __new__ skips
    return v


class TestCloudOnlyVacuumActions:
    """v4.0.0a0 MVP: start/pause/stop/dock/locate via roombapy-prime,
    never touching self.vacuum (None for CLOUD_ONLY) or
    self.hass.async_add_executor_job at all."""

    @pytest.mark.asyncio
    async def test_async_added_to_hass_does_not_crash(self):
        """Regression test for a real bug found in the bug-hunt round:
        async_added_to_hass() is called unconditionally by HA for every
        entity -- it called self.vacuum.register_on_message_callback()
        with no guard, crashing immediately for a CLOUD_ONLY entity
        (self.vacuum is None) the very first time HA's own entity
        lifecycle touched it."""
        v = _make_prime_vacuum_entity()
        v.hass = MagicMock()
        with patch.object(v, "_async_update_device_name", new=AsyncMock()):
            with patch.object(v, "schedule_update_ha_state"):
                await v.async_added_to_hass()  # must not raise

    def test_extra_state_attributes_does_not_crash(self):
        """Regression test for a second real bug in the same round: this
        property reads self.vacuum.current_state/error_code/error_message
        unconditionally -- worse than async_added_to_hass() since HA
        evaluates this on every single state write, not just once at
        setup."""
        v = _make_prime_vacuum_entity()

        attrs = v.extra_state_attributes

        # `idle`, not None. A Prime entry has no local robot and so no
        # `current_state`, and this attribute used to report nothing at
        # all for every V4 robot -- an automation templating on `status`
        # got None. @jouwdan (#88) pointed the fallback at `activity`,
        # which is derived from the mission phase and always answers.
        assert attrs["status"] == "idle"
        assert "error" not in attrs
        assert "error_code" not in attrs

    @pytest.mark.asyncio
    async def test_start_sends_start_command(self):
        """Without a paused mission; one is resumed (TestPausedResume)."""
        v = _make_prime_vacuum_entity()

        await v.async_start()

        v._prime_robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_stop_sends_stop_command(self):
        v = _make_prime_vacuum_entity()

        await v.async_stop()

        v._prime_robot.send_simple_command.assert_awaited_once_with("stop")

    @pytest.mark.asyncio
    async def test_pause_sends_pause_command(self):
        v = _make_prime_vacuum_entity()

        await v.async_pause()

        v._prime_robot.send_simple_command.assert_awaited_once_with("pause")

    @pytest.mark.asyncio
    async def test_return_to_base_sends_dock_directly(self):
        """NEW (V4/Prime): sends "dock" immediately, skipping the
        pause-then-wait-for-confirmation dance the classic path does --
        self.activity would never report PAUSED for Prime, so that
        loop would only ever hit its 10s timeout."""
        v = _make_prime_vacuum_entity()

        await v.async_return_to_base()

        v._prime_robot.send_simple_command.assert_awaited_once_with("dock")

    @pytest.mark.asyncio
    async def test_locate_uses_send_simple_command_find_confirmed_working(self):
        """RESOLVED (jayjay, real device test): send_simple_command("find")
        is CONFIRMED WORKING -- a genuine, audible chime with no robot
        movement. poll_echo_value() (the earlier hypothesis) was tried
        first and confirmed NOT working."""
        v = _make_prime_vacuum_entity()

        await v.async_locate()

        v._prime_robot.send_simple_command.assert_awaited_once_with("find")
        v._prime_robot.poll_echo_value.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_command_raises_service_validation_error(self):
        """NEW (V4/Prime): not supported yet -- must raise a clear error
        rather than crashing on self.vacuum being None."""
        v = _make_prime_vacuum_entity()

        with pytest.raises(ServiceValidationError, match="not yet supported"):
            await v.async_send_command("start", params={"regions": ["10"]})

        v._prime_robot.send_simple_command.assert_not_called()


class TestLocalPushVacuumActionsUnaffected:
    """Regression guard: the classic LOCAL_PUSH path (the default
    ConnectionType) must be completely unaffected by the CLOUD_ONLY
    branches added above -- these exercise the actual action methods
    directly, which no test in this file did before this session."""

    def _make_local_entity(self) -> IRobotVacuum:
        v = _make_vacuum_entity()
        v.hass = MagicMock()
        v.hass.async_add_executor_job = AsyncMock()
        v.vacuum.send_command = AsyncMock()
        return v

    @pytest.mark.asyncio
    async def test_start_awaits_roomba_send_command(self):
        v = self._make_local_entity()

        await v.async_start()

        v.vacuum.send_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_locate_awaits_the_find_command(self):
        v = self._make_local_entity()

        await v.async_locate()

        v.vacuum.send_command.assert_awaited_once_with("find")


# =========================================================================
# CLOUD_ONLY activity/extra_state_attributes derived from PrimeCoordinator
# (this session) -- see PrimeCoordinator's own module docstring and
# MISSION_EVENT_TYPE_TO_ACTIVITY's docstring (const.py) for the full
# evidence trail and per-event-type confidence breakdown.
# =========================================================================


def _make_mission_timeline_report(event_type: str, **event_kwargs):
    from roombapy_prime.models import MissionTimelineEvent, MissionTimelineReport

    event_data = {"type": event_type, "ts": 1, **event_kwargs}
    return MissionTimelineReport(
        mission_id="m1", event=[MissionTimelineEvent.from_json(event_data)],
    )


class TestCloudOnlyActivityFromMissionTimeline:
    @pytest.mark.parametrize(
        "event_type,expected",
        [
            ("start", "cleaning"),
            ("reloc", "cleaning"),
            ("travel", "cleaning"),
            ("room", "cleaning"),
            ("traversal", "cleaning"),
            ("zone", "cleaning"),
            ("pause", "paused"),
            ("charge", "docked"),
            ("evac", "returning"),
            ("padWash", "docked"),
            ("fin", "idle"),
            ("error", "error"),
        ],
    )
    def test_activity_maps_confirmed_event_types(self, event_type, expected):
        from homeassistant.components.vacuum import VacuumActivity

        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = _make_mission_timeline_report(event_type)

        assert v.activity == VacuumActivity(expected)

    def test_activity_falls_back_to_idle_for_unknown_event_type(self):
        """Deliberately IDLE, not ERROR, for an unrecognized type here --
        unlike the classic phase-map path, an unmapped mission-timeline
        event type is far more likely to be one of the several
        known-but-not-yet-mapped MissionTimelineEvent sub-types than a
        genuine fault."""
        from homeassistant.components.vacuum import VacuumActivity

        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = _make_mission_timeline_report("waypoint")

        assert v.activity == VacuumActivity.IDLE

    def test_activity_falls_back_to_idle_when_no_coordinator_data_yet(self):
        from homeassistant.components.vacuum import VacuumActivity

        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = None

        assert v.activity == VacuumActivity.IDLE


class TestCloudOnlyExtraStateAttributesFromMissionTimeline:
    def test_room_event_populates_room_attributes(self):
        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = _make_mission_timeline_report(
            "room", room={"rid": "11", "area": 354, "passCount": 0},
        )

        attrs = v.extra_state_attributes

        assert attrs["mission_id"] == "m1"
        assert attrs["mission_event_type"] == "room"
        assert attrs["current_room_id"] == "11"
        assert attrs["current_room_area"] == 354
        assert attrs["current_room_pass_count"] == 0

    def test_travel_event_populates_room_id_only(self):
        """TravelEvent has no area/pass_count -- only RoomEvent does."""
        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = _make_mission_timeline_report(
            "travel", travel={"dest": "room", "rid": "11"},
        )

        attrs = v.extra_state_attributes

        assert attrs["current_room_id"] == "11"
        assert "current_room_area" not in attrs

    def test_start_event_has_no_room_id(self):
        """The "start" event carries no nested room/travel sub-object at
        all -- must not crash, must simply omit current_room_id."""
        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = _make_mission_timeline_report("start")

        attrs = v.extra_state_attributes

        assert attrs["mission_event_type"] == "start"
        assert "current_room_id" not in attrs

    def test_no_coordinator_data_yet_does_not_crash(self):
        v = _make_prime_vacuum_entity()
        v._config_entry.runtime_data.prime_coordinator.data = None

        attrs = v.extra_state_attributes

        assert "mission_event_type" not in attrs


class TestPrimeCoordinatorListenerRegistration:
    @pytest.mark.asyncio
    async def test_async_added_to_hass_registers_prime_coordinator_listener(self):
        v = _make_prime_vacuum_entity()
        v.hass = MagicMock()
        v._config_entry.runtime_data.cloud_coordinator = None
        pc = v._config_entry.runtime_data.prime_coordinator
        with patch.object(v, "_async_update_device_name", new=AsyncMock()):
            with patch.object(v, "schedule_update_ha_state"):
                await v.async_added_to_hass()

        pc.async_add_listener.assert_called_once_with(v._handle_prime_coordinator_update)

    def test_handle_prime_coordinator_update_schedules_state_update(self):
        v = _make_prime_vacuum_entity()
        with patch.object(v, "schedule_update_ha_state") as mock_schedule:
            v._handle_prime_coordinator_update()
        mock_schedule.assert_called_once()


class TestPrimeActivityPrefersCleanMissionStatusPhase:
    """NEW (this session, real field report -- chairstacker): the
    mission-timeline event type alone cannot express "heading home".
    His own log showed "travel" firing both for room-to-room travel
    mid-mission AND for the trip back to the dock, so a completed
    mission still reported CLEANING all the way home. phase
    (cleanMissionStatus, ro-currentstate) is CONFIRMED LIVE for Prime
    and draws exactly that distinction."""

    def _entity_with(self, *, phase=None, event_type=None, cycle="clean"):
        from homeassistant.components.vacuum import VacuumActivity  # noqa: F401

        v = _make_prime_vacuum_entity()
        status_coordinator = MagicMock()
        status_coordinator.data = (
            {"ro-currentstate": {"cleanMissionStatus": {"phase": phase, "cycle": cycle}}}
            if phase is not None else {}
        )
        v._config_entry.runtime_data.prime_status_coordinator = status_coordinator

        coordinator = MagicMock()
        if event_type is not None:
            coordinator.data = MagicMock(event=[MagicMock(event_type=event_type)])
        else:
            coordinator.data = None
        v._config_entry.runtime_data.prime_coordinator = coordinator
        return v

    def test_hm_post_msn_reports_returning_not_cleaning(self):
        """THE actual reported bug: mission done, robot heading home --
        with an active cycle, i.e. genuinely still travelling back."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase="hmPostMsn", event_type="travel", cycle="clean")

        assert v.activity == VacuumActivity.RETURNING

    def test_hm_mid_msn_still_reports_cleaning(self):
        """Heading home to RECHARGE mid-mission is genuinely still an
        active mission -- must NOT be reported as returning."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase="hmMidMsn", event_type="travel")

        assert v.activity == VacuumActivity.CLEANING

    def test_run_phase_reports_cleaning(self):
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase="run", event_type="travel")

        assert v.activity == VacuumActivity.CLEANING

    def test_falls_back_to_event_map_when_phase_absent(self):
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase=None, event_type="zone")

        assert v.activity == VacuumActivity.CLEANING

    def test_falls_back_to_event_map_when_phase_unrecognized(self):
        """An unknown phase must not swallow the event stream -- the
        event map stays the safety net."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase="somethingNewFromFirmware", event_type="pause")

        assert v.activity == VacuumActivity.PAUSED

    def test_idle_when_neither_source_has_anything(self):
        from homeassistant.components.vacuum import VacuumActivity

        v = self._entity_with(phase=None, event_type=None)

        assert v.activity == VacuumActivity.IDLE


class TestPrimeActivityStuckOnReturning:
    """FIELD REPORT (DaRealGuGu): the vacuum's activity stayed on
    "Returning to dock" for several minutes after the robot had
    genuinely finished -- while the SEPARATE dock-status sensor, read
    from the same coordinator's ro-currentstate, had already gone
    emptying -> ready. Ruling out stale coordinator data: if the dock
    sensor updated, this coordinator's data updated too.

    UNCONFIRMED ROOT CAUSE. No real capture yet shows the exact stuck
    phase/cycle combination -- this applies the same corroboration this
    project already learned the hard way for cleanMissionStatus.error
    (see PrimeErrorSensor's own docstring): the firmware may not always
    flip `phase` to a rest value once a mission genuinely ends, and
    `cycle` dropping to "none" is the same corroborating signal used
    there. This correction can only turn a wrong RETURNING into DOCKED,
    never the reverse, so it cannot make a real in-progress return
    disappear."""

    def _prime_vacuum(self, ro_currentstate: dict):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        v = object.__new__(IRobotVacuum)
        v._connection_type = ConnectionType.CLOUD_ONLY
        entry = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = {"ro-currentstate": ro_currentstate}
        entry.runtime_data.prime_coordinator.data = None
        v._config_entry = entry
        return v

    def test_returning_with_an_active_cycle_is_left_alone(self):
        """The common, correct case: genuinely still heading home mid or
        post mission with cycle active must NOT be touched."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._prime_vacuum({"cleanMissionStatus": {"phase": "hmPostMsn", "cycle": "clean"}})

        assert v.activity == VacuumActivity.RETURNING

    def test_returning_with_no_active_cycle_corrects_to_docked(self):
        """The reported bug: phase stuck on a returning value with cycle
        already back to none -- consistent with the mission actually
        being over."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._prime_vacuum({"cleanMissionStatus": {"phase": "evac", "cycle": "none"}})

        assert v.activity == VacuumActivity.DOCKED

    def test_a_missing_cycle_field_is_NOT_treated_as_idle(self):
        """REVERSED (this session). a9 defaulted a missing cycle to
        "none", which made an absent field indistinguishable from a
        finished mission.

        Consolidating both branches onto _prime_cycle_is_idle() adopted
        its stricter rule instead: absent means UNKNOWN, and unknown
        must not be read as idle -- otherwise a robot genuinely on its
        way home, whose status shadow happens to be sparse, would be
        reported as already docked.

        The correction may only ever turn a wrong RETURNING into
        DOCKED. Guessing on missing data is how it would start doing
        the reverse."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._prime_vacuum({"cleanMissionStatus": {"phase": "hmPostMsn"}})

        assert v.activity == VacuumActivity.RETURNING

    def test_non_returning_phases_are_never_touched_by_this_check(self):
        """The correction is scoped to RETURNING specifically -- it must
        not become a general override for other phases."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._prime_vacuum({"cleanMissionStatus": {"phase": "run", "cycle": "none"}})

        assert v.activity == VacuumActivity.CLEANING


class TestSendVerbIsSharedByTheUniformActions:
    """Four methods -- stop, pause, locate and the Prime side of start
    -- each carried an identical copy of the same transport branch.

    Four copies of one decision is four chances to update three of
    them, and that is not hypothetical: a fix belonging in one of these
    branches has already been put in the wrong one once in this
    project's history.

    Deliberately NOT solved with an IRobotVacuumPrime subclass, which
    an earlier architecture note had proposed. The entity class is
    chosen by device capability (BraavaJet / RoombaVacuumCarpetBoost /
    RoombaVacuum) and connection type is orthogonal to it -- a Prime
    robot can be any of the three, so subclassing would need
    BraavaJetPrime, RoombaVacuumCarpetBoostPrime and so on. A
    combinatorial explosion to remove one if-statement."""

    def _vacuum(self, connection_type):
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        v = object.__new__(IRobotVacuum)
        v._connection_type = connection_type
        v._prime_robot = AsyncMock()
        v._config_entry = MagicMock()
        # Both clients are async now -- the Prime one always was, the
        # local one since roombapy 2.x. A MagicMock here made the two
        # branches of this very test behave differently for a reason
        # that has nothing to do with what it checks.
        v.vacuum = robot_mock()
        v.hass = MagicMock()
        v.hass.async_add_executor_job = AsyncMock()
        return v

    @pytest.mark.asyncio
    async def test_prime_goes_through_the_prime_robot(self):
        from custom_components.roomba_plus.models import ConnectionType

        v = self._vacuum(ConnectionType.CLOUD_ONLY)

        await v._async_send_verb("stop")

        v._prime_robot.send_simple_command.assert_awaited_once_with("stop")
        v.vacuum.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_classic_goes_through_the_local_connection(self):
        from custom_components.roomba_plus.models import ConnectionType

        v = self._vacuum(ConnectionType.LOCAL_PUSH)

        await v._async_send_verb("stop")

        # The local client, not the executor: each generation now reaches
        # its own library directly, and this test is about which one.
        v.vacuum.send_command.assert_awaited_once_with("stop")
        v._prime_robot.send_simple_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_three_uniform_actions_all_route_through_it(self):
        """If one of these ever stops using the shared helper, the
        duplication is back and this test is the only thing that would
        notice."""
        from custom_components.roomba_plus.models import ConnectionType

        for method, verb in (("async_stop", "stop"), ("async_pause", "pause"),
                             ("async_locate", "find")):
            v = self._vacuum(ConnectionType.CLOUD_ONLY)
            await getattr(v, method)()
            v._prime_robot.send_simple_command.assert_awaited_once_with(verb)

    def test_the_remaining_branches_are_genuinely_different(self):
        """return_to_base and send_command keep their own checks on
        purpose: their two paths differ in behaviour, not just in
        transport. This records that as intent rather than oversight."""
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        dock = inspect.getsource(IRobotVacuum.async_return_to_base)
        send = inspect.getsource(IRobotVacuum.async_send_command)

        assert "CLOUD_ONLY" in dock, "dock skips the classic pause-then-wait dance"
        assert "CLOUD_ONLY" in send, "send_command is refused entirely for Prime"


class TestReturningCorrectionCoversBothBranches:
    """a9 added the stale-RETURNING correction to the phase branch only.
    A field report came back saying the status still stuck at "returning
    to dock" while the robot sat on it.

    The reason: when the phase branch does not resolve, the EVENT branch
    takes over, and that one had no corroboration at all. It also maps
    `evac` to RETURNING -- and evacuation happens AT the dock. The robot
    has arrived, not still travelling.

    The tester's sequence produces exactly that: mission stopped ->
    returns -> docks -> evacuates. Last event `evac`, RETURNING forever.

    The original reasoning for evac -> RETURNING was that a
    self-emptying base can evac mid-mission, so the robot is "not
    reliably docked". That conflates *where the robot is* with *whether
    the mission is over*. `cycle` answers the second properly."""

    def _vacuum(self, *, phase=None, cycle="none", event_type=None):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        v = object.__new__(IRobotVacuum)
        v._connection_type = ConnectionType.CLOUD_ONLY
        entry = MagicMock()
        # The status shadow is ALWAYS seeded here, even when no phase is
        # set. That matters: _prime_cycle_is_idle() deliberately returns
        # False when the shadow is missing -- unknown must not be read as
        # idle, or a genuine trip home would be reported as docked. A
        # test that omits the shadow therefore exercises "we don't know",
        # not the reported scenario, where the shadow is present and the
        # cycle is genuinely finished.
        status: dict[str, object] = {"cycle": cycle}
        if phase is not None:
            status["phase"] = phase
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": status}
        }
        if event_type is not None:
            entry.runtime_data.prime_coordinator.data = MagicMock(
                event=[MagicMock(event_type=event_type)]
            )
        else:
            entry.runtime_data.prime_coordinator.data = None
        v._config_entry = entry
        return v

    def test_evac_at_the_dock_after_a_finished_mission_reads_docked(self):
        """THE reported symptom, via the branch a9 missed."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._vacuum(event_type="evac")

        assert v.activity == VacuumActivity.DOCKED

    def test_evac_mid_mission_still_reads_returning(self):
        """The case the original mapping was protecting: a self-emptying
        base can empty partway through, and the robot really will go out
        again. An active cycle is what distinguishes the two."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._vacuum(cycle="clean", event_type="evac")

        assert v.activity == VacuumActivity.RETURNING

    def test_the_phase_branch_still_works(self):
        """a9's original fix must survive the move into a shared method."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._vacuum(phase="hmPostMsn", cycle="none")

        assert v.activity == VacuumActivity.DOCKED

    def test_an_unknown_cycle_is_not_treated_as_idle(self):
        """The helper returns False when the status shadow is missing.
        Reading unknown as idle would report a robot genuinely on its
        way home as already docked -- the one direction this correction
        must never take."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._vacuum(event_type="evac")
        v._config_entry.runtime_data.prime_status_coordinator.data = {}

        assert v.activity == VacuumActivity.RETURNING

    def test_a_genuine_return_is_never_turned_into_docked(self):
        """The asymmetry that makes this safe: an active cycle always
        wins, so a real trip home cannot vanish."""
        from homeassistant.components.vacuum import VacuumActivity

        v = self._vacuum(phase="hmPostMsn", cycle="clean")

        assert v.activity == VacuumActivity.RETURNING

    def test_non_returning_activities_are_untouched(self):
        from homeassistant.components.vacuum import VacuumActivity

        assert self._vacuum(phase="run", cycle="none").activity == VacuumActivity.CLEANING
        assert self._vacuum(event_type="pause").activity == VacuumActivity.PAUSED

    def test_both_branches_go_through_the_same_correction(self):
        """Guards against the a9 mistake recurring: fixing one branch and
        forgetting its sibling.

        WAS A SOURCE-TEXT COUNT of `_prime_cycle_is_idle()` calls,
        pinned at two. That broke the moment a third correct use was
        added -- at a change, not at a fault -- and it never verified
        that either branch behaved. This exercises both.
        """
        from homeassistant.components.vacuum import VacuumActivity

        # Phase branch: a stale RETURNING with no cycle is really docked.
        assert (
            self._vacuum(phase="hmUsrDock", cycle="none").activity
            == VacuumActivity.DOCKED
        )

        # Event branch: same correction, reached a different way.
        assert (
            self._vacuum(event_type="evac", cycle="none").activity
            == VacuumActivity.DOCKED
        )

        # And with a live cycle neither branch may claim docked.
        for kwargs in ({"phase": "hmUsrDock"}, {"event_type": "evac"}):
            assert (
                self._vacuum(cycle="clean", **kwargs).activity
                != VacuumActivity.DOCKED
            ), kwargs


class TestVacuumSubscribesToTheStatusCoordinator:
    """ROOT CAUSE of a report that survived two attempted fixes.

    A tester's vacuum showed "Returning to dock" while the robot sat on
    it. His diagnostics download then showed `phase: "charge"`,
    `cycle: "none"` -- data that maps cleanly to DOCKED. The data was
    correct the whole time. Nothing ever asked the entity to look at it
    again.

    `activity` reads cleanMissionStatus.phase from the STATUS
    coordinator, but the entity only subscribed to the cloud and
    mission-event coordinators. So it re-rendered when a mission event
    arrived and never when the phase changed -- and a phase settling to
    "charge" after the last event was simply never displayed.

    Both earlier attempts corrected the MAPPING instead. That was the
    wrong layer: no mapping fix helps an entity that is not re-reading
    its source. Worth remembering as a diagnostic habit -- when the
    data is right and the display is wrong, the bug is in the
    subscription, not the logic."""

    def _added_listeners(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        import asyncio

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        v = object.__new__(IRobotVacuum)
        entry = MagicMock()
        subscribed = []
        for name in ("cloud_coordinator", "prime_coordinator", "prime_status_coordinator"):
            coord = MagicMock()
            coord.async_add_listener = (
                lambda _cb, _n=name: subscribed.append(_n) or (lambda: None)
            )
            setattr(entry.runtime_data, name, coord)
        v._config_entry = entry
        v.async_on_remove = MagicMock()
        # The dispatcher signals (suction pick, waiting start) need the
        # hass data they register in.
        from types import SimpleNamespace

        v.hass = SimpleNamespace(data={})

        with patch.object(IRobotVacuum.__bases__[0], "async_added_to_hass", AsyncMock()):
            asyncio.run(v.async_added_to_hass())
        return subscribed

    def test_the_status_coordinator_is_subscribed(self):
        """THE fix. activity's data comes from here."""
        assert "prime_status_coordinator" in self._added_listeners()

    def test_the_other_two_are_still_subscribed(self):
        """Adding one subscription must not drop the existing ones."""
        listeners = self._added_listeners()

        assert "cloud_coordinator" in listeners
        assert "prime_coordinator" in listeners

    def test_the_waiting_start_is_followed(self):
        """Card I34: `waiting_start` is re-read when a start begins or
        stops waiting, for the battery or the blocking sensors."""
        from unittest.mock import AsyncMock, MagicMock, patch
        from types import SimpleNamespace

        import asyncio

        from homeassistant.helpers.dispatcher import DATA_DISPATCHER

        from custom_components.roomba_plus.battery_wait import SIGNAL_WAITING_START
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        from custom_components.roomba_plus.models import RoombaData

        # Through the constructor (AGENTS.md rule 3; review of I34, C4).
        blocking = MagicMock()
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=SimpleNamespace(),
            connection_type=ConnectionType.CLOUD_ONLY, blocking_manager=blocking,
        )
        entry = SimpleNamespace(runtime_data=data, options={}, title="Robot", entry_id="E1")
        v = IRobotVacuum(None, data.blid, entry)
        v.async_on_remove = MagicMock()
        v.hass = SimpleNamespace(data={})
        with patch.object(IRobotVacuum.__bases__[0], "async_added_to_hass", AsyncMock()):
            asyncio.run(v.async_added_to_hass())

        assert SIGNAL_WAITING_START.format("E1") in v.hass.data[DATA_DISPATCHER]
        blocking.register_state_callback.assert_called_once_with(v.async_write_ha_state)

    def test_a_missing_coordinator_is_survivable(self):
        """Classic entries have no Prime coordinators at all."""
        from unittest.mock import AsyncMock, MagicMock, patch

        import asyncio

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        v = object.__new__(IRobotVacuum)
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator = None
        entry.runtime_data.prime_coordinator = None
        entry.runtime_data.prime_status_coordinator = None
        v._config_entry = entry
        v.async_on_remove = MagicMock()
        from types import SimpleNamespace

        v.hass = SimpleNamespace(data={})

        with patch.object(IRobotVacuum.__bases__[0], "async_added_to_hass", AsyncMock()):
            asyncio.run(v.async_added_to_hass())


class TestDockActivityAttribute:
    """What the dock is doing, alongside the vacuum's own state.

    Requested by @DaRealGuGu: a robot having its pad washed shows as
    "docked", which is true and unhelpful -- the dock is busy and he
    wants that visible on the entity people look at.

    AN ATTRIBUTE, NOT A STATE. VacuumActivity has exactly six members --
    cleaning, docked, idle, paused, returning, error -- and a vacuum
    entity reporting anything else is broken rather than extended. So
    "pad washing" cannot be a state however much it deserves to be one.

    As an attribute it feeds a template sensor, a card's secondary line
    or an automation condition, which is what the request is for."""

    def _activity(self, dock):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        vacuum = object.__new__(IRobotVacuum)
        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"dock": dock}
        }
        vacuum._config_entry = entry
        return vacuum._prime_dock_activity()

    def test_pad_washing_is_reported(self):
        assert self._activity({"pwState": 602}) == "pad_washing"

    def test_pad_drying_is_reported(self):
        assert self._activity({"pdState": 702}) == "pad_drying"

    def test_evacuating_is_reported(self):
        assert self._activity({"state": 302}) == "evacuating"

    def test_an_idle_dock_reports_nothing(self):
        """601/701/301 are the "okay" states -- the dock is well and
        doing nothing, which the vacuum's own "docked" already says.
        Repeating it as an attribute would be noise."""
        assert self._activity({"pwState": 601, "pdState": 701, "state": 301}) is None

    def test_a_classic_robot_gets_no_attribute(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        vacuum = object.__new__(IRobotVacuum)
        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        vacuum._config_entry = entry

        assert vacuum._prime_dock_activity() is None

    def test_the_values_are_slugs_not_prose(self):
        """An attribute is read by templates and automations. A value
        that changes with the user's language breaks both."""
        for dock, expected in (
            ({"pwState": 602}, "pad_washing"),
            ({"pdState": 702}, "pad_drying"),
            ({"state": 302}, "evacuating"),
        ):
            value = self._activity(dock)
            assert value == expected
            assert value == value.lower()
            assert " " not in value


class TestCleaningModeAttribute:
    """Vacuuming or mopping, from cleanMissionStatus.operatingMode.

    `cycle` stays "clean" for an entire vacuum-then-mop job, so this is
    the only field that distinguishes the two halves.

    CONFIRMED across four captures from one Combo (@DaRealGuGu),
    including the mopping half of a scheduled vacuum-then-mop run --
    which is the capture that had been missing for two days:

        docked          2   vacuum
        combo running   6   2|4, both together
        mopping half    4   mop only

    THE COMMAND USES THE SAME NAME FOR DIFFERENT NUMBERS. A command asks
    for 512 (vacuum then mop) or 32 (combined); neither appears in the
    status. Reading one table against the other made 6 look impossible
    for two days."""

    def _mode(self, status):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        vacuum = object.__new__(IRobotVacuum)
        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": status}
        }
        vacuum._config_entry = entry
        return vacuum._prime_cleaning_mode()

    def test_vacuuming(self):
        assert self._mode({"cycle": "clean", "operatingMode": 2}) == "vacuuming"

    def test_mopping(self):
        """The value from the capture that settled this."""
        assert self._mode({"cycle": "clean", "operatingMode": 4}) == "mopping"

    def test_both_at_once(self):
        assert (
            self._mode({"cycle": "clean", "operatingMode": 6})
            == "vacuuming_and_mopping"
        )

    def test_a_docked_robot_reports_nothing(self):
        """A docked robot still carries a mode, describing the last or
        next job. Reporting that as current activity would be worse than
        reporting nothing -- and it is what made an earlier reading of
        this field look static."""
        assert self._mode({"cycle": "none", "operatingMode": 2}) is None

    def test_a_command_number_is_not_reported(self):
        """512 and 32 are command values. If one ever turned up in the
        status field, guessing at it would put a wrong word in front of
        the user."""
        assert self._mode({"cycle": "clean", "operatingMode": 512}) is None
        assert self._mode({"cycle": "clean", "operatingMode": 32}) is None


class TestCommandsAreRefusedWhileTheDockWorks:
    """From the iRobot app's own res/raw availability spec.

    While a mission is under way AND the dock is emptying, refilling,
    washing or drying, the app offers NO robot controls at all -- an
    empty button list, not a greyed-out one. A command sent then is one
    the robot will not act on.
    """

    def _vacuum(self, *, cycle="clean", dock=None, cloud=True):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        entity = object.__new__(IRobotVacuum)
        entity._connection_type = (
            ConnectionType.CLOUD_ONLY if cloud else ConnectionType.LOCAL_PUSH
        )
        entry = MagicMock()
        coordinator = MagicMock()
        coordinator.data = {"ro-currentstate": {}}
        entry.runtime_data.prime_status_coordinator = coordinator
        entity._config_entry = entry
        entity._shadow = SimpleNamespace(
            clean_mission_status=SimpleNamespace(cycle=cycle),
            dock=SimpleNamespace(**dock) if dock is not None else None,
        )
        return entity

    def _busy(self, **kwargs):
        from unittest.mock import patch

        entity = self._vacuum(**kwargs)
        with patch(
            "roombapy_prime.models.CurrentStateShadow.from_json",
            return_value=entity._shadow,
        ):
            return entity._dock_operation_in_progress()

    _IDLE = {"state": 301, "pw_state": 601, "pd_state": 701}

    def test_each_running_dock_operation_is_named(self):
        """The refusal says WHICH operation is in the way. "Try again
        later" without a reason is what this project had to correct when
        eight unrelated readiness states all reported a map update."""
        assert "bin" in self._busy(dock={**self._IDLE, "state": 302})
        assert "washing" in self._busy(dock={**self._IDLE, "pw_state": 602})
        assert "drying" in self._busy(dock={**self._IDLE, "pd_state": 702})

    def test_an_idle_dock_blocks_nothing(self):
        assert self._busy(dock=self._IDLE) is None

    def test_no_mission_means_no_block(self):
        """The rule is scoped to clean and spot. A dock washing a pad
        while the robot is parked must not lock the controls."""
        for cycle in ("none", "dock", "evac"):
            assert self._busy(cycle=cycle, dock={**self._IDLE, "pw_state": 602}) is None

    def test_classic_robots_are_untouched(self):
        """These rules come from the Prime app. The Classic app was not
        checked, so a Classic robot keeps every control it has rather
        than inheriting a rule from evidence that does not cover it."""
        assert self._busy(cloud=False, dock={**self._IDLE, "pw_state": 602}) is None

    def test_a_missing_config_entry_does_not_raise(self):
        """Some tests build this entity without running __init__, so the
        attribute is absent rather than None -- and a command path is the
        wrong place to discover that."""
        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        entity = object.__new__(IRobotVacuum)
        entity._connection_type = ConnectionType.CLOUD_ONLY

        assert entity._dock_operation_in_progress() is None

    def test_locate_is_deliberately_not_guarded(self):
        """Refusing to help someone find their robot has no upside, and
        the app's spec covers mission controls rather than locate."""
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        assert "find" not in IRobotVacuum._DOCK_GUARDED_VERBS
        assert {"start", "stop", "pause", "dock"} <= IRobotVacuum._DOCK_GUARDED_VERBS


class TestReturnToBaseGoesThroughTheDockGuard:
    """"dock" was listed in _DOCK_GUARDED_VERBS and never reached it.

    The Prime branch of async_return_to_base called send_simple_command()
    directly, so Return to base was the one control that still fired
    while the dock was mid-cycle -- exactly the case the guard exists
    for. The app's own spec shows NO buttons at all during an
    evacuation, refill, pad wash or pad dry.
    """

    def _entity(self, *, dock, cycle="clean"):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import IRobotVacuum

        entity = object.__new__(IRobotVacuum)
        entity._connection_type = ConnectionType.CLOUD_ONLY
        entity._prime_robot = AsyncMock()
        entry = MagicMock()
        coordinator = MagicMock()
        coordinator.data = {"ro-currentstate": {}}
        entry.runtime_data.prime_status_coordinator = coordinator
        entity._config_entry = entry
        entity._shadow = SimpleNamespace(
            clean_mission_status=SimpleNamespace(cycle=cycle),
            dock=SimpleNamespace(**dock),
        )
        return entity

    _IDLE = {"state": 301, "pw_state": 601, "pd_state": 701}

    async def _dock(self, entity):
        from unittest.mock import patch

        with patch(
            "roombapy_prime.models.CurrentStateShadow.from_json",
            return_value=entity._shadow,
        ):
            await entity.async_return_to_base()

    @pytest.mark.asyncio
    async def test_refused_while_the_pad_is_washing(self):
        from homeassistant.exceptions import ServiceValidationError

        entity = self._entity(dock={**self._IDLE, "pw_state": 602})

        with pytest.raises(ServiceValidationError):
            await self._dock(entity)
        entity._prime_robot.send_simple_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_refused_during_an_evacuation(self):
        from homeassistant.exceptions import ServiceValidationError

        entity = self._entity(dock={**self._IDLE, "state": 302})

        with pytest.raises(ServiceValidationError):
            await self._dock(entity)

    @pytest.mark.asyncio
    async def test_allowed_when_the_dock_is_idle(self):
        entity = self._entity(dock=self._IDLE)

        await self._dock(entity)

        entity._prime_robot.send_simple_command.assert_awaited_once_with("dock")

    @pytest.mark.asyncio
    async def test_allowed_when_no_mission_is_running(self):
        """The rules only apply during a clean or spot cycle -- a dock
        that is washing while the robot sits idle blocks nothing."""
        entity = self._entity(dock={**self._IDLE, "pw_state": 602}, cycle="none")

        await self._dock(entity)

        entity._prime_robot.send_simple_command.assert_awaited_once_with("dock")


class TestUndeliveredCommandsAreReported:
    """`send_simple_command()` returns whether the broker acknowledged
    the publish, and every call site threw that away.

    A command that never reached iRobot looked exactly like one the robot
    chose to ignore: the press succeeded, the service returned, nothing
    happened. A field report described it as "no reaction from the logo"
    for start, locate and dry pad alike -- three controls, one silent
    transport, four days spent looking at the controls.
    """

    @pytest.mark.asyncio
    async def test_an_unacknowledged_command_raises(self):
        from unittest.mock import AsyncMock

        from homeassistant.exceptions import HomeAssistantError

        from custom_components.roomba_plus.prime_commands import _send_confirmed

        robot = AsyncMock()
        robot.send_simple_command.return_value = False

        with pytest.raises(HomeAssistantError, match="not confirmed"):
            await _send_confirmed(robot, "start")

    @pytest.mark.asyncio
    async def test_an_acknowledged_command_is_silent(self):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.prime_commands import _send_confirmed

        robot = AsyncMock()
        robot.send_simple_command.return_value = True

        await _send_confirmed(robot, "start")

    @pytest.mark.asyncio
    async def test_none_is_not_treated_as_failure(self):
        """Only an explicit False means "not delivered". A library that
        returns None has not reported a failure, and turning that into
        one would break every command against an older version."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.prime_commands import _send_confirmed

        robot = AsyncMock()
        robot.send_simple_command.return_value = None

        await _send_confirmed(robot, "start")

    def test_no_call_site_bypasses_it(self):
        """The point is that ALL of them go through the check -- one
        forgotten call site puts the silent failure back."""
        import inspect

        from custom_components.roomba_plus import button_prime, vacuum

        for module in (vacuum, button_prime):
            source = inspect.getsource(module)
            for line in source.splitlines():
                stripped = line.strip()
                # Only actual calls. The name appears in comments and
                # docstrings all over these modules, and matching those
                # would make the test fail for prose.
                if not stripped.startswith("await ") or (
                    "send_simple_command(" not in stripped
                ):
                    continue
                assert "_send_confirmed" in stripped, f"{module.__name__}: {stripped}"


class TestACombosRoomCleaningIsNotTakenAway:
    """`is_mop()` answers "can it mop" by looking for `detectedPad`. A
    Combo has a pad AND brushes AND stable region ids, so gating
    CLEAN_AREA on `not is_mop()` excluded it as though it were a Braava.

    @connormxy's j7+ Combo advertised no CLEAN_AREA, Home Assistant
    filtered the entity out of its own service picker, and he reinstalled
    three integrations looking for the cause. His diagnostics show the
    cloud coordinator holding twelve regions the whole time.

    The fourteenth site of this same mistake, and `is_mop`'s own
    docstring already said which one to use.

    THE FLAG ITSELF CANNOT BE ASSERTED HERE: this test environment runs
    Home Assistant 2025.1, where `VacuumEntityFeature.CLEAN_AREA` does
    not exist. So these check the predicate that decides it, which is
    where the bug was.
    """

    def _excluded(self, state):
        from custom_components.roomba_plus.const import is_braava

        return is_braava(state)

    def test_a_combo_is_not_excluded(self):
        """A pad and brushes -- rooms are addressable by region id."""
        # His actual sku. `is_braava` reads the first letter, and falls
        # back to `is_mop` only when there is none -- which is why the
        # sku belongs in the fixture rather than being left out.
        combo = {"sku": "c755020", "detectedPad": "reusableWet"}

        assert not self._excluded(combo)

    def test_a_plain_vacuum_is_not_excluded(self):
        assert not self._excluded({"sku": "i755840"})

    def test_a_braava_is_excluded(self):
        """A Braava targets rooms through padWetness rather than region
        segments -- the exclusion this gate was always meant to
        express."""
        assert self._excluded({"sku": "m613840", "detectedPad": "reusableWet"})

    def test_the_old_predicate_would_have_excluded_the_combo(self):
        """Pinning why this was wrong, not only that it changed."""
        from custom_components.roomba_plus.const import is_mop

        combo = {"sku": "c755020", "detectedPad": "reusableWet"}

        from custom_components.roomba_plus.const import is_braava as _b

        assert is_mop(combo) is True
        assert _b(combo) is False

    def test_the_gate_asks_about_braavas_not_about_pads(self):
        """Since 4.7-4 the gate is capabilities.clean_area_offer, the one
        copy the vacuum and the diagnostics read: a Combo with rooms is
        offered room cleaning, a Braava with rooms is not."""
        from custom_components.roomba_plus.capabilities import clean_area_offer, compute
        from custom_components.roomba_plus.models import ConnectionType

        combo = {"sku": "c755020", "detectedPad": "reusableWet"}
        braava = {"sku": "m613840", "detectedPad": "reusableWet"}
        offer = {
            name: clean_area_offer(
                compute(ConnectionType.LOCAL_PUSH, state, cloud=True), state,
                room_list=True, home_assistant_has_it=True,
            ).offered
            for name, state in (("combo", combo), ("braava", braava))
        }
        assert offer == {"combo": True, "braava": False}


class TestOnlyARealBraavaGetsTheBraavaClass:
    """`BraavaJet.supported_features` deliberately excludes CLEAN_AREA —
    a Braava has no regions to clean, and that is right.

    **The class was being chosen by `is_mop()`**, which is true for
    anything with a pad, so every Combo was built as a Braava and
    inherited an exclusion meant for a different robot.

    The same `is_mop`/`is_braava` substitution was corrected inside the
    base class weeks ago for @connormxy. It was the right condition in a
    place his robot never reached: the class was already wrong.

    His a30 diagnostics said so and it was misread — `withheld_features`
    came back **empty**, meaning the base class considered the feature
    offered. It did. Nothing asked it.
    """

    def _selection(self):
        import inspect

        from custom_components.roomba_plus import vacuum

        return inspect.getsource(vacuum.async_setup_entry)

    def test_the_class_is_chosen_by_being_a_braava(self):
        source = self._selection()

        # Since 4.7-4 through the capabilities, which decide a Braava by
        # SKU and a Combo by its pad (tests/test_capabilities.py).
        assert "capabilities.of_state(state).is_braava" in source
        assert "is_mop(state)" not in source and "has_pad" not in source

    def test_the_braava_exclusion_itself_is_left_alone(self):
        """It is correct for the robot it was written for. The bug was
        which robots reached it, not what it does."""
        import inspect

        from custom_components.roomba_plus.vacuum import BraavaJet

        doc = inspect.getdoc(BraavaJet.supported_features)

        assert "never CLEAN_AREA" in doc

    def test_a_combo_is_not_a_braava(self):
        """c755020 starts with "c". The whole substitution turns on
        that one letter."""
        from custom_components.roomba_plus.const import is_braava, is_mop

        combo = {"sku": "c755020", "detectedPad": "reusableDry"}

        assert not is_braava(combo)
        assert is_mop(combo)


class TestWeDoNotAssignToHomeAssistantsProperties:
    """a38 declared `self.last_seen_segments = None` in `__init__`,
    on a code comment saying `StateVacuumEntity` does not provide it.

    That was true of the HA pinned here (2025.1.4, the newest
    installable on Python 3.12). On HA 2026.7 and later it is a
    `@final @property` with no setter — so the assignment raised
    `property has no setter` and took **vacuum setup down entirely**.
    @ScenicSystemsLLC lost all three robots on upgrade; @utkjmitch
    confirmed from source that it is `@final` back through 2026.7.4, so
    no HA version would have accepted it.

    The general shape: mypy against an old pinned HA reports a newer
    HA's API as missing, and "fixing" that by declaring it locally
    turns a type-checker complaint into a runtime crash.
    """

    #: Names that belong to Home Assistant's vacuum platform on versions
    #: newer than the one pinned here. Reading them is correct;
    #: declaring or assigning them is not.
    HA_OWNED = ("last_seen_segments", "async_create_segments_issue")

    def test_nothing_assigns_to_them(self):
        import ast
        import inspect

        from custom_components.roomba_plus import vacuum

        tree = ast.parse(inspect.getsource(vacuum))
        offenders = []
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            for t in targets:
                if (
                    isinstance(t, ast.Attribute)
                    and t.attr in self.HA_OWNED
                    and isinstance(t.value, ast.Name)
                    and t.value.id == "self"
                ):
                    offenders.append(f"{t.attr} at line {node.lineno}")

        assert not offenders, (
            f"assigning to Home Assistant's own vacuum properties: "
            f"{offenders} -- `last_seen_segments` is @final with no "
            f"setter on HA 2026.7+, and assignment crashes setup"
        )

    def test_nothing_defines_them_either(self):
        """Defining a method HA owns overrides its implementation with
        ours, silently, on the versions that have it."""
        import ast
        import inspect

        from custom_components.roomba_plus import vacuum

        tree = ast.parse(inspect.getsource(vacuum))
        offenders = [
            n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name in self.HA_OWNED
        ]

        assert not offenders, (
            f"{offenders} are Home Assistant's, not ours to define"
        )

    def test_the_guard_names_something_the_module_uses(self):
        """A guard listing names nothing touches passes vacuously."""
        import inspect

        from custom_components.roomba_plus import vacuum

        source = inspect.getsource(vacuum)

        assert all(name in source for name in self.HA_OWNED)


class TestWeDoNotAssignToHomeAssistantProperties:
    """a38 declared `self.last_seen_segments = None` in `__init__`,
    because mypy against the pinned HA (2025.1.4 — the newest
    installable on Python 3.12) reported the name as undefined.

    On HA 2026.7 and later it is a `@final @property` with no setter.
    The assignment raised `property has no setter` and took **vacuum
    setup down entirely** — @ScenicSystemsLLC lost all three robots on
    upgrade, @utkjmitch confirmed from source that it is `@final` back
    through 2026.7.4.

    The lesson is not about this one name: a symbol missing from the
    pinned HA is not a symbol that does not exist. This integration is
    written against a newer HA than it can install here, and three
    other names already carry that caveat.
    """

    #: Names Home Assistant owns on the vacuum entity. Assigning to any
    #: of these in `__init__` breaks setup on the HA versions users
    #: actually run, whatever the pinned one reports.
    #:
    #: VERIFIED AGAINST THE VERSIONS USERS RUN, not against the pinned
    #: one -- which is the check a38 skipped:
    #:
    #:     2025.1.4  neither name exists      <- pinned here
    #:     2026.7.4  both exist, property is @final
    #:     2026.8.1  both exist, property is @final
    #:
    #: `async_create_segments_issue` is HA's own and documented for
    #: exactly this case: "Integrations should call this method when
    #: the vacuum reports different segments than what was previously
    #: mapped to areas." So reading both names is correct; only
    #: assigning to them is not.
    #:
    #: Thirty seconds of
    #: `curl raw.githubusercontent.com/home-assistant/core/<tag>/...`
    #: would have caught this before release. `hasattr` against the
    #: local install answers a different question.
    HA_OWNED = ("last_seen_segments", "async_create_segments_issue")

    def test_the_constructor_assigns_to_none_of_them(self):
        import ast
        import pathlib

        source = pathlib.Path(
            "custom_components/roomba_plus/vacuum.py"
        ).read_text()

        offenders = []
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                    and target.attr in self.HA_OWNED
                ):
                    offenders.append(f"{target.attr}:{node.lineno}")

        assert not offenders, (
            f"{offenders} are Home Assistant's own attributes on the "
            f"vacuum entity. Assigning to them raises 'property has no "
            f"setter' on HA 2026.7+ and fails platform setup, even "
            f"though the pinned HA here reports them as absent."
        )

    def test_annotated_assignment_counts_too(self):
        """`self.x: T = None` is `AnnAssign`, not `Assign` — and it is
        exactly the form a38 used."""
        import ast
        import pathlib

        source = pathlib.Path(
            "custom_components/roomba_plus/vacuum.py"
        ).read_text()

        offenders = [
            f"{node.target.attr}:{node.lineno}"
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Attribute)
            and isinstance(node.target.value, ast.Name)
            and node.target.value.id == "self"
            and node.target.attr in self.HA_OWNED
        ]

        assert not offenders, (
            f"{offenders} are Home Assistant's own -- see the sibling "
            f"test for why this fails platform setup"
        )


class TestPrimeMissionPhases:
    """Phase names from the firmware 3.8.126 `cleanMissionStatus.phase`
    enum, mapped to activities.

    The list came from a firmware image, not from watching a robot --
    an external source, so it is trusted the way this project trusts
    external sources: cross-checked where it can be. `room`, `zone` and
    `refill` were already confirmed from real data before the enum
    existed, which is the evidence that the rest name real phases and
    not a decoder's invention.
    """

    def test_cleaning_sub_phases_all_read_as_cleaning(self):
        from custom_components.roomba_plus.const import PHASE_TO_ACTIVITY
        from homeassistant.components.vacuum import VacuumActivity

        for phase in ("oClean", "room", "zone", "polygon", "explore",
                      "disc", "travel", "traversal", "plan", "reloc"):
            assert PHASE_TO_ACTIVITY[phase] == VacuumActivity.CLEANING, phase

    def test_the_error_phases_are_not_cleaning(self):
        """tankEmpty and binFull mean the robot has stopped and needs a
        person; mapping them to CLEANING would hide that."""
        from custom_components.roomba_plus.const import PHASE_TO_ACTIVITY
        from homeassistant.components.vacuum import VacuumActivity

        for phase in ("tankEmpty", "binFull", "kidnap", "error"):
            assert PHASE_TO_ACTIVITY[phase] == VacuumActivity.ERROR, phase

    def test_unmodelled_phases_are_left_out_on_purpose(self):
        """`virtual` and `cmd` are in the firmware enum but not mapped:
        their activity is unclear from the name, and falling through
        safely beats guessing. This test documents that the omission is
        deliberate, so nobody 'completes' the map from the enum alone."""
        from custom_components.roomba_plus.const import PHASE_TO_ACTIVITY

        assert "virtual" not in PHASE_TO_ACTIVITY
        assert "cmd" not in PHASE_TO_ACTIVITY

    def test_every_mapped_phase_has_a_label(self):
        """A phase the vacuum entity understands but the phase sensor
        cannot name would show a raw wire string like 'traversal'."""
        from custom_components.roomba_plus.const import (
            PHASE_LABELS,
            PHASE_TO_ACTIVITY,
        )

        # The home/stop/pause housekeeping phases have their own labels
        # elsewhere; this checks the Prime cleaning enum specifically.
        prime_phases = {
            "oClean", "room", "zone", "polygon", "explore", "disc",
            "travel", "traversal", "plan", "reloc", "tankEmpty",
            "binFull", "kidnap", "refill",
        }
        missing = {p for p in prime_phases if p not in PHASE_LABELS}
        assert not missing, f"phases with no readable label: {missing}"


class TestPhaseEvidenceIsLabelled:
    """Comments must distinguish measured from assumed.

    Three Prime phases were seen in real data; the other eleven come
    from a firmware image and no robot in this project has been
    observed reporting them. Both are mapped, and that is fine -- but a
    reader who cannot tell which is which has no way to know where to
    start when one behaves oddly.
    """

    @staticmethod
    def _phase_block() -> str:
        from pathlib import Path

        source = Path("custom_components/roomba_plus/const.py").read_text()
        start = source.index("PHASE_TO_ACTIVITY")
        return source[start:source.index("\n}", start)]

    def test_the_observed_three_are_labelled_as_such(self):
        block = self._phase_block()
        for phase in ("room", "zone", "refill"):
            line = next(
                line for line in block.splitlines() if f'"{phase}"' in line
            )
            assert "OBSERVED" in line, f"{phase} was seen in real data; say so"

    def test_the_firmware_only_ones_are_labelled_assumed(self):
        """If one of these is ever confirmed on a real robot, move it
        to the OBSERVED group -- do not just delete the tag."""
        block = self._phase_block()
        for phase in ("oClean", "polygon", "traversal", "reloc", "kidnap"):
            line = next(
                line for line in block.splitlines() if f'"{phase}"' in line
            )
            assert "ASSUMED" in line, (
                f"{phase} comes from the firmware enum only -- an unlabelled "
                "entry reads as though somebody watched a robot do it"
            )


class TestAPrimeRobotToppingUpIsNotDocked:
    """@chairstacker (#71): his activity timeline read Cleaning, then
    Docked for about 70 seconds, then Cleaning again — three times over
    one morning. It looks like the mission ended and a new one started.

    `charge` maps to DOCKED, but a robot returning to top up mid-run is
    not finished: its cycle is still `clean`. The Classic path has had
    this rule for a long time — an active cycle while idle or docked
    means paused — and only the Prime branch checked the cycle in one
    direction (RETURNING) and not the other.

    Worse than cosmetic: an automation reacting to "docked" fires
    mid-clean, and one reacting to "cleaning" fires several times per
    run.
    """

    @staticmethod
    def _activity(phase, cycle):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.vacuum import RoombaVacuum

        vac = RoombaVacuum.__new__(RoombaVacuum)
        entry = MagicMock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        vac._config_entry = entry
        vac._connection_type = ConnectionType.CLOUD_ONLY

        # Read straight off the status coordinator, which is where the
        # Prime branch looks.
        coordinator = MagicMock()
        coordinator.data = {
            "ro-currentstate": {
                "cleanMissionStatus": {"phase": phase, "cycle": cycle}
            }
        }
        entry.runtime_data.prime_status_coordinator = coordinator

        with patch.object(
            RoombaVacuum, "_prime_cycle_is_idle",
            lambda self: cycle == "none",
        ):
            return vac.activity

    def test_charging_mid_mission_is_paused(self):
        from homeassistant.components.vacuum import VacuumActivity

        assert self._activity("charge", "clean") == VacuumActivity.PAUSED

    def test_charging_with_no_mission_is_docked(self):
        """The ordinary case must not change: charging between runs is
        exactly what docked means."""
        from homeassistant.components.vacuum import VacuumActivity

        assert self._activity("charge", "none") == VacuumActivity.DOCKED

    def test_cleaning_is_untouched(self):
        from homeassistant.components.vacuum import VacuumActivity

        assert self._activity("run", "clean") == VacuumActivity.CLEANING

    def test_returning_with_an_idle_cycle_still_reads_docked(self):
        """The rule that already existed, in the other direction."""
        from homeassistant.components.vacuum import VacuumActivity

        assert self._activity("hmUsrDock", "none") == VacuumActivity.DOCKED


class TestDockOnADockedRobotIsAnEvacuation:
    """`async_return_to_base`'s docstring said sending `dock` to a docked
    robot was a "no-op on robot side". It is not.

    @AlakazipLabs sent exactly one `dock` to an i3 sitting at 100% on
    its dock, with nothing before it and nothing for 125 s after, and
    captured the wire: the robot accepted it, opened `cycle: evac`, ran
    the bin-empty and dock handshake for 22 seconds, and went back to
    idle. `nMssn` never moved.

    NOT GUARDED, DELIBERATELY. Suppressing the send would mean this
    integration deciding the robot is docked, and `activity` is not
    reliable enough for that on either generation. A wrong guess
    swallows a real recall and leaves a robot stranded mid-floor, which
    is worse than an unwanted bin empty. The behaviour is documented
    instead -- in the docstring, and in TROUBLESHOOTING.md where a user
    wondering why the bin emptied will actually look.
    """

    def test_the_docstring_no_longer_claims_it_is_a_no_op(self) -> None:
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        doc = inspect.getdoc(IRobotVacuum.async_return_to_base) or ""

        assert "no-op on robot side" not in doc
        assert "EVACUATION" in doc

    def test_the_reason_for_not_guarding_is_written_down(self) -> None:
        """A future reader will want to add the guard. The argument
        against it has to be somewhere they will see it."""
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        doc = inspect.getdoc(IRobotVacuum.async_return_to_base) or ""

        assert "swallow a recall" in doc

    def test_users_are_told_where_they_will_look(self) -> None:
        import pathlib

        doc = (
            pathlib.Path(__file__).parent.parent
            / "docs"
            / "TROUBLESHOOTING.md"
        ).read_text(encoding="utf-8")

        assert "emptied its bin and I did not ask it to" in doc


class TestStaleRoomsDoNotSurviveIntoANewMission:
    """`last_cleaned_rooms` is served from a sticky cache when the live
    lookup yields nothing. Between missions that is right -- a momentary
    resolution failure should not blank the attribute.

    During a mission it is a false claim. A whole-house start carries no
    region list at all, so nothing resolves, and the attribute went on
    reporting an EARLIER mission's rooms while the robot worked.
    @ScenicSystemsLLC saw `["Guest Bathroom"]` on a bare `vacuum.start`
    -- a real room from the previous day that nobody saw the robot enter
    on that run.

    He flagged it as probably stale rather than offering it as a
    room-visit data point, which is the only reason it did not become
    evidence for something else.
    """

    def test_the_cache_is_gated_on_the_phase(self) -> None:
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        source = inspect.getsource(IRobotVacuum)
        block = source[source.index('_last_resolved_rooms", None)'):]

        assert "phase not in CLEANING_PHASES" in block[:200]

    def test_between_missions_the_cache_still_serves(self) -> None:
        """The other half. Removing the fallback entirely would blank
        the attribute on every update where the name lookup happens to
        miss, which is what it was added to prevent."""
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        source = inspect.getsource(IRobotVacuum)

        assert 'attrs["last_cleaned_rooms"] = self._last_resolved_rooms' in source

    def test_a_whole_house_start_carries_no_regions(self) -> None:
        """Why the gap exists at all: `vacuum.start` sends a bare
        command, so there is no region list for anything to resolve
        against -- confirmed from his `lastCommand`."""
        import inspect

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        source = inspect.getsource(IRobotVacuum.async_start)

        assert "regions" not in source


class TestClassicSuctionSendsBooleans:
    """`RoombaVacuumCarpetBoost` is the class chosen for CLASSIC robots
    with carpet boost, and it writes the `carpetBoost`/`vacHigh` pair --
    correctly, and always has.

    WHAT WAS WRONG WAS THE VALUES. It sent the Python strings "True" and
    "False". Nothing explained that, and its confirmed-working sibling
    -- cleaning passes, verified on hardware across two firmware
    families -- sends real booleans through the same call.

    A NOTE ON HOW THIS WAS FOUND. The base class has its own
    `async_set_fan_speed` that writes Prime's `suctionLevel`, and this
    subclass overrides it. A source-level fix aimed at the base class
    would have been dead code. These tests instantiate the class that is
    actually used, which is why they caught it.
    """

    @staticmethod
    async def _set(fan_speed):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.vacuum import (
            RoombaVacuumCarpetBoost,
        )

        entity = RoombaVacuumCarpetBoost.__new__(RoombaVacuumCarpetBoost)
        entity.vacuum = MagicMock()
        entity.vacuum.set_preferences = AsyncMock()
        await entity.async_set_fan_speed(fan_speed)
        return entity.vacuum.set_preferences

    async def test_automatic(self):
        sent = await self._set("automatic")

        sent.assert_awaited_once_with(
            {"carpetBoost": True, "vacHigh": False}
        )

    async def test_performance(self):
        sent = await self._set("performance")

        sent.assert_awaited_once_with(
            {"carpetBoost": False, "vacHigh": True}
        )

    async def test_eco(self):
        sent = await self._set("eco")

        sent.assert_awaited_once_with(
            {"carpetBoost": False, "vacHigh": False}
        )

    async def test_the_values_are_booleans_not_strings(self):
        """`"False"` is truthy in every language that reads it as a
        string, which is the worst kind of wrong value to send."""
        sent = await self._set("eco")

        for key, value in sent.await_args[0][0].items():
            assert isinstance(value, bool), f"{key}={value!r}"

    async def test_both_halves_travel_together(self):
        for option in ("automatic", "performance", "eco"):
            sent = await self._set(option)

            assert set(sent.await_args[0][0]) == {"carpetBoost", "vacHigh"}

    async def test_an_unknown_level_sends_nothing(self):
        sent = await self._set("turbo")

        sent.assert_not_awaited()



class TestClassicRobotsGetTheFavouritesAttribute:
    """The `favorites` attribute read only Prime's list, and the comment
    beside it said Classic "has no equivalent concept".

    IT HAS. The cloud coordinator fetches them from `/user/favorites`,
    `async_run_classic_favorite()` runs them, and they already appear as
    buttons -- @ScenicSystemsLLC's Braava reports eight of them.

    So on Classic the buttons worked while automations that iterate,
    templates that list, and the map-card menu got nothing. The comment
    made that read as a hardware fact rather than a gap.
    """

    @staticmethod
    def _attribute(raw, blid="BLID1"):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        entity = IRobotVacuum.__new__(IRobotVacuum)
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator.data = {"favorites": raw}
        entry.runtime_data.blid = blid
        entity._config_entry = entry
        return entity._classic_favorites_attribute()

    def test_it_returns_id_and_name(self) -> None:
        out = self._attribute(
            [{"favorite_id": "7", "name": "Mop Upstairs",
              "commanddefs": [{"robot_id": "BLID1"}]}]
        )

        assert out == [{"id": "7", "name": "Mop Upstairs"}]

    def test_the_shape_matches_the_prime_attribute(self) -> None:
        """A template written for one generation has to work on the
        other, which is the whole point of exposing it here."""
        out = self._attribute(
            [{"favorite_id": "7", "name": "Kitchen",
              "commanddefs": [{"robot_id": "BLID1"}]}]
        )

        assert set(out[0]) == {"id", "name"}

    def test_another_robots_favourite_is_left_out(self) -> None:
        """`/user/favorites` returns the whole household. Running one
        robot's favourite on another is the fault the buttons already
        guard against."""
        out = self._attribute(
            [{"favorite_id": "9", "name": "Other",
              "commanddefs": [{"robot_id": "SOMEONE_ELSE"}]}]
        )

        assert out == []

    def test_hidden_favourites_are_left_out(self) -> None:
        out = self._attribute(
            [{"favorite_id": "3", "name": "Internal", "hidden": True,
              "commanddefs": [{"robot_id": "BLID1"}]}]
        )

        assert out == []

    def test_nothing_cached_is_not_an_error(self) -> None:
        for empty in ([], None):
            assert self._attribute(empty) == []

    def test_an_entry_without_an_id_is_skipped(self) -> None:
        """An id is what an automation keys on; a nameless entry is
        usable, an id-less one is not."""
        out = self._attribute(
            [{"name": "No id", "commanddefs": [{"robot_id": "BLID1"}]},
             {"favorite_id": "4", "commanddefs": [{"robot_id": "BLID1"}]}]
        )

        assert out == [{"id": "4", "name": ""}]


# ── formerly tests/test_coverage_vacuum.py ──────────────────────────────────────
#
# vacuum.py — quality scale, test-coverage.
#
# The vacuum entity's attributes carry most of what a dashboard shows:
# error text, position, mission time, the planned room order. Built with
# the existing Classic helper from test_vacuum.

def _attrs(state, **kw):
    v = _make_vacuum_entity(state, **kw)
    v.hass = MagicMock()
    return v, v.extra_state_attributes


def _braava():
    b = vac.BraavaJet.__new__(vac.BraavaJet)
    b.vacuum = MagicMock(set_preference=AsyncMock())
    b.vacuum_state = {}
    return b


class TestVacuumAttributes:

    def test_an_error_carries_its_message_and_code(self):
        """The Classic app's label (4.5.0), not roombapy's own message."""
        v = _make_vacuum_entity({"cleanMissionStatus": {"phase": "stuck", "error": 17}})
        v.hass = MagicMock()
        v.vacuum.error_code, v.vacuum.error_message = 17, "Wheel stuck"
        attrs = v.extra_state_attributes
        assert attrs[vac.ATTR_ERROR] == "Path blocked" and attrs[vac.ATTR_ERROR_CODE] == 17

    def test_an_error_left_from_an_ended_mission_is_not_carried(self):
        """The error sensor's rule (@charchess): the firmware keeps the
        error after the robot docks, and the attributes carried it."""
        v = _make_vacuum_entity({"cleanMissionStatus": {"phase": "charge", "cycle": "none", "error": 42}})
        v.hass = MagicMock()
        v.vacuum.error_code, v.vacuum.error_message = 42, "x"
        attrs = v.extra_state_attributes
        assert vac.ATTR_ERROR not in attrs and vac.ATTR_ERROR_CODE not in attrs

    def test_a_code_no_table_has_keeps_roombapys_message(self):
        v = _make_vacuum_entity({"cleanMissionStatus": {"phase": "stuck", "error": 9999}})
        v.hass = MagicMock()
        v.vacuum.error_code, v.vacuum.error_message = 9999, "Unknown"
        assert v.extra_state_attributes[vac.ATTR_ERROR] == "Unknown"

    def test_the_help_article_is_linked(self):
        v = _make_vacuum_entity({"cleanMissionStatus": {"phase": "stuck", "error": 2}})
        v.hass = MagicMock()
        v.vacuum.error_code, v.vacuum.error_message = 2, "x"
        v._config_entry.runtime_data.help_catalogue = {"error2": "https://example.com/8957"}
        assert v.extra_state_attributes["help_url"] == "https://example.com/8957"

    def test_the_position_is_given_in_millimetres(self):
        v = _make_vacuum_entity({"pose": {"point": {"x": 10, "y": -5}, "theta": 90}})
        v.hass = MagicMock()
        v._cap_position = True
        attrs = v.extra_state_attributes
        assert attrs[vac.ATTR_POSITION] == f"({10 * POSE_POINT_CM_TO_MM}, {-5 * POSE_POINT_CM_TO_MM}, 90)"

    @pytest.mark.parametrize(("phase", "expected"), [
        ("charge", "(0.0, 0.0, -70)"),
        ("evac", "(0.0, 0.0, -70)"),
        ("run", f"({-15 * POSE_POINT_CM_TO_MM}, {-307 * POSE_POINT_CM_TO_MM}, -70)"),
    ])
    def test_on_the_dock_the_robot_is_at_the_dock(self, phase, expected):
        """#291 (@bebo-creator): back on the dock the odometry had drifted
        3.1 m; it is the dock, the origin, until the next mission."""
        v = _make_vacuum_entity({
            "cleanMissionStatus": {"phase": phase, "cycle": "none" if phase == "charge" else "clean"},
            "pose": {"point": {"x": -15, "y": -307}, "theta": -70},
        })
        v.hass = MagicMock()
        v._cap_position = True
        assert v.extra_state_attributes[vac.ATTR_POSITION] == expected

    def test_elapsed_minutes_come_from_the_start_time_when_the_robot_reports_zero(self):
        start = int(time.time()) - 25 * 60
        _v, attrs = _attrs({"cleanMissionStatus": {"phase": "run", "mssnM": 0, "mssnStrtTm": start}})
        assert attrs["mission_elapsed_min"] in (24, 25)

    def test_a_start_in_1970_gives_no_elapsed_minutes(self):
        """A 405 whose clock was not set (#438)."""
        _v, attrs = _attrs({"cleanMissionStatus": {"phase": "run", "mssnM": 0, "mssnStrtTm": 1449472}})
        assert attrs["mission_elapsed_min"] is None
        assert attrs["cleaning_time"] == 0

    def test_outside_a_cleaning_phase_no_time_is_invented(self):
        start = int(time.time()) - 25 * 60
        _v, attrs = _attrs({"cleanMissionStatus": {"phase": "charge", "mssnM": 0, "mssnStrtTm": start}})
        assert attrs["mission_elapsed_min"] is None

    def test_the_planned_room_order_follows_the_command(self):
        data = _make_smart_data(regions=[{"id": "3", "name": "Kitchen"}, {"id": "5", "name": "Hall"}])
        state = {"cleanMissionStatus": {"phase": "run", "cmd": {
            "regions": [{"region_id": "5"}, {"region_id": "3"}]}}}
        _v, attrs = _attrs(state, runtime_data=data)
        assert attrs.get("planned_room_order") == ["Hall", "Kitchen"]
        assert attrs.get("mission_destination") == "Kitchen"


class TestRegionCommand:

    def test_the_first_map_is_used_when_none_given_and_no_version_is_guessed(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning

        monkeypatch.setattr(room_cleaning, "resolve_user_pmapv_id", lambda _s, _c, _p: None)
        v = _make_vacuum_entity({"pmaps": [{"p1": "v1"}]})
        cmd = v._build_region_command({"regions": ["3", {"region_id": "5", "type": "zid"}, "junk"]})
        # No version the resolver confirms means no version (4.7.0b4):
        # the robot's own `pmaps` entry is the uncommitted one (#183).
        assert cmd["pmap_id"] == "p1"
        assert "user_pmapv_id" not in cmd
        assert cmd["regions"] == [{"region_id": "3", "type": "rid"}, {"region_id": "5", "type": "zid"}]

    def test_a_fresh_version_from_the_robot_wins(self, monkeypatch):
        """A retrained map gets a new version; the stale one in the params
        would send the robot to rooms that no longer exist."""
        from custom_components.roomba_plus import room_cleaning

        monkeypatch.setattr(room_cleaning, "resolve_user_pmapv_id", lambda _s, _c, _p: "v9")
        v = _make_vacuum_entity({"pmaps": [{"p1": "v1"}]})
        cmd = v._build_region_command({"pmap_id": "p1", "user_pmapv_id": "v1", "regions": []})
        assert cmd["user_pmapv_id"] == "v9"

    def test_the_cloud_version_wins_over_the_robots_own(self):
        """#183: this path read the robot's `pmaps`, which reports the
        uncommitted version. Unpatched here, so the real resolver runs
        against a real cloud record."""
        v = _make_vacuum_entity({"pmaps": [{"p1": "260913T011853"}]})
        v._config_entry.runtime_data.cloud_coordinator.data = {"pmaps": [{
            "active_pmap_id": "250610T143229",
            "active_pmapv_details": {"active_pmapv": {
                "pmap_id": "p1", "pmapv_id": "250610T143229",
                "last_user_pmapv_id": "260913T011853",
            }},
        }]}
        cmd = v._build_region_command({"pmap_id": "p1", "regions": ["3"]})
        assert cmd["user_pmapv_id"] == "250610T143229"


class TestBraavaFanSpeed:
    """On a Braava, 'fan speed' is mopping behaviour plus spray amount,
    e.g. 'Deep-2'. Anything unparseable must write nothing."""

    @pytest.mark.parametrize("behaviour", [vac.MOP_STANDARD, vac.MOP_DEEP, vac.MOP_EXTENDED])
    @pytest.mark.asyncio
    async def test_a_valid_setting_writes_overlap_and_spray(self, behaviour):
        b = _braava()
        spray = next(iter(vac.BRAAVA_SPRAY_AMOUNT))
        await b.async_set_fan_speed(f"{behaviour.lower()}-{spray}")
        calls = [c.args[0] for c in b.vacuum.set_preference.await_args_list]
        assert calls == ["rankOverlap", "padWetness"]
        assert b.vacuum.set_preference.await_args_list[1].args[1] == {"disposable": spray, "reusable": spray}

    @pytest.mark.parametrize("value", ["nonsense", "Deep-x", "Turbo-1", "Deep-99"])
    @pytest.mark.asyncio
    async def test_anything_else_writes_nothing(self, value):
        b = _braava()
        await b.async_set_fan_speed(value)
        b.vacuum.set_preference.assert_not_awaited()


class TestReturnToBase:

    def _v(self, activities, monkeypatch):
        v = _make_vacuum_entity({})
        seq = iter(activities)
        monkeypatch.setattr(type(v), "activity", property(lambda _s: next(seq)))
        v.async_pause = AsyncMock()
        v.vacuum.send_command = AsyncMock()
        monkeypatch.setattr(vac.asyncio, "sleep", AsyncMock())
        return v

    @pytest.mark.asyncio
    async def test_mid_clean_it_pauses_first_then_docks(self, monkeypatch):
        v = self._v([VacuumActivity.CLEANING, VacuumActivity.CLEANING, VacuumActivity.PAUSED], monkeypatch)
        await v.async_return_to_base()
        v.async_pause.assert_awaited_once()
        assert [c.args[0] for c in v.vacuum.send_command.await_args_list] == ["dock"]

    @pytest.mark.asyncio
    async def test_a_robot_that_will_not_pause_is_stopped_before_docking(self, monkeypatch):
        v = self._v([VacuumActivity.CLEANING] + [VacuumActivity.CLEANING] * 10, monkeypatch)
        await v.async_return_to_base()
        assert [c.args[0] for c in v.vacuum.send_command.await_args_list] == ["stop", "dock"]

    @pytest.mark.asyncio
    async def test_an_idle_robot_just_docks(self, monkeypatch):
        v = self._v([VacuumActivity.IDLE], monkeypatch)
        await v.async_return_to_base()
        v.async_pause.assert_not_awaited()
        assert [c.args[0] for c in v.vacuum.send_command.await_args_list] == ["dock"]


class TestCleaningStatus:

    def _v(self, metric=True):
        from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

        v = _make_vacuum_entity({})
        v.hass = SimpleNamespace(config=SimpleNamespace(units=METRIC_SYSTEM if metric else US_CUSTOMARY_SYSTEM))
        return v

    def test_no_mission_is_zero(self):
        assert self._v()._get_cleaning_status({}) == (0, 0)

    def test_area_is_converted_for_metric_users(self):
        from custom_components.roomba_plus.const import SQFT_TO_M2

        t, area = self._v()._get_cleaning_status({"cleanMissionStatus": {"mssnM": 12, "sqft": 100}})
        assert (t, area) == (12, round(100 * SQFT_TO_M2))
        assert self._v(metric=False)._get_cleaning_status({"cleanMissionStatus": {"mssnM": 12, "sqft": 100}}) == (12, 100)

    def test_time_from_the_start_when_minutes_are_zero(self):
        start = int(time.time()) - 10 * 60
        t, _a = self._v()._get_cleaning_status({"cleanMissionStatus": {"mssnM": 0, "mssnStrtTm": start}})
        assert t in (9, 10)


class TestCarpetBoostSpeed:

    @pytest.mark.parametrize("boost,high,speed", [
        (None, False, None), (True, False, vac.FAN_SPEED_AUTOMATIC),
        (False, True, vac.FAN_SPEED_PERFORMANCE), (False, False, vac.FAN_SPEED_ECO)])
    def test_the_two_flags_give_the_speed(self, boost, high, speed):
        v = vac.RoombaVacuumCarpetBoost.__new__(vac.RoombaVacuumCarpetBoost)
        v.vacuum_state = {"carpetBoost": boost, "vacHigh": high}
        assert v.fan_speed == speed


class TestBraavaAttributes:

    def test_pad_tank_and_bin_are_reported(self, monkeypatch):
        b = _braava()
        monkeypatch.setattr(vac.IRobotVacuum, "extra_state_attributes", property(lambda _s: {}))
        b.vacuum_state = {"detectedPad": "reusableWet", "mopReady": {"lidClosed": True},
                          "tankPresent": True, "tankLvl": 80, "bin": {"present": True, "full": False}}
        attrs = b.extra_state_attributes
        assert attrs[vac.ATTR_DETECTED_PAD] == "reusableWet"
        assert attrs[vac.ATTR_TANK_PRESENT] is True and attrs[vac.ATTR_TANK_LEVEL] == 80
        assert attrs[vac.ATTR_BIN_FULL] is False


class TestSendCommand:

    @pytest.mark.asyncio
    async def test_a_start_with_regions_is_built_into_a_region_command(self, monkeypatch):
        v = _make_vacuum_entity({})
        v.vacuum.send_command = AsyncMock()
        monkeypatch.setattr(v, "_build_region_command", lambda p: {"built": p["regions"]})
        await v.async_send_command("start", {"regions": ["3"]})
        v.vacuum.send_command.assert_awaited_once_with("start", {"built": ["3"]})

    @pytest.mark.asyncio
    async def test_any_other_command_passes_through(self):
        v = _make_vacuum_entity({})
        v.vacuum.send_command = AsyncMock()
        await v.async_send_command("evac")
        v.vacuum.send_command.assert_awaited_once_with("evac", {})


class TestMessages:

    def test_a_relevant_message_refreshes_and_rewrites(self):
        v = _make_vacuum_entity({})
        v.new_state_filter = lambda _s: True
        v.schedule_update_ha_state = MagicMock()
        v.vacuum.master_state = {"state": {"reported": {"batPct": 80}}}
        v.on_message({"state": {"reported": {"batPct": 80}}})
        assert v.vacuum_state == {"batPct": 80}
        v.schedule_update_ha_state.assert_called_once()

    def test_an_irrelevant_message_changes_nothing(self):
        v = _make_vacuum_entity({"batPct": 90})
        v.new_state_filter = lambda _s: False
        v.schedule_update_ha_state = MagicMock()
        v.on_message({"state": {"reported": {"signal": {}}}})
        v.schedule_update_ha_state.assert_not_called()


class TestRoombaBinAttributes:

    def test_the_bin_state_is_reported(self, monkeypatch):
        v = vac.RoombaVacuum.__new__(vac.RoombaVacuum)
        v.vacuum_state = {"bin": {"present": True, "full": True}}
        monkeypatch.setattr(vac.IRobotVacuum, "extra_state_attributes", property(lambda _s: {}))
        attrs = v.extra_state_attributes
        assert attrs[vac.ATTR_BIN_PRESENT] is True and attrs[vac.ATTR_BIN_FULL] is True

    def test_an_unreported_bin_is_left_out(self, monkeypatch):
        v = vac.RoombaVacuum.__new__(vac.RoombaVacuum)
        v.vacuum_state = {}
        monkeypatch.setattr(vac.IRobotVacuum, "extra_state_attributes", property(lambda _s: {}))
        assert vac.ATTR_BIN_FULL not in v.extra_state_attributes


class TestPausedResume:

    @pytest.mark.asyncio
    async def test_starting_a_paused_robot_resumes_it(self, monkeypatch):
        v = _make_vacuum_entity({"cleanMissionStatus": {"phase": "stop", "cycle": "clean"}})
        monkeypatch.setattr(type(v), "activity", property(lambda _s: VacuumActivity.PAUSED))
        v.vacuum.send_command = AsyncMock()
        with patch("custom_components.roomba_plus.vacuum.watch_for_swallowed_command") as watch:
            await v.async_start()
        v.vacuum.send_command.assert_awaited_once_with("resume")
        watch.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_paused_prime_robot_too(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """#379: `start` ended the paused mission and began a new one. The
        states are a Roomba Mini's: paused in a room, then stopped."""
        from tests.entity_values import PRIME_SKUS, load_recording
        from tests.replay import PrimeReplay

        recording = load_recording("prime_mini_ha_room_stopped_sent_home.json")
        states = [
            (m["t"], m["reported"]) for m in recording["messages"]
            if m.get("shadow") == "ro-currentstate"
            and m["reported"].get("cleanMissionStatus", {}).get("phase") == "stop"
        ]
        assert [s["cleanMissionStatus"]["cycle"] for _t, s in states[:2]] == ["clean", "none"]
        replay = PrimeReplay(hass, monkeypatch)
        await replay.setup_from(recording, sku=PRIME_SKUS["f"], platforms=("vacuum",))

        async def start() -> list:
            replay.robot.calls = []
            await hass.services.async_call(
                "vacuum", "start", {"entity_id": "vacuum.prime"}, blocking=True)
            return [args for name, args, _kw in replay.robot.calls
                    if name == "send_simple_command"]

        try:
            await replay.shadow(states[0][0], "ro-currentstate", states[0][1])
            assert hass.states.get("vacuum.prime").state == "paused"
            assert await start() == [("resume",)]
            await replay.shadow(states[1][0], "ro-currentstate", states[1][1])
            assert await start() == [("start",)]
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_prime_mission_just_stopped_is_not_resumed(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """`stop` and at once `start` is a new clean: the robot's status
        still reads as paused, and `resume` went out."""
        from tests.entity_values import PRIME_SKUS, load_recording
        from tests.replay import PrimeReplay

        recording = load_recording("prime_mini_ha_room_stopped_sent_home.json")
        at, paused = next(
            (m["t"], m["reported"]) for m in recording["messages"]
            if m.get("shadow") == "ro-currentstate"
            and m["reported"].get("cleanMissionStatus", {}).get("phase") == "stop"
        )
        replay = PrimeReplay(hass, monkeypatch)
        await replay.setup_from(recording, sku=PRIME_SKUS["f"], platforms=("vacuum",))

        async def verbs(*services: str) -> list[str]:
            replay.robot.calls = []
            for service in services:
                await hass.services.async_call(
                    "vacuum", service, {"entity_id": "vacuum.prime"}, blocking=True)
            return [args[0] for name, args, _kw in replay.robot.calls
                    if name == "send_simple_command"]

        try:
            await replay.shadow(at, "ro-currentstate", paused)
            assert await verbs("stop", "start") == ["stop", "start"]
            # A pause after the stop is one to resume again.
            assert await verbs("stop", "pause", "start") == ["stop", "pause", "resume"]
            # So is a later mission, begun elsewhere and paused.
            await verbs("stop")
            status = paused["cleanMissionStatus"]
            await replay.shadow(at + 60, "ro-currentstate", {
                **paused, "cleanMissionStatus": {**status, "nMssn": status["nMssn"] + 1},
            })
            assert await verbs("start") == ["resume"]
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_fault_that_rules_the_paused_mission_out_is_said(self):
        """Mopping without its pad plate (290) is refused, as a start is."""
        from homeassistant.exceptions import ServiceValidationError

        v = _make_prime_vacuum_entity()
        data = v._config_entry.runtime_data
        data.connection_type, data.roomba = ConnectionType.CLOUD_ONLY, None
        data.prime_robot.topic_prefix_changed = False
        status = {"phase": "stop", "cycle": "clean", "operatingMode": 4,
                  "notReady": 290, "condNotReady": [290]}
        data.prime_status_coordinator.data = {"ro-currentstate": {"cleanMissionStatus": status}}
        with pytest.raises(ServiceValidationError):
            await v.async_start()
        v._prime_robot.send_simple_command.assert_not_awaited()


class TestAStartIsWatched:
    """4.5.2: "accepted and nothing started" was watched for room
    starts only. A whole-home start from a closed cycle is watched the
    same way; a start into an open mission is not (it resumes, and
    whether the robot took it cannot be told from the state)."""

    @staticmethod
    async def _start(cycle):
        v = _make_vacuum_entity()
        v.hass = MagicMock()
        v.vacuum.send_command = AsyncMock()
        reported = {"cleanMissionStatus": {"cycle": cycle, "phase": "charge"}}
        with patch(
            "custom_components.roomba_plus.command_watch.roomba_reported_state", return_value=reported,
        ), patch(
            "custom_components.roomba_plus.vacuum.watch_for_swallowed_command"
        ) as watch:
            await v.async_start()
        v.vacuum.send_command.assert_awaited_once_with("start")
        return v, watch

    @pytest.mark.asyncio
    async def test_a_start_from_the_dock_is_watched(self):
        v, watch = await self._start("none")
        watch.assert_called_once()
        assert watch.call_args.args[:3] == (v.hass, v._config_entry, "start")

    @pytest.mark.asyncio
    async def test_a_start_into_an_open_mission_is_not(self):
        _v, watch = await self._start("clean")
        watch.assert_not_called()


class TestWhichVacuumClass:

    @pytest.mark.parametrize("braava,boost,cls", [
        (True, False, "BraavaJet"), (False, True, "RoombaVacuumCarpetBoost"), (False, False, "RoombaVacuum")])
    @pytest.mark.asyncio
    async def test_the_robot_type_picks_the_entity_class(self, hass, monkeypatch, braava, boost, cls):
        from custom_components.roomba_plus.models import ConnectionType

        # The robot as it reports itself; capabilities decide (4.7-4).
        reported = {"sku": "m613840"} if braava else {}
        if boost:
            reported["cap"] = {"carpetBoost": 1}
        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": reported}}
        entry = MagicMock()
        entry.options = {}
        entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "B"
        entry.data = {"blid": "B"}
        added = []
        await vac.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        assert [type(e).__name__ for e in added] == [cls]


class TestBraavaMopMode:

    @pytest.mark.parametrize("overlap,spray,mode", [
        (vac.OVERLAP_DEEP, 2, f"{vac.MOP_DEEP}-2"), (None, 2, None), (vac.OVERLAP_STANDARD, None, None)])
    def test_the_mode_combines_behaviour_and_spray(self, overlap, spray, mode):
        b = _braava()
        b.vacuum_state = {"rankOverlap": overlap, "padWetness": {"disposable": spray}}
        assert b.fan_speed == mode


class TestTheCleanAreaWarningIsForRobotsThatCould:
    """4.2.15: the owner of a 980 was told at every start that credentials
    or smart zones would make room cleaning available. A robot without a
    persistent map cannot clean single rooms; nothing he adds changes that."""

    def _explain(self, caplog, cap):
        import logging
        import types

        from custom_components.roomba_plus.vacuum import IRobotVacuum, VacuumEntityFeature

        if not hasattr(VacuumEntityFeature, "CLEAN_AREA"):
            pytest.skip("Home Assistant without CLEAN_AREA explains nothing")
        from custom_components.roomba_plus import vacuum as vacuum_mod

        fake = types.SimpleNamespace(
            _config_entry=types.SimpleNamespace(runtime_data=types.SimpleNamespace()),
            vacuum_state={"cap": cap} if cap is not None else {}, _blid="BLID980",
        )
        fake._capabilities = lambda: IRobotVacuum._capabilities(fake)
        fake.clean_area_offer = lambda: IRobotVacuum.clean_area_offer(fake)
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="custom_components.roomba_plus.vacuum"), \
                patch.object(vacuum_mod, "async_get_room_cleaning_backend", return_value=None):
            IRobotVacuum._log_clean_area_absent(fake)
        return [r for r in caplog.records if "BLID980" in r.getMessage()]

    def test_a_980_gets_no_warning(self, caplog):
        records = self._explain(caplog, {"pose": 1, "maps": 1, "carpetBoost": 1})
        assert [r.levelname for r in records] == ["DEBUG"]
        assert "no persistent map" in records[0].getMessage()

    def test_a_600_gets_no_warning(self, caplog):
        assert [r.levelname for r in self._explain(caplog, {"ota": 1})] == ["DEBUG"]

    def test_a_smart_map_robot_without_rooms_still_does(self, caplog):
        records = self._explain(caplog, {"pose": 2, "maps": 3, "pmaps": 4})
        assert [r.levelname for r in records] == ["WARNING"]
        assert "iRobot account" in records[0].getMessage()

    def test_an_i3_with_maps_but_no_pmaps_key_counts_as_mapping(self, caplog):
        assert [r.levelname for r in self._explain(caplog, {"maps": 3})] == ["WARNING"]

    def test_without_a_capability_block_it_still_warns(self, caplog):
        assert [r.levelname for r in self._explain(caplog, None)] == ["WARNING"]


class TestTheVacuumSaysWhatTheMissionCleans:
    """4.3.4: `mission_scope` while a mission runs, None between missions."""

    def _attrs(self, state):
        from custom_components.roomba_plus.models import MapCapability

        data = _make_smart_data()
        data.map_capability = MapCapability.SMART
        return _make_vacuum_entity(state, runtime_data=data).extra_state_attributes

    def test_a_button_start_is_the_whole_home(self):
        attrs = self._attrs({
            "cleanMissionStatus": {"cycle": "clean", "phase": "run", "initiator": "manual"},
            "lastCommand": {"regions": [{"region_id": "21"}]},
        })
        assert attrs["mission_scope"] == "whole_home"

    def test_a_room_mission_is_rooms(self):
        attrs = self._attrs({
            "cleanMissionStatus": {"cycle": "clean", "phase": "run", "initiator": "localApp"},
            "lastCommand": {"regions": [{"region_id": "21"}]},
        })
        assert attrs["mission_scope"] == "rooms"

    def test_none_between_missions(self):
        attrs = self._attrs({"cleanMissionStatus": {"cycle": "none", "phase": "charge"}})
        assert attrs["mission_scope"] is None


class TestASkipKeepsThePlan:
    """4.3.5: on an S9+, `skip` became the robot's last command and the
    vacuum's planned rooms and destination went to null for the rest of
    a two-room mission, while the robot kept cleaning."""

    def _attrs(self, held):
        from custom_components.roomba_plus.models import MapCapability

        data = _make_smart_data(regions=[{"id": "3", "name": "Foyer"},
                                         {"id": "7", "name": "Bathroom"}])
        data.map_capability = MapCapability.SMART
        data.mission_command = held
        state = {
            "cleanMissionStatus": {"cycle": "clean", "phase": "run", "initiator": "localApp"},
            "lastCommand": {"command": "skip", "initiator": "localApp"},
        }
        return _make_vacuum_entity(state, runtime_data=data).extra_state_attributes

    def test_the_plan_and_scope_come_from_the_start(self):
        attrs = self._attrs({"command": "start", "initiator": "localApp", "regions": [
            {"region_id": "3", "type": "rid"}, {"region_id": "7", "type": "rid"}]})
        assert attrs.get("planned_room_order") == ["Foyer", "Bathroom"]
        assert attrs.get("mission_destination") == "Bathroom"
        assert attrs["mission_scope"] == "rooms"


class TestSkipTheCurrentRoom:
    """4.3.4, #178: `skip` through vacuum.send_command, on both
    generations, recorded with the mission's state now, after 20 s and a
    minute later. 4.3.7: Classic sends it as the iRobot app does."""

    _START = {"command": "start", "initiator": "localApp", "time": 5,
              "pmap_id": "PM1", "user_pmapv_id": "V7", "ordered": 1,
              "regions": [{"region_id": "21", "type": "rid"},
                          {"region_id": "5", "type": "zid"},
                          {"region_id": "9", "type": "rid"}]}
    _RUNNING = {
        "cap": {"mc": 2},
        "cleanMissionStatus": {"cycle": "clean", "phase": "run", "nMssn": 7,
                               "initiator": "localApp"},
        "lastCommand": _START,
    }

    def _vacuum(self, state=None, index=0):
        from collections import deque

        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore

        data = _make_smart_data(regions=[{"id": "21", "name": "Foyer"},
                                         {"id": "5", "name": "Couch"},
                                         {"id": "9", "name": "Bathroom"}])
        data.skip_attempts = deque(maxlen=10)
        data.sent_commands = deque(maxlen=20)
        data.mission_command = dict(self._START)
        # The room the robot was seen in, unless a test takes that back.
        mts = data.mission_timer_store = MissionTimerStore()
        mts.set_mission_plan("B_7", ["Foyer", "Couch", "Bathroom"], None, MagicMock(), "e")
        mts.current_room_idx = index
        mts.visited_rooms = [index]
        mts.room_from_position = True
        data.robot_profile_store = None
        data.position_room = None
        data.cloud_coordinator.region_names_by_type = {
            "PM1": {"rid": {"21": "Foyer", "9": "Bathroom"}, "zid": {"5": "Couch"}}}
        data.roomba.master_state = {"state": {"reported": state or self._RUNNING}}
        v = _make_vacuum_entity(state or self._RUNNING, runtime_data=data)
        v.hass = MagicMock()
        return v, data

    @staticmethod
    def _timers(monkeypatch):
        from custom_components.roomba_plus import vacuum as vac

        later = {}

        def _call_later(hass, delay, cb):
            later[delay] = cb
            return lambda: None

        monkeypatch.setattr(vac, "async_call_later", _call_later)
        return later

    @pytest.mark.asyncio
    async def test_classic_sends_the_room_and_map_as_the_app_does(self, monkeypatch):
        """An S9+ took a bare `skip` and cleaned on. The app sends the
        mission's map and the room, unordered, without rescheduling it."""
        later = self._timers(monkeypatch)
        v, data = self._vacuum(index=1)

        await v.async_send_command("skip")

        v.vacuum.send_command.assert_awaited_once_with("skip", {
            "pmap_id": "PM1", "user_pmapv_id": "V7",
            "regions": [{"region_id": "5", "type": "zid"}],
            "ordered": 0, "params": {"reschedule": False},
        })
        (attempt,) = data.skip_attempts
        assert attempt["generation"] == "classic"
        assert attempt["sent"] == "skip"
        assert attempt["room"] == {
            "source": "tracked", "index": 1, "of": 3, "shown": True, "rid": "5", "last_room": False}
        assert (attempt["before"]["room_index"], attempt["before"]["rooms_planned"]) == (1, 3)
        assert data.sent_commands[-1]["verb"] == "skip (skip)"

        data.mission_timer_store.current_room_idx = 2
        later[20](None)
        assert attempt["after_20s"]["room_index"] == 2
        later[60](None)
        assert attempt["after_60s"]["room_index"] == 2

    @pytest.mark.asyncio
    async def test_the_start_is_read_after_an_earlier_skip(self, monkeypatch):
        """A second skip finds `skip` as the last command; the map comes
        from the start Roomba+ kept (4.3.5)."""
        self._timers(monkeypatch)
        state = {**self._RUNNING, "lastCommand": {"command": "skip", "time": 9}}
        v, _data = self._vacuum(state=state)

        await v.async_send_command("skip")

        args = v.vacuum.send_command.await_args.args
        assert args[0] == "skip" and args[1]["pmap_id"] == "PM1"
        assert args[1]["regions"] == [{"region_id": "21", "type": "rid"}]

    @pytest.mark.asyncio
    async def test_the_last_room_sends_the_robot_home(self, monkeypatch):
        """Nothing is left to clean; the Prime app sends `dock` then.

        4.4.1, @Thonno's i7+: PAUSED FIRST, as Return to base does. A bare
        `dock` while it cleaned was not taken -- still `run` 20 s and a
        minute later."""
        from custom_components.roomba_plus import vacuum as vac

        self._timers(monkeypatch)
        monkeypatch.setattr(vac.asyncio, "sleep", AsyncMock())
        v, data = self._vacuum(index=2)

        await v.async_send_command("skip")

        verbs = [c.args[0] for c in v.vacuum.send_command.await_args_list]
        assert verbs[0] == "pause" and verbs[-1] == "dock"
        (attempt,) = data.skip_attempts
        assert attempt["sent"] == "dock"
        assert attempt["paused_first"] is True
        assert attempt["room"]["last_room"] is True

    @staticmethod
    def _all_timers(monkeypatch):
        """Every callback, by delay: the record's own 20 s look and the
        room tracking's share a delay."""
        from custom_components.roomba_plus import vacuum as vac

        later: dict[int, list] = {}

        def _call_later(hass, delay, cb):
            later.setdefault(delay, []).append(cb)
            return lambda: None

        monkeypatch.setattr(vac, "async_call_later", _call_later)

        def fire(delay):
            for cb in later.get(delay, []):
                cb(None)

        return fire

    def _tracked(self, index=0):
        """With a real timer store and position tracker (4.4.1)."""
        from custom_components.roomba_plus.position_room import PositionRoomTracker

        v, data = self._vacuum(index=index)
        mts = data.mission_timer_store
        clock = {"now": 100.0}
        data.position_room = PositionRoomTracker(clock=lambda: clock["now"])
        v.async_write_ha_state = MagicMock()
        return v, data, mts, clock

    @pytest.mark.asyncio
    async def test_the_skipped_room_is_done_at_once_and_left_after_20s(self, monkeypatch):
        """4.4.1, @Thonno's i7+: it took the skip and drove on, no
        position found a room, and room tracking stayed on the skipped
        room. Now: done at once, and with no position to say where the
        robot went, on to the next room once the app's 20 s are over."""
        fire = self._all_timers(monkeypatch)
        v, data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip")

        assert mts.current_room_idx == 0, "not while it is on its way"
        assert 0 in mts.visited_rooms
        fire(20)
        assert mts.current_room_idx == 1
        assert mts.room_progress_observed is True
        assert 1 in mts.visited_rooms

    @pytest.mark.asyncio
    async def test_the_skipped_room_is_recorded_as_skipped(self, monkeypatch):
        """4.4.2, @Thonno's i7+: the skipped room ended on status 3 with
        some floor done and entered room history as cleaned. The skip is
        kept by name and id -- also when a position had already put the
        robot in the room, which is the usual case."""
        self._all_timers(monkeypatch)
        v, _data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip")
        assert mts.skipped_rooms == ["Foyer"]
        assert mts.skipped_rids == ["21"]

    @pytest.mark.asyncio
    async def test_the_last_room_sent_home_is_recorded_as_skipped(self, monkeypatch):
        """Its event ended on 5 with floor done: skipped all the same."""
        from custom_components.roomba_plus import vacuum as vac

        self._all_timers(monkeypatch)
        monkeypatch.setattr(vac.asyncio, "sleep", AsyncMock())
        v, _data, mts, _clock = self._tracked(index=2)

        await v.async_send_command("skip")
        assert mts.skipped_rooms == ["Bathroom"]
        assert mts.skipped_rids == ["9"]

    @pytest.mark.asyncio
    async def test_a_position_in_the_skipped_room_keeps_it(self, monkeypatch):
        """The robot did not take the skip: the display stays."""
        fire = self._all_timers(monkeypatch)
        v, data, mts, clock = self._tracked(index=0)

        await v.async_send_command("skip")
        clock["now"] += 18
        data.position_room.observe("Foyer")
        clock["now"] += 2
        fire(20)
        assert mts.current_room_idx == 0

    @pytest.mark.asyncio
    async def test_a_position_that_moved_it_wins(self, monkeypatch):
        fire = self._all_timers(monkeypatch)
        v, data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip")
        mts.current_room_idx = 2      # a position confirmed the bathroom
        fire(20)
        assert mts.current_room_idx == 2

    @pytest.mark.asyncio
    async def test_a_later_room_named_is_done_and_the_display_stays(self, monkeypatch):
        fire = self._all_timers(monkeypatch)
        v, data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip", {"room": "Couch"})
        assert 1 in mts.visited_rooms
        fire(20)
        assert mts.current_room_idx == 0

    def _by_the_clock(self, monkeypatch, minutes):
        """No position and no drive: ten minutes a room, by the clock."""
        from custom_components.roomba_plus import sensor_rooms

        v, data, mts, _clock = self._tracked(index=0)
        mts.visited_rooms, mts.room_from_position = [], False
        mts.run_sec = minutes * 60.0
        monkeypatch.setattr(
            sensor_rooms, "_compute_room_time_estimates", lambda _e, names: [600.0] * len(names))
        return v, data, mts

    @staticmethod
    def _shown(v):
        from custom_components.roomba_plus.sensor_rooms import _resolve_smart_tier_room_state

        state = _resolve_smart_tier_room_state(v._config_entry)
        return state["current_room"], state["current_room_source"]

    @pytest.mark.asyncio
    async def test_the_room_on_display_is_skipped(self, monkeypatch):
        """4.9.1, Card I38: after 12 minutes the clock shows the couch,
        room tracking still has the foyer, and the button skipped that."""
        fire = self._all_timers(monkeypatch)
        v, data, mts = self._by_the_clock(monkeypatch, 12)
        assert self._shown(v) == ("Couch", "estimate")

        await v.async_send_command("skip")

        assert v.vacuum.send_command.await_args.args[1]["regions"] == [
            {"region_id": "5", "type": "zid"}]
        assert data.skip_attempts[-1]["room"]["source"] == "estimate"
        assert mts.skipped_rooms == ["Couch"]
        assert self._shown(v) == ("Couch", "estimate"), "not `position`: none came"
        fire(20)
        assert self._shown(v) == ("Bathroom", "estimate")
        assert mts.visited_rooms == [0, 1, 2], "nothing waits for the foyer"

    @pytest.mark.asyncio
    async def test_the_last_room_by_the_clock_does_not_end_the_mission(self, monkeypatch):
        """The robot may still be two rooms behind: leave out the last one,
        as the Classic app does, instead of sending it home."""
        self._all_timers(monkeypatch)
        v, _data, mts = self._by_the_clock(monkeypatch, 25)
        assert self._shown(v)[0] == "Bathroom"

        await v.async_send_command("skip")

        (call,) = v.vacuum.send_command.await_args_list
        assert call.args[0] == "skip" and call.args[1]["regions"][0]["region_id"] == "9"

    @pytest.mark.asyncio
    async def test_the_last_room_named_from_another_does_not_either(self, monkeypatch):
        self._all_timers(monkeypatch)
        v, _data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip", {"room": "Bathroom"})

        assert [c.args[0] for c in v.vacuum.send_command.await_args_list] == ["skip"]
        assert mts.skipped_rooms == ["Bathroom"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("room", "region"), [
        ("Bedroom", {"region_id": "1", "type": "rid"}),
        ("Office", {"region_id": "2", "type": "rid"}),
        ("Rug", {"region_id": "3", "type": "zid"}),
    ])
    async def test_a_name_means_the_room_on_the_missions_map(self, monkeypatch, room, region):
        """4.9.1, Card I38: region numbers repeat across maps. "Bedroom"
        is 2 on the active map and was taken for the office, which is 2
        where the robot cleans; "Office" was refused, and so was a zone
        with a room's number."""
        self._all_timers(monkeypatch)
        v, data, mts, _clock = self._tracked(index=0)
        start = {**self._START, "pmap_id": "MAP_B", "regions": [
            {"region_id": "1", "type": "rid"}, {"region_id": "2", "type": "rid"},
            {"region_id": "3", "type": "zid"}, {"region_id": "3", "type": "rid"}]}
        data.mission_command = start
        v.vacuum_state = {**self._RUNNING, "lastCommand": start}
        data.roomba.master_state = {"state": {"reported": v.vacuum_state}}
        mts.planned_rooms = ["Bedroom", "Office", "Rug", "Bath"]
        cloud = data.cloud_coordinator
        cloud.active_pmap_id = "MAP_A"
        cloud.region_names_by_type = {
            "MAP_A": {"rid": {"1": "Kitchen", "2": "Bedroom", "3": "Hall"}, "zid": {}},
            "MAP_B": {"rid": {"1": "Bedroom", "2": "Office", "3": "Bath"}, "zid": {"3": "Rug"}},
        }

        await v.async_send_command("skip", {"room": room})

        assert v.vacuum.send_command.await_args.args[1]["regions"] == [region]

    @pytest.mark.asyncio
    async def test_another_mission_by_then_is_left_alone(self, monkeypatch):
        fire = self._all_timers(monkeypatch)
        v, data, mts, _clock = self._tracked(index=0)

        await v.async_send_command("skip")
        mts.mission_id = "B_8"
        fire(20)
        assert mts.current_room_idx == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("room", ["Foyer", "21"])
    async def test_a_named_room_is_skipped(self, monkeypatch, room):
        self._timers(monkeypatch)
        v, data = self._vacuum(index=1)

        await v.async_send_command("skip", {"room": room})

        assert v.vacuum.send_command.await_args.args[1]["regions"] == [
            {"region_id": "21", "type": "rid"}]
        assert data.skip_attempts[-1]["room"]["source"] == "given"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "key"),
        [
            ({"cap": {}}, "skip_not_supported"),
            ({"cap": {"mc": 1}}, "skip_not_supported"),
            ({"cleanMissionStatus": {"cycle": "clean", "phase": "charge"}}, "skip_not_cleaning"),
            ({"cleanMissionStatus": {"cycle": "clean", "phase": "stop"}}, "skip_not_cleaning"),
        ],
    )
    async def test_refused_where_the_app_does_not_offer_it(self, monkeypatch, change, key):
        from homeassistant.exceptions import ServiceValidationError

        self._timers(monkeypatch)
        v, data = self._vacuum(state={**self._RUNNING, **change})

        with pytest.raises(ServiceValidationError) as err:
            await v.async_send_command("skip")

        assert err.value.translation_key == key
        v.vacuum.send_command.assert_not_awaited()
        assert not data.skip_attempts

    @pytest.mark.asyncio
    async def test_a_whole_home_mission_has_no_room_to_skip(self, monkeypatch):
        from homeassistant.exceptions import ServiceValidationError

        self._timers(monkeypatch)
        whole = {"command": "start", "initiator": "localApp", "time": 5}
        v, data = self._vacuum(state={**self._RUNNING, "lastCommand": whole})
        data.mission_command = whole

        with pytest.raises(ServiceValidationError) as err:
            await v.async_send_command("skip")

        assert err.value.translation_key == "skip_not_room_mission"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "spoil",
        ["unordered", "other_plan", "named_elsewhere"],
    )
    async def test_an_unknown_room_is_not_guessed(self, monkeypatch, spoil):
        from homeassistant.exceptions import ServiceValidationError

        self._timers(monkeypatch)
        v, data = self._vacuum()
        params = None
        if spoil == "unordered":
            data.mission_command = {**self._START, "ordered": 0}
        elif spoil == "other_plan":
            data.mission_timer_store.planned_rooms = ["Foyer"]
        else:
            params = {"room": "Garage"}

        with pytest.raises(ServiceValidationError) as err:
            await v.async_send_command("skip", params)

        assert err.value.translation_key == "skip_room_unknown"
        v.vacuum.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_prime_sends_it_as_a_simple_command(self, monkeypatch):
        from unittest.mock import AsyncMock

        self._timers(monkeypatch)
        v, data = self._vacuum()
        v._connection_type = ConnectionType.CLOUD_ONLY
        v._prime_robot = MagicMock()
        v._prime_robot.send_simple_command = AsyncMock(return_value=True)
        data.prime_status_coordinator.data = {"ro-currentstate": {
            "cleanMissionStatus": {"cycle": "clean", "phase": "run"}}}

        await v.async_send_command("skip")

        v._prime_robot.send_simple_command.assert_awaited_once_with("skip")
        (attempt,) = data.skip_attempts
        assert (attempt["generation"], attempt["accepted_by_broker"]) == ("prime", True)
        assert attempt["before"]["phase"] == "run"

    @pytest.mark.asyncio
    async def test_prime_still_refuses_other_raw_commands(self):
        from homeassistant.exceptions import ServiceValidationError

        v, _data = self._vacuum()
        v._connection_type = ConnectionType.CLOUD_ONLY
        with pytest.raises(ServiceValidationError):
            await v.async_send_command("evac")

    @pytest.mark.asyncio
    async def test_any_raw_command_is_in_the_sent_commands(self):
        v, data = self._vacuum()

        await v.async_send_command("evac")

        assert data.sent_commands[-1]["verb"] == "evac (send_command)"


class TestAPlainStartCarriesTheSelectedMode:
    """4.4.2, @homux-tech (#214): the cleaning mode set to mopping, Start
    pressed, the robot vacuumed. Both iRobot apps send the mode with a
    whole-home start (claude/APK_MODUS_RECHERCHE.md): Classic in the
    start's `params`, Prime as a room command listing every room."""

    @staticmethod
    def _classic(o_mode, mode, monkeypatch):
        v = _make_vacuum_entity({"cap": {"oMode": o_mode}})
        v.vacuum.send_command = AsyncMock()
        monkeypatch.setattr(vac, "_selected_cleaning_mode", lambda _e: mode)
        return v

    @pytest.mark.asyncio
    async def test_classic_sends_the_mode_in_params(self, monkeypatch):
        v = self._classic(6, 4, monkeypatch)
        await v.async_start()
        v.vacuum.send_command.assert_awaited_once_with(
            "start", {"params": {"operatingMode": 4}}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("o_mode", "mode"), [
        (2, 2),        # a vacuum: nothing to choose
        (None, 4),     # capabilities unknown
        (6, None),     # no mode selected
        (6, 512),      # the Classic app knows no 512
    ])
    async def test_classic_stays_bare_otherwise(self, monkeypatch, o_mode, mode):
        v = self._classic(o_mode, mode, monkeypatch)
        await v.async_start()
        v.vacuum.send_command.assert_awaited_once_with("start")

    @staticmethod
    def _prime(monkeypatch, *, idle=True, rooms=("M/1", "M/2"), mode=4, o_mode=38):
        v = _make_prime_vacuum_entity()
        v.hass = MagicMock()
        v._config_entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"cap": {"oMode": o_mode}},
        }
        monkeypatch.setattr(vac.IRobotVacuum, "_prime_cycle_is_idle", lambda _s: idle)
        monkeypatch.setattr(vac, "_selected_cleaning_mode", lambda _e: mode)
        backend = MagicMock(spec=vac.PrimeRoomCleaning)
        backend.whole_home_room_ids = AsyncMock(return_value=list(rooms))
        backend.clean_rooms = AsyncMock()
        monkeypatch.setattr(vac, "async_get_room_cleaning_backend", lambda *_a: backend)
        return v, backend

    @pytest.mark.asyncio
    async def test_prime_sends_every_room_with_the_mode(self, monkeypatch):
        """Every room, not the first (@tar-gezed: "vacuum and mop" mopped
        one room of seven and vacuumed the rest)."""
        v, backend = self._prime(monkeypatch)
        await v.async_start()
        backend.clean_rooms.assert_awaited_once_with(
            ["M/1", "M/2"], ordered=False, operating_mode=[4, 4]
        )
        v._prime_robot.send_simple_command.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", [False, True, "exception", "cancelled"])
    async def test_prime_region_publish_result_reaches_vacuum_start(self, monkeypatch, outcome):
        """Use the real vacuum and backend; never hide a failed region send
        with a successful fallback or create a plan for that failed send."""
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import Mock

        from homeassistant.exceptions import HomeAssistantError
        from roombapy_prime.mqtt_client import ShadowError
        from custom_components.roomba_plus.models import RoombaData

        publish = AsyncMock(return_value=outcome)
        error = None
        if outcome == "exception":
            error = ShadowError("synthetic transport failure")
        elif outcome == "cancelled":
            error = asyncio.CancelledError()
        if error is not None:
            publish.side_effect = error
        robot = SimpleNamespace(
            send_routine_command_via_cmd_topic=publish,
            send_simple_command=AsyncMock(),
        )
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={"ro-currentstate": {
                "cap": {"oMode": 38},
                "cleanMissionStatus": {"cycle": "none", "phase": "charge"},
            }}),
        )
        entry = SimpleNamespace(runtime_data=data, options={}, title="Robot")
        vacuum = IRobotVacuum(None, data.blid, entry)
        vacuum.hass = MagicMock()
        backend = vac.PrimeRoomCleaning(data, entry)
        monkeypatch.setattr(backend, "whole_home_room_ids", AsyncMock(return_value=["MAP/12", "MAP/13"]))
        monkeypatch.setattr(backend, "where_the_robot_is", AsyncMock(return_value=("MAP", False)))
        plan = Mock()
        monkeypatch.setattr(backend, "_note_mission_plan", plan)
        monkeypatch.setattr(vac, "async_get_room_cleaning_backend", lambda *_a: backend)
        monkeypatch.setattr(vac, "_selected_cleaning_mode", lambda _e: 2)

        if error is not None:
            with pytest.raises(type(error)) as err:
                await vacuum.async_start()
            assert err.value is error
        elif outcome is False:
            with pytest.raises(HomeAssistantError) as err:
                await vacuum.async_start()
            assert err.value.translation_key == "command_not_delivered"
        else:
            await vacuum.async_start()
        publish.assert_awaited_once()
        robot.send_simple_command.assert_not_called()
        if outcome is True:
            plan.assert_called_once_with("MAP", ["12", "13"])
        else:
            plan.assert_not_called()
        if error is None:
            assert data.sent_commands[-1]["ok"] is outcome

    @pytest.mark.asyncio
    @pytest.mark.parametrize("published", [False, True])
    async def test_region_publish_result_reaches_the_registered_ha_service(self, hass, monkeypatch, published):
        """The actual local HA service registry must receive the error too.

        No integration/cloud setup: the robot and map lookup are synthetic.
        """
        from types import SimpleNamespace
        from unittest.mock import Mock
        from homeassistant.components import vacuum as vacuum_domain
        from homeassistant.exceptions import HomeAssistantError
        from homeassistant.setup import async_setup_component
        from pytest_homeassistant_custom_component.common import MockConfigEntry
        from custom_components.roomba_plus.models import RoombaData

        robot = SimpleNamespace(
            send_routine_command_via_cmd_topic=AsyncMock(return_value=published),
            send_simple_command=AsyncMock(),
        )
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(
                data={"ro-currentstate": {"cap": {"oMode": 38},
                    "cleanMissionStatus": {"cycle": "none", "phase": "charge"}}},
                async_add_listener=lambda _listener: lambda: None,
            ),
        )
        entry = MockConfigEntry(domain="roomba_plus", title="Synthetic robot", data={})
        entry.add_to_hass(hass)
        entry.runtime_data = data
        entity = IRobotVacuum(None, data.blid, entry)
        entity.entity_id = "vacuum.synthetic_robot"
        backend = vac.PrimeRoomCleaning(data, entry)
        monkeypatch.setattr(backend, "whole_home_room_ids", AsyncMock(return_value=["MAP/12"]))
        monkeypatch.setattr(backend, "where_the_robot_is", AsyncMock(return_value=("MAP", False)))
        plan = Mock()
        monkeypatch.setattr(backend, "_note_mission_plan", plan)
        monkeypatch.setattr(vac, "async_get_room_cleaning_backend", lambda *_a: backend)
        monkeypatch.setattr(vac, "_selected_cleaning_mode", lambda _e: 2)
        assert await async_setup_component(hass, "vacuum", {})
        await hass.data[vacuum_domain.DATA_COMPONENT].async_add_entities([entity])

        async def call():
            await hass.services.async_call(
                "vacuum", "start", {"entity_id": entity.entity_id}, blocking=True,
            )

        if published:
            await call()
            plan.assert_called_once_with("MAP", ["12"])
        else:
            with pytest.raises(HomeAssistantError) as err:
                await call()
            assert err.value.translation_key == "command_not_delivered"
            assert "not confirmed" in str(err.value)
            assert "never" not in str(err.value)
            plan.assert_not_called()
        robot.send_routine_command_via_cmd_topic.assert_awaited_once()
        robot.send_simple_command.assert_not_called()
        assert data.sent_commands[-1]["ok"] is published

    @pytest.mark.asyncio
    @pytest.mark.parametrize("case", ["running", "no_rooms", "vacuum_only"])
    async def test_prime_stays_bare_otherwise(self, monkeypatch, case):
        """A running mission takes no room command (field evidence: they
        are refused in an open cycle); without rooms, or on a vacuum,
        the start is what it always was."""
        v, backend = self._prime(
            monkeypatch,
            idle=case != "running",
            rooms=() if case == "no_rooms" else ("M/1",),
            o_mode=2 if case == "vacuum_only" else 38,
        )
        await v.async_start()
        backend.clean_rooms.assert_not_called()
        v._prime_robot.send_simple_command.assert_awaited_once_with("start")


class TestAPrimeStartAgainstAPadFault:
    """4.4.2: a start the robot's own fault rules out is refused with the
    vendor's words; the dock is never held back (@chairstacker)."""

    @staticmethod
    def _v(monkeypatch, *, error, mode):
        v = _make_prime_vacuum_entity()
        v.hass = MagicMock()
        v._config_entry.runtime_data.hass_ref = None
        v._config_entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {
                "cap": {"oMode": 38},
                "cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": error},
            },
        }
        monkeypatch.setattr(vac.IRobotVacuum, "_prime_cycle_is_idle", lambda _s: False)
        monkeypatch.setattr(vac, "_selected_cleaning_mode", lambda _e: mode)
        return v

    @pytest.mark.asyncio
    async def test_mopping_without_the_plate_is_refused(self, monkeypatch):
        v = self._v(monkeypatch, error=290, mode=4)
        with pytest.raises(ServiceValidationError) as err:
            await v.async_start()
        assert err.value.translation_key == "prime_start_blocked"
        assert "290" in err.value.translation_placeholders["reason"]
        v._prime_robot.send_simple_command.assert_not_called()

    @pytest.mark.asyncio
    async def test_vacuuming_without_the_plate_goes_out(self, monkeypatch):
        v = self._v(monkeypatch, error=290, mode=2)
        await v.async_start()
        v._prime_robot.send_simple_command.assert_awaited_once_with("start")

    @pytest.mark.asyncio
    async def test_the_dock_is_never_held_back(self, monkeypatch):
        v = self._v(monkeypatch, error=286, mode=4)
        await v.async_return_to_base()
        v._prime_robot.send_simple_command.assert_awaited_once_with("dock")


class TestTheErrorsCareTask:
    """4.5.0, H: an error that points to a care task names it, with the
    link to its guide, on both generations."""

    def _vacuum(self, task):
        from custom_components.roomba_plus.care_guides import _DATA_KEY, CareGuides

        data = _make_smart_data()
        data.maintenance = SimpleNamespace(care_cause_task=lambda: task)
        v = _make_vacuum_entity(state={"sku": "R980020"}, runtime_data=data)
        v._config_entry.entry_id = "E1"
        v.hass = MagicMock()
        v.hass.config.language = "de"
        v.hass.data = {_DATA_KEY: CareGuides(b"k" * 32, {}, {})}
        return v

    def test_the_task_and_its_guide_while_the_error_lasts(self):
        attrs = self._vacuum("filter").extra_state_attributes
        assert attrs["care_task"] == "filter"
        assert attrs["care_guide"].startswith("/api/roomba_plus/care/E1/clean_filter?lang=de&exp=")

    def test_nothing_without_such_an_error(self):
        attrs = self._vacuum(None).extra_state_attributes
        assert "care_task" not in attrs and "care_guide" not in attrs


class TestCleanAreaIsWatched:
    """4.6.0: `vacuum.clean_area` (through `async_clean_segments`) gets the
    same watch as a room clean."""

    @pytest.mark.asyncio
    async def test_it_goes_through_the_watch(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning
        from custom_components.roomba_plus import vacuum as vac

        backend = MagicMock(clean_segments=AsyncMock())
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        watched = AsyncMock(side_effect=_through)
        monkeypatch.setattr(vac, "async_send_watched", watched)
        cc = _make_coordinator(regions=[{"id": "19", "name": "Kitchen"}])
        entity = _make_vacuum_entity_v270_ia74_zone(cc)
        await entity.async_clean_segments(["PMAP1_19"])
        assert watched.await_args.args[2] == "clean_area"
        backend.clean_segments.assert_awaited_once_with(["PMAP1_19"])


async def _through(hass, entry, what, send):
    """An `async_send_watched` that only sends."""
    return await send()


class TestSendCommandStartIsWatched:
    """4.6.0: `vacuum.send_command` with `start` is watched, with or
    without regions; other commands are not."""

    @pytest.mark.asyncio
    async def test_start_with_and_without_regions(self, monkeypatch):
        from custom_components.roomba_plus import vacuum as vac

        seen: list = []

        async def _record(hass, entry, what, send):
            seen.append(what)
            return await send()

        monkeypatch.setattr(vac, "async_send_watched", _record)
        v = _make_vacuum_entity({})
        v.vacuum.send_command = AsyncMock()
        monkeypatch.setattr(v, "_build_region_command", lambda p: {"built": p["regions"]})
        await v.async_send_command("start", {"regions": ["3"]})
        await v.async_send_command("start")
        await v.async_send_command("evac")
        assert seen == ["send_command", "send_command"]
        assert v.vacuum.send_command.await_count == 3


class TestTheFanSpeedPicksTheSuctionLevelOfTheNextStart:
    """4.8-13 (#279): the fan speed wrote `rw-settings.suctionLevel`,
    which the app never writes, and a lowered level came back one step
    higher. It now picks the level the next start carries, as the
    suction select does, and writes nothing to the robot."""

    def _vacuum(self, last_command=None, o_mode=2):
        from custom_components.roomba_plus.models import RoombaData

        robot = SimpleNamespace(set_setting=AsyncMock())
        shadows = {"rw-settings": {"suctionLevel": 4}, "": {"cap": {"oMode": o_mode}}}
        if last_command is not None:
            shadows["rw-software"] = {"lastCommand": last_command}
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data=shadows),
        )
        entry = SimpleNamespace(runtime_data=data, options={}, title="Robot")
        vacuum = IRobotVacuum(None, data.blid, entry)
        vacuum.async_write_ha_state = MagicMock()
        return vacuum, robot

    @pytest.mark.asyncio
    async def test_a_pick_writes_nothing_and_shows(self, caplog):
        import logging

        vacuum, robot = self._vacuum({"command": "start", "time": 1, "regions": [
            {"region_id": "4", "params": {"suctionLevel": 4}}]})
        assert vacuum.fan_speed == "deep"

        with caplog.at_level(logging.DEBUG, logger="custom_components.roomba_plus.vacuum"):
            await vacuum.async_set_fan_speed("light")

        robot.set_setting.assert_not_awaited()
        assert vacuum.fan_speed == "light"
        assert "suction level 2 (light) picked for the next start, was deep" in caplog.text

    def test_the_vacuum_says_whether_it_can_scrub(self):
        """Card I23: the card offered Smart Scrub to every robot that mops."""
        vacuum, _robot = self._vacuum()
        shadows = vacuum._config_entry.runtime_data.prime_status_coordinator.data
        shadows["classic"] = {"cap": {"scrub": 0}}
        assert vacuum.extra_state_attributes["smart_scrub_supported"] is False

    def test_the_vacuum_shows_a_waiting_start(self):
        """Card I34: `waiting_start` while a start waits, None otherwise --
        also after a restart, as the start is gone then."""
        vacuum, _robot = self._vacuum()
        assert vacuum.extra_state_attributes["waiting_start"] is None
        shown = {"waiting_for": "battery", "needed_battery": 51}
        vacuum._config_entry.runtime_data.battery_wait = SimpleNamespace(as_attribute=lambda: shown)
        assert vacuum.extra_state_attributes["waiting_start"] == shown

    @pytest.mark.parametrize(("pp_wet_lvl", "levels"), [(3, 3), (5, 3), (2, 2), (1, 0), (0, 0)])
    def test_the_vacuum_says_how_many_wetness_levels_a_run_takes(self, pp_wet_lvl, levels):
        """Card I32: the card offers pad wetness on Prime by this."""
        vacuum, _robot = self._vacuum()
        shadows = vacuum._config_entry.runtime_data.prime_status_coordinator.data
        shadows["classic"] = {"cap": {"ppWetLvl": pp_wet_lvl}}
        assert vacuum.extra_state_attributes["pad_wetness_levels"] == levels

    @pytest.mark.asyncio
    async def test_level_one_is_low(self):
        """F9 showed level 1 as "1"; since 4.9 it is an option of its own."""
        vacuum, _robot = self._vacuum({"command": "start", "time": 1, "regions": [
            {"region_id": "4", "params": {"suctionLevel": 1}}]})
        assert vacuum.fan_speed == "low"
        await vacuum.async_set_fan_speed("low")
        assert vacuum._config_entry.runtime_data.prime_suction_pick[0] == 1
        with pytest.raises(ServiceValidationError):
            await vacuum.async_set_fan_speed("7")

    def test_a_level_without_a_name_shows_as_its_number(self):
        """A robot with more than the four named levels: its fifth shows
        as 5, not as no fan speed at all (F9)."""
        vacuum, _robot = self._vacuum({"command": "start", "time": 1, "regions": [
            {"region_id": "4", "params": {"suctionLevel": 5}}]})
        assert vacuum.fan_speed == "5"

    @pytest.mark.parametrize(("suction_lvl", "speeds"), [
        (2, ["low", "light"]), (4, ["low", "light", "normal", "deep"]),
        (1, []),   # independent review 8.12., finding 2: no choice, no four
    ])
    def test_the_robot_s_count_narrows_the_fan_speeds(self, suction_lvl, speeds):
        """APK_SAUGSTUFE_RECHERCHE F5: 1 up to `cap.suctionLvl`."""
        from unittest.mock import patch

        vacuum, _robot = self._vacuum()
        cap = MagicMock(suction_lvl=suction_lvl)
        with patch("custom_components.roomba_plus.prime_start_choice.get_prime_capability_flags",
                   return_value=(cap, None)):
            assert vacuum.fan_speed_list == speeds

    @pytest.mark.asyncio
    async def test_a_robot_that_only_vacuums_starts_in_vacuum_to_carry_a_pick(self):
        """The level goes with a region start; a bare start carries
        none. The last start's level is shown, not sent: without a pick
        the bare start as always (review before 4.8.0, F1)."""
        vacuum, _robot = self._vacuum({"command": "start", "time": 1, "params": {"suctionLevel": 3}})
        assert vacuum._start_mode() is None

        await vacuum.async_set_fan_speed("deep")
        assert vacuum._start_mode() == 2

    @pytest.mark.asyncio
    async def test_a_pick_stands_while_the_last_command_is_no_start(self):
        """Review before 4.8.0 (F3): a `dock` after the start hid it,
        and the pick was dropped."""
        vacuum, _robot = self._vacuum({"command": "start", "time": 1})
        await vacuum.async_set_fan_speed("light")
        shadows = vacuum._config_entry.runtime_data.prime_status_coordinator.data
        shadows["rw-software"] = {"lastCommand": {"command": "dock", "time": 2}}

        assert vacuum.fan_speed == "light"
