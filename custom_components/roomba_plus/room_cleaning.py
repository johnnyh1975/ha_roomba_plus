"""Cleaning rooms, for Classic and Prime robots: which there are, and clean
these.

Services and entities ask the backend async_get_room_cleaning_backend() gives
them and need not know the generation. No backend means that the robot cannot
clean a named room.

Why: docs/development/room-commands.md#how-it-works
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace


import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .command_record import record_command
from .commands import ZID_PREFIX as ZID_PREFIX  # re-exported, see below
from . import capabilities
from .commands import (
    VACUUM_ONLY_MODE,
    classic_region_start,
    per_region,
    prime_region_start,
    region_modes,
    region_suction,
    region_wetness,
    top_suction,
    with_fresh_version,
)
from .const import (
    CONF_SMART_ZONE_ALIASES,
    CONF_SMART_ZONE_HIDDEN,
    CONF_SMART_ZONE_LABELS,
    room_slug,
    CONF_FLOOR,
    CONF_SMART_ZONE_DATA,
    DOMAIN,
    cleaning_mode_select_unique_id,
    cleaning_modes_for,
    extract_region_id,
    get_localized_error_entry,
)
from .mission_handoff import NOT_READY_MAP_WORK
from .mission_rules import prime_start_refusal
from .structural_failures import record_failure, record_success
from .zone_naming import classic_region_names, map_room_label
from .models import (
    ConnectionType,
    MapCapability,
    prime_names_by_map,
    prime_names_for_history,
    prime_names_on_map,
    prime_reported_map,
)
from .cloud_coordinator import committed_pmapv_id, user_made_pmapv_id
from .robot_log import robot_logger
from .prime_rest import prime_rest
from .prime_start_choice import prime_suction_pick_level, prime_wetness_pick_level
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .cloud_coordinator import IrobotCloudCoordinator
    from .models import RoombaConfigEntry, RoombaData

_LOGGER = logging.getLogger(__name__)

# ZID_PREFIX (commands.py) marks a zone in a list of ids.


def match_room_names(
    available: dict[str, str], requested: list[str],
    bare_map: str | None = None,
) -> tuple[list[str], list[str]]:
    """The ids of the rooms asked for, in the order asked, and the names no room
    has. Callers sort by urgency, so the order stays.

    Why: docs/development/room-commands.md#the-name-shown-is-the-name-understood
    """
    by_name = {name.casefold(): rid for name, rid in available.items()}
    by_slug = {room_slug(name): rid for name, rid in available.items()}

    # The map card sends bare ids. One that two maps have is refused, not
    # guessed.
    by_id: dict[str, str] = {}
    ambiguous_ids: set[str] = set()
    for qualified in available.values():
        bare_id = qualified.rsplit("/", 1)[-1]
        if bare_id in by_id and by_id[bare_id] != qualified:
            ambiguous_ids.add(bare_id)
        else:
            by_id[bare_id] = qualified

    # `<map>/<id>`, as schedules list it. A Classic robot lists the active map's
    # rooms without their map: `bare_map` says which that is, and only ids of
    # that map lose it.
    qualified_ids = set(available.values())
    bare_ids = {rid for rid in qualified_ids if "/" not in rid}

    def _by_qualified(wanted: str) -> str | None:
        if wanted in qualified_ids:
            return wanted
        if "/" not in wanted:
            return None
        on_map, local = wanted.rsplit("/", 1)
        if bare_map is not None:
            return local if on_map == bare_map and local in bare_ids else None
        found = by_id.get(local) if local not in ambiguous_ids else None
        return found if found is not None and "/" not in found else None

    matched: list[str] = []
    unmatched: list[str] = []
    for raw in requested:
        wanted = raw.strip()
        rid: str | None = (
            by_name.get(wanted.casefold())
            or by_slug.get(room_slug(wanted))
            or _by_qualified(wanted)
            or (by_id.get(wanted) if wanted not in ambiguous_ids else None)
        )
        if rid is None:
            unmatched.append(raw)
        elif rid not in matched:
            matched.append(rid)
    return matched, unmatched




def classic_room_segments(
    cloud: IrobotCloudCoordinator, maps: list[str], floor_label: str | None, segment: Any
) -> list[Any]:
    """The rooms of `maps` as segments `<map>_<id>`, without zones. A name is
    offered once, for the first map that has it.
    """
    by_type = cloud.region_names_by_type
    by_type = by_type if isinstance(by_type, dict) else {}
    seen_names: set[str] = set()
    out: list[Any] = []
    for pmap_id in maps:
        rooms = (by_type.get(pmap_id) or {}).get("rid") or {}
        for region_id, region_name in rooms.items():
            if not region_id or region_name in seen_names:
                continue
            seen_names.add(region_name)
            out.append(segment(
                id=f"{pmap_id}_{region_id}",
                name=region_name or region_id,
                group=floor_label,
            ))
    return out


def classic_zone_segments(cloud: IrobotCloudCoordinator, active_pmap_id: str, segment: Any) -> list[Any]:
    """The active map's zones as segments `<map>_zid_<id>`; the zone type is the
    group in Home Assistant's dialog.
    """
    zones = cloud.zones
    out: list[Any] = []
    for zone in zones if isinstance(zones, list) else []:
        zid = zone.get("id")
        if not zid:
            continue
        zone_type = zone.get("zone_type", "zone")
        out.append(segment(
            id=f"{active_pmap_id}_zid_{zid}",
            name=zone.get("name") or f"Zone {zid}",
            group=zone_type.replace("_", " ").capitalize() if zone_type else "Zone",
        ))
    return out


class _SegmentId(NamedTuple):
    id: str
    name: str
    group: str | None


def classic_segment_ids(cloud: IrobotCloudCoordinator, saved_ids: Iterable[str]) -> set[str] | None:
    """The segment ids offered now for the maps `saved_ids` name, to compare a
    saved mapping with. None while the account's maps are not read.

    Why: docs/development/room-commands.md#home-assistants-areas-are-kept-working
    """
    active = cloud.active_pmap_id
    if not active:
        return None
    by_type = cloud.region_names_by_type
    by_type = by_type if isinstance(by_type, dict) else {}
    known = [active, *(m for m in by_type if m != active)]
    room_maps: set[str] = set()
    for saved in saved_ids:
        if "_zid_" in saved:
            continue
        # The longest first, since a map id may contain "_".
        for pmap_id in sorted(known, key=len, reverse=True):
            if saved.startswith(f"{pmap_id}_"):
                room_maps.add(pmap_id)
                break
    maps = [m for m in known if m in room_maps] or [active]
    ids = {s.id for s in classic_room_segments(cloud, maps, None, _SegmentId)}
    if not ids:
        # Without names per map the active map's list, as in get_segments().
        regions = cloud.regions
        ids = {
            f"{active}_{r['id']}"
            for r in (regions if isinstance(regions, list) else [])
            if r.get("id")
        }
    ids |= {s.id for s in classic_zone_segments(cloud, active, _SegmentId)}
    return ids


async def _maps_to_offer(backend: Any, all_map_ids: list[str]) -> list[str]:
    """The maps whose rooms are offered.

    Why: docs/development/room-commands.md#only-the-map-the-robot-is-on-is-offered
    """
    if len(all_map_ids) <= 1:
        return all_map_ids

    chosen = loaded_data(getattr(backend, "_config_entry", None))
    chosen_id = chosen.prime_selected_map_id if chosen is not None else None
    if chosen_id and chosen_id in all_map_ids:
        return [chosen_id]

    with contextlib.suppress(Exception):
        on_map, _is_live = await backend.where_the_robot_is()
        if on_map and on_map in all_map_ids:
            return [on_map]

    return all_map_ids




def _is_zone_entry(entry: Any) -> bool:
    """Whether the robot says that this region is a zone."""
    region_type = getattr(entry, "region_type", None)
    region_type = getattr(region_type, "value", region_type)
    return str(region_type or "").lower() == "zid"


class RoomCleaningBackend(ABC):
    """What a caller needs to clean rooms."""

    #: The map whose rooms `available_rooms` lists by their bare ids, once that has
    #: run; None when every id names its map.
    bare_map: str | None = None

    @abstractmethod
    async def available_rooms(self) -> dict[str, str]:
        """Name to id, by the names people see."""

    async def map_names(self) -> dict[str, str]:
        """Map id to name; empty where the backend has none."""
        return {}

    async def _all_map_ids(self) -> list[str]:
        """Every map of the robot, or empty where there is nothing to list."""
        return []

    async def _current_map_id(self) -> str | None:
        """The map the robot says it is on, or None."""
        return None

    async def where_the_robot_is(self) -> tuple[str | None, bool]:
        """(map id, whether the robot says so right now).

        Why: docs/development/room-commands.md#only-the-map-the-robot-is-on-is-offered
        """
        return None, False

    async def zones_by_name(self) -> dict[str, str]:
        """What clean_rooms() takes and available_rooms() does not list, name to
        id.
        """
        return {}

    @abstractmethod
    async def get_segments(self) -> list[Any]:
        """Rooms and zones as Home Assistant's segments. Only clean_segments() of the
        same class reads the ids.
        """

    @abstractmethod
    async def clean_segments(self, segment_ids: list[str]) -> None:
        """Clean these segments."""

    @abstractmethod
    async def clean_rooms(
        self,
        room_ids: list[str],
        *,
        ordered: bool = True,
        two_pass: list[bool | None] | None = None,
        suction_level: list[int | None] | None = None,
        operating_mode: list[int | None] | None = None,
        #: For this run only. A backend without a field for one leaves it out.
        smart_scrub: list[bool | None] | None = None,
        pad_wetness: list[int | None] | None = None,
        gentle: list[bool | None] | None = None,
        #: Return the command instead of sending it, for schedules. Classic only; the
        #: other returns None and sends nothing.
        build_only: bool = False,
    ) -> dict[str, Any] | None:
        """Send the robot to these rooms, in this order.

        `ordered` asks the robot to keep the order. The lists hold one value per room;
        None leaves the setting to the select or the robot. A backend without a field
        for a setting leaves it out.

        Why: docs/development/room-commands.md#the-callers-choice-wins-then-the-select-then-the-robots-own
        """


def raise_if_prime_start_blocked(
    data: RoombaData | None, modes: list[int | None], *, robot_name: str | None = None
) -> None:
    """Refuse a Prime start that a fault of the robot rules out, with the fault in
    the vendor's words. mission_rules.prime_start_refusal() decides; an unknown
    state refuses nothing.
    """
    from roombapy_prime.models import CurrentStateShadow  # noqa: PLC0415

    coordinator = data.prime_status_coordinator if data is not None else None
    shadows = coordinator.data if coordinator is not None else None
    raw = shadows.get("ro-currentstate") if isinstance(shadows, dict) else None
    if not isinstance(raw, dict):
        return
    try:
        status = CurrentStateShadow.from_json(raw).clean_mission_status
    except Exception:  # noqa: BLE001
        _LOGGER.debug(
            "%s: Prime start check: current state unreadable, not refusing",
            robot_name or "unknown robot", exc_info=True,
        )
        return
    codes = prime_start_refusal(status, modes)
    if not codes:
        return
    hass = data.hass_ref if data is not None else None
    language = getattr(getattr(hass, "config", None), "language", None) or "en"
    reason = " · ".join(
        f"{get_localized_error_entry(code, language, prime=True, robot_name=robot_name).get('label') or 'Error'} ({code})"
        for code in codes
    )
    raise ServiceValidationError(
        f"Not started: {reason}",
        translation_domain=DOMAIN,
        translation_key="prime_start_blocked",
        translation_placeholders={"reason": reason},
    )


def _selected_cleaning_mode(config_entry: RoombaConfigEntry | None) -> int | None:
    """The mode the cleaning-mode select shows. It follows the robot's last start,
    one from the iRobot app included.
    """
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    data = loaded_data(config_entry)
    hass = data.hass_ref if data is not None else None
    if hass is None or data is None:
        return None
    try:
        registry = er.async_get(hass)
        unique = cleaning_mode_select_unique_id(data.blid)
        entity_id = registry.async_get_entity_id("select", DOMAIN, unique)
        if entity_id is None:
            return None
        state = hass.states.get(entity_id)
        if state is None:
            return None
        # The table of this generation: "vacuum and mop" is another number on each.
        return cleaning_modes_for(
            data.connection_type is ConnectionType.CLOUD_ONLY
        ).get(state.state)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("roomba_plus: could not read the cleaning mode", exc_info=True)
        return None


class PrimeRoomCleaning(RoomCleaningBackend):
    """The rooms of a Prime robot, over the cloud.

    What a command must contain is on the page about commands of roombapy-prime.
    """

    def __init__(
        self,
        data: RoombaData,
        config_entry: RoombaConfigEntry | None = None,
        hass: HomeAssistant | None = None,
    ) -> None:
        self._data = data

        # For mypy: the factory gives only an entry with a Prime robot this
        # backend.
        if data.prime_robot is None:  # pragma: no cover - Classic gets the other backend
            raise RuntimeError(
                "PrimeRoomCleaning built for an entry with no Prime robot"
            )
        self._robot = data.prime_robot
        #: Map documents of one get_segments() run, filled by _map_metadata().
        self._map_meta_cache: dict[str, Any] = {}
        self._last_known_rooms: dict[str, str] = {}
        # Only for the mission plan; listing rooms needs neither.
        self._config_entry = config_entry
        self._hass = hass

    async def _all_map_ids(self) -> list[str]:
        """Every visible map; the order means nothing."""
        try:
            versions = await prime_rest(self._data).get_active_map_versions()
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "roomba_plus: could not read map versions for %s",
                self._data.blid, exc_info=True,
            )
            return []

        # Plain dicts, not models.
        return [
            entry["p2map_id"]
            for entry in versions or []
            if isinstance(entry, dict) and entry.get("p2map_id")
        ]

    async def _current_map_id(self) -> str | None:
        """The map the robot says it is on; None while it does not know its place."""
        return prime_reported_map(self._data)

    async def where_the_robot_is(self) -> tuple[str | None, bool]:
        """The map the robot is on, or the last one it named with False: a docked robot
        names none, and it does not move.
        """
        live = await self._current_map_id()
        if live:
            self._data.last_known_map_id = live
            return live, True
        return self._data.last_known_map_id, False

    def _raise_if_map_updating(self) -> None:
        """Why: docs/development/room-commands.md#a-robot-that-works-on-its-map-takes-no-rooms"""
        from homeassistant.exceptions import ServiceValidationError  # noqa: PLC0415


        coordinator = self._data.prime_status_coordinator
        if coordinator is None or not coordinator.data:
            return
        current = coordinator.data.get("ro-currentstate") or {}
        not_ready = (current.get("cleanMissionStatus") or {}).get("notReady", 0)
        if not_ready in NOT_READY_MAP_WORK:
            raise ServiceValidationError(
                "The robot is currently updating its map. Wait for the update to "
                "complete, then try again.",
                translation_domain=DOMAIN,
                translation_key="map_updating",
            )

    async def _region_to_map(self) -> dict[str, str]:
        """Region id to map for every region, named or not. An id that two maps have
        is left out.
        """
        seen: dict[str, str] = {}
        ambiguous: set[str] = set()
        for p2map_id in await self._all_map_ids():
            try:
                map_data = await self._map_metadata(p2map_id)
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "roomba_plus: could not read rooms from map %s for %s",
                    p2map_id, self._data.blid, exc_info=True,
                )
                continue
            for room in await self._current_rooms(p2map_id, map_data):
                if not room.room_id:
                    continue
                rid = str(room.room_id)
                if rid in seen and seen[rid] != p2map_id:
                    ambiguous.add(rid)
                else:
                    seen[rid] = p2map_id
        for rid in ambiguous:
            del seen[rid]
        return seen

    async def whole_home_room_ids(self) -> list[str]:
        """Every room of the robot's map as `<map>/<id>`, unnamed ones too and zones
        not. Empty where the map is not known.

        The iRobot app cleans the whole home in a chosen mode this way: by a room
        command that lists every room.
        """
        # Else the only map there is; with two, the caller sends a bare start.
        current, _live = await self.where_the_robot_is()
        if not current:
            maps = await self._all_map_ids()
            current = maps[0] if len(maps) == 1 else None
        if not current:
            return []
        try:
            map_data = await self._map_metadata(current)
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "roomba_plus: could not read the rooms of map %s for %s",
                current, self._data.blid, exc_info=True,
            )
            return []
        ids: list[str] = []
        for room in await self._current_rooms(current, map_data):
            region_type = getattr(room, "region_type", None)
            region_type = getattr(region_type, "value", region_type)
            if not room.room_id or (region_type and str(region_type).lower() == "zid"):
                continue
            rid = f"{current}/{room.room_id}"
            if rid not in ids:
                ids.append(rid)
        return ids

    async def available_rooms(self) -> dict[str, str]:
        """Name to `<map>/<id>`, zones as `<map>/zid_<id>`.

        Why: docs/development/room-commands.md#only-the-map-the-robot-is-on-is-offered
        Why: docs/development/room-commands.md#a-prime-map-lists-its-regions-in-two-places
        """
        current_map = await self._current_map_id()
        rooms: dict[str, str] = {}
        from_current: set[str] = set()
        #: Rooms whose name another map's room has: id to name.
        same_name: dict[str, str] = {}

        zone_ids: set[str] = set()

        seen_map_ids: list[str] = []
        for p2map_id in await _maps_to_offer(
            self, await self._all_map_ids()
        ):
            seen_map_ids.append(p2map_id)
            try:
                map_data = await self._map_metadata(p2map_id)
            except Exception:  # noqa: BLE001
                _LOGGER.warning(
                    "roomba_plus: could not read rooms from map %s for %s",
                    p2map_id, self._data.blid, exc_info=True,
                )
                continue

            is_current = bool(current_map) and p2map_id == current_map
            # Not every room has a name in the metadata; then the one known for this
            # map.
            _fallback = prime_names_on_map(
                loaded_data(self._config_entry), p2map_id
            )

            for room in await self._current_rooms(p2map_id, map_data):
                _name = room.name or _fallback.get(str(room.room_id))
                if not (_name and room.room_id):
                    continue

                # Why: docs/development/room-commands.md#a-zone-goes-out-as-a-zone
                _rt = getattr(room, "region_type", None)
                _rt = getattr(_rt, "value", _rt)
                _is_zone = bool(_rt) and str(_rt).lower() == "zid"
                if _is_zone:
                    zone_ids.add(str(room.room_id))
                room_name = str(_name)

                room_key = f"{p2map_id}/{ZID_PREFIX if _is_zone else ''}{room.room_id}"

                taken = rooms.get(room_name)
                if taken == room_key:
                    continue
                if taken is not None and taken.split("/", 1)[0] == p2map_id:
                    # Why: docs/development/room-commands.md#two-rooms-with-one-name-stay-two-rooms
                    room_name = f"{room_name} ({room.room_id})"
                    if rooms.setdefault(room_name, room_key) != room_key:
                        same_name[room_key] = room_name
                    if is_current:
                        from_current.add(room_name)
                    continue

                if taken is not None:
                    if is_current and room_name not in from_current:
                        _LOGGER.warning(
                            "roomba_plus: room name %r exists on more than one map "
                            "for %s -- using the one on the map the robot is "
                            "currently on. Rename one of them in the iRobot app to "
                            "target them separately.",
                            room_name, self._data.blid,
                        )
                        same_name[taken] = room_name
                        rooms[room_name] = room_key
                        from_current.add(room_name)
                    else:
                        _LOGGER.warning(
                            "roomba_plus: room name %r exists on more than one map "
                            "for %s -- keeping the first match. Rename one of them "
                            "in the iRobot app to target them separately.",
                            room_name, self._data.blid,
                        )
                        same_name[room_key] = room_name
                    continue

                rooms[room_name] = room_key
                if is_current:
                    from_current.add(room_name)

        self._zone_region_ids = zone_ids

        # For when the next reading finds nothing: a slightly old list is better than
        # "unknown room".
        if rooms:
            self._last_known_rooms = dict(rooms)
            self._same_name_rooms = same_name
        elif self._last_known_rooms:
            _LOGGER.debug(
                "roomba_plus: no rooms resolved for %s; using the %d from "
                "the last successful lookup",
                self._data.blid, len(self._last_known_rooms),
            )
            return dict(self._last_known_rooms)

        # The names already known do not say which map they are from, so they serve
        # only where there is one.
        if not rooms:
            # How many maps there are, not how many are offered.
            _map_count = len(await self._all_map_ids())
            if _map_count == 1:
                only_map = seen_map_ids[0]
                _names = prime_names_on_map(
                    loaded_data(self._config_entry), only_map
                )
                # These names do not say what is a zone; the config entry does.
                _known_zones = {
                    str(z)
                    for z in (
                        getattr(self._config_entry, "options", None) or {}
                    ).get("discovered_zone_ids", ())
                } | {str(z) for z in zone_ids}

                rooms = {}
                for region_id, name in _names.items():
                    if not (region_id and name):
                        continue
                    label = str(name)
                    if label in rooms:  # two rooms of one name (#321)
                        label = f"{label} ({region_id})"
                    rooms[label] = (
                        f"{only_map}/{ZID_PREFIX}{region_id}"
                        if str(region_id) in _known_zones
                        else f"{only_map}/{region_id}"
                    )
                if rooms:
                    _LOGGER.debug(
                        "roomba_plus: map metadata gave no rooms for %s; "
                        "using the %d cached room names instead",
                        self._data.blid, len(rooms),
                    )

        return rooms

    _SEGMENT_PREFIX = "rid_"

    #: Region id to map, from the last reading of the names. Class defaults for a
    #: backend that has not read any; never written to.
    _region_map_ids: dict[str, str] = {}

    #: Map to region id to name, from the same reading.
    _names_by_map: dict[str, dict[str, str]] = {}

    #: Id to name of the rooms available_rooms() cannot list by name.
    #: Why: docs/development/room-commands.md#two-rooms-with-one-name-stay-two-rooms
    _same_name_rooms: dict[str, str] = {}

    async def _named_regions_across_maps(self) -> dict[str, str]:
        """Region id to name for the rooms and zones of every map, from the document of
        each map's version. A map that cannot be read is left out.

        Why: docs/development/room-commands.md#a-prime-map-lists-its-regions-in-two-places
        """
        robot = self._robot
        if robot is None:
            return {}

        names: dict[str, str] = {}
        # New dicts: the class defaults are shared by all robots.
        self._region_map_ids = {}
        self._names_by_map = {}
        for p2map_id in await self._all_map_ids():
            try:
                map_data = await self._map_metadata(p2map_id)
            except Exception:  # noqa: BLE001
                robot_logger(_LOGGER, self._config_entry).debug(
                    "Zone names: one map unreadable, its zones stay unnamed",
                    exc_info=True,
                )
                continue
            if map_data is None:
                continue
            version = (
                getattr(map_data, "active_p2mapv_id", None)
                or getattr(map_data, "user_p2mapv_id", None)
                or getattr(map_data, "p2mapv_id", None)
            )
            if not version:
                _LOGGER.warning(
                    "roomba_plus: map %s for %s carries no version id, so its "
                    "region names cannot be read -- any ZONES on that map will "
                    "have no map assignment and cannot be cleaned by name",
                    p2map_id, self._data.blid,
                )
                continue
            try:
                found = await self._version_regions(p2map_id, version)
            except Exception:  # noqa: BLE001
                # A warning, since the list looks complete without these zones.
                _LOGGER.warning(
                    "roomba_plus: could not read region names from map %s "
                    "(version %s) for %s -- any zones on that map are "
                    "missing from the room/zone list until this succeeds",
                    p2map_id, version, self._data.blid, exc_info=True,
                )
                continue
            for region_id, region_name in (found or {}).items():
                if region_id and region_name:
                    self._names_by_map.setdefault(p2map_id, {})[
                        str(region_id)
                    ] = str(region_name)
                    names.setdefault(str(region_id), str(region_name))
                    self._region_map_ids.setdefault(str(region_id), p2map_id)
        return names

    async def _map_metadata(self, p2map_id: str) -> Any:
        """The map's document, fetched once per listing."""
        if p2map_id not in self._map_meta_cache:
            self._map_meta_cache[p2map_id] = await prime_rest(self._data).get_map_metadata(p2map_id)
        return self._map_meta_cache[p2map_id]

    async def _version_regions(self, p2map_id: str, version: str) -> dict[str, str]:
        """Region id to name of one map version; PrimeRest keeps the document."""
        return dict(await prime_rest(self._data).get_map_region_names(p2map_id, version) or {})

    async def _version_region_ids(self, p2map_id: str, version: str) -> set[str]:
        """Every region id of one map version, named or not."""
        found = await prime_rest(self._data).get_map_region_ids(p2map_id, version)
        return {str(rid) for rid in found or []}

    async def _current_rooms(self, p2map_id: str, map_data: Any) -> list[Any]:
        """`rooms_metadata` without the rooms the map's version does not have; zones
        stay. Unchanged where the version cannot be read.

        Why: docs/development/room-commands.md#a-prime-map-lists-its-regions-in-two-places
        """
        entries = list(getattr(map_data, "rooms_metadata", None) or [])
        version = (
            getattr(map_data, "active_p2mapv_id", None)
            or getattr(map_data, "user_p2mapv_id", None)
            or getattr(map_data, "p2mapv_id", None)
        )
        if not entries or not isinstance(version, str) or not version:
            return entries
        try:
            current = await self._version_region_ids(p2map_id, version)
        except Exception:  # noqa: BLE001 -- the metadata alone, as before
            _LOGGER.debug(
                "roomba_plus: could not read the regions of map %s", p2map_id,
                exc_info=True,
            )
            return entries
        if not current:
            return entries
        return [
            e for e in entries
            if _is_zone_entry(e) or str(getattr(e, "room_id", "")) in current
        ]

    async def map_names(self) -> dict[str, str]:
        """Map id to name for every map of the account."""
        rest = prime_rest(self._data)
        if rest is None:
            return {}
        try:
            versions = await rest.get_active_map_versions()
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not read map names for %s",
                self._data.blid, exc_info=True,
            )
            return {}
        names: dict[str, str] = {}
        for entry in versions or []:
            if not isinstance(entry, dict):
                continue
            map_id = entry.get("p2map_id")
            if map_id:
                names[str(map_id)] = str(entry.get("name") or map_id)
        return names

    async def get_segments(self) -> list[Any]:
        """Rooms as `rid_<map>/<id>` and zones as `zid_<map>/<id>`."""
        # Home Assistant has Segment from 2026.3 on; the zone select and
        # `clean_room` read this list on every version.
        Segment: Any  # noqa: N806
        try:
            from homeassistant.components import vacuum as vacuum_platform  # noqa: PLC0415

            Segment = vacuum_platform.Segment  # noqa: N806
        except AttributeError:
            Segment = _SegmentId  # noqa: N806

        # Both readings below share one fetch per map; a map changed in the app shows
        # up at the next listing.
        self._map_meta_cache = {}
        rooms = await self.available_rooms()
        segments = [
            Segment(id=f"{self._SEGMENT_PREFIX}{room_id}", name=name, group="Room")
            for name, room_id in sorted([
                *rooms.items(),
                *((name, room_id) for room_id, name in self._same_name_rooms.items()),
            ])
        ]

        # Zones too, wherever they are named.
        known = {seg.id for seg in segments}
        entry = self._config_entry

        # By map and id, since ids repeat across maps. The names without a map come
        # last; without one a zone cannot be cleaned on a robot with two.
        flat = await self._named_regions_across_maps()
        runtime = loaded_data(entry)
        learned = prime_names_by_map(runtime)
        regions: dict[tuple[str | None, str], str] = {}
        for by_map in (self._names_by_map, learned):
            for map_id, found in by_map.items():
                for rid, name in found.items():
                    regions[(map_id, rid)] = name
        several = len({map_id for map_id, _rid in regions}) > 1
        cached = runtime.prime_room_names if runtime is not None else None
        owners = runtime.prime_room_map_ids if runtime is not None else None
        owners = owners if isinstance(owners, dict) else {}
        for names in (flat, cached if isinstance(cached, dict) else {}):
            for rid, name in names.items():
                key = (owners.get(rid) or self._region_map_ids.get(str(rid)), str(rid))
                if not several or key not in regions:
                    regions[key] = name
        room_ids = {*rooms.values(), *self._same_name_rooms}
        bare_room_ids = {str(room_id).rsplit("/", 1)[-1] for room_id in room_ids}

        def _is_room(map_id: str | None, rid: str) -> bool:
            """Listed above already, as a room or a zone; by the bare id where no map is
            known.
            """
            if map_id is None or not several:
                return rid in bare_room_ids
            return f"{map_id}/{rid}" in room_ids

        # Where the maps cannot be read, every zone is offered.
        _offerable_maps: list[str] | None = None
        with contextlib.suppress(Exception):
            _offerable_maps = await _maps_to_offer(
                self, await self._all_map_ids()
            )
        for (_zone_map, region_id), region_name in sorted(
            regions.items(), key=lambda item: str(item[1]).casefold()
        ):
            if not region_name or _is_room(_zone_map, region_id):
                continue
            if (
                _offerable_maps is not None
                and _zone_map
                and _zone_map not in _offerable_maps
            ):
                continue
            # Why: docs/development/room-commands.md#an-id-carries-its-map-and-its-type
            seg_id = (
                f"{ZID_PREFIX}{_zone_map}/{region_id}"
                if _zone_map
                else f"{ZID_PREFIX}{region_id}"
            )
            if seg_id in known:
                continue
            segments.append(
                Segment(id=seg_id, name=str(region_name), group="Zone")
            )
        return segments

    @classmethod
    def _room_id_for_segment(cls, seg_id: str) -> str | None:
        """The id clean_rooms() takes for a segment, or None if it is not ours:
        `rid_<map>/<id>` to `<map>/<id>`, `zid_<map>/<id>` to `<map>/zid_<id>`.
        """
        if seg_id.startswith(cls._SEGMENT_PREFIX):
            return seg_id[len(cls._SEGMENT_PREFIX):]
        if not seg_id.startswith(ZID_PREFIX):
            return None
        rest = seg_id[len(ZID_PREFIX):]
        if "/" not in rest:
            return seg_id
        p2map, region = rest.split("/", 1)
        return f"{p2map}/{ZID_PREFIX}{region}"

    async def zones_by_name(self) -> dict[str, str]:
        """The zones, and the rooms whose name another map's room has, by their
        id.
        """
        zones: dict[str, str] = {}
        segments = await self.get_segments()
        zones.update({room_id: room_id for room_id in self._same_name_rooms})
        for seg in segments:
            if getattr(seg, "group", "") != "Zone":
                continue
            room_id = self._room_id_for_segment(str(seg.id))
            if room_id is not None:
                zones.setdefault(str(seg.name), room_id)
        return zones

    async def clean_segments(self, segment_ids: list[str]) -> None:
        """Clean these segments."""
        room_ids = [
            room_id
            for room_id in map(self._room_id_for_segment, segment_ids)
            if room_id is not None
        ]
        if not room_ids:
            # A stale mapping, or another robot's segments: cleaning nothing must not
            # look like success.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_valid_segments",
            )
        await self.clean_rooms(room_ids)

    async def clean_rooms(
        self,
        room_ids: list[str],
        *,
        ordered: bool = True,
        two_pass: list[bool | None] | None = None,
        suction_level: list[int | None] | None = None,
        operating_mode: list[int | None] | None = None,
        smart_scrub: list[bool | None] | None = None,
        pad_wetness: list[int | None] | None = None,
        gentle: list[bool | None] | None = None,
        build_only: bool = False,
    ) -> dict[str, Any] | None:
        if build_only:
            # Prime schedules are built in prime_schedule_services.py.
            return None

        self._raise_if_map_updating()

        # Why: docs/development/room-commands.md#one-command-goes-to-one-map
        qualified = [r for r in room_ids if "/" in r]
        if qualified:
            maps = {r.split("/", 1)[0] for r in qualified}
            if len(maps) > 1:
                raise HomeAssistantError(
                    "Those rooms are on different maps. A single cleaning command "
                    "can only target one map, so please clean them separately.", translation_domain=DOMAIN, translation_key="rooms_on_different_maps"
                )
            p2map_id: str | None = maps.pop()

            # Why: docs/development/room-commands.md#the-wrong-floor-is-a-warning-not-a-refusal
            try:
                _on_map, _is_live = await self.where_the_robot_is()
            except Exception:  # noqa: BLE001
                _on_map, _is_live = None, False
            if _on_map and p2map_id and _on_map != p2map_id:
                _LOGGER.warning(
                    "roomba_plus: cleaning a room on map %s while %s %s map "
                    "%s. Sending anyway -- if somebody carried the robot to "
                    "that floor this is exactly right -- but if not, it will "
                    "search, fail to place itself and stop with a navigation "
                    "error a few minutes from now",
                    p2map_id,
                    self._data.blid,
                    "reports being on" if _is_live else "was last seen on",
                    _on_map,
                )
            room_ids = [r.split("/", 1)[1] for r in qualified]
            self._raise_if_map_updating()
            # For mypy: a branch below clears it.
            assert p2map_id is not None  # noqa: S101
            await self._send_region_command(
                p2map_id, room_ids, ordered=ordered,
                two_pass=two_pass, suction_level=suction_level,
                operating_mode=operating_mode, smart_scrub=smart_scrub,
                pad_wetness=pad_wetness,
            )
            return None

        p2map_id = await self._current_map_id()

        # The map all the ids are on.
        if not p2map_id:
            region_to_map = await self._region_to_map()

            def _bare(rid: str) -> str:
                return rid[len(ZID_PREFIX):] if rid.startswith(ZID_PREFIX) else rid

            wanted = {
                region_to_map[_bare(r)]
                for r in room_ids
                if region_to_map.get(_bare(r))
            }
            if len(wanted) == 1:
                p2map_id = wanted.pop()

        # A map that is not in the robot's own list: its rooms are not the ones the
        # ids came from.
        if p2map_id and p2map_id not in await self._all_map_ids():
            _LOGGER.warning(
                "roomba_plus: robot %s reports being on map %s, which is not in its "
                "own map list -- ignoring it and falling back",
                self._data.blid, p2map_id,
            )
            p2map_id = None

        if not p2map_id:
            map_ids = await self._all_map_ids()
            if len(map_ids) == 1:
                p2map_id = map_ids[0]
            elif len(map_ids) > 1:
                raise HomeAssistantError(
                    f"This robot has {len(map_ids)} maps and is not currently "
                    "reporting which one it is on, so there is no way to tell which "
                    "floor's rooms you mean. Start the robot from the iRobot app "
                    "first, or wait until it has relocalised.", translation_domain=DOMAIN, translation_key="current_map_unknown", translation_placeholders={"count": str(len(map_ids))}
                )
            else:
                raise HomeAssistantError(
                    "This robot has no saved maps yet, so it cannot clean a named "
                    "room. Let it finish a full mapping run first.", translation_domain=DOMAIN, translation_key="no_saved_maps"
                )

        await self._send_region_command(
            p2map_id, room_ids, ordered=ordered,
            two_pass=two_pass, suction_level=suction_level,
            operating_mode=operating_mode, smart_scrub=smart_scrub,
            pad_wetness=pad_wetness,
        )
        return None

    def _checked_pad_wetness(
        self, modes: list[int | None], pad_wetness: list[int | None] | None
    ) -> str | None:
        """The name of the wetness field for this start, or None without a wetness.
        Raises where the robot cannot do what was asked.

        Why: docs/development/room-commands.md#what-cannot-work-is-refused-not-dropped
        """
        given = [(i, w) for i, w in enumerate(pad_wetness or []) if w is not None]
        if not given:
            return None
        entry = self._config_entry or SimpleNamespace(runtime_data=self._data)
        levels = capabilities.pad_wetness_levels(entry)
        if levels is None:
            # Not reported yet is not "none".
            raise ServiceValidationError(
                "The robot has not reported its pad wetness levels yet",
                translation_domain=DOMAIN, translation_key="pad_wetness_not_known",
            )
        if not levels:
            raise ServiceValidationError(
                "This robot offers no pad wetness choice",
                translation_domain=DOMAIN, translation_key="pad_wetness_not_offered",
            )
        for _index, level in given:
            if not 1 <= level <= levels:
                raise ServiceValidationError(
                    f"Pad wetness {level} is outside 1 to {levels}",
                    translation_domain=DOMAIN, translation_key="pad_wetness_out_of_range",
                    translation_placeholders={"level": str(level), "max": str(levels)},
                )
        # A room that only vacuums goes without; if none mops, refuse.
        if all(per_region(modes, index) == VACUUM_ONLY_MODE for index, _level in given):
            raise ServiceValidationError(
                "Pad wetness needs a cleaning mode that mops",
                translation_domain=DOMAIN, translation_key="pad_wetness_vacuum_only",
            )
        return capabilities.pad_wetness_key(entry)

    async def _send_region_command(
        self,
        p2map_id: str,
        room_ids: list[str],
        *,
        ordered: bool,
        two_pass: list[bool | None] | None,
        suction_level: list[int | None] | None,
        operating_mode: list[int | None] | None = None,
        smart_scrub: list[bool | None] | None = None,
        pad_wetness: list[int | None] | None = None,
    ) -> None:
        """Build and send the command for one map.

        Why: docs/development/room-commands.md#the-callers-choice-wins-then-the-select-then-the-robots-own
        """

        modes = region_modes(
            len(room_ids), operating_mode, _selected_cleaning_mode(self._config_entry)
        )
        raise_if_prime_start_blocked(
            self._data, list(modes),
            robot_name=getattr(self._config_entry, "title", None),
        )
        pick = prime_suction_pick_level(self._config_entry)
        # One level for every room is the start's own too, as the select's is.
        given = list(suction_level or [])
        top_pick = (
            given[0]
            if len(given) == len(room_ids) and given[0] is not None
            and all(level == given[0] for level in given)
            else pick
        )
        suction_level = region_suction(len(room_ids), suction_level, modes, pick)
        wetness_key = self._checked_pad_wetness(modes, pad_wetness)
        # Only the caller's is refused when it cannot be sent, not the select's.
        entry = self._config_entry or SimpleNamespace(runtime_data=self._data)
        pad_wetness = region_wetness(
            len(room_ids), pad_wetness if wetness_key is not None else None,
            modes, prime_wetness_pick_level(entry),
        )
        if pad_wetness is not None and wetness_key is None:
            wetness_key = capabilities.pad_wetness_key(entry)
        command = prime_region_start(
            room_ids,
            blid=self._data.blid,
            p2map_id=p2map_id,
            ordered=ordered,
            operating_mode=modes,
            two_pass=two_pass,
            suction_level=suction_level,
            smart_scrub=smart_scrub,
            top_suction_level=top_suction(modes, top_pick),
            pad_wetness=pad_wetness,
            wetness_key=wetness_key,
        )
        # For diagnostics: `lastCommand` shows only what arrived.
        _ok = await self._robot.send_routine_command_via_cmd_topic(command)
        record_command(
            self._config_entry, "start (regions)",
            {"map_id": p2map_id, "region_ids": room_ids}, ok=bool(_ok),
        )
        if _ok is False:
            robot_logger(_LOGGER, self._config_entry).warning(
                "Roomba+: region command publication was not confirmed; "
                "delivery to the robot is unknown",
            )
            # Before a plan is recorded.
            raise HomeAssistantError(
                "Publication of the region command was not confirmed. "
                "Delivery is unknown; check the robot's state before retrying.",
                translation_domain=DOMAIN,
                translation_key="command_not_delivered",
                translation_placeholders={"command": "start (regions)"},
            )

        # The robot reports bare ids.
        self._note_mission_plan(
            p2map_id,
            [
                rid[len(ZID_PREFIX):] if rid.startswith(ZID_PREFIX) else rid
                for rid in room_ids
            ],
        )

    def _note_mission_plan(self, p2map_id: str, room_ids: list[str]) -> None:
        """Tell the mission timer which rooms come, and how long they took before.

        A mission started elsewhere gets its plan from the robot's last command
        (PrimeCoordinator._plan_new_mission).
        """
        try:
            store = self._data.mission_timer_store
            hass = self._data.hass_ref or self._hass
            entry_id = getattr(self._config_entry, "entry_id", None)
            if store is None or hass is None or not entry_id:
                return
            from .prime_mission_sync import prime_mission_plan  # noqa: PLC0415

            names, total, per_room = prime_mission_plan(
                self._data, list(room_ids), p2map_id
            )
            store.set_mission_plan(
                f"{p2map_id}:{'+'.join(room_ids)}",
                names,
                total,
                hass,
                entry_id,
                room_estimates_sec=per_room,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not record the mission plan", exc_info=True
            )


class ClassicRoomCleaning(RoomCleaningBackend):
    """The rooms of a Classic robot with a Smart Map."""

    def __init__(
        self, data: RoombaData, config_entry: RoombaConfigEntry, hass: Any = None
    ) -> None:
        self._data = data
        self._config_entry = config_entry
        self._hass = hass
        self._pmap_by_region: dict[str, str] = {}
        #: Bare region id to type ("rid" or "zid"), for ids that carry none.
        #: Why: docs/development/room-commands.md#a-zone-goes-out-as-a-zone
        self._type_by_region: dict[str, str] = {}
        #: Id to name of other maps' rooms whose name is taken.
        self._same_name_rooms: dict[str, str] = {}

        #: For mypy: the factory gives only an entry with a local robot this
        #: backend.
        if data.roomba is None:  # pragma: no cover - Prime gets the other backend
            raise RuntimeError(
                "ClassicRoomCleaning built for an entry with no local "
                "robot -- a CLOUD_ONLY entry should have PrimeRoomCleaning"
            )
        self._roomba = data.roomba

    @property
    def _cloud(self) -> IrobotCloudCoordinator:
        """The cloud coordinator; raises without one. Room ids come from the account's
        maps, so cleaning needs it; listing and names must not read it here.
        """
        cloud = self._data.cloud_coordinator
        if cloud is None:
            raise ServiceValidationError(
                "room targeting needs cloud credentials on this robot",
                translation_domain=DOMAIN,
                translation_key="cloud_required",
            )
        return cloud

    def _raise_if_map_updating(self) -> None:
        """Why: docs/development/room-commands.md#a-robot-that-works-on-its-map-takes-no-rooms"""
        state = self._data.roomba_reported_state()
        not_ready = (state.get("cleanMissionStatus") or {}).get("notReady", 0)
        if not isinstance(not_ready, int):
            return
        if not_ready in NOT_READY_MAP_WORK:
            raise ServiceValidationError(
                "The robot is currently updating its Smart Map. Wait for the update "
                "to complete (readiness sensor shows 'Ready'), then try again.",
                translation_domain=DOMAIN,
                translation_key="map_updating",
            )

    async def where_the_robot_is(self) -> tuple[str | None, bool]:
        """The map of the robot's last command: it went back to the dock there. Never
        live, since a Classic robot does not say where it is.

        Why: docs/development/room-commands.md#only-the-map-the-robot-is-on-is-offered
        """
        with contextlib.suppress(Exception):
            state = self._data.roomba_reported_state() or {}
            pmap_id = (state.get("lastCommand") or {}).get("pmap_id")
            if pmap_id:
                return str(pmap_id), False
        return None, False

    async def map_names(self) -> dict[str, str]:
        """Map id to name; without a name the id."""
        # No cloud means no names here, not an error.
        try:
            cloud = self._cloud
        except Exception:  # noqa: BLE001
            return {}
        if cloud is None or not cloud.data:
            return {}
        names: dict[str, str] = {}
        for pmap in cloud.data.get("pmaps", []) or []:
            if not isinstance(pmap, dict):
                continue
            details = pmap.get("active_pmapv_details") or {}
            header = details.get("map_header") or {}
            pmap_id = (details.get("active_pmapv") or {}).get("pmap_id")
            if pmap_id:
                names[str(pmap_id)] = str(header.get("name") or pmap_id)
        return names

    async def available_rooms(self) -> dict[str, str]:
        coordinator = self._data.cloud_coordinator
        # Also notes each region's map, which clean_rooms() needs. Works without an
        # account, from the names stored.
        self._pmap_by_region = {}
        self._type_by_region = {}
        rooms: dict[str, str] = {}
        active = self._data.cloud_coordinator.active_pmap_id if self._data.cloud_coordinator is not None else None
        self.bare_map = str(active) if active else None

        zone_data: dict[str, Any] = self._config_entry.options.get(CONF_SMART_ZONE_DATA, {})
        entries: list[tuple[str, str, str]] = []
        coordinator = self._data.cloud_coordinator
        # Why: docs/development/room-commands.md#the-name-shown-is-the-name-understood
        if coordinator is not None and coordinator.data is not None:
            aliased = set(map(str, self._config_entry.options.get(CONF_SMART_ZONE_ALIASES) or {}))
            shown = classic_region_names(
                coordinator.regions or [], coordinator.zones or [],
                self._config_entry.options,
            )
            for rid, name, kind in sorted(shown, key=lambda item: item[0] in aliased):
                entries.append((
                    f"{ZID_PREFIX}{rid}" if kind == "zid" else rid, name,
                    str(coordinator.active_pmap_id or ""),
                ))
        typed = coordinator.region_names_by_type if coordinator is not None else None

        def _others(pmap_id: str, names: dict[str, str]) -> list[tuple[str, str]]:
            """(id, name) of another map's rooms, then its zones."""
            kinds = typed.get(pmap_id) if isinstance(typed, dict) else None
            if not kinds:
                return [(f"{pmap_id}/{rid}", name) for rid, name in names.items()]
            return [
                (f"{pmap_id}/{prefix}{rid}", name)
                for kind, prefix in (("rid", ""), ("zid", ZID_PREFIX))
                for rid, name in (kinds.get(kind) or {}).items()
            ]

        def _on_map(pmap_id: str, rid: str) -> str:
            """`<map>/<id>`, a zone as a zone."""
            kinds = (typed.get(pmap_id) if isinstance(typed, dict) else None) or {}
            zone = rid in kinds.get("zid", {}) and rid not in kinds.get("rid", {})
            return f"{pmap_id}/{ZID_PREFIX if zone else ''}{rid}"

        # A name stored for another map carries that map.
        entries += [
            (
                _on_map(str(meta["pmap_id"]), str(rid))
                if active and meta.get("pmap_id") and str(meta["pmap_id"]) != str(active)
                else str(rid),
                meta["name"], str(meta.get("pmap_id") or ""),
            )
            for rid, meta in zone_data.items()
            if meta.get("name")
        ]

        if coordinator is not None and coordinator.data is not None:
            for source, region_type in (
                (coordinator.regions or [], "rid"),
                (coordinator.zones or [], "zid"),
            ):
                for item in source:
                    if not (item.get("id") and item.get("name")):
                        continue
                    # Why: docs/development/room-commands.md#an-id-carries-its-map-and-its-type
                    rid = str(item["id"])
                    entries.append(
                        (
                            f"{ZID_PREFIX}{rid}" if region_type == "zid" else rid,
                            item["name"],
                            str(item.get("pmap_id") or ""),
                        )
                    )
                    # For callers with a bare id; a room comes before a zone.
                    self._type_by_region.setdefault(rid, region_type)

            # The other maps last, so that the active one keeps its names.
            # Why: docs/development/room-commands.md#only-the-map-the-robot-is-on-is-offered
            _offerable = await _maps_to_offer(
                self, list((coordinator.regions_by_pmap or {}))
            )
            for pmap_id, names in (coordinator.regions_by_pmap or {}).items():
                if pmap_id == coordinator.active_pmap_id:
                    continue
                if pmap_id not in _offerable:
                    continue
                entries += [
                    (rid, name, str(pmap_id))
                    for rid, name in _others(str(pmap_id), names)
                    if rid and name
                ]

        #: Bare id to the id listed for it: a name given for the bare one takes it.
        handed_out: dict[str, str] = {}
        self._same_name_rooms = {}
        for rid, name, pmap_id in entries:
            qualified = "/" in rid
            unqualified = rid.split("/", 1)[1] if qualified else rid
            bare = (
                unqualified[len(ZID_PREFIX):]
                if unqualified.startswith(ZID_PREFIX) else unqualified
            )
            handed_out.setdefault(bare, rid)
            if name in rooms:
                # The same region, now known to be a zone. Not a room of another map, whose
                # id differs from its bare one too.
                if rid != bare and not qualified and rooms[name] == bare:
                    rooms[name] = rid
                elif qualified and rooms[name] != rid:
                    self._same_name_rooms[rid] = name
                continue
            rooms[name] = rid
            # The first map wins, as the first name does.
            self._pmap_by_region.setdefault(bare, pmap_id)

        # Names given in Roomba+, beside the account's. One that another room has
        # stays with that room.
        aliases = self._config_entry.options.get(CONF_SMART_ZONE_ALIASES) or {}
        if isinstance(aliases, dict):
            for alias_rid, alias in aliases.items():
                rid = str(alias_rid)
                name = str(alias or "").strip()
                if not name or rid not in self._pmap_by_region:
                    continue
                # Stored for the bare id, which names the room where a zone has it too.
                owner = rooms.get(name)
                if owner is None:
                    rooms[name] = handed_out.get(rid, rid)
                elif owner not in (rid, handed_out.get(rid, rid)):
                    robot_logger(_LOGGER, self._config_entry).warning(
                        "clean_room: the name '%s' given to region %s under "
                        "Zone management already belongs to region %s; "
                        "it keeps resolving to region %s",
                        name, rid, owner, owner,
                    )
        return rooms

    async def zones_by_name(self) -> dict[str, str]:
        """The other maps' rooms whose name is taken, by their id; zones are among the
        rooms.
        """
        return {room_id: room_id for room_id in self._same_name_rooms}

    async def clean_rooms(
        self,
        room_ids: list[str],
        *,
        ordered: bool = True,
        two_pass: list[bool | None] | None = None,
        suction_level: list[int | None] | None = None,
        operating_mode: list[int | None] | None = None,
        smart_scrub: list[bool | None] | None = None,
        pad_wetness: list[int | None] | None = None,
        gentle: list[bool | None] | None = None,
        build_only: bool = False,
    ) -> dict[str, Any] | None:
        """Send the robot to these rooms, or return the command with `build_only`.

        Suction has no field on Classic and is left out.
        Why: docs/development/room-commands.md#one-command-goes-to-one-map
        """
        # Per position, not per id: room 5 and zone 5 are two regions.
        # Why: docs/development/room-commands.md#an-id-carries-its-map-and-its-type
        bare_ids: list[str] = []
        types: list[str | None] = []
        maps: list[str | None] = []
        for rid in room_ids:
            on_map: str | None = None
            if "/" in rid:
                on_map, rid = rid.split("/", 1)
            if rid.startswith(ZID_PREFIX):
                rid = rid[len(ZID_PREFIX):]
                types.append("zid")
            else:
                types.append("rid" if on_map else None)
            maps.append(on_map or None)
            bare_ids.append(rid)
        room_ids = bare_ids

        if not self._pmap_by_region:
            # clean_zone comes here without having read the list.
            await self.available_rooms()
        if not self._pmap_by_region:
            raise HomeAssistantError(
                "Room list has not been read yet, so the map each room belongs to "
                "is unknown.", translation_domain=DOMAIN, translation_key="room_list_not_read"
            )

        self._raise_if_map_updating()

        state = self._data.roomba_reported_state()
        wanted = [
            on_map or self._pmap_by_region.get(rid) or ""
            for rid, on_map in zip(room_ids, maps, strict=True)
        ]
        if len({m for m in wanted if m}) > 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="rooms_different_floors",
                translation_placeholders={
                    "pmap_ids": ", ".join(sorted({m for m in wanted if m}))
                },
            )
        pmap_id = next((m for m in wanted if m), "")
        # Without a map the robot may clean the whole house.
        if not pmap_id:
            raise ServiceValidationError(
                "The map these rooms belong to is not known yet, so a "
                "room-targeted clean cannot be sent. Sending it anyway would "
                "start a whole-house clean instead. Wait for the map to load, "
                "or start the robot without naming rooms.", translation_domain=DOMAIN, translation_key="room_map_unknown"
            )
        # Why: docs/development/room-commands.md#the-wrong-floor-is-a-warning-not-a-refusal
        with contextlib.suppress(Exception):
            _on_map, _is_live = await self.where_the_robot_is()
            if not build_only and _on_map and pmap_id and _on_map != pmap_id:
                _LOGGER.warning(
                    "roomba_plus: cleaning map %s, but %s was last sent to "
                    "map %s and should be standing there. Sending anyway -- "
                    "if the robot was carried to the other floor this is "
                    "right, otherwise expect it to refuse with a "
                    "localisation error and stay on the dock.",
                    pmap_id, self._data.blid, _on_map,
                )

        # Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
        user_pmapv_id: str = (
            resolve_user_pmapv_id(
                state,
                self._data.cloud_coordinator.data
                if self._data.has_cloud and self._data.cloud_coordinator is not None
                else None,
                pmap_id,
            )
            or ""
        )
        def _region_type(index: int, rid: str) -> str:
            """The type the id carries, else the one noted for it."""
            return types[index] or self._type_by_region.get(rid, "rid")

        params = classic_region_start(
            [(rid, _region_type(i, rid)) for i, rid in enumerate(room_ids)],
            pmap_id=pmap_id,
            version=user_pmapv_id,
            ordered=ordered,
            robot_two_pass=bool(state.get("twoPass", False)),
            robot_no_auto_passes=bool(state.get("noAutoPasses", False)),
            selected_mode=_selected_cleaning_mode(self._config_entry),
            operating_mode=operating_mode,
            two_pass=two_pass,
            smart_scrub=smart_scrub,
            pad_wetness=pad_wetness,
            gentle=gentle,
        )
        if build_only:
            return params
        user_pmapv_id = params.get("user_pmapv_id", "")
        _LOGGER.info(
            "clean_room: %s → regions=%s pmap=%s pmapv=%s",
            self._data.blid, room_ids, pmap_id[:12],
            user_pmapv_id[:12] if user_pmapv_id else "none",
        )
        # For diagnostics. Nothing tells whether it arrived.
        await self._roomba.send_command("start", params)
        record_command(
            self._config_entry, "start (regions)",
            params,
        )
        return None



    def _maps_of_saved_zone_data(self) -> list[str]:
        """The maps the names stored in Roomba+ belong to."""
        saved = self._config_entry.options.get(CONF_SMART_ZONE_DATA) or {}
        return list(dict.fromkeys(
            str(meta["pmap_id"]) for meta in saved.values()
            if isinstance(meta, dict) and meta.get("pmap_id")
        ))

    def _segments_from_saved_zone_data(self) -> list[Any]:
        """Segments from the names stored in Roomba+, where a map is stored too."""
        try:
            from homeassistant.components.vacuum import Segment  # noqa: PLC0415
        except ImportError:
            return []

        saved: dict[str, Any] = self._config_entry.options.get(
            CONF_SMART_ZONE_DATA, {}
        ) or {}
        out: list[Any] = []
        for rid, meta in saved.items():
            if not isinstance(meta, dict):
                continue
            name = meta.get("name")
            pmap_id = meta.get("pmap_id")
            if not name or not pmap_id:
                continue
            out.append(Segment(id=f"{pmap_id}_{rid}", name=str(name)))
        if out:
            _LOGGER.debug(
                "async_get_segments: cloud unavailable -- offering %d "
                "room(s) from saved zone data instead of nothing",
                len(out),
            )
        return out

    async def get_segments(self) -> list[Any]:
        """Rooms of the maps offered and the active map's zones, as `<map>_<id>` and
        `<map>_zid_<id>`.
        """
        # Home Assistant has Segment from 2026.3 on.
        try:
            from homeassistant.components.vacuum import Segment  # noqa: PLC0415
        except ImportError:
            return []


        if not self._data.has_cloud or self._data.cloud_coordinator is None:
            return self._segments_from_saved_zone_data()
        active_pmap_id = self._cloud.active_pmap_id
        if not active_pmap_id:
            _LOGGER.debug(
                "async_get_segments: active_pmap_id not yet available — returning empty"
            )
            return []
        floor_label = (
            self._config_entry.options.get(CONF_FLOOR) or None
            if self._config_entry else None
        )
        # The active map first: its names win.
        _by_type = self._cloud.region_names_by_type
        by_map: dict[str, Any] = dict(_by_type) if isinstance(_by_type, dict) else {}
        # Where the maps cannot be read, all are offered.
        _offerable_maps: list[str] | None = None
        with contextlib.suppress(Exception):
            _offerable_maps = await _maps_to_offer(self, list(by_map))

        maps = [
            pmap_id
            for pmap_id in [active_pmap_id, *(m for m in by_map if m != active_pmap_id)]
            if _offerable_maps is None or pmap_id in _offerable_maps
        ]
        segments = classic_room_segments(self._cloud, maps, floor_label, Segment)
        if not segments:
            # Without names per map, the active map's list.
            segments = [
                Segment(
                    id=f"{active_pmap_id}_{region['id']}",
                    name=region.get("name", region["id"]),
                    group=floor_label,
                )
                for region in self._cloud.regions
                if region.get("id")
            ]
        segments.extend(classic_zone_segments(self._cloud, active_pmap_id, Segment))
        return segments

    async def clean_segments(self, segment_ids: list[str]) -> None:
        """Clean these segments, all of one map.

        A saved id whose number is gone after a new mapping run is looked up by the
        name given to it.
        Why: docs/development/room-commands.md#home-assistants-areas-are-kept-working
        """
        # Without an account, the maps the names were stored for.
        cloud = self._data.cloud_coordinator
        maps = self._maps_of_saved_zone_data() if cloud is None else (
            [cloud.active_pmap_id, *(cloud.regions_by_pmap or {})]
            if cloud.active_pmap_id else []
        )
        region_ids: list[str] = []
        # Why: docs/development/room-commands.md#one-command-goes-to-one-map
        by_map: dict[str, list[str]] = {}
        for seg_id in segment_ids:
            # Compared with the known maps: a map id may contain "_".
            for candidate in maps:
                # "/" is in older mappings, saved without an account.
                if seg_id.startswith((f"{candidate}_", f"{candidate}/")):
                    by_map.setdefault(candidate, []).append(seg_id[len(candidate) + 1:])
                    break
            else:
                robot_logger(_LOGGER, self._config_entry).warning(
                    "roomba_plus: segment %s does not name a map this robot "
                    "has, and was not cleaned. Re-map that area in Home "
                    "Assistant -- a map retrain renumbers everything",
                    seg_id,
                )

        if len(by_map) > 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="rooms_different_floors",
                translation_placeholders={"pmap_ids": ", ".join(sorted(by_map))},
            )
        region_ids = next(iter(by_map.values()), [])

        if not region_ids:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_valid_segments",
            )

        # Why: docs/development/room-commands.md#the-wrong-floor-is-a-warning-not-a-refusal
        _target_map = next(iter(by_map), "")
        with contextlib.suppress(Exception):
            _on_map, _is_live = await self.where_the_robot_is()
            if _on_map and _target_map and _on_map != _target_map:
                _LOGGER.warning(
                    "roomba_plus: cleaning map %s, but %s was last sent to "
                    "map %s and should be standing there. Sending anyway -- "
                    "if the robot was carried to the other floor this is "
                    "right, otherwise expect it to refuse with a "
                    "localisation error and stay on the dock.",
                    _target_map, self._data.blid, _on_map,
                )

        _ZONE_PREFIX = ZID_PREFIX
        raw_zone_ids = [r for r in region_ids if r.startswith(_ZONE_PREFIX)]
        raw_room_ids = [r for r in region_ids if not r.startswith(_ZONE_PREFIX)]
        bare_zone_ids = [z[len(_ZONE_PREFIX):] for z in raw_zone_ids]

        # Zones keep their numbers. An id counts as known on its own map, but can be
        # looked up by name on the active one only.
        current_regions = cloud.regions if cloud is not None else []
        _segment_map = next(iter(by_map))
        _regions_on_that_map = (
            (cloud.regions_by_pmap if cloud is not None else None) or {}
        ).get(_segment_map) or {}
        current_region_ids: set[str] = {
            str(r["id"]) for r in current_regions if r.get("id")
        } | {str(rid) for rid in _regions_on_that_map}
        validated_room_ids = list(raw_room_ids)
        if current_region_ids and raw_room_ids:
            stale = [rid for rid in raw_room_ids if rid not in current_region_ids]
            if stale:
                name_to_current: dict[str, str] = {
                    r["name"].casefold(): str(r["id"])
                    for r in current_regions
                    if r.get("name") and r.get("id")
                }
                zone_labels: dict[str, str] = (
                    self._config_entry.options.get("smart_zone_labels", {})
                    if self._config_entry else {}
                )
                healed: list[str] = []
                for stale_rid in stale:
                    label = zone_labels.get(stale_rid, "")
                    current_id = name_to_current.get(label.casefold()) if label else None
                    if current_id and current_id not in raw_room_ids:
                        healed.append(current_id)
                        _LOGGER.info(
                            "async_clean_segments: auto-healed stale region %s → %s "
                            "('%s') — map retrained but room name matched current map",
                            stale_rid, current_id, label,
                        )
                    else:
                        robot_logger(_LOGGER, self._config_entry).warning(
                            "async_clean_segments: stale region %s could not be "
                            "auto-healed (label=%r, not in current map) — skipping. "
                            "Re-map vacuum segments to areas in HA to fix permanently.",
                            stale_rid, label or "<unlabeled>",
                        )
                validated_room_ids = (
                    [r for r in raw_room_ids if r in current_region_ids] + healed
                )

        if not validated_room_ids and not bare_zone_ids:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_valid_segments",
            )

        # Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
        user_pmapv_id: str | None = resolve_user_pmapv_id(
            self._data.roomba_reported_state(),
            cloud.data if cloud is not None else None, _segment_map,
        )
        if user_pmapv_id is None:
            robot_logger(_LOGGER, self._config_entry).warning(
                "async_clean_segments: user_pmapv_id not found in cloud or "
                "state.pmaps for pmap %s — sending command without version ID",
                _segment_map,
            )

        # Automatic passes, whatever the robot is set to.
        # Why: docs/development/room-commands.md#the-callers-choice-wins-then-the-select-then-the-robots-own
        params = classic_region_start(
            [(rid, "rid") for rid in validated_room_ids]
            + [(zid, "zid") for zid in bare_zone_ids],
            pmap_id=_segment_map,
            version=user_pmapv_id,
            ordered=True,
            robot_two_pass=False,
            robot_no_auto_passes=False,
            selected_mode=_selected_cleaning_mode(self._config_entry),
        )
        # For diagnostics. Nothing tells whether it arrived.
        await self._roomba.send_command("start", params)
        record_command(
            self._config_entry, "start (regions)",
            params,
        )
        if cloud is None:
            return
        # To show the new state sooner; may fail.
        try:
            await cloud.async_refresh()
            record_success("post-command cloud refresh")
        except Exception:  # noqa: BLE001
            record_failure("post-command cloud refresh")
            _LOGGER.debug("async_clean_segments: post-command cloud refresh failed (non-fatal)")

def _classic_has_room_data(data: RoombaData, config_entry: RoombaConfigEntry) -> bool:
    """Whether there are any room names, given in Roomba+ or in the account."""
    # Either holds names given in Roomba+; older entries may have only the second.
    if config_entry.options.get(CONF_SMART_ZONE_DATA):
        return True
    if config_entry.options.get(CONF_SMART_ZONE_LABELS):
        return True
    coordinator = data.cloud_coordinator
    return coordinator is not None and coordinator.data is not None


def async_get_room_cleaning_backend(
    config_entry: RoombaConfigEntry, hass: Any = None
) -> RoomCleaningBackend | None:
    """The backend for this robot, or None when it cannot clean rooms.

    `hass` only serves to record the mission plan. It cannot be read from the
    config entry, which has none.
    """
    if config_entry is None:
        # An entity may exist for a moment without one.
        return None

    data: RoombaData = config_entry.runtime_data

    if data.connection_type == ConnectionType.CLOUD_ONLY:
        return (
            PrimeRoomCleaning(data, config_entry, hass)
            if data.prime_robot is not None
            else None
        )

    if data.map_capability == MapCapability.SMART and _classic_has_room_data(
        data, config_entry
    ):
        return ClassicRoomCleaning(data, config_entry, hass)

    return None


# ── Map versions and names ───────────────────────────────────────────

#: "Smart Map localization failed": the robot noted the command and did not
#: carry it out.
_ERROR_LOCALIZATION_FAILED: int = 224


def resolve_user_pmapv_id(
    state: dict[str, Any], cloud_data: Any, pmap_id: str | None
) -> str | None:
    """The version a command for the map `pmap_id` must carry, or None to send
    none. `state` is what the robot reports.

    Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
    """
    if not pmap_id:
        return None
    favorites = cloud_data.get("favorites") if isinstance(cloud_data, dict) else None
    failed = _version_that_failed(state, pmap_id)
    stored = _app_stored_pmapv_id(state, pmap_id, favorites)
    edited = user_made_pmapv_id(cloud_data, pmap_id)
    from_schedule = stored != _app_stored_pmapv_id({}, pmap_id, favorites)
    candidates = (
        ("cloud map, newer than the schedule",
         edited if edited and stored and from_schedule and edited > stored else None),
        ("app favourite/schedule", stored),
        ("cloud map", committed_pmapv_id(cloud_data, pmap_id)),
        ("robot state", _resolve_pmapv_id(state, pmap_id, favorites=favorites)),
    )
    found = [(source, value) for source, value in candidates if value]
    if not found:
        return None
    untried = [(s, v) for s, v in found if v != failed]
    if not untried:
        _LOGGER.debug(
            "Map %s: only version %s is known, and it failed with error "
            "224; sending none", pmap_id, failed,
        )
        return None
    source, value = untried[0]
    _LOGGER.debug(
        "Map %s: version %s from %s%s", pmap_id, value, source,
        f" (passed over {failed}, which failed with error 224)"
        if failed and failed != value else "",
    )
    return value


def _version_that_failed(state: dict[str, Any], pmap_id: str) -> str | None:
    """The version in the robot's last command for this map, if that ended in
    error 224.
    """
    if (state.get("cleanMissionStatus") or {}).get("error") != _ERROR_LOCALIZATION_FAILED:
        return None
    last = state.get("lastCommand") or {}
    if last.get("pmap_id") != pmap_id or not last.get("user_pmapv_id"):
        return None
    return str(last["user_pmapv_id"])


def regions_by_pmap_for(runtime_data: RoombaData) -> dict[str, dict[str, str]] | None:
    """Map id to region id to name for every map, or None."""
    if runtime_data.has_cloud and runtime_data.cloud_coordinator is not None:
        by_pmap = runtime_data.cloud_coordinator.regions_by_pmap
        if isinstance(by_pmap, dict):
            return by_pmap
    return None


def region_maps_for(runtime_data: RoombaData) -> tuple[dict[str, str], dict[str, str] | None]:
    """(region id to name over all maps, names by the aligned map where there are
    none).
    """
    region_map: dict[str, str] = {}
    if runtime_data.has_cloud and runtime_data.cloud_coordinator is not None:
        region_map = region_names_across_maps(runtime_data.cloud_coordinator)
    # Prime robots have no cloud coordinator.
    for rid, name in prime_names_for_history(runtime_data).items():
        region_map.setdefault(rid, name)
    umf_regions: dict[str, str] | None = None
    if not region_map and runtime_data.umf_aligner and runtime_data.umf_aligner.aligned:
        umf_regions = runtime_data.umf_aligner.rid_to_name()
    return region_map, umf_regions



def refresh_command_version(
    params: dict[str, Any], state: dict[str, Any], config_entry: Any, sender: str
) -> None:
    """Give a saved command the version its map has now: a favourite, the last
    command, or a caller's own.

    Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
    """
    pmap_id = params.get("pmap_id")
    fresh = (
        resolve_user_pmapv_id(state, cloud_data_of(config_entry), pmap_id)
        if pmap_id else None
    )
    if not with_fresh_version(params, fresh):
        robot_logger(_LOGGER, config_entry).warning(
            "%s: no current version for map %s; sending the saved one, "
            "which the robot refuses if the map has changed since",
            sender, pmap_id,
        )


def cloud_data_of(entry: RoombaConfigEntry) -> Any:
    """The cloud coordinator's data for a config entry, or None."""
    runtime = loaded_data(entry)
    coordinator = runtime.cloud_coordinator if runtime is not None else None
    data = coordinator.data if coordinator is not None else None
    return data if isinstance(data, dict) else None


def _app_stored_pmapv_id(
    state: dict[str, Any], pmap_id: str, favorites: Any = None
) -> str | None:
    """The newest version of `pmap_id` in the schedules and favorites. Versions
    are written so that text order is time order.
    """
    found: list[str] = []

    def _take(cmd: Any) -> None:
        if (
            isinstance(cmd, dict)
            and cmd.get("pmap_id") == pmap_id
            and cmd.get("user_pmapv_id")
        ):
            found.append(str(cmd["user_pmapv_id"]))

    for entry in state.get("cleanSchedule2") or []:
        if isinstance(entry, dict):
            _take(entry.get("cmd"))
    for favorite in favorites or []:
        if isinstance(favorite, dict):
            for cmd in favorite.get("commanddefs") or []:
                _take(cmd)
    return max(found) if found else None


def _resolve_pmapv_id(
    state: dict[str, Any], pmap_id: str, favorites: Any = None
) -> str | None:
    """The version of `pmap_id` without asking the cloud's maps: from the last
    command, a schedule or favorite, then the robot's own.

    Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
    """
    last = state.get("lastCommand", {})

    _last_error = (state.get("cleanMissionStatus") or {}).get("error")
    _last_failed = _last_error == _ERROR_LOCALIZATION_FAILED

    if (
        last.get("pmap_id") == pmap_id
        and last.get("user_pmapv_id")
        and not _last_failed
    ):
        return str(last["user_pmapv_id"])
    stored = _app_stored_pmapv_id(state, pmap_id, favorites)
    if stored:
        return stored
    for pmap in state.get("pmaps", []):
        if pmap_id in pmap:
            return str(pmap[pmap_id])
    return None



def region_names_across_maps(
    cloud_coordinator: IrobotCloudCoordinator | None, prefer_pmap_id: str | None = None
) -> dict[str, str]:
    """Region id to name over all maps; the active map wins, or `prefer_pmap_id`
    where the caller knows which one a command was for.
    """
    if cloud_coordinator is None:
        return {}
    names: dict[str, str] = {}

    if prefer_pmap_id:
        _preferred = (
            cloud_coordinator.regions_by_pmap or {}
        ).get(prefer_pmap_id) or {}
        for region_id, region_name in _preferred.items():
            if region_id and region_name:
                names[str(region_id)] = str(region_name)

    for source in (cloud_coordinator.regions, cloud_coordinator.zones):
        for r in source or []:
            if r.get("id") and r.get("name"):
                names.setdefault(str(r["id"]), str(r["name"]))
    by_map = cloud_coordinator.regions_by_pmap or {}
    for regions in by_map.values():
        for region_id, region_name in regions.items():
            if region_id and region_name:
                names.setdefault(str(region_id), region_name)
    return names

class CommandRegionNames:
    """Names for the regions of a command, each from its own map and by its own
    type.

    Looked up on the command's map, then the active one, then the others; a region
    without a type first as a room, then as a zone; last in
    region_names_across_maps(). Build one per command.
    """

    def __init__(self, cloud_coordinator: IrobotCloudCoordinator | None, pmap_id: str | None = None) -> None:
        self._cc = cloud_coordinator
        self._pmap_id = pmap_id
        typed = cloud_coordinator.region_names_by_type if cloud_coordinator is not None else None
        self._typed: dict[str, dict[str, dict[str, str]]] = (
            typed if isinstance(typed, dict) else {}
        )
        active = cloud_coordinator.active_pmap_id if cloud_coordinator is not None else None
        order = [p for p in (pmap_id, active) if isinstance(p, str) and p in self._typed]
        self._order = order + [p for p in self._typed if p not in order]
        self._fallback: dict[str, str] | None = None

    def name(self, region: Any) -> str | None:
        """The name of one region, or None."""
        if self._cc is None:
            return None
        region_id = extract_region_id(region)
        if not region_id:
            return None
        kind = region.get("type") if isinstance(region, dict) else None
        kinds = (kind,) if kind in ("rid", "zid") else ("rid", "zid")
        for pmap in self._order:
            for k in kinds:
                found = (self._typed[pmap].get(k) or {}).get(region_id)
                if found:
                    return found
        if self._fallback is None:
            self._fallback = region_names_across_maps(self._cc, self._pmap_id)
        return self._fallback.get(region_id) or None

    def names(self, regions: list[Any]) -> list[str]:
        """The names found, in the command's order."""
        return [n for n in (self.name(r) for r in regions) if n]


def region_names_for_command(
    cloud_coordinator: IrobotCloudCoordinator, regions: list[Any], pmap_id: str | None = None
) -> list[str]:
    """CommandRegionNames for one list."""
    return CommandRegionNames(cloud_coordinator, pmap_id).names(regions)


def smart_rooms_to_name(runtime_data: RoombaData | None, options: Any) -> list[str]:
    """Rooms drawn on the robot's map that have no name anywhere.

    The naming form asks about these only. An id known from an old schedule is not
    on the map, so nobody could tell which room it is. Hidden rooms are left out.
    """
    aligner = runtime_data.umf_aligner if runtime_data is not None else None
    polygons = aligner.room_polygons_umf if aligner is not None else None
    if not isinstance(polygons, dict) or not polygons:
        return []
    account = region_names_across_maps(
        (runtime_data.cloud_coordinator if runtime_data is not None else None)
    )
    try:
        on_map = aligner.rid_to_name()  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 -- a broken aligner names nothing
        on_map = {}
    hidden = {str(h) for h in (options.get(CONF_SMART_ZONE_HIDDEN) or [])}
    unnamed: list[str] = []
    for rid in polygons:
        rid = str(rid)
        if rid in hidden:
            continue
        cloud = account.get(rid) or on_map.get(rid)
        # Without a name rid_to_name() gives the id.
        if not cloud or cloud == rid:
            cloud = None
        if map_room_label(rid, cloud, options) == rid:
            unnamed.append(rid)
    return sorted(unnamed, key=lambda x: x.zfill(4))

