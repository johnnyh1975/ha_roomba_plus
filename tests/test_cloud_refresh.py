"""What a refresh of the cloud's data sets off (cloud_refresh.py)."""
from __future__ import annotations

import datetime
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roomba_plus import cloud_refresh
from tests.clients import classic_client
from tests.config_entries import make_entry
from tests.conftest import entry_mock, hass_mock
from tests.mission_records import cloud_missions, cloud_with_maps, record_of, records_of
from tests.mission_stubs import callback_env, stub_hass
from tests.runtime_data import runtime_data
from tests.robot_maps import rooms_of


def _refresh_env(*, ok=True, store=True, corrected=False, dtm=True):
    hass = MagicMock()
    entry = make_entry()
    entry.entry_id = "e1"
    tasks = []
    entry.async_create_task = lambda _h, coro, **k: tasks.append(coro) or (coro.close() if hasattr(coro, "close") else None)
    coordinator = MagicMock(last_update_success=ok, missions=cloud_missions([]), cloud_missions=cloud_missions([]))
    if store:
        ms = MagicMock()
        ms.backfill_from_cloud.return_value = SimpleNamespace(corrected=corrected, enriched=False)
        ms.async_save = AsyncMock()
        entry.runtime_data.mission_store = ms
    else:
        entry.runtime_data.mission_store = None
    entry.runtime_data.dirt_threshold_manager = MagicMock(async_evaluate=AsyncMock()) if dtm else None
    return hass, entry, coordinator, tasks


def _align_env(hass, *, points=True, regions=True, geometry=True, aligner=None, ok=True):
    entry = make_entry()
    entry.runtime_data.geometry_store = MagicMock(door_markers=[]) if geometry else None
    entry.runtime_data.umf_aligner = aligner
    coordinator = MagicMock()
    coordinator.umf_data = {"points2d": [{"x": 0}] if points else [], "regions": []}
    coordinator.regions = rooms_of([{"id": "3"}] if regions else [])
    coordinator.last_update_success = ok
    coordinator.missions = coordinator.cloud_missions = cloud_missions([])
    return entry, coordinator


def _home_with_doors(coordinator, *, missions=3):
    """A map in metres whose outline has three door-wide gaps, and
    missions that went from room to room."""
    points = [(0, 0), (4, 0), (4, 3), (4, 3.8), (4, 7), (9, 7), (9, 6.2), (9, 2), (8.2, 2), (0, 2)]
    coordinator.umf_data = {
        "points2d": [{"id": f"p{i}", "coordinates": list(xy)} for i, xy in enumerate(points)],
        "regions": [{"id": "1", "name": "Kitchen",
                     "geometry": {"ids": [["p0", "p1", "p2", "p9"]]}}],
        "pmap_id": "map-a", "version_id": "v2",
    }
    coordinator.missions = coordinator.cloud_missions = cloud_missions([
        {"startTime": n, "timeline": {"finEvents": [{"type": "traversal"}]}}
        for n in range(missions)
    ])
    return coordinator


def _gs_coverage_env(*, aligned=True, watermark=0):
    """Minimal runtime_data + mission_store fixture for exercising
    _async_update_gs_smart_coverage() directly (not through the hook)."""
    hass = hass_mock()
    entry = entry_mock(schedule_on=hass)
    entry.entry_id = "test_entry"

    gs = MagicMock()
    gs.last_processed_nmssn = watermark
    gs.async_save = AsyncMock()

    aligner = MagicMock()
    aligner.aligned = aligned
    aligner.umf_to_pose.side_effect = lambda x, y: (x * 10, y * 10)

    ms = MagicMock()

    data = runtime_data()
    data.grid_store = gs
    data.umf_aligner = aligner
    data.mission_store = ms
    entry.runtime_data = data

    return hass, entry, data, gs, aligner, ms


def _real_arithmetic_aligner():
    """A MagicMock aligner whose umf_to_pose() actually does the real
    UmfAligner arithmetic (cos_r * x_umf - sin_r * y_umf + tx, ...)
    instead of an identity/None-branching stub — needed to expose the
    v3.4.0 bug-hunt finding below, since an identity mock silently
    passes non-numeric input straight through without ever hitting the
    TypeError the real aligner would raise."""
    aligner = MagicMock()
    aligner.aligned = True

    def _umf_to_pose(x, y):
        rot, tx, ty = 0.0, 10.0, 20.0
        cos_r, sin_r = 1.0, 0.0  # cos(0), sin(0) — avoids importing math here
        return (cos_r * x - sin_r * y + tx, sin_r * x + cos_r * y + ty)

    aligner.umf_to_pose.side_effect = _umf_to_pose
    return aligner


class TestCloudRefreshCallbackDispatchesV320Checks:
    """make_cloud_refresh_callback's _on_cloud_refresh_complete dispatches
    the surviving grid-store-dependent check.

    v3.5.0 Repairs redesign: of the former five v3.2.0 checks, only
    furniture_change (layout-change detection) remains a repair. The others
    were removed — room_accessibility/stuck_hotspot data is already exposed
    via the ?format=hazards endpoint + map, coverage_frequency was a
    derivable nudge, and health_trend/performance are already surfaced by
    their sensors. This test pins the surviving dispatch so it can't
    silently drop out on a later refactor.
    """

    def _run_callback(self):
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(
            corrected=0, enriched=0,
        )
        rd.dirt_threshold_manager = None
        rd.grid_store = MagicMock()
        rd.umf_aligner = MagicMock()
        rd.robot_profile_store = MagicMock()

        cloud_coordinator = MagicMock()
        cloud_coordinator.last_update_success = True
        cloud_coordinator.umf_data = {}   # version_id absent -> no realign branch

        callback_fn = make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
        callback_fn()

        return [
            call.kwargs.get("name")
            for call in config_entry.async_create_task.call_args_list
        ]

    def test_furniture_change_dispatched(self):
        dispatched = self._run_callback()
        assert "roomba_plus_furniture_change_check" in dispatched

    def test_removed_checks_not_dispatched(self):
        """The four v3.5.0-removed checks must no longer be dispatched."""
        dispatched = set(self._run_callback())
        for gone in (
            "roomba_plus_room_accessibility_check",
            "roomba_plus_stuck_hotspot_check",
            "roomba_plus_coverage_frequency_check",
            "roomba_plus_dirt_correlation_check",
        ):
            assert gone not in dispatched

    def test_bootstrap_dispatched_even_when_aligner_is_none(self):
        """v3.5.1 bug-hunt fix (mdarocha field report): the bootstrap task
        must be scheduled when map_capability is SMART EVEN IF umf_aligner
        is None — that's exactly the scenario this bootstrap exists to
        rescue. Before this fix, requiring umf_aligner is not None at the
        call site meant this task was NEVER scheduled for a robot whose
        initial UMF response lacked points2d/regions at setup, no matter
        how much cloud data accumulated afterward."""
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback
        from custom_components.roomba_plus.models import MapCapability

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(
            corrected=0, enriched=0,
        )
        rd.dirt_threshold_manager = None
        rd.grid_store = MagicMock()
        rd.umf_aligner = None  # the scenario the old gate wrongly excluded
        rd.map_capability = MapCapability.SMART
        rd.robot_profile_store = MagicMock()

        cloud_coordinator = MagicMock()
        cloud_coordinator.last_update_success = True
        cloud_coordinator.umf_data = {}

        callback_fn = make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
        callback_fn()

        dispatched = [
            call.kwargs.get("name") for call in config_entry.async_create_task.call_args_list
        ]
        assert "roomba_plus_gs_smart_umf_bootstrap" in dispatched

    def test_bootstrap_not_dispatched_when_not_smart_tier(self):
        """Correctly still gated on map_capability — an EPHEMERAL robot has
        no UMF concept at all, so this must not fire regardless of
        umf_aligner's value."""
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback
        from custom_components.roomba_plus.models import MapCapability

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(
            corrected=0, enriched=0,
        )
        rd.dirt_threshold_manager = None
        rd.grid_store = MagicMock()
        rd.umf_aligner = None
        rd.map_capability = MapCapability.EPHEMERAL
        rd.robot_profile_store = MagicMock()

        cloud_coordinator = MagicMock()
        cloud_coordinator.last_update_success = True
        cloud_coordinator.umf_data = {}

        callback_fn = make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
        callback_fn()

        dispatched = [
            call.kwargs.get("name") for call in config_entry.async_create_task.call_args_list
        ]
        assert "roomba_plus_gs_smart_umf_bootstrap" not in dispatched

    def test_grid_store_dependent_checks_not_dispatched_without_grid_store(self):
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(
            corrected=0, enriched=0,
        )
        rd.dirt_threshold_manager = None
        rd.grid_store = None
        rd.umf_aligner = MagicMock()
        rd.robot_profile_store = MagicMock()

        cloud_coordinator = MagicMock()
        cloud_coordinator.last_update_success = True
        cloud_coordinator.umf_data = {}

        callback_fn = make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
        callback_fn()

        dispatched = [
            call.kwargs.get("name")
            for call in config_entry.async_create_task.call_args_list
        ]
        assert "roomba_plus_furniture_change_check" not in dispatched


class TestL5CorrelationFinalizeGlue:
    """v3.3.0 CROSS-CORR — the L5-enrichment callback wiring around
    finalize_correlation() (reading latest.get('dirt')/'started_at' from
    the real enriched-record shape via mission_store.query(days=1)) had
    no test above the store level."""

    def test_finalize_called_with_record_dirt_and_started_at(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_robot_profile_store
        hass, entry, _recorded, mission_store = callback_env()
        rps = MagicMock()
        rps.update_mission_stats.return_value = False
        rps.finalize_correlation.return_value = True
        rps.async_save = AsyncMock()
        record = record_of({
            "id": "m_1", "started_at": "2026-07-04T10:00:00+00:00",
            "dirt": 7, "timeline": {"finEvents": []},
        })
        mission_store.query.return_value = [record]

        hass.loop.run_until_complete(
            _async_update_robot_profile_store(
                hass, entry, mission_store, rps,
            )
        )
        rps.finalize_correlation.assert_called_once_with(
            "2026-07-04T10:00:00+00:00", 7.0
        )

    def test_each_map_learns_its_own_dirt_figures(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_robot_profile_store
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
        hass, entry, _recorded, mission_store = callback_env()
        entry.runtime_data.cloud_coordinator = cloud_with_maps("up", "down")
        rps = RobotProfileStore()
        rps.async_save = AsyncMock()
        mission_store.query.return_value = records_of([{
            "id": f"m_{pmap_id}", "ended_at": "2026-07-04T10:00:00+00:00",
            "pmaps_info": [{"pmap_id": pmap_id}],
            "timeline": {"finEvents": [
                {"type": "room", "room": {"rid": "1", "status": 0, "passCount": 2, "area": 100}},
            ]},
        } for pmap_id in ("up", "down")])
        hass.loop.run_until_complete(
            _async_update_robot_profile_store(hass, entry, mission_store, rps)
        )
        assert set(rps.room_dirt.to_dict()) == {"up", "down"}

    def test_missing_dirt_field_does_not_call_finalize(self):
        """Pre-enrichment records (dirt not yet merged) must not call
        finalize_correlation with garbage — the isinstance guard on
        latest.get('dirt') is the thing under test."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_robot_profile_store
        hass, entry, _recorded, mission_store = callback_env()
        rps = MagicMock()
        rps.update_mission_stats.return_value = False
        rps.room_dirt.learn.return_value = False
        record = record_of({"id": "m_1", "started_at": "2026-07-04T10:00:00+00:00",
                  "timeline": {"finEvents": []}})
        mission_store.query.return_value = [record]

        hass.loop.run_until_complete(
            _async_update_robot_profile_store(
                hass, entry, mission_store, rps,
            )
        )
        rps.finalize_correlation.assert_not_called()


class TestBootstrapUmfAlignerConstructsWhenMissing:
    """v3.5.1 bug-hunt fix (mdarocha field report) — direct tests for
    _async_bootstrap_umf_aligner's new aligner-is-None handling. Zero
    tests existed for this function before this fix — exactly matching
    the pattern this project has caught before (a function built and
    unit-tested for the case it already handled, never tested for the
    scenario it was actually meant to rescue).
    """

    def _entry(self, umf_aligner=None, grid_store=None, geometry_store=None):
        entry = entry_mock()
        entry.data = {"blid": "TEST_BLID"}
        rd = entry.runtime_data
        rd.umf_aligner = umf_aligner
        rd.geometry_store = geometry_store if geometry_store is not None else MagicMock()
        return entry

    @pytest.mark.asyncio
    async def test_constructs_aligner_when_none_and_data_now_available(self):
        """The actual fix: aligner is None, but points2d/regions ARE now
        present in cloud_coordinator.umf_data (e.g. a later refresh has
        more UMF data than was available at initial setup) — a fresh
        aligner gets constructed and stored, not silently skipped."""
        from custom_components.roomba_plus.cloud_refresh import _async_bootstrap_umf_aligner

        entry = self._entry(umf_aligner=None)
        coordinator = MagicMock()
        coordinator.umf_data = {
            "points2d": [[0.0, 0.0], [1.0, 1.0]],
            "regions": [{"id": "r1", "name": "Kitchen"}],
            "version_id": "v1",
        }
        coordinator.regions = []
        coordinator.last_update_success = True

        mock_aligner_instance = MagicMock()
        mock_aligner_instance.aligned = True
        mock_aligner_instance.align = MagicMock(return_value=0.9)

        with patch(
            "custom_components.roomba_plus.umf_aligner.UmfAligner",
            return_value=mock_aligner_instance,
        ) as mock_cls:
            await _async_bootstrap_umf_aligner(stub_hass(), entry, coordinator)

        mock_cls.assert_called_once()
        call_kwargs = mock_cls.call_args.kwargs
        assert call_kwargs["points2d"] == coordinator.umf_data["points2d"]
        assert call_kwargs["regions"] == coordinator.umf_data["regions"]
        # The constructed aligner must actually be stored, not discarded.
        assert entry.runtime_data.umf_aligner is mock_aligner_instance

    @pytest.mark.asyncio
    async def test_returns_cleanly_when_still_no_data_available(self):
        """If points2d/regions are STILL missing, this must not crash and
        must not construct anything — just wait for the next refresh."""
        from custom_components.roomba_plus.cloud_refresh import _async_bootstrap_umf_aligner

        entry = self._entry(umf_aligner=None)
        coordinator = MagicMock()
        coordinator.umf_data = {}  # still nothing
        coordinator.regions = []
        coordinator.last_update_success = True

        with patch(
            "custom_components.roomba_plus.umf_aligner.UmfAligner"
        ) as mock_cls:
            await _async_bootstrap_umf_aligner(stub_hass(), entry, coordinator)

        mock_cls.assert_not_called()
        assert entry.runtime_data.umf_aligner is None

    @pytest.mark.asyncio
    async def test_returns_cleanly_when_no_geometry_store(self):
        """Can't construct an aligner without a geometry_store to attach
        it to — must bail out safely, not crash."""
        from custom_components.roomba_plus.cloud_refresh import _async_bootstrap_umf_aligner

        entry = self._entry(umf_aligner=None, geometry_store=None)
        entry.runtime_data.geometry_store = None
        coordinator = MagicMock()
        coordinator.umf_data = {
            "points2d": [[0.0, 0.0]], "regions": [{"id": "r1"}],
        }

        with patch(
            "custom_components.roomba_plus.umf_aligner.UmfAligner"
        ) as mock_cls:
            await _async_bootstrap_umf_aligner(stub_hass(), entry, coordinator)

        mock_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_falls_through_to_traversal_refinement_if_still_unaligned(self):
        """If the freshly-constructed aligner isn't confidently aligned yet,
        this must continue into the existing traversal-evidence refinement
        path below, not stop early — the whole point is to try harder, not
        settle for a low-confidence result when better data is available."""
        from custom_components.roomba_plus.cloud_refresh import _async_bootstrap_umf_aligner

        entry = self._entry(umf_aligner=None)
        coordinator = MagicMock()
        coordinator.umf_data = {
            "points2d": [[0.0, 0.0]], "regions": [{"id": "r1"}], "version_id": "v1",
        }
        coordinator.regions = []
        coordinator.last_update_success = True
        coordinator.missions = coordinator.cloud_missions = cloud_missions([])

        mock_aligner_instance = MagicMock()
        mock_aligner_instance.aligned = False  # low confidence -> should continue
        mock_aligner_instance.align = MagicMock(return_value=0.2)
        mock_aligner_instance._door_candidates = ["x"]  # skip the re-align-first branch

        with patch(
            "custom_components.roomba_plus.umf_aligner.UmfAligner",
            return_value=mock_aligner_instance,
        ), patch(
            "custom_components.roomba_plus.cloud_refresh._extract_traversal_umf_positions",
            return_value=[],  # no traversal evidence either -> clean early return
        ) as mock_extract:
            await _async_bootstrap_umf_aligner(stub_hass(), entry, coordinator)

        # Reached the refinement path (proven by _extract_traversal_umf_positions
        # actually being called) instead of stopping right after construction.
        mock_extract.assert_called_once()


class TestGsCoverageHookDispatch:
    """Gate on the cloud-refresh hook: dispatched only when
    map_capability == SMART, grid_store, and umf_aligner are all
    present. The function itself no-ops on everything else (aligned
    state, mission_store presence, actual candidates)."""

    def _run_callback(self, *, map_capability, grid_store, umf_aligner):
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(
            corrected=0, enriched=0,
        )
        rd.dirt_threshold_manager = None
        rd.grid_store = grid_store
        rd.umf_aligner = umf_aligner
        rd.robot_profile_store = MagicMock()
        rd.map_capability = map_capability

        cloud_coordinator = MagicMock()
        cloud_coordinator.last_update_success = True
        cloud_coordinator.umf_data = {}

        callback_fn = make_cloud_refresh_callback(hass, config_entry, cloud_coordinator)
        callback_fn()

        return [
            call.kwargs.get("name")
            for call in config_entry.async_create_task.call_args_list
        ]

    def test_dispatched_when_smart_with_grid_store_and_aligner(self):
        from custom_components.roomba_plus.models import MapCapability
        dispatched = self._run_callback(
            map_capability=MapCapability.SMART,
            grid_store=MagicMock(), umf_aligner=MagicMock(),
        )
        assert "roomba_plus_gs_smart_coverage" in dispatched

    def test_not_dispatched_without_grid_store(self):
        from custom_components.roomba_plus.models import MapCapability
        dispatched = self._run_callback(
            map_capability=MapCapability.SMART,
            grid_store=None, umf_aligner=MagicMock(),
        )
        assert "roomba_plus_gs_smart_coverage" not in dispatched

    def test_not_dispatched_without_umf_aligner(self):
        from custom_components.roomba_plus.models import MapCapability
        dispatched = self._run_callback(
            map_capability=MapCapability.SMART,
            grid_store=MagicMock(), umf_aligner=None,
        )
        assert "roomba_plus_gs_smart_coverage" not in dispatched

    def test_not_dispatched_for_ephemeral_tier(self):
        from custom_components.roomba_plus.models import MapCapability
        dispatched = self._run_callback(
            map_capability=MapCapability.EPHEMERAL,
            grid_store=MagicMock(), umf_aligner=MagicMock(),
        )
        assert "roomba_plus_gs_smart_coverage" not in dispatched

    def test_dispatched_before_grid_store_reading_checks(self):
        """Ordering matters (plan §3.4): GS-SMART-COVERAGE must be queued
        before furniture_change so a same-cycle backfill is visible to it.

        v3.5.0: stuck_hotspot and room_accessibility were removed from this
        ordering constraint along with their repair checks; furniture_change
        is the only surviving grid-store-reading check.
        """
        from custom_components.roomba_plus.models import MapCapability
        dispatched = self._run_callback(
            map_capability=MapCapability.SMART,
            grid_store=MagicMock(), umf_aligner=MagicMock(),
        )
        gs_idx = dispatched.index("roomba_plus_gs_smart_coverage")
        assert dispatched.index("roomba_plus_furniture_change_check") > gs_idx, (
            "roomba_plus_furniture_change_check dispatched before "
            "roomba_plus_gs_smart_coverage"
        )


class TestGsSmartCoverageDispatchFunction:
    """_async_update_gs_smart_coverage() itself — candidate selection,
    rate cap, per-record error handling, and the actual GridStore
    update call shape."""

    @pytest.mark.asyncio
    async def test_noop_without_grid_store(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        data.grid_store = None
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        ms.records.assert_not_called()

    @pytest.mark.asyncio
    async def test_noop_without_mission_store(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        data.mission_store = None
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.update_from_mission.assert_not_called()

    @pytest.mark.asyncio
    async def test_noop_without_umf_aligner(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        data.umf_aligner = None
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        ms.records.assert_not_called()

    @pytest.mark.asyncio
    async def test_noop_when_aligner_not_aligned(self):
        """GS-SMART-UMF prerequisite: without alignment, umf_to_pose()
        would return None for everything anyway — skip the whole
        batch rather than fetch UMF data that can't be used."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env(aligned=False)
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        ms.records.assert_not_called()

    @pytest.mark.asyncio
    async def test_records_without_pmaps_info_are_not_candidates(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = records_of([
            {"id": "m_1", "nMssn": 5},  # no pmaps_info at all
        ])
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.update_from_mission.assert_not_called()
        gs.async_save.assert_not_called()

    @pytest.mark.asyncio
    async def test_records_at_or_below_watermark_are_not_candidates(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env(watermark=10)
        # `records` is a PROPERTY. These fixtures set
        # `ms.records.return_value`, which only works against a call --
        # and the code under test called it, so both sides agreed on a
        # shape the real MissionStore does not have.
        ms.records = records_of([
            {"id": "m_1", "nMssn": 10, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}]},
            {"id": "m_2", "nMssn": 9, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}]},
        ])
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.update_from_mission.assert_not_called()

    @pytest.mark.asyncio
    async def test_rate_cap_limits_candidates_per_refresh(self):
        """Plan §4.2 — at most 5 missions processed per refresh cycle,
        even with a larger backlog."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        from custom_components.roomba_plus.cloud_refresh import MissionMapUnavailable
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = records_of([
            {"id": f"m_{i}", "nMssn": i,
             "pmaps_info": [{"pmap_id": "p", "pmapv_id": f"v{i}"}]}
            for i in range(1, 9)  # 8 candidates, backlog > cap
        ])
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(side_effect=MissionMapUnavailable("no coverage")),
        ) as mock_fetch:
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        assert mock_fetch.await_count == 5

    @pytest.mark.asyncio
    async def test_candidates_processed_in_ascending_nmssn_order(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = [
            record_of({"id": "m_3", "nMssn": 30, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}],
             "started_at": "2026-07-01T10:00:00+00:00"}),
            record_of({"id": "m_1", "nMssn": 10, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}],
             "started_at": "2026-07-01T10:00:00+00:00"}),
            record_of({"id": "m_2", "nMssn": 20, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}],
             "started_at": "2026-07-01T10:00:00+00:00"}),
        ]
        payload = {"coverage_mm": [], "escape_events": []}
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(return_value=payload),
        ):
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        processed_order = [
            c.args[0] for c in gs.record_processed_nmssn.call_args_list
        ]
        assert processed_order == [10, 20, 30]

    @pytest.mark.asyncio
    async def test_unavailable_advances_watermark_no_crash(self):
        """A structurally-bad record (no coverage layer, plan D5's
        untested-lewis case) must not be retried forever — advance
        the watermark past it."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        from custom_components.roomba_plus.cloud_refresh import MissionMapUnavailable
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = records_of([
            {"id": "m_1", "nMssn": 5, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}]},
        ])
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(side_effect=MissionMapUnavailable("no coverage")),
        ):
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.record_processed_nmssn.assert_called_once_with(5)
        gs.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_generic_fetch_failure_does_not_advance_watermark(self):
        """A transient cloud/transport failure must be retried on the
        next refresh — unlike MissionMapUnavailable/-Mismatch, the
        watermark must NOT advance."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = records_of([
            {"id": "m_1", "nMssn": 5, "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}]},
        ])
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(side_effect=Exception("cloud transport error")),
        ):
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.record_processed_nmssn.assert_not_called()
        gs.async_save.assert_not_called()

    @pytest.mark.asyncio
    async def test_successful_mission_calls_update_from_mission_with_expected_shape(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        from custom_components.roomba_plus.map_renderer import (
            ROBOT_DIAMETER_MM_ISJ_SERIES,
        )
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = [
            record_of({"id": "m_1", "nMssn": 5,
             "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}],
             "started_at": "2026-07-04T10:00:00+00:00"}),
        ]
        payload = {
            "coverage_mm": [[100.0, 200.0], [300.0, 400.0]],
            "escape_events": [
                {"pose": [1.0, 2.0, 0.0], "event": "start_stuck"},
                {"pose": [3.0, 4.0, 0.0], "event": "start_evade"},  # excluded
            ],
        }
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(return_value=payload),
        ):
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())

        gs.update_from_mission.assert_called_once()
        args, kwargs = gs.update_from_mission.call_args
        pose_points, stuck_points = args
        assert pose_points == [(1000.0, 2000.0), (3000.0, 4000.0)]
        assert stuck_points == [(10.0, 20.0)]  # only start_stuck, start_evade excluded
        assert kwargs["stuck_wh"] == (5, 10)  # 2026-07-04 is a Saturday, 10:00 local
        assert kwargs["robot_radius_mm"] == ROBOT_DIAMETER_MM_ISJ_SERIES / 2
        assert kwargs["whole_home"] is True, "no scope recorded: as before"
        gs.record_processed_nmssn.assert_called_once_with(5)
        gs.async_save.assert_awaited_once_with(hass, "test_entry")

    @pytest.mark.asyncio
    async def test_a_room_mission_does_not_age_the_rest_of_the_house(self):
        """4.5.4: a pose-less i7 feeds the grid from here, and three
        single-room cleans made 598 layout-change repairs."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env()
        ms.records = [
            record_of({"id": "m_1", "nMssn": 5, "scope": "rooms",
             "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}],
             "started_at": "2026-07-04T10:00:00+00:00"}),
        ]
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(return_value={"coverage_mm": [[100.0, 200.0]], "escape_events": []}),
        ):
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        assert gs.update_from_mission.call_args.kwargs["whole_home"] is False

    @pytest.mark.asyncio
    async def test_no_candidates_does_not_call_async_save(self):
        """changed=False path — nothing to persist, don't write."""
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        hass, entry, data, gs, aligner, ms = _gs_coverage_env(watermark=100)
        ms.records = records_of([])
        await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        gs.async_save.assert_not_called()


class TestGsCoverageLiveCloudMutualExclusion:
    """Plan §2 — the actual double-counting regression scenario: a
    mission already fed via the live path (image.py) must be skipped
    by the cloud path's own candidate filter."""

    @pytest.mark.asyncio
    async def test_live_processed_mission_is_skipped_by_cloud_path(self):
        from custom_components.roomba_plus.cloud_refresh import _async_update_gs_smart_coverage
        # Simulates image.py having already called
        # grid_store.record_processed_nmssn(77) for this mission.
        hass, entry, data, gs, aligner, ms = _gs_coverage_env(watermark=77)
        ms.records = records_of([
            {"id": "m_1", "nMssn": 77,
             "pmaps_info": [{"pmap_id": "p", "pmapv_id": "v"}]},
        ])
        with patch(
            "custom_components.roomba_plus.cloud_refresh.async_fetch_mission_map",
            AsyncMock(),
        ) as mock_fetch:
            await _async_update_gs_smart_coverage(hass, entry, MagicMock())
        mock_fetch.assert_not_awaited()
        gs.update_from_mission.assert_not_called()


class TestGsCoverageHelperFunctions:
    """Unit tests for the small pure helpers backing the dispatch
    function above."""

    def test_umf_points_to_pose_converts_and_skips_unresolvable(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_umf_points_to_pose
        aligner = MagicMock()
        aligner.umf_to_pose.side_effect = (
            lambda x, y: None if x == 999 else (x + 1, y + 1)
        )
        pts = _gs_coverage_umf_points_to_pose(
            [[1.0, 2.0], [999.0, 5.0], ["bad"], [3.0, 4.0]], aligner,
        )
        assert pts == [(2.0, 3.0), (4.0, 5.0)]

    def test_classify_stuck_events_excludes_start_evade(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_classify_stuck_events
        aligner = MagicMock()
        aligner.umf_to_pose.side_effect = lambda x, y: (x, y)
        events = [
            {"pose": [1.0, 1.0, 0.0], "event": "start_stuck"},
            {"pose": [2.0, 2.0, 0.0], "event": "start_evade"},
            {"pose": [3.0, 3.0, 0.0], "event": "brush_stall_detected"},
            {"pose": [4.0, 4.0, 0.0], "event": "wheel_dropped"},
            {"pose": [5.0, 5.0, 0.0], "event": "stasis_detected"},
        ]
        result = _gs_coverage_classify_stuck_events(events, aligner)
        assert result == [(1.0, 1.0), (3.0, 3.0), (4.0, 4.0), (5.0, 5.0)]

    def test_classify_stuck_events_logs_unknown_type_not_counted(self, caplog):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_classify_stuck_events
        aligner = MagicMock()
        aligner.umf_to_pose.side_effect = lambda x, y: (x, y)
        events = [{"pose": [1.0, 1.0, 0.0], "event": "some_future_event_type"}]
        with caplog.at_level("INFO"):
            result = _gs_coverage_classify_stuck_events(events, aligner)
        assert result == []
        assert "unclassified escape_event type" in caplog.text

    def test_classify_stuck_events_skips_malformed_entries(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_classify_stuck_events
        aligner = MagicMock()
        aligner.umf_to_pose.side_effect = lambda x, y: (x, y)
        events = [
            "not_a_dict",
            {"event": "start_stuck"},  # no pose
            {"pose": [1.0, 1.0, 0.0], "event": "start_stuck"},
        ]
        result = _gs_coverage_classify_stuck_events(events, aligner)
        assert result == [(1.0, 1.0)]

    def test_mission_start_weekday_hour_matches_image_py_derivation(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_mission_start_weekday_hour
        result = _gs_coverage_mission_start_weekday_hour(
            "2026-07-04T10:00:00+00:00"
        )
        assert result == (5, 10)  # Saturday, 10:00 UTC == local in test env

    def test_mission_start_weekday_hour_handles_missing_or_bad_input(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_mission_start_weekday_hour
        assert _gs_coverage_mission_start_weekday_hour(None) is None
        assert _gs_coverage_mission_start_weekday_hour("") is None
        assert _gs_coverage_mission_start_weekday_hour("not-a-date") is None

    def test_safe_int_handles_none_and_garbage(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_safe_int
        assert _gs_coverage_safe_int(None) is None
        assert _gs_coverage_safe_int("garbage") is None
        assert _gs_coverage_safe_int("42") == 42
        assert _gs_coverage_safe_int(42) == 42


class TestGsCoverageNonNumericCoordinateResilience:
    """v3.4.0 bug hunt — coverage_mm/escape_events poses are cloud data,
    untrusted. A non-numeric coordinate reaching aligner.umf_to_pose()
    used to raise TypeError there (real arithmetic: cos_r * x_umf),
    uncaught by either helper function or their caller
    (_async_update_gs_smart_coverage has no try/except around these
    calls) — crashing the whole per-mission processing step, not just
    skipping the one bad point/event."""

    def test_umf_points_to_pose_skips_non_numeric_coordinate(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_umf_points_to_pose
        aligner = _real_arithmetic_aligner()
        pts = _gs_coverage_umf_points_to_pose(
            [["x", "y"], [1.0, 2.0]], aligner,
        )
        assert pts == [(11.0, 22.0)]  # only the valid point survives

    def test_umf_points_to_pose_skips_none_coordinate(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_umf_points_to_pose
        aligner = _real_arithmetic_aligner()
        pts = _gs_coverage_umf_points_to_pose(
            [[None, 2.0], [3.0, 4.0]], aligner,
        )
        assert pts == [(13.0, 24.0)]

    def test_classify_stuck_events_skips_non_numeric_pose(self):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_classify_stuck_events
        aligner = _real_arithmetic_aligner()
        events = [
            {"pose": ["x", "y", 0.0], "event": "start_stuck"},
            {"pose": [1.0, 2.0, 0.0], "event": "start_stuck"},
        ]
        result = _gs_coverage_classify_stuck_events(events, aligner)
        assert result == [(11.0, 22.0)]  # only the valid event survives


class TestRealign:

    @pytest.mark.parametrize("kw", [{"points": False}, {"regions": False}, {"geometry": False}])
    @pytest.mark.asyncio
    async def test_without_inputs_there_is_nothing_to_align(self, hass, kw):
        entry, coordinator = _align_env(hass, **kw)
        await cloud_refresh._async_realign(hass, entry, coordinator)
        assert entry.runtime_data.umf_aligner is None

    @pytest.mark.asyncio
    async def test_a_new_aligner_replaces_the_old(self, hass, monkeypatch):
        from custom_components.roomba_plus import umf_aligner

        fake = MagicMock(align=MagicMock(return_value=0.9), aligned=True)
        monkeypatch.setattr(umf_aligner, "UmfAligner", lambda **_k: fake)
        entry, coordinator = _align_env(hass)
        # And the notice about unnamed rooms asks the new map (4.9.2).
        asked = []
        monkeypatch.setattr(
            cloud_refresh, "async_check_room_names", lambda _h, e: asked.append(e.runtime_data.umf_aligner))
        await cloud_refresh._async_realign(hass, entry, coordinator)
        assert entry.runtime_data.umf_aligner is fake
        assert asked == [fake]

    @pytest.mark.asyncio
    async def test_the_room_outlines_survive_a_new_map_version(self, hass):
        """A new map version rebuilt the aligner from the room LIST, which
        has names and no outlines, so the rooms map lost every room until
        Home Assistant restarted. Setup has always used the map's own
        regions, which carry the outlines; the rebuild does the same now."""
        corners = [(0, 0), (5, 0), (5, 5), (0, 5)]
        entry, coordinator = _align_env(hass)
        entry.options = {}
        coordinator.umf_data = {
            "points2d": [
                {"id": f"p{i}", "coordinates": [x, y]}
                for i, (x, y) in enumerate(corners)
            ],
            "regions": [{
                "id": "1", "name": "Kitchen",
                "geometry": {"ids": [["p0", "p1", "p2", "p3"]]},
            }],
            "pmap_id": "map-a",
            "version_id": "v2",
        }
        coordinator.regions = rooms_of([{"id": "1", "name": "Kitchen"}])

        await cloud_refresh._async_realign(hass, entry, coordinator)

        aligner = entry.runtime_data.umf_aligner
        assert set(aligner.room_polygons_umf) == {"1"}
        assert aligner.pmap_version_id == "v2"
        assert aligner.pmap_id == "map-a"


class TestAlignFromTheHistoryAtHand:
    """#306 (@AlbertoMPinto, Combo j9+): a robot that sends no position by
    itself is aligned from the cloud's missions. Setup and a new map
    version left that to the next cloud refresh, up to a day later."""

    @pytest.mark.asyncio
    async def test_a_new_map_version_stays_aligned(self, hass):
        entry, coordinator = _align_env(hass)
        entry.options = {}
        await cloud_refresh._async_realign(hass, entry, _home_with_doors(coordinator))
        assert entry.runtime_data.umf_aligner.aligned

    @pytest.mark.asyncio
    async def test_too_few_missions_prove_nothing(self, hass):
        entry, coordinator = _align_env(hass)
        entry.options = {}
        await cloud_refresh._async_realign(hass, entry, _home_with_doors(coordinator, missions=2))
        assert not entry.runtime_data.umf_aligner.aligned

    @pytest.mark.asyncio
    async def test_the_robots_own_doors_decide_where_there_are_any(self, hass):
        entry, coordinator = _align_env(hass)
        entry.options = {}
        entry.runtime_data.geometry_store.door_markers = [MagicMock(mission_count=2, cx=0.0, cy=0.0)]
        await cloud_refresh._async_realign(hass, entry, _home_with_doors(coordinator))
        aligner = entry.runtime_data.umf_aligner
        assert not aligner.aligned
        assert aligner._bootstrap_markers == []


class TestBootstrapAligner:

    @pytest.mark.asyncio
    async def test_no_geometry_means_no_aligner(self, hass):
        entry, coordinator = _align_env(hass, geometry=False)
        await cloud_refresh._async_bootstrap_umf_aligner(hass, entry, coordinator)
        assert entry.runtime_data.umf_aligner is None

    @pytest.mark.asyncio
    async def test_no_map_points_means_no_aligner(self, hass):
        entry, coordinator = _align_env(hass, points=False)
        await cloud_refresh._async_bootstrap_umf_aligner(hass, entry, coordinator)
        assert entry.runtime_data.umf_aligner is None

    @pytest.mark.asyncio
    async def test_an_aligner_that_aligns_at_once_is_kept_and_done(self, hass, monkeypatch):
        from custom_components.roomba_plus import umf_aligner

        fake = MagicMock(align=MagicMock(return_value=0.9), aligned=True)
        monkeypatch.setattr(umf_aligner, "UmfAligner", lambda **_k: fake)
        entry, coordinator = _align_env(hass)
        await cloud_refresh._async_bootstrap_umf_aligner(hass, entry, coordinator)
        assert entry.runtime_data.umf_aligner is fake
        assert fake.align.call_count == 1

    @pytest.mark.parametrize("markers,ok", [(2, True), (0, False)])
    @pytest.mark.asyncio
    async def test_an_unaligned_aligner_waits_for_doors_or_a_good_refresh(self, hass, markers, ok):
        """Enough door markers already, or a failed cloud refresh: no
        bootstrap from history now."""
        aligner = MagicMock(aligned=False, _door_candidates=[1])
        entry, coordinator = _align_env(hass, aligner=aligner, ok=ok)
        entry.runtime_data.geometry_store.door_markers = [MagicMock(mission_count=3)] * markers
        await cloud_refresh._async_bootstrap_umf_aligner(hass, entry, coordinator)
        aligner.align.assert_not_called()

    @pytest.mark.asyncio
    async def test_older_traversal_missions_come_from_the_paging_request(self, hass, monkeypatch):
        """4.3.0b4. Without traversal evidence in the refresh's records,
        the bootstrap asks for OLDER missions. It used the Classic request
        (count=500, before=...), which a 980 and an i7 answer with the same
        recent window -- the records that had no evidence. It now uses
        get_mission_history_page(), measured to page on both."""
        from custom_components.roomba_plus.const import CONF_BLID

        aligner = MagicMock(aligned=False, _door_candidates=[1])
        entry, coordinator = _align_env(hass, aligner=aligner)
        entry.data = {CONF_BLID: "BLID1"}
        coordinator.missions = coordinator.cloud_missions = cloud_missions([{"startTime": 500}, {"startTime": 300}])
        older = [{"startTime": 200, "nMssn": 7}]
        coordinator.api.get_mission_history_page = AsyncMock(return_value=older)
        coordinator.api.get_mission_history = AsyncMock(side_effect=AssertionError("Classic request"))
        monkeypatch.setattr(
            cloud_refresh, "_extract_traversal_umf_positions",
            lambda records, _aligner: ["door"] if [r.number for r in records] == [7] else [],
        )

        await cloud_refresh._async_bootstrap_umf_aligner(hass, entry, coordinator)

        coordinator.api.get_mission_history_page.assert_awaited_once_with(
            "BLID1", before=300, page_size=100
        )
        aligner.set_bootstrap_markers.assert_called_once_with(["door"])


class TestCloudRefreshHook:

    def _run(self, monkeypatch, **kw):
        monkeypatch.setattr(cloud_refresh, "_umf_version_changed", lambda *_a: False)
        hass, entry, coordinator, tasks = _refresh_env(**kw)
        cloud_refresh.make_cloud_refresh_callback(hass, entry, coordinator)()
        return entry, tasks

    def test_a_failed_refresh_only_checks_staleness(self, monkeypatch):
        entry, tasks = self._run(monkeypatch, ok=False)
        assert len(tasks) == 1
        entry.runtime_data.mission_store.backfill_from_cloud.assert_not_called()

    def test_no_mission_store_stops_after_the_staleness_check(self, monkeypatch):
        _entry, tasks = self._run(monkeypatch, store=False)
        assert len(tasks) == 1

    def test_corrections_are_saved_and_demand_cleaning_evaluated(self, monkeypatch):
        entry, tasks = self._run(monkeypatch, corrected=True)
        entry.runtime_data.mission_store.backfill_from_cloud.assert_called_once()
        assert len(tasks) >= 3, "staleness check, save, demand evaluation"


class TestProfileStoreLearning:

    @pytest.mark.asyncio
    async def test_coverage_and_lifetime_area_are_learned(self, hass):
        rps = MagicMock()
        rps.update_lifetime_sqft_tracking.return_value = True
        rps.async_save = AsyncMock()
        entry = make_entry()
        entry.entry_id = "e1"
        entry.runtime_data.grid_store = MagicMock(edge_coverage_ratio=MagicMock(return_value=0.8))
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {"state": {"reported": {"runtimeStats": {"sqft": 4000}}}}
        ms = MagicMock()
        ms.query.return_value = records_of([{"timeline": {"finEvents": [
            {"type": "travel"}, {"type": "room", "room": {"rid": "3", "status": 1}}]}}])
        await cloud_refresh._async_update_robot_profile_store(hass, entry, ms, rps)
        rps.update_coverage_baseline.assert_called_once_with(0.8)
        rps.update_lifetime_sqft_tracking.assert_called_once_with(4000.0)

    async def test_a_broken_coverage_grid_does_not_keep_the_rest_from_being_saved(self, hass):
        profile = MagicMock(async_save=AsyncMock())
        entry = make_entry()
        entry.runtime_data.grid_store = MagicMock(edge_coverage_ratio=MagicMock(side_effect=ValueError))
        missions = MagicMock()
        missions.query.return_value = []
        await cloud_refresh._async_update_robot_profile_store(hass, entry, missions, profile)
        profile.update_coverage_baseline.assert_not_called()
        profile.async_save.assert_awaited_once()


class TestWhatTheCoverageAndTheMapRead:
    """What the helpers do with data they cannot use."""

    def test_traversals_need_two_door_candidates(self):
        assert cloud_refresh._extract_traversal_umf_positions(cloud_missions([]), SimpleNamespace(_door_candidates=[1])) == []

    def test_too_few_missions_with_traversals_give_nothing(self):
        aligner = SimpleNamespace(_door_candidates=[1, 2])
        records = [{"timeline": {"finEvents": [{"type": "traversal"}]}}]
        assert cloud_refresh._extract_traversal_umf_positions(cloud_missions(records), aligner, min_missions=3) == []

    @pytest.mark.parametrize("value", [None, "", "garbage", 12345])
    def test_an_unreadable_start_has_no_weekday(self, value):
        assert cloud_refresh._gs_coverage_mission_start_weekday_hour(value) is None


class TestTheCloudMergeIsShownAtOnce:
    """4.2.14, @FJSoninC: after the cloud's room events came in, the room
    history and the last mission summary kept the pre-merge rooms until a
    manual refresh -- they re-render on robot messages, and a docked
    robot may send none for hours."""

    def _run(self, *, changed: bool):
        from datetime import datetime, timezone

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        config_entry.data = {"blid": "BLID9"}
        config_entry.created_at = datetime(2026, 9, 20, tzinfo=timezone.utc)
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(corrected=0, enriched=0)
        rd.mission_store.adopt_missing_from_cloud.return_value = 0
        rd.mission_store.store_rooms_from_timelines.return_value = 1 if changed else 0
        rd.dirt_threshold_manager = None
        rd.grid_store = None
        rd.robot_profile_store = None
        cc = MagicMock()
        cc.last_update_success = True
        cc.umf_data = {}
        with patch.object(cloud_refresh, "async_dispatcher_send") as send, \
             patch.object(cloud_refresh, "region_names_across_maps", return_value={"6": "Office"}):
            cloud_refresh.make_cloud_refresh_callback(hass, config_entry, cc)()
        return send, rd.mission_store, config_entry

    def test_a_change_re_renders_the_robots_entities(self):
        from custom_components.roomba_plus.const import mission_store_changed_signal

        send, store, entry = self._run(changed=True)
        send.assert_called_once()
        assert send.call_args.args[1] == mission_store_changed_signal("BLID9")
        store.store_rooms_from_timelines.assert_called_once()
        assert store.adopt_missing_from_cloud.call_args.kwargs["since_ts"] == entry.created_at.timestamp()

    async def test_a_restart_brings_the_clouds_rooms_too(
        self, hass, monkeypatch, aioclient_mock, hass_storage, enable_custom_integrations,
    ):
        """A mission recorded with the room that was seen, its report
        there since: the next start stores the report's rooms."""
        from tests.fake_irobot_cloud import I3PLUS_BLID, i3plus_cloud, idle_on_the_i3plus_map
        from tests.replay import Replay

        cloud = i3plus_cloud()
        cloud.install(aioclient_mock)
        robot = Replay(hass, monkeypatch, blid=I3PLUS_BLID)
        entry = await robot.setup(idle_on_the_i3plus_map(), cloud=cloud)
        await robot.unload()
        key = f"roomba_plus_missions_{entry.entry_id}"
        hass_storage[key] = {"version": 1, "key": key, "data": {"records": [{
            "id": "m_1787800000", "result": "completed",
            "started_at": "2026-08-27T03:06:40+00:00", "ended_at": "2026-08-27T03:36:40+00:00",
            "last_cleaned_rooms": ["Salon", "Kuchnia"],
            "timeline": {"finEvents": [
                {"type": "room", "ts": 1787800100, "ets": 1787801000,
                 "room": {"rid": "4", "status": 0, "area": 100, "totalArea": 100}},
            ]},
        }]}}
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass_storage[key]["data"]["records"][0]["last_cleaned_rooms"] == ["Kuchnia"]
        await robot.unload()

    def test_no_change_no_signal(self):
        send, _store, _entry = self._run(changed=False)
        send.assert_not_called()

    def test_a_state_that_cannot_be_read_only_loses_the_default_mode(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.cloud_refresh import learn_room_times_from_store

        store = MagicMock()
        store.learn_room_times.return_value = (1, 1)
        entry = SimpleNamespace(runtime_data=runtime_data(
            robot_profile_store=SimpleNamespace(
                room_estimate_cache={}, room_times_learned=[], room_runs=[], room_runs_seeded=True,
            ),
            roomba=SimpleNamespace(master_state=None),  # reading the state raises
        ))
        assert learn_room_times_from_store(entry, store, {}, None) == (1, 1)
        assert store.learn_room_times.call_args.args[4] is None
        assert learn_room_times_from_store(SimpleNamespace(runtime_data=None), store, {}, None) == (0, 0)

    def test_room_times_are_learned_and_saved(self):
        """4.2.15: the refresh learns room times from the timelines it
        merged; the profile store holds the figures and the missions they
        came from, so one save keeps them together."""
        from unittest.mock import AsyncMock

        hass = hass_mock()
        config_entry = entry_mock(schedule_on=hass)
        config_entry.entry_id = "test_entry"
        config_entry.data = {"blid": "BLID9"}
        rd = config_entry.runtime_data
        rd.mission_store = MagicMock()
        rd.mission_store.backfill_from_cloud.return_value = MagicMock(corrected=0, enriched=0)
        rd.mission_store.adopt_missing_from_cloud.return_value = 0
        rd.mission_store.store_rooms_from_timelines.return_value = 0
        rd.mission_store.learn_room_times.return_value = (3, 1)
        rd.robot_profile_store = MagicMock(room_estimate_cache={}, room_times_learned=[], async_save=AsyncMock())
        rd.roomba_reported_state = lambda: {"sku": "m611020"}
        rd.dirt_threshold_manager = None
        rd.grid_store = None
        cc = MagicMock(last_update_success=True, umf_data={})
        with patch.object(cloud_refresh, "async_dispatcher_send") as send, \
             patch.object(cloud_refresh, "region_names_across_maps", return_value={"1": "A"}):
            cloud_refresh.make_cloud_refresh_callback(hass, config_entry, cc)()

        args = rd.mission_store.learn_room_times.call_args.args
        assert args[0] is rd.robot_profile_store.room_estimate_cache
        assert args[1] is rd.robot_profile_store.room_times_learned
        assert args[4] == "mop", "a Braava's records are mop runs"
        names = [c.kwargs.get("name") for c in config_entry.async_create_task.call_args_list]
        assert "roomba_plus_room_times_save" in names, "figures and learned missions, one save"
        send.assert_not_called()

    def test_a_mock_entry_has_no_creation_time(self):
        """A mock's timestamp() would be a number near 1970 -- a floor that
        imports the whole cloud history."""
        from datetime import datetime, timezone

        from custom_components.roomba_plus.cloud_refresh import entry_created_ts

        assert entry_created_ts(MagicMock()) is None
        assert entry_created_ts(object()) is None
        entry = make_entry()
        entry.created_at = datetime(2026, 9, 20, tzinfo=timezone.utc)
        assert entry_created_ts(entry) == entry.created_at.timestamp()


class TestAClassicMissionIsReassessedWithTheCloudsNumbers:
    """4.5.0. A Classic robot reports no dirt count; it comes with the
    cloud's mission history minutes after `roomba_plus_mission_completed`,
    which therefore never said `dirt_spike` there. When the numbers make
    the mission unusual, `roomba_plus_mission_reassessed` says it -- once."""

    NOW = datetime.datetime(2026, 10, 18, 9, 0, tzinfo=datetime.timezone.utc)

    def _store(self, newest_ended_ago=datetime.timedelta(minutes=10)):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        for day in range(20, 0, -1):
            end = self.NOW - datetime.timedelta(days=day)
            store.append_validated(record_of({
                "id": f"m_{int(end.timestamp()) - 2700}",
                "started_at": (end - datetime.timedelta(minutes=45)).isoformat(),
                "ended_at": end.isoformat(),
                "duration_min": 45, "area_sqft": 300, "result": "completed",
                "dirt": 10, "missionId": f"cloud-{day}",
            }))
        end = self.NOW - newest_ended_ago
        store.append_validated(record_of({
            "id": f"m_{int(end.timestamp()) - 2700}",
            "started_at": (end - datetime.timedelta(minutes=45)).isoformat(),
            "ended_at": end.isoformat(),
            "duration_min": 45, "area_sqft": 300, "result": "completed",
        }))
        cloud = [{
            "timestamp": int(end.timestamp()), "startTime": int(end.timestamp()) - 2700,
            "dirt": 100, "sqft": 300, "missionId": "cloud-new",
        }]
        return store, cloud

    def _refresh(self, store, cloud, times=1):
        from custom_components.roomba_plus.cloud_refresh import make_cloud_refresh_callback

        hass = hass_mock()
        config_entry = entry_mock()
        config_entry.entry_id = "entry_1"
        config_entry.title = "Robbie"
        rd = config_entry.runtime_data
        rd.mission_store = store
        rd.dirt_threshold_manager = None
        rd.grid_store = None
        rd.robot_profile_store = None
        coordinator = MagicMock()
        coordinator.last_update_success = True
        coordinator.missions = coordinator.cloud_missions = cloud_missions(cloud)
        coordinator.umf_data = {}
        coordinator.regions_by_pmap = {}
        coordinator.pmaps = []
        # Both clocks: the baseline is the last 30 days by dt_util.now(),
        # and with only the first pinned this test failed from 29.10.2026
        # on, when the oldest of its 20 missions left the real window.
        with patch("custom_components.roomba_plus.cloud_refresh.dt_util.utcnow",
                   return_value=self.NOW), \
             patch("custom_components.roomba_plus.mission_store.dt_util.now",
                   return_value=self.NOW):
            callback_fn = make_cloud_refresh_callback(hass, config_entry, coordinator)
            for _ in range(times):
                callback_fn()
        fired = [
            c.args[1] for c in hass.bus.async_fire.call_args_list
            if c.args[0] == "roomba_plus_mission_reassessed"
        ]
        tasks = [c.kwargs.get("name") for c in config_entry.async_create_task.call_args_list]
        return fired, tasks

    def test_a_dirt_spike_is_said_once_the_numbers_are_there(self):
        store, cloud = self._store()
        fired, tasks = self._refresh(store, cloud, times=2)
        assert len(fired) == 1, "once, not on every refresh"
        assert fired[0]["anomaly_reason"] == "dirt_spike"
        assert fired[0]["anomaly_reason_before"] is None
        assert fired[0]["entry_id"] == "entry_1" and fired[0]["name"] == "Robbie"
        assert fired[0]["mission_id"] == store.latest().id
        assert fired[0]["recommended_action"]
        assert "roomba_plus_mission_anomaly_after_cloud" in tasks

    def test_an_ordinary_mission_says_nothing(self):
        store, cloud = self._store()
        cloud[0]["dirt"] = 11
        fired, tasks = self._refresh(store, cloud)
        assert fired == []
        assert "roomba_plus_mission_anomaly_after_cloud" not in tasks

    def test_a_mission_older_than_a_day_is_not_brought_up_again(self):
        store, cloud = self._store(newest_ended_ago=datetime.timedelta(hours=30))
        fired, _ = self._refresh(store, cloud)
        assert fired == []
        assert store.latest().dirt == 100, "merged all the same"

    def test_a_mission_already_matched_is_not_waiting(self):
        """The cloud's later refreshes bring the same mission again, now and
        then with one more field: a matched mission is judged once."""
        from custom_components.roomba_plus.cloud_refresh import missions_waiting_for_cloud

        store, _cloud = self._store()
        newest = store.latest()
        assert [r for r, _ in missions_waiting_for_cloud(store, self.NOW)] == [newest]
        newest.cloud_id = "cloud-new"
        assert missions_waiting_for_cloud(store, self.NOW) == []

    def test_unusual_before_and_ordinary_now_says_nothing(self):
        """The cloud's numbers can clear a mission, too; that is no news."""
        from custom_components.roomba_plus.cloud_refresh import announce_reassessed_missions

        store = MagicMock()
        store.explain_mission.return_value = {"anomaly_reason": None}
        hass = hass_mock()
        config_entry = entry_mock()
        record = record_of({"id": "m_1", "missionId": "cloud-1"})
        assert announce_reassessed_missions(
            hass, config_entry, store, [(record, "incomplete_coverage")],
        ) == 0
        hass.bus.async_fire.assert_not_called()


class TestAnUnreadableStart:
    """4.7-10: said in the log instead of passed over in silence."""

    def test_an_unreadable_start_time_names_the_value(self, caplog):
        from custom_components.roomba_plus.cloud_refresh import _gs_coverage_mission_start_weekday_hour

        caplog.set_level(logging.DEBUG, logger="custom_components.roomba_plus.cloud_refresh")
        assert _gs_coverage_mission_start_weekday_hour("2026-13-45T00:00:00") is None
        assert "mission start '2026-13-45T00:00:00' unreadable" in caplog.text


class TestTheTravelSignalIsCheckedAgainstTheCloud:
    """#257, @willfanguy's i4: the cloud's timeline shows whether the travel
    signal also fires for a drive inside a room."""

    def test_the_cloud_refresh_checks_and_asks_for_a_save(self):
        profile = SimpleNamespace(travel_checks=[])
        entry = SimpleNamespace(runtime_data=runtime_data(robot_profile_store=profile))
        timeline = {"finEvents": [
            {"type": "room", "ts": 1, "room": {"rid": "2"}},
            {"type": "room", "ts": 2, "room": {"rid": "1"}},
        ]}
        store = SimpleNamespace(records=[
            record_of({"id": "m_1", "travel_room_changes": 4, "timeline": timeline}),
        ])

        assert cloud_refresh.check_travel_rooms(entry, store) is True
        assert profile.travel_checks == [
            {"mission": "m_1", "travel": 4, "cloud": 1, "agrees": False},
        ]
        assert cloud_refresh.check_travel_rooms(entry, store) is False

    def test_no_profile_no_check(self):
        entry = SimpleNamespace(runtime_data=runtime_data(robot_profile_store=None))
        assert cloud_refresh.check_travel_rooms(entry, SimpleNamespace(records=records_of([]))) is False


def test_the_cloud_coverage_dates_its_stucks_by_the_mission():
    """4.8-14: a stuck from the cloud's coverage keeps its mission's date."""
    from custom_components.roomba_plus.cloud_refresh import _gs_coverage_mission_day

    assert _gs_coverage_mission_day("2026-12-05T10:00:00+00:00") == 20_792
    assert _gs_coverage_mission_day(None) is None
    assert _gs_coverage_mission_day("not a date") is None


def test_a_stuck_is_dated_by_the_local_day(monkeypatch):
    """Review 4.8, C11: the weekday and hour of a stuck are local, and so
    is its date now. 23:30 UTC on 5 December is 00:30 on the 6th in Berlin."""
    import zoneinfo

    from homeassistant.util import dt as dt_util

    from custom_components.roomba_plus.cloud_refresh import _gs_coverage_mission_day

    berlin = zoneinfo.ZoneInfo("Europe/Berlin")
    monkeypatch.setattr(dt_util, "as_local", lambda moment: moment.astimezone(berlin))
    assert _gs_coverage_mission_day("2026-12-05T23:30:00+00:00") == 20_793


@pytest.mark.asyncio
async def test_a_cloud_refresh_asks_demand_cleaning_to_evaluate(
    hass, monkeypatch, aioclient_mock, enable_custom_integrations,
):
    """v2.4.2: demand cleaning is evaluated after every cloud refresh.
    The test that guarded this replayed its own copy of the handler
    (removed in 4.9); this runs the real one, against the fake cloud."""
    from unittest.mock import AsyncMock

    from custom_components.roomba_plus.dirt_threshold_manager import DirtThresholdManager
    from tests.fake_classic_robot import FakeClassicRobot
    from tests.fake_irobot_cloud import I3PLUS_BLID, i3plus_cloud, idle_on_the_i3plus_map
    from tests.replay import Replay

    evaluate = AsyncMock()
    monkeypatch.setattr(DirtThresholdManager, "async_evaluate", evaluate)
    cloud = i3plus_cloud()
    cloud.install(aioclient_mock)
    replay = Replay(hass, monkeypatch, blid=I3PLUS_BLID)
    entry = await replay.setup(
        idle_on_the_i3plus_map(), cloud=cloud, robot=FakeClassicRobot(I3PLUS_BLID),
        options={"demand_cleaning_enabled": True},
    )
    try:
        coordinator = entry.runtime_data.cloud_coordinator
        evaluate.reset_mock()

        await coordinator.async_refresh()
        await hass.async_block_till_done()

        evaluate.assert_awaited_once_with(coordinator, entry.entry_id)
    finally:
        await replay.unload()
