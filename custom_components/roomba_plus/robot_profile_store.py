"""What Roomba+ has learned about one robot, kept over restarts.

Apart from the missions, so that it can be emptied, for example after a move.
Why: docs/development/figures.md#a-robot-is-compared-with-itself
"""
from __future__ import annotations

import logging
import math
import statistics
from datetime import timezone
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .mission_record import MissionRecord
from . import mission_estimate, travel_rooms
from .room_dirt import RoomDirt

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_robot_profile"
STORAGE_VERSION = 1

#: Our own version of the format, not that of Home Assistant. Nothing depends on it yet.
PAYLOAD_VERSION = 1

# A sensor of the home against the dirt found.
_CORR_MIN_SAMPLES = 30          # Pearson only meaningful from here (spec)
_CORR_MAX_SAMPLES = 120         # bounded history per entity
_CORR_PAIR_TOLERANCE_SEC = 3 * 3600  # snapshot ↔ record pairing window

# How many missions it takes. Estimates.
# Why: docs/development/figures.md#a-robot-is-compared-with-itself
_COVERAGE_BASELINE_MIN_MISSIONS = 20

_RELOC_BASELINE_MIN_MISSIONS = 15
# The last missions, which are ranked.
_RELOC_WINDOW = 10
# The missions they are ranked among.
_RELOC_HISTORY_LEN = 60

# One reading per mission.
_ESTCAP_NOISE_MIN_SAMPLES = 10

# The heading in the dock: enough of them, and close together.
# Why: docs/development/figures.md#a-robot-is-compared-with-itself
_DOCK_THETA_MIN_SAMPLES = 5
# In degrees.
_DOCK_THETA_STDEV_THRESHOLD_DEG = 5.0

# A loss counts from this multiple of the noise on.
# Why: docs/development/figures.md#noise-is-not-wear
_ESTCAP_NOISE_SIGNIFICANCE_MULTIPLIER = 2.0
# More than this is no estimate.
_ESTCAP_REMAINING_CYCLES_SANITY_CAP = 10_000
# While the noise is not known: percent per charge. Noise is 0.0001 to 0.0003, a battery at
# 90 % after 300 charges 0.033.
_ESTCAP_FALLBACK_MIN_RATE = 0.01

# Days before the stretch that is judged.
# Why: docs/development/figures.md#a-decline-must-not-hide-in-its-own-past
_HEALTH_SCORE_BASELINE_MIN_DAYS = 14
# The stretch that is judged.
_HEALTH_SCORE_RECENT_WINDOW_DAYS = 14
# The end of the days it is compared with: a gap lies between.
# Why: docs/development/figures.md#a-decline-must-not-hide-in-its-own-past
_HEALTH_SCORE_REFERENCE_EXCLUSION_DAYS = 30
# In multiples of the usual spread.
_HEALTH_SCORE_SIGNIFICANCE_MULTIPLIER = 2.0
# In points, while the spread is not known.
_HEALTH_SCORE_FALLBACK_MIN_DEVIATION = 10.0
_HEALTH_SCORE_HISTORY_MAX_DAYS = 90


@dataclass
class RobotProfileStore:
    """What was learned about one robot. The hours of its parts are copies from `MaintenanceStore`."""

    learned_filter_hours: float | None = None
    learned_brush_hours: float | None = None

    # The median of dirt by weekday, 0 = Monday.
    baseline_by_weekday: dict[int, float] = field(default_factory=dict)

    #: How dirty each room gets, by map (room_dirt.py).
    room_dirt: RoomDirt = field(default_factory=RoomDirt)
    #: Whether the archive's whole history is in it.
    room_dirt_from_archive: bool = False
    # What the sensors showed at the start of the running mission: {"ts", "values": {id: value}}.
    correlation_pending: dict[str, Any] | None = None
    # {entity id: [[value at the start, dirt of the mission], ...]}
    correlation_samples: dict[str, list[list[float]]] = field(default_factory=dict)

    mission_duration_mean: float | None = None
    #: The last sure estimate of the cloud, by "<region>|<params>": two passes take up to twice
    #: as long as one.
    room_estimate_cache: dict[str, float] = field(default_factory=dict)
    #: Missions these times were learned from, newest last. Stored together with the times, or
    #: one could count twice.
    room_times_learned: list[str] = field(default_factory=list)
    #: Each run behind the means, so that a mission can be taken out again.
    room_runs: list[dict[str, Any]] = field(default_factory=list)
    #: Whether the runs of older missions have been worked out, once.
    room_runs_seeded: bool = False
    #: Room changes seen on the way against those of the cloud: can this robot be trusted?
    travel_checks: list[dict[str, Any]] = field(default_factory=list)
    mission_duration_std: float | None = None
    mission_area_mean: float | None = None
    #: The time of a mission outside of its rooms, in seconds.
    mission_overhead_sec: float | None = None
    #: The mean of whole-home runs without recharging, in seconds.
    whole_home_mean_sec: float | None = None
    #: What `battery_estimate.BatteryClock` has learned.
    battery_clock: dict[str, Any] | None = None

    coverage_baseline: float | None = None
    coverage_mission_count: int = 0

    # How often the robot had to find its place again: mean, last missions, longer history.
    # Counted apart: a 600 or 900 does not send it.
    reloc_baseline: float | None = None
    reloc_mission_count: int = 0
    recent_relocs: list[int] = field(default_factory=list)
    reloc_history: list[int] = field(default_factory=list)

    # The noise of the capacity: mean and spread, by Welford's method.
    estcap_noise_mean: float | None = None
    estcap_noise_m2: float = 0.0   # Welford's running sum of squared deviations
    estcap_noise_count: int = 0

    # Sums of sine and cosine: a mean of degrees is wrong around 0.
    dock_theta_sin_sum: float = 0.0
    dock_theta_cos_sum: float = 0.0
    dock_theta_count: int = 0
    # The last capacity, for the step to the next.
    last_estcap_mah: float | None = None

    # [{"date", "score"}], newest last. No running mean: a decline would hide in it.
    # Why: docs/development/figures.md#a-decline-must-not-hide-in-its-own-past
    health_score_history: list[dict[str, Any]] = field(default_factory=list)

    # The robot's own area counter can stand still for weeks. Since when, is shown.
    # Why: docs/development/sensors.md#the-larger-of-two-areas-is-shown
    lifetime_sqft_last_value: float | None = None
    lifetime_sqft_last_changed_at: str | None = None

    # Why: docs/development/figures.md#energy-only-goes-up
    lifetime_energy_kwh_high_water: float = 0.0


    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        """Read what was stored."""
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("RobotProfileStore: no persisted data for %s", entry_id)
            return
        # Without a version it is version 1.
        stored_version = int(data.get("payload_version", 1) or 1)
        if stored_version > PAYLOAD_VERSION:
            _LOGGER.warning(
                "RobotProfileStore: stored payload is version %d, this release "
                "understands %d — not loading it. Learned measurements start over. The file is "
                "left intact for a newer release to read.",
                stored_version, PAYLOAD_VERSION,
            )
            return
        try:
            lf = data.get("learned_filter_hours")
            self.learned_filter_hours = float(lf) if lf is not None else None
            lb = data.get("learned_brush_hours")
            self.learned_brush_hours = float(lb) if lb is not None else None

            # JSON has only strings as keys. The value can be null in a damaged file.
            raw_wdb = data.get("baseline_by_weekday") or {}
            if not isinstance(raw_wdb, dict):
                raw_wdb = {}
            self.baseline_by_weekday = {int(k): float(v) for k, v in raw_wdb.items()}

            # The older `room_dirt_index` is not read: it counted missions more than once.
            self.room_dirt = RoomDirt.from_dict(data.get("room_dirt"))
            self.room_dirt_from_archive = data.get("room_dirt_from_archive") is True
            raw_cache = data.get("room_estimate_cache") or {}
            self.room_estimate_cache = {
                str(k): float(v)
                for k, v in raw_cache.items()
                if isinstance(v, (int, float)) and v > 0
            }
            raw_learned = data.get("room_times_learned") or []
            self.room_times_learned = [
                str(k) for k in raw_learned if isinstance(k, (str, int))
            ] if isinstance(raw_learned, list) else []
            self.room_runs = _valid_runs(data.get("room_runs"))
            self.room_runs_seeded = data.get("room_runs_seeded") is True
            self.travel_checks = travel_rooms.valid_checks(data.get("travel_checks"))
            pend = data.get("correlation_pending")
            self.correlation_pending = pend if isinstance(pend, dict) else None
            raw_corr = data.get("correlation_samples") or {}
            self.correlation_samples = {
                str(k): [[float(a), float(b)] for a, b in v]
                for k, v in raw_corr.items()
                if isinstance(v, list)
            }

            dm = data.get("mission_duration_mean")
            self.mission_duration_mean = float(dm) if dm is not None else None
            ds = data.get("mission_duration_std")
            self.mission_duration_std = float(ds) if ds is not None else None
            am = data.get("mission_area_mean")
            self.mission_area_mean = float(am) if am is not None else None
            mo = data.get("mission_overhead_sec")
            self.mission_overhead_sec = float(mo) if mo is not None else None
            wh = data.get("whole_home_mean_sec")
            self.whole_home_mean_sec = float(wh) if wh is not None else None
            bc = data.get("battery_clock")
            self.battery_clock = dict(bc) if isinstance(bc, dict) else None

            cb = data.get("coverage_baseline")
            self.coverage_baseline = float(cb) if cb is not None else None
            self.coverage_mission_count = int(data.get("coverage_mission_count", 0))

            rb = data.get("reloc_baseline")
            self.reloc_baseline = float(rb) if rb is not None else None
            self.reloc_mission_count = int(data.get("reloc_mission_count", 0))
            raw_relocs = data.get("recent_relocs", [])
            self.recent_relocs = [int(v) for v in raw_relocs][-_RELOC_WINDOW:]
            raw_history = data.get("reloc_history", [])
            self.reloc_history = [int(v) for v in raw_history][-_RELOC_HISTORY_LEN:]

            enm = data.get("estcap_noise_mean")
            self.estcap_noise_mean = float(enm) if enm is not None else None
            self.estcap_noise_m2 = float(data.get("estcap_noise_m2", 0.0))
            self.estcap_noise_count = int(data.get("estcap_noise_count", 0))
            self.dock_theta_sin_sum = float(data.get("dock_theta_sin_sum", 0.0))
            self.dock_theta_cos_sum = float(data.get("dock_theta_cos_sum", 0.0))
            self.dock_theta_count = int(data.get("dock_theta_count", 0))
            lec = data.get("last_estcap_mah")
            self.last_estcap_mah = float(lec) if lec is not None else None

            raw_history = data.get("health_score_history", [])
            self.health_score_history = [
                {"date": str(entry.get("date")), "score": float(entry.get("score"))}
                for entry in raw_history
                if entry.get("date") is not None and entry.get("score") is not None
            ][-_HEALTH_SCORE_HISTORY_MAX_DAYS:]

            lsv = data.get("lifetime_sqft_last_value")
            self.lifetime_sqft_last_value = float(lsv) if lsv is not None else None
            self.lifetime_sqft_last_changed_at = data.get("lifetime_sqft_last_changed_at")
            lekw = data.get("lifetime_energy_kwh_high_water")
            self.lifetime_energy_kwh_high_water = float(lekw) if lekw is not None else 0.0

            _LOGGER.debug(
                "RobotProfileStore: loaded — rooms=%d coverage_baseline=%s",
                len(data.get("room_dirt") or {}),
                f"{self.coverage_baseline:.3f}" if self.coverage_baseline else "None",
            )
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            _LOGGER.warning("RobotProfileStore: failed to load data: %s", exc)

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        """Store everything."""
        # Without it, everything stays in memory only. `_hass_of` can give None.
        if hass is None:
            return
        store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save({
            "payload_version": PAYLOAD_VERSION,
            "learned_filter_hours": self.learned_filter_hours,
            "learned_brush_hours": self.learned_brush_hours,
            "baseline_by_weekday": {str(k): v for k, v in self.baseline_by_weekday.items()},
            "room_estimate_cache": self.room_estimate_cache,
            "room_times_learned": self.room_times_learned,
            "room_runs": self.room_runs,
            "room_runs_seeded": self.room_runs_seeded,
            "travel_checks": self.travel_checks,
            "room_dirt": self.room_dirt.to_dict(),
            "room_dirt_from_archive": self.room_dirt_from_archive,
            "correlation_pending": self.correlation_pending,
            "correlation_samples": self.correlation_samples,
            "mission_duration_mean": self.mission_duration_mean,
            "mission_duration_std": self.mission_duration_std,
            "mission_area_mean": self.mission_area_mean,
            "mission_overhead_sec": self.mission_overhead_sec,
            "whole_home_mean_sec": self.whole_home_mean_sec,
            "battery_clock": self.battery_clock,
            "coverage_baseline": self.coverage_baseline,
            "coverage_mission_count": self.coverage_mission_count,
            "reloc_baseline": self.reloc_baseline,
            "reloc_mission_count": self.reloc_mission_count,
            "recent_relocs": self.recent_relocs,
            "reloc_history": self.reloc_history,
            "estcap_noise_mean": self.estcap_noise_mean,
            "estcap_noise_m2": self.estcap_noise_m2,
            "estcap_noise_count": self.estcap_noise_count,
            "dock_theta_sin_sum": self.dock_theta_sin_sum,
            "dock_theta_cos_sum": self.dock_theta_cos_sum,
            "dock_theta_count": self.dock_theta_count,
            "last_estcap_mah": self.last_estcap_mah,
            "health_score_history": self.health_score_history,
            "lifetime_sqft_last_value": self.lifetime_sqft_last_value,
            "lifetime_sqft_last_changed_at": self.lifetime_sqft_last_changed_at,
            "lifetime_energy_kwh_high_water": self.lifetime_energy_kwh_high_water,
        })

    async def async_reset(self, hass: HomeAssistant, entry_id: str) -> None:
        """Forget what was learned, and store that. The missions stay."""
        self.learned_filter_hours = None
        self.learned_brush_hours = None
        self.baseline_by_weekday = {}
        self.room_dirt.clear()
        # Forgotten on purpose: the old history does not come back.
        self.room_dirt_from_archive = True
        self.correlation_pending = None
        self.correlation_samples = {}
        self.mission_duration_mean = None
        self.mission_duration_std = None
        self.mission_area_mean = None
        self.mission_overhead_sec = None
        self.whole_home_mean_sec = None
        self.battery_clock = None
        self.coverage_baseline = None
        self.coverage_mission_count = 0
        self.reloc_baseline = None
        self.reloc_mission_count = 0
        self.recent_relocs = []
        self.reloc_history = []
        self.estcap_noise_mean = None
        self.estcap_noise_m2 = 0.0
        self.estcap_noise_count = 0
        self.dock_theta_sin_sum = 0.0
        self.dock_theta_cos_sum = 0.0
        self.dock_theta_count = 0
        self.last_estcap_mah = None
        self.health_score_history = []
        self.lifetime_sqft_last_value = None
        self.lifetime_sqft_last_changed_at = None
        self.lifetime_energy_kwh_high_water = 0.0
        await self.async_save(hass, entry_id)
        _LOGGER.info("RobotProfileStore: reset for entry %s", entry_id)


    def update_coverage_baseline(self, ratio: float) -> None:
        """Count one mission into the usual coverage, a plain mean.

        Why: docs/development/figures.md#a-robot-is-compared-with-itself
        """
        self.coverage_mission_count += 1
        if self.coverage_baseline is None:
            self.coverage_baseline = ratio
        else:
            n = self.coverage_mission_count
            self.coverage_baseline = self.coverage_baseline + (ratio - self.coverage_baseline) / n
        _LOGGER.debug(
            "RobotProfileStore: coverage baseline → %.3f (n=%d)",
            self.coverage_baseline, self.coverage_mission_count,
        )

    def update_reloc_baseline(self, relocs: int) -> None:
        """Count one finished cleaning mission that reported how often the robot looked for its place."""
        self.reloc_mission_count += 1
        if self.reloc_baseline is None:
            self.reloc_baseline = float(relocs)
        else:
            n = self.reloc_mission_count
            self.reloc_baseline = self.reloc_baseline + (relocs - self.reloc_baseline) / n

        self.recent_relocs.append(relocs)
        self.recent_relocs = self.recent_relocs[-_RELOC_WINDOW:]

        self.reloc_history.append(relocs)
        self.reloc_history = self.reloc_history[-_RELOC_HISTORY_LEN:]

        _LOGGER.debug(
            "RobotProfileStore: reloc baseline → %.3f (n=%d), window=%s",
            self.reloc_baseline, self.reloc_mission_count, self.recent_relocs,
        )

    @property
    def reloc_baseline_ready(self) -> bool:
        """Whether there are enough missions."""
        return (
            self.reloc_baseline is not None
            and self.reloc_mission_count >= _RELOC_BASELINE_MIN_MISSIONS
        )

    def reloc_percentile_rank(self) -> float | None:
        """The rank of the last missions among this robot's own, 0 to 100, None with too few.

        Equal values share their rank.
        Why: docs/development/figures.md#a-robot-is-compared-with-itself
        """
        if len(self.reloc_history) < _RELOC_BASELINE_MIN_MISSIONS or not self.recent_relocs:
            return None
        current = sum(self.recent_relocs) / len(self.recent_relocs)
        less = sum(1 for v in self.reloc_history if v < current)
        equal = sum(1 for v in self.reloc_history if v == current)
        total = len(self.reloc_history)
        return round((less + 0.5 * equal) / total * 100, 1)

    def forget_battery_readings(self) -> None:
        """A new battery: the step to its capacity is no noise."""
        self.estcap_noise_mean = None
        self.estcap_noise_m2 = 0.0
        self.estcap_noise_count = 0
        self.last_estcap_mah = None

    def update_estcap_noise(self, estcap_delta: float) -> None:
        """Count one step between two readings of the capacity into the noise."""
        self.estcap_noise_count += 1
        delta = estcap_delta - (self.estcap_noise_mean or 0.0)
        if self.estcap_noise_mean is None:
            self.estcap_noise_mean = estcap_delta
        else:
            self.estcap_noise_mean += delta / self.estcap_noise_count
        delta2 = estcap_delta - self.estcap_noise_mean
        self.estcap_noise_m2 += delta * delta2

    @property
    def estcap_noise_stdev(self) -> float | None:
        """The spread of the steps, None with fewer than two."""
        if self.estcap_noise_count < 2:
            return None
        return float((self.estcap_noise_m2 / (self.estcap_noise_count - 1)) ** 0.5)

    @property
    def estcap_noise_ready(self) -> bool:
        """Whether there are enough steps."""
        return self.estcap_noise_count >= _ESTCAP_NOISE_MIN_SAMPLES

    def update_dock_theta_baseline(self, theta_deg: float) -> None:
        """Count the heading of one undisturbed docking.

        Not after the robot was stuck: it may stand askew.
        Why: docs/development/figures.md#a-robot-is-compared-with-itself
        """
        rad = math.radians(theta_deg)
        self.dock_theta_sin_sum += math.sin(rad)
        self.dock_theta_cos_sum += math.cos(rad)
        self.dock_theta_count += 1
        _LOGGER.debug(
            "RobotProfileStore: dock_theta_baseline -> %.1f° (n=%d, stdev=%s)",
            self.dock_theta_baseline or 0.0, self.dock_theta_count,
            f"{self.dock_theta_circular_stdev_deg:.2f}"
            if self.dock_theta_circular_stdev_deg is not None else "n/a",
        )

    @property
    def dock_theta_baseline(self) -> float | None:
        """The mean heading in the dock in degrees, 0 to 360, or None."""
        if self.dock_theta_count == 0:
            return None
        mean_rad = math.atan2(
            self.dock_theta_sin_sum / self.dock_theta_count,
            self.dock_theta_cos_sum / self.dock_theta_count,
        )
        return math.degrees(mean_rad) % 360.0

    @property
    def dock_theta_resultant_length(self) -> float | None:
        """How well the headings agree: 1 all the same, 0 none like the other. None without any."""
        if self.dock_theta_count == 0:
            return None
        n = self.dock_theta_count
        return float(
            (
                (self.dock_theta_sin_sum / n) ** 2
                + (self.dock_theta_cos_sum / n) ** 2
            )
            ** 0.5
        )

    @property
    def dock_theta_circular_stdev_deg(self) -> float | None:
        """Their spread in degrees, sqrt(-2 ln R). None where they cancel out or there are none."""
        r = self.dock_theta_resultant_length
        if r is None or r <= 1e-9:
            return None
        return math.degrees((-2.0 * math.log(r)) ** 0.5)

    @property
    def dock_theta_baseline_ready(self) -> bool:
        """Whether there are enough headings, close enough together."""
        if self.dock_theta_count < _DOCK_THETA_MIN_SAMPLES:
            return False
        stdev = self.dock_theta_circular_stdev_deg
        return stdev is not None and stdev <= _DOCK_THETA_STDEV_THRESHOLD_DEG

    def record_estcap_observation(self, current_estcap_mah: float) -> None:
        """Take one reading of the capacity per mission. The first gives no step yet."""
        if self.last_estcap_mah is not None:
            self.update_estcap_noise(current_estcap_mah - self.last_estcap_mah)
        self.last_estcap_mah = current_estcap_mah

    def degradation_rate_is_significant(self, degradation_rate: float, cycles: int) -> bool:
        """Whether the loss is more than noise. While the noise is not known, a fixed limit decides.

        Why: docs/development/figures.md#noise-is-not-wear
        """
        if not self.estcap_noise_ready:
            return degradation_rate >= _ESTCAP_FALLBACK_MIN_RATE
        stdev = self.estcap_noise_stdev
        if stdev is None or stdev <= 0:
            return degradation_rate >= _ESTCAP_FALLBACK_MIN_RATE
        observed_total_drop = degradation_rate * max(cycles, 1)
        expected_noise_drift = stdev * (max(cycles, 1) ** 0.5)
        return bool(observed_total_drop > expected_noise_drift * _ESTCAP_NOISE_SIGNIFICANCE_MULTIPLIER)

    @staticmethod
    def cap_remaining_cycles(remaining_cycles: float) -> float | None:
        """The charges left, None where there are too many to believe."""
        if remaining_cycles > _ESTCAP_REMAINING_CYCLES_SANITY_CAP:
            return None
        return remaining_cycles

    def record_health_score(self, score: float, today_iso: str) -> None:
        """Take today's score. A later one of the same day replaces it."""
        if self.health_score_history and self.health_score_history[-1]["date"] == today_iso:
            self.health_score_history[-1]["score"] = score
            return

        self.health_score_history.append({"date": today_iso, "score": score})
        self.health_score_history = self.health_score_history[-_HEALTH_SCORE_HISTORY_MAX_DAYS:]

        _LOGGER.debug(
            "RobotProfileStore: health_score recorded %.1f for %s (n=%d)",
            score, today_iso, len(self.health_score_history),
        )

    def _reference_scores(self) -> list[float]:
        """The scores before the gap.

        Why: docs/development/figures.md#a-decline-must-not-hide-in-its-own-past
        """
        return [
            e["score"]
            for e in self.health_score_history[:-_HEALTH_SCORE_REFERENCE_EXCLUSION_DAYS]
        ]

    @property
    def health_score_stdev(self) -> float | None:
        """Their spread, None with too few."""
        reference = self._reference_scores()
        if len(reference) < 2:
            return None
        return statistics.stdev(reference)

    @property
    def health_score_baseline(self) -> float | None:
        """Their mean, None without any."""
        reference = self._reference_scores()
        if not reference:
            return None
        return statistics.mean(reference)

    @property
    def health_score_baseline_ready(self) -> bool:
        """Whether there are enough of them."""
        return len(self._reference_scores()) >= _HEALTH_SCORE_BASELINE_MIN_DAYS

    def health_score_trend(self) -> str | None:
        """'improving', 'stable' or 'declining' against this robot's own past, None with too little.

        Why: docs/development/figures.md#a-decline-must-not-hide-in-its-own-past
        """
        if not self.health_score_baseline_ready:
            return None

        recent = self.health_score_history[-_HEALTH_SCORE_RECENT_WINDOW_DAYS:]
        reference = self._reference_scores()
        if not recent or not reference:
            return None

        recent_mean = sum(e["score"] for e in recent) / len(recent)
        reference_mean = statistics.mean(reference)
        deviation = recent_mean - reference_mean

        stdev = self.health_score_stdev
        if stdev is None or stdev <= 0:
            threshold = _HEALTH_SCORE_FALLBACK_MIN_DEVIATION
        else:
            threshold = stdev * _HEALTH_SCORE_SIGNIFICANCE_MULTIPLIER

        if deviation < -threshold:
            return "declining"
        if deviation > threshold:
            return "improving"
        return "stable"

    def health_score_declining_days(self) -> int:
        """How many of the last days in a row lie clearly below the usual."""
        if not self.health_score_baseline_ready:
            return 0

        reference = self._reference_scores()
        stdev = self.health_score_stdev
        threshold = (
            stdev * _HEALTH_SCORE_SIGNIFICANCE_MULTIPLIER
            if stdev is not None and stdev > 0
            else _HEALTH_SCORE_FALLBACK_MIN_DEVIATION
        )
        cutoff = statistics.mean(reference) - threshold

        count = 0
        for entry in reversed(self.health_score_history):
            if entry["score"] < cutoff:
                count += 1
            else:
                break
        return count

    @staticmethod
    def room_accessibility_scores(
        coverage_by_room: dict[str, float],
        stuck_by_room: dict[str, int],
        time_per_area_by_room: dict[str, float],
    ) -> dict[str, dict[str, Any]]:
        """{room: {"score": 0 to 100, "limiting_factor"}}: how easily the robot gets through a room.

        Of the share covered, the number of times it got stuck, and the seconds per m². The last two
        are held against the mean of its rooms. The factor is the lowest of the three:
        "coverage_gap", "obstacle_density" or "narrow_passages".
        """
        all_rids = set(coverage_by_room) | set(stuck_by_room) | set(time_per_area_by_room)
        if not all_rids:
            return {}

        stuck_values = [v for v in stuck_by_room.values() if v is not None]
        stuck_mean = sum(stuck_values) / len(stuck_values) if stuck_values else 0.0

        time_values = [v for v in time_per_area_by_room.values() if v is not None and v > 0]
        time_mean = sum(time_values) / len(time_values) if time_values else 0.0

        results: dict[str, dict[str, Any]] = {}
        for rid in all_rids:
            components: list[tuple[str, float]] = []

            coverage_val = coverage_by_room.get(rid)
            if coverage_val is not None:
                coverage_score = max(0.0, min(100.0, coverage_val * 100.0))
                components.append(("coverage_gap", coverage_score))

            stuck_val = stuck_by_room.get(rid)
            if stuck_val is not None:
                if stuck_mean <= 0:
                    stuck_score = 100.0
                else:
                    ratio = stuck_val / stuck_mean
                    # 100 points at the mean, 0 at three times that.
                    stuck_score = max(0.0, min(100.0, 100.0 - (ratio - 1.0) * 50.0))
                components.append(("obstacle_density", stuck_score))

            time_val = time_per_area_by_room.get(rid)
            if time_val is not None and time_val > 0 and time_mean > 0:
                ratio = time_val / time_mean
                time_score = max(0.0, min(100.0, 100.0 - (ratio - 1.0) * 50.0))
                components.append(("narrow_passages", time_score))

            if not components:
                results[rid] = {"score": None, "limiting_factor": None}
                continue

            overall = sum(s for _, s in components) / len(components)
            limiting_name, _ = min(components, key=lambda c: c[1])
            results[rid] = {
                "score": round(overall, 1),
                "limiting_factor": limiting_name,
            }
        return results

    def update_lifetime_sqft_tracking(self, current_sqft: float) -> bool:
        """Note when the area counter moves. True when it did, so that it is stored."""
        if (
            self.lifetime_sqft_last_value is not None
            and current_sqft == self.lifetime_sqft_last_value
        ):
            return False
        self.lifetime_sqft_last_value = current_sqft
        self.lifetime_sqft_last_changed_at = dt_util.now().isoformat()
        return True

    def update_energy_high_water(self, candidate_kwh: float) -> float:
        """Keep the highest value.

        Why: docs/development/figures.md#energy-only-goes-up
        """
        if candidate_kwh > self.lifetime_energy_kwh_high_water:
            self.lifetime_energy_kwh_high_water = candidate_kwh
        return self.lifetime_energy_kwh_high_water

    @property
    def lifetime_sqft_days_unchanged(self) -> float | None:
        """Days since the area counter moved, None before the first reading."""
        if self.lifetime_sqft_last_changed_at is None:
            return None
        try:
            last = dt_util.parse_datetime(self.lifetime_sqft_last_changed_at)
        except (TypeError, ValueError):
            return None
        if last is None:
            return None
        return (dt_util.now() - last).total_seconds() / 86400

    @property
    def coverage_baseline_ready(self) -> bool:
        """Whether there are enough missions."""
        return (
            self.coverage_baseline is not None
            and self.coverage_mission_count >= _COVERAGE_BASELINE_MIN_MISSIONS
        )

    @property
    def mission_duration_mean_sec(self) -> int:
        """The usual length of a mission in seconds, 0 where it is not known."""
        return round((self.mission_duration_mean or 0) * 60)

    def coverage_ratio(self, current: float | None) -> float | None:
        """`current` against the usual coverage. None while that is not known."""
        if current is None or not self.coverage_baseline_ready:
            return None
        baseline = self.coverage_baseline
        if not baseline or baseline <= 0:
            return None
        return current / baseline

    def update_mission_stats(
        self,
        records: list[MissionRecord],
    ) -> bool:
        """Work out the usual length and area from the last 30 days. True when something was."""
        durations = [
            r.duration_min
            for r in records
            if r.duration_min is not None and r.duration_min > 0
        ]
        areas = [
            r.area_sqft
            for r in records
            if r.area_sqft is not None and r.area_sqft > 0
        ]
        wrote = False
        if len(durations) >= 5:
            self.mission_duration_mean = statistics.mean(durations)
            self.mission_duration_std = (
                statistics.stdev(durations) if len(durations) >= 2 else 0.0
            )
            wrote = True
        if len(areas) >= 5:
            self.mission_area_mean = statistics.mean(areas)
            wrote = True
        # Kept once learned.
        overhead = mission_estimate.learned_overhead_sec(records)
        if overhead is not None and overhead != self.mission_overhead_sec:
            self.mission_overhead_sec = overhead
            wrote = True
        whole = mission_estimate.whole_home_mean_sec(records)
        if whole is not None and whole != self.whole_home_mean_sec:
            self.whole_home_mean_sec = whole
            wrote = True
        return wrote

    def record_correlation_snapshot(
        self, values: dict[str, float], ts: float
    ) -> None:
        """Note what the chosen sensors show at the start of a mission."""
        clean = {
            str(k): float(v) for k, v in values.items()
            if isinstance(v, (int, float))
        }
        self.correlation_pending = {"ts": float(ts), "values": clean} if clean else None

    def finalize_correlation(
        self, record_started_iso: str | None, dirt: float | None
    ) -> bool:
        """Pair it with the dirt of the mission that started then. True when it was.

        Without a match it waits for its own mission.
        """
        if self.correlation_pending is None or dirt is None:
            return False
        if not record_started_iso or not isinstance(record_started_iso, str):
            return False
        started = dt_util.parse_datetime(record_started_iso)
        if started is None:
            return False
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        delta = abs(started.timestamp() - float(self.correlation_pending["ts"]))
        if delta > _CORR_PAIR_TOLERANCE_SEC:
            return False
        changed = False
        for eid, value in (self.correlation_pending.get("values") or {}).items():
            samples = self.correlation_samples.setdefault(eid, [])
            samples.append([float(value), float(dirt)])
            if len(samples) > _CORR_MAX_SAMPLES:
                del samples[: len(samples) - _CORR_MAX_SAMPLES]
            changed = True
        self.correlation_pending = None
        return changed

    def correlation_results(self) -> dict[str, dict[str, Any]]:
        """Pearson's r for each sensor with enough pairs. A sensor that never moves is left out."""
        out: dict[str, dict[str, Any]] = {}
        for eid, samples in self.correlation_samples.items():
            n = len(samples)
            if n < _CORR_MIN_SAMPLES:
                out[eid] = {"r": None, "n": n}
                continue
            xs = [s[0] for s in samples]
            ys = [s[1] for s in samples]
            try:
                r = statistics.correlation(xs, ys)
            except statistics.StatisticsError:
                out[eid] = {"r": None, "n": n}
                continue
            out[eid] = {"r": round(r, 3), "n": n}
        return out


    def compute_health_score(
        self,
        battery_retention_pct: float | None,
        nav_efficiency_ratio: float | None,
        cleaning_speed_trend: str | None,
        consecutive_anomalous: int,
        stuck_rate_30d: float | None,
    ) -> tuple[float | None, dict[str, Any]]:
        """(score 0 to 100, its parts and the weakest of them).

        (None, {}) with fewer than three parts. What is missing leaves its weight to the others.
        Why: docs/development/figures.md#the-two-scores
        """
        components: list[tuple[str, float, float]] = []   # (name, score, weight)

        if battery_retention_pct is not None:
            s = max(0.0, min(100.0, (float(battery_retention_pct) - 50.0) * 2.0))
            components.append(("battery_retention", s, 0.25))

        if self.coverage_baseline_ready and nav_efficiency_ratio is not None:
            s = max(0.0, min(100.0, (float(nav_efficiency_ratio) - 0.5) * 200.0))
            components.append(("nav_efficiency", s, 0.20))

        _trend_pts = {"improving": 100.0, "stable": 80.0, "declining": 40.0}
        if cleaning_speed_trend in _trend_pts:
            components.append(("cleaning_speed_trend", _trend_pts[cleaning_speed_trend], 0.20))

        _anomaly_pts = {0: 100.0, 1: 70.0, 2: 40.0}
        anomaly_score = _anomaly_pts.get(consecutive_anomalous, 10.0)
        components.append(("anomaly_rate", anomaly_score, 0.20))  # always available

        if stuck_rate_30d is not None:
            s = max(0.0, min(100.0, (0.30 - float(stuck_rate_30d)) / 0.25 * 100.0))
            components.append(("stuck_rate", s, 0.15))

        if len(components) < 3:
            return None, {}

        total_weight = sum(w for _, _, w in components)
        if total_weight == 0:
            return None, {}

        score = sum(s * w for _, s, w in components) / total_weight
        score = round(min(100.0, max(0.0, score)), 1)

        # Named only when it is really weak.
        weakest_name, weakest_score = min(
            ((name, s) for name, s, _ in components), key=lambda t: t[1]
        )
        breakdown: dict[str, Any] = {
            "battery_retention_pct": battery_retention_pct,
            "nav_efficiency_ratio": nav_efficiency_ratio,
            "cleaning_speed_trend": cleaning_speed_trend,
            "consecutive_anomalous": consecutive_anomalous,
            "stuck_rate_30d": stuck_rate_30d,
            "weakest_signal": weakest_name if weakest_score < 60.0 else None,
        }
        return score, breakdown


def _valid_runs(raw: Any) -> list[dict[str, Any]]:
    """The runs that can be read."""
    if not isinstance(raw, list):
        return []
    runs: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        mission, room, seconds = item.get("mission"), item.get("room"), item.get("seconds")
        mode = item.get("mode")
        if (
            isinstance(mission, str) and isinstance(room, str)
            and isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
            and seconds > 0 and (mode is None or isinstance(mode, str))
        ):
            runs.append({
                "mission": mission, "room": room, "mode": mode,
                "seconds": float(seconds), "excluded": item.get("excluded") is True,
            })
    return runs
