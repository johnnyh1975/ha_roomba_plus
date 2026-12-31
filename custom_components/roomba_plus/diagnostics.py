"""The diagnostics download of an entry.

Why: docs/development/diagnostics.md
"""
from __future__ import annotations

from collections.abc import Mapping
import logging
import math

import time as _time_mod

import dataclasses
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import travel_rooms
from .prime_coordinator import prime_reported_state as _state_from_shadows
from .redaction import _MAC_PATTERN, _SECRET_SUBSTRINGS, _is_secret_key  # noqa: F401 - re-exported
from .position_room import auto_position_turn, turn_map_key
from .structural_failures import diagnostic_info
from .prime_parts import prime_part_role
from .prime_favorites import _raw_favorite_is_for
from .const import (
    CONF_DOOR_WIDTH_CM,
    CONF_LIVE_PATH_TURN,
    LIVE_PATH_TURN_CHOICES,
    CONF_PRIME_FAVORITE_BUTTONS,
    CONF_WALL_THICKNESS_CM,
    DEFAULT_DOOR_WIDTH_CM,
    DEFAULT_LIVE_PATH_TURN,
    DEFAULT_PRIME_FAVORITE_BUTTONS,
    DEFAULT_WALL_THICKNESS_CM,
)
from .map_renderer import fallback_font_names
from .schedule_parser import schedule2_command
from .room_layout import layout_diagnostics, polygon_walls
from .withheld_features import withheld_features
from . import capabilities, log_ring
from .const import DIAG_REDACT_KEYS, DOMAIN, error_label
from .mission_timeline import ROOM, reports
from .models import ConnectionType, RoombaConfigEntry, prime_names_by_map
from .binary_sensor import _prime_reports_tank
from .cloud_account import async_diagnostics as cloud_account_diagnostics
from .cloud_coordinator import (
    pmap_record_id,
    pmap_version_report,
    umf_pose_report,
    requested_position_turn,
    umf_position_turn,
    umf_user_turn_rad,
)
from .room_cleaning import resolve_user_pmapv_id
from .reported_state import loaded_data, roomba_reported_state
from .prime_rest import prime_rest

if TYPE_CHECKING:
    from .umf_aligner import UmfAligner
    from .robot_profile_store import RobotProfileStore
    from .cloud_coordinator import IrobotCloudCoordinator
    from .mission_store import MissionStore
    from .models import RoombaData

_CLOUD_REDACT = DIAG_REDACT_KEYS | {"irobot_username", "irobot_password"}


def _room_command_versions(data: RoombaData, state: dict[str, Any]) -> dict[str, Any]:
    """{pmap_id: version a room command would carry} for every known map."""
    coordinator = data.cloud_coordinator
    cloud_data = coordinator.data if coordinator is not None else None
    if not isinstance(cloud_data, dict):
        cloud_data = None
    map_ids = [
        str(next(iter(p))) for p in state.get("pmaps") or [] if isinstance(p, dict) and p
    ]
    for pmap in (cloud_data or {}).get("pmaps") or []:
        if isinstance(pmap, dict):
            pid = pmap_record_id(pmap)
            if pid and pid not in map_ids:
                map_ids.append(pid)
    return {pid: resolve_user_pmapv_id(state, cloud_data, pid) for pid in map_ids}


#: The keys a zone has been seen to carry its number under.
_ZONE_ID_KEYS = ("id", "zone_id", "region_id")


def _clean_zone_ids(cc: IrobotCloudCoordinator) -> list[dict[str, Any]]:
    """Each zone of the active map with every id it carries: the data can hold several,
    and the robot knows one of them.
    """
    active = cc.active_pmap_id
    out: list[dict[str, Any]] = []
    for pmap in (cc.data or {}).get("pmaps", []) or []:
        details = pmap.get("active_pmapv_details") or {}
        if (details.get("active_pmapv") or {}).get("pmap_id") != active:
            continue
        for zone in details.get("zones") or []:
            if not isinstance(zone, dict):
                continue
            out.append({
                "name": zone.get("name"),
                "zone_type": zone.get("zone_type"),
                **{key: zone[key] for key in _ZONE_ID_KEYS if key in zone},
            })
    return out


def _umf_zone_shapes(cc: IrobotCloudCoordinator) -> dict[str, Any]:
    """How many zones the map holds, how many of them can be read, and the fields of the
    first one: 0 read can mean none, or none understood.
    """
    umf = cc.umf_data
    umf = umf if isinstance(umf, dict) else {}
    shapes: dict[str, Any] = {}
    for key in ("observed_zones", "keepoutzones", "zones"):
        zones = umf.get(key)
        zones = zones if isinstance(zones, list) else []
        first = next((z for z in zones if isinstance(z, dict)), None)
        geometry = first.get("geometry") if first else None
        shapes[key] = {
            "count": len(zones),
            "fields": sorted(str(k) for k in first) if first else [],
            "geometry_type": (
                geometry.get("type") if isinstance(geometry, dict) else None
            ),
        }
    try:
        shapes["observed_zone_centroids_read"] = len(cc.observed_zone_centroids)
    except Exception:  # noqa: BLE001
        shapes["observed_zone_centroids_read"] = None
    return shapes


def _cloud_diag(data: RoombaData) -> dict[str, Any]:
    """Return cloud coordinator diagnostics (no credentials)."""
    cc = data.cloud_coordinator
    if cc is None:
        return {"enabled": False}
    result: dict[str, Any] = {
        "enabled": True,
        # Why: docs/development/diagnostics.md#how-to-read-it
        "last_update_success": cc.last_update_success,
        "last_exception": str(cc.last_exception) if cc.last_exception else None,
    }
    if cc.data:
        # Read since the start, or stored by an earlier run.
        read_at = cc.maps_read_at
        result["maps_read_at"] = read_at.isoformat() if read_at else None
        result["maps_from_storage"] = (
            read_at is not None and cc.last_success_time is None
        )
        result["pmap_count_total"] = len(cc.data.get("pmaps", []))   # all pmaps from API
        result["favorite_count"] = len(cc.data.get("favorites", []))
        result["active_pmap_id"] = cc.active_pmap_id
        # With several maps the plan follows the last command.
        result["floor_plan_pmap_id"] = (cc.data.get("umf") or {}).get("pmap_id")
        result["floor_plan_map_source"] = cc.displayed_map_source
        result["region_count_active"] = len(cc.regions)   # active pmap only (post-filter)
        result["zone_count_active"] = len(cc.zones)       # active pmap only (post-filter)
        result["umf_zone_shapes"] = _umf_zone_shapes(cc)
        result["clean_zone_ids"] = _clean_zone_ids(cc)

        # Whether a map is shared between the robots of a home.
        result["pmap_ownership"] = [
            {
                "pmap_id": pm.get("pmap_id"),
                "robot_ids": pm.get("robot_ids"),
                "shared": pm.get("shared"),
                "merged_pmap_ids": pm.get("merged_pmap_ids"),
            }
            for pm in (cc.data.get("pmaps") or [])
            if isinstance(pm, dict)
        ]

        # Why: docs/development/room-commands.md#the-version-must-be-the-one-the-robot-committed-to
        result["pmap_versions"] = pmap_version_report(cc.data)
        result["umf_poses"] = umf_pose_report(cc.data.get("umf"))
        # Favorites are sent unchanged: one that works names a version the robot accepts.
        result["favorite_map_versions"] = [
            {"pmap_id": pmap_id, "user_pmapv_id": version}
            for pmap_id, version in sorted({
                (str(cmd.get("pmap_id")), str(cmd.get("user_pmapv_id")))
                for fav in (cc.data.get("favorites") or [])
                if isinstance(fav, dict)
                for cmd in (fav.get("commanddefs") or [])
                if isinstance(cmd, dict) and cmd.get("pmap_id") and cmd.get("user_pmapv_id")
            })
        ]
    return result


def _parts_report(data: RoombaData) -> dict[str, Any]:
    """The parts as the cloud lists them: which ones there are differs by model."""
    coordinator = data.prime_parts_coordinator
    if coordinator is None:
        return {"started": False}
    parts = coordinator.data or {}
    return {
        "started": True,
        "last_update_success": coordinator.last_update_success,
        "parts": {
            part_id: {
                "count_remaining": getattr(part, "count_remaining", None),
                "count_type": getattr(part, "count_type", None),
                "count_used": getattr(part, "count_used", None),
                "category": getattr(part, "counter_category", None),
            }
            for part_id, part in parts.items()
        },
    }


def _maintenance_report(data: RoombaData) -> dict[str, Any]:
    """The maintenance entries and what they are made from, with the name and role of each
    part: enough to settle a part nobody has identified.
    """
    catalogue = data.parts_catalogue or {}
    tracker = data.maintenance
    coordinator = data.prime_parts_coordinator
    prime_parts = coordinator.data if coordinator is not None else None
    parts: dict[str, Any] = {}
    if isinstance(prime_parts, dict):
        for part_id, part in prime_parts.items():
            name = (catalogue.get(str(part_id)) or {}).get("part_name")
            parts[str(part_id)] = {
                "part_name": name,
                "role": prime_part_role(part_id, name),
                **{
                    key: getattr(part, key, None)
                    for key in (
                        "count_type", "counter_category", "reset_by", "counter",
                        "count_used", "count_remaining", "minutes_remaining",
                        "last_updated_ts",
                    )
                },
            }
    store = data.maintenance_store
    if store is not None and not parts:
        for part_id, record in (store.cloud_parts or {}).items():
            parts[str(part_id)] = {
                "part_name": (catalogue.get(str(part_id)) or {}).get("part_name"),
                **{k: v for k, v in record.items() if k != "part_id"},
            }
    return {
        **(tracker.diagnostics() if tracker is not None else {"items": None}),
        "parts": parts,
        "cloud_parts_hydrated_hr": (store.cloud_parts_hydrated_hr if store is not None else None),
        # Used until the robot has sent its own.
        "last_known_hr": (store.last_known_hr if store is not None else None),
        "catalogue": {
            str(part_id): {
                "part_name": entry.get("part_name"),
                "part_category": entry.get("part_category"),
                "guide_url": "guide_url" in entry,
                "buy_url": "buy_url" in entry,
            }
            for part_id, entry in catalogue.items()
            if isinstance(entry, dict)
        },
    }


def _prime_reconnect_log(data: RoombaData) -> list[dict[str, Any]]:
    """The robot's last reconnects: when, why and how long each stage took."""
    log = getattr(data.prime_robot, "reconnect_log", None)
    if not isinstance(log, (list, tuple)):
        return []
    return [dict(entry) for entry in log if isinstance(entry, dict)]


def _prime_token_expiry(data: RoombaData) -> dict[str, Any]:
    """How long the login is still valid, about an hour in all. Without a stated end the
    library renews it blindly. Never the token itself.
    """
    robot = data.prime_robot
    token = getattr(getattr(robot, "_mqtt", None), "_token", None)
    if token is None:
        return {"known": False, "note": "no MQTT token available to inspect"}
    expires = getattr(token, "expires", None)
    if expires is None:
        return {
            "known": False,
            "note": (
                "login response carries no 'expires' field -- proactive token "
                "refresh cannot be scheduled on this account, which is a real "
                "limitation rather than a bug"
            ),
        }
    remaining = getattr(token, "seconds_until_expiry", lambda: None)()
    return {
        "known": True,
        "seconds_remaining": None if remaining is None else round(remaining),
        "note": "proactive refresh is schedulable against this",
    }


#: What ties a capture to a home or a device.
#: Why: docs/development/diagnostics.md#nothing-private-leaves
_SHADOW_REDACT: Final[set[str]] = {
    "blid", "mac", "wifi", "ssid", "bssid", "sn", "serial",
    "navSerialNo", "hwPartsRev", "softwareVer", "uuid", "userId",
    "householdId", "household_id", "cloudEnv", "svcEndpoints",
    # Whatever sounds like a secret, seen in a capture or not.
    "passwordHash",
    "password",
    "passwd",
    "secret",
    "token",
    "accessToken",
    "refreshToken",
    "idToken",
    "apiKey",
    "privateKey",
    "certificate",
}


def _redact_values(value: Any, blid: str | None) -> Any:
    """Take the robot's id and MAC addresses out of every text, at every depth.

    Why: docs/development/diagnostics.md#everything-is-cleaned-once-more-on-the-way-out
    """
    if isinstance(value, str):
        if blid and blid in value:
            value = value.replace(blid, "**REDACTED_BLID**")
        return _MAC_PATTERN.sub("**REDACTED_MAC**", value)
    if isinstance(value, dict):
        return {_redact_values(k, blid): _redact_values(v, blid) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_redact_values(v, blid) for v in value]
    if value is None or isinstance(value, (bool, int, float, date, datetime)):
        return value
    # Home Assistant writes any other object as its text.
    return _redact_values(str(value), blid)


def _prime_room_last_settings(
    config_entry: RoombaConfigEntry, hass: HomeAssistant
) -> dict[str, Any]:
    """The rooms map's `room_last_settings`, or why there are none. Read from the entity,
    since a second calculation could succeed where that one fails.
    """
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    data = config_entry.runtime_data
    registry = er.async_get(hass)
    unique = f"roomba_plus_{data.blid}_rooms_map"
    entity_id = registry.async_get_entity_id("image", DOMAIN, unique)
    if entity_id is None:
        return {"note": "no rooms map entity"}
    state = hass.states.get(entity_id)
    if state is None:
        return {"note": "rooms map has no state yet"}
    prefs = state.attributes.get("room_last_settings")
    if not prefs:
        return {
            "note": (
                "attribute absent or empty -- the robot reported no "
                "operating_mode_defaults, or no room carried a "
                "last_operating_mode to read them under"
            )
        }
    return dict(prefs)


async def _favourites_diagnostics(data: RoombaData | None, config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """The favorites as the buttons see them, and where they came from: on Prime from the
    robot, on Classic from the cloud coordinator.

    Why: docs/development/diagnostics.md#a-section-says-why-it-is-empty
    """
    result: dict[str, Any] = {
        "buttons_enabled": config_entry.options.get(
            CONF_PRIME_FAVORITE_BUTTONS, DEFAULT_PRIME_FAVORITE_BUTTONS
        ),
    }

    rest = prime_rest(data)
    if rest is not None:
        result["source"] = "prime_robot.get_favorites()"
        result["count"] = len((data.prime_favorites if data is not None else None) or [])
        # The answer as it came: the count does not say why a list is empty.
        try:
            result["raw"] = await rest.get_favorites_raw()
        except Exception as err:  # noqa: BLE001
            result["raw"] = {"error": f"{type(err).__name__}: {err}"}
        return result

    coordinator = data.cloud_coordinator if data is not None else None
    coordinator_data = coordinator.data if coordinator is not None else None
    if not isinstance(coordinator_data, dict):
        # A first reading that failed is not a missing account.
        result["source"] = (
            "none -- no prime robot and no cloud coordinator"
            if coordinator is None
            else "none -- the cloud has not answered yet (see cloud.last_exception)"
        )
        result["count"] = 0
        return result

    # As button.py reads it.
    favourites = coordinator_data.get("favorites") or []
    result["source"] = "cloud_coordinator (Classic)"
    result["count_for_account"] = len(favourites)

    # The cloud answers for the account, the buttons are for this robot.
    try:
        
        blid = (data.blid if data is not None else None) or ""
        matched = [f for f in favourites if _raw_favorite_is_for(f, blid)]
        result["count"] = len(matched)
        result["filtered_out_for_other_robots"] = len(favourites) - len(matched)
    except Exception as err:  # noqa: BLE001
        result["count"] = len(favourites)
        result["filter_error"] = f"{type(err).__name__}: {err}"

    return result


def _prime_time_estimates_summary(data: RoombaData) -> dict[str, Any]:
    """iRobot's time estimates for each room, with the settings each one is for.

    Why: docs/development/rooms.md#the-clouds-time-is-the-one-for-this-missions-settings
    """
    estimates = data.prime_time_estimates
    by_region = getattr(estimates, "by_region", None)
    if not isinstance(by_region, dict):
        return {"available": False}
    rooms: dict[str, list[dict[str, Any]]] = {}
    for rid, entries in by_region.items():
        rooms[str(rid)] = [
            {
                "params": dict(getattr(entry, "params", None) or {}),
                "seconds": getattr(entry, "seconds", None),
                "confident": getattr(entry, "is_confident", None),
            }
            for entry in (entries or [])
        ]
    return {"available": True, "by_region": rooms}


async def _prime_schedule_summary(data: RoombaData) -> Any:
    """The schedules as Roomba+ reads them, and their number in the raw answer: "none" and
    "not understood" look the same otherwise. Without names and rooms.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    rest = prime_rest(data)
    household_id = data.prime_household_id
    if rest is None or not household_id:
        return {
            "household_id_resolved": bool(household_id),
            "note": (
                "no household id resolved for this robot -- the schedule "
                "endpoint is per-household and cannot be queried without one"
            ),
        }

    try:
        raw = await rest.get_schedules_raw(household_id)
    except Exception as exc:  # noqa: BLE001
        return {"household_id_resolved": True, "error": f"{type(exc).__name__}: {exc}"}

    from roombapy_prime.models.schedules_dnd import (  # noqa: PLC0415
        HouseholdSchedule,
        SchedulesResponse,
    )

    raw_count = 0
    recognised_shape = isinstance(raw, dict)
    if isinstance(raw, dict):
        containers = raw.get("household_schedules")
        for container in containers if isinstance(containers, list) else []:
            if isinstance(container, dict):
                inner = container.get("schedules")
                raw_count += len(inner) if isinstance(inner, list) else 0

    summary: list[dict[str, Any]] = []
    for container in SchedulesResponse.from_json(raw).household_schedules:
        for entry in container.schedules:
            if not isinstance(entry, dict):
                continue
            options = HouseholdSchedule.from_json(entry).options
            start = options.start
            summary.append({
                "enabled": options.enabled,
                "deleted": options.deleted,
                "frequency": str(options.frequency),
                "days": start.day if start else None,
                "hour": start.hour if start else None,
                "min": start.min if start else None,
                "has_commands": bool(options.commands),
            })
    return {
        "household_id_resolved": True,
        # An answer of another kind looks like an account without schedules.
        "response_shape": type(raw).__name__ if not recognised_shape else "dict",
        "response_shape_recognised": recognised_shape,
        "count": len(summary),
        "raw_count": raw_count,
        "parser_disagrees": raw_count != len(summary),
        "schedules": summary,
    }


def _decoded_error(code: Any, *, prime: bool) -> dict[str, Any]:
    """An error code with its label, or a plain zero."""
    if not code:
        return {"error_code": 0, "error_message": None}
    return {
        "error_code": code,
        "error_message": error_label(code, prime=prime) or "unknown error code",
    }


def _active_map_versions(data: RoombaData, state: dict[str, Any] | None = None) -> Any:
    """{map id: active version}: on Prime from the rooms map, on Classic from the robot's
    `pmaps`.
    """
    recorded = data.prime_map_versions
    if recorded:
        return dict(recorded)

    pmaps = (state or {}).get("pmaps")
    if isinstance(pmaps, list) and pmaps:
        return {
            str(next(iter(entry))): str(entry[next(iter(entry))])
            for entry in pmaps
            if isinstance(entry, dict) and entry
        }
    return "not read yet this session"


#: How a mission cleans. `scrub` is the app's name for it, `swScrub` what a robot sent.
_MODE_PARAM_KEYS = (
    "operatingMode", "padWetness", "swScrub", "scrub", "twoPass",
    "noAutoPasses", "vacHigh", "carpetBoost", "speed",
)


def _mode_params(params: Any) -> dict[str, Any] | None:
    """The cleaning settings a command or schedule carried: shows what the iRobot app sends
    for a mode.
    """
    if not isinstance(params, dict):
        return None
    kept = {key: params[key] for key in _MODE_PARAM_KEYS if key in params}
    return kept or None


def _withheld_unless_debug(value: Any) -> Any:
    """`value` while debug logging is on, else a note that it exists.

    Why: docs/development/diagnostics.md#positions-only-with-debug-logging
    """
    if value is None:
        return None
    if _debug_logging_on():
        return value
    return "withheld: turn on debug logging for Roomba+ to include it"


def _debug_logging_on() -> bool:
    """Whether debug logging is on for Roomba+, by its page in Home Assistant."""
    return logging.getLogger(__package__ or "custom_components.roomba_plus").isEnabledFor(
        logging.DEBUG
    )


def _sent_commands(data: RoombaData) -> list[dict[str, Any]] | str:
    """The commands sent from here, newest last. The robot's `lastCommand` holds only what
    it received.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    log = data.sent_commands
    if not log:
        return "nothing sent since startup"
    return list(log)


def _shadow_map_picture(data: RoombaData) -> dict[str, Any] | str:
    """The last command and the version of each map, from the shadows."""
    coordinator = data.prime_status_coordinator
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        return "no named shadows cached"

    current = (shadows.get("ro-currentstate") or {})
    software = (shadows.get("rw-software") or {})
    last = software.get("lastCommand") or current.get("lastCommand") or {}
    pmaps = current.get("p2maps") or current.get("pmaps") or []

    return {
        "last_command": {
            k: v for k, v in last.items()
            if k in ("command", "initiator", "time", "pmap_id",
                     "p2map_id", "user_pmapv_id", "ordered")
        } if isinstance(last, dict) else None,
        "last_command_regions": [
            r.get("region_id") if isinstance(r, dict) else r
            for r in (last.get("regions") or [])
        ] if isinstance(last, dict) else None,
        "map_count": len(pmaps) if isinstance(pmaps, list) else None,
        # Prime names its fields, Classic maps an id to its version.
        "pmap_versions": {
            str(m.get("p2map_id")): str(m.get("p2mapv_id"))
            for m in pmaps
            if isinstance(m, dict) and m.get("p2map_id")
        } if isinstance(pmaps, list) else None,
    }


def _missions_with_traversals(data: RoombaData) -> int | str:
    """How many missions have drives through rooms. A robot without positions needs two of
    them for its doors.
    """
    store: MissionStore | None = data.mission_store
    if store is None:
        return "no mission store"
    count = 0
    for record in store.records:
        if any(ev.kind == "traversal" for ev in record.events):
            count += 1
    return count


def _drawn_path_turn_deg(data: RoombaData, options: Any) -> float | None:
    """The turn requested positions get, in degrees."""
    setting = (
        options.get(CONF_LIVE_PATH_TURN, DEFAULT_LIVE_PATH_TURN)
        if isinstance(options, Mapping)
        else DEFAULT_LIVE_PATH_TURN
    )
    cc = data.cloud_coordinator
    umf = cc.umf_data if cc is not None else None
    if setting in LIVE_PATH_TURN_CHOICES and setting != "auto":
        return round(math.degrees(requested_position_turn(setting, umf)[0]), 1)
    return round(math.degrees(auto_position_turn(data.path_turn, umf)[0]), 1)


def _position_chain(data: RoombaData, options: Any = None) -> dict[str, Any]:
    """From a position to a room, link by link. Each fails without a word, and the next one
    then has nothing.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    aligner = data.umf_aligner
    renderer = data.renderer
    live = data.live_position
    return {
        "position_points_collected": (renderer.point_count if renderer is not None else None),
        # Drawn, not learned from: they began away from the dock.
        "missions_kept_out_of_grid": data.missions_kept_out_of_grid,
        "live_position": (
            live.diagnostics() if live is not None else None
        ),
        # How far the map was turned in the iRobot app. None without a cloud map.
        "requested_path_turn_deg": (
            round(math.degrees(umf_user_turn_rad(umf)), 1)
            if (cc := (data.cloud_coordinator if data is not None else None)) is not None
            and isinstance(umf := cc.umf_data, dict)
            and isinstance((umf.get("poses") or {}).get("orientation_rad"), dict)
            else None
        ),
        # Where "automatic" has its turn from.
        "requested_path_turn_source": (
            auto_position_turn(
                data.path_turn, cc.umf_data
            )[1]
            if (cc := data.cloud_coordinator) is not None
            else None
        ),
        # How many positions each angle put into a room.
        "path_turn_learning": (
            data.path_turn.diagnostics(
                turn_map_key(umf, umf_position_turn(umf)[0])
            )
            if (cc := data.cloud_coordinator) is not None
            and isinstance(umf := cc.umf_data, dict)
            else None
        ),
        "requested_path_turn_drawn_deg": _drawn_path_turn_deg(data, options),
        # Of the path shown, not of a mission starting now.
        "requested_path_turn_in_picture_deg": (
            round(math.degrees(turn), 1)
            if isinstance(turn := (renderer.requested_turn_rad if renderer is not None else None), float)
            else None
        ),
        "aligner_present": aligner is not None,
        "aligner_aligned": (aligner.aligned if aligner is not None else None),
        # Below 0.70 it is not aligned.
        "aligner_confidence": (
            round(confidence, 2)
            if isinstance(confidence := (aligner.confidence if aligner is not None else None), (int, float))
            and not isinstance(confidence, bool)
            else None
        ),
        # Missing where the robot sends no positions.
        "aligner_bootstrap_markers": (
            len(markers)
            if isinstance(markers := (aligner._bootstrap_markers if aligner is not None else None), list)
            else None
        ),
        # Why: docs/development/diagnostics.md#how-to-read-it
        "outline_points": len(
            aligner._points2d or []
        ) if aligner is not None else None,
        "door_candidates": len(
            aligner._door_candidates or []
        ) if aligner is not None else None,
        "alignment_note": (
            None if aligner.aligned else
            "not aligned: needs door candidates AND position-derived "
            "markers. Room lookup still works via UMF-space fallback; "
            "only drawn room outlines are affected"
        ) if aligner is not None else None,
        "missions_with_traversals": _missions_with_traversals(data),
        "room_polygons": len(
            aligner.room_polygons_umf or {}
        ) if aligner is not None else None,
        "door_markers": len(
            data.geometry_store.door_markers if data.geometry_store is not None else []
        ),
        # Whether any robot fills the door layers of its map.
        **_umf_door_layers(data.cloud_coordinator),
        "rooms_map_walls": _rooms_map_walls(aligner, options),
        # Without one, Chinese, Japanese and Korean names are drawn as boxes.
        "map_fallback_fonts": fallback_font_names(),
    }


def _umf_door_layers(coordinator: IrobotCloudCoordinator | None) -> dict[str, int | None]:
    umf = coordinator.umf_data if coordinator is not None else None
    if not isinstance(umf, dict):
        return {"map_doors": None, "map_thresholds": None}
    return {
        "map_doors": len(umf.get("doors") or []),
        "map_thresholds": len(umf.get("thresholds") or []),
    }


def _rooms_map_walls(aligner: UmfAligner | None, options: Any) -> dict[str, object] | None:
    polygons = aligner.room_polygons_umf if aligner is not None else None
    if not isinstance(polygons, dict) or not polygons:
        return None
    options = options if isinstance(options, Mapping) else {}
    return polygon_walls(
        {str(k): v for k, v in polygons.items()},
        wall_mm=10.0 * float(options.get(CONF_WALL_THICKNESS_CM, DEFAULT_WALL_THICKNESS_CM)),
        door_mm=10.0 * float(options.get(CONF_DOOR_WIDTH_CM, DEFAULT_DOOR_WIDTH_CM)),
    ).diagnostics()


def _nav_stats_with_provenance(state: dict[str, Any]) -> dict[str, Any] | None:
    """`mssnNavStats`, with whether it is of the running mission: the robot writes it after
    one.
    """
    stats = state.get("mssnNavStats")
    if not isinstance(stats, dict):
        return None
    running = (state.get("cleanMissionStatus") or {}).get("nMssn")
    return {
        **stats,
        "belongs_to_running_mission": (
            None if running is None or stats.get("nMssn") is None
            else running == stats.get("nMssn")
        ),
        "running_mission_nmssn": running,
    }


def _prime_shadow_dump(data: RoombaData) -> dict[str, Any]:
    """Every shadow as it came, less what identifies. In full, so that fields nobody knows
    are seen too.
    """
    coordinator = data.prime_status_coordinator
    if coordinator is None or not coordinator.data:
        return {"available": False}

    blid = data.blid if isinstance(data.blid, str) and data.blid else None

    def _clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: (
                    "**REDACTED**"
                    if k in _SHADOW_REDACT or _is_secret_key(k)
                    else _clean(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [_clean(v) for v in value]
        return value

    # Why: docs/development/diagnostics.md#everything-is-cleaned-once-more-on-the-way-out
    return {
        name: _redact_values(_clean(shadow), blid)
        for name, shadow in coordinator.data.items()
    }


def _last_mission_room_events(data: RoombaData) -> dict[str, Any]:
    """The room events of the newest mission, beside the rooms that were stored. Classic
    only: they come with the cloud's report.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    store: MissionStore | None = data.mission_store
    try:
        rec = store.latest() if store is not None else None
    except Exception:  # noqa: BLE001
        rec = None
    if rec is None:
        return {"available": False, "reason": "no mission record"}

    base = {
        "record_id": rec.id,
        "ended_at": rec.ended_at,
        "result": rec.result,
        "last_cleaned_rooms": rec.last_cleaned_rooms,
        "zones": rec.zones,
        "rooms_source": rec.rooms_source,
        "tracked_rooms": rec.tracked_rooms,
    }
    if rec.timeline is None:
        return {
            "available": False,
            **base,
            "reason": (
                "record has no cloud timeline -- the catch-up has not run "
                "yet, or no cloud account is configured"
            ),
        }

    rooms = reports(rec.events, ROOM)
    seen = {room.region_id for room in rooms}
    cleaned = {room.region_id for room in rooms if room.cleaned}
    finished = {room.region_id for room in rooms if room.finished}
    # Why: docs/development/rooms.md#a-room-reached-is-not-a-room-cleaned
    return {
        "available": True,
        **base,
        "rids_counted_as_cleaned": sorted(cleaned),
        "rids_finished": sorted(finished),
        "rids_seen_but_not_counted": sorted(seen - cleaned),
        "room_events": [
            {
                "rid": room.region_id, "status": room.status, "passCount": room.passes,
                "area": room.size, "passArea": room.pass_area, "totalArea": room.total_area,
            }
            for room in rooms
        ],
    }


def _battery_clock_summary(data: RoombaData) -> dict[str, Any] | None:
    """The battery between two reports."""
    clock = data.battery_clock
    now = _time_mod.time()
    return {
        "regular": clock.regular,
        "report_intervals_sec": [round(i) for i in clock.intervals],
        "charge_per_min": round(clock.charge_per_min, 2) if clock.charge_per_min else None,
        "charge_rates": [round(rate, 2) for rate in clock.charge_rates],
        "reported_pct": clock.level,
        "report_age_sec": round(now - clock.at) if clock.at is not None else None,
        "since_report": [mode for _t, mode in clock.segments],
    }


def _mission_estimates_summary(data: RoombaData) -> dict[str, Any]:
    """The learned time outside the rooms and of a whole home, None until learned."""
    store = data.robot_profile_store
    return {
        "mission_overhead_sec": (store.mission_overhead_sec if store is not None else None),
        "whole_home_mean_sec": (store.whole_home_mean_sec if store is not None else None),
    }


def _room_tracking_summary(data: RoombaData) -> dict[str, Any] | str:
    """What the display of the room goes by.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    store = data.mission_timer_store
    if store is None:
        return "not created"
    return {
        "mission_id": store.mission_id,
        "planned_rooms": store.planned_rooms,
        "current_room_idx": store.current_room_idx,
        "current_room": store.current_room,
        "room_progress_observed": store.room_progress_observed,
        "expected_room_sec": store.expected_room_sec,
        "time_in_current_room_sec": store.time_in_current_room_sec,
        "elapsed_run_min": store.elapsed_run_min,
        "run_sec": store.run_sec,
        "visited_rooms": store.visited_rooms,
        "rooms_from_positions": store.rooms_from_positions,
        "position_room": (
            tracker.diagnostics()
            if (tracker := data.position_room) is not None
            else None
        ),
        "learned_runs": _learned_runs(data.robot_profile_store),
        "travel_route": _travel_route(data.robot_profile_store),
    }


def _learned_runs(profile: RobotProfileStore | None) -> dict[str, Any] | None:
    """The runs behind the learned room times, as counts."""
    if profile is None:
        return None
    runs = profile.room_runs
    return {
        "runs": len(runs),
        "excluded": sum(1 for r in runs if isinstance(r, dict) and r.get("excluded")),
        "missions": len({r.get("mission") for r in runs if isinstance(r, dict)}),
        "seeded": (profile.room_runs_seeded if profile is not None else None),
    }


def _travel_route(profile: RobotProfileStore | None) -> dict[str, Any] | None:
    """Whether a drive counts as a change of room on this robot, and why."""
    checks = profile.travel_checks if profile is not None else None
    if not isinstance(checks, list):
        return None
    return {
        "trusted": travel_rooms.trusted(checks),
        "missions_checked": len(checks),
        "agreeing": sum(1 for c in checks if c.get("agrees")),
        "last": [[c.get("travel"), c.get("cloud")] for c in checks[-3:]],
    }


def _prime_store_summary(data: RoombaData) -> dict[str, Any]:
    """What each store holds, as counts and the last missions in short."""
    summary: dict[str, Any] = {}

    store: MissionStore | None = data.mission_store
    if store is None:
        summary["mission_store"] = "not created"
    else:
        try:
            records = store.query(days=3650)
            # The newest one, and the newest with an area: a missing area is then seen as always
            # or only lately.
            latest = records[-1] if records else None
            with_area = next(
                (r for r in reversed(records) if r.area_sqft is not None),
                None,
            )
            summary["mission_store"] = {
                "record_count": len(records),
                "records_with_room_data": sum(
                    1 for r in records if isinstance(r.rooms_cleaned, list)
                ),
                "records_without_room_data": sum(
                    1 for r in records if not isinstance(r.rooms_cleaned, list)
                ),
                "latest_id": latest.id if latest else None,
                "latest_record": latest.to_dict() if latest else None,
                # Side by side, since one mission stored twice has two ids.
                "recent": [
                    {
                        "id": r.id,
                        "started_at": r.started_at,
                        "ended_at": r.ended_at,
                        "result": r.result,
                        "duration_min": r.duration_min,
                        "area_sqft": r.area_sqft,
                        # Why: docs/development/diagnostics.md#how-to-read-it
                        "has_timeline": isinstance(r.timeline, dict),
                        "room_event_count": len(
                            (r.timeline or {}).get("finEvents") or []
                        ) if isinstance(r.timeline, dict) else 0,
                    }
                    for r in records[-10:]
                ],
                "records_with_area": sum(
                    1 for r in records if r.area_sqft is not None
                ),
                "records_with_result": sum(
                    1 for r in records if r.result not in (None, "unknown")
                ),
                "latest_record_with_area": with_area.to_dict() if with_area else None,
                "result_values": sorted(
                    {str(r.result) for r in records}
                )[:12],
            }
        except Exception:  # noqa: BLE001
            summary["mission_store"] = "unreadable"

    maintenance = data.maintenance_store
    summary["maintenance_store"] = "not created" if maintenance is None else {
        "filter_resets": len(maintenance.filter_reset_history or []),
        "brush_resets": len(maintenance.brush_reset_history or []),
    }

    timer = data.mission_timer_store
    summary["mission_timer_store"] = "not created" if timer is None else {
        "elapsed_run_min": timer.elapsed_run_min,
        "current_room": timer.current_room,
    }

    #: The stores made from positions do not exist on Prime.
    profile = data.robot_profile_store
    summary["robot_profile_store"] = "not created" if profile is None else {
        # Any learned value counts. Means need five missions.
        "mission_overhead_sec": profile.mission_overhead_sec,
        "whole_home_mean_sec": profile.whole_home_mean_sec,
        "has_stats": any(
            getattr(profile, name, None)
            for name in (
                "mission_count",
                "mission_duration_mean",
                "mission_area_mean",
                "learned_filter_hours",
                "learned_brush_hours",
            )
        ),
    }

    summary["pose_derived_stores"] = "not applicable to Prime (no pose data)"
    return summary


def _robot_cloud_connection(data: RoombaData) -> dict[str, Any]:
    """Whether the robot itself is connected to iRobot's cloud. Our own connection can be
    well while it is away.
    """
    coordinator = data.prime_status_coordinator
    if coordinator is None or not coordinator.data:
        return {"known": False, "note": "status coordinator has no data yet"}
    shadow = coordinator.data.get("rw-constatus") or {}
    connected = shadow.get("connected")
    if connected is None:
        return {"known": False, "note": "rw-constatus carries no connected field"}
    return {
        "known": True,
        "connected": bool(connected),
        "note": (
            "robot is online with iRobot's cloud; an empty push stream is on our side"
            if connected else
            "ROBOT IS OFFLINE from iRobot's cloud -- it is sending nothing, so an "
            "empty push stream is expected. Check the robot's Wi-Fi rather than the "
            "integration."
        ),
    }


def _shape_of(value: Any, depth: int = 0) -> Any:
    """The structure of a payload: keys, types, numbers, and texts cut short.

    Why: docs/development/diagnostics.md#a-payload-nobody-knows-is-shown-by-its-shape
    """
    if depth > 4:
        return "…"
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: _shape_of(content, depth + 1)
            if dataclasses.is_dataclass(content)
            or (isinstance(content, list) and all(map(dataclasses.is_dataclass, content)))
            else type(content).__name__
            for f in dataclasses.fields(value)
            if (content := getattr(value, f.name)) is not None
        }
    if isinstance(value, dict):
        return {str(k): _shape_of(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        if not value:
            return []
        return [_shape_of(value[0], depth + 1), f"…and {len(value) - 1} more"]
    if isinstance(value, str):
        return value[:8] + "…" if len(value) > 8 else value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return type(value).__name__


def _vendor_capabilities(config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """What iRobot's app offers on this robot. Empty when the robot has not said, which does
    not mean it lacks them.
    """
    data = loaded_data(config_entry)
    coordinator = data.prime_status_coordinator if data is not None else None
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        return {}
    # They stand in three shadows, so all are searched.
    out: dict[str, Any] = {}
    for body in shadows.values():
        if not isinstance(body, dict):
            continue
        for family in ("digiCap", "cap"):
            block = body.get(family)
            if isinstance(block, dict):
                out.update({f"{family}.{k}": v for k, v in block.items()})
        dock = body.get("dock")
        if isinstance(dock, dict) and isinstance(dock.get("cap"), dict):
            out.update({f"dock.cap.{k}": v for k, v in dock["cap"].items()})
        # Single keys, not a block.
        for flat in ("detergent", "suctionLevel"):
            if flat in body:
                out[flat] = body[flat]
    return out


def _capabilities(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    data = loaded_data(config_entry)
    now = data.capabilities if data is not None else None
    if data is None or not isinstance(now, capabilities.RobotCapabilities):
        return None
    return capabilities.as_diagnostics(data.capabilities_at_setup, now)


def _withheld_features(config_entry: Any, state: dict[str, Any]) -> dict[str, Any]:
    """What this robot is not offered, and why."""
    try:
        return withheld_features(config_entry, state or {})
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _structural_diagnostics() -> dict[str, Any]:
    """What has failed each time it ran."""
    return diagnostic_info()


def _prefix_matches_deployment(robot: Any) -> bool | None:
    """Whether commands go to the part of the cloud the robot is in.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    if robot is None:
        return None
    prefix = getattr(robot, "_irbt_topic_prefix", None)
    depl = getattr(robot, "svc_deployment_id", None)
    if not isinstance(prefix, str) or not isinstance(depl, str) or not depl:
        return None
    return prefix.startswith(f"{depl}-")


def _push_freshness(data: RoombaData) -> dict[str, Any]:
    """How long since the last message, over all streams and for each.

    Why: docs/development/diagnostics.md#how-to-read-it
    """
    try:
        ts = float(data.last_mqtt_message_ts or 0.0)
    except (TypeError, ValueError):
        return {"last_message_ts": None, "seconds_ago": None, "note": "unreadable"}

    if ts <= 0:
        # No verdict: a robot on its dock may have nothing to say.
        return {
            "last_message_ts": None,
            "seconds_ago": None,
            "note": (
                "no push message since startup. EXPECTED if the robot has been idle "
                "since Home Assistant started -- deltas arrive on change, and a "
                "docked robot on a full battery changes little. Only a concern if "
                "the robot has run a mission since startup, which would certainly "
                "have produced messages."
            ),
        }
    age = _time_mod.time() - ts
    return {
        "last_message_ts": round(ts),
        "seconds_ago": round(age),
        "note": (
            "stale -- a running robot should push far more often than this"
            if age > 900
            else "recent"
        ),
        # A stream missing here has said nothing since the start.
        "streams_seconds_ago": {
            str(name): round(_time_mod.time() - float(when))
            for name, when in (data.prime_stream_seen or {}).items()
            if isinstance(when, (int, float)) and not isinstance(when, bool)
        },
    }


def _prime_capability_report(config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """What the robot says it can do, and which entities follow from it.

    Why: docs/development/prime-robots.md#unknown-is-not-absent
    """
    from .prime_coordinator import get_prime_capability_flags  # noqa: PLC0415

    cap, dock_cap = get_prime_capability_flags(config_entry)

    def _decision(flag: Any, label: str) -> str:
        if flag is None:
            return "created (capability unknown -- failing open)"
        if flag == 0:
            return f"suppressed ({label} == 0)"
        return f"created ({label} == {flag!r})"

    return {
        "cap_flags": dataclasses.asdict(cap) if cap is not None else None,
        "dock_cap_flags": dataclasses.asdict(dock_cap) if dock_cap is not None else None,
        "entity_decisions": {
            "detected_pad": _decision(getattr(cap, "scrub", None), "cap.scrub"),
            "mop_tank_present": (
                "created (tankPresent reported)"
                if _prime_reports_tank(config_entry)
                else "skipped (tankPresent absent)"
            ),
            "suction_level": _decision(getattr(cap, "suction_lvl", None), "cap.suctionLvl"),
            "carpet_boost_switch": _decision(getattr(cap, "carpet_boost", None), "cap.carpetBoost"),
            "pad_wash_status": _decision(getattr(dock_cap, "pad_wash", None), "dock.cap.pw"),
            "pad_dry_status": _decision(getattr(dock_cap, "pad_dry", None), "dock.cap.pd"),
        },
    }


def _prime_mission_status(config_entry: RoombaConfigEntry) -> dict[str, Any] | None:
    """What the robot is doing, and why it refused: `notReady` appears in no error and no
    rejected command.
    """
    from roombapy_prime.models import CurrentStateShadow, RobotReadinessState  # noqa: PLC0415

    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or not coordinator.data:
        return None
    raw = coordinator.data.get("ro-currentstate")
    if not raw:
        return None

    status = CurrentStateShadow.from_json(raw).clean_mission_status
    if status is None:
        return None

    cond = status.cond_not_ready or []
    return {
        "phase": status.phase,
        "cycle": status.cycle,
        "error": status.error,
        "not_ready": status.not_ready,
        "not_ready_name": RobotReadinessState.name_for(status.not_ready),
        "cond_not_ready": [
            RobotReadinessState.name_for(c) if isinstance(c, int) else c for c in cond
        ],
        "regions_left": (raw.get("cleanMissionStatus") or {}).get("regions_left"),
        "detected_pad": CurrentStateShadow.from_json(raw).detected_pad,
    }


def _safe_region_names_from_command(data: RoombaData) -> dict[str, str]:
    """Region names the last command carried, or {} if unreadable."""
    try:
        from .prime_coordinator import (  # noqa: PLC0415
            prime_region_names_from_command,
        )

        return prime_region_names_from_command(data)
    except Exception:  # noqa: BLE001
        return {}


def _field_evidence(data: RoombaData) -> dict[str, Any]:
    """Readings for open questions: what `notReady` meant on Prime, and which room starts in
    a running mission were taken.
    """
    return {
        "readiness_observations": list(
            data.readiness_observations or []
        ),
        "region_starts_in_open_cycle": list(
            data.region_starts_in_open_cycle or []
        ),
        # How long the mission of each command took to show.
        "command_watches": list(data.command_watches or []),
        "mission_start_commands": list(
            data.mission_start_commands or []
        ),
        "skip_attempts": list(data.skip_attempts or []),
        "mission_command": _held_command_summary(
            data.mission_command
        ),
    }


def _held_command_summary(command: Any) -> dict[str, Any] | None:
    """RoombaData.mission_command without its region ids."""
    if not isinstance(command, dict):
        return None
    regions = command.get("regions")
    return {
        "command": command.get("command"),
        "initiator": command.get("initiator"),
        "time": command.get("time"),
        "regions": len(regions) if isinstance(regions, list) else 0,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
) -> dict[str, Any]:
    """The diagnostics, cleaned as a whole at the end.

    Why: docs/development/diagnostics.md#everything-is-cleaned-once-more-on-the-way-out
    """
    payload = await _build_diagnostics(hass, config_entry)
    # Also for an entry whose setup failed: they say why.
    payload["recent_log"] = log_ring.report(hass)
    _blid = config_entry.data.get("blid")
    return dict(_redact_values(_redact_secrets_everywhere(payload), _blid))


def _redact_secrets_everywhere(value: Any) -> Any:
    """Removes secret-shaped keys at every depth of the payload."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)
    if isinstance(value, dict):
        return {
            k: ("**REDACTED**" if _is_secret_key(k) else _redact_secrets_everywhere(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_redact_secrets_everywhere(v) for v in value]
    return value


def _prime_robot_state(data: RoombaData, _shadow_state: dict[str, Any]) -> dict[str, Any]:
    """What the robot last said about itself, by its shadows."""
    return {
        "mission": {
            k: v for k, v in (
                (_shadow_state.get("cleanMissionStatus") or {})
            ).items()
            if k in ("phase", "cycle", "error", "notReady",
                     "operatingMode", "nMssn", "mssnM", "mssnStrtTm",
                     "initiator", "sqft")
        },
        "battery": {
            k: _shadow_state.get(k)
            for k in ("batPct", "bbchg", "bbchg3")
        },
        "lifetime_stats": _shadow_state.get("bbmssn") or {},
        "error": _decoded_error(
            (_shadow_state.get("cleanMissionStatus") or {}).get("error"),
            prime=data.prime_robot is not None,
        ),
        "bin": _shadow_state.get("bin") or {},
        "dock": _shadow_state.get("dock") or {},
        "tank_present": _shadow_state.get("tankPresent"),
        "dock_identity": {
            "hw_rev": (_shadow_state.get("dock") or {}).get("hwRev"),
            "var_id": (_shadow_state.get("dock") or {}).get("varID"),
            "part_number": (_shadow_state.get("dock") or {}).get("pn"),
        },
    }


def _learned_maintenance(data: RoombaData) -> dict[str, Any] | None:
    """What the resets of the filter and the brushes taught."""
    return (
        {
            "learned_filter_hours": data.maintenance_store.learned_filter_hours,
            "learned_brush_hours":  data.maintenance_store.learned_brush_hours,
            "filter_reset_history_len": len(data.maintenance_store.filter_reset_history),
            "brush_reset_history_len":  len(data.maintenance_store.brush_reset_history),
        }
        if data.maintenance_store is not None else None
    )


def _prime_robot_profile(data: RoombaData) -> dict[str, Any] | None:
    """The battery this model has."""
    return (
        {
            "name": data.robot_profile.name,
            "battery_mah": data.robot_profile.battery_mah,
            "battery_chemistry": data.robot_profile.battery_chemistry,
            "battery_voltage": data.robot_profile.battery_voltage,
        }
        if data.robot_profile is not None else None
    )


def _prime_rooms(data: RoombaData, config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """The room names and zones known."""
    return {
        "cached_names": len(
            data.prime_room_names or {}
        ),
        "cached_name_ids": sorted(
            str(k) for k in (
                data.prime_room_names or {}
            )
        ),
        "zones_per_map_metadata": "not stored on runtime data",
        "discovered_zone_ids": sorted(
            str(z) for z in (
                (getattr(config_entry, "options", None) or {}).get(
                    "discovered_zone_ids", ()
                )
            )
        ),
    }


def _prime_status_coordinator(data: RoombaData) -> dict[str, Any]:
    """Whether the robot's state arrives."""
    status_coordinator = data.prime_status_coordinator
    return {
        "started": status_coordinator is not None,
        "last_update_success": (status_coordinator.last_update_success if status_coordinator is not None else None),
        "named_shadows_seeded": (
            sorted((status_coordinator.data or {}).keys())
            if status_coordinator is not None and status_coordinator.data is not None
            else []
        ),
    }


def _prime_region_names(data: RoombaData) -> dict[str, Any]:
    """Every source of a room's name."""
    # Three sources: the map for rooms, its `cleanZones` for zones, the last command.
    return {
        "merged": dict(data.prime_room_names or {}),
        # By number, as a map id holds the robot's.
        "by_map": dict(enumerate(prime_names_by_map(data).values(), 1)),
        "from_last_command": _safe_region_names_from_command(data),
        "former": dict(data.prime_former_room_names or {}),
    }


def _prime_mission_coordinator(data: RoombaData) -> dict[str, Any]:
    """Whether the mission's events arrive."""
    mission_coordinator = data.prime_coordinator
    return {
        "started": mission_coordinator is not None,
        "last_update_success": (mission_coordinator.last_update_success if mission_coordinator is not None else None),
        "has_mission_data": (
            mission_coordinator is not None and mission_coordinator.data is not None
        ),
        # Why: docs/development/diagnostics.md#how-to-read-it
        "mission_data_shape": _shape_of(
            mission_coordinator.data if mission_coordinator is not None else None
        ),
        "mission_data_note": (
            "the timeline arrives by push and is not persisted; "
            "empty until the robot runs a mission after startup"
            if mission_coordinator is not None
            and mission_coordinator.data is None
            else None
        ),
    }


def _classic_smart_map(data: RoombaData, state: dict[str, Any]) -> dict[str, Any]:
    """The Smart Map: ids, versions, and the commands sent to it."""
    return {
        "map_upload_allowed": state.get("mapUploadAllowed"),
        "pmap_learning_allowed": state.get("pmapLearningAllowed"),
        "not_ready_raw": state.get("cleanMissionStatus", {}).get("notReady"),
        # Read nowhere else: whether a robot reports its own progress here is open.
        "mission_telemetry": state.get("missionTelemetry"),
        "mssn_nav_stats": _nav_stats_with_provenance(state),
        "pmap_ids": [
            next(iter(p)) for p in state.get("pmaps", []) if p
        ],
        # A start with the version of another map is refused with error 224.
        "pmap_versions": {
            str(next(iter(p))): str(p[next(iter(p))])
            for p in state.get("pmaps", [])
            if isinstance(p, dict) and p
        },
        # Why: docs/development/diagnostics.md#how-to-read-it
        "version_for_room_commands": _room_command_versions(data, state),
        "last_command_summary": {
            "command": state.get("lastCommand", {}).get("command"),
            "pmap_id": state.get("lastCommand", {}).get("pmap_id"),
            "user_pmapv_id": state.get("lastCommand", {}).get("user_pmapv_id"),
            "initiator": state.get("lastCommand", {}).get("initiator"),
            "region_ids": [
                r.get("region_id")
                for r in (state.get("lastCommand", {}).get("regions") or [])
            ],
            "params": _mode_params(state.get("lastCommand", {}).get("params")),
            "region_params": [
                _mode_params(r.get("params"))
                for r in (state.get("lastCommand", {}).get("regions") or [])
                if isinstance(r, dict)
            ],
        },
        # How the app stores a clean of the whole home.
        "clean_schedule2_whole_home": [
            {
                "command": cmd.get("command"),
                "params": _mode_params(cmd.get("params")),
            }
            for entry in state.get("cleanSchedule2", [])
            if (cmd := schedule2_command(entry)) is not None
            and not cmd.get("regions")
        ],
        # The versions the app itself used.
        "clean_schedule2_pmaps": [
            {
                "pmap_id": cmd.get("pmap_id"),
                "user_pmapv_id": cmd.get("user_pmapv_id"),
                "region_ids": [
                    r.get("region_id") if isinstance(r, dict) else r
                    for r in (cmd.get("regions") or [])
                ],
            }
            for entry in state.get("cleanSchedule2", [])
            if (cmd := schedule2_command(entry)) is not None and cmd.get("pmap_id")
        ],
    }


def _classic_robot_profile(data: RoombaData) -> dict[str, Any] | None:
    """The battery this model has, and how it counts capacity."""
    return (
        {
            "name": data.robot_profile.name,
            "battery_mah": data.robot_profile.battery_mah,
            "battery_chemistry": data.robot_profile.battery_chemistry,
            "battery_voltage": data.robot_profile.battery_voltage,
            "estcap_scale_liion": data.robot_profile.estcap_scale_liion,
            "estcap_scale_nimh": data.robot_profile.estcap_scale_nimh,
        }
        if data.robot_profile is not None else None
    )


def _classic_map(
    data: RoombaData, config_entry: RoombaConfigEntry, state: dict[str, Any]
) -> dict[str, Any]:
    """The map: what draws it and what it was drawn from."""
    map_diag: dict[str, Any] = {
        "capability": data.map_capability.value,
        "sent_commands": _sent_commands(data),
        "active_map_versions": _active_map_versions(data, state),
        "position_chain": _position_chain(data, config_entry.options),
        "obstacle_review": (
            review.diagnostics()
            if (review := data.obstacle_review) is not None
            else None
        ),
        "field_evidence": _field_evidence(data),
    }
    if data.renderer is not None:
        map_diag["renderer"] = data.renderer.diagnostic_info()
        # Why: docs/development/diagnostics.md#positions-only-with-debug-logging
        if data.renderer.point_count > 0:
            if _debug_logging_on():
                map_diag["last_mission_trajectory_mm"] = data.renderer.points_mm
            else:
                map_diag["last_mission_trajectory_mm"] = (
                    "withheld: turn on debug logging for Roomba+ to include it"
                )
    _outline = data.outline_store
    if _outline is not None:
        map_diag["outline_store"] = {
            "mission_count": _outline.mission_count,
            "contour_point_count": _outline.contour_point_count,
            "ready": _outline.ready,
        }
    return map_diag


def _classic_rooms(data: RoombaData, config_entry: RoombaConfigEntry) -> dict[str, Any]:
    """The rooms: tracked, divided, and laid out."""
    room_diag: dict[str, Any] = {"available": data.room_seg_store is not None}
    room_diag["tracking"] = _room_tracking_summary(data)
    room_diag["last_mission_room_events"] = _last_mission_room_events(data)
    if data.room_seg_store is not None:
        room_diag.update(data.room_seg_store.diagnostic_info(
            grid_cell_count=(
                len(data.grid_store.cells)
                if data.grid_store is not None else None
            ),
        ))
        room_diag["layout"] = layout_diagnostics(
            data.room_seg_store,
            data.trajectory_store,
            wall_mm=10.0 * float(config_entry.options.get(
                CONF_WALL_THICKNESS_CM, DEFAULT_WALL_THICKNESS_CM
            )),
            door_mm=10.0 * float(config_entry.options.get(
                CONF_DOOR_WIDTH_CM, DEFAULT_DOOR_WIDTH_CM
            )),
        )
    return room_diag


async def _prime_diagnostics(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, data: RoombaData
) -> dict[str, Any]:
    """The diagnostics of a robot that is reached through the cloud."""
    _shadow_state = _state_from_shadows(data)
    return {
        "integration": DOMAIN,
        "version": config_entry.version,
        "title": config_entry.title,
        "connection_type": data.connection_type.value,
        "config": async_redact_data(dict(config_entry.data), _CLOUD_REDACT),
        "options": async_redact_data(dict(config_entry.options), _CLOUD_REDACT),
        "cloud_account": cloud_account_diagnostics(hass, config_entry.entry_id),
        "prime": {
            "household_id_resolved": data.prime_household_id is not None,
            "token_expiry": _prime_token_expiry(data),
            "mqtt_reconnects": _prime_reconnect_log(data),
            "serial_info_resolved": data.prime_serial_info is not None,
            "model_sku": getattr(data.prime_serial_info, "sku", None),
            "family": getattr(data.prime_serial_info, "family", None),
            # The serial number is left out: it identifies the device.
        },
        "sent_commands": _sent_commands(data),
        "field_evidence": _field_evidence(data),
        "active_map_versions": _active_map_versions(data),
        "position_chain": _position_chain(data, config_entry.options),
        "missions_with_traversals": _missions_with_traversals(data),
        "nav_telemetry": _nav_stats_with_provenance(
            _shadow_state
        ) or {},
        "withheld_features": _withheld_features(
            config_entry, _shadow_state
        ),
        "robot_capabilities": _capabilities(config_entry),
        **_prime_robot_state(data, _shadow_state),
        "capability": data.map_capability.value,
        "learned_maintenance": _learned_maintenance(data),
        "robot_profile": _prime_robot_profile(data),
        "detected_pad": _shadow_state.get("detectedPad"),
        "capabilities_raw": {
            "cap": _shadow_state.get("cap"),
            "sku": _shadow_state.get("sku"),
        },
        "room_tracking": _room_tracking_summary(data),
        "battery_clock": _battery_clock_summary(data),
        "mission_estimates": _mission_estimates_summary(data),
        "cloud": _cloud_diag(data),
        "map_picture": _shadow_map_picture(data),
        "rooms": _prime_rooms(data, config_entry),
        "shadows": _prime_shadow_dump(data),
        "status_coordinator": _prime_status_coordinator(data),
        "push_freshness": _push_freshness(data),
        # Why: docs/development/diagnostics.md#how-to-read-it
        "irbt_topic_prefix_present": bool(
            getattr(data.prime_robot, "_irbt_topic_prefix", None)
        ) if data.prime_robot is not None else None,
        # Yes or no, since the addresses themselves are withheld.
        "topic_prefix_matches_robot_deployment": _prefix_matches_deployment(
            data.prime_robot
        ),
        "robot_cloud_connection": _robot_cloud_connection(data),
        "stores": _prime_store_summary(data),
        "consumable_parts": _parts_report(data),
        "maintenance": _maintenance_report(data),
        "live_map": data.live_map_stats,

        "region_names": _prime_region_names(data),

        "room_last_settings": _prime_room_last_settings(config_entry, hass),
        # What the marker is drawn from; `live_map` counts what arrived.
        "trail_points": len(data.prime_positions),
        "trail_last_point": _withheld_unless_debug(
            data.prime_positions[-1] if data.prime_positions else None
        ),
        "capabilities": _prime_capability_report(config_entry),
        "mission_status": _prime_mission_status(config_entry),
        # From the cloud: the shadows hold no usable schedule.
        "prime_schedules": await _prime_schedule_summary(data),
        "prime_time_estimates": _prime_time_estimates_summary(data),

        "vendor_capabilities": _vendor_capabilities(config_entry),
        "never_succeeded": _structural_diagnostics(),
        "warnings": {
            "core_roomba_integration_also_active": any(
                entry.domain == "roomba"
                for entry in hass.config_entries.async_entries()
                if entry.state.value == "loaded"
            ),
        },

        "favourites": await _favourites_diagnostics(data, config_entry),
        "mission_coordinator": _prime_mission_coordinator(data),
    }


async def _classic_diagnostics(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, data: RoombaData
) -> dict[str, Any]:
    """The diagnostics of a robot that is reached on the local network."""
    roomba = data.roomba
    if roomba is None:  # pragma: no cover - CLOUD_ONLY returned above
        raise RuntimeError(
            "Classic diagnostics reached with no local robot -- the "
            "CLOUD_ONLY branch in _build_diagnostics should have returned"
        )
    state = roomba_reported_state(roomba)

    core_roomba_active = any(
        e.domain == "roomba"
        for e in hass.config_entries.async_entries()
        if e.state.value == "loaded"
    )

    diag: dict[str, Any] = {
        "integration": DOMAIN,
        "version": config_entry.version,
        "title": config_entry.title,

        "config": async_redact_data(dict(config_entry.data), _CLOUD_REDACT),
        "options": async_redact_data(dict(config_entry.options), _CLOUD_REDACT),

        "connection_type": data.connection_type.value,
        "push_freshness": _push_freshness(data),
        "connection": {
            "connected": roomba.connected,
            "current_state": roomba.current_state,
            "error_code": roomba.error_code,
            "error_message": roomba.error_message,
        },

        "error": {
            "error_code": roomba.error_code,
            "error_message": (
                (error_label(roomba.error_code, prime=False, sku=state.get("sku"))
                 if roomba.error_code else None)
                or roomba.error_message
            ),
        },

        "device": {
            "sku": state.get("sku"),
            "software_version": state.get("softwareVer"),
            "hardware_revision": state.get("hardwareRev"),
            "battery_type": state.get("batteryType"),
            "capabilities": state.get("cap", {}),
            # Navigation, connection and motion; missing on a 900-series.
            "sub_module_sw_versions": state.get("subModSwVer"),
        },

        "mission": state.get("cleanMissionStatus", {}),

        "smart_map": _classic_smart_map(data, state),

        "lifetime_stats": {
            "bbrun": state.get("bbrun") or {},
            "bbmssn": state.get("bbmssn") or {},
            "bbchg3": state.get("bbchg3") or {},
            # Contacts at the dock.
            "bbchg": state.get("bbchg") or {},
        },

        # In full: which fields a robot fills differs, and most are 0 at the dock.
        "nav_telemetry": _nav_stats_with_provenance(state) or {},

        # They name the dock model, as `dock_hw{N}_var{M}` in the firmware.
        "dock_identity": {
            "hw_rev": (state.get("dock") or {}).get("hwRev"),
            "var_id": (state.get("dock") or {}).get("varID"),
            "part_number": (state.get("dock") or {}).get("pn"),
            "fw_version": (state.get("dock") or {}).get("fwVer"),
        },

        "robot_profile": _classic_robot_profile(data),

        "learned_maintenance": _learned_maintenance(data),

        "maintenance": _maintenance_report(data),

        # Why: docs/development/diagnostics.md#positions-only-with-debug-logging
        "position": _withheld_unless_debug(state.get("pose")),

        "bin": state.get("bin"),
        "dock": state.get("dock"),

        "map": _classic_map(data, config_entry, state),
        "rooms": _classic_rooms(data, config_entry),
        # Only a Classic robot's level is carried forward.
        "battery_clock": _battery_clock_summary(data),
        "mission_estimates": _mission_estimates_summary(data),
        "never_succeeded": _structural_diagnostics(),
        "withheld_features": _withheld_features(config_entry, state),
        "robot_capabilities": _capabilities(config_entry),
        "vendor_capabilities": _vendor_capabilities(config_entry),
        "favourites": await _favourites_diagnostics(
            loaded_data(config_entry), config_entry
        ),

        "cloud": _cloud_diag(data),
        "cloud_account": cloud_account_diagnostics(hass, config_entry.entry_id),

        # For models nobody knows yet.
        "master_state_keys": sorted(state.keys()),

        "warnings": {
            "core_roomba_integration_also_active": core_roomba_active,
        },
    }

    return diag


async def _build_diagnostics(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
) -> dict[str, Any]:
    """The file before it is cleaned."""

    # Why: docs/development/diagnostics.md#a-section-says-why-it-is-empty
    data = loaded_data(config_entry)
    if data is None:
        return {
            "setup": "not set up",
            "state": str(getattr(config_entry, "state", "")),
            "reason": getattr(config_entry, "reason", None),
            "entry": {
                "version": config_entry.version,
                "minor_version": config_entry.minor_version,
                "data": async_redact_data(dict(config_entry.data), _CLOUD_REDACT),
                "options": async_redact_data(dict(config_entry.options), _CLOUD_REDACT),
            },
        }

    if data.connection_type is ConnectionType.CLOUD_ONLY:
        return await _prime_diagnostics(hass, config_entry, data)
    return await _classic_diagnostics(hass, config_entry, data)
