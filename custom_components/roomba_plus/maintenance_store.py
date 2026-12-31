"""When each part was changed or cleaned, and what follows from it.

Hours are the robot's running hours.
Why: docs/development/maintenance.md#how-long-a-part-lasts
"""
from __future__ import annotations

from collections.abc import Mapping

from typing import Any

import logging
import statistics
from dataclasses import dataclass, field

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from datetime import datetime, timedelta

from . import capabilities
from .const import (
    CARE_TASKS,
    CareTask,
    CONSUMABLE_ROLES,
    part_role,
)
from .robot_counters import lifetime_hours
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_maintenance"
STORAGE_VERSION    = 1

#: Our own version of the format, not that of Home Assistant. Nothing depends on it yet.
PAYLOAD_VERSION    = 1

MAINTENANCE_LOG_SIZE = 30

#: As a share of the interval of the series.
#: Why: docs/development/maintenance.md#a-learned-life-needs-two-real-changes
LEARNED_MIN_SHARE = 0.25


#: Why: docs/development/notices.md#contacts-and-battery
DOCK_WINDOW_DAYS = 30


def stored_time(value: Any) -> datetime | None:
    """A stored time with its zone, or None. One without a zone is local."""
    if not isinstance(value, str) or not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed


def _iso_from_epoch(ts: Any) -> str | None:
    """A Unix time as local ISO text, or None: a part never reset has none."""
    if ts is None:
        return None
    try:
        epoch = int(ts)
    except (TypeError, ValueError):
        return None
    if epoch <= 0:
        return None
    return dt_util.utc_from_timestamp(epoch).astimezone(dt_util.DEFAULT_TIME_ZONE).isoformat()


@dataclass
class MaintenanceStore:
    """Hours and times of each change. 0 and None: never."""

    # The running hours at the last change.
    filter_reset_hr: int = 0
    brush_reset_hr: int  = 0
    battery_reset_hr: int = 0

    # Its time. None: not known.
    filter_reset_at: str | None = None
    brush_reset_at: str | None = None
    battery_reset_at: str | None = None

    # The first capacity in mAh.
    # Why: docs/development/figures.md#its-capacity-is-held-against-its-own-first-reading
    baseline_estcap: float | None = None

    # Planned cleans in a row that did not happen.
    consecutive_skips: int = 0

    # The hours of all changes, for the learned interval.
    filter_reset_history: list[int] = field(default_factory=list)
    brush_reset_history: list[int] = field(default_factory=list)

    # Whether counting has begun, once per part.
    # Why: docs/development/maintenance.md#counting-starts-today
    filter_baseline_seeded: bool = False
    brush_baseline_seeded: bool = False

    side_brush_reset_hr: int = 0
    side_brush_reset_at: str | None = None
    side_brush_reset_history: list[int] = field(default_factory=list)
    side_brush_baseline_seeded: bool = False

    clean_base_bag_reset_hr: int = 0
    clean_base_bag_reset_at: str | None = None
    clean_base_bag_reset_history: list[int] = field(default_factory=list)
    clean_base_bag_baseline_seeded: bool = False

    # What the cloud counted last, by part id. Kept over a restart and an outage.
    cloud_parts: dict[str, dict[str, Any]] = field(default_factory=dict)
    cloud_parts_hydrated_at: str | None = None
    # Used and remaining together, from the last full report.
    # Why: docs/development/maintenance.md#which-report-of-the-cloud-counts
    cloud_part_lifespans: dict[str, int] = field(default_factory=dict)
    # One sample a day.
    # Why: docs/development/notices.md#contacts-and-battery
    dock_counter_history: list[dict[str, Any]] = field(default_factory=list)

    # Cleaned by the calendar.
    # Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar
    wheel_cleaned_at: str | None = None
    contact_cleaned_at: str | None = None
    bin_cleaned_at: str | None = None

    # `care_since`: when the reminders were switched on.
    # Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar
    filter_cleaned_at: str | None = None
    brushes_cleaned_at: str | None = None
    side_brush_cleaned_at: str | None = None
    cliff_sensors_cleaned_at: str | None = None
    care_since: str | None = None

    # The intervals of the series. Not stored: they follow from the part number.
    profile_hours: dict[str, int] = field(default_factory=dict)

    # The hours when the cloud was read: what the robot has run since is added.
    cloud_parts_hydrated_hr: int | None = None

    # Why: docs/development/maintenance.md#0-hours-is-not-a-reading
    last_known_hr: int = 0

    # For each entry of the list: `due_since`, `snoozed_until`, `notified`.
    maintenance_state: dict[str, dict[str, Any]] = field(default_factory=dict)
    # What was marked as done, newest last.
    maintenance_log: list[dict[str, Any]] = field(default_factory=list)

    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Read what was stored."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("MaintenanceStore: no persisted data for %s", entry_id)
            return
        # Without a version it is version 1.
        stored_version = int(data.get("payload_version", 1) or 1)
        if stored_version > PAYLOAD_VERSION:
            _LOGGER.warning(
                "MaintenanceStore: stored payload is version %d, this "
                "release understands %d. Not loading it — maintenance "
                "counters will start from zero rather than be read "
                "wrongly. Downgrading? The file is intact; a newer "
                "release will read it again.",
                stored_version, PAYLOAD_VERSION,
            )
            return
        try:
            self.filter_reset_hr  = int(data.get("filter_reset_hr",  0))
            self.brush_reset_hr   = int(data.get("brush_reset_hr",   0))
            self.battery_reset_hr = int(data.get("battery_reset_hr", 0))
            self.filter_reset_at  = data.get("filter_reset_at")
            self.brush_reset_at   = data.get("brush_reset_at")
            self.battery_reset_at = data.get("battery_reset_at")
            raw_estcap = data.get("baseline_estcap")
            self.baseline_estcap = float(raw_estcap) if raw_estcap is not None else None
            self.consecutive_skips = int(data.get("consecutive_skips", 0))
            self.filter_reset_history = [
                int(h) for h in data.get("filter_reset_history", [])
            ]
            self.brush_reset_history = [
                int(h) for h in data.get("brush_reset_history", [])
            ]
            self.filter_baseline_seeded = bool(data.get("filter_baseline_seeded", False))
            self.brush_baseline_seeded  = bool(data.get("brush_baseline_seeded",  False))
            self.side_brush_reset_hr = int(data.get("side_brush_reset_hr", 0))
            self.side_brush_reset_at = data.get("side_brush_reset_at")
            self.side_brush_reset_history = [
                int(h) for h in data.get("side_brush_reset_history", [])
            ]
            self.side_brush_baseline_seeded = bool(data.get("side_brush_baseline_seeded", False))
            self.clean_base_bag_reset_hr = int(data.get("clean_base_bag_reset_hr", 0))
            self.clean_base_bag_reset_at = data.get("clean_base_bag_reset_at")
            self.clean_base_bag_reset_history = [
                int(h) for h in data.get("clean_base_bag_reset_history", [])
            ]
            self.clean_base_bag_baseline_seeded = bool(data.get("clean_base_bag_baseline_seeded", False))
            raw_cloud_parts = data.get("cloud_parts")
            self.cloud_parts = (
                {str(k): dict(v) for k, v in raw_cloud_parts.items() if isinstance(v, Mapping)}
                if isinstance(raw_cloud_parts, Mapping) else {}
            )
            self.cloud_parts_hydrated_at = data.get("cloud_parts_hydrated_at")
            raw_history = data.get("dock_counter_history")
            self.dock_counter_history = [
                dict(s) for s in raw_history
                if isinstance(s, Mapping) and isinstance(s.get("at"), str)
                and isinstance(s.get("counts"), Mapping)
            ] if isinstance(raw_history, list) else []
            raw_lifespans = data.get("cloud_part_lifespans")
            self.cloud_part_lifespans = {
                str(k): int(v) for k, v in raw_lifespans.items()
                if isinstance(v, int) and not isinstance(v, bool) and v > 0
            } if isinstance(raw_lifespans, Mapping) else {}
            self.wheel_cleaned_at   = data.get("wheel_cleaned_at")
            self.contact_cleaned_at = data.get("contact_cleaned_at")
            self.bin_cleaned_at     = data.get("bin_cleaned_at")
            self.filter_cleaned_at = data.get("filter_cleaned_at")
            self.brushes_cleaned_at = data.get("brushes_cleaned_at")
            self.side_brush_cleaned_at = data.get("side_brush_cleaned_at")
            self.cliff_sensors_cleaned_at = data.get("cliff_sensors_cleaned_at")
            self.care_since = data.get("care_since")
            raw_hr = data.get("cloud_parts_hydrated_hr")
            self.cloud_parts_hydrated_hr = int(raw_hr) if raw_hr is not None else None
            self.last_known_hr = int(data.get("last_known_hr") or 0)
            raw_state = data.get("maintenance_state")
            self.maintenance_state = (
                {str(k): dict(v) for k, v in raw_state.items() if isinstance(v, Mapping)}
                if isinstance(raw_state, Mapping) else {}
            )
            raw_log = data.get("maintenance_log")
            self.maintenance_log = [
                dict(e) for e in raw_log if isinstance(e, Mapping)
            ][-MAINTENANCE_LOG_SIZE:] if isinstance(raw_log, list) else []
            _LOGGER.debug(
                "MaintenanceStore: loaded — filter_reset=%dh brush_reset=%dh",
                self.filter_reset_hr, self.brush_reset_hr,
            )
        except (TypeError, ValueError) as exc:
            _LOGGER.warning("MaintenanceStore: failed to load data: %s", exc)

    def note_dock_counters(
        self, counts: Mapping[str, int], now: datetime
    ) -> tuple[dict[str, int], int, bool]:
        """(increase of each counter, days covered, whether to save) over the last days.

        Starts anew when the contacts were cleaned, or a counter went down.
        Why: docs/development/notices.md#contacts-and-battery
        """
        history = self.dock_counter_history
        current = {k: int(v) for k, v in counts.items()}
        changed = False

        def _at(sample: Mapping[str, Any]) -> datetime | None:
            return stored_time(sample.get("at"))

        cleaned = stored_time(self.contact_cleaned_at)
        first = _at(history[0]) if history else None
        last_counts = history[-1].get("counts", {}) if history else {}
        if history and (
            (cleaned is not None and first is not None and cleaned > first)
            or any(current.get(k, 0) < int(last_counts.get(k, 0)) for k in current)
        ):
            history.clear()
            changed = True

        today = dt_util.as_local(now).date()
        newest = _at(history[-1]) if history else None
        if newest is None or dt_util.as_local(newest).date() != today:
            history.append({"at": now.isoformat(), "counts": current})
            changed = True

        horizon = now - timedelta(days=DOCK_WINDOW_DAYS)
        while len(history) > 1 and (_at(history[1]) or now) <= horizon:
            history.pop(0)
            changed = True

        reference = history[0]
        base = reference.get("counts", {})
        increase = {k: max(0, v - int(base.get(k, 0))) for k, v in current.items()}
        started = _at(reference) or now
        return increase, max(0, (now - started).days), changed

    def note_lifespan(self, part_id: str, used: Any, remaining: Any) -> bool:
        """Keep the whole life of a part from a full report. True when it changed."""
        def _count(value: Any) -> int | None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return int(value)

        used_n, left_n = _count(used), _count(remaining)
        if used_n is None or left_n is None or used_n + left_n <= 0:
            return False
        if self.cloud_part_lifespans.get(part_id) == used_n + left_n:
            return False
        self.cloud_part_lifespans[part_id] = used_n + left_n
        return True

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Store everything."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save({
            "payload_version":  PAYLOAD_VERSION,
            "filter_reset_hr":  self.filter_reset_hr,
            "brush_reset_hr":   self.brush_reset_hr,
            "battery_reset_hr": self.battery_reset_hr,
            "filter_reset_at":  self.filter_reset_at,
            "brush_reset_at":   self.brush_reset_at,
            "battery_reset_at": self.battery_reset_at,
            "baseline_estcap":  self.baseline_estcap,   # F5d
            "consecutive_skips": self.consecutive_skips, # F6g
            "filter_reset_history": self.filter_reset_history,  # L2
            "brush_reset_history":  self.brush_reset_history,   # L2
            "filter_baseline_seeded": self.filter_baseline_seeded,
            "brush_baseline_seeded":  self.brush_baseline_seeded,
            "side_brush_reset_hr": self.side_brush_reset_hr,
            "side_brush_reset_at": self.side_brush_reset_at,
            "side_brush_reset_history": self.side_brush_reset_history,
            "side_brush_baseline_seeded": self.side_brush_baseline_seeded,
            "clean_base_bag_reset_hr": self.clean_base_bag_reset_hr,
            "clean_base_bag_reset_at": self.clean_base_bag_reset_at,
            "clean_base_bag_reset_history": self.clean_base_bag_reset_history,
            "clean_base_bag_baseline_seeded": self.clean_base_bag_baseline_seeded,
            "cloud_parts": self.cloud_parts,
            "cloud_parts_hydrated_at": self.cloud_parts_hydrated_at,
            "cloud_part_lifespans": self.cloud_part_lifespans,
            "dock_counter_history": self.dock_counter_history,
            "wheel_cleaned_at":   self.wheel_cleaned_at,
            "contact_cleaned_at": self.contact_cleaned_at,
            "bin_cleaned_at":     self.bin_cleaned_at,
            "filter_cleaned_at": self.filter_cleaned_at,
            "brushes_cleaned_at": self.brushes_cleaned_at,
            "side_brush_cleaned_at": self.side_brush_cleaned_at,
            "cliff_sensors_cleaned_at": self.cliff_sensors_cleaned_at,
            "care_since": self.care_since,
            "cloud_parts_hydrated_hr": self.cloud_parts_hydrated_hr,
            "last_known_hr": self.last_known_hr,
            "maintenance_state": self.maintenance_state,
            "maintenance_log": self.maintenance_log,
        })


    def _reset_slot(self, slot: str, current_hr: int) -> None:
        """A change now. The hours go into the history too."""
        current_hr = self.hours(current_hr)
        getattr(self, f"{slot}_reset_history").append(current_hr)
        setattr(self, f"{slot}_reset_hr", current_hr)
        setattr(self, f"{slot}_reset_at", dt_util.now().isoformat())

    def reset_filter(self, current_hr: int) -> None:
        """The filter was changed."""
        self._reset_slot("filter", current_hr)
        self.filter_cleaned_at = self.filter_reset_at
        _LOGGER.info("MaintenanceStore: filter reset at %dh (history len=%d)",
                     current_hr, len(self.filter_reset_history))

    def reset_brush(self, current_hr: int) -> None:
        """The brushes were changed."""
        self._reset_slot("brush", current_hr)
        self.brushes_cleaned_at = self.brush_reset_at
        _LOGGER.info("MaintenanceStore: brush reset at %dh (history len=%d)",
                     current_hr, len(self.brush_reset_history))

    def reset_battery(self, current_hr: int) -> None:
        """The battery was changed: its capacity is measured anew.

        Why: docs/development/figures.md#its-capacity-is-held-against-its-own-first-reading
        """
        self.battery_reset_hr = self.hours(current_hr)
        self.battery_reset_at = dt_util.now().isoformat()
        self.baseline_estcap = None
        _LOGGER.info("MaintenanceStore: battery reset at %dh", current_hr)

    def reset_pad(self, current_hr: int) -> None:
        """The pad of a Braava was changed. It has the place of the brush."""
        self._reset_slot("brush", current_hr)
        _LOGGER.info("MaintenanceStore: pad reset at %dh", current_hr)

    def reset_side_brush(self, current_hr: int) -> None:
        """The side brush was changed. Kept here as well for when the cloud is away."""
        self._reset_slot("side_brush", current_hr)
        self.side_brush_cleaned_at = self.side_brush_reset_at
        _LOGGER.info("MaintenanceStore: side brush reset at %dh (history len=%d)",
                     current_hr, len(self.side_brush_reset_history))

    def reset_clean_base_bag(self, current_hr: int) -> None:
        """The bag was changed. Kept here as well."""
        self._reset_slot("clean_base_bag", current_hr)
        _LOGGER.info("MaintenanceStore: clean base bag reset at %dh (history len=%d)",
                     current_hr, len(self.clean_base_bag_reset_history))


    def cloud_part_by_role(self, role: str) -> dict[str, Any] | None:
        """What the cloud counted for this part, or None."""
        for record in self.cloud_parts.values():
            if record.get("role") == role:
                return record
        return None

    def cloud_full_life_hours(self, role: str) -> int | None:
        """Used and remaining hours of the cloud together, None where one is missing."""
        record = self.cloud_part_by_role(role)
        if record is None or record.get("count_type") != "minutes":
            return None
        used = record.get("count_used")
        remaining = record.get("count_remaining")
        if remaining is None:
            remaining = record.get("minutes_remaining")
        if used is None or remaining is None:
            return None
        try:
            return int((int(used) + int(remaining)) // 60)
        except (TypeError, ValueError):
            return None

    def reset_baseline_for_role(self, role: str) -> tuple[int, str | None]:
        """(hours, time) of the last change of this part."""
        slot = CONSUMABLE_ROLES[role].slot
        return getattr(self, f"{slot}_reset_hr"), getattr(self, f"{slot}_reset_at")

    def _local_reset_is_newer(self, slot: str, cloud_ts: Any) -> bool:
        """Whether a change recorded here is newer than the cloud's, with a minute for the clocks."""
        local = stored_time(getattr(self, f"{slot}_reset_at", None))
        if local is None:
            return False
        try:
            cloud = int(cloud_ts) if cloud_ts is not None else 0
        except (TypeError, ValueError):
            cloud = 0
        return local.timestamp() > cloud + 60

    def _cloud_minutes(self, role: str) -> tuple[int, int] | None:
        """(used, remaining) of the cloud in minutes, or None."""
        record = self.cloud_part_by_role(role)
        if record is None or record.get("count_type") != "minutes":
            return None
        remaining = record.get("count_remaining")
        if remaining is None:
            remaining = record.get("minutes_remaining")
        used = record.get("count_used")
        if used is None or remaining is None:
            return None
        try:
            return int(used), int(remaining)
        except (TypeError, ValueError):
            return None

    def interval_hours(
        self, role: str, options: Mapping[str, Any]
    ) -> tuple[float, str]:
        """(interval in hours, where it is from).

        Why: docs/development/maintenance.md#how-long-a-part-lasts
        """
        minutes = self._cloud_minutes(role)
        if minutes is not None and sum(minutes) > 0:
            return sum(minutes) / 60, "cloud"
        learned = self.learned_hours(role)
        if learned is not None:
            return float(learned), "learned"
        spec = CONSUMABLE_ROLES[role]
        if spec.conf_key is not None and spec.conf_key in options:
            try:
                return float(int(options[spec.conf_key])), "configured"
            except (TypeError, ValueError):
                pass
        if role in self.profile_hours:
            return float(self.profile_hours[role]), "profile"
        return float(spec.default_hours), "irobot_budget"

    def _live_cloud_minutes(
        self, role: str, current_hr: int,
    ) -> tuple[float, float] | None:
        """(used, remaining) now, with the hours since. None where our own count decides.

        Why: docs/development/maintenance.md#which-report-of-the-cloud-counts
        """
        minutes = self._cloud_minutes(role)
        record = self.cloud_part_by_role(role)
        if (
            minutes is None
            or record is None
            or self.cloud_parts_hydrated_hr is None
            or self._local_reset_is_newer(
                CONSUMABLE_ROLES[role].slot, record.get("last_updated_ts")
            )
        ):
            return None
        since = max(0, int(current_hr) - self.cloud_parts_hydrated_hr) * 60
        return float(minutes[0] + since), float(minutes[1] - since)

    def hours(self, current_hr: int) -> int:
        """The running hours, else the last ones seen.

        Why: docs/development/maintenance.md#0-hours-is-not-a-reading
        """
        try:
            hr = int(current_hr)
        except (TypeError, ValueError):
            hr = 0
        return hr if hr > 0 else self.last_known_hr

    def note_hours(self, current_hr: int) -> bool:
        """Remember them. True when they changed, so that they are stored."""
        try:
            hr = int(current_hr)
        except (TypeError, ValueError):
            return False
        if hr <= 0 or hr == self.last_known_hr:
            return False
        self.last_known_hr = hr
        return True

    def used_hours(self, role: str, current_hr: int) -> float:
        """The hours this part has served.

        Why: docs/development/maintenance.md#which-report-of-the-cloud-counts
        """
        current_hr = self.hours(current_hr)
        live = self._live_cloud_minutes(role, current_hr)
        if live is not None:
            return max(0.0, live[0]) / 60
        try:
            reset_hr = int(getattr(self, f"{CONSUMABLE_ROLES[role].slot}_reset_hr"))
        except (TypeError, ValueError):
            reset_hr = 0
        return float(max(0, int(current_hr) - reset_hr))

    def role_usage(
        self, role: str, current_hr: int, options: Mapping[str, Any],
    ) -> tuple[float | None, float, float, str]:
        """(share used, hours left, interval, where it is from), for every reader.

        With a counter of the cloud, what is left decides, as in the app.
        """
        current_hr = self.hours(current_hr)
        interval, source = self.interval_hours(role, options)
        live = self._live_cloud_minutes(role, current_hr)
        if live is not None:
            used_min, left_min = live
            total = used_min + left_min
            if left_min <= 0:
                share: float | None = max(1.0, used_min / total) if total > 0 else 1.0
            else:
                share = used_min / total if total > 0 else None
            return share, max(0.0, left_min) / 60, interval, source
        used = self.used_hours(role, current_hr)
        share = used / interval if interval > 0 else None
        return share, max(0.0, interval - used), interval, source

    def role_remaining_hours(
        self, role: str, current_hr: int, options: Mapping[str, Any]
    ) -> int:
        """Whole hours left."""
        return int(self.role_usage(role, current_hr, options)[1] // 1)


    def hydrate_from_cloud_parts(
        self, parts: list[dict[str, Any]], current_hr: int
    ) -> bool:
        """Take over what the cloud counted. True when something changed.

        Not entered as a change: those are the ones the user confirmed.
        Why: docs/development/maintenance.md#which-report-of-the-cloud-counts
        """
        current_hr = self.hours(current_hr)
        changed = False
        for entry in parts:
            part_id = entry.get("part_id")
            if part_id is None:
                continue
            key = str(part_id).strip()

            snapshot = {
                "part_id": key,
                "count_used": entry.get("count_used"),
                "count_remaining": entry.get("count_remaining"),
                "minutes_remaining": entry.get("minutes_remaining"),
                "counter": entry.get("counter"),
                "count_type": entry.get("count_type"),
                "counter_category": entry.get("counter_category"),
                "last_updated_ts": entry.get("last_updated_ts"),
                "reset_by": entry.get("reset_by"),
                "role": part_role(key),
            }
            if self.cloud_parts.get(key) != snapshot:
                self.cloud_parts[key] = snapshot
                changed = True
            if self.note_lifespan(key, snapshot["count_used"], snapshot["count_remaining"]):
                changed = True

            spec = CONSUMABLE_ROLES.get(snapshot["role"] or "")
            if spec is None:
                continue
            slot = spec.slot

            # Another unit is only shown.
            if entry.get("count_type") != "minutes":
                continue
            # Why: docs/development/maintenance.md#which-report-of-the-cloud-counts
            remaining = entry.get("count_remaining")
            if remaining is None:
                remaining = entry.get("minutes_remaining")
            if remaining is None:
                continue
            try:
                used_hr = int(int(entry["count_used"]) // 60)
            except (KeyError, TypeError, ValueError):
                continue

            reset_hr = max(0, int(current_hr) - used_hr)
            reset_at = _iso_from_epoch(entry.get("last_updated_ts"))

            # The newer one counts.
            if self._local_reset_is_newer(slot, entry.get("last_updated_ts")):
                continue

            if getattr(self, f"{slot}_reset_hr") != reset_hr:
                setattr(self, f"{slot}_reset_hr", reset_hr)
                changed = True
            # Without a time, ours stays.
            if reset_at is not None and getattr(self, f"{slot}_reset_at") != reset_at:
                setattr(self, f"{slot}_reset_at", reset_at)
                changed = True
            # Counting has begun with this.
            if not getattr(self, f"{slot}_baseline_seeded"):
                setattr(self, f"{slot}_baseline_seeded", True)
                changed = True

        if parts and self.cloud_parts_hydrated_hr != int(current_hr):
            self.cloud_parts_hydrated_hr = int(current_hr)
            changed = True
        if changed:
            self.cloud_parts_hydrated_at = dt_util.now().isoformat()
            _LOGGER.info(
                "MaintenanceStore: hydrated %d cloud part(s) at %dh runtime "
                "(filter_reset=%dh brush_reset=%dh)",
                len(parts), current_hr, self.filter_reset_hr, self.brush_reset_hr,
            )
        return changed

    # Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar

    def reset_wheel_cleaning(self) -> None:
        """The wheels were cleaned."""
        self.wheel_cleaned_at = dt_util.now().isoformat()
        _LOGGER.info("MaintenanceStore: wheel cleaning reset at %s", self.wheel_cleaned_at)

    def reset_contact_cleaning(self) -> None:
        """The charging contacts were cleaned."""
        self.contact_cleaned_at = dt_util.now().isoformat()
        _LOGGER.info("MaintenanceStore: contact cleaning reset at %s", self.contact_cleaned_at)

    def reset_bin_cleaning(self) -> None:
        """The bin was cleaned."""
        self.bin_cleaned_at = dt_util.now().isoformat()
        _LOGGER.info("MaintenanceStore: bin cleaning reset at %s", self.bin_cleaned_at)


    def reset_filter_cleaning(self) -> None:
        """The filter was cleaned."""
        self.filter_cleaned_at = dt_util.now().isoformat()

    def reset_brushes_cleaning(self) -> None:
        """The brushes were cleaned."""
        self.brushes_cleaned_at = dt_util.now().isoformat()

    def reset_side_brush_cleaning(self) -> None:
        """The side brush was cleaned."""
        self.side_brush_cleaned_at = dt_util.now().isoformat()

    def reset_cliff_sensors_cleaning(self) -> None:
        """The cliff sensors were cleaned."""
        self.cliff_sensors_cleaned_at = dt_util.now().isoformat()

    def seed_care(self, enabled: bool = True) -> bool:
        """Begin or end the reminders. True when it changed something.

        What was cleaned stays recorded.
        Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar
        """
        if not enabled:
            if self.care_since is None:
                return False
            self.care_since = None
            return True
        if self.care_since is not None:
            return False
        self.care_since = dt_util.now().isoformat()
        return True

    def care_due(
        self, task: CareTask, pets: bool, prime: bool = False,
    ) -> datetime | None:
        """When this task is due, None without reminders.

        Why: docs/development/maintenance.md#cleaning-goes-by-the-calendar
        """
        since = stored_time(self.care_since)
        if since is None:
            return None
        cleaned = stored_time(getattr(self, f"{task.slot}_cleaned_at"))
        start = max(since, cleaned) if cleaned is not None else since
        return start + timedelta(days=task.interval_days(pets, prime))

    def care_schedule(
        self, braava: bool, pets: bool, now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """All tasks of this robot, the earliest first.

        Each: `task`, `last_done`, `due`, `interval_days`, `overdue`.
        """
        now = now or dt_util.now()
        rows: list[tuple[datetime, dict[str, Any]]] = []
        for task in CARE_TASKS:
            if braava and not task.braava:
                continue
            due = self.care_due(task, pets)
            if due is None:
                continue
            rows.append((due, {
                "task": task.slot,
                "last_done": getattr(self, f"{task.slot}_cleaned_at"),
                "due": due.isoformat(),
                "interval_days": task.days_with_pets if pets else task.days,
                "overdue": due <= now,
            }))
        rows.sort(key=lambda r: r[0])
        return [row for _, row in rows]


    def record_estcap_if_needed(self, estcap_mah: float) -> bool:
        """Take the first capacity in mAh. True when it was the first."""
        if self.baseline_estcap is None and estcap_mah > 0:
            self.baseline_estcap = float(estcap_mah)
            _LOGGER.info(
                "MaintenanceStore: baseline_estcap set to %.0f mAh "
                "(converted from raw BMS value)", estcap_mah
            )
            return True
        return False


    def _learned_hours(self, slot: str) -> float | None:
        """The median of the hours between changes, None without one that counts.

        Why: docs/development/maintenance.md#a-learned-life-needs-two-real-changes
        """
        history = getattr(self, f"{slot}_reset_history")
        shortest = self._expected_hours(slot) * LEARNED_MIN_SHARE
        intervals = [
            end - start
            for start, end in zip(history, history[1:])
            if start > 0 and end > start and end - start >= shortest
        ]
        return statistics.median(intervals) if intervals else None

    def _expected_hours(self, slot: str) -> float:
        """The interval of the series, else the general one."""
        for role, spec in CONSUMABLE_ROLES.items():
            if spec.slot == slot:
                return float(self.profile_hours.get(role, spec.default_hours))
        return 0.0

    def forget_learned(self, role: str) -> bool:
        """Forget the learned interval. True when there was one.

        The part that is in stays as it is.
        """
        history = getattr(self, f"{CONSUMABLE_ROLES[role].slot}_reset_history")
        if not history:
            return False
        history.clear()
        return True

    def learned_hours(self, role: str) -> float | None:
        """The learned interval of a part."""
        return self._learned_hours(CONSUMABLE_ROLES[role].slot)

    @property
    def learned_filter_hours(self) -> float | None:
        """The learned interval of the filter."""
        return self.learned_hours("filter")

    @property
    def learned_brush_hours(self) -> float | None:
        """The learned interval of the brushes."""
        return self.learned_hours("main_brush")


    def interval_source(self, role: str, options: Mapping[str, Any]) -> str:
        """Where the interval of a part is from.

        Why: docs/development/maintenance.md#how-long-a-part-lasts
        """
        return self.interval_hours(role, options)[1]

    def threshold_hours(self, role: str, options: Mapping[str, Any]) -> int:
        """The hours set by hand, else those of the series, else the general ones."""
        spec = CONSUMABLE_ROLES[role]
        fallback = self.profile_hours.get(role, spec.default_hours)
        if spec.conf_key is None or spec.conf_key not in options:
            return fallback
        try:
            return int(options[spec.conf_key])
        except (TypeError, ValueError):
            return fallback

    def due_items(
        self, vacuum_state: Mapping[str, Any], options: Mapping[str, Any]
    ) -> list[str]:
        """The parts that are due."""
        current_hr = lifetime_hours(vacuum_state)
        is_mop_device = capabilities.of_state(vacuum_state).has_pad
        items: list[str] = []
        for role, spec in CONSUMABLE_ROLES.items():
            # Not every robot has every part.
            if spec.absent_when is not None and spec.absent_when(dict(vacuum_state)):
                continue
            threshold = self.threshold_hours(role, options)
            if self._is_due(role, current_hr, threshold):
                items.append(
                    spec.mop_due_key
                    if spec.mop_due_key and is_mop_device else spec.due_key
                )
        return items

    def _is_due(self, role: str, current_hr: int, threshold: int) -> bool:
        """Whether the part has served its time. `threshold` is for one the cloud does not count."""
        current_hr = self.hours(current_hr)
        live = self._live_cloud_minutes(role, current_hr)
        if live is not None:
            return live[1] <= 0
        return self.remaining_hours(role, current_hr, threshold) == 0

    def _local_remaining(self, slot: str, current_hr: int, threshold: int) -> int:
        """Hours left by our own count only."""
        effective = round(self._learned_hours(slot) or threshold)
        try:
            reset_hr = int(getattr(self, f"{slot}_reset_hr"))
        except (TypeError, ValueError):
            return effective
        return max(0, effective - (current_hr - reset_hr))

    def remaining_hours(self, role: str, current_hr: int, threshold: int) -> int:
        """Hours left by our own count only."""
        return self._local_remaining(
            CONSUMABLE_ROLES[role].slot, self.hours(current_hr), threshold
        )
