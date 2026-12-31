"""Starts a robot when a mission found much dirt.

Why: docs/development/demand-cleaning.md#two-ways-to-tell
"""
from __future__ import annotations

import logging
import statistics
from datetime import UTC, datetime, timedelta
from typing import Any, TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from homeassistant.helpers.storage import Store

    from .cloud_coordinator import IrobotCloudCoordinator
    from .models import RoombaConfigEntry, RoombaData


from .mission_status import MissionStatus
from .prime_dirt import dirty_rooms
from .room_cleaning import async_get_room_cleaning_backend
from .structural_failures import record_failure, record_success
from .mission_record import MissionRecord
from .prime_coordinator import prime_current_state
from .prime_rest import prime_rest

_LOGGER = logging.getLogger(__name__)


STORAGE_KEY_PREFIX = "roomba_plus_dirt_threshold"
STORAGE_VERSION    = 1

# With fewer missions nothing is judged.
MIN_RECORDS = 5

# The last missions that make the usual.
BASELINE_WINDOW = 20

# This many times the usual is dirty.
TRIGGER_MULTIPLIER_DEFAULT = 1.5

MIN_GAP_HOURS = 6

CONF_DEMAND_CLEANING_ENABLED   = "demand_cleaning_enabled"
CONF_DEMAND_MULTIPLIER         = "demand_clean_multiplier"


class DirtThresholdManager:
    """Judges the dirt after each mission, and starts the robot."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: "RoombaConfigEntry",
    ) -> None:
        self._hass = hass
        self._entry = config_entry
        self._last_trigger_time: datetime | None = None
        self._store: "Store[dict[str, Any]] | None" = None
        # The usual by weekday.
        self._baseline_by_weekday: dict[int, float] = {}

    def _get_store(self, entry_id: str) -> "Store[dict[str, Any]]":
        """The store, made on first use."""
        if self._store is None:
            from homeassistant.helpers.storage import Store
            self._store = Store(
                self._hass,
                STORAGE_VERSION,
                f"{STORAGE_KEY_PREFIX}_{entry_id}",
                private=True,
            )
        return self._store


    async def async_load(self, entry_id: str) -> None:
        """Read the last start and the usual by weekday."""
        store = self._get_store(entry_id)
        data = await store.async_load()
        if data and isinstance(data, dict):
            ts = data.get("last_trigger_time")
            if ts:
                try:
                    self._last_trigger_time = datetime.fromisoformat(ts)
                except ValueError:
                    _LOGGER.warning(
                        "DirtThresholdManager: invalid stored timestamp %r — resetting", ts
                    )
            stored_wdb = data.get("baseline_by_weekday", {})
            if isinstance(stored_wdb, dict):
                self._baseline_by_weekday = {
                    int(k): float(v) for k, v in stored_wdb.items()
                }
        _LOGGER.debug(
            "DirtThresholdManager: loaded, last_trigger=%s weekday_baselines=%d",
            self._last_trigger_time, len(self._baseline_by_weekday),
        )

    async def async_save(self, entry_id: str) -> None:
        """Store them."""
        store = self._get_store(entry_id)
        await store.async_save({
            "version": STORAGE_VERSION,
            "last_trigger_time": (
                self._last_trigger_time.isoformat() if self._last_trigger_time else None
            ),
            "baseline_by_weekday": self._baseline_by_weekday,
        })


    @property
    def last_trigger_time(self) -> datetime | None:
        """The last start for dirt, or None."""
        return self._last_trigger_time

    @property
    def enabled(self) -> bool:
        """Whether the user wants it."""
        return bool(self._entry.options.get(CONF_DEMAND_CLEANING_ENABLED, False))

    def compute_baseline(self, records: list[MissionRecord]) -> float | None:
        """The median over the last missions, None with too few."""
        densities = [
            d for r in records[:BASELINE_WINDOW]
            if (d := r.dirt_per_m2) is not None
        ]
        if len(densities) < MIN_RECORDS:
            _LOGGER.debug(
                "DirtThresholdManager: baseline unavailable — only %d usable records "
                "(need %d)", len(densities), MIN_RECORDS
            )
            return None
        return statistics.median(densities)

    def _update_weekday_baseline(
        self, records: list[MissionRecord], weekday: int
    ) -> None:
        """Work out the usual of this weekday, from four missions on."""
        cutoff_ts = (datetime.now(UTC) - timedelta(weeks=12)).timestamp()
        day_densities: list[float] = []
        for r in records:
            ts = r.start_ts or r.end_ts
            if not ts or ts < cutoff_ts:
                continue
            # Home Assistant's time zone, not the server's.
            if dt_util.as_local(datetime.fromtimestamp(ts, tz=UTC)).weekday() != weekday:
                continue
            d = r.dirt_per_m2
            if d is not None:
                day_densities.append(d)
        if len(day_densities) >= 4:
            self._baseline_by_weekday[weekday] = statistics.median(day_densities)
        elif weekday in self._baseline_by_weekday:
            # Too few now: the old one stays.
            pass

    def should_trigger(
        self,
        records: list[MissionRecord],
        multiplier: float | None = None,
    ) -> tuple[bool, str]:
        """(whether it is dirty, why), for a Classic robot. `records` are newest first.

        Why: docs/development/demand-cleaning.md#two-ways-to-tell
        """
        if not records:
            return False, "no cloud records"

        today_wd = dt_util.now().weekday()
        self._update_weekday_baseline(records, today_wd)

        weekday_baseline = self._baseline_by_weekday.get(today_wd)
        flat_baseline = self.compute_baseline(records)

        baseline = weekday_baseline if weekday_baseline is not None else flat_baseline
        if baseline is None:
            return False, f"insufficient records for baseline (need {MIN_RECORDS})"
        if baseline <= 0:
            return False, "baseline is zero — skipping"

        current = records[0].dirt_per_m2 if records else None
        if current is None:
            return False, "most recent record missing dirt/sqft fields"

        mult = multiplier if multiplier is not None else TRIGGER_MULTIPLIER_DEFAULT
        threshold = baseline * mult
        if current <= threshold:
            return False, (
                f"density {current:.3f} ≤ threshold {threshold:.3f} "
                f"(baseline {baseline:.3f} × {mult}, "
                f"{'weekday' if weekday_baseline is not None else 'flat'})"
            )

        if self._last_trigger_time is not None:
            elapsed = datetime.now(UTC) - self._last_trigger_time
            if elapsed < timedelta(hours=MIN_GAP_HOURS):
                return False, (
                    f"min gap not elapsed — last trigger {elapsed.total_seconds()/3600:.1f}h ago "
                    f"(need {MIN_GAP_HOURS}h)"
                )

        return True, (
            f"density {current:.3f} > threshold {threshold:.3f} "
            f"(baseline {baseline:.3f} × {mult}, "
            f"{'weekday' if weekday_baseline is not None else 'flat'}), gap ok"
        )

    def gate_blocked(self) -> tuple[bool, str]:
        """(whether something speaks against a start, what). The sensor shows the same.

        Why: docs/development/demand-cleaning.md#nobody-asked-for-this-start
        """
        if not self.enabled:
            return True, "demand_cleaning_disabled"

        data = self._entry.runtime_data

        pm = data.presence_manager
        if pm is not None:
            from .const import CONF_PRESENCE_ENTITIES
            person_ids: list[str] = self._entry.options.get(CONF_PRESENCE_ENTITIES, [])
            if person_ids:
                _UNUSABLE = frozenset({"unavailable", "unknown"})
                all_away = all(
                    (st := self._hass.states.get(eid)) is not None
                    and st.state not in _UNUSABLE   # unusable → treat as "might be home"
                    and st.state not in ("home", "Home")
                    for eid in person_ids
                )
                if not all_away:
                    return True, "not_all_away"

        bm = data.blocking_manager
        if bm is not None:
            if bm.blocking_entities:
                return True, "blocking_sensor_active"
            if bm.is_queued:
                return True, "blocking_sensor_queued"

        # For both kinds: a Prime robot has no local state.
        cycle = MissionStatus.now(data).cycle or "none"
        if cycle != "none":
            return True, f"robot_busy_{cycle}"

        return False, ""

    async def async_evaluate_prime(self, entry_id: str) -> None:
        """Start the dirtiest room of a Prime robot, by iRobot's own scores.

        Why: docs/development/demand-cleaning.md#two-ways-to-tell
        """
        blocked, reason = self.gate_blocked()
        if blocked:
            _LOGGER.debug("DirtThresholdManager (Prime): blocked — %s", reason)
            return

        # Why: docs/development/demand-cleaning.md#nobody-asked-for-this-start
        if self._last_trigger_time is not None:
            elapsed = datetime.now(UTC) - self._last_trigger_time
            if elapsed < timedelta(hours=MIN_GAP_HOURS):
                _LOGGER.debug(
                    "DirtThresholdManager (Prime): last demand clean %.1f h ago "
                    "(need %d h)", elapsed.total_seconds() / 3600, MIN_GAP_HOURS,
                )
                return

        # A stopped robot in a room has no mission either.
        if not prime_robot_docked(self._entry.runtime_data):
            _LOGGER.debug("DirtThresholdManager (Prime): robot not on its dock")
            return

        backend = async_get_room_cleaning_backend(self._entry, self._hass)
        response = await async_read_prime_clean_scores(
            self._hass, self._entry, backend, unattended=True
        )
        if response is None or backend is None:
            return

        dirty = dirty_rooms(response)
        if not dirty:
            _LOGGER.debug("DirtThresholdManager (Prime): no room past threshold")
            return

        # Again: somebody may have started it in the meantime.
        blocked, reason = self.gate_blocked()
        if blocked or not prime_robot_docked(self._entry.runtime_data):
            _LOGGER.debug(
                "DirtThresholdManager (Prime): no longer clear — %s",
                reason or "robot left its dock",
            )
            return

        # One only: all of them would be a whole clean.
        room_id, score = dirty[0]
        _LOGGER.info(
            "DirtThresholdManager (Prime): starting room %s (score %.3f)",
            room_id, score,
        )
        self._warn_of_unreadable_sensors()
        # A failed start counts too.
        self._last_trigger_time = dt_util.utcnow()
        await self.async_save(entry_id)
        from .services import async_send_watched  # noqa: PLC0415

        _ids = [qualified_room_id(self._entry.runtime_data, room_id)]
        await async_send_watched(
            self._hass, self._entry, "demand_clean",
            lambda: backend.clean_rooms(_ids),
        )

    def _warn_of_unreadable_sensors(self) -> None:
        """Say so in the log when a blocking sensor cannot be read."""
        blocking = self._entry.runtime_data.blocking_manager
        if blocking is not None:
            blocking.warn_of_unreadable()

    async def async_evaluate(
        self,
        coordinator: "IrobotCloudCoordinator",
        entry_id: str,
    ) -> None:
        """Judge the last mission and start if it was dirty. Never raises."""
        try:
            await self._async_evaluate_inner(coordinator, entry_id)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("DirtThresholdManager: unexpected error in async_evaluate")

    async def _async_evaluate_inner(
        self,
        coordinator: "IrobotCloudCoordinator",
        entry_id: str,
    ) -> None:
        """The same, but may raise."""
        if not self.enabled:
            return

        data = self._entry.runtime_data
        records = coordinator.missions

        multiplier = self._entry.options.get(CONF_DEMAND_MULTIPLIER, TRIGGER_MULTIPLIER_DEFAULT)
        trigger, reason = self.should_trigger(records, multiplier=float(multiplier))
        _LOGGER.debug("DirtThresholdManager: should_trigger=%s — %s", trigger, reason)
        if not trigger:
            return

        blocked, block_reason = self.gate_blocked()
        if blocked:
            _LOGGER.debug("DirtThresholdManager: blocked — %s", block_reason)
            return

        _LOGGER.info(
            "DirtThresholdManager: triggering demand clean for %s (%s)",
            self._entry.entry_id, reason,
        )
        self._warn_of_unreadable_sensors()
        self._last_trigger_time = datetime.now(UTC)
        await self.async_save(entry_id)

        # So that the mission says who started it.
        import time as _time
        data.demand_triggered_ts = _time.monotonic()

        # Prime has its own way, above.
        roomba = data.roomba
        if roomba is None:  # pragma: no cover - SMART implies a local robot
            _LOGGER.debug(
                "DirtThresholdManager: no local robot for %s -- demand "
                "cleaning is a Classic path", entry_id,
            )
            return
        from .services import async_send_watched  # noqa: PLC0415

        await async_send_watched(
            self._hass, self._entry, "demand_clean",
            lambda: roomba.send_command("start"),
        )

        _LOGGER.info("DirtThresholdManager: demand clean sent for %s", entry_id)


def prime_robot_docked(data: RoombaData) -> bool:
    """Whether a Prime robot is on its dock without a mission. A recharge has one."""
    status = getattr(prime_current_state(data), "clean_mission_status", None)
    phase = getattr(status, "phase", None)
    cycle = getattr(status, "cycle", None)
    return phase == "charge" and cycle in (None, "", "none")


def qualified_room_id(data: RoombaData, room_id: str) -> str:
    """`<map>/<room>`: a room id alone could be another room on another map."""
    p2map_id = data.prime_clean_scores_map_id
    room_id = str(room_id)
    if not p2map_id or "/" in room_id:
        return room_id
    return f"{p2map_id}/{room_id}"


async def async_read_prime_clean_scores(
    hass: HomeAssistant, entry: RoombaConfigEntry, backend: Any = None, *, unattended: bool = False
) -> Any | None:
    """The scores of the map the robot is on, or None. Also kept for the mission sensor.

    A person's action may use the map chosen in Home Assistant instead.
    Why: docs/development/demand-cleaning.md#two-ways-to-tell
    """
    data = entry.runtime_data
    rest = prime_rest(data)
    if rest is None:
        return None
    if backend is None:
        _LOGGER.debug("DirtThresholdManager (Prime): no room cleaning backend")
        return None
    p2map_id = None
    try:
        p2map_id, _live = await backend.where_the_robot_is()
    except Exception:  # noqa: BLE001
        p2map_id = None
    if not p2map_id and not unattended:
        p2map_id = data.prime_selected_map_id
    if not p2map_id:
        _LOGGER.debug("DirtThresholdManager (Prime): no active map yet")
        return None
    try:
        response = await rest.get_clean_score_raw(p2map_id)
    except Exception:  # noqa: BLE001
        record_failure("prime clean score", "reading per-room dirtiness")
        _LOGGER.debug(
            "DirtThresholdManager (Prime): could not read clean score",
            exc_info=True,
        )
        return None
    record_success("prime clean score")
    data.prime_clean_scores = response
    data.prime_clean_scores_map_id = str(p2map_id)
    return response
