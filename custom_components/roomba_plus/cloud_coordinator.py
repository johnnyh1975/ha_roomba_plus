"""What the iRobot cloud knows about a Classic robot: missions, maps, favorites, parts.

Only with an iRobot account. The local connection does not need it.
Why: docs/development/cloud-data.md#when-it-is-asked
"""
from __future__ import annotations

import asyncio

import aiohttp
import logging
import math
import statistics
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, NoReturn

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from roombapy_prime import (
    AuthCredentialsError,
    ClassicRestClient,
    CloudError,
    CloudErrorReason,
)

from . import cloud_errors, cloud_map_store
from .cloud_account import async_acquire, async_release, cloud_country
from .const import BBRUN_SQFT_SCALE, DOMAIN, LIVE_PATH_TURN_CHOICES
from .mission_archive import mission_from_history
from .mission_record import MissionRecord
from .mission_rules import in_cloud_words
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .mission_archive import MissionArchive
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

# Also asked after each mission.
# Why: docs/development/cloud-data.md#when-it-is-asked
_CLOUD_POLL_IDLE = timedelta(hours=24)

# While nothing was read yet.
_CLOUD_LOGIN_RETRY = timedelta(minutes=10)

# A locked account. Each attempt extends the lock.
_CLOUD_LOCKED_RETRY = timedelta(hours=1)

# While the map has no outlines of its rooms. Some have none: so not for ever.
_CLOUD_UMF_RETRY = timedelta(minutes=10)
_UMF_RETRY_LIMIT = 6

# A failure this soon after a success changes nothing.
_MIN_UNAVAILABLE = timedelta(minutes=2)


def _normalize_mission_history(raw: dict[str, Any]) -> dict[str, Any]:
    """The totals of an account that answers with one dict instead of a list of missions.

    The same shape as from `_aggregate_history`.
    """
    if not raw:
        return {}

    runtime = raw.get("runtimeStats") or {}
    bbrun   = raw.get("bbrun") or {}
    bbmssn  = raw.get("bbmssn") or {}

    # The robot's counter is in units of 100 square feet, a mission's own `sqft` is not.
    counter_sqft = runtime.get("sqft") or bbrun.get("sqft")
    sqft = counter_sqft * BBRUN_SQFT_SCALE if isinstance(counter_sqft, (int, float)) else None
    hr   = runtime.get("hr")   or bbrun.get("hr")
    mn   = runtime.get("min")  or bbrun.get("min")
    n_mssn = bbmssn.get("nMssn") or raw.get("nMssn")

    if hr is None and mn is None:
        duration_m = raw.get("durationM") or raw.get("doneM") or 0
        if duration_m:
            hr = int(duration_m) // 60
            mn = int(duration_m) % 60

    # Of one mission only: better than nothing.
    if sqft is None:
        sqft = raw.get("sqft")  # per-mission fallback, marked in attributes

    result: dict[str, Any] = {}
    if sqft is not None or hr is not None or mn is not None:
        result["runtimeStats"] = {}
        if sqft is not None:
            result["runtimeStats"]["sqft"] = int(sqft)
        if hr is not None:
            result["runtimeStats"]["hr"] = int(hr)
        if mn is not None:
            result["runtimeStats"]["min"] = int(mn)
    if n_mssn is not None:
        result["bbmssn"] = {"nMssn": int(n_mssn)}

    return result


def _aggregate_history(missions: list[MissionRecord]) -> dict[str, Any]:
    """The totals of the cloud's missions, about 30 days, newest first.

    `nMssn` is the robot's lifetime count, from the newest mission. Time, without recharging
    where the cloud gives it, and area are sums.
    """
    if not missions:
        return {}
    number = next((m.number for m in missions if m.number is not None), len(missions))
    totals: dict[str, Any] = {"bbmssn": {"nMssn": number}}
    minutes = [int(m.cleaning_min) for m in missions if m.cleaning_min is not None]
    areas = [int(m.sqft) for m in missions if m.sqft is not None]
    if minutes:
        hours, rest = divmod(sum(minutes), 60)
        totals["runtimeStats"] = {"hr": hours, "min": rest}
        if areas:
            totals["runtimeStats"]["sqft"] = sum(areas)
    return totals


def _compute_daily_dirt_density(missions: list[MissionRecord]) -> dict[str, float]:
    """The median of dirt events per m² for each day, by ISO date in local time."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for mission in missions:
        density, ts = mission.dirt_per_m2, mission.start_ts or mission.end_ts
        if density is None or not ts:
            continue
        day = dt_util.as_local(datetime.fromtimestamp(ts, tz=UTC)).date().isoformat()
        by_day[day].append(density)
    return {day: statistics.median(dens) for day, dens in by_day.items()}


def _parse_time_estimates(raw: list[Any]) -> dict[str, int | None]:
    """A region's estimates as {one_pass_sec, two_pass_sec}.

    None where iRobot is not sure yet, or the robot chooses the passes itself.
    """
    result: dict[str, int | None] = {"one_pass_sec": None, "two_pass_sec": None}
    if not isinstance(raw, list):
        return result
    for entry in raw:
        if entry.get("confidence") != "GOOD_CONFIDENCE":
            continue
        params = entry.get("params", {})
        sec = entry.get("estimate")
        if not isinstance(sec, int):
            continue
        if params.get("twoPass") is True:
            result["two_pass_sec"] = sec
        elif params.get("twoPass") is False:
            result["one_pass_sec"] = sec
    return result


def pmap_committed_version(pmap: dict[str, Any]) -> str | None:
    """The version of this map a room command must carry, as far as the map itself says.

    Why: docs/development/cloud-data.md#which-version
    """
    details = pmap.get("active_pmapv_details") or {}
    pmapv = details.get("active_pmapv") or {}
    if not isinstance(pmapv, dict):
        pmapv = {}
    active = (
        pmapv.get("active_pmapv_id")      # Variant A -- not seen in the field
        or pmapv.get("pmapv_id")          # the active version (lewis, soho)
        or pmap.get("active_pmapv_id")    # the same, at the root
    )
    creator = pmapv.get("creator")
    robot_made = creator == "robot" or (
        creator == "cloud"
        and bool(active)
        and active == pmap.get("robot_pmapv_id")
    )
    for value in (
        None if robot_made else active,
        pmap.get("user_pmapv_id"),
        pmapv.get("last_user_pmapv_id"),
        active,
    ):
        if value:
            return str(value)
    return None


def pmap_record_id(pmap: dict[str, Any]) -> str | None:
    """The map's id, wherever the record has it."""
    details = pmap.get("active_pmapv_details") or {}
    pmapv = details.get("active_pmapv") or {}
    if not isinstance(pmapv, dict):
        pmapv = {}
    value = pmapv.get("pmap_id") or pmap.get("pmap_id")
    return str(value) if value else None


#: The robot did not find itself on the map of the command.
_LOCALIZATION_FAILED = 224


def newest_pmap_id(pmaps: list[dict[str, Any]]) -> str | None:
    """The map with the newest version: edited last, not where the robot is.

    Why: docs/development/cloud-data.md#which-map
    """
    best_pid: str | None = None
    best_ts: str = ""
    for pmap in pmaps:
        if not isinstance(pmap, dict):
            continue
        details = pmap.get("active_pmapv_details") or {}
        pmapv = details.get("active_pmapv") or {}
        pid = pmapv.get("pmap_id")
        if not pid:
            continue
        ts: str = (
            pmapv.get("last_user_pmapv_id", "")   # Variant B — lewis 22.52.x
            or pmapv.get("active_pmapv_id", "")   # Variant A
            or pmap.get("active_pmapv_id", "")    # Variant C — root level (ia74 / older fw)
        )
        if ts > best_ts:
            best_pid = pid
            best_ts = ts
    return best_pid


def displayed_pmap(
    pmaps: list[dict[str, Any]], robot_state: dict[str, Any] | None
) -> tuple[str | None, str]:
    """(the map that is drawn, why). Commands do not go by it.

    Why: docs/development/cloud-data.md#which-map
    """
    ids: list[str] = []
    for pmap in pmaps:
        pid = pmap_record_id(pmap) if isinstance(pmap, dict) else None
        if pid and pid not in ids:
            ids.append(pid)
    if not ids:
        return None, "none"
    if len(ids) == 1:
        return ids[0], "only_map"
    state = robot_state if isinstance(robot_state, dict) else {}
    last = state.get("lastCommand")
    hint = last.get("pmap_id") if isinstance(last, dict) else None
    if isinstance(hint, str) and hint in ids:
        status = state.get("cleanMissionStatus")
        error = status.get("error") if isinstance(status, dict) else None
        if error != _LOCALIZATION_FAILED:
            return hint, "last_command"
    newest = newest_pmap_id(pmaps)
    if newest in ids:
        return newest, "newest_version"
    return ids[0], "first_listed"


#: A floor plan that failed is asked for again after this many seconds.
FLOOR_PLAN_RETRY_SEC = 3600


def stored_maps(cloud_data: Any) -> list[tuple[str, str]]:
    """(id, name) of every map, in the cloud's order. Without a name, the id."""
    out: list[tuple[str, str]] = []
    if not isinstance(cloud_data, dict):
        return out
    for pmap in cloud_data.get("pmaps") or []:
        if not isinstance(pmap, dict):
            continue
        pid = pmap_record_id(pmap)
        if not pid or any(pid == known for known, _ in out):
            continue
        header = (pmap.get("active_pmapv_details") or {}).get("map_header") or {}
        name = header.get("name") if isinstance(header, dict) else None
        out.append((pid, str(name) if name else pid))
    return out


def umf_rooms(umf_raw: Any) -> dict[str, Any]:
    """The wall points and regions of all `maps[]` in an answer."""
    points2d: list[Any] = []
    regions: list[Any] = []
    maps = umf_raw.get("maps") if isinstance(umf_raw, dict) else None
    for m in maps or []:
        if not isinstance(m, dict):
            continue
        points2d.extend(m.get("points2d") or [])
        regions.extend(m.get("regions") or [])
    return {"points2d": points2d, "regions": regions}


def user_map_versions(cloud_data: Any) -> dict[str, str]:
    """{map id: the version the user made last}.

    A new one says that rooms were renamed or divided.
    """
    versions: dict[str, str] = {}
    pmaps = cloud_data.get("pmaps") if isinstance(cloud_data, dict) else None
    for pmap in pmaps or []:
        if not isinstance(pmap, dict):
            continue
        pmapv = (pmap.get("active_pmapv_details") or {}).get("active_pmapv") or {}
        version = pmap.get("user_pmapv_id") or (
            pmapv.get("last_user_pmapv_id") if isinstance(pmapv, dict) else None
        )
        pmap_id = pmap_record_id(pmap)
        if pmap_id and version:
            versions[str(pmap_id)] = str(version)
    return versions


def committed_pmapv_id(cloud_data: Any, pmap_id: str | None) -> str | None:
    """The committed version of this map, active or not. None where the cloud has none."""
    if not pmap_id or not isinstance(cloud_data, dict):
        return None
    for pmap in cloud_data.get("pmaps") or []:
        if isinstance(pmap, dict) and pmap_record_id(pmap) == pmap_id:
            return pmap_committed_version(pmap)
    return None


def user_made_pmapv_id(cloud_data: Any, pmap_id: str | None) -> str | None:
    """The same, but only where the cloud says that the user made it."""
    committed = committed_pmapv_id(cloud_data, pmap_id)
    if committed is None:
        return None
    for pmap in cloud_data["pmaps"]:
        if isinstance(pmap, dict) and pmap_record_id(pmap) == pmap_id:
            pmapv = (pmap.get("active_pmapv_details") or {}).get("active_pmapv")
            pmapv = pmapv if isinstance(pmapv, dict) else {}
            if pmapv.get("creator") == "user" or committed in (
                pmap.get("user_pmapv_id"), pmapv.get("last_user_pmapv_id"),
            ):
                return committed
            return None
    return None


def pmap_version_report(cloud_data: Any) -> list[dict[str, Any]]:
    """All versions of all maps, for the diagnostics. Ids and times only."""
    if not isinstance(cloud_data, dict):
        return []
    report: list[dict[str, Any]] = []
    for pmap in cloud_data.get("pmaps") or []:
        if not isinstance(pmap, dict):
            continue
        details = pmap.get("active_pmapv_details") or {}
        pmapv = details.get("active_pmapv") or {}
        if not isinstance(pmapv, dict):
            pmapv = {}
        report.append({
            "pmap_id": pmap_record_id(pmap),
            "state": pmap.get("state"),
            "root": {
                key: pmap.get(key)
                for key in ("active_pmapv_id", "user_pmapv_id", "robot_pmapv_id", "last_pmapv_ts")
            },
            "active_pmapv": {
                key: pmapv.get(key)
                for key in (
                    "pmapv_id", "active_pmapv_id", "last_user_pmapv_id",
                    "last_user_ts", "proc_state", "creator", "create_time",
                )
            },
            "committed_version_used": pmap_committed_version(pmap),
            # How far the map is turned in the app.
            # Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
            "orientation_rad": {
                key: (details.get("map_header") or {}).get(key)
                for key in ("user_orientation_rad", "robot_orientation_rad")
            } if isinstance(details.get("map_header"), dict) else None,
        })
    return report


#: The poses in an answer, and our names for them.
_UMF_TYPED_POSES: tuple[tuple[str, str], ...] = (
    ("dock", "dock_poses"), ("start", "start_pose"), ("end", "end_pose"),
)


def umf_typed_poses(maps: Any) -> dict[str, Any]:
    """Where the map says that the robot started, ended and docks, and the angles of its header.

    {"dock": [...], "start": [...], "end": [...], "orientation_rad": {...} | None}, each pose
    {"x_mm", "y_mm", "ori_rad"}. For the diagnostics.
    """
    result: dict[str, Any] = {key: [] for key, _ in _UMF_TYPED_POSES}
    result["orientation_rad"] = None
    for umf_map in maps if isinstance(maps, list) else []:
        if not isinstance(umf_map, dict):
            continue
        header = umf_map.get("map_header")
        if isinstance(header, dict) and result["orientation_rad"] is None:
            result["orientation_rad"] = {
                key: header.get(key)
                for key in ("user_orientation_rad", "robot_orientation_rad")
            }
        by_id: dict[str, dict[str, float]] = {}
        for pose in umf_map.get("poses2d") or []:
            if not isinstance(pose, dict):
                continue
            coords = pose.get("coordinates")
            if not isinstance(coords, (list, tuple)):
                continue
            try:
                by_id[str(pose["id"])] = {
                    "x_mm": float(coords[0]) * 1000.0,
                    "y_mm": float(coords[1]) * 1000.0,
                    "ori_rad": float(pose["ori_rad"]),
                }
            except (KeyError, TypeError, ValueError, IndexError):
                continue
        typed = umf_map.get("typed_poses")
        if not isinstance(typed, dict):
            continue
        for key, umf_key in _UMF_TYPED_POSES:
            entry = typed.get(umf_key)
            geometry = entry.get("geometry") if isinstance(entry, dict) else None
            ids = geometry.get("ids") if isinstance(geometry, dict) else None
            for pose_id in ids if isinstance(ids, list) else []:
                pose = by_id.get(str(pose_id))
                if pose is not None:
                    result[key].append(pose)
    return result


def umf_pose_report(umf: Any) -> dict[str, Any] | None:
    """The poses for the diagnostics: directions and distances, no places."""
    poses = umf.get("poses") if isinstance(umf, dict) else None
    if not isinstance(poses, dict):
        return None
    report: dict[str, Any] = {"orientation_rad": poses.get("orientation_rad")}
    # Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
    robot_version = umf.get("robot_version")
    report["robot_version"] = (
        {
            "version_id": robot_version.get("version_id"),
            "orientation_rad": robot_version.get("orientation_rad"),
        }
        if isinstance(robot_version, dict)
        else None
    )
    for key, _ in _UMF_TYPED_POSES:
        report[key] = [
            {
                "ori_rad": round(pose["ori_rad"], 4),
                "from_origin_mm": round(math.hypot(pose["x_mm"], pose["y_mm"])),
            }
            for pose in poses.get(key) or []
            if isinstance(pose, dict)
        ]
    return report


def _angle_pair_turn(angles: Any) -> float | None:
    """The user's angle less the robot's, in (-pi, pi]. None where they cannot be read."""
    if not isinstance(angles, dict):
        return None
    numbers: list[float] = []
    for key in ("user_orientation_rad", "robot_orientation_rad"):
        angle = angles.get(key)
        if (
            not isinstance(angle, (int, float))
            or isinstance(angle, bool)
            or not math.isfinite(angle)
        ):
            return None
        numbers.append(float(angle))
    delta = numbers[0] - numbers[1]
    return math.atan2(math.sin(delta), math.cos(delta))


def umf_position_turn(umf: Any) -> tuple[float, str | None]:
    """(how far positions the robot answers with are turned, in radians; whose angles).

    "robot_version", "map_version", or None with 0.0 where there are none.
    Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
    """
    if not isinstance(umf, dict):
        return 0.0, None
    robot_version = umf.get("robot_version")
    if isinstance(robot_version, dict):
        turn = _angle_pair_turn(robot_version.get("orientation_rad"))
        if turn is not None:
            return turn, "robot_version"
    poses = umf.get("poses")
    turn = _angle_pair_turn(poses.get("orientation_rad") if isinstance(poses, dict) else None)
    if turn is not None:
        return turn, "map_version"
    return 0.0, None


def umf_user_turn_rad(umf: Any) -> float:
    """Only the turn."""
    return umf_position_turn(umf)[0]


def requested_position_turn(setting: Any, umf: Any) -> tuple[float, str | None]:
    """The turn, or the one the user set, in degrees. "auto" is `umf_position_turn`.

    Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
    """
    if setting in LIVE_PATH_TURN_CHOICES and setting != "auto":
        delta = math.radians(int(setting))
        return math.atan2(math.sin(delta), math.cos(delta)), "setting"
    return umf_position_turn(umf)


class IrobotCloudCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Reads the cloud for one Classic robot.

    `data` always has `pmaps`, `favorites` and `mission_history`. A robot without Smart Maps has
    no maps and favorites there.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoombaConfigEntry,
        blid: str,
        username: str,
        password: str,
        has_pmaps: bool = False,
        mission_store: "MissionStore | None" = None,
        mission_archive: "MissionArchive | None" = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"iRobot cloud ({blid})",
            config_entry=config_entry,
            update_interval=_CLOUD_POLL_IDLE,
        )
        self.blid = blid
        self._has_pmaps = has_pmaps
        self._mission_store = mission_store   # CR3 — fallback source
        self._mission_archive = mission_archive
        self._username = username
        self._password = password
        self._entry_id = config_entry.entry_id
        self._api: ClassicRestClient | None = None
        self._unloaded = False
        config_entry.async_on_unload(self._async_release_account)
        self._last_success_time: "datetime | None" = None
        self.daily_dirt_density: dict[str, float] = {}
        # From the robot's own messages, until the cloud has answered.
        self._seeded_pmap_id: str | None = None
        self._seeded_map_count = 0
        self._seeded_state: dict[str, Any] = {}
        #: For the diagnostics.
        self.displayed_map_source: str | None = None
        #: By (map, version), read when a picture asks.
        self._floor_plans: dict[tuple[str, str], dict[str, Any]] = {}
        self._floor_plan_failed: dict[tuple[str, str], float] = {}
        self._floor_plan_lock = asyncio.Lock()
        #: By (map, version).
        self._robot_version_angles: dict[tuple[str, str], dict[str, Any] | None] = {}
        #: Reads in a row without outlines.
        self._umf_retries = 0
        self._maps_read_at: datetime | None = None
        #: The next read is early, since there was none yet.
        self._waiting_for_first_fetch = False
        #: No login before this time.
        self._rejected: tuple[datetime, AuthCredentialsError] | None = None
        _LOGGER.debug(
            "iRobot cloud: using country_code=%s, has_pmaps=%s for %s",
            cloud_country(hass), has_pmaps, blid,
        )

    @property
    def api(self) -> ClassicRestClient:
        """The account's client, shared by all its entries.

        Raises CloudError while there is no login, which every caller treats as "not reached".
        """
        if self._api is None:
            raise CloudError(
                "not logged in to the iRobot cloud yet",
                reason=CloudErrorReason.CONNECTION_FAILED,
            )
        return self._api

    @property
    def asks_for_maps(self) -> bool:
        """Whether a refresh reads the account's maps. Decided at setup."""
        return self._has_pmaps

    @property
    def logged_in(self) -> bool:
        """Whether `api` can be used."""
        return self._api is not None

    async def async_load_stored_maps(self) -> bool:
        """Start with the stored maps. True when there were any.

        Why: docs/development/cloud-data.md#without-the-cloud-what-it-said-last-counts
        """
        if not self._has_pmaps or self.data is not None:
            return False
        stored = await cloud_map_store.async_load(self.hass, self._entry_id, self.blid)
        if stored is None:
            return False
        self.data = {
            "pmaps": stored.pmaps,
            "mission_history": {},
            "missions": [],
            "favorites": stored.favorites,
            "automations": {},
            "umf": stored.umf,
            "parts": {},
        }
        self.daily_dirt_density = _compute_daily_dirt_density(self.missions)
        self.displayed_map_source = displayed_pmap(stored.pmaps, self._robot_state())[1]
        self._maps_read_at = stored.read_at
        return True

    def _read_missions(self, raw_history: list[Any]) -> list[MissionRecord]:
        """The missions. One that cannot be read is left out."""
        missions = []
        for raw in raw_history:
            if not isinstance(raw, dict):
                continue
            try:
                missions.append(mission_from_history(raw))
            except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError) as exc:
                _LOGGER.warning(
                    "iRobot cloud: a mission of the history cannot be read and is "
                    "left out (%s) for %s", type(exc).__name__, self.blid,
                )
        return missions

    def _stored_missions(self) -> list[MissionRecord]:
        """The stored missions of the last 30 days the cloud has completed, newest first."""
        if self._mission_store is None:
            return []
        return [
            in_cloud_words(r) for r in reversed(self._mission_store.query(days=30))
            if r.has_cloud_figures
        ]

    @property
    def maps_read_at(self) -> datetime | None:
        """When the maps in `data` were read from the cloud."""
        return self._maps_read_at if self.data else None

    async def _async_ensure_api(self) -> None:
        """Take a share in the login of the account, once.

        After a rejected password not for a day, on a locked account not for an hour.
        Why: docs/development/account.md#as-few-logins-as-possible
        """
        if self._rejected is not None:
            until, rejection = self._rejected
            if dt_util.utcnow() < until:
                raise rejection.with_traceback(None)
            self._rejected = None
        if self._api is not None:
            return
        try:
            account = await async_acquire(
                self.hass, self._entry_id, self._username, self._password
            )
        except AuthCredentialsError as exc:
            self._hold_logins(exc)
            raise
        except Exception:
            self.update_interval = _CLOUD_LOGIN_RETRY
            raise
        if self._unloaded:
            # A button asks outside of the entry, so an unload does not stop it.
            # It would keep its share of the login.
            async_release(self.hass, self._entry_id)
            raise CloudError(
                "entry unloaded during the iRobot cloud login",
                reason=CloudErrorReason.CONNECTION_FAILED,
            )
        self._api = account.classic_rest()
        self.update_interval = _CLOUD_POLL_IDLE

    def _hold_logins(self, exc: AuthCredentialsError) -> None:
        """No login until shortly before the next refresh is due."""
        wait = _CLOUD_LOCKED_RETRY if cloud_errors.is_locked(exc) else _CLOUD_POLL_IDLE
        self._rejected = (dt_util.utcnow() + wait - _CLOUD_LOGIN_RETRY, exc)
        self.update_interval = wait

    def _note_room_outlines(self, loaded: bool) -> None:
        """Ask again soon while the outlines are missing, and say so once in the log."""
        name = getattr(self.config_entry, "title", None) or "the robot"
        if loaded:
            if self._umf_retries:
                _LOGGER.info(
                    "iRobot cloud: the room outlines of %s loaded on attempt %d",
                    name, self._umf_retries + 1,
                )
            self._umf_retries = 0
            if self.update_interval == _CLOUD_UMF_RETRY:
                self.update_interval = _CLOUD_POLL_IDLE
            return
        if self._umf_retries >= _UMF_RETRY_LIMIT:
            if self.update_interval == _CLOUD_UMF_RETRY:
                self.update_interval = _CLOUD_POLL_IDLE
                _LOGGER.info(
                    "iRobot cloud: still no room outlines for %s after %d "
                    "attempts; trying again after the next mission or in a day",
                    name, self._umf_retries + 1,
                )
            return
        if self._umf_retries == 0:
            _LOGGER.info(
                "iRobot cloud: the map of %s came without its room outlines, "
                "so the rooms under the cleaning path and the room map stay "
                "empty until they load; trying again in %d minutes",
                name, int(_CLOUD_UMF_RETRY.total_seconds() // 60),
            )
        self._umf_retries += 1
        self.update_interval = _CLOUD_UMF_RETRY

    @callback
    def _async_release_account(self) -> None:
        """On unload: this entry's share of the account goes back."""
        self._unloaded = True
        self._api = None
        async_release(self.hass, self._entry_id)

    def _raise_for(self, exc: BaseException, what: str) -> NoReturn:
        """The failure as Home Assistant expects it.

        Only a rejected password asks for a new one. For a locked account it is right.
        """
        if isinstance(exc, AuthCredentialsError) and not cloud_errors.is_locked(exc):
            raise ConfigEntryAuthFailed(
                f"iRobot cloud {what}: {exc}",
                translation_domain=DOMAIN,
                translation_key=cloud_errors.translation_key(exc),
                translation_placeholders=cloud_errors.translation_placeholders(exc),
            ) from exc
        # Home Assistant does not show this text. It is there for the log.
        raise UpdateFailed(
            f"iRobot cloud {what}: {exc}",
            translation_domain=DOMAIN,
            translation_key=cloud_errors.translation_key(exc),
            translation_placeholders=cloud_errors.translation_placeholders(exc),
        ) from exc

    async def _async_setup(self) -> None:
        """Log in, or take the login another entry has."""
        try:
            await self._async_ensure_api()
        except (CloudError, aiohttp.ClientError, TimeoutError) as exc:
            self._raise_for(exc, "setup failed")

    async def _async_update_data(self) -> dict[str, Any]:
        """Read everything.

        Why: docs/development/cloud-data.md#one-bad-answer-costs-only-itself
        """
        result: dict[str, Any] = {
            "pmaps": [],
            "mission_history": {},
            "missions": [],              # the cloud's history as MissionRecords, newest first
            "favorites": [],
            "automations": {},
            "umf": {},
            "parts": {},                 # consumable counters from /v1/robots/{blid}/parts
        }
        try:
            await self._async_ensure_api()
            async with asyncio.timeout(30):
                if self._has_pmaps:
                    result["pmaps"] = await self.api.get_pmaps(self.blid)
                    result["favorites"] = await self.api.get_favorites()
                # Not reached: the whole read failed. An answer nobody can read: only the history.
                # Why: docs/development/cloud-data.md#one-bad-answer-costs-only-itself
                try:
                    raw_history = await self.api.get_mission_history(self.blid)
                except (CloudError, aiohttp.ClientError, TimeoutError):
                    raise
                except Exception:  # noqa: BLE001
                    _LOGGER.warning(
                        "roomba_plus: mission history fetch failed for %s -- "
                        "keeping pmaps and favourites from this cycle",
                        self.blid, exc_info=True,
                    )
                    raw_history = []
                try:
                    result["automations"] = await self.api.get_automations()
                except Exception:  # noqa: BLE001
                    _LOGGER.debug(
                        # Not every account has them.
                "iRobot cloud: automations endpoint unavailable for %s "
                        "(endpoint may not exist for this account type)",
                        self.blid,
                    )
                    result["automations"] = {}
                # Not every robot has them, and nothing tells in advance.
                try:
                    parts = await self.api.get_robot_parts_raw(self.blid)
                    result["parts"] = parts if isinstance(parts, dict) else {}
                except Exception:  # noqa: BLE001
                    _LOGGER.debug(
                        "iRobot cloud: parts endpoint unavailable for %s "
                        "(robot may not report consumable counters)",
                        self.blid,
                    )
                    result["parts"] = {}
        except AuthCredentialsError as exc:
            if self._rejected is None and cloud_errors.is_locked(exc):
                self._hold_logins(exc)
            self._raise_for(exc, "authentication failed")
        except (CloudError, aiohttp.ClientError, TimeoutError) as exc:
            if (
                self._last_success_time is not None
                and self.data is not None
                and (datetime.now(UTC) - self._last_success_time) < _MIN_UNAVAILABLE
            ):
                _LOGGER.debug(
                    "iRobot cloud: transient failure within grace period — "
                    "returning last data for %s (%s)",
                    self.blid, exc,
                )
                return self.data
            if self._last_success_time is None:
                self._waiting_for_first_fetch = True
                self.update_interval = _CLOUD_LOGIN_RETRY
            self._raise_for(exc, "update failed")

        self._last_success_time = datetime.now(UTC)
        if self._waiting_for_first_fetch or self.update_interval == _CLOUD_LOCKED_RETRY:
            self._waiting_for_first_fetch = False
            self.update_interval = _CLOUD_POLL_IDLE

        # A list of missions, newest first, or one dict with totals.
        if isinstance(raw_history, list) and raw_history:
            # Names of fields only: the values hold ids and room names.
            _all_keys: set[str] = set()
            _field_coverage: dict[str, int] = {}
            _array_stats: dict[str, dict[str, Any]] = {}
            _nested_keys: dict[str, set[Any]] = {}

            for _r in raw_history:
                if not isinstance(_r, dict):
                    continue
                _all_keys.update(_r.keys())
                for _k, _v in _r.items():
                    _field_coverage[_k] = _field_coverage.get(_k, 0) + 1
                    if isinstance(_v, list) and _v:
                        _s = _array_stats.setdefault(_k, {"min": len(_v), "max": 0})
                        _s["min"] = min(_s["min"], len(_v))
                        _s["max"] = max(_s["max"], len(_v))
                    elif isinstance(_v, dict) and _v:
                        _nested_keys.setdefault(_k, set()).update(_v.keys())

            _n = len([_r for _r in raw_history if isinstance(_r, dict)])
            _coverage_summary = {
                _k: f"{_field_coverage[_k]}/{_n}"
                for _k in sorted(_all_keys)
            }

            _LOGGER.debug(
                "iRobot cloud: raw_history len=%d\n"
                "  field_coverage: %s\n"
                "  array_stats: %s\n"
                "  nested_keys: %s\n"
                "  for %s",
                len(raw_history),
                _coverage_summary,
                _array_stats,
                {_k: sorted(_v) for _k, _v in _nested_keys.items()},
                self.blid,
            )
        elif isinstance(raw_history, dict):
            _LOGGER.debug(
                "iRobot cloud: raw_history is one record with %s for %s",
                sorted(raw_history), self.blid,
            )
        else:
            _LOGGER.debug(
                "iRobot cloud: raw_history unexpected type=%s for %s",
                type(raw_history).__name__, self.blid,
            )

        if isinstance(raw_history, list):
            missions = self._read_missions(raw_history)
            result["missions"] = missions
            result["mission_history"] = _aggregate_history(missions)
            if missions and self._mission_archive is not None:
                # Never None here. The base class allows it.
                _entry_id = (
                    self.config_entry.entry_id if self.config_entry is not None else ""
                )
                # The archive puts each one in front.
                await self._mission_archive.async_delta_update(
                    missions[::-1], self.hass, _entry_id
                )
            _LOGGER.debug(
                "iRobot cloud: %d mission(s), totals %s for %s",
                len(missions), result["mission_history"], self.blid,
            )
        elif isinstance(raw_history, dict):
            result["mission_history"] = _normalize_mission_history(raw_history)
        else:
            result["mission_history"] = {}
            _LOGGER.warning(
                "iRobot cloud: unexpected mission_history type %s for %s",
                type(raw_history).__name__, self.blid,
            )

        for _p in result["pmaps"]:
            _det = _p.get("active_pmapv_details") or {}
            _pmapv = _det.get("active_pmapv") or {}
            _regions = _det.get("regions", [])
            _rid_key = "region_id" if _regions and "region_id" in _regions[0] else "id"
            _LOGGER.debug(
                "iRobot cloud: pmap_id=%s  pmapv_keys=%s  "
                "region_count=%d  zone_count=%d  "
                "region_id_key=%s  first_region_keys=%s  map_header_keys=%s",
                _pmapv.get("pmap_id"),
                sorted(_pmapv.keys()),
                len(_regions),
                len(_det.get("zones", [])),
                _rid_key,
                sorted(_regions[0].keys()) if _regions else [],
                sorted((_det.get("map_header") or {}).keys()),
            )
            if _regions:
                _LOGGER.debug(
                    "iRobot cloud: first region time_estimates=%s",
                    _regions[0].get("time_estimates"),
                )

        _LOGGER.debug(
            "iRobot cloud: fetched %d pmap(s), %d favorite(s) for %s (has_pmaps=%s)",
            len(result["pmaps"]),
            len(result["favorites"]),
            self.blid,
            self._has_pmaps,
        )

        if self._has_pmaps and result["pmaps"]:
            try:
                umf_data = await self._fetch_active_umf(result["pmaps"])
                if umf_data:
                    result["umf"] = umf_data
                    _LOGGER.debug(
                        "iRobot cloud: UMF fetched — keepoutzones=%d "
                        "observed_zones=%d points2d=%d for %s",
                        len(umf_data.get("keepoutzones", [])),
                        len(umf_data.get("observed_zones", [])),
                        len(umf_data.get("points2d", [])),
                        self.blid,
                    )
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    # Not every map has them.
                    "iRobot cloud: UMF fetch failed for %s — "
                    "obstacle data unavailable this cycle",
                    self.blid,
                )
            if not (result["umf"].get("points2d")):
                result["umf"] = self._outlines_still_valid(result["pmaps"]) or result["umf"]
            self._note_room_outlines(bool((result.get("umf") or {}).get("points2d")))

        self.daily_dirt_density = _compute_daily_dirt_density(
            result["missions"] or self._stored_missions()
        )

        self._maps_read_at = self._last_success_time
        if self._has_pmaps:
            await cloud_map_store.async_save(
                self.hass, self._entry_id, self.blid, result, self._last_success_time,
            )
        return result

    def _outlines_still_valid(self, pmaps: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The outlines we have, while the version is the same.

        Why: docs/development/cloud-data.md#without-the-cloud-what-it-said-last-counts
        """
        known: dict[str, Any] = (self.data or {}).get("umf") or {}
        if not known.get("points2d"):
            return None
        shown, _source = displayed_pmap(pmaps, self._robot_state())
        for pmap in pmaps:
            if (
                isinstance(pmap, dict)
                and pmap_record_id(pmap) == shown == known.get("pmap_id")
                and pmap_committed_version(pmap) == known.get("version_id")
            ):
                return known
        return None


    @property
    def last_success_time(self) -> "datetime | None":
        """When the cloud last answered, None before the first time."""
        return self._last_success_time

    @property
    def cloud_missions(self) -> list[MissionRecord]:
        """The cloud's missions only, newest first. For completing our own records."""
        return list((self.data or {}).get("missions") or [])

    @property
    def missions(self) -> list[MissionRecord]:
        """The missions to work out figures from, newest first.

        Why: docs/development/cloud-data.md#without-the-cloud-what-it-said-last-counts
        """
        if not self.data:
            return []
        return self.cloud_missions or self._stored_missions()

    @property
    def parts(self) -> list[dict[str, Any]]:
        """The counters of the parts, each with `part_id`, minutes used and left, last reset.

        Empty where the robot has none, and also while nothing was read.
        """
        if not self.data:
            return []
        payload = self.data.get("parts") or {}
        if not isinstance(payload, dict):
            return []
        parts = payload.get("parts")
        if not isinstance(parts, list):
            return []
        return [p for p in parts if isinstance(p, dict) and p.get("part_id") is not None]

    @property
    def active_pmap_id(self) -> str | None:
        """The map edited last. Not where the robot is.

        Why: docs/development/cloud-data.md#which-map
        """
        if not self.data:
            return self._seeded_pmap_id
        return (
            newest_pmap_id(self.data.get("pmaps", []))
            or self._seeded_pmap_id
        )

    def ran_on_map(self, record: MissionRecord, pmap_id: str | None = None) -> bool:
        """Whether the mission was on this map, by default the active one.

        Why: docs/development/cloud-data.md#which-map
        """
        ran_on = self.map_id_of(record)
        return ran_on is not None and ran_on == (pmap_id or self.active_pmap_id or ran_on)

    @property
    def map_count(self) -> int:
        """How many maps with rooms. Before the cloud answered, as the robot said at setup."""
        return len(self.regions_by_pmap) or self._seeded_map_count

    def map_id_of(self, record: MissionRecord) -> str | None:
        """The map the mission's rooms belong to.

        The only one where the mission names none ("" while it has no id), None with several or
        while their number is not known.
        """
        if record.map_id is not None:
            return record.map_id
        return (self.active_pmap_id or "") if self.map_count == 1 else None

    @property
    def active_user_pmapv_id(self) -> str | None:
        """The committed version of the active map.

        Why: docs/development/cloud-data.md#which-version
        """
        if not self.data:
            return None
        return committed_pmapv_id(self.data, self.active_pmap_id)

    @property
    def learning_percentage(self) -> int | None:
        """How complete iRobot thinks the active map is, 0 to 100."""
        if not self.data:
            return None
        for pmap in self.data.get("pmaps", []):
            details = pmap.get("active_pmapv_details") or {}
            pct = (details.get("map_header") or {}).get("learning_percentage")
            if pct is not None:
                try:
                    return int(pct)
                except (TypeError, ValueError):
                    pass
        return None

    def seed_pmap_id_from_local(self, reported_state: dict[str, Any]) -> None:
        """Take the newest map from the robot's own messages, until the cloud has answered.

        `reported_state`: what the robot reported.
        """
        # For the map that is drawn, until the entry is set up.
        self._seeded_state = {
            key: dict(reported_state[key])
            for key in ("lastCommand", "cleanMissionStatus")
            if isinstance(reported_state.get(key), dict)
        }
        pmaps: list[dict[str, Any]] = reported_state.get("pmaps") or []
        self._seeded_map_count = len({
            pmap_id for pmap in pmaps if isinstance(pmap, dict) for pmap_id in pmap
        })
        if self.data is not None:
            return   # cloud data already present — don't override
        if not pmaps:
            return
        best_pid: str | None = None
        best_ts: str = ""
        for p in pmaps:
            if not isinstance(p, dict):
                continue
            pid = next(iter(p), None)
            ts  = p.get(pid, "") if pid else ""
            if pid and ts > best_ts:
                best_pid = pid
                best_ts  = ts
        if best_pid:
            self._seeded_pmap_id = best_pid
            _LOGGER.debug(
                "iRobot cloud: seeded active_pmap_id=%s from local MQTT "
                "(pmapv=%s, %d map(s)) for %s",
                best_pid, best_ts, len(pmaps), self.blid,
            )

    @property
    def regions(self) -> list[dict[str, Any]]:
        """The rooms of the active map only: another one may have the same names.

        Why: docs/development/cloud-data.md#which-map
        """
        if not self.data:
            return []
        active_id = self.active_pmap_id
        if not active_id:
            return []
        for pmap in self.data.get("pmaps", []):
            details = pmap.get("active_pmapv_details") or {}
            pmapv = details.get("active_pmapv") or {}
            if pmapv.get("pmap_id") != active_id:
                continue  # skip disabled / inactive maps
            regions_raw = details.get("regions", [])
            if not regions_raw:
                return []
            # Depends on the account.
            def _rid(r: dict[str, Any]) -> str:
                return str(r.get("region_id") or r.get("id") or "")

            return [
                {
                    "id":             _rid(region),
                    "name":           region.get("name", ""),
                    "region_type":    region.get("region_type", "default"),
                    "pmap_id":        active_id,
                    "time_estimates": _parse_time_estimates(
                        region.get("time_estimates") or []
                    ),
                }
                for region in regions_raw
                if _rid(region)   # skip entries with no resolvable ID
            ]
        return []

    @property
    def regions_by_pmap(self) -> dict[str, dict[str, str]]:
        """{map: {id: name}} of all maps, to name the rooms of old missions.

        Rooms and zones in one. Where both have a number, the room counts.
        Why: docs/development/cloud-data.md#which-map
        """
        result: dict[str, dict[str, str]] = {}
        if not self.data:
            return result
        for pmap in self.data.get("pmaps", []):
            details = pmap.get("active_pmapv_details") or {}
            pmapv = details.get("active_pmapv") or {}
            pmap_id = pmapv.get("pmap_id")
            if not pmap_id:
                continue
            names: dict[str, str] = {}
            for source in ("regions", "zones"):
                for region in details.get(source) or []:
                    if not isinstance(region, dict):
                        continue
                    # Depends on the account.
                    rid = str(region.get("region_id") or region.get("id") or "")
                    name = region.get("name") or ""
                    if rid and name:
                        names.setdefault(rid, str(name))
            if names:
                result[str(pmap_id)] = names
        return result

    @property
    def region_names_by_type(self) -> dict[str, dict[str, dict[str, str]]]:
        """{map: {"rid": {id: name}, "zid": {id: name}}} of all maps."""
        result: dict[str, dict[str, dict[str, str]]] = {}
        if not self.data:
            return result
        for pmap in self.data.get("pmaps", []):
            details = pmap.get("active_pmapv_details") or {}
            pmapv = details.get("active_pmapv") or {}
            pmap_id = pmapv.get("pmap_id")
            if not pmap_id:
                continue
            by_type: dict[str, dict[str, str]] = {"rid": {}, "zid": {}}
            for source, kind, keys in (
                ("regions", "rid", ("region_id", "id")),
                ("zones", "zid", ("zone_id", "id")),
            ):
                for region in details.get(source) or []:
                    if not isinstance(region, dict):
                        continue
                    rid = str(next((region[k] for k in keys if region.get(k)), "") or "")
                    name = region.get("name") or ""
                    if rid and name:
                        by_type[kind].setdefault(rid, str(name))
            if by_type["rid"] or by_type["zid"]:
                result[str(pmap_id)] = by_type
        return result

    @property
    def zones(self) -> list[dict[str, Any]]:
        """The zones of the active map only."""
        if not self.data:
            return []
        active_id = self.active_pmap_id
        if not active_id:
            return []
        for pmap in self.data.get("pmaps", []):
            details = pmap.get("active_pmapv_details") or {}
            pmapv = details.get("active_pmapv") or {}
            if pmapv.get("pmap_id") != active_id:
                continue
            zones_raw = details.get("zones", [])
            if not zones_raw:
                return []

            def _zid(z: dict[str, Any]) -> str:
                return str(z.get("zone_id") or z.get("id") or "")

            return [
                {
                    "id":        _zid(zone),
                    "name":      zone.get("name", ""),
                    "zone_type": zone.get("zone_type", "default"),
                    "pmap_id":   active_id,
                }
                for zone in zones_raw
                if _zid(zone)
            ]
        return []


    @property
    def zone_counts(self) -> dict[str, int]:
        """How many zones the map has: `clean`, `keepout`, `observed`."""
        return {
            "clean":    len(self.zones),
            "keepout":  len(self.keepout_zones),
            "observed": len(self.observed_zone_centroids),
        }

    async def _robot_version_orientation(
        self,
        pmap: dict[str, Any],
        pmap_id: str,
        committed_version: str,
        committed_angles: Any,
    ) -> dict[str, Any] | None:
        """The angles of the version the robot saved itself, read once for each.

        A failure is kept as well: the version that is drawn counts then.
        Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
        """
        version = pmap.get("robot_pmapv_id")
        if not isinstance(version, str) or not version:
            return None
        if version == committed_version:
            return {"version_id": version, "orientation_rad": committed_angles}
        key = (pmap_id, version)
        if key not in self._robot_version_angles:
            angles: dict[str, Any] | None = None
            try:
                raw = await self.api.get_pmap_umf(self.blid, pmap_id, version)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug(
                    "iRobot cloud: UMF of the robot's map version failed for %s "
                    "(version_id=%s) -- %s: %s",
                    self.blid, version, type(exc).__name__, exc,
                )
            else:
                maps = raw.get("maps") if isinstance(raw, dict) else None
                angles = umf_typed_poses(maps or [])["orientation_rad"]
            self._robot_version_angles[key] = angles
        return {"version_id": version, "orientation_rad": self._robot_version_angles[key]}

    @property
    def umf_data(self) -> dict[str, Any]:
        """The outlines read last, or an empty dict."""
        if not self.data:
            return {}
        return dict(self.data.get("umf", {}))

    @property
    def keepout_zones(self) -> list[dict[str, Any]]:
        """Return keep-out zones from the active UMF floor plan."""
        return list(self.umf_data.get("keepoutzones", []))

    @property
    def region_suggestions(self) -> list[dict[str, Any]]:
        """What iRobot thinks each room is: [{"region_id", "suggested_types": [{"region_type",
        "score"}]}]. Seen on one map only, so it never replaces a name.
        """
        return list(self.umf_data.get("region_suggestions", []))

    @property
    def observed_zone_centroids(self) -> list[dict[str, Any]]:
        """The middles of obstacles the robot has learned, in the map's coordinates."""
        centroids = []
        for z in self.umf_data.get("observed_zones", []):
            cx = z.get("cx") or z.get("centroid_x") or z.get("x")
            cy = z.get("cy") or z.get("centroid_y") or z.get("y")
            if cx is not None and cy is not None:
                centroids.append({"x": cx, "y": cy, "space": "umf"})
        return centroids

    def floor_plan_version(self, pmap_id: str) -> str | None:
        """The version of this map that is drawn, None where the account does not have it."""
        for pmap in (self.data or {}).get("pmaps") or []:
            if isinstance(pmap, dict) and pmap_record_id(pmap) == pmap_id:
                return pmap_committed_version(pmap)
        return None

    async def async_floor_plan(self, pmap_id: str) -> dict[str, Any] | None:
        """Wall points, regions and version of any map, None where there is nothing to draw.

        Read when a picture asks, once for each version. A failure is tried again later.
        """
        version = self.floor_plan_version(pmap_id)
        if not version:
            return None
        key = (pmap_id, version)
        async with self._floor_plan_lock:
            if key in self._floor_plans:
                return self._floor_plans[key]
            failed = self._floor_plan_failed.get(key)
            if failed is not None and dt_util.utcnow().timestamp() - failed < FLOOR_PLAN_RETRY_SEC:
                return None
            shown = (self.data or {}).get("umf") or {}
            plan: dict[str, Any]
            if shown.get("pmap_id") == pmap_id and shown.get("version_id") == version:
                plan = {
                    "points2d": list(shown.get("points2d") or []),
                    "regions": list(shown.get("regions") or []),
                }
            else:
                try:
                    raw = await self.api.get_pmap_umf(self.blid, pmap_id, version)
                except Exception as exc:  # noqa: BLE001 -- one map's picture
                    self._floor_plan_failed[key] = dt_util.utcnow().timestamp()
                    _LOGGER.debug(
                        "iRobot cloud: floor plan of map %s (version %s) not read "
                        "for %s -- %s: %s",
                        pmap_id, version, self.blid, type(exc).__name__, exc,
                    )
                    return None
                plan = umf_rooms(raw)
            plan["version_id"] = version
            for old in [k for k in self._floor_plans if k[0] == pmap_id]:
                del self._floor_plans[old]
            self._floor_plans[key] = plan
            self._floor_plan_failed.pop(key, None)
            return plan

    def _robot_state(self) -> dict[str, Any]:
        """What the robot reports, before the entry is set up what was kept from its start."""
        runtime = loaded_data(self.config_entry)
        if runtime is not None:
            try:
                state = runtime.roomba_reported_state()
            except Exception:  # noqa: BLE001 -- a hint, never a failure
                state = {}
            if isinstance(state, dict) and state:
                return state
        seeded = self._seeded_state
        return seeded if isinstance(seeded, dict) else {}

    async def _fetch_active_umf(
        self, pmaps: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """The outlines, zones and wall points of the map that is drawn, with its id and version.

        None where there is no map or the read failed.
        """
        # From `pmaps`: at the first read `self.data` is still None.
        active_id, source = displayed_pmap(pmaps, self._robot_state())
        self.displayed_map_source = source

        if not active_id:
            _LOGGER.debug(
                "iRobot cloud: UMF fetch skipped for %s — "
                "could not determine active_pmap_id from pmaps list",
                self.blid,
            )
            return None

        for pmap in pmaps:
            details = pmap.get("active_pmapv_details") or {}
            pmapv   = details.get("active_pmapv") or {}

            pmap_id_candidate = pmapv.get("pmap_id") or pmap.get("pmap_id")
            if pmap_id_candidate != active_id:
                continue

            # The one a room command carries.
            version_id = pmap_committed_version(pmap)
            if not version_id:
                _LOGGER.debug(
                    "iRobot cloud: UMF fetch skipped for %s — "
                    "could not resolve version_id (pmapv keys: %s)",
                    self.blid, list(pmapv.keys()),
                )
                return None
            try:
                umf_raw = await self.api.get_pmap_umf(
                    self.blid, active_id, version_id
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug(
                    "iRobot cloud: UMF fetch failed for %s "
                    "(pmap_id=%s version_id=%s) — %s: %s",
                    self.blid, active_id, version_id,
                    type(exc).__name__, exc,
                )
                return None

            _LOGGER.debug(
                "iRobot cloud: UMF raw response keys=%s points2d=%d "
                "keepoutzones=%d observed_zones=%d for %s",
                list(umf_raw.keys()) if isinstance(umf_raw, dict) else type(umf_raw).__name__,
                len(umf_raw.get("points2d") or []) if isinstance(umf_raw, dict) else 0,
                len(umf_raw.get("keepoutzones") or []) if isinstance(umf_raw, dict) else 0,
                len(umf_raw.get("observed_zones") or []) if isinstance(umf_raw, dict) else 0,
                self.blid,
            )

            # The outlines are in `maps[]`: each region names points of `points2d`.
            maps = umf_raw.get("maps") or []
            geo: dict[str, Any] = {
                "points2d": [], "keepoutzones": [],
                "observed_zones": [], "regions": [],
                # For the zone the robot is in.
                "zones": [],
                "region_suggestions": [],
                # Not seen filled yet: only counted, for the diagnostics.
                "doors": [], "thresholds": [],
            }
            for m in maps:
                if not isinstance(m, dict):
                    continue
                geo["points2d"].extend(m.get("points2d") or [])
                geo["keepoutzones"].extend(m.get("keepoutzones") or [])
                geo["observed_zones"].extend(m.get("observed_zones") or [])
                geo["zones"].extend(m.get("zones") or [])
                geo["regions"].extend(m.get("regions") or [])
                geo["region_suggestions"].extend(m.get("region_suggestions") or [])
                geo["doors"].extend(m.get("doors") or [])
                geo["thresholds"].extend(m.get("thresholds") or [])

            _LOGGER.debug(
                "iRobot cloud: UMF parsed — "
                "%d map(s) -> points2d=%d keepoutzones=%d observed_zones=%d regions=%d for %s",
                len(maps),
                len(geo["points2d"]),
                len(geo["keepoutzones"]),
                len(geo["observed_zones"]),
                len(geo["regions"]),
                self.blid,
            )

            poses = umf_typed_poses(maps)
            return {
                "keepoutzones": [
                    {**z, "space": "umf"}
                    for z in geo["keepoutzones"]
                ],
                "observed_zones": [
                    {**z, "space": "umf"}
                    for z in geo["observed_zones"]
                ],
                "zones":      geo["zones"],
                "points2d":   geo["points2d"],
                "regions":    geo["regions"],
                "region_suggestions": geo["region_suggestions"],
                "doors":      geo["doors"],
                "thresholds": geo["thresholds"],
                "pmap_id":    active_id,
                "version_id": version_id,
                "poses":      poses,
                # Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
                "robot_version": await self._robot_version_orientation(
                    pmap, active_id, version_id, poses.get("orientation_rad")
                ),
            }
        return None
