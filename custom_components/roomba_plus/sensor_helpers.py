"""The functions behind the sensors, also used by other modules through `sensor.py`."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast
import datetime
import time as _time_mod

from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import capabilities, mission_statistics
from .const import (
    lifetime_hours,
    DOCKED_PHASES,
    DOCK_TASK_PHASES,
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
from .mission_record import FINISHED_RESULTS, MissionRecord
from .mission_rules import error_is_stale
from .entity import IRobotEntity, mission_in_progress
from .parts_catalog import help_url_for, not_ready_help_url_for
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry, RoombaData


def _not_ready_value(entity: "IRobotEntity") -> str:
    """What keeps the robot from starting. An unknown number stays a number.

    Why: docs/development/classic-robots.md#readiness-is-looked-up-never-calculated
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
    """Its translation key: the English name with underscores. All of them were checked."""
    import re  # noqa: PLC0415

    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


def recent_pause_reasons(entity: "IRobotEntity") -> list[int]:
    """What stopped the last ten missions, `bbpause.pauses`, on some robots one level deeper.

    The numbers as they are: how many are too many is not known.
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
    return outer or nested


def _error_value(entity: "IRobotEntity") -> str | None:
    """The error in words. None on a robot at rest, which still sends the last one."""
    status = entity.clean_mission_status
    error = status.get("error", 0)

    if error_is_stale(status):
        return None

    # In English: a state does not change with the language.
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
    """iRobot's article for the error, while the state shows one."""
    if _error_value(entity) is None:
        return {}
    code = entity.clean_mission_status.get("error", 0)
    if isinstance(code, bool) or not isinstance(code, int) or code <= 0:
        return {}
    url = help_url_for(
        loaded_data(getattr(entity, "_config_entry", None)),
        code,
        prime=False,
    )
    return {"help_url": url} if url else {}


def _readiness_attributes(entity: "IRobotEntity") -> dict[str, Any]:
    """The app's words for it and what to do, in Home Assistant's language, and iRobot's article."""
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
    url = not_ready_help_url_for(loaded_data(entry), raw)
    if url:
        attrs["help_url"] = url
    return attrs


#: Longer than for the connection sensor: a short gap in a mission changes nothing here.
_SILENCE_BEFORE_STATUS_SAYS_SO_SEC = 3600


def gone_silent(data: "RoombaData", phase: str) -> bool:
    """Whether the robot has been silent for an hour away from the dock.

    Why: docs/development/classic-robots.md#a-silent-robot-in-the-middle-of-a-run
    """
    since = data.silence_reference_ts
    return (
        phase not in DOCKED_PHASES | DOCK_TASK_PHASES
        and since > 0
        and _time_mod.time() - since > _SILENCE_BEFORE_STATUS_SAYS_SO_SEC
    )


def _phase_value(entity: "IRobotEntity") -> str:
    """What the robot does, also idle, stopped and silent."""
    data = loaded_data(getattr(entity, "_config_entry", None))
    status = entity.clean_mission_status
    phase = status.get("phase", "")
    cycle = status.get("cycle", "")
    battery = entity.vacuum_state.get("batPct")
    # Emptying the bin changes the phase to `run`, but the robot stands still.
    if cycle == "evac":
        return PHASE_LABELS["evac"]
    if data is not None and gone_silent(data, phase):
        return "no_contact"
    if phase == "charge" and battery == 100:
        return "idle"
    if cycle == "none" and phase == "stop":
        return "stopped"

    # In the middle of a mission: it will go on.
    if phase == "charge" and cycle not in ("", "none"):
        return "charging_mid_mission"

    return PHASE_LABELS.get(phase, "unknown")


def _mission_elapsed_value(entity: "IRobotEntity") -> float | None:
    """Minutes since the start of the mission, None without one."""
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
    """A Unix time in UTC, or None."""
    if not ts or ts == 0:
        return None
    try:
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _recharge_minutes_remaining(mission: dict[str, Any]) -> StateType:
    """Minutes until it goes on, None when it is not charging in a mission.

    From the point in time, `rechrgTm`. The minutes in `rechrgM` stand still on a 900 and are 0 on
    a lewis robot. Old firmware has only those.
    """
    recharge_ts: int = int(mission.get("rechrgTm", 0) or 0)
    if recharge_ts > 0:
        remaining = recharge_ts - int(dt_util.utcnow().timestamp())
        if remaining > 0:
            return max(1, round(remaining / 60))
        # Over, but the robot has not said so yet.
        return None

    recharge_m: int = int(mission.get("rechrgM", 0) or 0)
    if recharge_m > 0:
        return recharge_m

    return None


def _expire_minutes_remaining(mission: dict[str, Any]) -> StateType:
    """Minutes until a paused mission is given up, in the same way."""
    expire_ts: int = int(mission.get("expireTm", 0) or 0)
    if expire_ts > 0:
        remaining = expire_ts - int(dt_util.utcnow().timestamp())
        if remaining > 0:
            return max(1, round(remaining / 60))
        return None

    expire_m: int = int(mission.get("expireM", 0) or 0)
    if expire_m > 0:
        return expire_m

    return None


def _consumable_wear_rate(entity: "IRobotEntity", role: str) -> float | None:
    """Running hours per day since the last change."""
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
    """Days until the next change."""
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
    """The whole life of the part.

    Why: docs/development/maintenance.md#how-long-a-part-lasts
    """
    maint = entity._config_entry.runtime_data.maintenance_store
    if maint is None:
        return None
    full_life = maint.cloud_full_life_hours(role)
    if full_life is not None:
        return full_life
    interval, _source = maint.interval_hours(role, entity._config_entry.options)
    return round(interval)


def _mission_store_last_started_at(entity: "IRobotEntity") -> "datetime.datetime | None":
    """When the last stored mission began. A 900 sets its own to 0 in the dock."""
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


def _last_mission_area_m2(entity: "IRobotEntity") -> StateType:
    """The area of the last mission in m². None on a 600, which sends none."""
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
    """A figure of the mission store, None without one."""
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    try:
        return cast('str | int | float | None', fn(store))
    except Exception:  # noqa: BLE001
        return None


def _completion_rate_30d(store: MissionStore) -> StateType:
    return mission_statistics.completion_rate(store.query(30))


def _last_mission_team_id(store: MissionStore) -> StateType:
    """The team of the last mission. None unless two robots cleaned together."""
    latest = store.latest()
    if latest is None:
        return None
    return cast('str | int | float | None', latest.team_id)


def _area_cleaned_today(store: MissionStore) -> StateType:
    today = dt_util.now().date()
    # Every mission with an area, however it ended: the floor is clean.
    records = store.query(1)
    areas = []
    for r in records:
        if r.area_sqft is None:
            continue
        dt = dt_util.parse_datetime(r.started_at or "")
        if dt is not None and dt_util.as_local(dt).date() == today:
            areas.append(r.area_sqft)
    return round(sum(areas) * SQFT_TO_M2, 1) if areas else 0.0


def _last_error_code_value(entity: "IRobotEntity") -> StateType:
    """The last error, from the robot first, then from the missions."""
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


#: 18 is "docking issue": it happens at the dock.
_DOCK_ERROR_CODES: frozenset[int] = frozenset({18})


def _problem_zone_value(entity: "IRobotEntity") -> StateType:
    """The room it got stuck in most often in 30 days, at least twice and without a tie.

    A mission does not say where it got stuck, `zones` are the rooms it was sent to. So only
    missions to one room count, and no docking errors.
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


def _clean_minutes(store: MissionStore) -> float:
    """How long a clean takes, from the finished ones of the last 30 days."""
    minutes = [
        r.duration_min for r in store.query(30, result=FINISHED_RESULTS)
        if r.duration_min is not None
    ]
    return sum(minutes) / len(minutes) if minutes else 45


def _presence_opportunities(entity: "IRobotEntity", days: int) -> int | None:
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    windows = store.presence_windows(days)
    if not windows:
        return None
    needed = _clean_minutes(store)
    return sum(1 for w in windows if w.duration_min >= needed)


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
    needed = _clean_minutes(store)
    used = sum(
        1 for w in windows
        if w.duration_min >= needed and w.resulted_in_clean
    )
    return round(min(used / opportunities * 100, 100.0), 1)


def _next_likely_clean_window(entity: "IRobotEntity") -> StateType | datetime.datetime:
    store = entity._config_entry.runtime_data.mission_store
    if store is None:
        return None
    windows = store.presence_windows(14)
    if len(windows) < 3:
        return None
    hour_counts: Counter[int] = Counter()
    for w in windows:
        # The window ends when the next clean begins. Stored in UTC, asked for in local time.
        hour_counts[dt_util.as_local(w.ended_at).hour] += 1
    most_common_hour = hour_counts.most_common(1)[0][0]
    candidate = dt_util.now().replace(
        hour=int(most_common_hour), minute=0, second=0, microsecond=0
    )
    if candidate <= dt_util.now():
        candidate = candidate + datetime.timedelta(days=1)
    return candidate


def _parse_netinfo_addr(addr: object) -> str | None:
    """The address as text. A 900 sends it as a number."""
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


#: Why: docs/development/figures.md#wi-fi-the-first-number-is-the-strongest
WL_BARS_MAX = 4


def _wl_bars_of(index: int) -> int:
    """The bars, 0 to 4, of a place in `wlBars`."""
    return WL_BARS_MAX - index


def _raw_wifi_floor(records: list[MissionRecord]) -> StateType:
    """The fewest bars seen in the last mission, however briefly.

    Why: docs/development/figures.md#wi-fi-the-first-number-is-the-strongest
    """
    for r in records:
        bars = r.wifi_bars
        if isinstance(bars, list) and len(bars) == 5 and any(bars):
            weakest = max(i for i, count in enumerate(bars) if count > 0)
            return _wl_bars_of(weakest)     # 0 = no bars, 4 = full
    return None


def _raw_wifi_quality_pct(records: list[MissionRecord]) -> StateType:
    """The mean number of bars over all missions, in percent.

    Why: docs/development/figures.md#wi-fi-the-first-number-is-the-strongest
    """
    means: list[float] = []
    for r in records:
        bars = r.wifi_bars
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
    """Which of three bands a score is in. An event tells of a change of band."""
    if score >= INTEGRATION_HEALTH_GOOD_THRESHOLD:
        return "healthy"
    if score >= INTEGRATION_HEALTH_LOW_THRESHOLD:
        return "degraded"
    return "critical"


def _parse_end(value: Any) -> datetime.datetime | None:
    """A stored time, or None."""
    if not value:
        return None
    try:
        return dt_util.parse_datetime(str(value))
    except (TypeError, ValueError):
        return None


def _first_unreported_end(
    store: MissionStore | None, newest_archived_end: datetime.datetime | None
) -> datetime.datetime | None:
    """When the first mission ended that the archive does not have, None when it has them all.

    Only missions seen here, and not in the first hours after them.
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


def _compute_integration_health(hass: Any, entry: RoombaConfigEntry) -> tuple[int, dict[str, Any]]:
    """(score 0 to 100, what it is made of).

    Why: docs/development/figures.md#the-two-scores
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
    # Since the start of Home Assistant, where the robot has not sent anything yet.
    last_mqtt_ts = data.silence_reference_ts or 0.0
    mqtt_age_hours: float | None = None
    if last_mqtt_ts > 0:
        mqtt_age_hours = (_time_mod.time() - last_mqtt_ts) / 3600
        if mqtt_age_hours > INTEGRATION_HEALTH_MQTT_STALE_HOURS:
            score -= 20
    breakdown["mqtt_age_hours"] = (
        round(mqtt_age_hours, 1) if mqtt_age_hours is not None else None
    )

    archive = data.mission_archive
    cloud = data.cloud_coordinator
    arc1_age_hours: float | None = None
    unreported_hours: float | None = None
    if archive is not None and cloud is not None:
        newest = archive.latest
        newest_end = _parse_end(newest.ended_at) if newest is not None else None
        if newest_end is not None:
            arc1_age_hours = (
                dt_util.utcnow() - newest_end
            ).total_seconds() / 3600
        # Why: docs/development/figures.md#the-two-scores
        first_unreported = _first_unreported_end(
            data.mission_store, newest_end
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


# Here and not in the translations: Home Assistant does not translate values of attributes.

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

# Not the password: Home Assistant asks for that itself.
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
    """(what is wrong, what to do), for the most important point only."""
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
    """(what is weak, what to do), for the weakest part."""
    lang = _plain_lang(hass)
    weakest = breakdown.get("weakest_signal")
    if weakest is None or weakest not in _ROBOT_HEALTH_SIGNAL_TEXT:
        return _ROBOT_HEALTH_GOOD[lang], None
    text = _ROBOT_HEALTH_SIGNAL_TEXT[weakest][lang]
    rec = _ROBOT_HEALTH_SIGNAL_REC[weakest][lang]
    return text, rec


def _raw_wifi_stability(records: list[MissionRecord]) -> StateType:
    """How much the signal varies, in bars and not in percent. None with fewer than three missions."""
    stdevs = []
    for r in records:
        bars = r.wifi_bars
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


def _mop_clean_mode(entity: "IRobotEntity") -> StateType:
    """`dry` for level 1 of the pad, `wet` for 2 and 3."""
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


def _mop_tank_status(entity: "IRobotEntity") -> StateType:
    """The first that applies: tank missing, lid open, fill it, ready. "unknown" without `mopReady`."""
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


_MOD_RANKS: dict[int, str] = {
    15: "no_mop",
    25: "extended",
    67: "standard",
    85: "deep",
}


def _mop_behavior(entity: "IRobotEntity") -> StateType:
    """How a Braava m6 wets the floor, from `rankOverlap`, else from its flags for the pad.

    Each combination needs its entry in the sensor's `options` and in the translations.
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


#: The first reading is taken from this charge on.
BASELINE_MIN_BATTERY_PCT = 95


def _battery_capacity_retention(entity: "IRobotEntity") -> StateType:
    """The capacity in percent of the first reading. Also takes that reading.

    Why: docs/development/figures.md#its-capacity-is-held-against-its-own-first-reading
    """
    store = entity._config_entry.runtime_data.maintenance_store
    profile = entity._config_entry.runtime_data.robot_profile
    if store is None or profile is None or profile.battery_mah == 0:
        return None
    capacity_mah = _estcap_to_mah(entity)
    if capacity_mah is None:
        return None
    # Once only, and stored at once.
    battery_pct = entity.vacuum_state.get("batPct")
    charged = isinstance(battery_pct, (int, float)) and battery_pct >= BASELINE_MIN_BATTERY_PCT
    if charged and store.record_estcap_if_needed(capacity_mah):
        entity._config_entry.async_create_task(
            entity.hass,
            store.async_save(entity.hass, entity._config_entry.entry_id),
            name="roomba_plus_estcap_baseline_save",
        )
    denominator = store.baseline_estcap if store.baseline_estcap else float(profile.battery_mah)
    return round(capacity_mah / denominator * 100, 1)


_EOL_THRESHOLD = 65.0  # % — typical lithium end-of-life

# As in `robot_profile_store.py`, for an entry without that store.
_ESTCAP_FALLBACK_MIN_RATE = 0.01
_ESTCAP_REMAINING_CYCLES_SANITY_CAP = 10_000


def _battery_age_days(entity: "IRobotEntity") -> StateType:
    """Days since the battery was made, `batInfo.mDate`. Only i and s series."""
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
    """The capacity in mAh. A 900 sends it scaled, by type of battery.

    Why: docs/development/classic-robots.md#the-batterys-capacity-is-scaled-on-a-900
    """
    raw = entity.battery_stats.get("estCap")
    if not raw:
        return None
    profile = entity._config_entry.runtime_data.robot_profile
    if profile is None or (profile.estcap_scale_liion == 1.0
                           and profile.estcap_scale_nimh == 1.0):
        return float(raw)
    # NiMH as soon as it was charged once: the other counter keeps the old battery.
    nimh_cycles = entity.battery_stats.get("nNimhChrg") or 0
    if nimh_cycles > 0:
        scale = profile.estcap_scale_nimh
    else:
        scale = profile.estcap_scale_liion   # default: OEM Li-ion
    return round(float(raw) / scale)  # mAh to nearest integer


def _total_energy_consumed_kwh(entity: "IRobotEntity") -> StateType:
    """Capacity times voltage times charges, in kWh.

    Why: docs/development/figures.md#energy-only-goes-up
    """
    actual_mah = _estcap_to_mah(entity)
    if actual_mah is None:
        return None

    cycles = active_charge_cycles(entity.battery_stats)

    if not cycles:
        return None
    profile = entity._config_entry.runtime_data.robot_profile
    voltage = profile.battery_voltage if profile is not None else 14.8
    raw_kwh = round(actual_mah * voltage * int(cycles) / 1_000_000, 3)

    rps = entity._config_entry.runtime_data.robot_profile_store
    if rps is None:
        return raw_kwh
    stored_floor = rps.lifetime_energy_kwh_high_water
    if raw_kwh <= stored_floor:
        return stored_floor
    # It also changes while it charges, not only at the end of a mission.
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
    """Days until the capacity is 65 %, at one charge a day. 0 below that.

    None while the loss may be noise.
    Why: docs/development/figures.md#noise-is-not-wear
    """
    store = entity._config_entry.runtime_data.maintenance_store
    # 0 in a damaged file would divide by zero.
    if store is None or not store.baseline_estcap:
        return None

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

    rps = entity._config_entry.runtime_data.robot_profile_store
    if rps is not None:
        if not rps.degradation_rate_is_significant(degradation_rate, int(cycles)):
            return None
        capped = rps.cap_remaining_cycles((current_pct - _EOL_THRESHOLD) / degradation_rate)
        return None if capped is None else max(0, round(capped))

    # Without the store, the fixed limit.
    if degradation_rate < _ESTCAP_FALLBACK_MIN_RATE:
        return None
    remaining_cycles = (current_pct - _EOL_THRESHOLD) / degradation_rate
    if remaining_cycles > _ESTCAP_REMAINING_CYCLES_SANITY_CAP:
        return None
    return max(0, round(remaining_cycles))
