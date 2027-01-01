"""Create, change and delete a Prime robot's schedules: the actions and the calendar.

Why: docs/development/schedules.md#a-write-replaces-everything
Why: docs/development/schedules.md#a-new-prime-schedule-starts-from-an-existing-one
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from roombapy_prime.models.schedules_dnd import ScheduleFrequency, ScheduleOptions, ScheduleTime

from .service_guard import ONE_ROBOT, register as register_guarded
from .const import DOMAIN
from .models import ConnectionType, RoombaConfigEntry
from .prime_schedule_switch import (
    _container_lock,
    async_read_schedule_containers,
)
from .prime_rest import the_prime_rest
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

#: 0 is Sunday.
_WEEKDAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}

_FREQUENCIES = ("WEEKLY", "BI_WEEKLY", "MONTHLY", "ONCE")
#: Lower case in the action editor, since option keys must be. Upper case works in older
#: automations.
_FREQUENCY = vol.All(cv.string, vol.Upper, vol.In(_FREQUENCIES))

#: A name, an id (`map1/12`, `map1/zid_3`), or the `{"id": ...}` GET /schedules lists.
_ROOM_REF = vol.Any(
    vol.All(vol.Schema({vol.Required("id"): cv.string}, extra=vol.ALLOW_EXTRA),
            lambda room: room["id"]),
    cv.string,
)

_ROOMS = vol.All(cv.ensure_list, [_ROOM_REF])

#: The `room_passes` of `clean_room`: a list of `{name, two_pass, gentle}`. Classic only; a
#: Prime schedule refuses them.
_ROOM_PASSES = vol.All(cv.ensure_list, [
    vol.Schema({
        vol.Required("name"): cv.string,
        vol.Optional("two_pass"): cv.boolean,
        vol.Optional("gentle"): cv.boolean,
    })
])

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
    """The map a schedule's command cleans."""
    inner = command.get("command") if isinstance(command, dict) and isinstance(command.get("command"), dict) else command
    if not isinstance(inner, dict):
        return None
    value = inner.get("p2map_id") or inner.get("pmap_id")
    return str(value) if value else None


def _resolve_rooms(
    config_entry: RoombaConfigEntry, rooms: list[str], containers: list[Any],
    own: list[Any] | None = None, *, typed_by_own: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    """Room names or ids → (regions, the map the ids name). `own` holds the schedule's commands.

    Rooms of two maps are refused. With `typed_by_own=False`, for a new schedule, `own` gives no type.
    Why: docs/development/schedules.md#what-a-room-in-a-schedule-can-be-called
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
            for command in schedule.options.commands:
                on_map = command_map(command)
                for region in _regions_of(command):
                    rid = str(region.get("region_id", ""))
                    kind = str(region.get("type") or "rid")
                    if rid:
                        on_maps.setdefault((on_map, kind, rid), region)
                        anywhere.setdefault((kind, rid), region)

    # A room it already cleans keeps its settings.
    # Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
    own_regions: dict[tuple[str, str], dict[str, Any]] = {}
    for command in own or []:
        for region in _regions_of(command):
            own_regions.setdefault(
                (str(region.get("type") or "rid"), str(region.get("region_id", ""))), region
            )
    own_map = next((m for m in map(command_map, own or []) if m), None)
    names_by_map = (coordinator.room_names_by_map if coordinator is not None else None) or {}
    # A name only another map has: refused, not taken as the number on this one.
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
            # `zid_3` also comes without a map.
            rid, map_id = matched["rid"], matched["map"]
            kind = "zid" if matched["zone"] else "rid"
        else:
            unknown.append(room)
            continue
        if map_id is not None:
            maps.add(map_id)
        found = stored(map_id, kind, rid)
        if typed_by_own and (kind, rid) not in own_regions:
            # Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
            like = next(
                (region for (k, _r), region in own_regions.items() if k == kind), None
            )
            if like is not None:
                found = {**like, "region_id": rid, "type": kind}
                # Not the name of the one it was copied from.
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
    """The commands with this mode in every region, also where one has no `params` yet: a user
    who writes "mop" means the whole run.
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
    """Refuse rooms in a whole-home command, which has no place for them, and rooms of a map
    that is not the command's.

    Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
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
    """The template's options with the changes of the call. For an update the template is the
    schedule itself.
    """
    changes: dict[str, Any] = {}
    if "name" in call_data:
        changes["name"] = call_data["name"]
    if "enabled" in call_data:
        changes["enabled"] = call_data["enabled"]
    if "frequency" in call_data:
        changes["frequency"] = ScheduleFrequency(call_data["frequency"])

    if "days" in call_data or "time" in call_data:
        start = template_options.start or ScheduleTime()
        days = (
            sorted({_WEEKDAYS[d] for d in call_data["days"]})
            if "days" in call_data
            else list(start.day)
        )
        if "time" in call_data:
            hour, minute = call_data["time"].hour, call_data["time"].minute
        else:
            hour, minute = start.hour, start.min
        if hour is None:
            raise ServiceValidationError("A time is required (template has none)", translation_domain=DOMAIN, translation_key="schedule_time_required")
        changes["start"] = ScheduleTime(day=days, hour=int(hour), min=int(minute or 0))

    commands = list(template_options.commands)
    if "rooms" in call_data and not call_data["rooms"]:
        # An empty list was never tried against the cloud.
        # Why: docs/development/schedules.md#an-update-keeps-what-nobody-named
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
    # After the regions, which replace the params.
    if call_data.get("operating_mode") is not None:
        commands = _set_operating_mode(commands, call_data["operating_mode"])
    if "pad_wetness" in call_data:
        commands = _apply_wetness(commands, call_data["pad_wetness"])
    changes["commands"] = commands

    # Given by the server, so left out.
    changes["created_time"] = None
    return replace(template_options, **changes)


def _on_date(options: ScheduleOptions, day: date) -> ScheduleOptions:
    """A one-time schedule's date moved to `day`, unless it leads there already.

    Why: docs/development/schedules.md#a-single-cleaning-moves-with-its-date
    """
    after = options.after
    if options.frequency != ScheduleFrequency.ONCE or after is None:
        return options
    if after.year and after.month and after.day_of_month:
        try:
            stored = date(after.year, after.month, after.day_of_month)
        except ValueError:
            stored = date.min
        if 0 <= (day - stored).days < 7:
            return options
    # A time in it must not lie after the start.
    midnight = {k: 0 for k in ("hour", "min") if getattr(after, k) is not None}
    return replace(options, after=replace(
        after, year=day.year, month=day.month, day_of_month=day.day, **midnight
    ))


async def _refresh(config_entry: RoombaConfigEntry) -> None:
    """Read again now, not in up to 15 minutes."""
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
    *, refresh: bool = True, on_date: date | None = None,
) -> Any:
    """Create a schedule made from an existing one, for the action and the calendar.

    Why: docs/development/schedules.md#a-new-prime-schedule-starts-from-an-existing-one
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
    # The first that can carry the rooms, or for `rooms: []` the whole home.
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
    if on_date is not None:
        options = _on_date(options, on_date)
    response = await the_prime_rest(data).create_schedules(data.prime_household_id or "", [options])
    if refresh:
        await _refresh(config_entry)
    return response


async def _read_back(config_entry: RoombaConfigEntry) -> list[Any] | None:
    """The schedules after a write, also for the coordinator. None when the read failed: the
    write stands.

    Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
    """
    containers = await async_read_schedule_containers(config_entry)
    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    if coordinator is not None and containers is not None:
        coordinator.async_set_updated_data(containers)
    return containers


def _as_stored(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, schedule: Any, *, confirmed: bool
) -> dict[str, Any]:
    """A schedule as the list shows it. `confirmed`: read back, not only sent."""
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
    return {**shown, "confirmed": confirmed, "ids": [shown["id"]]}


def _find(containers: list[Any] | None, schedule_id: str) -> Any:
    for _cid, schedules in containers or []:
        for schedule in schedules:
            if schedule.schedule_id == schedule_id:
                return schedule
    return None


def _refuse_another_robots(containers: list[Any], schedule_id: str, blid: Any) -> None:
    """Another robot's schedule is changed through that robot.

    Why: docs/development/schedules.md#whose-a-schedule-is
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
    return {**result, "household_schedule_id": created_id}


# From the table above, so that the two cannot differ.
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
    on_date: date | None = None,
) -> None:
    """Create a schedule from the calendar dialog, the same way as the action.

    `note` says what the room matcher understood. It goes to the log only.
    Why: docs/development/schedules.md#an-event-is-made-from-the-schedule-every-time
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

    await _async_create_from_template(
        config_entry, call_data, f"HA {hour:02d}:{minute:02d}", on_date=on_date
    )


def _days_for_update(
    existing: list[Any] | None, weekday: int, explicit: list[int] | None
) -> list[Any]:
    """The days after an edit: those of the rule, else the stored ones, else the event's.

    Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
    """
    if explicit:
        return [_WEEKDAY_TO_WIRE[d] for d in explicit]

    # With one stored day there is no series to protect.
    if existing and len([d for d in existing if isinstance(d, int)]) == 1:
        return [_WEEKDAY_TO_WIRE[weekday]]

    if existing:
        # A day outside 0 to 6 is left out. The edit goes on.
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
    #: As the robot counts them, Sunday first. None when the edit named no days.
    explicit_days: list[int] | None = None,
    on_date: date | None = None,
) -> None:
    """Rewrite a schedule from an edited event.

    The event comes back whole, with the title written from the schedule, so its rooms are found again.
    Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
    """
    from datetime import time as _time  # noqa: PLC0415

    data = config_entry.runtime_data
    call_data = {
        "entity_id": "",  # supplied below; _prime_entry_for is bypassed
        "days": [_WEEKDAY_TO_WIRE[weekday]],  # replaced below once target is known
        "time": _time(hour=hour, minute=minute),
        "operating_mode": operating_mode,
    }
    if frequency:
        call_data["frequency"] = frequency
    # The key alone starts the rewrite of the rooms.
    if room_ids:
        call_data["rooms"] = room_ids

    # An edit without a title must not blank the name.
    if name:
        call_data["name"] = name

    # Find the container first, to know its lock.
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
        # Again, inside the lock.
        # Why: docs/development/schedules.md#a-write-replaces-everything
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

        # Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
        call_data["days"] = _days_for_update(
            target.options.start.day if target.options.start else None,
            weekday,
            explicit_days,
        )
        # The title may contain the name of a room. A calendar edit drops the rooms then; refusing
        # them would mean the event cannot be moved.
        if "rooms" in call_data and not _with_rooms(
            list(target.options.commands)
        ):
            del call_data["rooms"]
            _LOGGER.info(
                "roomba_plus: schedule %s cleans the whole home; the rooms "
                "named in its calendar event are not added", schedule_id,
            )
        options = _reshaped_options(
            target.options, call_data, containers, config_entry
        )
        if on_date is not None:
            options = _on_date(options, on_date)
        rest = [
            s for s in dict(containers)[container_id]
            if s.schedule_id != schedule_id
        ]
        await the_prime_rest(data).update_schedules(
            data.prime_household_id or "",
            container_id,
            [*rest, replace(target, options=options)],
        )
    await _refresh(config_entry)
    _LOGGER.info("roomba_plus: updated schedule from calendar -- %s", note)


async def async_delete_schedule_by_id(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, schedule_id: str
) -> None:
    """Delete a schedule by its id, for the calendar. Decided inside the lock, as in the
    action.

    Why: docs/development/schedules.md#a-write-replaces-everything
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
            await the_prime_rest(data).update_schedules(
                data.prime_household_id or "", container_id, remaining
            )
        else:
            await the_prime_rest(data).delete_schedule(
                data.prime_household_id or "", container_id
            )
    await _refresh(config_entry)


def _target_schedule_id(call: ServiceCall, entry: Any, blid: str) -> str:
    """The schedule named by `schedule_id`, else by its switch. With the robot as the target,
    the id is asked for.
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

    # Why: docs/development/schedules.md#a-write-replaces-everything
    containers = await _read_containers_or_error(config_entry)
    # Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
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
            await the_prime_rest(data).update_schedules(
                data.prime_household_id or "", container_id, updated
            )
            stored = _find(await _read_back(config_entry), schedule_id)
            sent = _find([(container_id, updated)], schedule_id)
            result = _as_stored(
                hass, config_entry, stored or sent, confirmed=stored is not None
            )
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
        # Whether it is alone in its container is decided inside the lock.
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
            # Alone in it: delete the container.
            await the_prime_rest(data).delete_schedule(
                data.prime_household_id or "", container_id
            )
        else:
            # Not alone: write the container without it. Not seen yet.
            remaining = [s for s in current if s.schedule_id != schedule_id]
            await the_prime_rest(data).update_schedules(
                data.prime_household_id or "", container_id, remaining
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
    """A Prime schedule has no field for passes or gentle mode of a room."""
    if call.data.get("room_passes"):
        raise ServiceValidationError(
            "Rooms with their own settings (room_passes: two_pass / gentle) "
            "only work on a locally connected (Classic) robot; the cloud "
            "schedule has no field for them.",
            translation_domain=DOMAIN,
            translation_key="schedule_room_passes_cloud_only",
        )


def async_register_schedule_services(hass: HomeAssistant) -> None:
    """Register the three actions. A Classic robot's schedule goes to
    classic_schedule_actions.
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
