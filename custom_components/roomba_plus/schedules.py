"""A robot's cleaning schedules as data, for Classic and Prime (4.9.0).

Card I27. The schedules were readable only as calendar events ("Cleaning",
or "Cleaning (mode): room, room" on Prime) and as switch names, and a
dashboard would have had to take English text apart. This puts them in
one shape for every robot: what the robot stores, what it can store, and
how to address each entry with the schedule actions.

READ FROM WHAT THE INTEGRATION HOLDS, never from the cloud on request:
Classic from the robot's reported state, Prime from the schedule
coordinator's last refresh (every 15 minutes, and after every write).

THREE FORMATS, AND THE ROBOT PICKS (classic_schedule_write.py):

    classic_legacy  `cleanSchedule`: one start time per weekday, nothing
                    else. Each weekday is one schedule here (review K7),
                    since the format holds nothing that groups days.
    classic_rooms   `cleanSchedule2`: a list of entries, each with its
                    days, time, on/off and command.
    prime           the household schedules in the iRobot cloud.

A CLASSIC SCHEDULE HAS NO ID OF ITS OWN. On `cleanSchedule` it is the
weekday (`mon`): the format holds one entry per day. On `cleanSchedule2`
it is the entry's days, Monday first (`mon-wed-fri`), which stays put
when its time changes or it is switched off; changing its days changes
it, and taking a day out of another entry changes that one's. The
schedule actions answer with the ids their write produced.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .classic_schedule_write import LEGACY_KEY, MODERN_KEY, schedule_key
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
from .prime_coordinator import prime_last_command, prime_reported_state
from .prime_schedule_switch import prime_quiet_hours_windows
from .reported_state import loaded_data, roomba_reported_state
from .room_cleaning import region_names_across_maps
from .schedule_parser import _weekly_occurrences, parse_prime_schedule_occurrences, schedule2_command
from .zone_naming import resolve_zone_name

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

FORMAT_LEGACY: Final = "classic_legacy"
FORMAT_ROOMS: Final = "classic_rooms"
FORMAT_PRIME: Final = "prime"
FORMAT_NONE: Final = "none"

#: The robot's numbering, Sunday first, for Classic and Prime alike.
DAY_KEYS: Final[tuple[str, ...]] = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
#: The order days are listed in, and in which they make an id.
_MONDAY_FIRST: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6, 0)

#: `regions[].params.operatingMode`, as the `cleaning_mode` keys.
MODE_KEYS: Final[dict[int, str]] = {
    2: "vacuum", 4: "mop", 32: "vacuum_and_mop", 512: "vacuum_then_mop",
}

#: The least two cleans on one day may be apart on the i-, s- and
#: j-series, in hours, as the iRobot app has it.
SAME_DAY_GAP_H: Final = 3

#: What each format can store (Card I27 `limits`). `enabled`: whether a
#: schedule can be switched off and kept; a legacy day is on or absent.
#: Rooms on classic_rooms: entries made in the app carry them and are
#: shown; writing them (ordered, with per-room passes and gentle mode)
#: is supported and has been confirmed on a j7+ robot.
#: `same_day_gap_h` (Card I36): the hours `allow_same_day` asks for
#: between two cleans on a day, None where the action does not know it.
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


def _classic_next_run(days: list[int], hour: Any, minute: Any) -> str | None:
    now = dt_util.now()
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
    """`cleanSchedule` as schedules: one per weekday that cleans, Monday
    first, its id the day (`mon`), as the calendar's uid.

    ONE PER DAY, NOT GROUPED BY TIME (4.9.0, reviews K7, U3): days that
    shared a time were one schedule, so changing one day's time merged it
    into another and that one's id vanished. The format holds one entry
    per weekday; a card may group equal times for display.

    A day whose `cycle` is not "start" holds no cleaning, whatever its
    time says (classic_schedule_write.legacy_without_day keeps the time).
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
    rooms: list[dict[str, Any]], hour: int, minute: int,
) -> dict[str, Any]:
    return {
        "id": schedule_id,
        "enabled": enabled,
        "name": None,
        "days": day_keys(days),
        "time": clock,
        "frequency": "weekly",
        "rooms": rooms,
        "mode": None,
        "pad_wetness": None,
        "switch": None,
        "next_run": _classic_next_run(day_numbers(days), hour, minute) if enabled else None,
    }


def _schedule2_ids(entries: Any) -> list[tuple[int, str, list[int], str]]:
    """(index, id, days, HH:MM) of each `cleanSchedule2` entry shown.

    An entry that names no day or no valid time is left out here and
    left alone by every write (classic_schedule_write carries entries
    through unchanged).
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


def schedule2_index(entries: Any, schedule_id: str) -> int | None:
    """Where the entry with this id sits in `cleanSchedule2`."""
    return next((i for i, sid, _d, _c in _schedule2_ids(entries) if sid == schedule_id), None)


def schedule2_schedules(entries: Any, room_name: Any = None) -> list[dict[str, Any]]:
    """`cleanSchedule2` as schedules, one per entry, in stored order."""
    result: list[dict[str, Any]] = []
    for index, schedule_id, days, clock in _schedule2_ids(entries):
        entry = entries[index]
        hour, minute = (int(x) for x in clock.split(":"))
        result.append(_classic_entry(
            schedule_id, days, clock, bool(entry.get("enabled", False)),
            _classic_rooms(entry, room_name), hour, minute,
        ))
    return result


def _region_options(region: Any) -> tuple[bool | None, bool | None]:
    """A region's stored per-room passes (True = two) and gentle mode.

    Both are None when the region does not carry them (an older entry, or
    one left on the robot's own setting). Mirrors what create/update write,
    so a card can round-trip the choice.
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
        # A ZONE CARRIES `zid_` IN ITS ID, as on Prime and in `clean_room`
        # (review K14, U1): rooms and zones are numbered apart.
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


def _prime_regions(options: Any) -> list[dict[str, Any]]:
    """(command, region) pairs of a Prime schedule, as stored."""
    pairs: list[dict[str, Any]] = []
    for command in getattr(options, "commands", None) or []:
        if not isinstance(command, dict):
            continue
        inner = _dict(command.get("command")) or command
        # `p2map_id` as the cloud stores it (schedule_create_confirmed.json).
        on_map = inner.get("p2map_id") or inner.get("pmap_id")
        for region in inner.get("regions") or []:
            if isinstance(region, dict):
                pairs.append({"pmap_id": on_map, "region": region})
    return pairs


def _one(values: list[Any]) -> Any:
    """The value every region shares, else None."""
    present = [v for v in values if v is not None]
    return present[0] if present and all(v == present[0] for v in present) and len(present) == len(values) else None


def is_listed(schedule: Any) -> bool:
    """Whether GET /schedules lists this Prime schedule, and so whether
    the schedule actions may change it (review S2): not deleted, no quiet
    hours (they carry an end), its on/off sent by the cloud."""
    options = getattr(schedule, "options", None)
    if options is None or not getattr(schedule, "schedule_id", None):
        return False
    if getattr(options, "deleted", False):
        return False
    if getattr(options, "end", None) is not None or getattr(options, "end_commands", None):
        return False
    return getattr(options, "enabled", None) is not None


def prime_zone_names(data: RoombaData) -> dict[str, str]:
    """Zone id → name, from the zones of the last command, the one place
    a Prime zone is named (prime_region_names_from_command). Kept apart
    from the room names (review S3): zone 3 is not called like room 3."""
    names: dict[str, str] = {}
    for region in (prime_last_command(data) or {}).get("regions") or []:
        if isinstance(region, dict) and region.get("type") == "zid":
            rid, label = region.get("region_id"), region.get("region_name")
            if rid and label:
                names[str(rid)] = str(label)
    return names


def prime_schedule(
    schedule: Any, room_names: dict[str, str], switch: str | None,
    zone_names: dict[str, str] | None = None,
    room_names_by_map: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """One Prime schedule, or None for what is no cleaning schedule.

    Left out as the switches leave them out (build_prime_schedule_switches):
    a deleted schedule, quiet hours (they carry an end), and one whose
    on/off the cloud did not send -- writing it back would overwrite
    settings nobody has seen.
    """
    if not is_listed(schedule):
        return None
    options = schedule.options
    schedule_id = schedule.schedule_id
    start = getattr(options, "start", None)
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
                # By the schedule's own map first (Card I33): room numbers
                # repeat across maps.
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
    frequency = getattr(options, "frequency", None)
    frequency_key = str(getattr(frequency, "value", frequency) or "WEEKLY").lower()
    enabled = bool(options.enabled)
    next_run = None
    if enabled:
        now = dt_util.now()
        runs = parse_prime_schedule_occurrences([schedule], now, now + _NEXT_RUN_WINDOW)
        next_run = min(r[0] for r in runs).isoformat() if runs else None
    return {
        "id": str(schedule_id),
        "enabled": enabled,
        "name": getattr(options, "name", None) or None,
        "days": day_keys(getattr(start, "day", None)),
        "time": _time(getattr(start, "hour", None), getattr(start, "min", None)),
        "frequency": frequency_key,
        "rooms": rooms,
        "mode": _one(modes),
        "pad_wetness": _one(wetness),
        "switch": switch,
        "next_run": next_run,
    }


def _all_schedules(containers: Iterable[tuple[str, list[Any]]]) -> list[Any]:
    return [item for _cid, items in containers for item in items or []]


def schedule_templates(containers: list[tuple[str, list[Any]]], blid: str | None) -> list[Any]:
    """The schedules a new one can be derived from, the robot's own first
    (prime_schedule_services._async_create_from_template).

    A cleaning schedule whose on/off the cloud sent; never quiet hours,
    which carry an end (review K11): a schedule derived from one would
    carry it too and be no cleaning schedule.

    NEVER ANOTHER ROBOT'S, once the robot has one of its own (review V3):
    a schedule derived from a Braava's would be the Braava's, its robot
    id copied with the rest. While none of them carries this robot's id
    the ids cannot be compared, and every schedule stays a candidate.
    """
    found = []
    for _cid, schedules in containers:
        for schedule in schedules:
            options = getattr(schedule, "options", None)
            if options is None or getattr(options, "enabled", None) is None:
                continue
            if getattr(options, "deleted", False):
                continue
            if getattr(options, "end", None) is not None or getattr(options, "end_commands", None):
                continue
            found.append(options)

    # This robot's own and the household's (schedule_owner). With
    # schedules of two robots and none of this one's, the ids compare and
    # this robot has none (review R3): another robot's would make the new
    # schedule that robot's. One robot's id alone may be a household of
    # one whose ids do not compare: all stay.
    owner = schedule_owner(_all_schedules(containers), blid)
    found = [o for o in found if owner(o) != SCHEDULE_OWNER_OTHER]
    return sorted(found, key=lambda o: owner(o) != SCHEDULE_OWNER_OWN)


def has_prime_template(containers: list[tuple[str, list[Any]]], blid: str | None = None) -> bool:
    """Whether a schedule exists to derive a new one from."""
    return bool(schedule_templates(containers, blid))


def _entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)


def _hold(hass: HomeAssistant, data: RoombaData, reported: dict[str, Any], *, prime: bool) -> dict[str, Any]:
    """The pause of all schedules.

    ON PRIME THE ROBOT'S `schedHold` DOES NOTHING (review U8; PRIME.md):
    presence-aware scheduling pauses there by switching the schedules
    off, and that is the hold shown. No switch holds them.
    """
    manager = data.presence_manager
    managed = bool(manager.is_managed_hold if manager is not None else False)
    if prime:
        return {"on": managed, "source": "presence_manager" if managed else None, "entity_id": None}
    on = bool(reported.get("schedHold", False))
    blid = data.blid
    return {
        "on": on,
        "source": ("presence_manager" if managed else "manual") if on else None,
        "entity_id": _entity_id(hass, "switch", f"roomba_plus_{blid}_schedule_hold"),
    }


def classic_room_name(entry: RoombaConfigEntry) -> Any:
    """Region id → name, as the schedule calendar names them."""
    options = getattr(entry, "options", None) or {}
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
            # A ZONE BY ITS OWN NAME (review R4): the names above fold
            # rooms and zones together, and zone 3 was called like room 3.
            by_type = coordinator.region_names_by_type if coordinator is not None else {}
            maps = [by_type.get(pmap) or {}] if pmap else list(by_type.values())
            return next((m["zid"][rid] for m in maps if rid in (m.get("zid") or {})), None)
        return resolve_zone_name(
            rid, aliases, cloud.get(rid), (zone_data.get(rid) or {}).get("name"), labels,
        )

    return name


def schedules_payload(hass: HomeAssistant, entry: RoombaConfigEntry) -> dict[str, Any]:
    """The robot's schedules, in the shape of GET /schedules (Card I27).

    Raises SchedulesNotLoaded for a Prime robot whose schedules have not
    been read yet, and for a Classic robot that has reported nothing yet
    (review W4): `none` is a robot without a schedule, not one that has
    not spoken since the start.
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
        # `other` only where provably so (of_another_robot), as the
        # switches, the calendar and the actions read it; two robots' ids
        # without this one's say only that it is unknown (independent
        # review 8.12., finding 1).
        proven_other = of_another_robot(everything, data.blid)
        for _cid, items in containers:
            for item in items:
                switch = _entity_id(
                    hass, "switch", f"{data.blid}_schedule_{getattr(item, 'schedule_id', '')}"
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


def find_schedule(payload: dict[str, Any], schedule_id: str) -> dict[str, Any] | None:
    """The schedule with this id in a payload, or None."""
    return next((s for s in payload.get("schedules", []) if s.get("id") == schedule_id), None)
