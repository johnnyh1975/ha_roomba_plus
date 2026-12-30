"""What a refresh of the iRobot cloud's data sets off, on a Classic robot.

After each refresh the missions on file take what the cloud knows about
them, the map from the cloud is laid over the robot's own positions, and
the stores that learn from missions are fed: room times, the robot's
profile, the coverage of a Smart Map. `make_cloud_refresh_callback` is the
listener; the rest of this module is what it calls.
"""
from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from . import travel_rooms
from .const import (
    CONF_BLID,
    EVENT_MISSION_REASSESSED,
    MISSION_SCOPE_ROOMS,
    door_width_mm,
    mission_store_changed_signal,
)
from .grid_store import epoch_day
from .map_renderer import ROBOT_DIAMETER_MM_ISJ_SERIES
from .mission_archive import mission_from_history
from .mission_map import MissionMapMismatch, MissionMapUnavailable, async_fetch_mission_map
from .reported_state import loaded_data
from .robot_log import robot_logger
from .room_cleaning import region_names_across_maps
from .room_times import learn_into, robot_default_mode
from .setup_hints import async_check_room_names

if TYPE_CHECKING:
    from .cloud_coordinator import IrobotCloudCoordinator
    from .mission_record import MissionRecord
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry
    from .umf_aligner import UmfAligner

_LOGGER = logging.getLogger(__name__)


def _umf_version_changed(
    coordinator: IrobotCloudCoordinator,
    entry: "RoombaConfigEntry",
) -> bool:
    """True when the cloud's UMF is another map or another version than
    the one the aligner was built from.

    THE MAP COUNTS TOO (4.5.4). With more than one Smart Map the UMF can
    switch maps (see `cloud_coordinator.displayed_pmap_id`); a version
    is a timestamp, and two maps are not kept from having equal ones.
    An aligner without a map id (built before 4.5.4) is compared by
    version only, as before.
    """
    current_version = coordinator.umf_data.get("version_id")
    if not current_version:
        return False
    aligner = entry.runtime_data.umf_aligner
    if aligner is None:
        return True
    current_map = coordinator.umf_data.get("pmap_id")
    aligned_map = aligner.pmap_id
    if isinstance(aligned_map, str) and aligned_map and current_map and aligned_map != current_map:
        return True
    return bool(aligner.pmap_version_id != current_version)


async def async_align(hass: HomeAssistant, aligner: UmfAligner, coordinator: IrobotCloudCoordinator) -> float:
    """Align a newly built aligner with everything already at hand.

    The robot's own door crossings decide where there are any. A robot
    that sends no position by itself has none; for it the cloud's records
    of missions that went from room to room are the evidence. Those were
    looked at only after a cloud refresh, so the rooms map went back to
    "not aligned" with every restart and every new map version, for up to
    a day, with the records in hand (#306, a Combo j9+).
    """
    conf: float = await hass.async_add_executor_job(aligner.align)
    if aligner.aligned:
        return conf
    if any(m.mission_count >= 2 for m in aligner._geometry_store.door_markers):
        return conf
    positions = _extract_traversal_umf_positions(coordinator.missions, aligner)
    if not positions:
        return conf
    aligner.set_bootstrap_markers(positions)
    return float(await hass.async_add_executor_job(aligner.align))


async def _async_realign(
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    coordinator: IrobotCloudCoordinator,
) -> None:
    """Re-instantiate and run UmfAligner after a pmap version change.

    Built like the one at setup (aligner_from_umf, 4.5.4): from the map's
    own regions, which carry the room outlines. The room list it used
    before has none, so a new map version emptied the rooms map.
    """
    from .umf_aligner import aligner_from_umf
    data = entry.runtime_data
    aligner = aligner_from_umf(
        coordinator.umf_data,
        coordinator.regions,
        data.geometry_store,
        door_mm=door_width_mm(getattr(entry, "options", None)),
    )
    if aligner is None:
        return
    conf = await async_align(hass, aligner, coordinator)
    data.umf_aligner = aligner
    _LOGGER.info(
        "Roomba+ UmfAligner: re-aligned confidence=%.2f aligned=%s for %s",
        conf, aligner.aligned, entry.data[CONF_BLID],
    )
    # The new map version may have named the rooms, or added one.
    async_check_room_names(hass, entry)


def _extract_traversal_umf_positions(
    records: list[MissionRecord],
    aligner: UmfAligner,
    min_missions: int = 3,
) -> list[tuple[float, float]]:
    """Return UMF door candidate positions confirmed by ≥min_missions traversal missions."""
    door_candidates = aligner._door_candidates
    if len(door_candidates) < 2:
        return []
    missions_with_traversals = 0
    for record in records:
        if any(ev.kind == "traversal" for ev in record.events):
            missions_with_traversals += 1
        if missions_with_traversals >= min_missions:
            return list(door_candidates)
    _LOGGER.info(
        "GS-SMART-UMF: %d/%d missions with traversal events in last %d cloud records "
        "— need %d more complete room-specific cleans for bootstrap",
        missions_with_traversals, min_missions, len(records),
        max(0, min_missions - missions_with_traversals),
    )
    return []


async def _async_update_robot_profile_store(
    hass: Any,
    entry: "RoombaConfigEntry",
    mission_store: MissionStore,
    robot_profile_store: Any,
) -> None:
    """Update RobotProfileStore from the latest MissionStore and GridStore data.

    v2.6.0 L5/L6 — called after each successful cloud refresh.
    Moved from __init__.py to callbacks.py (SETUP-SPLIT Teil B, v3.0.0).
    """
    changed = False

    # L3/L8: mission duration/area baseline
    if robot_profile_store.update_mission_stats(mission_store.query(days=30)):
        changed = True

    # Every mission whose timeline has come since the last refresh.
    cloud = entry.runtime_data.cloud_coordinator
    if robot_profile_store.room_dirt.learn(
        mission_store.query(days=30),
        cloud.map_id_of if cloud is not None else lambda record: record.map_id or "",
    ):
        changed = True

    records = mission_store.query(days=1)
    if records:
        latest = records[-1]
        # v3.3.0 CROSS-CORR — pair the pending mission-start snapshot with
        # this record's cloud-enriched dirt count (the dirt field only
        # exists post-enrichment, never at local MQTT mission end).
        _dirt = latest.dirt
        if isinstance(_dirt, (int, float)) and robot_profile_store.finalize_correlation(
            latest.started_at, float(_dirt)
        ):
            changed = True

    # L6: navigation efficiency baseline from GridStore
    gs = entry.runtime_data.grid_store
    if gs is not None:
        try:
            ratio = gs.edge_coverage_ratio()
            if ratio is not None and ratio > 0:
                robot_profile_store.update_coverage_baseline(ratio)
                changed = True
        except Exception:  # noqa: BLE001
            # Swallowed on purpose -- a failed baseline update must not stop
            # the profile save below. Logged because silence here is how a
            # measurement that never lands looks exactly like a measurement
            # that was never taken: the sensor falls back to an estimate and
            # nothing in the log says why.
            _LOGGER.debug(
                "Roomba+: coverage baseline update failed", exc_info=True
            )

    # J: lifetime sqft staleness tracking
    try:
        _reported = dict(
            (entry.runtime_data.roomba.master_state if entry.runtime_data.roomba else {})
            .get("state", {}).get("reported", {})
        )
        _bbrun = _reported.get("bbrun", {})
        _runtime = _reported.get("runtimeStats", {})
        _sqft = _runtime.get("sqft", _bbrun.get("sqft"))
        if _sqft is not None:
            if robot_profile_store.update_lifetime_sqft_tracking(float(_sqft)):
                changed = True
    except Exception:  # noqa: BLE001
        # Same reasoning as the coverage baseline above: this reads several
        # optional nested keys off the reported state, so a shape change on
        # the robot's side lands here rather than anywhere visible.
        _LOGGER.debug(
            "Roomba+: lifetime sqft staleness tracking failed", exc_info=True
        )

    if changed:
        await robot_profile_store.async_save(hass, entry.entry_id)


async def _async_bootstrap_umf_aligner(
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    coordinator: IrobotCloudCoordinator,
) -> None:
    """GS-SMART-UMF — align without local pose data using cloud traversal evidence.

    Two scenarios, both handled here:
      1. No aligner exists yet — the initial construction in __init__.py
         found no points2d/regions at setup time. Attempt to build one now
         from whatever cloud_coordinator.umf_data/regions currently has,
         since a later refresh may have more data than was available at
         startup — this is the actual rescue path the function's name and
         docstring describe.
      2. An aligner exists but isn't aligned yet — refine it in place using
         cloud traversal evidence (unchanged from before).

    Moved from __init__.py to callbacks.py (SETUP-SPLIT Teil B, v3.0.0).

    Bug-hunt fix (v3.5.1, mdarocha field report — i3+ with sparse/early-stage
    UMF data): the call site used to require umf_aligner is not None before
    ever scheduling this task at all — backwards from this function's own
    purpose, since scenario 1 above (no aligner yet) is exactly the
    situation this bootstrap exists to rescue. A robot whose initial UMF
    response lacked points2d/regions would never get a working aligner from
    ANY code path, ever, no matter how much cloud data accumulated
    afterward. That gate is now removed at the call site (see
    make_cloud_refresh_callback below); this function handles aligner is
    None itself instead of bailing out immediately.
    """
    data = entry.runtime_data
    aligner = data.umf_aligner
    gs = data.geometry_store

    if aligner is None:
        if gs is None:
            return
        from .umf_aligner import aligner_from_umf
        built = aligner_from_umf(
            coordinator.umf_data,
            coordinator.regions,
            gs,
            door_mm=door_width_mm(getattr(entry, "options", None)),
        )
        if built is None:
            _LOGGER.debug(
                "GS-SMART-UMF: still no points2d/regions for %s — nothing "
                "to bootstrap yet, will check again next refresh.",
                entry.data.get(CONF_BLID, "unknown"),
            )
            return
        aligner = built
        conf = await hass.async_add_executor_job(aligner.align)
        data.umf_aligner = aligner
        _LOGGER.info(
            "GS-SMART-UMF: constructed aligner for %s (points2d/regions "
            "were missing at setup, now available) — confidence=%.2f "
            "aligned=%s",
            entry.data.get(CONF_BLID, "unknown"), conf, aligner.aligned,
        )
        if aligner.aligned:
            return  # good enough already — skip the traversal-evidence path below

    if aligner.aligned:
        return
    if gs is not None and sum(
        1 for m in gs.door_markers if m.mission_count >= 2
    ) >= 2:
        return
    if not coordinator.last_update_success:
        return
    if not aligner._door_candidates:
        await hass.async_add_executor_job(aligner.align)

    positions = _extract_traversal_umf_positions(coordinator.missions, aligner)

    if not positions:
        blid = entry.data.get(CONF_BLID, "")
        oldest_ts = min(
            (r.start_ts for r in coordinator.missions if r.start_ts),
            default=None,
        )
        if blid and oldest_ts:
            _LOGGER.info(
                "GS-SMART-UMF: fetching older cloud records for %s (before ts=%s)",
                blid, oldest_ts,
            )
            try:
                cloud_api = coordinator.api
                # 4.3.0b4: the paging request. The Classic one this used
                # (count=500, before=...) is ignored by the cloud -- a 980
                # and an i7 answered it with the same recent window this
                # record set already came from, so it never found older
                # traversal missions.
                older = await cloud_api.get_mission_history_page(
                    blid, before=oldest_ts, page_size=100
                )
                if older:
                    positions = _extract_traversal_umf_positions(
                        [mission_from_history(r) for r in older if isinstance(r, dict)], aligner
                    )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("GS-SMART-UMF: paginated fetch failed — %s", exc)

    if not positions:
        return

    aligner.set_bootstrap_markers(positions)
    conf = await hass.async_add_executor_job(aligner.align)
    _LOGGER.info(
        "GS-SMART-UMF: bootstrap alignment confidence=%.2f aligned=%s for %s",
        conf, aligner.aligned, entry.data.get(CONF_BLID, "unknown"),
    )


_GS_SMART_COVERAGE_MAX_PER_REFRESH = 5

# v3.4.0 GS-SMART-COVERAGE plan §4.1 — which escape_events event types
# count as a genuine "stuck" signal for GridStore.stuck_points.
# start_evade is deliberately excluded: it marks the start of a normal
# obstacle-avoidance manoeuvre (the robot successfully navigating around
# something), not a failure to progress — counting it would mark every
# routine furniture-avoidance as a stuck hotspot.
_GS_SMART_COVERAGE_STUCK_EVENT_TYPES = frozenset({
    "start_stuck", "brush_stall_detected", "wheel_dropped", "stasis_detected",
})


def _gs_coverage_safe_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _gs_coverage_mission_start_weekday_hour(started_at: Any) -> tuple[int, int] | None:
    """Mirror image.py's live-path stuck_wh derivation exactly: ONE
    (weekday, hour) per mission, from the mission's own start
    timestamp — not per stuck event. escape_events entries carry no
    individual timestamps, so this is not just convenient but the only
    option; it also matches the existing live-path semantics rather
    than inventing a different one for the cloud path."""
    if not started_at:
        return None
    try:
        parsed = dt_util.parse_datetime(started_at)
        if parsed is None:
            return None
        local = dt_util.as_local(parsed)
        return (local.weekday(), local.hour)
    except Exception:  # noqa: BLE001
        # A start time, not private: the line says which one.
        _LOGGER.debug("Coverage: mission start %r unreadable", started_at, exc_info=True)
        return None


def _gs_coverage_mission_day(started_at: Any) -> int | None:
    """The mission's date as GridStore keeps it with a stuck (4.8-14),
    days since 1970-01-01; None when the start is unreadable, and the
    store then takes today."""
    parsed = dt_util.parse_datetime(started_at) if isinstance(started_at, str) else None
    return epoch_day(dt_util.as_local(parsed).date()) if parsed is not None else None


def _gs_coverage_umf_points_to_pose(
    coverage_mm: list[Any], aligner: UmfAligner
) -> list[tuple[float, float]]:
    """Convert UMF-space mm points (already unit-converted by
    mission_map.py's _points_to_mm()) to pose-space via the aligner.
    Points umf_to_pose() can't resolve are skipped, not fatal — the
    same per-point defensive posture as _points_to_mm() itself.

    v3.4.0 bug-hunt fix: a non-numeric coordinate used to reach
    aligner.umf_to_pose() unfiltered and crash there (real
    UmfAligner.umf_to_pose() does cos_r * x_umf arithmetic — a str
    raises TypeError, not caught anywhere in this loop or its caller).
    float() conversion here catches it per-point, same as
    _points_to_mm()'s own guard.
    """
    out: list[tuple[float, float]] = []
    for p in coverage_mm:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError):
            continue
        converted = aligner.umf_to_pose(x, y)
        if converted is not None:
            out.append(converted)
    return out


def _gs_coverage_classify_stuck_events(
    escape_events: list[Any], aligner: UmfAligner
) -> list[tuple[float, float]]:
    """Filter escape_events to the "stuck" subset (see
    _GS_SMART_COVERAGE_STUCK_EVENT_TYPES above) and convert their UMF
    poses to pose-space. An event type outside the known 5 is logged
    (not silently dropped) so a real future occurrence is diagnosable
    instead of invisible — same posture as mission_map.py's shape
    warning for this same layer.

    v3.4.0 bug-hunt fix: same non-numeric-coordinate crash risk as
    _gs_coverage_umf_points_to_pose() above — escape_events poses get
    NO type validation anywhere upstream (unlike the coverage layer,
    which goes through _points_to_mm()'s guard), so this is the first
    and only place that can catch it.
    """
    out: list[tuple[float, float]] = []
    for ev in escape_events:
        if not isinstance(ev, dict):
            continue
        event_type = ev.get("event")
        if event_type not in _GS_SMART_COVERAGE_STUCK_EVENT_TYPES:
            if event_type not in (None, "start_evade"):
                _LOGGER.info(
                    "GS-SMART-COVERAGE: unclassified escape_event type "
                    "%r — not counted as stuck; add it to "
                    "_GS_SMART_COVERAGE_STUCK_EVENT_TYPES if it should be",
                    event_type,
                )
            continue
        pose = ev.get("pose")
        if not isinstance(pose, (list, tuple)) or len(pose) < 2:
            continue
        try:
            x, y = float(pose[0]), float(pose[1])
        except (TypeError, ValueError):
            continue
        converted = aligner.umf_to_pose(x, y)
        if converted is not None:
            out.append(converted)
    return out


async def _async_update_gs_smart_coverage(
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
    cloud_coordinator: IrobotCloudCoordinator,
) -> None:
    """v3.4.0 GS-SMART-COVERAGE — cloud-derived GridStore backfill for
    pose-less SMART robots (lewis firmware, which reports the pose
    capability flag but doesn't stream live pose during missions —
    see the plan's §2 for the full analysis). Structural precedent:
    _async_bootstrap_umf_aligner() above.

    Reuses async_fetch_mission_map() (built in v3.3.0 exactly for this
    reuse — see mission_map.py's docstring). Shares a single watermark
    (GridStore.last_processed_nmssn) with the live path (image.py) so
    a mission already fed via real local pose is never double-counted
    here — whichever path processes a mission first claims it.

    cloud_coordinator is accepted (matching every other check on this
    hook's signature) but unused directly — data.cloud_coordinator via
    async_fetch_mission_map() is the actual cloud access path.
    """
    data = entry.runtime_data
    gs = data.grid_store
    aligner = data.umf_aligner
    ms = data.mission_store
    if gs is None or ms is None or aligner is None or not aligner.aligned:
        return

    watermark = gs.last_processed_nmssn
    candidates = [
        # `records` IS A PROPERTY, and this was the one place calling it.
        # `ms.records()` raises TypeError -- a Sequence is not callable --
        # so this whole coverage pass died on its first line every time
        # it ran. Four other call sites in the integration read it
        # correctly; this one did not, and nothing exercised it.
        r for r in ms.records
        if r.pmaps_info
        and (_gs_coverage_safe_int(r.number) or 0) > watermark
    ]
    candidates.sort(key=lambda r: _gs_coverage_safe_int(r.number) or 0)
    # Rate-cap (plan §4.2): a robot with a large backlog (first
    # activation, or HA offline for a while) catches up gradually over
    # several refresh cycles rather than bursting one cloud call per
    # backlog mission in a single cycle.
    candidates = candidates[:_GS_SMART_COVERAGE_MAX_PER_REFRESH]

    changed = False
    for record in candidates:
        record_nmssn = _gs_coverage_safe_int(record.number)
        try:
            payload = await async_fetch_mission_map(data, record)
        except (MissionMapUnavailable, MissionMapMismatch) as exc:
            _LOGGER.debug(
                "GS-SMART-COVERAGE: skipping nMssn=%s — %s",
                record_nmssn, exc,
            )
            # A structurally-known-bad record (no coverage layer, or a
            # verify-gate mismatch) will never succeed on retry —
            # advance the watermark so it isn't retried every refresh.
            gs.record_processed_nmssn(record_nmssn)
            changed = True
            continue
        except Exception as exc:  # noqa: BLE001 — one bad mission must not abort the batch
            robot_logger(_LOGGER, entry).warning(
                "GS-SMART-COVERAGE: fetch failed for nMssn=%s — %s",
                record_nmssn, exc,
            )
            continue  # watermark NOT advanced — retried on the next refresh

        pose_points = _gs_coverage_umf_points_to_pose(
            payload["coverage_mm"], aligner,
        )
        stuck_points = _gs_coverage_classify_stuck_events(
            payload.get("escape_events", []), aligner,
        )
        stuck_wh = _gs_coverage_mission_start_weekday_hour(
            record.started_at
        )

        gs.update_from_mission(
            pose_points, stuck_points,
            stuck_wh=stuck_wh,
            stuck_day=_gs_coverage_mission_day(record.started_at),
            robot_radius_mm=ROBOT_DIAMETER_MM_ISJ_SERIES / 2,
            # A room or zone mission is no evidence about the rest of the
            # house (4.5.4); the record says what it was sent to.
            whole_home=record.scope != MISSION_SCOPE_ROOMS,
        )
        gs.record_processed_nmssn(record_nmssn)
        changed = True

    if changed:
        await gs.async_save(hass, entry.entry_id)


def entry_created_ts(config_entry: Any) -> float | None:
    """When this config entry was created, as a Unix time -- the earliest
    a mission can have been lost by this integration (4.2.14). None when
    the entry has no real creation time (a test double, for instance:
    a mock's `timestamp()` would be a number near 1970 and import the
    robot's whole cloud history).

    Home Assistant gave entries created before it tracked this the time
    of that storage upgrade, and a removed and re-added entry starts
    again. Both only make the window shorter, never wider."""
    created = getattr(config_entry, "created_at", None)
    if not isinstance(created, datetime.datetime):
        return None
    try:
        return created.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def check_travel_rooms(config_entry: RoombaConfigEntry, store: MissionStore) -> bool:
    """Compare the travel route's room changes of the missions the cloud
    has a timeline for with the timeline's (#257, travel_rooms). True
    when the profile changed and needs saving."""
    data = loaded_data(config_entry)
    profile = data.robot_profile_store if data is not None else None
    checks = profile.travel_checks if profile is not None else None
    if profile is None or not isinstance(checks, list):
        return False
    updated = travel_rooms.check(list(store.records), checks)
    if updated is None:
        return False
    was = travel_rooms.trusted(checks)
    profile.travel_checks = updated
    now = travel_rooms.trusted(updated)
    if now != was:
        _LOGGER.info(
            "roomba_plus: the travel signal %s room changes on this robot "
            "(%d of the last missions agree with the cloud's timeline)",
            "marks" if now else "does not mark",
            sum(1 for c in updated if c["agrees"]),
        )
    return True


def learn_room_times_from_store(
    config_entry: RoombaConfigEntry,
    store: MissionStore,
    names: dict[str, str],
    by_pmap: dict[str, dict[str, str]] | None,
) -> tuple[int, int]:
    """Learn per-room times from the store's cloud timelines into the
    robot profile's estimate cache (4.2.15, room_times). Returns
    (figures learned, missions added); either non-zero means the profile
    store needs saving. (0, 0) without a profile store."""
    runtime = loaded_data(config_entry)
    profile = runtime.robot_profile_store if runtime is not None else None
    cache = profile.room_estimate_cache if profile is not None else None
    learned_keys = profile.room_times_learned if profile is not None else None
    if cache is None or not isinstance(learned_keys, list) or store is None or runtime is None:
        return 0, 0
    try:
        state = runtime.roomba_reported_state()
    except Exception:  # noqa: BLE001 -- a missing state only loses the default mode
        state = {}
    learned, marked = learn_into(
        store, profile, names, by_pmap,
        robot_default_mode(state if isinstance(state, dict) else {}),
    )
    if learned:
        _LOGGER.debug(
            "roomba_plus: learned %d room time(s) from the cloud's room events", learned
        )
    return learned, marked


#: How far back a mission still gets a second verdict when the cloud's
#: numbers for it arrive. The cloud has them minutes after the mission.
REASSESS_WINDOW = datetime.timedelta(hours=24)


def missions_waiting_for_cloud(
    store: MissionStore, now: datetime.datetime | None = None,
) -> list[tuple[MissionRecord, str | None]]:
    """The recent missions the cloud has not been matched with yet, each
    with its verdict without the cloud's numbers.

    A Classic robot reports no dirt count: it, and often the area, come
    with the cloud's mission history minutes after the mission ended --
    after `roomba_plus_mission_completed`, which therefore never says
    `dirt_spike` on a Classic robot. Taken before the merge, for
    `announce_reassessed_missions()` after it. The records themselves,
    not their ids: the merge can correct a mission's start, and its id
    with it."""
    now = now or dt_util.utcnow()
    waiting: list[tuple[MissionRecord, str | None]] = []
    for record in reversed(store.records):
        ended = dt_util.parse_datetime(str(record.ended_at or ""))
        if ended is not None:
            ended = dt_util.as_utc(ended)
        if ended is None or now - ended > REASSESS_WINDOW:
            break
        if record.cloud_id or not record.id:
            continue
        explanation = store.explain_mission(record.id) or {}
        waiting.append((record, explanation.get("anomaly_reason")))
    return waiting


def announce_reassessed_missions(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    store: MissionStore,
    waiting: list[tuple[MissionRecord, str | None]],
) -> int:
    """Fire `roomba_plus_mission_reassessed` for each mission of
    `waiting` that the cloud has now been matched with and whose numbers
    make it unusual for another reason than before. Once per mission:
    a matched mission is not waiting any more. Returns how many fired."""
    fired = 0
    for record, before in waiting:
        if not record.cloud_id or not record.id:
            continue
        explanation = store.explain_mission(record.id) or {}
        reason = explanation.get("anomaly_reason")
        if reason is None or reason == before:
            continue
        hass.bus.async_fire(
            EVENT_MISSION_REASSESSED,
            {
                "entry_id": config_entry.entry_id,
                "name": config_entry.title,
                "mission_id": record.id,
                "ended_at": record.ended_at,
                "is_anomalous": True,
                "anomaly_reason": reason,
                "recommended_action": explanation.get("recommended_action"),
                "anomaly_reason_before": before,
            },
        )
        fired += 1
    if fired:
        # The run of unusual missions may be longer now, too.
        from .repairs import async_check_mission_anomaly
        config_entry.async_create_task(
            hass, async_check_mission_anomaly(hass, config_entry),
            name="roomba_plus_mission_anomaly_after_cloud",
        )
    return fired


def backfill_and_reassess(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    store: MissionStore,
    cloud_missions: list[MissionRecord],
) -> Any:
    """Merge the cloud's mission history into the store, then give the
    missions it filled in their second verdict. After every cloud refresh
    and at setup -- a mission that ended before a restart gets its numbers
    after it."""
    waiting = missions_waiting_for_cloud(store)
    result = store.backfill_from_cloud(cloud_missions)
    if waiting and result.enriched:
        announce_reassessed_missions(hass, config_entry, store, waiting)
    return result


def make_cloud_refresh_callback(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    cloud_coordinator: IrobotCloudCoordinator,
) -> Any:
    """Factory: return the @callback for cloud coordinator listener registration.

    SETUP-SPLIT Teil B (v3.0.0) — extracted from async_setup_entry in __init__.py.
    """
    @callback
    def _on_cloud_refresh_complete() -> None:
        from .repairs import async_check_cloud_stale
        config_entry.async_create_task(
            hass, async_check_cloud_stale(hass, config_entry, cloud_coordinator), name='roomba_plus_cloud_stale_check'
        )
        if not cloud_coordinator.last_update_success:
            return
        async_check_room_names(hass, config_entry)
        ms = config_entry.runtime_data.mission_store
        if ms is None:
            return
        _bf = backfill_and_reassess(hass, config_entry, ms, cloud_coordinator.cloud_missions)
        # And the missions that were never recorded here (4.2.13) --
        # after backfill, so a mission recorded locally is paired first.
        _adopted = ms.adopt_missing_from_cloud(
            cloud_coordinator.cloud_missions, since_ts=entry_created_ts(config_entry)
        )
        # The cloud's rooms into the records' stored field (4.2.14).
        _names = region_names_across_maps(cloud_coordinator)
        _by_pmap = cloud_coordinator.regions_by_pmap
        _rooms = ms.store_rooms_from_timelines(_names, _by_pmap)
        # And how long each room took, from the same events (4.2.15).
        _learned, _added = learn_room_times_from_store(
            config_entry, ms, _names, _by_pmap
        )
        if check_travel_rooms(config_entry, ms) or _learned or _added:
            _rps = config_entry.runtime_data.robot_profile_store
            if _rps is not None:
                config_entry.async_create_task(
                    hass, _rps.async_save(hass, config_entry.entry_id),
                    name="roomba_plus_room_times_save",
                )
        if _bf.corrected or _bf.enriched or _adopted or _rooms:
            config_entry.async_create_task(
                hass, ms.async_save(hass, config_entry.entry_id), name='roomba_plus_cloud_merge_save'
            )
            # And show it now, not at the robot's next message (4.2.14).
            async_dispatcher_send(
                hass, mission_store_changed_signal(config_entry.data[CONF_BLID])
            )
        _dtm = config_entry.runtime_data.dirt_threshold_manager
        if _dtm is not None:
            config_entry.async_create_task(
                hass, _dtm.async_evaluate(cloud_coordinator, config_entry.entry_id), name='roomba_plus_demand_clean_eval'
            )
        if _umf_version_changed(cloud_coordinator, config_entry):
            config_entry.async_create_task(
                hass, _async_realign(hass, config_entry, cloud_coordinator), name='roomba_plus_umf_realign'
            )
        from .repairs import async_check_error_recurrence
        config_entry.async_create_task(
            hass, async_check_error_recurrence(hass, config_entry), name='roomba_plus_error_recurrence_check'
        )
        from .repairs import async_check_cancellation_recurrence
        config_entry.async_create_task(
            hass, async_check_cancellation_recurrence(hass, config_entry), name='roomba_plus_cancellation_recurrence_check'
        )
        _rps = config_entry.runtime_data.robot_profile_store
        if _rps is not None:
            config_entry.async_create_task(
                hass, _async_update_robot_profile_store(hass, config_entry, ms, _rps), name='roomba_plus_profile_store_update'
            )
        if config_entry.runtime_data.grid_store is not None:
            from .repairs import async_check_stuck_pattern
            config_entry.async_create_task(
                hass, async_check_stuck_pattern(hass, config_entry), name='roomba_plus_l7_stuck_pattern_check'
            )
        # v3.4.0 GS-SMART-COVERAGE — must run BEFORE the GridStore-reading
        # FURNITURE check below so a mission backfilled from the cloud in
        # THIS refresh cycle is already reflected when that check runs, not
        # only from the next cycle onward. umf_aligner is required here
        # (unlike GS-SMART-UMF's bootstrap gate further below, fixed in
        # v3.5.1 to no longer require it) because this function actually
        # needs a working aligner to transform poses — it has no bootstrap
        # path of its own, so there's nothing useful it can do without one.
        # The function itself no-ops cleanly if the aligner isn't aligned
        # yet or there's nothing new to backfill.
        from .models import MapCapability
        if (
            config_entry.runtime_data.map_capability == MapCapability.SMART
            and config_entry.runtime_data.grid_store is not None
            and config_entry.runtime_data.umf_aligner is not None
        ):
            config_entry.async_create_task(
                hass, _async_update_gs_smart_coverage(hass, config_entry, cloud_coordinator), name='roomba_plus_gs_smart_coverage'
            )
        # FURNITURE (layout-change) check dispatched on cloud-refresh
        # cadence. The former ROOM-ACCESS, STUCK-HOTSPOT, COVERAGE-FREQ
        # and CROSS-CORR checks were removed in v3.5.0 (Repairs redesign):
        # ROOM-ACCESS/STUCK-HOTSPOT data is already exposed via the
        # ?format=hazards endpoint + map, COVERAGE-FREQ was a derivable
        # nudge, and CROSS-CORR is already surfaced by the
        # dirt_weather_correlation sensor.
        if config_entry.runtime_data.grid_store is not None:
            from .repairs import async_check_furniture_change
            config_entry.async_create_task(
                hass, async_check_furniture_change(hass, config_entry), name='roomba_plus_furniture_change_check'
            )
        # v3.5.0 Repairs redesign — the standalone smberr_high Repair was
        # removed; its signal now feeds as corroborating context into
        # dock_contact_health and battery_contact_suspect (see
        # async_check_dock_health / async_check_battery_contact_issue) —
        # the raw bbchg.smberr count still appears in diagnostics.
        from .repairs import async_check_dock_health
        config_entry.async_create_task(
            hass, async_check_dock_health(hass, config_entry), name='roomba_plus_dock_health_check'
        )
        from .models import MapCapability
        if config_entry.runtime_data.map_capability == MapCapability.SMART:
            # v3.5.1 bug-hunt fix (mdarocha field report): this used to also
            # require umf_aligner is not None, which meant a robot whose
            # initial UMF response lacked points2d/regions at setup would
            # NEVER get this task scheduled at all, ever — backwards from
            # this bootstrap's whole purpose (see
            # _async_bootstrap_umf_aligner's docstring). The function itself
            # now handles constructing a fresh aligner when one doesn't
            # exist yet, so this only needs to gate on map_capability.
            config_entry.async_create_task(
                hass, _async_bootstrap_umf_aligner(hass, config_entry, cloud_coordinator), name='roomba_plus_gs_smart_umf_bootstrap'
            )

    return _on_cloud_refresh_complete
