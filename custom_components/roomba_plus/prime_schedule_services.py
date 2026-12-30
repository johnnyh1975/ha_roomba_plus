"""Create, update and delete Prime cleaning schedules from Home Assistant.

CONTRIBUTED BY @utkjmitch (issue #49), built and field-tested on a real
Y351020 household -- three full create/update/delete cycles before it
was offered. Taken close to as written; the changes made on integration
are marked ON INTEGRATION in the comments. It adds the
write half of what prime_schedule_switch.py reads: the switches sync and
toggle schedules; these services create, reshape and remove them.

WHAT IT REUSES, DELIBERATELY. All three services go through
async_read_schedule_containers() and _container_lock() from
prime_schedule_switch.py — the same read-modify-write-under-lock that
toggling has used since the a18 lost-update fix. No new write pattern is
introduced; the blast radius of any write stays one container.

CREATE DERIVES FROM AN EXISTING SCHEDULE, exactly as the upstream CLI's
schedule_create_delete does and for the same reason: a schedule built
from literals says nothing about which robot or what to do, and the
server 500s on it (the b7–b9 saga). A household with no schedules at all
cannot create one here — the honest limitation, stated in the error.

SERVER-ASSIGNED FIELDS ARE OMITTED, never null: schedule_id,
created_time, is_smart_clean_fav (b9, field-confirmed).

PER-ROOM padWetness IS WRITABLE because a field capture proved the
server stores it: regions[].params.padWetness={"padPlate": N} sent on a
disabled schedule came back exactly as sent (Y351020, 2026-08-03,
5/5 regions). Without that capture this parameter would be gated off —
the a20 AutoWash lesson is that this server also accepts-and-ignores.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .service_guard import ONE_ROBOT, register as register_guarded
from .const import DOMAIN
from .models import ConnectionType, RoombaConfigEntry
from .prime_schedule_switch import (
    _container_lock,
    async_read_schedule_containers,
)
from .prime_rest import prime_rest
from .schedule_ownership import of_another_robot
from .schedules import (
    is_listed,
    prime_schedule,
    prime_zone_names,
    schedule_templates,
)
from . import classic_schedule_actions

_LOGGER = logging.getLogger(__name__)

SERVICE_CREATE_SCHEDULE = "create_schedule"
SERVICE_UPDATE_SCHEDULE = "update_schedule"
SERVICE_DELETE_SCHEDULE = "delete_schedule"

#: iRobot's own numbering, confirmed live: 0 = Sunday.
_WEEKDAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}

_FREQUENCIES = ("WEEKLY", "BI_WEEKLY", "MONTHLY", "ONCE")
#: The action editor offers the frequencies in lower case, so Home
#: Assistant can translate them (selector option keys must be lower
#: case); automations written with the upper-case names keep working.
_FREQUENCY = vol.All(cv.string, vol.Upper, vol.In(_FREQUENCIES))

#: A room as a name or an id (`map1/12`, `map1/zid_3`), or as the
#: `{"id": ...}` GET /schedules lists (4.9.0, Card I28): names are not
#: unique (#235).
_ROOM_REF = vol.Any(
    vol.All(vol.Schema({vol.Required("id"): cv.string}, extra=vol.ALLOW_EXTRA),
            lambda room: room["id"]),
    cv.string,
)

_ROOMS = vol.All(cv.ensure_list, [_ROOM_REF])

#: Per-room options for a room-targeted schedule, the `clean_room`
#: `room_passes` shape: a list of `{name, two_pass, gentle}`, matched to
#: the scheduled rooms by name. For the Classic `cleanSchedule2` writer
#: (classic_schedule_actions); a Prime schedule refuses them.
_ROOM_PASSES = vol.All(cv.ensure_list, [
    vol.Schema({
        vol.Required("name"): cv.string,
        vol.Optional("two_pass"): cv.boolean,
        vol.Optional("gentle"): cv.boolean,
    })
])

#: At least one weekday (review K5): an empty list wrote nothing and was
#: answered with another schedule.
_DAYS = vol.All(cv.ensure_list, [vol.In(_WEEKDAYS)], vol.Length(min=1))

_CREATE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Optional("name"): cv.string,
    vol.Required("days"): _DAYS,
    vol.Required("time"): cv.time,
    vol.Optional("frequency", default="WEEKLY"): _FREQUENCY,
    vol.Optional("rooms"): _ROOMS,
    vol.Optional("room_passes"): _ROOM_PASSES,
    vol.Optional("pad_wetness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
    vol.Optional("enabled", default=True): cv.boolean,
    vol.Optional("replace_day", default=False): cv.boolean,
    vol.Optional("allow_same_day", default=False): cv.boolean,
})

_UPDATE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Optional("schedule_id"): cv.string,
    vol.Optional("name"): cv.string,
    vol.Optional("days"): _DAYS,
    vol.Optional("time"): cv.time,
    vol.Optional("frequency"): _FREQUENCY,
    vol.Optional("rooms"): _ROOMS,
    vol.Optional("room_passes"): _ROOM_PASSES,
    vol.Optional("pad_wetness"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
    vol.Optional("enabled"): cv.boolean,
    vol.Optional("replace_day", default=False): cv.boolean,
    vol.Optional("allow_same_day", default=False): cv.boolean,
})

_DELETE_SCHEMA = vol.Schema({
    vol.Required("entity_id"): ONE_ROBOT,
    vol.Optional("schedule_id"): cv.string,
})


def _prime_entry_for(hass: HomeAssistant, entity_id: str) -> Any:
    """The Prime config entry behind an entity, or a legible error."""
    config_entry, entry = entry_for(hass, entity_id)
    data = config_entry.runtime_data
    if data.prime_robot is None or not data.prime_household_id:
        raise ServiceValidationError(
            f"{entity_id} is not a Prime (cloud/V4) robot — these services "
            "manage iRobot cloud schedules and need one", translation_domain=DOMAIN, translation_key="not_a_prime_robot", translation_placeholders={"entity_id": str(entity_id)}
        )
    return config_entry, entry


def entry_for(hass: HomeAssistant, entity_id: str) -> tuple[RoombaConfigEntry, er.RegistryEntry]:
    """The Roomba+ config entry behind an entity, or a legible error."""
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None or not entry.config_entry_id:
        raise ServiceValidationError(f"{entity_id} is not a roomba_plus entity", translation_domain=DOMAIN, translation_key="not_a_roomba_plus_entity", translation_placeholders={"entity_id": str(entity_id)})
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry is None or config_entry.domain != DOMAIN:
        raise ServiceValidationError(f"{entity_id} does not belong to {DOMAIN}", translation_domain=DOMAIN, translation_key="not_a_roomba_plus_entity", translation_placeholders={"entity_id": str(entity_id)})
    return config_entry, entry


def _schedule_id_from(entry: er.RegistryEntry, blid: str) -> str:
    """The schedule id a switch entity carries in its unique_id."""
    prefix = f"{blid}_schedule_"
    unique_id = str(entry.unique_id or "")
    if not unique_id.startswith(prefix):
        raise ServiceValidationError(
            f"{entry.entity_id} is not a schedule switch — target the "
            "schedule's own switch entity", translation_domain=DOMAIN, translation_key="not_a_schedule_switch", translation_placeholders={"entity_id": str(entry.entity_id)}
        )
    return unique_id[len(prefix):]


def _regions_of(command: Any) -> list[dict[str, Any]]:
    if not isinstance(command, dict):
        return []
    inner = command.get("command") if isinstance(command.get("command"), dict) else command
    regions = inner.get("regions") if isinstance(inner, dict) else None
    return [r for r in regions if isinstance(r, dict)] if isinstance(regions, list) else []


#: A room or zone id as GET /schedules lists it: `map/12`, `map/zid_3`.
_ROOM_ID = re.compile(r"^(?:(?P<map>[^/]+)/)?(?P<zone>zid_)?(?P<rid>\d+)$")


def command_map(command: Any) -> str | None:
    """The map a schedule's command cleans: `p2map_id`, as the cloud
    stores it, or `pmap_id`."""
    inner = command.get("command") if isinstance(command, dict) and isinstance(command.get("command"), dict) else command
    if not isinstance(inner, dict):
        return None
    value = inner.get("p2map_id") or inner.get("pmap_id")
    return str(value) if value else None


def _resolve_rooms(
    config_entry: RoombaConfigEntry, rooms: list[str], containers: list[Any],
    own: list[Any] | None = None, *, typed_by_own: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    """Room names or ids → (region entries, the map the ids name).

    A NAME FIRST, then an id (4.9.0, review K1): a room may be called
    "Kids/Guest", and before 4.9 that name worked. Names resolve through
    the schedule coordinator's room_names (region_id → display name),
    the source the switch labels use. An id as GET /schedules lists it
    (`map/12`, `map/zid_3`, Card I28) names its map and its type; a bare
    number passes for a room no map has named.

    A region already in one of the household's schedules keeps its
    stored shape (params), looked up by its map and type (review K3: a
    zone 3 is not room 3). Rooms of two maps are refused: a schedule's
    command cleans one map.

    A NAME OR A BARE NUMBER CARRIES NO TYPE (review W1). The calendar
    hands zones over as bare numbers, and taking every bare number for a
    room turned a zone schedule whose time was edited into the room of
    that number. Such a reference takes the type it has in the
    schedule's own commands (`own`), then in the household's other
    schedules, and is a room only where it is stored as both or neither.
    A NEW schedule (`typed_by_own=False`) takes no type from the template
    it starts from (review R2): which template that is should not decide
    what a number means.

    A ROOM ADDED TO A SCHEDULE (Card I33) takes the settings of the
    schedule's first room of its kind (a zone those of its first zone),
    not those of another schedule.

    A NAME ON THE SCHEDULE'S OWN MAP FIRST (review of 4.9.0b5, C4): the
    flat room_names keep one name per number, the newest map's, so in a
    home of two floors a name could resolve to the other floor's number.

    A NAME IS A ROOM, a zone name a zone (review R1, R8): the room names
    hold rooms only, and a name typed from the schedule turned the room
    "Kitchen" into zone 3. Zone names are those GET /schedules shows;
    a room of the same name wins.
    """
    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    room_names: dict[str, str] = dict((coordinator.room_names if coordinator is not None else None) or {})
    by_name = {name.strip().casefold(): rid for rid, name in room_names.items()}
    zone_by_name = {
        name.strip().casefold(): rid
        for rid, name in prime_zone_names(config_entry.runtime_data).items()
    }

    on_maps: dict[tuple[str | None, str, str], dict[str, Any]] = {}
    anywhere: dict[tuple[str, str], dict[str, Any]] = {}
    for _cid, schedules in containers:
        for schedule in schedules:
            for command in getattr(schedule.options, "commands", None) or []:
                on_map = command_map(command)
                for region in _regions_of(command):
                    rid = str(region.get("region_id", ""))
                    kind = str(region.get("type") or "rid")
                    if rid:
                        on_maps.setdefault((on_map, kind, rid), region)
                        anywhere.setdefault((kind, rid), region)

    # THE SCHEDULE'S OWN REGIONS FIRST (review S1): a room it already
    # cleans keeps its own settings; taken from the household's first
    # schedule with that room, an edit changed the mode without a word.
    own_regions: dict[tuple[str, str], dict[str, Any]] = {}
    for command in own or []:
        for region in _regions_of(command):
            own_regions.setdefault(
                (str(region.get("type") or "rid"), str(region.get("region_id", ""))), region
            )
    own_map = next((m for m in map(command_map, own or []) if m), None)
    names_by_map = (coordinator.room_names_by_map if coordinator is not None else None) or {}
    # A name only another floor has is that floor's room: refused as a
    # room of another map, not taken as the number on this one (fixes
    # review of 4.9.0b5, C3).
    elsewhere: dict[str, tuple[str, str]] = {}
    if own_map is not None and isinstance(names_by_map.get(own_map), dict):
        own_names = {
            name.strip().casefold(): rid for rid, name in names_by_map[own_map].items()
        }
        for other, table in names_by_map.items():
            if other == own_map or not isinstance(table, dict):
                continue
            for rid, name in table.items():
                key = name.strip().casefold()
                if key not in own_names:
                    elsewhere.setdefault(key, (other, rid))
        by_name = {**by_name, **own_names}

    def stored(map_id: str | None, kind: str, rid: str) -> dict[str, Any] | None:
        if map_id in (None, own_map) and (kind, rid) in own_regions:
            return own_regions[(kind, rid)]
        # A name carries no map: the schedule's own map is meant.
        look = map_id or own_map
        if look is None:
            return anywhere.get((kind, rid))
        return on_maps.get((look, kind, rid)) or on_maps.get((None, kind, rid))

    in_own = set(own_regions) if typed_by_own else set()

    def untyped(rid: str) -> str:
        for known in (in_own, anywhere):
            kinds = {kind for kind, r in known if r == rid}
            if len(kinds) == 1:
                return next(iter(kinds))
            if kinds:
                return "rid"
        return "rid"

    import copy  # noqa: PLC0415

    resolved: list[dict[str, Any]] = []
    unknown: list[str] = []
    maps: set[str] = set()
    for room in rooms:
        text = str(room).strip()
        map_id: str | None = None
        kind = "rid"
        named = by_name.get(text.casefold())
        zone_named = zone_by_name.get(text.casefold())
        matched = _ROOM_ID.match(text)
        if named is not None:
            rid = named
            if text.casefold() in elsewhere:
                map_id, rid = elsewhere[text.casefold()]
        elif zone_named is not None:
            rid, kind = zone_named, "zid"
        elif text.isdigit() or any(r == text for _kind, r in anywhere):
            rid = text
            kind = untyped(rid)
        elif matched is not None:
            # `zid_3` without a map too: GET lists a zone so when its
            # command names no map (review W17).
            rid, map_id = matched["rid"], matched["map"]
            kind = "zid" if matched["zone"] else "rid"
        else:
            unknown.append(room)
            continue
        if map_id is not None:
            maps.add(map_id)
        found = stored(map_id, kind, rid)
        if typed_by_own and (kind, rid) not in own_regions:
            # A ROOM ADDED TO A SCHEDULE TAKES THE SCHEDULE'S SETTINGS
            # (Card I33): mode, suction, passes and wetness as its other
            # rooms (zones as its zones). Taken from another schedule
            # with that room, a kitchen added to a mop-only schedule came
            # with the vacuum-only settings of some other one.
            like = next(
                (region for (k, _r), region in own_regions.items() if k == kind), None
            )
            if like is not None:
                found = {**like, "region_id": rid, "type": kind}
                # A zone's name is its own, not the one it was copied from.
                found.pop("region_name", None)
        resolved.append(copy.deepcopy(found) if found else {"region_id": rid, "type": kind})
    if unknown:
        raise ServiceValidationError(
            f"Unknown room(s): {', '.join(unknown)}. Known: "
            f"{', '.join(sorted(room_names.values())) or '(no named rooms yet)'}", translation_domain=DOMAIN, translation_key="schedule_unknown_rooms", translation_placeholders={"rooms": ", ".join(unknown), "known": ", ".join(sorted(room_names.values())) or "-"}
        )
    if len(maps) > 1:
        raise ServiceValidationError(
            "A schedule cleans the rooms of one map.",
            translation_domain=DOMAIN, translation_key="schedule_rooms_two_maps",
        )
    return resolved, (next(iter(maps)) if maps else None)


def _apply_wetness(commands: list[Any], wetness: int) -> list[Any]:
    import copy  # noqa: PLC0415

    updated = copy.deepcopy([c for c in commands if isinstance(c, dict)])
    for command in updated:
        for region in _regions_of(command):
            region.setdefault("params", {})["padWetness"] = {"padPlate": wetness}
    return updated


def _set_operating_mode(commands: list[Any], mode: int) -> list[Any]:
    """Template commands with every region's operating mode replaced.

    APPLIED TO EVERY REGION, not just the first. A schedule with mixed
    modes is possible on paper and has never been seen, and a user who
    writes "mop" means the whole run -- leaving some rooms on the old
    mode would be a schedule nobody asked for.

    Regions that carry no `params` at all are given one. A region
    without params inherits the robot's global settings, and adding a
    mode there is exactly the intent.
    """
    import copy  # noqa: PLC0415

    updated = copy.deepcopy([c for c in commands if isinstance(c, dict)])
    for command in updated:
        inner = command.get("command") if isinstance(command.get("command"), dict) else command
        if not isinstance(inner, dict):
            continue
        for region in inner.get("regions") or []:
            if isinstance(region, dict):
                params = region.get("params")
                if not isinstance(params, dict):
                    params = {}
                    region["params"] = params
                params["operatingMode"] = int(mode)
    return updated


def _set_regions(commands: list[Any], regions: list[dict[str, Any]]) -> list[Any]:
    """Template commands with their regions replaced by the requested ones."""
    import copy  # noqa: PLC0415

    updated = copy.deepcopy([c for c in commands if isinstance(c, dict)])
    for command in updated:
        inner = command.get("command") if isinstance(command.get("command"), dict) else command
        if isinstance(inner, dict) and "regions" in inner:
            inner["regions"] = copy.deepcopy(regions)
    return updated


def _with_rooms(commands: list[Any]) -> list[dict[str, Any]]:
    """The commands that carry a region list."""
    return [
        c for c in commands
        if isinstance(c, dict) and "regions" in (
            c["command"] if isinstance(c.get("command"), dict) else c
        )
    ]


def _check_room_commands(commands: list[Any], map_id: str | None) -> None:
    """Refuse rooms the schedule's commands cannot carry (4.9.0).

    A WHOLE-HOME COMMAND HAS NO ROOMS TO REPLACE (review K8): the rooms
    were dropped without a word, while GET /schedules says Prime takes
    rooms. A ROOM OF ANOTHER MAP (review K4, U2) would go out as the room
    of that number on the command's own map.
    """
    with_rooms = _with_rooms(commands)
    if not with_rooms:
        raise ServiceValidationError(
            "This schedule cleans the whole home and takes no rooms.",
            translation_domain=DOMAIN, translation_key="schedule_rooms_whole_home",
        )
    if map_id is not None and any(command_map(c) not in (None, map_id) for c in with_rooms):
        raise ServiceValidationError(
            "These rooms are on another map than the schedule.",
            translation_domain=DOMAIN, translation_key="schedule_rooms_other_map",
        )


def _reshaped_options(template_options: Any, call_data: dict[str, Any], containers: list[Any],
                      config_entry: Any, *, new: bool = False) -> Any:
    """A ScheduleOptions carrying the requested changes on top of a template.

    Works for create (template = an existing schedule, all required
    fields present in call_data) and update (template = the schedule
    itself, only provided fields change).
    """
    from roombapy_prime.models.schedules_dnd import (  # noqa: PLC0415
        ScheduleFrequency,
        ScheduleTime,
    )

    changes: dict[str, Any] = {}
    if "name" in call_data:
        changes["name"] = call_data["name"]
    if "enabled" in call_data:
        changes["enabled"] = call_data["enabled"]
    if "frequency" in call_data:
        changes["frequency"] = ScheduleFrequency(call_data["frequency"])

    if "days" in call_data or "time" in call_data:
        start = getattr(template_options, "start", None)
        days = (
            sorted({_WEEKDAYS[d] for d in call_data["days"]})
            if "days" in call_data
            else list(getattr(start, "day", None) or [])
        )
        if "time" in call_data:
            hour, minute = call_data["time"].hour, call_data["time"].minute
        else:
            hour = getattr(start, "hour", None)
            minute = getattr(start, "min", None)
        if hour is None:
            raise ServiceValidationError("A time is required (template has none)", translation_domain=DOMAIN, translation_key="schedule_time_required")
        changes["start"] = ScheduleTime(day=days, hour=int(hour), min=int(minute or 0))

    commands = list(getattr(template_options, "commands", None) or [])
    if "rooms" in call_data and not call_data["rooms"]:
        # NO ROOMS MEANS THE WHOLE HOME (review W2), as GET /schedules
        # lists it. A whole-home schedule keeps its commands. A schedule
        # with rooms is not turned into one: an empty region list was
        # never tried against the cloud.
        if _with_rooms(commands):
            raise ServiceValidationError(
                "A schedule that cleans the whole home is created in the iRobot app.",
                translation_domain=DOMAIN, translation_key="schedule_whole_home_unsupported",
            )
    elif "rooms" in call_data:
        regions, map_id = _resolve_rooms(
            config_entry, call_data["rooms"], containers, commands, typed_by_own=not new
        )
        _check_room_commands(commands, map_id)
        commands = _set_regions(commands, regions)
    # AFTER the regions, because setting regions replaces them wholesale
    # and would drop a mode applied first. Source order has caused real
    # bugs in this project before.
    if call_data.get("operating_mode") is not None:
        commands = _set_operating_mode(commands, call_data["operating_mode"])
    if "pad_wetness" in call_data:
        commands = _apply_wetness(commands, call_data["pad_wetness"])
    changes["commands"] = commands

    # Server-assigned; must be omitted on write (b9, field-confirmed).
    changes["created_time"] = None
    return replace(template_options, **changes)


async def _refresh(config_entry: RoombaConfigEntry) -> None:
    """The user sees the result now, not at the next 15-minute tick."""
    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    if coordinator is not None:
        await coordinator.async_request_refresh()


async def _read_containers_or_error(config_entry: Any) -> list[Any]:
    containers = await async_read_schedule_containers(config_entry)
    if containers is None:
        raise ServiceValidationError(
            "Could not read schedules from the cloud — nothing was written", translation_domain=DOMAIN, translation_key="schedules_unreadable"
        )
    return containers


async def _async_create_from_template(
    config_entry: RoombaConfigEntry, call_data: dict[str, Any], default_name: str,
    *, refresh: bool = True,
) -> Any:
    """Create a schedule derived from the household's first existing one.

    The cloud refuses schedules built from scratch, so a new one starts
    from an existing schedule's options, reshaped by the call. Shared by
    the create_schedule action and the calendar; the two used to carry
    their own copies of this. A missing or empty name gets the default.
    """
    data = config_entry.runtime_data
    containers = await _read_containers_or_error(config_entry)
    templates = schedule_templates(containers, data.blid)
    if not templates:
        raise ServiceValidationError(
            "This household has no existing schedule to derive from — "
            "create one in the iRobot app first (a schedule built from "
            "literals is refused by the server; deriving is the only "
            "field-proven path)", translation_domain=DOMAIN, translation_key="no_schedule_template"
        )
    # THE FIRST TEMPLATE THAT CAN CARRY THE ROOMS (4.9.0): one with rooms,
    # on their map; for `rooms: []` one for the whole home. Without rooms
    # in the call, the first.
    options = None
    refusal: ServiceValidationError | None = None
    for template in templates:
        try:
            options = _reshaped_options(template, call_data, containers, config_entry, new=True)
        except ServiceValidationError as err:
            if err.translation_key not in (
                "schedule_rooms_whole_home", "schedule_rooms_other_map",
                "schedule_whole_home_unsupported",
            ):
                raise
            refusal = refusal or err
            continue
        break
    if options is None:
        assert refusal is not None
        raise refusal
    if not call_data.get("name"):
        options = replace(options, name=default_name)
    response = await prime_rest(data).create_schedules(data.prime_household_id, [options])
    if refresh:
        await _refresh(config_entry)
    return response


async def _read_back(config_entry: RoombaConfigEntry) -> list[Any] | None:
    """The schedules after a write, read again (4.9.0, Card I29).

    Handed to the coordinator as they are, so the switches and the
    calendar show the result now and no second read follows. None when
    the read failed: the write stands, and the coordinator reads on its
    next cycle.
    """
    containers = await async_read_schedule_containers(config_entry)
    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    if coordinator is not None and containers is not None:
        coordinator.async_set_updated_data(containers)
    return containers


def _as_stored(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, schedule: Any, *, confirmed: bool
) -> dict[str, Any]:
    """A schedule as GET /schedules shows it, and whether it was read
    back (`confirmed`) or is the one sent because the read failed."""
    data = config_entry.runtime_data
    coordinator = data.prime_schedule_coordinator
    room_names = dict((coordinator.room_names if coordinator is not None else None) or {})
    switch = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{data.blid}_schedule_{schedule.schedule_id}"
    )
    shown = prime_schedule(
        schedule, room_names, switch, prime_zone_names(data),
        dict((coordinator.room_names_by_map if coordinator is not None else None) or {}),
    ) or {"id": str(schedule.schedule_id)}
    # `ids` as on Classic (review W3): a Prime write leaves one schedule.
    return {**shown, "confirmed": confirmed, "ids": [shown["id"]]}


def _find(containers: list[Any] | None, schedule_id: str) -> Any:
    for _cid, schedules in containers or []:
        for schedule in schedules:
            if schedule.schedule_id == schedule_id:
                return schedule
    return None


def _refuse_another_robots(containers: list[Any], schedule_id: str, blid: Any) -> None:
    """Another robot's schedule is changed through that robot (Card I30).

    A Prime robot sees its household's schedules, and by its id every
    write reached each of them: robot A's dashboard, automation, action
    or calendar could change or delete robot B's. Refused only where
    provably another robot's (of_another_robot), as the switches and the
    calendar leave it out: a schedule they show as this robot's is one
    it may change (independent review 8.12., finding 1).
    """
    schedule = _find(containers, schedule_id)
    other = of_another_robot(
        [s for _cid, items in containers for s in items or []], blid
    )
    if schedule is not None and other(schedule):
        raise ServiceValidationError(
            f"Schedule {schedule_id} belongs to another robot",
            translation_domain=DOMAIN,
            translation_key="schedule_other_robot",
            translation_placeholders={"schedule_id": str(schedule_id)},
        )


async def _async_create(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    config_entry, _entry = _prime_entry_for(hass, call.data["entity_id"])
    response = await _async_create_from_template(
        config_entry, dict(call.data), f"HA {call.data['time'].strftime('%H:%M')}",
        refresh=False,
    )
    created_id = (response or {}).get("household_schedule_id")
    _LOGGER.info("roomba_plus: created schedule %s", created_id)
    containers = await _read_back(config_entry)
    created: list[Any] = next(
        (items for cid, items in containers or [] if cid == created_id), []
    )
    if created:
        result = _as_stored(hass, config_entry, created[0], confirmed=True)
    else:
        result = {"id": None, "confirmed": False, "ids": []}
    # The container id, as before 4.9.0.
    return {**result, "household_schedule_id": created_id}


# THE ROBOT COUNTS FROM SUNDAY. This table counted from Monday, and a
# Mon/Tue/Wed schedule edited on a30 came back as Tue/Wed/Thu -- every
# day shifted by exactly one (@DaRealGuGu, confirmed in the iRobot app
# and in his diagnostics: `days: [2, 3, 4]` for Tue/Wed/Thu).
#
# `_WEEKDAYS` at the top of this module already had it right, with
# `sun: 0`. Two tables for one concept, disagreeing by one, in the same
# file -- and the second was only reached once schedule EDITING existed,
# which is why it survived until now.
#
# Derived from the correct one rather than written out again, so they
# cannot drift apart a second time.
_WEEKDAY_TO_WIRE = {value: name for name, value in _WEEKDAYS.items()}


async def async_create_schedule_from_calendar(
    hass: HomeAssistant,
    config_entry: Any,
    *,
    name: str | None,
    weekday: int,
    hour: int,
    minute: int,
    frequency: str,
    room_ids: list[str],
    note: str,
    operating_mode: int | None = None,
) -> None:
    """Creates a schedule from the calendar dialog.

    Goes through the same handler as the service rather than building a
    second write path. That matters more than the small amount of glue
    it costs: the create path derives from an existing schedule for a
    reason found over four field rounds, and a parallel implementation
    would eventually drift from it.

    `note` is what the room matcher understood. It goes to the LOG, not
    into the event -- calendar events are regenerated from the schedule
    rather than stored, so the canonical room labels appear by
    themselves on the next read. This is the record for anyone reading
    the log, so a
    mis-read is visible where the user typed it.
    """
    from datetime import time as _time  # noqa: PLC0415

    call_data: dict[str, Any] = {
        "entity_id": "",  # supplied below; _prime_entry_for is bypassed
        "days": [_WEEKDAY_TO_WIRE[weekday]],
        "time": _time(hour=hour, minute=minute),
        "frequency": frequency,
        "enabled": True,
    }
    if name:
        call_data["name"] = name
    if room_ids:
        call_data["rooms"] = room_ids
    if operating_mode is not None:
        call_data["operating_mode"] = operating_mode

    await _async_create_from_template(config_entry, call_data, f"HA {hour:02d}:{minute:02d}")


def _days_for_update(
    existing: list[Any] | None, weekday: int, explicit: list[int] | None
) -> list[Any]:
    """The day list a schedule should keep after an edit.

    An explicit recurrence wins. Otherwise the schedule's own days are
    preserved -- editing one occurrence of a repeating event must not
    silently drop the other days.

    Falls back to the edited occurrence's weekday only when the schedule
    has no days at all, which is what a brand-new entry looks like.
    """
    if explicit:
        return [_WEEKDAY_TO_WIRE[d] for d in explicit]

    # A SINGLE-DAY SCHEDULE MOVES WITH THE EDIT.
    #
    # @chairstacker (#71, twice): he still could not change a weekday
    # in a40. The preservation rule below is right for a Mon/Wed/Fri
    # series -- editing one occurrence must not drop the others -- but
    # Home Assistant sends no BYDAY when you simply drag an entry to
    # another day, so `existing` won every time and the move was
    # silently discarded.
    #
    # With exactly one stored day there is no series to protect. The
    # edited occurrence's weekday IS the schedule's weekday, and
    # keeping the old one means the edit did nothing.
    if existing and len([d for d in existing if isinstance(d, int)]) == 1:
        return [_WEEKDAY_TO_WIRE[weekday]]

    if existing:
        # The schedule stores integers; `call_data` wants the wire
        # abbreviations. A day outside 0-6 is dropped rather than
        # crashing the whole edit -- losing one day of a series is
        # recoverable, losing the edit is not.
        wire = [
            _WEEKDAY_TO_WIRE[d] for d in existing
            if isinstance(d, int) and d in _WEEKDAY_TO_WIRE
        ]
        if wire:
            return wire
    return [_WEEKDAY_TO_WIRE[weekday]]


async def async_update_schedule_from_calendar(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    schedule_id: str,
    *,
    name: str | None,
    weekday: int,
    hour: int,
    minute: int,
    frequency: str,
    room_ids: list[str],
    note: str,
    operating_mode: int | None = None,
    #: The days an explicit recurrence rule named, when the edit
    #: carried one. None means the edit said nothing about which days --
    #: and then the schedule keeps its own.
    explicit_days: list[int] | None = None,
) -> None:
    """Rewrites an existing schedule from an edited calendar event.

    THE EDIT IS A REPLACEMENT, NOT A PATCH, and that is the honest
    reading of what the calendar dialog does: it hands back the whole
    event, so every field it can express is authoritative. A user who
    changes only the time still sends the title and description they
    see, and those are the ones we wrote back after the last edit.

    Which is why round-tripping the description matters. `Küche, Flur`
    parses to the same two rooms it was written from, so changing the
    time does not silently drop the room selection -- the failure mode
    this would otherwise have.

    Shares the read-modify-write discipline with everything else in this
    file: the container is re-read INSIDE the lock, because
    `update_schedules()` replaces the whole thing and a list built from
    a stale read is not a smaller list, it is a deletion.
    """
    from datetime import time as _time  # noqa: PLC0415

    data = config_entry.runtime_data
    call_data = {
        "entity_id": "",  # supplied below; _prime_entry_for is bypassed
        # THE WHOLE DAY LIST, NOT THE EDITED OCCURRENCE'S DAY.
        #
        # Home Assistant hands us one occurrence. @DaRealGuGu edited the
        # Monday event of a Mon/Tue/Wed schedule and it became
        # Monday-only -- the series collapsed to whichever day he
        # happened to click.
        #
        # Same principle as the frequency fix one layer up: an edit that
        # says nothing about recurrence must not change it, and the day
        # list IS recurrence. Only an explicit rrule may replace it.
        "days": [_WEEKDAY_TO_WIRE[weekday]],  # replaced below once target is known
        "time": _time(hour=hour, minute=minute),
        "operating_mode": operating_mode,
    }
    # Empty when neither the edit nor the stored schedule names one: the
    # schedule keeps its own.
    if frequency:
        call_data["frequency"] = frequency
    # ONLY WHEN THERE ARE ROOMS. The key's presence is what triggers the
    # room rewrite, so setting it to None asked _resolve_rooms to
    # iterate nothing -- the create path already only sets it when
    # non-empty, and this one did not.
    if room_ids:
        call_data["rooms"] = room_ids

    # THE NAME WAS ACCEPTED AND NEVER SENT.
    #
    # @chairstacker (#71): editing a calendar entry in Home Assistant
    # changed the time and nothing else -- not the summary, not the day.
    # This function takes `name` as a parameter, `_reshaped_options`
    # handles `call_data["name"]`, and the two were never connected.
    #
    # Only when it carries something: an edit that leaves the summary
    # alone must not blank the schedule's name.
    if name:
        call_data["name"] = name

    # THE LOCK IS PER CONTAINER, and the container is not known until
    # the schedule has been found -- so the read that finds it has to
    # happen first, and the lock is taken around the decision and the
    # write, exactly as the service handlers do.
    #
    # Calling it without a container id raised TypeError on every
    # calendar edit (@utkjmitch). The handler existed, was reachable
    # once events carried a uid, and could not complete.
    containers = await _read_containers_or_error(config_entry)
    target = None
    container_id = None
    for _cid, _schedules in containers:
        for _schedule in _schedules:
            if _schedule.schedule_id == schedule_id:
                container_id = _cid
                break
        if container_id is not None:
            break
    if container_id is None:
        raise ServiceValidationError(
            "That schedule no longer exists on the robot -- it may have been "
            "deleted in the iRobot app. Reload the integration to catch up.", translation_domain=DOMAIN, translation_key="schedule_gone"
        )
    _refuse_another_robots(containers, schedule_id, config_entry.runtime_data.blid)

    async with _container_lock(config_entry.entry_id, container_id):
        # RE-READ INSIDE THE LOCK. update_schedules() replaces the whole
        # container, so the list written must come from a read nothing
        # could have changed since.
        containers = await _read_containers_or_error(config_entry)
        target = None
        for cid, schedules in containers:
            for schedule in schedules:
                if schedule.schedule_id == schedule_id:
                    target, container_id = schedule, cid
                    break
            if target is not None:
                break
        if target is None:
            raise ServiceValidationError(
                "That schedule no longer exists on the robot -- it may have been "
                "deleted in the iRobot app. Reload the integration to catch up.", translation_domain=DOMAIN, translation_key="schedule_gone"
            )

        # THE SERIES' OWN DAYS, not the edited occurrence's.
        #
        # Home Assistant hands us one occurrence. @DaRealGuGu edited the
        # Monday event of a Mon/Tue/Wed schedule and it became
        # Monday-only -- the series collapsed to whichever day he had
        # clicked.
        #
        # Same principle as the frequency fix one layer up: an edit that
        # says nothing about recurrence must not change it, and the day
        # list IS recurrence. Only an explicit rrule may replace it.
        call_data["days"] = _days_for_update(
            getattr(getattr(target.options, "start", None), "day", None),
            weekday,
            explicit_days,
        )
        # A WHOLE-HOME SCHEDULE KEEPS ITS COMMANDS IN THE CALENDAR (review
        # S5). The calendar finds rooms in the title too, so a schedule
        # called "Kitchen first" could no longer be moved at all; the
        # actions still refuse rooms there, a calendar edit drops them, as
        # before 4.9.
        if "rooms" in call_data and not _with_rooms(
            list(getattr(target.options, "commands", None) or [])
        ):
            del call_data["rooms"]
            _LOGGER.info(
                "roomba_plus: schedule %s cleans the whole home; the rooms "
                "named in its calendar event are not added", schedule_id,
            )
        options = _reshaped_options(
            target.options, call_data, containers, config_entry
        )
        rest = [
            s for s in dict(containers)[container_id]
            if s.schedule_id != schedule_id
        ]
        await prime_rest(data).update_schedules(
            data.prime_household_id,
            container_id,
            [*rest, replace(target, options=options)],
        )
    await _refresh(config_entry)
    _LOGGER.info("roomba_plus: updated schedule from calendar -- %s", note)


async def async_delete_schedule_by_id(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, schedule_id: str
) -> None:
    """Deletes a schedule by its id, for the calendar's delete action.

    Shares the container lock and the sole-occupant decision with the
    service handler, including the part that matters most: the decision
    is made from a read taken INSIDE the lock, because deleting a
    container that only LOOKED like a single occupant would take a
    schedule added in between with it.
    """
    data = config_entry.runtime_data
    containers = await _read_containers_or_error(config_entry)
    container_id = next(
        (
            cid for cid, schedules in containers
            if any(s.schedule_id == schedule_id for s in schedules)
        ),
        None,
    )
    if container_id is None:
        raise ServiceValidationError(
            f"Schedule {schedule_id} no longer exists on the robot", translation_domain=DOMAIN, translation_key="schedule_id_gone", translation_placeholders={"schedule_id": str(schedule_id)}
        )
    _refuse_another_robots(containers, schedule_id, data.blid)

    async with _container_lock(config_entry.entry_id, container_id):
        containers = await _read_containers_or_error(config_entry)
        remaining = [
            s
            for cid, schedules in containers if cid == container_id
            for s in schedules if s.schedule_id != schedule_id
        ]
        if remaining:
            await prime_rest(data).update_schedules(
                data.prime_household_id, container_id, remaining
            )
        else:
            await prime_rest(data).delete_schedule(
                data.prime_household_id, container_id
            )
    await _refresh(config_entry)


def _target_schedule_id(call: ServiceCall, entry: Any, blid: str) -> str:
    """The schedule named by `schedule_id` (4.9.0), else by its switch.

    The robot as the target without one is asked for it (review K15),
    as on Classic: "target the schedule's switch" no longer told all.
    """
    given = call.data.get("schedule_id")
    if given:
        return str(given)
    if not str(call.data.get("entity_id", "")).startswith("switch."):
        raise ServiceValidationError(
            "Name the schedule with schedule_id.",
            translation_domain=DOMAIN, translation_key="schedule_id_required",
        )
    return _schedule_id_from(entry, blid)


async def _async_update(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    config_entry, entry = _prime_entry_for(hass, call.data["entity_id"])
    data = config_entry.runtime_data
    schedule_id = _target_schedule_id(call, entry, data.blid)

    # Same lock discipline as toggling: the read and the write stay
    # inseparable per container.
    containers = await _read_containers_or_error(config_entry)
    # ONLY WHAT GET /schedules LISTS (review S2): by its id an action
    # reached quiet hours and schedules whose on/off nobody has seen.
    container_id = next(
        (
            cid for cid, schedules in containers
            if any(s.schedule_id == schedule_id and is_listed(s) for s in schedules)
        ),
        None,
    )
    if container_id is None:
        raise ServiceValidationError(
            f"Schedule {schedule_id} no longer exists on the robot", translation_domain=DOMAIN, translation_key="schedule_id_gone", translation_placeholders={"schedule_id": str(schedule_id)}
        )
    _refuse_another_robots(containers, schedule_id, data.blid)

    async with _container_lock(config_entry.entry_id, container_id):
        containers = await _read_containers_or_error(config_entry)
        for cid, schedules in containers:
            if cid != container_id:
                continue
            updated: list[Any] = []
            found = False
            for schedule in schedules:
                if schedule.schedule_id == schedule_id:
                    options = _reshaped_options(
                        schedule.options, dict(call.data), containers, config_entry
                    )
                    updated.append(replace(schedule, options=options))
                    found = True
                else:
                    updated.append(schedule)
            if not found:
                raise ServiceValidationError(
                    f"Schedule {schedule_id} vanished between read and write", translation_domain=DOMAIN, translation_key="schedule_changed_meanwhile", translation_placeholders={"schedule_id": str(schedule_id)}
                )
            await prime_rest(data).update_schedules(
                data.prime_household_id, container_id, updated
            )
            stored = _find(await _read_back(config_entry), schedule_id)
            sent = _find([(container_id, updated)], schedule_id)
            result = _as_stored(
                hass, config_entry, stored or sent, confirmed=stored is not None
            )
            # The id, as before 4.9.0.
            return {**result, "updated": schedule_id}
    raise ServiceValidationError(f"Container for {schedule_id} not found", translation_domain=DOMAIN, translation_key="schedule_container_gone", translation_placeholders={"schedule_id": str(schedule_id)})


async def _async_delete(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    config_entry, entry = _prime_entry_for(hass, call.data["entity_id"])
    data = config_entry.runtime_data
    schedule_id = _target_schedule_id(call, entry, data.blid)

    containers = await _read_containers_or_error(config_entry)
    target = next(
        (
            (cid, schedules) for cid, schedules in containers
            if any(s.schedule_id == schedule_id and is_listed(s) for s in schedules)
        ),
        None,
    )
    if target is None:
        raise ServiceValidationError(
            f"Schedule {schedule_id} no longer exists on the robot", translation_domain=DOMAIN, translation_key="schedule_id_gone", translation_placeholders={"schedule_id": str(schedule_id)}
        )
    container_id, _schedules = target
    _refuse_another_robots(containers, schedule_id, data.blid)

    async with _container_lock(config_entry.entry_id, container_id):
        # CHANGED ON INTEGRATION: the sole-occupant decision is made from
        # a read taken INSIDE the lock.
        #
        # It used the pre-lock read, and that is the one place in this
        # file where the read and the write came apart. A schedule added
        # to the container between the two would have been deleted along
        # with the requested one, because the whole container goes when
        # it looks like a single occupant.
        #
        # Vanishingly unlikely -- every container observed so far holds
        # exactly one schedule -- and it is the same lost-update shape the
        # a18 fix exists for. Update already re-read inside the lock; this
        # brings delete in line.
        fresh = await _read_containers_or_error(config_entry)
        current = [
            s
            for cid, sched in fresh
            if cid == container_id
            for s in sched
        ]
        if not any(s.schedule_id == schedule_id for s in current):
            raise ServiceValidationError(
                f"Schedule {schedule_id} vanished between read and write", translation_domain=DOMAIN, translation_key="schedule_changed_meanwhile", translation_placeholders={"schedule_id": str(schedule_id)}
            )
        if len(current) == 1:
            # Sole occupant: the per-container DELETE endpoint — the
            # field-proven path (the CLI's create/delete round-trip).
            await prime_rest(data).delete_schedule(
                data.prime_household_id, container_id
            )
        else:
            # Shared container: rewrite it without this schedule. Never
            # seen in the field (containers observed 1:1 so far), handled
            # so the first multi-schedule container isn't the first bug.
            remaining = [s for s in current if s.schedule_id != schedule_id]
            await prime_rest(data).update_schedules(
                data.prime_household_id, container_id, remaining
            )
    await _read_back(config_entry)
    _LOGGER.info("roomba_plus: deleted schedule %s", schedule_id)
    return {"deleted": schedule_id}


def _classic_target(hass: HomeAssistant, entity_id: str) -> Any:
    """The Classic config entry behind the target, None for a Prime one."""
    config_entry, _entry = entry_for(hass, entity_id)
    prime = config_entry.runtime_data.connection_type == ConnectionType.CLOUD_ONLY
    return None if prime else config_entry


def _refuse_room_passes_on_prime(call: ServiceCall) -> None:
    """Per-room passes and gentle mode reach the robot only through the
    Classic `cleanSchedule2` writer; a Prime schedule has no field for
    them, so accepting them would drop them in silence (review S4)."""
    if call.data.get("room_passes"):
        raise ServiceValidationError(
            "Rooms with their own settings (room_passes: two_pass / gentle) "
            "only work on a locally connected (Classic) robot; the cloud "
            "schedule has no field for them.",
            translation_domain=DOMAIN,
            translation_key="schedule_room_passes_cloud_only",
        )


def async_register_schedule_services(hass: HomeAssistant) -> None:
    """Registered from async_register_services(), removed with the rest.

    BOTH GENERATIONS (4.9.0, Card I28): a Classic robot's schedule is
    written by classic_schedule_actions, a Prime robot's here.
    """

    def _classic(call: ServiceCall) -> Any:
        return _classic_target(hass, call.data["entity_id"])

    async def handle_create(call: ServiceCall) -> dict[str, Any]:
        if (classic := _classic(call)) is not None:
            return await classic_schedule_actions.async_create(hass, classic, dict(call.data))
        _refuse_room_passes_on_prime(call)
        return await _async_create(hass, call)

    async def handle_update(call: ServiceCall) -> dict[str, Any]:
        if (classic := _classic(call)) is not None:
            return await classic_schedule_actions.async_update(hass, classic, dict(call.data))
        _refuse_room_passes_on_prime(call)
        return await _async_update(hass, call)

    async def handle_delete(call: ServiceCall) -> dict[str, Any]:
        if (classic := _classic(call)) is not None:
            return await classic_schedule_actions.async_delete(hass, classic, dict(call.data))
        return await _async_delete(hass, call)

    for name, handler, schema in (
        (SERVICE_CREATE_SCHEDULE, handle_create, _CREATE_SCHEMA),
        (SERVICE_UPDATE_SCHEDULE, handle_update, _UPDATE_SCHEMA),
        (SERVICE_DELETE_SCHEDULE, handle_delete, _DELETE_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, name):
            register_guarded(hass, 
                DOMAIN,
                name,
                handler,
                schema=schema,
                supports_response=SupportsResponse.OPTIONAL,
            )
            _LOGGER.debug("Registered %s.%s action", DOMAIN, name)
