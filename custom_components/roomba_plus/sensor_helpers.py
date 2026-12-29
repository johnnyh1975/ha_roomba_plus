"""Descriptor value-functions for the Roomba+ sensor platform.

SENSOR-SPLIT (v3.4.0): extracted from the former sensor.py monolith.
Pure functions consumed by RoombaSensorDescription.value_fn (see
sensor_core.py) and, in a few cases, imported directly by other
sensor_* modules or by callbacks.py/device_tracker.py/repairs.py/
services.py via the sensor.py facade. No behaviour change vs. v3.3.1 —
this is a straight move, not a rewrite.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast
import datetime
import time as _time_mod

from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import capabilities
from .const import (
    lifetime_hours,
    CARPET_BOOST_LABELS,
    CLEAN_MODE_LABELS,
    DOMAIN,
    INTEGRATION_HEALTH_ARC1_STALE_HOURS,
    INTEGRATION_HEALTH_GOOD_THRESHOLD,
    INTEGRATION_HEALTH_LOW_THRESHOLD,
    INTEGRATION_HEALTH_MQTT_STALE_HOURS,
    INTEGRATION_HEALTH_REPORT_GRACE_SEC,
    PHASE_LABELS,
    READINESS_STATE_LABELS,
    SQFT_TO_M2,
    active_charge_cycles,
    decode_not_ready,
    error_label,
    not_ready_entry,
)
from .mission_rules import error_is_stale
from .entity import IRobotEntity, mission_in_progress
from .parts_catalog import help_url_for, not_ready_help_url_for

if TYPE_CHECKING:
    from .mission_store import MissionStore


def _carpet_boost_mode(entity: IRobotEntity) -> str:
    vac_high = entity.vacuum_state.get("vacHigh")
    carpet_boost = entity.vacuum_state.get("carpetBoost")
    if vac_high is None or carpet_boost is None:
        return CARPET_BOOST_LABELS["n-a"]
    if carpet_boost:
        return CARPET_BOOST_LABELS["auto"]
    if vac_high:
        return CARPET_BOOST_LABELS["performance"]
    return CARPET_BOOST_LABELS["eco"]


def _clean_mode(entity: IRobotEntity) -> str:
    no_auto = entity.vacuum_state.get("noAutoPasses")
    two_pass = entity.vacuum_state.get("twoPass")
    if no_auto is None or two_pass is None:
        return CLEAN_MODE_LABELS["n-a"]
    if no_auto and two_pass:
        return CLEAN_MODE_LABELS["two"]
    if no_auto and not two_pass:
        return CLEAN_MODE_LABELS["one"]
    return CLEAN_MODE_LABELS["auto"]


# notReady bitmask — individual bit meanings for i7/s9/j-series


def _not_ready_value(entity: "IRobotEntity") -> str:
    """The readiness state the robot is reporting.

    REWRITTEN against the iRobot Home app's own decode. This used to
    treat notReady as a bitmask -- a nine-entry table of exact values
    plus a bit-by-bit fallback that assembled labels like "Updating map,
    Pending task" out of a premise that does not hold.

    The app reads it as a scalar index into a 73-state enum:

        mReadyState = jsonInt <= 10 ? values()[jsonInt] : values()[jsonInt - 3]

    Six of the nine table entries were wrong against that -- 2 was
    "Uneven ground" where the app says WheelDropBoth, 48 was "Path
    blocked" where it says SafetyFaultHardware. Only 0 and 15 held up.

    A value with no name keeps its number rather than being decomposed
    into invented parts: an unlisted state is one this project does not
    know, and saying so is more use than a plausible sentence.
    """
    raw = entity.clean_mission_status.get("notReady", 0)
    index = decode_not_ready(raw)
    if index is None:
        return "ready" if not raw else f"not_ready_{raw}"
    if index == 0:
        return "ready"
    label = READINESS_STATE_LABELS.get(index)
    return _readiness_slug(label) if label else f"not_ready_{raw}"


def _readiness_slug(label: str) -> str:
    """The translation key for a readiness label.

    THIS SENSOR USED TO RETURN THE ENGLISH LABEL ITSELF -- "Ready",
    "Off dock", "Not ready (68)". The translation files are keyed by
    slug (`ready`, `off_dock`, `wheel_drop_both`), as Home Assistant
    requires: a key cannot contain spaces or capitals.

    So not one of the 73 translations ever applied. They were written,
    reviewed and shipped in every language, and the sensor produced a
    value none of them could match. A German user read "Off dock" with
    "Nicht in Station" sitting unused in the file beside it.

    Slugifying the label rather than keeping a second table: all 73
    labels slugify onto existing keys, checked, so the tables cannot
    drift apart by having two of them.
    """
    import re  # noqa: PLC0415

    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


def recent_pause_reasons(entity: "IRobotEntity") -> list[int]:
    """The robot's own list of what stopped its last ten runs.

    `bbpause.pauses` is a rolling ten-entry history of abort reasons,
    and nothing read it. @utkjmitch's Y351020 carried
    `[1010, 1010, 46, 1010, 1010, 46, 46, 33, 33, 48]` -- four docking
    failures in ten runs -- while he experienced each as a one-off.

    TWO SHAPES. Some robots nest it (`bbpause.bbpause.pauses`), others
    do not (`bbpause.pauses`). Both appear in field captures from the
    same week, so both are read rather than one being called correct.

    Deliberately raw codes and no interpretation: nobody knows yet what
    counts as a lot. Four 1010s on a robot that spent a week at an
    unpowered dock is probably normal, and a threshold picked without
    field values would be a guess dressed as a warning.
    """
    raw = entity.vacuum_state.get("bbpause")
    if not isinstance(raw, dict):
        return []
    inner = raw.get("bbpause")
    if isinstance(inner, dict) and isinstance(inner.get("pauses"), list):
        nested = [v for v in inner["pauses"] if isinstance(v, int) and v >= 0]
    else:
        nested = []
    flat = raw.get("pauses")
    outer = (
        [v for v in flat if isinstance(v, int) and v >= 0]
        if isinstance(flat, list) else []
    )
    # The outer list is the longer one where both exist.
    return outer or nested


def _error_value(entity: "IRobotEntity") -> str | None:
    """Error label — suppressed when the robot is docked/idle after a mission.

    cleanMissionStatus.error persists across missions: the firmware does not
    reset it to 0 when the robot docks after a failure. Showing the stale error
    while the robot charges would be misleading, so we return None whenever
    cycle is "none" (no active or queued mission) and phase indicates rest.
    """
    status = entity.clean_mission_status
    error = status.get("error", 0)

    # No active mission and robot is resting — suppress stale error.
    if error_is_stale(status):
        return None

    # THE CLASSIC APP'S WORDS (4.5.0), in English: a state must not change
    # with the UI language. Ours only for 101-121 (const.py).
    state = getattr(entity, "vacuum_state", None) or {}
    label = error_label(
        error,
        prime=False,
        sku=state.get("sku"),
        clean_base=capabilities.of_state(state).has_clean_base,
        robot_name=getattr(getattr(entity, "_config_entry", None), "title", None),
    ) or (entity.vacuum.error_message or None)
    return label if label and label != "None" else None


def _error_help_attributes(entity: "IRobotEntity") -> dict[str, Any]:
    """iRobot's article for the error the state shows (4.5.0b4).

    Only while the state shows one: a stale error after docking has no
    state, so it has no link either. *Error – Last code* has carried the
    link since b2; this is the sensor people look at.
    """
    if _error_value(entity) is None:
        return {}
    code = entity.clean_mission_status.get("error", 0)
    if isinstance(code, bool) or not isinstance(code, int) or code <= 0:
        return {}
    url = help_url_for(
        getattr(getattr(entity, "_config_entry", None), "runtime_data", None),
        code,
        prime=False,
    )
    return {"help_url": url} if url else {}


def _readiness_attributes(entity: "IRobotEntity") -> dict[str, Any]:
    """What the Classic app says to a refusal to start (4.5.0b4).

    The state stays the slug, translated by Home Assistant. Beside it
    the app's own line and what to do, in Home Assistant's language,
    and iRobot's article for it. The labels this integration gives the
    states come from the firmware's names ("SM bus permanent failure");
    the app tells the user something they can act on ("Re-install the
    bin.").
    """
    raw = entity.clean_mission_status.get("notReady", 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return {}
    entry = getattr(entity, "_config_entry", None)
    hass = getattr(entity, "hass", None)
    text = not_ready_entry(
        raw,
        getattr(getattr(hass, "config", None), "language", None),
        sku=(getattr(entity, "vacuum_state", None) or {}).get("sku"),
        robot_name=getattr(entry, "title", None),
    )
    attrs: dict[str, Any] = {}
    if text:
        attrs.update(
            {
                "app_label": text.get("label", ""),
                "description": text.get("description", ""),
                "text_source": "classic_app",
            }
        )
    url = not_ready_help_url_for(getattr(entry, "runtime_data", None), raw)
    if url:
        attrs["help_url"] = url
    return attrs


#: How long a robot may go quiet before the status says so rather than
#: repeating its last phase.
#:
#: Deliberately far above the five minutes the MQTT watchdog uses. That
#: sensor answers "is the link healthy"; this answers "should you still
#: believe what this says", and a brief dropout must not rewrite the
#: status for anyone watching a mission.
_SILENCE_BEFORE_STATUS_SAYS_SO_SEC = 3600


def _phase_value(entity: "IRobotEntity") -> str:
    """Phase label with Idle, Stopped and silence detection."""
    # A ROBOT THAT STOPPED TALKING IS NOT STILL DOING THE LAST THING.
    #
    # @utkjmitch's Combo (Y3-series) went `stuck`, drained for six hours off its dock,
    # and stopped transmitting at 36% battery. Nine days later every
    # entity still read its final value -- the status said "Stuck" as if
    # it had just arrived, because the last value any entity receives
    # simply stays until a new one comes.
    #
    # The information existed: `RoombaMqttStale` had been on the whole
    # time. It just lived in a separate binary sensor, so knowing the
    # status was nine days old required already suspecting it.
    # getattr on the ENTITY too: this runs for every status read, and
    # not every caller carries a config entry -- a lighter test double
    # or a partially built entity must not raise out of a value
    # function.
    _entry = getattr(entity, "_config_entry", None)
    _data = getattr(_entry, "runtime_data", None)
    # The rule (last message, else setup time) lives on RoombaData now —
    # it had drifted into three different answers across three callers.
    _last = getattr(_data, "silence_reference_ts", 0.0) or 0.0
    if _last:
        _quiet = _time_mod.time() - _last
        if _quiet > _SILENCE_BEFORE_STATUS_SAYS_SO_SEC:
            return "no_contact"

    status = entity.clean_mission_status
    phase = status.get("phase", "")
    cycle = status.get("cycle", "")
    battery = entity.vacuum_state.get("batPct")
    # A BIN EMPTY SENT TO A DOCKED ROBOT (4.5.0): `cycle` stays `evac`
    # while `phase` alternates `charge` and `run` (@AlakazipLabs, an i3,
    # see callbacks._NON_CLEANING_CYCLES). Read as `run` it said
    # "Running" and fired the *Cleaning started* device trigger for a
    # robot that never left its dock.
    if cycle == "evac":
        return PHASE_LABELS["evac"]
    if phase == "charge" and battery == 100:
        return "idle"
    if cycle == "none" and phase == "stop":
        return "stopped"

    # CHARGING WITH A LIVE CYCLE IS NOT THE SAME AS CHARGING.
    #
    # A robot that returns to top up mid-run reports `charge` while its
    # cycle stays `clean`. Reported as plain "Charging" that is
    # indistinguishable from a finished mission, and an automation
    # reacting to it fires mid-clean.
    #
    # The distinction already existed as its own binary sensor
    # (`mid_mission_recharge`), which meant anyone wanting it had to
    # know to look for a second entity beside the one that says what
    # the robot is doing.
    if phase == "charge" and cycle not in ("", "none"):
        return "charging_mid_mission"

    return PHASE_LABELS.get(phase, "unknown")


def _mission_elapsed_value(entity: "IRobotEntity") -> float | None:
    """Elapsed mission time in minutes; None if no mission is in progress."""
    status = entity.clean_mission_status
    if not mission_in_progress(status):
        return None
    ts = status.get("mssnStrtTm")
    if not ts:
        return None
    try:
        elapsed = dt_util.now(datetime.timezone.utc) - datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
        return round(elapsed.total_seconds() / 60, 1)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _ts_or_none(ts: int | None) -> "datetime.datetime | None":
    """Convert Unix timestamp int to UTC datetime, or None."""
    if not ts or ts == 0:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _recharge_minutes_remaining(mission: dict[str, Any]) -> StateType:
    """Return remaining mid-mission recharge time in minutes.

    Both firmware families send rechrgTm (a Unix timestamp for when recharge
    ends).  We always prefer the timestamp because it self-decrements via
    dt_util.utcnow() — this is what the iRobot app displays.

      - lewis (i/s/j-series): rechrgM=0, rechrgTm set → compute from timestamp.
      - 980/900-series: rechrgM is a pre-computed static snapshot sent once at
        recharge start and never updated.  rechrgTm is also set and is correct.
        We prefer rechrgTm so the value decrements correctly during charging.

    Falls back to rechrgM only when rechrgTm is absent (very old firmware).
    Returns None when the robot is not mid-mission recharging.

    NOTE: Between MQTT pushes the value is recomputed from the stored timestamp
    by the 60-second periodic tick in RoombaSensor.async_added_to_hass().
    """
    recharge_ts: int = int(mission.get("rechrgTm", 0) or 0)
    if recharge_ts > 0:
        remaining = recharge_ts - int(dt_util.utcnow().timestamp())
        if remaining > 0:
            return max(1, round(remaining / 60))
        # rechrgTm is in the past — recharge finished but state not yet cleared.
        return None

    # Fallback: very old firmware only sets rechrgM (static, no timestamp).
    recharge_m: int = int(mission.get("rechrgM", 0) or 0)
    if recharge_m > 0:
        return recharge_m

    return None


def _expire_minutes_remaining(mission: dict[str, Any]) -> StateType:
    """Return remaining mission expiry time in minutes.

    Same timestamp-first logic as _recharge_minutes_remaining:
    Prefer expireTm (Unix timestamp) so the value self-decrements.
    Falls back to expireM (static snapshot) only when expireTm is absent.

    Returns None when expiry is not applicable.
    """
    expire_ts: int = int(mission.get("expireTm", 0) or 0)
    if expire_ts > 0:
        remaining = expire_ts - int(dt_util.utcnow().timestamp())
        if remaining > 0:
            return max(1, round(remaining / 60))
        return None

    # Fallback: old firmware without expireTm.
    expire_m: int = int(mission.get("expireM", 0) or 0)
    if expire_m > 0:
        return expire_m

    return None


# ── v1.9.0 L4 — Wear Intelligence helpers ────────────────────────────────────

def _consumable_wear_rate(entity: "IRobotEntity", role: str) -> float | None:
    """Consumable wear rate in bbrun hours/day since its last reset."""
    mission_store = entity._config_entry.runtime_data.mission_store
    maint = entity._config_entry.runtime_data.maintenance_store
    if mission_store is None or maint is None:
        return None
    current_hr = maint.hours(lifetime_hours({"bbrun": entity.run_stats}))
    reset_hr, reset_at = maint.reset_baseline_for_role(role)
    return mission_store.wear_rate_since_reset(reset_hr, reset_at, current_hr)


def _consumable_days_until_due(
    entity: "IRobotEntity", role: str
) -> int | None:
    """Estimate days until replacement from the shared role lifecycle."""
    rate = _consumable_wear_rate(entity, role)
    if rate is None or rate <= 0:
        return None
    maint = entity._config_entry.runtime_data.maintenance_store
    if maint is None:
        return None
    remaining_hr = maint.role_remaining_hours(
        role, lifetime_hours({"bbrun": entity.run_stats}), entity._config_entry.options
    )
    return int(remaining_hr / rate)


def _consumable_max_hours(
    entity: "IRobotEntity", role: str
) -> int | None:
    """Return cloud full life or the role's local learned/default life."""
    maint = entity._config_entry.runtime_data.maintenance_store
    if maint is None:
        return None
    full_life = maint.cloud_full_life_hours(role)
    if full_life is not None:
        return full_life
    interval, _source = maint.interval_hours(role, entity._config_entry.options)
    return round(interval)


def _filter_days_until_due(entity: "IRobotEntity") -> int | None:
    return _consumable_days_until_due(entity, "filter")


def _brush_days_until_due(entity: "IRobotEntity") -> int | None:
    return _consumable_days_until_due(entity, "main_brush")


def _mission_store_last_started_at(entity: "IRobotEntity") -> "datetime.datetime | None":
    """Return the started_at datetime of the most recent mission from MissionStore.

    Preferred over entity.last_mission (which reads mssnStrtTm from live MQTT)
    because 900-series firmware resets mssnStrtTm to 0 when the robot docks,
    making the live value permanently None outside of active missions.
    """
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    latest = store.latest()
    if latest is None:
        return None
    started_str = latest.started_at
    if not started_str:
        return None
    try:
        dt = dt_util.parse_datetime(started_str)
        if dt and dt.tzinfo is None:
            import datetime as _dt
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None

# ── v1.8.0 — L1 / L3 / L6 helper functions ──────────────────────────────────

def _last_mission_area_m2(entity: "IRobotEntity") -> StateType:
    """Square metres the last completed mission covered, or None.

    `area_cleaned_today` sums the day and resets at midnight, so it
    never shows what the last completed mission did (@zenyatta80). This
    is the counterpart to `last_mission_duration`, which reads the same
    record.

    None on a robot that reports no area: the 600-series never sends
    `sqft`, and a 0 there means "no data" rather than a mission that
    covered nothing, which is why the record stores None for it.
    """
    def _area(store: MissionStore) -> float | None:
        record = store.latest()
        if not record:
            return None
        sqft = record.area_sqft
        if not sqft:
            return None
        return round(float(sqft) * SQFT_TO_M2, 1)

    return _mission_store_value(entity, _area)


def _mission_store_value(
    entity: "IRobotEntity", fn: Callable[[MissionStore], Any],
) -> StateType:
    """Safely access MissionStore — returns None if unavailable."""
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    try:
        return cast('str | int | float | None', fn(store))
    except Exception:  # noqa: BLE001
        return None


def _completion_rate_30d(store: MissionStore) -> StateType:
    records = store.query(30)
    if not records:
        return None
    # Per MISSIONSTORE_FIELD_REGISTRY: completed = "completed" OR "stuck_and_resumed"
    completed = sum(
        1 for r in records
        if r.result in ("completed", "stuck_and_resumed")
    )
    return round(completed / len(records) * 100, 1)


def _last_mission_team_id(store: MissionStore) -> StateType:
    """v3.2.0 TEAM-INDICATOR — team_id of the most recent mission, if any.

    None for the vast majority of missions (ordinary single-robot runs).
    Purely informational — confirms whether the last mission was part of
    an Imprint Link team clean, with no new control path.
    """
    latest = store.latest()
    if latest is None:
        return None
    return cast('str | int | float | None', latest.team_id)


def _area_cleaned_today(store: MissionStore) -> StateType:
    today = dt_util.now().date()
    # EVERY RUN THAT REPORTS AN AREA, however it ended. Counting completed
    # runs only left the day at 0.0 after a run that stopped short of its
    # plan or got stuck halfway (@jdapaetz2's 405 Combo: three rooms,
    # 36 m², ended `inc`) -- the floor was cleaned all the same.
    records = store.query(1)
    areas = []
    for r in records:
        if r.area_sqft is None:
            continue
        dt = dt_util.parse_datetime(r.started_at or "")
        if dt is not None and dt_util.as_local(dt).date() == today:
            areas.append(r.area_sqft)
    # Convert sqft -> m² (consistent with all other area sensors)
    return round(sum(areas) * SQFT_TO_M2, 1) if areas else 0.0


def _last_error_code_value(entity: "IRobotEntity") -> StateType:
    """Live MQTT error code takes priority over persisted value."""
    live = (entity.vacuum_state.get("cleanMissionStatus") or {}).get("error", 0)
    if live:
        return cast('str | int | float | None', live)
    stored = entity._config_entry.runtime_data.last_error_code
    if stored is not None:
        return stored
    return None  # sensor shows Unknown until first error is recorded


def _last_error_at_value(entity: "IRobotEntity") -> StateType | datetime.datetime:
    at_str = entity._config_entry.runtime_data.last_error_at
    if not at_str:
        return None
    return dt_util.parse_datetime(at_str)


#: Errors that happen at the dock, not in a room: roombapy's 18,
#: "Docking issue". A stuck mission with one of them names no room.
_DOCK_ERROR_CODES: frozenset[int] = frozenset({18})


def _problem_zone_value(entity: "IRobotEntity") -> StateType:
    """The room the robot got stuck in most often in 30 days, or None.

    A STUCK RECORD DOES NOT SAY WHERE (4.5.3, @albertompinto). Its
    `zones` are the rooms the mission was SENT to. Counting all of them
    named "Cozinha" on a j9+ that had never got stuck there: one of four
    stuck missions had zones at all, three of them, each counted once,
    and the first of the tie won. So a mission counts only when
    - it was sent to exactly one room, so that room is where it was;
    - its error is not a docking one (_DOCK_ERROR_CODES), which happens
      at the dock whatever room it was sent to;
    and a room is named only when it leads with at least two missions,
    not on a tie. `phase_at_error` is no help: it is the phase when the
    record is written, at the end of the mission, not when it stuck.
    """
    store = entity._config_entry.runtime_data.mission_store
    if not store:
        return None
    stuck_records = store.query(30, result=store.STUCK_RESULTS)
    if not stuck_records:
        return None
    zone_counts: Counter[str] = Counter()
    for r in stuck_records:
        zones = [z for z in (r.zones or []) if z]
        if len(zones) != 1 or r.error_code in _DOCK_ERROR_CODES:
            continue
        zone_counts[zones[0]] += 1
    ranked = zone_counts.most_common(2)
    if not ranked or ranked[0][1] < 2:
        return None
    if len(ranked) == 2 and ranked[1][1] == ranked[0][1]:
        return None
    return ranked[0][0]


def _presence_opportunities(entity: "IRobotEntity", days: int) -> int | None:
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    windows = store.presence_windows(days)
    if not windows:
        return None
    recent = store.query(30, result="completed")
    avg_duration = (
        sum(r.duration_min or 0 for r in recent) / len(recent)
        if recent else 45
    )
    return sum(1 for w in windows if w.duration_min >= avg_duration)


def _presence_utilisation(entity: "IRobotEntity", days: int) -> StateType:
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    windows = store.presence_windows(days)
    if not windows:
        return None
    opportunities = _presence_opportunities(entity, days) or 0
    if opportunities == 0:
        return 0.0
    recent = store.query(30, result="completed")
    avg_duration = (
        sum(r.duration_min or 0 for r in recent) / len(recent)
        if recent else 45
    )
    used = sum(
        1 for w in windows
        if w.duration_min >= avg_duration and w.resulted_in_clean
    )
    return round(min(used / opportunities * 100, 100.0), 1)


def _next_likely_clean_window(entity: "IRobotEntity") -> StateType | datetime.datetime:
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    windows = store.presence_windows(14)
    if len(windows) < 3:
        return None
    # `Counter[int]`, because hours go in -- same mistake as
    # grid_store's slot counter: a wrong key type that only shows up
    # when something reads the value back out.
    hour_counts: Counter[int] = Counter()
    for w in windows:
        # WHEN THE NEXT CLEAN BEGAN, IN LOCAL TIME (#341). The stored
        # times are UTC, and the hour was put on a local clock as it was:
        # a robot cleaning at 11:00 in Los Angeles was expected at 19:00.
        # And a window starts when the clean before it ends, which is the
        # next hour already for a clean that runs past the full hour.
        hour_counts[dt_util.as_local(w.ended_at).hour] += 1
    most_common_hour = hour_counts.most_common(1)[0][0]
    candidate = dt_util.now().replace(
        hour=int(most_common_hour), minute=0, second=0, microsecond=0
    )
    if candidate <= dt_util.now():
        candidate = candidate + datetime.timedelta(days=1)
    return candidate





# ── F1 — WiFi floor / stability (also used by RoombaWifiHealthSensor) ──────────

def _parse_netinfo_addr(addr: object) -> str | None:
    """Parse netinfo.addr to a dotted-decimal IP string.

    NETINFO-FMT (v2.8.0) — netinfo.addr has two formats across firmware families:
      - i/s/j-series (lewis/soho): dotted string, e.g. "192.0.2.5" → return as-is.
      - 9-series (980/900): uint32 big-endian, e.g. 3221225985 → "192.0.2.1".

    Returns None for missing or unparsable values.
    """
    if addr is None:
        return None
    if isinstance(addr, str):
        return addr if addr else None
    if isinstance(addr, (int, float)) and not isinstance(addr, bool):
        import socket
        import struct
        try:
            return socket.inet_ntoa(struct.pack(">I", int(addr)))
        except (struct.error, OSError, OverflowError, ValueError):
            return None
    return None


#: wlBars IS ORDERED STRONGEST FIRST (4.5.3, @albertompinto). Index i
#: holds the share of the mission spent at 4 - i Wi-Fi bars: index 0 is
#: four bars, index 4 none. It was read the other way round since
#: v2.2.0, so a robot at -50 dBm showed 3.5 % Wi-Fi health. Two sources
#: agree on the order: the cloud's own `startEndWlBars` next to it (bars
#: at start and end: 4/4 beside [100, 0, 0, 0, 0], 3/3 beside
#: [0, 100, 0, 0, 0], 1/1 beside [0, 0, 0, 100, 0], in the captured
#: histories), and a j9+ whose 345 000 RSSI readings average -54 dBm
#: while 80-100 % of every mission sits in index 0.
WL_BARS_MAX = 4


def _wl_bars_of(index: int) -> int:
    """Wi-Fi bars (0 = none, 4 = full) for a wlBars index."""
    return WL_BARS_MAX - index


def _raw_wifi_floor(records: list[dict[str, Any]]) -> StateType:
    """Return the fewest Wi-Fi bars (0-4) seen in the most recent mission.

    F1 -- wlBars is a 5-element histogram, NOT a time-series, ordered
    strongest first (see WL_BARS_MAX). Floor = the highest index with a
    share in it, as bars: 0 = no bars, 4 = full (4.5.3; it returned the
    lowest index before, which was the STRONGEST signal seen).

    Amendment 8d: corrects the previous min(bars) implementation which
    returned the minimum bucket count, not the weakest signal bucket.

    v2.9.0 — this is a worst-case/dead-zone diagnostic (did the signal ever
    dip into the weakest bucket at all), deliberately distinct from average
    quality. Still useful on its own (RoombaWifiHealthSensor exposes it as
    the weakest_bucket_observed attribute), but must not be used as a
    PERCENTAGE "quality" state — a single brief dip into bucket 0 during an
    otherwise excellent connection would make WLAN-Qualität read "0%" even
    though the WiFi is fine. See _raw_wifi_quality_pct for the actual
    quality-percentage metric.
    """
    for r in records:
        bars = r.get("wlBars")
        if isinstance(bars, list) and len(bars) == 5 and any(bars):
            weakest = max(i for i, count in enumerate(bars) if count > 0)
            return _wl_bars_of(weakest)     # 0 = no bars, 4 = full
    return None


def _raw_wifi_quality_pct(records: list[dict[str, Any]]) -> StateType:
    """Return average WiFi signal quality (%) across the API window.

    v2.9.0 — replaces _raw_wifi_floor as RoombaWifiHealthSensor's primary
    state. _raw_wifi_floor returns a raw 0-4 bucket index from a SINGLE
    record (the first one found with valid data) — yet the entity declares
    PERCENTAGE as its unit and its docstring claimed "% of missions with
    acceptable floor signal". Neither matched the implementation: a "0"
    bucket-index value displayed as "0%" reads as "WiFi is unusable" when
    it may just mean one brief dip during an otherwise good connection.

    F1 -- wlBars is a 5-element histogram, ordered strongest first (see
    WL_BARS_MAX). For each mission record, compute the weighted mean
    number of bars, then average those per-mission means across all
    available records and scale the 0.0-4.0 result to 0-100 %. 4.5.3:
    the index was taken as the bars before, which turned 96 % into 3.5 %.
    """
    means: list[float] = []
    for r in records:
        bars = r.get("wlBars")
        if not isinstance(bars, list) or len(bars) != 5:
            continue
        total = sum(bars)
        if total == 0:
            continue
        means.append(sum(_wl_bars_of(i) * b for i, b in enumerate(bars)) / total)
    if not means:
        return None
    return round((sum(means) / len(means)) / WL_BARS_MAX * 100, 1)


def _health_band(score: int) -> str:
    """v2.9.0 EVENT-BUS — classify a score into one of three bands.

    Used only for health_change event band-crossing detection, not for the
    Repair Issue (which uses its own sustained-duration check against
    INTEGRATION_HEALTH_LOW_THRESHOLD directly). Band-crossing rather than
    raw score delta avoids firing an event on every minor score wobble.
    """
    if score >= INTEGRATION_HEALTH_GOOD_THRESHOLD:
        return "healthy"
    if score >= INTEGRATION_HEALTH_LOW_THRESHOLD:
        return "degraded"
    return "critical"


def _parse_end(value: Any) -> datetime.datetime | None:
    """An ISO end time, or None."""
    if not value:
        return None
    try:
        return dt_util.parse_datetime(str(value))
    except (TypeError, ValueError):
        return None


def _first_unreported_end(
    store: MissionStore | None, newest_archived_end: datetime.datetime | None
) -> datetime.datetime | None:
    """The end of the first mission the robot ran after the newest one the
    archive holds, allowing INTEGRATION_HEALTH_REPORT_GRACE_SEC; None when
    every mission the robot ran is in the archive.

    Only missions Home Assistant saw: a record taken from the cloud
    (`source: cloud`) came from the archive's own source.
    """
    if store is None:
        return None
    first: datetime.datetime | None = None
    for record in store.records:
        if record.source == "cloud":
            continue
        end = _parse_end(record.ended_at)
        if end is None:
            continue
        if newest_archived_end is not None and end <= newest_archived_end + (
            datetime.timedelta(seconds=INTEGRATION_HEALTH_REPORT_GRACE_SEC)
        ):
            continue
        if first is None or end < first:
            first = end
    return first


def _compute_integration_health(hass: Any, entry: Any) -> tuple[int, dict[str, Any]]:
    """Return (score 0-100, breakdown) for the integration_health sensor.

    v2.9.0 (INTEG-HEALTH). Three signals, each independently testable:

    1. Active Repair Issues for this config entry — the strongest signal,
       since each one already represents a confirmed, specific problem
       (cloud_stale, mqtt_watchdog, error_recurrence, etc.). -20 per issue,
       capped at -60 so a handful of issues doesn't immediately floor the
       score to 0 — still useful as a relative health trend.

    2. MQTT message age — only penalised beyond
       INTEGRATION_HEALTH_MQTT_STALE_HOURS (24h), a much longer bar than
       MQTT_WATCHDOG_SECONDS (5 min, mission-specific). This catches "the
       local connection looks entirely dead", not routine idle-time quiet
       — most installs go hours between missions with no MQTT traffic at
       all, and that's completely normal.

    3. ARC1 (MissionArchive) sync — only evaluated when cloud is
       configured. A mission the robot ran (a record in the mission store)
       that still has no record in the archive after
       INTEGRATION_HEALTH_ARC1_STALE_HOURS (48h) says the cloud→archive
       sync is stuck, even if the coordinator's own refresh calls succeed
       (a DIFFERENT failure mode than CLOUD-STALE, which only checks the
       refresh call itself). `arc1_age_hours`, the age of the newest
       archived mission, stays in the breakdown for information; it also
       grows while the robot does not clean, so it is not penalised
       (#293).

    Two signals from the original plan were deliberately NOT implemented
    as separate items:
    - "Cloud age" — redundant with signal 1, since a stale cloud
      coordinator already raises the cloud_stale Repair Issue, which
      signal 1 already counts. A separate cloud-age penalty would
      double-count the same underlying condition.
    - "Last store save" — no generic "last saved" timestamp is tracked
      across all stores today; inventing one just for this score, without
      a real use case driving its precision, was judged not worth the
      new persisted state it would require.
    """
    score = 100
    breakdown: dict[str, Any] = {}

    registry = ir.async_get(hass)
    suffix = f"_{entry.entry_id}"
    active_issues = [
        e for (domain, issue_id), e in registry.issues.items()
        if domain == DOMAIN and issue_id.endswith(suffix) and e.active
    ]
    issue_count = len(active_issues)
    score -= min(60, issue_count * 20)
    breakdown["active_issues"] = issue_count

    data = entry.runtime_data
    # Same reference as the phase-confidence check above: a robot that
    # was already silent before a restart never gets a message timestamp,
    # so this skipped the deduction entirely for exactly the robots it
    # was meant to catch.
    last_mqtt_ts = getattr(data, "silence_reference_ts", 0.0) or 0.0
    mqtt_age_hours: float | None = None
    if last_mqtt_ts > 0:
        mqtt_age_hours = (_time_mod.time() - last_mqtt_ts) / 3600
        if mqtt_age_hours > INTEGRATION_HEALTH_MQTT_STALE_HOURS:
            score -= 20
    breakdown["mqtt_age_hours"] = (
        round(mqtt_age_hours, 1) if mqtt_age_hours is not None else None
    )

    archive = getattr(data, "mission_archive", None)
    cloud = getattr(data, "cloud_coordinator", None)
    arc1_age_hours: float | None = None
    unreported_hours: float | None = None
    if archive is not None and cloud is not None:
        newest_end = None
        if archive.record_count > 0:
            newest_end = _parse_end(
                archive.all_derived_oldest_first()[-1].get("end_ts")
            )
        if newest_end is not None:
            arc1_age_hours = (
                dt_util.utcnow() - newest_end
            ).total_seconds() / 3600
        # THE ROBOT RESTING IS NOT A STUCK SYNC (#293). The age of the
        # newest archived mission alone also grows while the robot does not
        # clean; a 980 that rested for 17 days read "Cloud connection has
        # been stuck for 415h, check your credentials" with the login
        # working. What says the sync is stuck is a mission the robot ran
        # that the archive still has no record of.
        first_unreported = _first_unreported_end(
            getattr(data, "mission_store", None), newest_end
        )
        if first_unreported is not None:
            unreported_hours = (
                dt_util.utcnow() - first_unreported
            ).total_seconds() / 3600
            if unreported_hours > INTEGRATION_HEALTH_ARC1_STALE_HOURS:
                score -= 20
    breakdown["arc1_age_hours"] = (
        round(arc1_age_hours, 1) if arc1_age_hours is not None else None
    )
    breakdown["unreported_mission_hours"] = (
        round(unreported_hours, 1) if unreported_hours is not None else None
    )

    score = max(0, score)
    breakdown["score"] = score
    return score, breakdown


# ── v3.1.0 PLAIN-STATUS ──────────────────────────────────────────────────────
# Plain-language status_text/recommendation derived from the existing
# breakdown dicts of integration_health and robot_health_score — no new
# computation, just a human-readable translation layer. Mirrors the
# established hass.config.language pattern from device_tracker.py since
# extra_state_attributes values are not covered by the strings.json/
# translations/*.json mechanism (that only translates entity names and
# config-flow text, not runtime attribute values).

_PLAIN_LANG_TABLE = ("en", "de", "fr", "it", "es", "nl", "pt")


def _plain_lang(hass: Any) -> str:
    lang = (hass.config.language or "en")[:2]
    return lang if lang in _PLAIN_LANG_TABLE else "en"


_INTEG_HEALTH_HEALTHY: dict[str, str] = {
    "en": "Everything is fine",
    "de": "Alles in Ordnung",
    "fr": "Tout va bien",
    "it": "Tutto a posto",
    "es": "Todo está bien",
    "nl": "Alles in orde",
    "pt": "Está tudo bem",
}

_INTEG_HEALTH_ACTIVE_ISSUES: dict[str, str] = {
    "en": "{n} active issue(s) detected",
    "de": "{n} aktive Probleme erkannt",
    "fr": "{n} problème(s) actif(s) détecté(s)",
    "it": "{n} problema/i attivo/i rilevato/i",
    "es": "{n} problema(s) activo(s) detectado(s)",
    "nl": "{n} actief(ve) probleem/problemen gedetecteerd",
    "pt": "{n} problema(s) ativo(s) detetado(s)",
}

_INTEG_HEALTH_ACTIVE_ISSUES_REC: dict[str, str] = {
    "en": "See details under Settings → Repairs",
    "de": "Details unter Einstellungen → Reparaturen",
    "fr": "Voir les détails dans Paramètres → Réparations",
    "it": "Vedi dettagli in Impostazioni → Riparazioni",
    "es": "Ver detalles en Ajustes → Reparaciones",
    "nl": "Bekijk details onder Instellingen → Reparaties",
    "pt": "Veja os detalhes em Definições → Reparações",
}

_INTEG_HEALTH_MQTT_STALE: dict[str, str] = {
    "en": "Local connection looks dead — is the robot on WiFi?",
    "de": "Lokale Verbindung wirkt tot — Roboter im WLAN?",
    "fr": "La connexion locale semble morte — le robot est-il sur le WiFi ?",
    "it": "La connessione locale sembra inattiva — il robot è sul WiFi?",
    "es": "La conexión local parece muerta — ¿está el robot en WiFi?",
    "nl": "Lokale verbinding lijkt dood — zit de robot op WiFi?",
    "pt": "A ligação local parece inativa — o robô está ligado ao Wi-Fi?",
}

_INTEG_HEALTH_MQTT_STALE_REC: dict[str, str] = {
    "en": "Check the robot's WiFi connection",
    "de": "Roboter-WLAN-Verbindung prüfen",
    "fr": "Vérifiez la connexion WiFi du robot",
    "it": "Controlla la connessione WiFi del robot",
    "es": "Revisa la conexión WiFi del robot",
    "nl": "Controleer de WiFi-verbinding van de robot",
    "pt": "Verifique a ligação Wi-Fi do robô",
}

_INTEG_HEALTH_ARC1_STALE: dict[str, str] = {
    "en": "iRobot has not sent the record of a mission that ended {n}h ago",
    "de": "iRobot hat den Bericht einer vor {n} h beendeten Mission nicht geliefert",
    "fr": "iRobot n'a pas transmis le rapport d'une mission terminée il y a {n} h",
    "it": "iRobot non ha inviato il resoconto di una missione terminata {n} h fa",
    "es": "iRobot no ha enviado el registro de una misión que terminó hace {n} h",
    "nl": "iRobot heeft het verslag van een missie die {n} u geleden eindigde niet geleverd",
    "pt": "A iRobot não enviou o registo de uma missão que terminou há {n} h",
}

# Not the credentials (#293): a login that fails starts Home Assistant's
# own re-authentication (ConfigEntryAuthFailed in the cloud coordinator).
_INTEG_HEALTH_ARC1_STALE_REC: dict[str, str] = {
    "en": "Check whether the iRobot app lists this mission",
    "de": "Prüfen, ob die iRobot-App diese Mission anzeigt",
    "fr": "Vérifiez si l'app iRobot affiche cette mission",
    "it": "Controlla se l'app iRobot mostra questa missione",
    "es": "Comprueba si la app de iRobot muestra esta misión",
    "nl": "Controleer of de iRobot-app deze missie toont",
    "pt": "Verifique se a app iRobot mostra esta missão",
}


def _integration_health_plain_status(
    hass: Any, breakdown: dict[str, Any]
) -> tuple[str, str | None]:
    """v3.1.0 PLAIN-STATUS — derive (status_text, recommendation) from the
    integration_health breakdown. Priority mirrors the score's own
    weighting: active_issues (strongest signal) > mqtt_age > unreported mission.
    Only one condition is surfaced even if several apply — the strongest
    signal is the most actionable one.
    """
    lang = _plain_lang(hass)
    issue_count = breakdown.get("active_issues", 0)
    mqtt_age = breakdown.get("mqtt_age_hours")
    unreported = breakdown.get("unreported_mission_hours")

    if issue_count:
        text = _INTEG_HEALTH_ACTIVE_ISSUES[lang].format(n=issue_count)
        rec = _INTEG_HEALTH_ACTIVE_ISSUES_REC[lang]
        return text, rec

    if mqtt_age is not None and mqtt_age > INTEGRATION_HEALTH_MQTT_STALE_HOURS:
        return _INTEG_HEALTH_MQTT_STALE[lang], _INTEG_HEALTH_MQTT_STALE_REC[lang]

    if unreported is not None and unreported > INTEGRATION_HEALTH_ARC1_STALE_HOURS:
        text = _INTEG_HEALTH_ARC1_STALE[lang].format(n=round(unreported))
        rec = _INTEG_HEALTH_ARC1_STALE_REC[lang]
        return text, rec

    return _INTEG_HEALTH_HEALTHY[lang], None


_ROBOT_HEALTH_GOOD: dict[str, str] = {
    "en": "Robot is in good condition",
    "de": "Roboter ist in gutem Zustand",
    "fr": "Le robot est en bon état",
    "it": "Il robot è in buone condizioni",
    "es": "El robot está en buen estado",
    "nl": "Robot is in goede staat",
    "pt": "O robô está em bom estado",
}

_ROBOT_HEALTH_SIGNAL_TEXT: dict[str, dict[str, str]] = {
    "battery_retention": {
        "en": "Battery capacity is declining",
        "de": "Akkuleistung lässt nach",
        "fr": "La capacité de la batterie diminue",
        "it": "La capacità della batteria sta diminuendo",
        "es": "La capacidad de la batería está disminuyendo",
        "nl": "Batterijcapaciteit neemt af",
        "pt": "A capacidade da bateria está a diminuir",
    },
    "nav_efficiency": {
        "en": "Navigation performance is below normal",
        "de": "Navigationsleistung unter Normal",
        "fr": "Les performances de navigation sont inférieures à la normale",
        "it": "Le prestazioni di navigazione sono sotto la norma",
        "es": "El rendimiento de navegación está por debajo de lo normal",
        "nl": "Navigatieprestaties onder normaal",
        "pt": "O desempenho de navegação está abaixo do normal",
    },
    "cleaning_speed_trend": {
        "en": "Cleaning time is trending up",
        "de": "Reinigungsdauer steigt",
        "fr": "Le temps de nettoyage augmente",
        "it": "Il tempo di pulizia è in aumento",
        "es": "El tiempo de limpieza está aumentando",
        "nl": "Schoonmaaktijd neemt toe",
        "pt": "O tempo de limpeza está a aumentar",
    },
    "anomaly_rate": {
        "en": "Frequent unusual missions",
        "de": "Häufige ungewöhnliche Missionen",
        "fr": "Missions inhabituelles fréquentes",
        "it": "Missioni insolite frequenti",
        "es": "Misiones inusuales frecuentes",
        "nl": "Vaak ongebruikelijke missies",
        "pt": "Missões invulgares frequentes",
    },
    "stuck_rate": {
        "en": "Robot is getting stuck more often",
        "de": "Roboter bleibt häufiger stecken",
        "fr": "Le robot reste coincé plus souvent",
        "it": "Il robot si blocca più spesso",
        "es": "El robot se atasca con más frecuencia",
        "nl": "Robot blijft vaker vastzitten",
        "pt": "O robô fica preso com mais frequência",
    },
}

_ROBOT_HEALTH_SIGNAL_REC: dict[str, dict[str, str]] = {
    "battery_retention": {
        "en": "Consider replacing the battery",
        "de": "Akkuwechsel in Erwägung ziehen",
        "fr": "Envisagez de remplacer la batterie",
        "it": "Valuta la sostituzione della batteria",
        "es": "Considera reemplazar la batería",
        "nl": "Overweeg de batterij te vervangen",
        "pt": "Considere substituir a bateria",
    },
    "nav_efficiency": {
        "en": "Retrain the Smart Map",
        "de": "Smart Map neu trainieren",
        "fr": "Réentraînez la Smart Map",
        "it": "Riaddestra la Smart Map",
        "es": "Vuelve a entrenar el Smart Map",
        "nl": "Train de Smart Map opnieuw",
        "pt": "Volte a mapear a casa (Smart Map)",
    },
    "cleaning_speed_trend": {
        "en": "Check the brushes and filter",
        "de": "Bürsten und Filter prüfen",
        "fr": "Vérifiez les brosses et le filtre",
        "it": "Controlla le spazzole e il filtro",
        "es": "Revisa los cepillos y el filtro",
        "nl": "Controleer de borstels en het filter",
        "pt": "Verifique as escovas e o filtro",
    },
    "anomaly_rate": {
        "en": "Review recent missions in the history",
        "de": "Letzte Missionen in der Historie prüfen",
        "fr": "Consultez les missions récentes dans l'historique",
        "it": "Controlla le missioni recenti nella cronologia",
        "es": "Revisa las misiones recientes en el historial",
        "nl": "Bekijk recente missies in de geschiedenis",
        "pt": "Reveja as missões recentes no histórico",
    },
    "stuck_rate": {
        "en": "Check for obstacles in the cleaning area",
        "de": "Hindernisse im Reinigungsbereich prüfen",
        "fr": "Vérifiez les obstacles dans la zone de nettoyage",
        "it": "Controlla gli ostacoli nell'area di pulizia",
        "es": "Revisa si hay obstáculos en el área de limpieza",
        "nl": "Controleer op obstakels in het schoonmaakgebied",
        "pt": "Verifique se há obstáculos na área de limpeza",
    },
}


def _robot_health_plain_status(
    hass: Any, breakdown: dict[str, Any]
) -> tuple[str, str | None]:
    """v3.1.0 PLAIN-STATUS — derive (status_text, recommendation) from the
    robot_health_score breakdown's weakest_signal field.
    """
    lang = _plain_lang(hass)
    weakest = breakdown.get("weakest_signal")
    if weakest is None or weakest not in _ROBOT_HEALTH_SIGNAL_TEXT:
        return _ROBOT_HEALTH_GOOD[lang], None
    text = _ROBOT_HEALTH_SIGNAL_TEXT[weakest][lang]
    rec = _ROBOT_HEALTH_SIGNAL_REC[weakest][lang]
    return text, rec


def _raw_wifi_stability(records: list[dict[str, Any]]) -> StateType:
    """Return mean weighted standard deviation of WiFi signal across the API window.

    F1 -- wlBars is a 5-element histogram (index = signal bucket, value = count).
    Computes weighted mean bucket index and its weighted stdev per mission,
    in bars: the spread does not depend on which end is strongest. NOT a
    percentage, whatever the attribute it fills is called.
    High stdev = readings spread across multiple signal buckets (unstable).
    Low stdev = readings concentrated in one bucket (stable).
    Requires at least 3 records with valid WiFi data.

    Amendment 8d: corrects the previous stdev(bars) which measured variance
    of bucket counts, not variance of signal strength.
    """
    stdevs = []
    for r in records:
        bars = r.get("wlBars")
        if not isinstance(bars, list) or len(bars) != 5:
            continue
        total = sum(bars)
        if total == 0:
            continue
        weights = [b / total for b in bars]
        mean = sum(i * w for i, w in enumerate(weights))
        variance = sum(w * (i - mean) ** 2 for i, w in enumerate(weights))
        stdevs.append(variance ** 0.5)
    if len(stdevs) < 3:
        return None
    return cast('str | int | float | None', round(sum(stdevs) / len(stdevs), 2))


# ── F2 — Mop clean mode (RoombaSensor value function) ────────────────────────

def _mop_clean_mode(entity: "IRobotEntity") -> StateType:
    """Return current mop clean mode derived from padWetness.

    F2 -- exposes the readable pad wetness as a named mode enum.
    Level 1 = Dry; levels 2-3 = Wet.

    v3.1.0 MOP-SENSOR-SLUG-FIX: values are lowercase slugs (hassfest
    requires [a-z0-9-_]+ on select/sensor-enum translation_key state keys).
    Was "Dry"/"Wet"/"Unknown" (Capital-Case) before this change.
    """
    level = entity.vacuum_state.get("padWetness", {})
    if isinstance(level, dict):
        level = level.get("disposable") or level.get("reusable")
    if level is None:
        return "unknown"
    try:
        level = int(level)
    except (TypeError, ValueError):
        return "unknown"
    if level == 1:
        return "dry"
    if level in (2, 3):
        return "wet"
    return "unknown"


# ── F3 — Mop tank status (RoombaSensor value function) ───────────────────────

def _mop_tank_status(entity: "IRobotEntity") -> StateType:
    """Return consolidated mop tank status enum from mopReady sub-fields.

    F3 -- priority: tank missing > lid open > fill needed > ready.
    Replaces four separate binary sensors with one actionable status.
    Returns "unknown" when mopReady key is absent entirely.

    v3.1.0 MOP-SENSOR-SLUG-FIX: values are lowercase underscore slugs
    (hassfest [a-z0-9-_]+ requirement). Was "Ready"/"Fill Tank"/"Lid Open"/
    "Tank Missing"/"Unknown" (Capital-Case, some with spaces) before this
    change — spaces are not valid in translation_key state keys at all.
    """
    state = entity.vacuum_state
    if "mopReady" not in state:
        return "unknown"
    ready = state["mopReady"]
    if not isinstance(ready, dict):
        return "unknown"
    if not ready.get("tankPresent", True):
        return "tank_missing"
    if not ready.get("lidClosed", True):
        return "lid_open"
    if ready.get("fillRequired", False):
        return "fill_tank"
    return "ready"


# ── F3b — Mop behavior / ARS (RoombaSensor value function) ───────────────────

# v3.1.0 MOP-SENSOR-SLUG-FIX: lowercase underscore slugs (hassfest
# [a-z0-9-_]+ requirement). Was {15: "No Mop", 25: "Extended", ...}
# (Capital-Case, some with spaces) before this change.
_MOD_RANKS: dict[int, str] = {
    15: "no_mop",
    25: "extended",
    67: "standard",
    85: "deep",
}


def _mop_behavior(entity: "IRobotEntity") -> StateType:
    """Return Braava m6 Auto Replenishment System behavior mode.

    F3b -- derives behavior from rankOverlap when present; falls back to
    padDirtyPause / padDryAllowed / padWashAllowed flag combination.
    Absent for all vacuum robots.

    v3.1.0 MOP-SENSOR-SLUG-FIX: lowercase underscore slugs (hassfest
    [a-z0-9-_]+ requirement). Combination modes (e.g. "dirty_pause_dry")
    join with "_" instead of the old " + " separator — both the separator
    character (space) and the individual mode names were invalid as
    translation_key state keys. The full set of valid combinations is
    listed explicitly in the sensor descriptor's `options` (RoombaSensorDescription
    in SENSORS) — any combination this function can produce must have a
    matching entry there and in strings.json/translations, kept in sync
    manually since this is a small, fixed combinatorial set (2^2 = 4 dirty_pause ×
    {dry, wash} combinations plus the single-flag and rankOverlap cases).
    """
    state = entity.vacuum_state
    rank = state.get("rankOverlap")
    if rank is not None:
        return _MOD_RANKS.get(rank, "unknown")

    dirty_pause  = state.get("padDirtyPause",  0) == 1
    dry_allowed  = state.get("padDryAllowed",  0) == 1
    wash_allowed = state.get("padWashAllowed", 0) == 1

    if not dry_allowed and not wash_allowed:
        return "unknown"

    modes = []
    if dirty_pause:
        modes.append("dirty_pause")
    if dry_allowed:
        modes.append("dry")
    if wash_allowed:
        modes.append("wash")
    return "_".join(modes) if modes else "unknown"



# ── F5d — Battery capacity retention ─────────────────────────────────────────

#: The charge at which the capacity baseline may be taken (4.4.1).
BASELINE_MIN_BATTERY_PCT = 95


def _battery_capacity_retention(entity: "IRobotEntity") -> StateType:
    """F5d — battery capacity as % of learned initial capacity.

    Denominator: store.baseline_estcap (first mAh observed at 95 % charge
    or more after install or a battery reset -- the reset clears it since
    4.4.1) so the sensor measures actual degradation of the installed
    battery — 100% = full health, <100% = degraded — independent of whether
    it is OEM or aftermarket.

    Falls back to profile.battery_mah (OEM nominal) only on first boot before
    the baseline is established, so the sensor has a value from day one.

    Also records the converted mAh value as the self-learning baseline so
    aftermarket detection can compare against profile.battery_mah × 1.15.

    Below 75% explains rising recharge fraction (F5c) without schedule changes.
    """
    store = entity._config_entry.runtime_data.maintenance_store
    profile = entity._config_entry.runtime_data.robot_profile
    if store is None or profile is None or profile.battery_mah == 0:
        return None
    capacity_mah = _estcap_to_mah(entity)
    if capacity_mah is None:
        return None
    # Record converted mAh (not raw BMS value) as self-learning baseline.
    # When the baseline is set for the first time, schedule a save so it
    # survives an HA restart (baseline is only set once — idempotent).
    #
    # ONLY FROM A CHARGED PACK (4.4.1, @azrael): his old pack's baseline
    # was 436 mAh, taken at a low charge, against ~2500 mAh his new pack
    # reports charged. The baseline is taken once, so it is taken where
    # the pack's estimate is settled: at BASELINE_MIN_BATTERY_PCT or more.
    battery_pct = entity.vacuum_state.get("batPct")
    charged = isinstance(battery_pct, (int, float)) and battery_pct >= BASELINE_MIN_BATTERY_PCT
    if charged and store.record_estcap_if_needed(capacity_mah):
        entity._config_entry.async_create_task(
            entity.hass,
            store.async_save(entity.hass, entity._config_entry.entry_id),
            name="roomba_plus_estcap_baseline_save",
        )
    # Use learned baseline when available; OEM nominal only as cold-start fallback
    denominator = store.baseline_estcap if store.baseline_estcap else float(profile.battery_mah)
    return round(capacity_mah / denominator * 100, 1)


# ── F5g — Estimated battery end-of-life ──────────────────────────────────────

_EOL_THRESHOLD = 65.0  # % — typical lithium end-of-life

# v3.1.0 L9-BATTERY — fallback values used only in the (abnormal) case where
# entity._config_entry.runtime_data.robot_profile_store is None. Mirrors
# RobotProfileStore's own _ESTCAP_FALLBACK_MIN_RATE / sanity cap constants
# (robot_profile_store.py) — kept as a separate copy rather than imported to
# avoid reaching into that module's private (underscore-prefixed) constants.
# Keep these two values in sync with their robot_profile_store.py counterparts.
_ESTCAP_FALLBACK_MIN_RATE = 0.01
_ESTCAP_REMAINING_CYCLES_SANITY_CAP = 10_000


def _battery_age_days(entity: "IRobotEntity") -> StateType:
    """Return battery age in days from batInfo.mDate (i/s-series only).

    mDate format: 'YYYY-M-D' (e.g. '2019-5-17' or '2022-10-24').
    Returns None when mDate is absent or unparseable.
    """
    bat_info = entity.vacuum_state.get("batInfo") or {}
    mdate_str = bat_info.get("mDate")
    if not mdate_str:
        return None
    try:
        from datetime import date
        parts = [int(p) for p in mdate_str.split("-")]
        manufacture_date = date(parts[0], parts[1], parts[2])
        return (dt_util.now().date() - manufacture_date).days
    except (ValueError, IndexError, TypeError):
        return None


def _estcap_to_mah(entity: "IRobotEntity") -> float | None:
    """Return the robot's current estimated capacity in mAh, applying the
    9-series BMS scale when the profile requires it.

    For i/s/j/e/6 series (scale=1.0): raw estCap == mAh directly.
    For 9-series old firmware: raw estCap is BMS-scaled.
      Li-ion (nLithChrg present and > 0): raw ÷ 3.73
      NiMH   (nNimhChrg present and > 0): raw ÷ 1.87
    Chemistry is detected at runtime via nNimhChrg / nLithChrg fields.

    Returns None when estCap is absent or zero.
    """
    raw = entity.battery_stats.get("estCap")
    if not raw:
        return None
    profile = entity._config_entry.runtime_data.robot_profile
    if profile is None or (profile.estcap_scale_liion == 1.0
                           and profile.estcap_scale_nimh == 1.0):
        return float(raw)
    # 9-series: detect current chemistry from cycle-count fields.
    # nNimhChrg and nLithChrg are lifetime counters — both may be > 0 when
    # the user has replaced the OEM Li-ion pack with an NiMH aftermarket battery.
    # In that case nLithChrg > 0 still reflects the OEM period.
    # Heuristic: if any NiMH cycles have been recorded, assume NiMH is current.
    # This is correct for the common cases:
    #   - OEM Li-ion only:           nLithChrg > 0, nNimhChrg = 0 → Li-ion ✓
    #   - NiMH only (or swapped):    nNimhChrg > 0                 → NiMH  ✓
    nimh_cycles = entity.battery_stats.get("nNimhChrg") or 0
    if nimh_cycles > 0:
        scale = profile.estcap_scale_nimh
    else:
        scale = profile.estcap_scale_liion   # default: OEM Li-ion
    return round(float(raw) / scale)  # mAh to nearest integer


def _total_energy_consumed_kwh(entity: "IRobotEntity") -> StateType:
    """F12e — total energy consumed in kWh (HA Energy dashboard eligible).

    Formula: actual_mAh × voltage × cycle_count / 1_000_000 → kWh
    For 9-series: raw estCap is divided by the BMS scale before use.
    Cycle count is also chemistry-aware: uses nNimhChrg when NiMH is detected
    (nNimhChrg > 0), nLithChrg otherwise — important when the user has replaced
    the OEM Li-ion pack with NiMH aftermarket (nLithChrg stays at the OEM count).

    Clamped to a persisted high-water mark: estCap/cycle-count can shift
    downward between polls, which would otherwise violate this sensor's
    declared TOTAL_INCREASING state_class. The mark is advanced (and saved)
    here whenever the raw value rises, not only at mission end.
    """
    actual_mah = _estcap_to_mah(entity)
    if actual_mah is None:
        return None

    # v2.9.0 — now shared with callbacks.py (DAILY-DIGEST) via
    # const.active_charge_cycles(); same chemistry-aware priority as before.
    cycles = active_charge_cycles(entity.battery_stats)

    if not cycles:
        return None
    profile = entity._config_entry.runtime_data.robot_profile
    voltage = profile.battery_voltage if profile is not None else 14.8
    raw_kwh = round(actual_mah * voltage * int(cycles) / 1_000_000, 3)

    rps = getattr(entity._config_entry.runtime_data, "robot_profile_store", None)
    if rps is None:
        return raw_kwh
    stored_floor = cast(float, rps.lifetime_energy_kwh_high_water)
    if raw_kwh <= stored_floor:
        return stored_floor
    # Cycle count and estCap also change while charging after a mission, so
    # the mission-end advance alone leaves a window where a later, lower
    # re-settled value is still above the stored floor. Advance and persist
    # the floor on every rise (about once per charge cycle).
    rps.update_energy_high_water(raw_kwh)
    hass = getattr(entity, "hass", None)
    if hass is not None:
        entity._config_entry.async_create_task(
            hass,
            rps.async_save(hass, entity._config_entry.entry_id),
            name="roomba_plus_energy_high_water_save",
        )
    return raw_kwh


def _estimated_battery_eol(entity: "IRobotEntity") -> StateType:
    """F5g — days remaining until battery capacity falls to EOL_THRESHOLD (65%).

    Linear extrapolation from current degradation rate:
      degradation_rate = (100 - current_pct) / current_cycles  (% per cycle)
      remaining_cycles = (current_pct - 65) / degradation_rate
      remaining_days   ≈ remaining_cycles (at 1 charge/day)

    v3.1.0 L9-BATTERY: the raw linear extrapolation above is unreliable when
    estCap is still oscillating within normal measurement noise rather than
    showing genuine degradation — field data (Thonno's i7+, 8 estCap readings
    over 70 missions on a near-new battery) showed exactly this: a tiny
    positive degradation_rate driven by noise alone projected to ~354 years
    remaining, which is technically a correct computation but useless and
    misleading as a user-facing number. RobotProfileStore now learns this
    robot's own estCap reading-to-reading noise floor and only trusts
    degradation_rate when it clearly exceeds that floor (see
    degradation_rate_is_significant()). A sanity cap on the final result
    catches anything that still slips through implausibly large.

    Returns 0 when capacity is already below threshold (replace now).
    Returns None when insufficient data, or when degradation_rate is not
    yet distinguishable from this robot's own measurement noise.
    """
    store = entity._config_entry.runtime_data.maintenance_store
    # Guard against both None and 0 — a corrupted or hand-edited persisted
    # store could hold baseline_estcap: 0, which `is None` would not catch and
    # which would raise ZeroDivisionError at the current_pct computation below.
    if store is None or not store.baseline_estcap:
        return None

    # Use converted mAh to match baseline_estcap units (set from _estcap_to_mah)
    capacity_mah = _estcap_to_mah(entity)
    cycles = (
        entity.battery_stats.get("nLithChrg")
        or entity.battery_stats.get("nNimhChrg")
        or entity.battery_stats.get("nAvail")
    )
    if capacity_mah is None or not cycles:
        return None

    current_pct = capacity_mah / store.baseline_estcap * 100
    if current_pct <= _EOL_THRESHOLD:
        return 0

    degradation_rate = (100.0 - current_pct) / max(int(cycles), 1)
    if degradation_rate <= 0:
        return None

    # v3.1.0 L9-BATTERY — self-calibration gate
    rps = getattr(entity._config_entry.runtime_data, "robot_profile_store", None)
    if rps is not None:
        if not rps.degradation_rate_is_significant(degradation_rate, int(cycles)):
            return None
        remaining_cycles = (current_pct - _EOL_THRESHOLD) / degradation_rate
        remaining_cycles = rps.cap_remaining_cycles(remaining_cycles)
        if remaining_cycles is None:
            return None
        return cast('str | int | float | None', max(0, round(remaining_cycles)))

    # No RobotProfileStore at all (shouldn't normally happen, but handled
    # defensively) — fall back to the same conservative absolute threshold
    # degradation_rate_is_significant() uses when its own noise baseline
    # isn't ready yet, just without the store-bound cap helper.
    if degradation_rate < _ESTCAP_FALLBACK_MIN_RATE:
        return None
    remaining_cycles = (current_pct - _EOL_THRESHOLD) / degradation_rate
    if remaining_cycles > _ESTCAP_REMAINING_CYCLES_SANITY_CAP:
        return None
    return max(0, round(remaining_cycles))
