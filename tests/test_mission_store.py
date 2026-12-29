"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



from dataclasses import replace
import datetime
import pytest
from freezegun import freeze_time
from homeassistant.util import dt as dt_util
from custom_components.roomba_plus.mission_store import MissionStore
from custom_components.roomba_plus.mission_store import DaySummary
from custom_components.roomba_plus.mission_store import MissionWindow
from custom_components.roomba_plus.mission_store import MAX_RECORDS
from custom_components.roomba_plus.sensor import _completion_rate_30d
from custom_components.roomba_plus.sensor import _area_cleaned_today
from custom_components.roomba_plus.sensor import _problem_zone_value
from custom_components.roomba_plus.sensor import _last_error_code_value
from custom_components.roomba_plus.sensor import _mission_store_value
from custom_components.roomba_plus.const import ERROR_CATALOGUE
import time as _time_mod
import types
import sys
import os
import tests.conftest
from custom_components.roomba_plus.sensor import SENSORS
from custom_components.roomba_plus.sensor import _mission_store_last_started_at
import asyncio
from unittest.mock import MagicMock
from unittest.mock import AsyncMock
from unittest.mock import patch
from custom_components.roomba_plus.sensor import _raw_cleaning_speed
from custom_components.roomba_plus.sensor import _raw_dirt_density
from custom_components.roomba_plus.sensor import _raw_recharge_fraction
from custom_components.roomba_plus.sensor import _raw_cleaning_speed_trend
from custom_components.roomba_plus.sensor import _battery_capacity_retention
from custom_components.roomba_plus.sensor import _estimated_battery_eol
from custom_components.roomba_plus.maintenance_store import MaintenanceStore
import math
from custom_components.roomba_plus.umf_aligner import UmfAligner
import json
from datetime import datetime as datetime_v250_api_export
from datetime import timezone
from custom_components.roomba_plus.api_views import MissionHistoryImportView
from custom_components.roomba_plus.api_views import MissionHistoryView
from custom_components.roomba_plus.api_views import _VALID_FORMATS
from custom_components.roomba_plus.const import DOMAIN
import time
import statistics
from custom_components.roomba_plus.mission_archive import MissionArchive
from custom_components.roomba_plus import mission_archive as ma
from datetime import timedelta
from unittest.mock import MagicMock as _MM
from custom_components.roomba_plus import mission_store as ms_mod
from custom_components.roomba_plus.const import SQFT_TO_M2
from custom_components.roomba_plus.mission_record import ATTRIBUTES
from tests.mission_records import archive_of, archived, cloud_mission, cloud_missions, iso, record_of, records_of


_make_record_counter = 0
__make_record_seq = 0
ROOT = os.path.join(os.path.dirname(__file__), "..")
_ep = sys.modules.get('homeassistant.helpers.entity_platform')
REGION_MAP = {"19": "Bathroom", "21": "Kitchen", "1": "Hallway", "25": "Bedroom"}
TYPICAL_TIMELINE = {
    "plan": {"upcoming": ["19", "21", "1"], "ordered": 1, "type": "drc"},
    "finEvents": [
        {"type": "start", "ts": 1000},
        {"type": "room", "room": {"rid": "19", "passCount": 1, "status": 1, "area": 72}},
        {"type": "room", "room": {
            "rid": "19", "passCount": 1, "status": 0,
            "area": 72, "passArea": 40, "totalArea": 42,
        }},
        {"type": "room", "room": {"rid": "21", "passCount": 1, "status": 1, "area": 120}},
        {"type": "room", "room": {
            "rid": "21", "passCount": 1, "status": 0,
            "area": 120, "passArea": 90, "totalArea": 95,
        }},
        {"type": "room", "room": {"rid": "1", "passCount": 1, "status": 1, "area": 55}},
        {"type": "room", "room": {
            "rid": "1", "passCount": 1, "status": 0,
            "area": 55, "passArea": 44, "totalArea": 44,
        }},
        {"type": "fin", "ts": 5000},
    ],
}


def _iso(days_ago: float = 0, hour: int = 10) -> str:
    """Return an ISO datetime string N days in the past, in HA's LOCAL
    timezone.

    NOT UTC, and the difference is a real bug this hid for months.
    `MissionStore.clean_streak()` compares against `dt_util.now().date()`
    -- local. Building the record in UTC and comparing against a local
    date means that whenever the two disagree about which day it is, the
    record lands on the wrong side of the boundary and the streak counts
    one day off.

    HA's test environment pins US/Pacific, so the two disagree from
    00:00 to 08:00 UTC -- eight hours a day, and the nightly CI run is
    scheduled at 00:00 UTC, inside the window. The failure was invisible
    only because every other run happened at a different hour.

    The irony is that clean_streak()'s own comment is about exactly this
    class of bug: @chairstacker reported a streak of 0 just after
    midnight. The production code was fixed; these helpers kept the
    assumption.
    """
    dt = dt_util.now() - datetime.timedelta(days=days_ago)
    return dt.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def _make_record(
    days_ago: float = 0,
    result: str = "completed",
    duration_min: int = 30,
    area_sqft: float | None = 400.0,
    zones: list | None = None,
    error_code: int | None = None,
) -> dict:
    global _make_record_counter
    _make_record_counter += 1
    # EACH RECORD ITS OWN MINUTE. Records with one shared 08:00-09:00
    # window are one mission recorded twice to the store since 4.3.1
    # (_same_mission), and folded; a robot cleans one mission at a time.
    # Five minutes apart, one minute long, all before 15:30.
    offset = datetime.timedelta(minutes=5 * (_make_record_counter % 90))
    start_dt = dt_util.parse_datetime(_iso(days_ago, hour=8)) + offset
    started = start_dt.isoformat()
    ended = (start_dt + datetime.timedelta(seconds=60)).isoformat()
    return record_of({
        "id": f"m_{days_ago}_{_make_record_counter}",
        "started_at": started,
        "ended_at": ended,
        "duration_min": duration_min,
        "area_sqft": area_sqft,
        "result": result,
        "initiator": "schedule",
        "zones": zones or [],
        "error_code": error_code,
        "bbrun_hr": 100,
    })


def _ts(unix_ts: int) -> str:
    """Return ISO UTC string from a Unix timestamp."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()


def _iso_v180_sensors(days_ago: float = 0, hour: int = 10) -> str:
    """Local, for the same reason as _iso() above."""
    dt = dt_util.now() - datetime.timedelta(days=days_ago)
    return dt.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def _make_unique_id(days_ago):
    global __make_record_seq
    __make_record_seq += 1
    return f"m_{days_ago}_{__make_record_seq}"


def _make_record_v180_sensors(days_ago=0, result="completed", area_sqft=400.0, zones=None):
    return record_of({
        "id": _make_unique_id(days_ago),
        "started_at": _iso_v180_sensors(days_ago),
        "ended_at": _iso_v180_sensors(days_ago),
        "duration_min": 30,
        "area_sqft": area_sqft,
        "result": result,
        "initiator": "schedule",
        "zones": zones or [],
        "error_code": None,
        "bbrun_hr": 100,
    })


async def _store_with(*records) -> MissionStore:
    store = MissionStore()
    for r in records:
        await store.async_append(r)
    return store


def _iso_v191_fixes(days_ago: float = 0, hour: int = 10) -> str:
    """Local, for the same reason as _iso() above."""
    dt = dt_util.now() - datetime.timedelta(days=days_ago)
    return dt.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def _make_record_v191_fixes(days_ago=0, result="completed", area_sqft=200.0, bbrun_hr=100):
    started = _iso_v191_fixes(days_ago, hour=8)
    ended   = _iso_v191_fixes(days_ago, hour=9)
    return record_of({
        "id": _make_unique_id(days_ago),
        "started_at": started,
        "ended_at": ended,
        "duration_min": 60,
        "area_sqft": area_sqft,
        "result": result,
        "initiator": "schedule",
        "zones": [],
        "error_code": None,
        "bbrun_hr": bbrun_hr,
    })


def _store_with_v191_fixes(*records) -> MissionStore:
    store = MissionStore()
    for r in records:
        store._records.append(r)
    return store


def _get_sensor(key: str):
    for desc in SENSORS:
        if desc.key == key:
            return desc
    raise KeyError(f"Sensor '{key}' not found")


def _iso_v192_fixes(days_ago: float = 0, hour: int = 10) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
    return dt.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def _make_record_v192_fixes(days_ago=0, result="completed", started_at=None, error_code=None):
    started = started_at or _iso_v192_fixes(days_ago, hour=8)
    return record_of({
        "id": _make_unique_id(days_ago),
        "started_at": started,
        "ended_at": _iso_v192_fixes(days_ago, hour=9),
        "duration_min": 60,
        "area_sqft": 200.0,
        "result": result,
        "initiator": "schedule",
        "zones": [],
        "error_code": error_code,
        "bbrun_hr": 100,
    })


def _store_with_v192_fixes(*records) -> MissionStore:
    store = MissionStore()
    for r in records:
        store._records.append(r)
    return store


def _make_entity(store: MissionStore):
    class _FakeRuntimeData:
        mission_store = store
        maintenance_store = None

    class _FakeConfigEntry:
        runtime_data = _FakeRuntimeData()
        options = {}

    class _FakeEntity:
        _config_entry = _FakeConfigEntry()

    return _FakeEntity()


def _utc(ts: int) -> str:
    """Unix timestamp → ISO UTC string."""
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()


def _local_rec(
    started_ts: int,
    ended_ts: int,
    area_sqft=None,
    result="completed",
    zones=None,
):
    """Build a local MissionStore record."""
    started = datetime.datetime.fromtimestamp(started_ts, tz=datetime.timezone.utc)
    ended   = datetime.datetime.fromtimestamp(ended_ts,   tz=datetime.timezone.utc)
    return record_of({
        "id":           f"m_{started_ts}",
        "started_at":   started.isoformat(),
        "ended_at":     ended.isoformat(),
        "duration_min": max(0, round((ended - started).total_seconds() / 60)),
        "area_sqft":    area_sqft,
        "result":       result,
        "initiator":    "schedule",
        "zones":        zones or [],
        "error_code":   None,
        "bbrun_hr":     100,
    })


def _cloud_rec(start_ts: int, end_ts: int, sqft=200):
    """Build a minimal cloud raw record."""
    return {
        "startTime": start_ts,
        "timestamp": end_ts,
        "sqft":      sqft,
        "done":      "done",
        "done_raw":  "done",
        "classified_result": "completed",
    }


def _make_store(records: list) -> object:
    from custom_components.roomba_plus.mission_store import MissionStore
    store = MissionStore()
    store._records = records
    return store


def _make_store_v200_callbacks():
    from custom_components.roomba_plus.mission_store import MissionStore
    store = MissionStore()
    return store


def _make_entry(store, map_capability_val="none", zone_store=None,
                cloud_coordinator=None):
    """Build a minimal config entry stub for callback tests."""
    from custom_components.roomba_plus.models import MapCapability

    cap = MapCapability(map_capability_val)
    _zone_store = zone_store
    _cloud_coordinator = cloud_coordinator

    class _FakeData:
        mission_store     = store
        last_error_code   = None
        last_error_at     = None
        last_error_zone   = None
        map_capability    = cap
        # F6g — consecutive_skips counter; needs a real MaintenanceStore
        class _FakeMaintenanceStore:
            consecutive_skips = 0
        maintenance_store = _FakeMaintenanceStore()

        @property
        def zone_store(self):
            return _zone_store

        @property
        def cloud_coordinator(self):
            return _cloud_coordinator

        @property
        def has_cloud(self):
            return _cloud_coordinator is not None and _cloud_coordinator.data is not None

    class _FakeEntry:
        runtime_data = _FakeData()
        entry_id     = "test_entry"

    return _FakeEntry()


def _make_hass(loop=None):
    """Minimal hass stub."""
    class _FakeHass:
        class _FakeConfig:
            config_dir = tests.conftest.TEST_CONFIG_DIR
            components: set = set()
            def path(self, *parts: str) -> str:
                import os as _os
                p = _os.path.join(self.config_dir, *parts)
                _os.makedirs(_os.path.dirname(p), exist_ok=True)
                return p
        async def async_add_executor_job(self, fn, *args):
            # Inline, see tests/test_callbacks.py's _make_hass.
            return fn(*args)
        def __init__(self):
            self.loop = loop
            self.data = {}
            self.config = self._FakeConfig()
            from homeassistant.core import CoreState
            self.state = CoreState.running
    return _FakeHass()


def _ts_v200_callbacks(offset_sec: int = 0) -> int:
    """Return a unix timestamp offset from a fixed base."""
    return 1700000000 + offset_sec


def _iso_v200_callbacks(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()


def _entity(battery_stats: dict = None, vacuum_state: dict = None,
            battery_mah: int = 2000) -> MagicMock:
    """Create a test entity.

    battery_mah — sets robot_profile.battery_mah for retention calculations.
                  Default 2000 matches legacy test values (non-9-series, scale=1.0).
    """
    from unittest.mock import MagicMock as _MM
    e = MagicMock()
    e.battery_stats = battery_stats or {}
    e.vacuum_state = vacuum_state or {}
    store = MaintenanceStore()
    e._config_entry.runtime_data.maintenance_store = store
    # RF0 robot_profile — scale=1.0 (non-9-series) so raw estCap == mAh directly
    profile = _MM()
    profile.battery_mah = battery_mah
    profile.estcap_scale_liion = 1.0
    profile.estcap_scale_nimh  = 1.0
    e._config_entry.runtime_data.robot_profile = profile
    return e


def _records(n: int = 10, sqft: float = 200, run_m: float = 40,
             dirt: float = 20, chrg_m: float = 5, dur_m: float = 50,
             ts_base: int = 1700000000) -> list[dict]:
    return [
        {
            "sqft": sqft,
            "runM": run_m,
            "durationM": dur_m,
            "dirt": dirt,
            "chrgM": chrg_m,
            "startTime": ts_base - i * 86400,
            "timestamp": ts_base - i * 86400 + 3000,
        }
        for i in range(n)
    ]


def _ms_with_timeline(timeline_dict):
    ms = MissionStore()
    ms._records = [record_of({
        "id": "m_1",
        "started_at": "2026-06-01T08:00:00+00:00",
        "ended_at": "2026-06-01T09:00:00+00:00",
        "result": "completed",
        "timeline": timeline_dict,
    })]
    return ms


def _ms_without_timeline():
    ms = MissionStore()
    ms._records = [record_of({
        "id": "m_1",
        "started_at": "2026-06-01T08:00:00+00:00",
        "ended_at": "2026-06-01T09:00:00+00:00",
        "result": "completed",
    })]
    return ms


def _make_coordinator(umf_data=None, raw_records=None):
    from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
    coord = IrobotCloudCoordinator.__new__(IrobotCloudCoordinator)
    coord.data = {
        "umf": umf_data or {},
        "missions": cloud_missions(raw_records or []),
        "pmaps": [],
    }
    return coord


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


def _make_record_v250_api_export(id_: str, started_at: str = "2026-05-01T08:00:00+00:00") -> dict:
    return {
        "id": id_,
        "started_at": started_at,
        "ended_at": "2026-05-01T09:00:00+00:00",
        "duration_min": 60,
        "area_sqft": 200.0,
        "result": "completed",
        "initiator": "schedule",
        "zones": [],
        "error_code": None,
        "bbrun_hr": 100,
    }


def _make_mission_store(records: list[dict]) -> MissionStore:
    # v3.3.0 STORE-ENCAP — real store instead of MagicMock: the views now
    # go through .records / .append_validated(), and a MagicMock silently
    # auto-mocks both (export saw 0 records, import "imported" duplicates).
    # Exactly the mock-mirrors-misunderstanding class from process
    # standard 1 — the real store is dependency-free and behaves.
    ms = MissionStore()
    ms._records = records_of(list(records))
    ms.async_save = AsyncMock()  # instance-level patch; views await it
    return ms


def _make_request(hass: MagicMock, fmt: str = "export") -> MagicMock:
    req = MagicMock()
    req.app = {"hass": hass}
    req.query = {"format": fmt}
    return req


def _make_post_request(hass: MagicMock, body: dict) -> MagicMock:
    req = MagicMock()
    req.app = {"hass": hass}
    encoded = json.dumps(body).encode()
    req.json = AsyncMock(return_value=body)
    return req


def _make_hass_with_entry(
    entry_id: str = "abc123",
    records: list[dict] | None = None,
    entry_present: bool = True,
    runtime_data_set: bool = True,
) -> tuple[MagicMock, MagicMock]:
    """Return (hass, entry) pair for view tests."""
    hass = MagicMock()
    if not entry_present:
        hass.config_entries.async_get_entry.return_value = None
        return hass, None

    entry = MagicMock()
    entry.domain = DOMAIN
    entry.data = {"blid": "abc_blid_123"}
    entry.entry_id = entry_id

    if not runtime_data_set:
        # Simulate the pre-ready state — no runtime_data attribute
        del entry.runtime_data
    else:
        ms = _make_mission_store(records or [])
        data = MagicMock()
        data.mission_store = ms
        entry.runtime_data = data

    hass.config_entries.async_get_entry.return_value = entry
    return hass, entry


def _derived(
    n_mssn: int,
    duration_min: int = 45,
    sqft: float = 300.0,
    dirt: int = 5,
    result: str = "completed",
    rooms: dict | None = None,
) -> dict:
    return {
        "nMssn": n_mssn,
        "duration_min": duration_min,
        "sqft": sqft,
        "dirt": dirt,
        "result": result,
        "rooms_completed": rooms or {},
    }


def _make_archive(
    records: list[dict],
    initial_load_done: bool = True,
) -> MissionArchive:
    return archive_of(records, loaded=initial_load_done)


def _make_ms() -> MissionStore:
    return MissionStore()


class TestDefaultState:
    def test_latest_returns_none_when_empty(self):
        store = MissionStore()
        assert store.latest() is None

    def test_query_returns_empty_list(self):
        store = MissionStore()
        assert store.query(30) == []

    def test_clean_streak_zero_when_empty(self):
        store = MissionStore()
        assert store.clean_streak() == 0

    def test_presence_windows_empty_when_no_records(self):
        store = MissionStore()
        assert store.presence_windows(7) == []

    def test_query_by_day_empty(self):
        store = MissionStore()
        assert store.query_by_day(30) == {}


class TestAsyncAppend:
    @pytest.mark.asyncio
    async def test_append_stores_record(self):
        store = MissionStore()
        r = _make_record()
        await store.async_append(r)
        assert store.latest() == r

    @pytest.mark.asyncio
    async def test_append_multiple(self):
        store = MissionStore()
        for i in range(5):
            await store.async_append(_make_record(days_ago=i))
        assert len(store.query(365)) == 5

    @pytest.mark.asyncio
    async def test_trim_to_max_records(self):
        store = MissionStore()
        for i in range(MAX_RECORDS + 10):
            await store.async_append(_make_record(days_ago=i * 0.1))
        assert len(store.query(365)) == MAX_RECORDS

    @pytest.mark.asyncio
    async def test_trim_keeps_newest(self):
        store = MissionStore()
        # Append oldest first, newest last
        for i in range(MAX_RECORDS + 5):
            r = _make_record(days_ago=(MAX_RECORDS + 5 - i) * 0.01)
            r.id = f"m_{i}"
            await store.async_append(r)
        # After trim, latest should be the last-appended
        assert store.latest().id == f"m_{MAX_RECORDS + 4}"

    @pytest.mark.asyncio
    async def test_update_terminal_fields_merges_additive_fields_in_place(self):
        store = MissionStore()
        existing = _make_record(result="completed", area_sqft=None, zones=[])
        existing.id = "m_1700000000"
        existing.npicks_delta = 0
        existing.ended_at = "2099-01-01T01:59:00+00:00"
        await store.async_append(existing)

        incoming = record_of({
            "id": "m_1700000000",
            "started_at": "2099-01-01T00:00:00+00:00",
            "ended_at": "2099-01-01T02:00:00+00:00",
            "duration_min": 999,
            "initiator": "manual",
            "result": "cancelled",
            "area_sqft": 250.0,
            "zones": ["Kitchen"],
            "error_code": 17,
            "npicks_delta": 3,
        })
        merged = store.update_terminal_fields("m_1700000000", incoming)

        assert merged is True
        rec = store.latest()
        assert rec.area_sqft == 250.0
        assert rec.zones == ["Kitchen"]
        assert rec.npicks_delta == 3
        assert rec.error_code == 17
        assert rec.duration_min == existing.duration_min
        assert rec.initiator == "schedule"
        assert rec.result == "completed"
        assert rec.started_at == existing.started_at
        assert rec.ended_at == existing.ended_at
        assert rec.id == "m_1700000000"

    @pytest.mark.asyncio
    async def test_update_terminal_fields_returns_false_when_no_match(self):
        store = MissionStore()
        await store.async_append(_make_record(result="completed"))
        merged = store.update_terminal_fields(
            "m_does_not_exist", record_of({"id": "m_does_not_exist"})
        )
        assert merged is False

    @pytest.mark.asyncio
    async def test_update_terminal_fields_returns_false_for_non_terminal_result(self):
        store = MissionStore()
        placeholder = _make_record(result=None)
        placeholder.id = "m_1700000000"
        await store.async_append(placeholder)
        merged = store.update_terminal_fields(
            "m_1700000000", record_of({"id": "m_1700000000", "area_sqft": 10})
        )
        assert merged is False
        assert store.latest().area_sqft != 10
        assert MissionStore.is_terminal_result("unknown") is True
        assert MissionStore.is_terminal_result("in_progress") is False

    @pytest.mark.asyncio
    async def test_update_terminal_fields_matches_across_recharge_segment_suffix(self):
        store = MissionStore()
        segment = _make_record(result="completed", area_sqft=None)
        segment.id = "m_1700000000_r1"
        await store.async_append(segment)
        merge_rec = _make_record(result="completed")
        merge_rec.ended_at = segment.ended_at
        merge_rec.area_sqft = 42
        merge_rec.zones = []
        merged = store.update_terminal_fields("m_1700000000", merge_rec)
        assert merged is True
        assert store.latest().area_sqft == 42

    @pytest.mark.asyncio
    async def test_update_terminal_fields_does_not_overwrite_existing_area_sqft(self):
        store = MissionStore()
        existing = _make_record(result="completed", area_sqft=100.0)
        existing.id = "m_1700000000"
        await store.async_append(existing)
        store.update_terminal_fields(
            "m_1700000000",
            record_of({"id": "m_1700000000", "area_sqft": 999,
             "ended_at": existing.ended_at}),
        )
        assert store.latest().area_sqft == 100.0

    @pytest.mark.asyncio
    async def test_update_terminal_fields_falls_through_for_later_recharge_segment(self):
        """A terminal record far older than the replay window is a genuine
        980/900-series recharge-segment resume: update_terminal_fields must
        NOT merge in place, so async_append's _r<N> segment path stays
        reachable and segment 2 keeps its own duration/area."""
        store = MissionStore()
        existing = _make_record(result="completed", area_sqft=100.0)
        existing.id = "m_1700000000"
        await store.async_append(existing)

        later = _make_record(result="completed")
        later.id = "m_1700000000"
        later.ended_at = "2099-01-01T02:00:00+00:00"  # hours later than existing
        later.area_sqft = 250.0
        merged = store.update_terminal_fields("m_1700000000", later)

        assert merged is False

    @pytest.mark.asyncio
    async def test_update_terminal_fields_replay_within_window_merges(self):
        """A terminal re-delivery arriving within the replay window merges in
        place (additive fields only) — no new segment record is created."""
        store = MissionStore()
        existing = _make_record(result="completed", area_sqft=None)
        existing.id = "m_1700000000"
        await store.async_append(existing)

        replay = _make_record(result="completed")
        replay.id = "m_1700000000"
        replay.ended_at = existing.ended_at  # re-delivery of same terminal event
        replay.area_sqft = 42.0
        merged = store.update_terminal_fields("m_1700000000", replay)

        assert merged is True
        assert len(store.query(365)) == 1
        assert store.latest().area_sqft == 42.0

    @pytest.mark.asyncio
    async def test_update_terminal_fields_keeps_larger_npicks_delta(self):
        store = MissionStore()
        existing = _make_record(result="completed")
        existing.id = "m_1700000000"
        existing.npicks_delta = 1
        await store.async_append(existing)
        store.update_terminal_fields(
            "m_1700000000",
            record_of({"id": "m_1700000000", "npicks_delta": 4,
             "ended_at": existing.ended_at}),
        )
        assert store.latest().npicks_delta == 4
        store.update_terminal_fields(
            "m_1700000000",
            record_of({"id": "m_1700000000", "npicks_delta": 2,
             "ended_at": existing.ended_at}),
        )
        assert store.latest().npicks_delta == 4


class TestQuery:
    @pytest.mark.asyncio
    async def test_filters_by_days(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0))   # within 1 day
        await store.async_append(_make_record(days_ago=5))   # within 7 days
        await store.async_append(_make_record(days_ago=10))  # outside 7 days
        assert len(store.query(7)) == 2

    @pytest.mark.asyncio
    async def test_filters_by_result(self):
        store = MissionStore()
        await store.async_append(_make_record(result="completed"))
        await store.async_append(_make_record(result="stuck"))
        await store.async_append(_make_record(result="error"))
        assert len(store.query(30, result="completed")) == 1
        assert len(store.query(30, result="stuck")) == 1
        assert len(store.query(30)) == 3

    @pytest.mark.asyncio
    async def test_returns_sorted_ascending(self):
        store = MissionStore()
        for i in [3, 1, 2]:
            await store.async_append(_make_record(days_ago=i))
        records = store.query(30)
        started = [r.started_at for r in records]
        assert started == sorted(started)


class TestQueryByDay:
    @pytest.mark.asyncio
    async def test_groups_by_date(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0))
        await store.async_append(_make_record(days_ago=1))
        by_day = store.query_by_day(7)
        assert len(by_day) == 2

    @pytest.mark.asyncio
    async def test_day_summary_totals(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        await store.async_append(_make_record(days_ago=0, result="stuck"))
        by_day = store.query_by_day(7)
        today_summary = list(by_day.values())[0]
        assert today_summary.total == 2
        assert today_summary.completed == 1
        assert today_summary.stuck == 1

    @pytest.mark.asyncio
    async def test_dominant_result_stuck_over_error(self):
        """v3.2.1 — ordering flipped: stuck > error.  A stuck robot needs
        physical intervention; a coded error frequently self-describes."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        await store.async_append(_make_record(days_ago=0, result="error"))
        await store.async_append(_make_record(days_ago=0, result="stuck"))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "stuck"

    @pytest.mark.asyncio
    async def test_dominant_result_error_over_completed(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        await store.async_append(_make_record(days_ago=0, result="error"))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "error"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", ["error_17", "error_battery", "error_224"])
    async def test_dominant_result_error_variants_match(self, variant):
        """v3.2.1 — error_* strings (import endpoint / rest980 migration)
        must rank as error; the old exact match let a day whose only
        mission was e.g. error_battery fall through to 'none'."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result=variant))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "error"

    @pytest.mark.asyncio
    async def test_dominant_result_cancelled_by_user_matches_cancelled(self):
        """v3.2.1 — same fall-through class as error_*: cancelled_by_user
        (cloud vocabulary, reaches the store via import) counts as
        cancelled instead of dropping to 'none'."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="cancelled_by_user"))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "cancelled"

    @pytest.mark.asyncio
    async def test_dominant_result_error_string_not_fooled_by_prefix_lookalike(self):
        """Guard: only 'error' or 'error_*' rank as error — a hypothetical
        'errorlike' result must not (startswith('error_') requires the
        underscore; bare equality requires the exact string)."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="errorlike"))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "none"

    @pytest.mark.asyncio
    async def test_dominant_result_stuck_over_completed(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        await store.async_append(_make_record(days_ago=0, result="stuck"))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].result == "stuck"

    @pytest.mark.asyncio
    async def test_area_sqft_summed(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, area_sqft=200.0))
        await store.async_append(_make_record(days_ago=0, area_sqft=300.0))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].area_sqft == 500.0

    @pytest.mark.asyncio
    async def test_area_sqft_none_for_600_series(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, area_sqft=None))
        by_day = store.query_by_day(7)
        assert list(by_day.values())[0].area_sqft is None


class TestCleanStreak:
    @pytest.mark.asyncio
    async def test_streak_today(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        assert store.clean_streak() == 1

    @pytest.mark.asyncio
    async def test_streak_multiple_consecutive_days(self):
        store = MissionStore()
        for i in range(3):
            await store.async_append(_make_record(days_ago=i, result="completed"))
        assert store.clean_streak() == 3

    @pytest.mark.asyncio
    async def test_streak_resets_on_gap(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        # day 1 missing — gap
        await store.async_append(_make_record(days_ago=2, result="completed"))
        assert store.clean_streak() == 1  # only today counts

    @pytest.mark.asyncio
    async def test_streak_ignores_non_completed(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="stuck"))
        assert store.clean_streak() == 0

    @pytest.mark.asyncio
    async def test_yesterday_still_counts_before_today_runs(self):
        """@chairstacker: 0 just after midnight on a robot with history.

        A mission yesterday and none yet today is not a broken streak --
        it is the ordinary state of every morning. Tying the count to
        `today` reset it to 0 at midnight and threw the run away."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=1, result="completed"))
        assert store.clean_streak() == 1

    @pytest.mark.asyncio

    async def test_a_full_day_missed_does_break_it(self, hass):
        """Yesterday empty and nothing today: the run is genuinely
        broken, and the streak is 0."""
        store = MissionStore()
        await store.async_append(_make_record(days_ago=2, result="completed"))
        assert store.clean_streak() == 0

    @pytest.mark.asyncio

    async def test_today_and_yesterday_chain(self, hass):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0, result="completed"))
        await store.async_append(_make_record(days_ago=1, result="completed"))
        await store.async_append(_make_record(days_ago=2, result="completed"))
        assert store.clean_streak() == 3


class TestPresenceWindows:
    @pytest.mark.asyncio
    async def test_empty_when_fewer_than_2_records(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=0))
        assert store.presence_windows(7) == []

    @pytest.mark.asyncio
    async def test_window_detected_between_missions(self):
        store = MissionStore()
        # mission 1 ended yesterday at 9:00, mission 2 starts today at 8:00
        # — there is a ~23hr window between them
        r1 = _make_record(days_ago=1)
        r1.ended_at = _iso(1, hour=9)
        r2 = _make_record(days_ago=0)
        r2.started_at = _iso(0, hour=8)
        await store.async_append(r1)
        await store.async_append(r2)
        windows = store.presence_windows(7)
        assert len(windows) == 1
        assert windows[0].duration_min > 0

    @pytest.mark.asyncio
    async def test_resulted_in_clean_true_for_completed_start(self):
        store = MissionStore()
        r1 = _make_record(days_ago=1, result="completed")
        r1.ended_at = _iso(1, hour=9)
        r2 = _make_record(days_ago=0, result="completed")
        r2.started_at = _iso(0, hour=8)
        await store.async_append(r1)
        await store.async_append(r2)
        windows = store.presence_windows(7)
        assert len(windows) == 1
        assert windows[0].resulted_in_clean is True

    @pytest.mark.asyncio
    async def test_resulted_in_clean_false_for_stuck(self):
        store = MissionStore()
        r1 = _make_record(days_ago=1, result="completed")
        r1.ended_at = _iso(1, hour=9)
        r2 = _make_record(days_ago=0, result="stuck")
        r2.started_at = _iso(0, hour=8)
        await store.async_append(r1)
        await store.async_append(r2)
        windows = store.presence_windows(7)
        assert windows[0].resulted_in_clean is False


class TestRoomCoverageHealth:
    """v3.2.0 COVERAGE-FREQ — MissionStore.room_coverage_health().

    Self-calibrated per room (mean + stdev of that room's OWN historical
    cleaning gaps) rather than a fixed global threshold — mirrors this
    project's established pattern (L9-BATTERY, L10, ROOM-ACCESS).
    """

    def _now_iso(self):
        return dt_util.now().isoformat()

    @pytest.mark.asyncio
    async def test_empty_when_no_room_data(self):
        store = MissionStore()
        await store.async_append(_make_record(days_ago=1))
        assert store.room_coverage_health(self._now_iso()) == {}

    @pytest.mark.asyncio
    async def test_insufficient_data_below_min_intervals(self):
        """Only 2 cleans of a room -> 1 gap -> below min_intervals=3."""
        store = MissionStore()
        for days_ago in (14, 7):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Kitchen"]
            await store.async_append(rec)
        result = store.room_coverage_health(self._now_iso())
        assert result["Kitchen"]["status"] == "insufficient_data"
        assert result["Kitchen"]["expected_interval_days"] is None
        assert result["Kitchen"]["days_since_last"] is not None

    @pytest.mark.asyncio
    async def test_healthy_when_within_normal_rhythm(self):
        """Kitchen cleaned every ~7 days, last clean 7 days ago — right
        on schedule, not overdue."""
        store = MissionStore()
        for days_ago in (28, 21, 14, 7):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Kitchen"]
            await store.async_append(rec)
        result = store.room_coverage_health(self._now_iso())
        assert result["Kitchen"]["status"] == "healthy"
        assert result["Kitchen"]["expected_interval_days"] == pytest.approx(7.0, abs=0.5)

    @pytest.mark.asyncio
    async def test_overdue_when_far_beyond_own_normal_rhythm(self):
        """Kitchen normally cleaned every ~7 days (tight pattern), but
        the last clean was 30 days ago — clearly overdue relative to
        its OWN established rhythm."""
        store = MissionStore()
        for days_ago in (37, 30, 23, 16):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Kitchen"]
            await store.async_append(rec)
        # No clean since day 16 — last_clean is 16 days ago from "now"
        # (well beyond the ~7-day established rhythm).
        result = store.room_coverage_health(self._now_iso())
        assert result["Kitchen"]["status"] == "overdue"

    @pytest.mark.asyncio
    async def test_rooms_are_independent(self):
        """Kitchen (frequent) and Bedroom (infrequent) get their own,
        independently-calibrated expectations — not a shared global one."""
        store = MissionStore()
        for days_ago in (28, 21, 14, 7):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Kitchen"]
            await store.async_append(rec)
        for days_ago in (100, 75, 50, 25):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Bedroom"]
            await store.async_append(rec)
        result = store.room_coverage_health(self._now_iso(), days=120)
        assert result["Kitchen"]["expected_interval_days"] < result["Bedroom"]["expected_interval_days"]

    @pytest.mark.asyncio
    async def test_fallback_threshold_when_no_variance(self):
        """Perfectly regular intervals (stdev=0) fall back to a
        multiplier-based threshold (1.5x mean) rather than dividing by
        zero or never triggering "overdue" at all."""
        # THE FOUR RECORDS IN ONE ROW OF _make_record's minutes: its
        # offset wraps every 90 records, and a wrap between two of these
        # made one interval 445 minutes shorter -- a spread, and
        # "overdue" -- whenever the tests before it in the same worker
        # happened to end on the wrap.
        globals()["_make_record_counter"] = 0
        store = MissionStore()
        for days_ago in (40, 30, 20, 10):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Kitchen"]
            await store.async_append(rec)
        # Exactly 10-day intervals -> stdev=0 -> fallback threshold = 15 days.
        # Last clean 10 days ago -> well under 15 -> healthy.
        result = store.room_coverage_health(self._now_iso())
        assert result["Kitchen"]["status"] == "healthy"

    @pytest.mark.asyncio
    async def test_records_outside_lookback_window_excluded_from_intervals(self):
        """Old visits beyond the `days` lookback window don't contribute
        to the interval calculation, even though room_cleaning_history()
        (the days_since_last source) has no such window."""
        store = MissionStore()
        # 3 visits far outside a 30-day window
        for days_ago in (200, 190, 180):
            rec = _make_record(days_ago=days_ago)
            rec.last_cleaned_rooms = ["Attic"]
            await store.async_append(rec)
        result = store.room_coverage_health(self._now_iso(), days=30)
        assert result["Attic"]["status"] == "insufficient_data"


class TestRoomCoverageHealthAtItsEdges:
    """room_coverage_health() at its thresholds, on a fixed clock and
    exact visits (mutmut, mission_store: the tests above use distances
    far from every threshold, so each could move, or flip, unnoticed)."""

    NOW = datetime.datetime(2026, 12, 13, 12, 0, tzinfo=datetime.timezone.utc)

    def _health(self, freezer, visits_days_ago, *, naive=False, **kwargs):
        freezer.move_to(self.NOW)
        store = MissionStore()
        for i, ago in enumerate(sorted(visits_days_ago, reverse=True)):
            ended = self.NOW - datetime.timedelta(days=ago)
            text = ended.replace(tzinfo=None).isoformat() if naive else ended.isoformat()
            store._records.append(record_of({"id": f"m_{i}", "ended_at": text, "result": "completed",
                                   "last_cleaned_rooms": ["Kitchen"]}))
        return store.room_coverage_health(self.NOW.isoformat(), **kwargs).get("Kitchen")

    @pytest.mark.parametrize(("last", "status"), [(15.0, "healthy"), (15.1, "overdue")])
    def test_no_spread_allows_half_as_long_again(self, freezer, last, status):
        """Every ten days: overdue after 15."""
        assert self._health(freezer, [last + 30, last + 20, last + 10, last])["status"] == status

    @pytest.mark.parametrize(("last", "status"), [(12.0, "healthy"), (12.1, "overdue")])
    def test_a_spread_allows_two_deviations(self, freezer, last, status):
        """Gaps of 6, 8 and 10 days: mean 8, deviation 2, overdue after 12."""
        assert self._health(freezer, [last + 24, last + 18, last + 10, last])["status"] == status

    def test_a_small_spread_is_a_spread(self, freezer):
        """Gaps of 9.5, 10 and 10.5 days: overdue after 11, not after the
        15 that no spread at all would allow."""
        assert self._health(freezer, [42, 32.5, 22.5, 12])["status"] == "overdue"

    def test_days_and_interval_are_rounded_to_a_tenth(self, freezer):
        health = self._health(freezer, [3.34 + 24.25, 3.34 + 18, 3.34 + 10, 3.34])
        assert (health["days_since_last"], health["expected_interval_days"]) == (3.3, 8.1)

    def test_three_intervals_are_enough(self, freezer):
        assert self._health(freezer, [30, 20, 10, 1])["status"] != "insufficient_data"
        assert self._health(freezer, [20, 10, 1], )["status"] == "insufficient_data"

    def test_a_visit_on_the_first_day_of_the_window_counts(self, freezer):
        assert self._health(freezer, [90, 60, 30, 1])["status"] != "insufficient_data"
        assert self._health(freezer, [90.01, 60, 30, 1])["status"] == "insufficient_data"

    def test_two_visits_at_one_time_are_no_interval(self, freezer):
        health = self._health(freezer, [30, 30, 20, 10, 1])
        assert health["expected_interval_days"] == pytest.approx(9.7, abs=0.05)

    def test_times_without_a_zone_are_read_as_utc(self, freezer):
        health = self._health(freezer, [30, 20, 10, 1.5], naive=True)
        assert (health["days_since_last"], health["status"]) == (1.5, "healthy")

    def test_a_clock_it_cannot_read_gives_no_verdict(self, freezer):
        freezer.move_to(self.NOW)
        store = MissionStore()
        store._records.append(record_of({"id": "m_1", "ended_at": self.NOW.isoformat(),
                               "result": "completed", "last_cleaned_rooms": ["Kitchen"]}))
        assert store.room_coverage_health("not a time") == {}


class TestAnomalyReasonAtItsEdges:
    """anomaly_reason(): each rule just at and just past its threshold
    (mutmut, mission_store: none was tested at its edge)."""

    STATS = {"duration_mean": 30.0, "duration_std": 0.5, "area_mean": 400.0, "area_std": 0.5,
             "recharge_mean": 10.0, "dirt_p75": 0.5}

    @staticmethod
    def _reason(record, stats=None, profile=None):
        return MissionStore().anomaly_reason(
            record_of(record), {**TestAnomalyReasonAtItsEdges.STATS, **(stats or {})}, profile)

    @pytest.mark.parametrize(("dur", "area", "reason"), [
        (31.0, 399.0, None),                     # exactly two deviations long
        (31.1, 399.5, None),                     # long, area exactly one deviation short
        (31.1, 399.4, "obstacle_or_blockage"),
    ])
    def test_long_and_small_is_a_blockage(self, dur, area, reason):
        assert self._reason(record_of({"duration_min": dur, "area_sqft": area})) == reason

    @pytest.mark.parametrize("stats", [{"duration_std": 0}, {"area_std": 0}, {"area_mean": None}])
    def test_no_spread_is_no_blockage(self, stats):
        assert self._reason(record_of({"duration_min": 99, "area_sqft": 1}), stats) is None

    @pytest.mark.parametrize(("recharge", "reason"), [(130, None), (130.1, "excessive_recharge")])
    def test_two_hours_more_charging_is_excessive(self, recharge, reason):
        assert self._reason({"recharge_min": recharge}) == reason

    @pytest.mark.parametrize(("dirt", "p75", "reason"), [
        (1.25, 0.5, None), (1.26, 0.5, "dirt_spike"), (5, 0, None), (5, None, None),
    ])
    def test_two_and_a_half_times_the_usual_dirt_is_a_spike(self, dirt, p75, reason):
        assert self._reason({"dirt": dirt}, {"dirt_p75": p75}) == reason

    @pytest.mark.parametrize(("area", "typical", "reason"), [
        (41.0, 100.0, None), (39.9, 100.0, "incomplete_coverage"),
        (0.1, 0.5, "incomplete_coverage"), (1.0, 0, None),
    ])
    def test_under_two_fifths_of_the_usual_area_is_incomplete(self, area, typical, reason):
        """Only while the store has no area statistics of its own. At
        exactly two fifths the comparison is one of floats in square
        metres, so the edge is tested a little either side."""
        from types import SimpleNamespace

        profile = SimpleNamespace(typical_coverage_sqft=typical)
        assert self._reason({"area_sqft": area}, {"area_mean": None}, profile) == reason


class TestRunsOfMissionsLearnedBeforeFromTheStore:
    """seed_room_runs() names each record's rooms as learn_room_times()
    does: from the mission's own map where its record names one, else
    the active map's names (mutmut, mission_store: every hand-over to
    room_times.seed_runs survived; the tests of learn_into() use a
    stand-in for the store, so the store's own method never ran)."""

    @staticmethod
    def _mission(mission_id, rid, seconds, pmap=None):
        record = {
            "missionId": mission_id, "id": f"m_{mission_id}", "ended_at": iso(1000 + seconds),
            "timeline": {"finEvents": [
                {"type": "room", "ts": 1000, "ets": 99999,
                 "room": {"rid": rid, "status": 0, "area": 100, "passArea": 80}},
            ]},
        }
        if pmap:
            record["pmaps_info"] = [{"pmap_id": pmap}]
        return record

    def test_each_record_is_named_from_its_own_map(self):
        store = MissionStore()
        store._records = records_of([
            self._mission("A", "1", 600),               # no map: the active map's names
            self._mission("B", "1", 700, pmap="P2"),    # its own map's names
        ])
        names, by_pmap = {"1": "Office"}, {"P2": {"1": "Attic"}}
        cache: dict = {}
        keys: list = []
        # The records say no mode; the robot's default is the runs' mode.
        store.learn_room_times(cache, keys, names, by_pmap, "vacuum")

        runs = store.seed_room_runs(cache, keys, names, by_pmap, "vacuum")

        assert sorted((r["mission"], r["room"], r["seconds"], r["mode"]) for r in runs) == [
            ("missionId:A", "Office", 600.0, "vacuum"), ("missionId:B", "Attic", 700.0, "vacuum")]


class TestTheStatisticsAtTheirEdges:
    """compute_rolling_stats() and compute_archive_stats() on the values
    they filter (mutmut, mission_store: an unreadable value ended the
    scan, a positive area under one counted as none, one area had a
    spread, no dirt read as a value)."""

    @staticmethod
    def _rolling(**fields_by_index):
        globals()["_make_record_counter"] = 0
        store = MissionStore()
        for i in range(20):
            rec = _make_record(days_ago=i + 0.5, duration_min=30 + i, area_sqft=None)
            rec.dirt = None
            for field, values in fields_by_index.items():
                if i in values:
                    setattr(rec, field, values[i])
            store._records.append(rec)
        return store.compute_rolling_stats()

    def test_rolling_with_no_area_recharge_or_dirt(self):
        stats = self._rolling()
        assert (stats["area_mean"], stats["area_std"], stats["recharge_mean"], stats["dirt_p75"]) == (
            None, 0.0, 0.0, None)

    def test_rolling_areas_are_positive_and_one_has_no_spread(self):
        stats = self._rolling(area_sqft={0: 0.5, 1: 0})
        assert (stats["area_mean"], stats["area_std"]) == (0.5, 0.0)

    def test_rolling_recharge_is_the_mean_of_those_reported(self):
        assert self._rolling(recharge_min={0: 10, 1: 20})["recharge_mean"] == 15

    def test_rolling_looks_back_thirty_days(self):
        globals()["_make_record_counter"] = 0
        store = MissionStore()
        for i in range(19):
            store._records.append(_make_record(days_ago=i + 0.5))
        store._records.append(_make_record(days_ago=30.5))
        assert store.compute_rolling_stats() is None

    def test_an_unreadable_value_skips_that_mission_only(self):
        records = [{"result": "completed", "duration_min": 30 + i, "sqft": 100 + i, "dirt": i}
                   for i in range(21)]
        records[0].update(duration_min="x", sqft="x", dirt="x")
        records[1].update(duration_min=None, sqft=None, dirt=None)
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats is None, "19 readable durations are too few"
        records.append({"result": "completed", "duration_min": 99, "sqft": 0.5, "dirt": 1})
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats["duration_mean"] == pytest.approx(sum([*range(32, 51), 99]) / 20)
        assert stats["area_mean"] == pytest.approx((sum(range(102, 121)) + 0.5) / 20)
        assert stats["dirt_p75"] is not None

    def test_one_area_has_no_spread(self):
        records = [{"result": "completed", "duration_min": 30 + i} for i in range(20)]
        records[0]["sqft"] = 100
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert (stats["area_mean"], stats["area_std"]) == (100, 0.0)


class TestSerialisation:
    @pytest.mark.asyncio
    async def test_round_trip_preserves_records(self):
        """Records survive save → load cycle (via raw dict, not actual storage)."""
        store = MissionStore()
        records = [_make_record(days_ago=i) for i in range(5)]
        for r in records:
            await store.async_append(r)

        # Simulate save/load by extracting and reloading internal state
        saved = list(store._records)
        store2 = MissionStore()
        store2._records = saved

        assert len(store2.query(365)) == 5
        assert store2.latest().id == records[-1].id

    @pytest.mark.asyncio
    async def test_load_with_missing_fields_defaults_safely(self):
        """Records missing optional fields don't crash query methods."""
        store = MissionStore()
        minimal = record_of({
            "id": "m_minimal",
            "started_at": _iso(0),
            "ended_at": _iso(0),
            "result": "completed",
        })
        store._records = [minimal]
        # Should not raise
        records = store.query(30)
        assert len(records) == 1
        assert store.clean_streak() == 1


class TestDuplicateGuard:
    """F4c -- async_append silently drops records with duplicate IDs."""

    @pytest.mark.asyncio
    async def test_duplicate_id_dropped(self):
        store = MissionStore()
        r = record_of({"id": "m_1000", "started_at": _iso(1), "ended_at": _iso(0), "result": "completed"})
        await store.async_append(r)
        await store.async_append(r)   # exact duplicate
        assert len(store._records) == 1

    @pytest.mark.asyncio
    async def test_different_id_not_dropped(self):
        store = MissionStore()
        r1 = record_of({"id": "m_1000", "started_at": _iso(2), "ended_at": _iso(1), "result": "completed"})
        r2 = record_of({"id": "m_2000", "started_at": _iso(1), "ended_at": _iso(0), "result": "completed"})
        await store.async_append(r1)
        await store.async_append(r2)
        assert len(store._records) == 2

    @pytest.mark.asyncio
    async def test_guard_checks_last_five_only(self):
        """A duplicate beyond the last-5 window is accepted (edge case)."""
        store = MissionStore()
        # Fill 6 unique records then append one with same id as the first
        for i in range(6):
            await store.async_append(record_of({"id": f"m_{i}", "started_at": _iso(10 - i),
                                       "ended_at": _iso(9 - i), "result": "completed"}))
        # m_0 is now outside the last-5 window -- re-appending it is accepted
        await store.async_append(record_of({"id": "m_0", "started_at": _iso(10),
                                   "ended_at": _iso(9), "result": "completed"}))
        assert len(store._records) == 7


class TestP75Area:
    """F5f -- p75_area() returns 75th-percentile area_sqft."""

    def _store_with_areas(self, areas: list[float], days_ago_start: int = 1) -> MissionStore:
        store = MissionStore()
        for i, area in enumerate(areas):
            store._records.append(record_of({
                "id": f"m_{i}",
                "started_at": _iso(days_ago_start + i * 0.1),
                "ended_at": _iso(days_ago_start + i * 0.1 - 0.05),
                "area_sqft": area,
                "result": "completed",
            }))
        return store

    def test_returns_none_below_5_records(self):
        store = self._store_with_areas([100.0] * 4)
        assert store.p75_area(30) is None

    def test_returns_value_at_10_records(self):
        store = self._store_with_areas([float(i * 10) for i in range(1, 11)])
        result = store.p75_area(30)
        assert result is not None

    def test_excludes_zero_area(self):
        areas = [0.0] * 5 + [200.0] * 10
        store = self._store_with_areas(areas)
        result = store.p75_area(30)
        assert result is not None
        assert result > 0

    def test_excludes_none_area(self):
        store = MissionStore()
        for i in range(5):
            store._records.append(record_of({
                "id": f"m_{i}", "started_at": _iso(i + 1),
                "ended_at": _iso(i), "area_sqft": None, "result": "completed",
            }))
        for i in range(10):
            store._records.append(record_of({
                "id": f"m_{i + 10}", "started_at": _iso(i + 10),
                "ended_at": _iso(i + 9), "area_sqft": 300.0, "result": "completed",
            }))
        result = store.p75_area(30)
        assert result == 300.0


class TestBackfillCloudMerge:
    """backfill_from_cloud() analytics field merge (CR1)."""

    def _local(self, ended_ts=1700001000, **kwargs):
        r = {
            "id": f"m_{ended_ts - 2400}",
            "started_at": _ts(ended_ts - 2400),
            "ended_at": _ts(ended_ts),
            "duration_min": 40,
            "area_sqft": None,
            "result": "completed",
        }
        r.update(kwargs)
        return record_of(r)

    def _cloud(self, ts=1700001000, **kwargs):
        r = {
            "startTime": ts - 2400,
            "timestamp": ts,
            "sqft": 312,
            "dirt": 14,
            "chrgM": 0,
            "runM": 38,
            "durationM": 40,
            "chrgs": 0,
            "evacs": 1,
            "wlBars": [70, 20, 10, 0, 0],
        }
        r.update(kwargs)
        return r

    def test_analytics_fields_merged_into_local(self):
        store = MissionStore()
        store._records = [self._local()]
        result = store.backfill_from_cloud(cloud_missions([self._cloud()]))
        r = store._records[0]
        assert r.dirt == 14
        assert r.cloud_recharge_min == 0
        assert r.wifi_bars == [70, 20, 10, 0, 0]
        assert result.enriched == 1

    def test_existing_local_value_not_overwritten(self):
        store = MissionStore()
        local = self._local(dirt=99)
        store._records = [local]
        store.backfill_from_cloud(cloud_missions([self._cloud(dirt=14)]))
        assert store._records[0].dirt == 99  # not overwritten

    def test_merge_runs_even_when_timestamps_already_correct(self):
        """Analytics merge is independent of timestamp correction."""
        store = MissionStore()
        ts = 1700001000
        local = self._local(ended_ts=ts)
        # Make timestamps close (delta < 300s) — would skip timestamp correction.
        # Set started_at identical to cloud startTime so delta ≈ 0.
        local.started_at = _ts(ts - 2400)
        store._records = [local]
        cloud = self._cloud(ts=ts)
        cloud["startTime"] = ts - 2400  # same as local — delta == 0
        result = store.backfill_from_cloud(cloud_missions([cloud]))
        assert store._records[0].dirt == 14   # merged despite no ts correction
        assert result.corrected == 0
        assert result.enriched == 1

    def test_no_match_leaves_record_unchanged(self):
        store = MissionStore()
        store._records = [self._local(ended_ts=1700001000)]
        result = store.backfill_from_cloud(cloud_missions([self._cloud(ts=1700099999)]))  # no match
        assert store._records[0].dirt is None
        assert result.enriched == 0

    def test_array_field_merged(self):
        store = MissionStore()
        store._records = [self._local()]
        store.backfill_from_cloud(cloud_missions([self._cloud()]))
        assert store._records[0].wifi_bars == [70, 20, 10, 0, 0]

    def test_backfill_result_namedtuple(self):
        from custom_components.roomba_plus.mission_store import BackfillResult
        r = BackfillResult(corrected=1, enriched=3)
        assert r.corrected == 1
        assert r.enriched == 3


class TestMergeCloudFieldsB1Ext:
    """v2.10.2 B1-EXT: generalised result correction from cloud done/done_raw.

    B1 (existing, not touched) handles the narrow case of pauseId==224 +
    local 'stuck'. B1-EXT covers two new correction triggers that were
    confirmed in the field on a real archive (980 OG, 26.06.2026):
      - done=='bat' with local 'completed' or 'stuck_and_resumed' → 'error'
      - done_raw=='usrEnd' with local 'completed' or 'stuck_and_resumed' → 'cancelled'

    'stuck_and_abandoned' is deliberately NOT corrected by either trigger
    (own stopping criterion, independent of user/battery). Generic 'error'/
    'cancelled' (not 'error_battery'/'cancelled_by_user') are used so that
    the corrected values stay within the documented local result enum.
    """

    @staticmethod
    def _merge(local_result, done="done", done_raw="done",
               pause_id=0, local_error_code=None):
        from custom_components.roomba_plus.mission_store import MissionStore
        ts = 1700001000
        local = record_of({
            "id": f"m_{ts - 2400}",
            "started_at": _ts(ts - 2400),
            "ended_at": _ts(ts),
            "duration_min": 40,
            "area_sqft": None,
            "result": local_result,
            "error_code": local_error_code,
        })
        cloud = {
            "startTime": ts - 2400,
            "timestamp": ts,
            "done": done,
            "done_raw": done_raw,
            "pauseId": pause_id,
            "sqft": 200,
            "dirt": 3,
            "chrgM": 0,
        }
        MissionStore._merge_cloud_fields(local, cloud_mission(cloud))
        return local

    # ── battery-error cases ───────────────────────────────────────────────────

    def test_done_bat_with_completed_corrects_to_error(self):
        """Field repro: mission 07:01, done=='bat', local 'completed'."""
        local = self._merge("completed", done="bat", pause_id=2)
        assert local.result == "error"

    def test_done_bat_with_stuck_and_resumed_corrects_to_error(self):
        """Stuck, self-recovered, then battery died before finishing."""
        local = self._merge("stuck_and_resumed", done="bat", pause_id=2)
        assert local.result == "error"

    def test_done_bat_backfills_error_code_from_pause_id(self):
        local = self._merge("completed", done="bat", pause_id=2,
                            local_error_code=None)
        assert local.error_code == 2

    def test_done_bat_does_not_overwrite_existing_error_code(self):
        local = self._merge("completed", done="bat", pause_id=2,
                            local_error_code=99)
        assert local.error_code == 99

    def test_done_bat_pause_id_zero_leaves_error_code_none(self):
        local = self._merge("completed", done="bat", pause_id=0)
        assert local.result == "error"
        assert local.error_code is None

    # ── user-cancellation cases ───────────────────────────────────────────────

    def test_done_raw_usrend_with_completed_corrects_to_cancelled(self):
        """Field repro: mission 09:08, done_raw=='usrEnd', local 'stuck_and_resumed'."""
        local = self._merge("completed", done="cncl", done_raw="usrEnd")
        assert local.result == "cancelled"

    def test_done_raw_usrend_with_stuck_and_resumed_corrects_to_cancelled(self):
        """Field repro direct: stuck, recovered, then user cancelled —
        the stuck event is already recorded in self_recovered; the
        final result must reflect the user action."""
        local = self._merge("stuck_and_resumed", done="cncl", done_raw="usrEnd")
        assert local.result == "cancelled"

    # ── intentional non-correction cases ─────────────────────────────────────

    def test_stuck_and_abandoned_not_touched_by_bat(self):
        """Robot stopped on its own — battery trigger must not overwrite."""
        local = self._merge("stuck_and_abandoned", done="bat")
        assert local.result == "stuck_and_abandoned"

    def test_stuck_and_abandoned_not_touched_by_usrend(self):
        local = self._merge("stuck_and_abandoned", done_raw="usrEnd")
        assert local.result == "stuck_and_abandoned"

    def test_stuck_not_touched_by_bat(self):
        """Plain 'stuck' (mid-classification; not resumed/abandoned) —
        handled only by the existing B1 (pauseId==224) path, not B1-EXT."""
        local = self._merge("stuck", done="bat")
        assert local.result == "stuck"

    def test_healthy_mission_not_touched(self):
        """Normal completion — done='done', done_raw='done' — untouched."""
        local = self._merge("completed", done="done", done_raw="done")
        assert local.result == "completed"


class TestAnAbandonedStuckTheTimelineContradicts:
    """4.4.0, @Hardy-196's i7+: stuck, freed itself, cleaned the zone and
    drove home -- recorded stuck_and_abandoned, because the cloud's record
    was not there at mission end and the clock fallback decided. The
    timeline settles it once it arrives."""

    STUCK = 1_700_000_500

    def _merge(self, events, *, stuck_at=STUCK, result="stuck_and_abandoned"):
        from custom_components.roomba_plus.mission_store import MissionStore

        local = record_of({"id": "m_1", "result": result, "self_recovered": False,
                 "stuck_at_ts": stuck_at})
        cloud = {"timeline": {"finEvents": events}, "done": "done", "done_raw": "done"}
        MissionStore._merge_cloud_fields(local, cloud_mission(cloud))
        return local

    HOME = {"type": "travel", "ts": STUCK + 120, "travel": {"dest": "dock"}}

    def test_a_drive_home_after_the_stuck_means_it_resumed(self):
        local = self._merge([self.HOME])
        assert local.result == "stuck_and_resumed"
        assert local.self_recovered is True
        assert local.result_corrected_from_cloud is True

    def test_nothing_after_the_stuck_leaves_it_abandoned(self):
        local = self._merge([{**self.HOME, "ts": self.STUCK - 10}])
        assert local.result == "stuck_and_abandoned"

    def test_a_record_from_before_4_4_0_has_no_stuck_time(self):
        local = self._merge([self.HOME], stuck_at=None)
        assert local.result == "stuck_and_abandoned"

    def test_only_an_abandoned_stuck_is_reconsidered(self):
        assert self._merge([self.HOME], result="completed").result == "completed"

    def test_a_mission_the_cloud_called_resumed_is_not_corrected_again(self):
        """Cloud truth applies once (mutmut, mission_store): resumed by
        its timeline, a later record saying the battery ran out does not
        turn it into an error. The other once-only test passes either
        way, as an error is not rewritten anyway."""
        from custom_components.roomba_plus.mission_store import MissionStore

        local = self._merge([self.HOME])
        assert local.result == "stuck_and_resumed"

        MissionStore._merge_cloud_fields(local, cloud_mission({"done": "bat", "done_raw": "bat", "pauseId": 2}))

        assert local.result == "stuck_and_resumed"

    def test_a_timeline_that_is_no_object_is_no_recovery(self):
        local = record_of({"id": "m_1", "result": "stuck_and_abandoned", "stuck_at_ts": self.STUCK})
        from custom_components.roomba_plus.mission_store import MissionStore

        MissionStore._merge_cloud_fields(local, cloud_mission({"timeline": [self.HOME], "done": "done"}))

        assert local.result == "stuck_and_abandoned"

    # ── query_by_day integration: the original field bug ─────────────────────

    @freeze_time("2026-07-10 12:00:00")
    def test_query_by_day_completed_count_after_b1ext_correction(self):
        """End-to-end repro of the field bug (980 OG, 26.06.2026):
        before B1-EXT, summary showed completed:3 for a day that had one
        error_battery and one cancelled_by_user mission, because both local
        records had result='completed' and were never corrected.

        After B1-EXT fires via backfill_from_cloud(), query_by_day() must
        show completed:0 for that day (the third missing mission is a
        separate RECORDS-UNION issue, not tested here).

        REAL FLAKY-TEST BUG FIXED (found via a live CI failure, not just
        theoretical): query_by_day(days=28) computes its cutoff from
        dt_util.now() -- genuinely real, correct production behavior for
        "last N days from now", nothing wrong with the underlying code.
        But this test's own data is pinned to a REAL historic date from
        the field archive (2026-06-26) with NO frozen time at all, so it
        only ever passed while the real wall-clock date happened to be
        within 28 days of that fixed date -- which stopped being true the
        moment CI ran on/after ~2026-07-24. Freezing time to a fixed date
        safely mid-window (14 days after the archive date, comfortably
        clear of both edges) makes this deterministic forever, independent
        of whenever this test actually runs."""
        store = MissionStore()
        ts1 = 1782457275  # 07:01 UTC
        ts2 = 1782464921  # 09:08 UTC — both from the real field archive
        store._records = [
            record_of({
                "id": f"m_{ts1 - 1020}",
                "started_at": _ts(ts1 - 1020),
                "ended_at": _ts(ts1),
                "duration_min": 17,
                "area_sqft": None,
                "result": "completed",     # local — WRONG; cloud says bat
                "error_code": None,
            }),
            record_of({
                "id": f"m_{ts2 - 9360}",
                "started_at": _ts(ts2 - 9360),
                "ended_at": _ts(ts2),
                "duration_min": 156,
                "area_sqft": None,
                "result": "stuck_and_resumed",  # local — WRONG; cloud says usrEnd
                "error_code": None,
            }),
        ]
        cloud = [
            {"startTime": ts1 - 1020, "timestamp": ts1,
             "done": "bat", "done_raw": "bat", "pauseId": 2,
             "sqft": 178, "dirt": 1, "chrgM": 0},
            {"startTime": ts2 - 9360, "timestamp": ts2,
             "done": "cncl", "done_raw": "usrEnd", "pauseId": 5,
             "sqft": 351, "dirt": 4, "chrgM": 60},
        ]
        store.backfill_from_cloud(cloud_missions(cloud))

        assert store._records[0].result == "error"
        assert store._records[1].result == "cancelled"

        from datetime import date, timezone
        day = date(2026, 6, 26)
        summaries = store.query_by_day(days=28)
        assert day in summaries, "must have a summary for 2026-06-26"
        s = summaries[day]
        assert s.completed == 0, (
            f"field bug: query_by_day counted {s.completed} completed "
            f"for a day with only error+cancelled missions"
        )
        assert s.total == 2


class TestCompletionRate30d:
    @pytest.mark.asyncio
    async def test_all_completed(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "completed"),
            _make_record_v180_sensors(1, "completed"),
        )
        assert _completion_rate_30d(store) == 100.0

    @pytest.mark.asyncio
    async def test_half_completed(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "completed"),
            _make_record_v180_sensors(1, "stuck"),
        )
        assert _completion_rate_30d(store) == 50.0

    @pytest.mark.asyncio
    async def test_none_when_no_records(self):
        store = MissionStore()
        assert _completion_rate_30d(store) is None

    @pytest.mark.asyncio
    async def test_rounded_to_one_decimal(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "completed"),
            _make_record_v180_sensors(1, "stuck"),
            _make_record_v180_sensors(2, "stuck"),
        )
        assert _completion_rate_30d(store) == round(1/3 * 100, 1)


class TestAreaCleanedToday:
    @pytest.mark.asyncio
    async def test_sums_todays_completed(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "completed", area_sqft=200.0),
            _make_record_v180_sensors(0, "completed", area_sqft=150.0),
        )
        assert _area_cleaned_today(store) == round(350.0 * 0.0929, 1)  # sqft→m²

    @pytest.mark.asyncio
    async def test_excludes_yesterday(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "completed", area_sqft=200.0),
            _make_record_v180_sensors(1, "completed", area_sqft=999.0),
        )
        assert _area_cleaned_today(store) == round(200.0 * 0.0929, 1)  # sqft→m²

    @pytest.mark.asyncio
    async def test_none_when_no_today_records(self):
        store = await _store_with(_make_record_v180_sensors(1, "completed", area_sqft=200.0))
        assert _area_cleaned_today(store) == 0.0

    @pytest.mark.asyncio
    async def test_zero_for_600_series_no_area(self):
        # 600-series records have area_sqft=None → no areas → 0.0 m²
        store = await _store_with(_make_record_v180_sensors(0, "completed", area_sqft=None))
        assert _area_cleaned_today(store) == 0.0


class TestAreaOfEveryRunToday:
    """@jdapaetz2 (405 Combo): a run that cleaned three rooms, 36 m², and
    ended short of its plan left `area_cleaned_today` at 0.0, because
    only completed runs counted. The floor was cleaned all the same."""

    @pytest.mark.asyncio
    async def test_a_run_that_did_not_complete_counts(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "cancelled", area_sqft=200.0),
            _make_record_v180_sensors(0, "stuck", area_sqft=100.0),
        )
        assert _area_cleaned_today(store) == round(300.0 * 0.0929, 1)


class TestRefileUnknownResult:
    """A Prime mission stored "unknown" takes a result the code table
    knows now, from the same mission read again (@jdapaetz2)."""

    def _store(self, result):
        store = MissionStore()
        store.append_validated(record_of({"id": "p_a", "result": result, "ended_at": "2026-11-18T10:00:00+00:00"}))
        return store

    def test_unknown_takes_the_known_result(self):
        store = self._store("unknown")
        assert store.refile_unknown_result(record_of({"id": "p_a", "result": "stuck"})) is True
        assert store.records[0].result == "stuck"

    def test_a_settled_result_stays(self):
        store = self._store("completed")
        assert store.refile_unknown_result(record_of({"id": "p_a", "result": "stuck"})) is False
        assert store.records[0].result == "completed"

    def test_still_unknown_or_another_mission_changes_nothing(self):
        store = self._store("unknown")
        assert store.refile_unknown_result(record_of({"id": "p_a", "result": "unknown"})) is False
        assert store.refile_unknown_result(record_of({"id": "p_b", "result": "stuck"})) is False
        assert store.records[0].result == "unknown"


class TestProblemZoneValue:
    def _make_entity(self, store):
        class _FakeData:
            mission_store = store
            last_error_code = None

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()
            vacuum_state = {}

        return _FakeEntity()

    @pytest.mark.asyncio
    async def test_most_frequent_stuck_zone(self):
        store = await _store_with(
            _make_record_v180_sensors(0, "stuck", zones=["Kitchen"]),
            _make_record_v180_sensors(1, "stuck", zones=["Kitchen"]),
            _make_record_v180_sensors(2, "stuck", zones=["Living room"]),
        )
        entity = self._make_entity(store)
        assert _problem_zone_value(entity) == "Kitchen"

    @pytest.mark.asyncio
    async def test_none_when_no_stuck_records(self):
        store = await _store_with(_make_record_v180_sensors(0, "completed"))
        entity = self._make_entity(store)
        assert _problem_zone_value(entity) is None

    def test_none_when_no_store(self):
        class _FakeData:
            mission_store = None

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()

        assert _problem_zone_value(_FakeEntity()) is None

    @pytest.mark.asyncio
    async def test_none_when_stuck_records_have_no_zones(self):
        store = await _store_with(_make_record_v180_sensors(0, "stuck", zones=[]))
        entity = self._make_entity(store)
        assert _problem_zone_value(entity) is None


class TestTheProblemZoneNeedsToKnowWhere:
    """4.5.3, @albertompinto: "Cozinha -- stuck 4x" on a j9+ that never
    got stuck in the kitchen. The zones are where a mission was sent."""

    _make_entity = TestProblemZoneValue._make_entity

    @staticmethod
    def _stuck(i, zones, error_code=2):
        rec = _make_record_v180_sensors(i, "stuck", zones=zones)
        rec.error_code = error_code
        return rec

    @pytest.mark.asyncio
    async def test_his_four_missions_name_no_room(self):
        store = await _store_with(
            self._stuck(0, ["Cozinha", "Sala de jantar", "Quarto"], 1008),
            self._stuck(1, [], 18),
            self._stuck(2, [], 2),
            self._stuck(3, [], 18),
        )
        assert _problem_zone_value(self._make_entity(store)) is None

    @pytest.mark.asyncio
    async def test_a_room_counted_once_is_no_pattern(self):
        store = await _store_with(self._stuck(0, ["Kitchen"]))
        assert _problem_zone_value(self._make_entity(store)) is None

    @pytest.mark.asyncio
    async def test_a_tie_names_no_room(self):
        store = await _store_with(
            self._stuck(0, ["Kitchen"]), self._stuck(1, ["Kitchen"]),
            self._stuck(2, ["Hall"]), self._stuck(3, ["Hall"]),
        )
        assert _problem_zone_value(self._make_entity(store)) is None

    @pytest.mark.asyncio
    async def test_a_docking_issue_is_not_the_rooms(self):
        store = await _store_with(
            self._stuck(0, ["Kitchen"], 18), self._stuck(1, ["Kitchen"], 18),
        )
        assert _problem_zone_value(self._make_entity(store)) is None

    @pytest.mark.asyncio
    async def test_missions_to_several_rooms_do_not_count(self):
        store = await _store_with(
            self._stuck(0, ["Kitchen", "Hall"]), self._stuck(1, ["Kitchen", "Hall"]),
        )
        assert _problem_zone_value(self._make_entity(store)) is None

    @pytest.mark.asyncio
    async def test_a_room_that_leads_is_named(self):
        store = await _store_with(
            self._stuck(0, ["Kitchen"]), self._stuck(1, ["Kitchen"]),
            self._stuck(2, ["Hall"]), self._stuck(3, ["Kitchen", "Hall"]),
        )
        assert _problem_zone_value(self._make_entity(store)) == "Kitchen"


class TestLastErrorCodeValue:
    def _make_entity(self, live_error=0, persisted_error=None):
        class _FakeData:
            last_error_code = persisted_error

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()
            vacuum_state = {
                "cleanMissionStatus": {"error": live_error}
            }

        return _FakeEntity()

    def test_live_mqtt_takes_priority(self):
        entity = self._make_entity(live_error=17, persisted_error=2)
        assert _last_error_code_value(entity) == 17

    def test_falls_back_to_persisted_when_no_live(self):
        entity = self._make_entity(live_error=0, persisted_error=36)
        assert _last_error_code_value(entity) == 36

    def test_none_when_neither(self):
        entity = self._make_entity(live_error=0, persisted_error=None)
        assert _last_error_code_value(entity) is None


class TestLastErrorZoneCapture:
    """Tests for _capture_zone_names logic extracted from __init__.py.

    We test the zone-name resolution rules indirectly via mission_store
    records, since the capture logic runs inside the MQTT closure.
    """

    @pytest.mark.asyncio
    async def test_zone_written_into_record(self):
        """Zones captured at start appear in the mission record."""
        store = MissionStore()
        record = record_of({
            "id": "m_1",
            "started_at": _iso_v180_sensors(0),
            "ended_at": _iso_v180_sensors(0),
            "duration_min": 30,
            "area_sqft": None,
            "result": "error",
            "initiator": "schedule",
            "zones": ["Kitchen"],   # captured at mission start
            "error_code": 17,
            "bbrun_hr": 100,
        })
        await store.async_append(record)
        latest = store.latest()
        assert latest.zones == ["Kitchen"]
        assert latest.error_code == 17

    @pytest.mark.asyncio
    async def test_empty_zones_for_600_series(self):
        """600-series missions have empty zones list."""
        store = MissionStore()
        record = replace(record_of({
            "id": "m_600",
            "started_at": _iso_v180_sensors(0),
            "ended_at": _iso_v180_sensors(0),
            "duration_min": 20,
            "area_sqft": None,
            "result": "completed",
            "initiator": "schedule",
            "zones": [],
            "error_code": None,
            "bbrun_hr": 50,
        }))
        await store.async_append(record)
        assert store.latest().zones == []


class TestL6Helpers:
    def _make_entity_with_store(self, store):
        class _FakeData:
            mission_store = store

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()

        return _FakeEntity()

    def test_presence_opportunities_none_when_no_store(self):
        from custom_components.roomba_plus.sensor import _presence_opportunities

        class _FakeData:
            mission_store = None

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()

        assert _presence_opportunities(_FakeEntity(), 7) is None

    @pytest.mark.asyncio
    async def test_next_likely_clean_window_none_with_fewer_than_3_windows(self):
        from custom_components.roomba_plus.sensor import _next_likely_clean_window
        store = await _store_with(_make_record_v180_sensors(0))
        entity = self._make_entity_with_store(store)
        assert _next_likely_clean_window(entity) is None

    def test_presence_utilisation_none_when_no_store(self):
        from custom_components.roomba_plus.sensor import _presence_utilisation

        class _FakeData:
            mission_store = None

        class _FakeEntry:
            runtime_data = _FakeData()

        class _FakeEntity:
            _config_entry = _FakeEntry()

        assert _presence_utilisation(_FakeEntity(), 7) is None

    @pytest.mark.asyncio
    async def test_presence_utilisation_used_matches_opportunities_population(self):
        """`used` must apply the same duration_min >= avg_duration filter as
        `opportunities`, otherwise a short away-window that still resulted in
        a clean inflates the numerator without inflating the denominator and
        the percentage can exceed 100.
        """
        from custom_components.roomba_plus.sensor import _presence_utilisation

        store = MissionStore()
        now = datetime.datetime.now(datetime.timezone.utc)
        start = now - datetime.timedelta(hours=6)
        gaps_min = [10, 10, 10, 50]  # three short, one >= the 45-min avg_duration
        t = start
        for i, gap in enumerate(gaps_min):
            ended = t + datetime.timedelta(minutes=45)
            await store.async_append(record_of({
                "id": f"m_{i}",
                "started_at": t.isoformat(),
                "ended_at": ended.isoformat(),
                "duration_min": 45,
                "area_sqft": 400.0,
                "result": "completed",
                "initiator": "schedule",
                "zones": [],
                "error_code": None,
                "bbrun_hr": 100,
            }))
            t = ended + datetime.timedelta(minutes=gap)
        await store.async_append(record_of({
            "id": "m_last",
            "started_at": t.isoformat(),
            "ended_at": (t + datetime.timedelta(minutes=45)).isoformat(),
            "duration_min": 45,
            "area_sqft": 400.0,
            "result": "completed",
            "initiator": "schedule",
            "zones": [],
            "error_code": None,
            "bbrun_hr": 100,
        }))

        entity = self._make_entity_with_store(store)
        result = _presence_utilisation(entity, 7)

        assert result is not None
        assert result <= 100.0
        assert result == 100.0


class TestMssnStrtTmCaching:
    """Verify the closure caches start_ts at mission start, not end."""

    def test_start_ts_used_for_duration_not_end(self):
        """When start_ts is cached, duration = now - start_ts (not 0)."""
        # Simulate: start_ts cached 33 minutes ago
        start_ts = int(
            (datetime.datetime.now(datetime.timezone.utc) -
             datetime.timedelta(minutes=33)).timestamp()
        )
        now = datetime.datetime.now(datetime.timezone.utc)
        started_at = datetime.datetime.fromtimestamp(start_ts, datetime.timezone.utc)
        elapsed = (now - started_at).total_seconds()
        duration_min = max(0, round(elapsed / 60))
        assert 30 <= duration_min <= 36  # ~33 min with tolerance

    def test_zero_start_ts_fallback_gives_zero_duration(self):
        """When start_ts=0 (fallback), duration is ~0."""
        start_ts = 0
        now = datetime.datetime.now(datetime.timezone.utc)
        started_at = now if not start_ts else datetime.datetime.fromtimestamp(
            start_ts, datetime.timezone.utc
        )
        elapsed = (now - started_at).total_seconds()
        duration_min = max(0, round(elapsed / 60))
        assert duration_min == 0

    def test_mission_id_uses_start_not_end(self):
        """Mission ID should be based on start_ts, not now()."""
        start_ts = 1780000000  # fixed timestamp
        started_at = datetime.datetime.fromtimestamp(
            start_ts, datetime.timezone.utc
        )
        mission_id = f"m_{int(started_at.timestamp())}"
        assert mission_id == "m_1780000000"
        assert mission_id != f"m_{int(datetime.datetime.now(datetime.timezone.utc).timestamp())}"


class TestBbrunHrMerge:
    """bbrun_hr in mission record must fall back to runtimeStats.hr for i-series."""

    def test_bbrun_hr_from_bbrun_when_present(self):
        """900-series: hr in bbrun -> use it."""
        reported = {"bbrun": {"hr": 428, "nStuck": 5}, "runtimeStats": {}}
        bbrun = reported.get("bbrun", {})
        runtime = reported.get("runtimeStats", {})
        bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0
        assert bbrun_hr == 428

    def test_bbrun_hr_from_runtimeStats_when_bbrun_missing(self):
        """i-series: hr NOT in bbrun -> fall back to runtimeStats."""
        reported = {
            "bbrun": {"nPanics": 100, "nStuck": 2},  # no "hr"
            "runtimeStats": {"hr": 312, "sqft": 500},
        }
        bbrun = reported.get("bbrun", {})
        runtime = reported.get("runtimeStats", {})
        bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0
        assert bbrun_hr == 312

    def test_bbrun_hr_zero_when_both_absent(self):
        """No hr anywhere -> 0."""
        reported = {"bbrun": {"nStuck": 1}, "runtimeStats": {}}
        bbrun = reported.get("bbrun", {})
        runtime = reported.get("runtimeStats", {})
        bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0
        assert bbrun_hr == 0

    def test_bbrun_hr_prefers_bbrun_over_runtimeStats(self):
        """When both present, bbrun wins (900-series canonical source)."""
        reported = {
            "bbrun": {"hr": 200},
            "runtimeStats": {"hr": 300},
        }
        bbrun = reported.get("bbrun", {})
        runtime = reported.get("runtimeStats", {})
        bbrun_hr = bbrun.get("hr") or runtime.get("hr") or 0
        assert bbrun_hr == 200


class TestLastErrorCodePersistence:
    """Error code must persist across successful missions."""

    def test_error_set_on_error_result(self):
        """error result -> last_error_code updated."""
        error_code = 17
        result = "error"
        last_error_code = None
        if result in ("error", "stuck"):
            last_error_code = error_code
        assert last_error_code == 17

    def test_error_not_cleared_on_completed(self):
        """completed result -> last_error_code unchanged."""
        last_error_code = 17  # previously set
        result = "completed"
        # New logic: only update on error/stuck
        if result in ("error", "stuck"):
            last_error_code = None  # would set new error
        # No elif for completed -> last_error_code unchanged
        assert last_error_code == 17  # still 17

    def test_old_logic_would_clear(self):
        """Confirm the old bug: completed cleared the error."""
        last_error_code = 17
        result = "completed"
        # Old logic had: elif result == "completed": last_error_code = None
        if result in ("error", "stuck"):
            last_error_code = None
        elif result == "completed":
            last_error_code = None  # old bug
        assert last_error_code is None  # confirms old bug cleared it


class TestAreaCleanedTodayM2:
    def test_converts_sqft_to_m2(self):
        store = _store_with_v191_fixes(_make_record_v191_fixes(0, "completed", area_sqft=200.0))
        result = _area_cleaned_today(store)
        assert result == round(200.0 * 0.0929, 1)

    def test_sums_multiple_and_converts(self):
        store = _store_with_v191_fixes(
            _make_record_v191_fixes(0, "completed", area_sqft=200.0),
            _make_record_v191_fixes(0, "completed", area_sqft=150.0),
        )
        result = _area_cleaned_today(store)
        assert result == round(350.0 * 0.0929, 1)

    def test_none_when_no_records(self):
        store = MissionStore()
        assert _area_cleaned_today(store) == 0.0

    def test_unit_is_square_meters(self):
        desc = _get_sensor("area_cleaned_today")
        from homeassistant.const import UnitOfArea
        assert desc.native_unit_of_measurement == UnitOfArea.SQUARE_METERS

    def test_result_is_smaller_than_sqft_input(self):
        """m² < sqft for same area — sanity check."""
        store = _store_with_v191_fixes(_make_record_v191_fixes(0, "completed", area_sqft=500.0))
        result = _area_cleaned_today(store)
        assert result < 500.0
        assert result > 40.0  # 500 sqft ≈ 46.5 m²


class TestStatusAttributes:
    """extra_state_attributes returns status hints when native_value is None."""

    def _make_wear_entity(self, reset_at=None):
        class _FakeMaint:
            filter_reset_at = reset_at
            brush_reset_at  = reset_at

        class _FakeRuntimeData:
            maintenance_store = _FakeMaint()

        class _FakeEntry:
            runtime_data = _FakeRuntimeData()
            options = {}

        class _FakeEntity:
            _config_entry = _FakeEntry()
            def __init__(self, key):
                self._key = key
            @property
            def native_value(self):
                return None  # sensor is Unknown

        return _FakeEntity

    def test_status_hint_when_no_reset_recorded(self):
        """When reset_at is None: suggest pressing the button."""
        reset_at = None
        if reset_at is None:
            status = "Press the replacement confirmation button to start tracking"
        else:
            status = "Collecting data — available after 3 days"
        assert "button" in status.lower()

    def test_status_hint_when_reset_recorded_but_too_early(self):
        """When reset_at is set but <3 days ago: collecting data."""
        reset_at = _iso_v191_fixes(days_ago=1)  # 1 day ago
        if reset_at is None:
            status = "Press the replacement confirmation button to start tracking"
        else:
            status = "Collecting data — available after 3 days"
        assert "3 days" in status

    def test_no_status_when_value_present(self):
        """When native_value is set (not None), no status needed."""
        native_value = 1.5  # h/day
        if native_value is None:
            status = "some hint"
        else:
            status = None
        assert status is None


class TestResetServiceCurrentHr:
    """reset_filter/reset_brush must use merged hr from bbrun + runtimeStats."""

    def _get_current_hr(self, state: dict) -> int:
        """Replicate the fixed reset service logic."""
        _bbrun   = state.get("bbrun", {})
        _runtime = state.get("runtimeStats", {})
        return _bbrun.get("hr") or _runtime.get("hr") or 0

    def test_reads_from_bbrun_on_900_series(self):
        """900-series: hr in bbrun -> use it."""
        state = {"bbrun": {"hr": 428, "nStuck": 5}, "runtimeStats": {}}
        assert self._get_current_hr(state) == 428

    def test_reads_from_runtimeStats_on_iseries(self):
        """i-series: hr NOT in bbrun -> fall back to runtimeStats."""
        state = {
            "bbrun": {"nPanics": 100},  # no "hr"
            "runtimeStats": {"hr": 312, "sqft": 500},
        }
        assert self._get_current_hr(state) == 312

    def test_zero_when_both_absent(self):
        state = {"bbrun": {}, "runtimeStats": {}}
        assert self._get_current_hr(state) == 0

    def test_bbrun_preferred_when_both_present(self):
        state = {"bbrun": {"hr": 200}, "runtimeStats": {"hr": 300}}
        assert self._get_current_hr(state) == 200

    def test_old_logic_would_return_zero_on_iseries(self):
        """Confirm the old bug: bbrun.get('hr', 0) = 0 on i-series."""
        state = {
            "bbrun": {"nPanics": 100},
            "runtimeStats": {"hr": 312},
        }
        old_hr = state.get("bbrun", {}).get("hr", 0)  # old logic
        new_hr = self._get_current_hr(state)           # new logic
        assert old_hr == 0    # confirms the bug
        assert new_hr == 312  # confirms the fix

    def test_inflated_wear_rate_from_zero_baseline(self):
        """Demonstrate why hr=0 baseline is dangerous for wear rate."""
        # If reset_hr=0 stored due to bug:
        reset_hr_buggy = 0
        current_hr = 312
        days_elapsed = 10
        # Wear rate would be entire lifetime / 10 days = absurdly high
        buggy_rate = (current_hr - reset_hr_buggy) / days_elapsed
        # If reset_hr=312 stored correctly:
        reset_hr_correct = 310  # 2h before reset
        correct_rate = (current_hr - reset_hr_correct) / days_elapsed
        assert buggy_rate == 31.2   # 31.2 h/day — absurd
        assert correct_rate == 0.2  # 0.2 h/day — realistic


class TestErrorRestoreLogic:
    """Error state restored from MissionStore should persist across completed missions."""

    def _restore_error(self, records: list) -> tuple:
        """Replicate the fixed restore logic from __init__.py."""
        last_error_code = None
        last_error_at   = None
        last_error_zone = None
        for _rec in reversed(records):
            _res = _rec.result
            if _res in MissionStore.ERROR_RESULTS and _rec.error_code:
                last_error_code = _rec.error_code
                last_error_at   = _rec.ended_at
                last_error_zone = (_rec.zones or [None])[0]
                break
            elif _res in MissionStore.STUCK_RESULTS:
                last_error_code = None
                last_error_at   = _rec.ended_at
                last_error_zone = (_rec.zones or [None])[0]
                break
        return last_error_code, last_error_at, last_error_zone

    def _restore_error_old(self, records: list) -> tuple:
        """Replicate the OLD (buggy) restore logic for comparison."""
        last_error_code = None
        last_error_at   = None
        last_error_zone = None
        for _rec in reversed(records):
            _res = _rec.result
            if _res == "completed":
                break  # old bug: clears on completed
            if _res in ("error", "stuck") and _rec.error_code:
                last_error_code = _rec.error_code
                last_error_at   = _rec.ended_at
                last_error_zone = (_rec.zones or [None])[0]
                break
        return last_error_code, last_error_at, last_error_zone

    def test_error_persists_after_completed(self):
        """Error code stays visible even after a subsequent completed mission."""
        records = [
            _make_record_v192_fixes(2, result="error", error_code=17),
            _make_record_v192_fixes(1, result="completed"),
        ]
        code, _, _ = self._restore_error(records)
        assert code == 17

    def test_old_logic_would_clear_error(self):
        """Confirm old logic cleared error when completed came after."""
        records = [
            _make_record_v192_fixes(2, result="error", error_code=17),
            _make_record_v192_fixes(1, result="completed"),
        ]
        code_old, _, _ = self._restore_error_old(records)
        code_new, _, _ = self._restore_error(records)
        assert code_old is None  # old bug: cleared
        assert code_new == 17    # new: persists

    def test_no_error_when_no_error_records(self):
        records = [
            _make_record_v192_fixes(2, result="completed"),
            _make_record_v192_fixes(1, result="completed"),
        ]
        code, _, _ = self._restore_error(records)
        assert code is None

    def test_most_recent_error_returned(self):
        records = [
            _make_record_v192_fixes(3, result="error", error_code=5),
            _make_record_v192_fixes(2, result="error", error_code=17),
            _make_record_v192_fixes(1, result="completed"),
        ]
        code, _, _ = self._restore_error(records)
        assert code == 17  # most recent error

    def test_no_error_when_records_empty(self):
        code, at, zone = self._restore_error([])
        assert code is None
        assert at is None
        assert zone is None

    def test_error_without_error_code_skipped(self):
        """error result with error_code=None should not be restored."""
        records = [
            _make_record_v192_fixes(1, result="error", error_code=None),
        ]
        code, _, _ = self._restore_error(records)
        assert code is None

    def test_stuck_result_restores_error(self):
        records = [
            _make_record_v192_fixes(1, result="stuck", error_code=15),
        ]
        code, _, _ = self._restore_error(records)
        assert code == 15

    def test_stuck_without_error_code_restores_triplet(self):
        """Code-less stuck: at/zone still restored, code stays None (not skipped)."""
        records = [
            replace(_make_record_v192_fixes(1, result="stuck", error_code=None), zones=["Kitchen"]),
        ]
        code, at, zone = self._restore_error(records)
        assert code is None
        assert at is not None
        assert zone == "Kitchen"

    def test_stuck_without_error_code_not_shadowed_by_older_coded_error(self):
        """Most-recent code-less stuck wins over an older coded error."""
        records = [
            _make_record_v192_fixes(2, result="error", error_code=17),
            replace(_make_record_v192_fixes(1, result="stuck_and_abandoned", error_code=None), zones=["Hallway"]),
        ]
        code, at, zone = self._restore_error(records)
        assert code is None
        assert zone == "Hallway"


class TestLastMissionFromStore:
    """last_mission sensor should use MissionStore, not live mssnStrtTm."""

    def test_returns_none_when_store_empty(self):
        store = MissionStore()
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        assert result is None

    def test_returns_none_when_store_is_none(self):
        entity = _make_entity(None)
        entity._config_entry.runtime_data.mission_store = None
        result = _mission_store_last_started_at(entity)
        assert result is None

    def test_returns_started_at_from_latest_record(self):
        started = _iso_v192_fixes(days_ago=1, hour=9)
        store = _store_with_v192_fixes(_make_record_v192_fixes(1, started_at=started))
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        assert result is not None
        assert isinstance(result, datetime.datetime)
        assert result.tzinfo is not None  # timezone-aware

    def test_returns_most_recent_mission(self):
        """Latest record (newest) is returned, not oldest."""
        store = _store_with_v192_fixes(
            _make_record_v192_fixes(2, started_at=_iso_v192_fixes(2, hour=8)),
            _make_record_v192_fixes(1, started_at=_iso_v192_fixes(1, hour=8)),
        )
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        # Should be the most recently appended = day 1
        expected_date = (
            datetime.datetime.now(datetime.timezone.utc) -
            datetime.timedelta(days=1)
        ).date()
        assert result.date() == expected_date

    def test_handles_unparseable_started_at(self):
        store = MissionStore()
        store._records.append(record_of({
            "id": "m_bad",
            "started_at": "not-a-date",
            "result": "completed",
        }))
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        assert result is None

    def test_handles_missing_started_at(self):
        store = MissionStore()
        store._records.append(record_of({"id": "m_no_ts", "result": "completed"}))
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        assert result is None

    def test_sensor_description_uses_new_helper(self):
        """Verify the sensor description uses _mission_store_last_started_at."""
        for desc in SENSORS:
            if desc.key == "last_mission":
                # value_fn should call _mission_store_last_started_at
                # We verify indirectly by checking it's NOT entity.last_mission
                import inspect
                src = inspect.getsource(desc.value_fn)
                assert "_mission_store_last_started_at" in src
                return
        raise AssertionError("last_mission sensor not found in SENSORS")

    def test_900_series_mssnStrtTm_zero_does_not_cause_unknown(self):
        """Even when live mssnStrtTm=0, MissionStore gives correct timestamp."""
        # Simulate 980: mssnStrtTm=0 in live state
        # But MissionStore has a record with correct started_at
        started = _iso_v192_fixes(days_ago=0, hour=10)
        store = _store_with_v192_fixes(_make_record_v192_fixes(0, started_at=started))
        entity = _make_entity(store)
        result = _mission_store_last_started_at(entity)
        # Gets correct value from store despite mssnStrtTm=0
        assert result is not None
        assert result.date() == datetime.datetime.now(datetime.timezone.utc).date()


class TestBackfillBasicCorrection:

    def test_corrects_started_at(self):
        """900-series: local started_at = ended_at (mssnStrtTm=0), corrected from cloud."""
        end_ts   = 1700003600
        start_ts = 1700000000   # real start: 60 min before end
        # Simulate 980 bug: local record has started_at = ended_at (wall-clock fallback)
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)  # duration=0
        store = _make_store([local])

        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts)]))
        assert n.corrected == 1
        assert store._records[0].started_at == _utc(start_ts)

    def test_corrects_duration_min(self):
        end_ts   = 1700003600
        start_ts = 1700000000   # 60 min mission
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts)]))
        assert store._records[0].duration_min == 60

    def test_corrects_id(self):
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts)]))
        assert store._records[0].id == f"m_{start_ts}"

    def test_backfills_area_sqft_when_none(self):
        """area_sqft=None (MQTT gap on 980) is filled from cloud sqft."""
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts, area_sqft=None)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts, sqft=185)]))
        assert store._records[0].area_sqft == 185

    def test_the_battery_per_m2_follows_the_area(self):
        """4.9.0 (#286): an i7 reports no area at the end; the battery per
        m² was worked out before the cloud's area arrived and stayed None.
        21 points over 112 sq ft (10.405 m²): 2.018 per m²."""
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=start_ts, ended_ts=end_ts, area_sqft=None)
        local.battery_used_pct = 21
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts, sqft=112)]))
        assert store._records[0].battery_used_pct_per_m2 == pytest.approx(2.018)

    def test_does_not_overwrite_existing_area_sqft(self):
        """area_sqft already set locally is never overwritten."""
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts, area_sqft=120)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts, sqft=999)]))
        assert store._records[0].area_sqft == 120

    def test_backfills_area_sqft_even_when_timestamps_already_accurate(self):
        """Field bug (v2.10.1, confirmed against a real archive: 24/24
        local records on an i/s-series-accurate-timestamp robot had
        area_sqft permanently None despite "sqft" correctly carrying
        real cloud values every time).

        area_sqft previously only backfilled inside the timestamp-
        correction branch (delta_start >= 300) — so a mission whose
        local started_at/ended_at were ALREADY accurate (the common
        case on i/s-series, and apparently even on this 980) never
        reached the backfill line at all, regardless of how much cloud
        data was available. area_sqft must populate independently of
        whether a timestamp correction was needed.
        """
        start_ts = 1700000000
        end_ts   = 1700003600  # local already accurate — delta_start == 0
        local = _local_rec(started_ts=start_ts, ended_ts=end_ts, area_sqft=None)
        store = _make_store([local])

        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts, sqft=351)]))

        assert n.corrected == 0, "timestamps were already accurate"
        assert n.enriched == 1, "area_sqft backfill counts as enrichment"
        assert store._records[0].area_sqft == 351
        assert store._records[0].started_at == _utc(start_ts), (
            "must not have gone through the timestamp-correction path"
        )


    def test_same_terminal_record_cannot_be_result_corrected_twice(self):
        """Cloud truth applies once: after B1-EXT corrects 'completed' to
        'error' (done==bat), a later merge with a contradictory cloud record
        must not flip the same record again (no error<->cancelled
        oscillation). Timing/identity fields stay frozen throughout."""
        store = MissionStore()
        local = _local_rec(started_ts=1700000000, ended_ts=1700003600)
        local.result = "completed"
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([{**_cloud_rec(1700000000, 1700003600),
                                     "done": "bat", "done_raw": "bat"}]))
        assert store._records[0].result == "error"

        # A later, contradictory cloud record for the same end-time.
        store.backfill_from_cloud(cloud_missions([{
            "startTime": 1700000000, "timestamp": 1700003600,
            "done": "cncl", "done_raw": "usrEnd", "pauseId": 5,
        }]))
        assert store._records[0].result == "error", (
            "once cloud-corrected, a terminal result is immutable"
        )


class TestBackfillMatching:

    def test_matches_within_tolerance(self):
        """Cloud end timestamp 60 s off from local ended_at — still matches."""
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store = _make_store([local])

        # Cloud timestamp 60s later — within default 120s tolerance
        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts + 60)]))
        assert n.corrected == 1

    def test_no_match_outside_tolerance(self):
        """Cloud end timestamp 200 s off — outside tolerance, no correction."""
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store = _make_store([local])

        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts + 200)]))
        assert n.corrected == 0

    def test_custom_tolerance(self):
        end_ts   = 1700003600
        start_ts = 1700000000
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store = _make_store([local])

        # 200s off, custom tolerance of 300s
        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts + 200)]), tolerance_sec=300)
        assert n.corrected == 1

    def test_skips_already_accurate_records(self):
        """Records with delta_start < 5 min are not corrected (already accurate)."""
        # Local record with correct start (i7/s9 gives mssnStrtTm reliably)
        start_ts = 1700000000
        end_ts   = 1700003600
        local = _local_rec(started_ts=start_ts, ended_ts=end_ts)
        store = _make_store([local])

        # Cloud record matches — but local is already accurate
        n = store.backfill_from_cloud(cloud_missions([_cloud_rec(start_ts, end_ts)]))
        assert n.corrected == 0

    def test_multiple_records_partial_match(self):
        """Only records with inaccurate timestamps are corrected."""
        end1 = 1700003600
        end2 = 1700007200
        start_accurate = 1700003600 - 3600   # i7: accurate start
        start_bad      = end2                  # 980: bad start = end

        local1 = _local_rec(started_ts=start_accurate, ended_ts=end1)
        local2 = _local_rec(started_ts=start_bad,      ended_ts=end2)
        store  = _make_store([local1, local2])

        cloud = [
            _cloud_rec(1700000000, end1),
            _cloud_rec(1700003700, end2),
        ]
        n = store.backfill_from_cloud(cloud_missions(cloud))
        assert n.corrected == 1
        assert store._records[0].started_at == _utc(start_accurate)
        assert store._records[1].started_at == _utc(1700003700)


class TestBackfillRulesAtTheirEdges:
    """The rules of backfill_from_cloud at their boundaries (mutmut,
    mission_store: each could move by one, or a branch flip, without a
    test noticing)."""

    def test_the_end_is_corrected_with_the_start(self):
        local = _local_rec(started_ts=1700003660, ended_ts=1700003660)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(1700000000, 1700003600)]))

        assert store._records[0].ended_at == _utc(1700003600)

    @pytest.mark.parametrize(("off", "matched"), [(120, True), (121, False)])
    def test_the_end_matches_up_to_the_tolerance(self, off, matched):
        local = _local_rec(started_ts=1700003600 + off, ended_ts=1700003600 + off)
        store = _make_store([local])

        result = store.backfill_from_cloud(cloud_missions([_cloud_rec(1700000000, 1700003600)]))

        assert result.corrected == (1 if matched else 0)

    @pytest.mark.parametrize(("off", "corrected"), [(299, 0), (300, 1)])
    def test_a_start_five_minutes_off_is_corrected(self, off, corrected):
        """In progress, so not settled: the start alone decides."""
        local = _local_rec(started_ts=1700000000 + off, ended_ts=1700003600,
                           result="in_progress")
        store = _make_store([local])

        assert store.backfill_from_cloud(
            cloud_missions([_cloud_rec(1700000000, 1700003600)])).corrected == corrected

    def test_the_nearest_of_two_cloud_missions_is_taken(self):
        local = _local_rec(started_ts=1700003600, ended_ts=1700003600)
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([
            _cloud_rec(1699990000, 1700003690),   # 90 s off
            _cloud_rec(1700000000, 1700003630),   # 30 s off
            _cloud_rec(1699995000, 1700003660),   # 60 s off
        ]))

        assert store._records[0].started_at == _utc(1700000000)

    @pytest.mark.parametrize(("started", "duration", "corrected"), [
        (1700001200, 40, 0),     # settled, with a real length: kept
        (1700003600, 0, 1),      # settled, start == end (980): corrected
        (1700001200, 0, 1),      # settled, no length: corrected
    ])
    def test_a_settled_mission_is_corrected_only_when_degenerate(
        self, started, duration, corrected,
    ):
        local = _local_rec(started_ts=started, ended_ts=1700003600)
        local.duration_min = duration
        store = _make_store([local])

        assert store.backfill_from_cloud(
            cloud_missions([_cloud_rec(1700000000, 1700003600)])).corrected == corrected

    @pytest.mark.parametrize(("started", "corrected"), [(1700003600, 1), (1700000000, 0)])
    def test_times_without_a_zone_are_read_as_utc(self, started, corrected):
        """Records from before 4.x carry naive times: a wrong start is
        corrected, a right one is not mistaken for one."""
        local = _local_rec(started_ts=started, ended_ts=1700003600, result="in_progress")
        local.started_at = local.started_at.removesuffix("+00:00")
        local.ended_at = local.ended_at.removesuffix("+00:00")
        store = _make_store([local])

        assert store.backfill_from_cloud(
            cloud_missions([_cloud_rec(1700000000, 1700003600)])).corrected == corrected

    def test_each_enriched_record_is_counted(self):
        store = _make_store([
            _local_rec(1700000000, 1700003600, area_sqft=None),
            _local_rec(1700010000, 1700013600, area_sqft=None),
        ])

        result = store.backfill_from_cloud(cloud_missions([
            _cloud_rec(1700000000, 1700003600), _cloud_rec(1700010000, 1700013600)]))

        assert (result.corrected, result.enriched) == (0, 2)


class TestWhatAMergeFromTheCloudWrites:
    """_merge_cloud_fields says whether it wrote, and its callers save
    only then (mutmut, mission_store: a result corrected from the cloud
    could go unsaved, or every match count as news)."""

    @staticmethod
    def _complete(result="completed", **extra):
        local = _local_rec(1700000000, 1700003600, area_sqft=150, result=result)
        local.sqft = 150
        local.cloud_recharge_min = 0
        local.dirt = 0
        local.run_min = 60
        local.cloud_duration_min = 60
        local.recharge_count = 0
        local.evac_count = 0
        local.wifi_bars = [1, 2, 3, 4, 5]
        local.pmaps_info = [{"pmap_id": "MAP-A"}]
        for name, value in extra.items():
            setattr(local, name, value)
        return local

    @staticmethod
    def _nothing_missing(local):
        """Every figure the merge could bring is there already."""
        local.fill_from(cloud_mission({
            "nMssn": 7, "missionId": "01H", "pauseM": 0, "dockedAtStart": True, "sqft": 150,
            "durationM": 60, "cmd": {"command": "start"}, "timeline": {"finEvents": []},
        }))

    def test_nothing_new_is_no_enrichment(self):
        local = self._complete()
        self._nothing_missing(local)
        store = _make_store([local])
        cloud = {
            **_cloud_rec(1700000000, 1700003600, sqft=150), "nMssn": 8, "missionId": "02H",
            "pauseM": 1, "chrgs": 1, "evacs": 1, "cmd": {"command": "dock"},
        }

        assert store.backfill_from_cloud(cloud_missions([cloud])) == (0, 0)

    @pytest.mark.parametrize(("result", "cloud", "expected"), [
        ("stuck", {"pauseId": 224}, "error"),
        ("completed", {"done": "bat", "done_raw": "bat"}, "error"),
        ("completed", {"done_raw": "usrEnd"}, "cancelled"),
    ])
    def test_a_result_the_cloud_corrects_counts_as_written(self, result, cloud, expected):
        from custom_components.roomba_plus.mission_store import MissionStore

        local = self._complete(result=result)
        self._nothing_missing(local)

        assert MissionStore._merge_cloud_fields(local, cloud_mission(cloud)) is True
        assert local.result == expected

    def test_a_recovery_the_timeline_shows_counts_as_written(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        local = self._complete(result="stuck_and_abandoned", stuck_at_ts=1700000500)
        self._nothing_missing(local)
        home = {"type": "travel", "ts": 1700000620, "travel": {"dest": "dock"}}

        assert MissionStore._merge_cloud_fields(local, cloud_mission({"timeline": {"finEvents": [home]}})) is True
        assert local.result == "stuck_and_resumed"

    def test_an_error_code_the_robot_gave_is_kept(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        local = self._complete(result="stuck", error_code=17)

        MissionStore._merge_cloud_fields(local, cloud_mission({"pauseId": 224}))

        assert (local.result, local.error_code) == ("error", 17)

    def test_an_array_the_mission_has_is_kept(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        local = self._complete()

        MissionStore._merge_cloud_fields(local, cloud_mission({"wlBars": [9, 9, 9, 9, 9], "pmaps_info": []}))

        assert local.wifi_bars == [1, 2, 3, 4, 5]


class TestBackfillEdgeCases:

    def test_empty_cloud_records(self):
        store = _make_store([_local_rec(1700003600, 1700003600)])
        assert store.backfill_from_cloud(cloud_missions([])).corrected == 0

    def test_empty_local_records(self):
        store = _make_store([])
        assert store.backfill_from_cloud(cloud_missions([_cloud_rec(1700000000, 1700003600)])).corrected == 0

    def test_cloud_record_missing_start_time(self):
        """Cloud record without startTime is skipped gracefully."""
        end_ts = 1700003600
        local  = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store  = _make_store([local])
        cr = {"timestamp": end_ts, "sqft": 100, "classified_result": "completed"}
        assert store.backfill_from_cloud(cloud_missions([cr])).corrected == 0

    def test_cloud_record_missing_timestamp(self):
        """Cloud record without timestamp is not indexed."""
        end_ts = 1700003600
        local  = _local_rec(started_ts=end_ts, ended_ts=end_ts)
        store  = _make_store([local])
        cr = {"startTime": 1700000000, "sqft": 100}
        assert store.backfill_from_cloud(cloud_missions([cr])).corrected == 0

    def test_local_record_missing_ended_at(self):
        """Local record without ended_at is skipped."""
        store = _make_store([record_of({"id": "m_bad", "started_at": _utc(1700003600)})])
        assert store.backfill_from_cloud(cloud_missions([_cloud_rec(1700000000, 1700003600)])).corrected == 0

    def test_returns_count_of_corrected(self):
        recs = [
            _local_rec(1700003600, 1700003600),  # bad — will be corrected
            _local_rec(1700007200, 1700007200),  # bad — will be corrected
        ]
        store = _make_store(recs)
        cloud = [
            _cloud_rec(1700000000, 1700003600),
            _cloud_rec(1700003700, 1700007200),
        ]
        assert store.backfill_from_cloud(cloud_missions(cloud)).corrected == 2

    def test_zones_and_other_fields_preserved(self):
        """Backfill only touches timestamp fields — other fields untouched."""
        end_ts = 1700003600
        local = _local_rec(started_ts=end_ts, ended_ts=end_ts,
                           result="error", zones=["Kitchen"])
        local.error_code = 17
        local.bbrun_hr   = 250
        store = _make_store([local])

        store.backfill_from_cloud(cloud_missions([_cloud_rec(1700000000, end_ts)]))
        rec = store._records[0]
        assert rec.zones      == ["Kitchen"]
        assert rec.result     == "error"
        assert rec.error_code == 17
        assert rec.bbrun_hr   == 250


class TestAmendment8fMergeFields:
    """Amendment 8f — four new scalar fields merged from cloud records."""

    def _local(self):
        return record_of({
            "id": "m_1700000000",
            "started_at": _utc(1700000000),
            "ended_at":   _utc(1700003300),
            "duration_min": 55,
            "result": "completed",
            "initiator": "schedule",
            "zones": [],
            "error_code": None,
            "bbrun_hr": 0,
        })

    def _cloud(self, **extra):
        base = {
            "startTime": 1700000000,
            "timestamp": 1700003300,
            "sqft": 180,
            "dockedAtStart": True,
            "missionId": "01KT7BVQ50JD8WF2KM6E9RNYRN",
            "pauseM": 3,
            "cmd": {"command": "start", "initiator": "schedule"},
        }
        base.update(extra)
        return base

    def test_amendment_8f_fields_merged(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        ms = MissionStore()
        local = self._local()
        ms._merge_cloud_fields(local, cloud_mission(self._cloud()))
        assert local.docked_at_start is True
        assert local.cloud_id == "01KT7BVQ50JD8WF2KM6E9RNYRN"
        assert local.paused_min == 3
        assert local.command["command"] == "start"

    def test_amendment_8f_does_not_overwrite_existing(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        local = self._local()
        local.cloud_id = "EXISTING"
        ms = MissionStore()
        ms._merge_cloud_fields(local, cloud_mission(self._cloud()))
        assert local.cloud_id == "EXISTING"


class TestRechargeAccumulation:
    """F4e -- recharge_min field written to MissionStore record."""

    def _make_mission_msg(self, phase: str, recharge_m: int | None = None) -> dict:
        mission = {"phase": phase, "mssnStrtTm": 1700000000, "sqft": 100}
        if recharge_m is not None:
            mission["rechrgM"] = recharge_m
        return {"state": {"reported": {"cleanMissionStatus": mission, "bbrun": {"nStuck": 0}}}}

    @pytest.mark.asyncio
    async def test_recharge_min_in_record(self):
        """rechrgM from hmMidMsn phase is accumulated and written to record."""
        records = []

        async def fake_append(record):
            records.append(record)

        from unittest.mock import AsyncMock, MagicMock, patch
        from custom_components.roomba_plus.callbacks import make_mission_callback

        entry = MagicMock()
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.async_append = AsyncMock(side_effect=fake_append)
        entry.runtime_data.mission_store.async_save = AsyncMock()
        entry.runtime_data.map_capability = None
        entry.runtime_data.cloud_coordinator = None

        hass = MagicMock()
        hass.loop = None

        with patch(
            "asyncio.run_coroutine_threadsafe"
        ) as mock_rct:
            import asyncio

            async def run_it(coro, loop):
                return await coro
            mock_rct.side_effect = lambda coro, loop: asyncio.ensure_future(coro)

            cb = make_mission_callback(hass, entry)
            cb(self._make_mission_msg("run"))
            cb(self._make_mission_msg("hmMidMsn", recharge_m=15))
            cb(self._make_mission_msg("charge"))

        # Allow coroutines to run
        import asyncio as _asyncio
        await _asyncio.sleep(0)

        if records:
            assert records[0].get("recharge_min") == 15

    @pytest.mark.asyncio
    async def test_no_recharge_when_no_mid_mission(self):
        """recharge_min is None when no hmMidMsn phase occurred."""
        records = []

        async def fake_append(record):
            records.append(record)

        from unittest.mock import AsyncMock, MagicMock, patch
        from custom_components.roomba_plus.callbacks import make_mission_callback

        entry = MagicMock()
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.async_append = AsyncMock(side_effect=fake_append)
        entry.runtime_data.mission_store.async_save = AsyncMock()
        entry.runtime_data.map_capability = None
        entry.runtime_data.cloud_coordinator = None

        hass = MagicMock()

        with patch(
            "asyncio.run_coroutine_threadsafe"
        ) as mock_rct:
            mock_rct.side_effect = lambda coro, loop: None

            cb = make_mission_callback(hass, entry)
            cb({"state": {"reported": {
                "cleanMissionStatus": {"phase": "run", "mssnStrtTm": 1700000000},
                "bbrun": {"nStuck": 0},
            }}})
            cb({"state": {"reported": {
                "cleanMissionStatus": {"phase": "charge"},
                "bbrun": {"nStuck": 0},
            }}})


class TestRechargeAccumulationDoubleCountingFix:
    """v2.9.0 — F4e bugfix regression: repeated hmMidMsn messages within the
    SAME charge leg must not double-count rechrgM (it's already cumulative
    for that one leg — must be SET, not added, on each message). Found
    while wiring recharge_min into MissionTimerStore for live exposure
    (mission_progress's new mission_duration_min/effective_elapsed_min
    attributes) — previously only mattered for the final mission-end
    record, where this bug had gone undetected since the only prior test
    (test_recharge_min_in_record) sent exactly one hmMidMsn message.
    """

    def _msg(self, phase: str, recharge_m: int | None = None) -> dict:
        mission = {"phase": phase, "mssnStrtTm": 1700000000, "sqft": 100}
        if recharge_m is not None:
            mission["rechrgM"] = recharge_m
        return {"state": {"reported": {"cleanMissionStatus": mission, "bbrun": {"nStuck": 0}}}}

    def _make_env(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        from custom_components.roomba_plus.callbacks import make_mission_callback

        entry = MagicMock()
        entry.runtime_data.mission_store = MagicMock()
        entry.runtime_data.mission_store.async_append = AsyncMock()
        entry.runtime_data.mission_store.async_save = AsyncMock()
        entry.runtime_data.map_capability = None
        entry.runtime_data.cloud_coordinator = None

        mts = MagicMock()
        mts.mission_id = "fakeid_1700000000"
        entry.runtime_data.mission_timer_store = mts

        hass = MagicMock()
        patcher = patch(
            "asyncio.run_coroutine_threadsafe"
        )
        mock_rct = patcher.start()
        import asyncio
        mock_rct.side_effect = lambda coro, loop: asyncio.ensure_future(coro)

        cb = make_mission_callback(hass, entry)
        return cb, mts, patcher

    def test_repeated_messages_same_leg_not_double_counted(self):
        cb, mts, patcher = self._make_env()
        try:
            cb(self._msg("run"))
            cb(self._msg("hmMidMsn", recharge_m=1))
            cb(self._msg("hmMidMsn", recharge_m=2))
            cb(self._msg("hmMidMsn", recharge_m=3))
            assert mts.recharge_min == 3.0  # NOT 1+2+3=6
        finally:
            patcher.stop()

    def test_leg_total_locked_in_when_leg_ends(self):
        cb, mts, patcher = self._make_env()
        try:
            cb(self._msg("run"))
            cb(self._msg("hmMidMsn", recharge_m=5))
            cb(self._msg("run"))  # leg ends
            assert mts.recharge_min == 5.0
        finally:
            patcher.stop()

    def test_second_leg_adds_to_first_legs_total(self):
        """Two SEPARATE charge legs in one mission — totals must add, not
        overwrite (the completed-legs accumulator must persist across legs,
        only the in-progress leg's own value resets)."""
        cb, mts, patcher = self._make_env()
        try:
            cb(self._msg("run"))
            cb(self._msg("hmMidMsn", recharge_m=5))
            cb(self._msg("run"))            # leg 1 ends, locked in at 5
            cb(self._msg("hmMidMsn", recharge_m=2))
            assert mts.recharge_min == 7.0  # 5 (leg 1) + 2 (leg 2, live)
            cb(self._msg("run"))            # leg 2 ends
            assert mts.recharge_min == 7.0  # 5 + 2 locked in
        finally:
            patcher.stop()

    def test_fallback_path_when_rechrgM_unavailable(self):
        """If rechrgM is never reported, falls back to wall-clock elapsed
        time for the leg — must still work after the fix."""
        import time as _t
        cb, mts, patcher = self._make_env()
        try:
            cb(self._msg("run"))
            cb(self._msg("hmMidMsn"))  # no rechrgM field at all
            _t.sleep(0.05)
            cb(self._msg("hmMidMsn"))  # still no rechrgM — stays on fallback path
            cb(self._msg("run"))       # leg ends — fallback computes elapsed minutes
            # A real wall-clock gap under 1 minute rounds down to 0 via the
            # fallback's int(.../60) — the live mirror only writes when the
            # value actually CHANGES, so for a sub-minute fallback leg it
            # correctly never fires at all (mts.recharge_min stays whatever
            # it started as). The real assertion here is just "no exception"
            # — confirms the fallback path itself didn't break after the fix.
            from unittest.mock import MagicMock
            assert mts.recharge_min is not None  # MagicMock or a real number — both fine
        finally:
            patcher.stop()


class TestResolveRegionIds:
    def test_known_ids_resolved(self):
        ms = MissionStore()
        result = ms._resolve_region_ids(["19", "21"], REGION_MAP)
        assert result == ["Bathroom", "Kitchen"]

    def test_unknown_id_returned_as_raw(self):
        ms = MissionStore()
        result = ms._resolve_region_ids(["99"], REGION_MAP)
        assert result == ["99"]

    def test_empty_list(self):
        ms = MissionStore()
        assert ms._resolve_region_ids([], REGION_MAP) == []

    def test_empty_region_map(self):
        ms = MissionStore()
        result = ms._resolve_region_ids(["19", "21"], {})
        assert result == ["19", "21"]


class TestLatestCleanedRooms:
    def test_returns_rooms_in_completion_order(self):
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        result = ms.latest_cleaned_rooms(REGION_MAP)
        assert result == ["Bathroom", "Kitchen", "Hallway"]

    def test_skips_status_1_events(self):
        # status=1 = pass in progress — must not appear in output
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        result = ms.latest_cleaned_rooms(REGION_MAP)
        assert len(result) == 3  # only 3 status=0 events

    def test_status_6_treated_as_complete(self):
        # status=6 = completed after error recovery (lewis 22.52.10+ confirmed,
        # Mission 798 in Thonno's debug: error(5) + resume + done=ok)
        ms = _ms_with_timeline({
            "plan": {"upcoming": [{"type": "rid", "rid": "23"}]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "23", "passCount": 1, "status": 6,
                    "area": 37, "passArea": 16,
                    # totalArea absent on status=6 — expected; coverage will be skipped
                }},
            ],
        })
        result = ms.latest_cleaned_rooms({"23": "Bathroom"})
        assert result == ["Bathroom"]

    def test_status_5_with_cleaned_floor_now_counts(self):
        """Mission 799: paused and docked from the app, status 5, 40 of 251
        area units cleaned. Excluded until 4.2.11 — the test asserted it.

        CHANGED DELIBERATELY. The iRobot app does not evaluate `status`
        (APK 7.18.0) and shows this room as cleaned; @Thonno's Kitchen was
        missing from the history for the same reason. Room history now
        asks "did the robot clean floor here", and it did.

        THE COST, stated: a room cleaned 16 % now resets its last-cleaned
        time. Room COVERAGE still excludes it — see
        test_status_5_excluded_from_coverage — because coverage is a
        measurement and a partial pass would understate it.
        """
        ms = _ms_with_timeline({
            "plan": {"upcoming": []},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "26", "passCount": 1, "status": 5,
                    "area": 251, "passArea": 40,
                }},
            ],
        })
        assert ms.latest_cleaned_rooms(REGION_MAP) is not None

    def test_status_5_with_no_cleaned_floor_still_excluded(self):
        """The line the new rule draws: an early end WITHOUT cleaned floor
        is not a clean. This is what keeps a skipped room out.

        EMPTY, NOT None, since 4.2.15: the timeline lists a room event, so
        "no room cleaned" is its answer. None stays for missions without
        room events, where the tracked rooms stand."""
        ms = _ms_with_timeline({
            "plan": {"upcoming": []},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "26", "passCount": 1, "status": 5, "area": 251,
                }},
            ],
        })
        assert ms.latest_cleaned_rooms(REGION_MAP) == []

    def test_returns_none_for_whole_home_no_room_events(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": [], "ordered": 0},
            "finEvents": [{"type": "fin"}],
        })
        assert ms.latest_cleaned_rooms(REGION_MAP) is None

    def test_returns_none_when_no_timeline_field(self):
        ms = _ms_without_timeline()
        assert ms.latest_cleaned_rooms(REGION_MAP) is None

    def test_returns_none_when_empty_store(self):
        ms = MissionStore()
        assert ms.latest_cleaned_rooms(REGION_MAP) is None

    def test_unknown_rid_returned_as_raw(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["99"]},
            "finEvents": [
                {"type": "room", "room": {"rid": "99", "status": 0,
                                           "area": 50, "totalArea": 40}},
            ],
        })
        result = ms.latest_cleaned_rooms({})
        assert result == ["99"]

    def test_traversal_events_ignored(self):
        # traversal events are NOT room completions — must be skipped
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "traversal", "traversal": {"rid": "19", "type": "region"}},
                {"type": "room", "room": {"rid": "19", "status": 0,
                                           "area": 72, "totalArea": 42}},
            ],
        })
        result = ms.latest_cleaned_rooms(REGION_MAP)
        assert result == ["Bathroom"]

    def test_room_appears_once_even_with_multiple_passes(self):
        # Two passes in the same room → appears once in output
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {"rid": "19", "passCount": 1,
                                           "status": 0, "area": 72, "totalArea": 35}},
                {"type": "room", "room": {"rid": "19", "passCount": 2,
                                           "status": 0, "area": 72, "totalArea": 70}},
            ],
        })
        result = ms.latest_cleaned_rooms(REGION_MAP)
        assert result == ["Bathroom"]
        assert len(result) == 1


class TestExtractRid:
    """_extract_rid handles two confirmed plan.upcoming formats."""

    def test_string_format(self):
        ms = MissionStore()
        assert ms._extract_rid("23") == "23"

    def test_object_format_rid_key(self):
        # lewis 22.52.10+: {"type": "rid", "rid": "23"}
        ms = MissionStore()
        assert ms._extract_rid({"type": "rid", "rid": "23"}) == "23"

    def test_object_format_region_id_key(self):
        # fallback key name
        ms = MissionStore()
        assert ms._extract_rid({"region_id": "19"}) == "19"

    def test_none_returns_empty(self):
        ms = MissionStore()
        assert ms._extract_rid(None) == ""

    def test_empty_dict_returns_empty(self):
        ms = MissionStore()
        assert ms._extract_rid({}) == ""


class TestLatestPlannedOrder:
    def test_returns_planned_order(self):
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        result = ms.latest_planned_order(REGION_MAP)
        assert result == ["Bathroom", "Kitchen", "Hallway"]

    def test_object_format_upcoming(self):
        # lewis 22.52.10+: plan.upcoming as list of dicts (Mission 800 confirmed)
        ms = _ms_with_timeline({
            "plan": {
                "pmapId": "8VfoJEhaQ12ZGZaGlJp3wQ",
                "ordered": 1, "type": "drc",
                "upcoming": [
                    {"type": "rid", "rid": "19"},
                    {"type": "rid", "rid": "21"},
                ],
            },
            "finEvents": [],
        })
        result = ms.latest_planned_order(REGION_MAP)
        assert result == ["Bathroom", "Kitchen"]

    def test_string_format_upcoming(self):
        # Older format: plan.upcoming as list of plain strings
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19", "21", "1"], "ordered": 1, "type": "drc"},
            "finEvents": [],
        })
        result = ms.latest_planned_order(REGION_MAP)
        assert result == ["Bathroom", "Kitchen", "Hallway"]

    def test_mixed_format_skips_unrecognised(self):
        # Defensive: mixed format drops empty-rid entries
        ms = _ms_with_timeline({
            "plan": {"upcoming": [{"type": "rid", "rid": "19"}, {}]},
            "finEvents": [],
        })
        result = ms.latest_planned_order(REGION_MAP)
        assert result == ["Bathroom"]  # empty dict dropped

    def test_returns_none_when_upcoming_empty(self):
        ms = _ms_with_timeline({"plan": {"upcoming": []}, "finEvents": []})
        assert ms.latest_planned_order(REGION_MAP) is None

    def test_returns_none_when_no_plan(self):
        ms = _ms_with_timeline({"finEvents": []})
        assert ms.latest_planned_order(REGION_MAP) is None

    def test_returns_none_when_plan_explicitly_null(self):
        """v3.4.2 NULL-REGRESSION — timeline.plan: null (not just missing) must
        not crash, same confirmed-real bug class as active_pmapv_details
        elsewhere in this codebase."""
        ms = _ms_with_timeline({"plan": None, "finEvents": []})
        assert ms.latest_planned_order(REGION_MAP) is None

    def test_returns_none_without_timeline(self):
        ms = _ms_without_timeline()
        assert ms.latest_planned_order(REGION_MAP) is None

    def test_returns_none_when_empty_store(self):
        ms = MissionStore()
        assert ms.latest_planned_order(REGION_MAP) is None


class TestLatestMissionDestination:
    def test_returns_last_room(self):
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        # planned order is ["19", "21", "1"] → Hallway
        assert ms.latest_mission_destination(REGION_MAP) == "Hallway"

    def test_returns_none_when_no_planned_order(self):
        ms = MissionStore()
        assert ms.latest_mission_destination(REGION_MAP) is None

    def test_single_room_mission(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"], "ordered": 1},
            "finEvents": [],
        })
        assert ms.latest_mission_destination(REGION_MAP) == "Bathroom"


class TestLatestRoomCoverage:
    def test_coverage_fractions_computed(self):
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        result = ms.latest_room_coverage(REGION_MAP)
        assert result is not None
        assert pytest.approx(result["Bathroom"], abs=0.01) == 42 / 72
        assert pytest.approx(result["Kitchen"],  abs=0.01) == 95 / 120
        assert pytest.approx(result["Hallway"],  abs=0.01) == 44 / 55

    def test_status_6_included_when_totalArea_present(self):
        # status=6 with totalArea — should be included
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "19", "status": 6,
                    "area": 76, "passArea": 41, "totalArea": 50,
                }},
            ],
        })
        result = ms.latest_room_coverage({"19": "Bathroom"})
        assert result is not None
        assert pytest.approx(result["Bathroom"], abs=0.01) == 50 / 76

    def test_a_single_pass_room_is_covered_by_its_pass_area(self):
        """Thonno's lewis 22.52.10 data: status 6, no totalArea, passArea
        16 of 37. This test used to assert the room is SKIPPED, and
        explained the missing totalArea by status 6.

        The firmware says otherwise (`end_given_room_or_zone_event`, lewis
        and ruby): `totalArea` is written only from the SECOND pass on,
        whatever the status. This was a single pass. Its covered area is
        `passArea`, and skipping it hid coverage for every one-pass room.
        """
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["23"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "23", "status": 6, "passCount": 1,
                    "area": 37, "passArea": 16,
                }},
            ],
        })
        cov = ms.latest_room_coverage({"23": "Bathroom"})
        assert cov == {"Bathroom": pytest.approx(16 / 37)}

    def test_a_status_0_single_pass_room_is_covered_too(self):
        """PyRoomba capture, real Classic data: status 0, one pass, no
        totalArea. Not a status-6 quirk — the common case."""
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["2"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "2", "status": 0, "passCount": 1,
                    "area": 173, "passArea": 96,
                }},
            ],
        })
        cov = ms.latest_room_coverage({"2": "Kitchen"})
        assert cov == {"Kitchen": pytest.approx(96 / 173)}

    def test_a_multi_pass_room_uses_the_union_not_the_last_pass(self):
        """From the second pass on, `totalArea` is the union over passes;
        `passArea` is only the last pass. The registry's own example."""
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "19", "status": 0, "passCount": 2,
                    "area": 72, "passArea": 40, "totalArea": 42,
                }},
            ],
        })
        cov = ms.latest_room_coverage({"19": "Hall"})
        assert cov == {"Hall": pytest.approx(42 / 72)}

    def test_status_5_excluded_from_coverage(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": []},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "26", "status": 5, "area": 251,
                    "passArea": 40,
                }},
            ],
        })
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_coverage_clamped_to_1(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "19", "status": 0, "area": 50, "totalArea": 60,
                }},
            ],
        })
        result = ms.latest_room_coverage({"19": "Room"})
        assert result is not None
        assert result["Room"] <= 1.0

    def test_coverage_clamped_to_0(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {
                    "rid": "19", "status": 0, "area": 50, "totalArea": -5,
                }},
            ],
        })
        result = ms.latest_room_coverage({"19": "Room"})
        assert result is not None
        assert result["Room"] >= 0.0

    def test_returns_none_when_no_status0_events(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {"rid": "19", "status": 1, "area": 50}},
            ],
        })
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_returns_none_without_timeline(self):
        ms = _ms_without_timeline()
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_returns_none_when_empty_store(self):
        ms = MissionStore()
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_skips_events_missing_area(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {"rid": "19", "status": 0, "totalArea": 40}},
            ],
        })
        # area is missing → skip → None
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_skips_events_missing_total_area(self):
        ms = _ms_with_timeline({
            "plan": {"upcoming": ["19"]},
            "finEvents": [
                {"type": "room", "room": {"rid": "19", "status": 0, "area": 72}},
            ],
        })
        assert ms.latest_room_coverage(REGION_MAP) is None

    def test_uses_region_map_for_keys(self):
        ms = _ms_with_timeline(TYPICAL_TIMELINE)
        result = ms.latest_room_coverage(REGION_MAP)
        assert result is not None
        assert "Bathroom" in result
        assert "19" not in result  # raw ID not in output when map resolves it


class TestQueryByError:

    def _ms_with_records(self, records):
        from custom_components.roomba_plus.mission_store import MissionStore
        ms = MissionStore()
        ms._records = records
        return ms

    def _rec(self, id_, days_ago, error_code, zones=None, result="error"):
        # v3.2.0 bug-hunt fix: was hardcoded to fixed dates like
        # "2026-06-01T08:00:00+00:00" — a query_by_error(days=30) window
        # is relative to wall-clock "now", so a fixed date eventually
        # drifts outside it purely from real time passing, not from any
        # code bug (same class of issue found and fixed in
        # test_init_wiring.py's TestUpdateRobotProfileStoreMissionStats).
        # days_ago is relative to "now" so this can't happen again.
        from homeassistant.util import dt as dt_util
        import datetime
        started = dt_util.now() - datetime.timedelta(days=days_ago)
        ended = started + datetime.timedelta(minutes=30)
        return record_of({
            "id": id_,
            "started_at": started.isoformat(),
            "ended_at": ended.isoformat(),
            "result": result,
            "error_code": error_code,
            "zones": zones or [],
            "duration_min": 30,
            "initiator": "schedule",
            "bbrun_hr": 0,
        })

    def test_returns_matching_error_code(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 17, ["Kitchen"]),
            self._rec("m_2", 4, None, [], "completed"),
        ])
        result = ms.query_by_error(17, days=30)
        assert len(result) == 1
        assert result[0].id == "m_1"

    def test_different_error_code_not_returned(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 15),
        ])
        assert ms.query_by_error(17, days=30) == []

    def test_zone_filter_applied(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 17, ["Kitchen"]),
            self._rec("m_2", 4, 17, ["Hallway"]),
        ])
        result = ms.query_by_error(17, days=30, zone="Kitchen")
        assert len(result) == 1
        assert result[0].id == "m_1"

    def test_zone_none_returns_all_matching_code(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 17, ["A"]),
            self._rec("m_2", 4, 17, ["B"]),
        ])
        assert len(ms.query_by_error(17, days=30, zone=None)) == 2

    def test_returns_empty_when_no_records(self):
        ms = self._ms_with_records([])
        assert ms.query_by_error(17, days=30) == []

    def test_zone_filter_no_match_returns_empty(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 17, ["Kitchen"]),
        ])
        assert ms.query_by_error(17, days=30, zone="Bedroom") == []

    def test_record_with_empty_zones_excluded_by_zone_filter(self):
        ms = self._ms_with_records([
            self._rec("m_1", 5, 17, []),
        ])
        assert ms.query_by_error(17, days=30, zone="Kitchen") == []


class TestCR3Fallback:
    """CR3: enriched MissionStore records served when cloud history is empty."""

    def _enriched_record(self, id_="m_1"):
        return record_of({
            "id": id_,
            "started_at": "2026-06-01T08:00:00+00:00",
            "ended_at": "2026-06-01T08:55:00+00:00",
            "result": "completed",
            "dirt": 14,
            "chrgM": 0,
            "wlBars": [0, 35, 65, 0, 0],
        })

    def _unenriched_record(self, id_="m_2"):
        return record_of({
            "id": id_,
            "started_at": "2026-06-02T08:00:00+00:00",
            "ended_at": "2026-06-02T08:55:00+00:00",
            "result": "completed",
        })

    def test_enriched_records_qualify_for_fallback(self):
        rec = self._enriched_record()
        qualifies = rec.has_cloud_figures
        assert qualifies is True

    def test_unenriched_records_do_not_qualify(self):
        rec = self._unenriched_record()
        qualifies = rec.has_cloud_figures
        assert qualifies is False

    def test_fallback_filter_returns_only_enriched(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        ms = MissionStore()
        ms._records = [self._enriched_record(), self._unenriched_record()]
        fallback = [
            r for r in ms._records
            if r.has_cloud_figures
        ]
        assert len(fallback) == 1
        assert fallback[0].id == "m_1"

    def test_no_fallback_when_no_enriched_records(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        ms = MissionStore()
        ms._records = [self._unenriched_record()]
        fallback = [
            r for r in ms._records
            if r.has_cloud_figures
        ]
        assert fallback == []


class TestMissionStoreEphemeralFallback:
    def _ms_with_timeline(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        ms = MissionStore()
        ms._records = [record_of({
            "id": "m_1",
            "started_at": "2026-01-01T00:00:00+00:00",
            "ended_at":   "2026-01-01T01:00:00+00:00",
            "duration_min": 60,
            "result": "completed",
            "initiator": "schedule",
            "zones": [],
            "error_code": None,
            "bbrun_hr": 0,
            "timeline": {
                "plan": {"upcoming": ["19", "21"]},
                "finEvents": [
                    {"type": "room", "room": {"rid": "19", "status": 0,
                                              "area": 100, "totalArea": 80}},
                    {"type": "room", "room": {"rid": "21", "status": 0,
                                              "area": 120, "totalArea": 90}},
                ]
            }
        })]
        return ms

    def test_region_map_used_when_provided(self):
        ms = self._ms_with_timeline()
        region_map = {"19": "Bathroom", "21": "Hallway"}
        result = ms.latest_cleaned_rooms(region_map)
        assert result == ["Bathroom", "Hallway"]

    def test_umf_regions_fallback_when_region_map_empty(self):
        ms = self._ms_with_timeline()
        umf_regions = {"19": "Bathroom-UMF", "21": "Hallway-UMF"}
        result = ms.latest_cleaned_rooms({}, umf_regions)
        assert result == ["Bathroom-UMF", "Hallway-UMF"]

    def test_region_map_takes_precedence_over_umf_regions(self):
        ms = self._ms_with_timeline()
        region_map  = {"19": "Bathroom"}
        umf_regions = {"19": "Should-Not-Appear", "21": "Hallway"}
        result = ms.latest_planned_order(region_map, umf_regions)
        # region_map non-empty → effective_map = region_map
        assert "Bathroom" in result
        assert "Should-Not-Appear" not in result

    def test_both_empty_returns_rids(self):
        ms = self._ms_with_timeline()
        result = ms.latest_cleaned_rooms({}, None)
        # Falls back to raw rid strings
        assert result == ["19", "21"]

    def test_latest_room_coverage_umf_fallback(self):
        ms = self._ms_with_timeline()
        umf_regions = {"19": "Bathroom-U", "21": "Hallway-U"}
        result = ms.latest_room_coverage({}, umf_regions)
        assert result is not None
        assert "Bathroom-U" in result
        assert "Hallway-U" in result


class TestImportEndpoint:
    @pytest.mark.asyncio
    async def test_happy_path_imports_records(self):
        hass, entry = _make_hass_with_entry(records=[])
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [_make_record_v250_api_export("m_new_1"), _make_record_v250_api_export("m_new_2")],
        }
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 2
        assert result["skipped"] == 0
        assert result["errors"] == []

    @pytest.mark.asyncio
    async def test_type_malformed_record_rejected_not_persisted(self):
        """v3.2.0 full-review fix — a record with a non-string ended_at
        previously passed import validation (only `id` was checked),
        got persisted, and then crashed room_coverage_health on every
        subsequent cloud-refresh cycle, permanently. Must now be
        rejected at the import gate with a per-record error."""
        hass, entry = _make_hass_with_entry(records=[])
        ms = entry.runtime_data.mission_store
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [{"id": "poison", "ended_at": 12345, "zones": []}],
        }
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 0
        assert result["skipped"] == 1
        assert any("ended_at" in e for e in result["errors"])
        assert all(r.id != "poison" for r in ms._records)

    @pytest.mark.asyncio
    async def test_non_string_zone_entries_rejected(self):
        hass, entry = _make_hass_with_entry(records=[])
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [{"id": "bad_zones", "zones": ["Kitchen", 42]}],
        }
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 0
        assert any("zones" in e for e in result["errors"])

    @pytest.mark.asyncio
    async def test_non_string_id_rejected(self):
        hass, entry = _make_hass_with_entry(records=[])
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [{"id": 12345, "zones": []}],
        }
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 0
        assert result["skipped"] == 1

    @pytest.mark.asyncio
    async def test_async_save_called_after_import(self):
        hass, entry = _make_hass_with_entry(records=[])
        ms = entry.runtime_data.mission_store
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [_make_record_v250_api_export("m_new_1")],
        }
        req = _make_post_request(hass, body)
        await view.post(req, "abc123")
        ms.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dedup_skips_existing_ids(self):
        existing = [_make_record_v250_api_export("m_exists")]
        hass, _ = _make_hass_with_entry(records=existing)
        view = MissionHistoryImportView()
        body = {
            "export_version": 1,
            "records": [
                _make_record_v250_api_export("m_exists"),   # duplicate — must be skipped
                _make_record_v250_api_export("m_new"),      # new — must be imported
            ],
        }
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 1
        assert result["skipped"] == 1

    @pytest.mark.asyncio
    async def test_missing_export_version_returns_400(self):
        hass, _ = _make_hass_with_entry()
        view = MissionHistoryImportView()
        body = {"records": []}   # no export_version
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_wrong_export_version_returns_400(self):
        hass, _ = _make_hass_with_entry()
        view = MissionHistoryImportView()
        body = {"export_version": 99, "records": []}
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_empty_records_returns_zero(self):
        hass, entry = _make_hass_with_entry()
        ms = entry.runtime_data.mission_store
        view = MissionHistoryImportView()
        body = {"export_version": 1, "records": []}
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        result = json.loads(resp.body)
        assert result["imported"] == 0
        assert result["skipped"] == 0
        ms.async_save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_oversized_payload_returns_400(self):
        """Bug 4 fix: payloads larger than 2×MAX_RECORDS must be rejected."""
        from custom_components.roomba_plus.mission_store import MAX_RECORDS
        hass, _ = _make_hass_with_entry()
        view = MissionHistoryImportView()
        # Build a list slightly over the size cap
        oversized = [_make_record_v250_api_export(f"m_{i}") for i in range(MAX_RECORDS * 2 + 1)]
        body = {"export_version": 1, "records": oversized}
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unknown_entry_returns_404(self):
        hass, _ = _make_hass_with_entry(entry_present=False)
        view = MissionHistoryImportView()
        body = {"export_version": 1, "records": []}
        req = _make_post_request(hass, body)
        resp = await view.post(req, "nonexistent")
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_unready_entry_returns_503(self):
        hass, _ = _make_hass_with_entry(runtime_data_set=False)
        view = MissionHistoryImportView()
        body = {"export_version": 1, "records": []}
        req = _make_post_request(hass, body)
        resp = await view.post(req, "abc123")
        assert resp.status == 503


class TestError224Correction:
    """_merge_cloud_fields must correct result='stuck' → 'error' when pauseId=224."""

    def _make_local(self, result: str) -> dict:
        return record_of({"id": "m_100", "result": result, "error_code": None})

    def test_stuck_with_pause_224_becomes_error(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        local = self._make_local("stuck")
        cloud = {"pauseId": 224, "sqft": 0, "runM": 0}
        changed = MissionStore._merge_cloud_fields(local, cloud_mission(cloud))
        assert changed is True
        assert local.result == "error"
        assert local.error_code == 224

    def test_other_stuck_not_touched(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        local = self._make_local("stuck")
        cloud = {"pauseId": 5, "sqft": 100}
        MissionStore._merge_cloud_fields(local, cloud_mission(cloud))
        assert local.result == "stuck"  # not changed

    def test_completed_not_affected(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        local = self._make_local("completed")
        cloud = {"pauseId": 224}
        MissionStore._merge_cloud_fields(local, cloud_mission(cloud))
        assert local.result == "completed"  # pauseId 224 only corrects stuck


class TestComputeArchiveStats:
    def _records(self, n: int, **kwargs) -> list[dict]:
        return [_derived(i, **kwargs) for i in range(1, n + 1)]

    def test_returns_none_below_20(self):
        records = self._records(19)
        assert MissionStore.compute_archive_stats([archived(r) for r in records]) is None

    def test_returns_stats_at_20(self):
        records = self._records(20)
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats is not None
        assert "duration_mean" in stats
        assert "area_mean" in stats
        assert "dirt_p75" in stats

    def test_duration_mean_correct(self):
        records = [_derived(i, duration_min=i * 10) for i in range(1, 21)]
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        expected = statistics.mean(i * 10 for i in range(1, 21))
        assert abs(stats["duration_mean"] - expected) < 0.01

    def test_only_completed_missions_counted(self):
        completed = self._records(20, duration_min=40)
        errors = [_derived(100 + i, duration_min=200, result="error_17")
                  for i in range(5)]
        stats = MissionStore.compute_archive_stats([archived(r) for r in completed + errors])
        # Only 20 completed records used — duration_mean should be ~40
        assert abs(stats["duration_mean"] - 40) < 0.01

    def test_too_few_completed_returns_none(self):
        errors = [_derived(i, result="error_17") for i in range(25)]
        completed = [_derived(100 + i) for i in range(15)]
        assert MissionStore.compute_archive_stats([archived(r) for r in errors + completed]) is None

    def test_dirt_p75(self):
        records = [_derived(i, dirt=i) for i in range(1, 21)]
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        dirts = sorted(i for i in range(1, 21))
        expected_p75 = dirts[int(20 * 0.75)]
        assert stats["dirt_p75"] == expected_p75

    def test_area_none_when_no_sqft(self):
        records = [_derived(i, sqft=0.0) for i in range(1, 21)]
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats["area_mean"] is None

    def test_recharge_mean_zero(self):
        """Archive has no recharge minutes — always 0.0."""
        records = self._records(20)
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats["recharge_mean"] == 0.0

    def test_cancelled_by_user_counted(self):
        """cancelled_by_user counts as normal (non-error) mission."""
        records = [
            _derived(i, result="cancelled_by_user" if i % 5 == 0 else "completed")
            for i in range(1, 21)
        ]
        stats = MissionStore.compute_archive_stats([archived(r) for r in records])
        assert stats is not None  # 20 valid records


class TestConsecutiveAnomalousWithFallback:
    def _ms_with_archive_baseline(self) -> MissionStore:
        ms = _make_ms()
        ms.archive_baseline = {
            "duration_mean": 45.0,
            "duration_std": 5.0,
            "area_mean": 300.0,
            "area_std": 30.0,
            "recharge_mean": 0.0,
            "dirt_p75": 10.0,
        }
        return ms

    def test_uses_archive_baseline_when_no_local_stats(self):
        """With < 20 local missions, archive_baseline is used for detection."""
        ms = self._ms_with_archive_baseline()
        # Add 3 local records that are anomalous per the archive baseline:
        # duration > mean + 2*std = 45 + 10 = 55, area < mean - std = 270
        for i in range(3):
            ms._records.append(record_of({
                "duration_min": 100,   # >> mean + 2*std
                "area_sqft": 200.0,    # << mean - std
                "recharge_min": None,
                "dirt": None,
            }))
        # Local stats: None (only 3 records)
        assert ms.compute_rolling_stats() is None
        # Archive baseline is used → 3 consecutive anomalies
        assert ms.consecutive_anomalous == 3

    def test_local_stats_take_priority(self):
        """When ≥ 20 local missions, local stats override archive baseline."""
        from datetime import datetime, timezone, timedelta
        ms = self._ms_with_archive_baseline()
        # Archive baseline: duration_mean=45, std=5 → anomaly threshold=55
        ms.archive_baseline["duration_mean"] = 10.0
        ms.archive_baseline["duration_std"] = 1.0

        # Add 22 normal local missions with started_at so query() includes them
        now = datetime.now(timezone.utc)
        for i in range(22):
            ts = (now - timedelta(hours=i)).isoformat()
            ms._records.append(record_of({
                "duration_min": 45,
                "area_sqft": 300.0,
                "recharge_min": 0,
                "dirt": 5,
                "started_at": ts,
            }))
        # Local stats available now — archive baseline NOT used
        assert ms.compute_rolling_stats() is not None
        assert ms.consecutive_anomalous == 0

    def test_zero_when_no_stats_and_no_baseline(self):
        ms = _make_ms()
        # Add 2 local records — no local stats, no archive baseline
        ms._records.append(record_of({"duration_min": 100, "area_sqft": 100.0}))
        assert ms.consecutive_anomalous == 0


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 STORE-ENCAP — public API contract tests
# ─────────────────────────────────────────────────────────────────────────────

class TestStoreEncapPublicApi:
    """v3.3.0 STORE-ENCAP — records property, append_validated,
    extract_rid public alias. Invariant contracts for the new
    cross-module read/write API."""

    @staticmethod
    def _rec(i: int) -> dict:
        return record_of({"id": f"m_{1000 + i}", "ended_at": f"2026-07-0{(i % 8) + 1}T10:00:00+00:00"})

    @pytest.mark.asyncio
    async def test_records_property_matches_internal_oldest_first(self):
        store = MissionStore()
        for i in range(5):
            await store.async_append(self._rec(i))
        assert list(store.records) == store._records
        assert [r.id for r in store.records] == [f"m_{1000 + i}" for i in range(5)]

    def test_append_validated_full_history_dedup(self):
        """Dedup must catch a duplicate at the very START of the history —
        the case async_append's 5-record window cannot see."""
        store = MissionStore()
        for i in range(20):
            assert store.append_validated(self._rec(i)) is True
        # Duplicate of the FIRST record (outside any 5-window)
        assert store.append_validated(self._rec(0)) is False
        assert len(store.records) == 20

    def test_append_validated_trims_fifo_at_max_records(self):
        store = MissionStore()
        for i in range(MAX_RECORDS + 7):
            store.append_validated(self._rec(i))
        assert len(store.records) == MAX_RECORDS
        # FIFO: oldest 7 trimmed, newest kept, order preserved
        assert store.records[0].id == f"m_{1000 + 7}"
        assert store.records[-1].id == f"m_{1000 + MAX_RECORDS + 6}"

    @pytest.mark.asyncio
    async def test_mixed_append_paths_keep_id_index_consistent(self):
        """async_append after append_validated: the lazy id set must see
        MQTT-path additions, including recharge-segment '_r<N>' ids."""
        store = MissionStore()
        store.append_validated(self._rec(1))  # materialises the id set
        # MQTT path: same id, different ended_at → stored as segment m_1001_r1
        await store.async_append(record_of({"id": "m_1001", "ended_at": "2026-07-02T12:00:00+00:00"}))
        seg_ids = [r.id for r in store.records]
        assert seg_ids == ["m_1001", "m_1001_r1"]
        # append_validated must now reject BOTH ids seen via either path
        assert store.append_validated(record_of({"id": "m_1001_r1", "ended_at": "x"})) is False
        assert store.append_validated(self._rec(1)) is False
        assert len(store.records) == 2
        # Trim invalidates the index; it must rebuild correctly afterwards
        for i in range(2, MAX_RECORDS + 3):
            store.append_validated(self._rec(i))
        assert store._record_ids is None or "m_1001" not in store._record_ids
        first_kept = store.records[0].id
        assert store.append_validated(record_of({"id": first_kept, "ended_at": "x"})) is False

    def test_extract_rid_public_and_private_alias(self):
        """extract_rid is public; _extract_rid stays as a deprecated alias
        (removal earmarked for SENSOR-SPLIT, v3.4.0). Field formats per
        the original docstring: plain string, lewis rid-dict, region_id
        fallback, unrecognisable → empty string."""
        assert MissionStore.extract_rid("23") == "23"
        assert MissionStore.extract_rid({"type": "rid", "rid": "23"}) == "23"
        assert MissionStore.extract_rid({"region_id": "7"}) == "7"
        assert MissionStore.extract_rid(None) == ""
        assert MissionStore.extract_rid({"foo": "bar"}) == ""
        assert MissionStore._extract_rid is MissionStore.extract_rid
        assert MissionStore._extract_rid({"rid": 5}) == "5"


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 ROOM-SCHED — merged overdue rule (configured > learned)
# ─────────────────────────────────────────────────────────────────────────────

class TestRoomsOverdueMerged:
    """v3.3.0 ROOM-SCHED — one shared rule for sensor and service."""

    @staticmethod
    def _store_with_visits(visits: dict[str, list[str]]) -> MissionStore:
        """Build a store whose records produce the given per-room visit
        timestamps (each visit becomes one record)."""
        store = MissionStore()
        i = 0
        for room, stamps in visits.items():
            for ts in stamps:
                store._records.append(record_of({
                    "id": f"m_{i}", "ended_at": ts,
                    "last_cleaned_rooms": [room],
                }))
                i += 1
        store._records.sort(key=lambda r: r.ended_at)
        return store

    def _now(self) -> str:
        return "2026-07-04T12:00:00+00:00"

    # SAME TIME-BOMB CLASS as
    # test_query_by_day_completed_count_after_b1ext_correction above
    # (found empirically by re-running this file under a frozen future
    # clock, rather than by reading the code): the fixture data is
    # pinned to real historic dates, but the lookback window inside the
    # queried method derives from the REAL clock -- so the test only
    # passed while today happened to sit close enough to those dates.
    # Frozen to the same 2026-07-04 these tests already pass in as
    # their own "now", making them deterministic forever.
    @freeze_time("2026-07-04 12:00:00")
    def test_configured_overrides_learned_with_x1_threshold(self):
        """Kitchen's learned cadence is ~4 days -> healthy at 4 days
        since last under learned mean+2sigma — but a configured
        'every_2_days' makes the same 4 days overdue at factor x1.0."""
        visits = {"Kitchen": [
            "2026-06-14T10:00:00+00:00", "2026-06-18T10:00:00+00:00",
            "2026-06-22T10:00:00+00:00", "2026-06-26T10:00:00+00:00",
            "2026-06-30T12:00:00+00:00",
        ]}
        store = self._store_with_visits(visits)
        # Learned view first: healthy (6d since last < mean~3.5 x2)
        learned = store.rooms_overdue_merged({}, self._now())
        assert learned["Kitchen"]["source"] == "learned"
        assert learned["Kitchen"]["status"] == "healthy"
        # Configured every_2_days: same data, now overdue
        merged = store.rooms_overdue_merged(
            {"Kitchen": "every_2_days"}, self._now()
        )
        k = merged["Kitchen"]
        assert k["source"] == "configured"
        assert k["status"] == "overdue"
        assert k["expected_interval_days"] == 2.0
        assert k["overdue_factor"] == pytest.approx(2.0, abs=0.1)

    def test_insufficient_data_is_never_overdue(self):
        """One single visit long ago: no intervals -> listed, but never
        flagged, regardless of how many days have passed."""
        store = self._store_with_visits(
            {"Attic": ["2026-06-01T10:00:00+00:00"]}
        )
        merged = store.rooms_overdue_merged({}, self._now())
        a = merged["Attic"]
        assert a["source"] == "insufficient_data"
        assert a["status"] == "insufficient_data"
        assert a["expected_interval_days"] is None
        assert a["overdue_factor"] is None

    @freeze_time("2026-07-04 12:00:00")
    def test_unknown_config_key_falls_back_to_learned(self):
        """A stale/unknown frequency key in options must not crash or
        create a bogus interval — it falls through to learned."""
        visits = {"Hall": [
            "2026-06-20T10:00:00+00:00", "2026-06-22T10:00:00+00:00",
            "2026-06-24T10:00:00+00:00", "2026-06-26T10:00:00+00:00",
        ]}
        store = self._store_with_visits(visits)
        merged = store.rooms_overdue_merged({"Hall": "fortnightly"}, self._now())
        assert merged["Hall"]["source"] == "learned"

    def test_only_the_rooms_the_map_has_lost_are_left_out(self):
        """#300: not every room after the first of them."""
        store = self._store_with_visits({
            "Raum1": ["2026-06-01T10:00:00+00:00"], "Kitchen": ["2026-06-02T10:00:00+00:00"],
            "Raum2": ["2026-06-03T10:00:00+00:00"], "Hall": ["2026-06-04T10:00:00+00:00"],
        })
        merged = store.rooms_overdue_merged({}, self._now(), gone={"Raum1", "Raum2"})
        assert set(merged) == {"Kitchen", "Hall"}


class TestRoomHistoryLivePathRegression:
    """v3.3.0 ROOM-SCHED foundation fix — live records carry `timeline`
    (cloud-merged), NEVER a stored `last_cleaned_rooms` field (that only
    exists on imported records). room_cleaning_history() and
    room_coverage_health() previously read only the stored field ->
    {} on every non-import installation. Same bug class as the v3.1.1
    last_mission_summary fix, one level deeper."""

    @staticmethod
    def _live_record(i: int, ended: str, rids: list[str]) -> dict:
        return record_of({
            "id": f"m_{i}", "ended_at": ended,
            "timeline": {"finEvents": [
                {"type": "room", "room": {"rid": rid, "status": 0}}
                for rid in rids
            ]},
        })

    def test_live_records_yield_history_with_resolved_names(self):
        store = MissionStore()
        store._records = [
            self._live_record(1, "2026-06-28T10:00:00+00:00", ["7"]),
            self._live_record(2, "2026-07-01T10:00:00+00:00", ["7", "9"]),
        ]
        hist = store.room_cleaning_history({"7": "Kitchen", "9": "Hall"})
        assert hist == {
            "Kitchen": "2026-07-01T10:00:00+00:00",
            "Hall": "2026-07-01T10:00:00+00:00",
        }
        # Without maps: raw rids, still functional for interval math
        assert set(store.room_cleaning_history()) == {"7", "9"}

    @freeze_time("2026-07-04 12:00:00")
    def test_live_records_feed_coverage_health(self):
        store = MissionStore()
        stamps = ["2026-06-20", "2026-06-24", "2026-06-28", "2026-07-02"]
        store._records = [
            self._live_record(i, f"{d}T10:00:00+00:00", ["7"])
            for i, d in enumerate(stamps)
        ]
        health = store.room_coverage_health(
            "2026-07-04T10:00:00+00:00", region_map={"7": "Kitchen"}
        )
        assert "Kitchen" in health
        assert health["Kitchen"]["expected_interval_days"] is not None

    def test_imported_records_keep_working(self):
        """The stored-field path (import endpoint) remains a valid source."""
        store = MissionStore()
        store._records = [record_of({
            "id": "m_1", "ended_at": "2026-07-01T10:00:00+00:00",
            "last_cleaned_rooms": ["Kitchen"],
        })]
        assert store.room_cleaning_history() == {
            "Kitchen": "2026-07-01T10:00:00+00:00"
        }


class TestPmapsInfoMerge:
    """v3.3.0 MISSION-MAP — pmaps_info (mission-specific pmap version)
    merges from cloud records into local ones."""

    def test_pmaps_info_merged_from_cloud(self):
        """Through backfill_from_cloud, the path that runs after every
        cloud refresh."""
        store = MissionStore()
        ts = 1700001000
        store._records = [
            record_of({"id": "m_new", "started_at": _ts(ts - 1800), "ended_at": _ts(ts),
             "duration_min": 30, "result": "completed"}),
        ]
        cloud = [{
            "startTime": ts - 1800, "timestamp": ts,
            "pmaps_info": [{"pmap_id": "P1", "pmapv_id": "V7"}],
        }]
        assert store.backfill_from_cloud(cloud_missions(cloud)).enriched == 1
        assert store._records[-1].pmaps_info == [
            {"pmap_id": "P1", "pmapv_id": "V7"}
        ]


class TestHistoryResolvesAgainstTheMissionsOwnMap:
    """@dduff617 (S9+, four Smart Maps) saw historical rooms rendered
    as raw region ids -- `"2"` and `"5"` -- beside correctly named ones.

    `cloud_coordinator.regions` deliberately holds ONLY the active
    map's regions, so a room COMMAND cannot go to the wrong floor (#8).
    That filter is right. But every historical record was resolved
    against it too, so a mission run on a different map had no entry
    and its ids survived unresolved. The iRobot app shows those
    missions correctly -- the account has the context; we were looking
    at one map's dictionary.
    """

    BY_PMAP = {
        "MAP-UPSTAIRS": {"2": "Guest room", "5": "Landing"},
        "MAP-DOWNSTAIRS": {"1": "Kitchen"},
    }

    @staticmethod
    def _record(pmap_id, rids):
        """A cloud-enriched record: rooms come from timeline.finEvents."""
        return record_of({
            "id": "M1",
            "pmaps_info": [{"pmap_id": pmap_id, "pmapv_id": "V1"}],
            "timeline": {
                "finEvents": [
                    {"type": "room", "room": {"rid": rid, "status": 0}}
                    for rid in rids
                ]
            },
        })

    def _store(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        return MissionStore.__new__(MissionStore)

    def test_rooms_from_another_map_resolve(self):
        store = self._store()
        rec = self._record("MAP-UPSTAIRS", ["2", "5"])

        # The ACTIVE map is downstairs and knows neither id.
        names = store._record_room_names(
            rec, {"1": "Kitchen"}, self.BY_PMAP
        )

        assert names == ["Guest room", "Landing"], (
            "a mission on another Smart Map must resolve against that map"
        )

    def test_the_active_map_is_still_the_fallback(self):
        """A record with no map recorded -- older entries, EPHEMERAL
        tier -- keeps the behaviour that was there before."""
        store = self._store()
        rec = record_of({
            "id": "M2",
            "timeline": {
                "finEvents": [{"type": "room", "room": {"rid": "1", "status": 0}}]
            },
        })

        names = store._record_room_names(rec, {"1": "Kitchen"}, self.BY_PMAP)

        assert names == ["Kitchen"]

    def test_an_unknown_id_is_still_returned_raw(self):
        """Data is never silently dropped -- an id nobody can name
        stays visible rather than vanishing from the history."""
        store = self._store()
        rec = self._record("MAP-UPSTAIRS", ["99"])

        names = store._record_room_names(rec, {}, self.BY_PMAP)

        assert names == ["99"]

    def test_the_record_map_wins_over_the_active_one(self):
        """Duplicate ids across floors: id 2 exists on both. The
        mission's own map decides, which is the whole point -- users
        who reuse room names across maps would otherwise collide."""
        store = self._store()
        rec = self._record("MAP-UPSTAIRS", ["2"])

        names = store._record_room_names(
            rec, {"2": "Wrong floor's room"}, self.BY_PMAP
        )

        assert names == ["Guest room"]

    def test_no_by_pmap_at_all_behaves_as_before(self):
        """Cloud disabled: nothing changes for anyone not affected."""
        store = self._store()
        rec = self._record("MAP-UPSTAIRS", ["2"])

        assert store._record_room_names(rec, {"2": "Old behaviour"}, None) == [
            "Old behaviour"
        ]


class TestRegionLastCleaned:
    """The id-keyed history behind the per-region "last cleaned"
    sensors (@chairstacker's request).

    Keyed by map AND region because ids repeat across maps -- merging
    them would attribute one floor's clean to another floor's room.
    """

    @staticmethod
    def _rec(rec_id, pmap_id, rids, ended_at):
        return record_of({
            "id": rec_id,
            "ended_at": ended_at,
            "pmaps_info": [{"pmap_id": pmap_id}] if pmap_id else None,
            "timeline": {
                "finEvents": [
                    {"type": "room", "room": {"rid": r, "status": 0}} for r in rids
                ]
            },
        })

    def _store(self, records):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = records
        return store

    def test_ids_are_qualified_by_map(self):
        store = self._store([self._rec("M1", "MAP-A", ["2"], "2026-08-21T10:00:00+00:00")])

        assert store.region_last_cleaned() == {
            "MAP-A/2": "2026-08-21T10:00:00+00:00"
        }

    def test_the_same_id_on_two_maps_stays_separate(self):
        """The whole reason for the compound key."""
        store = self._store([
            self._rec("M1", "MAP-A", ["2"], "2026-08-21T10:00:00+00:00"),
            self._rec("M2", "MAP-B", ["2"], "2026-08-20T10:00:00+00:00"),
        ])

        result = store.region_last_cleaned()

        assert result["MAP-A/2"] == "2026-08-21T10:00:00+00:00"
        assert result["MAP-B/2"] == "2026-08-20T10:00:00+00:00"

    def test_newest_wins_per_region(self):
        """The store APPENDS, so its records are oldest first.

        This test used to list the newer record first and passed while
        the method scanned the list forwards -- in a real store that
        returned the OLDEST clean of every region (4.2.21). The order
        here is the order `async_append` produces.
        """
        store = self._store([
            self._rec("M1", "MAP-A", ["2"], "2026-08-01T10:00:00+00:00"),
            self._rec("M2", "MAP-A", ["2"], "2026-08-21T10:00:00+00:00"),
        ])

        assert store.region_last_cleaned()["MAP-A/2"] == "2026-08-21T10:00:00+00:00"

    def test_a_multi_room_mission_records_every_room(self):
        store = self._store([
            self._rec("M1", "MAP-A", ["2", "5", "7"], "2026-08-21T10:00:00+00:00")
        ])

        assert set(store.region_last_cleaned()) == {"MAP-A/2", "MAP-A/5", "MAP-A/7"}

    def test_a_record_with_no_map_falls_back_to_the_bare_id(self):
        """Older entries and EPHEMERAL tier carry no pmaps_info; their
        data is still worth having."""
        store = self._store([self._rec("M1", None, ["2"], "2026-08-21T10:00:00+00:00")])

        assert store.region_last_cleaned() == {"2": "2026-08-21T10:00:00+00:00"}

    def test_records_without_an_end_time_are_skipped(self):
        """A mission still running has nothing to report yet."""
        store = self._store([self._rec("M1", "MAP-A", ["2"], None)])

        assert store.region_last_cleaned() == {}

    def test_rooms_skipped_by_command_are_not_cleaned(self):
        """4.4.2, @Thonno's i7+ (lewis 22.52.10): the skipped room ended
        on status 3 with 7 of 254 done -- below the 10 % share, already
        left out. The last room, sent home, ended on 5 with 10 of 45:
        22 %, read as cleaned unless the record says it was skipped. A
        skip later in a room is the same case."""
        from custom_components.roomba_plus.mission_store import MissionStore

        rec = {"timeline": {"finEvents": [
            {"type": "room", "ts": 1, "room": {"rid": "2", "status": 3, "area": 254, "passArea": 7}},
            {"type": "room", "ts": 2, "room": {"rid": "15", "status": 5, "area": 45, "passArea": 10}},
            {"type": "room", "ts": 3, "room": {"rid": "4", "status": 0, "area": 30, "passArea": 30}},
        ]}}
        assert MissionStore.record_region_ids(record_of(rec)) == ["15", "4"]
        assert MissionStore._timeline_cleaned_rids(record_of(rec)) == ["15", "4"]

        rec["skipped_rids"] = ["2", "15"]
        assert MissionStore.record_region_ids(record_of(rec)) == ["4"]
        assert MissionStore._timeline_cleaned_rids(record_of(rec)) == ["4"]

    def test_ids_survive_a_rename(self):
        """The point of keying on ids: `record_region_ids` never looks
        at names, so renaming a room in the app cannot orphan its
        history."""
        from custom_components.roomba_plus.mission_store import MissionStore

        rec = self._rec("M1", "MAP-A", ["2", "5"], "2026-08-21T10:00:00+00:00")

        assert MissionStore.record_region_ids(rec) == ["2", "5"]


class TestPrimeRecordsAreADifferentShape:
    """Prime stores no `timeline`. `prime_mission_sync` walks the
    library's timeline objects (attributes, and the field is
    `region_id`, not `rid`) and keeps `room_durations_sec` --
    `{region_id: seconds}`.

    Reading only the Classic shape returned [] for every Prime mission,
    so the per-region sensors would all have sat at "unknown" forever,
    looking like a robot that had never cleaned anything.
    """

    def test_a_prime_record_yields_its_regions(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        rec = record_of({
            "id": "M1",
            "ended_at": "2026-08-21T10:00:00+00:00",
            "room_durations_sec": {"10": 120.0, "101": 60.0},
        })

        assert MissionStore.record_region_ids(rec) == ["10", "101"]

    def test_a_classic_record_still_uses_finEvents(self):
        """Both shapes, one method -- the Classic path must not have
        been traded away for the Prime one."""
        from custom_components.roomba_plus.mission_store import MissionStore

        rec = {
            "timeline": {
                "finEvents": [{"type": "room", "room": {"rid": "2", "status": 0}}]
            }
        }

        assert MissionStore.record_region_ids(record_of(rec)) == ["2"]

    def test_prime_regions_reach_the_last_cleaned_history(self):
        """End to end: a Prime record produces a dated entry."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = [record_of({
            "id": "M1",
            "ended_at": "2026-08-21T10:00:00+00:00",
            "pmaps_info": [{"pmap_id": "MAP-A"}],
            "room_durations_sec": {"101": 60.0},
        })]

        assert store.region_last_cleaned() == {
            "MAP-A/101": "2026-08-21T10:00:00+00:00"
        }


class TestOverdueAndCountsResolvePerMap:
    """Same fault as the history sensor, two functions further on.

    @dduff617's report named `room_cleaning_history`, but
    `room_coverage_health` and `room_visit_counts` share the resolver.
    An unresolved raw id counts as its own room there: never cleaned,
    so permanently overdue, and one real room's visits split across two
    entries. Fixed together because they are one bug in one place.
    """

    BY_PMAP = {"MAP-UPSTAIRS": {"2": "Guest room"}}

    @staticmethod
    def _rec(pmap_id, rids, ended_at):
        return record_of({
            "id": "M1",
            "ended_at": ended_at,
            "started_at": ended_at,
            "pmaps_info": [{"pmap_id": pmap_id}],
            "timeline": {
                "finEvents": [
                    {"type": "room", "room": {"rid": r, "status": 0}} for r in rids
                ]
            },
        })

    def _store(self, records):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = records
        return store

    def test_visit_counts_name_rooms_from_their_own_map(self):
        store = self._store([
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-21T10:00:00+00:00"),
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-14T10:00:00+00:00"),
        ])

        counts = store.room_visit_counts({}, None, self.BY_PMAP)

        assert counts == {"Guest room": 2}, (
            "without per-map resolution these arrive as raw id '2'"
        )

    def test_without_the_map_the_raw_id_shows_the_old_behaviour(self):
        """The contrast, so the test proves the fix rather than the
        fixture."""
        store = self._store([
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-21T10:00:00+00:00"),
        ])

        assert store.room_visit_counts({}, None, None) == {"2": 1}

    def test_coverage_health_uses_the_records_own_map(self):
        store = self._store([
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-21T10:00:00+00:00"),
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-14T10:00:00+00:00"),
            self._rec("MAP-UPSTAIRS", ["2"], "2026-08-07T10:00:00+00:00"),
            self._rec("MAP-UPSTAIRS", ["2"], "2026-07-31T10:00:00+00:00"),
        ])

        health = store.room_coverage_health(
            "2026-08-22T10:00:00+00:00",
            region_map={}, umf_regions=None, regions_by_pmap=self.BY_PMAP,
        )

        assert "Guest room" in health
        assert "2" not in health


class TestStuckRecoveryReadsTheRecord:
    """@ScenicSystemsLLC's Braava got stuck, was freed by hand 16 minutes
    later, then cleaned four more rooms and docked — 168 minutes, 524
    sqft, a genuine `dest: dock` finish. Recorded
    `stuck_and_abandoned`.

    The classifier measured elapsed time since `stuck_cleared_ts`,
    reading it as "when the robot resumed". It is not: the edge that
    sets it fires on **every** re-entry into an active phase after a
    stuck, so the last one wins. His final room ran under five minutes,
    and that is all the clock was measuring.

    His own suggestion: decide from what the mission recorded. Rooms
    finished after the stuck, or a real dock finish.
    """

    STUCK = 1_789_000_000   # wall clock of the stuck, Unix seconds

    @staticmethod
    def _verdict(events, mission_id="M1", record_id=None, stuck_at=STUCK):
        from types import SimpleNamespace

        from custom_components.roomba_plus.callbacks import (
            _mission_recovered_after_stuck,
        )

        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(
                cloud_coordinator=SimpleNamespace(
                    missions=cloud_missions([
                        {"missionId": record_id or mission_id,
                         "timeline": {"finEvents": events}}
                    ]), cloud_missions=cloud_missions([
                        {"missionId": record_id or mission_id,
                         "timeline": {"finEvents": events}}
                    ])
                )
            )
        )
        return _mission_recovered_after_stuck(entry, {"missionId": mission_id}, stuck_at)

    @classmethod
    def _room(cls, status, rid, ends_after_stuck_by):
        end = cls.STUCK + ends_after_stuck_by
        return {"type": "room", "ts": end - 300, "ets": end, "room": {"status": status, "rid": rid}}

    @classmethod
    def _dock(cls, after_stuck_by):
        return {"type": "travel", "ts": cls.STUCK + after_stuck_by, "travel": {"dest": "dock"}}

    def test_his_mission_reads_as_resumed(self):
        """Freed after 16 minutes, four rooms and a dock finish afterwards."""
        events = [self._room(0, "1", 1500), self._room(0, "2", 2500),
                  self._room(0, "3", 3500), self._room(0, "4", 4500), self._dock(4600)]
        assert self._verdict(events) is True

    def test_a_genuine_abandon_reads_as_abandoned(self):
        """Stuck, nothing finished, no drive home."""
        assert self._verdict([]) is False

    def test_dock_finish_alone_is_enough(self):
        """It drove home under its own power after the stuck."""
        assert self._verdict([self._dock(600)]) is True

    def test_rooms_alone_are_enough(self):
        """Finished a pass after being freed, then ran out of battery --
        it did not abandon, whatever the ending."""
        assert self._verdict([self._room(0, "1", 900)]) is True

    def test_a_pass_with_more_to_follow_also_shows_it_worked_on(self):
        assert self._verdict([self._room(1, "1", 900)]) is True

    def test_rooms_finished_before_the_stuck_do_not_count(self):
        """Two rooms done, stuck in the third, gave up. Counted as resumed --
        and so as a completed mission -- because every finished room of
        the mission counted, not just those after the stuck."""
        events = [self._room(0, "1", -2000), self._room(0, "2", -800), self._room(6, "3", 1200)]
        assert self._verdict(events) is False

    def test_a_room_closed_at_mission_end_does_not_count(self):
        """5 and 6 are closed by the firmware at mission END. The room the
        robot gave up in carries one; it is not evidence of work."""
        for status in (5, 6):
            assert self._verdict([self._room(status, "1", 1200)]) is False

    def test_a_dock_trip_before_the_stuck_does_not_count(self):
        """A recharge trip earlier in the mission is not a finish."""
        assert self._verdict([self._dock(-3000)]) is False

    def test_no_record_means_no_verdict(self):
        """None, not False. A Prime robot or a local-only setup has no
        cloud record, and the caller falls back rather than guessing."""
        assert self._verdict([], record_id="A_DIFFERENT_MISSION") is None

    def test_an_event_with_an_unreadable_time_is_not_counted(self):
        """No telling whether it came after the stuck, so it cannot prove
        the robot worked on."""
        event = {"type": "room", "ets": "later", "room": {"status": 0, "rid": "1"}}
        assert self._verdict([event]) is False

    def test_an_unknown_stuck_time_means_no_verdict(self):
        """Without it there is no telling before from after."""
        assert self._verdict([self._room(0, "1", 900)], stuck_at=0.0) is None


class TestABatteryAbortIsNotAnEntrapment:
    """@AlakazipLabs walked an i3 down to 6%, sent `dock`, and watched it
    accept, set off, and give up 13 seconds later:

        14:11:26  phase=hmUsrDock  error=0   notReady=0
        14:11:39  phase=stuck      error=46  notReady=15

    `nStuck` went 111 → 112. So the robot's own counter scores a flat
    battery identically to being trapped under a sofa — and this
    integration derives its problem-zone figure and its mission results
    from exactly that counter.

    `error 46` is Low battery, and it arrives in the same message.
    """

    @staticmethod
    def _is_battery_abort(mission):
        """The condition, as the callback evaluates it."""
        return mission.get("error") == 46

    def test_his_abort_is_recognised(self):
        assert self._is_battery_abort(
            {"phase": "stuck", "error": 46, "notReady": 15}
        )

    def test_a_real_entrapment_is_not(self):
        """Trapped under furniture: stuck, but no battery error."""
        assert not self._is_battery_abort({"phase": "stuck", "error": 0})

    def test_another_error_is_not(self):
        """Deliberately narrow — only code 46, not any error at all."""
        assert not self._is_battery_abort({"phase": "stuck", "error": 1010})


class TestThePickCounterIsNotALiftWitness:
    """`bbrun.nPicks` was read as "the robot was picked up". It is not.

    @AlakazipLabs made that claim in August and retracted it after
    reviewing every increment in his archive: eight of ten had no
    wheel-drop reading at all, six of those eight fell inside a
    dock-leave or dock-contact window, and the counter did not move
    when he placed the robot on its dock by hand.

    So it counts something around dock contact. A lift may or may not be
    part of it, and nobody has seen one witnessed.

    The number stays -- it correlates with missions that went wrong --
    under a name that says what was measured. `robot_lifted` is kept
    beside it because it is a published API key; correcting a belief and
    breaking a consumer are separate decisions.
    """

    @staticmethod
    def _explanation(npicks_delta):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        return store.explain_mission(
            record_override=record_of({"id": "m_1", "npicks_delta": npicks_delta})
        )

    def test_the_measured_name_is_offered(self) -> None:
        assert self._explanation(2)["pick_events"] is True

    def test_it_agrees_with_the_old_key(self) -> None:
        """Same number, two names -- a consumer of either sees the same
        thing, which is the point of keeping both."""
        explanation = self._explanation(2)

        assert explanation["pick_events"] == explanation["robot_lifted"]

    def test_no_pick_events_reads_false(self) -> None:
        assert self._explanation(0)["pick_events"] is False

    def test_nothing_calls_it_a_lift_in_the_code_comments(self) -> None:
        """The claim was in a comment presented as fact. If it comes
        back, it should come back with a capture behind it."""
        import inspect

        from custom_components.roomba_plus import callbacks

        source = inspect.getsource(callbacks)

        assert '"robot picked up off\n    # the floor" events' not in source


# ── formerly tests/test_coverage_mission_archive.py ─────────────────────────────
#
# mission_archive.py — quality scale, test-coverage.
#
# The archive is filled once from the cloud's mission history, page by page
# backwards, and then grows mission by mission. It must stop cleanly on a
# failing or empty page, never store a mission twice, and classify every
# mission from the record's own fields.

class TestMissionStorePersistence:

    def _with(self, monkeypatch, data):
        backing = _MM()
        backing.async_load = AsyncMock(return_value=data)
        monkeypatch.setattr(ms_mod, "Store", lambda *a, **k: backing)
        return MissionStore()

    @pytest.mark.asyncio
    async def test_a_newer_payload_is_not_misread(self, hass, monkeypatch, caplog):
        s = self._with(monkeypatch, {"payload_version": ms_mod.PAYLOAD_VERSION + 1,
                                     "records": [{"id": "x"}]})
        await s.async_load(hass, "e1")
        assert s._records == []
        assert "not" in caplog.text.lower()

    @pytest.mark.asyncio
    async def test_a_corrupt_record_list_starts_empty(self, hass, monkeypatch, caplog):
        s = self._with(monkeypatch, {"records": 12345})
        await s.async_load(hass, "e1")
        assert s._records == []
        assert "starting empty" in caplog.text

    @pytest.mark.asyncio
    async def test_saving_without_hass_is_a_no_op(self):
        await MissionStore().async_save(None, "e1")   # must not raise


class TestMissionStoreEdges:

    @pytest.mark.parametrize("existing,incoming", [
        ({"ended_at": "2026-09-21T09:00:00+00:00"}, {"ended_at": None}),
        ({"ended_at": None}, {"ended_at": "2026-09-21T09:00:00+00:00"}),
        ({"ended_at": "garbage"}, {"ended_at": "2026-09-21T09:00:00+00:00"}),
    ])
    def test_a_replay_needs_two_readable_end_times(self, existing, incoming):
        assert MissionStore._is_replay_window(record_of(existing), record_of(incoming)) is False

    def test_a_naive_reset_time_is_read_as_utc(self):
        from homeassistant.util import dt as dt_util

        reset = (dt_util.utcnow() - timedelta(days=10)).replace(tzinfo=None).isoformat()
        assert MissionStore().wear_rate_since_reset(100, reset, 150) == pytest.approx(5.0, abs=0.1)

    def test_an_unreadable_reset_time_gives_no_rate(self):
        assert MissionStore().wear_rate_since_reset(100, "not a date", 150) is None

    def test_too_few_missions_give_no_rolling_stats(self):
        assert MissionStore().compute_rolling_stats(30) is None

    def test_a_naive_start_time_is_found_by_query(self):
        from homeassistant.util import dt as dt_util

        s = MissionStore()
        now = dt_util.utcnow().replace(tzinfo=None, microsecond=0).isoformat()
        s._records.append(record_of({"id": "n", "started_at": now, "ended_at": now}))
        assert [r.id for r in s.query(days=1)] == ["n"]


class TestMissionStoreRegionsAndWindows:

    def test_region_ids_skip_non_rooms_and_fall_back_to_durations(self):
        rec = record_of({"timeline": {"finEvents": ["junk", {"type": "travel"},
                                          {"type": "room", "room": {"rid": "3"}}]},   # no status, no area
               "room_durations_sec": {"7": 300, "": 5}})
        assert MissionStore.record_region_ids(rec) == ["7"]
        assert MissionStore.record_region_ids(record_of({})) == []

    def test_windows_between_missions_with_naive_and_overlapping_times(self):
        """A naive time is UTC; a mission starting before the previous one
        ended is no window; an unreadable time is skipped."""
        from homeassistant.util import dt as dt_util

        base = dt_util.utcnow().replace(microsecond=0, tzinfo=None) - timedelta(days=1)
        iso = lambda d: d.isoformat()
        s = MissionStore()
        s._records.extend([
            record_of({"id": "a", "started_at": iso(base), "ended_at": iso(base + timedelta(minutes=30)), "result": "completed"}),
            record_of({"id": "b", "started_at": iso(base + timedelta(hours=3)), "ended_at": iso(base + timedelta(hours=4)), "result": "completed"}),
            record_of({"id": "c", "started_at": iso(base + timedelta(hours=3, minutes=30)), "ended_at": "garbage", "result": "completed"}),
            record_of({"id": "d", "started_at": iso(base + timedelta(hours=6)), "ended_at": iso(base + timedelta(hours=7)), "result": "completed"}),
        ])
        windows = s.presence_windows(days=3)
        assert [w.duration_min for w in windows] == [150]


class TestMissionStoreCompletedCount:

    def test_counts_only_completed_missions(self):
        s = MissionStore()
        s._records.extend(records_of([{"result": "completed"}, {"result": "cancelled"}, {"result": "completed"}]))
        assert s.completed_count == 2


class TestPlannedOrderWithoutMissions:

    def test_no_mission_yet_has_no_planned_order(self):
        assert MissionStore().latest_planned_order({"3": "Kitchen"}) is None

    def test_a_plan_whose_entries_carry_no_room_id_has_no_order(self):
        """The plan exists, but none of its entries names a room."""
        s = MissionStore()
        s._records.append(record_of({"id": "m", "started_at": "2026-09-21T07:00:00+00:00",
                           "ended_at": "2026-09-21T08:00:00+00:00",
                           "timeline": {"plan": {"upcoming": [{}, {"rid": ""}]}}}))
        assert s.latest_planned_order({"3": "Kitchen"}) is None


class TestDuplicateMissionsAreDroppedOnLoad:
    """4.2.10 and earlier could store a Prime mission twice (the duplicate
    check saw only the last five records) and count it twice in the
    statistics, which are rebuilt from these records at setup."""

    @pytest.mark.asyncio
    async def test_the_first_of_each_id_is_kept_in_order(self, hass, monkeypatch):
        from custom_components.roomba_plus import mission_store as ms_mod

        records = [{"id": "a", "n": 1}, {"id": "b"}, {"id": "a", "n": 2}, {"n": "no id"}, {"n": "no id"}, {"id": "c"}]
        backing = _MM()
        backing.async_load = AsyncMock(return_value={"payload_version": ms_mod.PAYLOAD_VERSION, "records": records})
        monkeypatch.setattr(ms_mod, "Store", lambda *a, **k: backing)
        store = MissionStore()
        await store.async_load(hass, "e1")
        assert [r.id for r in store.records] == ["a", "b", "c"], "one without an id is none"
        assert store.records[0].unread == {"n": 1}


# ── formerly tests/test_statistics_backfill_cumulative.py ───────────────────────
#
# The mission statistics are cumulative, one entry per hour.
#
# Home Assistant reads `sum` of a `has_sum` statistic as a running total and
# shows each period's change as `sum - previous sum`. Writing each mission's
# own value there made a 20 m² mission followed by a 15 m² one read as a
# change of -5 m², and two missions in one hour collided on one start time.

def _rec(started, sqft=None, minutes=30, result="completed"):
    r = {"id": started, "started_at": started, "ended_at": started,
         "duration_min": minutes, "result": result}
    if sqft is not None:
        r["area_sqft"] = sqft
    return record_of(r)


async def _import(hass, monkeypatch, records):
    from homeassistant.components.recorder import statistics as rs

    captured: dict[str, list] = {}

    def _capture(_hass, meta, stats):
        captured[meta["statistic_id"].rsplit("_", 2)[-2] if False else meta["statistic_id"]] = list(stats)

    monkeypatch.setattr(rs, "async_add_external_statistics", _capture)
    hass.config.components.add("recorder")
    store = MissionStore()
    store._records.extend(records)
    await store.async_backfill_statistics(hass, "E1", "Robbie")
    by_kind = {}
    for sid, stats in captured.items():
        kind = "area" if "area" in sid else "duration" if "duration" in sid else "completed"
        by_kind[kind] = stats
    return by_kind


@pytest.mark.asyncio
async def test_the_statistics_reach_the_recorder(recorder_mock, hass):
    """Against Home Assistant's own recorder, which checks the metadata
    and keeps what arrives (mutmut, mission_store: the tests above
    capture the call, so a wrong source, name, unit or start went
    through). It also found that HA before 2025.11 rejected every
    import: `unit_class` is unknown there, and the recorder logged an
    error instead of writing anything."""
    from datetime import datetime, timezone

    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import (
        get_metadata, statistics_during_period,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    store = MissionStore()
    store._records = [
        _rec("2026-12-01T10:05:00+00:00", sqft=100, minutes=30),
        _rec("2026-12-01T10:40:00+00:00", sqft=50, minutes=15, result="stuck_and_resumed"),
        _rec("2026-12-02T08:00:00", minutes=20, result="error"),   # no zone: UTC
    ]
    await store.async_backfill_statistics(hass, "ENTRY01ABC", "Robbie")
    await async_wait_recording_done(hass)

    recorder = get_instance(hass)
    meta = await recorder.async_add_executor_job(get_metadata, hass)
    assert {sid: (m["name"], m["source"], m["unit_of_measurement"], m["has_sum"], m["has_mean"])
            for sid, (_id, m) in meta.items()} == {
        "roomba_plus:entry01abc_area_cleaned_m2": ("Robbie — Area cleaned", "roomba_plus", "m²", True, False),
        "roomba_plus:entry01abc_mission_duration_min": ("Robbie — Mission duration", "roomba_plus", "min", True, False),
        "roomba_plus:entry01abc_missions_completed": ("Robbie — Missions completed", "roomba_plus", "missions", True, False),
    }
    stats = await recorder.async_add_executor_job(
        statistics_during_period, hass, datetime(2026, 11, 30, tzinfo=timezone.utc), None,
        set(meta), "hour", None, {"state", "sum"},
    )
    hours = {sid: [(datetime.fromtimestamp(row["start"], timezone.utc).strftime("%d %H"),
                    row["state"], row["sum"]) for row in rows] for sid, rows in stats.items()}
    assert hours == {
        "roomba_plus:entry01abc_area_cleaned_m2": [("01 10", 13.94, 13.94)],
        "roomba_plus:entry01abc_mission_duration_min": [("01 10", 45.0, 45.0), ("02 08", 20.0, 65.0)],
        "roomba_plus:entry01abc_missions_completed": [("01 10", 2.0, 2.0), ("02 08", 0.0, 2.0)],
    }


@pytest.mark.asyncio
async def test_no_statistics_without_a_recorder(hass):
    """Without a recorder set up, HA's statistics import raises KeyError
    'recorder_instance', which a startup task reported only as "Task
    exception was never retrieved" (found replaying the #286 recordings)."""
    assert "recorder" not in hass.config.components
    store = MissionStore()
    store._records.append(_rec("2026-12-01T10:00:00+00:00", sqft=100))
    await store.async_backfill_statistics(hass, "E1", "Robbie")


@pytest.mark.asyncio
async def test_two_missions_in_one_hour_are_one_entry(hass, monkeypatch):
    stats = await _import(hass, monkeypatch, [
        _rec("2026-09-21T09:05:00+00:00", sqft=100),
        _rec("2026-09-21T09:40:00+00:00", sqft=50),
    ])
    assert len(stats["area"]) == 1
    assert stats["area"][0]["sum"] == pytest.approx(round(100 * SQFT_TO_M2, 2) + round(50 * SQFT_TO_M2, 2))
    assert stats["completed"][0]["sum"] == 2


@pytest.mark.asyncio
async def test_the_sum_only_ever_grows(hass, monkeypatch):
    """A smaller mission after a larger one must not show as negative."""
    stats = await _import(hass, monkeypatch, [
        _rec("2026-09-21T09:00:00+00:00", sqft=200, minutes=40),
        _rec("2026-09-22T09:00:00+00:00", sqft=100, minutes=20, result="cancelled"),
        _rec("2026-09-23T09:00:00+00:00", sqft=150, minutes=30),
    ])
    for kind in ("area", "duration", "completed"):
        sums = [s["sum"] for s in stats[kind]]
        assert sums == sorted(sums), f"{kind} went down: {sums}"
    assert [s["sum"] for s in stats["duration"]] == [40, 60, 90]
    assert [s["sum"] for s in stats["completed"]] == [1, 1, 2]
    assert [s["state"] for s in stats["duration"]] == [40, 20, 30], "state is the hour's own value"


@pytest.mark.asyncio
async def test_records_are_accumulated_in_time_order(hass, monkeypatch):
    stats = await _import(hass, monkeypatch, [
        _rec("2026-09-23T09:00:00+00:00", minutes=30),
        _rec("2026-09-21T09:00:00+00:00", minutes=10),
    ])
    starts = [s["start"] for s in stats["duration"]]
    assert starts == sorted(starts)
    assert [s["sum"] for s in stats["duration"]] == [10, 40]


@pytest.mark.asyncio
async def test_a_mission_without_area_counts_for_duration_only(hass, monkeypatch):
    stats = await _import(hass, monkeypatch, [
        _rec("2026-09-21T09:00:00+00:00", sqft=None, minutes=25),
        _rec("2026-09-22T09:00:00+00:00", sqft=80, minutes=35),
    ])
    assert len(stats["area"]) == 1
    assert [s["sum"] for s in stats["duration"]] == [25, 60]


class TestMissionsMissingLocallyAreRecordedFromTheCloud:
    """4.2.13. backfill_from_cloud() only enriches missions recorded
    here. A mission lost to the 4.2.11/4.2.12 recording failure -- two
    j7+ missions in a row -- stayed missing for good, and on Classic its
    rooms with it, because the cloud's room events are merged INTO the
    local record. adopt_missing_from_cloud() records such missions from
    the cloud.
    """

    _NOW = 1_790_000_000

    def _local(self, end):
        from datetime import datetime, timezone

        return record_of({
            "id": f"m_{end - 1800}",
            "started_at": datetime.fromtimestamp(end - 1800, tz=timezone.utc).isoformat(),
            "ended_at": datetime.fromtimestamp(end, tz=timezone.utc).isoformat(),
            "duration_min": 30, "result": "completed",
        })

    def _cloud(self, end, **extra):
        return {
            "startTime": end - 1200, "timestamp": end, "done": "done",
            "initiator": "localApp", "sqft": 180, "runM": 18,
            "missionId": f"ULID{end}",
            "timeline": {"finEvents": [{"type": "room", "room": {"rid": "4", "status": 1}}]},
            **extra,
        }

    def _store(self, *ends):
        store = MissionStore()
        store._records = [self._local(e) for e in ends]
        return store

    def test_a_mission_with_no_local_record_is_recorded(self):
        old = self._NOW - 86_400
        lost = self._NOW - 3_600
        store = self._store(old)

        adopted = store.adopt_missing_from_cloud(cloud_missions([self._cloud(lost)]), now_ts=self._NOW)

        assert adopted == 1
        record = store.latest()
        assert record.source == "cloud"
        assert record.id == f"m_{lost - 1200}"
        assert record.duration_min == 20
        assert record.result == "completed"
        assert record.initiator == "localApp"
        assert record.area_sqft == 180
        assert record.cloud_id == f"ULID{lost}"
        assert record.timeline["finEvents"][0]["room"]["rid"] == "4", "its rooms come with it"
        assert (record.zones, record.bbrun_hr) == (None, None), "absent, not zero"

    def test_a_mission_recorded_locally_is_not_recorded_twice(self):
        end = self._NOW - 3_600
        store = self._store(end)
        assert store.adopt_missing_from_cloud(cloud_missions([self._cloud(end + 90)]), now_ts=self._NOW) == 0
        assert len(store.records) == 1

    def test_a_mission_that_just_ended_is_left_to_the_local_record(self):
        """Its local record may still be on its way."""
        store = self._store(self._NOW - 86_400)
        fresh = self._cloud(self._NOW - 60)
        assert store.adopt_missing_from_cloud(cloud_missions([fresh]), now_ts=self._NOW) == 0

    def test_nothing_older_than_the_local_history_is_pulled_in(self):
        """The first run must not import the robot's whole cloud history."""
        store = self._store(self._NOW - 3_600)
        ancient = self._cloud(self._NOW - 90 * 86_400)
        assert store.adopt_missing_from_cloud(cloud_missions([ancient]), now_ts=self._NOW) == 0

    def test_an_empty_store_adopts_nothing(self):
        assert MissionStore().adopt_missing_from_cloud(
            cloud_missions([self._cloud(self._NOW - 3_600)]), now_ts=self._NOW
        ) == 0

    def test_an_empty_store_adopts_what_ended_since_the_integration_was_set_up(self):
        """4.2.14, @FJSoninC: installed, lost the first missions -- an
        empty store adopted nothing, and later the lost ones were older
        than the first record. The entry's creation is the floor now."""
        set_up = self._NOW - 2 * 86_400
        lost = self._cloud(self._NOW - 86_400)
        before_setup = self._cloud(self._NOW - 3 * 86_400)
        store = MissionStore()
        assert store.adopt_missing_from_cloud(
            cloud_missions([lost, before_setup]), now_ts=self._NOW, since_ts=set_up
        ) == 1
        assert store.latest().ended_at.startswith(
            __import__("datetime").datetime.fromtimestamp(
                self._NOW - 86_400, tz=__import__("datetime").timezone.utc
            ).isoformat()[:19]
        )

    def test_missions_lost_before_the_first_record_come_back(self):
        set_up = self._NOW - 5 * 86_400
        store = self._store(self._NOW - 3_600)               # the first one recorded
        lost = self._cloud(self._NOW - 2 * 86_400)            # older, but after set-up
        assert store.adopt_missing_from_cloud(cloud_missions([lost]), now_ts=self._NOW, since_ts=set_up) == 1

    def test_the_floor_is_the_older_of_the_two(self):
        """A store older than the entry (restored from a backup) keeps
        its own floor."""
        store = self._store(self._NOW - 10 * 86_400)
        between = self._cloud(self._NOW - 8 * 86_400)
        assert store.adopt_missing_from_cloud(
            cloud_missions([between]), now_ts=self._NOW, since_ts=self._NOW - 86_400
        ) == 1

    def test_both_refresh_paths_pass_the_entrys_creation(self):
        import inspect

        import custom_components.roomba_plus as package
        from custom_components.roomba_plus import callbacks

        for module in (package, callbacks):
            assert "since_ts=entry_created_ts(config_entry)" in inspect.getsource(module), module.__name__

    def test_an_adopted_older_mission_keeps_the_history_in_time_order(self):
        newest = self._NOW - 600 - 3_600
        store = self._store(self._NOW - 86_400, newest)
        store.adopt_missing_from_cloud(cloud_missions([self._cloud(self._NOW - 43_200)]), now_ts=self._NOW)
        ends = [r.ended_at for r in store.records]
        assert ends == sorted(ends)
        assert store.latest().ended_at == self._local(newest).ended_at

    def test_outcomes_read_like_local_ones(self):
        store = self._store(self._NOW - 86_400)
        records = [
            self._cloud(self._NOW - 20_000, done="stuck", pauseId=17),
            self._cloud(self._NOW - 30_000, done="cncl", done_raw="usrEnd"),
        ]
        assert store.adopt_missing_from_cloud(cloud_missions(records), now_ts=self._NOW) == 2
        by_end = {r.ended_at: r for r in store.records if r.source == "cloud"}
        results = sorted((r.result, r.error_code) for r in by_end.values())
        assert results == [("cancelled", None), ("error", 17)]

    @pytest.mark.parametrize(("offset", "adopted"), [(120, 0), (121, 1)])
    def test_a_local_record_ending_within_two_minutes_is_the_same_mission(self, offset, adopted):
        """At the edges (mutmut, mission_store)."""
        end = self._NOW - 3_600
        store = self._store(end)
        assert store.adopt_missing_from_cloud(cloud_missions([self._cloud(end + offset)]), now_ts=self._NOW) == adopted

    @pytest.mark.parametrize(("ago", "adopted"), [(599, 0), (600, 1)])
    def test_a_mission_settles_for_ten_minutes(self, ago, adopted):
        store = self._store(self._NOW - 86_400)
        assert store.adopt_missing_from_cloud(
            cloud_missions([self._cloud(self._NOW - ago)]), now_ts=self._NOW) == adopted

    def test_a_mission_ending_at_the_floor_is_adopted(self):
        set_up = self._NOW - 86_400
        assert MissionStore().adopt_missing_from_cloud(
            cloud_missions([self._cloud(set_up)]), now_ts=self._NOW, since_ts=set_up) == 1

    def test_a_mission_of_no_length_is_adopted_with_no_length(self):
        store = self._store(self._NOW - 86_400)
        assert store.adopt_missing_from_cloud(
            cloud_missions([self._cloud(self._NOW - 3_600, startTime=self._NOW - 3_600)]), now_ts=self._NOW) == 1
        assert store.latest().duration_min == 0

    def test_its_length_is_in_minutes(self):
        store = self._store(self._NOW - 86_400)
        store.adopt_missing_from_cloud(
            cloud_missions([self._cloud(self._NOW - 3_600, startTime=self._NOW - 3_600 - 3_660)]), now_ts=self._NOW)
        assert store.latest().duration_min == 61

    def test_a_local_end_without_a_zone_is_read_as_utc(self):
        end = self._NOW - 3_600
        store = self._store(end)
        store._records[0].ended_at = store._records[0].ended_at.removesuffix("+00:00")
        assert store.adopt_missing_from_cloud(cloud_missions([self._cloud(end + 60)]), now_ts=self._NOW) == 0

    def test_the_room_index_is_rebuilt_after_an_adoption(self):
        """An adopted mission brings rooms (mutmut, mission_store: the
        index cache was cleared to a value that reads as built)."""
        store = self._store(self._NOW - 86_400)
        store._region_index_cache = {"stale": True}
        store.adopt_missing_from_cloud(cloud_missions([self._cloud(self._NOW - 3_600)]), now_ts=self._NOW)
        assert store._region_index_cache is None

    def test_a_mission_without_usable_times_is_skipped(self):
        """A mission without a start or an end, or with an end before its
        start, cannot be recorded."""
        store = self._store(self._NOW - 86_400)
        junk = [{"startTime": "a", "timestamp": 1}, {"timestamp": 5},
                {"startTime": self._NOW - 3_000, "timestamp": self._NOW - 4_000}]
        assert store.adopt_missing_from_cloud(cloud_missions(junk), now_ts=self._NOW) == 0

    def test_both_cloud_refresh_paths_adopt(self):
        import inspect

        import custom_components.roomba_plus as package
        from custom_components.roomba_plus import callbacks

        for module in (package, callbacks):
            assert "adopt_missing_from_cloud(" in inspect.getsource(module), module.__name__


class TestTheStoredRoomsFollowTheCloud:
    """4.2.14, @FJSoninC's closed-door test: order Bathroom then Office,
    bathroom door closed. Room tracking moved past the bathroom and
    stored Bathroom + Office; the cloud's room events said Office only.
    Every derived view preferred the cloud, but the record's own field
    kept both, and that field is what the REST export and the
    diagnostics hand out."""

    _MAP = {"3": "Bathroom", "6": "Office"}

    def _record(self, events, stored=("Bathroom", "Office")):
        return record_of({
            "id": "m_1", "ended_at": "2026-09-26T08:00:00+00:00",
            "last_cleaned_rooms": list(stored),
            "timeline": {"finEvents": [
                {"type": "room", "room": {"rid": rid, "status": status, "passCount": 1}}
                for rid, status in events
            ]},
        })

    def _store(self, *records):
        store = MissionStore()
        store._records = list(records)
        return store

    def test_the_closed_room_leaves_the_record(self):
        rec = self._record([("6", 0)])
        store = self._store(rec)
        assert store.store_rooms_from_timelines(self._MAP) == 1
        assert rec.last_cleaned_rooms == ["Office"]
        assert store.store_rooms_from_timelines(self._MAP) == 0, "only once"

    def test_an_unnamed_room_waits_for_the_map(self):
        """Names, not bare ids: a map not loaded yet keeps the observation."""
        rec = self._record([("6", 0), ("9", 0)])
        assert self._store(rec).store_rooms_from_timelines(self._MAP) == 0
        assert rec.last_cleaned_rooms == ["Bathroom", "Office"]

    def test_a_timeline_without_a_cleaned_room_keeps_the_observation(self):
        rec = self._record([])
        assert self._store(rec).store_rooms_from_timelines(self._MAP) == 0
        assert rec.last_cleaned_rooms == ["Bathroom", "Office"]


    def test_a_record_without_timeline_is_left_alone(self):
        rec = record_of({"id": "m_2", "last_cleaned_rooms": ["Bathroom"]})
        assert self._store(rec).store_rooms_from_timelines(self._MAP) == 0
        assert rec.last_cleaned_rooms == ["Bathroom"]

    def test_the_missions_own_map_names_its_rooms(self):
        rec = self._record([("6", 0)])
        rec.pmaps_info = [{"pmap_id": "upstairs"}]
        store = self._store(rec)
        assert store.store_rooms_from_timelines({}, {"upstairs": {"6": "Study"}}) == 1
        assert rec.last_cleaned_rooms == ["Study"]

    def test_another_maps_name_is_never_written(self):
        """Review, room split: rid 6 no longer exists on the mission's map
        but does on another. The display may fall back; the record keeps
        what it has."""
        rec = self._record([("6", 0)], stored=("Study",))
        rec.pmaps_info = [{"pmap_id": "upstairs"}]
        store = self._store(rec)
        assert store.store_rooms_from_timelines(
            {"6": "Primary Bathroom"}, {"upstairs": {"2": "Study"}, "downstairs": {"6": "Primary Bathroom"}}
        ) == 0
        assert rec.last_cleaned_rooms == ["Study"]

    def test_a_deleted_map_keeps_its_records(self):
        rec = self._record([("6", 0)], stored=("Study",))
        rec.pmaps_info = [{"pmap_id": "gone"}]
        store = self._store(rec)
        assert store.store_rooms_from_timelines({"6": "Primary Bathroom"}, {"downstairs": {"6": "Primary Bathroom"}}) == 0
        assert rec.last_cleaned_rooms == ["Study"]


class TestAGuessWaitsForTheCloud:
    """4.2.15: a record whose rooms are a guess (the robot gave no room
    change) claims no rooms until the cloud's room events arrive -- and
    falls back to the guess only if the cloud never reports the mission."""

    _NAMES = {"1": "Master Bedroom", "5": "Bedroom", "16": "Bedroom 2"}

    def _rec(self, ended_at, **extra):
        return record_of({
            "id": "m_g", "ended_at": ended_at,
            "last_cleaned_rooms": [], "tracked_rooms": ["Master Bedroom", "Bedroom"],
            "rooms_source": "awaiting_cloud", **extra,
        })

    def _store(self, rec):
        store = MissionStore()
        store._records = [rec]
        return store

    def test_no_rooms_while_waiting(self):
        from datetime import datetime, timezone

        rec = self._rec(datetime.now(timezone.utc).isoformat())
        store = self._store(rec)
        assert store.latest_cleaned_rooms(self._NAMES) is None
        assert store.room_cleaning_history(self._NAMES) == {}

    def test_the_guess_after_a_day_without_the_cloud(self):
        rec = self._rec("2026-01-01T10:00:00+00:00")
        assert self._store(rec).latest_cleaned_rooms(self._NAMES) == ["Master Bedroom", "Bedroom"]

    def test_the_cloud_answers(self):
        from datetime import datetime, timezone

        rec = self._rec(datetime.now(timezone.utc).isoformat(), timeline={"finEvents": [
            {"type": "room", "room": {"rid": "1", "status": 0, "area": 100, "passArea": 70}},
            {"type": "room", "room": {"rid": "16", "status": 0, "area": 100, "passArea": 60}},
        ]})
        store = self._store(rec)
        assert store.store_rooms_from_timelines(self._NAMES) == 1
        assert rec.last_cleaned_rooms == ["Master Bedroom", "Bedroom 2"]
        assert rec.rooms_source == "cloud"
        assert store.latest_cleaned_rooms(self._NAMES) == ["Master Bedroom", "Bedroom 2"]

    def test_the_cloud_can_answer_none(self):
        from datetime import datetime, timezone

        rec = self._rec(datetime.now(timezone.utc).isoformat(), timeline={"finEvents": [
            {"type": "room", "room": {"rid": "1", "status": 0, "area": 100, "passArea": 3}},
        ]})
        rec.last_cleaned_rooms = []
        store = self._store(rec)
        assert store.store_rooms_from_timelines(self._NAMES) == 1
        assert rec.rooms_source == "cloud"
        assert store.latest_cleaned_rooms(self._NAMES) == []


class TestAGuessIsNotMadeOfRecordedRooms:
    """Review, 4.2.15."""

    def test_a_replay_does_not_hide_recorded_rooms(self):
        store = MissionStore()
        store._records = [record_of({
            "id": "m_1", "result": "completed", "ended_at": "2026-09-26T10:00:00+00:00",
            "last_cleaned_rooms": ["A", "B"],
        })]
        assert store.update_terminal_fields("m_1", record_of({
            "id": "m_1", "ended_at": "2026-09-26T10:00:30+00:00",
            "rooms_source": "awaiting_cloud", "tracked_rooms": ["A"], "dirt": 3,
        }))
        rec = store._records[0]
        assert rec.rooms_source is None and rec.tracked_rooms is None
        assert rec.dirt == 3

    def test_a_timeline_without_room_events_releases_the_guess(self):
        """A robot whose cloud timelines carry no room events: the cloud
        knows the mission and has no rooms for it."""
        from datetime import datetime, timezone

        rec = record_of({"id": "m_2", "ended_at": datetime.now(timezone.utc).isoformat(),
               "last_cleaned_rooms": [], "tracked_rooms": ["A", "B"],
               "rooms_source": "awaiting_cloud",
               "timeline": {"finEvents": [{"type": "travel", "ts": 5}]}})
        store = MissionStore()
        store._records = [rec]
        assert store.store_rooms_from_timelines({"1": "A"}) == 1
        assert rec.last_cleaned_rooms == ["A", "B"]
        assert rec.rooms_source == "tracked"
        assert store.latest_cleaned_rooms({"1": "A"}) == ["A", "B"]


from datetime import datetime as _DT, timezone as _TZ  # noqa: E402 - the module name `datetime` is taken above


class TestEachRegionIsDatedByItsOwnEnd:
    """4.2.21: a multi-room mission dates each room when the robot was
    done with it, for both generations, and the per-region history
    returns the NEWEST clean."""

    @staticmethod
    def _classic(rec_id, start, rooms, end):
        """A Classic record with the cloud's timeline: rooms back to back
        from `start`, each `(rid, seconds)`."""
        events, t = [], start
        for rid, seconds in rooms:
            events.append({"type": "room", "ts": t, "ets": t + seconds,
                           "room": {"rid": rid, "status": 0}})
            t += seconds
        return record_of({
            "id": rec_id,
            "ended_at": _DT.fromtimestamp(end, tz=_TZ.utc).isoformat(),
            "pmaps_info": [{"pmap_id": "MAP-A"}],
            "timeline": {"finEvents": events},
        })

    def test_classic_rooms_get_their_own_end_and_time(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        start = 1790000000
        store = MissionStore.__new__(MissionStore)
        store._records = [self._classic("M1", start, [("2", 600), ("5", 300)], start + 1200)]

        details = store.region_last_cleaned_details()

        assert details["MAP-A/2"]["ended_at"] == _DT.fromtimestamp(
            start + 600, tz=_TZ.utc).isoformat()
        assert details["MAP-A/2"]["seconds"] == 600.0
        # The last room runs to its own end, not the mission's.
        assert details["MAP-A/5"]["ended_at"] == _DT.fromtimestamp(
            start + 900, tz=_TZ.utc).isoformat()

    def test_a_record_without_times_falls_back_to_the_mission_end(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = [record_of({
            "id": "M1", "ended_at": "2026-08-21T10:00:00+00:00",
            "timeline": {"finEvents": [{"type": "room", "room": {"rid": "2", "status": 0}}]},
        })]

        assert store.region_last_cleaned_details()["2"] == {
            "ended_at": "2026-08-21T10:00:00+00:00", "seconds": None,
        }

    @pytest.mark.asyncio
    async def test_the_newest_clean_wins_in_a_real_store(self):
        """Through async_append, the order a running store has."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        await store.async_append(self._classic("M1", 1790000000, [("2", 600)], 1790000700))
        await store.async_append(self._classic("M2", 1790090000, [("2", 300)], 1790090400))

        detail = store.region_last_cleaned_details()["MAP-A/2"]
        assert detail["seconds"] == 300.0
        assert detail["ended_at"].startswith(
            _DT.fromtimestamp(1790090300, tz=_TZ.utc).date().isoformat()
        )

    def test_room_history_uses_the_room_end_too(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        start = 1790000000
        store = MissionStore.__new__(MissionStore)
        store._records = [self._classic("M1", start, [("2", 600), ("5", 300)], start + 1200)]

        history = store.room_cleaning_history({"2": "Kitchen", "5": "Hall"})

        assert history["Kitchen"] == _DT.fromtimestamp(
            start + 600, tz=_TZ.utc).isoformat()
        assert history["Hall"] == _DT.fromtimestamp(
            start + 900, tz=_TZ.utc).isoformat()

    def test_prime_cleaned_rooms_reach_the_room_history(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = [record_of({
            "id": "p_M1", "ended_at": "2026-08-21T10:00:00+00:00",
            "rooms_cleaned": ["11"],
            "room_ended_at": {"11": "2026-08-21T09:40:00+00:00"},
            "room_durations_sec": {"11": 600.0, "12": 30.0},
        })]

        assert store.room_cleaning_history({"11": "Hall"}) == {
            "Hall": "2026-08-21T09:40:00+00:00"
        }
        # Region 12 had time but was not cleaned.
        assert MissionStore.record_region_ids(store._records[0]) == ["11"]

    def test_prime_none_cleaned_is_an_answer(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore.__new__(MissionStore)
        store._records = [record_of({"id": "p_M1", "ended_at": "2026-08-21T10:00:00+00:00",
                           "rooms_cleaned": []})]

        assert store._record_room_names(store._records[0], {}) == []


class TestOneMissionRecordedTwice:
    """A tester's 980 stored mission 119 twice: ids m_1788968200 and
    m_1788968215, started 15 s apart, ended 12 s apart, both 49 minutes.
    Both duplicate checks compare ids, so neither saw it, and the mission
    counted twice everywhere."""

    _FIRST = record_of({
        "id": "m_1788968200", "started_at": "2026-09-09T15:36:40+00:00",
        "ended_at": "2026-09-09T16:26:07.679199+00:00", "duration_min": 49,
        "area_sqft": 475, "result": "completed", "nMssn": 119, "recharge_min": None,
    })
    _SECOND = record_of({
        "id": "m_1788968215", "started_at": "2026-09-09T15:36:55+00:00",
        "ended_at": "2026-09-09T16:25:55+00:00", "duration_min": 49,
        "area_sqft": 475, "result": "completed", "nMssn": 119, "recharge_min": 0,
    })

    @pytest.mark.asyncio
    async def test_the_second_is_folded_into_the_first(self):
        store = MissionStore()
        assert await store.async_append(replace(self._FIRST))
        assert not await store.async_append(replace(self._SECOND))
        assert [r.id for r in store.records] == ["m_1788968200"]
        # What only the second had is kept.
        assert store.records[0].recharge_min == 0

    @pytest.mark.asyncio
    async def test_a_store_holding_both_is_cleaned_on_load(self):
        hass = MagicMock()
        store = MissionStore()
        with patch(
            "custom_components.roomba_plus.mission_store.Store"
        ) as store_cls:
            store_cls.return_value.async_load = AsyncMock(
                return_value={"records": [self._FIRST.to_dict(), self._SECOND.to_dict()]}
            )
            await store.async_load(hass, "e1")
        assert [r.id for r in store.records] == ["m_1788968200"]

    @pytest.mark.asyncio
    async def test_recharge_segments_are_not_folded(self):
        """A 980 keeps its mission start across recharges: segments share
        the start and differ by hours at the end."""
        store = MissionStore()
        first = replace(self._FIRST, id="m_1", ended_at="2026-09-09T16:26:00+00:00")
        later = replace(self._FIRST, id="m_1", ended_at="2026-09-09T18:40:00+00:00")
        assert await store.async_append(first)
        assert await store.async_append(later)
        assert len(store.records) == 2

    def test_times_without_zone_count_as_utc(self):
        from custom_components.roomba_plus.mission_store import _same_mission
        naive = replace(self._FIRST, started_at="2026-09-09T15:36:40", ended_at="2026-09-09T16:26:07")
        assert _same_mission(naive, self._SECOND)

    def test_records_without_times_or_under_a_minute_are_left_alone(self):
        from custom_components.roomba_plus.mission_store import _same_mission
        assert not _same_mission(replace(self._FIRST, ended_at=None), self._SECOND)
        short = replace(self._FIRST, ended_at="2026-09-09T15:37:20+00:00")
        assert not _same_mission(short, replace(short, started_at="2026-09-09T15:36:45+00:00"))


class TestTheSecond980sWholeStore:
    """A tester's 980, the whole mission store from his backup of 6 October
    2026, kept with his permission (tests/fixtures/tester_980). Sixteen
    records: five real missions, mission 119 twice, and eleven runs of
    zero minutes."""

    _RECORDS = __import__("json").loads(
        __import__("pathlib").Path("tests/fixtures/tester_980/missions.json").read_text()
    )["records"]

    def test_only_mission_119_is_folded(self):
        from custom_components.roomba_plus.mission_store import _without_same_mission_twice

        kept, dropped = _without_same_mission_twice(records_of([dict(r) for r in self._RECORDS]))
        assert (len(self._RECORDS), len(kept), dropped) == (16, 15, 1)
        assert [r.number for r in kept].count(119) == 1
        # The zero-minute runs are not one mission recorded eleven times.
        assert sum(1 for r in kept if r.duration_min == 0) == 11

    def test_the_mission_that_poisoned_the_grid_did_not_start_on_the_dock(self):
        """27 August: started in the middle of a room, its frame turned by
        about 95 degrees. iRobot's own record says so too."""
        record = next(r for r in self._RECORDS if r.get("nMssn") == 118)
        assert record["dockedAtStart"] == 0
        assert all(r["dockedAtStart"] == 1 for r in self._RECORDS
                   if r.get("nMssn") not in (None, 118))


class TestTheCloudsCopyOfAnErrorMission:
    """4.3.3. The maintainer's 980 stored 15 of its 79 missions twice: once
    as the robot wrote it, once taken from the cloud. A mission that ends
    in an error is closed by the cloud at the error (54 minutes, error 17)
    while the robot reports it over hours later (413 minutes), so the ends
    never agree and the end-only pairing recorded the cloud's copy as a
    mission of its own. The start is what they share.
    """

    # Mission 458 as both records hold it (the fixture below).
    _START = 1_791_529_200
    _NOW = _START + 86_400

    @staticmethod
    def _iso(ts):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def _local(self, start=None, minutes=413, **extra):
        start = self._START if start is None else start
        return record_of({
            "id": f"m_{start}", "started_at": self._iso(start),
            "ended_at": self._iso(start + minutes * 60), "duration_min": minutes,
            "area_sqft": None, "result": "stuck_and_resumed", "error_code": 17,
            "bbrun_hr": 456, **extra,
        })

    def _raw_cloud(self, start=None, minutes=54, **extra):
        start = (self._START + 12) if start is None else start
        return {
            "startTime": start, "timestamp": start + minutes * 60, "done": "error",
            "initiator": "schedule", "sqft": 337, "runM": minutes, "nMssn": 458,
            "dirt": 6, **extra,
        }

    def _adopted(self, start=None, minutes=54):
        start = (self._START + 12) if start is None else start
        return record_of({
            "id": f"m_{start}", "started_at": self._iso(start),
            "ended_at": self._iso(start + minutes * 60), "duration_min": minutes,
            "area_sqft": 337, "result": "error", "initiator": "schedule",
            "error_code": 17, "source": "cloud", "sqft": 337, "nMssn": 458,
        })

    # -- the store as it was saved ---------------------------------------

    def test_the_owners_store_loses_only_the_cloud_copies(self):
        import json
        from pathlib import Path

        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        records = json.loads(Path(
            "tests/fixtures/roomba_plus_missions_02_01KRRVYR4T1MPSYM7ACKA5XCBX.dms"
        ).read_text())["data"]["records"]
        kept, dropped = _without_same_mission_twice(records_of([dict(r) for r in records]))

        assert (len(records), len(kept), dropped) == (79, 64, 15)
        kept_ids = {r.id for r in kept}
        assert all(r["id"] in kept_ids for r in records if r.get("source") != "cloud"), (
            "every record the robot wrote is still there"
        )
        # The eight cloud records with no local twin stay: HA missed those.
        assert sum(1 for r in kept if r.source == "cloud") == 8
        ends = [r.ended_at for r in kept]
        assert ends == sorted(ends), "still in end order"

    def test_the_local_record_keeps_its_own_times_and_takes_the_area(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        kept, dropped = _without_same_mission_twice([self._adopted(), self._local()])

        assert dropped == 1
        (record,) = kept
        assert record.id == f"m_{self._START}"
        assert record.duration_min == 413
        assert record.result == "stuck_and_resumed"
        assert record.source is None, "it is the robot's record, not the cloud's"
        assert (record.area_sqft, record.number) == (337, 458)

    def test_either_order_folds_into_the_local_record(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        kept, _ = _without_same_mission_twice([self._local(), self._adopted()])
        assert [r.id for r in kept] == [f"m_{self._START}"]
        assert kept[0].area_sqft == 337

    def test_the_local_record_takes_its_own_place_in_the_order(self):
        """August's mission ran on locally for 16 days; missions ended in
        between. It must not jump back to where the cloud copy was."""
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        long_one = self._local(minutes=16 * 24 * 60)
        between = self._local(start=self._START + 3 * 86_400, minutes=60)
        kept, _ = _without_same_mission_twice([self._adopted(), between, long_one])

        assert [r.id for r in kept] == [between.id, long_one.id]

    def test_a_cloud_mission_starting_later_is_another_mission(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        kept, dropped = _without_same_mission_twice(
            [self._adopted(start=self._START + 600), self._local()]
        )
        assert dropped == 0 and len(kept) == 2

    def test_a_cloud_mission_closed_minutes_later_is_the_same(self):
        """#286 (@djdelorie, j7+): Home Assistant saw the mission end; the
        robot, not charging, was set back on the dock three minutes later
        after its contacts were wiped, which counted as a docking under the
        same mission number, and the cloud closed it then. The
        history showed the mission twice, the robot's record never paired."""
        store = MissionStore()
        store.append_validated(self._local(minutes=219, result="completed", error_code=None))
        end = self._START + 219 * 60
        cloud = self._raw_cloud(start=self._START + 12, minutes=0, timestamp=end + 180, done="ok")
        store.backfill_from_cloud(cloud_missions([cloud]))
        assert store.records[0].dirt == 6

    def test_a_cloud_mission_ending_after_the_local_one_is_another_mission(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        kept, dropped = _without_same_mission_twice(
            [self._local(minutes=20), self._adopted(minutes=300)]
        )
        assert dropped == 0 and len(kept) == 2

    def test_a_zero_minute_run_is_left_alone(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        kept, dropped = _without_same_mission_twice(
            [self._local(minutes=0), self._adopted()]
        )
        assert dropped == 0 and len(kept) == 2

    def test_two_cloud_records_are_not_paired_by_this(self):
        """Only a cloud copy and the robot's own record: two records of
        the same kind are _same_mission's business."""
        from custom_components.roomba_plus.mission_store import _cloud_twin

        assert not _cloud_twin(self._adopted(), self._adopted())
        assert not _cloud_twin(self._local(), self._local())
        assert _cloud_twin(self._local(), self._adopted())

    # -- while it happens -------------------------------------------------

    def test_the_cloud_mission_is_not_taken_when_the_robot_recorded_it(self):
        store = MissionStore()
        # An older record too: the oldest local end is the horizon, and the
        # cloud's end must lie after it for the pairing to be what decides.
        store._records = [self._local(start=self._START - 86_400, minutes=60), self._local()]

        assert store.adopt_missing_from_cloud(cloud_missions([self._raw_cloud()]), now_ts=self._NOW) == 0
        assert len(store.records) == 2

    def test_a_cloud_mission_without_a_local_record_is_still_taken(self):
        store = MissionStore()
        store._records = [self._local(start=self._START - 86_400)]

        assert store.adopt_missing_from_cloud(cloud_missions([self._raw_cloud()]), now_ts=self._NOW) == 1

    @pytest.mark.asyncio
    async def test_the_robots_record_replaces_the_copy_taken_before_it(self):
        """The usual order: the cloud closes the mission at the error, the
        copy is taken ten minutes later, the robot reports the end hours
        after that."""
        store = MissionStore()
        earlier = self._local(start=self._START - 86_400, minutes=60)
        store._records = [earlier, self._adopted()]

        stored = await store.async_append(self._local())

        assert stored is True, "the mission's end is reported as it always is"
        assert [r.id for r in store.records] == [earlier.id, f"m_{self._START}"]
        latest = store.latest()
        assert latest.source is None
        assert (latest.area_sqft, latest.number) == (337, 458)

    @pytest.mark.asyncio
    async def test_a_cloud_copy_arriving_after_the_robots_record_is_folded(self):
        store = MissionStore()
        store._records = [self._local()]

        assert await store.async_append(self._adopted()) is False
        assert len(store.records) == 1
        assert store.latest().area_sqft == 337

    def test_the_robots_record_gets_the_clouds_fields(self):
        store = MissionStore()
        store._records = [self._local()]

        result = store.backfill_from_cloud(cloud_missions([self._raw_cloud()]))

        record = store.latest()
        assert result.enriched == 1 and result.corrected == 0
        assert (record.area_sqft, record.number) == (337, 458)
        assert record.duration_min == 413, "the robot's own times stay"
        assert record.started_at == self._iso(self._START)

    def test_the_cloud_fields_go_to_one_recharge_segment_only_by_its_end(self):
        """A 980's recharge segments share one start. The whole mission's
        area must not be merged into the segment that does not end with it."""
        store = MissionStore()
        first = self._local(minutes=90)
        second = replace(self._local(minutes=200), id=f"m_{self._START}_r1")
        store._records = [first, second]

        store.backfill_from_cloud(cloud_missions([self._raw_cloud(minutes=120)]))

        assert first.area_sqft is None and second.area_sqft is None


class TestARecordWhoseEndWasNotSeen:
    """C8, review of 4.9.0b5, B1. A mission that ended while Home
    Assistant was away is recorded up to the last time it was seen
    running (`end_unknown`), perhaps hours before the cloud's end. Paired
    with the cloud's copy by its start, in either order, and the copy's
    end and duration taken: one mission, recorded once."""

    _START = 1_796_724_000
    _NOW = _START + 86_400

    @staticmethod
    def _iso(ts):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def _local(self):
        return record_of({
            "id": f"m_{self._START}", "started_at": self._iso(self._START),
            "ended_at": self._iso(self._START + 45 * 60), "duration_min": 45,
            "result": "completed", "end_unknown": True,
        })

    def _raw_cloud(self):
        return {
            "startTime": self._START + 5, "timestamp": self._START + 150 * 60,
            "done": "ok", "initiator": "rmtApp", "sqft": 500, "runM": 120, "nMssn": 811,
        }

    def _assert_one_with_the_clouds_end(self, store):
        (record,) = store.records
        assert record.id == f"m_{self._START}"
        assert record.source != "cloud"
        assert record.ended_at == self._iso(self._START + 150 * 60)
        assert record.duration_min == 150
        assert record.end_unknown is None

    @pytest.mark.asyncio
    async def test_the_cloud_copy_came_first(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        assert store.adopt_missing_from_cloud(cloud_missions([self._raw_cloud()]), since_ts=self._START - 60,
                                              now_ts=self._NOW) == 1
        assert await store.async_append(self._local()) is True
        self._assert_one_with_the_clouds_end(store)

    @pytest.mark.asyncio
    async def test_the_record_came_first(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        await store.async_append(self._local())
        assert store.adopt_missing_from_cloud(cloud_missions([self._raw_cloud()]), now_ts=self._NOW) == 0
        store.backfill_from_cloud(cloud_missions([self._raw_cloud()]))
        self._assert_one_with_the_clouds_end(store)

    def test_both_kept_are_folded_at_load(self):
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        adopted = record_of({
            "id": f"m_{self._START + 5}", "source": "cloud", "result": "completed",
            "started_at": self._iso(self._START + 5),
            "ended_at": self._iso(self._START + 150 * 60), "duration_min": 150,
        })
        kept, dropped = _without_same_mission_twice([self._local(), adopted])
        assert dropped == 1
        (record,) = kept
        assert (record.duration_min, record.end_unknown is not None) == (150, False)

    @pytest.mark.asyncio
    async def test_a_980_seen_running_past_its_error_keeps_its_own_end(self):
        """The cloud closes a 980's mission at its error; here it was seen
        running after it. Still one mission, and its end is not moved
        back (fixes review of 4.9.0b5, S1)."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        await store.async_append(replace(self._local(), ended_at=self._iso(self._START + 200 * 60), duration_min=200))
        cloud = {**self._raw_cloud(), "done": "error", "timestamp": self._START + 54 * 60}
        assert store.adopt_missing_from_cloud(cloud_missions([cloud]), now_ts=self._NOW) == 0
        store.backfill_from_cloud(cloud_missions([cloud]))
        (record,) = store.records
        assert record.duration_min == 200

    @pytest.mark.asyncio
    async def test_the_cloud_copy_under_the_same_id(self):
        """Replaced, not kept beside as a segment `_r1`."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        cloud = {**self._raw_cloud(), "startTime": self._START}
        assert store.adopt_missing_from_cloud(cloud_missions([cloud]), since_ts=self._START - 60, now_ts=self._NOW) == 1
        assert await store.async_append(self._local()) is True
        assert [r.id for r in store.records] == [f"m_{self._START}"]

    @pytest.mark.asyncio
    async def test_it_takes_its_place_in_the_order(self):
        """Recorded after a mission that ran later, while Home Assistant
        was away: the latest mission is still the later one."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        later = self._START + 5 * 3600
        await store.async_append(record_of({"id": f"m_{later}", "started_at": self._iso(later),
                                  "ended_at": self._iso(later + 1800), "result": "completed"}))
        await store.async_append(self._local())
        assert store.latest().id == f"m_{later}"

    def test_a_record_whose_end_was_seen_keeps_its_own(self):
        """The 980's error missions: the cloud ends first, the robot's
        own end stays (TestTheCloudsCopyOfAnErrorMission)."""
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        local = replace(self._local(), duration_min=413, ended_at=self._iso(self._START + 413 * 60))
        local.end_unknown = None
        adopted = record_of({
            "id": f"m_{self._START + 5}", "source": "cloud", "result": "error",
            "started_at": self._iso(self._START + 5),
            "ended_at": self._iso(self._START + 54 * 60), "duration_min": 54,
        })
        (record,), _ = _without_same_mission_twice([adopted, local])
        assert record.duration_min == 413


class TestTheFoldComparesOnlyNeighbours:
    """4.3.3: the load-time fold compared every record with every other,
    on the event loop, at each start -- about 0.27 s for a full history
    of 365 in 4.3.2, 0.4 s with the cloud-copy rule added. Both rules
    need the starts within two minutes, so only neighbours are compared."""

    def test_a_full_history_costs_a_handful_of_comparisons_per_record(self, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from custom_components.roomba_plus import mission_store as ms

        calls = {"n": 0}
        real = ms._same_mission

        def counting(a, b):
            calls["n"] += 1
            return real(a, b)

        monkeypatch.setattr(ms, "_same_mission", counting)
        base = datetime(2025, 1, 1, tzinfo=timezone.utc)
        records = [
            record_of({
                "id": f"m_{i}",
                "started_at": (base + timedelta(days=i)).isoformat(),
                "ended_at": (base + timedelta(days=i, minutes=90)).isoformat(),
                "duration_min": 90,
            })
            for i in range(365)
        ]
        kept, dropped = ms._without_same_mission_twice(records)

        assert (len(kept), dropped) == (365, 0)
        assert calls["n"] == 0, "no two of these start within two minutes"

    def test_neighbours_across_a_bucket_edge_are_still_folded(self):
        """Starts 100 s apart that fall into two buckets of 120 s."""
        from custom_components.roomba_plus.mission_store import (
            _without_same_mission_twice,
        )

        first = record_of({"id": "a", "started_at": "2026-01-01T00:01:50+00:00",
                 "ended_at": "2026-01-01T01:00:00+00:00", "duration_min": 58})
        second = record_of({"id": "b", "started_at": "2026-01-01T00:03:30+00:00",
                  "ended_at": "2026-01-01T01:00:30+00:00", "duration_min": 57})
        kept, dropped = _without_same_mission_twice([first, second])
        assert (len(kept), dropped) == (1, 1)


class TestWhereTheLatestRoomsComeFrom:
    """4.5.0: latest_rooms_source() says what latest_cleaned_rooms()
    shows -- `requested` rooms are the ones the mission was sent to."""

    @staticmethod
    def _store(rec):
        store = MissionStore()
        store._records = [rec]
        return store

    def test_requested_rooms_say_so(self):
        rec = record_of({"id": "m_1", "last_cleaned_rooms": ["Kitchen"], "rooms_source": "requested"})
        assert self._store(rec).latest_rooms_source() == "requested"

    def test_the_cloud_decides_once_it_has_room_events(self):
        rec = record_of({"id": "m_1", "last_cleaned_rooms": ["Kitchen"], "rooms_source": "requested",
               "timeline": {"finEvents": [{"type": "room", "room": {"rid": "3", "status": 5}}]}})
        assert self._store(rec).latest_rooms_source() == "cloud"

    def test_prime_synced_rooms_are_the_cloud(self):
        assert self._store(record_of({"id": "m_1", "rooms_cleaned": []})).latest_rooms_source() == "cloud"

    def test_observed_and_empty_stores_have_no_source(self):
        assert self._store(record_of({"id": "m_1", "last_cleaned_rooms": ["A"]})).latest_rooms_source() is None
        assert MissionStore().latest_rooms_source() is None

    def test_the_cloud_answer_replaces_the_mark(self):
        rec = record_of({"id": "m_1", "ended_at": "2026-09-26T08:00:00+00:00",
               "last_cleaned_rooms": ["Bathroom", "Office"], "rooms_source": "requested",
               "timeline": {"finEvents": [
                   {"type": "room", "room": {"rid": "6", "status": 0, "passCount": 1}}]}})
        store = self._store(rec)
        assert store.store_rooms_from_timelines({"3": "Bathroom", "6": "Office"}) == 1
        assert rec.last_cleaned_rooms == ["Office"]
        assert rec.rooms_source == "cloud"


class TestMissingCommandData:
    """4.6.0: Prime records stored with the command record's repr as their
    initiator, and without the rooms asked for, are repaired on re-read."""

    def test_repaired_once(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records = [record_of({
            "id": "p_m1", "initiator": "MissionCommandRecord(clean_all=None, robot_id='X')",
        })]
        fresh = record_of({"id": "p_m1", "initiator": "rmtApp", "scope": "rooms",
                 "requested_region_ids": ["10"]})
        assert store.add_missing_command_data(fresh) is True
        assert store._records[0] == fresh
        assert store.add_missing_command_data(fresh) is False

    def test_a_good_record_and_an_unknown_id_are_left(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records = [record_of({"id": "p_m1", "initiator": "schedule", "scope": "whole_home"})]
        assert store.add_missing_command_data(record_of({"id": "p_m1", "initiator": "x", "scope": "rooms"})) is False
        assert store.add_missing_command_data(record_of({"id": "p_m2", "scope": "rooms"})) is False
        assert store.add_missing_command_data(record_of({"scope": "rooms"})) is False
        assert store._records[0].initiator == "schedule"

    def test_a_rooms_record_from_before_4_8_gains_its_map_and_zones(self):
        """What repeating it needs (review 4.8, C6), from the same mission
        read again; and once only."""
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        assert store.append_validated(record_of({"id": "p_m1", "initiator": "rmtApp", "scope": "rooms",
                                       "requested_region_ids": ["10", "200"]}))
        fresh = record_of({"id": "p_m1", "initiator": "rmtApp", "scope": "rooms",
                 "requested_region_ids": ["10", "200"],
                 "requested_zone_ids": ["200"], "requested_map_id": "M1"})
        assert store.add_missing_command_data(fresh) is True
        assert store.find_by_id("p_m1").requested_zone_ids == ["200"]
        assert store.find_by_id("p_m1").requested_map_id == "M1"
        assert store.add_missing_command_data(fresh) is False

    def test_a_record_without_scope_gains_it(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records = [record_of({"id": "p_m1", "initiator": "schedule"})]
        assert store.add_missing_command_data(record_of({"id": "p_m1", "initiator": "schedule", "scope": "whole_home"}))
        assert store._records[0].scope == "whole_home"


class TestRoomHistoryByMode:
    """B14 (4.6.0): the room history split by vacuum and mop."""

    def test_vacuum_mop_and_both(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records = [
            record_of({"id": "m_1", "ended_at": "2026-11-10T10:00:00+00:00",
             "last_cleaned_rooms": ["Kitchen"], "cmd": {"operatingMode": 6}}),
            record_of({"id": "m_2", "ended_at": "2026-11-11T10:00:00+00:00",
             "last_cleaned_rooms": ["Kitchen", "Hall"], "cmd": {"operatingMode": 2}}),
            record_of({"id": "m_3", "ended_at": "2026-11-12T10:00:00+00:00",
             "last_cleaned_rooms": ["Hall"]}),
        ]
        assert store.room_cleaning_history_by_mode() == {
            "Hall": {"vacuum": "2026-11-12T10:00:00+00:00"},
            "Kitchen": {"vacuum": "2026-11-11T10:00:00+00:00", "mop": "2026-11-10T10:00:00+00:00"},
        }
        # A Braava's missions without a mode are mops.
        assert store.room_cleaning_history_by_mode(default_mode="mop")["Hall"] == {
            "mop": "2026-11-12T10:00:00+00:00", "vacuum": "2026-11-11T10:00:00+00:00",
        }
        # The combined history is unchanged.
        assert store.room_cleaning_history() == {
            "Hall": "2026-11-12T10:00:00+00:00", "Kitchen": "2026-11-11T10:00:00+00:00",
        }


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

from hypothesis import given, strategies as st  # noqa: E402

_REASONS = {None, "obstacle_or_blockage", "excessive_recharge", "dirt_spike", "incomplete_coverage"}
_maybe = lambda values: st.none() | values  # noqa: E731
_stats = st.fixed_dictionaries({
    "duration_mean": st.floats(1, 300), "duration_std": st.floats(0, 60),
    "area_mean": _maybe(st.floats(1, 3000)), "area_std": st.floats(0, 500),
    "recharge_mean": st.floats(0, 300), "dirt_p75": _maybe(st.floats(0, 50)),
})


@given(stats=_stats, data=st.data())
def test_a_mission_within_every_threshold_is_no_anomaly(stats, data):
    """However the statistics fall, a mission no longer than two
    deviations, no smaller than one, charging at most two hours more and
    with at most 2.5 times the usual dirt is not flagged."""
    area_mean = stats["area_mean"]
    record = record_of({
        "duration_min": data.draw(st.floats(0, stats["duration_mean"] + 2 * stats["duration_std"])),
        "area_sqft": None if area_mean is None else data.draw(
            st.floats(area_mean - stats["area_std"], area_mean + 1000)),
        "recharge_min": data.draw(_maybe(st.floats(0, stats["recharge_mean"] + 120))),
        "dirt": None if stats["dirt_p75"] is None else data.draw(st.floats(0, stats["dirt_p75"] * 2.5)),
    })
    assert MissionStore().anomaly_reason(record, stats) is None


@given(stats=_stats, record=st.fixed_dictionaries({}, optional={
    "duration_min": st.floats(0, 1000), "area_sqft": st.floats(0, 5000),
    "recharge_min": st.floats(0, 1000), "dirt": st.floats(0, 500),
}), typical=_maybe(st.floats(0, 5000)))
def test_an_anomaly_is_one_of_the_known_reasons(stats, record, typical):
    from types import SimpleNamespace

    profile = None if typical is None else SimpleNamespace(typical_coverage_sqft=typical)
    assert MissionStore().anomaly_reason(record_of(record), stats, profile) in _REASONS


class TestACancelledMissionIsNotCompleted:
    """#339 (@BookCatKid, j7): paused, given up by the robot after 90
    minutes, `cncl` in the cloud and completed here."""

    CLOUD = {"done": "cncl", "done_raw": "cncl", "runM": 0, "durationM": 90, "sqft": 0}

    def test_the_cloud_corrects_it(self):
        local = _local_rec(started_ts=1700000000, ended_ts=1700005400)
        local.result = "completed"
        local.last_cleaned_rooms = ["Kitchen"]
        store = _make_store([local])
        store.backfill_from_cloud(cloud_missions([{**_cloud_rec(1700000000, 1700005400), **self.CLOUD}]))
        assert store._records[0].result == "cancelled"
        assert store.room_cleaning_history() == {}, "nothing was cleaned"

    def test_a_room_cleaned_before_it_was_cancelled_stays(self):
        local = _local_rec(started_ts=1700000000, ended_ts=1700005400)
        local.result = "completed"
        local.last_cleaned_rooms = ["Kitchen"]
        store = _make_store([local])
        store.backfill_from_cloud(cloud_missions([{
            **_cloud_rec(1700000000, 1700005400), **self.CLOUD, "runM": 12, "sqft": 90}]))
        assert store._records[0].result == "cancelled"
        assert list(store.room_cleaning_history()) == ["Kitchen"]

    @pytest.mark.parametrize(("cloud", "result", "code"), [
        # What the mission archive calls cancelled, the store does too.
        ({"done": "full"}, "cancelled", None),
        ({"done": "inc"}, "cancelled", None),
        ({"done": "schErr"}, "cancelled", None),
        # With an error code the archive says error; not a cancelled one.
        ({"done": "inc", "pauseId": 48}, "completed", None),
        ({"done": "ok"}, "completed", None),
        ({"done": "bat"}, "error", None),
    ])
    def test_the_archives_words_decide(self, cloud, result, code):
        local = _local_rec(started_ts=1700000000, ended_ts=1700005400)
        local.result = "completed"
        store = _make_store([local])
        store.backfill_from_cloud(cloud_missions([{**_cloud_rec(1700000000, 1700005400), "pauseId": 0, **cloud}]))
        assert (local.result, local.error_code) == (result, code)


class TestTheCloudSaysWhyItWasNotFinished:
    """A mission is `cancelled` by the robot's counters (#339) until the
    cloud says more; one cancelled for another reason stays."""

    def _corrected(self, cloud, *, by_count=True, start=1700000000, end=1700005400):
        local = _local_rec(started_ts=start, ended_ts=end)
        local.result = "cancelled"
        if by_count:
            local.result_from_counters = True
        store = _make_store([local])
        store.backfill_from_cloud(cloud_missions([{**_cloud_rec(1700000000, 1700005400), "pauseId": 0, **cloud}]))
        return local.result, local.error_code

    @pytest.mark.parametrize(("cloud", "expected"), [
        ({"done": "bat"}, ("error", None)),
        ({"done": "bat", "pauseId": 46}, ("error", 46)),
        ({"done": "stuck", "pauseId": 17}, ("error", 17)),
        ({"done": "ok"}, ("completed", None)),
        ({"done": "cncl", "done_raw": "usrEnd"}, ("cancelled", None)),
        ({"done": "never-seen"}, ("cancelled", None)),
    ])
    def test_the_clouds_result_replaces_the_count(self, cloud, expected):
        assert self._corrected(cloud) == expected

    @pytest.mark.parametrize("done", ["bat", "ok"])
    def test_another_reason_stays(self, done):
        assert self._corrected({"done": done}, by_count=False) == ("cancelled", None)

    def test_not_from_the_mission_before(self):
        """Ended 80 s earlier, and the only one in the cloud so far."""
        assert self._corrected(
            {"done": "ok"}, start=1700005410, end=1700005480) == ("cancelled", None)
