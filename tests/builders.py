"""Robots, entries and coordinators that several test files build alike."""
from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch
import datetime

from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
from custom_components.roomba_plus.mission_archive import MissionArchive
from custom_components.roomba_plus.mission_status import MissionStatus
from custom_components.roomba_plus.mission_store import MissionStore
from custom_components.roomba_plus.robot_map import cloud_maps
from custom_components.roomba_plus.sensor import SENSORS
from custom_components.roomba_plus.umf_aligner import UmfAligner
from tests.clients import classic_client
from tests.conftest import entry_mock, hass_mock
from tests.config_entries import make_entry
from tests.mission_records import archive_of
from tests.mission_records import cloud_missions
from tests.mission_records import record_of
from tests.runtime_data import runtime_data
from tests.runtime_data import set_cloud


def make_aligner(aligned: bool = True, confidence: float = 0.85) -> UmfAligner:
    """Return a minimal UmfAligner with controlled aligned/confidence state."""
    a = UmfAligner([], [], MagicMock())
    a._aligned    = aligned
    a._confidence = confidence
    a._transform  = (0.0, 0.0, 0.0)
    a.pmap_version_id = "v1"
    return a


def watch_sends(monkeypatch, module):
    """Replace `async_send_watched` in `module` by one that records `what`
    and sends."""
    seen: list = []

    async def _through(hass, entry, what, send):
        seen.append(what)
        return await send()

    monkeypatch.setattr(module, "async_send_watched", _through)
    return seen


def make_config_entry(has_cloud: bool = False, favorites=None, pmaps=None):
    """Return a minimal mock config entry."""
    entry = make_entry()
    entry.unique_id = "test_blid"
    entry.options = {}
    entry.data = {"blid": "test_blid"}

    cc = MagicMock()
    cc.data = {
        "pmaps": pmaps or [],
        "favorites": favorites or [],
        "mission_history": {},
    }
    cc.maps = cloud_maps(cc.data)
    cc.active_pmap_id = (pmaps[0].get("active_pmapv_details", {}).get("active_pmapv", {}).get("pmap_id") if pmaps else None)
    runtime = runtime_data()
    set_cloud(runtime, has_cloud)
    runtime.cloud_coordinator = cc if has_cloud else None
    entry.runtime_data = runtime
    return entry


def set_master_state(entry, **top_level_keys) -> None:
    """Configure entry.runtime_data.roomba.master_state with real dict
    values for the given top-level keys (e.g. bbrun=..., lastCommand=...),
    as if a PRIOR message had already populated the merged robot state."""
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.roomba.master_state = {
        "state": {"reported": dict(top_level_keys)}
    }


def derived(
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


def archive_with(
    records: list[dict],
    initial_load_done: bool = True,
) -> MissionArchive:
    return archive_of(records, loaded=initial_load_done)


def pixels_of(img):
    """Every pixel of an image, without Pillow 12's deprecation warning.

    `getdata()` goes in Pillow 14 (October 2027); `get_flattened_data()`
    only exists from Pillow 12, and Home Assistant 2025.5 ships 11.
    """
    flat = getattr(img, "get_flattened_data", None)
    return list(flat() if flat is not None else img.getdata())


def get_sensor(key: str):
    for desc in SENSORS:
        if desc.key == key:
            return desc
    raise KeyError(f"Sensor '{key}' not found")


def find_desc(key: str):
    from custom_components.roomba_plus.sensor import SENSORS
    for desc in SENSORS:
        if desc.key == key:
            return desc
    return None


def make_history(sqft: int = 0, hr: int = 0, mn: int = 0, n_mssn: int = 0) -> dict:
    """Build a fake coordinator.data["mission_history"] dict for CloudHistorySensor tests."""
    return {
        "runtimeStats": {"sqft": sqft, "hr": hr, "min": mn},
        "bbmssn": {"nMssn": n_mssn},
    }


def mission_store_with(*records) -> MissionStore:
    store = MissionStore()
    for r in records:
        store._records.append(record_of(r))
    return store


def utcnow_returning(ts: int):
    """Return a context manager that freezes dt_util.utcnow() to ts."""
    frozen = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return patch(
        "custom_components.roomba_plus.sensor.dt_util.utcnow",
        return_value=frozen,
    )


def entity_reporting(state: dict) -> MagicMock:
    """Return a fake IRobotEntity with the given vacuum_state."""
    e = MagicMock()
    e.vacuum_state = state
    return e


def make_coordinator(records=None, data=None):
    cc = MagicMock()
    cc.missions = cc.cloud_missions = cloud_missions(records or [])
    cc.data = data or {}
    cc.last_update_success = True
    return cc


def sensor_entry(mission_store=None, cloud_coordinator=None, umf_aligner=None):
    entry = make_entry()
    rd = runtime_data()
    set_cloud(rd, cloud_coordinator is not None)
    rd.cloud_coordinator = cloud_coordinator
    rd.umf_aligner = umf_aligner
    rd.mission_store = mission_store
    rd.robot_profile_store = None
    entry.runtime_data = rd
    return entry


class FakeEntity:
    def __init__(self, state: dict, vacuum_state: dict | None = None):
        self._state = state
        self.vacuum_state = vacuum_state or state
        # Not in Home Assistant yet, and its entry not set up.
        self.hass = self._config_entry = None
        self._vac = type("V", (), {"error_message": None, "error_code": 0})()

    @property
    def mission_status(self):
        return MissionStatus.of(self._state)

    @property
    def vacuum(self):
        return self._vac


def make_history_coordinator(history: dict):
    """Return a fake coordinator whose data contains mission_history."""
    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.data = {"mission_history": history, "pmaps": [], "missions": []}
    coordinator.missions = coordinator.cloud_missions = cloud_missions([])
    return coordinator


def make_mission_timeline_report(event_type: str, **event_kwargs):
    from roombapy_prime.models import MissionTimelineEvent, MissionTimelineReport

    event_data = {"type": event_type, "ts": 1, **event_kwargs}
    return MissionTimelineReport(
        mission_id="m1", event=[MissionTimelineEvent.from_json(event_data)],
    )


def cloud_coordinator() -> IrobotCloudCoordinator:
    """One that has read nothing yet, on a mock Home Assistant."""
    hass = hass_mock()
    hass.config.country = "US"
    return IrobotCloudCoordinator(
        hass=hass, config_entry=entry_mock(), blid="testblid",
        username="user@example.com", password="secret",
    )
