"""A robot's schedules as data, in one shape for Classic and Prime.

Read from what the integration already holds, never from the cloud on request.
Why: docs/development/schedules.md#three-formats
"""

from __future__ import annotations

from datetime import timedelta
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from roombapy_prime.models import Schedule
from roombapy_prime.models.schedules_dnd import (
    HouseholdSchedule,
    ScheduleFrequency,
    ScheduleOptions,
    ScheduleTime,
)

from .commands import GENTLE_PARAM_KEY
from .const import (
    CONF_BLID,
    DOMAIN,
    SCHEDULE_OWNER_OTHER,
    SCHEDULE_OWNER_OWN,
    extract_region_id,
)
from .schedule_ownership import _asset, of_another_robot, schedule_owner
from .models import ConnectionType, RoombaConfigEntry
from .prime_coordinator import prime_reported_state
from .prime_schedule_switch import prime_quiet_hours_windows
from .reported_state import loaded_data, roomba_reported_state
from .robot_command import RobotCommand
from .robot_settings import RobotSettings
from .room_cleaning import region_names_across_maps
from .schedule_parser import (
    LEGACY_KEY,
    MODERN_KEY,
    _weekly_occurrences,
    is_one_time,
    is_quiet_hours,
    one_time_start,
    parse_prime_schedule_occurrences,
    schedule2_command,
    schedule_key,
)
from .zone_naming import resolve_zone_name

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

FORMAT_LEGACY: Final = "classic_legacy"
FORMAT_ROOMS: Final = "classic_rooms"
FORMAT_PRIME: Final = "prime"
FORMAT_NONE: Final = "none"

#: The robot's numbering, for Classic and Prime alike.
DAY_KEYS: Final[tuple[str, ...]] = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
#: The order days are listed in, and in which they make an id.
_MONDAY_FIRST: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6, 0)

#: `regions[].params.operatingMode`, as the `cleaning_mode` keys.
MODE_KEYS: Final[dict[int, str]] = {
    2: "vacuum", 4: "mop", 32: "vacuum_and_mop", 512: "vacuum_then_mop",
}

#: The least two cleans on one day may be apart on the i, s and j series, in hours.
SAME_DAY_GAP_H: Final = 3

#: What each format can store. `enabled`: whether a schedule can be off and kept.
#: `same_day_gap_h`: the gap `allow_same_day` asks for, None where it is not known.
LIMITS: Final[dict[str, dict[str, Any]]] = {
    FORMAT_LEGACY: {
        "one_per_day": True, "rooms": False, "frequency": ["weekly"],
        "name": False, "pad_wetness": False, "enabled": False,
        "same_day_gap_h": None,
    },
    FORMAT_ROOMS: {
        "one_per_day": True, "rooms": True, "frequency": ["weekly"],
        "name": False, "pad_wetness": False, "enabled": True,
        "same_day_gap_h": SAME_DAY_GAP_H,
    },
    FORMAT_PRIME: {
        "one_per_day": False, "rooms": True,
        "frequency": ["weekly", "bi_weekly", "monthly", "once"],
        "name": True, "pad_wetness": True, "enabled": True,
        "same_day_gap_h": None,
    },
    FORMAT_NONE: {
        "one_per_day": True, "rooms": False, "frequency": [],
        "name": False, "pad_wetness": False, "enabled": False,
        "same_day_gap_h": None,
    },
}

#: How far ahead `next_run` looks: a weekly schedule runs within a week.
_NEXT_RUN_WINDOW = timedelta(days=8)


class SchedulesNotLoaded(Exception):
    """Prime schedules have not been read since setup, or a Classic
    robot has not reported its state yet."""


def day_numbers(days: Any) -> list[int]:
    """Robot day numbers, Monday first, from a stored day list."""
    numbers = {d for d in days if isinstance(d, int) and 0 <= d < 7} if isinstance(days, list) else set()
    return [d for d in _MONDAY_FIRST if d in numbers]


def day_keys(days: Any) -> list[str]:
    """`mon`…`sun`, Monday first, from a stored day list."""
    return [DAY_KEYS[d] for d in day_numbers(days)]


def days_id(days: Any) -> str:
    """A Classic schedule's id: its days, Monday first."""
    return "-".join(day_keys(days))


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _time(hour: Any, minute: Any) -> str | None:
    try:
        h, m = int(hour), int(minute or 0)
    except (TypeError, ValueError):
        return None
    if not (0 <= h < 24 and 0 <= m < 60):
        return None
    return f"{h:02d}:{m:02d}"


def schedule_format(data: RoombaData) -> str:
    """Which of the three formats this robot keeps, or `none`."""
    if data.connection_type == ConnectionType.CLOUD_ONLY:
        return FORMAT_PRIME
    key = schedule_key(roomba_reported_state(data.roomba))
    if key == MODERN_KEY:
        return FORMAT_ROOMS
    if key == LEGACY_KEY:
        return FORMAT_LEGACY
    return FORMAT_NONE


def _classic_next_run(days: list[int], hour: Any, minute: Any, *, once: bool) -> str | None:
    now = dt_util.now()
    if once:
        start = one_time_start(days, hour, minute, now)
        return start.isoformat() if start is not None and start > now else None
    runs = [
        when
        for day in days
        for when in _weekly_occurrences(day, hour, minute, now, now + _NEXT_RUN_WINDOW)
    ]
    return min(runs).isoformat() if runs else None


def _unique(ids: list[str], wanted: str) -> str:
    """`wanted`, or `wanted~2`, `~3`… when two schedules share days."""
    if wanted not in ids:
        return wanted
    n = 2
    while f"{wanted}~{n}" in ids:
        n += 1
    return f"{wanted}~{n}"


def legacy_schedules(schedule: Any) -> list[dict[str, Any]]:
    """`cleanSchedule` as schedules, one per weekday that cleans, its id the day (`mon`).

    Not grouped by time: a day whose time changes would lose its id. A day whose `cycle` is not
    "start" holds no cleaning, whatever its time says.
    """
    if not isinstance(schedule, dict):
        return []
    cycle, hours, minutes = (schedule.get(k) for k in ("cycle", "h", "m"))
    if not isinstance(cycle, list):
        return []
    result: list[dict[str, Any]] = []
    for day in _MONDAY_FIRST:
        if day >= len(cycle) or cycle[day] != "start":
            continue
        hour = hours[day] if isinstance(hours, list) and day < len(hours) else None
        minute = minutes[day] if isinstance(minutes, list) and day < len(minutes) else 0
        clock = _time(hour, minute)
        if clock is None:
            continue
        h, m = (int(x) for x in clock.split(":"))
        result.append(_classic_entry(DAY_KEYS[day], [day], clock, True, [], h, m))
    return result


def _classic_entry(
    schedule_id: str, days: list[int], clock: str, enabled: bool,
    rooms: list[dict[str, Any]], hour: int, minute: int, *, once: bool = False,
) -> dict[str, Any]:
    return {
        "id": schedule_id,
        "enabled": enabled,
        "name": None,
        "days": day_keys(days),
        "time": clock,
        "frequency": "once" if once else "weekly",
        "rooms": rooms,
        "mode": None,
        "pad_wetness": None,
        "switch": None,
        "next_run": (
            _classic_next_run(day_numbers(days), hour, minute, once=once) if enabled else None
        ),
    }


def _schedule2_ids(entries: Any) -> list[tuple[int, str, list[int], str]]:
    """(index, id, days, HH:MM) of each `cleanSchedule2` entry that names a day and a valid
    time. The others are not shown, and every write passes them on unchanged.
    """
    found: list[tuple[int, str, list[int], str]] = []
    ids: list[str] = []
    for index, entry in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(entry, dict):
            continue
        start = _dict(entry.get("start"))
        days = day_numbers(start.get("day"))
        clock = _time(start.get("hour"), start.get("min"))
        if not days or clock is None:
            continue
        schedule_id = _unique(ids, days_id(days))
        ids.append(schedule_id)
        found.append((index, schedule_id, days, clock))
    return found


def schedule2_schedules(entries: Any, room_name: Any = None) -> list[dict[str, Any]]:
    """`cleanSchedule2` as schedules, one per entry, in stored order."""
    result: list[dict[str, Any]] = []
    for index, schedule_id, days, clock in _schedule2_ids(entries):
        entry = entries[index]
        hour, minute = (int(x) for x in clock.split(":"))
        result.append(_classic_entry(
            schedule_id, days, clock, bool(entry.get("enabled", False)),
            _classic_rooms(entry, room_name), hour, minute, once=is_one_time(entry),
        ))
    return result


def weekday_names(weekdays: Iterable[int]) -> list[str]:
    """`mon`…`sun`, Monday first, from the days of a roombapy-prime `Schedule`, where 0 is Monday."""
    return day_keys([(day + 1) % 7 for day in weekdays])


def schedule_ids(schedules: Iterable[Schedule]) -> list[str]:
    """The ids of a Classic robot's schedules, in the order the robot has them."""
    ids: list[str] = []
    for one in schedules:
        ids.append(_unique(ids, "-".join(weekday_names(one.weekdays))))
    return ids


def classic_schedules(schedules: list[Schedule], room_name: Any = None) -> list[dict[str, Any]]:
    """Schedules on their way to a Classic robot, as the list shows those it has."""
    return [
        _classic_entry(
            schedule_id, [(day + 1) % 7 for day in one.weekdays], f"{one.start:%H:%M}",
            bool(one.enabled), _classic_rooms(_dict(one.stored), room_name),
            one.start.hour, one.start.minute, once=one.frequency == ScheduleFrequency.ONCE,
        )
        for schedule_id, one in zip(schedule_ids(schedules), schedules) if one.start is not None
    ]


def _region_options(region: Any) -> tuple[bool | None, bool | None]:
    """A region's stored passes (True = two) and gentle mode, None where it carries none.

    The reverse of what create and update write, so that a dashboard can send it back.
    """
    params = region.get("params") if isinstance(region, dict) else None
    params = params if isinstance(params, dict) else {}
    if params.get("twoPass"):
        two_pass: bool | None = True
    elif params.get("noAutoPasses"):
        two_pass = False
    else:
        two_pass = None
    gentle: bool | None = None
    if GENTLE_PARAM_KEY in params:
        gentle = bool(params[GENTLE_PARAM_KEY])
    return two_pass, gentle


def _classic_rooms(entry: dict[str, Any], room_name: Any) -> list[dict[str, Any]]:
    cmd = schedule2_command(entry) or {}
    regions = cmd.get("regions")
    regions = regions if isinstance(regions, list) else []
    pmap = cmd.get("pmap_id")
    rooms: list[dict[str, Any]] = []
    for region in regions:
        rid = extract_region_id(region)
        if not rid:
            continue
        kind = "zone" if isinstance(region, dict) and region.get("type") == "zid" else "room"
        # Rooms and zones are numbered apart.
        local = f"zid_{rid}" if kind == "zone" else rid
        two_pass, gentle = _region_options(region)
        rooms.append({
            "id": f"{pmap}/{local}" if pmap else local,
            "name": room_name(rid, kind, pmap) if callable(room_name) else None,
            "kind": kind,
            "two_pass": two_pass,
            "gentle": gentle,
        })
    return rooms


def _prime_regions(options: ScheduleOptions) -> list[dict[str, Any]]:
    """(command, region) pairs of a Prime schedule, as stored."""
    pairs: list[dict[str, Any]] = []
    for command in options.commands:
        if not isinstance(command, dict):
            continue
        inner = _dict(command.get("command")) or command
        on_map = inner.get("p2map_id") or inner.get("pmap_id")
        for region in inner.get("regions") or []:
            if isinstance(region, dict):
                pairs.append({"pmap_id": on_map, "region": region})
    return pairs


def _one(values: list[Any]) -> Any:
    """The value every region shares, else None."""
    present = [v for v in values if v is not None]
    return present[0] if present and all(v == present[0] for v in present) and len(present) == len(values) else None


def is_listed(schedule: HouseholdSchedule) -> bool:
    """Whether the list shows this Prime schedule, and so whether the actions may change it.

    Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
    """
    options = schedule.options
    return bool(schedule.schedule_id) and is_template(options)


def is_template(options: ScheduleOptions) -> bool:
    """Whether these are the options of a cleaning schedule that still exists."""
    return not options.deleted and options.enabled is not None and not is_quiet_hours(options)


def prime_zone_names(data: RoombaData) -> dict[str, str]:
    """Zone id → name, from the zones of the last command, the one place a Prime zone is
    named. Apart from the room names: zone 3 is not room 3.
    """
    return {
        r.id: r.name for r in RobotCommand.last(data).regions
        if r.type == "zid" and r.id and r.name
    }


def prime_schedule(
    schedule: HouseholdSchedule, room_names: dict[str, str], switch: str | None,
    zone_names: dict[str, str] | None = None,
    room_names_by_map: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """One Prime schedule, or None for what is no cleaning schedule, as with the switches.

    Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
    """
    if not is_listed(schedule):
        return None
    options = schedule.options
    schedule_id = schedule.schedule_id
    start = options.start or ScheduleTime()
    rooms: list[dict[str, Any]] = []
    modes: list[Any] = []
    wetness: list[Any] = []
    for pair in _prime_regions(options):
        region, pmap = pair["region"], pair["pmap_id"]
        rid = str(region.get("region_id") or "")
        kind = {"rid": "room", "zid": "zone"}.get(str(region.get("type") or "rid"))
        if not rid or kind is None:
            continue
        local = f"zid_{rid}" if kind == "zone" else rid
        rooms.append({
            "id": f"{pmap}/{local}" if pmap else local,
            "name": (
                (region.get("region_name") or (zone_names or {}).get(rid))
                if kind == "zone"
                # The schedule's own map first: room numbers repeat across maps.
                else ((room_names_by_map or {}).get(pmap or "", {}).get(rid)
                      or room_names.get(rid))
            ),
            "kind": kind,
        })
        params = _dict(region.get("params"))
        mode = params.get("operatingMode")
        modes.append(MODE_KEYS.get(mode) if isinstance(mode, int) else None)
        pad = params.get("padWetness")
        wetness.append(pad.get("padPlate") if isinstance(pad, dict) else None)
    frequency_key = str(options.frequency or "WEEKLY").lower()
    enabled = bool(options.enabled)
    next_run = None
    if enabled:
        now = dt_util.now()
        runs = parse_prime_schedule_occurrences([schedule], now, now + _NEXT_RUN_WINDOW)
        next_run = min(r[0] for r in runs).isoformat() if runs else None
    return {
        "id": str(schedule_id),
        "enabled": enabled,
        "name": options.name or None,
        "days": day_keys(start.day),
        "time": _time(start.hour, start.min),
        "frequency": frequency_key,
        "rooms": rooms,
        "mode": _one(modes),
        "pad_wetness": _one(wetness),
        "switch": switch,
        "next_run": next_run,
    }


def _all_schedules(containers: Iterable[tuple[str, list[HouseholdSchedule]]]) -> list[HouseholdSchedule]:
    return [item for _cid, items in containers for item in items or []]


def schedule_templates(
    containers: list[tuple[str, list[HouseholdSchedule]]], blid: str | None
) -> list[tuple[str, HouseholdSchedule]]:
    """The schedules a new one can be made from with their container ids, the robot's own
    first, never another robot's.

    Why: docs/development/schedules.md#a-new-prime-schedule-starts-from-an-existing-one
    """
    found = [
        (cid, schedule) for cid, schedules in containers for schedule in schedules
        if is_template(schedule.options)
    ]

    # With schedules of two robots and none of this one's, the ids compare and this robot has
    # none. With one robot's id alone they may not compare, and all stay.
    owner = schedule_owner(_all_schedules(containers), blid)
    found = [one for one in found if owner(one[1].options) != SCHEDULE_OWNER_OTHER]
    return sorted(found, key=lambda one: owner(one[1].options) != SCHEDULE_OWNER_OWN)


def has_prime_template(containers: list[tuple[str, list[HouseholdSchedule]]], blid: str | None = None) -> bool:
    """Whether a schedule exists to derive a new one from."""
    return bool(schedule_templates(containers, blid))


def _entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)


def _hold(hass: HomeAssistant, data: RoombaData, reported: dict[str, Any], *, prime: bool) -> dict[str, Any]:
    """The pause of all schedules. On Prime the one of presence, since `schedHold` does nothing.

    Why: docs/development/schedules.md#classic-is-held-prime-is-switched-off
    """
    manager = data.presence_manager
    managed = bool(manager.is_managed_hold if manager is not None else False)
    if prime:
        return {"on": managed, "source": "presence_manager" if managed else None, "entity_id": None}
    on = bool(RobotSettings.of(reported).schedule_held)
    blid = data.blid
    return {
        "on": on,
        "source": ("presence_manager" if managed else "manual") if on else None,
        "entity_id": _entity_id(hass, "switch", f"roomba_plus_{blid}_schedule_hold"),
    }


def classic_room_name(entry: RoombaConfigEntry) -> Any:
    """Region id → name, as the schedule calendar names them."""
    options = entry.options
    aliases = options.get("smart_zone_aliases", {}) or {}
    zone_data = options.get("smart_zone_data", {}) or {}
    labels = options.get("smart_zone_labels", {}) or {}
    cloud: dict[str, str] = {}
    data = loaded_data(entry)
    coordinator = data.cloud_coordinator if data is not None else None
    if coordinator is not None:
        cloud = region_names_across_maps(coordinator)

    def name(rid: str, kind: str = "room", pmap: str | None = None) -> str | None:
        if kind == "zone":
            # The names above hold rooms and zones together. A zone needs its own.
            by_type = coordinator.region_names_by_type if coordinator is not None else {}
            maps = [by_type.get(pmap) or {}] if pmap else list(by_type.values())
            return next((m["zid"][rid] for m in maps if rid in (m.get("zid") or {})), None)
        return resolve_zone_name(
            rid, aliases, cloud.get(rid), (zone_data.get(rid) or {}).get("name"), labels,
        )

    return name


def schedules_payload(hass: HomeAssistant, entry: RoombaConfigEntry) -> dict[str, Any]:
    """The robot's schedules, in the shape of GET /schedules.

    Raises SchedulesNotLoaded while nothing has been read or reported yet: `none` is a robot without a
    schedule, not one that has not spoken.
    """
    data = entry.runtime_data
    fmt = schedule_format(data)
    can_create = True
    reason: str | None = None
    quiet: list[dict[str, Any]] = []
    schedules: list[dict[str, Any]] = []

    if fmt == FORMAT_PRIME:
        reported = prime_reported_state(data)
        coordinator = data.prime_schedule_coordinator
        containers = coordinator.data if coordinator is not None else None
        if containers is None:
            raise SchedulesNotLoaded
        room_names = dict((coordinator.room_names if coordinator is not None else None) or {})
        by_map = dict((coordinator.room_names_by_map if coordinator is not None else None) or {})
        zones = prime_zone_names(data)
        everything = _all_schedules(containers)
        owner = schedule_owner(everything, data.blid)
        # Why: docs/development/schedules.md#whose-a-schedule-is
        proven_other = of_another_robot(everything, data.blid)
        for _cid, items in containers:
            for item in items:
                switch = _entity_id(
                    hass, "switch", f"{data.blid}_schedule_{item.schedule_id}"
                )
                built = prime_schedule(item, room_names, switch, zones, by_map)
                if built is not None:
                    robot = owner(item)
                    if robot == SCHEDULE_OWNER_OTHER and not proven_other(item):
                        robot = None
                    built["robot"] = robot
                    built["robot_entity"] = (
                        _robot_entity(hass, _asset(item)) if robot == SCHEDULE_OWNER_OTHER else None
                    )
                    schedules.append(built)
        quiet = [
            {
                "start": w.get("start"),
                "end": w.get("end"),
                "enabled": w.get("enabled"),
                "frequency": _lower(w.get("frequency")),
                "schedule_id": w.get("schedule_id") or None,
            }
            for w in prime_quiet_hours_windows(entry)
        ]
        if not has_prime_template(containers, data.blid):
            can_create, reason = False, "no_template"
    else:
        reported = roomba_reported_state(data.roomba)
        if not reported:
            raise SchedulesNotLoaded
        if fmt == FORMAT_LEGACY:
            schedules = legacy_schedules(reported.get(LEGACY_KEY))
        elif fmt == FORMAT_ROOMS:
            schedules = schedule2_schedules(reported.get(MODERN_KEY), classic_room_name(entry))
        else:
            can_create, reason = False, "no_robot_schedule"
        # A Classic robot stores its own schedules.
        for built in schedules:
            built["robot"], built["robot_entity"] = SCHEDULE_OWNER_OWN, None

    return {
        "format": fmt,
        "can_create": can_create,
        "cannot_create_reason": reason,
        "limits": dict(LIMITS[fmt]),
        "hold": _hold(hass, data, reported, prime=fmt == FORMAT_PRIME),
        "quiet_hours": quiet,
        "schedules": schedules,
    }


def _robot_entity(hass: HomeAssistant, asset: str | None) -> str | None:
    """The vacuum of the robot a schedule names, when Roomba+ has it too.

    Only the entity: the robot id itself stays out of the answer.
    """
    if not asset:
        return None
    for entry in hass.config_entries.async_entries(DOMAIN):
        blid = str(entry.data.get(CONF_BLID) or "")
        if blid and blid.casefold() == asset:
            return _entity_id(hass, "vacuum", f"roomba_plus_{blid}")
    return None


def _lower(value: Any) -> str | None:
    value = getattr(value, "value", value)
    return str(value).lower() if value else None
