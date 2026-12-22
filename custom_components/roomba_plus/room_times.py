"""How long a room takes -- learned, per cleaning mode (4.2.15).

WHY THIS MODULE EXISTS. The per-room figures behind mission progress,
the room display and the room-change gate came from two places: the
cloud's own estimates, filed only by one or two passes, and what room
tracking measured when it saw the robot move to the next room. A Braava
gives neither. Its commands carry no pass setting the cloud estimates are
filed under, and it sends no travel signal, so room tracking almost never
sees a room change. @ScenicSystemsLLC's Braava m6 fell back to the
average of all recent missions -- about 68 minutes whatever the number of
rooms -- and a five-room mop run read 99 % after an hour of a two and a
half hour clean.

THE CLOUD'S ROOM EVENTS HAVE THE ANSWER for every robot, after every
mission: each `room` event carries the time the robot started on that
room (`ts`), and the next room or drive starts where it ends. That is
learned here, per room and per cleaning mode.

`ts` IS THE START OF THE ROOM. One captured cloud payload (PyRoomba, see
MISSIONSTORE_FIELD_REGISTRY.md) has start 1696660066, room 1696660084,
travel 1696660945: the room event is stamped 18 s after the mission
started and the drive home 861 s later. `ets` on the same events is a
constant mission-end reference, not a per-event end, and is not used.

PER MODE, because a mop pass and a vacuum pass over the same floor are
not the same job. Measurements have been stored per mode since 4.1, but
the reader took the smallest figure across all of them, so on a Combo a
vacuum time could stand in for a mop run. The mode is read from
`operatingMode`'s bits (2 vacuum, 4 mop, 32 combo; bit 0 is travel and
says nothing about the job).
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timezone
from typing import Any

from . import capabilities
from .const import MIN_CLEANED_ROOM_SHARE, ROOM_EVENT_DONE_STATUSES
from .mission_rules import room_event_covered_share, room_event_was_cleaned

#: A room taking less than this is not a room clean (a doorway strip, a
#: skipped room); more than this is a stuck robot or a lost event.
MIN_ROOM_SECONDS: float = 30.0
MAX_ROOM_SECONDS: float = 3 * 3600.0

#: Events that end the room before them: the next room, or a drive
#: (to the next room, to the dock, to recharge or empty the bin).
_BOUNDARY_TYPES: frozenset[str] = frozenset({"room", "travel", "charge", "evac"})

#: How many learned missions are remembered, to never count one twice.
#: Far more than the cloud's mission list ever returns at once.
MAX_LEARNED_KEYS = 1000


def cleaning_mode(operating_mode: Any) -> str | None:
    """"vacuum", "mop", "vacuum_mop" or None from an `operatingMode`
    bitmask. Travel (bit 0) is ignored: it is where the robot is going,
    not what it does there."""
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
    """The cleaning mode a stored key was written for. Keys from 4.2.14
    and earlier carry the raw `operatingMode` number, or "unknown"."""
    if suffix in ("vacuum", "mop", "vacuum_mop"):
        return suffix
    try:
        return cleaning_mode(int(suffix))
    except ValueError:
        return None


def measured_key(room: str, mode: str | None) -> str:
    return f"{room}|measured|{mode or 'unknown'}"


def remember(cache: dict[str, float], room: str, seconds: float, mode: str | None) -> None:
    """Fold one measurement into the running mean for this room and mode.
    Stored unrounded; readers round."""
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
    # THE SPREAD (4.6.0, B11): sums over the measurements from here on,
    # three more keys beside the mean. Additive -- a figure learned
    # before 4.6.0 has none and starts its spread with the next run --
    # and never read by anything that reads the mean.
    cache[f"{key}|sq_n"] = float(cache.get(f"{key}|sq_n", 0.0) or 0.0) + 1.0
    cache[f"{key}|sq_sum"] = float(cache.get(f"{key}|sq_sum", 0.0) or 0.0) + float(seconds)
    cache[f"{key}|sq_sumsq"] = (
        float(cache.get(f"{key}|sq_sumsq", 0.0) or 0.0) + float(seconds) ** 2
    )


#: The suffixes of the keys beside a mean (count and spread).
STAT_SUFFIXES = ("|count", "|sq_n", "|sq_sum", "|sq_sumsq")


def room_spread(cache: dict[str, float], room: str, mode: str | None) -> tuple[int, float | None]:
    """(runs, standard deviation in seconds) of this room in this mode.

    Runs is every measurement the mean holds; the deviation only from the
    ones since 4.6.0, and None below two of them.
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
    """(room, mode, mean seconds, count) for every measured mean in the
    cache. Keys written before counts existed count once."""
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
    """What this room took before, in this cleaning mode if known.

    Same mode first, as one mean over every bucket of that mode, weighted
    by how many runs each holds -- a 4.2.14 key ("2", "3") and a named one
    ("vacuum") are the same job and are averaged, not raced. Without a
    measurement in this mode, the smallest figure of any mode, the rule
    before 4.2.15.
    """
    rows = _measurements(cache, room)
    if not rows:
        return None
    if mode is not None:
        same = [r for r in rows if r[1] == mode]
        if same:
            return _weighted(same)
    return min(s for _r, _m, s, _w in rows)


#: How many runs of its own a room needs before they count over the
#: cloud's figure (4.9.0). The cloud's figure for a room was off by -33 %
#: to +90 % across the recordings, and the same room on the same robot
#: takes about the same time every day: @msva17's room 3 took 21 to 24
#: minutes against the cloud's 14 (#286).
TRUSTED_RUNS = 3


def trusted_room_seconds(cache: dict[str, float], room: str, mode: str | None) -> float | None:
    """Our own figure for this room, once it rests on TRUSTED_RUNS runs.

    In this cleaning mode, as one mean over its buckets like
    measured_room_seconds(). Without a mode (a Prime command that names
    none), the mode this room has been cleaned in most. None below the
    threshold: then the cloud's figure is the better one.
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
    """The mean of every room this robot has been measured in, in this
    mode if any -- the figure for a room it has no measurement of yet.

    Replaces, where it exists, the average of whole missions divided by
    the number of planned rooms, which knows nothing about rooms: a
    one-room run and a whole-house run weigh the same in it."""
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
    """The cleaning mode of the mission the robot is on or about to run.

    The mission status first; then the last command, whose regions may
    carry their own; then what the robot is -- a Braava only mops.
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
    """What a recorded mission of this robot did when the record does not
    say: a Braava mops, a robot without a pad vacuums, a Combo could have
    done either."""
    if not isinstance(state, dict) or not state:
        return None   # nothing known about the robot: no guess
    caps = capabilities.of_state(state)
    if caps.is_braava:
        return "mop"
    if not caps.has_pad:
        return "vacuum"
    return None


def record_cleaning_mode(rec: dict[str, Any], default: str | None) -> str | None:
    """The cleaning mode of a recorded mission: its start command's
    `operatingMode` if the cloud kept it, else `default` (what the robot
    is -- a Braava mops, a robot without a pad vacuums)."""
    cmd = rec.get("cmd")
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


def _record_end(rec: dict[str, Any]) -> float | None:
    """When the mission ended, as Unix time: `timestamp` on a cloud
    record, `ended_at` on one of ours."""
    end = rec.get("timestamp")
    if isinstance(end, (int, float)) and not isinstance(end, bool):
        return float(end)
    ended = rec.get("ended_at")
    if isinstance(ended, str):
        try:
            parsed = datetime.fromisoformat(ended)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


#: Why a room of a mission taught nothing (4.6.0, B9). `None` for one
#: that did.
REASON_PASSAGE = "passage"          # reached into, not cleaned
REASON_NOT_FINISHED = "not_finished"  # no finished pass
REASON_TOO_SHORT = "too_short"
REASON_TOO_LONG = "too_long"
REASON_SKIPPED = "skipped"          # skipped by command
REASON_STUCK = "stuck"
REASON_ERROR = "error"
REASON_CANCELLED = "cancelled"
REASON_PAUSED = "paused"


def _nothing_reason(rec: dict[str, Any]) -> str | None:
    """Why a whole mission teaches nothing, or None (see _teaches_nothing)."""
    result = str(rec.get("result") or rec.get("classified_result") or "").lower()
    for word, reason in (
        ("stuck", REASON_STUCK), ("error", REASON_ERROR), ("cancel", REASON_CANCELLED),
    ):
        if word in result:
            return reason
    pause = rec.get("pauseM")
    if isinstance(pause, (int, float)) and not isinstance(pause, bool) and pause > 0:
        return REASON_PAUSED
    return None


def _timeline_rooms(rec: dict[str, Any]) -> list[tuple[str, float, str | None]]:
    """(region id, seconds, reason) per room of one mission's timeline,
    in the order entered. The reason is the room's own (passage, not
    finished, too short or long, skipped), None for a room whose time
    counts; the mission-wide reason (_nothing_reason) is not applied."""
    timeline = rec.get("timeline")
    if not isinstance(timeline, dict):
        return []
    events: list[tuple[float, dict[str, Any]]] = []
    for ev in timeline.get("finEvents") or []:
        if not isinstance(ev, dict):
            continue
        ts = ev.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        events.append((float(ts), ev))
    # NOT ALWAYS IN ORDER: the i3+ fixture lists its events newest first.
    events.sort(key=lambda pair: pair[0])

    mission_end = _record_end(rec)

    spent: dict[str, float] = {}
    finished: set[str] = set()
    cleaned: set[str] = set()
    for index, (ts, ev) in enumerate(events):
        if ev.get("type") != "room":
            continue
        room = ev.get("room") or {}
        if not isinstance(room, dict):
            continue
        rid = str(room.get("rid", "") or "")
        if not rid:
            continue
        spent.setdefault(rid, 0.0)
        # A FINISHED PASS OVER A ROOM THE ROBOT REALLY CLEANED: the rule
        # for learned figures (ROOM_EVENT_DONE_STATUSES), and not a room
        # only reached into (MIN_CLEANED_ROOM_SHARE). A room closed at a
        # cancelled mission's end would teach a fraction of a room.
        share = room_event_covered_share(room)
        if room.get("status") in ROOM_EVENT_DONE_STATUSES:
            finished.add(rid)
            if share is None or share >= MIN_CLEANED_ROOM_SHARE:
                cleaned.add(rid)
        until = next(
            (t for t, later in events[index + 1:]
             if later.get("type") in _BOUNDARY_TYPES and t > ts),
            mission_end,
        )
        if until is not None and until > ts:
            spent[rid] += until - ts

    skipped = {str(r) for r in rec.get("skipped_rids") or []}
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


def room_learning(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """Each room of one mission's cloud timeline, and whether its time
    was learned (4.6.0, B9).

    `[{"room_id", "seconds", "accepted", "reason"}]` in the order the rooms
    were entered; `reason` is None for an accepted room, else one of the
    REASON_* words: the room's own, or else the mission's (stuck, error,
    cancelled, paused), which keeps every room of it out. Empty without
    a timeline.

    THE LEARNING GOES THROUGH THE SAME RULE: timeline_room_seconds() is
    the rooms without a reason of their own, and learn_from_records()
    takes none of a mission _teaches_nothing() rejects. So what
    `get_mission` says was learned is what was.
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


def timeline_room_seconds(rec: dict[str, Any]) -> dict[str, float]:
    """{region id: seconds} for one mission, from the cloud's room events.

    A room runs from its event's `ts` to the next room, drive, recharge
    or bin run -- or, for the last room, to the mission's end (`timestamp`
    on a cloud record). Several passes over one room add up. Only rooms
    with a finished pass (status 0 or 6) that covered at least
    MIN_CLEANED_ROOM_SHARE count; figures outside
    MIN_ROOM_SECONDS..MAX_ROOM_SECONDS are dropped (_timeline_rooms).
    """
    return {
        rid: seconds for rid, seconds, reason in _timeline_rooms(rec)
        if reason is None
    }


def visit_learning(visits: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """room_learning() for region_visits() output: the Prime form (4.6.0, B9).

    A Prime record keeps `room_durations_sec`, the regions that count:
    cleaned, and at least MIN_ROOM_SECONDS. prime_mission_sync derives
    that from this list, so the two agree by construction.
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


#: What ends a room or zone visit for the history below: the next room
#: or zone, or a drive. Zones count here, unlike in timeline_room_seconds
#: -- on Prime a saved clean zone has a "last cleaned" of its own.
_REGION_BOUNDARY_TYPES: frozenset[str] = frozenset(
    {"room", "zone", "travel", "charge", "evac"}
)

#: A single visit longer than this is a lost event, not a clean.
MAX_REGION_VISIT_SECONDS: float = 4 * 3600.0


def region_visits(
    events: list[dict[str, Any]],
    mission_end: float | None,
    kinds: tuple[str, ...] = ("room", "zone"),
) -> dict[str, dict[str, Any]]:
    """Per room or zone of ONE mission: time spent, whether it was
    cleaned, and when the robot was done with it (4.2.21).

    `{region id: {"seconds": float, "cleaned": bool, "ended_at": float | None}}`,
    in the order the regions were first entered.

    - **seconds** -- every visit added up, cleaned or not. A robot that
      leaves a room to empty its bin and comes back spent both visits
      there.
    - **cleaned** -- by the same rule as Classic's room history,
      `room_event_was_cleaned`: a finished pass, or cleaned floor in a
      room closed at the mission's end, and not a doorway strip.
    - **ended_at** -- the end of the last cleaned visit, as Unix time;
      None when no visit counts as cleaned.

    A VISIT ENDS AT THE NEXT ROOM, ZONE OR DRIVE, for the same reason
    timeline_room_seconds() does: one older capture carries a constant
    mission-end `ets` on every event. Without a later event the visit
    ends at its own `ets` when that is after its start, else at the
    mission's end -- in newer captures the two agree with the next
    event's start to the second.

    `events` in the cloud's shape: `{"type", "ts", "ets", "room": {"rid",
    "status", "passArea", ...}}` or `"zone": {"zid", ...}`. Order does
    not matter; they are sorted by `ts`.

    `kinds` picks which visits are reported. Classic keeps room and zone
    ids in separate ranges, so its rooms are read alone -- room 3 and
    zone 3 are different places. Prime keys both by one flat id set.
    Zones end a visit either way.
    """
    timed: list[tuple[float, dict[str, Any]]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ts = ev.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        timed.append((float(ts), ev))
    timed.sort(key=lambda pair: pair[0])
    # The next boundary strictly after a start, by bisection: linear in
    # the events rather than a scan of the rest for every room.
    boundaries = [t for t, ev in timed if ev.get("type") in _REGION_BOUNDARY_TYPES]

    result: dict[str, dict[str, Any]] = {}
    for ts, ev in timed:
        kind = ev.get("type")
        if kind not in kinds:
            continue
        payload = ev.get(kind)
        if not isinstance(payload, dict):
            continue
        rid = str(payload.get("rid") or payload.get("zid") or "")
        if not rid:
            continue
        position = bisect_right(boundaries, ts)
        until = boundaries[position] if position < len(boundaries) else None
        if until is None:
            ets = ev.get("ets")
            if (
                isinstance(ets, (int, float)) and not isinstance(ets, bool)
                and float(ets) > ts
            ):
                until = float(ets)
            else:
                until = mission_end
        entry = result.setdefault(
            rid, {"seconds": 0.0, "cleaned": False, "ended_at": None}
        )
        if until is not None and 0 < until - ts <= MAX_REGION_VISIT_SECONDS:
            entry["seconds"] += until - ts
        if room_event_was_cleaned(payload):
            entry["cleaned"] = True
            if until is not None and until > ts:
                entry["ended_at"] = max(entry["ended_at"] or 0.0, until)
    return result


def record_region_visits(rec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """region_visits() for a stored Classic record with the cloud's
    timeline; empty without one."""
    timeline = rec.get("timeline")
    if not isinstance(timeline, dict):
        return {}
    events = [ev for ev in timeline.get("finEvents") or [] if isinstance(ev, dict)]
    return region_visits(events, _record_end(rec), kinds=("room",))


def _mission_key(rec: dict[str, Any]) -> str | None:
    """A key that names the same mission on every refresh and restart:
    the cloud's mission id, else its mission counter, else our id."""
    for field in ("missionId", "nMssn", "id"):
        value = rec.get(field)
        if value not in (None, ""):
            return f"{field}:{value}"
    return None


def _teaches_nothing(rec: dict[str, Any]) -> bool:
    """A mission whose clock ran without cleaning: stuck, failed,
    cancelled, or paused by someone. The waiting would count into
    whatever room it happened in."""
    return _nothing_reason(rec) is not None


def learn_from_records(
    records: list[dict[str, Any]],
    cache: dict[str, float],
    learned_keys: list[str],
    names_for: Any,
    default_mode: str | None,
    runs: list[dict[str, Any]] | None = None,
) -> tuple[int, int]:
    """Learn room times from every record with a cloud timeline whose
    mission is not in `learned_keys` yet, and add its key. A record whose
    rooms have no names yet is left for the next refresh.

    `learned_keys` belongs to the same store as `cache`, so saving that
    store keeps figures and keys together, and `runs` (the same store's
    run log) gets each figure with its mission. Returns (room figures learned,
    missions added to `learned_keys`) -- a non-zero second value means
    the store needs saving.
    """
    known = set(learned_keys)
    learned = 0
    added = 0
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("timeline"), dict):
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
    """`store.learn_room_times(*args, **kwargs)`, answering (0, 0) for
    anything that is not a real result -- a store that failed to load
    must not stop a cloud refresh or a setup."""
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


# ── One run at a time (B10) ──────────────────────────────────────────────────
#
# THE MEAN CANNOT GIVE A RUN BACK. A mission that taught a room nonsense
# (a closed door, a robot held up without an error) stayed in its mean
# until the whole cache was reset. Each run is now kept beside the mean,
# with the mission it came from, so one mission can be taken out and put
# back. The mean itself stays where every reader looks for it and is kept
# up to date as before; a run log that is lost or cut short only means
# fewer runs can be taken out.


def mission_keys(rec: dict[str, Any]) -> set[str]:
    """Every key a run of this mission can carry: the cloud's mission id,
    its counter, our record id (_mission_key takes the first of them;
    room tracking takes the record id)."""
    return {
        f"{field}:{rec[field]}"
        for field in ("missionId", "nMssn", "id")
        if rec.get(field) not in (None, "")
    }


def add_run(
    runs: list[dict[str, Any]], mission: str, room: str, seconds: float,
    mode: str | None,
) -> None:
    """Log one run already folded into the mean, newest last, for the
    last MAX_LEARNED_KEYS missions."""
    runs.append({
        "mission": mission, "room": room, "mode": mode,
        "seconds": float(seconds), "excluded": False,
    })
    missions = list(dict.fromkeys(r.get("mission") for r in runs))
    if len(missions) > MAX_LEARNED_KEYS:
        dropped = set(missions[: len(missions) - MAX_LEARNED_KEYS])
        runs[:] = [r for r in runs if r.get("mission") not in dropped]


def forget(cache: dict[str, float], room: str, seconds: float, mode: str | None) -> bool:
    """Take one measurement back out of the mean for this room and mode;
    remember()'s inverse. False, and nothing changed, where the mean
    would not add up afterwards: no run left to take, or a rest at or
    below zero."""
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
        # The spread held runs from before it was kept (4.6.0) or ones
        # this one does not match: it starts again from the next run.
        for suffix in ("|sq_n", "|sq_sum", "|sq_sumsq"):
            cache.pop(f"{key}{suffix}", None)
    return True


def set_excluded(
    cache: dict[str, float], runs: list[dict[str, Any]], keys: set[str],
    excluded: bool,
) -> list[dict[str, Any]] | None:
    """Take the runs of the mission named by `keys` out of the means, or
    put them back. Returns one line per room and mode it touched:
    `{"room", "mode", "before", "after", "changed"}`, seconds rounded;
    `changed` is False for a room whose mean would not add up without
    the run (forget()). None when no run of the mission is logged."""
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
    """The mean of exactly this room and mode, without the fallbacks of
    measured_room_seconds()."""
    value = cache.get(measured_key(room, mode))
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def _rounded(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def seed_runs(
    records: list[dict[str, Any]],
    cache: dict[str, float],
    learned_keys: list[str],
    names_for: Any,
    default_mode: str | None,
) -> list[dict[str, Any]]:
    """The runs of missions learned before runs were logged, worked out
    again from their records. Once, when the run log starts.

    A recomputed run is only as exact as the record is unchanged since
    it was learned (room names, the rule). So a room and mode whose
    count is smaller than the runs found for it keeps none of them: its
    mean stays as it is, and no run of it can be taken out. Missions
    without a record any more stay in the means the same way.
    """
    learned = set(learned_keys)
    found: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("timeline"), dict):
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
    store: Any, profile: Any,
    names: dict[str, str], by_pmap: dict[str, dict[str, str]] | None,
    default_mode: str | None,
) -> tuple[int, int]:
    """Learn room times from the mission store into the robot profile,
    with each run logged; the first time names are known, log the runs
    of missions learned before (seed_runs). Returns (figures learned,
    missions added or runs seeded) -- either non-zero means the profile
    store needs saving. (0, 0) for a profile without the fields."""
    cache = getattr(profile, "room_estimate_cache", None)
    learned_keys = getattr(profile, "room_times_learned", None)
    runs = getattr(profile, "room_runs", None)
    if not isinstance(cache, dict) or not isinstance(learned_keys, list):
        return 0, 0
    if not isinstance(runs, list):
        return learn_via(store, cache, learned_keys, names, by_pmap, default_mode)
    seeded = 0
    if getattr(profile, "room_runs_seeded", True) is False and (names or by_pmap):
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
