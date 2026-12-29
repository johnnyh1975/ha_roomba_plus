"""Descriptor-pattern core for the Roomba+ sensor platform.

SENSOR-SPLIT (v3.4.0): extracted from the former sensor.py monolith.
Holds RoombaSensorDescription, the SENSORS descriptor tuple, and the
generic RoombaSensor entity that renders any descriptor. Value
functions live in sensor_helpers.py. No behaviour change vs. v3.3.1.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, cast

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfArea,
    UnitOfTime,
)
from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.typing import StateType
import datetime as dt_stdlib

from homeassistant.util import dt as dt_util

from .parts_catalog import guide_url_for, help_url_for
from .maintenance_model import MaintenanceItem
from . import capabilities
from .const import (
    MAINTENANCE_DIAGNOSTIC_KEYS,
    lifetime_hours,
    CONF_PETS,
    DEFAULT_PETS,
    replacement_guidance_months,
    BBRUN_SQFT_SCALE,
    CARPET_BOOST_SLUGS,
    CLEAN_BASE_STATUS_SLUGS,
    CLEAN_MODE_SLUGS,
    CONSUMABLE_ROLES,
    EVENT_MISSION_COMPLETED,
    IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    IROBOT_PART_ROLE_FILTER,
    IROBOT_PART_ROLE_MAIN_BRUSH,
    IROBOT_PART_ROLE_SIDE_BRUSH,
    JOB_INITIATOR_SLUGS,
    MOP_BEHAVIOR_SLUGS,
    MOP_PAD_SLUGS,
    SQFT_TO_M2,
    error_label,
    get_localized_error_entry,
)
from .entity import IRobotEntity, mission_in_progress
from .models import RoombaConfigEntry
from .schedule_parser import (
    occurrences_from_schedule2,
    occurrences_from_schedule_v1,
    parse_schedule_occurrences,
)
from .sensor_helpers import (
    recent_pause_reasons,
    _area_cleaned_today,
    _battery_age_days,
    _battery_capacity_retention,
    _completion_rate_30d,
    _consumable_days_until_due,
    _consumable_max_hours,
    _consumable_wear_rate,
    _error_help_attributes,
    _error_value,
    _readiness_attributes,
    _estcap_to_mah,
    _estimated_battery_eol,
    _expire_minutes_remaining,
    _last_error_at_value,
    _last_error_code_value,
    _last_mission_team_id,
    _mission_elapsed_value,
    _mission_store_last_started_at,
    _last_mission_area_m2,
    _mission_store_value,
    _mop_behavior,
    _mop_clean_mode,
    _mop_tank_status,
    _next_likely_clean_window,
    _not_ready_value,
    _parse_netinfo_addr,
    _phase_value,
    _presence_opportunities,
    _presence_utilisation,
    _problem_zone_value,
    _recharge_minutes_remaining,
    _total_energy_consumed_kwh,
    _ts_or_none,
)


@dataclass(frozen=True, kw_only=True)
class RoombaSensorDescription(SensorEntityDescription):
    #: DATETIME IS A VALID SENSOR VALUE, and ten of these return one.
    #:
    #: `StateType` is `str | int | float | None`. Home Assistant's own
    #: `SensorEntity.native_value` is wider -- it accepts `date`,
    #: `datetime` and `Decimal` too, which is how a timestamp sensor
    #: works at all. This declaration was the narrower of the two and
    #: the timestamp sensors have been returning datetimes past it
    #: since they were written.
    value_fn: Callable[[IRobotEntity], StateType | dt_stdlib.datetime]
    filter_fn: Callable[[dict[str, Any]], bool] = field(
        default_factory=lambda: lambda _: True
    )
    # RARELY THE RIGHT TOOL. `unavailable` means Home Assistant cannot
    # reach the device; `unknown` means it is fine and has no value right
    # now. This field was introduced for the second case on the theory
    # that "unknown implies a data error" -- it does not, and the
    # distinction cost us thirteen entities that a fresh install showed
    # as broken, which orphan-entity tooling duly reported (nareso).
    #
    # Before reaching for it, take one of these instead:
    #   * the robot will NEVER report this -> filter_fn, so the entity is
    #     not created at all. That is what "hide it" actually requires
    #   * the value does not exist YET -> return None from value_fn and
    #     let the sensor read `unknown` until it does
    #   * our own wiring decides (a store this generation does not get)
    #     -> filter_fn as well; that is not a reachability question
    #
    # What is left is a sensor that genuinely only applies in one robot
    # state and will apply again later -- mid-mission recharge is the
    # example the two remaining users cover.
    available_fn: Callable[[IRobotEntity], bool] | None = field(default=None)
    # v1.7.0 L2 — when set, exposed as "threshold_hours" in extra_state_attributes
    # Used by the Lovelace card to compute remaining % without hard-coded thresholds.
    threshold_fn: Callable[[IRobotEntity], int | None] = field(
        default_factory=lambda: lambda _: None
    )
    # Full-life hours for a consumable, exposed as "max_hours" alongside
    # threshold_hours — lets the card render remaining/max as a fraction
    # even for cloud-only consumables that have no threshold_fn.
    role: str | None = None
    #: LIVE STATE — see IRobotEntity._live_state. True for what the
    #: robot reports right now (battery, phase, signal, the active
    #: mission's times); False for history, counters and settings,
    #: which stay true while the robot is unreachable.
    live_state: bool = False
    remaining: bool = False
    #: The consumable role, for the parts-catalogue guide link (4.2.19).
    consumable_role: str | None = None
    max_hours_fn: Callable[[IRobotEntity], int | None] = field(
        default_factory=lambda: lambda _: None
    )
    # v2.7.1 — optional extra attributes beyond what RoombaSensor.extra_state_attributes
    # provides by default. Merged into the default attributes dict when set.
    extra_attributes_fn: Callable[[IRobotEntity], dict[str, Any]] | None = field(
        default=None
    )

def _clean_mode_slug(entity: Any) -> str:
    """Slug counterpart of sensor_helpers._clean_mode, for translation_key."""
    no_auto = entity.vacuum_state.get("noAutoPasses")
    two_pass = entity.vacuum_state.get("twoPass")
    if no_auto is None or two_pass is None:
        return CLEAN_MODE_SLUGS["n-a"]
    if no_auto and two_pass:
        return CLEAN_MODE_SLUGS["two"]
    if no_auto and not two_pass:
        return CLEAN_MODE_SLUGS["one"]
    return CLEAN_MODE_SLUGS["auto"]


def _carpet_boost_mode_slug(entity: Any) -> str:
    """Slug counterpart of sensor_helpers._carpet_boost_mode, for translation_key."""
    vac_high = entity.vacuum_state.get("vacHigh")
    carpet_boost = entity.vacuum_state.get("carpetBoost")
    if vac_high is None or carpet_boost is None:
        return CARPET_BOOST_SLUGS["n-a"]
    if carpet_boost:
        return CARPET_BOOST_SLUGS["auto"]
    if vac_high:
        return CARPET_BOOST_SLUGS["performance"]
    return CARPET_BOOST_SLUGS["eco"]


def _consumable_threshold(entity: "IRobotEntity") -> int | None:
    description = cast(RoombaSensorDescription, entity.entity_description)
    role = description.role
    if role is None:
        return None
    store = entity._config_entry.runtime_data.maintenance_store
    return store.threshold_hours(role, entity._config_entry.options) if store else None


def _maintenance_item_attributes(e: IRobotEntity, role: str | None) -> dict[str, Any]:
    """The maintenance entry's figures for a part sensor (4.5.0): its
    level, share used, due date, last replacement, wear rate and links.
    `{}` before the entries exist."""
    tracker = getattr(e._config_entry.runtime_data, "maintenance", None)
    if tracker is None or role is None:
        return {}
    state = getattr(e, "vacuum_state", None) or {}
    part = "pad" if role == "main_brush" and capabilities.of_state(state).is_braava else role
    item = tracker.item_for_part(part)
    if not isinstance(item, MaintenanceItem):
        return {}
    attrs: dict[str, Any] = {
        "level": item.level,
        "used": item.used,
        "due": item.due,
        "last_replaced": item.last_done,
        "wear_rate": item.wear_rate,
    }
    if item.guide_url:
        attrs["guide_url"] = item.guide_url
    if item.buy_url:
        attrs["buy_url"] = item.buy_url
    return attrs


def _care_schedule(e: IRobotEntity) -> list[dict[str, Any]]:
    """The care schedule for this entity's robot, or [] without a store."""
    store = e._config_entry.runtime_data.maintenance_store
    if store is None:
        return []
    state = getattr(e, "vacuum_state", None) or {}
    pets = bool(e._config_entry.options.get(CONF_PETS, DEFAULT_PETS))
    return store.care_schedule(braava=capabilities.of_state(state).is_braava, pets=pets)


def _next_care_value(e: IRobotEntity) -> dt_stdlib.datetime | None:
    """The earliest due date, or None before reminders started."""
    schedule = _care_schedule(e)
    return dt_util.parse_datetime(schedule[0]["due"]) if schedule else None


def _next_care_attributes(e: IRobotEntity) -> dict[str, Any]:
    """Which task is next, which are overdue, and the full schedule."""
    schedule = _care_schedule(e)
    return {
        "task": schedule[0]["task"] if schedule else None,
        "overdue": [row["task"] for row in schedule if row["overdue"]],
        "pets": bool(e._config_entry.options.get(CONF_PETS, DEFAULT_PETS)),
        "schedule": schedule,
    }


SENSORS: tuple[RoombaSensorDescription, ...] = (

    RoombaSensorDescription(
        key="battery",
        live_state=True,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        value_fn=lambda e: e.vacuum_state.get("batPct"),
    ),
    RoombaSensorDescription(
        key="phase",
        live_state=True,
        translation_key="phase",
        name="Status",
        entity_category=None,
        value_fn=_phase_value,
    ),
    RoombaSensorDescription(
        key="error",
        live_state=True,
        translation_key="error",
        name="Status – Error",
        entity_category=None,
        value_fn=_error_value,
        # THE ROBOT'S OWN ABORT HISTORY, as attributes rather than a
        # second entity. `bbpause.pauses` is a rolling ten-entry list of
        # what stopped the last ten runs, and nothing read it --
        # @utkjmitch's carried four docking failures in ten runs while
        # he experienced each as a one-off.
        #
        # Raw codes, most frequent named, and no judgement about what
        # counts as a lot: nobody has field values for that yet, and a
        # threshold picked without them would be a guess dressed as a
        # warning.
        extra_attributes_fn=lambda e: {
            **(
            {
                "recent_pause_reasons": _pauses,
                "most_frequent_pause_reason": (
                    error_label(
                        max(set(_pauses), key=_pauses.count),
                        prime=False,
                        sku=(e.vacuum_state or {}).get("sku"),
                        clean_base=capabilities.of_state(e.vacuum_state).has_clean_base,
                        robot_name=getattr(e._config_entry, "title", None),
                    )
                    or max(set(_pauses), key=_pauses.count)
                ),
            }
            if (_pauses := recent_pause_reasons(e)) else {}
            ),
            # iRobot's article for the error shown (4.5.0b4).
            **_error_help_attributes(e),
        },
    ),

    # GROUP 2 — Operational (DIAGNOSTIC, enabled)

    RoombaSensorDescription(
        key="readiness",
        live_state=True,
        translation_key="readiness",
        name="Status – Readiness",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_not_ready_value,
        # The Classic app's words and iRobot's article (4.5.0b4).
        extra_attributes_fn=_readiness_attributes,
    ),
    RoombaSensorDescription(
        key="job_initiator",
        live_state=True,
        translation_key="job_initiator",
        name="Status – Started by",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: JOB_INITIATOR_SLUGS.get(
            e.clean_mission_status.get("initiator", "none"), "none"
        ),
    ),
    RoombaSensorDescription(
        key="clean_mode",
        translation_key="clean_mode",
        name="Setting – Cleaning passes",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: the select of the same name shows and sets it
        value_fn=_clean_mode_slug,
    ),
    RoombaSensorDescription(
        key="carpet_boost_mode",
        translation_key="carpet_boost_mode",
        name="Setting – Carpet boost",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: the Carpet boost select shows and sets it
        filter_fn=lambda s: capabilities.of_state(s).carpet_boost,
        value_fn=_carpet_boost_mode_slug,
    ),

    # GROUP 3 — Maintenance (DIAGNOSTIC, enabled)

    RoombaSensorDescription(
        key="filter_remaining_hours",
        device_class=SensorDeviceClass.DURATION,
        translation_key="filter_remaining_hours",
        name="Maintenance – Filter",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=None,
        role=IROBOT_PART_ROLE_FILTER,
        value_fn=lambda e: None,
        remaining=True,
        threshold_fn=_consumable_threshold,
        max_hours_fn=partial(_consumable_max_hours, role=IROBOT_PART_ROLE_FILTER),
        consumable_role=IROBOT_PART_ROLE_FILTER,
    ),
    RoombaSensorDescription(
        key="brush_remaining_hours",
        device_class=SensorDeviceClass.DURATION,
        translation_key="brush_remaining_hours",
        name="Maintenance – Brushes",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=None,
        role=IROBOT_PART_ROLE_MAIN_BRUSH,
        value_fn=lambda e: None,
        remaining=True,
        threshold_fn=_consumable_threshold,
        max_hours_fn=partial(_consumable_max_hours, role=IROBOT_PART_ROLE_MAIN_BRUSH),
        consumable_role=IROBOT_PART_ROLE_MAIN_BRUSH,
    ),
    RoombaSensorDescription(
        key="part_edge_brush",
        device_class=SensorDeviceClass.DURATION,
        translation_key="part_edge_brush",
        name="Maintenance – Side brush",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=None,
        role=IROBOT_PART_ROLE_SIDE_BRUSH,
        value_fn=lambda e: None,
        remaining=True,
        filter_fn=lambda state: capabilities.of_state(state).has_brushes,
        threshold_fn=_consumable_threshold,
        max_hours_fn=partial(_consumable_max_hours, role=IROBOT_PART_ROLE_SIDE_BRUSH),
        consumable_role=IROBOT_PART_ROLE_SIDE_BRUSH,
    ),
    RoombaSensorDescription(
        key="part_dirt_bag",
        device_class=SensorDeviceClass.DURATION,
        translation_key="part_dirt_bag",
        name="Maintenance – Clean Base bag",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=None,
        role=IROBOT_PART_ROLE_CLEAN_BASE_BAG,
        value_fn=lambda e: None,
        remaining=True,
        filter_fn=lambda s: capabilities.of_state(s).has_clean_base,
        threshold_fn=_consumable_threshold,
        max_hours_fn=partial(_consumable_max_hours, role=IROBOT_PART_ROLE_CLEAN_BASE_BAG),
        consumable_role=IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    ),
    RoombaSensorDescription(
        key="battery_cycles",
        translation_key="battery_cycles",
        name="Maintenance – Battery cycles",
        state_class=SensorStateClass.TOTAL_INCREASING,  # F7h: was MEASUREMENT; lifetime counter
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            # 9-series (v2.4.x firmware): nLithChrg + nNimhChrg present in bbchg3.
            # Sum both because mixed chemistry replacements accumulate in each field.
            (e.battery_stats.get("nLithChrg") or 0) + (e.battery_stats.get("nNimhChrg") or 0)
            if "nLithChrg" in e.battery_stats
            # i/s-series (lewis/soho firmware): nLithChrg/nNimhChrg absent from bbchg3.
            # batInfo.cCount is the definitive BMS chip cycle counter (confirmed June 2026:
            # i7+ cCount=779 vs i8+ cCount=276 — correlates correctly with mission count).
            # nAvail on i/s-series has different semantics and is NOT a cycle counter.
            else e.vacuum_state.get("batInfo", {}).get("cCount")
        ),
    ),

    # GROUP 4 — Statistics (DIAGNOSTIC, enabled)

    # F12e — total energy consumed (HA Energy dashboard eligible)
    # F12e — total energy consumed.
    # RF0: scale applied via _total_energy_consumed_kwh for 9-series BMS correction.
    # Gate: bbchg3.estCap present.  batteryType field is unreliable (contains
    # iRobot part numbers, not chemistry strings) — chemistry detected at runtime
    # via nNimhChrg / nLithChrg cycle-count fields inside the helper.
    RoombaSensorDescription(
        key="total_energy_consumed",
        translation_key="total_energy_consumed",
        name="Total energy consumed",
        native_unit_of_measurement="kWh",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_total_energy_consumed_kwh,
    ),

    RoombaSensorDescription(
        key="total_missions",
        translation_key="total_missions",
        name="Missions – Total",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.mission_stats.get("nMssn"),
    ),
    RoombaSensorDescription(
        key="successful_missions",
        translation_key="successful_missions",
        name="Missions – Successful",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.mission_stats.get("nMssnOk"),
    ),
    RoombaSensorDescription(
        key="canceled_missions",
        translation_key="canceled_missions",
        name="Missions – Canceled",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.mission_stats.get("nMssnC"),
    ),
    RoombaSensorDescription(
        key="failed_missions",
        translation_key="failed_missions",
        name="Missions – Failed",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.mission_stats.get("nMssnF"),
    ),
    RoombaSensorDescription(
        key="total_cleaning_time",
        device_class=SensorDeviceClass.DURATION,
        translation_key="total_cleaning_time",
        name="Missions – Total time",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.run_stats.get("hr"),
    ),
    RoombaSensorDescription(
        key="average_mission_time",
        device_class=SensorDeviceClass.DURATION,
        translation_key="average_mission_time",
        name="Missions – Avg. duration",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e.mission_stats.get("aMssnM"),
    ),

    # LOCAL-RATE — lifetime completion rate from bbmssn (no cloud required, all robots)
    RoombaSensorDescription(
        key="lifetime_completion_rate",
        translation_key="lifetime_completion_rate",
        name="Missions – Lifetime completion rate",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # No available_fn: it repeated `if nMssn` from the value_fn
        # below, which already returns None before the first mission. A
        # brand-new robot reads `unknown` rather than `unavailable` --
        # and never 0%, which would be the misleading alternative.
        value_fn=lambda e: (
            round(
                e.mission_stats.get("nMssnOk", 0)
                / max(e.mission_stats.get("nMssn", 1), 1)
                * 100,
                1,
            )
            if e.mission_stats.get("nMssn")
            else None
        ),
        extra_attributes_fn=lambda e: {
            "ok":             e.mission_stats.get("nMssnOk"),
            "cancelled":      e.mission_stats.get("nMssnC"),
            "failed":         e.mission_stats.get("nMssnF"),
            "total":          e.mission_stats.get("nMssn"),
            "avg_mission_min": e.mission_stats.get("aMssnM"),
            "avg_cycle_min":   e.mission_stats.get("aCycleM"),
        },
    ),

    # BAT-INFO sensors (i/s-series only — batInfo absent on 9-series firmware)

    RoombaSensorDescription(
        key="battery_cycle_count_bms",
        translation_key="battery_cycle_count_bms",
        name="Battery – BMS cycle count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        # CAPABILITY, NOT STATE: a robot either reports batInfo or never
        # will. filter_fn means the entity is not created at all on those
        # robots -- which is what "hide it" actually requires. An
        # available_fn here created the entity and then marked it
        # unavailable forever, which orphan-entity tooling reports as
        # broken (nareso).
        filter_fn=lambda s: s.get("batInfo") is not None,
        entity_registry_enabled_default=False,
        value_fn=lambda e: e.vacuum_state.get("batInfo", {}).get("cCount"),
        extra_attributes_fn=lambda e: {
            "manufacturer": e.vacuum_state.get("batInfo", {}).get("mName"),
            "is_oem":       e.vacuum_state.get("batInfo", {}).get("mName") == "PanasonicEnergy",
        },
    ),

    RoombaSensorDescription(
        key="battery_age_days",
        device_class=SensorDeviceClass.DURATION,
        translation_key="battery_age_days",
        name="Battery – Age",
        native_unit_of_measurement="d",
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        # Same reasoning as battery_cycle_count_bms above: a robot either
        # reports batInfo.mDate or never will, so this is a capability
        # question and belongs in filter_fn.
        filter_fn=lambda s: bool((s.get("batInfo") or {}).get("mDate")),
        value_fn=lambda e: _battery_age_days(e),
    ),

    # GROUP 5 — Opt-in (DIAGNOSTIC, disabled by default)

    RoombaSensorDescription(
        key="total_cleaned_area",
        translation_key="total_cleaned_area",
        name="Lifetime cleaned area",
        # WITHOUT device_class HOME ASSISTANT CANNOT CONVERT.
        #
        # @chairstacker (#69): his HA is on imperial and his iRobot app
        # shows square feet, but this read square metres regardless.
        # The unit was declared and the value converted correctly -- HA
        # just had nothing to tell it what kind of quantity this is, so
        # it displayed the native unit as-is.
        #
        # With AREA set, HA converts to the user's own unit system. That
        # is the setting that should win: the iRobot account's "Metric
        # Units" switch is not in the data we receive, and overriding a
        # Home Assistant preference from a vendor account setting would
        # be wrong even if it were.
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=0,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        # v2.9.0 (J) — same AREA-ZERO-FIX family as v2.8.2's
        # mission.get("sqft") or None fix in callbacks.py: confirmed on the
        # same hardware (980 9-series + aftermarket NiMH battery) that
        # firmware can report a literal 0 instead of omitting the field
        # even with genuine cleaning history. `or None` treats a literal 0
        # as "no reliable value" — a falsely-missing display beats a
        # confidently wrong one.
        #
        # Field report investigated: this value (176 m²) appeared smaller
        # than cleaning_analytics_30d's window-sum (683 m² over its cloud
        # API window). Initially suspected a battery-replacement-triggered
        # counter reset as the explanation — DISPROVEN, not just
        # unconfirmed: the integration's "Reset battery" button
        # (maintenance_store.reset_battery()) only writes battery_reset_hr/
        # battery_reset_at to our OWN local MaintenanceStore for our own
        # wear-rate bookkeeping. It sends no MQTT command and has no path
        # to the robot's firmware at all — it cannot possibly reset
        # bbrun.sqft. The two values being non-comparable (cleaning_
        # analytics_30d explicitly sums "for the API window (not
        # lifetime)" per cloud_coordinator.py's own docstring) still holds,
        # but the remaining gap beyond that has NO confirmed explanation.
        # Left as an open, honestly-unexplained discrepancy rather than
        # attributed to a mechanism that was checked and does not exist.
        # v2.9.0 (J) — SOURCE CHANGE. The robot's own onboard lifetime
        # counter (bbrun.sqft / runtimeStats.sqft) was field-confirmed
        # (via a months-old diagnostics snapshot showing 1882 sqft ≈
        # 174.8 m², essentially the same as a recent reading of 176 m²)
        # to barely change over a very long period, while every OTHER
        # bbrun.* counter (nPanics, nStuck, etc.) keeps incrementing
        # normally. Investigated against dorita980/roombapy/Roomba980-
        # Python reference implementations: sqft/hr/min are reported
        # atomically alongside the actively-incrementing counters in the
        # SAME bbrun object — no documented firmware quirk explains this,
        # and our own merge logic (entity.py's run_stats, which could have
        # let a stale runtimeStats override a fresh bbrun value) was ruled
        # out: this robot's master_state_keys never contains "runtimeStats"
        # at all. The mechanism remains genuinely unexplained.
        #
        # Rather than keep trusting a counter we cannot independently
        # verify, the primary value uses MissionArchive's cumulative_sqft
        # — a persistent running total over EVERY mission ever archived
        # (not capped at MAX_RECORDS=800; see the accumulator's own
        # docstring in mission_archive.py for why a live re-sum over the
        # currently-held records would be wrong for any robot with more
        # lifetime missions than that). Built entirely from cloud
        # per-mission data, which does NOT share whatever mechanism
        # affects bbrun.sqft (confirmed non-zero, plausible per-mission
        # values throughout today's investigation). Still not necessarily
        # a true "since the robot was new" total (limited by however far
        # back the cloud account itself retains mission history, and only
        # starts accumulating from whenever cloud credentials were first
        # configured), but self-consistent, independently verifiable, and
        # immune to the bbrun staleness
        # question entirely.
        #
        # Both sources are only LOWER BOUNDS on the true lifetime total —
        # the archive can be incomplete (cloud credentials added only
        # after months of local-only use), and the onboard counter can
        # freeze, but whatever it captured before freezing was real,
        # already-cleaned area. A genuine lifetime total can never DECREASE
        # relative to either source, so the displayed value is always the
        # larger of the two — never let a more-complete archive disagree
        # downward from a frozen-but-still-real onboard reading, and vice
        # versa.
        #
        # Uses MissionArchive.cumulative_sqft (a persistent running total,
        # incremented once per newly-archived mission BEFORE any FIFO
        # trim) rather than summing all_derived_oldest_first() live — a
        # robot with more than MAX_RECORDS (800) lifetime missions would
        # otherwise see this number DECREASE every time an old mission
        # ages out of the FIFO-capped list, which is exactly the kind of
        # "lifetime total going backwards" this fix exists to prevent.
        value_fn=lambda e: (
            lambda arc: max(
                (
                    round(arc.cumulative_sqft * SQFT_TO_M2, 1)
                    if arc is not None and arc.cumulative_sqft > 0
                    else None
                ) or 0.0,
                (
                    # SCALED. `bbrun.sqft` counts in units of 100 ft²
                    # -- see BBRUN_SQFT_SCALE for the evidence. The
                    # archive branch above is NOT scaled: it sums
                    # per-mission areas, which are genuine square feet.
                    round(sqft * BBRUN_SQFT_SCALE * SQFT_TO_M2, 1)
                    if (sqft := e.run_stats.get("sqft"))
                    else None
                ) or 0.0,
            ) or None
        )(getattr(e._config_entry.runtime_data, "mission_archive", None)),
        # v2.9.0 (J) — bbrun's raw reading + staleness tracking kept as
        # attributes for comparison/diagnosis, now that it's no longer the
        # primary value. RobotProfileStore staleness fields are updated in
        # __init__.py's _async_update_robot_profile_store, not here —
        # value_fn/extra_attributes_fn stay side-effect-free, consistent
        # with every other sensor in this module.
        extra_attributes_fn=lambda e: (
            lambda rps, arc: {
                "onboard_counter_m2": (
                    # Same scaling as the state above -- this attribute
                    # exists to show the robot's own counter beside our
                    # archive sum, so it has to be in the same unit or
                    # the comparison is meaningless.
                    round(sqft * BBRUN_SQFT_SCALE * SQFT_TO_M2, 1)
                    if (sqft := e.run_stats.get("sqft"))
                    else None
                ),
                "onboard_counter_last_changed_at": (
                    rps.lifetime_sqft_last_changed_at if rps is not None else None
                ),
                "onboard_counter_days_unchanged": (
                    round(d, 1)
                    if rps is not None
                    and (d := rps.lifetime_sqft_days_unchanged) is not None
                    else None
                ),
                "archived_mission_count": (
                    arc.record_count if arc is not None else 0
                ),
            }
        )(
            getattr(e._config_entry.runtime_data, "robot_profile_store", None),
            getattr(e._config_entry.runtime_data, "mission_archive", None),
        ),
    ),
    RoombaSensorDescription(
        key="last_mission",
        translation_key="last_mission",
        name="Missions – Last",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Read from MissionStore rather than live MQTT cleanMissionStatus.mssnStrtTm.
        # On 900-series firmware (980/985) mssnStrtTm is reset to 0 when the robot
        # docks — the live value is always None outside of an active mission.
        # MissionStore holds the correctly cached started_at from mission start.
        value_fn=lambda e: _mission_store_last_started_at(e),
    ),
    RoombaSensorDescription(
        key="scrubs_count",
        translation_key="scrubs_count",
        name="Dirt detect events",
        state_class=SensorStateClass.TOTAL_INCREASING,  # F7h: was MEASUREMENT; lifetime counter
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: e.run_stats.get("nScrubs"),
    ),
    RoombaSensorDescription(
        key="rssi",
        live_state=True,
        translation_key="rssi",
        name="Wi-Fi – Signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement="dBm",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: e.vacuum_state.get("signal", {}).get("rssi"),
    ),

    RoombaSensorDescription(
        key="snr",
        live_state=True,
        translation_key="snr",
        name="Wi-Fi – SNR",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement="dB",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: e.vacuum_state.get("signal", {}).get("snr"),
    ),

    RoombaSensorDescription(
        key="signal_noise",
        live_state=True,
        translation_key="signal_noise",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement="dB",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: e.vacuum_state.get("signal", {}).get("noise"),
    ),

    RoombaSensorDescription(
        key="ip_address",
        translation_key="ip_address",
        name="IP address",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: _parse_netinfo_addr(
            (e.vacuum_state.get("netinfo") or {}).get("addr")
        ),
    ),


    # Navigation quality (VSLAM robots: 900/i/s/j — opt-in, disabled by default)
    # l_squal: 0–100, measures how well the VSLAM algorithm can navigate.
    # Low values indicate poor lighting or significant environmental changes.
    RoombaSensorDescription(
        key="nav_quality",
        live_state=True,
        translation_key="nav_quality",
        name="Navigation – Quality",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        # THE FIELD IT READS, not a capability flag. `mssnNavStats` and
        # `cap.pose` are independent: an R980040 reports `cap.pose: 1`
        # and carries no `mssnNavStats` at all -- 55 state keys, that one
        # not among them -- so this sensor was created and permanently empty on it.
        #
        # And `cap.pose` is a compile-time constant on lewis firmware,
        # so it could not have gated this correctly in any case.
        filter_fn=lambda s: bool(s.get("mssnNavStats")),
        value_fn=lambda e: e.vacuum_state.get("mssnNavStats", {}).get("l_squal"),
    ),

    # Mission-time sensors
    RoombaSensorDescription(
        key="mission_start_time",
        live_state=True,
        translation_key="mission_start_time",
        name="Mission – Start",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # No available_fn: between missions the robot is reachable, there is
        # simply no running mission, so the correct state is "unknown", not
        # "unavailable" (reported by nareso -- unavailable trips orphan-entity
        # checks such as Orphan Entity Cleaner). The value_fn below gates
        # on mission_in_progress(), shared with Mission active and elapsed
        # time, so this stays the LIVE mission's start time -- through a
        # mid-mission recharge too; the completed one lives in "Missions - Last".
        value_fn=lambda e: (
            e.last_mission
            if mission_in_progress(e.clean_mission_status)
            else None
        ),
    ),

    RoombaSensorDescription(
        key="mission_elapsed_time",
        live_state=True,
        translation_key="mission_elapsed_time",
        name="Mission – Elapsed time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="min",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # No available_fn, same reasoning as mission_start_time above.
        # _mission_elapsed_value() returns None when no mission is in
        # progress -- judged by mission_in_progress(), not by mssnStrtTm,
        # which the firmware keeps after the mission ends (nareso: the
        # sensor kept counting on the dock). Keeping state_class MEASUREMENT is why
        # we do NOT retain the last value here: a frozen duration would be
        # recorded into long-term statistics as if the mission were still
        # running. The completed duration lives in "Missions - Last duration".
        value_fn=_mission_elapsed_value,
    ),

    # The timestamp variant of mission_recharge_minutes; only set while a
    # mission waits on the dock to recharge.
    RoombaSensorDescription(
        key="mission_recharge_time",
        live_state=True,
        translation_key="mission_recharge_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: set only during a mid-mission recharge
        value_fn=lambda e: _ts_or_none(e.clean_mission_status.get("rechrgTm")),
    ),

    # SC2 (v2.7.0): TIMESTAMP is the preferred variant — enabled by default.
    # mission_expire_minutes (numeric) was already disabled in v2.6.2.
    RoombaSensorDescription(
        key="mission_expire_time",
        live_state=True,
        translation_key="mission_expire_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _ts_or_none(e.clean_mission_status.get("expireTm")),
    ),


    # ── v1.9.3 — Mission Phase Intelligence ──────────────────────────────────
    # These sensors expose the sub-state of the vacuum entity that the standard
    # VacuumActivity enum cannot express. The key distinction is mid-mission
    # recharge (phase=charge, cycle≠none) vs completed charging (cycle=none).
    # missionId is stable across all recharge cycles of a single mission,
    # allowing dashboards to group related events together.

    RoombaSensorDescription(
        key="mission_recharge_minutes",
        device_class=SensorDeviceClass.DURATION,
        live_state=True,
        translation_key="mission_recharge_minutes",
        name="Mission – Recharge time remaining",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # SC2 (v2.7.0): disabled by default — use mission_recharge_time (TIMESTAMP)
        # which HA renders natively as a countdown. Kept for users with existing
        # automations; will be removed in v3.0.
        entity_registry_enabled_default=False,
        # rechrgM is pre-computed by 980/900-series firmware.
        # lewis firmware (i/s/j-series) sends rechrgTm (Unix timestamp) and
        # leaves rechrgM=0. Fall back to computing remaining minutes from rechrgTm
        # so mid-mission recharge time is reported correctly on all robots.
        value_fn=lambda e: _recharge_minutes_remaining(e.clean_mission_status),
        # Unavailable (not Unknown) when no mid-mission recharge is active.
        available_fn=lambda e: bool(
            e.clean_mission_status.get("rechrgTm")
            or e.clean_mission_status.get("rechrgM")
        ),
    ),
    RoombaSensorDescription(
        key="mission_expire_minutes",
        device_class=SensorDeviceClass.DURATION,
        live_state=True,
        translation_key="mission_expire_minutes",
        name="Mission – Time until expiry",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # expireM is pre-computed by 980/900-series firmware.
        # On 900-series (EPHEMERAL): expireTm == rechrgTm — mirrors the recharge
        # countdown, does not represent a separate mission deadline.
        # On i/s/j-series (SMART): expireTm can differ from rechrgTm.
        # Disabled by default to avoid confusion; SMART users can enable it.
        entity_registry_enabled_default=False,
        value_fn=lambda e: _expire_minutes_remaining(e.clean_mission_status),
        available_fn=lambda e: bool(
            e.clean_mission_status.get("expireTm")
            or e.clean_mission_status.get("expireM")
        ),
    ),
    RoombaSensorDescription(
        key="mission_id",
        live_state=True,
        translation_key="mission_id",
        name="Mission – ID",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        # missionId: stable string across all recharge cycles of one mission.
        # Populated only on i/s/j-series (older firmware may not send it).
        filter_fn=lambda s: "missionId" in (s.get("cleanMissionStatus") or {}),
        value_fn=lambda e: e.clean_mission_status.get("missionId") or None,
    ),
    # Schedule sensor (all models with cleanSchedule2 or cleanSchedule)

    RoombaSensorDescription(
        key="next_clean",
        translation_key="next_clean",
        name="Status – Next clean",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=None,  # reclassified DIAG→MAIN (v2.6.0)
        filter_fn=lambda s: bool(s.get("cleanSchedule2") or s.get("cleanSchedule")),
        value_fn=lambda e: None,   # computed in RoombaSensor.native_value
        # HELD (4.9, Card): while the schedules are held (`schedHold`, by
        # presence-aware scheduling or the switch) the robot does not
        # run them, so there is no next clean -- as on Prime, where the
        # pause switches the schedules off. `held` says why.
        extra_attributes_fn=lambda e: {"held": bool(e.vacuum_state.get("schedHold"))},
    ),

    # Device-specific: Clean Base

    RoombaSensorDescription(
        key="clean_base_status",
        live_state=True,
        translation_key="clean_base_status",
        name="Clean Base status",
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: capabilities.of_state(s).has_clean_base,
        value_fn=lambda e: CLEAN_BASE_STATUS_SLUGS.get(
            (e.vacuum_state.get("dock") or {}).get("state", -2), "unknown"
        ),
    ),
    RoombaSensorDescription(
        key="dock_firmware_version",
        translation_key="dock_firmware_version",
        name="Dock – Firmware version",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: rarely needed; the robot's firmware sensor stays on
        # A dock that answers with a version (#285): an empty `fwVer`
        # is a plain dock's, which has no firmware to show.
        filter_fn=lambda s: bool((s.get("dock") or {}).get("fwVer")),
        value_fn=lambda e: (e.vacuum_state.get("dock") or {}).get("fwVer"),
    ),
    RoombaSensorDescription(
        key="dock_tank_level",
        live_state=True,
        translation_key="dock_tank_level",
        name="Dock – Tank level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "tankLvl" in (s.get("dock") or {}),
        value_fn=lambda e: e.dock_tank_level,
    ),

    # Device-specific: Braava / mop

    RoombaSensorDescription(
        key="tank_level",
        live_state=True,
        translation_key="tank_level",
        name="Tank level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: same value as Mop – Tank level
        filter_fn=lambda s: "tankLvl" in s and "detectedPad" in s,
        value_fn=lambda e: e.tank_level,
    ),
    RoombaSensorDescription(
        key="mop_pad",
        live_state=True,
        translation_key="mop_pad",
        name="Mop – Pad",
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "detectedPad" in s,
        value_fn=lambda e: MOP_PAD_SLUGS.get(
            e.vacuum_state.get("detectedPad", "invalid"), "unknown"
        ),
    ),
    RoombaSensorDescription(
        key="mop_behavior",
        translation_key="mop_behavior",
        name="Mop – Clean passes (legacy)",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # superseded by mop_ars_behavior (F3b)
        filter_fn=lambda s: "rankOverlap" in s,
        value_fn=lambda e: MOP_BEHAVIOR_SLUGS.get(
            e.vacuum_state.get("rankOverlap") or 0, "unknown"
        ),
    ),
    RoombaSensorDescription(
        key="mop_tank_level",
        live_state=True,
        translation_key="mop_tank_level",
        name="Mop – Tank level",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "tankLvl" in s and "detectedPad" in s,
        value_fn=lambda e: e.vacuum_state.get("tankLvl"),
    ),

    # F2 -- Mop clean mode (padWetness as named enum)
    RoombaSensorDescription(
        key="mop_clean_mode",
        translation_key="mop_clean_mode",
        name="Mop – Clean mode",
        device_class=SensorDeviceClass.ENUM,
        options=["dry", "wet", "unknown"],
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "padWetness" in s,
        value_fn=_mop_clean_mode,
    ),

    # F3 -- Mop tank status (consolidated from 4 binary mopReady sub-fields)
    RoombaSensorDescription(
        key="mop_tank_status",
        live_state=True,
        translation_key="mop_tank_status",
        name="Mop – Tank status",
        device_class=SensorDeviceClass.ENUM,
        options=["ready", "fill_tank", "lid_open", "tank_missing", "unknown"],
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "mopReady" in s,
        value_fn=_mop_tank_status,
    ),

    # F3b -- Mop behavior / Auto Replenishment System mode
    RoombaSensorDescription(
        key="mop_ars_behavior",
        translation_key="mop_ars_behavior",
        name="Mop – ARS behavior",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "no_mop", "extended", "standard", "deep",
            "dirty_pause", "dry", "wash",
            "dirty_pause_dry", "dirty_pause_wash", "dry_wash",
            "dirty_pause_dry_wash", "unknown",
        ],
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "rankOverlap" in s or "padDryAllowed" in s,
        value_fn=_mop_behavior,
    ),
    # State is "unknown" on pre-v1.7 installs until the first reset is performed.

    RoombaSensorDescription(
        key="filter_last_replaced",
        translation_key="filter_last_replaced",
        name="Maintenance – Filter last replaced",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.filter_reset_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.filter_reset_at
            )
            else None
        ),
    ),
    RoombaSensorDescription(
        key="brush_last_replaced",
        translation_key="brush_last_replaced",
        name="Maintenance – Brushes last replaced",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # STILL is_mop, NOT is_braava -- and that is a store limitation,
        # not an oversight. MaintenanceStore has ONE slot for this
        # (`brush_*`), used for a brush or a pad depending on the robot.
        # A Combo has both, so switching this gate would give it two
        # sensors reading the same number, which is worse than one
        # sensor that is at least unambiguous.
        #
        # The filter gates below DID move: the filter has its own store
        # slot, and a Combo definitely has a filter.
        filter_fn=lambda s: not capabilities.of_state(s).has_pad,  # Braava uses pad_last_replaced
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.brush_reset_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.brush_reset_at
            )
            else None
        ),
    ),
    RoombaSensorDescription(
        key="pad_last_replaced",
        translation_key="pad_last_replaced",
        name="Maintenance – Pad last replaced",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: capabilities.of_state(s).has_pad,  # Braava only — same store slot as brush
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.brush_reset_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.brush_reset_at
            )
            else None
        ),
    ),
    RoombaSensorDescription(
        key="battery_last_replaced",
        translation_key="battery_last_replaced",
        name="Maintenance – Battery last replaced",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.battery_reset_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.battery_reset_at
            )
            else None
        ),
    ),

    # ── IA74-MAINT (v2.7.0) — calendar-based inspect timestamps ──────────────
    # Wheel module, charging contacts, and bin are cleaned on a calendar cadence
    # rather than an hours-of-use basis.  These sensors expose the last-cleaned
    # wall-clock timestamp so dashboards and reminders can be built from them.

    RoombaSensorDescription(
        key="wheel_last_cleaned",
        translation_key="wheel_last_cleaned",
        entity_registry_enabled_default=False,
        name="Maintenance – Wheel last cleaned",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.wheel_cleaned_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.wheel_cleaned_at
            )
            else None
        ),
        # No available_fn: it repeated the value_fn's own condition
        # verbatim. Never having cleaned this part is a missing value,
        # not an unreachable robot -- the value_fn already returns None
        # for both an absent store and an unset timestamp.
    ),
    RoombaSensorDescription(
        key="contact_last_cleaned",
        translation_key="contact_last_cleaned",
        entity_registry_enabled_default=False,
        name="Maintenance – Contacts last cleaned",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.contact_cleaned_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.contact_cleaned_at
            )
            else None
        ),
        # Same as wheel_last_cleaned above.
    ),
    RoombaSensorDescription(
        key="bin_last_cleaned",
        translation_key="bin_last_cleaned",
        entity_registry_enabled_default=False,
        name="Maintenance – Bin last cleaned",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: (
            dt_util.parse_datetime(
                e._config_entry.runtime_data.maintenance_store.bin_cleaned_at
            )
            if (
                e._config_entry.runtime_data.maintenance_store
                and e._config_entry.runtime_data.maintenance_store.bin_cleaned_at
            )
            else None
        ),
        # Same as wheel_last_cleaned above.
    ),
    # 4.3.2 — when the next cleaning is due, by iRobot's calendar (see
    # CARE_TASKS). One sensor for all tasks rather than six: the state is
    # the one date that matters, the attributes say which task and list
    # the rest. Enabled by default -- it is the reminder.
    RoombaSensorDescription(
        key="next_care",
        translation_key="next_care",
        name="Maintenance – Next cleaning due",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda e: _next_care_value(e),
        extra_attributes_fn=lambda e: _next_care_attributes(e),
    ),

    # ── v1.8.0 L1 — Mission Log ───────────────────────────────────────────────

    RoombaSensorDescription(
        key="clean_streak",
        translation_key="clean_streak",
        name="Missions – Clean streak",
        # A COUNT, NOT A MEASUREMENT.
        #
        # @chairstacker's graph showed `9.89725` for a streak of days.
        # `MEASUREMENT` tells Home Assistant the value is continuous, so
        # it draws a line between samples and every point on that line
        # is a value nothing ever reported.
        #
        # `TOTAL` states the value stands until it changes.
        state_class=SensorStateClass.TOTAL,
        entity_category=EntityCategory.DIAGNOSTIC,  # PRIMARY-SLIM (v3.1.0): pure statistic, not daily-use
        value_fn=lambda e: _mission_store_value(e, lambda s: s.clean_streak()),
    ),
    RoombaSensorDescription(
        key="last_mission_team_id",
        translation_key="last_mission_team_id",
        name="Missions – Last team ID",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # niche — Imprint Link team-clean users only
        value_fn=lambda e: _mission_store_value(e, _last_mission_team_id),
    ),
    RoombaSensorDescription(
        key="missions_last_30d",
        translation_key="missions_last_30d",
        name="Missions – Last 30 days",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _mission_store_value(
            e,
            lambda s: len(
                {
                    base
                    for r in s.query(30, result=s.FINISHED_RESULTS)
                    if (base := s.base_mission_id(r.get("id")))
                }
            )
            + sum(
                1 for r in s.query(30, result=s.FINISHED_RESULTS)
                if not s.base_mission_id(r.get("id"))
            ),
        ),
    ),
    RoombaSensorDescription(
        key="completion_rate_30d",
        translation_key="completion_rate_30d",
        name="Missions – Completion rate",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _mission_store_value(e, _completion_rate_30d),
    ),
    RoombaSensorDescription(
        key="area_cleaned_today",
        translation_key="area_cleaned_today",
        name="Missions – Area cleaned today",
        # WITHOUT device_class HOME ASSISTANT CANNOT CONVERT.
        #
        # @chairstacker (#69): his HA is on imperial and his iRobot app
        # shows square feet, but this read square metres regardless.
        # The unit was declared and the value converted correctly -- HA
        # just had nothing to tell it what kind of quantity this is, so
        # it displayed the native unit as-is.
        #
        # With AREA set, HA converts to the user's own unit system. That
        # is the setting that should win: the iRobot account's "Metric
        # Units" switch is not in the data we receive, and overriding a
        # Home Assistant preference from a vendor account setting would
        # be wrong even if it were.
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,  # reclassified DIAG→MAIN (v2.6.0)
        # A MODEL FILTER, not a capability check. `area_cleaned_today`
        # reads `area_sqft` out of the mission archive and needs no
        # position at all -- `has_pose` is standing in for "not a
        # 600-series", which is what the original comment meant.
        #
        # It works, and it is not what it says. `cap.pose` is also
        # unreliable: an S9+ on soho and an i7 on lewis both report 2
        # and never send a position (@ScenicSystemsLLC, @pk-1966).
        # Nothing breaks here because this sensor does not use one.
        filter_fn=lambda s: capabilities.of_state(s).pose_claimed,
        value_fn=lambda e: _mission_store_value(e, _area_cleaned_today),
    ),
    RoombaSensorDescription(
        key="last_mission_result",
        translation_key="last_mission_result",
        name="Missions – Last result",
        entity_category=None,  # reclassified DIAG→MAIN (v2.6.0)
        value_fn=lambda e: _mission_store_value(
            e, lambda s: s.latest().get("result") if s.latest() else None
        ),
        # No available_fn: "no mission recorded yet" is a missing value,
        # not an unreachable robot. `_mission_store_value` already returns
        # None for both an absent store and an empty record list, so the
        # sensor reads `unknown` until the first mission finishes. The
        # earlier guard reported `unavailable`, which orphan-entity
        # tooling lists as broken on every fresh install (nareso).
        # See the note on available_fn in RoombaSensorDescription.
    ),
    RoombaSensorDescription(
        key="last_mission_duration",
        device_class=SensorDeviceClass.DURATION,
        translation_key="last_mission_duration",
        name="Missions – Last duration",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _mission_store_value(
            e, lambda s: s.latest().get("duration_min") if s.latest() else None
        ),
        # No available_fn: "no mission recorded yet" is a missing value,
        # not an unreachable robot. `_mission_store_value` already returns
        # None for both an absent store and an empty record list, so the
        # sensor reads `unknown` until the first mission finishes. The
        # earlier guard reported `unavailable`, which orphan-entity
        # tooling lists as broken on every fresh install (nareso).
        # See the note on available_fn in RoombaSensorDescription.
    ),
    RoombaSensorDescription(
        key="last_mission_area",
        translation_key="last_mission_area",
        name="Missions – Last area",
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=1,
        # NO state_class ON PURPOSE.
        #
        # Long-term statistics are left off because the reporter was
        # asked and said he did not want them. A value that jumps to
        # each new mission's figure has no meaningful mean anyway, and
        # adding the class later is easy while removing it breaks
        # whatever has already recorded against it.
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _last_mission_area_m2(e),
        # No available_fn: "no mission recorded yet" is a missing value,
        # not an unreachable robot. `_mission_store_value` already returns
        # None for both an absent store and an empty record list, so the
        # sensor reads `unknown` until the first mission finishes. The
        # earlier guard reported `unavailable`, which orphan-entity
        # tooling lists as broken on every fresh install (nareso).
        # See the note on available_fn in RoombaSensorDescription.
    ),

    # ── v1.8.0 L3 — Error Intelligence ───────────────────────────────────────

    RoombaSensorDescription(
        key="last_error_code",
        translation_key="last_error_code",
        name="Error – Last code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last_error_code_value,
        # No available_fn: same as last_error_at -- never having errored
        # is not unreachability. `_last_error_code_value` returns None.
    ),
    RoombaSensorDescription(
        key="last_error_at",
        translation_key="last_error_at",
        name="Error – Last time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last_error_at_value,
        # No available_fn: a robot that has never errored is a robot in
        # good health, not one we cannot reach. `_last_error_at_value`
        # already returns None, so this reads `unknown` until the first
        # error -- which on a reliable robot may be never, and that is
        # exactly the case the old guard made look broken.
    ),
    RoombaSensorDescription(
        key="last_error_zone",
        translation_key="last_error_zone",
        name="Error – Last zone",
        entity_category=EntityCategory.DIAGNOSTIC,
        # No filter_fn — created for all robots.
        # SMART: resolved from lastCommand.regions at mission start.
        # EPHEMERAL: resolved from ZoneStore at mission start.
        value_fn=lambda e: e._config_entry.runtime_data.last_error_zone,
        # Same as last_error_at above: no error yet is a missing value.
    ),
    RoombaSensorDescription(
        key="stuck_count_30d",
        translation_key="stuck_count_30d",
        name="Error – Stuck events (30 days)",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _mission_store_value(
            e, lambda s: len(s.query(30, result=s.STUCK_RESULTS))
        ),
    ),
    RoombaSensorDescription(
        key="problem_zone",
        translation_key="problem_zone",
        name="Error – Problem zone",
        entity_category=EntityCategory.DIAGNOSTIC,
        # Same again: `problem_zone` reads stuck records from the
        # mission store, not positions. `has_pose` excludes the
        # 600-series, which is the actual intent.
        filter_fn=lambda s: capabilities.of_state(s).pose_claimed,
        value_fn=_problem_zone_value,
        # No available_fn: no robot has got stuck in the last 30 days is
        # good news, not an unreachable robot. `_problem_zone_value`
        # already returns None. The old guard also ran a 30-day store
        # query on every availability check, which the value function
        # then repeated.
    ),

    # ── v3.0.0 L3-FIX — Consecutive anomalous missions ────────────────────────
    #
    # Exposes MissionStore.consecutive_anomalous as a standalone sensor.
    # Disabled by default — only the companion Card and Automations consume it.
    # Card C5-ANOMALY banner triggers at ≥3 (two consecutive anomalies can be
    # coincidence; three are a pattern).
    RoombaSensorDescription(
        key="consecutive_mission_anomalies",
        translation_key="consecutive_mission_anomalies",
        name="Error – Consecutive anomalous missions",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: (
            e._config_entry.runtime_data.mission_store.consecutive_anomalous
            if e._config_entry.runtime_data.mission_store is not None
            else None
        ),
        # No available_fn: whether this generation gets a mission_store
        # is our own wiring, not robot reachability. The value_fn already
        # guards the same condition.
        # v3.2.0 ANOMALY-EXPLAIN — surfaces the mission id to pass straight
        # into the explain_mission service/REST endpoint, so the card (or
        # an automation) doesn't need to separately query mission history
        # just to find out which mission this count is even about.
        extra_attributes_fn=lambda e: (
            {"last_mission_id": (
                (e._config_entry.runtime_data.mission_store.latest() or {}).get("id")
                if e._config_entry.runtime_data.mission_store is not None
                else None
            )}
            if e._config_entry.runtime_data.mission_store is not None
            and e._config_entry.runtime_data.mission_store.latest() is not None
            else {}
        ),
    ),

    # ── v1.8.0 L6 — Presence Analytics ───────────────────────────────────────

    RoombaSensorDescription(
        key="presence_clean_opportunities_7d",
        translation_key="presence_clean_opportunities_7d",
        name="Presence – Clean opportunities (7 days)",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _presence_opportunities(e, 7),
    ),
    RoombaSensorDescription(
        key="presence_clean_utilisation_7d",
        translation_key="presence_clean_utilisation_7d",
        name="Presence – Clean utilization (7 days)",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _presence_utilisation(e, 7),
    ),
    RoombaSensorDescription(
        key="next_likely_clean_window",
        translation_key="next_likely_clean_window",
        name="Presence – Next clean window",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_next_likely_clean_window,
    ),



    # ── v1.9.0 L4 — Wear Intelligence ────────────────────────────────────────

    RoombaSensorDescription(
        key="filter_wear_rate",
        translation_key="filter_wear_rate",
        name="Maintenance – Filter wear rate",
        native_unit_of_measurement="h/day",
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_FILTER,
        filter_fn=lambda s: capabilities.of_state(s).has_brushes,
        value_fn=partial(_consumable_wear_rate, role=IROBOT_PART_ROLE_FILTER),
    ),
    RoombaSensorDescription(
        key="brush_wear_rate",
        translation_key="brush_wear_rate",
        name="Maintenance – Brush wear rate",
        native_unit_of_measurement="h/day",
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_MAIN_BRUSH,
        filter_fn=lambda s: not capabilities.of_state(s).has_pad,
        value_fn=partial(_consumable_wear_rate, role=IROBOT_PART_ROLE_MAIN_BRUSH),
    ),
    RoombaSensorDescription(
        key="pad_wear_rate",
        translation_key="pad_wear_rate",
        name="Maintenance – Pad wear rate",
        native_unit_of_measurement="h/day",
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_MAIN_BRUSH,
        filter_fn=lambda s: capabilities.of_state(s).has_pad,
        value_fn=partial(_consumable_wear_rate, role=IROBOT_PART_ROLE_MAIN_BRUSH),
    ),
    RoombaSensorDescription(
        key="filter_days_until_due",
        device_class=SensorDeviceClass.DURATION,
        translation_key="filter_days_until_due",
        name="Maintenance – Filter days until due",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        role=IROBOT_PART_ROLE_FILTER,
        filter_fn=lambda s: capabilities.of_state(s).has_brushes,
        value_fn=partial(_consumable_days_until_due, role=IROBOT_PART_ROLE_FILTER),
    ),
    RoombaSensorDescription(
        key="brush_days_until_due",
        device_class=SensorDeviceClass.DURATION,
        translation_key="brush_days_until_due",
        name="Maintenance – Brush days until due",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        role=IROBOT_PART_ROLE_MAIN_BRUSH,
        filter_fn=lambda s: not capabilities.of_state(s).has_pad,
        value_fn=partial(_consumable_days_until_due, role=IROBOT_PART_ROLE_MAIN_BRUSH),
    ),
    RoombaSensorDescription(
        key="pad_days_until_due",
        device_class=SensorDeviceClass.DURATION,
        translation_key="pad_days_until_due",
        name="Maintenance – Pad days until due",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_MAIN_BRUSH,
        filter_fn=lambda s: capabilities.of_state(s).has_pad,
        value_fn=partial(_consumable_days_until_due, role=IROBOT_PART_ROLE_MAIN_BRUSH),
    ),
    RoombaSensorDescription(
        key="side_brush_wear_rate",
        translation_key="side_brush_wear_rate",
        name="Maintenance – Side brush wear rate",
        native_unit_of_measurement="h/day",
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_SIDE_BRUSH,
        filter_fn=lambda s: capabilities.of_state(s).has_brushes,
        value_fn=partial(_consumable_wear_rate, role=IROBOT_PART_ROLE_SIDE_BRUSH),
    ),
    RoombaSensorDescription(
        key="clean_base_bag_wear_rate",
        translation_key="clean_base_bag_wear_rate",
        name="Maintenance – Clean Base bag wear rate",
        native_unit_of_measurement="h/day",
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        role=IROBOT_PART_ROLE_CLEAN_BASE_BAG,
        filter_fn=lambda s: capabilities.of_state(s).has_clean_base,
        value_fn=partial(_consumable_wear_rate, role=IROBOT_PART_ROLE_CLEAN_BASE_BAG),
    ),
    RoombaSensorDescription(
        key="side_brush_days_until_due",
        device_class=SensorDeviceClass.DURATION,
        translation_key="side_brush_days_until_due",
        name="Maintenance – Side brush days until due",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        role=IROBOT_PART_ROLE_SIDE_BRUSH,
        filter_fn=lambda s: capabilities.of_state(s).has_brushes,
        value_fn=partial(_consumable_days_until_due, role=IROBOT_PART_ROLE_SIDE_BRUSH),
    ),
    RoombaSensorDescription(
        key="clean_base_bag_days_until_due",
        device_class=SensorDeviceClass.DURATION,
        translation_key="clean_base_bag_days_until_due",
        name="Maintenance – Clean Base bag days until due",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        role=IROBOT_PART_ROLE_CLEAN_BASE_BAG,
        filter_fn=lambda s: capabilities.of_state(s).has_clean_base,
        value_fn=partial(
            _consumable_days_until_due, role=IROBOT_PART_ROLE_CLEAN_BASE_BAG
        ),
    ),
    # ── v1.9.0 Device Intelligence ───────────────────────────────────────────
    # opt-in (entity_registry_enabled_default=False): lifetime diagnostic
    # counters and static hardware values. Useful for power users and
    # debugging but not relevant for daily automations.

    RoombaSensorDescription(
        key="battery_capacity_mah",
        translation_key="battery_capacity_mah",
        name="Battery capacity",
        native_unit_of_measurement="mAh",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_estcap_to_mah,   # RF0: divides by BMS scale for 9-series
    ),
    RoombaSensorDescription(
        key="nav_panics",
        translation_key="nav_panics",
        name="Navigation – Panic events",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nPanics" in (s.get("bbrun") or {}),
        value_fn=lambda e: e.run_stats.get("nPanics"),
    ),
    RoombaSensorDescription(
        key="cliff_events_front",
        translation_key="cliff_events_front",
        name="Cliff events – Front",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nCliffsF" in (s.get("bbrun") or {}),
        value_fn=lambda e: e.run_stats.get("nCliffsF"),
    ),
    RoombaSensorDescription(
        key="cliff_events_rear",
        translation_key="cliff_events_rear",
        name="Cliff events – Rear",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nCliffsR" in (s.get("bbrun") or {}),
        value_fn=lambda e: e.run_stats.get("nCliffsR"),
    ),

    # FIELD-SENSORS (v2.8.0) — 5 additional diagnostic sensors from 3-robot
    # MQTT field analysis (nCliffsF / nCliffsR / nPanics already above).
    #
    # Navigation subsystem (bbnav) — 9-series only, absent on i/s/j-series:
    # `aMtrack` IS THE LAST MISSION'S `mTrk`, half an hour late: equal in
    # every recording of an i, j or m robot, about 1800 s after
    # `mssnNavStats` had it (@ScenicSystemsLLC, #229, whose log read it at
    # mission end and got the mission before). It says how well the robot
    # tracked, not how good its landmarks were; the key keeps the old word.
    RoombaSensorDescription(
        key="nav_landmark_quality",
        translation_key="nav_landmark_quality",
        name="Navigation – Tracking quality",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "aMtrack" in (s.get("bbnav") or {}),
        value_fn=lambda e: e.nav_stats.get("aMtrack"),
    ),
    RoombaSensorDescription(
        key="nav_good_landmarks",
        translation_key="nav_good_landmarks",
        name="Navigation – Good landmarks",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nGoodLmrks" in (s.get("bbnav") or {}),
        value_fn=lambda e: e.nav_stats.get("nGoodLmrks"),
    ),
    # Run statistics (bbrun / runtimeStats) — i/s-series only, absent on 9-series:
    RoombaSensorDescription(
        key="optical_dirt_detections",
        translation_key="optical_dirt_detections",
        name="Optical dirt detections",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: (
            "nOpticalDD" in (s.get("bbrun") or {})
            or "nOpticalDD" in (s.get("runtimeStats") or {})
        ),
        value_fn=lambda e: e.run_stats.get("nOpticalDD"),
    ),
    RoombaSensorDescription(
        key="piezo_dirt_detections",
        translation_key="piezo_dirt_detections",
        name="Piezo dirt detections",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: (
            "nPiezoDD" in (s.get("bbrun") or {})
            or "nPiezoDD" in (s.get("runtimeStats") or {})
        ),
        value_fn=lambda e: e.run_stats.get("nPiezoDD"),
    ),
    RoombaSensorDescription(
        key="nav_orientations",
        translation_key="nav_orientations",
        name="Navigation – Orientations",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: (
            "nOrients" in (s.get("bbrun") or {})
            or "nOrients" in (s.get("runtimeStats") or {})
        ),
        value_fn=lambda e: e.run_stats.get("nOrients"),
    ),

    # DOCK-HEALTH (v2.8.0) — dock contact health counters from bbchg.
    # Field confirmed present on i/s-series (lewis/soho firmware) and
    # some 9-series firmware variants. The repair thresholds are
    # conservative heuristics, with no calibration planned (the COMM-A
    # community benchmark was dropped); a field report moves them.
    RoombaSensorDescription(
        key="dock_contact_chatters",
        translation_key="dock_contact_chatters",
        name="Dock – Contact chatters",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nChatters" in (s.get("bbchg") or {}),
        value_fn=lambda e: e.dock_stats.get("nChatters"),
    ),
    RoombaSensorDescription(
        key="dock_knockoffs",
        translation_key="dock_knockoffs",
        name="Dock – Knockoffs",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nKnockoffs" in (s.get("bbchg") or {}),
        value_fn=lambda e: e.dock_stats.get("nKnockoffs"),
    ),
    RoombaSensorDescription(
        key="dock_charge_aborts",
        translation_key="dock_charge_aborts",
        name="Dock – Charge aborts",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        filter_fn=lambda s: "nAborts" in (s.get("bbchg") or {}),
        value_fn=lambda e: e.dock_stats.get("nAborts"),
    ),

    # F5d -- battery capacity retention (% of baseline estCap)
    RoombaSensorDescription(
        key="battery_capacity_retention",
        translation_key="battery_capacity_retention",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_battery_capacity_retention,
    ),

    # F5g -- estimated battery end-of-life (days remaining until 65% threshold)
    # SEN2 (v2.7.0): state_class removed — this is a heuristic prediction, not
    # a physical measurement. HA should not build long-term statistics from it.
    RoombaSensorDescription(
        key="estimated_battery_eol",
        translation_key="estimated_battery_eol",
        name="Maintenance – Est. battery end of life",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_estimated_battery_eol,
        # No available_fn: it called _estimated_battery_eol() a second
        # time purely to ask whether the first call would return None.
        # The value_fn returning None is the same answer, reported as
        # `unknown` -- correct for "not enough history yet".
    ),

    # F6g -- consecutive clean skips counter (diagnostic).
    # Reads from MaintenanceStore via _config_entry.runtime_data — the standard
    # HA pattern for RoombaSensor value_fn accessing integration-level storage.
    # Guarded defensively: sensor is created before storage is confirmed non-None.
    RoombaSensorDescription(
        key="consecutive_clean_skips",
        translation_key="consecutive_clean_skips",
        name="Performance – Consecutive clean skips",
        # A COUNT, NOT A MEASUREMENT.
        #
        # @chairstacker's graph showed `9.89725` for a streak of days.
        # `MEASUREMENT` tells Home Assistant the value is continuous, so
        # it draws a line between samples and every point on that line
        # is a value nothing ever reported.
        #
        # `TOTAL` states the value stands until it changes.
        state_class=SensorStateClass.TOTAL,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda e: (
            e._config_entry.runtime_data.maintenance_store.consecutive_skips
            if (
                hasattr(e, "_config_entry")
                and e._config_entry.runtime_data is not None
                and e._config_entry.runtime_data.maintenance_store is not None
            )
            else None
        ),
    ),
)

# LEAN ON A NEW INSTALLATION (4.5.0, E2). When a part was last replaced,
# how fast it wears and how many days are left are attributes of the part
# sensors and entries of the maintenance status now; their own entities
# are created disabled. Only a first registration reads this, so an
# installation from before keeps them as they are -- Configure →
# Maintenance can hide them there.
SENSORS = tuple(
    replace(description, entity_registry_enabled_default=False)
    if description.key in MAINTENANCE_DIAGNOSTIC_KEYS else description
    for description in SENSORS
)
#: Sensors whose value comes from `mission_store` rather than from the
#: MQTT delta that triggers their recompute.
#:
#: Kept as an explicit list rather than derived: the filter above groups
#: these keys by which delta key wakes them, which is a different
#: question from where they read.
_MISSION_STORE_SENSORS: frozenset[str] = frozenset({
    "clean_streak", "missions_last_30d", "completion_rate_30d",
    "area_cleaned_today", "last_mission_result", "last_mission_duration",
    "stuck_count_30d", "problem_zone",
    "last_error_code", "last_error_at", "last_error_zone",
})

class RoombaSensor(IRobotEntity, RestoreSensor):
    """A sensor entity for Roomba+, driven by the EntityDescription pattern."""

    #: LIFETIME COUNTERS, KEPT ACROSS A RESTART (4.6.0, #240).
    #:
    #: These read the robot's own lifetime blocks (`bbrun`, `bbmssn`,
    #: `bbchg3`, `batInfo`), which change only while it runs. A 600 does
    #: not send them again when Home Assistant reconnects; it sends them
    #: with its next mission (@tankdeer, R694020: *Total time* and the
    #: other counters read Unknown after every restart, for days on a
    #: robot that runs twice a week). Until the robot reports the block
    #: again, these show the value they had before the restart -- which is
    #: the robot's value, since nothing changed it in between. A real
    #: reading replaces it at once.
    #:
    #: NOT FOR ANYTHING LIVE: battery, phase, signal, per-mission figures
    #: are not here. A stale battery level is wrong; a lifetime count from
    #: before the restart is not.
    _KEPT_ACROSS_RESTARTS = frozenset({
        "total_cleaning_time", "total_cleaned_area", "average_mission_time",
        "total_missions", "successful_missions", "canceled_missions",
        "failed_missions", "lifetime_completion_rate",
        "battery_cycles", "battery_cycle_count_bms",
        "scrubs_count", "nav_panics", "cliff_events_front", "cliff_events_rear",
        "optical_dirt_detections", "piezo_dirt_detections", "nav_orientations",
    })
    _kept_value: StateType | dt_stdlib.datetime = None

    entity_description: RoombaSensorDescription

    def __init__(
        self,
        roomba: Any,
        blid: str,
        description: RoombaSensorDescription,
        config_entry: RoombaConfigEntry,
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self.entity_description = description
        self._live_state = description.live_state
        self._shows_maintenance = description.remaining is True
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        self._unsub_tick: Callable[[], None] | None = None

    @property
    def suggested_object_id(self) -> str:
        """Override: use description key directly (more explicit than uid-strip)."""
        return self.entity_description.key


    # ── Countdown tick for recharge/expire minute sensors ────────────────────
    # iRobot firmware sends rechrgTm / expireTm at recharge start and does
    # not push further cleanMissionStatus updates during charging.  Without a
    # periodic tick the sensor value stays frozen at the initial reading.
    # We schedule a 60-second interval whenever the sensor is enabled so the
    # value decrements correctly, matching what the iRobot app displays.
    #
    # "ONCE" WAS TOO STRONG, and a millisecond-resolution capture shows why
    # (@AlakazipLabs, i3, daredevil 2.6.0). The field is reported PER PHASE,
    # not once: it carries the deadline in every `charge` message and 0 in
    # every `hmMidMsn` or `run` message, alternating within a 383 ms phase
    # bounce at the recharge and again an hour later at the resume. The
    # VALUE stays constant across both -- recharge arrival plus 5,399 s, so
    # 90 minutes -- which is what makes the tick the right mechanism: the
    # deadline does not move, only the reporting comes and goes.
    #
    # The robot resumed 31 minutes inside its own deadline, at 79% battery.
    # Whether the timer is genuinely re-armed on each flap or merely
    # reported differently by phase is not visible from the shadow.

    _TICK_SENSORS = frozenset({"mission_recharge_minutes", "mission_expire_minutes"})

    #: Sensors whose value depends on what day it is, and therefore go
    #: stale at midnight without anything happening to the robot.
    #:
    #: @chairstacker (#78): "Area cleaned today" kept yesterday's figure
    #: past midnight, and a reload cleared it. That pairing is the whole
    #: diagnosis -- the calculation was always right, because it reads
    #: today's date on every call. Nothing called it. The value comes
    #: from `mission_store`, which is written at mission end, so between
    #: the last run of one day and the first of the next there is no
    #: event to recompute on. A reload recomputes everything, which is
    #: why that worked.
    #:
    #: A 60-second tick like _TICK_SENSORS would also fix it, and would
    #: mean 1,440 recomputations a day to catch one moment. A single
    #: scheduled callback at 00:00 local is the same result for the work
    #: of one.
    #:
    #: THREE SENSORS, NOT ONE. `area_cleaned_today` was the reported
    #: symptom; the other two share the mechanism and nobody had noticed
    #: because their failure is quieter still:
    #:
    #:   clean_streak      After 13 days of daily missions and one day
    #:                     off, this stays at 13 instead of dropping to
    #:                     0 -- and then jumps to 1 the moment the next
    #:                     mission ends, so the break is never visible.
    #:                     @chairstacker again, and he had to run the
    #:                     experiment to find it.
    #:   battery_age_days  Wrong by one from every midnight until the
    #:                     next unrelated state write. Nobody would ever
    #:                     report this; it is simply quietly stale.
    #:
    #: The pattern is worth naming: a value derived from TODAY'S DATE has
    #: no event of its own. Everything else here recomputes because
    #: something happened to the robot. These change because time passed,
    #: which is not something the robot reports.
    _MIDNIGHT_SENSORS = frozenset({
        "area_cleaned_today",
        "clean_streak",
        "battery_age_days",
    })

    async def async_added_to_hass(self) -> None:
        """Register MQTT callback and start the 60-second countdown tick."""
        await super().async_added_to_hass()

        if self.entity_description.key in self._KEPT_ACROSS_RESTARTS:
            last = await self.async_get_last_sensor_data()
            kept = last.native_value if last is not None else None
            # A restored number comes back as a number; anything else is
            # not a count and is not kept.
            self._kept_value = kept if isinstance(kept, (int, float)) else None

        # MISSION-STORE SENSORS REFRESH ON THE STORE, NOT ONLY ON A DELTA.
        #
        # `new_state_filter` gates these on `cleanMissionStatus` being in
        # the incoming MQTT delta, but their VALUE comes from
        # `mission_store` -- and the store is written on mission-end
        # processing, which is debounced: an ambiguous end phase needs
        # two consecutive signals plus a minimum hold. So the delta that
        # triggers a recompute can arrive before the record it should
        # display exists.
        #
        # With a gap between missions the next delta cleans that up. Back
        # to back, the next delta belongs to the NEXT mission and the
        # previous one is never shown. That is @scenicsystemsllc's
        # report, and his framing was right: source-consistent, not
        # captured.
        #
        # He proposed that a fast second mission could arrive on a delta
        # omitting `cleanMissionStatus`. That is also possible and needs
        # a captured payload to tell apart. THIS FIX MAKES BOTH MOOT:
        # `EVENT_MISSION_COMPLETED` fires after the store write, so the
        # refresh trigger and the value source finally agree.
        if self.entity_description.key in _MISSION_STORE_SENSORS:
            self.async_on_remove(
                self.hass.bus.async_listen(
                    EVENT_MISSION_COMPLETED, self._async_mission_completed
                )
            )

        if self.entity_description.key in self._TICK_SENSORS:
            self._unsub_tick = async_track_time_interval(
                self.hass,
                self._async_tick,
                dt_stdlib.timedelta(seconds=60),
            )

        if self.entity_description.key in self._MIDNIGHT_SENSORS:
            # LOCAL midnight, which is what `dt_util.now().date()` in the
            # value function rolls over on. Tracking UTC would fire at
            # the wrong moment for everyone outside it -- and the tester
            # who found this is on UTC-7.
            self.async_on_remove(
                async_track_time_change(
                    self.hass,
                    self._async_day_rolled_over,
                    hour=0,
                    minute=0,
                    second=0,
                )
            )

    @callback
    def _async_mission_completed(self, event: Any) -> None:
        """Recompute when the mission store gains a record.

        Filtered by entry: one household can hold several robots, and a
        mission ending on one says nothing about the others' counters.
        """
        if event.data.get("entry_id") != getattr(
            self._config_entry, "entry_id", None
        ):
            return
        self.schedule_update_ha_state(force_refresh=True)

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the countdown tick when the entity is removed."""
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None

    @callback
    def _async_day_rolled_over(self, _now: dt_stdlib.datetime) -> None:
        """Recompute a day-scoped sensor when the date changes."""
        self.async_write_ha_state()

    @callback
    def _async_tick(self, _now: dt_stdlib.datetime) -> None:
        """Re-evaluate native_value every 60 s so the countdown decrements live.

        async_write_ha_state() would be a no-op if HA thinks the state has not
        changed.  schedule_update_ha_state(force_refresh=True) forces HA to
        re-read native_value and unconditionally push the new value to the
        state machine, which is what we need for the minute countdown.
        """
        self.schedule_update_ha_state(force_refresh=True)

    @property
    def available(self) -> bool:
        """Return False when available_fn signals sensor not applicable right now."""
        if self.entity_description.available_fn is not None:
            if not self.entity_description.available_fn(self):
                return False
        return super().available

    @property
    def native_value(self) -> StateType | dt_stdlib.datetime:
        key = self.entity_description.key
        options = self._config_entry.options
        store = self._config_entry.runtime_data.maintenance_store

        # CLOUD FIRST, WHERE THERE IS CLOUD. iRobot tracks all four
        # consumables itself, in robot runtime minutes, and the official
        # app's maintenance tiles read that counter. When it is available
        # it is simply better than anything derivable locally: it survives
        # reinstalls, and it already accounts for replacements confirmed
        # in the app before this integration existed. The local reset
        # baseline is the fallback for every role alike when the cloud has
        # nothing to say.
        role = self.entity_description.role
        if self.entity_description.remaining is True and role is not None:
            # ONE CALCULATION (4.5.0): the maintenance model's. This took
            # the hour option or the global default and skipped the
            # series profile the due check used, so a 980 counted down
            # from 52 hours and was due at its profile's figure.
            current_hr = lifetime_hours({"bbrun": self.run_stats})
            if store:
                return store.role_remaining_hours(role, current_hr, options)
            spec = CONSUMABLE_ROLES[role]
            threshold = (
                options.get(spec.conf_key, spec.default_hours)
                if spec.conf_key is not None else spec.default_hours
            )
            return int(max(0, threshold - current_hr))

        if key == "next_clean":
            return self._calc_next_clean()

        value = self.entity_description.value_fn(self)
        if value is None and key in self._KEPT_ACROSS_RESTARTS:
            # Not reported since the restart: the count from before it.
            return self._kept_value

        # F6b — cache battery retention value to RoombaData
        if key == "battery_capacity_retention":
            data = self._config_entry.runtime_data
            data.battery_retention_value = (
                float(value) if isinstance(value, (int, float, str)) else None
            )

        # F6f — battery contact / bus-communication anomaly check, fed
        # directly from the same batPct value this sensor exposes (no
        # separate caching needed — the check function reads state itself).
        elif key == "battery":
            if hasattr(self.hass, "is_running") and self.hass.is_running:
                from .repairs import async_check_battery_contact_issue
                self._config_entry.async_create_task(
                    self.hass,
                    async_check_battery_contact_issue(self.hass, self._config_entry),
                    name="roomba_plus_f6f_battery_contact_check",
                )

        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose sensor-specific attributes used by the Lovelace card."""
        key = self.entity_description.key
        # v2.7.1: extra_attributes_fn takes priority over generic attribute logic
        extra_fn = self.entity_description.extra_attributes_fn
        if extra_fn is not None:
            return extra_fn(self)
        # v1.7.0 L2: threshold_hours/max_hours for consumable remaining
        # sensors — independent of each other, so a cloud-only role like
        # side_brush/clean_base_bag can report max_hours with no
        # threshold_hours at all.
        threshold = self.entity_description.threshold_fn(self)
        max_hours = self.entity_description.max_hours_fn(self)
        if threshold is not None or max_hours is not None:
            attrs: dict[str, Any] = {}
            if threshold is not None:
                attrs["threshold_hours"] = threshold
            if max_hours is not None:
                attrs["max_hours"] = max_hours
            # THE MANUFACTURER'S GUIDE for this part (4.2.19), joined by
            # the part id of the account's counter for this role. Only
            # with the iRobot account: without it there is no part id.
            role = getattr(self.entity_description, "consumable_role", None)
            store = getattr(self._config_entry.runtime_data, "maintenance_store", None)
            if role and store is not None:
                record = store.cloud_part_by_role(role)
                guide = guide_url_for(
                    self._config_entry.runtime_data,
                    record.get("part_id") if isinstance(record, dict) else None,
                )
                if guide:
                    attrs["guide_url"] = guide
            attrs.update(_maintenance_item_attributes(self, role))
            if role and store is not None:
                # WHERE THE NUMBER COMES FROM, and what iRobot says in
                # months (4.3.2): the hours count use, the months assume
                # it -- shown side by side so neither is mistaken for
                # the other.
                attrs["interval_source"] = store.interval_source(
                    role, self._config_entry.options
                )
                months = replacement_guidance_months(
                    (getattr(self, "vacuum_state", None) or {}).get("sku"), role
                )
                if months is not None:
                    attrs["replace_every_months"] = list(months)
            return attrs
        # v1.8.0 L3: description + action for last_error_code
        # v3.4.1: localised via hass.config.language, falls back to English
        if key == "last_error_code":
            code = self.native_value
            if code is not None:
                state = getattr(self, "vacuum_state", None) or {}
                # A Prime robot's code is read in the Prime app's table
                # (review before 4.8.0, F6): this sensor is on both.
                prime = getattr(
                    getattr(self._config_entry.runtime_data, "connection_type", None),
                    "name", None,
                ) == "CLOUD_ONLY"
                catalogue = get_localized_error_entry(
                    int(code), self.hass.config.language,  # type: ignore[arg-type]
                    prime=prime,
                    sku=state.get("sku"),
                    clean_base=capabilities.of_state(state).has_clean_base,
                    robot_name=self._config_entry.title,
                )
                attrs_error: dict[str, Any] = {
                    "description": catalogue.get("description", ""),
                    "action": catalogue.get("action", ""),
                }
                # The label in the UI's language (Card G1, 4.8): the
                # state of `error` is the English one, for automations.
                if catalogue.get("label"):
                    attrs_error["label"] = catalogue["label"]
                if catalogue.get("source"):
                    attrs_error["text_source"] = catalogue["source"]
                help_url = help_url_for(
                    self._config_entry.runtime_data, int(code), prime=prime,  # type: ignore[arg-type]
                )
                if help_url:
                    attrs_error["help_url"] = help_url
                return attrs_error
        # v1.9.1: status hints for numeric sensors that show Unknown
        # native_value must stay None (HA requirement for MEASUREMENT sensors)
        # but extra attributes give the user context about why.
        if key in ("filter_wear_rate", "brush_wear_rate", "pad_wear_rate",
                   "filter_days_until_due", "brush_days_until_due", "pad_days_until_due",
                   "side_brush_wear_rate", "side_brush_days_until_due",
                   "clean_base_bag_wear_rate", "clean_base_bag_days_until_due"):
            if self.native_value is None:
                maint = self._config_entry.runtime_data.maintenance_store
                if maint is None:
                    return {"status": "Maintenance store not available"}
                role = self.entity_description.role
                if role is None:
                    return {}
                _reset_hr, reset_at = maint.reset_baseline_for_role(role)
                if reset_at is None:
                    return {"status": "Press the replacement confirmation button to start tracking"}
                return {"status": "Collecting data — available after 3 days"}
        if key == "last_mission_duration":
            if self.native_value == 0 or self.native_value is None:
                return {"status": "No mission recorded yet"}
        # v2.1.2: expose raw counts so the card can render
        # "3 cleans · 2 opportunities" without back-calculating from %.
        # The sensor value itself stays uncapped (>100% is valid and useful
        # for automations that detect over-utilisation).
        if key == "presence_clean_utilisation_7d":
            store = self._config_entry.runtime_data.mission_store
            if store is not None:
                windows = store.presence_windows(7)
                opportunities = _presence_opportunities(self, 7) or 0
                cleans = sum(1 for w in windows if w.resulted_in_clean) if windows else 0
                return {
                    "cleans_7d": cleans,
                    "opportunities_7d": opportunities,
                }
        return {}

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        key = self.entity_description.key

        if key == "battery":
            return "batPct" in new_state
        if key in ("rssi", "snr", "signal_noise"):
            return "signal" in new_state
        if key == "ip_address":
            return "netinfo" in new_state
        if key in ("mission_start_time", "mission_elapsed_time",
                   "mission_recharge_time", "mission_expire_time"):
            return "cleanMissionStatus" in new_state
        if key in ("phase", "error", "readiness", "job_initiator",
                   "mission_recharge_minutes", "mission_expire_minutes",
                   "mission_id"):
            return "cleanMissionStatus" in new_state or "error" in new_state
        if key in ("clean_base_status", "dock_tank_level"):
            return "dock" in new_state
        if key in ("mop_pad", "mop_behavior", "mop_tank_level", "tank_level"):
            return any(k in new_state for k in ("detectedPad", "rankOverlap", "tankLvl"))
        if key in ("filter_remaining_hours", "brush_remaining_hours",
                   "scrubs_count", "total_cleaning_time",
                   "filter_last_replaced", "brush_last_replaced",
                   "pad_last_replaced", "battery_last_replaced"):
            # bbrun: 900-series source for hr/sqft; runtimeStats: i/s/j-series source.
            # Both must trigger updates so the merged run_stats property stays current.
            return "bbrun" in new_state or "runtimeStats" in new_state
        if key in ("total_missions", "successful_missions", "canceled_missions",
                   "failed_missions", "average_mission_time", "last_mission"):
            return "bbmssn" in new_state
        if key == "battery_cycles":
            return "bbchg3" in new_state
        if key in ("clean_mode", "carpet_boost_mode"):
            return any(k in new_state for k in
                       ("noAutoPasses", "twoPass", "carpetBoost", "vacHigh"))
        if key == "nav_quality":
            return "mssnNavStats" in new_state
        if key == "next_clean":
            return any(k in new_state for k in ("cleanSchedule2", "cleanSchedule", "schedHold"))
        # v1.8.0 L1 — Mission log sensors
        if key in ("clean_streak", "missions_last_30d", "completion_rate_30d",
                   "area_cleaned_today", "last_mission_result", "last_mission_duration"):
            return "cleanMissionStatus" in new_state
        # v1.8.0 L3 — Error intelligence sensors
        if key in ("last_error_code", "last_error_at", "last_error_zone"):
            return "cleanMissionStatus" in new_state or "error" in new_state
        if key in ("stuck_count_30d", "problem_zone"):
            return "cleanMissionStatus" in new_state
        # v1.8.0 L6 — Presence analytics sensors
        if key in ("presence_clean_opportunities_7d", "presence_clean_utilisation_7d",
                   "next_likely_clean_window"):
            return "schedHold" in new_state or "cleanMissionStatus" in new_state
        # v1.9.0 Device Intelligence sensors
        if key in ("battery_capacity_mah",):
            return "bbchg3" in new_state
        if key in ("nav_panics", "cliff_events_front", "cliff_events_rear"):
            return "bbrun" in new_state
        # v1.9.0 L4 — Wear Intelligence sensors
        if key in ("filter_wear_rate", "brush_wear_rate", "pad_wear_rate",
                   "filter_days_until_due", "brush_days_until_due", "pad_days_until_due",
                   "side_brush_wear_rate", "side_brush_days_until_due",
                   "clean_base_bag_wear_rate", "clean_base_bag_days_until_due"):
            # bbrun: 900-series source for hr; runtimeStats: i/s/j-series source.
            # cleanMissionStatus: triggers recalc at mission end.
            return (
                "bbrun" in new_state
                or "runtimeStats" in new_state
                or "cleanMissionStatus" in new_state
            )

        return len(new_state) > 1 or "signal" not in new_state

    def _calc_next_clean(self) -> StateType | dt_stdlib.datetime:
        """Return next scheduled cleaning time as a timezone-aware datetime.

        v3.4.0 CAL — thin wrapper around schedule_parser.py's
        parse_schedule_occurrences(), extracted so calendar.py's
        RoombaScheduleCalendar can reuse the same parsing without
        importing this (deskriptor-heavy) module. Behaviour unchanged:
        strictly-future occurrences only, cleanSchedule2 preferred over
        legacy cleanSchedule — same precedence the pre-extraction code had.
        """
        # Truthy, as the Schedule hold sensor and GET /schedules read it.
        if self.vacuum_state.get("schedHold"):
            return None
        now = dt_util.now()
        occurrences = parse_schedule_occurrences(
            self.vacuum_state, now, now + dt_stdlib.timedelta(weeks=2)
        )
        strictly_future = [start for start, _end in occurrences if start > now]
        return min(strictly_future) if strictly_future else None

    def _next_from_schedule2(self, entries: list[Any]) -> StateType | dt_stdlib.datetime:
        """Back-compat wrapper (v3.4.0 CAL extraction) — the actual
        per-format parsing now lives in schedule_parser.py, shared
        with calendar.py. Kept here, delegating, so existing call
        sites (and their tests) that ask "what's the single next
        occurrence from these raw cleanSchedule2 entries" keep working
        unchanged."""
        now = dt_util.now()
        occurrences = occurrences_from_schedule2(
            entries, now, now + dt_stdlib.timedelta(weeks=2)
        )
        future = [o for o in occurrences if o > now]
        return min(future) if future else None

    def _next_from_schedule_v1(self, schedule: dict[str, Any]) -> StateType | dt_stdlib.datetime:
        """Back-compat wrapper — see _next_from_schedule2()'s docstring."""
        now = dt_util.now()
        occurrences = occurrences_from_schedule_v1(
            schedule, now, now + dt_stdlib.timedelta(weeks=2)
        )
        future = [o for o in occurrences if o > now]
        return min(future) if future else None

