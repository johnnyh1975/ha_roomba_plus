"""The paths of the last missions of a robot without a Smart Map, in mm from
the dock.

MapRenderer starts afresh with each mission and holds only the running one.
Stored in `roomba_plus_trajectories_{entry_id}`.
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

from .segment_anchoring import LearnedRun

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_trajectories"
_HA_STORE_VERSION  = 1
PAYLOAD_VERSION    = 1

# About 516 KB with 3,300 points each.
MAX_MISSIONS = 10


class MissionTrajectoryStore:
    """The last MAX_MISSIONS missions, the oldest dropped."""

    def __init__(self) -> None:
        self._missions: deque[dict[str, Any]] = deque(maxlen=MAX_MISSIONS)

    def _get_store(self, hass: Any, entry_id: str) -> Any:
        from homeassistant.helpers.storage import Store
        return Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}", private=True)


    async def async_load(self, hass: Any, entry_id: str) -> None:
        store = self._get_store(hass, entry_id)
        data = await store.async_load()
        if not data or not isinstance(data, dict) or data.get("version") != PAYLOAD_VERSION:
            _LOGGER.debug("MissionTrajectoryStore: no compatible data for %s", entry_id)
            return
        try:
            raw = data.get("missions") or []
            self._missions = deque(
                (
                    {
                        "mission_key": str(m.get("mission_key", "")),
                        "ended_at": str(m.get("ended_at", "")),
                        "points": [
                            [float(p[0]), float(p[1])]
                            for p in m.get("points", [])
                            if isinstance(p, (list, tuple)) and len(p) == 2
                        ],
                        # Missing in older files.
                        "thetas": [
                            float(t) for t in m.get("thetas", [])
                            if isinstance(t, (int, float))
                        ],
                        **(
                            {"learned_runs": _clean_runs(
                                m["learned_runs"], len(m.get("points") or [])
                            )}
                            if isinstance(m.get("learned_runs"), list)
                            else {}
                        ),
                    }
                    for m in raw
                    if isinstance(m, dict)
                ),
                maxlen=MAX_MISSIONS,
            )
            # Older files can hold a mission twice.
            seen: set[str] = set()
            kept: deque[dict[str, Any]] = deque(maxlen=MAX_MISSIONS)
            for m in self._missions:
                key = m["mission_key"]
                if key and key in seen:
                    continue
                seen.add(key)
                kept.append(m)
            if len(kept) != len(self._missions):
                _LOGGER.info(
                    "MissionTrajectoryStore: %d mission(s) stored twice, kept once",
                    len(self._missions) - len(kept),
                )
            self._missions = kept
            _LOGGER.debug(
                "MissionTrajectoryStore: loaded %d mission(s) for %s",
                len(self._missions), entry_id,
            )
        except (TypeError, ValueError, KeyError, AttributeError, IndexError) as exc:
            _LOGGER.warning(
                "MissionTrajectoryStore: failed to load for %s — %s; starting empty",
                entry_id, exc,
            )
            self._missions = deque(maxlen=MAX_MISSIONS)

    async def async_save(self, hass: Any, entry_id: str) -> None:
        store = self._get_store(hass, entry_id)
        await store.async_save({
            "version": PAYLOAD_VERSION,
            "missions": list(self._missions),
        })


    def record_mission(
        self,
        mission_key: str,
        points_mm: list[tuple[float, float]],
        ended_at: str = "",
        thetas_deg: list[float] | None = None,
        learned_runs: list[list[float]] | None = None,
    ) -> bool:
        """Store one mission's path and return whether it was; a key already held is
        not stored again.

        `thetas_deg` are the headings, one per point, if known. `learned_runs` are
        the stretches the coverage grid learned from, `[start, end, dx_mm, dy_mm]`
        and `turn_deg` if turned: only there is the position known to have held.
        """
        if not points_mm:
            return False
        if mission_key and self.has_mission(mission_key):
            _LOGGER.debug(
                "MissionTrajectoryStore: %s already recorded; not stored twice",
                mission_key,
            )
            return False
        thetas = list(thetas_deg) if thetas_deg and len(thetas_deg) == len(points_mm) else []
        entry: dict[str, Any] = {
            "mission_key": mission_key,
            "ended_at": ended_at,
            "points": [[float(x), float(y)] for x, y in points_mm],
            "thetas": [float(t) for t in thetas],
        }
        if learned_runs is not None:
            entry["learned_runs"] = _clean_runs(learned_runs, len(points_mm))
        self._missions.append(entry)
        return True

    def learned_paths(self) -> list[tuple[str, list[list[tuple[float, float]]]]]:
        """(mission key, learned stretches as points), oldest first."""
        out: list[tuple[str, list[list[tuple[float, float]]]]] = []
        for m in self._missions:
            runs = m.get("learned_runs")
            if not isinstance(runs, list):
                continue
            points = [(p[0], p[1]) for p in m.get("points") or []]
            stretches = [LearnedRun(*r).placed(points) for r in runs]
            out.append((str(m.get("mission_key", "")), [s for s in stretches if s]))
        return out

    def has_mission(self, mission_key: str) -> bool:
        """Whether a mission with this key is in the window."""
        return any(m.get("mission_key") == mission_key for m in self._missions)


    @property
    def missions(self) -> list[dict[str, Any]]:
        """Oldest-first list of {mission_key, ended_at, points} dicts."""
        return list(self._missions)

    @property
    def mission_count(self) -> int:
        return len(self._missions)

    def last_n(self, n: int) -> list[dict[str, Any]]:
        """Most recent n missions, newest-last (same order as .missions)."""
        if n <= 0:
            return []
        return list(self._missions)[-n:]


def _clean_runs(raw: Any, n_points: int) -> list[list[float]]:
    """Learned stretches as [start, end, dx, dy], with the turn at the end if
    there is one, inside the points."""
    out: list[list[float]] = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, (list, tuple)) or len(r) not in (4, 5):
            continue
        try:
            a, b = int(r[0]), int(r[1])
            shift = [float(v) for v in r[2:]]
        except (TypeError, ValueError):
            continue
        if 0 <= a < b <= n_points:
            out.append([a, b, *(shift if any(shift[2:]) else shift[:2])])
    return out
