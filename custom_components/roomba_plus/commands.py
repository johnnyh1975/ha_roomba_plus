"""Every start and region command is built here, for both generations, so that
each path has every rule (`scripts/check_command_path_parity.py`).

Without Home Assistant or a robot: the caller resolves the map version and the
select's choice, and sends. A pure zone command has no map version.

Why: docs/development/room-commands.md#before-you-change-something
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

#: The id prefix that marks a Classic or Prime zone in a region list.
ZID_PREFIX = "zid_"


def split_region_id(region_id: str) -> tuple[str, bool]:
    """The bare id and whether `region_id` names a zone."""
    if region_id.startswith(ZID_PREFIX):
        return region_id[len(ZID_PREFIX):], True
    return region_id, False


def per_region(values: Sequence[Any] | None, index: int) -> Any:
    """One region's setting; None where the caller said nothing, which leaves the
    robot's own.
    """
    if not values or index >= len(values):
        return None
    return values[index]


#: The operating mode of a region that only mops (CLEANING_MODES_PRIME).
_MOP_ONLY = 4


def region_suction(
    count: int,
    given: Sequence[int | None] | None,
    modes: Sequence[int | None],
    chosen: int | None,
) -> list[int | None] | None:
    """The suction level of each of `count` regions, or None for none: the caller's,
    else `chosen`. None for a region that only mops, as the app sends it.

    Why: docs/development/room-commands.md#the-callers-choice-wins-then-the-select-then-the-robots-own
    """
    levels = [
        None if per_region(modes, index) == _MOP_ONLY
        else (level if (level := per_region(given, index)) is not None else chosen)
        for index in range(count)
    ]
    return levels if any(level is not None for level in levels) else None


def top_suction(modes: Sequence[int | None], chosen: int | None) -> int | None:
    """The level at the top of a start's `params`: the one picked in Home Assistant.
    None without one, and when every region only mops.
    """
    if chosen is None or (modes and all(mode == _MOP_ONLY for mode in modes)):
        return None
    return chosen


def region_modes(
    count: int, operating_mode: Sequence[int | None] | None, selected: int | None
) -> list[int | None]:
    """The cleaning mode of each of `count` regions: the caller's, one value for all,
    the select's, or None for the robot's own.

    Why: docs/development/room-commands.md#the-callers-choice-wins-then-the-select-then-the-robots-own
    """
    modes: list[int | None] = []
    for index in range(count):
        mode = per_region(operating_mode, index)
        if mode is None and operating_mode and len(operating_mode) == 1:
            mode = operating_mode[0]
        modes.append(mode if mode is not None else selected)
    return modes




#: Gentle mode in one room: 1 on, 0 off, from a j7+'s schedule. The setting for
#: the whole robot is GentleModeSwitch.
GENTLE_PARAM_KEY = "gentleMode"


def classic_region_start(
    regions: Sequence[tuple[str, str]],
    *,
    pmap_id: str,
    version: str | None,
    ordered: bool,
    robot_two_pass: bool,
    robot_no_auto_passes: bool,
    selected_mode: int | None,
    operating_mode: Sequence[int | None] | None = None,
    two_pass: Sequence[bool | None] | None = None,
    smart_scrub: Sequence[bool | None] | None = None,
    pad_wetness: Sequence[int | None] | None = None,
    gentle: Sequence[bool | None] | None = None,
    send_version: bool = True,
) -> dict[str, Any]:
    """The Classic `start` payload for `regions`, each `(id, "rid"|"zid")`.

    `send_version=False` is for zones: a stale version is refused with error 224, and
    none is needed. Optional fields go only when given:
    `operatingMode`, `swScrub` (1 for the strongest level with smart scrub),
    `padWetness` (`{"disposable", "reusable"}`, 1 to 3) and `gentleMode`.
    """
    modes = region_modes(len(regions), operating_mode, selected_mode)
    payload: dict[str, Any] = {
        "ordered": 1 if ordered else 0,
        "pmap_id": pmap_id,
        "regions": [],
    }
    for index, (region_id, kind) in enumerate(regions):
        # The robot ignores `twoPass` unless `noAutoPasses` is on, so a chosen number of
        # passes turns it on for the region.
        passes = per_region(two_pass, index)
        params: dict[str, Any] = {
            "noAutoPasses": True if passes is not None else robot_no_auto_passes
        }
        if modes[index] is not None:
            params["operatingMode"] = modes[index]
        scrub = per_region(smart_scrub, index)
        if scrub is not None:
            params["swScrub"] = 1 if scrub else 0
        wetness = per_region(pad_wetness, index)
        if wetness is not None:
            params["padWetness"] = {"disposable": wetness, "reusable": wetness}
        params["twoPass"] = passes if passes is not None else robot_two_pass
        soft = per_region(gentle, index)
        if soft is not None:
            params[GENTLE_PARAM_KEY] = 1 if soft else 0
        payload["regions"].append({"region_id": region_id, "type": kind, "params": params})
    zones_only = bool(regions) and all(kind == "zid" for _id, kind in regions)
    if send_version and version and not zones_only:
        payload["user_pmapv_id"] = version
    return payload


def classic_mode_start(mode: int | None) -> dict[str, Any] | None:
    """A whole-house start in `mode`, as the Classic app sends it, or
    None for a bare start."""
    return None if mode is None else {"params": {"operatingMode": mode}}


def with_fresh_version(params: dict[str, Any], fresh: str | None) -> bool:
    """Give a saved command the version its map has now; the rest stays as saved.

    Without a fresh one the saved version stays, and an empty one goes. False when
    an unconfirmed version stays, for the caller to warn about.

    Why: docs/development/room-commands.md#the-map-and-its-version
    """
    if fresh:
        params["user_pmapv_id"] = fresh
        return True
    if not params.get("user_pmapv_id"):
        params.pop("user_pmapv_id", None)
        return True
    return not params.get("pmap_id")




#: The mode that only vacuums; the app sends `padWetness` with all others.
VACUUM_ONLY_MODE = 2


def prime_pad_wetness(key: str | None, level: int | None) -> Any:
    """`padWetness` with the one key a Prime start carries, or None."""
    if key is None or level is None:
        return None
    from roombapy_prime.models.mission_control import PadWetnessParam  # noqa: PLC0415

    return (
        PadWetnessParam(pad_plate=level) if key == "padPlate"
        else PadWetnessParam(reusable=level)
    )


def region_wetness(
    count: int,
    given: Sequence[int | None] | None,
    modes: Sequence[int | None],
    chosen: int | None,
) -> list[int | None] | None:
    """The pad wetness of each of `count` regions, or None for none: the caller's,
    else `chosen`. None for a region that only vacuums.
    """
    levels = [per_region(given, index) for index in range(count)]
    if chosen is not None:
        levels = [
            level if level is not None
            else (None if per_region(modes, index) == VACUUM_ONLY_MODE else chosen)
            for index, level in enumerate(levels)
        ]
    return levels if any(level is not None for level in levels) else None


def top_pad_wetness(
    modes: Sequence[int | None], levels: Sequence[int | None] | None
) -> int | None:
    """The wetness at the top of a start's `params`: the one all regions that may mop
    share, else None, since it would reach one without a level.
    """
    wet = {
        per_region(levels, index) for index, mode in enumerate(modes)
        if mode != VACUUM_ONLY_MODE
    }
    return wet.pop() if len(wet) == 1 else None


def prime_region_params(
    index: int,
    *,
    mode: int | None,
    two_pass: Sequence[bool | None] | None,
    suction_level: Sequence[int | None] | None,
    smart_scrub: Sequence[bool | None] | None,
    pad_wetness: Sequence[int | None] | None = None,
    wetness_key: str | None = None,
) -> Any:
    """A region's `CommandParams`, or None when nothing is set."""
    from roombapy_prime.models.mission_control import CommandParams  # noqa: PLC0415

    fields: dict[str, Any] = {}
    if mode is not None:
        fields["operating_mode"] = mode
    scrub = per_region(smart_scrub, index)
    if scrub is not None:
        fields["scrub"] = 1 if scrub else 0
    passes = per_region(two_pass, index)
    if passes is not None:
        fields["two_pass"] = passes
    suction = per_region(suction_level, index)
    if suction is not None:
        fields["suction_level"] = suction
    # Not for a region that only vacuums.
    wetness = per_region(pad_wetness, index) if mode != VACUUM_ONLY_MODE else None
    if (param := prime_pad_wetness(wetness_key, wetness)) is not None:
        fields["pad_wetness"] = param
    return CommandParams(**fields) if fields else None


def prime_region_start(
    region_ids: Sequence[str],
    *,
    blid: str,
    p2map_id: str,
    ordered: bool,
    operating_mode: Sequence[int | None] | None = None,
    two_pass: Sequence[bool | None] | None = None,
    suction_level: Sequence[int | None] | None = None,
    smart_scrub: Sequence[bool | None] | None = None,
    top_suction_level: int | None = None,
    pad_wetness: Sequence[int | None] | None = None,
    wetness_key: str | None = None,
) -> Any:
    """The Prime region `start` as a `RoutineCommand`; `operating_mode` is each
    region's, the select's choice already in it.

    `initiator` must be `rmtApp`: the robot acknowledges anything else and ignores
    it. An id with `zid_` is a zone.
    """
    from roombapy_prime.models.mission_control import (  # noqa: PLC0415
        CommandParams,
        MissionCommandType,
        Region,
        RegionType,
        RoutineCommand,
    )

    modes = region_modes(len(region_ids), operating_mode, None)
    regions = []
    for index, raw in enumerate(region_ids):
        region_id, is_zone = split_region_id(raw)
        regions.append(Region(
            region_id=region_id,
            region_type=RegionType.ZID if is_zone else RegionType.RID,
            params=prime_region_params(
                index, mode=modes[index], two_pass=two_pass,
                suction_level=suction_level, smart_scrub=smart_scrub,
                pad_wetness=pad_wetness, wetness_key=wetness_key,
            ),
        ))
    top: dict[str, Any] = {}
    if top_suction_level is not None:
        top["suction_level"] = top_suction_level
    top_wetness = prime_pad_wetness(wetness_key, top_pad_wetness(modes, pad_wetness))
    if top_wetness is not None:
        top["pad_wetness"] = top_wetness
    return RoutineCommand(
        command_type=MissionCommandType.START,
        asset_id=blid,
        initiator="rmtApp",
        map_id=p2map_id,
        ordered=1 if ordered else 0,
        params=CommandParams(**top) if top else None,
        regions=regions,
    )
