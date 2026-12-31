"""The sensors made from a list: `SENSORS`, and the class that shows them.

Their functions are in sensor_helpers.py.
Why: docs/development/sensors.md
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
from . import capabilities
from .mission_record import FINISHED_RESULTS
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
    gone_silent,
)
from .reported_state import loaded_data


@dataclass(frozen=True, kw_only=True)
class RoombaSensorDescription(SensorEntityDescription):
    #: Wider than `StateType`: a timestamp sensor gives a datetime.
    value_fn: Callable[[IRobotEntity], StateType | dt_stdlib.datetime]
    filter_fn: Callable[[dict[str, Any]], bool] = field(
        default_factory=lambda: lambda _: True
    )
    # Seldom the right one: it means that the robot cannot be reached.
    # Why: docs/development/sensors.md#no-value-is-unknown-not-unavailable
    available_fn: Callable[[IRobotEntity], bool] | None = field(default=None)
    # The attribute `threshold_hours`, for the card.
    threshold_fn: Callable[[IRobotEntity], int | None] = field(
        default_factory=lambda: lambda _: None
    )
    # The attribute `max_hours`: how long a new part lasts.
    role: str | None = None
    #: See IRobotEntity._live_state.
    live_state: bool = False
    remaining: bool = False
    #: For the link to iRobot's guide.
    consumable_role: str | None = None
    max_hours_fn: Callable[[IRobotEntity], int | None] = field(
        default_factory=lambda: lambda _: None
    )
    # More attributes, instead of the usual ones.
    extra_attributes_fn: Callable[[IRobotEntity], dict[str, Any]] | None = field(
        default=None
    )

def _clean_mode_slug(entity: Any) -> str:
    """The cleaning passes that are set."""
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
    """The suction that is set."""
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
    """The maintenance entry's figures for a part, {} before there are entries."""
    tracker = e._config_entry.runtime_data.maintenance
    if tracker is None or role is None:
        return {}
    state = getattr(e, "vacuum_state", None) or {}
    part = "pad" if role == "main_brush" and capabilities.of_state(state).is_braava else role
    item = tracker.item_for_part(part)
    if item is None:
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
    """The cleaning tasks, [] without a store."""
    store = e._config_entry.runtime_data.maintenance_store
    if store is None:
        return []
    state = getattr(e, "vacuum_state", None) or {}
    pets = bool(e._config_entry.options.get(CONF_PETS, DEFAULT_PETS))
    return store.care_schedule(braava=capabilities.of_state(state).is_braava, pets=pets)


def _next_care_value(e: IRobotEntity) -> dt_stdlib.datetime | None:
    """The next date, None before the reminders are on."""
    schedule = _care_schedule(e)
    return dt_util.parse_datetime(schedule[0]["due"]) if schedule else None


def _next_care_attributes(e: IRobotEntity) -> dict[str, Any]:
    """Which task is next, which are late, and all of them."""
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
        # What stopped the last ten missions, `bbpause.pauses`. Numbers only: how many are too
        # many is not known.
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
            **_error_help_attributes(e),
        },
    ),
    RoombaSensorDescription(
        key="readiness",
        live_state=True,
        translation_key="readiness",
        name="Status – Readiness",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_not_ready_value,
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
            # A 900. Both count after a change of battery type.
            # Why: docs/development/sensors.md#battery-cycles-are-in-two-places
            (e.battery_stats.get("nLithChrg") or 0) + (e.battery_stats.get("nNimhChrg") or 0)
            if "nLithChrg" in e.battery_stats
            else e.vacuum_state.get("batInfo", {}).get("cCount")
        ),
    ),


    # For the energy dashboard. `batteryType` holds part numbers, not the type.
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
    RoombaSensorDescription(
        key="lifetime_completion_rate",
        translation_key="lifetime_completion_rate",
        name="Missions – Lifetime completion rate",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # None before the first mission, not 0 %.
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
    RoombaSensorDescription(
        key="battery_cycle_count_bms",
        translation_key="battery_cycle_count_bms",
        name="Battery – BMS cycle count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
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
        filter_fn=lambda s: bool((s.get("batInfo") or {}).get("mDate")),
        value_fn=lambda e: _battery_age_days(e),
    ),
    RoombaSensorDescription(
        key="total_cleaned_area",
        translation_key="total_cleaned_area",
        name="Lifetime cleaned area",
        # So that Home Assistant can show square feet.
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=0,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Why: docs/development/sensors.md#the-larger-of-two-areas-is-shown
        value_fn=lambda e: (
            lambda arc: max(
                (
                    round(arc.cumulative_sqft * SQFT_TO_M2, 1)
                    if arc is not None and arc.cumulative_sqft > 0
                    else None
                ) or 0.0,
                (
                    # In units of 100 square feet, unlike the archive.
                    round(sqft * BBRUN_SQFT_SCALE * SQFT_TO_M2, 1)
                    if (sqft := e.run_stats.get("sqft"))
                    else None
                ) or 0.0,
            ) or None
        )(e._config_entry.runtime_data.mission_archive),
        # The robot's own counter, to compare.
        extra_attributes_fn=lambda e: (
            lambda rps, arc: {
                "onboard_counter_m2": (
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
            e._config_entry.runtime_data.robot_profile_store,
            e._config_entry.runtime_data.mission_archive,
        ),
    ),
    RoombaSensorDescription(
        key="last_mission",
        translation_key="last_mission",
        name="Missions – Last",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # A 900 sends 0 for its start in the dock. The store has it.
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


    # `l_squal`, 0 to 100. Low in the dark, or when much has changed.
    RoombaSensorDescription(
        key="nav_quality",
        live_state=True,
        translation_key="nav_quality",
        name="Navigation – Quality",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        # `cap.pose` does not say that this is sent.
        filter_fn=lambda s: bool(s.get("mssnNavStats")),
        value_fn=lambda e: e.vacuum_state.get("mssnNavStats", {}).get("l_squal"),
    ),
    RoombaSensorDescription(
        key="mission_start_time",
        live_state=True,
        translation_key="mission_start_time",
        name="Mission – Start",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Between missions the robot can be reached: unknown.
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
        # The last figure is not kept: the statistics would count it on.
        value_fn=_mission_elapsed_value,
    ),

    # When it will go on, while it charges during a mission.
    RoombaSensorDescription(
        key="mission_recharge_time",
        live_state=True,
        translation_key="mission_recharge_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,  # 4.8-3: set only during a mid-mission recharge
        value_fn=lambda e: _ts_or_none(e.clean_mission_status.get("rechrgTm")),
    ),
    RoombaSensorDescription(
        key="mission_expire_time",
        live_state=True,
        translation_key="mission_expire_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _ts_or_none(e.clean_mission_status.get("expireTm")),
    ),
    RoombaSensorDescription(
        key="mission_recharge_minutes",
        device_class=SensorDeviceClass.DURATION,
        live_state=True,
        translation_key="mission_recharge_minutes",
        name="Mission – Recharge time remaining",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Off by default: `mission_recharge_time` shows the same.
        entity_registry_enabled_default=False,
        # A 900 sends the minutes, a lewis robot the point in time and 0 minutes.
        value_fn=lambda e: _recharge_minutes_remaining(e.clean_mission_status),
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
        # On a 900 this is the same as the recharge, so it is off by default.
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
        # The same through all charging. Older firmware does not send it.
        filter_fn=lambda s: "missionId" in (s.get("cleanMissionStatus") or {}),
        value_fn=lambda e: e.clean_mission_status.get("missionId") or None,
    ),
    RoombaSensorDescription(
        key="next_clean",
        translation_key="next_clean",
        name="Status – Next clean",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=None,
        filter_fn=lambda s: bool(s.get("cleanSchedule2") or s.get("cleanSchedule")),
        value_fn=lambda e: None,   # computed in RoombaSensor.native_value
        # While the schedules are held there is no next clean. `held` says why.
        extra_attributes_fn=lambda e: {"held": bool(e.vacuum_state.get("schedHold"))},
    ),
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
        # A plain dock sends an empty one.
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
        # By pad, not by Braava: the store has one place for brush or pad, and a Combo would get
        # two sensors with the same date.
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
    ),
    # One sensor for all tasks: the next date. The attributes have the rest.
    RoombaSensorDescription(
        key="next_care",
        translation_key="next_care",
        name="Maintenance – Next cleaning due",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda e: _next_care_value(e),
        extra_attributes_fn=lambda e: _next_care_attributes(e),
    ),
    RoombaSensorDescription(
        key="clean_streak",
        translation_key="clean_streak",
        name="Missions – Clean streak",
        # Why: docs/development/sensors.md#a-count-is-not-a-measurement
        state_class=SensorStateClass.TOTAL,
        entity_category=EntityCategory.DIAGNOSTIC,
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
                {s.base_mission_id(r.id) for r in s.query(30, result=FINISHED_RESULTS)}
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
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=None,
        # Stands for "not a 600". No position is needed.
        filter_fn=lambda s: capabilities.of_state(s).pose_claimed,
        value_fn=lambda e: _mission_store_value(e, _area_cleaned_today),
    ),
    RoombaSensorDescription(
        key="last_mission_result",
        translation_key="last_mission_result",
        name="Missions – Last result",
        entity_category=None,
        value_fn=lambda e: _mission_store_value(
            e, lambda s: last.result if (last := s.latest()) is not None else None
        ),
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
            e, lambda s: last.duration_min if (last := s.latest()) is not None else None
        ),
    ),
    RoombaSensorDescription(
        key="last_mission_area",
        translation_key="last_mission_area",
        name="Missions – Last area",
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
        suggested_display_precision=1,
        # No statistics: each mission has a figure of its own.
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: _last_mission_area_m2(e),
    ),
    RoombaSensorDescription(
        key="last_error_code",
        translation_key="last_error_code",
        name="Error – Last code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last_error_code_value,
    ),
    RoombaSensorDescription(
        key="last_error_at",
        translation_key="last_error_at",
        name="Error – Last time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last_error_at_value,
    ),
    RoombaSensorDescription(
        key="last_error_zone",
        translation_key="last_error_zone",
        name="Error – Last zone",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda e: e._config_entry.runtime_data.last_error_zone,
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
        # Stands for "not a 600".
        filter_fn=lambda s: capabilities.of_state(s).pose_claimed,
        value_fn=_problem_zone_value,
    ),

    # Off by default: for the card, which warns from three on, and for automations.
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
        # The mission to ask `explain_mission` about.
        extra_attributes_fn=lambda e: (
            {"last_mission_id": latest.id}
            if (store := e._config_entry.runtime_data.mission_store) is not None
            and (latest := store.latest()) is not None
            else {}
        ),
    ),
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

    # Why: docs/development/sensors.md#how-well-it-tracked-is-known-half-an-hour-later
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
    RoombaSensorDescription(
        key="battery_capacity_retention",
        translation_key="battery_capacity_retention",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_battery_capacity_retention,
    ),

    # A prediction: no state class.
    # Why: docs/development/sensors.md#a-count-is-not-a-measurement
    RoombaSensorDescription(
        key="estimated_battery_eol",
        translation_key="estimated_battery_eol",
        name="Maintenance – Est. battery end of life",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.DIAGNOSTIC,
        filter_fn=lambda s: "estCap" in (s.get("bbchg3") or {}),
        value_fn=_estimated_battery_eol,
    ),
    RoombaSensorDescription(
        key="consecutive_clean_skips",
        translation_key="consecutive_clean_skips",
        name="Performance – Consecutive clean skips",
        # Why: docs/development/sensors.md#a-count-is-not-a-measurement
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

# Off for a new robot: the part sensors and the maintenance status have the same figures.
# Home Assistant reads this only when an entity is new.
SENSORS = tuple(
    replace(description, entity_registry_enabled_default=False)
    if description.key in MAINTENANCE_DIAGNOSTIC_KEYS else description
    for description in SENSORS
)
#: They show the stored missions, not the message.
#: Why: docs/development/sensors.md#not-every-change-is-a-message-of-the-robot
_MISSION_STORE_SENSORS: frozenset[str] = frozenset({
    "clean_streak", "missions_last_30d", "completion_rate_30d",
    "area_cleaned_today", "last_mission_result", "last_mission_duration",
    "stuck_count_30d", "problem_zone",
    "last_error_code", "last_error_at", "last_error_zone",
})

class RoombaSensor(IRobotEntity, RestoreSensor):
    """A sensor of the list."""

    #: Why: docs/development/sensors.md#a-lifetime-count-outlives-a-restart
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
        """The key of the description."""
        return self.entity_description.key


    # Minutes that run down while the robot says nothing.
    # Why: docs/development/sensors.md#not-every-change-is-a-message-of-the-robot

    _TICK_SENSORS = frozenset({"mission_recharge_minutes", "mission_expire_minutes"})

    #: They depend on the date.
    #: Why: docs/development/sensors.md#not-every-change-is-a-message-of-the-robot
    _MIDNIGHT_SENSORS = frozenset({
        "area_cleaned_today",
        "clean_streak",
        "battery_age_days",
    })

    #: The next full hour that suits.
    _HOURLY_SENSORS = frozenset({"next_likely_clean_window"})

    async def async_added_to_hass(self) -> None:
        """Follow what this sensor depends on.

        Why: docs/development/sensors.md#not-every-change-is-a-message-of-the-robot
        """
        await super().async_added_to_hass()

        if self.entity_description.key in self._KEPT_ACROSS_RESTARTS:
            last = await self.async_get_last_sensor_data()
            kept = last.native_value if last is not None else None
            self._kept_value = kept if isinstance(kept, (int, float)) else None

        # The event comes after the record is stored.
        # Why: docs/development/sensors.md#not-every-change-is-a-message-of-the-robot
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

        if self.entity_description.key == "phase":
            # A silent robot sends no message.
            self.async_on_remove(async_track_time_interval(
                self.hass, self._async_look_for_silence, dt_stdlib.timedelta(seconds=60),
            ))

        if self.entity_description.key in self._HOURLY_SENSORS:
            self.async_on_remove(
                async_track_time_change(
                    self.hass, self._async_time_moved_on, minute=0, second=0,
                )
            )

        if self.entity_description.key in self._MIDNIGHT_SENSORS:
            # Local midnight, as in the functions.
            self.async_on_remove(
                async_track_time_change(
                    self.hass,
                    self._async_time_moved_on,
                    hour=0,
                    minute=0,
                    second=0,
                )
            )

    @callback
    def _async_mission_completed(self, event: Any) -> None:
        """Write the state when a mission of this robot has been stored."""
        if event.data.get("entry_id") != getattr(
            self._config_entry, "entry_id", None
        ):
            return
        self.schedule_update_ha_state(force_refresh=True)

    async def async_will_remove_from_hass(self) -> None:
        """Stop the clock."""
        if self._unsub_tick is not None:
            self._unsub_tick()
            self._unsub_tick = None

    @callback
    def _async_time_moved_on(self, _now: dt_stdlib.datetime) -> None:
        """Show the value of the new day or hour."""
        self.async_write_ha_state()

    @callback
    def _async_look_for_silence(self, _now: dt_stdlib.datetime) -> None:
        data = loaded_data(self._config_entry)
        if data is not None and gone_silent(data, self.clean_mission_status.get("phase", "")):
            self.async_write_ha_state()

    @callback
    def _async_tick(self, _now: dt_stdlib.datetime) -> None:
        """Read the value again. Forced, or Home Assistant would see no change."""
        self.schedule_update_ha_state(force_refresh=True)

    @property
    def available(self) -> bool:
        """False when `available_fn` says that there is nothing to show now."""
        if self.entity_description.available_fn is not None:
            if not self.entity_description.available_fn(self):
                return False
        return super().available

    @property
    def native_value(self) -> StateType | dt_stdlib.datetime:
        key = self.entity_description.key
        options = self._config_entry.options
        store = self._config_entry.runtime_data.maintenance_store

        # The cloud's count first: it knows of parts changed before this installation. Without it,
        # our own.
        role = self.entity_description.role
        if self.entity_description.remaining is True and role is not None:
            # The same calculation as for the maintenance status.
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
            # Why: docs/development/sensors.md#a-lifetime-count-outlives-a-restart
            return self._kept_value

        # For the health score and the API.
        if key == "battery_capacity_retention":
            data = self._config_entry.runtime_data
            data.battery_retention_value = (
                float(value) if isinstance(value, (int, float, str)) else None
            )

        # A jump of the level can be a bad contact.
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
        """The attributes for the card."""
        key = self.entity_description.key
        extra_fn = self.entity_description.extra_attributes_fn
        if extra_fn is not None:
            return extra_fn(self)
        # A part only the cloud counts has no threshold.
        threshold = self.entity_description.threshold_fn(self)
        max_hours = self.entity_description.max_hours_fn(self)
        if threshold is not None or max_hours is not None:
            attrs: dict[str, Any] = {}
            if threshold is not None:
                attrs["threshold_hours"] = threshold
            if max_hours is not None:
                attrs["max_hours"] = max_hours
            # iRobot's guide. The part's id comes with the account.
            role = getattr(self.entity_description, "consumable_role", None)
            store = self._config_entry.runtime_data.maintenance_store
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
                # iRobot gives months, we count hours: both are shown.
                attrs["interval_source"] = store.interval_source(
                    role, self._config_entry.options
                )
                months = replacement_guidance_months(
                    (self.vacuum_state or {}).get("sku"), role
                )
                if months is not None:
                    attrs["replace_every_months"] = list(months)
            return attrs
        if key == "last_error_code":
            code = self.native_value
            if code is not None:
                state = self.vacuum_state or {}
                # This sensor is on Prime as well.
                prime = getattr(
                    self._config_entry.runtime_data.connection_type,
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
                # Translated. The state of `error` is English, for automations.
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
        # A measurement cannot say why it is unknown. The attribute does.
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
        # For the card. More than 100 % is possible: cleaned more often than there was a chance.
        if key == "presence_clean_utilisation_7d":
            missions = self._config_entry.runtime_data.mission_store
            if missions is not None:
                windows = missions.presence_windows(7)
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
            # The 900 series has it in `bbrun`, the others in `runtimeStats`.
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
        if key in ("clean_streak", "missions_last_30d", "completion_rate_30d",
                   "area_cleaned_today", "last_mission_result", "last_mission_duration"):
            return "cleanMissionStatus" in new_state
        if key in ("last_error_code", "last_error_at", "last_error_zone"):
            return "cleanMissionStatus" in new_state or "error" in new_state
        if key in ("stuck_count_30d", "problem_zone"):
            return "cleanMissionStatus" in new_state
        if key in ("presence_clean_opportunities_7d", "presence_clean_utilisation_7d",
                   "next_likely_clean_window"):
            return "schedHold" in new_state or "cleanMissionStatus" in new_state
        if key in ("battery_capacity_mah",):
            return "bbchg3" in new_state
        if key in ("nav_panics", "cliff_events_front", "cliff_events_rear"):
            return "bbrun" in new_state
        if key in ("filter_wear_rate", "brush_wear_rate", "pad_wear_rate",
                   "filter_days_until_due", "brush_days_until_due", "pad_days_until_due",
                   "side_brush_wear_rate", "side_brush_days_until_due",
                   "clean_base_bag_wear_rate", "clean_base_bag_days_until_due"):
            # And at the end of a mission.
            return (
                "bbrun" in new_state
                or "runtimeStats" in new_state
                or "cleanMissionStatus" in new_state
            )

        return len(new_state) > 1 or "signal" not in new_state

    def _calc_next_clean(self) -> StateType | dt_stdlib.datetime:
        """The next start, by the same rules as the calendar."""
        if self.vacuum_state.get("schedHold"):
            return None
        now = dt_util.now()
        occurrences = parse_schedule_occurrences(
            self.vacuum_state, now, now + dt_stdlib.timedelta(weeks=2)
        )
        strictly_future = [start for start, _end in occurrences if start > now]
        return min(strictly_future) if strictly_future else None
