"""What follows when the cloud was read, for a Classic robot.

The missions are completed, the map is aligned, and what learns from missions is fed.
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
    """Whether the map or its version is another than the aligner has. Without a map, by version."""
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
    """Align a new aligner with what is there: doors the robot crossed, else the cloud's missions."""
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
    """Make a new aligner for a new version. It needs the regions with outlines."""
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
    # It may have other names.
    async_check_room_names(hass, entry)


def _extract_traversal_umf_positions(
    records: list[MissionRecord],
    aligner: UmfAligner,
    min_missions: int = 3,
) -> list[tuple[float, float]]:
    """Doors that enough missions went through."""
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
    """Teach the profile what the new missions say."""
    changed = False

    if robot_profile_store.update_mission_stats(mission_store.query(days=30)):
        changed = True

    cloud = entry.runtime_data.cloud_coordinator
    if robot_profile_store.room_dirt.learn(
        mission_store.query(days=30),
        cloud.map_id_of if cloud is not None else lambda record: record.map_id or "",
    ):
        changed = True

    records = mission_store.query(days=1)
    if records:
        latest = records[-1]
        # The dirt comes with the cloud only.
        _dirt = latest.dirt
        if isinstance(_dirt, (int, float)) and robot_profile_store.finalize_correlation(
            latest.started_at, float(_dirt)
        ):
            changed = True

    gs = entry.runtime_data.grid_store
    if gs is not None:
        try:
            ratio = gs.edge_coverage_ratio()
            if ratio is not None and ratio > 0:
                robot_profile_store.update_coverage_baseline(ratio)
                changed = True
        except Exception:  # noqa: BLE001
            # What follows must still be stored. The log says why a figure is missing.
            _LOGGER.debug(
                "Roomba+: coverage baseline update failed", exc_info=True
            )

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
        # As above.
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
    """Make an aligner where there is none yet, and align it by the missions of the cloud."""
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
                # By page: the older request always gives the newest missions.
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

# `start_evade` is not among them: it only drove around something.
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
    """(weekday, hour) of the mission's start. Its events have no time of their own."""
    if not started_at:
        return None
    try:
        parsed = dt_util.parse_datetime(started_at)
        if parsed is None:
            return None
        local = dt_util.as_local(parsed)
        return (local.weekday(), local.hour)
    except Exception:  # noqa: BLE001
        # A time is not private.
        _LOGGER.debug("Coverage: mission start %r unreadable", started_at, exc_info=True)
        return None


def _gs_coverage_mission_day(started_at: Any) -> int | None:
    """The day of the mission since 1970-01-01, None where it cannot be read."""
    parsed = dt_util.parse_datetime(started_at) if isinstance(started_at, str) else None
    return epoch_day(dt_util.as_local(parsed).date()) if parsed is not None else None


def _gs_coverage_umf_points_to_pose(
    coverage_mm: list[Any], aligner: UmfAligner
) -> list[tuple[float, float]]:
    """Points of the map in the robot's coordinates. What cannot be read is left out."""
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
    """The places where it got stuck. An unknown event is named in the log."""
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
    """Fill the grid of a robot that sends no positions.

    Why: docs/development/maps.md#a-robot-that-sends-no-positions-has-its-grid-from-the-cloud
    """
    data = entry.runtime_data
    gs = data.grid_store
    aligner = data.umf_aligner
    ms = data.mission_store
    if gs is None or ms is None or aligner is None or not aligner.aligned:
        return

    watermark = gs.last_processed_nmssn
    candidates = [
        r for r in ms.records
        if r.pmaps_info
        and (_gs_coverage_safe_int(r.number) or 0) > watermark
    ]
    candidates.sort(key=lambda r: _gs_coverage_safe_int(r.number) or 0)
    # A few at a time.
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
            # It would fail again every time.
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
            # Rooms only: that says nothing about the rest.
            whole_home=record.scope != MISSION_SCOPE_ROOMS,
        )
        gs.record_processed_nmssn(record_nmssn)
        changed = True

    if changed:
        await gs.async_save(hass, entry.entry_id)


def entry_created_ts(config_entry: Any) -> float | None:
    """When the entry was made, None where not known. No mission before that was missed here."""
    created = getattr(config_entry, "created_at", None)
    if not isinstance(created, datetime.datetime):
        return None
    try:
        return created.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def check_travel_rooms(config_entry: RoombaConfigEntry, store: MissionStore) -> bool:
    """Compare room changes seen on the way with those of the cloud. True to store."""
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
    """Learn the times of the rooms. (figures, missions) that were new."""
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


REASSESS_WINDOW = datetime.timedelta(hours=24)


def missions_waiting_for_cloud(
    store: MissionStore, now: datetime.datetime | None = None,
) -> list[tuple[MissionRecord, str | None]]:
    """Recent missions without the cloud's figures, each with its verdict so far.

    The dirt comes minutes after the mission. The records and not their ids, which can change.
    """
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
    """Fire `roomba_plus_mission_reassessed` where the figures give another verdict. How many."""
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
    """Complete the missions, then judge them again."""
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
    """The listener."""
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
        # After that, or a mission recorded here would come twice.
        _adopted = ms.adopt_missing_from_cloud(
            cloud_coordinator.cloud_missions, since_ts=entry_created_ts(config_entry)
        )
        _names = region_names_across_maps(cloud_coordinator)
        _by_pmap = cloud_coordinator.regions_by_pmap
        _rooms = ms.store_rooms_from_timelines(_names, _by_pmap)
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
            # Show it at once.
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
        # Before the check for furniture, which reads the grid.
        from .models import MapCapability
        if (
            config_entry.runtime_data.map_capability == MapCapability.SMART
            and config_entry.runtime_data.grid_store is not None
            and config_entry.runtime_data.umf_aligner is not None
        ):
            config_entry.async_create_task(
                hass, _async_update_gs_smart_coverage(hass, config_entry, cloud_coordinator), name='roomba_plus_gs_smart_coverage'
            )
        if config_entry.runtime_data.grid_store is not None:
            from .repairs import async_check_furniture_change
            config_entry.async_create_task(
                hass, async_check_furniture_change(hass, config_entry), name='roomba_plus_furniture_change_check'
            )
        from .repairs import async_check_dock_health
        config_entry.async_create_task(
            hass, async_check_dock_health(hass, config_entry), name='roomba_plus_dock_health_check'
        )
        from .models import MapCapability
        if config_entry.runtime_data.map_capability == MapCapability.SMART:
            # Also without an aligner: it makes one.
            config_entry.async_create_task(
                hass, _async_bootstrap_umf_aligner(hass, config_entry, cloud_coordinator), name='roomba_plus_gs_smart_umf_bootstrap'
            )

    return _on_cloud_refresh_complete
