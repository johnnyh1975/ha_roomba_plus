"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



from dataclasses import replace
import pytest

from tests.conftest import robot_mock
import re
import uuid
from unittest.mock import AsyncMock, MagicMock
from unittest.mock import patch
from custom_components.roomba_plus.maintenance_store import MaintenanceStore
from custom_components.roomba_plus.mission_store import MissionStore
from custom_components.roomba_plus.repairs import async_check_furniture_change
from custom_components.roomba_plus.repairs import async_check_battery_contact_issue
from custom_components.roomba_plus.repairs import async_check_mixed_schedule
from custom_components.roomba_plus.repairs import async_enrich_drift_issue
from custom_components.roomba_plus.repairs import async_check_favorite_multi_command
import sys
from custom_components.roomba_plus.umf_aligner import UmfAligner
from custom_components.roomba_plus.entity import IRobotEntity
from custom_components.roomba_plus.repairs import _DOCK_ABORTS_THRESHOLD
from custom_components.roomba_plus.repairs import _DOCK_CHATTERS_THRESHOLD
from custom_components.roomba_plus.repairs import _DOCK_KNOCKOFFS_THRESHOLD
from custom_components.roomba_plus.repairs import async_check_dock_health
from types import SimpleNamespace
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.roomba_plus import repairs as rp
from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
from custom_components.roomba_plus.const import DOMAIN
from homeassistant.helpers import issue_registry as ir
from tests.mission_records import record_of


_ep = sys.modules.get('homeassistant.helpers.entity_platform')


def _make_entry(mission_store=None, maintenance_store=None):
    entry = MagicMock()
    # v3.5.1 bug-hunt fix — see TestErrorRecurrence._entry's comment further
    # down for the full explanation (module-level _event_armed state in
    # repairs.py can leak between tests if entry_id is left to MagicMock's
    # default object-identity representation).
    entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
    data = MagicMock()
    data.mission_store = mission_store or MissionStore()
    data.maintenance_store = maintenance_store or MaintenanceStore()
    # Only the two fields that are actually read remain here. Four
    # siblings were removed with the F6a/F6b scaffolding -- the
    # fixture kept setting them long after nothing consumed them,
    # and MagicMock accepted every one without complaint.
    data.cleaning_speed_trend_value = "stable"
    data.battery_retention_value = 95.0
    data.roomba_reported_state = MagicMock(return_value={"bbrun": {"hr": 100}})
    entry.runtime_data = data
    entry.options = {"brush_hours": 150, "filter_hours": 150}
    return entry


def _make_hass():
    hass = MagicMock()
    hass.loop = None
    return hass


def _iso(days_ago: float = 0) -> str:
    from datetime import datetime, timezone, timedelta
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return dt.isoformat()


def _record(result="completed", initiator="schedule", dirt=10, sqft=200,
            dur_m=45, days_ago=1.0):
    return record_of({
        "id": f"m_{int(days_ago*1000)}",
        "started_at": _iso(days_ago),
        "ended_at": _iso(days_ago - 0.04),
        "result": result,
        "initiator": initiator,
        "dirt": dirt,
        "sqft": sqft,
        "durationM": dur_m,
        "duration_min": dur_m,
    })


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


def _make_entity(vacuum_state: dict):
    entity = object.__new__(IRobotEntity)
    entity._blid = "test"
    entity._roomba = MagicMock()
    entity.vacuum_state = vacuum_state
    return entity


def _find_desc(key: str):
    from custom_components.roomba_plus.sensor import SENSORS
    for desc in SENSORS:
        if desc.key == key:
            return desc
    return None


def _make_config_entry(bbchg: dict):
    """Build a mock config_entry whose vacuum has the given bbchg state.

    The maintenance store is a real one (the dock check keeps its counter
    history there, 4.7.0b3); only its save is replaced.
    """
    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.title = "Upstairs"
    entry.runtime_data.roomba_reported_state.return_value = {"bbchg": bbchg}
    store = MaintenanceStore()
    store.async_save = AsyncMock()
    entry.runtime_data.maintenance_store = store
    return entry


async def _dock_rise(hass, entry, before: dict, after: dict):
    """The dock check twice on one day: first with `before` (which only
    starts the history), then with `after`."""
    entry.runtime_data.roomba_reported_state.return_value = {"bbchg": before}
    await async_check_dock_health(hass, entry)
    entry.runtime_data.roomba_reported_state.return_value = {"bbchg": after}
    await async_check_dock_health(hass, entry)


class TestFurnitureChange:
    """v3.2.0 FURNITURE — async_check_furniture_change, including the
    dismiss-aware 30-day suppression (the first repair check in this
    codebase to actually check prior dismiss state)."""

    def _entry_with_candidates(self, candidates):
        entry = _make_entry()
        entry.title = "Upstairs"
        gs = MagicMock()
        gs.furniture_candidates.return_value = candidates
        gs._furniture_dismissed_at = {}
        gs.furniture_dismiss_suppressed = MagicMock(return_value=False)
        gs.record_furniture_dismissed = MagicMock(
            side_effect=lambda cell, ts: gs._furniture_dismissed_at.__setitem__(cell, ts)
        )
        gs.clear_furniture_dismissed = MagicMock(
            side_effect=lambda cell: gs._furniture_dismissed_at.pop(cell, None)
        )
        # v3.3.0 STORE-ENCAP — repairs.py now reads through the public
        # accessors; delegate them to the seeded dict so this mock keeps
        # mirroring real GridStore behaviour instead of auto-MagicMocks.
        gs.furniture_dismissed_cells = MagicMock(
            side_effect=lambda: tuple(gs._furniture_dismissed_at.keys())
        )
        gs.is_furniture_dismissed = MagicMock(
            side_effect=lambda cell: cell in gs._furniture_dismissed_at
        )
        entry.runtime_data.grid_store = gs
        return entry, gs

    @pytest.mark.asyncio
    async def test_no_op_without_grid_store(self):
        hass = _make_hass()
        entry = _make_entry()
        entry.runtime_data.grid_store = None
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_furniture_change(hass, entry)
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_candidates_no_issue(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_furniture_change(hass, entry)
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_issue_fires_for_candidate(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
            mock_ir.async_create_issue.assert_called_once()
            args = mock_ir.async_create_issue.call_args
            assert args[0][2] == f"furniture_{entry.entry_id}_1_2"
            assert args.kwargs["translation_placeholders"]["name"] == "Upstairs"

    @pytest.mark.asyncio
    async def test_one_issue_per_area_not_per_cell(self):
        """4.5.4: 598 cells made 598 repairs. Neighbouring cells are one
        area and one issue, named after its lowest cell and placed at its
        centre; a cell apart is an area of its own."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
            {"cell": (2, 3), "x_mm": 300.0, "y_mm": 450.0},
            {"cell": (3, 3), "x_mm": 450.0, "y_mm": 450.0},
            {"cell": (9, 9), "x_mm": 1350.0, "y_mm": 1350.0},
        ])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
        created = {c.args[2]: c.kwargs["translation_placeholders"]
                   for c in mock_ir.async_create_issue.call_args_list}
        prefix = f"furniture_{entry.entry_id}_"
        assert created == {
            f"{prefix}1_2": {"name": "Upstairs", "x_mm": "300", "y_mm": "400"},
            f"{prefix}9_9": {"name": "Upstairs", "x_mm": "1350", "y_mm": "1350"},
        }

    @pytest.mark.asyncio
    async def test_an_issue_whose_cells_are_no_longer_candidates_goes(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            reg = mock_ir.async_get.return_value
            reg.async_get_issue.return_value = None
            prefix = f"furniture_{entry.entry_id}_"
            reg.issues = {
                ("roomba_plus", f"{prefix}1_2"): MagicMock(),
                ("roomba_plus", f"{prefix}5_5"): MagicMock(),
                ("roomba_plus", "mqtt_watchdog_x"): MagicMock(),
                ("other", f"{prefix}7_7"): MagicMock(),
            }
            await async_check_furniture_change(hass, entry)
            mock_ir.async_delete_issue.assert_called_once_with(
                hass, "roomba_plus", f"{prefix}5_5"
            )

    @pytest.mark.asyncio
    async def test_one_robot_leaves_the_areas_of_another_alone(self):
        """4.6.12: the id was `furniture_<x>_<y>` for every robot, so the
        check of one robot deleted the areas another had found -- they
        were not candidates on a map they never came from. The id from
        before goes, being nobody's now."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            reg = mock_ir.async_get.return_value
            reg.async_get_issue.return_value = None
            reg.issues = {
                ("roomba_plus", "furniture_other_entry_5_5"): MagicMock(),
                ("roomba_plus", "furniture_5_5"): MagicMock(),
            }
            await async_check_furniture_change(hass, entry)
            mock_ir.async_delete_issue.assert_called_once_with(
                hass, "roomba_plus", "furniture_5_5"
            )

    @pytest.mark.asyncio
    async def test_a_dismissal_covers_the_area_and_a_grown_area_is_shown_again(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
            {"cell": (1, 3), "x_mm": 150.0, "y_mm": 450.0},
        ])
        gs.furniture_dismiss_suppressed = MagicMock(
            side_effect=lambda cell, _now: cell in gs._furniture_dismissed_at
        )
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            dismissed = MagicMock(dismissed_version=1)
            mock_ir.async_get.return_value.async_get_issue.return_value = dismissed
            await async_check_furniture_change(hass, entry)
            assert set(gs._furniture_dismissed_at) == {(1, 2), (1, 3)}
            mock_ir.async_create_issue.assert_not_called()

            gs.furniture_candidates.return_value.append(
                {"cell": (1, 4), "x_mm": 150.0, "y_mm": 600.0}
            )
            await async_check_furniture_change(hass, entry)
            mock_ir.async_create_issue.assert_called_once()

    @pytest.mark.asyncio
    async def test_suppressed_within_30_days_skips_create(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        gs.furniture_dismiss_suppressed = MagicMock(return_value=True)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_dismissal_recorded_on_first_observation(self):
        """When the issue registry reports dismissed_version is set and
        GridStore has no prior record of it, record the timestamp now."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        gs.furniture_dismiss_suppressed = MagicMock(return_value=True)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            issue_entry = MagicMock()
            issue_entry.dismissed_version = 1
            mock_ir.async_get.return_value.async_get_issue.return_value = issue_entry
            await async_check_furniture_change(hass, entry)
            gs.record_furniture_dismissed.assert_called_once()
            assert gs.record_furniture_dismissed.call_args[0][0] == (1, 2)

    @pytest.mark.asyncio
    async def test_dismissal_not_re_recorded_if_already_tracked(self):
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        gs._furniture_dismissed_at[(1, 2)] = "2026-07-01T00:00:00"
        gs.furniture_dismiss_suppressed = MagicMock(return_value=True)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            issue_entry = MagicMock()
            issue_entry.dismissed_version = 1
            mock_ir.async_get.return_value.async_get_issue.return_value = issue_entry
            await async_check_furniture_change(hass, entry)
            gs.record_furniture_dismissed.assert_not_called()

    @pytest.mark.asyncio
    async def test_stale_dismiss_record_cleared_after_suppression_window(self):
        """Not suppressed anymore (30 days passed) but a stale record
        exists — must be cleared before re-firing."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        gs._furniture_dismissed_at[(1, 2)] = "2026-05-01T00:00:00"
        gs.furniture_dismiss_suppressed = MagicMock(return_value=False)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
            gs.clear_furniture_dismissed.assert_called_once_with((1, 2))

    @pytest.mark.asyncio
    async def test_stale_issue_deleted_before_recreate_past_suppression(self):
        """v3.2.0 bug-hunt fix — confirmed against HA's actual
        IssueRegistry source: async_create_issue on an EXISTING issue
        does NOT reset dismissed_version (dataclasses.replace doesn't
        include it in the overridden fields), so without an explicit
        delete first, an issue that was dismissed once would stay
        invisible in the Repairs UI forever, even past the 30-day
        suppression window this code intends to re-fire after."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        gs._furniture_dismissed_at[(1, 2)] = "2026-05-01T00:00:00"
        gs.furniture_dismiss_suppressed = MagicMock(return_value=False)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
            mock_ir.async_delete_issue.assert_called_once_with(
                hass, "roomba_plus", f"furniture_{entry.entry_id}_1_2"
            )
            # Delete must happen before create, not after — otherwise
            # the fresh create would immediately get deleted.
            delete_call_order = mock_ir.method_calls.index(
                next(c for c in mock_ir.method_calls if c[0] == "async_delete_issue")
            )
            create_call_order = mock_ir.method_calls.index(
                next(c for c in mock_ir.method_calls if c[0] == "async_create_issue")
            )
            assert delete_call_order < create_call_order

    @pytest.mark.asyncio
    async def test_no_delete_issue_when_never_dismissed(self):
        """The common case — a fresh candidate that was never dismissed
        must not trigger a pointless delete-then-create cycle."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ])
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            await async_check_furniture_change(hass, entry)
            mock_ir.async_delete_issue.assert_not_called()
            mock_ir.async_create_issue.assert_called_once()
            mock_ir.async_create_issue.assert_called_once()

    @pytest.mark.asyncio
    async def test_resolved_cell_dismiss_record_cleared(self):
        """A cell that was a candidate before but no longer is — its
        stale dismiss record (if any) is cleared so a future unrelated
        recurrence at the same cell isn't pre-suppressed."""
        hass = _make_hass()
        entry, gs = self._entry_with_candidates([])   # no longer a candidate
        gs._furniture_dismissed_at[(1, 2)] = "2026-07-01T00:00:00"
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_furniture_change(hass, entry)
            gs.clear_furniture_dismissed.assert_called_once_with((1, 2))


def _make_contact_entry(batpct=None, phase=""):
    """Build a fake config entry for async_check_battery_contact_issue tests.

    Reconstructed in v3.5.0 after the Repairs redesign removed the sibling
    test class this helper originally lived in; TestBatteryContactIssue still
    relies on it. Provides every runtime_data attribute the contact-issue
    check reads.
    """
    entry = MagicMock()
    entry.title = "Upstairs"
    rd = entry.runtime_data
    rd.roomba_reported_state = MagicMock(
        return_value={"batPct": batpct, "cleanMissionStatus": {"phase": phase}}
    )
    rd.last_batpct_value = None
    rd.last_batpct_at = None
    rd.consecutive_battery_contact_anomaly = 0
    rd.charge_cycle_peaks = []
    rd.current_charge_cycle_peak = None
    rd.was_charging = False
    return entry


class TestBatteryContactIssue:
    @pytest.mark.asyncio
    async def test_no_batpct_returns_without_error(self):
        hass = _make_hass()
        entry = _make_contact_entry()
        entry.runtime_data.roomba_reported_state = MagicMock(return_value={})
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_create_issue.assert_not_called()
            mock_ir.async_delete_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_first_reading_establishes_baseline_no_issue(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=50.0)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_create_issue.assert_not_called()
        assert entry.runtime_data.last_batpct_value == 50.0

    @pytest.mark.asyncio
    async def test_gradual_change_is_not_flagged(self):
        """A normal, plausible charge progression must never fire."""
        hass = _make_hass()
        entry = _make_contact_entry(batpct=20.0, phase="charge")
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            for pct in [20.0, 25.0, 30.0, 35.0, 40.0]:
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": pct, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_implausible_jump_within_window_flagged_after_debounce(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=28.0)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)  # baseline=28
            entry.runtime_data.roomba_reported_state.return_value = {
                "batPct": 100.0, "cleanMissionStatus": {"phase": "charge"},
            }
            await async_check_battery_contact_issue(hass, entry)  # jump #1 (28->100)
            entry.runtime_data.roomba_reported_state.return_value = {
                "batPct": 30.0, "cleanMissionStatus": {"phase": "charge"},
            }
            await async_check_battery_contact_issue(hass, entry)  # jump #2 (100->30)
            mock_ir.async_create_issue.assert_called_once()
            call_kwargs = mock_ir.async_create_issue.call_args[1]
            assert call_kwargs["translation_key"] == "battery_contact_suspect"
            assert call_kwargs["translation_placeholders"]["cause"] == "jump"
            assert call_kwargs["translation_placeholders"]["name"] == "Upstairs"
            # One per robot (4.6.13): a shared id passed the suite.
            assert mock_ir.async_create_issue.call_args[0][2] == f"battery_contact_suspect_{entry.entry_id}"

    @pytest.mark.asyncio
    async def test_single_isolated_jump_does_not_fire_below_debounce(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=28.0)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)
            entry.runtime_data.roomba_reported_state.return_value = {
                "batPct": 100.0, "cleanMissionStatus": {"phase": "charge"},
            }
            await async_check_battery_contact_issue(hass, entry)  # only ONE jump so far
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_jump_outside_time_window_not_flagged(self):
        """A large change is plausible if enough real time passed."""
        hass = _make_hass()
        entry = _make_contact_entry(batpct=10.0)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)
            # Simulate a lot of elapsed time by directly backdating last_batpct_at
            entry.runtime_data.last_batpct_at -= 3600  # 1 hour ago
            entry.runtime_data.roomba_reported_state.return_value = {
                "batPct": 90.0, "cleanMissionStatus": {"phase": "charge"},
            }
            await async_check_battery_contact_issue(hass, entry)
        assert entry.runtime_data.consecutive_battery_contact_anomaly == 0

    @pytest.mark.asyncio
    async def test_declining_peak_trend_fires_issue(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=10.0, phase="run")
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)  # not charging yet

            for peak in [85.0, 60.0, 40.0, 28.0]:
                # enter a charge cycle, ramp to the peak, then leave it --
                # after hours on the dock (4.6.0, #246: a short top-up is
                # no peak)
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
                entry.runtime_data.current_charge_cycle_started -= 3 * 3600
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "run"},
                }
                await async_check_battery_contact_issue(hass, entry)

            assert entry.runtime_data.charge_cycle_peaks[-3:] == [60.0, 40.0, 28.0]
            mock_ir.async_create_issue.assert_called()
            call_kwargs = mock_ir.async_create_issue.call_args[1]
            assert call_kwargs["translation_placeholders"]["cause"] in ("declining_trend", "jump")

    @pytest.mark.asyncio
    async def test_short_top_ups_between_missions_are_no_trend(self):
        """#246 (@azeiop): sent out again after ~5 minutes on the dock,
        three times -- 100, 92, 89, 87 % is no contact getting worse."""
        hass = _make_hass()
        entry = _make_contact_entry(batpct=60.0, phase="run")
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            for peak in [100.0, 92.0, 89.0, 87.0]:
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
                entry.runtime_data.current_charge_cycle_started -= 5 * 60
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "run"},
                }
                await async_check_battery_contact_issue(hass, entry)
            # The full charge counts; the top-ups do not.
            assert entry.runtime_data.charge_cycle_peaks == [100.0]
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_stable_peaks_do_not_fire(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=10.0, phase="run")
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            for peak in [98.0, 99.0, 100.0, 98.0]:
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": peak, "cleanMissionStatus": {"phase": "run"},
                }
                await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_charge_cycle_peaks_history_is_bounded(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=10.0, phase="run")
        with patch("custom_components.roomba_plus.repairs.ir"):
            for i in range(10):
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": 50.0 + i, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
                entry.runtime_data.current_charge_cycle_started -= 3 * 3600
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": 50.0 + i, "cleanMissionStatus": {"phase": "run"},
                }
                await async_check_battery_contact_issue(hass, entry)
        assert len(entry.runtime_data.charge_cycle_peaks) == 5  # _CHARGE_PEAK_HISTORY_LEN

    @pytest.mark.asyncio
    async def test_recovers_and_clears_issue(self):
        hass = _make_hass()
        entry = _make_contact_entry(batpct=28.0)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)
            for pct in [100.0, 30.0]:
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": pct, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_create_issue.assert_called_once()

            # Stable readings afterward must clear the issue.
            for pct in [30.0, 31.0, 32.0]:
                entry.runtime_data.roomba_reported_state.return_value = {
                    "batPct": pct, "cleanMissionStatus": {"phase": "charge"},
                }
                await async_check_battery_contact_issue(hass, entry)
            mock_ir.async_delete_issue.assert_called()


class TestMixedSchedule:
    @pytest.mark.asyncio
    async def test_no_event_with_single_initiator(self):
        store = MissionStore()
        for i in range(15):
            store._records.append(_record(initiator="schedule", days_ago=i+1))
        entry = _make_entry(mission_store=store)
        hass = _make_hass()
        await async_check_mixed_schedule(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_event_fires_with_mixed_initiators(self):
        from custom_components.roomba_plus.const import EVENT_MIXED_SCHEDULE
        store = MissionStore()
        for i in range(8):
            store._records.append(_record(initiator="schedule", days_ago=i+1))
        for i in range(7):
            store._records.append(_record(initiator="rmtApp", days_ago=i+10))
        entry = _make_entry(mission_store=store)
        hass = _make_hass()
        await async_check_mixed_schedule(hass, entry)
        hass.bus.async_fire.assert_called_once()
        args = hass.bus.async_fire.call_args[0]
        assert args[0] == EVENT_MIXED_SCHEDULE
        assert "schedule_pct" in args[1]
        assert "app_pct" in args[1]

    @pytest.mark.asyncio
    async def test_no_event_below_10_records(self):
        store = MissionStore()
        for i in range(5):
            store._records.append(_record(initiator="schedule", days_ago=i+1))
        for i in range(4):
            store._records.append(_record(initiator="rmtApp", days_ago=i+6))
        entry = _make_entry(mission_store=store)
        hass = _make_hass()
        await async_check_mixed_schedule(hass, entry)
        hass.bus.async_fire.assert_not_called()


class TestDriftEnrichment:
    @pytest.mark.asyncio
    async def test_enrichment_fires_event(self):
        from custom_components.roomba_plus.const import EVENT_MAP_DRIFT_DETECTED
        entry = _make_entry()
        hass = _make_hass()
        await async_enrich_drift_issue(hass, entry, dx=100.0, dy=0.0)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_MAP_DRIFT_DETECTED
        assert "bearing" in data
        assert "magnitude_cm" in data

    @pytest.mark.asyncio
    async def test_bearing_east_for_positive_dx(self):
        entry = _make_entry()
        hass = _make_hass()
        await async_enrich_drift_issue(hass, entry, dx=1000.0, dy=0.0)
        data = hass.bus.async_fire.call_args[0][1]
        assert 80 <= data["bearing"] <= 100  # approximately east

    @pytest.mark.asyncio
    async def test_magnitude_calculated_correctly(self):
        entry = _make_entry()
        hass = _make_hass()
        # dx=300mm, dy=400mm → 500mm → 50cm
        await async_enrich_drift_issue(hass, entry, dx=300.0, dy=400.0)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["magnitude_cm"] == 50.0


class TestMissionAnomalyEvent:
    """v3.5.1 bug-hunt fix — async_check_mission_anomaly had zero tests
    anywhere in this suite, before or after its v3.5.0 Repair-to-event
    conversion. Found while investigating a real CI failure in a sibling
    _fire_once-based check (TestErrorRecurrenceArchivePreferred) — the
    same investigation surfaced that this function, and stuck_pattern/
    schedule_optimisation below, were never directly tested at all."""

    def _entry(self, consecutive_anomalous=0, mission_store=True):
        entry = MagicMock()
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        if mission_store:
            entry.runtime_data.mission_store.consecutive_anomalous = consecutive_anomalous
        else:
            entry.runtime_data.mission_store = None
        return entry

    @pytest.mark.asyncio
    async def test_no_event_below_threshold(self):
        from custom_components.roomba_plus.repairs import async_check_mission_anomaly
        hass = MagicMock()
        entry = self._entry(consecutive_anomalous=1)
        await async_check_mission_anomaly(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_fires_at_two_consecutive_anomalies(self):
        from custom_components.roomba_plus.const import EVENT_MISSION_ANOMALY
        from custom_components.roomba_plus.repairs import async_check_mission_anomaly
        hass = MagicMock()
        entry = self._entry(consecutive_anomalous=2)
        await async_check_mission_anomaly(hass, entry)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_MISSION_ANOMALY
        assert data["count"] == 2

    @pytest.mark.asyncio
    async def test_no_mission_store_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_mission_anomaly
        hass = MagicMock()
        entry = self._entry(mission_store=False)
        await async_check_mission_anomaly(hass, entry)  # must not raise
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_rearms_when_anomalies_stop(self):
        """A robot back to normal must be able to fire again on a later,
        separate anomaly streak — not stay permanently suppressed."""
        from custom_components.roomba_plus.const import EVENT_MISSION_ANOMALY
        from custom_components.roomba_plus.repairs import async_check_mission_anomaly
        hass = MagicMock()
        entry = self._entry(consecutive_anomalous=2)
        await async_check_mission_anomaly(hass, entry)
        hass.bus.async_fire.assert_called_once()

        entry.runtime_data.mission_store.consecutive_anomalous = 0
        await async_check_mission_anomaly(hass, entry)
        hass.bus.async_fire.assert_called_once()  # still just the one call

        entry.runtime_data.mission_store.consecutive_anomalous = 2
        await async_check_mission_anomaly(hass, entry)
        assert hass.bus.async_fire.call_count == 2
        event_type, _data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_MISSION_ANOMALY


class TestStuckPatternEvent:
    """v3.5.1 bug-hunt fix — async_check_stuck_pattern had zero tests. See
    TestMissionAnomalyEvent's docstring for how this was found."""

    def _entry(self, grid_store=None, aligner=None):
        entry = MagicMock()
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.title = "Test Robot"
        entry.runtime_data.grid_store = grid_store
        entry.runtime_data.umf_aligner = aligner
        return entry

    def _grid_store(self, patterns: dict, counts: dict):
        """patterns: {cell: (weekday, hour)}, counts: {cell: stuck_count}"""
        gs = MagicMock()
        gs.stuck_pattern_details.return_value = {
            cell: {"slot": slot, "count": counts.get(cell, 0), "last_day": 20_000}
            for cell, slot in patterns.items()
        }
        return gs

    @pytest.mark.asyncio
    async def test_no_grid_store_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_stuck_pattern
        hass = MagicMock()
        entry = self._entry(grid_store=None)
        await async_check_stuck_pattern(hass, entry)  # must not raise
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_event_when_no_pattern_found(self):
        from custom_components.roomba_plus.repairs import async_check_stuck_pattern
        hass = MagicMock()
        gs = self._grid_store(patterns={}, counts={})
        entry = self._entry(grid_store=gs)
        await async_check_stuck_pattern(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_fires_with_worst_cell_and_time_description(self):
        from custom_components.roomba_plus.const import EVENT_STUCK_PATTERN
        from custom_components.roomba_plus.repairs import async_check_stuck_pattern
        hass = MagicMock()
        # Two candidate cells; (5, 10) has more stucks, should be chosen.
        gs = self._grid_store(
            patterns={(1, 1): (0, 9), (5, 10): (2, 14)},  # Wed 14:00 -> afternoon
            counts={(1, 1): 8, (5, 10): 20},
        )
        entry = self._entry(grid_store=gs, aligner=None)
        await async_check_stuck_pattern(hass, entry)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_STUCK_PATTERN
        assert "Wednesday" in data["time"]
        assert "afternoon" in data["time"]
        assert data["room"] == "an unknown location"
        # 4.8-14: how many in the last half year, and the latest's date.
        assert data["count"] == 20
        assert data["last_stuck"] == "2024-10-04"

    @pytest.mark.asyncio
    async def test_room_name_resolved_from_aligned_aligner(self):
        from custom_components.roomba_plus.repairs import async_check_stuck_pattern
        hass = MagicMock()
        gs = self._grid_store(patterns={(3, 3): (0, 8)}, counts={(3, 3): 10})
        aligner = MagicMock()
        aligner.aligned = True
        aligner.pose_to_umf.return_value = (1.0, 2.0)
        aligner.room_name_at.return_value = "Kitchen"
        entry = self._entry(grid_store=gs, aligner=aligner)
        await async_check_stuck_pattern(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["room"] == "Kitchen"


class TestScheduleOptimisationEvent:
    """v3.5.1 bug-hunt fix — async_check_schedule_optimisation had zero
    tests. See TestMissionAnomalyEvent's docstring for how this was found."""

    def _entry(self, daily_density=None, completed_days=None,
               presence_manager=True, has_cloud=True):
        entry = MagicMock()
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.title = "Test Robot"
        rd = entry.runtime_data
        rd.presence_manager = MagicMock() if presence_manager else None
        rd.has_cloud = has_cloud
        rd.cloud_coordinator.daily_dirt_density = daily_density or {}
        # query_by_day() returns dict[date, DaySummary] — real date objects
        # as keys, not ISO strings (verified against mission_store.py).
        from datetime import date as _date
        by_day = {}
        for day_iso in (completed_days or []):
            summary = MagicMock()
            summary.completed = 1
            by_day[_date.fromisoformat(day_iso)] = summary
        rd.mission_store.query_by_day.return_value = by_day
        return entry

    def _recent_days(self, n):
        from datetime import timedelta
        from homeassistant.util import dt as dt_util
        today = dt_util.now().date()
        return [(today - timedelta(days=i)).isoformat() for i in range(1, n + 1)]

    @pytest.mark.asyncio
    async def test_no_presence_manager_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_schedule_optimisation
        hass = MagicMock()
        entry = self._entry(presence_manager=False)
        await async_check_schedule_optimisation(hass, entry)  # must not raise
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_event_below_five_density_samples(self):
        from custom_components.roomba_plus.repairs import async_check_schedule_optimisation
        hass = MagicMock()
        days = self._recent_days(3)
        density = {d: 5.0 for d in days}  # only 3 samples, need >= 5
        entry = self._entry(daily_density=density)
        await async_check_schedule_optimisation(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_fires_on_two_consecutive_high_dirt_uncleaned_days(self):
        from custom_components.roomba_plus.const import EVENT_SCHEDULE_SUBOPTIMAL
        from custom_components.roomba_plus.repairs import async_check_schedule_optimisation
        hass = MagicMock()
        days = self._recent_days(10)
        # Baseline days (median ~1.0), then two very high, uncleaned days
        # at the front (most recent) of the window.
        density = {d: 1.0 for d in days}
        density[days[0]] = 5.0  # relative = 5.0, well over 1.8 threshold
        density[days[1]] = 5.0
        entry = self._entry(daily_density=density, completed_days=[])
        await async_check_schedule_optimisation(hass, entry)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_SCHEDULE_SUBOPTIMAL
        assert len(data["days"]) == 2

    @pytest.mark.asyncio
    async def test_no_event_when_high_dirt_days_were_cleaned(self):
        """A high-dirt day that WAS cleaned must not count toward the
        trigger — the whole point is 'high dirt AND no clean'."""
        from custom_components.roomba_plus.repairs import async_check_schedule_optimisation
        hass = MagicMock()
        days = self._recent_days(10)
        density = {d: 1.0 for d in days}
        density[days[0]] = 5.0
        density[days[1]] = 5.0
        entry = self._entry(daily_density=density, completed_days=[days[0], days[1]])
        await async_check_schedule_optimisation(hass, entry)
        hass.bus.async_fire.assert_not_called()


class TestStuckRecovery:
    def test_stuck_and_resumed_result_value(self):
        """stuck_and_resumed is a valid result string."""
        # Verify our callbacks can produce this value — check via callbacks module
        from custom_components.roomba_plus import callbacks
        assert hasattr(callbacks, "async_record_mission")

    @pytest.mark.asyncio
    async def test_result_override_accepted_in_async_record_mission(self):
        """async_record_mission accepts result_override param."""
        from custom_components.roomba_plus.callbacks import async_record_mission
        import inspect
        sig = inspect.signature(async_record_mission)
        assert "result_override" in sig.parameters

    def test_stuck_results_in_mission_store_completion_rate(self):
        """stuck_and_resumed treated as success; stuck_and_abandoned as failure."""
        store = MissionStore()
        store._records = [
            record_of({"id": "m_1", "started_at": _iso(3), "ended_at": _iso(3),
             "result": "stuck_and_resumed"}),
            record_of({"id": "m_2", "started_at": _iso(2), "ended_at": _iso(2),
             "result": "stuck_and_abandoned"}),
            record_of({"id": "m_3", "started_at": _iso(1), "ended_at": _iso(1),
             "result": "completed"}),
        ]
        records = store.query(30)
        assert len(records) == 3
        # result values are stored correctly
        results = {r.result for r in records}
        assert "stuck_and_resumed" in results
        assert "stuck_and_abandoned" in results


class TestErrorRecurrence:
    def _ms_with_errors(self, error_code: int, count: int):
        from custom_components.roomba_plus.mission_store import MissionStore
        from homeassistant.util import dt as dt_util
        ms = MissionStore()
        # Use recent dates so query(days=30) includes them
        now_str = dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%S+00:00")
        records = []
        for i in range(count):
            records.append(record_of({
                "id": f"m_{i}",
                "started_at": now_str,
                "ended_at":   now_str,
                "duration_min": 60,
                "result": "error",
                "initiator": "schedule",
                "zones": [],
                "error_code": error_code,
                "bbrun_hr": 0,
            }))
        ms._records = records
        return ms

    def _entry(self, ms, aligner=None, archive=None):
        entry = MagicMock()
        # v3.5.1 bug-hunt fix (real CI failure): entry_id must be an
        # explicit, per-call-unique string, not left to MagicMock's default
        # object-identity representation. _event_armed (repairs.py) is
        # module-level state keyed by f"{entry_id}_{key}" that persists for
        # the whole test session — if two different tests' MagicMock
        # instances happen to get the same memory address after garbage
        # collection (environment/GC-timing dependent, confirmed to differ
        # between local runs and CI), their entry_id string reprs collide,
        # and one test's fired state silently suppresses another's.
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.runtime_data.mission_store   = ms
        entry.runtime_data.umf_aligner     = aligner
        # v2.8.2: must be explicit. entry is a bare MagicMock, so an unset
        # mission_archive attribute auto-vivifies into a non-None MagicMock
        # — async_check_error_recurrence would then treat it as "has
        # records" and try to iterate a MagicMock, crashing every test that
        # doesn't set this explicitly.
        entry.runtime_data.mission_archive = archive
        return entry

    @pytest.mark.asyncio
    async def test_below_threshold_no_event(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms    = self._ms_with_errors(15, 2)
        entry = self._entry(ms)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_at_threshold_fires_event(self):
        from custom_components.roomba_plus.const import EVENT_ERROR_RECURRENCE
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms    = self._ms_with_errors(15, 3)
        entry = self._entry(ms)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_ERROR_RECURRENCE
        assert data["count"] == 3
        assert data["error_code"] == 15

    @pytest.mark.asyncio
    async def test_a_classic_robot_gets_its_apps_words_and_irobots_article(self):
        """4.5.0b2: the label is the Classic app's for a Classic entry,
        and the event carries iRobot's article for the code."""
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms    = self._ms_with_errors(15, 3)
        entry = self._entry(ms)
        entry.runtime_data.prime_robot = None
        entry.runtime_data.roomba_reported_state.return_value = {"sku": "R980020"}
        entry.runtime_data.help_catalogue = {"error15": "https://help.example/5743.html"}
        hass  = MagicMock()
        hass.config.language = "en"
        await async_check_error_recurrence(hass, entry)
        _event_type, data = hass.bus.async_fire.call_args[0]
        assert data["label"] == "Robot rebooted"
        assert data["help_url"] == "https://help.example/5743.html"

    @pytest.mark.asyncio
    async def test_most_frequent_code_chosen(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        from custom_components.roomba_plus.mission_store import MissionStore
        from homeassistant.util import dt as dt_util
        ms = MissionStore()
        now_str = dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%S+00:00")
        ms._records = (
            [record_of({"id": f"a{i}", "started_at": now_str, "ended_at": now_str,
              "duration_min": 60, "result": "error", "initiator": "schedule",
              "zones": [], "error_code": 15, "bbrun_hr": 0})
             for i in range(5)]
            + [record_of({"id": f"b{i}", "started_at": now_str, "ended_at": now_str,
               "duration_min": 60, "result": "error", "initiator": "schedule",
               "zones": [], "error_code": 7, "bbrun_hr": 0})
              for i in range(3)]
        )
        entry = self._entry(ms)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["error_code"] == 15

    @pytest.mark.asyncio
    async def test_no_mission_store_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        entry = MagicMock()
        entry.runtime_data.mission_store   = None
        entry.runtime_data.mission_archive = None
        await async_check_error_recurrence(MagicMock(), entry)  # no exception

    @pytest.mark.asyncio
    async def test_room_name_populated_from_aligner(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms = self._ms_with_errors(15, 3)
        ms._records[-1].error_position_mm = {"x": 2500.0, "y": 2500.0}
        ms._records[-1].phase_at_error     = "run"
        aligner = _make_aligner()
        aligner._room_polygons = {
            "r1": [(0.0, 0.0), (5000.0, 0.0), (5000.0, 5000.0), (0.0, 5000.0)]
        }
        aligner._regions = [{"id": "r1", "name": "Kitchen"}]
        entry = self._entry(ms, aligner=aligner)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["room"] == "Kitchen"

    @pytest.mark.asyncio
    async def test_room_name_uses_the_maps_axis_order(self):
        """The stored position is in the firmware's order; the aligner is
        not (4.2.20, I11). The test above puts the error at x == y, where
        the two orders agree -- which is how the swap went unnoticed."""
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms = self._ms_with_errors(15, 3)
        # Firmware order: x=500, y=3000. On the map that is (3000, 500).
        ms._records[-1].error_position_mm = {"x": 500.0, "y": 3000.0}
        ms._records[-1].phase_at_error = "run"
        aligner = _make_aligner()
        aligner._room_polygons = {
            "kitchen": [(0.0, 0.0), (5000.0, 0.0), (5000.0, 2000.0), (0.0, 2000.0)],
            "hall": [(0.0, 2000.0), (2000.0, 2000.0), (2000.0, 5000.0), (0.0, 5000.0)],
        }
        aligner._regions = [
            {"id": "kitchen", "name": "Kitchen"},
            {"id": "hall", "name": "Hall"},
        ]
        entry = self._entry(ms, aligner=aligner)
        hass = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["room"] == "Kitchen"

    @pytest.mark.asyncio
    async def test_room_name_unknown_without_aligner(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms = self._ms_with_errors(15, 3)
        entry = self._entry(ms, aligner=None)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["room"] == "unknown location"


class TestErrorRecurrenceArchivePreferred:
    """v2.8.2 — async_check_error_recurrence prefers MissionArchive (ARC1)
    over the local MissionStore when the archive has records.

    Motivation (confirmed against live field data): some failing missions
    never produce a local MissionStore record at all (the mission fails
    before the local "had a cleaning phase" gate that creates one), but are
    fully visible in the cloud-derived archive. The two sources are not
    merged, to avoid double-counting a mission present in both.
    """

    def _archive_with_pause_ids(self, pause_id: int, count: int):
        from custom_components.roomba_plus.mission_archive import MissionArchive
        from homeassistant.util import dt as dt_util
        archive = MissionArchive()
        now_str = dt_util.utcnow().isoformat()
        # MissionArchive.recent_derived() is newest-first, mirroring how
        # _derived is actually populated in production (insert(0, ...)).
        archive._derived = [
            {
                "nMssn": i, "start_ts": now_str, "end_ts": now_str,
                "duration_min": 60, "result": f"error_{pause_id}",
                "pause_id": pause_id, "initiator": "schedule",
            }
            for i in range(count)
        ]
        return archive

    def _entry(self, ms=None, archive=None, aligner=None):
        entry = MagicMock()
        # v3.5.1 bug-hunt fix — see TestErrorRecurrence._entry's comment for
        # the full explanation. This is the exact class/test a real CI run
        # caught this in (test_archive_used_when_it_has_records).
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.runtime_data.mission_store   = ms
        entry.runtime_data.mission_archive = archive
        entry.runtime_data.umf_aligner     = aligner
        return entry

    @pytest.mark.asyncio
    async def test_archive_used_when_it_has_records(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        archive = self._archive_with_pause_ids(216, 3)
        # A conflicting local MissionStore that must be ignored — if it were
        # used instead, count/error_code below would differ.
        ms = TestErrorRecurrence()._ms_with_errors(99, 5)
        entry = self._entry(ms=ms, archive=archive)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["error_code"] == 216
        assert data["count"] == 3

    @pytest.mark.asyncio
    async def test_falls_back_to_mission_store_when_archive_empty(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        from custom_components.roomba_plus.mission_archive import MissionArchive
        archive = MissionArchive()  # record_count == 0
        ms = TestErrorRecurrence()._ms_with_errors(15, 3)
        entry = self._entry(ms=ms, archive=archive)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["error_code"] == 15

    @pytest.mark.asyncio
    async def test_falls_back_to_mission_store_when_no_archive(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        ms = TestErrorRecurrence()._ms_with_errors(15, 3)
        entry = self._entry(ms=ms, archive=None)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["error_code"] == 15

    @pytest.mark.asyncio
    async def test_no_store_and_no_archive_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        entry = self._entry(ms=None, archive=None)
        await async_check_error_recurrence(MagicMock(), entry)  # no exception


    @pytest.mark.asyncio
    async def test_falls_back_to_mission_store_when_archive_has_only_old_records(self):
        """v2.8.2 bug-hunt fix — record_count > 0 alone is not enough to
        prefer the archive; its 30-day window must actually have data.
        Without this, a cloud sync gap during exactly the trailing 30 days
        (archive has months of older history, just nothing recent) would
        report 'no recent archive records -> no failures' even while the
        local MissionStore — which doesn't depend on cloud connectivity at
        all — keeps recording a genuine recurring failure during that gap."""
        from custom_components.roomba_plus.repairs import async_check_error_recurrence
        from custom_components.roomba_plus.mission_archive import MissionArchive
        from homeassistant.util import dt as dt_util
        from datetime import timedelta

        archive = MissionArchive()
        old_ts = (dt_util.utcnow() - timedelta(days=90)).isoformat()
        archive._derived = [
            {
                "nMssn": i, "start_ts": old_ts, "end_ts": old_ts,
                "duration_min": 60, "result": "error_216",
                "pause_id": 216, "initiator": "schedule",
            }
            for i in range(5)
        ]
        assert archive.record_count > 0  # the old, insufficient check would pass here
        assert archive.recent_derived(days=30) == []  # but the real window is empty

        ms = TestErrorRecurrence()._ms_with_errors(15, 3)
        entry = self._entry(ms=ms, archive=archive)
        hass  = MagicMock()
        await async_check_error_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["error_code"] == 15


class TestCancellationRecurrence:
    """v2.8.2 — async_check_cancellation_recurrence.

    cancelled/cancelled_by_user results carry no numeric error_code, so they
    were completely invisible to async_check_error_recurrence. Confirmed
    against live field data: 15 of 35 archived missions over ~6 months were
    cancelled or cancelled_by_user — never surfaced anywhere."""

    def _entry(self, ms=None, archive=None):
        entry = MagicMock()
        # v3.5.1 bug-hunt fix — see TestErrorRecurrence._entry's comment.
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.runtime_data.mission_store   = ms
        entry.runtime_data.mission_archive = archive
        return entry

    def _archive_with_results(self, results: list[str]):
        from custom_components.roomba_plus.mission_archive import MissionArchive
        from homeassistant.util import dt as dt_util
        archive = MissionArchive()
        now_str = dt_util.utcnow().isoformat()
        archive._derived = [
            {"nMssn": i, "start_ts": now_str, "end_ts": now_str,
             "duration_min": 60, "result": r}
            for i, r in enumerate(results)
        ]
        return archive

    def _ms_with_results(self, results: list[str]):
        from custom_components.roomba_plus.mission_store import MissionStore
        from homeassistant.util import dt as dt_util
        ms = MissionStore()
        now_str = dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%S+00:00")
        ms._records = [
            record_of({"id": f"m_{i}", "started_at": now_str, "ended_at": now_str,
             "duration_min": 60, "result": r, "initiator": "schedule",
             "zones": [], "error_code": None, "bbrun_hr": 0})
            for i, r in enumerate(results)
        ]
        return ms

    @pytest.mark.asyncio
    async def test_below_threshold_no_event(self):
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        archive = self._archive_with_results(["cancelled", "cancelled"])
        entry = self._entry(archive=archive)
        hass  = MagicMock()
        await async_check_cancellation_recurrence(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_at_threshold_fires_event_with_breakdown(self):
        from custom_components.roomba_plus.const import EVENT_CANCELLATION_RECURRENCE
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        archive = self._archive_with_results(
            ["cancelled_by_user", "cancelled_by_user", "cancelled"]
        )
        entry = self._entry(archive=archive)
        hass  = MagicMock()
        await async_check_cancellation_recurrence(hass, entry)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_CANCELLATION_RECURRENCE
        assert data["count"] == 3
        assert data["by_user_count"] == 2
        assert data["other_count"] == 1

    @pytest.mark.asyncio
    async def test_completed_results_not_counted(self):
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        archive = self._archive_with_results(
            ["completed", "completed", "stuck_and_resumed", "error_17"]
        )
        entry = self._entry(archive=archive)
        hass  = MagicMock()
        await async_check_cancellation_recurrence(hass, entry)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_falls_back_to_mission_store_when_no_archive(self):
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        ms = self._ms_with_results(["cancelled", "cancelled", "cancelled_by_user"])
        entry = self._entry(ms=ms, archive=None)
        hass  = MagicMock()
        await async_check_cancellation_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["count"] == 3

    @pytest.mark.asyncio
    async def test_falls_back_to_mission_store_when_archive_has_only_old_records(self):
        """v2.8.2 bug-hunt fix — same rationale as the matching test on
        async_check_error_recurrence: an archive with months of old history
        but nothing in the trailing 30 days must not be treated as 'no
        failures' when the local MissionStore has a real recent pattern."""
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        from custom_components.roomba_plus.mission_archive import MissionArchive
        from homeassistant.util import dt as dt_util
        from datetime import timedelta

        archive = MissionArchive()
        old_ts = (dt_util.utcnow() - timedelta(days=90)).isoformat()
        archive._derived = [
            {"nMssn": i, "start_ts": old_ts, "end_ts": old_ts,
             "duration_min": 60, "result": "cancelled"}
            for i in range(5)
        ]
        assert archive.record_count > 0
        assert archive.recent_derived(days=30) == []

        ms = self._ms_with_results(["cancelled", "cancelled", "cancelled_by_user"])
        entry = self._entry(ms=ms, archive=archive)
        hass  = MagicMock()
        await async_check_cancellation_recurrence(hass, entry)
        data = hass.bus.async_fire.call_args[0][1]
        assert data["count"] == 3

    @pytest.mark.asyncio
    async def test_no_store_and_no_archive_no_crash(self):
        from custom_components.roomba_plus.repairs import async_check_cancellation_recurrence
        entry = self._entry(ms=None, archive=None)
        await async_check_cancellation_recurrence(MagicMock(), entry)  # no exception


class TestSmberrMergedIntoContactRepairs:
    """v3.5.0 Repairs redesign — the standalone smberr_high Repair was
    merged into async_check_battery_contact_issue and
    async_check_dock_health as a confidence input (via the shared
    _smberr_elevated() helper — see tests/test_edge_cases.py::
    TestSmberrTypeSafety for its own type-safety coverage), rather than
    just deleted. These tests verify the merge actually changes behavior
    in both consumers, not just that the helper itself works standalone.
    """

    @pytest.mark.asyncio
    async def test_dock_health_thresholds_halve_when_smberr_elevated(self):
        """A chatters count that would NOT fire on its own (below the
        normal threshold) DOES fire once smberr is also elevated —
        corroborating evidence lowers the bar."""
        below_normal_threshold = _DOCK_CHATTERS_THRESHOLD // 2 + 5
        before = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0, "smberr": 50_432}
        entry = _make_config_entry(before)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            # i7+ field value for smberr -- elevated
            await _dock_rise(hass, entry, before, dict(before, nChatters=below_normal_threshold))
        mock_ir.async_create_issue.assert_called_once()
        placeholders = mock_ir.async_create_issue.call_args[1]["translation_placeholders"]
        assert placeholders["smberr"] == "50432"

    @pytest.mark.asyncio
    async def test_dock_health_normal_thresholds_when_smberr_not_elevated(self):
        """The same below-normal-threshold chatters count does NOT fire
        without smberr corroboration — confirms the halving is genuinely
        conditional, not a silent, permanent threshold change."""
        below_normal_threshold = _DOCK_CHATTERS_THRESHOLD // 2 + 5
        entry = _make_config_entry({
            "nChatters": below_normal_threshold,
            "nKnockoffs": 0,
            "nAborts": 0,
            "smberr": 0,
        })
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_dock_health(hass, entry)
        mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_smbus_count_is_a_number_or_a_dash(self):
        """4.6.13: the count, never an English clause in a translated
        text -- "0" when reported and low, "–" when not reported."""
        zero = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0, "smberr": 0}
        entry = _make_config_entry(zero)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(hass, entry, zero, dict(zero, nChatters=_DOCK_CHATTERS_THRESHOLD + 1))
        placeholders = mock_ir.async_create_issue.call_args[1]["translation_placeholders"]
        assert placeholders["smberr"] == "0"
        no_smberr = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0}
        entry = _make_config_entry(no_smberr)
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(
                hass, entry, no_smberr, dict(no_smberr, nChatters=_DOCK_CHATTERS_THRESHOLD + 1),
            )
        assert mock_ir.async_create_issue.call_args[1]["translation_placeholders"]["smberr"] == "–"

    @pytest.mark.asyncio
    async def test_battery_contact_debounce_drops_to_one_when_smberr_elevated(self):
        """A single implausible batPct jump — normally not enough to fire
        (_CONTACT_ANOMALY_DEBOUNCE requires 2+ consecutive) — DOES fire
        when smberr is also elevated."""
        entry = _make_contact_entry(batpct=28.0)
        entry.runtime_data.roomba_reported_state.return_value = {
            "batPct": 28.0,
            "cleanMissionStatus": {"phase": ""},
            "bbchg": {"smberr": 50_432},
        }
        hass = _make_hass()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_battery_contact_issue(hass, entry)  # establish baseline=28
            entry.runtime_data.roomba_reported_state.return_value = {
                "batPct": 60.0,  # implausible single jump
                "cleanMissionStatus": {"phase": ""},
                "bbchg": {"smberr": 50_432},
            }
            await async_check_battery_contact_issue(hass, entry)
        mock_ir.async_create_issue.assert_called_once()


class TestDockStatsProperty:
    def test_reads_bbchg(self):
        e = _make_entity({"bbchg": {"nChatters": 42, "nKnockoffs": 5}})
        assert e.dock_stats == {"nChatters": 42, "nKnockoffs": 5}

    def test_empty_when_bbchg_absent(self):
        e = _make_entity({"bbchg3": {"estCap": 2488}})
        assert e.dock_stats == {}

    def test_does_not_read_bbchg3(self):
        """dock_stats must NOT return bbchg3 data."""
        e = _make_entity({"bbchg3": {"smberr": 99999}, "bbchg": {"nChatters": 1}})
        assert "smberr" not in e.dock_stats
        assert "nChatters" in e.dock_stats


class TestDockContactChatters:
    def test_filter_true_when_present(self):
        desc = _find_desc("dock_contact_chatters")
        assert desc.filter_fn({"bbchg": {"nChatters": 42}}) is True

    def test_filter_false_when_absent(self):
        desc = _find_desc("dock_contact_chatters")
        assert desc.filter_fn({"bbchg": {"nKnockoffs": 5}}) is False

    def test_value_fn(self):
        desc = _find_desc("dock_contact_chatters")
        e = _make_entity({"bbchg": {"nChatters": 42}})
        assert desc.value_fn(e) == 42

    def test_disabled_by_default(self):
        desc = _find_desc("dock_contact_chatters")
        assert desc.entity_registry_enabled_default is False


class TestDockKnockoffs:
    def test_filter_true_when_present(self):
        desc = _find_desc("dock_knockoffs")
        assert desc.filter_fn({"bbchg": {"nKnockoffs": 3}}) is True

    def test_value_fn(self):
        desc = _find_desc("dock_knockoffs")
        e = _make_entity({"bbchg": {"nKnockoffs": 3}})
        assert desc.value_fn(e) == 3

    def test_disabled_by_default(self):
        assert _find_desc("dock_knockoffs").entity_registry_enabled_default is False


class TestDockChargeAborts:
    def test_filter_true_when_present(self):
        desc = _find_desc("dock_charge_aborts")
        assert desc.filter_fn({"bbchg": {"nAborts": 7}}) is True

    def test_value_fn(self):
        desc = _find_desc("dock_charge_aborts")
        e = _make_entity({"bbchg": {"nAborts": 7}})
        assert desc.value_fn(e) == 7

    def test_disabled_by_default(self):
        assert _find_desc("dock_charge_aborts").entity_registry_enabled_default is False


class TestDockHealthRepairIssue:
    @pytest.mark.asyncio
    async def test_fires_when_chatters_exceeded(self):
        zero = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0}
        entry = _make_config_entry(zero)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(hass, entry, zero, dict(zero, nChatters=_DOCK_CHATTERS_THRESHOLD + 1))
        mock_ir.async_create_issue.assert_called_once()
        call_kwargs = mock_ir.async_create_issue.call_args[1]
        assert call_kwargs["translation_key"] == "dock_contact_health"
        assert str(_DOCK_CHATTERS_THRESHOLD + 1) in call_kwargs["translation_placeholders"]["chatters"]

    @pytest.mark.asyncio
    async def test_the_issue_and_the_log_name_the_robot(self, caplog):
        """@lloydbayley has several robots, and the issue named none of
        them. The name goes into it, and into one warning in the log
        when it is raised -- not again on every check while it stands."""
        before = {"nChatters": 60, "nKnockoffs": 179, "nAborts": 0}
        after = {"nChatters": 60, "nKnockoffs": 191, "nAborts": 0}
        entry = _make_config_entry(before)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value.async_get_issue.return_value = None
            with caplog.at_level("WARNING", logger="custom_components.roomba_plus.repairs"):
                await _dock_rise(hass, entry, before, after)
            mock_ir.async_get.return_value.async_get_issue.return_value = MagicMock()
            await async_check_dock_health(hass, entry)
        placeholders = mock_ir.async_create_issue.call_args.kwargs["translation_placeholders"]
        assert placeholders["name"] == "Upstairs"
        logged = [r.getMessage() for r in caplog.records if "dock contact" in r.getMessage()]
        assert logged == [
            "Upstairs: dock contact counters are rising (+0 chatters, +12 knockoffs, "
            "+0 charge aborts in 1 days); see Settings > Repairs"
        ]

    @pytest.mark.asyncio
    async def test_fires_when_knockoffs_exceeded(self):
        zero = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0}
        entry = _make_config_entry(zero)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(hass, entry, zero, dict(zero, nKnockoffs=_DOCK_KNOCKOFFS_THRESHOLD + 1))
        mock_ir.async_create_issue.assert_called_once()

    @pytest.mark.asyncio
    async def test_fires_when_aborts_exceeded(self):
        zero = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0}
        entry = _make_config_entry(zero)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(hass, entry, zero, dict(zero, nAborts=_DOCK_ABORTS_THRESHOLD + 1))
        mock_ir.async_create_issue.assert_called_once()

    @pytest.mark.asyncio
    async def test_clears_when_all_below_threshold(self):
        zero = {"nChatters": 0, "nKnockoffs": 0, "nAborts": 0}
        entry = _make_config_entry(zero)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await _dock_rise(hass, entry, zero, {"nChatters": 5, "nKnockoffs": 1, "nAborts": 2})
        assert mock_ir.async_delete_issue.call_count == 2
        mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_skipped_when_no_dock_fields(self):
        """No dock health fields in bbchg → function returns early."""
        entry = _make_config_entry({"smberr": 9999})  # only smberr, no dock health fields
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_dock_health(hass, entry)
        mock_ir.async_create_issue.assert_not_called()
        mock_ir.async_delete_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_skipped_when_bbchg_absent(self):
        """No bbchg key at all → function returns early."""
        entry = MagicMock()
        entry.entry_id = "test"
        entry.runtime_data.roomba_reported_state.return_value = {
            "bbchg3": {"estCap": 2488}
        }
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_dock_health(hass, entry)
        mock_ir.async_create_issue.assert_not_called()


# ── v2.8.3 — CLOUD-STALE repair issue tests ───────────────────────────────────

class TestCloudStaleEvent:
    """CLOUD-STALE (v2.8.3) — async_check_cloud_stale fires/re-arms
    correctly. v3.5.0: demoted from Repair Issue to event, split by cause
    (auth failures are left to HA's own native ConfigEntryAuthFailed
    reauth Repair — this check must not duplicate that)."""

    def _make_coordinator(self, last_success_offset_minutes: float | None,
                           last_exception=None, last_update_success=True):
        """Return a mock coordinator with last_success_time set relative to
        now, and last_exception/last_update_success explicitly set (defaults
        chosen so a bare call reads as 'healthy' — being explicit here
        avoids relying on MagicMock's auto-vivified truthiness, which would
        silently make the auth-failure gate never trigger in tests)."""
        from datetime import timezone, timedelta, datetime
        cc = MagicMock()
        cc.last_exception = last_exception
        cc.last_update_success = last_update_success
        if last_success_offset_minutes is None:
            cc.last_success_time = None
        else:
            cc.last_success_time = (
                datetime.now(timezone.utc)
                - timedelta(minutes=last_success_offset_minutes)
            )
        return cc

    def _make_entry(self):
        entry = MagicMock()
        entry.entry_id = f"test_entry_cloud_stale_{uuid.uuid4().hex}"
        return entry

    @pytest.mark.asyncio
    async def test_fires_when_stale_beyond_threshold(self):
        """Event fires when last_success_time > CLOUD_STALE_MINUTES ago."""
        from custom_components.roomba_plus.const import (
            CLOUD_STALE_MINUTES, EVENT_CLOUD_STALE,
        )
        from custom_components.roomba_plus.repairs import async_check_cloud_stale
        hass = MagicMock()
        entry = self._make_entry()
        cc = self._make_coordinator(CLOUD_STALE_MINUTES + 5)
        await async_check_cloud_stale(hass, entry, cc)
        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_CLOUD_STALE
        assert data["minutes"] >= CLOUD_STALE_MINUTES

    @pytest.mark.asyncio
    async def test_no_event_when_fresh(self):
        """No event when last_success_time is within threshold."""
        from custom_components.roomba_plus.repairs import async_check_cloud_stale
        hass = MagicMock()
        entry = self._make_entry()
        cc = self._make_coordinator(5)  # 5 min ago — well within 60 min threshold
        await async_check_cloud_stale(hass, entry, cc)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_event_when_no_success_yet(self):
        """No event when last_success_time is None (startup, no fetch yet)."""
        from custom_components.roomba_plus.repairs import async_check_cloud_stale
        hass = MagicMock()
        entry = self._make_entry()
        cc = self._make_coordinator(None)
        await async_check_cloud_stale(hass, entry, cc)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_event_when_cause_is_auth_failure(self):
        """v3.5.0 — the actual point of the split: a sustained staleness
        caused by a CURRENT auth failure must NOT also fire this event.
        HA's own ConfigEntryAuthFailed-driven reauth Repair already covers
        it; firing here too would be two signals for one root cause."""
        from homeassistant.exceptions import ConfigEntryAuthFailed
        from custom_components.roomba_plus.const import CLOUD_STALE_MINUTES
        from custom_components.roomba_plus.repairs import async_check_cloud_stale
        hass = MagicMock()
        entry = self._make_entry()
        cc = self._make_coordinator(
            CLOUD_STALE_MINUTES + 5,
            last_exception=ConfigEntryAuthFailed("bad credentials"),
            last_update_success=False,
        )
        await async_check_cloud_stale(hass, entry, cc)
        hass.bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_fires_for_unrelated_staleness_after_auth_recovery(self):
        """Bug-hunt fix, found by checking HA's own DataUpdateCoordinator
        source rather than trusting the mock: last_exception is STICKY —
        HA never resets it to None on a later successful refresh. Naively
        checking 'is last_exception a ConfigEntryAuthFailed' alone would
        mean a single historical auth failure, resolved via reauth days
        ago, permanently suppresses this event for any later, unrelated
        genuine staleness. This is exactly that scenario: last_exception
        still holds an old ConfigEntryAuthFailed, but last_update_success
        is True (the coordinator has since recovered) — a NEW staleness
        must still fire normally."""
        from custom_components.roomba_plus.const import (
            CLOUD_STALE_MINUTES, EVENT_CLOUD_STALE,
        )
        from homeassistant.exceptions import ConfigEntryAuthFailed
        from custom_components.roomba_plus.repairs import async_check_cloud_stale
        hass = MagicMock()
        entry = self._make_entry()
        cc = self._make_coordinator(
            CLOUD_STALE_MINUTES + 5,
            last_exception=ConfigEntryAuthFailed("old, already-resolved failure"),
            last_update_success=True,  # coordinator has since recovered
        )
        await async_check_cloud_stale(hass, entry, cc)
        hass.bus.async_fire.assert_called_once()
        event_type, _data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_CLOUD_STALE


class TestComputeIntegrationHealth:
    """v2.9.0 (INTEG-HEALTH) — _compute_integration_health() scoring logic."""

    def _make_entry(self, entry_id="test_health_entry"):
        entry = MagicMock()
        entry.entry_id = entry_id
        entry.runtime_data.last_mqtt_message_ts = 0.0
        # Derived on RoombaData: a MagicMock would answer with a
        # MagicMock, not a number.
        entry.runtime_data.silence_reference_ts = 0.0
        entry.runtime_data.mission_archive = None
        entry.runtime_data.cloud_coordinator = None
        entry.runtime_data.mission_store = None
        return entry

    def test_perfect_score_with_no_issues_and_no_data(self):
        """No active issues, no MQTT/ARC1 data at all (fresh install) —
        nothing to penalise, score stays at 100."""
        from custom_components.roomba_plus.sensor import _compute_integration_health

        hass = MagicMock()
        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, breakdown = _compute_integration_health(hass, self._make_entry())

        assert score == 100
        assert breakdown["active_issues"] == 0

    def test_active_issues_penalised_and_capped(self):
        from custom_components.roomba_plus.sensor import _compute_integration_health
        from custom_components.roomba_plus.const import DOMAIN

        entry = self._make_entry()
        hass = MagicMock()
        registry = MagicMock()

        def _issue(active=True):
            e = MagicMock()
            e.active = active
            return e

        # 4 active issues for this entry — would be -80 uncapped, but the
        # penalty caps at -60.
        registry.issues = {
            (DOMAIN, f"issue1_{entry.entry_id}"): _issue(),
            (DOMAIN, f"issue2_{entry.entry_id}"): _issue(),
            (DOMAIN, f"issue3_{entry.entry_id}"): _issue(),
            (DOMAIN, f"issue4_{entry.entry_id}"): _issue(),
            # A dismissed/inactive issue must not count.
            (DOMAIN, f"issue5_{entry.entry_id}"): _issue(active=False),
            # An issue for a DIFFERENT entry must not count.
            (DOMAIN, "issue6_some_other_entry"): _issue(),
        }
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, breakdown = _compute_integration_health(hass, entry)

        assert breakdown["active_issues"] == 4
        assert score == 40  # 100 - min(60, 4*20) = 100 - 60

    def test_stale_mqtt_penalised(self):
        from custom_components.roomba_plus.sensor import _compute_integration_health
        import time

        entry = self._make_entry()
        _ts = time.time() - 25 * 3600  # 25h ago — beyond the 24h threshold
        entry.runtime_data.last_mqtt_message_ts = _ts
        # Derived on RoombaData: a MagicMock would answer with a
        # MagicMock, not a number.
        entry.runtime_data.silence_reference_ts = _ts
        hass = MagicMock()
        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, breakdown = _compute_integration_health(hass, entry)

        assert score == 80  # 100 - 20
        assert breakdown["mqtt_age_hours"] == pytest.approx(25.0, abs=0.1)

    def test_fresh_mqtt_not_penalised(self):
        from custom_components.roomba_plus.sensor import _compute_integration_health
        import time

        entry = self._make_entry()
        entry.runtime_data.last_mqtt_message_ts = time.time() - 600  # 10 min ago
        # Derived on RoombaData: a MagicMock would answer with a
        # MagicMock, not a number.
        entry.runtime_data.silence_reference_ts = time.time() - 600
        hass = MagicMock()
        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, _ = _compute_integration_health(hass, entry)

        assert score == 100

    def test_an_old_archive_alone_is_not_penalised(self):
        """The newest archived mission 72 h old and no mission since: the
        robot rested. Until 4.9 this cost 20 points and blamed the cloud
        connection (#293); the age stays in the breakdown."""
        from custom_components.roomba_plus.sensor import _compute_integration_health
        from homeassistant.util import dt as dt_util
        import datetime as _dt

        entry = self._make_entry()
        old_ts = (dt_util.utcnow() - _dt.timedelta(hours=72)).isoformat()
        archive = MagicMock()
        archive.record_count = 5
        archive.all_derived_oldest_first.return_value = [{"end_ts": old_ts}]
        entry.runtime_data.mission_archive = archive
        entry.runtime_data.cloud_coordinator = MagicMock()  # cloud enabled

        hass = MagicMock()
        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, breakdown = _compute_integration_health(hass, entry)

        assert score == 100
        assert breakdown["arc1_age_hours"] == pytest.approx(72.0, abs=0.2)
        assert breakdown["unreported_mission_hours"] is None

    def test_arc1_freshness_skipped_without_cloud(self):
        """No cloud coordinator configured — ARC1 freshness must not be
        evaluated at all (it's meaningless without cloud syncing)."""
        from custom_components.roomba_plus.sensor import _compute_integration_health
        from homeassistant.util import dt as dt_util
        import datetime as _dt

        entry = self._make_entry()
        old_ts = (dt_util.utcnow() - _dt.timedelta(hours=200)).isoformat()
        archive = MagicMock()
        archive.record_count = 5
        archive.all_derived_oldest_first.return_value = [{"end_ts": old_ts}]
        entry.runtime_data.mission_archive = archive
        entry.runtime_data.cloud_coordinator = None  # no cloud

        hass = MagicMock()
        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, breakdown = _compute_integration_health(hass, entry)

        assert score == 100
        assert breakdown["arc1_age_hours"] is None

    def test_score_floors_at_zero_not_negative(self):
        from custom_components.roomba_plus.sensor import _compute_integration_health
        from custom_components.roomba_plus.const import DOMAIN
        import time

        entry = self._make_entry()
        entry.runtime_data.last_mqtt_message_ts = time.time() - 30 * 3600
        # Derived on RoombaData: a MagicMock would answer with a
        # MagicMock, not a number.
        entry.runtime_data.silence_reference_ts = time.time() - 30 * 3600
        hass = MagicMock()
        registry = MagicMock()

        def _issue():
            e = MagicMock()
            e.active = True
            return e

        registry.issues = {
            (DOMAIN, f"i{n}_{entry.entry_id}"): _issue() for n in range(5)
        }
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            score, _ = _compute_integration_health(hass, entry)

        assert score == 20  # 100 - 60 (capped) - 20 (mqtt) = 20, never negative


class TestHealthBand:
    """v2.9.0 EVENT-BUS — _health_band() pure classification helper."""

    def test_healthy_at_and_above_threshold(self):
        from custom_components.roomba_plus.sensor import _health_band
        assert _health_band(100) == "healthy"
        assert _health_band(80) == "healthy"

    def test_degraded_between_thresholds(self):
        from custom_components.roomba_plus.sensor import _health_band
        assert _health_band(79) == "degraded"
        assert _health_band(50) == "degraded"

    def test_critical_below_low_threshold(self):
        from custom_components.roomba_plus.sensor import _health_band
        assert _health_band(49) == "critical"
        assert _health_band(0) == "critical"


class TestHealthChangeEvent:
    """v2.9.0 EVENT-BUS — roomba_plus_health_change fires only on band
    crossing during the periodic tick, never on the first tick (no prior
    band to compare against), and never on a same-band score wobble.
    """

    def _make_sensor(self, hass):
        from custom_components.roomba_plus.sensor import RoombaIntegrationHealthSensor

        entry = MagicMock()
        entry.entry_id = "test_entry"
        entry.title = "Test Robot"
        sensor = RoombaIntegrationHealthSensor(MagicMock(), "blid123", entry)
        sensor.hass = hass
        sensor.schedule_update_ha_state = MagicMock()
        return sensor, entry

    def test_first_tick_seeds_band_without_firing(self):
        hass = MagicMock()
        sensor, _ = self._make_sensor(hass)
        with patch(
            "custom_components.roomba_plus.sensor_diagnostics._compute_integration_health",
            return_value=(100, {}),
        ):
            sensor._async_health_tick(None)

        hass.bus.async_fire.assert_not_called()
        assert sensor._last_health_band == "healthy"
        assert sensor._last_health_score == 100

    def test_fires_on_band_crossing(self):
        from custom_components.roomba_plus.const import EVENT_HEALTH_CHANGE

        hass = MagicMock()
        sensor, entry = self._make_sensor(hass)
        sensor._last_health_band = "healthy"
        sensor._last_health_score = 90

        with patch(
            "custom_components.roomba_plus.sensor_diagnostics._compute_integration_health",
            return_value=(40, {}),
        ):
            sensor._async_health_tick(None)

        hass.bus.async_fire.assert_called_once_with(
            EVENT_HEALTH_CHANGE,
            {
                "entry_id": "test_entry",
                "name": "Test Robot",
                "score": 40,
                "previous_score": 90,
                "band": "critical",
                "previous_band": "healthy",
            },
        )
        assert sensor._last_health_band == "critical"

    def test_no_event_on_same_band_score_wobble(self):
        hass = MagicMock()
        sensor, _ = self._make_sensor(hass)
        sensor._last_health_band = "healthy"
        sensor._last_health_score = 100

        with patch(
            "custom_components.roomba_plus.sensor_diagnostics._compute_integration_health",
            return_value=(85, {}),  # still "healthy" band, minor jitter
        ):
            sensor._async_health_tick(None)

        hass.bus.async_fire.assert_not_called()
        # Score is still tracked even without a band crossing, so the next
        # genuine crossing reports an accurate previous_score.
        assert sensor._last_health_score == 85


class TestRoombaCloudConnected:
    """WIFI-CLOUD-HEALTH (v2.8.3) — RoombaCloudConnected binary sensor."""

    def _make_sensor(self, wifistat=None):
        from custom_components.roomba_plus.binary_sensor import RoombaCloudConnected
        roomba = robot_mock()
        reported = {}
        if wifistat is not None:
            reported["wifistat"] = wifistat
        roomba.master_state = {"state": {"reported": reported}}
        s = RoombaCloudConnected.__new__(RoombaCloudConnected)
        s.vacuum = roomba
        return s

    def test_on_when_cloud_nonzero(self):
        s = self._make_sensor({"cloud": 1})
        assert s.is_on is True

    def test_off_when_cloud_zero(self):
        s = self._make_sensor({"cloud": 0})
        assert s.is_on is False

    def test_unknown_when_wifistat_absent(self):
        s = self._make_sensor(None)
        assert s.is_on is None

    def test_unknown_when_cloud_key_absent(self):
        s = self._make_sensor({})  # wifistat present but no cloud key
        assert s.is_on is None

    def test_state_filter_gates_on_wifistat(self):
        s = self._make_sensor({})
        assert s.new_state_filter({"wifistat": {}}) is True
        assert s.new_state_filter({"signal": {}}) is False


class TestRoombaFirmwareUpdated:
    """FW-SENSOR (v2.8.3) — RoombaFirmwareUpdated binary sensor."""

    def _make_sensor(self, last_fw=None, updated_at=None):
        from custom_components.roomba_plus.binary_sensor import RoombaFirmwareUpdated
        roomba = robot_mock()
        roomba.master_state = {"state": {"reported": {}}}
        entry = MagicMock()
        entry.runtime_data.last_firmware_version = last_fw
        entry.runtime_data.firmware_updated_at = updated_at
        s = RoombaFirmwareUpdated.__new__(RoombaFirmwareUpdated)
        s.vacuum = roomba
        s._entry = entry
        return s

    def test_none_when_no_fw_seen_yet(self):
        s = self._make_sensor(last_fw=None, updated_at=None)
        assert s.is_on is None

    def test_false_when_no_update_detected(self):
        s = self._make_sensor(last_fw="3.20.11", updated_at=None)
        assert s.is_on is False

    def test_on_within_24h(self):
        import time as _t
        s = self._make_sensor(last_fw="3.20.12", updated_at=_t.time() - 3600)
        assert s.is_on is True

    def test_off_after_24h(self):
        import time as _t
        s = self._make_sensor(last_fw="3.20.12", updated_at=_t.time() - 90000)
        assert s.is_on is False


class TestMapRetrainWorkflow:
    """v2.9.0 MAP-RETRAIN-WF — async_check_map_retrain_workflow() escalation.

    Tracks notReady&64 ("Smart Map updating") duration via repairs.py's
    in-memory _map_updating_since dict — same pattern as
    _health_low_since (INTEG-HEALTH).

    v3.5.0 Repairs redesign: stage 2 (WARN threshold) now fires the
    map_retrain_in_progress event instead of a Repair Issue — longer than a
    typical retrain is worth a Logbook entry, not yet a must-act problem.
    Stage 3 (STUCK threshold) remains a Repair Issue — genuinely stuck is
    Gate-C actionable. roomba_plus_map_retrain_started/completed already
    exist (cloud pmapv_id-driven) and are what TRIGGER+ listens to; this
    tracks a different signal (the live notReady bit), so firing an event
    at stage 2 doesn't duplicate that automation-facing signal.
    """

    def setup_method(self):
        from custom_components.roomba_plus import repairs as repairs_mod
        repairs_mod._map_updating_since.clear()

    def _make_entry(self, entry_id=None):
        entry = MagicMock()
        # v3.5.1 bug-hunt fix — see TestErrorRecurrence._entry's comment.
        # map_retrain_in_progress also uses _fire_once/_event_armed, so this
        # class has the same latent cross-test leakage risk a real CI run
        # caught elsewhere, even though no test here currently fails from it.
        entry.entry_id = entry_id or f"test_map_entry_{uuid.uuid4().hex}"
        entry.title = "Upstairs"
        return entry

    def test_not_updating_clears_issue_and_state(self):
        from custom_components.roomba_plus.repairs import async_check_map_retrain_workflow
        from custom_components.roomba_plus import repairs as repairs_mod

        entry = self._make_entry()
        hass = MagicMock()
        repairs_mod._map_updating_since[entry.entry_id] = 12345.0
        repairs_mod._event_armed[f"{entry.entry_id}_map_retrain_in_progress"] = True

        with patch("custom_components.roomba_plus.repairs.ir.async_delete_issue") as mock_delete:
            async_check_map_retrain_workflow(hass, entry, False)

        mock_delete.assert_called_once_with(
            hass, "roomba_plus", f"map_retrain_workflow_{entry.entry_id}"
        )
        assert entry.entry_id not in repairs_mod._map_updating_since
        assert f"{entry.entry_id}_map_retrain_in_progress" not in repairs_mod._event_armed

    def test_just_started_no_issue_yet(self):
        """Stage 1 — map_updating just turned True. No issue fires
        immediately; brief updates are normal."""
        from custom_components.roomba_plus.repairs import async_check_map_retrain_workflow

        entry = self._make_entry()
        hass = MagicMock()

        with patch("custom_components.roomba_plus.repairs.ir.async_create_issue") as mock_create:
            async_check_map_retrain_workflow(hass, entry, True)

        mock_create.assert_not_called()

    def test_warn_stage_after_threshold(self):
        from custom_components.roomba_plus.repairs import async_check_map_retrain_workflow
        from custom_components.roomba_plus import repairs as repairs_mod
        from custom_components.roomba_plus.const import (
            EVENT_MAP_RETRAIN_IN_PROGRESS, MAP_RETRAIN_WARN_MINUTES,
        )

        from homeassistant.util import dt as dt_util
        entry = self._make_entry()
        hass = MagicMock()
        now = dt_util.utcnow().timestamp()
        repairs_mod._map_updating_since[entry.entry_id] = (
            now - (MAP_RETRAIN_WARN_MINUTES + 1) * 60
        )

        async_check_map_retrain_workflow(hass, entry, True)

        hass.bus.async_fire.assert_called_once()
        event_type, data = hass.bus.async_fire.call_args[0]
        assert event_type == EVENT_MAP_RETRAIN_IN_PROGRESS
        assert data["minutes"] >= MAP_RETRAIN_WARN_MINUTES

    def test_stuck_stage_after_longer_threshold(self):
        from custom_components.roomba_plus.repairs import async_check_map_retrain_workflow
        from custom_components.roomba_plus import repairs as repairs_mod
        from custom_components.roomba_plus.const import MAP_RETRAIN_STUCK_MINUTES

        from homeassistant.util import dt as dt_util
        entry = self._make_entry()
        hass = MagicMock()
        now = dt_util.utcnow().timestamp()
        repairs_mod._map_updating_since[entry.entry_id] = (
            now - (MAP_RETRAIN_STUCK_MINUTES + 1) * 60
        )

        with patch("custom_components.roomba_plus.repairs.ir.async_create_issue") as mock_create:
            async_check_map_retrain_workflow(hass, entry, True)

        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        from homeassistant.helpers import issue_registry as ir
        assert kwargs["severity"] == ir.IssueSeverity.ERROR
        assert kwargs["translation_key"] == "map_retrain_stuck"
        assert kwargs["translation_placeholders"]["name"] == "Upstairs"

    def test_stuck_stage_does_not_fire_any_bus_event(self):
        """v3.5.0: only the WARN stage (map_retrain_in_progress) fires an
        event now — the STUCK stage remains a pure Repair Issue, since it's
        Gate-C actionable (check the robot, consider a manual restart)."""
        from custom_components.roomba_plus.repairs import async_check_map_retrain_workflow
        from custom_components.roomba_plus import repairs as repairs_mod
        from custom_components.roomba_plus.const import MAP_RETRAIN_STUCK_MINUTES

        from homeassistant.util import dt as dt_util
        entry = self._make_entry()
        hass = MagicMock()
        now = dt_util.utcnow().timestamp()
        repairs_mod._map_updating_since[entry.entry_id] = (
            now - (MAP_RETRAIN_STUCK_MINUTES + 1) * 60
        )

        async_check_map_retrain_workflow(hass, entry, True)

        hass.bus.async_fire.assert_not_called()


class TestTheCollectiveOverdueIssueIsGone:
    """4.5.0 (E3): "Maintenance is overdue" could not be fixed from the
    issue; the list and the status say it where it can be acted on. An
    issue left from an earlier version is removed at setup."""

    def test_it_is_removed(self):
        from custom_components.roomba_plus.repairs import async_remove_maintenance_due_issue

        entry = MagicMock()
        entry.entry_id = "e1"
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir.async_delete_issue") as delete:
            async_remove_maintenance_due_issue(hass, entry)
        delete.assert_called_once_with(hass, "roomba_plus", "maintenance_due_e1")

    def test_nothing_creates_it_any_more(self):
        import json
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        source = "".join(p.read_text() for p in base.glob("*.py"))
        assert "async_check_maintenance_due" not in source
        assert "maintenance_due" not in json.loads((base / "strings.json").read_text())["issues"]


class TestMakeMapUpdatingCallback:
    """v2.9.0 MAP-RETRAIN-WF — make_map_updating_callback() MQTT factory."""

    def _msg(self, not_ready: int) -> dict:
        return {
            "state": {
                "reported": {
                    "cleanMissionStatus": {"notReady": not_ready},
                }
            }
        }

    @pytest.fixture(autouse=True)
    def _patch_slot(self, monkeypatch):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import repairs

        self._check = MagicMock()
        monkeypatch.setattr(repairs, "async_check_map_retrain_workflow", self._check)

    def _patched_check(self):
        return self._check

    def test_wire_67_means_the_map_is_updating(self):
        """CORRECTED: notReady is a scalar index, not a bitmask.

        This used to feed 64 and assert "bit 64 set". The app decodes
        notReady as an index into a readiness enum -- wire 67 maps to
        `DownloadingMap`, which is where the 64 was inferred from, since
        `67 & 64` is true.

        So was `64 & 64`, and `65`, `66`, `68`, `69`, `70`, `71`: eight
        unrelated states told the user to wait for a map update.
        """
        from custom_components.roomba_plus.callbacks import make_map_updating_callback
        check = self._patched_check()

        hass = MagicMock()
        entry = MagicMock()
        cb = make_map_updating_callback(hass, entry)

        cb(self._msg(67))

        # Called directly since 4.5.0 (the callback runs on the loop).
        assert check.call_count == 1
        args = check.call_args[0]
        assert args[0] is hass
        assert args[1] is entry
        assert args[2] is True

    def test_states_that_merely_share_bit_64_do_not_count(self):
        """The whole point of the correction. Every one of these used to
        raise "the robot is updating its Smart Map" at a user who could
        do nothing about it."""
        from custom_components.roomba_plus.callbacks import make_map_updating_callback
        check = self._patched_check()

        for wire, meaning in ((64, "FleetDisabled"), (65, "SubscriptionExpired"),
                              (66, "DeadNavigationBoard"), (69, "TankLeaking")):
            hass = MagicMock()
            cb = make_map_updating_callback(hass, MagicMock())

            cb(self._msg(wire))

            args = check.call_args[0]
            assert args[2] is False, f"wire {wire} ({meaning}) read as map-updating"

    def test_other_bits_without_64_means_not_updating(self):
        from custom_components.roomba_plus.callbacks import make_map_updating_callback
        check = self._patched_check()

        hass = MagicMock()
        entry = MagicMock()
        cb = make_map_updating_callback(hass, entry)

        cb(self._msg(34))  # "Not ready" but NOT the map-updating bit

        args = check.call_args[0]
        assert args[2] is False

    def test_no_clean_mission_status_is_noop(self):
        from custom_components.roomba_plus.callbacks import make_map_updating_callback
        check = self._patched_check()

        hass = MagicMock()
        entry = MagicMock()
        cb = make_map_updating_callback(hass, entry)

        cb({"state": {"reported": {}}})

        check.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════
# Merged from test_repairs_parser.py (TEST-REORG, v2.9.1) — SmartZoneNamingRepairFlow
# zone-name parser unit tests. Original module docstring:
#
#   Unit tests for the SmartZoneNamingRepairFlow zone name parser.
#   Covers both input styles supported after v1.4.4.9:
#     - Newline-separated  (canonical, one entry per line)
#     - Comma-separated    (fallback for when the textarea collapses to one line)
#   Also tests edge cases: mixed whitespace, duplicate IDs, names containing
#   commas, names containing equals signs, unknown IDs, and empty input.
# ═══════════════════════════════════════════════════════════════════════

# ── Extract the parser logic as a standalone helper for unit testing ──────────
# Rather than instantiating the full RepairsFlow (which needs HA internals),
# we extract the exact parsing algorithm from repairs.py into a function that
# takes (raw, unlabelled) and returns the parsed dict.  Any change to the
# production parser must be reflected here.

def _parse_zone_input(raw: str, unlabelled: list[str]) -> dict[str, str]:
    """Mirror of the parser in SmartZoneNamingRepairFlow.async_step_init."""
    parsed: dict[str, str] = {}
    raw = raw.strip()
    if not raw:
        return parsed

    _comma_delim = re.compile(r",\s*\d")
    if _comma_delim.search(raw):
        tokens = re.split(r",(?=\s*\d)", raw)
    else:
        tokens = raw.splitlines()

    for token in tokens:
        token = token.strip()
        if not token:
            continue
        if "=" not in token:
            continue
        rid_part, _, name_part = token.partition("=")
        rid = rid_part.strip()
        name = name_part.strip()
        if rid in unlabelled and name:
            parsed[rid] = name

    return parsed


# ── Shared fixtures ───────────────────────────────────────────────────────────

UNLABELLED = ["1", "4", "17", "19", "23", "25", "26"]


# ── Newline-separated input ───────────────────────────────────────────────────

class TestNewlineSeparated:
    """Canonical format: one id=Name per line."""

    def test_single_zone(self):
        raw = "1=Cucina"
        assert _parse_zone_input(raw, UNLABELLED) == {"1": "Cucina"}

    def test_all_zones(self):
        raw = (
            "1=Cucina\n"
            "17=CabinaArmadio\n"
            "19=Bagno\n"
            "23=BagnoStudio\n"
            "26=Soggiorno\n"
            "4=Studio\n"
            "25=Camera"
        )
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {
            "1": "Cucina",
            "17": "CabinaArmadio",
            "19": "Bagno",
            "23": "BagnoStudio",
            "26": "Soggiorno",
            "4": "Studio",
            "25": "Camera",
        }

    def test_trailing_newline_ignored(self):
        raw = "1=Cucina\n17=Armadio\n"
        result = _parse_zone_input(raw, UNLABELLED)
        assert len(result) == 2

    def test_blank_lines_skipped(self):
        raw = "1=Cucina\n\n17=Armadio\n\n"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina", "17": "Armadio"}

    def test_leading_trailing_whitespace_stripped(self):
        raw = "  1 = Cucina  \n  17 = Armadio  "
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina", "17": "Armadio"}

    def test_empty_name_after_equals_skipped(self):
        """A zone with id= but no name is silently skipped."""
        raw = "1=\n17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert "1" not in result
        assert result["17"] == "Armadio"

    def test_unknown_id_ignored(self):
        """An id not in unlabelled is silently dropped."""
        raw = "1=Cucina\n99=Unknown"
        result = _parse_zone_input(raw, UNLABELLED)
        assert "99" not in result
        assert result["1"] == "Cucina"

    def test_name_with_spaces(self):
        raw = "1=Camera da Letto"
        assert _parse_zone_input(raw, UNLABELLED) == {"1": "Camera da Letto"}

    def test_name_with_equals_sign(self):
        """Only the first '=' is treated as the delimiter."""
        raw = "1=Room=A"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Room=A"

    def test_malformed_line_no_equals_skipped(self):
        raw = "1=Cucina\nJustText\n17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert "1" in result
        assert "17" in result
        assert len(result) == 2


# ── Comma-separated input ─────────────────────────────────────────────────────

class TestCommaSeparated:
    """Fallback format: id=Name,id=Name on a single line."""

    def test_single_zone(self):
        raw = "1=Cucina"
        assert _parse_zone_input(raw, UNLABELLED) == {"1": "Cucina"}

    def test_all_zones_comma_separated(self):
        """This is the exact input from the bug report."""
        raw = "1=Cucina,17=Cabina_Armadio,19=Bagno,23=Bagno_Studio,26=Soggiorno,4=Studio,25=Camera_da_Letto"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {
            "1": "Cucina",
            "17": "Cabina_Armadio",
            "19": "Bagno",
            "23": "Bagno_Studio",
            "26": "Soggiorno",
            "4": "Studio",
            "25": "Camera_da_Letto",
        }

    def test_spaces_around_commas(self):
        raw = "1=Cucina, 17=Armadio, 19=Bagno"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina", "17": "Armadio", "19": "Bagno"}

    def test_unknown_id_in_comma_list_ignored(self):
        raw = "1=Cucina,99=Unknown,17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert "99" not in result
        assert result["1"] == "Cucina"
        assert result["17"] == "Armadio"

    def test_empty_name_in_comma_list_skipped(self):
        raw = "1=,17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert "1" not in result
        assert result["17"] == "Armadio"

    def test_name_with_spaces_comma_list(self):
        raw = "1=Camera da Letto,17=Sala da Pranzo"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Camera da Letto"
        assert result["17"] == "Sala da Pranzo"

    def test_two_zones_no_trailing_comma(self):
        raw = "1=Cucina,17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert len(result) == 2


# ── Ambiguous / mixed input ───────────────────────────────────────────────────

class TestAmbiguousInput:
    """Cases where comma-in-name vs comma-as-delimiter could be confused."""

    def test_name_containing_comma_without_digit_after(self):
        """'1=Living room, open plan' — comma not followed by digit, so no split."""
        raw = "1=Living room, open plan\n17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Living room, open plan"
        assert result["17"] == "Armadio"

    def test_comma_followed_by_non_digit_treated_as_name(self):
        """Comma not followed by a digit should not trigger comma-splitting."""
        raw = "1=Office, West wing\n17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Office, West wing"

    def test_comma_delimiter_detected_by_digit_lookahead(self):
        """Comma followed immediately by a digit is the delimiter signal."""
        raw = "1=Cucina,17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        # Correctly split into two entries
        assert result == {"1": "Cucina", "17": "Armadio"}

    def test_mixed_newline_and_comma_newline_wins(self):
        """If there are real newlines but no comma-before-digit, use newlines."""
        raw = "1=Cucina\n17=Armadio"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina", "17": "Armadio"}


# ── Edge cases ────────────────────────────────────────────────────────────────

class TestEdgeCases:
    """Boundary and error-tolerance tests."""

    def test_empty_input_returns_empty(self):
        assert _parse_zone_input("", UNLABELLED) == {}

    def test_whitespace_only_returns_empty(self):
        assert _parse_zone_input("   \n  \n  ", UNLABELLED) == {}

    def test_all_ids_left_blank(self):
        """Pre-filled default text with no names filled in."""
        raw = "1=\n17=\n19=\n23=\n25=\n26=\n4="
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {}

    def test_partial_fill(self):
        """Only some zones named — the rest are left blank."""
        raw = "1=Cucina\n17=\n19=Bagno"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina", "19": "Bagno"}
        assert "17" not in result

    def test_duplicate_id_last_value_wins(self):
        """If the same id appears twice, the last non-empty name wins."""
        raw = "1=First\n1=Second"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Second"

    def test_single_unlabelled(self):
        result = _parse_zone_input("5=Kitchen", ["5"])
        assert result == {"5": "Kitchen"}

    def test_unicode_names(self):
        raw = "1=Küche\n17=Wohnzimmer\n19=Schlafzimmer"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result["1"] == "Küche"

    def test_default_prefill_newline_format_parses_correctly(self):
        """Simulate the pre-filled textarea after the user fills in names."""
        unlabelled = ["1", "17", "19"]
        prefilled = "\n".join(f"{rid}=" for rid in unlabelled)
        # User fills in names:
        filled = prefilled.replace("1=", "1=Cucina").replace("17=", "17=Armadio").replace("19=", "19=Bagno")
        result = _parse_zone_input(filled, unlabelled)
        assert result == {"1": "Cucina", "17": "Armadio", "19": "Bagno"}


# ── Regression: the exact bug report scenario ─────────────────────────────────

class TestBugReportScenario:
    """Exact inputs from the bug report must now parse correctly."""

    def test_bug_report_comma_input(self):
        """v1.4.4.9 incorrectly stored the entire value under zone 1.
        This must now produce seven separate zone entries.
        """
        raw = "1=Cucina,17=Cabina_Armadio,19=Bagno,23=Bagno_Studio,26=Soggiorno,4=Studio,25=Camera_da_Letto"
        unlabelled = ["1", "17", "19", "23", "26", "4", "25"]
        result = _parse_zone_input(raw, unlabelled)

        # Must NOT store everything under zone 1
        assert result.get("1") == "Cucina", (
            "Zone 1 must be 'Cucina', not the entire comma-separated string"
        )
        # Must produce all 7 zones
        assert len(result) == 7

    def test_original_single_zone_still_works(self):
        """The fix that landed in v1.4.4.9 (single zone, newline) must still work."""
        raw = "1=Cucina\n"
        result = _parse_zone_input(raw, UNLABELLED)
        assert result == {"1": "Cucina"}

    def test_concatenated_prefill_was_the_root_cause(self):
        """When all IDs appear on one line with no names (the buggy pre-fill),
        entering comma-separated values should now parse correctly.
        """
        # Buggy pre-fill rendered as: "1=17=19=23=26=4=25="
        # User then types comma-separated names for everything:
        raw = "1=Cucina,17=Armadio,19=Bagno"
        result = _parse_zone_input(raw, ["1", "17", "19"])
        assert result == {"1": "Cucina", "17": "Armadio", "19": "Bagno"}



# ─────────────────────────────────────────────────────────────────────────────
# PLAIN-STATUS (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────

class TestIntegrationHealthPlainStatus:
    """PLAIN-STATUS (v3.1.0) — status_text/recommendation on integration_health."""

    def _make_entry(self, entry_id="test_plain_status_entry"):
        entry = MagicMock()
        entry.entry_id = entry_id
        entry.runtime_data.last_mqtt_message_ts = 0.0
        # Derived on RoombaData: a MagicMock would answer with a
        # MagicMock, not a number.
        entry.runtime_data.silence_reference_ts = 0.0
        entry.runtime_data.mission_archive = None
        entry.runtime_data.cloud_coordinator = None
        return entry

    def _hass(self, lang="en"):
        hass = MagicMock()
        hass.config.language = lang
        return hass

    def test_healthy_status_text_no_recommendation(self):
        """No issues, no stale data → healthy status_text, recommendation=None."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("en")
        breakdown = {"active_issues": 0, "mqtt_age_hours": None, "arc1_age_hours": None}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert text == "Everything is fine"
        assert rec is None

    def test_active_issues_status_text_and_recommendation(self):
        """Active issues → status_text mentions count, recommendation present."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("en")
        breakdown = {"active_issues": 3, "mqtt_age_hours": None, "arc1_age_hours": None}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert "3" in text
        assert rec is not None
        assert "Repairs" in rec

    def test_mqtt_stale_status_text(self):
        """Stale MQTT (no active issues) → MQTT-specific status_text."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("en")
        breakdown = {"active_issues": 0, "mqtt_age_hours": 30.0, "arc1_age_hours": None}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert "WiFi" in text or "WiFi" in rec

    def test_arc1_stale_status_text_includes_hours(self):
        """Stale ARC1 (no issues, MQTT fresh) → cloud-specific status_text with hours."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("en")
        breakdown = {"active_issues": 0, "mqtt_age_hours": 1.0,
                     "arc1_age_hours": 60.0, "unreported_mission_hours": 60.0}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert "60" in text
        assert rec is not None
        assert "credentials" not in rec

    def test_active_issues_takes_priority_over_stale_signals(self):
        """When multiple conditions apply, active_issues (strongest) wins."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("en")
        breakdown = {"active_issues": 1, "mqtt_age_hours": 30.0, "arc1_age_hours": 60.0}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert "1" in text  # active_issues text, not MQTT/ARC1 text

    def test_all_seven_languages_produce_non_empty_healthy_text(self):
        """Every supported language must have a non-empty healthy status_text."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        breakdown = {"active_issues": 0, "mqtt_age_hours": None, "arc1_age_hours": None}
        for lang in ("en", "de", "fr", "it", "es", "nl", "pt"):
            hass = self._hass(lang)
            text, rec = _integration_health_plain_status(hass, breakdown)
            assert text, f"{lang}: empty healthy status_text"
            assert rec is None

    def test_unsupported_language_falls_back_to_english(self):
        """A language not in the table falls back to English."""
        from custom_components.roomba_plus.sensor import _integration_health_plain_status
        hass = self._hass("ja")  # unsupported
        breakdown = {"active_issues": 0, "mqtt_age_hours": None, "arc1_age_hours": None}
        text, rec = _integration_health_plain_status(hass, breakdown)
        assert text == "Everything is fine"

    def test_extra_state_attributes_includes_plain_status_fields(self):
        """RoombaIntegrationHealthSensor.extra_state_attributes carries
        status_text/recommendation alongside the existing breakdown fields.
        """
        from custom_components.roomba_plus.sensor import RoombaIntegrationHealthSensor
        roomba = robot_mock()
        roomba.master_state = {"state": {"reported": {}}}
        entry = self._make_entry()
        sensor = RoombaIntegrationHealthSensor.__new__(RoombaIntegrationHealthSensor)
        sensor._roomba = roomba
        sensor._blid = "test_blid"
        sensor._entry = entry
        sensor.hass = self._hass("en")

        registry = MagicMock()
        registry.issues = {}
        with patch(
            "custom_components.roomba_plus.sensor.ir.async_get",
            return_value=registry,
        ):
            attrs = sensor.extra_state_attributes

        assert "status_text" in attrs
        assert "recommendation" in attrs
        assert attrs["active_issues"] == 0  # original breakdown field preserved


class TestRobotHealthPlainStatus:
    """PLAIN-STATUS (v3.1.0) — status_text/recommendation on robot_health_score."""

    def _hass(self, lang="en"):
        hass = MagicMock()
        hass.config.language = lang
        return hass

    def test_good_condition_when_weakest_signal_none(self):
        """weakest_signal=None (all signals >= 60) → good-condition text."""
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": None}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert text == "Robot is in good condition"
        assert rec is None

    def test_battery_retention_weakest_signal(self):
        """weakest_signal=battery_retention → battery-specific text + recommendation."""
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "battery_retention"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert "Battery" in text
        assert "battery" in rec.lower()

    def test_nav_efficiency_weakest_signal(self):
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "nav_efficiency"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert "Navigation" in text
        assert "Smart Map" in rec

    def test_cleaning_speed_trend_weakest_signal(self):
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "cleaning_speed_trend"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert "Cleaning time" in text
        assert "brushes" in rec.lower() or "filter" in rec.lower()

    def test_anomaly_rate_weakest_signal(self):
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "anomaly_rate"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert "unusual" in text.lower()
        assert "history" in rec.lower()

    def test_stuck_rate_weakest_signal(self):
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "stuck_rate"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert "stuck" in text.lower()
        assert "obstacles" in rec.lower()

    def test_all_seven_languages_produce_non_empty_text_for_each_signal(self):
        """Every (language, signal) combination must have non-empty text/rec."""
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        signals = (
            "battery_retention", "nav_efficiency", "cleaning_speed_trend",
            "anomaly_rate", "stuck_rate",
        )
        for lang in ("en", "de", "fr", "it", "es", "nl", "pt"):
            hass = self._hass(lang)
            for signal in signals:
                breakdown = {"weakest_signal": signal}
                text, rec = _robot_health_plain_status(hass, breakdown)
                assert text, f"{lang}/{signal}: empty status_text"
                assert rec, f"{lang}/{signal}: empty recommendation"

    def test_unknown_signal_name_falls_back_to_good_condition(self):
        """A weakest_signal value not in the mapping table is treated as
        'no clear weak signal' rather than crashing.
        """
        from custom_components.roomba_plus.sensor import _robot_health_plain_status
        hass = self._hass("en")
        breakdown = {"weakest_signal": "some_future_signal_not_yet_mapped"}
        text, rec = _robot_health_plain_status(hass, breakdown)
        assert text == "Robot is in good condition"
        assert rec is None


class TestFavoriteMultiCommandDefs:
    """v3.5.0 FAVORITE-FIX (issue #9 follow-up)."""

    @pytest.mark.asyncio
    async def test_no_issue_for_single_commanddef(self):
        from custom_components.roomba_plus.const import DOMAIN
        hass = _make_hass()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_favorite_multi_command(
                hass, "fav1", "Vacuum Everywhere", 1
            )
            mock_ir.async_create_issue.assert_not_called()
            mock_ir.async_delete_issue.assert_called_once_with(
                hass, DOMAIN, "favorite_multi_commanddefs_fav1"
            )

    @pytest.mark.asyncio
    async def test_no_issue_for_zero_commanddefs(self):
        hass = _make_hass()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_favorite_multi_command(hass, "fav2", "Empty", 0)
            mock_ir.async_create_issue.assert_not_called()
            mock_ir.async_delete_issue.assert_called_once()

    @pytest.mark.asyncio
    async def test_issue_fires_for_multiple_commanddefs(self):
        hass = _make_hass()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_favorite_multi_command(
                hass, "fav3", "Mystery Routine", 3
            )
            mock_ir.async_create_issue.assert_called_once()
            args, kwargs = mock_ir.async_create_issue.call_args
            assert args[2] == "favorite_multi_commanddefs_fav3"
            assert kwargs["translation_key"] == "favorite_multi_commanddefs"
            assert kwargs["translation_placeholders"] == {
                "name": "Mystery Routine",
                "count": "3",
            }
            assert kwargs["is_fixable"] is False

    @pytest.mark.asyncio
    async def test_issue_cleared_when_favorite_edited_down(self):
        from custom_components.roomba_plus.const import DOMAIN
        hass = _make_hass()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await async_check_favorite_multi_command(hass, "fav4", "Was Broken", 2)
            mock_ir.async_create_issue.assert_called_once()
            mock_ir.reset_mock()
            await async_check_favorite_multi_command(hass, "fav4", "Was Broken", 1)
            mock_ir.async_create_issue.assert_not_called()
            mock_ir.async_delete_issue.assert_called_once_with(
                hass, DOMAIN, "favorite_multi_commanddefs_fav4"
            )


class TestCleanupRemovedRepairs:
    """v3.5.0 Repairs redesign bug-hunt fix — async_cleanup_removed_repairs.

    Unit tests elsewhere in this file mock issue_registry entirely, so they
    can never catch this class of bug: a Repair Issue that was ACTIVE in a
    user's real registry before upgrading, which nothing in the new code
    would ever create OR delete again, left permanently stuck. These tests
    exercise the actual filtering logic against a registry-shaped fake
    (keyed the same way real IssueRegistry.issues is:
    dict[(domain, issue_id), entry-with-translation_key]) rather than
    mocking the whole thing away.
    """

    def _fake_registry(self, issues: dict):
        """issues: {(domain, issue_id): translation_key}"""
        reg = MagicMock()
        reg.issues = {
            key: MagicMock(translation_key=tk) for key, tk in issues.items()
        }
        return reg

    @pytest.mark.asyncio
    async def test_deletes_only_removed_translation_keys_for_our_domain(self):
        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.repairs import (
            async_cleanup_removed_repairs,
        )
        hass = _make_hass()
        reg = self._fake_registry({
            (DOMAIN, "performance_degradation"): "performance_degradation",  # removed
            (DOMAIN, "smberr_high_e1"): "smberr_high",  # removed
            (DOMAIN, "stuck_hotspot_12_7"): "stuck_hotspot_detected",  # removed, dynamic id
            (DOMAIN, "maintenance_due_e1"): "maintenance_due",  # survives, must NOT be touched
            ("other_domain", "performance_degradation"): "performance_degradation",  # different domain, must NOT be touched
        })
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value = reg
            removed_count = await async_cleanup_removed_repairs(hass)

        assert removed_count == 3
        deleted_ids = {
            call.args[2] for call in mock_ir.async_delete_issue.call_args_list
        }
        assert deleted_ids == {
            "performance_degradation", "smberr_high_e1", "stuck_hotspot_12_7",
        }

    @pytest.mark.asyncio
    async def test_noop_when_nothing_stale(self):
        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.repairs import (
            async_cleanup_removed_repairs,
        )
        hass = _make_hass()
        reg = self._fake_registry({
            (DOMAIN, "maintenance_due_e1"): "maintenance_due",
            (DOMAIN, "battery_contact_suspect_e1"): "battery_contact_suspect",
        })
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value = reg
            removed_count = await async_cleanup_removed_repairs(hass)

        assert removed_count == 0
        mock_ir.async_delete_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_never_raised_accident_issue_goes_at_start(self):
        """4.5.0: `accident_detected` was never raised (nothing called the
        check). An issue left from an older version is removed."""
        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.repairs import (
            async_cleanup_removed_repairs,
        )
        hass = _make_hass()
        reg = self._fake_registry({
            (DOMAIN, "accident_detected"): "accident_detected",
            (DOMAIN, "maintenance_due_e1"): "maintenance_due",
        })
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value = reg
            removed_count = await async_cleanup_removed_repairs(hass)

        assert removed_count == 1
        mock_ir.async_delete_issue.assert_called_once_with(hass, DOMAIN, "accident_detected")

    @pytest.mark.asyncio
    async def test_noop_on_empty_registry(self):
        from custom_components.roomba_plus.repairs import (
            async_cleanup_removed_repairs,
        )
        hass = _make_hass()
        reg = self._fake_registry({})
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            mock_ir.async_get.return_value = reg
            removed_count = await async_cleanup_removed_repairs(hass)

        assert removed_count == 0
        mock_ir.async_delete_issue.assert_not_called()

    def test_removed_keys_set_has_no_overlap_with_surviving_repairs(self):
        """Guards against a future edit accidentally adding a still-used
        translation_key to the removed set, which would make this cleanup
        silently delete issues this version still actively creates."""
        from custom_components.roomba_plus.repairs import (
            _REMOVED_REPAIR_TRANSLATION_KEYS,
        )
        surviving = {
            "battery_contact_suspect", "dock_contact_health",
            "maintenance_baselines_reset", "maintenance_due", "layout_change_detected",
            "observed_zones_detected", "map_retrain_stuck", "favorite_multi_commanddefs",
        }
        assert not (_REMOVED_REPAIR_TRANSLATION_KEYS & surviving)

    def test_removed_keys_count_matches_release_notes(self):
        """20 translation_keys removed/converted in v3.5.0 (9 + 8 + 1 + 1 + 1
        across the six stages), plus accident_detected in 4.5.0 — a guard
        against silently dropping one."""
        from custom_components.roomba_plus.repairs import (
            _REMOVED_REPAIR_TRANSLATION_KEYS,
        )
        assert len(_REMOVED_REPAIR_TRANSLATION_KEYS) == 21


class TestDecodeNotReady:
    """`cleanMissionStatus.notReady` is decoded through an explicit
    wire-to-index table, not a formula.

    THREE THEORIES, TWO WRONG. First a bitmask, for four releases.
    Then the app's `jsonInt <= 10 ? jsonInt : jsonInt - 3`, which held
    below 10 by coincidence and looked right above 60 -- where wire and
    index do run parallel, but FOUR apart rather than three.

    The firmware settles it: the mapping is an arbitrary lookup table
    whose order is deliberately broken. `BUMPED` is wire 33 and state
    21; nothing arithmetic joins them.

    Cost of the second theory: two field reports. @Thonno's i7+ and
    @ScenicSystemsLLC's S9+ both reported wire 68 while docked and
    charging, read as "Off dock". It is `LOADING_MAP`.
    """

    @staticmethod
    def _decode(raw):
        from custom_components.roomba_plus.const import decode_not_ready

        return decode_not_ready(raw)

    def test_the_block_that_was_off_by_one(self):
        """Four consecutive firmware pairs, all wrong under the old
        rule, each naming the state one place below the right one."""
        assert self._decode(66) == 62
        assert self._decode(67) == 63
        assert self._decode(68) == 64
        assert self._decode(69) == 65

    def test_no_offset_could_have_worked(self):
        """Wire 33 is state 21, wire 39 is state 37. Any single offset
        gets at least one of them wrong."""
        assert self._decode(33) == 21
        assert self._decode(39) == 37

    def test_below_ten_wire_and_index_coincide(self):
        """Firmware-confirmed, and why the old rule survived so long."""
        for wire in (1, 2, 3, 4, 6, 7, 10):
            assert self._decode(wire) == wire

    def test_an_unmapped_value_is_not_guessed(self):
        """The old rule answered for every number. That is how a docked
        robot came to report "Off dock" -- an answer where there was no
        knowledge. Unmapped values return None and surface as their raw
        number instead."""
        assert self._decode(45) is None
        assert self._decode(41) is None
        assert self._decode(200) is None

    def test_states_the_firmware_cannot_express(self):
        """`LocalizationFailed`, `NotDocked`, `LidOpen` and others are
        in the app's enum with no wire value at all. A robot hitting one
        reports 99 (`UNKNOWN START REFUSE`).

        Which is why @Thonno's start could fail with error 224 "Smart
        Map localization failed" while `notReady` showed a map state --
        the two fields have different vocabularies.
        """
        from custom_components.roomba_plus.const import (
            READINESS_WIRE_TO_INDEX,
        )

        reachable = set(READINESS_WIRE_TO_INDEX.values())
        # 20 (Lid open) and 25 (Bumper offline) became reachable once
        # lewis' own table was read -- ruby does not carry them. 36
        # (Charge timeout) once the Classic app's refusal table was (4.5.0):
        # wire 38.
        for unreachable in (48, 53, 24, 72):
            assert unreachable not in reachable

    def test_a_non_integer_is_rejected(self):
        for junk in ("68", None, 1.5, True):
            assert self._decode(junk) is None



class TestTheSharedLibraryConflictIsAnnounced:
    """Home Assistant installs integration dependencies into ONE shared
    environment. Roomba+ requires `roombapy` 2.x; the built-in `roomba`
    integration expects the 1.x API. Only one copy gets installed, so
    one of the two stops loading:

        ImportError: cannot import name 'Roomba' from 'roombapy'

    Nothing connected that stack trace to having two integrations for
    the same robots. @Thonno found it and mentioned it almost as an
    aside, unsure whether it mattered.

    NEITHER INTEGRATION CAN FIX IT -- it is a property of the platform,
    and resolving it properly means the built-in one moving to 2.x,
    which is not ours to do. Saying so turns a stack trace into a
    sentence.
    """

    def test_the_check_exists_and_is_called_at_setup(self) -> None:
        import inspect

        import custom_components.roomba_plus as init
        from custom_components.roomba_plus import repairs

        assert hasattr(repairs, "async_check_core_roomba_conflict")
        assert "async_check_core_roomba_conflict" in inspect.getsource(init)

    def test_it_looks_for_the_built_in_domain(self) -> None:
        import inspect

        from custom_components.roomba_plus.repairs import (
            async_check_core_roomba_conflict,
        )

        source = inspect.getsource(async_check_core_roomba_conflict)

        assert 'entry.domain == "roomba"' in source

    def test_it_clears_itself_when_the_other_one_goes(self) -> None:
        """A warning that outlives its cause trains people to ignore
        warnings."""
        import inspect

        from custom_components.roomba_plus.repairs import (
            async_check_core_roomba_conflict,
        )

        source = inspect.getsource(async_check_core_roomba_conflict)

        assert "async_delete_issue" in source

    def test_it_is_not_offered_as_fixable(self) -> None:
        """Both answers are legitimate -- somebody running only older
        robots may well prefer the built-in one. Offering a one-click
        fix would be choosing for them."""
        import inspect

        from custom_components.roomba_plus.repairs import (
            async_check_core_roomba_conflict,
        )

        source = inspect.getsource(async_check_core_roomba_conflict)

        assert "is_fixable=False" in source

    def test_every_language_has_the_text(self) -> None:
        import json
        import pathlib

        for path in pathlib.Path(
            "custom_components/roomba_plus/translations"
        ).glob("*.json"):
            issues = json.loads(path.read_text(encoding="utf-8")).get(
                "issues", {}
            )
            entry = issues.get("core_roomba_conflict")

            assert entry, path.name
            assert entry.get("title"), path.name
            assert len(entry.get("description", "")) > 100, path.name


class TestTheBuiltInRoombaFromHomeAssistant2026_11:
    """HA 2026.11 moves the built-in Roomba integration to roombapy
    2.0.2, the version Roomba+ pins (checked on 2026.11.0). Both load,
    so the library notice no longer applies there. What is left is the
    same robot in both: a robot takes one local connection at a time."""

    @staticmethod
    async def _check(hass, *, shares, core_ids, ours=("0123456789ABCDEF",)):
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus import repairs
        from custom_components.roomba_plus.const import DOMAIN
        from homeassistant.helpers import issue_registry as ir

        for blid in ours:
            MockConfigEntry(domain=DOMAIN, unique_id=blid, title="Ours").add_to_hass(hass)
        for blid in core_ids:
            MockConfigEntry(domain="roomba", unique_id=blid, title=f"Core {blid[-4:]}").add_to_hass(hass)
        with patch.object(repairs, "core_roomba_shares_our_library", return_value=shares):
            await repairs.async_check_core_roomba_conflict(hass)
        registry = ir.async_get(hass)
        return {
            issue_id: issue for (domain, issue_id), issue in registry.issues.items()
            if domain == DOMAIN
        }

    @pytest.mark.asyncio
    async def test_the_same_robot_in_both_is_named(self, hass):
        issues = await self._check(hass, shares=True, core_ids=["0123456789ABCDEF"])
        assert "core_roomba_conflict" not in issues
        same = issues["core_roomba_same_robot"]
        assert same.translation_placeholders == {"robots": "Core CDEF"}

    @pytest.mark.asyncio
    async def test_a_disabled_roomba_plus_entry_is_no_second_connection(self, hass):
        """#258: only the built-in integration connects to the robot."""
        from homeassistant.config_entries import ConfigEntryDisabler
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus import repairs
        from custom_components.roomba_plus.const import DOMAIN
        from homeassistant.helpers import issue_registry as ir

        MockConfigEntry(
            domain=DOMAIN, unique_id="0123456789ABCDEF", title="Ours",
            disabled_by=ConfigEntryDisabler.USER,
        ).add_to_hass(hass)
        MockConfigEntry(domain="roomba", unique_id="0123456789ABCDEF", title="Core").add_to_hass(hass)
        with patch.object(repairs, "core_roomba_shares_our_library", return_value=True):
            await repairs.async_check_core_roomba_conflict(hass)
        assert ir.async_get(hass).async_get_issue(DOMAIN, "core_roomba_same_robot") is None

    @pytest.mark.asyncio
    async def test_another_robot_in_the_built_in_one_is_fine(self, hass):
        issues = await self._check(hass, shares=True, core_ids=["FEDCBA9876543210"])
        assert issues == {}

    @pytest.mark.asyncio
    async def test_before_2026_11_it_is_the_library_notice(self, hass):
        issues = await self._check(hass, shares=False, core_ids=["FEDCBA9876543210"])
        assert set(issues) == {"core_roomba_conflict"}

    def test_the_version_line(self):
        from custom_components.roomba_plus import repairs

        with patch("homeassistant.const.MINOR_VERSION", 11), \
             patch("homeassistant.const.MAJOR_VERSION", 2026):
            assert repairs.core_roomba_shares_our_library()
        with patch("homeassistant.const.MINOR_VERSION", 10), \
             patch("homeassistant.const.MAJOR_VERSION", 2026):
            assert not repairs.core_roomba_shares_our_library()

    def test_every_language_has_the_new_text_and_the_version(self):
        import json
        import pathlib

        for path in pathlib.Path("custom_components/roomba_plus/translations").glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            same = data["issues"]["core_roomba_same_robot"]
            assert "{robots}" in same["description"], path.name
            assert "2026.11" in data["config"]["abort"]["wrong_roombapy"], path.name
            assert "2026.11" in data["exceptions"]["roombapy_too_old"]["message"], path.name


class TestTheZoneNamingDialogIsUsable:
    """A tester updated, got the notice, and could not act on it:

      - it did not say which of his two robots it meant
      - it gave no way to tell where the zones are
      - and the pre-filled box showed `20=21=23=` on one line, which
        the instructions directly above it call invalid

    THE PRE-FILL WAS ALWAYS BUILT WITH NEWLINES. A plain `str` schema
    field renders as a one-line input and collapses them. That was known
    -- the parser had been taught to accept commas as a workaround --
    but the box still displayed something the dialog called wrong, and
    the user was left to guess what to type instead.
    """

    def test_the_field_is_multiline(self) -> None:
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs)

        assert "multiline=True" in source

    def test_there_is_no_prefill_to_misread(self) -> None:
        """THE PRE-FILL WAS THE PROBLEM, not its line endings.

        A grey box holding `2=`, `20=`, `21=` reads as a result list,
        not as something to type into -- a tester opened it and wrote
        "I haven't the foggiest idea what to do here". Small zone
        counts now get a labelled, empty field each, which cannot be
        mistaken for output and needs no format at all.
        """
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs)

        assert '"\\n".join(f"{rid}=" for rid in unlabelled)' not in source
        assert 'vol.Optional(f"Zone {rid}")' in source

    def test_the_dialog_names_the_robot(self) -> None:
        """The issue is raised per config entry, so this was always
        knowable -- it just was not said."""
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs)

        assert '"robot"' in source

    def test_every_language_names_it_too(self) -> None:
        """A placeholder passed and never used would be worse than not
        passing it."""
        import json
        import pathlib

        for path in pathlib.Path(
            "custom_components/roomba_plus/translations"
        ).glob("*.json"):
            text = path.read_text(encoding="utf-8")
            if "{zone_count}" not in text:
                continue
            assert "{robot}" in text, path.name


class TestTheConflictWarningNeedsARealConflict:
    """Core ships roombapy 1.8.x, this needs 2.x, and Home Assistant
    installs one copy — so one integration fails to load. The warning is
    right and stays.

    It only applies when the built-in integration actually LOADS.
    `async_entries()` also returns entries that never do: ignored
    discoveries and disabled entries. Neither installs roombapy, so
    neither can collide — and neither appears in the integrations list.

    So the notice named a second integration the user could not find and
    could not remove. @boelle and @mermr1 both reported it, one after a
    full restart and shutdown.
    """

    def test_an_ignored_discovery_is_not_a_conflict(self) -> None:
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs.async_check_core_roomba_conflict)

        assert "entry.source != SOURCE_IGNORE" in source

    def test_a_disabled_entry_is_not_a_conflict(self) -> None:
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs.async_check_core_roomba_conflict)

        assert "entry.disabled_by is None" in source

    def test_a_loaded_core_entry_still_warns(self) -> None:
        """The whole point of the check must survive the narrowing."""
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs.async_check_core_roomba_conflict)

        assert 'entry.domain == "roomba"' in source
        assert "async_delete_issue" in source


class TestTheNamingFormNamesTheRobot:
    """The robot name was added to the issue CARD, and the user is
    looking at the fix-flow FORM — a separate string, which lived only
    in `en.json` and not in `strings.json`, so editing the obvious file
    changed the text nobody was reading.

    A tester reported the same two problems against 4.2.9 that he had
    reported before, and he was right: one fix had landed in the wrong
    place.
    """

    def test_the_form_description_carries_the_robot(self) -> None:
        import json
        import pathlib

        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )
        step = (
            data["issues"]["smart_zones_need_naming"]
            ["fix_flow"]["step"]["init"]
        )

        assert "{robot}" in step["description"]

    def test_every_language_does_too(self) -> None:
        import json
        import pathlib

        for path in pathlib.Path(
            "custom_components/roomba_plus/translations"
        ).glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            step = (
                data.get("issues", {}).get("smart_zones_need_naming", {})
                .get("fix_flow", {}).get("step", {}).get("init")
            )
            if not step or "description" not in step:
                continue
            assert "{robot}" in step["description"], path.name

    def test_the_flow_passes_that_placeholder(self) -> None:
        """A placeholder in the text and not in the call renders as the
        literal `{robot}`."""
        import inspect

        from custom_components.roomba_plus import repairs

        assert '"robot"' in inspect.getsource(repairs)


class TestTheZoneFormIsRecognisableAsAForm:
    """A tester opened it and wrote "I haven't the foggiest idea what to
    do here". His screenshot explains why better than the sentence does:
    a borderless grey box holding `2=`, `20=`, `21=` reads as a result
    list, and the format hint sat below it, off screen.

    A labelled, empty field per zone cannot be read as output. It also
    removes the `id=Name` format, and with it the parser, the "No valid
    entries found" error, and every way to write it wrong.
    """

    @staticmethod
    def _parse(user_input):
        """The extraction the flow now performs."""
        return {
            key[len("Zone "):]: str(value).strip()
            for key, value in user_input.items()
            if key.startswith("Zone ") and str(value).strip()
        }

    def test_naming_two_of_six_gives_two(self) -> None:
        """Leaving four blank is a normal answer, not an error — under
        the old format it meant deleting four lines."""
        assert self._parse({
            "Zone 21": "Corridor",
            "Zone 22": "Kitchen",
        }) == {"21": "Corridor", "22": "Kitchen"}

    def test_whitespace_is_not_a_name(self) -> None:
        assert self._parse({"Zone 2": "   "}) == {}

    def test_the_field_key_reads_as_a_label(self) -> None:
        """Labels come from `step.data`, keyed by field name, and these
        names are built from zone ids at runtime — so no translation can
        exist and Home Assistant shows the key. The key is written to be
        shown."""
        import inspect

        from custom_components.roomba_plus import repairs

        assert 'f"Zone {rid}"' in inspect.getsource(repairs)

    def test_many_zones_fall_back_to_one_box(self) -> None:
        """Thirty labelled fields is a worse form than one box."""
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(repairs)

        assert "_MAX_ZONE_FIELDS" in source
        assert "multiline=True" in source

    def test_the_card_title_names_the_robot(self) -> None:
        """Two robots produced two cards with the same generic title,
        and opening one was the only way to tell them apart."""
        import json
        import pathlib

        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )

        assert "{robot}" in data["issues"]["smart_zones_need_naming"]["title"]

    def test_the_error_says_what_to_do(self) -> None:
        """"No valid entries found" names a failure; it does not say
        that a name goes next to a zone."""
        import json
        import pathlib

        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )
        text = (
            data["issues"]["smart_zones_need_naming"]
            ["fix_flow"]["error"]["no_valid_entries"]
        )

        assert "type a name" in text.lower()


# ── formerly tests/test_coverage_repairs.py ─────────────────────────────────────
#
# repairs.py, the zone-naming repair flow — quality scale, test-coverage.
#
# What a user sees after "smart zones need naming": one field per zone, or a
# multi-line `3=Kitchen` box when there are many. Names are saved with the
# map they belong to; with no map to attach them to, the user is told
# instead of names being saved into nowhere.

def _flow(hass, *, options=None, state=None):
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"}, options=options or {})
    entry.add_to_hass(hass)
    roomba = MagicMock()
    roomba.master_state = {"state": {"reported": state or {}}}
    entry.runtime_data = SimpleNamespace(roomba=roomba)
    f = rp.SmartZoneNamingRepairFlow(entry)
    f.hass = hass
    f.flow_id = "f1"
    f.handler = DOMAIN
    f.issue_id = "smart_zones_need_naming"
    return f, entry


_LAST = {"lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "3"}]}}


def _issue(hass, issue_id):
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


class TestNamingFlowShape:

    @pytest.mark.asyncio
    async def test_no_entry_just_closes(self, hass):
        f = rp.SmartZoneNamingRepairFlow(None)
        f.hass = hass
        assert (await f.async_step_init())["type"] == "create_entry"

    @pytest.mark.asyncio
    async def test_nothing_left_to_name_closes(self, hass):
        f, _e = _flow(hass, options={"discovered_zone_ids": ["3", "5"],
                                     "smart_zone_labels": {"3": "Kitchen"}, CONF_SMART_ZONE_HIDDEN: ["5"]})
        assert (await f.async_step_init())["type"] == "create_entry"

    @pytest.mark.asyncio
    async def test_a_few_zones_get_a_field_each(self, hass):
        f, _e = _flow(hass, options={"discovered_zone_ids": ["3", "5"]})
        result = await f.async_step_init()
        assert result["type"] == "form"
        keys = {str(k) for k in result["data_schema"].schema}
        assert keys == {"Zone 3", "Zone 5"}

    @pytest.mark.asyncio
    async def test_each_field_shows_its_zone_id(self, hass):
        """4.2.15, a tester: Home Assistant shows no label for a field whose
        key has no translation, so six boxes appeared with nothing to say
        which zone each was. The id is drawn inside the field."""
        f, _e = _flow(hass, options={"discovered_zone_ids": ["20", "9"]})
        result = await f.async_step_init()
        prefixes = {
            str(k): v.config.get("prefix")
            for k, v in result["data_schema"].schema.items()
        }
        assert prefixes == {"Zone 20": "20:", "Zone 9": "9:"}

    def test_the_text_no_longer_sends_them_to_a_map_they_cannot_have(self):
        """The notice is raised only for robots without an iRobot account,
        and the rooms map draws only what the account provides -- so the
        pointer to it led to a black image every time (a tester)."""
        import json
        import pathlib

        for path in pathlib.Path("custom_components/roomba_plus/translations").glob("*.json"):
            text = json.loads(path.read_text(encoding="utf-8"))["issues"][
                "smart_zones_need_naming"]["fix_flow"]["step"]["init"]["description"]
            assert "rooms_map" not in text, path.name
            assert "id=" not in text, path.name
            assert "last_command_summary" in text, path.name

    @pytest.mark.asyncio
    async def test_many_zones_get_one_text_box(self, hass):
        ids = [str(i) for i in range(rp._MAX_ZONE_FIELDS + 1)]
        f, _e = _flow(hass, options={"discovered_zone_ids": ids})
        result = await f.async_step_init()
        assert {str(k) for k in result["data_schema"].schema} == {"zones"}

    @pytest.mark.asyncio
    async def test_with_nothing_stored_the_live_state_supplies_the_zones(self, hass):
        state = {"cleanSchedule2": [{"cmd": {"regions": [{"region_id": "7"}]}}], **_LAST}
        f, _e = _flow(hass, state=state)
        result = await f.async_step_init()
        assert {str(k) for k in result["data_schema"].schema} == {"Zone 3", "Zone 7"}


class TestNamingFlowSave:

    @pytest.mark.asyncio
    async def test_per_zone_fields_are_saved_with_their_map(self, hass):
        f, entry = _flow(hass, options={"discovered_zone_ids": ["3", "5"]}, state=_LAST)
        result = await f.async_step_init({"Zone 3": " Kitchen ", "Zone 5": ""})
        assert result["type"] == "create_entry"
        assert entry.options["smart_zone_labels"] == {"3": "Kitchen"}
        assert entry.options["smart_zone_data"]["3"] == {"name": "Kitchen", "pmap_id": "p1"}

    @pytest.mark.parametrize("text", ["3=Kitchen, 5=Hall", "3=Kitchen\n5=Hall\nnonsense\n9=Unknown"])
    @pytest.mark.asyncio
    async def test_the_text_box_takes_commas_or_lines(self, hass, text):
        ids = ["3", "5"] + [str(i) for i in range(100, 100 + rp._MAX_ZONE_FIELDS)]
        f, entry = _flow(hass, options={"discovered_zone_ids": ids}, state=_LAST)
        await f.async_step_init({"zones": text})
        assert entry.options["smart_zone_labels"] == {"3": "Kitchen", "5": "Hall"}

    @pytest.mark.asyncio
    async def test_nothing_usable_is_an_error_on_the_form(self, hass):
        f, entry = _flow(hass, options={"discovered_zone_ids": ["3"]}, state=_LAST)
        result = await f.async_step_init({"Zone 3": ""})
        assert result["type"] == "form" and result["errors"] == {"zones": "no_valid_entries"}
        assert "smart_zone_labels" not in entry.options

    @pytest.mark.asyncio
    async def test_no_map_to_attach_the_names_to_is_said(self, hass):
        """Saving names without a map id would store names nothing can use."""
        f, entry = _flow(hass, options={"discovered_zone_ids": ["3"]}, state={})
        result = await f.async_step_init({"Zone 3": "Kitchen"})
        assert result["errors"] == {"zones": "pmap_not_resolved"}
        assert "smart_zone_labels" not in entry.options


class TestFixFlowRouting:

    @pytest.mark.asyncio
    async def test_a_naming_issue_opens_the_naming_flow_for_its_entry(self, hass):
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
        entry.add_to_hass(hass)
        flow = await rp.async_create_fix_flow(hass, f"smart_zones_need_naming_{entry.entry_id}", None)
        assert isinstance(flow, rp.SmartZoneNamingRepairFlow) and flow._config_entry is entry

    @pytest.mark.parametrize("issue_id", ["smart_zones_need_naming_gone", "smart_zones_need_naming"])
    @pytest.mark.asyncio
    async def test_an_old_or_unknown_naming_issue_falls_back_to_the_first_entry(self, hass, issue_id):
        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"})
        entry.add_to_hass(hass)
        flow = await rp.async_create_fix_flow(hass, issue_id, None)
        assert flow._config_entry is entry

    @pytest.mark.asyncio
    async def test_any_other_issue_is_a_confirmation(self, hass):
        flow = await rp.async_create_fix_flow(hass, "something_else", None)
        assert isinstance(flow, rp.ConfirmRepairFlow)
        flow.hass = hass
        assert (await flow.async_step_init())["type"] == "form"
        assert (await flow.async_step_init({}))["type"] == "create_entry"


class TestNewRoomsNotice:
    """"New rooms detected" on a robot without a map of its own: its
    button names them. It opened a bare confirmation that closed the
    notice and named nothing."""

    async def _flow(self, hass, *rooms):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        store = RoomSegStore()
        store.rooms = {r: SegRoom(id=r) for r in rooms}
        entry = MockConfigEntry(domain=DOMAIN, title="Upstairs", data={"blid": "B"})
        entry.add_to_hass(hass)
        entry.runtime_data = SimpleNamespace(room_seg_store=store)
        flow = await rp.async_create_fix_flow(hass, f"zones_need_naming_{entry.entry_id}", None)
        flow.hass = hass
        return flow, store

    @pytest.mark.asyncio
    async def test_it_shows_the_map_and_saves_the_names(self, hass, hass_storage):
        flow, store = await self._flow(hass, "room_1", "room_4")
        with patch(
            "custom_components.roomba_plus.naming_map.naming_map_markdown",
            return_value="![map](/x)",
        ):
            form = await flow.async_step_init()
        assert form["type"] == "form"
        assert {str(k) for k in form["data_schema"].schema} == {"Area 1", "Area 4"}
        assert form["description_placeholders"] == {
            "map": "![map](/x)", "robot": "Upstairs", "zone_ids": "1, 4",
        }
        done = await flow.async_step_init({"Area 1": " Kitchen ", "Area 4": ""})
        await hass.async_block_till_done()
        assert done["type"] == "create_entry"
        assert store.rooms["room_1"].name == "Kitchen"
        assert [r.id for r in store.unconfirmed_rooms] == ["room_4"]
        assert "Kitchen" in str(hass_storage)

    @pytest.mark.asyncio
    async def test_without_a_map_the_notice_stays(self, hass):
        """An abort does not remove the issue; Home Assistant removes it
        only when the flow finishes."""
        flow, _store = await self._flow(hass, "room_1")
        result = await flow.async_step_init()
        assert (result["type"], result["reason"]) == ("abort", "naming_needs_map")

    @pytest.mark.asyncio
    async def test_a_robot_that_is_not_loaded_keeps_the_notice(self, hass):
        flow, _store = await self._flow(hass, "room_1")
        flow._config_entry.runtime_data = None
        assert (await flow.async_step_init())["type"] == "abort"

    @pytest.mark.asyncio
    async def test_named_meanwhile_or_robot_removed_closes_it(self, hass):
        flow, _store = await self._flow(hass)
        assert (await flow.async_step_init())["type"] == "create_entry"
        gone = await rp.async_create_fix_flow(hass, "zones_need_naming_gone", None)
        assert (await gone.async_step_init())["type"] == "create_entry"


class TestCounterReset:
    """The robot's runtime counter below a stored baseline means the robot
    was reset or its board replaced; the maintenance baselines are wrong."""

    @pytest.mark.asyncio
    async def test_a_reset_counter_names_the_robot_and_the_affected_parts(self, hass):
        entry = MockConfigEntry(domain=DOMAIN, title="Upstairs")
        store = SimpleNamespace(filter_reset_hr=500, brush_reset_hr=100, battery_reset_hr=900)
        await rp.async_check_bbrun_reset(hass, entry, store, 300)
        issue = _issue(hass, f"maintenance_baselines_reset_{entry.entry_id}")
        assert issue is not None
        assert issue.translation_placeholders["name"] == "Upstairs"
        assert "filter" in issue.translation_placeholders["parts"]
        assert "brush" not in issue.translation_placeholders["parts"]

    @pytest.mark.asyncio
    async def test_a_consistent_counter_clears_the_issue(self, hass):
        entry = MockConfigEntry(domain=DOMAIN, title="Upstairs")
        store = SimpleNamespace(filter_reset_hr=500, brush_reset_hr=500, battery_reset_hr=500)
        await rp.async_check_bbrun_reset(hass, entry, store, 300)
        await rp.async_check_bbrun_reset(hass, entry, store, 900)
        assert _issue(hass, f"maintenance_baselines_reset_{entry.entry_id}") is None

    @pytest.mark.asyncio
    async def test_a_second_robot_does_not_clear_the_first_robots_issue(self, hass):
        """4.6.12: one id for every robot, so the robot whose counter was
        fine cleared the issue of the one whose counter was reset."""
        reset = MockConfigEntry(domain=DOMAIN, title="Upstairs")
        fine = MockConfigEntry(domain=DOMAIN, title="Downstairs")
        store = SimpleNamespace(filter_reset_hr=500, brush_reset_hr=500, battery_reset_hr=500)
        await rp.async_check_bbrun_reset(hass, reset, store, 300)
        await rp.async_check_bbrun_reset(hass, fine, store, 900)
        assert _issue(hass, f"maintenance_baselines_reset_{reset.entry_id}") is not None


class TestObservedZones:

    def _entry(self, *, centroids, stuck, cloud=True, grid=True, entry_id="e1", title="Upstairs"):
        data = SimpleNamespace(
            cloud_coordinator=SimpleNamespace(observed_zone_centroids=centroids) if cloud else None,
            grid_store=SimpleNamespace(stuck_event_count=stuck) if grid else None)
        return SimpleNamespace(runtime_data=data, entry_id=entry_id, title=title)

    @pytest.mark.asyncio
    async def test_zones_the_robot_avoids_are_suggested_until_it_gets_stuck_there(self, hass):
        await rp.async_check_observed_zones(hass, self._entry(centroids=[{"x": 1}], stuck=0))
        issue = _issue(hass, "observed_zones_detected_e1")
        assert issue is not None
        assert issue.translation_placeholders["name"] == "Upstairs"
        await rp.async_check_observed_zones(hass, self._entry(centroids=[{"x": 1}], stuck=2))
        assert _issue(hass, "observed_zones_detected_e1") is None

    @pytest.mark.asyncio
    async def test_a_second_robot_does_not_clear_the_first_robots_issue(self, hass):
        await rp.async_check_observed_zones(hass, self._entry(centroids=[{"x": 1}], stuck=0))
        await rp.async_check_observed_zones(
            hass, self._entry(centroids=[{"x": 1}], stuck=2, entry_id="e2", title="Downstairs")
        )
        assert _issue(hass, "observed_zones_detected_e1") is not None

    @pytest.mark.parametrize("kw", [{"cloud": False}, {"centroids": []}, {"grid": False}])
    @pytest.mark.asyncio
    async def test_without_the_inputs_nothing_is_raised(self, hass, kw):
        args = {"centroids": [{"x": 1}], "stuck": 0, **kw}
        await rp.async_check_observed_zones(hass, self._entry(**args))
        assert _issue(hass, "observed_zones_detected_e1") is None


class TestMaintenanceRepairFlow:
    """4.5.0, D1 and D2: one choice, then the tracker does it."""

    def _setup(self, hass, issue_id_part, data, *, can_clean=True, clean_item=True):
        from unittest.mock import AsyncMock

        entry = MockConfigEntry(domain=DOMAIN, title="Robo")
        entry.add_to_hass(hass)
        tracker = MagicMock()
        tracker.item.side_effect = lambda item_id: (
            None if item_id.startswith("clean.") and not clean_item else SimpleNamespace(id=item_id)
        )
        tracker.can_mark_cleaned.return_value = can_clean
        for name in ("async_done", "async_snooze", "async_never_repair", "async_close_error_issue"):
            setattr(tracker, name, AsyncMock())
        entry.runtime_data = SimpleNamespace(maintenance=tracker)
        issue_id = f"{issue_id_part}{entry.entry_id}_x"
        ir.async_create_issue(
            hass, DOMAIN, issue_id, is_fixable=True, severity=ir.IssueSeverity.WARNING,
            translation_key="maintenance_part_overdue",
            translation_placeholders={"name": "Robo", "part": "Replace the filter", "guide": "g"},
        )
        return entry, tracker, issue_id

    async def _flow(self, hass, issue_id, data):
        flow = await rp.async_create_fix_flow(hass, issue_id, data)
        flow.hass = hass
        return flow

    async def test_an_overdue_part_offers_four_answers(self, hass):
        entry, tracker, issue_id = self._setup(hass, "maintenance_overdue_", {})
        data = {"entry_id": entry.entry_id, "item_id": "replace.filter"}
        flow = await self._flow(hass, issue_id, data)
        assert isinstance(flow, rp.MaintenanceRepairFlow)
        form = await flow.async_step_init()
        assert form["step_id"] == "init"
        assert form["description_placeholders"]["part"] == "Replace the filter"
        options = form["data_schema"].schema["choice"].config["options"]
        assert options == ["replaced", "cleaned", "snooze", "never"]

        tracker.can_mark_cleaned.return_value = False
        form = await flow.async_step_init()
        assert form["data_schema"].schema["choice"].config["options"] == [
            "replaced", "snooze", "never",
        ]

    @pytest.mark.parametrize("choice,calls", [
        ("replaced", [("async_done", ("replace.filter", "replace"))]),
        ("cleaned", [("async_done", ("replace.filter", "clean")),
                     ("async_snooze", ("replace.filter", 7))]),
        ("snooze", [("async_snooze", ("replace.filter", 7))]),
        ("never", [("async_never_repair", ("replace.filter",))]),
    ])
    async def test_each_answer(self, hass, choice, calls):
        entry, tracker, issue_id = self._setup(hass, "maintenance_overdue_", {})
        flow = await self._flow(hass, issue_id, {"entry_id": entry.entry_id, "item_id": "replace.filter"})
        result = await flow.async_step_init({"choice": choice})
        assert result["type"] == "create_entry"
        for name, args in calls:
            assert getattr(tracker, name).await_args.args == args

    async def test_a_failed_reset_is_shown_not_swallowed(self, hass):
        from homeassistant.exceptions import HomeAssistantError

        entry, tracker, issue_id = self._setup(hass, "maintenance_overdue_", {})
        tracker.async_done.side_effect = HomeAssistantError("iRobot said no")
        flow = await self._flow(hass, issue_id, {"entry_id": entry.entry_id, "item_id": "replace.filter"})
        result = await flow.async_step_init({"choice": "replaced"})
        assert result["type"] == "form"
        assert result["errors"] == {"base": "maintenance_done_failed"}
        assert result["description_placeholders"]["error"] == "iRobot said no"

    @pytest.mark.parametrize("clean_item,done", [(True, True), (False, False)])
    async def test_an_error_issue_cleaned_or_closed(self, hass, clean_item, done):
        entry, tracker, issue_id = self._setup(
            hass, "maintenance_error_care_", {}, clean_item=clean_item,
        )
        flow = await self._flow(hass, issue_id, {"entry_id": entry.entry_id, "task": "filter"})
        form = await flow.async_step_init()
        assert form["data_schema"].schema["choice"].config["options"] == ["cleaned", "close"]
        await flow.async_step_init({"choice": "cleaned"})
        assert tracker.async_done.await_count == (1 if done else 0)
        assert tracker.async_close_error_issue.await_count == (0 if done else 1)
        await flow.async_step_init({"choice": "close"})
        tracker.async_close_error_issue.assert_awaited_with("filter")

    async def test_the_form_shows_the_whole_guide_and_the_interval(self, hass):
        """Concept D: the form carries the guide -- drawing, why, how, what
        not to do -- and an overdue part's interval with its source."""
        from custom_components.roomba_plus import care_guides as cg
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        texts, schemata = cg._read_files()
        hass.data[cg._DATA_KEY] = cg.CareGuides(b"k" * 32, texts, schemata)
        entry, tracker, issue_id = self._setup(hass, "maintenance_overdue_", {})
        tracker.item.side_effect = lambda item_id: MaintenanceItem(
            "replace.filter", "replace", "filter", interval=52.0, interval_unit="hours",
            interval_source="profile", guide_id="replace_filter",
        )
        flow = await self._flow(hass, issue_id, {"entry_id": entry.entry_id, "item_id": "replace.filter"})
        placeholders = (await flow.async_step_init())["description_placeholders"]
        assert placeholders["interval"] == "Interval 52 hours, from the series profile"
        guide = placeholders["guide"]
        assert guide.startswith("![Replace the filter](/api/roomba_plus/care/")
        assert "schema.svg?" in guide and "**How to**" in guide and "**Note**" in guide

    @pytest.mark.parametrize("code,reason,cause", [
        ("14", "", "The robot reports error 14."), ("", "bin_full", "The bin is full."),
    ])
    async def test_the_error_form_names_the_cause(self, hass, code, reason, cause):
        entry, tracker, issue_id = self._setup(hass, "maintenance_error_care_", {})
        ir.async_create_issue(
            hass, DOMAIN, issue_id, is_fixable=True, severity=ir.IssueSeverity.WARNING,
            translation_key="maintenance_error_care",
            translation_placeholders={"name": "Robo", "task": "t", "guide": "g",
                                      "code": code, "reason": reason},
        )
        flow = await self._flow(hass, issue_id, {"entry_id": entry.entry_id, "task": "bin"})
        assert (await flow.async_step_init())["description_placeholders"]["cause"] == cause

    async def test_a_robot_that_is_gone_just_closes(self, hass):
        flow = await self._flow(hass, "maintenance_overdue_gone_x", {"entry_id": "gone"})
        assert (await flow.async_step_init())["type"] == "create_entry"

    async def test_the_issue_links_the_guide_and_leaves_other_robots_alone(self, hass):
        from custom_components.roomba_plus.care_guides import _DATA_KEY, CareGuides
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        hass.data[_DATA_KEY] = CareGuides(
            b"k" * 32, {"en": {"replace_filter": {"title": "Replace the filter"}}}, {},
        )
        mine = MockConfigEntry(domain=DOMAIN, title="Robo")
        mine.add_to_hass(hass)
        other = f"maintenance_overdue_{'O' * 26}_replace.filter"
        ir.async_create_issue(hass, DOMAIN, other, is_fixable=True,
                              severity=ir.IssueSeverity.WARNING, translation_key="x")
        item = MaintenanceItem("replace.filter", "replace", "filter", guide_id="replace_filter")
        rp.async_sync_maintenance_issues(hass, mine, [item], ("bin", 14))
        issue = _issue(hass, f"maintenance_overdue_{mine.entry_id}_replace.filter")
        # HTML with a target: the repairs dialog renders Markdown, and a
        # Markdown link to the own host went to the overview.
        assert issue.translation_placeholders["guide"].endswith('" target="_blank">Replace the filter</a>')
        assert issue.translation_placeholders["guide"].startswith(
            f'<a href="/api/roomba_plus/care/{mine.entry_id}/replace_filter?'
        )
        error = _issue(hass, f"maintenance_error_care_{mine.entry_id}_bin")
        assert error.translation_placeholders["code"] == "14"
        assert error.translation_placeholders["task"] == "clean_bin", "no text: the key"
        assert error.learn_more_url is None, "no catalogue, no link"
        rp.async_sync_maintenance_issues(hass, mine, [], None)
        assert _issue(hass, f"maintenance_overdue_{mine.entry_id}_replace.filter") is None
        assert _issue(hass, other) is not None

    async def test_learn_more_is_irobots_article_for_the_code(self, hass):
        """4.5.0b2: our guide says how to clean the part, iRobot's article
        (from the help catalogue, for the robot's model) what the error
        means. A refusal reason has no code and no article."""
        from types import SimpleNamespace

        mine = MockConfigEntry(domain=DOMAIN, title="Robo")
        mine.add_to_hass(hass)
        mine.runtime_data = SimpleNamespace(
            prime_robot=None, help_catalogue={"error14": "https://help.example/8966.html"},
        )
        rp.async_sync_maintenance_issues(hass, mine, [], ("bin", 14))
        issue = _issue(hass, f"maintenance_error_care_{mine.entry_id}_bin")
        assert issue.learn_more_url == "https://help.example/8966.html"
        rp.async_sync_maintenance_issues(hass, mine, [], ("bin", "bin_full"))
        assert _issue(hass, f"maintenance_error_care_{mine.entry_id}_bin").learn_more_url is None


class TestTheExceptionsBlueprint:
    """blueprints/automation/roomba_plus_exceptions.yaml, rewritten in
    4.5.0: the v2.1 version listened for a `repairs` event, issues and an
    attribute that no longer exist, and did not load with the skips
    sensor left empty. Run here in Home Assistant on the events the
    detectors in this module fire."""

    async def _automation(self, hass, **extra_input):
        import shutil
        from pathlib import Path

        from homeassistant.helpers import entity_registry as er
        from homeassistant.setup import async_setup_component
        from pytest_homeassistant_custom_component.common import async_mock_service

        entry = MockConfigEntry(domain=DOMAIN, title="Robo")
        entry.add_to_hass(hass)
        er.async_get(hass).async_get_or_create(
            "vacuum", DOMAIN, "robo", config_entry=entry, suggested_object_id="robo",
        )
        hass.states.async_set("vacuum.robo", "docked", {"friendly_name": "Robo"})
        source = Path(__file__).parent.parent / "blueprints" / "automation" / "roomba_plus_exceptions.yaml"
        target = Path(hass.config.path("blueprints", "automation", "roomba_plus", source.name))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)
        sent = async_mock_service(hass, "notify", "phone")
        assert await async_setup_component(hass, "automation", {"automation": {
            "use_blueprint": {"path": f"roomba_plus/{source.name}", "input": {
                "vacuum_entity": "vacuum.robo",
                "notify_action": [{"action": "notify.phone", "data": {
                    "title": "{{ notification_title }}",
                    "message": "{{ notification_message }}",
                }}],
                **extra_input,
            }},
        }})
        await hass.async_block_till_done()
        return entry, sent

    async def test_a_mission_ending_badly_and_only_that(self, hass):
        entry, sent = await self._automation(hass)
        for result in ("completed", "stuck", "cancelled", "error"):
            hass.bus.async_fire("roomba_plus_mission_completed", {
                "entry_id": entry.entry_id, "result": result, "anomaly_reason": None,
            })
        hass.bus.async_fire("roomba_plus_mission_completed",
                            {"entry_id": "other", "result": "error"})
        await hass.async_block_till_done()
        assert [(c.data["title"], c.data["message"]) for c in sent] == [
            ("Robo", "The mission got stuck."),
            ("Robo", "The mission ended in an error."),
        ]

    async def test_the_detectors_events(self, hass):
        entry, sent = await self._automation(hass)
        bus = hass.bus
        bus.async_fire("roomba_plus_error_recurrence", {
            "entry_id": entry.entry_id, "error_code": 2, "label": "Brushes",
            "count": 4, "room": "Kitchen", "action": "Clean the brushes.",
        })
        bus.async_fire("roomba_plus_stuck_pattern", {
            "entry_id": entry.entry_id, "room": "Hall", "time": "Mondays around 10:00",
        })
        bus.async_fire("roomba_plus_mission_anomaly", {"entry_id": entry.entry_id, "count": 2})
        bus.async_fire("roomba_plus_mission_reassessed", {
            "entry_id": entry.entry_id, "anomaly_reason": "dirt_spike",
            "recommended_action": "Check for a spill.",
        })
        bus.async_fire("roomba_plus_cancellation_recurrence", {
            "entry_id": entry.entry_id, "count": 5, "by_user_count": 4,
        })
        await hass.async_block_till_done()
        assert [c.data["message"] for c in sent] == [
            "Error 2 (Brushes) 4 times, in Kitchen. Clean the brushes.",
            "Stuck again and again in Hall, Mondays around 10:00.",
            "2 anomalous missions in a row. The mission history says why.",
            "The last mission was unusual by iRobot's numbers. Check for a spill.",
        ], "cancellations are off by default"

    async def test_skips_in_a_row_from_the_sensor(self, hass):
        _entry, sent = await self._automation(
            hass, skips_sensor="sensor.robo_skips", skips_threshold=3,
        )
        hass.states.async_set("sensor.robo_skips", "2")
        await hass.async_block_till_done()
        hass.states.async_set("sensor.robo_skips", "3")
        await hass.async_block_till_done()
        assert [c.data["message"] for c in sent] == [
            "3 scheduled cleans skipped in a row. Check the blocking sensors "
            "and the presence planning.",
        ]


class TestClassicRobotOnTheCloud:
    """A Classic robot set up over the cloud (#265): advice while it
    works, the reason it looks frozen when the cloud refuses its status."""

    def _entry(self):
        entry = MagicMock()
        entry.entry_id = "entry1"
        entry.title = "Main"
        return entry

    def test_advice_then_refusal_then_gone(self):
        from custom_components.roomba_plus import repairs

        hass = MagicMock()
        entry = self._entry()
        with patch.object(repairs.ir, "async_create_issue") as create, patch.object(
            repairs.ir, "async_delete_issue"
        ) as delete:
            repairs.async_note_classic_on_cloud(hass, entry)
            repairs.async_note_classic_on_cloud(hass, entry, refused=True)
            repairs.async_clear_classic_on_cloud(hass, "entry1")

        advice, refused = create.call_args_list
        # One issue per entry, its text and weight replaced in place.
        assert advice.args[2] == refused.args[2] == "classic_robot_on_cloud_entry1"
        assert advice.kwargs["translation_key"] == "classic_robot_on_cloud"
        assert advice.kwargs["severity"] == repairs.ir.IssueSeverity.WARNING
        assert refused.kwargs["translation_key"] == "classic_robot_cloud_refused"
        assert refused.kwargs["severity"] == repairs.ir.IssueSeverity.ERROR
        assert refused.kwargs["translation_placeholders"] == {"name": "Main"}
        delete.assert_called_once_with(hass, repairs.DOMAIN, "classic_robot_on_cloud_entry1")


class TestEveryRobotIssueNamesTheRobot:
    """With several robots a title like "Dock contact health issue
    detected" says nothing about which one (@lloydbayley, 4.6.12). Every
    issue about one robot starts its title with the robot's name, in
    every language."""

    ROBOT_ISSUES = (
        "battery_contact_suspect", "classic_robot_cloud_refused",
        "classic_robot_on_cloud", "dock_contact_health", "layout_change_detected",
        "maintenance_baselines_reset", "maintenance_error_care",
        "maintenance_part_overdue", "map_retrain_stuck", "mqtt_watchdog",
        "mqtt_watchdog_cloud_connected", "mqtt_watchdog_cloud_disconnected",
        "mqtt_watchdog_cloud_unknown", "observed_zones_detected", "zones_need_naming",
    )

    @pytest.mark.parametrize(
        "path",
        ["strings.json", *(f"translations/{lang}.json" for lang in
                           ("en", "de", "fr", "es", "it", "nl", "pl", "pt"))],
    )
    def test_the_title_starts_with_the_name(self, path):
        import json
        import pathlib

        issues = json.loads(
            pathlib.Path("custom_components/roomba_plus", path).read_text(encoding="utf-8")
        )["issues"]
        unnamed = [k for k in self.ROBOT_ISSUES if not issues[k]["title"].startswith("{name}")]
        assert not unnamed

    @pytest.mark.parametrize(
        "lang", ("en", "de", "fr", "es", "it", "nl", "pl", "pt"),
    )
    def test_the_dock_advice_is_a_slightly_damp_cloth_in_the_language(self, lang):
        """iRobot and our care guides say slightly damp, and five
        languages showed this text in English."""
        import json
        import pathlib

        text = json.loads(
            pathlib.Path(f"custom_components/roomba_plus/translations/{lang}.json")
            .read_text(encoding="utf-8")
        )["issues"]["dock_contact_health"]["description"]
        damp = {"en": "slightly damp", "de": "leicht feuchten", "fr": "légèrement humide",
                "es": "ligeramente húmedo", "it": "leggermente umido",
                "nl": "licht vochtige", "pl": "lekko wilgotną", "pt": "ligeiramente húmido"}
        assert damp[lang] in text
        assert "**{name}**" in text

    def test_the_rooms_notice_has_the_step_its_flow_shows(self):
        """`zones_need_naming` opens the generic confirm flow, whose step
        is `init`; the text sat under `zones` and the dialog showed none."""
        import json
        import pathlib

        for lang in ("en", "de", "fr", "es", "it", "nl", "pl", "pt"):
            issues = json.loads(
                pathlib.Path(f"custom_components/roomba_plus/translations/{lang}.json")
                .read_text(encoding="utf-8")
            )["issues"]
            assert set(issues["zones_need_naming"]["fix_flow"]["step"]) == {"init"}, lang


class TestDockHealthLooksAtWhatIsRisingNow:
    """@kiwizznz, i7+ (lewis 22.52.10, Clean Base): the issue came back at
    every dock with the same numbers -- 17 chatters, 48 knockoffs -- and
    wiping the contacts as it advised could not clear it. The counters are
    lifetime totals: 48 knockoffs in some 860 missions is history, not a
    dock problem today. Since 4.7.0b3 the thresholds apply to the increase
    over the last 30 days."""

    LIFETIME = {"nChatters": 17, "nKnockoffs": 48, "nAborts": 0}

    @staticmethod
    def _at(day: int):
        from datetime import datetime, timedelta, timezone

        return datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc) + timedelta(days=day)

    async def _dock(self, hass, entry, day: int, **counts):
        entry.runtime_data.roomba_reported_state.return_value = {
            "bbchg": dict(self.LIFETIME, **counts),
        }
        with patch("custom_components.roomba_plus.repairs.dt_util.now",
                   return_value=self._at(day)):
            await async_check_dock_health(hass, entry)

    @pytest.mark.asyncio
    async def test_high_lifetime_counts_that_do_not_move_raise_nothing(self):
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            for day in (0, 1, 2, 5):
                await self._dock(hass, entry, day)
        mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_knockoffs_rising_within_a_month_raise_it_with_both_numbers(self):
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await self._dock(hass, entry, 0)
            await self._dock(hass, entry, 10, nKnockoffs=55)
            mock_ir.async_create_issue.assert_not_called()
            await self._dock(hass, entry, 20, nKnockoffs=60)
        placeholders = mock_ir.async_create_issue.call_args.kwargs["translation_placeholders"]
        assert (placeholders["knockoffs"], placeholders["knockoffs_total"], placeholders["days"]) \
            == ("12", "60", "20")

    @pytest.mark.asyncio
    async def test_it_resolves_once_the_rise_is_older_than_the_window(self):
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await self._dock(hass, entry, 0)
            await self._dock(hass, entry, 1, nKnockoffs=60)
            assert mock_ir.async_create_issue.call_count == 1
            await self._dock(hass, entry, 40, nKnockoffs=60)
            await self._dock(hass, entry, 41, nKnockoffs=60)
        assert mock_ir.async_create_issue.call_count == 1
        mock_ir.async_delete_issue.assert_called()

    @pytest.mark.asyncio
    async def test_marking_the_contacts_cleaned_starts_the_count_again(self):
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        store = entry.runtime_data.maintenance_store
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await self._dock(hass, entry, 0)
            await self._dock(hass, entry, 1, nKnockoffs=60)
            assert mock_ir.async_create_issue.call_count == 1
            store.contact_cleaned_at = self._at(2).isoformat()
            await self._dock(hass, entry, 3, nKnockoffs=60)
        assert mock_ir.async_create_issue.call_count == 1
        assert mock_ir.async_delete_issue.call_count >= 2

    @pytest.mark.asyncio
    async def test_a_counter_that_went_down_starts_the_count_again(self):
        """A robot reset to factory settings counts from zero."""
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        with patch("custom_components.roomba_plus.repairs.ir") as mock_ir:
            await self._dock(hass, entry, 0)
            await self._dock(hass, entry, 1, nChatters=0, nKnockoffs=0)
            await self._dock(hass, entry, 2, nChatters=0, nKnockoffs=5)
        mock_ir.async_create_issue.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_history_is_kept_once_a_day_and_saved(self):
        entry = _make_config_entry(self.LIFETIME)
        hass = MagicMock()
        store = entry.runtime_data.maintenance_store
        with patch("custom_components.roomba_plus.repairs.ir"):
            await self._dock(hass, entry, 0)
            await self._dock(hass, entry, 0, nKnockoffs=49)
            await self._dock(hass, entry, 1, nKnockoffs=50)
        assert [s["counts"]["nKnockoffs"] for s in store.dock_counter_history] == [48, 50]
        assert store.async_save.await_count == 2


class TestEventsStayFiredOverARestart:
    """@liblit: the latch of the once-per-occurrence events lived in memory
    only. The stuck pattern rests on stuck history that does not age, so
    after every restart the next cloud refresh fired the same pattern
    again: nine times in twelve days, same payload, robot docked."""

    @pytest.fixture(autouse=True)
    def _files(self, monkeypatch):
        import custom_components.roomba_plus.repairs as repairs_mod

        files: dict[str, dict] = {}
        pending: dict[str, object] = {}

        class _Store:
            def __init__(self, _hass, _version, key):
                self.key = key

            async def async_load(self):
                return files.get(self.key)

            def async_delay_save(self, data_func, _delay):
                pending[self.key] = data_func

            async def async_save(self, data):
                pending.pop(self.key, None)
                files[self.key] = data

        monkeypatch.setattr(repairs_mod, "Store", _Store)
        self.files = files
        self.pending = pending
        self.repairs = repairs_mod

    def _settle(self):
        """The delayed write lands."""
        for key, data_func in list(self.pending.items()):
            self.files[key] = data_func()
        self.pending.clear()

    async def _restart(self, entry):
        """Memory gone, files kept: what a Home Assistant restart leaves."""
        self._settle()
        for key in [k for k in self.repairs._event_armed if k.startswith(entry.entry_id)]:
            del self.repairs._event_armed[key]
        await self.repairs.async_load_event_latches(MagicMock(), entry.entry_id)

    def _entry(self, patterns):
        gs = MagicMock()
        gs.stuck_pattern_details.return_value = {
            cell: {"slot": slot, "count": 9, "last_day": 20_000}
            for cell, slot in (patterns or {}).items()
        }
        entry = MagicMock()
        entry.entry_id = f"test_entry_{uuid.uuid4().hex}"
        entry.title = "Test Robot"
        entry.runtime_data.grid_store = gs
        entry.runtime_data.umf_aligner = None
        return entry

    @pytest.mark.asyncio
    async def test_an_unchanged_pattern_does_not_fire_again_after_a_restart(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        await self.repairs.async_load_event_latches(hass, entry.entry_id)
        await self.repairs.async_check_stuck_pattern(hass, entry)

        await self._restart(entry)
        await self.repairs.async_check_stuck_pattern(hass, entry)

        assert hass.bus.async_fire.call_count == 1

    @pytest.mark.asyncio
    async def test_a_missing_grid_store_is_not_the_pattern_going_away(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        gs = entry.runtime_data.grid_store
        await self.repairs.async_check_stuck_pattern(hass, entry)
        entry.runtime_data.grid_store = None
        await self.repairs.async_check_stuck_pattern(hass, entry)
        entry.runtime_data.grid_store = gs
        await self.repairs.async_check_stuck_pattern(hass, entry)

        assert hass.bus.async_fire.call_count == 1

    @pytest.mark.asyncio
    async def test_a_pattern_at_another_place_or_time_is_a_new_one(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        await self.repairs.async_check_stuck_pattern(hass, entry)
        entry.runtime_data.grid_store.stuck_pattern_details.return_value = {
            (4, 2): {"slot": (5, 9), "count": 9, "last_day": 20_000}}
        await self.repairs.async_check_stuck_pattern(hass, entry)

        assert hass.bus.async_fire.call_count == 2

    @pytest.mark.asyncio
    async def test_a_pattern_that_went_away_and_came_back_fires_again(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        await self.repairs.async_load_event_latches(hass, entry.entry_id)
        await self.repairs.async_check_stuck_pattern(hass, entry)
        entry.runtime_data.grid_store.stuck_pattern_details.return_value = {}
        await self.repairs.async_check_stuck_pattern(hass, entry)

        await self._restart(entry)
        entry.runtime_data.grid_store.stuck_pattern_details.return_value = {
            (4, 2): {"slot": (3, 15), "count": 9, "last_day": 20_000}}
        await self.repairs.async_check_stuck_pattern(hass, entry)

        assert hass.bus.async_fire.call_count == 2

    @pytest.mark.asyncio
    async def test_unload_writes_a_pending_change_at_once(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        await self.repairs.async_load_event_latches(hass, entry.entry_id)
        await self.repairs.async_check_stuck_pattern(hass, entry)
        assert self.pending

        await self.repairs.async_flush_event_latches(entry.entry_id)

        assert not self.pending
        key = self.repairs.event_latch_storage_key(entry.entry_id)
        assert self.files[key] == {"fired": {"stuck_pattern": "4,2@3,15"}}

    @pytest.mark.asyncio
    async def test_a_damaged_file_starts_armed(self):
        hass = MagicMock()
        entry = self._entry({(4, 2): (3, 15)})
        key = self.repairs.event_latch_storage_key(entry.entry_id)
        self.files[key] = {"fired": {"stuck_pattern": 7, 3: "x"}}
        await self.repairs.async_load_event_latches(hass, entry.entry_id)
        await self.repairs.async_check_stuck_pattern(hass, entry)

        assert hass.bus.async_fire.call_count == 1
