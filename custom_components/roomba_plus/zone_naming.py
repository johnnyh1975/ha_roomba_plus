"""The names of rooms and zones. Plain functions, for every platform."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from typing import Any

from .const import CONF_SMART_ZONE_HIDDEN, extract_region_id


def collect_region_ids(
    vacuum_state: Mapping[str, Any], options: Mapping[str, Any],
) -> list[str]:
    """All region ids the robot or the options know. Whatever has another form is left out.

    The options keep them while the app has the local connection.
    """
    region_ids: set[str] = set()

    for entry in vacuum_state.get("cleanSchedule2") or []:
        if not isinstance(entry, dict):
            continue
        cmd = entry.get("cmd") or {}
        if not isinstance(cmd, dict):
            continue
        regions = cmd.get("regions")
        if not isinstance(regions, list):
            continue
        for region in regions:
            rid = extract_region_id(region)
            if rid:
                region_ids.add(rid)

    last = vacuum_state.get("lastCommand") or {}
    if isinstance(last, dict):
        regions = last.get("regions")
        if isinstance(regions, list):
            for region in regions:
                rid = extract_region_id(region)
                if rid:
                    region_ids.add(rid)

    # A stored None is no list.
    persisted = options.get("discovered_zone_ids") or []
    if isinstance(persisted, list):
        region_ids.update(str(p) for p in persisted if p)

    return sorted(region_ids, key=lambda x: x.zfill(4))


def unlabelled_zone_ids(
    vacuum_state: Mapping[str, Any], options: Mapping[str, Any],
) -> list[str]:
    """The ids without a name of the user, without hidden ones. The older labels count too."""
    zone_data = options.get("smart_zone_data") or {}
    labels = options.get("smart_zone_labels") or {}
    hidden_ids = options.get(CONF_SMART_ZONE_HIDDEN) or []
    named = set(zone_data) | set(labels)
    return [
        rid for rid in collect_region_ids(vacuum_state, options)
        if rid not in named and rid not in hidden_ids
    ]


def resolve_zone_name(
    region_id: str,
    aliases: dict[str, str],
    cloud_name: str | None,
    local_name: str | None,
    labels: dict[str, str],
) -> str:
    """The name of a room or zone. The first of these:

    the alias of the user, the name in the account, a name typed in here, an old label, "Zone <id>".
    """
    return (
        aliases.get(region_id)
        or cloud_name
        or local_name
        or labels.get(region_id)
        or f"Zone {region_id}"
    )


def classic_zone_name(
    zone_id: str, cloud_name: str | None, options: Mapping[str, Any],
    room_ids: Iterable[str],
) -> str | None:
    """The name of a Classic zone, None when hidden.

    A room can have the same number. Then the settings made here are the room's, and the zone goes by the account's name.
    """
    cloud = cloud_name if cloud_name and cloud_name != zone_id else None
    if zone_id in {str(r) for r in room_ids}:
        return resolve_zone_name(zone_id, {}, cloud, None, {})
    from .const import CONF_SMART_ZONE_ALIASES, CONF_SMART_ZONE_HIDDEN

    if zone_id in {str(h) for h in (options.get(CONF_SMART_ZONE_HIDDEN) or [])}:
        return None
    aliases = options.get(CONF_SMART_ZONE_ALIASES) or {}
    labels = options.get("smart_zone_labels") or {}
    zone_data = options.get("smart_zone_data") or {}
    stored = zone_data.get(zone_id) if isinstance(zone_data, dict) else None
    return resolve_zone_name(
        zone_id,
        aliases if isinstance(aliases, dict) else {},
        cloud,
        stored.get("name") if isinstance(stored, dict) else None,
        labels if isinstance(labels, dict) else {},
    )


def classic_region_names(
    regions: list[dict[str, Any]], zones: list[dict[str, Any]],
    options: Mapping[str, Any],
) -> list[tuple[str, str, str]]:
    """[(id, name, "rid" or "zid")] as the room select lists them, without hidden ones.

    Why: docs/development/room-commands.md#the-name-shown-is-the-name-understood
    """
    from .const import CONF_SMART_ZONE_ALIASES, CONF_SMART_ZONE_HIDDEN

    aliases = options.get(CONF_SMART_ZONE_ALIASES) or {}
    hidden = {str(h) for h in (options.get(CONF_SMART_ZONE_HIDDEN) or [])}
    labels = options.get("smart_zone_labels") or {}
    zone_data = options.get("smart_zone_data") or {}
    out: list[tuple[str, str, str]] = []
    room_ids = {
        str(next((r[k] for k in ("id", "region_id") if r.get(k)), ""))
        for r in regions if isinstance(r, dict)
    }
    for source, kind, keys in (
        (regions, "rid", ("id", "region_id")), (zones, "zid", ("zone_id", "id")),
    ):
        for item in source:
            if not isinstance(item, dict):
                continue
            rid = str(next((item[k] for k in keys if item.get(k)), "") or "")
            if not rid:
                continue
            # A name that is only the id is none.
            cloud_name = item.get("name") or None
            if cloud_name == rid:
                cloud_name = None
            if kind == "zid":
                zone_name = classic_zone_name(rid, cloud_name, options, room_ids)
                if zone_name is not None:
                    out.append((rid, zone_name, kind))
                continue
            if rid in hidden:
                continue
            stored = zone_data.get(rid) if isinstance(zone_data, dict) else None
            out.append((rid, resolve_zone_name(
                rid,
                aliases if isinstance(aliases, dict) else {},
                cloud_name,
                stored.get("name") if isinstance(stored, dict) else None,
                labels if isinstance(labels, dict) else {},
            ), kind))
    return out


def map_room_label(
    region_id: str, cloud_name: str | None, options: Mapping[str, Any]
) -> str:
    """What is written into a room of the map: its name, else the bare number.

    The number is how one finds out which room to name.
    """
    from .const import CONF_SMART_ZONE_ALIASES

    aliases = options.get(CONF_SMART_ZONE_ALIASES) or {}
    zone_data = options.get("smart_zone_data") or {}
    labels = options.get("smart_zone_labels") or {}
    entry = zone_data.get(region_id)
    local_name = entry.get("name") if isinstance(entry, dict) else None
    return (
        (aliases.get(region_id) if isinstance(aliases, dict) else None)
        or cloud_name
        or local_name
        or (labels.get(region_id) if isinstance(labels, dict) else None)
        or region_id
    )


def room_display_name(
    region_id: str, cloud_name: str | None, options: Mapping[str, Any]
) -> str:
    """The name of a room in the attributes of a map, the same as in the select: the card compares them."""
    from .const import CONF_SMART_ZONE_ALIASES

    aliases = options.get(CONF_SMART_ZONE_ALIASES) or {}
    zone_data = options.get("smart_zone_data") or {}
    labels = options.get("smart_zone_labels") or {}
    entry = zone_data.get(region_id) if isinstance(zone_data, dict) else None
    local_name = entry.get("name") if isinstance(entry, dict) else None
    return resolve_zone_name(
        region_id,
        aliases if isinstance(aliases, dict) else {},
        cloud_name if cloud_name and cloud_name != region_id else None,
        local_name,
        labels if isinstance(labels, dict) else {},
    )
