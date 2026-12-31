"""Which rooms of a Prime robot are dirty, by its own scores.

Why: docs/development/demand-cleaning.md#a-higher-score-is-dirtier
"""

from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: Only without a limit in the answer.
_FALLBACK_THRESHOLD = 0.7


def _get(obj: Any, name: str) -> Any:
    """A field of an object or a dict."""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _regions(response: Any) -> list[Any]:
    """The rooms: directly in the answer, or per map in a list."""
    direct = _get(response, "regions")
    if direct:
        return list(direct)
    out: list[Any] = []
    for entry in _get(response, "clean_scores") or []:
        out.extend(_get(entry, "regions") or [])
    return out


def dirty_rooms(response: Any) -> list[tuple[str, float]]:
    """[(room id, score)] at or over the limit, dirtiest first. Empty for an unreadable answer.

    Why: docs/development/demand-cleaning.md#a-higher-score-is-dirtier
    """
    if response is None:
        return []

    threshold = _FALLBACK_THRESHOLD
    ranges = _get(response, "clean_score_ranges")
    if isinstance(ranges, list) and ranges:
        try:
            threshold = float(ranges[0])
        except (TypeError, ValueError):
            threshold = _FALLBACK_THRESHOLD

    dirty: list[tuple[str, float]] = []
    for region in _regions(response):
            score = _get(region, "clean_score")
            region_id = _get(region, "region_id")
            if region_id is None or not isinstance(score, (int, float)):
                continue
            if score >= threshold:
                dirty.append((str(region_id), float(score)))

    dirty.sort(key=lambda item: item[1], reverse=True)
    return dirty


def unfinished_missions(response: Any) -> dict[str, dict[str, Any]]:
    """{room id: the mission that left it unfinished}, with number and start."""
    out: dict[str, dict[str, Any]] = {}
    for region in _regions(response):
        info = _get(region, "mission_last_unfinished")
        region_id = _get(region, "region_id")
        if not info or region_id is None:
            continue
        out[str(region_id)] = {
            "mission_id": _get(info, "missionId"),
            "mission_number": _get(info, "nMssn"),
            "start_time": _get(info, "startTime"),
        }
    return out


def unfinished_rooms(response: Any) -> list[str]:
    """The rooms the last mission did not finish."""
    out: list[str] = []
    for region in _regions(response):
        if _get(region, "mission_last_unfinished"):
            region_id = _get(region, "region_id")
            if region_id is not None:
                out.append(str(region_id))
    return out
