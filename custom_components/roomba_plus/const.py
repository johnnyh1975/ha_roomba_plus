"""Constants, and the questions about a robot that need nothing but its state."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from collections.abc import Callable, Mapping
from typing import Any, Final

from homeassistant.components.vacuum import VacuumActivity
from homeassistant.const import Platform

from roombapy_prime.vendor_errors import prime_help_id, vendor_error
from roombapy_prime.vendor_errors_classic import (
    classic_dock_text,
    classic_help_id,
    classic_not_ready_text,
    classic_vendor_error,
)

_LOGGER = logging.getLogger(__name__)

# Domain
DOMAIN: Final = "roomba_plus"

# Platforms
LOCAL_PLATFORMS: Final[list[Platform]] = [
    Platform.VACUUM,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
]
# The to-do list and the calendar are options: `_optional_platforms` in __init__.py
# adds them.

# Without its platform here an entity is never set up, and nothing says so.
# tests/test_const.py compares both sides.
PRIME_PLATFORMS: Final[list[Platform]] = [
    Platform.VACUUM,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.IMAGE,
    Platform.DEVICE_TRACKER,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.EVENT,
]

# Where users report what Roomba+ cannot settle itself. As in manifest.json.
ISSUE_TRACKER_URL: Final = "https://github.com/johnnyh1975/ha_roomba_plus/issues"

#: What to do when the built-in Roomba integration keeps loading roombapy 1.x: more
#: than fits in a setup dialog.
TROUBLESHOOTING_URL: Final = (
    "https://github.com/johnnyh1975/ha_roomba_plus/blob/main/docs/troubleshooting/installing.md"
)

CONF_IROBOT_USERNAME: Final = "irobot_username"
CONF_IROBOT_PASSWORD: Final = "irobot_password"

# Added for a Smart Map robot with an iRobot account.
CLOUD_PLATFORMS: Final[list[Platform]] = [
    Platform.SELECT,   # CloudRegionSelect, CloudZoneSelect (replace repair flow)
    Platform.BUTTON,   # FavoriteButton
]

# Config / Options keys
CONF_BLID: Final = "blid"
CONF_CONTINUOUS: Final = "continuous"
CONF_DELAY: Final = "delay"

# `ConnectionType.value`. An entry without it is local: `_connection_type`.
CONF_CONNECTION_TYPE: Final = "connection_type"

# One timestamp entity for each room and zone in place of one sensor with
# attributes. Off by default: with four maps it would be dozens.
CONF_REGION_SENSORS: Final = "region_sensors"
DEFAULT_REGION_SENSORS: Final = False

CONF_PRIME_FAVORITE_BUTTONS: Final = "prime_favorite_buttons"
DEFAULT_PRIME_FAVORITE_BUTTONS: Final = True

CONF_MAP_ROOM_LABELS: Final = "map_room_labels"
DEFAULT_MAP_ROOM_LABELS: Final = False

#: Which zones the rooms map draws. Off by default, since they fill the map, and one
#: option each: where to clean and where not to are different questions.
CONF_MAP_CLEAN_ZONES: Final = "map_clean_zones"

CONF_MAP_KEEPOUT_ZONES: Final = "map_keepout_zones"
CONF_MAP_NOMOP_ZONES: Final = "map_nomop_zones"
DEFAULT_MAP_ZONES: Final = False

CONF_MAP_ENABLED: Final = "map_enabled"
#: Why: docs/development/positions.md#asking-for-a-position
CONF_LIVE_POSITION_REQUESTS: Final = "live_position_requests"
#: The turn of such a path: "auto" or an angle.
CONF_LIVE_PATH_TURN: Final = "live_path_turn"
CONF_MAP_SIZE_PX: Final = "map_size_px"
CONF_MAP_SCALE: Final = "map_scale_mm_per_px"
#: Why: docs/development/map-pictures.md#a-map-has-no-north
CONF_MAP_ROTATION: Final = "map_rotation"
#: Why: docs/development/maps.md#a-room-is-a-rectangle-less-what-other-rooms-drove
CONF_WALL_THICKNESS_CM: Final = "wall_thickness_cm"
CONF_DOOR_WIDTH_CM: Final = "door_width_cm"
CONF_FILTER_HOURS: Final = "filter_threshold_hours"
CONF_BRUSH_HOURS: Final = "brush_threshold_hours"
CONF_SIDE_BRUSH_HOURS: Final = "side_brush_threshold_hours"
CONF_CLEAN_BASE_BAG_HOURS: Final = "clean_base_bag_threshold_hours"

#: Whose a Prime schedule is. The household's names no robot.
SCHEDULE_OWNER_OWN: Final = "own"
SCHEDULE_OWNER_HOUSEHOLD: Final = "household"
SCHEDULE_OWNER_OTHER: Final = "other"

# On by default: it was there before the option was.
CONF_ENABLE_SCHEDULE_CALENDAR: Final = "enable_schedule_calendar"
#: Off by default: Home Assistant puts a to-do list in the sidebar.
CONF_ENABLE_MAINTENANCE_LIST: Final = "enable_maintenance_list"
DEFAULT_ENABLE_MAINTENANCE_LIST: Final = False

# Blocking sensors
CONF_BLOCKING_SENSORS: Final = "blocking_sensors"        # list[str] entity IDs
CONF_BLOCKING_BEHAVIOR: Final = "blocking_behavior"      # "abort" | "queue"
CONF_BLOCKING_TIMEOUT_MIN: Final = "blocking_timeout_min"

DEFAULT_BLOCKING_BEHAVIOR: Final = "queue"
DEFAULT_BLOCKING_TIMEOUT_MIN: Final = 30

# Presence-aware scheduling
CONF_PRESENCE_SCHEDULING_ENABLED: Final = "presence_scheduling_enabled"
CONF_PRESENCE_ENTITIES: Final = "presence_entities"   # list[str] person entity IDs
CONF_PRESENCE_MODE: Final = "presence_mode"           # "away_only" | "always_ask"
CONF_AWAY_DELAY_MIN: Final = "away_delay_min"         # int, default 5

DEFAULT_PRESENCE_MODE: Final = "away_only"
DEFAULT_AWAY_DELAY_MIN: Final = 5

# Events
EVENT_ALL_AWAY: Final = f"{DOMAIN}_all_away"
EVENT_PERSON_DETECTED_DURING_CLEAN: Final = f"{DOMAIN}_person_detected_during_clean"

# These carry the entry id and the name; the two above do not.
EVENT_MISSION_COMPLETED: Final = f"{DOMAIN}_mission_completed"
EVENT_ROOM_COMPLETED: Final = f"{DOMAIN}_room_completed"
EVENT_HEALTH_CHANGE: Final = f"{DOMAIN}_health_change"
EVENT_MAP_RETRAIN_STARTED: Final = f"{DOMAIN}_map_retrain_started"
EVENT_MAP_RETRAIN_COMPLETED: Final = f"{DOMAIN}_map_retrain_completed"
# Sent by every reset, button or action.
EVENT_MAINTENANCE_RESET: Final = f"{DOMAIN}_maintenance_reset"
EVENT_STUCK: Final = f"{DOMAIN}_stuck"

# Sent once when the condition begins, not on every check: `_fire_once` in repairs.py.
EVENT_ERROR_RECURRENCE: Final = f"{DOMAIN}_error_recurrence"
EVENT_CANCELLATION_RECURRENCE: Final = f"{DOMAIN}_cancellation_recurrence"
EVENT_STUCK_PATTERN: Final = f"{DOMAIN}_stuck_pattern"
EVENT_MISSION_ANOMALY: Final = f"{DOMAIN}_mission_anomaly"
# The cloud's figures showed a mission as unusual after its end was announced.
EVENT_MISSION_REASSESSED: Final = f"{DOMAIN}_mission_reassessed"
EVENT_MIXED_SCHEDULE: Final = f"{DOMAIN}_mixed_schedule"
EVENT_MAP_DRIFT_DETECTED: Final = f"{DOMAIN}_map_drift_detected"
EVENT_MAP_RETRAIN_IN_PROGRESS: Final = f"{DOMAIN}_map_retrain_in_progress"
EVENT_CLOUD_STALE: Final = f"{DOMAIN}_cloud_stale"
#: A command the robot took and did not follow, and a state that says "running"
#: while it charges (command_watch.py).
EVENT_COMMAND_NOT_DELIVERED: Final = f"{DOMAIN}_command_not_delivered"
EVENT_STATE_FROZEN: Final = f"{DOMAIN}_state_frozen"
EVENT_MISSION_RESULT: Final = f"{DOMAIN}_mission_result"
#: Why: docs/development/missions.md#emptying-the-bin-is-not-a-mission
RESULT_EVAC_ONLY: Final = "evac_only"
#: The cloud's report has arrived: the rooms cleaned are known now.
EVENT_MISSION_REPORTED: Final = f"{DOMAIN}_mission_reported"
EVENT_START_BLOCKED: Final = f"{DOMAIN}_start_blocked"
EVENT_START_TIMEOUT: Final = f"{DOMAIN}_start_timeout"
EVENT_START_WAITING: Final = f"{DOMAIN}_start_waiting"
EVENT_MISSION_STARTED: Final = f"{DOMAIN}_mission_started"
#: Send an ignored command once more, when nothing explains why it was ignored.
CONF_RESEND_SWALLOWED: Final = "resend_swallowed_command"
DEFAULT_RESEND_SWALLOWED: Final = True
CONF_OBSTACLE_REVIEW: Final = "obstacle_review"
DEFAULT_OBSTACLE_REVIEW: Final = False
#: Minutes a robot may stand paused before it is sent home; 0 is off.
CONF_PAUSE_TIMEOUT_MIN: Final = "pause_timeout_minutes"
DEFAULT_PAUSE_TIMEOUT_MIN: Final = 0

CONF_DEMAND_CLEANING_ENABLED: Final = "demand_cleaning_enabled"
CONF_DEMAND_MULTIPLIER: Final     = "demand_clean_multiplier"

CONF_SMART_ZONE_ALIASES: Final = "smart_zone_aliases"   # dict[str, str]: region_id → display name
CONF_SMART_ZONE_HIDDEN: Final = "smart_zone_hidden"     # list[str]: hidden region IDs

# Defaults
DEFAULT_CONTINUOUS: Final = True
DEFAULT_DELAY: Final = 30

DEFAULT_MAP_ENABLED: Final = True
DEFAULT_LIVE_POSITION_REQUESTS: Final = True
DEFAULT_LIVE_PATH_TURN: Final = "auto"
LIVE_PATH_TURN_CHOICES: Final[tuple[str, ...]] = ("auto", "0", "90", "180", "270")
DEFAULT_ENABLE_SCHEDULE_CALENDAR: Final = True
DEFAULT_MAP_SIZE_PX: Final = 600
DEFAULT_MAP_SCALE: Final = 10.0  # mm per pixel → 600px = 6 m × 6 m
DEFAULT_MAP_ROTATION: Final = "0"
DEFAULT_WALL_THICKNESS_CM: Final = 15
DEFAULT_DOOR_WIDTH_CM: Final = 80


def door_width_mm(options: Any) -> float:
    """The door width from the options, in mm; the default when it is not a number."""
    value = options.get(CONF_DOOR_WIDTH_CM) if isinstance(options, Mapping) else None
    try:
        return 10.0 * float(DEFAULT_DOOR_WIDTH_CM if value is None else value)
    except (TypeError, ValueError):
        return 10.0 * float(DEFAULT_DOOR_WIDTH_CM)

# Hours when nothing else is known: the counters of an i3+.
# Why: docs/development/maintenance.md#how-long-a-part-lasts
DEFAULT_FILTER_HOURS: Final = 52
DEFAULT_BRUSH_HOURS: Final = 312
DEFAULT_SIDE_BRUSH_HOURS: Final = 157
DEFAULT_CLEAN_BASE_BAG_HOURS: Final = 29

#: iRobot's advice in months (min, max), shown and never counted. A part its
#: articles do not name is missing here.
REPLACEMENT_GUIDANCE_MONTHS: Final[dict[str, dict[str, tuple[int, int]]]] = {
    "classic": {"filter": (2, 2), "main_brush": (6, 12)},
    "s": {"filter": (2, 2), "side_brush": (3, 3)},
}


def guidance_series(sku: Any) -> str | None:
    """The series in that table: "classic" for 600 to 900, e, i and j, "s" for the s9.
    None for a Braava and for Prime.
    """
    if not isinstance(sku, str) or not sku:
        return None
    first = sku[0].lower()
    if first in ("r", "6", "8", "9", "e", "i", "j"):
        return "classic"
    if first == "s":
        return "s"
    return None


def replacement_guidance_months(sku: Any, role: str) -> tuple[int, int] | None:
    """iRobot's advice in months for this part, or None."""
    series = guidance_series(sku)
    if series is None:
        return None
    return REPLACEMENT_GUIDANCE_MONTHS.get(series, {}).get(role)


# Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar

#: Reminders for cleaning tasks, off by default: they add a sensor and four buttons.
#: Replacing parts is counted either way.
CONF_CARE_REMINDERS: Final = "care_reminders"
DEFAULT_CARE_REMINDERS: Final = False

#: Pets at home: filter and brushes twice as often.
CONF_PETS: Final = "pets_in_household"
DEFAULT_PETS: Final = False

#: The entities of the reminders, so that switching them off removes them.
CARE_ENTITY_KEYS: Final[tuple[str, ...]] = (
    "next_care",
    "reset_filter_cleaning",
    "reset_brushes_cleaning",
    "reset_side_brush_cleaning",
    "reset_cliff_sensors_cleaning",
)


def care_reminders_enabled(options: Mapping[str, Any]) -> bool:
    """Whether the user switched the reminders on."""
    return bool(options.get(CONF_CARE_REMINDERS, DEFAULT_CARE_REMINDERS))


@dataclass(frozen=True)
class CareTask:
    """A cleaning task by the calendar. `slot` names the field `{slot}_cleaned_at` in the
    store, `braava` says whether a Braava has the part.
    """

    slot: str
    days: float
    days_with_pets: float
    braava: bool = False
    #: Where iRobot gives another interval for Prime robots.
    days_prime: float | None = None

    def interval_days(self, pets: bool, prime: bool = False) -> float:
        """Days between two cleanings in this home."""
        if prime and self.days_prime is not None:
            return self.days_prime
        return self.days_with_pets if pets else self.days


CARE_TASKS: Final[tuple[CareTask, ...]] = (
    CareTask("filter", 7, 3.5),
    CareTask("brushes", 7, 3.5),
    CareTask("side_brush", 30, 30, days_prime=14),
    CareTask("wheel", 14, 14),
    CareTask("cliff_sensors", 30, 30, braava=True, days_prime=14),
    CareTask("contact", 30, 30, braava=True, days_prime=14),
)

# Maintenance model

#: When a part counts as "soon": at 80 % or 60 % of its interval, or never.
CONF_MAINTENANCE_SOON: Final = "maintenance_soon_at"
DEFAULT_MAINTENANCE_SOON: Final = "80"
MAINTENANCE_SOON_SHARES: Final[dict[str, float | None]] = {
    "80": 0.8,
    "60": 0.6,
    "due": None,
}

#: Where the guide for an error appears: in the list, as a repair notice, or not.
CONF_CARE_GUIDE_ON_ERROR: Final = "care_guide_on_error"
DEFAULT_CARE_GUIDE_ON_ERROR: Final = "list"
CARE_GUIDE_ON_ERROR_CHOICES: Final[tuple[str, ...]] = ("list", "repairs", "off")

#: A repair notice for a part a week overdue. Off: the list shows it anyway.
CONF_MAINTENANCE_OVERDUE_REPAIRS: Final = "maintenance_overdue_repairs"
DEFAULT_MAINTENANCE_OVERDUE_REPAIRS: Final = False

#: Off by default: Home Assistant puts a calendar in the sidebar.
CONF_MAINTENANCE_CALENDAR: Final = "maintenance_calendar"
DEFAULT_MAINTENANCE_CALENDAR: Final = False

CONF_HIDE_MAINTENANCE_DIAGNOSTICS: Final = "hide_maintenance_diagnostics"

#: Switched off on a new installation: attributes of the part sensors say the same.
MAINTENANCE_DIAGNOSTIC_KEYS: Final[tuple[str, ...]] = (
    "filter_last_replaced",
    "brush_last_replaced",
    "pad_last_replaced",
    "battery_last_replaced",
    "filter_wear_rate",
    "brush_wear_rate",
    "pad_wear_rate",
    "side_brush_wear_rate",
    "clean_base_bag_wear_rate",
    "filter_days_until_due",
    "brush_days_until_due",
    "pad_days_until_due",
    "side_brush_days_until_due",
    "clean_base_bag_days_until_due",
)

# Why: docs/development/maintenance.md#the-clouds-parts-have-numbers-only
IROBOT_PART_ROLE_FILTER: Final = "filter"
IROBOT_PART_ROLE_SIDE_BRUSH: Final = "side_brush"
IROBOT_PART_ROLE_MAIN_BRUSH: Final = "main_brush"
IROBOT_PART_ROLE_CLEAN_BASE_BAG: Final = "clean_base_bag"

_CLASSIC_PART_SERIES: Final[tuple[tuple[str, str, str], ...]] = (
    # filter, side brush, main brushes
    ("1", "2", "3"),      # 600
    ("6", "7", "8"),      # i7, i8
    ("11", "12", "13"),   # s9
    ("20", "21", "22"),   # e5
    ("25", "26", "27"),   # 800
    ("30", "31", "32"),   # 900
    ("35", "36", "37"),   # i1, i3, i4, i5
    ("46", "47", "48"),   # j series, Combo c7, c9
    ("56", "57", "58"),   # Combo Essential
    ("68", "67", "69"),   # Combo Essential with a dock
)

IROBOT_PART_ROLES: Final[dict[str, str]] = {
    **{ids[0]: IROBOT_PART_ROLE_FILTER for ids in _CLASSIC_PART_SERIES},
    **{ids[1]: IROBOT_PART_ROLE_SIDE_BRUSH for ids in _CLASSIC_PART_SERIES},
    **{ids[2]: IROBOT_PART_ROLE_MAIN_BRUSH for ids in _CLASSIC_PART_SERIES},
    "139": IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    "147": IROBOT_PART_ROLE_CLEAN_BASE_BAG,  # Combo Essential with a dock
}

#: What the four parts differ in. `slot` is the prefix of its fields in the store; the
#: main brushes are "brush" there, shared with a Braava's pad (`mop_due_key`).
@dataclass(frozen=True)
class ConsumableRole:
    slot: str
    due_key: str
    conf_key: str | None
    default_hours: int
    action_slug: str
    mop_due_key: str | None = None

    #: Whether the robot lacks this part: a plain dock has no bag.
    absent_when: Callable[[dict[str, Any]], bool] | None = None


CONSUMABLE_ROLES: Final[dict[str, ConsumableRole]] = {
    IROBOT_PART_ROLE_FILTER: ConsumableRole(
        slot="filter",
        due_key="filter",
        conf_key=CONF_FILTER_HOURS,
        default_hours=DEFAULT_FILTER_HOURS,
        action_slug="replace_filter",
    ),
    IROBOT_PART_ROLE_MAIN_BRUSH: ConsumableRole(
        slot="brush",
        due_key="brush",
        conf_key=CONF_BRUSH_HOURS,
        default_hours=DEFAULT_BRUSH_HOURS,
        action_slug="replace_main_brushes",
        mop_due_key="pad",
    ),
    IROBOT_PART_ROLE_SIDE_BRUSH: ConsumableRole(
        slot="side_brush",
        due_key="side_brush",
        conf_key=CONF_SIDE_BRUSH_HOURS,
        default_hours=DEFAULT_SIDE_BRUSH_HOURS,
        action_slug="replace_side_brush",
    ),
    IROBOT_PART_ROLE_CLEAN_BASE_BAG: ConsumableRole(
        absent_when=lambda state: not has_clean_base(state),
        slot="clean_base_bag",
        due_key="clean_base_bag",
        conf_key=CONF_CLEAN_BASE_BAG_HOURS,
        default_hours=DEFAULT_CLEAN_BASE_BAG_HOURS,
        action_slug="replace_clean_base_bag",
    ),
}

MAINTENANCE_ACTION_SLUGS: Final[dict[str, str]] = {
    **{spec.due_key: spec.action_slug for spec in CONSUMABLE_ROLES.values()},
    **{
        spec.mop_due_key: "replace_mop_pad"
        for spec in CONSUMABLE_ROLES.values()
        if spec.mop_due_key
    },
}


def part_role(part_id: Any) -> str | None:
    """The part a cloud id stands for, or None."""
    if part_id is None:
        return None
    return IROBOT_PART_ROLES.get(str(part_id).strip())


ROOMBA_SESSION: Final = "roomba_session"

# Starts by room
SERVICE_CLEAN_ROOM: Final = "clean_room"
SERVICE_CLEAN_ZONE: Final = "clean_zone"
ATTR_ROOM_NAME: Final = "room_name"
ATTR_ORDERED: Final = "ordered"
ATTR_TWO_PASS: Final = "two_pass"
#: Why: docs/development/classic-robots.md#the-cleaning-mode-is-a-bit-mask

CLEANING_MODES_PRIME: Final[dict[str, int]] = {
    "vacuum": 2,
    "mop": 4,
    "vacuum_and_mop": 32,
    "vacuum_then_mop": 512,
}

CLEANING_MODES_CLASSIC: Final[dict[str, int]] = {
    "vacuum": 2,
    "mop": 4,
    "vacuum_and_mop": 6,
    "vacuum_then_mop": 512,
}


def cleaning_mode_select_unique_id(blid: str) -> str:
    """The unique id of the *Cleaning mode* select, for the select and for those who
    look it up. Written twice, the two differed and the mode reached no command.
    """
    return f"roomba_plus_{blid}_prime_cleaning_mode"


def cleaning_modes_for(is_prime: bool) -> dict[str, int]:
    """The modes of one generation."""
    return CLEANING_MODES_PRIME if is_prime else CLEANING_MODES_CLASSIC


#: What the robot must be able to do for a mode: 2 vacuum, 4 mop.
_MODE_REQUIRES: Final[dict[str, int]] = {
    "vacuum": 2,
    "mop": 4,
    "vacuum_and_mop": 6,
    "vacuum_then_mop": 6,
}


def cleaning_modes_available(
    is_prime: bool, o_mode: object
) -> dict[str, int]:
    """The modes this robot can do, by `cap.oMode`; all of them when it does not say. A
    robot told to mop that cannot simply vacuums.

    Why: docs/development/classic-robots.md#the-cleaning-mode-is-a-bit-mask
    """
    modes = cleaning_modes_for(is_prime)
    if not isinstance(o_mode, int) or isinstance(o_mode, bool) or o_mode <= 0:
        return modes
    return {
        name: value
        for name, value in modes.items()
        if not (_MODE_REQUIRES.get(name, 0) & ~o_mode)
    }


ATTR_CLEANING_MODE: Final = "cleaning_mode"

#: Smart scrub for one run: `swScrub` 1 or 0, as the app sends it.
ATTR_SMART_SCRUB: Final = "smart_scrub"

#: 1 light, 2 standard, 3 hard, as the app sends it.
ATTR_RUN_PAD_WETNESS: Final = "pad_wetness"
#: Gentle mode for one room: a key of an entry in `room_passes`, Classic only.
ATTR_GENTLE: Final = "gentle"
#: The name of a level, as the suction select offers it.
ATTR_RUN_SUCTION_LEVEL: Final = "suction_level"
# Not `rooms`, which is a plain list of names in `smart_start`.
ATTR_ROOM_PASSES: Final = "room_passes"
# {region_id: {name, pmap_id}}. The names below hold the same without the map.
CONF_SMART_ZONE_DATA: Final = "smart_zone_data"
CONF_SMART_ZONE_LABELS: Final = "smart_zone_labels"

# Services
SERVICE_SMART_START: Final = "smart_start"
SERVICE_CANCEL_WAITING_START: Final = "cancel_waiting_start"
#: An action and no switch: it writes the window for the whole household, and a robot
#: was seen cleaning inside it.
SERVICE_SET_QUIET_HOURS: Final = "set_quiet_hours"
ATTR_ROOMS: Final = "rooms"
ATTR_OVERRIDE_BLOCKING: Final = "override_blocking"
#: The battery to wait for (a percentage or `auto`), how long, and what then.
#: Why: docs/development/waiting-starts.md#how-much-battery-a-start-needs
ATTR_MIN_BATTERY: Final = "min_battery"
ATTR_MAX_WAIT: Final = "max_wait"
ATTR_AFTER_MAX_WAIT: Final = "after_max_wait"
MIN_BATTERY_AUTO: Final = "auto"
DEFAULT_MAX_WAIT_MIN: Final = 120

CONF_FLOOR: Final = "floor_label"          # str — user-assigned floor name for household view
CONF_CLEAN_DELAY_MIN: Final = "clean_delay_min"   # int — delay before second robot start

DEFAULT_CLEAN_DELAY_MIN: Final = 0         # minutes

# Why: docs/development/positions.md#the-robots-axes-are-swapped-once
POSE_POINT_CM_TO_MM: Final = 10.0

#: The `frame` attribute of the maps and the tracker: in whose coordinates a point
#: is, the robot's or the iRobot map's.
#: Why: docs/development/map-pictures.md#the-rooms-map-takes-the-best-rooms-there-are
FRAME_POSE: Final = "pose"

#: The map pictures should be fetched again: a mission ended, or an area was named.
SIGNAL_MAP_IMAGES_UPDATED: Final = "roomba_plus_coverage_updated_{}"
FRAME_CLOUD_MAP: Final = "cloud_map"

# A gap in the path of a Smart Map robot that is as wide as a door is one.
GAP_THRESHOLD_MM: Final = 800     # > 80 cm gap -> doorway crossing
MIN_DOOR_WIDTH_MM: Final = 600.0  # Narrower -> likely furniture gap, not a door
MAX_DOOR_WIDTH_MM: Final = 1200.0 # Wider -> likely open archway

SERVICE_CLEAN_SEQUENCE: Final = "clean_sequence"   # start robot B when robot A finishes
SERVICE_CLEAN_OVERDUE_ROOMS: Final = "clean_overdue_rooms"
SERVICE_AUTO_CLEAN_DIRTY_ROOMS: Final = "auto_clean_dirty_rooms"
SERVICE_EXPLAIN_MISSION: Final = "explain_mission"
SERVICE_RETRY_MISSED_ROOMS: Final = "retry_missed_rooms"
SERVICE_EXCLUDE_MISSION_FROM_LEARNING: Final = "exclude_mission_from_learning"
SERVICE_GET_ROOMS: Final = "get_rooms"
SERVICE_GET_MISSIONS: Final = "get_missions"
SERVICE_GET_MISSION: Final = "get_mission"
SERVICE_PLAN_CLEAN: Final = "plan_clean"
SERVICE_DEBUG_CAPTURE_START: Final = "debug_capture_start"
SERVICE_DEBUG_CAPTURE_STOP: Final = "debug_capture_stop"
SERVICE_DEBUG_CAPTURE_GET: Final = "debug_capture_get"
SERVICE_MISSION_RECORDING_START: Final = "mission_recording_start"
SERVICE_MISSION_RECORDING_STOP: Final = "mission_recording_stop"
SERVICE_MISSION_RECORDING_GET: Final = "mission_recording_get"
SERVICE_CREATE_BACKUP: Final = "create_backup"
SERVICE_RESTORE_BACKUP: Final = "restore_backup"

# Unit conversion
SQFT_TO_M2: Final = 0.09290304   # exact SI definition: 1 ft² = 0.09290304 m²

#: Why: docs/development/classic-robots.md#the-cleaned-area-counts-in-hundreds
BBRUN_SQFT_SCALE: Final = 100

# What is known of a series before this robot has a history: iRobot's support pages,
# battery labels, and counters that were read.

@dataclass(frozen=True)
class RobotProfile:
    """The figures of a series, used until the robot has its own."""
    name: str
    battery_mah: int            # nominal NEW battery capacity (mAh)
    battery_chemistry: str      # "lipo" | "nimh"
    battery_voltage: float      # nominal pack voltage (V)
    battery_cycles_eol: int     # manufacturer rated cycle count at ~80% capacity
    # Hours of use. 0: the series has no such part.
    filter_hours: int
    main_brush_hours: int
    side_brush_hours: int
    typical_coverage_sqft: int | None   # typical per-mission area; None for mops
    map_capability: str         # "none" | "ephemeral" | "smart"
    # Why: docs/development/classic-robots.md#the-batterys-capacity-is-scaled-on-a-900
    estcap_scale_liion: float = 1.0
    estcap_scale_nimh:  float = 1.0


ROBOT_PROFILES: Final[dict[str, RobotProfile]] = {
    # Why: docs/development/classic-robots.md#the-series-is-the-first-character-of-the-part-number
    "6": RobotProfile(
        # No 600 seen so far reports its capacity.
        name="600-series",
        battery_mah=1800, battery_chemistry="nimh", battery_voltage=14.4,
        battery_cycles_eol=400,
        filter_hours=60, main_brush_hours=120, side_brush_hours=120,
        typical_coverage_sqft=800, map_capability="none",
    ),
    "e": RobotProfile(
        name="e-series",
        battery_mah=1800, battery_chemistry="lipo", battery_voltage=14.8,
        battery_cycles_eol=400,
        filter_hours=60, main_brush_hours=150, side_brush_hours=150,
        typical_coverage_sqft=1000, map_capability="ephemeral",
    ),
    "9": RobotProfile(
        # iRobot's own battery is lithium. Others, nickel too, are told by `batteryType`.
        name="900-series",
        battery_mah=3300, battery_chemistry="lipo", battery_voltage=14.4,
        battery_cycles_eol=400,
        filter_hours=60, main_brush_hours=150, side_brush_hours=150,
        typical_coverage_sqft=1500, map_capability="ephemeral",
        estcap_scale_liion=3.73,   # raw ÷ 3.73 = mAh for OEM Li-ion
        estcap_scale_nimh=1.87,    # raw ÷ 1.87 = mAh for NiMH aftermarket
    ),
    "i": RobotProfile(
        name="i-series",
        # Measured on three robots. With the 1,800 of the label a good battery is at 138 %.
        battery_mah=2488, battery_chemistry="lipo", battery_voltage=14.8,
        battery_cycles_eol=400,
        # Read from the counters of an i3+.
        filter_hours=52, main_brush_hours=312, side_brush_hours=157,
        typical_coverage_sqft=1200, map_capability="smart",
    ),
    "j": RobotProfile(
        name="j-series",
        battery_mah=2700, battery_chemistry="lipo", battery_voltage=14.8,
        battery_cycles_eol=300,
        # Main brushes: read from the counter of a j9+. The others are researched.
        filter_hours=60, main_brush_hours=312, side_brush_hours=150,
        typical_coverage_sqft=1400, map_capability="smart",
    ),
    "s": RobotProfile(
        name="s9-series",
        battery_mah=3300, battery_chemistry="lipo", battery_voltage=14.8,
        battery_cycles_eol=300,
        filter_hours=60, main_brush_hours=200, side_brush_hours=200,
        typical_coverage_sqft=2000, map_capability="smart",
    ),
    "m": RobotProfile(
        name="Braava m6",
        battery_mah=2600, battery_chemistry="lipo", battery_voltage=14.8,
        battery_cycles_eol=300,
        filter_hours=0, main_brush_hours=0, side_brush_hours=0,
        typical_coverage_sqft=None, map_capability="smart",
    ),
}

# Series that exist, so that one without a profile is told from a wrong number.
_KNOWN_IROBOT_SKU_PREFIXES: Final[frozenset[str]] = frozenset(
    "6 e r a c i j m p q s t y g".split()
)


def get_robot_profile(
    sku: str | None,
    battery_type: str | None = None,
) -> RobotProfile | None:
    """The profile of a part number, or None. `battery_type` as the robot reports it wins
    over the profile, since a battery may have been replaced by one of another kind.

    Why: docs/development/classic-robots.md#the-series-is-the-first-character-of-the-part-number
    """
    if not sku:
        return None
    prefix = sku[0].lower()
    if prefix == "r":
        series = sku[1:2]
        prefix = series if series in ("6", "9") else ""
    profile = ROBOT_PROFILES.get(prefix)
    if profile is None:
        # A series without a profile is worth a report, a wrong number is not.
        original_prefix = sku[0].lower()
        if original_prefix in _KNOWN_IROBOT_SKU_PREFIXES:
            _LOGGER.info(
                "Roomba+: SKU '%s' belongs to a known iRobot product family "
                "('%s'-prefix) without a RobotProfile entry yet — self-"
                "calibrating features will have no manufacturer prior until "
                "one is added.",
                sku, original_prefix,
            )
        else:
            _LOGGER.debug(
                "Roomba+: SKU '%s' has an unrecognised prefix — no "
                "RobotProfile available.",
                sku,
            )
        return None

    if battery_type and battery_type.lower() in ("lipo", "nimh"):
        resolved = battery_type.lower()
        if resolved != profile.battery_chemistry:
            import dataclasses as _dc
            profile = _dc.replace(profile, battery_chemistry=resolved)

    return profile

def maintenance_profile_hours(sku: str | None) -> dict[str, int]:
    """Hours by part for the series; empty without a profile. A part the series does not
    have is left out.
    """
    if not isinstance(sku, str) or not sku:
        return {}
    profile = get_robot_profile(sku)
    if profile is None:
        return {}
    hours = {
        IROBOT_PART_ROLE_FILTER: profile.filter_hours,
        IROBOT_PART_ROLE_MAIN_BRUSH: profile.main_brush_hours,
        IROBOT_PART_ROLE_SIDE_BRUSH: profile.side_brush_hours,
    }
    return {role: value for role, value in hours.items() if value > 0}


# Why: docs/development/classic-robots.md#phases
PHASE_TO_ACTIVITY: Final[dict[str, VacuumActivity]] = {
    "": VacuumActivity.IDLE,
    "charge": VacuumActivity.DOCKED,
    "evac": VacuumActivity.RETURNING,
    # At the dock and not moving.
    "padWash": VacuumActivity.DOCKED,
    # `padDry` was never seen here, so it is missing.
    # Why: docs/development/classic-robots.md#a-phase-nobody-has-seen-is-not-guessed
    "hmMidMsn": VacuumActivity.CLEANING,
    "hmPostMsn": VacuumActivity.RETURNING,
    "hmUsrDock": VacuumActivity.RETURNING,
    "pause": VacuumActivity.PAUSED,
    "run": VacuumActivity.CLEANING,
    # Prime names the finer phase. OBSERVED: a robot has sent it; ASSUMED: only read in
    # the firmware.
    "room": VacuumActivity.CLEANING,      # OBSERVED
    "zone": VacuumActivity.CLEANING,      # OBSERVED
    "refill": VacuumActivity.RETURNING,   # OBSERVED -- at the dock for water
    "oClean": VacuumActivity.CLEANING,    # ASSUMED -- ordinary clean
    "polygon": VacuumActivity.CLEANING,   # ASSUMED -- a drawn area
    "explore": VacuumActivity.CLEANING,   # ASSUMED -- mapping run
    "disc": VacuumActivity.CLEANING,      # ASSUMED -- discovery
    "travel": VacuumActivity.CLEANING,    # ASSUMED -- driving to a target
    "traversal": VacuumActivity.CLEANING, # ASSUMED
    "plan": VacuumActivity.CLEANING,      # ASSUMED
    "reloc": VacuumActivity.CLEANING,     # ASSUMED -- relocalising mid-run
    "tankEmpty": VacuumActivity.ERROR,    # ASSUMED -- cannot continue
    "binFull": VacuumActivity.ERROR,      # ASSUMED
    "kidnap": VacuumActivity.ERROR,       # ASSUMED -- picked up mid-mission
    "error": VacuumActivity.ERROR,        # ASSUMED
    # `virtual` and `cmd` are missing: nobody knows what they mean.
    "stop": VacuumActivity.IDLE,
    "stuck": VacuumActivity.ERROR,
}

# The events of a running Prime mission. `fin` is the end of the mission, not the
# arrival at the dock; `evac` also comes in the middle. `error` was never seen.
MISSION_EVENT_TYPE_TO_ACTIVITY: Final[dict[str, VacuumActivity]] = {
    "start": VacuumActivity.CLEANING,
    "reloc": VacuumActivity.CLEANING,
    "travel": VacuumActivity.CLEANING,
    "room": VacuumActivity.CLEANING,
    "traversal": VacuumActivity.CLEANING,
    "zone": VacuumActivity.CLEANING,
    "pause": VacuumActivity.PAUSED,
    "charge": VacuumActivity.DOCKED,
    "evac": VacuumActivity.RETURNING,
    "padWash": VacuumActivity.DOCKED,
    "fin": VacuumActivity.IDLE,
    "error": VacuumActivity.ERROR,
}

# Why: docs/development/classic-robots.md#each-question-has-its-own-set-of-phases
CLEANING_PHASES: Final[frozenset[str]] = frozenset({"run", "hmMidMsn", "evac"})
MISSION_END_PHASES: Final[frozenset[str]] = frozenset({"charge", "hmPostMsn", "stop"})

#: Work at the dock: neither cleaning nor an end.
DOCK_TASK_PHASES: Final[frozenset[str]] = frozenset(
    {"padWash", "padDry", "refill"}
)

# The end of a mission or a pause between rooms.
# Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
ROOM_TRANSITION_CANDIDATE_PHASES: Final[frozenset[str]] = frozenset({"charge", "hmPostMsn"})


#: In the dock, also while the Clean Base empties the bin.
DOCKED_PHASES: Final[frozenset[str]] = frozenset({"charge", "evac"})
CHARGING_PHASES: Final[frozenset[str]] = frozenset({"charge"})
#: The mission is over, even while its cycle is still set.
MISSION_STOPPED_PHASES: Final[frozenset[str]] = frozenset({"stop", "cancelled", ""})
#: Two more ends that some firmware sends.
ANY_MISSION_END_PHASES: Final[frozenset[str]] = MISSION_END_PHASES | {"completed", "cancelled"}
#: On the way to the dock, and so in no room.
DRIVE_HOME_PHASES: Final[frozenset[str]] = frozenset({"hmUsrDock", "hmMidMsn", "hmPostMsn"})
#: No robot drives this far between two positions: it is a jump. One number for the
#: picture and for the answers to requests.
#: Why: docs/development/positions.md#a-jump-starts-a-new-part
MAX_PLAUSIBLE_STEP_MM: Final = 3000.0

MOVING_PHASES: Final[frozenset[str]] = frozenset(
    {"run", "hmMidMsn", "hmPostMsn", "hmUsrDock", "stuck"}
)
#: Only here are messages expected all the time.
RUNNING_PHASES: Final[frozenset[str]] = frozenset({"run"})

#: The three sets below: docs/development/classic-robots.md#a-room-event-says-how-a-room-ended

#: Is the room finished? For what is learned from it.
ROOM_EVENT_DONE_STATUSES: Final[frozenset[int]] = frozenset({0, 6})

#: Will nothing more happen in this room? For the end of the mission.
ROOM_EVENT_SKIPPED_STATUSES: Final[frozenset[int]] = frozenset({7, 8})
ROOM_EVENT_CLOSED_AT_END_STATUSES: Final[frozenset[int]] = (
    frozenset({0, 3, 5, 6}) | ROOM_EVENT_SKIPPED_STATUSES
)

#: Was it cleaned at least once?
ROOM_EVENT_PASS_DONE_STATUSES: Final[frozenset[int]] = frozenset({0, 1})


#: `rooms_source`: a guess that waits for the cloud, and once the cloud has answered.
ROOMS_AWAITING_CLOUD: Final[str] = "awaiting_cloud"
ROOMS_FROM_CLOUD: Final[str] = "cloud"
#: The cloud had no rooms: the guess stays.
ROOMS_TRACKED: Final[str] = "tracked"
#: Nobody saw the rooms: these are the ones it was sent to.
ROOMS_REQUESTED: Final[str] = "requested"

#: After this the guess is used.
ROOMS_AWAITING_CLOUD_MAX_SEC: Final[int] = 24 * 3600

#: Less than this is the strip before a closed door.
#: Why: docs/development/classic-robots.md#a-room-event-says-how-a-room-ended
MIN_CLEANED_ROOM_SHARE: Final[float] = 0.10


# Messages in a row that say the mission is over.
END_SIGNAL_DEBOUNCE_COUNT: Final[int] = 2
# And for how long: between two rooms a lewis robot sends two such messages 21 ms
# apart.
# Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
END_SIGNAL_MIN_HOLD_SECONDS: Final[float] = 2.0

# Rooms that are still open hold the end back for this long at most: they can be
# open because their change was missed.
UNVISITED_ROOMS_MAX_SUPPRESSION_SECONDS: Final[float] = 90.0

# Two refreshes missed.
CLOUD_STALE_MINUTES: Final[int] = 60

# A cleaning robot sends several messages a minute.
MQTT_WATCHDOG_SECONDS: Final[int] = 300

# No alarm this soon after the start: leaving the dock, a robot can lose its Wi-Fi
# for about five minutes.
MQTT_WATCHDOG_START_GRACE_SECONDS: Final[int] = 420

# The health figure: `_compute_integration_health` in sensor_helpers.py.
INTEGRATION_HEALTH_TICK_SECONDS: Final[int] = 60
INTEGRATION_HEALTH_LOW_THRESHOLD: Final[int] = 50
# Also without a mission: a robot this silent is gone.
INTEGRATION_HEALTH_MQTT_STALE_HOURS: Final[float] = 24.0
# A mission the robot ran is missing in the archive for this long. A robot that did
# not clean is no fault.
INTEGRATION_HEALTH_ARC1_STALE_HOURS: Final[float] = 48.0
# The archive may be this much behind the robot: the two clocks differ.
INTEGRATION_HEALTH_REPORT_GRACE_SEC: Final[int] = 3600
# Three bands; the event is sent only when the band changes.
INTEGRATION_HEALTH_GOOD_THRESHOLD: Final[int] = 80
# The bands in order, for the device trigger.
HEALTH_BAND_RANK: Final[dict[str, int]] = {"critical": 0, "degraded": 1, "healthy": 2}


def decode_not_ready(raw: object) -> int | None:
    """The index into `READINESS_STATE_LABELS` for a `notReady`, or None. Numbers up to 10
    are their own index; above that only the table counts.

    Why: docs/development/classic-robots.md#readiness-is-looked-up-never-calculated
    """
    if not isinstance(raw, int) or isinstance(raw, bool):
        return None
    if raw < 0:
        return None
    mapped = READINESS_WIRE_TO_INDEX.get(raw)
    if mapped is not None:
        return mapped
    return raw if raw <= 10 else None


#: `notReady` to the index of its label, with the firmware's name beside it. Only what
#: was read there or in the app, no guesses.
#: Why: docs/development/classic-robots.md#readiness-is-looked-up-never-calculated
READINESS_WIRE_TO_INDEX: Final[dict[int, int]] = {
    1: 1,    # CLIFFED            -> Cliff
    2: 2,    # WHEEL_DROP_BOTH    -> Wheel drop both
    3: 3,    # WHEEL_DROP_LEFT    -> Wheel drop left
    4: 4,    # WHEEL_DROP_RIGHT   -> Wheel drop right
    6: 6,    # MAIN_BRUSH_STALLED -> Brush stall
    7: 7,    # BIN_NOT_PRESENT    -> No bin
    10: 10,  # INSIDE_RCON            -> In rcon
    15: 12,  # LOW_BATTERY            -> Insufficient charge
    16: 13,  # BIN_FULL               -> Bin full
    18: 15,  # UPGRADING_SOFTWARE     -> In cloud upgrade
    21: 18,  # SAFETY_OFFLINE         -> Safety offline
    22: 19,  # GYRO                   -> Gyro
    24: 22,  # MAP_VERSION_MISMATCH   -> Map version mismatch
    26: 26,  # POWER_OFFLINE          -> Power offline
    28: 31,  # INVALID_CAL            -> Invalid cal
    29: 32,  # INSIDE_HALO            -> In dock halo
    31: 23,  # TANK_LOW               -> Tank low
    34: 17,  # INVALID_PAD            -> Invalid pad
    35: 33,  # PAD_DETECTION_TIMEOUT  -> Pad detection timeout
    36: 34,  # EVAC_CLOGGED           -> Auto evacuation clogged
    51: 38,  # CAMERA_DEAD            -> Dead camera
    57: 39,  # BACKUP_REFUSED         -> Backup refused
    72: 66,  # TANK_LEAKING           -> Tank leaking
    # Only in the firmware of i7 and i8.
    25: 25,  # BUMPER_OFFLINE         -> Bumper offline
    32: 20,  # LID_OPEN               -> Lid open
    # Only in the firmware of the j9.
    78: 69,  # CSSC_HW_MISMATCH (ruby) -> Cleaning head hw mismatch
    23: 29,  # BATTERY_AUTH_FAILED    -> Battery auth error
    37: 35,  # CHARGING_REPLACE_BATT  -> SM bus permanent failure (app)
    38: 36,  # CHARGING_REMOVE_BATT   -> Charge timeout (app)
    # From the app.
    14: 11,  # -> Invalid command
    17: 14,  # -> Nav comms down
    19: 16,  # -> Charging sleep
    27: 30,  # PP_COMM -> Mobility offline
    40: 27,  # HARDWARE_MISMATCH (lewis) -> New cleaning head
    65: 61,  # -> Fleet disabled
    73: 67,  # -> Robot fluid level sensor broken
    74: 68,  # -> Tank fluid level sensor broken
    271: 70,  # -> Dead floor type sensor
    33: 21,  # BUMPED             -> Bumped
    # The app calls it a map problem, but it is an ordinary step.
    39: 37,  # SAVING_MAP         -> Saving map
    66: 62,  # RAAS_SUBSCRIPTION_ERROR -> Subscription expired
    67: 63,  # VISION_BOARD_DEAD       -> Dead navigation board
    68: 64,  # LOADING_MAP             -> Downloading map
    69: 65,  # DRC_OFF_DOCK            -> Off dock
}
# After this an event, then a repair notice. Chosen, not measured.
MAP_RETRAIN_WARN_MINUTES: Final[int] = 15
MAP_RETRAIN_STUCK_MINUTES: Final[int] = 45


# Why: docs/development/classic-robots.md#the-robots-own-app-has-the-word

#: Our own texts in English; translations in error_translations.py. A new one needs an
#: app that says nothing useful and a source that does.
ERROR_CATALOGUE: Final[dict[int, dict[str, str]]] = {
    101: {"label": "Battery not connected",     "description": "The battery is not detected.",                             "action": "Check that the battery is firmly seated. Contact support if needed."},
    102: {"label": "Battery not charging",      "description": "A fault was detected and the battery is not charging.",    "action": "Take the battery out and put it back in. If the robot has been near liquid, check it for water damage. Contact iRobot support if the error persists."},
    103: {"label": "Charging system fault",     "description": "The robot's charging system is not working correctly.",    "action": "Contact iRobot support."},
    104: {"label": "No charge current",         "description": "No charging current is being received.",                  "action": "Check the home base power cable and outlet. Clean the charging contacts."},
    105: {"label": "Charging current too low",  "description": "The charging current is below the expected level.",       "action": "Clean the charging contacts on the robot and home base."},
    106: {"label": "Battery too warm",          "description": "The battery temperature is too high to charge.",          "action": "Move the robot to a cooler location and wait before charging."},
    107: {"label": "Battery too cold",          "description": "The battery is too cold to charge.",                       "action": "Move the robot and its base to a room at normal room temperature (about 15–23 °C) and let it charge there."},
    108: {"label": "Battery not charging",      "description": "The battery does not charge, usually because of its temperature or because it is not an original iRobot battery.", "action": "Charge the robot at room temperature and use an original iRobot battery."},
    109: {"label": "Permanent battery fault",   "description": "The battery reports a fault that does not clear by itself.", "action": "Take the battery out for at least 15 minutes and put it back in. If the error returns, replace the battery."},
    110: {"label": "Battery cell imbalance",    "description": "Battery cells are out of balance.",                       "action": "The battery needs to be replaced. Contact iRobot support."},
    111: {"label": "Battery hardware fault",    "description": "The battery has a hardware fault.",                       "action": "Take the battery out for 15 minutes and put it back in. If the error returns, contact iRobot support about replacing the battery."},
    114: {"label": "Internal battery failure",  "description": "An internal battery failure has been detected.",          "action": "Contact iRobot support for battery replacement."},
    115: {"label": "Cell failure during charging", "description": "A battery cell failed during a charging cycle.",       "action": "Contact iRobot support for battery replacement."},
    117: {"label": "Battery not recognised",    "description": "The robot does not recognise the battery as an original iRobot battery.", "action": "Use an original iRobot battery."},
    119: {"label": "Charging timeout",          "description": "The charging cycle timed out.",                           "action": "Check the home base contacts and try restarting the charging cycle."},
    120: {"label": "Battery not ready to charge", "description": "The battery reports a fault or is not ready to charge.", "action": "Take the battery out for 15 minutes, put it back and charge again."},
    121: {"label": "Docked but not charging",   "description": "The robot is on its base but is not charging.",          "action": "Clean the charging contacts on the robot and on the base."},
}

#: iRobot's help page behind each text: C for Classic, P for Prime.
OWN_ERROR_SOURCES: Final[dict[int, str]] = {
    101: "C 8978, P 10601",
    102: "C 2436, P 10602",
    103: "C 8980, P 10603",
    104: "C 19560, P 10604",
    105: "C 8981, P 10605",
    106: "C 9945, P 10606",
    107: "C 8983, P 10607",
    108: "C 10803",
    109: "C 8985, P 10609",
    110: "P 10610",
    111: "P 10611",
    114: "P 10614",
    115: "P 10615",
    117: "P 10617",
    119: "C 19562, P 10619",
    120: "P 10620",
    121: "C 26166, P 10622",
}

#: Our description and remedy for errors whose app text points to a guide
#: (`_GUIDE_MARKERS`). The label stays the app's.
#: Why: docs/development/classic-robots.md#the-robots-own-app-has-the-word
GUIDE_ERROR_CATALOGUE: Final[dict[str, dict[int, dict[str, str]]]] = {
    "classic": {
        2: {
            "description": "The brushes cannot turn, usually because hair or debris is wound around them or their ends.",
            "action": "Take out the brushes and remove hair and debris from them, their end caps and bearings. Put them back and start again. If the error returns after cleaning, the brushes may need replacing.",
        },
        36: {
            "description": "The bin was not emptied completely into the Clean Base, or dust on the bin full sensors makes the bin read as full.",
            "action": "Empty the bin and clean the filter. Clear any debris from the opening between the bin full sensors and from behind it, where the bin sits. Wipe the sensors on the robot and the sensor windows on both sides of the bin, inside and out, with a soft, dry cloth. Scrub tarnished charging contacts with a melamine sponge or damp cloth. If the error keeps returning, contact iRobot support.",
        },
        76: {
            "description": "The robot could not install a software update and needs a restart.",
            "action": "Restart the robot; its manual gives the button sequence for your model. If the error returns, contact iRobot support.",
        },
        278: {
            "description": "The cleaning head fitted is not one this robot can use. Nothing is damaged.",
            "action": "Fit the cleaning head made for this robot model.",
        },
        1019: {
            "description": "The cleaning head fitted is not one this robot can use. Nothing is damaged.",
            "action": "Fit the cleaning head made for this robot model.",
        },
        # Errors of the dock.
        457: {
            "description": "The dock cannot refill the robot, often because the charging contacts are dirty.",
            "action": "Unplug the dock for 60 seconds. Clean the metal charging contacts on the robot and the dock with a slightly damp melamine sponge or cloth until they shine, then plug the dock in and put the robot back.",
        },
        502: {
            "description": "The robot does not charge properly on its dock, often because the charging contacts are dirty.",
            "action": "Unplug the dock for 60 seconds. Clean the metal charging contacts on the robot and the dock with a slightly damp melamine sponge or cloth until they shine, then plug the dock in and put the robot back.",
        },
    },
    "prime": {
        44: {
            "description": "The pump that wets the pad may not start when a vacuum-and-mop job begins.",
            "action": "Restart the robot off the dock: hold the power button for 10 seconds, then for 3 seconds to switch it on. If the error returns, take out the bin, clean the metal contacts on the bin and the robot, check that both contacts on the robot sit at the same height, and put the bin back until both latches click. Contact iRobot support if it persists.",
        },
        360: {
            "description": "The robot cannot communicate with its dock, so the dock does not empty the bin.",
            "action": "Check that the dock has power. Wipe the docking sensor window on the dock and the robot's bumper with a clean, dry cloth, and clean the charging contacts on both. Then send the robot home from about 2.5 m away; restart it if the error persists.",
        },
    },
}

#: The same for these. For 278 and 1019 the app's own text names part and remedy.
GUIDE_ERROR_SOURCES: Final[dict[tuple[str, int], str]] = {
    ("classic", 2): "C 8957, Classic app flow for 2",
    ("classic", 36): "C 8973, C 8994, Classic app flow for 36 and 216",
    ("classic", 76): "C 28311, the Classic app's text (restart)",
    ("classic", 278): "the Classic app's text (the part, nothing damaged)",
    ("classic", 1019): "the Classic app's text (the part, nothing damaged)",
    ("classic", 457): "C 19562, C 26166, P 40457 (contacts), Classic app flow for the contacts",
    ("classic", 502): "C 19562, C 26166, Classic app flow for the contacts",
    ("prime", 44): "P 10544",
    ("prime", 360): "P 40360",
}

_GUIDE_MARKERS: Final = (
    "step-by-step guide",
    "learn more",
    "show me how",
    "help article",
    "troubleshooting steps",
)

#: The `source` of an entry.
SOURCE_CLASSIC_APP: Final = "classic_app"
SOURCE_PRIME_APP: Final = "prime_app"
SOURCE_ROOMBA_PLUS: Final = "roomba_plus"


def _short_language(language: str | None) -> str:
    return str(language or "en").replace("_", "-").split("-")[0].lower() or "en"


def _own_entry(code: int, language: str) -> dict[str, str]:
    base = ERROR_CATALOGUE.get(code)
    if base is None:
        return {}
    from .error_translations import ERROR_CATALOGUE_TRANSLATIONS

    localised = ERROR_CATALOGUE_TRANSLATIONS.get(language, {}).get(code, {})
    entry = {key: localised.get(key) or value for key, value in base.items()}
    entry["source"] = SOURCE_ROOMBA_PLUS
    return entry


def _guide_entry(
    app: dict[str, str],
    generation: str,
    code: int,
    language: str,
    english: Mapping[str, str] | None,
) -> dict[str, str]:
    """The app's label with our description and remedy, or {} when the app's text says
    enough.
    """
    ours = GUIDE_ERROR_CATALOGUE[generation].get(code)
    content = str((english or {}).get("content") or "").lower()
    if not app or ours is None or not any(m in content for m in _GUIDE_MARKERS):
        return {}
    from .error_translations import GUIDE_ERROR_TRANSLATIONS

    localised = GUIDE_ERROR_TRANSLATIONS.get(language, {}).get((generation, code), {})
    entry = {"label": app["label"]}
    entry.update({key: localised.get(key) or value for key, value in ours.items()})
    entry["source"] = SOURCE_ROOMBA_PLUS
    return entry


def _app_entry(found: Mapping[str, str] | None, source: str) -> dict[str, str]:
    label = (found or {}).get("label") or (found or {}).get("title")
    if not label:
        return {}
    entry = {"label": label, "source": source}
    if (found or {}).get("content"):
        entry["description"] = str((found or {})["content"])
    return entry


def get_localized_error_entry(
    code: Any,
    language: str | None,
    *,
    prime: bool,
    sku: str | None = None,
    clean_base: bool = False,
    robot_name: str | None = None,
) -> dict[str, str]:
    """`label`, `description`, `action` and `source` of an error; {} when nobody has a
    text for it. iRobot's texts hold `@val` for the robot's name.

    Why: docs/development/classic-robots.md#the-robots-own-app-has-the-word
    """
    try:
        number = int(code)
    except (TypeError, ValueError):
        return {}
    if number <= 0:
        # 0 is no error, though the Classic app has a text for it.
        return {}
    lang = _short_language(language)
    if prime:
        app = _app_entry(vendor_error(number, lang), SOURCE_PRIME_APP)
        other = _app_entry(classic_vendor_error(number, lang), SOURCE_CLASSIC_APP)
        entry = (
            _guide_entry(app, "prime", number, lang, vendor_error(number, "en"))
            or app
            or _own_entry(number, lang)
            or _guide_entry(other, "classic", number, lang, classic_vendor_error(number, "en"))
            or other
        )
    else:
        app = _app_entry(
            classic_vendor_error(number, lang, sku=sku, clean_base=clean_base),
            SOURCE_CLASSIC_APP,
        )
        dock = _app_entry(classic_dock_text(number, lang), SOURCE_CLASSIC_APP)
        entry = (
            _own_entry(number, lang)
            or _guide_entry(
                app, "classic", number, lang,
                classic_vendor_error(number, "en", sku=sku, clean_base=clean_base),
            )
            or app
            or _guide_entry(
                dock, "classic", number, lang, classic_dock_text(number, "en"))
            or dock
            or _app_entry(vendor_error(number, lang), SOURCE_PRIME_APP)
        )
    name = robot_name if isinstance(robot_name, str) and robot_name else "Roomba"
    return {key: value.replace("@val", name) for key, value in entry.items()}


def error_label(
    code: Any,
    *,
    prime: bool,
    sku: str | None = None,
    clean_base: bool = False,
    robot_name: str | None = None,
) -> str | None:
    """The English label, for states and diagnostics: it must not follow the language."""
    return get_localized_error_entry(
        code, "en", prime=prime, sku=sku, clean_base=clean_base, robot_name=robot_name
    ).get("label")


def not_ready_entry(
    raw: Any,
    language: str | None,
    *,
    sku: str | None = None,
    robot_name: str | None = None,
) -> dict[str, str]:
    """What the Classic app says to a refusal to start; {} when it has no text. It goes by
    the robot's number, not by our index.
    """
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return {}
    text = classic_not_ready_text(raw, _short_language(language), sku=sku)
    if not text:
        return {}
    name = robot_name if isinstance(robot_name, str) and robot_name else "Roomba"
    return {
        key: text[app].replace("@val", name)
        for key, app in (("label", "label"), ("description", "content"))
        if text.get(app)
    }


def not_ready_help_id(raw: Any) -> str | None:
    """The key of iRobot's help page for a refusal to start."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    help_id = classic_help_id(not_ready=raw)
    return help_id if isinstance(help_id, str) else None


def error_help_id(code: Any, *, prime: bool) -> str | None:
    """The key of iRobot's help page for an error; the generations count differently."""
    help_id = prime_help_id(code) if prime else classic_help_id(code)
    return help_id if isinstance(help_id, str) else None


#: A phase to the state of the sensor. Lower case, since Home Assistant accepts
#: nothing else as the key of a translated state.
PHASE_LABELS: Final[dict[str, str]] = {
    "new":           "new_mission",
    "resume":        "resumed",
    "recharge":      "recharging",
    "completed":     "mission_completed",
    "cancelled":     "cancelled",
    "pause":         "paused",
    "chargingerror": "base_unplugged",
    "chgerr":        "base_unplugged",
    "chargingError": "base_unplugged",
    "charge":        "charging",
    "run":           "running",
    "evac":          "emptying_bin",
    "stop":          "stopped",
    "stuck":         "stuck",
    "hmUsrDock":     "sent_home",
    "hmUsrChrg":     "sent_to_charge",
    "hmMidMsn":      "docking_mid_mission",
    "hmPostMsn":     "returning_after_mission",
    "mapUpd":        "updating_map",
    # A second spelling.
    "mapupd":        "updating_map",
    "refill":        "refilling_tank",
    "padWash":       "washing_pad",
    "padDry":        "drying_pad",
    "stale":         "not_responding",
    # An empty phase is missing: it can mean that nothing was received yet.
    "binFull":    "bin_full",
    "disc":       "discovering",
    "error":      "error",
    "explore":    "exploring",
    "kidnap":     "picked_up",
    "oClean":     "spot_cleaning",
    "plan":       "planning",
    "polygon":    "cleaning_area",
    "reloc":      "relocating",
    "room":       "cleaning_room",
    "tankEmpty":  "tank_empty",
    "travel":     "travelling",
    "traversal":  "traversing",
    "zone":       "cleaning_zone",
}

#: The names of the app, by index.
READINESS_STATE_LABELS: Final[dict[int, str]] = {
    0: 'None',
    1: 'Cliff',
    2: 'Wheel drop both',
    3: 'Wheel drop left',
    4: 'Wheel drop right',
    5: 'Final docking',
    6: 'Brush stall',
    7: 'No bin',
    8: 'Nav crash',
    9: 'Misconfigured',
    10: 'In rcon',
    11: 'Invalid command',
    12: 'Insufficient charge',
    13: 'Bin full',
    14: 'Nav comms down',
    15: 'In cloud upgrade',
    16: 'Charging sleep',
    17: 'Invalid pad',
    18: 'Safety offline',
    19: 'Gyro',
    20: 'Lid open',
    21: 'Bumped',
    22: 'Map version mismatch',
    23: 'Tank low',
    24: 'No pad',
    25: 'Bumper offline',
    26: 'Power offline',
    27: 'New cleaning head',
    28: 'Schedule no clock',
    29: 'Battery auth error',
    30: 'Mobility offline',
    31: 'Invalid cal',
    32: 'In dock halo',
    33: 'Pad detection timeout',
    34: 'Auto evacuation clogged',
    35: 'SM bus permanent failure',
    # Can pass on a healthy robot; it is no sign of a bad battery alone.
    36: 'Charge timeout',
    37: 'Saving map',
    38: 'Dead camera',
    39: 'Backup refused',
    40: 'Safety fault confinement',
    41: 'Safety fault tilt',
    42: 'Safety fault rollover',
    43: 'Safety fault lift',
    44: 'Safety fault emergency stop',
    45: 'Safety fault hardware',
    46: 'Safety fault unknown',
    47: 'Safety fault handle lift',
    48: 'Localization failed',
    49: 'Low beacon count',
    50: 'Precheck refused',
    51: 'Safety fault drive stall left',
    52: 'Safety fault drive stall right',
    53: 'Not docked',
    54: 'Bridge not confined',
    55: 'Bridge does not reach dock',
    56: 'Bridge does not reach yard',
    57: 'Wheel motor overtemp',
    58: 'Wheel motor undertemp',
    59: 'Blade motor overtemp',
    60: 'Blade motor undertemp',
    61: 'Fleet disabled',
    62: 'Subscription expired',
    63: 'Dead navigation board',
    64: 'Downloading map',
    65: 'Off dock',
    66: 'Tank leaking',
    67: 'Robot fluid level sensor broken',
    68: 'Tank fluid level sensor broken',
    69: 'Cleaning head hw mismatch',
    70: 'Dead floor type sensor',
    71: 'Unknown',
    72: 'Ota update',
}

#: `dock.state` of a Clean Base. 364 is in no app; its source is not known.
CLEAN_BASE_STATUS_SLUGS: Final[dict[int, str]] = {
    -2: "not_available",
    -1: "unknown",
    300: "ready",
    301: "ready",
    302: "empty",
    303: "empty",
    304: "stopping",
    350: "bag_missing",
    351: "clogged",
    352: "sealing_problem",
    353: "bag_full",
    354: "motor_problem",
    355: "bag_almost_full",
    360: "ir_comms_problem",
    364: "bin_full_sensors_not_cleared",
    365: "hardware_issue",
}

JOB_INITIATOR_SLUGS: Final[dict[str, str]] = {
    "schedule": "schedule",
    "rmtApp": "remote_app",
    "manual": "manual",
    "localApp": "local_app",
    "demand": "demand",
    "none": "none",
    "dockBtn": "dock_button",
    "alexa": "alexa",
    "google": "google",
    "matter": "matter",
    "siri": "siri",
    "ifttt": "ifttt",
    "iftttc": "ifttt",
    "homey": "homey",
    "openHAB": "openhab",
    "yonomi": "yonomi",
    "bosch": "bosch",
    "swisscom": "swisscom",
    "alismart": "alismart",
    "team": "teamed_robot",
    "cloud": "cloud",
    "rmtAuto": "remote_automation",
    "loclAuto": "local_automation",
    "simAuto": "simulated_automation",
    "wifi": "wifi",
    "shell": "shell",
    "internal": "internal",
    "unknown": "unknown",
}

#: `detectedPad`. One value has two spellings. `padPlate` and `noPad` are the plate
#: without a cloth.
MOP_PAD_SLUGS: Final[dict[str, str]] = {
    "reusableDry": "reusable_dry",
    "reusableWet": "reusable_wet",
    "reusablewet": "reusable_wet",
    "dispDry": "disposable_dry",
    "dispWet": "disposable_wet",
    "padPlate": "plate_fitted",
    "noPad": "no_plate",
    "invalid": "no_pad",
}

MOP_BEHAVIOR_SLUGS: Final[dict[int, str]] = {
    15: "no_mop",
    25: "extended",
    67: "standard",
    85: "deep",
}

CARPET_BOOST_SLUGS: Final[dict[str, str]] = {
    "auto": "auto",
    "performance": "performance",
    "eco": "eco",
    "n-a": "not_available",
}

CLEAN_MODE_SLUGS: Final[dict[str, str]] = {
    "auto": "auto",
    "one": "one_pass",
    "two": "two_passes",
    "n-a": "not_available",
}

# Attributes
ATTR_CLEANING_TIME: Final = "cleaning_time"
ATTR_CLEANED_AREA: Final = "cleaned_area"
ATTR_ERROR: Final = "error"
ATTR_ERROR_CODE: Final = "error_code"
ATTR_POSITION: Final = "position"
ATTR_SOFTWARE_VERSION: Final = "software_version"
ATTR_BIN_FULL: Final = "bin_full"
ATTR_BIN_PRESENT: Final = "bin_present"

ATTR_DETECTED_PAD: Final = "detected_pad"
ATTR_LID_CLOSED: Final = "lid_closed"
ATTR_TANK_PRESENT: Final = "tank_present"
ATTR_TANK_LEVEL: Final = "tank_level"

# Lower case, since they are translated states of a select.
FAN_SPEED_AUTOMATIC: Final = "automatic"
FAN_SPEED_ECO: Final = "eco"
FAN_SPEED_PERFORMANCE: Final = "performance"
FAN_SPEEDS: Final[list[str]] = [FAN_SPEED_AUTOMATIC, FAN_SPEED_ECO, FAN_SPEED_PERFORMANCE]

OVERLAP_STANDARD: Final = 67
OVERLAP_DEEP: Final = 85
OVERLAP_EXTENDED: Final = 25
MOP_STANDARD: Final = "Standard"
MOP_DEEP: Final = "Deep"
MOP_EXTENDED: Final = "Extended"
BRAAVA_MOP_BEHAVIORS: Final[list[str]] = [MOP_STANDARD, MOP_DEEP, MOP_EXTENDED]
BRAAVA_SPRAY_AMOUNT: Final[list[int]] = [1, 2, 3]

# Diagnostics
DIAG_REDACT_KEYS: Final[set[str]] = {
    CONF_BLID,
    "host",
    "password",
    "blid",
    "irobot_password",
    "irobot_username",
}

# Capability detection
def has_carpet_boost(state: dict[str, Any]) -> bool:
    """Whether the robot has carpet boost: `cap.carpetBoost` is 1, or, on a robot
    without any `cap`, the two fields are there.

    Why: docs/development/classic-robots.md#a-declared-ability-is-not-a-working-one
    """
    cap = state.get("cap")
    if isinstance(cap, dict) and cap:
        return cap.get("carpetBoost") == 1
    return "carpetBoost" in state and "vacHigh" in state


def has_pose(state: dict[str, Any]) -> bool:
    """Whether the robot declares a position, which some do without sending one. It tells
    a 600-series from the others. For a real position: `reports_local_pose`.

    Why: docs/development/classic-robots.md#a-declared-ability-is-not-a-working-one
    """
    pose = (state.get("cap") or {}).get("pose")
    return isinstance(pose, int) and not isinstance(pose, bool) and pose >= 1


#: Started at the robot or its dock, where no rooms can be chosen.
ROBOT_SIDE_INITIATORS: Final[frozenset[str]] = frozenset({"manual", "dockBtn"})


#: Commands inside a mission. They name no rooms, so the one that started it still
#: describes it.
IN_MISSION_COMMANDS: Final[frozenset[str]] = frozenset({"pause", "resume", "skip"})


#: What a mission was sent to.
MISSION_SCOPE_ROOMS: Final = "rooms"
MISSION_SCOPE_WHOLE_HOME: Final = "whole_home"


def reports_local_pose(state: dict[str, Any]) -> bool:
    """Whether the robot sends its position by itself. A Smart Map robot may still answer
    when asked.

    Why: docs/development/positions.md#three-sources
    """
    return state.get("pose") is not None


#: The two figures come in different messages, so allow a day between them.
RUNTIME_SLACK_HOURS: Final = 24
RUNTIME_CEILING_HOURS: Final = 24 * 365 * 10


def prime_runtime_hours(shadows: Any) -> tuple[int | None, str | None]:
    """(hours, None), or (hours, reason) when they cannot be true, or (None, None).

    Why: docs/development/classic-robots.md#the-running-time-stands-in-one-of-two-places
    """
    if not isinstance(shadows, Mapping):
        return None, None
    current = shadows.get("ro-currentstate")
    runtime = current.get("runtimeStats") if isinstance(current, Mapping) else None
    hours = runtime.get("hr") if isinstance(runtime, Mapping) else None
    if isinstance(hours, bool) or not isinstance(hours, (int, float)):
        return None, None
    hours = int(hours)
    if hours < 0:
        return hours, "negative"
    stats = shadows.get("ro-stats")
    bbsys = stats.get("bbsys") if isinstance(stats, Mapping) else None
    powered = bbsys.get("hr") if isinstance(bbsys, Mapping) else None
    if (
        isinstance(powered, (int, float)) and not isinstance(powered, bool)
        and hours > int(powered) + RUNTIME_SLACK_HOURS
    ):
        return hours, "longer_than_powered_on"
    if hours > RUNTIME_CEILING_HOURS:
        return hours, "longer_than_ten_years"
    return hours, None


def lifetime_hours(state: Mapping[str, Any]) -> int:
    """The hours the robot has run in its life; 0 when it does not say.

    Why: docs/development/classic-robots.md#the-running-time-stands-in-one-of-two-places
    """
    for key in ("runtimeStats", "bbrun"):
        block = state.get(key)
        if not isinstance(block, Mapping):
            continue
        value = block.get("hr")
        if value is None or isinstance(value, bool):
            continue
        try:
            hours = int(value)
        except (TypeError, ValueError):
            continue
        if hours > 0:
            return hours
    return 0


def has_smart_map(state: dict[str, Any]) -> bool:
    """Whether the robot has stored maps."""
    return bool(state.get("pmaps"))


def is_mop(state: dict[str, Any]) -> bool:
    """Whether the robot can mop. A Combo can too: for "has no brushes" ask `is_braava`."""
    return "detectedPad" in state


def is_braava(state: dict[str, Any]) -> bool:
    """Whether it is a Braava, by the "m" of its part number: a field can be missing from
    a working robot's messages. Without a number, any robot that mops.
    """
    sku = state.get("sku")
    if not isinstance(sku, str) or not sku:
        return is_mop(state)
    return sku[0].lower() == "m"


#: Added to the state by Roomba+: this dock has answered as a Clean Base before.
CLEAN_BASE_SEEN_KEY: Final = "_roomba_plus_clean_base_seen"


def clean_base_answers(state: dict[str, Any]) -> bool:
    """Whether the dock answers as a Clean Base: with a firmware version or a part number.

    Why: docs/development/classic-robots.md#a-clean-base-is-known-by-its-firmware-or-part-number
    """
    dock = state.get("dock") or {}
    if not isinstance(dock, dict):
        return False
    return bool(dock.get("fwVer") or dock.get("pn"))


def dock_is_silent(state: dict[str, Any]) -> bool:
    """Whether the dock reports that it is there and nothing else."""
    dock = state.get("dock")
    if not isinstance(dock, dict):
        return False

    def empty(value: Any) -> bool:
        return value is None or (
            isinstance(value, dict) and all(empty(v) for v in value.values())
        )

    return all(empty(v) for k, v in dock.items() if k != "known")


def has_clean_base(state: dict[str, Any]) -> bool:
    """Whether there is a Clean Base: it answers as one, or did before and is silent now.

    Why: docs/development/classic-robots.md#a-clean-base-is-known-by-its-firmware-or-part-number
    """
    return clean_base_answers(state) or (
        state.get(CLEAN_BASE_SEEN_KEY) is True and dock_is_silent(state)
    )


def active_charge_cycles(bbchg3: dict[str, Any]) -> int | None:
    """Charges of the battery that is in the robot now, or None.

    Why: docs/development/classic-robots.md#the-batterys-capacity-is-scaled-on-a-900
    """
    nimh_cycles = bbchg3.get("nNimhChrg") or 0
    if nimh_cycles > 0:
        return int(nimh_cycles)
    cycles = bbchg3.get("nLithChrg") or bbchg3.get("nAvail")
    return int(cycles) if cycles else None


def estcap_to_mah(
    raw_estcap: float | int | None,
    estcap_scale_liion: float,
    estcap_scale_nimh: float,
    nimh_cycles: int | None,
) -> float | None:
    """`estCap` in mAh, or None.

    Why: docs/development/classic-robots.md#the-batterys-capacity-is-scaled-on-a-900
    """
    if not raw_estcap:
        return None
    if estcap_scale_liion == 1.0 and estcap_scale_nimh == 1.0:
        return float(raw_estcap)
    scale = estcap_scale_nimh if (nimh_cycles or 0) > 0 else estcap_scale_liion
    return round(float(raw_estcap) / scale)


REGION_TYPE_ICONS: Final[dict[str, str]] = {
    "bathroom":          "mdi:shower",
    "bedroom":           "mdi:bed-king",
    "breakfast_room":    "mdi:silverware-fork-knife",
    "closet":            "mdi:hanger",
    "den":               "mdi:sofa-single",
    "dining_room":       "mdi:silverware-fork-knife",
    "entryway":          "mdi:door-open",
    "family_room":       "mdi:sofa-single",
    "foyer":             "mdi:door-open",
    "garage":            "mdi:garage",
    "guest_bathroom":    "mdi:shower",
    "guest_bedroom":     "mdi:bed-king",
    "hallway":           "mdi:shoe-print",
    "kitchen":           "mdi:fridge",
    "kids_room":         "mdi:teddy-bear",
    "laundry_room":      "mdi:washing-machine",
    "living_room":       "mdi:sofa",
    "lounge":            "mdi:sofa",
    "media_room":        "mdi:television",
    "mud_room":          "mdi:landslide",
    "office":            "mdi:chair-rolling",
    "pantry":            "mdi:archive",
    "playroom":          "mdi:teddy-bear",
    "primary_bathroom":  "mdi:shower",
    "primary_bedroom":   "mdi:bed-king",
    "recreation_room":   "mdi:sofa",
    "storage_room":      "mdi:archive",
    "study":             "mdi:bookshelf",
    "sun_room":          "mdi:sun-angle",
    "workshop":          "mdi:toolbox",
    "outside":             "mdi:asterisk",
    "basement":            "mdi:home-floor-b",
    "unfinished_basement": "mdi:home-floor-b",
    "default":             "mdi:map-marker",
    "custom":              "mdi:map-marker",
}


# Region ID extraction

def extract_region_id(item: object) -> str:
    """The id of a region: a string, `region_id` as Roomba+ sends it, or `rid` as the app
    does. Empty when it is none of them.
    """
    if isinstance(item, dict):
        return str(item.get("rid") or item.get("region_id") or "")
    return str(item) if item is not None else ""


# Days between two cleanings. Three per week is every 7/3 days, on no fixed weekday.
CONF_ROOM_SCHEDULE = "room_schedule"
CONF_CORRELATION_ENTITIES = "correlation_entities"
ROOM_SCHEDULE_LEARNED = "learned"
ROOM_SCHEDULE_INTERVALS: dict[str, float] = {
    "daily": 1.0,
    "every_2_days": 2.0,
    "three_per_week": 7.0 / 3.0,
    "weekly": 7.0,
}


def room_slug(value: str) -> str:
    """A room's name as an id: "Küche" is "kuche". The map gives it to the card and
    `clean_room` gets it back, so both must use this one. Never empty, and without
    accents, which the card refuses.
    """
    import re as _re  # noqa: PLC0415
    import unicodedata as _ud  # noqa: PLC0415

    decomposed = _ud.normalize("NFD", value)
    ascii_only = "".join(c for c in decomposed if not _ud.combining(c))
    slug = _re.sub(r"[^a-zA-Z0-9]+", "_", ascii_only).strip("_").lower()
    return _re.sub(r"_+", "_", slug) or "room"


#: What the robot can still do with an error that keeps it from starting.
#: Why: docs/development/classic-robots.md#four-errors-keep-a-prime-robot-from-starting
PRIME_BLOCKING_FAULTS: Final[dict[int, frozenset[str]]] = {
    234: frozenset({"vacuum"}),
    286: frozenset(),
    287: frozenset({"mop"}),
    290: frozenset({"vacuum"}),
}


#: iRobot's own severity and what is still possible, for each error. `maintanance` is
#: spelled as in the app.
#: Why: docs/development/classic-robots.md#four-errors-keep-a-prime-robot-from-starting
PRIME_ERROR_SEVERITY: Final[dict[int, tuple[str, int]]] = {
    1: ('p3', 0),
    2: ('p3', 0),
    4: ('p3', 0),
    5: ('p3', 0),
    6: ('p3', 0),
    7: ('p3', 0),
    9: ('p3', 0),
    10: ('p3', 0),
    12: ('p3', 0),
    14: ('p3', 0),
    16: ('p3', 0),
    18: ('p3', 0),
    19: ('p3', 0),
    22: ('p3', 0),
    24: ('p3', 0),
    26: ('p3', 0),
    29: ('p3', 0),
    30: ('p3', 0),
    32: ('p3', 0),
    33: ('p3', 0),
    35: ('standard', 5),
    36: ('standard', 3),
    42: ('p3', 0),
    44: ('p3', 0),
    46: ('p3', 0),
    47: ('p3', 0),
    48: ('p3', 0),
    66: ('p2', 0),
    68: ('p2', 0),
    69: ('p3', 0),
    101: ('p3', 0),
    102: ('p3', 0),
    103: ('p3', 0),
    104: ('p3', 0),
    105: ('p3', 0),
    106: ('p3', 0),
    107: ('p3', 0),
    109: ('p3', 0),
    110: ('p3', 0),
    111: ('p3', 0),
    114: ('p2', 0),
    115: ('p2', 0),
    117: ('p3', 0),
    119: ('p3', 0),
    120: ('p3', 0),
    121: ('p3', 0),
    201: ('p3', 0),
    202: ('p3', 0),
    207: ('p3', 0),
    210: ('p3', 0),
    215: ('p3', 0),
    216: ('p3', 0),
    218: ('p3', 0),
    222: ('p3', 0),
    224: ('p3', 0),
    228: ('p3', 0),
    231: ('standard', 5),
    234: ('p3', 5),
    237: ('p3', 0),
    238: ('p3', 0),
    239: ('p3', 0),
    251: ('p2', 0),
    266: ('p2', 0),
    268: ('p3', 0),
    283: ('p3', 0),
    284: ('p2', 0),
    285: ('p3', 0),
    286: ('contextual', 0),
    287: ('internal', 2),
    290: ('internal', 5),
    350: ('p3', 3),
    353: ('p3', 3),
    360: ('p3', 0),
    365: ('p3', 0),
    450: ('p3', 5),
    451: ('standard', 5),
    455: ('p3', 5),
    457: ('p3', 0),
    464: ('p3', 7),
    510: ('p3', 3),
    513: ('p3', 5),
    517: ('p3', 5),
    520: ('p3', 0),
    653: ('standard', 5),
    654: ('standard', 5),
    660: ('p3', 0),
    668: ('standard', 5),
    669: ('p3', 5),
    670: ('p3', 5),
    671: ('standard', 5),
    672: ('standard', 5),
    751: ('p3', 5),
    752: ('p3', 5),
    756: ('standard', 5),
    757: ('p3', 0),
    1000: ('p3', 0),
    1001: ('p3', 0),
    1008: ('p3', 0),
    1010: ('p3', 0),
    1025: ('p3', 0),
    1026: ('p3', 0),
    1028: ('p2', 0),
    1029: ('p2', 0),
    1030: ('p2', 0),
    1034: ('p3', 4),
    3100: ('p3', 0),
    3110: ('p3', 0),
    3120: ('p3', 0),
    3130: ('p3', 0),
    3140: ('p3', 0),
    3150: ('p3', 0),
    3160: ('p3', 0),
    3171: ('p3', 0),
    3172: ('p3', 0),
    3181: ('p3', 0),
    3182: ('p3', 0),
    3190: ('p3', 0),
    3191: ('p3', 0),
    3210: ('p2', 0),
    3211: ('internal', 7),
    3212: ('p2', 0),
    3310: ('p2', 0),
    3410: ('p3', 0),
    3420: ('p3', 0),
    3431: ('p3', 0),
    3432: ('p3', 0),
    3510: ('p3', 0),
    3511: ('p3', 0),
    3512: ('p3', 0),
    3520: ('p3', 0),
    3521: ('p3', 0),
    3522: ('p3', 0),
    3530: ('p3', 0),
    3531: ('p3', 0),
    3532: ('p3', 0),
    3540: ('p3', 0),
    3541: ('p3', 0),
    3542: ('p3', 0),
    3600: ('p3', 0),
    3610: ('p3', 0),
    3621: ('p3', 0),
    3622: ('p3', 0),
    3623: ('p3', 0),
    3624: ('p3', 0),
    3625: ('p3', 0),
    3626: ('p3', 0),
    3627: ('p3', 0),
    3628: ('p3', 0),
    3629: ('p3', 0),
    3630: ('p3', 0),
    3640: ('p3', 0),
    3650: ('p3', 0),
    3660: ('p3', 0),
    3670: ('p3', 0),
    3671: ('p3', 0),
    3672: ('p3', 0),
    3673: ('p3', 0),
    3680: ('p3', 0),
    3681: ('p3', 0),
    3690: ('p3', 0),
    3810: ('p3', 0),
    3821: ('p3', 0),
    3822: ('p3', 0),
    3823: ('p3', 0),
    3824: ('p3', 0),
    3830: ('p3', 0),
    3840: ('p3', 0),
    4001: ('maintanance', 0),
    4002: ('p3', 0),
    4003: ('maintanance', 0),
    4004: ('p3', 0),
}


def state_slug(value: str) -> str:
    """A label ("Wheel drop both") or a name of the robot's ("dockBtn") as a state for a
    translation. Never empty, which Home Assistant would refuse.
    """
    import re as _re  # noqa: PLC0415

    with_boundaries = _re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    slug = _re.sub(r"[^a-zA-Z0-9]+", "_", with_boundaries).strip("_").lower()
    return slug or "unknown"


def map_options_changed_signal(blid: str) -> str:
    """Options of the map were saved without a reload."""
    return f"{DOMAIN}_map_options_changed_{blid}"


def dock_recorded_signal(blid: str) -> str:
    """The user recorded the dock where the robot stands."""
    return f"{DOMAIN}_dock_recorded_{blid}"


def maintenance_items_signal(blid: str) -> str:
    """The maintenance entries were worked out anew."""
    return f"{DOMAIN}_maintenance_items_{blid}"


def maintenance_event_signal(blid: str) -> str:
    """An entry became due or overdue, was done or put off."""
    return f"{DOMAIN}_maintenance_event_{blid}"


def maintenance_changed_signal(blid: str) -> str:
    """The maintenance data changed without a message of the robot."""
    return f"{DOMAIN}_maintenance_changed_{blid}"


#: Prime entities that Classic has too: a new one gets the Classic entity id, so that
#: one automation fits both.
NEUTRAL_PRIME_KEYS: frozenset[str] = frozenset({
    "prime_phase", "prime_error", "prime_readiness", "prime_firmware_version",
    "prime_canceled_missions", "prime_failed_missions",
    "prime_successful_missions", "prime_total_missions",
    "prime_rooms_overdue", "prime_dock_tank_level", "prime_schedule",
    "prime_child_lock", "prime_eco_charge",
})


def neutral_object_id(key: str) -> str:
    """The object id a new entity with this key gets."""
    return key.removeprefix("prime_") if key in NEUTRAL_PRIME_KEYS else key


def prime_room_outlines_signal(blid: str) -> str:
    """The outlines of the Prime rooms were read."""
    return f"{DOMAIN}_prime_room_outlines_{blid}"


def mission_store_changed_signal(blid: str) -> str:
    """The mission records changed without a message of the robot: the cloud added
    something.
    """
    return f"{DOMAIN}_mission_store_changed_{blid}"
