"""Every start and region command, built in one place (4.7-5).

A region start was built in nine places, each with its own rule for the
map version, the cleaning mode, zones and the robot's own settings, and
each field fix reached some of them (4.5.4, 4.6.1, 4.6.5, #254, and a
per-room mode sent as its name). The paths now keep what is theirs --
resolving names, segment ids, the zone picker, a saved favourite -- and
hand the rest to the builders here. A path added later inherits every
rule. `scripts/check_command_path_parity.py` keeps the building here.

Pure: no Home Assistant, no robot. The caller resolves the map version
(`room_cleaning.resolve_user_pmapv_id`) and the select's mode, and sends.

THE RULES, ONE PLACE EACH:

  map version   the fresh version of the map being cleaned. A pure zone
                command carries none: with one the robot answers error
                224 (field logs, 2.7.0). No version found means no key,
                never an empty one. A saved command (favourite, last
                mission) keeps its own when no fresh one is known.
  mode          the caller's per region, a single value for every
                region, then the select, then none (the robot's own).
  zones         an id with the `zid_` prefix is a zone, everywhere.
  pass settings the caller's, else the robot's own `twoPass` and
                `noAutoPasses` (Classic).
  suction       the caller's per region, else the select's level for
                every region that vacuums (Prime, 4.8-13); none on a
                region that only mops, as the app sends it.

Decisions behind the rules: claude/KONZEPT_4_7_BEFEHLSBAU.md (E1-E7).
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
    """One per-region setting, or None when the caller said nothing.

    Positional and possibly short: a missing entry means "leave the
    robot's own setting", not False, which would switch two-pass off
    for someone who had turned it on.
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
    """The suction level of each of `count` regions, or None for none.

    The caller's level per region wins; a region without one gets
    `chosen`, the select's. A region that only mops gets none: the app
    leaves the level out there (buildByValues, APK_SAUGSTUFE_RECHERCHE
    F4), also when the caller gave one for the whole run (review of
    4.9.0b5, C3), as the pad wetness is left out of a room that does not
    mop.
    """
    levels = [
        None if per_region(modes, index) == _MOP_ONLY
        else (level if (level := per_region(given, index)) is not None else chosen)
        for index in range(count)
    ]
    return levels if any(level is not None for level in levels) else None


def top_suction(modes: Sequence[int | None], chosen: int | None) -> int | None:
    """The suction level at the top of a start's `params` (4.9.0, F12):
    the one picked in Home Assistant, as the app puts its global level
    there beside each region's. None without a pick, and when every
    region only mops (buildByValues, APK_SAUGSTUFE_RECHERCHE F4)."""
    if chosen is None or (modes and all(mode == _MOP_ONLY for mode in modes)):
        return None
    return chosen


def region_modes(
    count: int, operating_mode: Sequence[int | None] | None, selected: int | None
) -> list[int | None]:
    """The cleaning mode of each of `count` regions.

    The caller's value for the region; a one-element list for every
    region (the service passes `[mode]` for one choice, and reading it
    positionally mopped the first room only, #254); then the select;
    then None, the robot's own setting. The same on both generations:
    Prime used to drop the select for a region the caller left open.
    """
    modes: list[int | None] = []
    for index in range(count):
        mode = per_region(operating_mode, index)
        if mode is None and operating_mode and len(operating_mode) == 1:
            mode = operating_mode[0]
        modes.append(mode if mode is not None else selected)
    return modes


# ── Classic ──────────────────────────────────────────────────────────────


#: The region param that carries "Careful Drive" -- the per-room option
#: (iRobot app: a room's cleaning sheet) that has the robot clean as
#: close to walls and furniture as it can without touching them. It is a
#: per-REGION flag, not a whole-robot setting (it is absent from
#: `probe_settings`). `gentleMode` was read from a real careful-on
#: schedule on a j7+ (amethyst firmware) and confirmed accepted in a live
#: region start: 1 on, 0 off, like `swScrub`. None here disables it (the
#: schedule action then refuses `careful` rather than guess a field).
CAREFUL_PARAM_KEY: str | None = "gentleMode"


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
    careful: Sequence[bool | None] | None = None,
    send_version: bool = True,
) -> dict[str, Any]:
    """The Classic `start` payload for `regions`, each `(id, "rid"|"zid")`.

    `send_version=False` is the Smart Map zone button: it has sent no
    version since 1.4.4.8, when a stale one caused error 224 and its
    absence caused nothing (KONZEPT_4_7_BEFEHLSBAU, E3).

    A region's `type` is the caller's; an id of unknown source is a
    room ("rid"), the common case. Optional fields go only when named,
    so a robot keeps what the user set on it:
      - `operatingMode`: see region_modes().
      - `swScrub`: 1 for "strength 3 with smart scrub", else 0, from a
        capture of the Classic app (posted on roomba_rest980's tracker).
      - `padWetness`: Classic `{"disposable": N, "reusable": N}`
        (1 light, 2 standard, 3 hard); Prime sends `{"padPlate": N}`,
        the same name with another shape.
      - careful drive (`CAREFUL_PARAM_KEY`): only when `careful` names it
        and the robot's field name is known; see CAREFUL_PARAM_KEY.
    """
    modes = region_modes(len(regions), operating_mode, selected_mode)
    payload: dict[str, Any] = {
        "ordered": 1 if ordered else 0,
        "pmap_id": pmap_id,
        "regions": [],
    }
    for index, (region_id, kind) in enumerate(regions):
        params: dict[str, Any] = {"noAutoPasses": robot_no_auto_passes}
        if modes[index] is not None:
            params["operatingMode"] = modes[index]
        scrub = per_region(smart_scrub, index)
        if scrub is not None:
            params["swScrub"] = 1 if scrub else 0
        wetness = per_region(pad_wetness, index)
        if wetness is not None:
            params["padWetness"] = {"disposable": wetness, "reusable": wetness}
        passes = per_region(two_pass, index)
        params["twoPass"] = passes if passes is not None else robot_two_pass
        # CAREFUL DRIVE, per region, only when the caller asked and the
        # robot's field name is known (CAREFUL_PARAM_KEY). Omitted
        # otherwise, so the robot keeps whatever it had.
        care = per_region(careful, index)
        if care is not None and CAREFUL_PARAM_KEY:
            params[CAREFUL_PARAM_KEY] = 1 if care else 0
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
    """Give a saved command the version its map has now.

    A favourite, the robot's last command or a caller's own payload
    carries the version it was made with; after a map edit the robot
    takes the start and runs nothing (error 224). `fresh` wins; without
    one the saved version stays, and an empty one goes (E2). The saved
    command is otherwise sent as it was made: a favourite is the app's.
    Returns False when the command names a map and keeps a saved version
    no fresh one confirmed, for the caller to warn about.
    """
    if fresh:
        params["user_pmapv_id"] = fresh
        return True
    if not params.get("user_pmapv_id"):
        params.pop("user_pmapv_id", None)
        return True
    return not params.get("pmap_id")


# ── Prime ────────────────────────────────────────────────────────────────


#: The Prime mode that only vacuums. The app sends `padWetness` with
#: every other mode -- both, mop only, vacuum then mop -- and never with
#: this one (APK_WISCHNAESSE_RECHERCHE F4).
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
    """The pad wetness of each of `count` regions, or None for none
    (4.9.0b3). The caller's per region wins; a region without one gets
    `chosen`, the select's pick, unless it only vacuums: the app sends
    none there (buildByValues, APK_WISCHNAESSE_RECHERCHE)."""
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
    """The wetness at the top of a start's `params`, as the app puts its
    global one there beside each region's: the one level every region
    that may mop shares, else None. A mopping region without a level
    shares none: the top one would reach it (independent review 8.12.)."""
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
    """A region's `CommandParams`, or None when nothing is set.

    None rather than an empty object: the confirmed field payload only
    ever carried params the app itself set.
    """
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
    # NOT FOR A REGION THAT ONLY VACUUMS (Card I32): the app leaves it out.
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
    """The Prime region `start` as a `RoutineCommand`.

    `top_suction_level` goes into the command's own `params` (top_suction).
    `operating_mode` is each region's mode as the caller resolved it, the
    select's pick included: unlike classic_region_start(), this builder
    takes no pick of its own (the only caller resolves it first, so one
    here was never used; mutmut, commands).

    `initiator` is `rmtApp`: without it the robot acknowledges the
    command and ignores it. The dataclass field `map_id` goes out as
    `p2map_id`. A `zid_` id is a zone (RegionType.ZID); Prime hardcoded
    RID once, and a zone was then cleaned as the room of that number.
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
