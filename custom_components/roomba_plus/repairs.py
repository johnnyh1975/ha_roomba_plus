"""Notices under Repairs with their dialogs, and events for what needs nobody.

Why: docs/development/notices.md#a-notice-asks-for-something
"""
from __future__ import annotations

import datetime
import logging
import re
import time
from typing import Any

from homeassistant.util import slugify
from homeassistant.helpers import selector
import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .maintenance_model import MaintenanceTracker
    from .cloud_coordinator import IrobotCloudCoordinator
    from .models import RoombaConfigEntry, RoombaData


from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from . import capabilities
from .const import (
    DOMAIN,
    EVENT_CANCELLATION_RECURRENCE,
    EVENT_ERROR_RECURRENCE,
    EVENT_MAP_DRIFT_DETECTED,
    EVENT_MAP_RETRAIN_IN_PROGRESS,
    EVENT_MISSION_ANOMALY,
    EVENT_MIXED_SCHEDULE,
    EVENT_STUCK_PATTERN,
    MAP_RETRAIN_STUCK_MINUTES,
    MAP_RETRAIN_WARN_MINUTES,
    SIGNAL_MAP_IMAGES_UPDATED,
    get_localized_error_entry,
)
from .care_guides import (
    async_wording,
    context_for,
    get_care_guides,
    guide_link,
    interval_text,
    language_for,
    page_anchor,
)
from .care_guides import guide_id as care_guide_id
from .geometry_utils import raw_pose_mm_to_map
from .parts_catalog import help_url_for
from .mission_status import MissionStatus
from .robot_log import robot_logger
from .reported_state import loaded_data, roomba_reported_state
from .room_seg_store import area_field, area_number

_LOGGER = logging.getLogger(__name__)

# What was fired, by "<entry id>_<key>", with what it was about. Stored.
# Why: docs/development/notices.md#an-event-comes-once
_event_armed: dict[str, str] = {}
#: Where each entry stores it.
_latch_stores: dict[str, Store[dict[str, Any]]] = {}
_latches_unsaved: set[str] = set()
_LATCH_STORAGE_VERSION = 1
_LATCH_SAVE_DELAY = 1.0


def event_latch_storage_key(entry_id: str) -> str:
    """The hass.storage key of an entry's event latches."""
    return f"roomba_plus_event_latch_{entry_id}"


async def async_load_event_latches(hass: HomeAssistant, entry_id: str) -> None:
    """Restore an entry's fired events before its first check runs."""
    store: Store[dict[str, Any]] = Store(
        hass, _LATCH_STORAGE_VERSION, event_latch_storage_key(entry_id)
    )
    _latch_stores[entry_id] = store
    try:
        data = await store.async_load()
    except Exception as exc:  # noqa: BLE001 -- a damaged file re-arms, as before
        _LOGGER.debug("Event latches for %s not loaded: %s", entry_id, exc)
        return
    prefix = f"{entry_id}_"
    for key, fingerprint in ((data or {}).get("fired") or {}).items():
        if isinstance(key, str) and isinstance(fingerprint, str):
            _event_armed[prefix + key] = fingerprint


def _latch_data(entry_id: str) -> dict[str, Any]:
    prefix = f"{entry_id}_"
    return {"fired": {
        k[len(prefix):]: v for k, v in _event_armed.items() if k.startswith(prefix)
    }}


def _save_latches(entry_id: str) -> None:
    store = _latch_stores.get(entry_id)
    if store is None:
        return
    _latches_unsaved.add(entry_id)
    store.async_delay_save(lambda: _latch_data(entry_id), _LATCH_SAVE_DELAY)


async def async_flush_event_latches(entry_id: str) -> None:
    """Store what is waiting, at unload. A later write could hit a file that is loaded or gone."""
    store = _latch_stores.pop(entry_id, None)
    if store is None or entry_id not in _latches_unsaved:
        return
    _latches_unsaved.discard(entry_id)
    try:
        await store.async_save(_latch_data(entry_id))
    except Exception:  # noqa: BLE001 -- unload must never fail on this
        _LOGGER.debug("Event latches for %s not written", entry_id, exc_info=True)


def _fire_once(
    hass: HomeAssistant, entry_id: str, key: str, event_type: str,
    data: dict[str, Any], *, fingerprint: str = "fired",
) -> None:
    """Fire an event when `key` starts to be true, or when `fingerprint` changes.

    `_disarm` lets it fire again.
    Why: docs/development/notices.md#an-event-comes-once
    """
    state_key = f"{entry_id}_{key}"
    if _event_armed.get(state_key) == fingerprint:
        return
    _event_armed[state_key] = fingerprint
    _save_latches(entry_id)
    hass.bus.async_fire(event_type, data)


def _disarm(entry_id: str, key: str) -> None:
    """`key` is no longer true: it can fire again."""
    if _event_armed.pop(f"{entry_id}_{key}", None) is not None:
        _save_latches(entry_id)


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, Any] | None,
) -> RepairsFlow:
    """Return the correct fix flow for a given issue_id."""
    _NAMING_PREFIX = "smart_zones_need_naming_"
    if issue_id.startswith(_NAMING_PREFIX):
        entry_id = issue_id[len(_NAMING_PREFIX):]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None:
            # An id without an entry, from an old version.
            entries = hass.config_entries.async_entries(DOMAIN)
            entry = entries[0] if entries else None
        return SmartZoneNamingRepairFlow(entry)

    if issue_id.startswith((MAINTENANCE_OVERDUE_PREFIX, ERROR_CARE_PREFIX)):
        return MaintenanceRepairFlow(hass, issue_id, data or {})

    if issue_id == "smart_zones_need_naming":
        # An id without an entry, from an old version.
        entries = hass.config_entries.async_entries(DOMAIN)
        entry = entries[0] if entries else None
        return SmartZoneNamingRepairFlow(entry)

    if issue_id.startswith(_AREA_NAMING_PREFIX):
        entry = hass.config_entries.async_get_entry(issue_id[len(_AREA_NAMING_PREFIX):])
        return AreaNamingRepairFlow(entry)

    return ConfirmRepairFlow()


#: "New rooms detected" on a robot without a map of its own (image.py).
_AREA_NAMING_PREFIX = "zones_need_naming_"


class _FixFlow(RepairsFlow):
    """A dialog with one form.

    Home Assistant opens it with the notice's id as the input, which is no answer.
    Why: docs/development/notices.md#a-dialog-opens-empty
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """The form, empty when it opens."""
        if user_input is not None and "issue_id" in user_input:
            user_input = None
        return await self._async_form(user_input)

    async def _async_form(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Show the form, or act on what was entered."""
        raise NotImplementedError


#: More zones than this get one box instead of a field each.
_MAX_ZONE_FIELDS = 15


class SmartZoneNamingRepairFlow(_FixFlow):
    """Name the new zones of a Smart Map."""

    def __init__(self, config_entry: RoombaConfigEntry | None) -> None:
        self._config_entry = config_entry

    async def _async_form(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Show the zones without a name, or save the names."""
        if self._config_entry is None:
            return self.async_create_entry(data={})

        opts = self._config_entry.options
        named = (
            set(opts.get("smart_zone_data", {}))
            | set(opts.get("smart_zone_labels", {}))
        )

        # Not stored yet, perhaps: then as the robot reports them.
        discovered: list[str] = list(opts.get("discovered_zone_ids", []))
        if not discovered:
            discovered = self._collect_from_live_state()

        from .const import CONF_SMART_ZONE_HIDDEN
        hidden_ids: set[Any] = set(opts.get(CONF_SMART_ZONE_HIDDEN, []))
        unlabelled = [
            rid for rid in discovered
            if rid not in named and rid not in hidden_ids
        ]

        if not unlabelled:
            self._dismiss()
            return self.async_create_entry(data={})

        errors: dict[str, str] = {}

        if user_input is not None:
            parsed: dict[str, str] = {}

            # A field for each zone. An empty one is a zone without a name.
            _per_zone = {
                key[len("Zone "):]: str(value).strip()
                for key, value in user_input.items()
                if key.startswith("Zone ") and str(value).strip()
            }
            if _per_zone:
                parsed.update(_per_zone)

            raw: str = user_input.get("zones", "").strip()

            import re as _re
            # `1=Kitchen,17=Bath` in one line. A name may hold a comma too.
            _comma_delim = _re.compile(r",\s*\d")
            if _comma_delim.search(raw):
                tokens = _re.split(r",(?=\s*\d)", raw)
            else:
                tokens = raw.splitlines()

            for token in tokens:
                token = token.strip()
                if not token:
                    continue
                if "=" not in token:
                    robot_logger(_LOGGER, self._config_entry).warning(
                        "SmartZoneNamingRepairFlow: skipping malformed token %r "
                        "(expected 'id=Name' format)",
                        token,
                    )
                    continue
                rid_part, _, name_part = token.partition("=")
                rid = rid_part.strip()
                name = name_part.strip()
                if rid in unlabelled and name:
                    parsed[rid] = name

            # The map: from the last command, a schedule, or the first one.
            _state: dict[str, Any] = {}
            try:
                runtime = self._config_entry.runtime_data
                if runtime and runtime.roomba:
                    _state = roomba_reported_state(runtime.roomba)
            except Exception:  # noqa: BLE001
                pass

            _last = _state.get("lastCommand", {})
            _pmaps: list[dict[str, Any]] = _state.get("pmaps", [])
            pmap_id: str = (
                _last.get("pmap_id")
                or next(
                    (
                        cmd.get("cmd", {}).get("pmap_id")
                        for cmd in _state.get("cleanSchedule2", [])
                        if cmd.get("cmd", {}).get("pmap_id")
                    ),
                    None,
                )
                or (next(iter(_pmaps[0]), None) if _pmaps else "")
                or ""
            )

            if not parsed:
                errors["zones"] = "no_valid_entries"
            elif not pmap_id:
                errors["zones"] = "pmap_not_resolved"
            else:
                new_labels = dict(opts.get("smart_zone_labels", {}))
                new_zone_data = dict(opts.get("smart_zone_data", {}))

                for rid, name in parsed.items():
                    new_labels[rid] = name
                    new_zone_data[rid] = {"name": name, "pmap_id": pmap_id}

                # `discovered_zone_ids` stays as it is: the zone select is made from it.
                new_opts = dict(opts)
                new_opts["smart_zone_labels"] = new_labels
                new_opts["smart_zone_data"] = new_zone_data
                new_opts["discovered_zone_ids"] = discovered
                self.hass.config_entries.async_update_entry(
                    self._config_entry, options=new_opts
                )
                _LOGGER.info(
                    "SmartZoneNamingRepairFlow: saved labels for %d zone(s): %s",
                    len(parsed),
                    list(parsed.keys()),
                )
                self._dismiss()
                return self.async_create_entry(data={})

        # Why: docs/development/notices.md#a-dialog-opens-empty
        if len(unlabelled) <= _MAX_ZONE_FIELDS:
            schema = vol.Schema(
                {
                    # Home Assistant shows no label for a field without a text.
                    vol.Optional(f"Zone {rid}"): selector.TextSelector(
                        selector.TextSelectorConfig(prefix=f"{rid}:")
                    )
                    for rid in unlabelled
                }
            )
        else:
            schema = vol.Schema(
                {
                    vol.Required("zones"): selector.TextSelector(
                        selector.TextSelectorConfig(multiline=True)
                    )
                }
            )
        return self.async_show_form(
            step_id="init",  # MUST be "init" — HA repair frontend requirement
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "zone_count": str(len(unlabelled)),
                "zone_ids": ", ".join(unlabelled),
                "robot": (
                    getattr(self._config_entry, "title", None) or "this robot"
                ),
                # The map picture shows where the numbers are: for its entity id.
                "robot_slug": slugify(
                    getattr(self._config_entry, "title", None) or "roomba"
                ),
            },
        )

    def _collect_from_live_state(self) -> list[str]:
        """The zones in the robot's schedules and last command, while none are stored."""
        region_ids: set[str] = set()
        try:
            from .const import extract_region_id
            runtime = loaded_data(self._config_entry)
            if not (runtime and runtime.roomba):
                return []
            state = roomba_reported_state(runtime.roomba)
            for entry in state.get("cleanSchedule2", []):
                for region in (entry.get("cmd", {}).get("regions") or []):
                    rid = extract_region_id(region)
                    if rid:
                        region_ids.add(rid)
            last = state.get("lastCommand", {})
            for region in (last.get("regions") or []):
                rid = extract_region_id(region)
                if rid:
                    region_ids.add(rid)
        except Exception:  # noqa: BLE001
            pass
        return sorted(region_ids)

    def _dismiss(self) -> None:
        """Delete the repair issue."""
        ir.async_delete_issue(self.hass, DOMAIN, "smart_zones_need_naming")


class AreaNamingRepairFlow(_FixFlow):
    """Name the new rooms of a robot without a map of its own.

    The same form as in the options: the map with numbers, and a field per room.
    """

    def __init__(self, config_entry: RoombaConfigEntry | None) -> None:
        self._config_entry = config_entry

    async def _async_form(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Show the map and the fields, or save the names."""
        entry = self._config_entry
        data = loaded_data(entry)
        store = data.room_seg_store if data is not None else None
        if entry is None:
            # The robot was removed.
            return self.async_create_entry(data={})
        if store is None:
            # Not loaded: the rooms are not known, so the notice stays.
            return self.async_abort(reason="naming_needs_map")
        unnamed = store.unconfirmed_rooms
        if not unnamed:
            # Named meanwhile: nothing left to do.
            return self.async_create_entry(data={})

        if user_input is not None:
            for room in unnamed:
                if name := str(user_input.get(area_field(room.id), "")).strip():
                    store.rename_room(room.id, name)
            await store.async_save(self.hass, entry.entry_id)
            async_dispatcher_send(
                self.hass, SIGNAL_MAP_IMAGES_UPDATED.format(entry.entry_id)
            )
            return self.async_create_entry(data={})

        # Here, since `naming_map` imports this module.
        from .naming_map import naming_map_markdown

        picture = naming_map_markdown(self.hass, entry)
        if picture is None:
            # An abort keeps the notice.
            return self.async_abort(reason="naming_needs_map")
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    # Home Assistant shows no label for a field without a text.
                    vol.Optional(
                        area_field(room.id), default=room.name or vol.UNDEFINED,
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(prefix=f"{area_number(room.id)}:")
                    )
                    for room in unnamed
                }
            ),
            description_placeholders={
                "map": picture,
                "robot": entry.title or "this robot",
                "zone_ids": ", ".join(area_number(room.id) for room in unnamed),
            },
        )


class ConfirmRepairFlow(_FixFlow):
    """Generic confirm-only fix flow for issues with no form."""

    async def _async_form(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        if user_input is not None:
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="init")


async def _button_names(hass: HomeAssistant, keys: list[str]) -> str:
    """The names of these buttons in the language of Home Assistant, for a text."""
    table = await async_get_translations(hass, hass.config.language, "entity", {DOMAIN})
    return ", ".join(
        table.get(f"component.{DOMAIN}.entity.button.{key}.name", key) for key in keys
    )


async def async_check_bbrun_reset(
    hass: HomeAssistant,
    config_entry: Any,
    maintenance_store: Any,
    current_hr: int,
) -> None:
    """A notice when the robot's hours are below those at a part's last reset.

    An update can set the counter to 0. The parts have to be reset by hand then.
    """
    affected: list[str] = []
    if current_hr < maintenance_store.filter_reset_hr:
        affected.append("filter")
    if current_hr < maintenance_store.brush_reset_hr:
        affected.append("brush")
    if current_hr < maintenance_store.battery_reset_hr:
        affected.append("battery")

    issue_id = f"maintenance_baselines_reset_{config_entry.entry_id}"
    if not affected:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    parts_str = ", ".join(affected)
    _LOGGER.warning(
        "Roomba+: %s: bbrun.hr (%d h) is lower than stored reset baselines "
        "for: %s -- firmware update may have reset the runtime counter. "
        "Remaining-hours values are unreliable until parts are manually reset.",
        config_entry.title,
        current_hr,
        parts_str,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="maintenance_baselines_reset",
        translation_placeholders={
            "name": config_entry.title,
            "parts": await _button_names(hass, [f"reset_{part}" for part in affected]),
        },
    )


def furniture_areas(candidates: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The cells in groups that touch, corners included, each sorted, the lowest cell first."""
    by_cell = {tuple(c["cell"]): c for c in candidates}
    seen: set[tuple[int, int]] = set()
    areas: list[list[dict[str, Any]]] = []
    for start in sorted(by_cell):
        if start in seen:
            continue
        seen.add(start)
        stack, area = [start], []
        while stack:
            gx, gy = stack.pop()
            area.append(by_cell[(gx, gy)])
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    near = (gx + dx, gy + dy)
                    if near in by_cell and near not in seen:
                        seen.add(near)
                        stack.append(near)
        areas.append(sorted(area, key=lambda c: tuple(c["cell"])))
    return areas


async def async_check_furniture_change(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
) -> None:
    """A notice for each area where furniture may have moved.

    The binary sensor shows the same without a rest after a dismissal.
    Why: docs/development/notices.md#a-dismissed-notice-rests-for-30-days
    """
    data: RoombaData = entry.runtime_data
    gs = data.grid_store
    if gs is None:
        return

    now_iso = dt_util.now().isoformat()
    candidates = gs.furniture_candidates()
    candidate_cells = {tuple(c["cell"]) for c in candidates}

    # The dismissal of a cell that is fine again does not hold for the next time.
    for cell in gs.furniture_dismissed_cells():
        if cell not in candidate_cells:
            gs.clear_furniture_dismissed(cell)

    reg = ir.async_get(hass)
    current: set[str] = set()
    # Why: docs/development/notices.md#it-says-which-robot-and-gives-numbers
    prefix = furniture_issue_prefix(entry.entry_id)

    for area in furniture_areas(candidates):
        cells = [tuple(c["cell"]) for c in area]
        issue_id = f"{prefix}{cells[0][0]}_{cells[0][1]}"
        current.add(issue_id)

        existing = reg.async_get_issue(DOMAIN, issue_id)
        # Newly dismissed: it covers the cells shown now. Known already: only those shown then.
        if (
            existing is not None
            and existing.dismissed_version is not None
            and not any(gs.is_furniture_dismissed(cell) for cell in cells)
        ):
            for cell in cells:
                gs.record_furniture_dismissed(cell, now_iso)

        if all(gs.furniture_dismiss_suppressed(cell, now_iso) for cell in cells):
            continue  # still within the 30-day post-dismiss window

        # Deleted first, or Home Assistant keeps the dismissal.
        # Why: docs/development/notices.md#a-dismissed-notice-rests-for-30-days
        dismissed = [cell for cell in cells if gs.is_furniture_dismissed(cell)]
        if dismissed:
            for cell in dismissed:
                gs.clear_furniture_dismissed(cell)
            ir.async_delete_issue(hass, DOMAIN, issue_id)

        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="layout_change_detected",
            translation_placeholders={
                "name": entry.title,
                "x_mm": str(int(sum(c["x_mm"] for c in area) / len(area))),
                "y_mm": str(int(sum(c["y_mm"] for c in area) / len(area))),
            },
        )

    issues = getattr(reg, "issues", None)
    if isinstance(issues, dict):
        for domain, issue_id in list(issues):
            if domain != DOMAIN or issue_id in current:
                continue
            if issue_id.startswith(prefix) or _LEGACY_FURNITURE_ID.fullmatch(issue_id):
                ir.async_delete_issue(hass, DOMAIN, issue_id)


#: The old id, without an entry.
_LEGACY_FURNITURE_ID = re.compile(r"furniture_-?\d+_-?\d+")


def furniture_issue_prefix(entry_id: str) -> str:
    """The start of the ids of one robot's notices."""
    return f"furniture_{entry_id}_"


# No battery changes that fast.
# Why: docs/development/notices.md#contacts-and-battery
_BATPCT_JUMP_MIN_DELTA = 25.0     # percentage points
_BATPCT_JUMP_MAX_MINUTES = 10.0   # within this short a window
_CONTACT_ANOMALY_DEBOUNCE = 2     # consecutive anomalous readings before firing
_CHARGE_PEAK_HISTORY_LEN = 5      # bounded rolling window of recent cycle peaks
_CHARGE_PEAK_DECLINE_CYCLES = 3   # consecutive declining peaks to flag a trend
#: A charge counts for the trend if it was long enough or full.
#: Why: docs/development/notices.md#contacts-and-battery
_CHARGE_PEAK_MIN_SECONDS = 2 * 3600
_CHARGE_PEAK_FULL_PCT = 99.0


async def async_check_battery_contact_issue(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """A notice when the level jumps, or when each charge ends lower than the one before.

    Why: docs/development/notices.md#contacts-and-battery
    """
    data: RoombaData = config_entry.runtime_data
    state = data.roomba_reported_state()
    batpct = state.get("batPct")
    phase = MissionStatus.of(state).phase

    if batpct is None:
        return
    batpct = float(batpct)
    now = time.monotonic()

    jump_detected = False
    if data.last_batpct_value is not None and data.last_batpct_at is not None:
        delta_pct = abs(batpct - data.last_batpct_value)
        delta_min = (now - data.last_batpct_at) / 60.0
        if delta_pct >= _BATPCT_JUMP_MIN_DELTA and delta_min < _BATPCT_JUMP_MAX_MINUTES:
            jump_detected = True
            _LOGGER.debug(
                "F6f: implausible batPct jump for %s: %.0f -> %.0f within %.1f min",
                config_entry.entry_id, data.last_batpct_value, batpct, delta_min,
            )

    data.consecutive_battery_contact_anomaly = (
        data.consecutive_battery_contact_anomaly + 1 if jump_detected else 0
    )
    data.consecutive_battery_contact_anomaly = min(data.consecutive_battery_contact_anomaly, 10)

    data.last_batpct_value = batpct
    data.last_batpct_at = now

    # With errors on the battery bus, one jump is enough.
    smberr_elevated, _smberr = _smberr_elevated(data)
    effective_debounce = 1 if smberr_elevated else _CONTACT_ANOMALY_DEBOUNCE

    is_charging = phase == "charge"
    if is_charging and not data.was_charging:
        data.current_charge_cycle_started = now
    if is_charging:
        data.current_charge_cycle_peak = max(
            batpct, data.current_charge_cycle_peak
            if data.current_charge_cycle_peak is not None else batpct,
        )
    if data.was_charging and not is_charging and data.current_charge_cycle_peak is not None:
        started = data.current_charge_cycle_started
        long_enough = started is not None and now - started >= _CHARGE_PEAK_MIN_SECONDS
        if long_enough or data.current_charge_cycle_peak >= _CHARGE_PEAK_FULL_PCT:
            data.charge_cycle_peaks.append(data.current_charge_cycle_peak)
            data.charge_cycle_peaks = data.charge_cycle_peaks[-_CHARGE_PEAK_HISTORY_LEN:]
        data.current_charge_cycle_peak = None
        data.current_charge_cycle_started = None
    data.was_charging = is_charging

    declining_trend = False
    peaks = data.charge_cycle_peaks
    if len(peaks) >= _CHARGE_PEAK_DECLINE_CYCLES:
        recent = peaks[-_CHARGE_PEAK_DECLINE_CYCLES:]
        declining_trend = all(recent[i] < recent[i - 1] for i in range(1, len(recent)))

    issue_id = f"battery_contact_suspect_{config_entry.entry_id}"

    if data.consecutive_battery_contact_anomaly >= effective_debounce or declining_trend:
        cause = "jump" if data.consecutive_battery_contact_anomaly >= effective_debounce else "declining_trend"
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="battery_contact_suspect",
            translation_placeholders={
                "name": config_entry.title,
                "cause": cause,
                "recent_peaks": ", ".join(f"{p:.0f}%" for p in peaks),
                # Why: docs/development/notices.md#it-says-which-robot-and-gives-numbers
                "smberr": _smberr_text(data),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_check_mixed_schedule(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
) -> None:
    """An event when missions start from Home Assistant and from the app's schedule."""
    data: RoombaData = entry.runtime_data
    store = data.mission_store
    if store is None:
        return

    records = store.query(30)
    if len(records) < 10:
        return

    total = len(records)
    schedule_count = sum(1 for r in records if r.initiator == "schedule")
    app_count = sum(1 for r in records if r.initiator in ("rmtApp", "localApp"))

    schedule_pct = schedule_count / total * 100
    app_pct = app_count / total * 100

    if schedule_pct > 20 and app_pct > 20:
        _fire_once(
            hass, entry.entry_id, "mixed_schedule", EVENT_MIXED_SCHEDULE,
            {
                "entry_id": entry.entry_id,
                "name": entry.title,
                "schedule_pct": round(schedule_pct),
                "app_pct": round(app_pct),
            },
        )
    else:
        _disarm(entry.entry_id, "mixed_schedule")


async def async_enrich_drift_issue(
    hass: HomeAssistant,
    entry: Any,
    dx: float,
    dy: float,
) -> None:
    """An event for a map that has shifted, with the direction in degrees and the distance in cm.

    Called by `geometry_store`, which also lets it fire again.
    """
    import math
    magnitude_cm = round(math.sqrt(dx ** 2 + dy ** 2) / 10, 1)  # mm → cm
    bearing_deg = round((math.degrees(math.atan2(dx, dy)) + 360) % 360)

    _LOGGER.debug(
        "Roomba+: drift enrichment — bearing=%d° magnitude=%.1f cm",
        bearing_deg, magnitude_cm,
    )

    _fire_once(
        hass, entry.entry_id, "map_drift_detected", EVENT_MAP_DRIFT_DETECTED,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "bearing": bearing_deg,
            "magnitude_cm": magnitude_cm,
        },
    )


async def async_check_observed_zones(
    hass: HomeAssistant,
    entry: "RoombaConfigEntry",
) -> None:
    """A notice while the cloud knows obstacles and our grid has no stuck event yet."""
    data: RoombaData = entry.runtime_data

    if data.cloud_coordinator is None:
        return
    if not data.cloud_coordinator.observed_zone_centroids:
        return  # no observed zones in UMF
    if data.grid_store is None:
        return

    issue_id = f"observed_zones_detected_{entry.entry_id}"
    if data.grid_store.stuck_event_count > 0:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="observed_zones_detected",
        translation_placeholders={
            "name": entry.title,
            "zone_count": str(len(data.cloud_coordinator.observed_zone_centroids)),
        },
    )


async def async_check_error_recurrence(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
) -> None:
    """An event when the same error came three times in 30 days.

    Missions without a code are the business of `async_check_cancellation_recurrence`.
    Why: docs/development/notices.md#what-comes-back-is-counted-in-the-archive-first
    """
    data: RoombaData = entry.runtime_data
    archive = data.mission_archive
    ms = data.mission_store

    error_counts: dict[int, int] = {}
    from_archive = False
    stored = list(ms.query(days=30)) if ms is not None else []
    missions = stored
    if archive is not None and (archived := archive.recent(days=30)):
        missions = archived
        from_archive = True
    elif ms is None:
        return
    for mission in missions:
        if code := mission.error_code:
            error_counts[code] = error_counts.get(code, 0) + 1

    worst_code = max(error_counts, key=lambda c: error_counts[c], default=None)
    if worst_code is None or error_counts[worst_code] < 3:
        _disarm(entry.entry_id, "error_recurrence")
        return

    # The robot's own error text, and iRobot's article for the model.
    prime = data.prime_robot is not None
    state = {} if prime else (data.roomba_reported_state() or {})
    catalogue_entry = get_localized_error_entry(
        worst_code, hass.config.language,
        prime=prime,
        sku=state.get("sku"),
        clean_base=capabilities.of_state(state).has_clean_base,
        robot_name=getattr(entry, "title", None),
    )
    label  = catalogue_entry.get("label",  f"Error {worst_code}")
    action = catalogue_entry.get("action", "")
    help_url = help_url_for(data, worst_code, prime=prime)

    # The phase and the place are in the stored mission only, not in the archive.
    recent = None if from_archive else next(
        (r for r in reversed(stored) if r.error_code == worst_code), None
    )
    phase_at_error = (recent.phase_at_error if recent is not None else None) or "unknown"

    room_name: str = "unknown location"
    aligner = data.umf_aligner
    pos     = recent.error_position_mm if recent is not None else None
    if aligner and aligner.aligned and isinstance(pos, dict):
        # Stored in the robot's axes, needed in the map's.
        pt_umf = aligner.pose_to_umf(
            *raw_pose_mm_to_map(float(pos.get("x", 0)), float(pos.get("y", 0)))
        )
        if pt_umf:
            rn = aligner.room_name_at(*pt_umf)
            if rn:
                room_name = rn

    _fire_once(
        hass, entry.entry_id, "error_recurrence", EVENT_ERROR_RECURRENCE,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "error_code": worst_code,
            "label": label,
            "count": error_counts[worst_code],
            "phase": phase_at_error,
            "room": room_name,
            "action": action,
            "help_url": help_url,
        },
    )


async def async_check_cancellation_recurrence(
    hass: HomeAssistant,
    entry: RoombaConfigEntry,
) -> None:
    """An event when three missions were cancelled in 30 days.

    They have no error code.
    Why: docs/development/notices.md#what-comes-back-is-counted-in-the-archive-first
    """
    data: RoombaData = entry.runtime_data
    archive = data.mission_archive
    ms = data.mission_store

    if archive is not None and (archived := archive.recent(days=30)):
        missions = archived
    elif ms is not None:
        missions = list(ms.query(days=30))
    else:
        return

    counts: dict[str, int] = {}
    for mission in missions:
        if (result := mission.result) in ("cancelled", "cancelled_by_user"):
            counts[result] = counts.get(result, 0) + 1

    total = sum(counts.values())
    if total < 3:
        _disarm(entry.entry_id, "cancellation_recurrence")
        return

    by_user = counts.get("cancelled_by_user", 0)
    other   = counts.get("cancelled", 0)

    _fire_once(
        hass, entry.entry_id, "cancellation_recurrence",
        EVENT_CANCELLATION_RECURRENCE,
        {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "count": total,
            "by_user_count": by_user,
            "other_count": other,
        },
    )


_WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
]


async def async_check_stuck_pattern(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """An event when the robot is often stuck in one place at the same weekday and hour.

    Why: docs/development/maps.md#a-stuck-pattern-ages
    """
    data: RoombaData = config_entry.runtime_data
    gs = data.grid_store
    if gs is None:
        # Nothing is known about it: leave it as it is.
        return

    patterns = gs.stuck_pattern_details()
    if not patterns:
        _disarm(config_entry.entry_id, "stuck_pattern")
        return

    worst_cell = max(patterns, key=lambda cell: patterns[cell]["count"])
    worst = patterns[worst_cell]
    weekday, hour = worst["slot"]

    room_name = "an unknown location"
    aligner = data.umf_aligner
    if aligner is not None and aligner.aligned:
        from .grid_store import _cell_to_mm
        x_mm, y_mm = _cell_to_mm(*worst_cell)
        pt_umf = aligner.pose_to_umf(x_mm, y_mm)
        if pt_umf is not None:
            rn = aligner.room_name_at(*pt_umf)
            if rn:
                room_name = rn

    weekday_name = _WEEKDAY_NAMES[weekday % 7]
    if 5 <= hour < 12:
        time_desc = f"{weekday_name} mornings"
    elif 12 <= hour < 17:
        time_desc = f"{weekday_name} afternoons"
    elif 17 <= hour < 21:
        time_desc = f"{weekday_name} evenings"
    else:
        time_desc = f"{weekday_name}s around {hour:02d}:00"

    _fire_once(
        hass, config_entry.entry_id, "stuck_pattern", EVENT_STUCK_PATTERN,
        fingerprint=f"{worst_cell[0]},{worst_cell[1]}@{weekday},{hour}",
        data={
            "entry_id": config_entry.entry_id,
            "name": config_entry.title,
            "room": room_name,
            "time": time_desc,
            # In the last half year.
            "count": worst["count"],
            "last_stuck": datetime.date.fromordinal(
                datetime.date(1970, 1, 1).toordinal() + worst["last_day"]
            ).isoformat(),
        },
    )
    _LOGGER.debug(
        "L7: stuck pattern detected at cell %s — %s",
        worst_cell, time_desc,
    )


async def async_check_mission_anomaly(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """An event when the last two missions were unusual.

    The API explains each mission by its id.
    """
    data: RoombaData = config_entry.runtime_data
    if data.mission_store is None:
        return

    consecutive = data.mission_store.consecutive_anomalous
    _LOGGER.debug(
        "mission anomaly check: consecutive_anomalous=%d for %s",
        consecutive, config_entry.entry_id,
    )

    if consecutive >= 2:
        _fire_once(
            hass, config_entry.entry_id, "mission_anomaly", EVENT_MISSION_ANOMALY,
            {
                "entry_id": config_entry.entry_id,
                "name": config_entry.title,
                "count": consecutive,
            },
        )
    else:
        _disarm(config_entry.entry_id, "mission_anomaly")


# Errors between the robot and the chip in the battery, a sign that supports others.
# Why: docs/development/notices.md#contacts-and-battery
_SMBERR_THRESHOLD = 10_000


def _smberr_elevated(data: RoombaData) -> tuple[bool, int]:
    """(whether it is high, the count). 0 where the robot does not send it."""
    vacuum_state = data.roomba_reported_state()
    bbchg = vacuum_state.get("bbchg", {}) or {}
    if "smberr" not in bbchg:
        return False, 0
    smberr = _safe_int_repairs(bbchg.get("smberr"))
    return smberr > _SMBERR_THRESHOLD, smberr


def _smberr_text(data: RoombaData) -> str:
    """The count, or "–" where the robot does not send it."""
    bbchg = data.roomba_reported_state().get("bbchg", {}) or {}
    if "smberr" not in bbchg:
        return "–"
    return str(_safe_int_repairs(bbchg.get("smberr")))


def _safe_int_repairs(val: Any, default: int = 0) -> int:
    """`val` as an integer, else `default`. Some firmware sends the counters as text."""
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


# Estimates.
_DOCK_CHATTERS_THRESHOLD = 100   # contact bounce events
_DOCK_KNOCKOFFS_THRESHOLD = 10   # unintended undocking events
_DOCK_ABORTS_THRESHOLD = 20      # aborted charging sessions


async def async_check_dock_health(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """A notice when the dock's counters rise too fast.

    Why: docs/development/notices.md#contacts-and-battery
    """
    data: RoombaData = config_entry.runtime_data
    vacuum_state = data.roomba_reported_state()
    bbchg = vacuum_state.get("bbchg", {}) or {}

    if not any(k in bbchg for k in ("nChatters", "nKnockoffs", "nAborts")):
        _LOGGER.debug(
            "dock_health check: none of nChatters/nKnockoffs/nAborts present "
            "in bbchg for %s (firmware reports keys: %s) — check inactive for "
            "this firmware variant. See async_check_battery_contact_issue for "
            "a firmware-version-independent alternative signal.",
            config_entry.entry_id, sorted(bbchg.keys()),
        )
        return

    totals = {
        "nChatters": _safe_int_repairs(bbchg.get("nChatters")),
        "nKnockoffs": _safe_int_repairs(bbchg.get("nKnockoffs")),
        "nAborts": _safe_int_repairs(bbchg.get("nAborts")),
    }
    issue_id = f"dock_contact_health_{config_entry.entry_id}"

    # The increase counts, not the total.
    # Why: docs/development/notices.md#contacts-and-battery
    store = data.maintenance_store
    if store is None:
        return
    increase, days, changed = store.note_dock_counters(totals, dt_util.now())
    if changed:
        await store.async_save(hass, config_entry.entry_id)
    chatters = increase["nChatters"]
    knockoffs = increase["nKnockoffs"]
    aborts = increase["nAborts"]

    smberr_elevated, _smberr = _smberr_elevated(data)
    threshold_divisor = 2 if smberr_elevated else 1

    _LOGGER.debug(
        "dock_health check: +%d chatters, +%d knockoffs, +%d aborts in %d days "
        "(lifetime %s), smberr_elevated=%s for %s",
        chatters, knockoffs, aborts, days, totals, smberr_elevated,
        config_entry.entry_id,
    )

    exceeded = (
        chatters > _DOCK_CHATTERS_THRESHOLD / threshold_divisor
        or knockoffs > _DOCK_KNOCKOFFS_THRESHOLD / threshold_divisor
        or aborts > _DOCK_ABORTS_THRESHOLD / threshold_divisor
    )

    if exceeded:
        # In the log once, with the name.
        if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
            _LOGGER.warning(
                "%s: dock contact counters are rising (+%d chatters, "
                "+%d knockoffs, +%d charge aborts in %d days); see Settings > Repairs",
                config_entry.title, chatters, knockoffs, aborts, max(1, days),
            )
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="dock_contact_health",
            translation_placeholders={
                "name": config_entry.title,
                "chatters": str(chatters),
                "knockoffs": str(knockoffs),
                "aborts": str(aborts),
                "days": str(max(1, days)),
                "chatters_total": str(totals["nChatters"]),
                "knockoffs_total": str(totals["nKnockoffs"]),
                "aborts_total": str(totals["nAborts"]),
                # Why: docs/development/notices.md#it-says-which-robot-and-gives-numbers
                "smberr": _smberr_text(data),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_check_cloud_stale(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    cloud_coordinator: IrobotCloudCoordinator,
) -> None:
    """An event when the cloud has not answered for long.

    Not for a rejected login: Home Assistant asks for the password itself.
    Why: docs/development/notices.md#a-notice-asks-for-something
    """
    from homeassistant.exceptions import ConfigEntryAuthFailed

    from .const import CLOUD_STALE_MINUTES, EVENT_CLOUD_STALE

    entry_id = config_entry.entry_id

    if (
        not cloud_coordinator.last_update_success
        and isinstance(cloud_coordinator.last_exception, ConfigEntryAuthFailed)
    ):
        # `last_exception` stays after a success, so both are asked.
        _disarm(entry_id, "cloud_stale")
        return

    last_success = cloud_coordinator.last_success_time

    if last_success is None:
        # Nothing read since the start.
        _disarm(entry_id, "cloud_stale")
        return

    age_minutes = (dt_util.utcnow() - last_success).total_seconds() / 60.0

    if age_minutes > CLOUD_STALE_MINUTES:
        _LOGGER.warning(
            "Roomba+: cloud coordinator for %s has not refreshed successfully "
            "for %.0f min (threshold %d min) — firing cloud_stale event",
            entry_id, age_minutes, CLOUD_STALE_MINUTES,
        )
        _fire_once(
            hass, entry_id, "cloud_stale", EVENT_CLOUD_STALE,
            {
                "entry_id": entry_id,
                "name": config_entry.title,
                "minutes": int(age_minutes),
            },
        )
    else:
        _disarm(entry_id, "cloud_stale")


# Since when each robot works on its map. A restart counts anew.
_map_updating_since: dict[str, float] = {}


def async_check_map_retrain_workflow(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    map_updating: bool,
) -> None:
    """An event when the robot works on its map for longer than usual, later a notice.

    Called with every message. The event `map_retrain_started` is another one: it says that
    the user changed the map.
    """
    issue_id = f"map_retrain_workflow_{config_entry.entry_id}"
    entry_id = config_entry.entry_id
    now = dt_util.utcnow().timestamp()

    if not map_updating:
        _map_updating_since.pop(entry_id, None)
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        _disarm(entry_id, "map_retrain_in_progress")
        return

    updating_since = _map_updating_since.setdefault(entry_id, now)
    elapsed_minutes = (now - updating_since) / 60.0

    if elapsed_minutes >= MAP_RETRAIN_STUCK_MINUTES:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="map_retrain_stuck",
            translation_placeholders={
                "name": config_entry.title,
                "minutes": str(int(elapsed_minutes)),
            },
        )
    elif elapsed_minutes >= MAP_RETRAIN_WARN_MINUTES:
        _fire_once(
            hass, entry_id, "map_retrain_in_progress",
            EVENT_MAP_RETRAIN_IN_PROGRESS,
            {
                "entry_id": entry_id,
                "name": config_entry.title,
                "minutes": int(elapsed_minutes),
            },
        )


def async_remove_maintenance_due_issue(
    hass: HomeAssistant, config_entry: "RoombaConfigEntry",
) -> None:
    """Delete the old notice for all overdue parts together."""
    ir.async_delete_issue(hass, DOMAIN, f"maintenance_due_{config_entry.entry_id}")


# Both off by default, since the maintenance list says the same: one for each part a week
# overdue, one while an error points to a care task. The tracker (`maintenance_model.py`)
# says which should exist.

MAINTENANCE_OVERDUE_PREFIX = "maintenance_overdue_"
ERROR_CARE_PREFIX = "maintenance_error_care_"
#: The answers.
OVERDUE_CHOICES: tuple[str, ...] = ("replaced", "cleaned", "snooze", "never")
ERROR_CARE_CHOICES: tuple[str, ...] = ("cleaned", "close")


def _guide_markdown(hass: HomeAssistant, entry_id: str, guide: str | None, fallback: str) -> tuple[str, str]:
    """The title of the guide, with a link where there is one."""
    guides = get_care_guides(hass)
    if guides is None or guide is None:
        return fallback, fallback
    title = guides.title(guide, language_for(hass.config.language))
    link = guide_link(hass, entry_id, guide)
    return title, (page_anchor(link, title) if link else title)


def async_sync_maintenance_issues(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    overdue: list[Any],
    error_care: tuple[str, int | str] | None,
) -> None:
    """Make this robot's notices the ones named here: parts overdue, care for the error."""
    entry_id = config_entry.entry_id
    wanted: set[str] = set()
    for item in overdue:
        issue_id = f"{MAINTENANCE_OVERDUE_PREFIX}{entry_id}_{item.id}"
        wanted.add(issue_id)
        title, guide = _guide_markdown(hass, entry_id, item.guide_id, item.id)
        ir.async_create_issue(
            hass, DOMAIN, issue_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="maintenance_part_overdue",
            translation_placeholders={"name": config_entry.title, "part": title, "guide": guide},
            data={"entry_id": entry_id, "item_id": item.id},
        )
    if error_care is not None:
        task, cause = error_care
        issue_id = f"{ERROR_CARE_PREFIX}{entry_id}_{task}"
        wanted.add(issue_id)
        title, guide = _guide_markdown(hass, entry_id, care_guide_id("check", task), task)
        # iRobot's article about the error. Ours, in the text, is about the part.
        runtime = loaded_data(config_entry)
        learn_more = (
            help_url_for(
                runtime, cause, prime=runtime is not None and runtime.prime_robot is not None
            )
            if isinstance(cause, int) else None
        )
        ir.async_create_issue(
            hass, DOMAIN, issue_id,
            is_fixable=True,
            is_persistent=False,
            learn_more_url=learn_more,
            severity=ir.IssueSeverity.WARNING,
            translation_key="maintenance_error_care",
            translation_placeholders={
                "name": config_entry.title, "task": title, "guide": guide,
                "code": str(cause) if isinstance(cause, int) else "",
                "reason": cause if isinstance(cause, str) else "",
            },
            data={"entry_id": entry_id, "task": task},
        )
    mine = (f"{MAINTENANCE_OVERDUE_PREFIX}{entry_id}_", f"{ERROR_CARE_PREFIX}{entry_id}_")
    stale = [
        issue_id
        for (domain, issue_id) in ir.async_get(hass).issues
        if domain == DOMAIN and issue_id.startswith(mine) and issue_id not in wanted
    ]
    for issue_id in stale:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


class MaintenanceRepairFlow(_FixFlow):
    """One choice: done, only cleaned, later, or never again for this part.

    The notice goes. The tracker raises it again if it still applies.
    """

    def __init__(self, hass: HomeAssistant, issue_id: str, data: dict[str, Any]) -> None:
        self.hass = hass
        self._issue_id = issue_id
        self._overdue = issue_id.startswith(MAINTENANCE_OVERDUE_PREFIX)
        self._data = data

    def _tracker(self) -> Any:
        entry = self.hass.config_entries.async_get_entry(str(self._data.get("entry_id", "")))
        data = loaded_data(entry)
        return data.maintenance if data is not None else None

    async def _placeholders(self, tracker: MaintenanceTracker) -> dict[str, str]:
        """What the text needs, with the whole guide where the notice has only a link."""
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
        placeholders = {
            "name": "", "part": "", "task": "", "guide": "", "code": "", "reason": "",
            **dict((issue.translation_placeholders or {}) if issue else {}),
            "error": "", "interval": "", "cause": "",
        }
        wording = await async_wording(self.hass)
        entry_id = str(self._data.get("entry_id", ""))
        if self._overdue:
            item = tracker.item(str(self._data.get("item_id", "")))
            guide = item.guide_id if item is not None else None
            placeholders["interval"] = interval_text(item, wording) or ""
        else:
            guide = care_guide_id("check", str(self._data.get("task", "")))
            if placeholders["code"]:
                placeholders["cause"] = wording.get("error_line", "").replace(
                    "{code}", placeholders["code"],
                )
            elif placeholders["reason"]:
                placeholders["cause"] = wording.get(f"reason_{placeholders['reason']}", "")
        guides = get_care_guides(self.hass)
        if guides is not None and guide is not None:
            entry = self.hass.config_entries.async_get_entry(entry_id)
            ctx = context_for(loaded_data(entry))
            lang = language_for(self.hass.config.language)
            placeholders["guide"] = guides.markdown(
                guide, lang, guides.pictures_markdown(entry_id, guide, ctx, lang), ctx,
            )
        return placeholders

    def _choices(self, tracker: MaintenanceTracker) -> list[str]:
        if not self._overdue:
            return list(ERROR_CARE_CHOICES)
        item = tracker.item(str(self._data.get("item_id", "")))
        can_clean = item is not None and tracker.can_mark_cleaned(item)
        return [c for c in OVERDUE_CHOICES if c != "cleaned" or can_clean]

    async def _async_form(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        tracker = self._tracker()
        if tracker is None:
            return self.async_create_entry(data={})
        errors: dict[str, str] = {}
        placeholders = await self._placeholders(tracker)
        if user_input is not None:
            try:
                await self._apply(tracker, str(user_input.get("choice", "")))
            except HomeAssistantError as err:
                errors["base"] = "maintenance_done_failed"
                placeholders["error"] = str(err)
            else:
                return self.async_create_entry(data={})
        choices = self._choices(tracker)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required("choice", default=choices[0]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=choices,
                        translation_key=(
                            "maintenance_overdue_choice" if self._overdue
                            else "maintenance_error_care_choice"
                        ),
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _apply(self, tracker: MaintenanceTracker, choice: str) -> None:
        if not self._overdue:
            task = str(self._data.get("task", ""))
            if choice == "cleaned" and tracker.item(f"clean.{task}") is not None:
                await tracker.async_done(f"clean.{task}", via="repairs")
            else:
                await tracker.async_close_error_issue(task)
            return
        item_id = str(self._data.get("item_id", ""))
        if choice == "replaced":
            await tracker.async_done(item_id, "replace", via="repairs")
        elif choice == "cleaned":
            await tracker.async_done(item_id, "clean", via="repairs")
            await tracker.async_snooze(item_id, 7)
        elif choice == "snooze":
            await tracker.async_snooze(item_id, 7)
        elif choice == "never":
            await tracker.async_never_repair(item_id)


async def async_check_favorite_multi_command(
    hass: HomeAssistant,
    fav_id: str,
    fav_name: str,
    command_def_count: int,
) -> None:
    """A notice when a favorite holds more than one command.

    Only the first is sent. No such favorite was ever seen: several rooms are one command with
    several `regions`.
    """
    issue_id = f"favorite_multi_commanddefs_{fav_id}"
    if command_def_count <= 1:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="favorite_multi_commanddefs",
        translation_placeholders={
            "name": fav_name,
            "count": str(command_def_count),
        },
    )


# By their text, since some ids held a room or a cell.
# Why: docs/development/notices.md#a-notice-asks-for-something
_REMOVED_REPAIR_TRANSLATION_KEYS = frozenset({
    "performance_degradation", "health_trend_declining", "stuck_hotspot_detected",
    "coverage_frequency_overdue", "room_accessibility_low", "battery_recharge_high",
    "consecutive_skips", "integration_health", "dirt_correlation",
    "error_recurrence", "cancellation_recurrence", "stuck_pattern",
    "mission_anomaly", "mixed_schedule", "schedule_suboptimal",
    "map_drift_detected", "map_retrain_in_progress",
    "reloc_rate_elevated",
    "cloud_stale",
    "smberr_high",
    "accident_detected",
})


async def async_cleanup_removed_repairs(hass: HomeAssistant) -> int:
    """Delete the notices no longer raised, for all robots. Returns how many.

    Why: docs/development/notices.md#a-notice-asks-for-something
    """
    registry = ir.async_get(hass)
    to_remove = [
        issue_id
        for (domain, issue_id), entry in registry.issues.items()
        if domain == DOMAIN and entry.translation_key in _REMOVED_REPAIR_TRANSLATION_KEYS
    ]
    for issue_id in to_remove:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    return len(to_remove)


#: From here on the built-in integration uses the same `roombapy`.
CORE_ROOMBA_SHARES_ROOMBAPY_FROM = (2026, 11)


def core_roomba_shares_our_library() -> bool:
    """Whether the built-in integration uses the same `roombapy`, betas included."""
    from homeassistant.const import MAJOR_VERSION, MINOR_VERSION  # noqa: PLC0415

    return (MAJOR_VERSION, MINOR_VERSION) >= CORE_ROOMBA_SHARES_ROOMBAPY_FROM


async def async_check_core_roomba_conflict(hass: HomeAssistant) -> None:
    """A notice when the built-in Roomba integration gets in the way.

    Why: docs/development/notices.md#the-built-in-roomba-integration
    """
    # Entries that start, and the library itself.
    # Why: docs/development/notices.md#the-built-in-roomba-integration
    _wrong_library = False
    try:
        from roombapy import RoombaClient  # noqa: F401, PLC0415
    except ImportError:
        _wrong_library = True

    _conflicting = [
        entry for entry in hass.config_entries.async_entries()
        if entry.domain == "roomba"
        and entry.source != SOURCE_IGNORE
        and entry.disabled_by is None
    ]
    if core_roomba_shares_our_library():
        # Both start then. Only the same robot in both is a problem.
        # Why: docs/development/notices.md#the-built-in-roomba-integration
        ir.async_delete_issue(hass, DOMAIN, "core_roomba_conflict")
        ours = {
            entry.unique_id
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.unique_id and entry.disabled_by is None
        }
        twice = sorted(
            entry.title or str(entry.unique_id)
            for entry in _conflicting
            if entry.unique_id in ours
        )
        if not twice:
            ir.async_delete_issue(hass, DOMAIN, "core_roomba_same_robot")
            return
        ir.async_create_issue(
            hass,
            DOMAIN,
            "core_roomba_same_robot",
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="core_roomba_same_robot",
            translation_placeholders={"robots": ", ".join(twice)},
        )
        return

    if not _conflicting and not _wrong_library:
        ir.async_delete_issue(hass, DOMAIN, "core_roomba_conflict")
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        "core_roomba_conflict",
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="core_roomba_conflict",
    )


def classic_on_cloud_issue_id(entry_id: str) -> str:
    """The one issue a Classic robot set up over the cloud can have."""
    return f"classic_robot_on_cloud_{entry_id}"


def async_note_classic_on_cloud(
    hass: HomeAssistant, config_entry: RoombaConfigEntry, *, refused: bool = False
) -> None:
    """Say that this Classic robot runs over the cloud, and how to change that.

    It works, but the local connection is better. `refused`: the cloud does not send its state,
    so commands arrive and Home Assistant shows an old state.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        classic_on_cloud_issue_id(config_entry.entry_id),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR if refused else ir.IssueSeverity.WARNING,
        translation_key=(
            "classic_robot_cloud_refused" if refused else "classic_robot_on_cloud"
        ),
        translation_placeholders={"name": config_entry.title},
    )


def async_clear_classic_on_cloud(hass: HomeAssistant, entry_id: str) -> None:
    """The entry is no longer a Classic robot on the cloud."""
    ir.async_delete_issue(hass, DOMAIN, classic_on_cloud_issue_id(entry_id))
