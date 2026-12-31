"""The maps of a robot, in one form each: as the iRobot cloud describes them for a Classic robot,
and as the two kinds of robot list their own.

Read their attributes: mypy finds a wrong name. Only this module knows the keys.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: The angles of a map: turned in the app, and as the robot saved it.
ORIENTATION_KEYS = ("user_orientation_rad", "robot_orientation_rad")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _records(value: Any) -> list[Mapping[str, Any]]:
    return [record for record in value if isinstance(record, Mapping)] if isinstance(value, list) else []


def _id(*values: Any) -> str:
    """The first that is not empty."""
    return next((str(value) for value in values if value), "")


def _seconds(room: Mapping[str, Any], *, two_passes: bool) -> int | None:
    """The estimate for this number of passes, None while the cloud does not trust it."""
    found = [
        entry.get("estimate") for entry in _records(room.get("time_estimates"))
        if entry.get("confidence") == "GOOD_CONFIDENCE"
        and _mapping(entry.get("params")).get("twoPass") is two_passes
    ]
    return next((sec for sec in reversed(found) if isinstance(sec, int)), None)


def _whole(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class MapRegion:
    """A room or a zone of a cloud map. The account decides which key has the id."""

    id: str = ""
    name: str = ""
    kind: str = "default"               # "kitchen", "couch", …
    map_id: str = ""
    #: How long the cloud thinks a room takes; None where it is not sure yet.
    one_pass_sec: int | None = None
    two_pass_sec: int | None = None
    #: As the cloud sent it, for the diagnostics.
    sent: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def room(cls, raw: Mapping[str, Any], map_id: str = "") -> MapRegion:
        return cls(
            id=_id(raw.get("region_id"), raw.get("id")),
            name=str(raw.get("name") or ""),
            kind=str(raw.get("region_type") or "default"),
            map_id=map_id,
            one_pass_sec=_seconds(raw, two_passes=False),
            two_pass_sec=_seconds(raw, two_passes=True),
            sent=raw,
        )

    @classmethod
    def zone(cls, raw: Mapping[str, Any], map_id: str = "") -> MapRegion:
        return cls(
            id=_id(raw.get("zone_id"), raw.get("id"), raw.get("region_id")),
            name=str(raw.get("name") or ""),
            kind=str(raw.get("zone_type") or "default"),
            map_id=map_id,
            sent=raw,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class CloudMap:
    """One map of the account."""

    id: str = ""
    name: str | None = None
    #: The version a room command must carry.
    version: str | None = None
    user_version: str | None = None     # the one the user made last
    robot_version: str | None = None    # the one the robot saved itself
    made_by_user: bool = False          # whether the user made `version`
    #: Orders the maps by their last change; "" where it cannot be told.
    changed: str = ""
    learned_percent: int | None = None
    regions: tuple[MapRegion, ...] = ()
    zones: tuple[MapRegion, ...] = ()
    #: As the cloud sent it, for the diagnostics.
    sent: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def read(cls, raw: Any) -> CloudMap:
        """From one record. The version has several places, by firmware and account.

        Why: docs/development/cloud-data.md#which-version
        """
        raw = _mapping(raw)
        details, current, header = _parts(raw)
        user_version = raw.get("user_pmapv_id") or current.get("last_user_pmapv_id")
        version = _committed_version(raw, current)
        map_id = _id(current.get("pmap_id"), raw.get("pmap_id"))
        return cls(
            id=map_id,
            name=str(header["name"]) if header.get("name") else None,
            version=version,
            user_version=str(user_version) if user_version else None,
            robot_version=_id(raw.get("robot_pmapv_id")) or None,
            made_by_user=version is not None and (
                current.get("creator") == "user"
                or version in (raw.get("user_pmapv_id"), current.get("last_user_pmapv_id"))
            ),
            # Without its details the record has no rooms, so it cannot be the active map.
            changed=_id(
                current.get("last_user_pmapv_id"), current.get("active_pmapv_id"), raw.get("active_pmapv_id")
            ) if current.get("pmap_id") else "",
            learned_percent=_whole(header.get("learning_percentage")),
            regions=tuple(MapRegion.room(region, map_id) for region in _records(details.get("regions"))),
            zones=tuple(MapRegion.zone(zone, map_id) for zone in _records(details.get("zones"))),
            sent=raw,
        )


def _parts(raw: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    """What the record says of its active version: all of it, the version itself, the header."""
    details = _mapping(raw.get("active_pmapv_details"))
    return details, _mapping(details.get("active_pmapv")), _mapping(details.get("map_header"))


def _committed_version(raw: Mapping[str, Any], current: Mapping[str, Any]) -> str | None:
    """The active version, unless the robot made it: then the user's last one, if there is one."""
    active = current.get("active_pmapv_id") or current.get("pmapv_id") or raw.get("active_pmapv_id")
    creator = current.get("creator")
    robot_made = creator == "robot" or (
        creator == "cloud" and bool(active) and active == raw.get("robot_pmapv_id")
    )
    return _id(
        None if robot_made else active, raw.get("user_pmapv_id"), current.get("last_user_pmapv_id"), active
    ) or None


def read_maps(records: Any) -> list[CloudMap]:
    """The maps in the cloud's order, each once, without those that have no id."""
    found: dict[str, CloudMap] = {}
    for raw in _records(records):
        cloud_map = CloudMap.read(raw)
        if cloud_map.id:
            found.setdefault(cloud_map.id, cloud_map)
    return list(found.values())


def cloud_maps(cloud_data: Any) -> list[CloudMap]:
    """The maps in what the cloud said last."""
    return read_maps(_mapping(cloud_data).get("pmaps"))


def cloud_map_of(cloud_data: Any, map_id: str | None) -> CloudMap | None:
    """The map with this id, or None."""
    return next((cloud_map for cloud_map in cloud_maps(cloud_data) if cloud_map.id == map_id), None)


def newest_map(maps: Iterable[CloudMap]) -> CloudMap | None:
    """The map with the newest version: edited last, not where the robot is.

    Why: docs/development/cloud-data.md#which-map
    """
    dated = [cloud_map for cloud_map in maps if cloud_map.changed]
    return max(dated, key=lambda cloud_map: cloud_map.changed, default=None)


def user_map_versions(cloud_data: Any) -> dict[str, str]:
    """{map: the version the user made last}. A new one says that rooms were renamed or divided."""
    return {
        cloud_map.id: cloud_map.user_version
        for cloud_map in cloud_maps(cloud_data) if cloud_map.user_version
    }


def version_report(cloud_data: Any) -> list[dict[str, Any]]:
    """All versions of all maps, for the diagnostics. Ids and times only."""
    report: list[dict[str, Any]] = []
    for raw in _records(_mapping(cloud_data).get("pmaps")):
        details, current, header = _parts(raw)
        cloud_map = CloudMap.read(raw)
        report.append({
            "pmap_id": cloud_map.id or None,
            "state": raw.get("state"),
            "root": {
                key: raw.get(key)
                for key in ("active_pmapv_id", "user_pmapv_id", "robot_pmapv_id", "last_pmapv_ts")
            },
            "active_pmapv": {
                key: current.get(key)
                for key in (
                    "pmapv_id", "active_pmapv_id", "last_user_pmapv_id",
                    "last_user_ts", "proc_state", "creator", "create_time",
                )
            },
            "committed_version_used": cloud_map.version,
            # How far the map is turned in the app.
            # Why: docs/development/cloud-data.md#the-robot-answers-in-the-map-it-saved-itself
            "orientation_rad": (
                {key: header.get(key) for key in ORIENTATION_KEYS}
                if isinstance(details.get("map_header"), Mapping) else None
            ),
        })
    return report


def robot_maps(state: Mapping[str, Any] | None) -> dict[str, str]:
    """{map: version} of the maps a Classic robot has stored, in its order."""
    return {
        str(map_id): str(version or "")
        for entry in _records(_mapping(state).get("pmaps"))
        for map_id, version in entry.items()
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class PrimeMap:
    """A map in the list of a Prime robot, or in the cloud's list of versions."""

    id: str = ""
    version: str | None = None          # as the robot writes it
    active_version: str | None = None   # as the cloud writes it


def prime_maps(shadow: Any) -> list[PrimeMap] | None:
    """The maps in `ro-currentstate`; None while the robot has not listed any."""
    listed = _mapping(shadow).get("p2maps")
    if not isinstance(listed, list):
        return None
    return [
        PrimeMap(
            id=_id(entry.get("p2map_id")),
            version=_id(entry.get("p2mapv_id")) or None,
            active_version=_id(entry.get("active_p2mapv_id"), entry.get("last_p2mapv_ts")) or None,
        )
        for entry in _records(listed)
    ]
