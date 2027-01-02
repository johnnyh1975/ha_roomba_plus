"""What an entry keeps while it runs."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry

from .mission_status import MissionStatus
from .battery_estimate import BatteryClock
from .command_watch import FrozenStateDetector
from .position_room import PathTurnLearner, PositionRoomTracker
from .reported_state import roomba_reported_state
from .robot_command import RobotCommand

if TYPE_CHECKING:
    from .prime_rest import PrimeRest
    from roombapy_prime.models import TimeEstimates
    from .mission_archive import MissionArchive
    from .prime_mission_archive import PrimeMissionArchive
    from roombapy import RoombaClient
    from roombapy_prime import ClassicRobot, Home, PrimeRobot
    from roombapy_prime.models import RobotSerialInfo
    from .blocking_manager import BlockingManager
    from .battery_wait import BatteryWait
    from .cloud_coordinator import IrobotCloudCoordinator
    from .capabilities import RobotCapabilities
    from .const import RobotProfile
    from .geometry_store import GeometryStore
    from .grid_store import GridStore
    from .room_seg_store import RoomSegStore
    from .umf_aligner import UmfAligner
    from .maintenance_model import MaintenanceTracker
    from .maintenance_store import MaintenanceStore
    from .mission_store import MissionStore
    from .map_renderer import MapRenderer
    from .live_position import LivePositionStream
    from .obstacle_review import ObstacleReviewChecker
    from .dock_sleep import DockSleep
    from .presence_manager import PresenceManager
    from .dirt_threshold_manager import DirtThresholdManager
    from .outline_store import OutlineStore
    from .mission_trajectory_store import MissionTrajectoryStore
    from .freeze_snapshot_store import FreezeSnapshotStore
    from .robot_profile_store import RobotProfileStore
    from .mission_flow import MissionFlow
    from .mission_timer_store import MissionTimerStore
    from .single_cleanings import SingleCleanings
    from .prime_coordinator import (
        PrimeCoordinator,
        PrimePartsCoordinator,
        PrimeScheduleCoordinator,
        PrimeStatusCoordinator,
    )


class MapCapability(Enum):
    """The map of a robot.

    NONE: a 600, no positions. EPHEMERAL: a 900, positions but no map of its own; Roomba+ makes one.
    SMART: i, j, s and m series, maps that last.
    """

    NONE = "none"
    EPHEMERAL = "ephemeral"
    SMART = "smart"


class ConnectionType(Enum):
    """How the robot is reached: over the local network (Classic) or iRobot's cloud only (Prime).

    Apart from `MapCapability`, which is NONE on Prime.
    """

    LOCAL_PUSH = "local_push"
    CLOUD_ONLY = "cloud_only"


@dataclass
class RoombaData:
    """What an entry keeps while it runs, in `runtime_data`. All of it may start anew.

    Read a default as "not for this robot", not as a value.
    Why: docs/development/home-assistant.md#what-must-outlive-a-restart-is-in-a-store
    """

    blid: str
    # None on Prime.
    roomba: RoombaClient | None = None
    #: The robot object of roombapy-prime, over the connection of `roomba`, and the home it is in.
    classic_robot: "ClassicRobot | None" = None
    home: "Home | None" = None
    connection_type: ConnectionType = ConnectionType.LOCAL_PUSH
    # Prime only.
    prime_robot: "PrimeRobot | None" = None
    #: For calls to the cloud, instead of the old methods of `prime_robot`.
    prime_rest: PrimeRest | None = None
    #: Favorites, [{id, name}], read at setup.
    prime_favorites: list[dict[str, Any]] = field(default_factory=list)
    #: What was loaded, which is what has to be unloaded.
    loaded_platforms: list[Any] = field(default_factory=list)
    #: The way on the live map, (x_mm, y_mm, degrees), with a limit. One picture receives it, another
    #: draws it.
    prime_positions: list[tuple[float, float, float]] = field(default_factory=list)
    #: When it began, also when the first points are gone.
    prime_trail_started_at: float | None = None
    #: The last scores, for the start by dirt and for the mission sensor.
    prime_clean_scores: Any | None = None
    prime_clean_scores_map_id: str | None = None
    #: The last commands we sent, newest last. `ok` means sent, not carried out.
    #: Why: docs/development/diagnostics.md
    sent_commands: list[dict[str, Any]] = field(default_factory=list)

    #: The mission a Prime robot was told to stop. It is reported as paused until it has ended.
    prime_stopped_mission: tuple[Any] | None = None

    prime_room_names: dict[str, str] = field(default_factory=dict)

    #: {region id: map} for `prime_room_names`.
    prime_room_map_ids: dict[str, str] = field(default_factory=dict)

    #: {map: {region id: name}}, rooms and zones: two maps use the same ids. The two above are the
    #: same without the map.
    #: Why: docs/development/map-pictures.md#names-belong-to-a-map
    prime_room_names_by_map: dict[str, dict[str, str]] = field(default_factory=dict)

    #: {map: version} whose names have been read.
    prime_names_read: dict[str, str] = field(default_factory=dict)

    #: Regions the map no longer has, to name past missions.
    prime_former_room_names: dict[str, str] = field(default_factory=dict)

    #: {map: {zone: room it lies in}}, for the maps drawn so far.
    prime_zone_rooms: dict[str, dict[str, str]] = field(default_factory=dict)

    #: {map: version}, as last read.
    prime_map_versions: dict[str, str] = field(default_factory=dict)
    #: {room id: (name, outline in mm)} of the map that is shown.
    prime_room_outlines: dict[str, tuple[str, list[tuple[float, float]]]] = field(
        default_factory=dict
    )
    prime_room_outlines_map: str | None = None

    #: The last map the robot said it was on. In the dock it says none.
    #: For names only: somebody may have carried it, so no command is refused by it.
    last_known_map_id: str | None = None
    #: For code that has only the entry.
    hass_ref: Any = None
    #: The suction chosen for the next start, and the start it was chosen after.
    prime_suction_pick: tuple[int, Any] | None = None
    prime_wetness_pick: tuple[int, Any] | None = None
    prime_coordinator: "PrimeCoordinator | None" = None
    prime_status_coordinator: "PrimeStatusCoordinator | None" = None
    #: The only one that asks regularly: nobody sends the parts.
    prime_parts_coordinator: "PrimePartsCoordinator | None" = None

    # The estimates of the robot, read at setup. None: not there.
    prime_time_estimates: TimeEstimates | None = None

    prime_schedule_coordinator: "PrimeScheduleCoordinator | None" = None
    # Where the dock was last seen, (x_mm, y_mm): a robot in phase `charge` is there. The map only
    # knows where it was when the map was made.
    prime_observed_dock: tuple[float, float] | None = None

    prime_selected_map_id: str | None = None

    prime_household_id: str | None = None
    # For the device page.
    prime_serial_info: "RobotSerialInfo | None" = None
    #: {part id: {"guide_url", "part_name"}} from iRobot's catalogue.
    parts_catalogue: dict[str, dict[str, str]] = field(default_factory=dict)
    #: {help id: link} from iRobot's catalogue for this model.
    help_catalogue: dict[str, str] = field(default_factory=dict)
    map_capability: MapCapability = MapCapability.NONE
    #: What the robot can do, and what setup went by.
    #: Why: docs/development/capabilities.md
    capabilities: "RobotCapabilities | None" = None
    capabilities_at_setup: "RobotCapabilities | None" = None
    renderer: MapRenderer | None = None
    #: For a robot that is asked for its position.
    live_position: LivePositionStream | None = None
    #: Only with its option and an account.
    obstacle_review: "ObstacleReviewChecker | None" = None
    #: Classic, only with its option.
    dock_sleep: "DockSleep | None" = None
    #: The room by position.
    position_room: PositionRoomTracker = field(default_factory=PositionRoomTracker)
    #: How the answers are turned, by map.
    path_turn: PathTurnLearner = field(default_factory=PathTurnLearner)
    geometry_store: GeometryStore | None = None
    maintenance_store: MaintenanceStore | None = None
    maintenance: "MaintenanceTracker | None" = None
    # Only with an account.
    cloud_coordinator: IrobotCloudCoordinator | None = None
    # {record id: (time, payload)}, for a while. The cloud keeps them.
    mission_map_cache: dict[str, Any] = field(default_factory=dict)
    # Only with blocking sensors.
    blocking_manager: BlockingManager | None = None
    # A start that waits for the battery.
    battery_wait: BatteryWait | None = None
    # For the diagnostics.
    live_map_stats: dict[str, Any] | None = None
    mission_store: MissionStore | None = None
    presence_manager: PresenceManager | None = None
    last_error_code: int | None = None      # persisted via MissionStore on load
    last_error_at: str | None = None        # ISO datetime string
    last_error_zone: str | None = None      # zone name at last error time

    # Values of sensors, for checks that cannot import them.
    cleaning_speed_trend_value: str | None = None   # "improving"|"stable"|"declining"|"unknown"
    battery_retention_value: float | None = None

    # All of these belong to `async_check_battery_contact_issue`, which alone reads and writes them.
    # Why: docs/development/notices.md#contacts-and-battery
    last_batpct_value: float | None = None
    last_batpct_at: float | None = None   # time.monotonic() of last_batpct_value
    consecutive_battery_contact_anomaly: int = 0
    current_charge_cycle_peak: float | None = None
    charge_cycle_peaks: list[Any] = field(default_factory=list)   # bounded, most-recent-last
    was_charging: bool = False   # edge-detect charge-cycle start/end
    #: When the running charge began.
    current_charge_cycle_started: float | None = None

    grid_store: GridStore | None = None
    room_seg_store: RoomSegStore | None = None
    umf_aligner: UmfAligner | None = None
    dirt_threshold_manager: "DirtThresholdManager | None" = None
    outline_store: "OutlineStore | None" = None
    # The ways of the last missions. 900 only.
    trajectory_store: "MissionTrajectoryStore | None" = None
    # A copy of rooms and outline now and then. 900 only.
    freeze_snapshot_store: "FreezeSnapshotStore | None" = None
    robot_profile: "RobotProfile | None" = None
    robot_profile_store: "RobotProfileStore | None" = None
    # When dirt started the robot, so that the mission says so.
    demand_triggered_ts: float | None = None
    mission_timer_store: "MissionTimerStore | None" = None
    #: What the robot's own schedule cannot keep. Classic only.
    single_cleanings: "SingleCleanings | None" = None
    #: Classic only.
    mission_flow: "MissionFlow | None" = None
    #: Records that wait for the robot's counters. Classic only.
    ended_missions_waiting: set[str] = field(default_factory=set)
    mission_archive: "MissionArchive | None" = None  # noqa: F821 — TYPE_CHECKING forward reference, pyflakes/ruff scope limitation
    #: Missions the store no longer has.
    prime_mission_archive: "PrimeMissionArchive | None" = None  # noqa: F821
    # The floor, for the API.
    floor_label: str = ""

    # When the last message came, 0 before the first.
    last_mqtt_message_ts: float = 0.0
    #: When the entry was set up. A robot silent since then has no message to count from.
    setup_ts: float = 0.0

    @property
    def silence_reference_ts(self) -> float:
        """Since when it has been silent: the last message, else the setup.

        0 only during setup, and then nothing can be said.
        """
        return (self.last_mqtt_message_ts or 0.0) or (self.setup_ts or 0.0)
    #: (x_min, x_max, y_min, y_max) of the rooms map in mm, for the other picture.
    #: Why: docs/development/map-pictures.md#two-pictures-can-share-one-zoom
    room_map_extent_mm: tuple[float, float, float, float] | None = None
    #: Drawn but not learned from, since they began away from the dock. For the diagnostics.
    missions_kept_out_of_grid: int = 0
    #: For the diagnostics: each change of `notReady` with both meanings.
    #: Why: docs/development/prime-robots.md#readiness-above-10-is-read-like-classic
    readiness_observations: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=20)
    )
    #: For the diagnostics: rooms sent in an open mission, before and after.
    #: Why: docs/development/actions.md#in-an-open-mission-nobody-can-tell
    region_starts_in_open_cycle: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=10)
    )
    #: For the diagnostics: when the mission of a command opened, or that it did not.
    command_watches: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=20)
    )
    #: How often Roomba+ stopped the robot or sent it home (command_watch.py).
    halts: int = 0
    frozen_state: FrozenStateDetector = field(default_factory=FrozenStateDetector)
    #: For the diagnostics: the last command at the start of a mission, and the one after it.
    mission_start_commands: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=10)
    )
    #: For the diagnostics: what a `skip` did. No robot is known to take it.
    skip_attempts: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=10)
    )
    #: The mission's own command: a pause or skip replaces `lastCommand` and names no rooms.
    mission_command: RobotCommand | None = None

    #: When each stream last said something: `shadows`, `timeline`, `live_map`, `rejections`.
    prime_stream_seen: dict[str, float] = field(default_factory=dict)

    #: The battery at the start of the mission.
    mission_battery: dict[str, Any] | None = None
    #: Carries the level on between two reports.
    #: Why: docs/development/waiting-starts.md#the-level-is-carried-forward
    battery_clock: BatteryClock = field(default_factory=BatteryClock)
    #: What was seen of a Prime mission, by number, until its record is stored.
    prime_mission_end_figures: dict[str, Any] = field(default_factory=dict)

    # When it last began to run, also after a recharge: `mssnStrtTm` keeps the start of the mission.
    # A robot that has just left the dock may be silent for a moment.
    last_run_transition_ts: float = 0.0

    # The firmware, and when it changed.
    last_firmware_version: str | None = None
    firmware_updated_at: float | None = None

    def roomba_reported_state(self) -> dict[str, Any]:
        """What the robot reports. Empty on Prime, or where a message held null."""
        return roomba_reported_state(self.roomba)

    @property
    def has_cloud(self) -> bool:
        """Whether the cloud has answered."""
        return (
            self.cloud_coordinator is not None
            and self.cloud_coordinator.data is not None
        )

    @property
    def cloud(self) -> IrobotCloudCoordinator:
        """The coordinator, for code that has asked `has_cloud`. Raises without one."""
        if self.cloud_coordinator is None:
            raise RuntimeError(
                "cloud coordinator requested on an entry that has none -- "
                "check has_cloud first"
            )
        return self.cloud_coordinator


type RoombaConfigEntry = ConfigEntry[RoombaData]


def prime_names_by_map(data: RoombaData | None) -> dict[str, dict[str, str]]:
    """{map: {region id: name}} of the maps read so far."""
    found = data.prime_room_names_by_map if data is not None else None
    if not isinstance(found, dict):
        return {}
    return {str(m): names for m, names in found.items() if isinstance(names, dict)}


def prime_names_on_map(data: RoombaData | None, map_id: str | None) -> dict[str, str]:
    """{region id: name} on this map. A name without a map counts for all."""
    flat = data.prime_room_names if data is not None else None
    flat = flat if isinstance(flat, dict) else {}
    if not map_id:
        return dict(flat)
    owners = data.prime_room_map_ids if data is not None else None
    owners = owners if isinstance(owners, dict) else {}
    return {
        **{rid: name for rid, name in flat.items() if owners.get(rid) in (None, map_id)},
        **prime_names_by_map(data).get(map_id, {}),
    }


def prime_reported_map(data: RoombaData | None) -> str | None:
    """The map a Prime robot is on, else the one it was last sent to.

    Not when that command failed: then it is not there.
    """
    if data is None:
        return None
    coordinator = data.prime_status_coordinator
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict) or not shadows:
        return None
    mission = MissionStatus.of(shadows.get("ro-currentstate"))
    if mission.map_id:
        return mission.map_id
    if mission.error in (224, 225):
        return None
    return RobotCommand.last(data).map_id


def prime_map_here(data: RoombaData | None) -> str | None:
    if data is None:
        return None
    known = prime_reported_map(data) or data.last_known_map_id
    return known if isinstance(known, str) else None


def prime_names_here(data: RoombaData | None, map_id: str | None = None) -> dict[str, str]:
    """{region id: name} for a mission on `map_id`, else on the map the robot is on."""
    flat = data.prime_room_names if data is not None else None
    return {
        **(flat if isinstance(flat, dict) else {}),
        **prime_names_on_map(data, map_id or prime_map_here(data)),
    }


def prime_region_map(data: RoombaData, region_id: str) -> str | None:
    """The map of a region in the running mission. None with only one map."""
    by_map = prime_names_by_map(data)
    if len(by_map) < 2:
        return None
    here = prime_map_here(data)
    if here is not None and region_id in by_map.get(here, {}):
        return here
    holding = [map_id for map_id, names in by_map.items() if region_id in names]
    return holding[0] if len(holding) == 1 else None


def prime_names_for_history(data: RoombaData | None, map_id: str | None = None) -> dict[str, str]:
    """{region id: name} for past missions, also regions that are gone."""
    names: dict[str, str] = {}
    for source in ("prime_former_room_names", "prime_room_names"):
        found = getattr(data, source, None)
        if isinstance(found, dict):
            names.update({str(k): str(v) for k, v in found.items() if v})
    if map_id:
        former = (data.prime_former_room_names if data is not None else None) or {}
        names.update({
            key.rsplit("/", 1)[1]: name for key, name in former.items()
            if key.startswith(f"{map_id}/")
        })
        names.update(prime_names_on_map(data, map_id))
    return names


def prime_rooms_gone(data: RoombaData) -> set[str]:
    """Names and ids of regions that are gone. A name in use again is not among them."""
    former = data.prime_former_room_names
    present = data.prime_room_names or {}
    lost_ids = {str(rid).rsplit("/", 1)[-1] for rid in former} - set(present)
    return (
        {str(rid) for rid in former} | lost_ids | {str(n) for n in former.values()}
    ) - {str(n) for n in present.values()}
