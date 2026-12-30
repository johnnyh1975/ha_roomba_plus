"""How long each room takes, learned per cleaning mode.

With an account from the cloud's timeline after each mission, without one from
what room tracking measured. Each run is logged beside the mean, so that one
mission can be taken out again.

Why: docs/development/rooms.md#how-long-a-room-takes
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .mission_record import MissionRecord
from . import capabilities
from .mission_timeline import ROOM, TimelineEvent, visits

if TYPE_CHECKING:
    from .robot_profile_store import RobotProfileStore

#: Less is a doorway or a skipped room, more a stuck robot or a lost event.
MIN_ROOM_SECONDS: float = 30.0
MAX_ROOM_SECONDS: float = 3 * 3600.0

#: Learned missions remembered, so that none counts twice: far more than the
#: cloud's list returns at once.
MAX_LEARNED_KEYS = 1000


def cleaning_mode(operating_mode: Any) -> str | None:
    """"vacuum", "mop", "vacuum_mop" or None from `operatingMode` (2, 4, 32).
    Bit 0, driving, says nothing about the job.
    """
    if isinstance(operating_mode, bool) or not isinstance(operating_mode, int):
        return None
    if operating_mode & 32 or (operating_mode & 2 and operating_mode & 4):
        return "vacuum_mop"
    if operating_mode & 4:
        return "mop"
    if operating_mode & 2:
        return "vacuum"
    return None


def _key_mode(suffix: str) -> str | None:
    """The mode a stored key stands for. Old keys carry the number itself or
    "unknown".
    """
    if suffix in ("vacuum", "mop", "vacuum_mop"):
        return suffix
    try:
        return cleaning_mode(int(suffix))
    except ValueError:
        return None


def measured_key(room: str, mode: str | None) -> str:
    return f"{room}|measured|{mode or 'unknown'}"


def remember(cache: dict[str, float], room: str, seconds: float, mode: str | None) -> None:
    """Add one run to the mean of this room and mode. Not rounded."""
    key = measured_key(room, mode)
    count_key = f"{key}|count"
    n = int(cache.get(count_key, 0) or 0)
    mean = float(cache.get(key, 0.0) or 0.0)
    if n > 0 and mean > 0:
        mean = (mean * n + float(seconds)) / (n + 1)
        n += 1
    else:
        mean, n = float(seconds), 1
    cache[key] = mean
    cache[count_key] = float(n)
    # For the spread. Older figures have none and start with the next run.
    cache[f"{key}|sq_n"] = float(cache.get(f"{key}|sq_n", 0.0) or 0.0) + 1.0
    cache[f"{key}|sq_sum"] = float(cache.get(f"{key}|sq_sum", 0.0) or 0.0) + float(seconds)
    cache[f"{key}|sq_sumsq"] = (
        float(cache.get(f"{key}|sq_sumsq", 0.0) or 0.0) + float(seconds) ** 2
    )


#: The suffixes of the keys beside a mean (count and spread).
STAT_SUFFIXES = ("|count", "|sq_n", "|sq_sum", "|sq_sumsq")


def room_spread(cache: dict[str, float], room: str, mode: str | None) -> tuple[int, float | None]:
    """(runs, standard deviation in seconds) of this room in this mode; the
    deviation is None below two runs that count for it.
    """
    key = measured_key(room, mode)
    count = cache.get(f"{key}|count")
    runs = int(count) if isinstance(count, (int, float)) and count > 0 else (
        1 if key in cache else 0
    )
    n = float(cache.get(f"{key}|sq_n", 0.0) or 0.0)
    if n < 2:
        return runs, None
    total = float(cache.get(f"{key}|sq_sum", 0.0) or 0.0)
    squares = float(cache.get(f"{key}|sq_sumsq", 0.0) or 0.0)
    variance = max(0.0, (squares - total * total / n) / (n - 1))
    return runs, variance ** 0.5


def _measurements(cache: dict[str, float], room: str | None = None) -> list[tuple[str, str | None, float, float]]:
    """(room, mode, mean seconds, runs) for every mean. Without a count: 1."""
    found: list[tuple[str, str | None, float, float]] = []
    for key, value in cache.items():
        if key.endswith(STAT_SUFFIXES) or "|measured|" not in key:
            continue
        name, _, suffix = key.partition("|measured|")
        if room is not None and name != room:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            count = cache.get(f"{key}|count", 1.0)
            weight = float(count) if isinstance(count, (int, float)) and count > 0 else 1.0
            found.append((name, _key_mode(suffix), float(value), weight))
    return found


def _weighted(rows: list[tuple[str, str | None, float, float]]) -> float:
    total = sum(w for _r, _m, _s, w in rows)
    return sum(s * w for _r, _m, s, w in rows) / total


def measured_room_seconds(cache: dict[str, float], room: str, mode: str | None) -> float | None:
    """What this room took, however few runs that rests on.

    In this mode as one mean over old and new keys, weighted by runs; without a
    run in this mode, the smallest mean of any mode.
    """
    rows = _measurements(cache, room)
    if not rows:
        return None
    if mode is not None:
        same = [r for r in rows if r[1] == mode]
        if same:
            return _weighted(same)
    return min(s for _r, _m, s, _w in rows)


#: Runs a room needs before its own figure counts over the cloud's.
#: Why: docs/development/rooms.md#a-room-teaches-its-own-time
TRUSTED_RUNS = 3


def trusted_room_seconds(cache: dict[str, float], room: str, mode: str | None) -> float | None:
    """The room's own mean once it rests on TRUSTED_RUNS runs, else None.

    Without a mode (a Prime command that names none): the mode this room was
    cleaned in most.
    """
    rows = _measurements(cache, room)
    by_mode: dict[str | None, list[tuple[str, str | None, float, float]]] = {}
    for row in rows:
        by_mode.setdefault(row[1], []).append(row)
    if mode is not None:
        pool = by_mode.get(mode, [])
    else:
        pool = max(by_mode.values(), key=lambda r: sum(w for *_x, w in r), default=[])
    if sum(w for *_x, w in pool) < TRUSTED_RUNS:
        return None
    return _weighted(pool)


def typical_room_seconds(cache: dict[str, float], mode: str | None) -> float | None:
    """The mean over all rooms measured, in this mode if any: the figure for a
    room without one of its own.
    """
    rows = _measurements(cache)
    if not rows:
        return None
    same = [r for r in rows if mode is not None and r[1] == mode]
    pool = same or rows
    per_room: dict[str, list[tuple[str, str | None, float, float]]] = {}
    for row in pool:
        per_room.setdefault(row[0], []).append(row)
    means = [_weighted(r) for r in per_room.values()]
    return sum(means) / len(means)


def current_cleaning_mode(state: dict[str, Any]) -> str | None:
    """The mode of the mission that runs or comes next: from the mission status,
    then the last command and its regions, then what the robot is.
    """
    cms = state.get("cleanMissionStatus") if isinstance(state, dict) else None
    mode = cleaning_mode((cms or {}).get("operatingMode")) if isinstance(cms, dict) else None
    if mode:
        return mode
    last = state.get("lastCommand") if isinstance(state, dict) else None
    if isinstance(last, dict):
        mode = cleaning_mode(last.get("operatingMode"))
        if mode:
            return mode
        for region in last.get("regions") or []:
            if isinstance(region, dict):
                mode = cleaning_mode((region.get("params") or {}).get("operatingMode"))
                if mode:
                    return mode
    if isinstance(state, dict) and capabilities.of_state(state).is_braava:
        return "mop"
    return None


def robot_default_mode(state: dict[str, Any]) -> str | None:
    """The mode of a mission whose record names none: a Braava mops, a robot
    without a pad vacuums, a Combo could have done either.
    """
    if not isinstance(state, dict) or not state:
        return None   # nothing known about the robot: no guess
    caps = capabilities.of_state(state)
    if caps.is_braava:
        return "mop"
    if not caps.has_pad:
        return "vacuum"
    return None


def record_cleaning_mode(rec: MissionRecord, default: str | None) -> str | None:
    """The mode of a stored mission: that of its command, else `default`."""
    cmd = rec.command
    if isinstance(cmd, dict):
        mode = cleaning_mode(cmd.get("operatingMode"))
        if mode:
            return mode
        for region in cmd.get("regions") or []:
            if isinstance(region, dict):
                mode = cleaning_mode((region.get("params") or {}).get("operatingMode"))
                if mode:
                    return mode
    return default


#: Why a room taught nothing; None for one that did.
#: Why: docs/development/rooms.md#only-a-mission-that-ran-through-teaches
REASON_PASSAGE = "passage"          # reached into, not cleaned
REASON_NOT_FINISHED = "not_finished"  # no finished pass
REASON_TOO_SHORT = "too_short"
REASON_TOO_LONG = "too_long"
REASON_SKIPPED = "skipped"          # skipped by command
REASON_STUCK = "stuck"
REASON_ERROR = "error"
REASON_CANCELLED = "cancelled"
REASON_PAUSED = "paused"


def _nothing_reason(rec: MissionRecord) -> str | None:
    """Why a whole mission teaches nothing, or None."""
    result = str(rec.result or "").lower()
    for word, reason in (
        ("stuck", REASON_STUCK), ("error", REASON_ERROR), ("cancel", REASON_CANCELLED),
    ):
        if word in result:
            return reason
    pause = rec.paused_min
    if isinstance(pause, (int, float)) and not isinstance(pause, bool) and pause > 0:
        return REASON_PAUSED
    return None


def _timeline_rooms(rec: MissionRecord) -> list[tuple[str, float, str | None]]:
    """(region id, seconds, reason) per room, in the order entered. The reason is
    the room's own; the mission's (_nothing_reason) is not applied.
    """
    spent: dict[str, float] = {}
    finished: set[str] = set()
    cleaned: set[str] = set()
    for visit in visits(rec.events, rec.end_ts, ROOM):
        rid = visit.region_id
        spent[rid] = spent.get(rid, 0.0) + (visit.seconds or 0.0)
        if visit.report.finished:
            finished.add(rid)
            if not visit.report.only_reached_into:
                cleaned.add(rid)

    skipped = {str(r) for r in rec.skipped_rids or []}
    rows: list[tuple[str, float, str | None]] = []
    for rid, seconds in spent.items():
        reason: str | None
        if rid in cleaned:
            reason = (
                REASON_TOO_SHORT if seconds < MIN_ROOM_SECONDS
                else REASON_TOO_LONG if seconds > MAX_ROOM_SECONDS
                else None
            )
        elif rid in skipped:
            reason = REASON_SKIPPED
        elif rid in finished:
            reason = REASON_PASSAGE
        else:
            reason = REASON_NOT_FINISHED
        rows.append((rid, seconds, reason))
    return rows


def room_learning(rec: MissionRecord) -> list[dict[str, Any]]:
    """Each room of a mission and whether its time was learned, for `get_mission`.

    `[{"room_id", "seconds", "accepted", "reason"}]` in the order entered, by the
    rules learn_from_records() learns by; empty without a timeline.
    """
    whole = _nothing_reason(rec)
    out: list[dict[str, Any]] = []
    for rid, seconds, reason in _timeline_rooms(rec):
        final = reason if reason is not None else whole
        out.append({
            "room_id": rid,
            "seconds": round(seconds, 1),
            "accepted": final is None,
            "reason": final,
        })
    return out


def timeline_room_seconds(rec: MissionRecord) -> dict[str, float]:
    """{region id: seconds} for the rooms of a mission whose time counts.

    Several visits to one room add up.
    """
    return {
        rid: seconds for rid, seconds, reason in _timeline_rooms(rec)
        if reason is None
    }


def visit_learning(visits: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """room_learning() for a Prime mission, from region_visits().

    prime_mission_sync.py takes `room_durations_sec` from this list, so the two
    agree.
    """
    out: list[dict[str, Any]] = []
    for rid, visit in visits.items():
        seconds = round(float(visit.get("seconds") or 0.0), 1)
        reason = (
            REASON_PASSAGE if not visit.get("cleaned")
            else REASON_TOO_SHORT if seconds < MIN_ROOM_SECONDS
            else None
        )
        out.append({
            "room_id": str(rid), "seconds": seconds,
            "accepted": reason is None, "reason": reason,
        })
    return out


#: A single visit longer than this is a lost event, not a clean.
MAX_REGION_VISIT_SECONDS: float = 4 * 3600.0


def region_visits(
    events: tuple[TimelineEvent, ...], mission_end: float | None, *kinds: str
) -> dict[str, dict[str, Any]]:
    """Per room or zone of a mission, in the order first entered:
    `{region id: {"seconds": float, "cleaned": bool, "ended_at": float | None}}`.

    - **seconds**: every visit added up, cleaned or not. A robot that leaves to
      empty its bin and comes back spent both visits there.
    - **cleaned**: by the rule of the room history (RegionReport.cleaned).
    - **ended_at**: the end of the last cleaned visit as Unix time, else None.
    """
    result: dict[str, dict[str, Any]] = {}
    for visit in visits(events, mission_end, *kinds):
        entry = result.setdefault(
            visit.region_id, {"seconds": 0.0, "cleaned": False, "ended_at": None}
        )
        seconds = visit.seconds or 0.0
        if seconds <= MAX_REGION_VISIT_SECONDS:
            entry["seconds"] += seconds
        if visit.report.cleaned:
            entry["cleaned"] = True
            if visit.end is not None:
                entry["ended_at"] = max(entry["ended_at"] or 0.0, visit.end)
    return result


def record_region_visits(rec: MissionRecord) -> dict[str, dict[str, Any]]:
    """region_visits() for the rooms of a stored mission; empty without a
    timeline.
    """
    return region_visits(rec.events, rec.end_ts, ROOM)


def _mission_key(rec: MissionRecord) -> str | None:
    """A key that stays the same over refreshes and restarts."""
    return next(iter(_keys_of(rec)), None)


def _keys_of(rec: MissionRecord) -> list[str]:
    """The cloud's id, the robot's number and our id, under the names stored."""
    return [
        f"{key}:{value}"
        for key, value in (("missionId", rec.cloud_id), ("nMssn", rec.number), ("id", rec.id))
        if value not in (None, "")
    ]


def _teaches_nothing(rec: MissionRecord) -> bool:
    """Whether the mission's clock ran without cleaning."""
    return _nothing_reason(rec) is not None


def learn_from_records(
    records: list[MissionRecord],
    cache: dict[str, float],
    learned_keys: list[str],
    names_for: Any,
    default_mode: str | None,
    runs: list[dict[str, Any]] | None = None,
) -> tuple[int, int]:
    """Learn from every mission with a timeline that `learned_keys` does not name.

    A mission whose rooms have no names yet waits for the next refresh. Returns
    (room times learned, missions added to `learned_keys`); save the store when the
    second is not zero.
    """
    known = set(learned_keys)
    learned = 0
    added = 0
    for rec in records:
        if rec.timeline is None:
            continue
        key = _mission_key(rec)
        if key is None or key in known:
            continue
        seconds = {} if _teaches_nothing(rec) else timeline_room_seconds(rec)
        names = names_for(rec) or {}
        if any(rid not in names for rid in seconds):
            continue   # a map not loaded yet: try again next refresh
        mode = record_cleaning_mode(rec, default_mode)
        for rid, value in seconds.items():
            remember(cache, names[rid], value, mode)
            if runs is not None:
                add_run(runs, key, names[rid], value, mode)
            learned += 1
        learned_keys.append(key)
        known.add(key)
        added += 1
    if len(learned_keys) > MAX_LEARNED_KEYS:
        del learned_keys[: len(learned_keys) - MAX_LEARNED_KEYS]
    return learned, added


def learn_via(store: Any, *args: Any, **kwargs: Any) -> tuple[int, int]:
    """`store.learn_room_times(...)`, or (0, 0) when it fails: learning must not
    stop a refresh or a setup.
    """
    try:
        result = store.learn_room_times(*args, **kwargs)
    except Exception:  # noqa: BLE001 -- learning is a bonus; the refresh is not
        return 0, 0
    if (
        isinstance(result, tuple) and len(result) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) for v in result)
    ):
        return result[0], result[1]
    return 0, 0


# One run at a time, so that a mission can be taken out again:
# Why: docs/development/rooms.md#one-mission-can-be-taken-out-of-the-times


def mission_keys(rec: MissionRecord) -> set[str]:
    """Every key a run of this mission can carry."""
    return set(_keys_of(rec))


def add_run(
    runs: list[dict[str, Any]], mission: str, room: str, seconds: float,
    mode: str | None,
) -> None:
    """Log a run that is in the mean, for the last MAX_LEARNED_KEYS missions."""
    runs.append({
        "mission": mission, "room": room, "mode": mode,
        "seconds": float(seconds), "excluded": False,
    })
    missions = list(dict.fromkeys(r.get("mission") for r in runs))
    if len(missions) > MAX_LEARNED_KEYS:
        dropped = set(missions[: len(missions) - MAX_LEARNED_KEYS])
        runs[:] = [r for r in runs if r.get("mission") not in dropped]


def forget(cache: dict[str, float], room: str, seconds: float, mode: str | None) -> bool:
    """Take one run out of the mean, the inverse of remember(). False, and nothing
    changed, where no mean above zero would be left.
    """
    key = measured_key(room, mode)
    mean = cache.get(key)
    if not isinstance(mean, (int, float)) or mean <= 0:
        return False
    count = cache.get(f"{key}|count")
    n = int(count) if isinstance(count, (int, float)) and count >= 1 else 1
    if n == 1:
        for suffix in ("", *STAT_SUFFIXES):
            cache.pop(f"{key}{suffix}", None)
        return True
    rest = (float(mean) * n - float(seconds)) / (n - 1)
    if rest <= 0:
        return False
    cache[key] = rest
    cache[f"{key}|count"] = float(n - 1)
    sq_n = float(cache.get(f"{key}|sq_n", 0.0) or 0.0) - 1.0
    sq_sum = float(cache.get(f"{key}|sq_sum", 0.0) or 0.0) - float(seconds)
    sq_sumsq = float(cache.get(f"{key}|sq_sumsq", 0.0) or 0.0) - float(seconds) ** 2
    if sq_n >= 1 and sq_sum > 0 and sq_sumsq > 0:
        cache[f"{key}|sq_n"], cache[f"{key}|sq_sum"], cache[f"{key}|sq_sumsq"] = (
            sq_n, sq_sum, sq_sumsq,
        )
    else:
        # The spread does not hold this run: it starts again with the next one.
        for suffix in ("|sq_n", "|sq_sum", "|sq_sumsq"):
            cache.pop(f"{key}{suffix}", None)
    return True


def set_excluded(
    cache: dict[str, float], runs: list[dict[str, Any]], keys: set[str],
    excluded: bool,
) -> list[dict[str, Any]] | None:
    """Take the runs of a mission out of the means, or put them back.

    Returns a line per room and mode, `{"room", "mode", "before", "after",
    "changed"}`; `changed` is False where the mean would not add up without the
    run. None when no run of the mission is logged.
    """
    mine = [r for r in runs if r.get("mission") in keys]
    if not mine:
        return None
    lines: dict[tuple[str, str | None], dict[str, Any]] = {}
    for run in mine:
        room, mode = str(run.get("room")), run.get("mode")
        line = lines.setdefault((room, mode), {
            "room": room, "mode": mode,
            "before": _rounded(measured_room_seconds_exact(cache, room, mode)),
            "changed": False,
        })
        if bool(run.get("excluded")) == excluded:
            continue
        seconds = float(run.get("seconds") or 0.0)
        if excluded:
            if not forget(cache, room, seconds, mode):
                continue
        else:
            remember(cache, room, seconds, mode)
        run["excluded"] = excluded
        line["changed"] = True
    for (room, mode), line in lines.items():
        line["after"] = _rounded(measured_room_seconds_exact(cache, room, mode))
    return list(lines.values())


def measured_room_seconds_exact(
    cache: dict[str, float], room: str, mode: str | None,
) -> float | None:
    """The mean of exactly this room and mode, else None."""
    value = cache.get(measured_key(room, mode))
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def _rounded(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def seed_runs(
    records: list[MissionRecord],
    cache: dict[str, float],
    learned_keys: list[str],
    names_for: Any,
    default_mode: str | None,
) -> list[dict[str, Any]]:
    """The runs of missions learned before runs were logged, from their records.

    A room and mode with fewer runs in its mean than found here gets none: names or
    rules have changed since, and taking one out would be wrong.
    """
    learned = set(learned_keys)
    found: list[dict[str, Any]] = []
    for rec in records:
        if rec.timeline is None:
            continue
        key = _mission_key(rec)
        if key is None or key not in learned or _teaches_nothing(rec):
            continue
        names = names_for(rec) or {}
        seconds = timeline_room_seconds(rec)
        if any(rid not in names for rid in seconds):
            continue
        mode = record_cleaning_mode(rec, default_mode)
        for rid, value in seconds.items():
            found.append({
                "mission": key, "room": names[rid], "mode": mode,
                "seconds": float(value), "excluded": False,
            })
    per_key: dict[str, int] = {}
    for run in found:
        k = measured_key(run["room"], run["mode"])
        per_key[k] = per_key.get(k, 0) + 1
    fitting = set()
    for k, n_runs in per_key.items():
        count = cache.get(f"{k}|count")
        n = int(count) if isinstance(count, (int, float)) and count >= 1 else (
            1 if k in cache else 0
        )
        if n >= n_runs:
            fitting.add(k)
    return [r for r in found if measured_key(r["room"], r["mode"]) in fitting]


def learn_into(
    store: Any, profile: RobotProfileStore | None,
    names: dict[str, str], by_pmap: dict[str, dict[str, str]] | None,
    default_mode: str | None,
) -> tuple[int, int]:
    """Learn from the mission store into the robot profile and log each run; once
    names are known, log the older ones too (seed_runs).

    Returns (room times learned, missions added or runs seeded); save the profile
    when either is not zero.
    """
    cache = profile.room_estimate_cache if profile is not None else None
    learned_keys = profile.room_times_learned if profile is not None else None
    runs = profile.room_runs if profile is not None else None
    if not isinstance(cache, dict) or not isinstance(learned_keys, list):
        return 0, 0
    if not isinstance(runs, list):
        return learn_via(store, cache, learned_keys, names, by_pmap, default_mode)
    seeded = 0
    if profile is not None and profile.room_runs_seeded is False and (names or by_pmap):
        try:
            found = store.seed_room_runs(cache, learned_keys, names, by_pmap, default_mode)
        except Exception:  # noqa: BLE001 -- runs only make missions removable
            found = None
        if isinstance(found, list):
            runs[:0] = found
            profile.room_runs_seeded = True
            seeded = 1
    learned, added = learn_via(
        store, cache, learned_keys, names, by_pmap, default_mode, runs=runs,
    )
    return learned, added + seeded
