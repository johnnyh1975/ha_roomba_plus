"""Repair fix flows for Roomba+.

HA calls async_create_fix_flow() when the user clicks Fix on a Repair Issue
that has is_fixable=True. The fix flow step_id MUST be "init" — the HA
repair frontend only routes form submissions for the "init" step. Any other
step_id causes the dialog to close immediately as "Problem resolved".

Zone IDs are read from config entry options["discovered_zone_ids"] rather
than from live robot state, because by the time the user clicks Fix the
robot's MQTT state may no longer contain regions (e.g. after a full clean
or a return-to-base mission).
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
    # ANNOTATION-ONLY, and it was a string with a noqa before. The name
    # appeared as `"RoombaConfigEntry"` at two call sites with a comment
    # blaming a ruff scope limitation -- but nothing imported it at all,
    # so the annotation named something that did not exist in this
    # module and mypy read it as undefined.
    from .models import RoombaConfigEntry


from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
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
    EVENT_SCHEDULE_SUBOPTIMAL,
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
from .maintenance_store import MaintenanceStore
from .parts_catalog import help_url_for
from .robot_log import robot_logger
from .reported_state import roomba_reported_state
from .room_seg_store import area_field, area_number

_LOGGER = logging.getLogger(__name__)

# "Already fired for this occurrence", keyed by f"{entry_id}_{key}"; the
# value is the occurrence's fingerprint. KEPT OVER A RESTART (@liblit): in
# memory only, every restart re-armed the edge detector, and a condition
# that rests on stored history -- a stuck pattern from weeks ago -- fired
# again at the next check, every day or two with the same payload.
_event_armed: dict[str, str] = {}
#: The per-entry store each entry's latches are kept in, once loaded.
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
    """Write a pending change at unload. Store.async_save cancels the
    delayed write, so it cannot land after a reload has loaded the file,
    or after a removal has deleted it."""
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
    """Fire event_type exactly once per sustained occurrence of `key`.

    Repeated calls while the underlying condition remains true do not
    re-fire — only the transition into "true" does, or a change of
    `fingerprint` (a stuck pattern that moved to another place or time is
    a new one). Pairs with _disarm(), which the caller invokes when the
    condition is no longer true so the next transition can fire again.
    """
    state_key = f"{entry_id}_{key}"
    if _event_armed.get(state_key) == fingerprint:
        return
    _event_armed[state_key] = fingerprint
    _save_latches(entry_id)
    hass.bus.async_fire(event_type, data)


def _disarm(entry_id: str, key: str) -> None:
    """Clear the fired-state for `key` so the next transition can fire again."""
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
        # Issue ID encodes the entry_id so multi-robot setups open the correct
        # fix flow. Format: "smart_zones_need_naming_{entry_id}"
        entry_id = issue_id[len(_NAMING_PREFIX):]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None:
            # Fallback for legacy issues created before v2.6.4 (no entry_id suffix)
            entries = hass.config_entries.async_entries(DOMAIN)
            entry = entries[0] if entries else None
        return SmartZoneNamingRepairFlow(entry)

    if issue_id.startswith((MAINTENANCE_OVERDUE_PREFIX, ERROR_CARE_PREFIX)):
        return MaintenanceRepairFlow(hass, issue_id, data or {})

    if issue_id == "smart_zones_need_naming":
        # Legacy issue ID created before v2.6.4 — fall back to first entry
        entries = hass.config_entries.async_entries(DOMAIN)
        entry = entries[0] if entries else None
        return SmartZoneNamingRepairFlow(entry)

    if issue_id.startswith(_AREA_NAMING_PREFIX):
        entry = hass.config_entries.async_get_entry(issue_id[len(_AREA_NAMING_PREFIX):])
        return AreaNamingRepairFlow(entry)

    # Generic fallback for unknown issues.
    return ConfirmRepairFlow()


#: "New rooms detected" on a robot without a map of its own (image.py).
_AREA_NAMING_PREFIX = "zones_need_naming_"


#: Above this many zones, a field each is a worse form than one box.
_MAX_ZONE_FIELDS = 15


class SmartZoneNamingRepairFlow(RepairsFlow):
    """Fix flow for naming newly discovered Smart Map zones.

    step_id is always "init" — HA repair frontend requirement.
    """

    def __init__(self, config_entry: Any) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Show zone naming form or process submitted names."""
        if self._config_entry is None:
            return self.async_create_entry(data={})

        opts = self._config_entry.options
        named = (
            set(opts.get("smart_zone_data", {}))
            | set(opts.get("smart_zone_labels", {}))
        )

        # Primary source: persisted discovered_zone_ids.
        # Fallback: read directly from live robot state in case
        # async_update_entry had not yet flushed when the dialog opened.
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
            # Everything already labelled — dismiss and close.
            self._dismiss()
            return self.async_create_entry(data={})

        errors: dict[str, str] = {}

        if user_input is not None:
            # Parse "id=Name" entries from the textarea.
            #
            # Two delimiter styles are accepted so the form is forgiving
            # regardless of how the browser renders the pre-filled value:
            #
            #   Newline-separated (canonical, one entry per line):
            #     1=Cucina
            #     17=CabinaArmadio
            #
            #   Comma-separated (fallback, what users type when the textarea
            #   visually shows all IDs on one line):
            #     1=Cucina,17=CabinaArmadio,19=Bagno
            #
            # Strategy: if the raw input contains at least one "," that sits
            # between two "id=..." tokens (i.e. the pattern ",digits="), split
            # on commas first.  Otherwise split on newlines.  This lets names
            # contain commas (e.g. "Living room, open plan") without breaking.
            parsed: dict[str, str] = {}

            # ONE FIELD PER ZONE, when that is the form we showed.
            #
            # `zone_20=Hallway` needs no format, no parser and no way to
            # get the syntax wrong. Blank fields are simply zones the
            # user chose not to name, which is a normal answer rather
            # than an error.
            _per_zone = {
                key[len("Zone "):]: str(value).strip()
                for key, value in user_input.items()
                if key.startswith("Zone ") and str(value).strip()
            }
            if _per_zone:
                parsed.update(_per_zone)

            raw: str = user_input.get("zones", "").strip()

            import re as _re
            # Detect comma-as-delimiter: a comma followed by digits then "="
            _comma_delim = _re.compile(r",\s*\d")
            if _comma_delim.search(raw):
                # Split on commas that precede a digit= token.
                # Use a lookahead so the delimiter comma is consumed but the
                # digit that follows is kept as part of the next token.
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

            # Resolve pmap_id from live state, in this order:
            #   1. lastCommand.pmap_id (canonical for multi-map robots)
            #   2. cleanSchedule2[].cmd.pmap_id
            #   3. pmaps[0] key as last resort
            # Must be resolved before the parsed/pmap_id checks below so
            # that pmap_id is always bound (fixes UnboundLocalError).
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

                # Keep discovered_zone_ids intact — it is the permanent registry
                # that populates the Smart Map Zone selector even after MQTT
                # state no longer contains the regions. Unlabelled filtering is
                # handled separately by _unlabelled_region_ids() in select.py.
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

        # ONE FIELD PER ZONE, while there are few enough to fit.
        #
        # This was a single multiline box pre-filled with "2=", "20=",
        # one per line. A tester opened it and wrote "I haven't the
        # foggiest idea what to do here" -- and his screenshot shows
        # why: a grey box with no visible border, holding what reads
        # as a result list rather than something to type into. The
        # format hint sat BELOW the box, off screen.
        #
        # A labelled, empty field per zone cannot be mistaken for
        # output. It also removes the `id=Name` format, and with it
        # the parser, the "No valid entries found" error, and every
        # way to get the syntax wrong. Naming two of six zones means
        # filling two boxes instead of deleting four lines.
        #
        # ABOVE THE CAP the text box returns: thirty labelled fields
        # is a worse form than one box. It returns EMPTY, with the
        # example as placeholder, because the pre-fill is the part
        # that read as output.
        if len(unlabelled) <= _MAX_ZONE_FIELDS:
            schema = vol.Schema(
                {
                    # THE ID GOES INSIDE THE FIELD (4.2.15). Field labels
                    # come from `step.data` in strings.json, keyed by
                    # field name -- and these names are built from the
                    # robot's zone ids at runtime, so no translation can
                    # exist for them. The assumption was that Home
                    # Assistant then shows the key. It does not in a
                    # repair dialog: a tester got six empty, unlabelled
                    # boxes. The prefix is drawn inside the field itself.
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
                # WHICH ROBOT. The issue is raised per config entry and
                # the flow has known which one all along -- the dialog
                # just never said. With two robots there was no way to
                # tell from the notice which one it meant (a tester).
                "robot": (
                    getattr(self._config_entry, "title", None) or "this robot"
                ),
                # THE ENTITY THAT ANSWERS "WHERE IS ZONE 23".
                #
                # The notice asks for names by number and the map is
                # the only thing that can show where those numbers are,
                # so it is worth naming outright rather than expecting
                # the user to guess which of their entities it is.
                #
                # Slugged the way Home Assistant slugs entity ids, so
                # it can be pasted. A title with characters that do not
                # survive slugging still leaves a usable stem.
                "robot_slug": slugify(
                    getattr(self._config_entry, "title", None) or "roomba"
                ),
            },
        )

    def _collect_from_live_state(self) -> list[str]:
        """Read region IDs directly from live robot state.

        Fallback when discovered_zone_ids has not yet been persisted.
        Reads cleanSchedule2 and lastCommand from the roomba entity.
        """
        region_ids: set[str] = set()
        try:
            from .const import extract_region_id
            runtime = self._config_entry.runtime_data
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


class AreaNamingRepairFlow(RepairsFlow):
    """Name the new rooms of a robot without a map of its own.

    The same form as Configure -> Rooms & zones: the map with the numbers
    and a field per room. The notice said "open the settings", and its
    button only closed it.
    """

    def __init__(self, config_entry: Any) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Show the map and the fields, or save the names."""
        entry = self._config_entry
        store = getattr(getattr(entry, "runtime_data", None), "room_seg_store", None)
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

        # Late: naming_map imports the API views, which import the
        # coordinators, which import this module.
        from .naming_map import naming_map_markdown

        picture = naming_map_markdown(self.hass, entry)
        if picture is None:
            # An abort keeps the notice.
            return self.async_abort(reason="naming_needs_map")
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(area_field(room.id), default=room.name or vol.UNDEFINED): str
                    for room in unnamed
                }
            ),
            description_placeholders={
                "map": picture,
                "robot": entry.title or "this robot",
                "zone_ids": ", ".join(area_number(room.id) for room in unnamed),
            },
        )


class ConfirmRepairFlow(RepairsFlow):
    """Generic confirm-only fix flow for issues with no form."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        if user_input is not None:
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="init")


# ── F4d -- bbrun.hr firmware reset detection ──────────────────────────────────

async def async_check_bbrun_reset(
    hass: HomeAssistant,
    config_entry: Any,
    maintenance_store: Any,
    current_hr: int,
) -> None:
    """Fire a Repair Issue when bbrun.hr is lower than stored reset baselines.

    F4d -- a firmware update can silently reset the bbrun.hr lifetime counter.
    When current_hr < any stored reset_hr, the remaining-hours calculations
    are wrong.  This issue is non-fixable (no automated recovery) -- the user
    must manually reset all consumables via the Reset buttons.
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
        # No reset detected -- clear any stale issue from a previous check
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
        translation_placeholders={"name": config_entry.title, "parts": parts_str},
    )


# ── F6 — Performance & Behavioral Repair Issues ───────────────────────────────

def furniture_areas(candidates: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The candidate cells grouped into connected areas (8-neighbours),
    each sorted, the area with the lowest cell first (4.5.4)."""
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
    entry: Any,
) -> None:
    """v3.2.0 FURNITURE — one Repair Issue per AREA of candidate cells
    from GridStore.furniture_candidates(), with real dismiss-aware 30-day
    suppression.

    ONE PER AREA, NOT PER CELL (4.5.4). A cell is 15 cm; a moved sofa is
    some sixty of them, and a run of room missions once made 598 at once
    on a tester's i7 -- 598 repairs. Neighbouring cells now make one
    issue, named after the area's lowest cell (`furniture_<gx>_<gy>`, the
    id a single cell always had) and placed at the area's centre. Issues
    whose cells are no longer candidates are removed: the comment below
    promised that, and only the dismiss records were cleared.

    First Repair Issue in this codebase to actually check the user's
    dismiss action before re-firing (see the design discussion this was
    built from): HA's issue registry tracks THAT an issue was dismissed
    (dismissed_version) but not WHEN, so GridStore records the timestamp
    itself the first time a dismissal is observed, and this function
    skips calling async_create_issue entirely while within the 30-day
    window — deliberately not calling create-and-hope-it-stays-dismissed,
    since it's unconfirmed whether HA's own registry would treat a fresh
    async_create_issue call as un-dismissing an issue. A dismissal covers
    every cell of the area it was shown for; an area that grows by new
    cells is shown again.

    The companion binary_sensor.*_layout_change_detected is NOT affected
    by this suppression — it always reflects GridStore's true current
    state (see its docstring for why).
    """
    data = entry.runtime_data
    gs = getattr(data, "grid_store", None)
    if gs is None:
        return

    now_iso = dt_util.now().isoformat()
    candidates = gs.furniture_candidates()
    candidate_cells = {tuple(c["cell"]) for c in candidates}

    # Auto-resolve: dismiss-tracking for cells that are no longer
    # candidates is stale once resolved — clear it, so a FUTURE
    # recurrence at the same cell isn't pre-suppressed by an old
    # dismissal of an unrelated, already-resolved event.
    for cell in gs.furniture_dismissed_cells():
        if cell not in candidate_cells:
            gs.clear_furniture_dismissed(cell)

    reg = ir.async_get(hass)
    current: set[str] = set()
    # ONE ROBOT'S AREAS, NOT EVERY ROBOT'S (4.6.12). The id was
    # `furniture_<x>_<y>` for every robot, so the check of one robot
    # deleted the areas of another -- they were "no longer a candidate"
    # on a map they never came from.
    prefix = furniture_issue_prefix(entry.entry_id)

    for area in furniture_areas(candidates):
        cells = [tuple(c["cell"]) for c in area]
        issue_id = f"{prefix}{cells[0][0]}_{cells[0][1]}"
        current.add(issue_id)

        existing = reg.async_get_issue(DOMAIN, issue_id)
        # A DISMISSAL SEEN FOR THE FIRST TIME covers the cells shown now.
        # Seen before, it covers what it covered then: cells added since
        # were never shown, and are not taken as dismissed.
        if (
            existing is not None
            and existing.dismissed_version is not None
            and not any(gs.is_furniture_dismissed(cell) for cell in cells)
        ):
            for cell in cells:
                gs.record_furniture_dismissed(cell, now_iso)

        if all(gs.furniture_dismiss_suppressed(cell, now_iso) for cell in cells):
            continue  # still within the 30-day post-dismiss window

        # Not suppressed — never dismissed, dismissed 30+ days ago, or
        # grown by cells the dismissal did not cover. Clear the stale
        # records so a genuinely new recurrence isn't silently treated
        # as a fresh notification with leftover state.
        #
        # v3.2.0 bug-hunt fix — confirmed against HA's actual
        # IssueRegistry.async_get_or_create() source: when an issue
        # already exists, it's updated via dataclasses.replace(issue,
        # ...) which does NOT include dismissed_version in the
        # overridden fields, so a dismissed issue's dismissed_version
        # survives every subsequent async_create_issue call untouched.
        # Without this delete first, the issue below would silently stay
        # dismissed forever after the 30-day window elapses — the user
        # would never see it resurface even though this code "intended"
        # to un-suppress it. Deleting first forces HA's async_get_or_create
        # down its "issue is None" branch, which does set
        # dismissed_version=None on the fresh entry.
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

    # What is no longer a candidate goes.
    issues = getattr(reg, "issues", None)
    if isinstance(issues, dict):
        for domain, issue_id in list(issues):
            if domain != DOMAIN or issue_id in current:
                continue
            if issue_id.startswith(prefix) or _LEGACY_FURNITURE_ID.fullmatch(issue_id):
                ir.async_delete_issue(hass, DOMAIN, issue_id)


#: The id the layout issue had before 4.6.12, shared by every robot.
_LEGACY_FURNITURE_ID = re.compile(r"furniture_-?\d+_-?\d+")


def furniture_issue_prefix(entry_id: str) -> str:
    """The id prefix of one robot's layout-change issues."""
    return f"furniture_{entry_id}_"


# F6f — battery contact / bus-communication anomaly thresholds.
# Deliberately generous: both NiMH and Li-ion charge/discharge far slower
# than these limits under any realistic scenario, so a reading that
# violates them is evidence of a communication glitch (BMS link dropping
# and recovering), not real chemistry change.
_BATPCT_JUMP_MIN_DELTA = 25.0     # percentage points
_BATPCT_JUMP_MAX_MINUTES = 10.0   # within this short a window
_CONTACT_ANOMALY_DEBOUNCE = 2     # consecutive anomalous readings before firing
_CHARGE_PEAK_HISTORY_LEN = 5      # bounded rolling window of recent cycle peaks
_CHARGE_PEAK_DECLINE_CYCLES = 3   # consecutive declining peaks to flag a trend
#: A CHARGE CYCLE COUNTS FOR THE TREND only if it reached a full battery
#: or lasted this long (4.6.0, #246). @azeiop sent his i7 out again after
#: about five minutes on the dock, three times: peaks of 100, 92, 89 and
#: 87 % read as a contact getting worse, when the robot had simply not had
#: time to charge. A worn contact shows as a robot that sits on the dock
#: for hours and still does not get full -- two hours is long enough for a
#: healthy robot to get most of the way from a low battery.
_CHARGE_PEAK_MIN_SECONDS = 2 * 3600
_CHARGE_PEAK_FULL_PCT = 99.0


async def async_check_battery_contact_issue(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """F6f — fire a Repair Issue on evidence of a battery/dock contact or
    BMS bus-communication problem, via two independent signals:

    1. Implausible instantaneous jump in batPct (>= _BATPCT_JUMP_MIN_DELTA
       percentage points within < _BATPCT_JUMP_MAX_MINUTES minutes, either
       direction). No real battery changes charge state this fast — this
       is the BMS communication link dropping and recovering, not the
       battery itself. Debounced over _CONTACT_ANOMALY_DEBOUNCE consecutive
       occurrences to avoid firing on one isolated MQTT glitch — UNLESS
       (v3.5.0) bbchg.smberr is also elevated, in which case a single
       occurrence is enough (see _smberr_elevated() below): corroborating
       evidence from a second, independent field justifies acting sooner.

    2. The per-charge-cycle peak batPct declining over
       _CHARGE_PEAK_DECLINE_CYCLES consecutive charge cycles. Intermittent
       contact can reduce how much charge is actually transferred each
       cycle even when no single jump looks anomalous on its own — this
       catches the gradual version of the same underlying problem.

    v3.5.0 Repairs redesign: the former standalone smberr_high Repair was
    merged into this one (and into async_check_dock_health) rather than
    just deleted — it was ~90% redundant with what these two already tell
    the user (clean contacts / consider battery replacement), but the
    signal itself is real corroborating evidence, so it now lowers this
    check's debounce and appears as context in the fired issue's text
    instead of firing its own separate issue for the same underlying
    problem. The raw bbchg.smberr count remains visible in diagnostics.

    Works for any firmware variant (reads only batPct + cleanMissionStatus.
    phase, both universally present), unlike async_check_dock_health which
    depends on nChatters/nKnockoffs/nAborts fields some firmware versions
    don't report at all (see that function's gate-debug log).
    """
    data = config_entry.runtime_data
    state = data.roomba_reported_state()
    batpct = state.get("batPct")
    phase = (state.get("cleanMissionStatus") or {}).get("phase", "")

    if batpct is None:
        return
    batpct = float(batpct)
    now = time.monotonic()

    # ── Signal 1: implausible instantaneous jump ────────────────────────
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

    # v3.5.0 — smberr (former standalone smberr_high Repair, merged in
    # rather than just deleted) as a genuine confidence input: corroborating
    # BMS-communication-error evidence lowers the debounce needed for the
    # jump signal from _CONTACT_ANOMALY_DEBOUNCE to 1 — a single implausible
    # jump alongside an already-elevated SMBus error count is corroborated
    # enough to act on immediately, rather than waiting for it to repeat.
    # Does not affect the independent declining-peak-trend signal, which
    # has its own, unrelated evidence bar.
    smberr_elevated, _smberr = _smberr_elevated(data)
    effective_debounce = 1 if smberr_elevated else _CONTACT_ANOMALY_DEBOUNCE

    # ── Signal 2: declining peak-per-charge-cycle trend ─────────────────
    is_charging = phase == "charge"
    if is_charging and not data.was_charging:
        data.current_charge_cycle_started = now
    if is_charging:
        data.current_charge_cycle_peak = max(
            batpct, data.current_charge_cycle_peak
            if data.current_charge_cycle_peak is not None else batpct,
        )
    if data.was_charging and not is_charging and data.current_charge_cycle_peak is not None:
        # Charge cycle just ended — finalize this cycle's peak into history,
        # if the robot had the time to charge (_CHARGE_PEAK_MIN_SECONDS).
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
                # THE COUNT, NOT A SENTENCE (4.6.13). This was an English
                # clause stitched into every language's text; the text now
                # says what the number is, and "–" stands for a robot
                # that does not report it.
                "smberr": _smberr_text(data),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_check_mixed_schedule(
    hass: HomeAssistant,
    entry: Any,
) -> None:
    """F6e — fire mixed_schedule event when both HA schedule and iRobot app
    starts detected.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event — this is a
    configuration observation, not something broken. Fires once per
    sustained occurrence via _fire_once(); see its docstring.
    """
    data = entry.runtime_data
    store = data.mission_store
    if store is None:
        return

    records = store.query(30)
    if len(records) < 10:
        return

    total = len(records)
    schedule_count = sum(1 for r in records if r.get("initiator") == "schedule")
    app_count = sum(1 for r in records if r.get("initiator") in ("rmtApp", "localApp"))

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
    """F6d — fire the map_drift_detected event with bearing and magnitude.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event —
    DRIFT-AUTO's own self-healing design already treats this as transient
    (drift_recovered() re-arms it via _disarm(), see geometry_store.py),
    which fits
    an event/Logbook model better than a persistent, must-dismiss Repair.

    Called by geometry_store when a new drift event is recorded. Event
    payload includes bearing (compass degrees) and magnitude (cm).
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
    """F22a — fire Repair Issue when cloud has obstacle zones but GridStore is empty.

    Prompts the user to run cleaning missions so GridStore can accumulate local
    stuck-event data and confirm the cloud-detected obstacles. Issue is dismissed
    when stuck events exist in GridStore (local data has caught up).

    Does not re-fire if the issue is already present or dismissed.
    """
    data = entry.runtime_data

    if data.cloud_coordinator is None:
        return
    if not data.cloud_coordinator.observed_zone_centroids:
        return  # no observed zones in UMF
    if data.grid_store is None:
        return

    issue_id = f"observed_zones_detected_{entry.entry_id}"
    if data.grid_store.stuck_event_count > 0:
        # Local data exists — dismiss the issue if present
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


# v2.3.0 Step 6c — F8b error recurrence Repair Issue ─────────────────────────

async def async_check_error_recurrence(
    hass: HomeAssistant,
    entry: Any,
) -> None:
    """F8b — fire error_recurrence event when the same numeric error code
    recurs >=3 times in 30 days.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event — a
    recurring error is worth a Logbook entry and an automation hook, but
    isn't itself something the user must dismiss or act on through the
    Repairs UI (many of the 125 catalogued codes have no single fix action).
    Event payload includes the error label, occurrence count, cleaning phase
    at the most recent occurrence, room name from UmfAligner (when
    confidence ≥ 0.70), the recommended action where the text is ours
    (101-121) and iRobot's article for the model (`help_url`, 4.5.0).

    Fires once per sustained occurrence via _fire_once() — see its
    docstring; re-arms once the recurrence count drops below 3.

    v2.8.2: prefer MissionArchive (ARC1) over the local MissionStore when
    available. Confirmed against live field data — a 3-week recurring
    error_216 cluster never produced a local MissionStore record at all (the
    mission failed before the local "had a cleaning phase" gate that creates
    one), but was fully visible in the cloud-derived archive. The two sources
    are not merged: ARC1 generally is a superset for cloud-connected robots,
    and merging would double-count missions present in both.

    v2.8.2 bug-hunt fix: the archive-preference gate checks the *30-day
    window itself*, not just whether the archive has ever had any records.
    A robot whose archive has months of old history but whose cloud
    coordinator has been unreachable for the last 30 days specifically would
    otherwise report "no recent archive records -> no failures" even while
    the local MissionStore (which doesn't depend on cloud connectivity at
    all) keeps recording a genuine recurring failure during that exact gap —
    silently masking the one situation this whole archive-preference change
    was meant to catch more of, not less.
    Cancellation-result recurrence (no numeric code) is handled separately by
    async_check_cancellation_recurrence — these were previously invisible to
    this check entirely, since it only ever looked at `error_code`.
    """
    data = entry.runtime_data
    archive = getattr(data, "mission_archive", None)
    ms = data.mission_store

    error_counts: dict[int, int] = {}
    records: list[dict[str, Any]] = []
    newest_first = False

    if archive is not None:
        archive_records = archive.recent_derived(days=30)
        if archive_records:
            records = archive_records
            newest_first = True

    if not records:
        if ms is None:
            return
        records = ms.query(days=30)
        newest_first = False

    if newest_first:
        for r in records:
            code = r.get("pause_id")
            if code:
                error_counts[code] = error_counts.get(code, 0) + 1
    else:
        for r in records:
            code = r.get("error_code")
            if code:
                error_counts[code] = error_counts.get(code, 0) + 1

    worst_code = max(error_counts, key=lambda c: error_counts[c], default=None)
    if worst_code is None or error_counts[worst_code] < 3:
        _disarm(entry.entry_id, "error_recurrence")
        return

    # THE ROBOT'S OWN APP'S WORDS (4.5.0), and iRobot's article for its
    # model. A Classic code only comes with our action for 101-121; for the
    # rest the article says what to do.
    prime = getattr(data, "prime_robot", None) is not None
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

    # Most recent record with this error code. ARC1's recent_derived() is
    # newest-first already; MissionStore.query() is oldest-first, so it
    # still needs reversing — same as before this change.
    key = "pause_id" if newest_first else "error_code"
    ordered = records if newest_first else reversed(records)
    recent = next((r for r in ordered if r.get(key) == worst_code), {})
    phase_at_error = recent.get("phase_at_error") or "unknown"

    # Room name from UmfAligner when aligned. error_position_mm is a
    # MissionStore-only field (F8b) — ARC1 records never have it, so this
    # naturally degrades to "unknown location" for archive-sourced data.
    room_name: str = "unknown location"
    aligner = data.umf_aligner
    pos     = recent.get("error_position_mm")
    if aligner and aligner.aligned and isinstance(pos, dict):
        # The stored position is in the firmware's axis order; the
        # aligner works in the maps' frame (4.2.20). Unswapped, the room
        # named here was the one at the mirrored point.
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
    entry: Any,
) -> None:
    """v2.8.2 — fire cancellation_recurrence event when missions are
    repeatedly cancelled.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event. This is the
    signal Gate 4 (spiegelt reines Nutzerverhalten) flags most clearly —
    it's telling the user about their own already-known cancellations, not
    a new actionable fact — so it no longer occupies the Repairs UI, but
    remains available as an event for anyone who wants a Logbook trail or
    an automation on it.

    Separate from async_check_error_recurrence because cancelled /
    cancelled_by_user results carry no numeric error_code at all — they were
    completely invisible to any existing recurrence check. Confirmed against
    live field data: 15 of 35 archived missions (43%) over ~6 months were
    cancelled or cancelled_by_user, including a suspicious recurring pattern
    of ~89-minute cancellations with no run_min/sqft recorded — never
    surfaced anywhere because no check counted this result class at all.

    Reads MissionArchive (ARC1) when available (same rationale as
    async_check_error_recurrence — some cancelled-before-real-start missions
    may never reach the local MissionStore), falling back to MissionStore.

    v2.8.2 bug-hunt fix: falls back to MissionStore when the archive's
    30-day window is empty, not just when the archive has never had any
    records at all — see async_check_error_recurrence for the full
    rationale (a cloud sync gap during exactly the trailing 30 days must
    not silently hide a real local cancellation pattern during that gap).

    Fires once per sustained occurrence via _fire_once() — re-arms below
    the 3-in-30-days threshold, same as error_recurrence.
    """
    data = entry.runtime_data
    archive = getattr(data, "mission_archive", None)
    ms = data.mission_store

    records: list[dict[str, Any]] = []
    if archive is not None:
        archive_records = archive.recent_derived(days=30)
        if archive_records:
            records = archive_records

    if not records:
        if ms is None:
            return
        records = ms.query(days=30)

    counts: dict[str, int] = {}
    for r in records:
        result = r.get("result")
        if result in ("cancelled", "cancelled_by_user"):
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


async def async_check_schedule_optimisation(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """F12c — fire schedule_suboptimal event when high-dirt days lack a
    scheduled clean.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event — a
    scheduling nudge, not something broken.

    Fires once per sustained occurrence via _fire_once() when ≥ 2
    consecutive weekdays have relative_to_baseline > 1.8 and no clean was
    recorded on those days by the schedule.

    Gate: PresenceManager active + cloud records + baseline established.
    """
    data = config_entry.runtime_data
    if data.presence_manager is None:
        return
    if not data.has_cloud or data.cloud_coordinator is None:
        return
    if data.mission_store is None:
        return

    import statistics as _stat
    from datetime import timedelta

    # P4: per-day dirt density now cached on coordinator; read directly.
    daily_density = data.cloud_coordinator.daily_dirt_density
    if len(daily_density) < 5:
        return
    baseline = _stat.median(daily_density.values())
    if not baseline:
        return

    THRESHOLD = 1.8   # relative_to_baseline trigger level
    MIN_CONSECUTIVE = 2

    # Build set of days with a completed clean in last 30 days
    by_day = data.mission_store.query_by_day(30)
    clean_days: set[Any] = {
        day for day, summary in by_day.items()
        if summary.completed > 0
    }

    # Bug B fix: use HA timezone so day strings match daily_density keys
    # (which use dt_util.as_local after the P4 fix) and clean_days
    # (which use dt_util.as_local via query_by_day).
    today = dt_util.now().date()
    consecutive_high_no_clean = 0
    trigger_days: list[str] = []

    for offset in range(1, 31):
        day = today - timedelta(days=offset)
        # P4: use cached coordinator density, not summary.dirt_density
        day_density = daily_density.get(day.isoformat())
        if day_density is None:
            consecutive_high_no_clean = 0
            trigger_days = []
            continue
        relative = day_density / baseline
        if relative > THRESHOLD and day not in clean_days:
            consecutive_high_no_clean += 1
            trigger_days.append(day.isoformat())
        else:
            consecutive_high_no_clean = 0
            trigger_days = []

        if consecutive_high_no_clean >= MIN_CONSECUTIVE:
            _fire_once(
                hass, config_entry.entry_id, "schedule_suboptimal",
                EVENT_SCHEDULE_SUBOPTIMAL,
                {
                    "entry_id": config_entry.entry_id,
                    "name": config_entry.title,
                    "days": list(reversed(trigger_days[:MIN_CONSECUTIVE])),
                    "threshold": THRESHOLD,
                },
            )
            return

    # No trigger — re-arm for the next occurrence
    _disarm(config_entry.entry_id, "schedule_suboptimal")


# ── L7 (v2.7.0) — Stuck pattern time-correlation ─────────────────────────────

_WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
]


async def async_check_stuck_pattern(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """L7 — fire stuck_pattern event when a stuck cell has a dominant time
    pattern.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event — a
    recurring, time-correlated pattern, but "go look at roughly this time of
    week" isn't Gate-C-concrete enough to be a persistent, must-dismiss
    Repair; it's a useful moment to log and optionally automate on.

    Fires once per sustained occurrence via _fire_once() when
    GridStore.stuck_pattern() identifies ≥1 cell where the robot gets stuck
    more than 60% of the time in the same (weekday, hour) slot, with ≥8
    total stucks in that cell. Event is per config-entry so multi-robot
    households surface each robot independently.
    """
    data = config_entry.runtime_data
    gs = data.grid_store
    if gs is None:
        # No grid store says nothing about the pattern: leave the latch.
        return

    # OF THE LAST HALF YEAR (4.8-14, #276): an old pattern ages out.
    patterns = gs.stuck_pattern_details()
    if not patterns:
        _disarm(config_entry.entry_id, "stuck_pattern")
        return

    # The cell with the most stucks in that time
    worst_cell = max(patterns, key=lambda cell: patterns[cell]["count"])
    worst = patterns[worst_cell]
    weekday, hour = worst["slot"]

    # Resolve room name from UmfAligner when aligned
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

    # Build human-readable time description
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
            # HOW MANY AND HOW RECENT (4.8-14), so a reader can tell an
            # old pattern from a fresh one: the stucks there in the last
            # half year, and the date of the latest.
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
    """L3 — fire mission_anomaly event when consecutive missions are
    statistically anomalous.

    v3.5.0 Repairs redesign: demoted from Repair Issue to event — this is a
    per-mission judgment, episodic by nature (see MissionStore.
    consecutive_anomalous), not an ongoing state with a meaningful "current
    value". Pairs with the existing ANOMALY-EXPLAIN REST endpoint, which
    already answers "why was this mission anomalous" on a per-mission_id
    basis.

    Fires once per sustained occurrence via _fire_once() when the last 2
    consecutive missions are anomalous; re-arms once missions return to
    normal.
    """
    data = config_entry.runtime_data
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


# v3.5.0 Repairs redesign — SMBERR (bbchg.smberr, SMBus communication error
# count between main board and battery BMS chip) is no longer its own
# Repair Issue; it now feeds as corroborating context into
# async_check_dock_health and async_check_battery_contact_issue below,
# since it's ~90% redundant with what those two already tell the user
# (clean contacts / consider battery replacement). Threshold preserved
# from the original repair — field-validated (June 2026):
#   i7+ (7-year battery, nLithF=30): smberr=50 432  -> elevated
#   i8+ (3.5-year battery, nLithF=0): smberr=0       -> not elevated
_SMBERR_THRESHOLD = 10_000


def _smberr_elevated(data: Any) -> tuple[bool, int]:
    """Read bbchg.smberr and report whether it's elevated, for use as
    corroborating context in the two contact-related Repair Issues.
    Returns (is_elevated, raw_count) — raw_count is 0 if the field is
    absent (old firmware / 9-series without smberr)."""
    vacuum_state = data.roomba_reported_state()
    bbchg = vacuum_state.get("bbchg", {}) or {}
    if "smberr" not in bbchg:
        return False, 0
    smberr = _safe_int_repairs(bbchg.get("smberr"))
    return smberr > _SMBERR_THRESHOLD, smberr


def _smberr_text(data: Any) -> str:
    """bbchg.smberr for the repair texts: the count, or "–" when the
    robot does not report it."""
    bbchg = data.roomba_reported_state().get("bbchg", {}) or {}
    if "smberr" not in bbchg:
        return "–"
    return str(_safe_int_repairs(bbchg.get("smberr")))


def _safe_int_repairs(val: Any, default: int = 0) -> int:
    """Convert val to int, returning default on TypeError/ValueError.

    Bug-hunt (v2.8.0): bbchg.nChatters/nKnockoffs/nAborts have been observed
    arriving as non-numeric strings on some firmware variants — bare int()
    crashed async_check_dock_health, silently disabling the dock-health
    Repair Issue for affected robots (hass.async_create_task swallows the
    exception into the HA log, so the failure was invisible to the user).
    """
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


# DOCK-HEALTH thresholds (v2.8.0) -- conservative heuristics. They stay
# heuristics: the community calibration once planned for them (COMM-A)
# was dropped on 19.10.2026, so a field report is what moves them.
_DOCK_CHATTERS_THRESHOLD = 100   # contact bounce events
_DOCK_KNOCKOFFS_THRESHOLD = 10   # unintended undocking events
_DOCK_ABORTS_THRESHOLD = 20      # aborted charging sessions


async def async_check_dock_health(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
) -> None:
    """DOCK-HEALTH (v2.8.0) — Fire or clear the dock_contact_health Repair Issue.

    bbchg contains three dock-contact health counters:
      nChatters  — contact bounce events (threshold: > 100)
      nKnockoffs — unintended undocking (threshold: > 10)
      nAborts    — aborted charging sessions (threshold: > 20)

    The thresholds apply to each counter's INCREASE over the last
    DOCK_WINDOW_DAYS days, not to the lifetime total (4.7.0b3): the issue
    fires when any increase passes its threshold and resolves once the
    window is quiet again or the contacts are marked cleaned.

    Gate: at least one of the three fields must be present in bbchg.

    v3.5.0 Repairs redesign: the former standalone smberr_high Repair
    (SMBus communication errors — battery chip comms faults, a related but
    distinct symptom from physical dock contact wear) was merged into this
    check rather than just deleted, the same way as into
    async_check_battery_contact_issue: elevated smberr is corroborating
    evidence, so it halves all three thresholds here (a milder individual
    counter is enough to act on when a second, independent field already
    points at contact/BMS trouble) and appears as context in the fired
    issue's text. The raw bbchg.smberr count remains visible in
    diagnostics.
    """
    data = config_entry.runtime_data
    vacuum_state = data.roomba_reported_state()  # v2.9.0 — was data.vacuum (AttributeError: no such attribute on RoombaData)
    bbchg = vacuum_state.get("bbchg", {}) or {}

    # Gate: at least one dock health field present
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

    # RISING, NOT HIGH (@kiwizznz, 4.7.0b3). The three counters are
    # lifetime totals: they never go down, so a robot that once passed a
    # threshold raised the issue at every dock for the rest of its life,
    # with the same numbers, and wiping the contacts as the issue advises
    # could not clear it. The thresholds now apply to the increase over
    # the last DOCK_WINDOW_DAYS days; marking the contacts cleaned starts
    # the count again. A robot seen for the first time has no increase.
    store = getattr(data, "maintenance_store", None)
    if not isinstance(store, MaintenanceStore):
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
        # THE LOG SAYS WHICH ROBOT, ONCE (4.6.12, @lloydbayley). With
        # several robots the issue named none of them; it does now, and
        # the log line is there to search for.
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
                # THE COUNT, NOT A SENTENCE (4.6.13). This was an English
                # clause stitched into every language's text; the text now
                # says what the number is, and "–" stands for a robot
                # that does not report it.
                "smberr": _smberr_text(data),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


# ── v2.8.3 — Connectivity & Monitoring Repair Issues ─────────────────────────

async def async_check_cloud_stale(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    cloud_coordinator: Any,
) -> None:
    """CLOUD-STALE (v2.8.3) — fire cloud_stale event on sustained cloud
    staleness, unless the cause is an auth failure.

    v3.5.0 Repairs redesign: split by cause, and demoted from Repair Issue
    to event for the case that's left.
      - Auth failure (401/403 -> AuthenticationError): the coordinator's own
        _async_update_data()/_async_setup() already raise
        ConfigEntryAuthFailed on this, which HA turns into its own native
        reauth Repair Issue + guided flow automatically (see
        cloud_coordinator.py). This check must NOT also fire for that case
        — that would be two Repairs for one root cause, and HA's own is
        both more correct (guided reauth) and Gate-C actionable in a way a
        second, custom Repair wouldn't add anything to. Detected via
        cloud_coordinator.last_update_success is False AND last_exception
        is a ConfigEntryAuthFailed — see the bug-hunt note below for why
        both conditions matter, not just the second one.
      - Genuinely unreachable (network/cloud down, timeout): not something
        the user can act on beyond waiting, and typically transient — no
        longer a persistent, must-dismiss Repair; fires once per sustained
        occurrence via _fire_once() instead (Logbook + optional automation
        for anyone who wants to know).

    Bug-hunt fix: DataUpdateCoordinator.last_exception is sticky — HA never
    resets it to None on a later successful refresh (verified against HA's
    own _async_refresh: the success path only touches last_update_success).
    Checking last_exception alone would mean a single historical auth
    failure, resolved via reauth days ago, permanently suppresses this
    event for any later, unrelated genuine staleness. Gating on
    last_update_success is False too (the coordinator's CURRENT refresh
    cycle, not ever) fixes that: once a refresh succeeds again,
    last_update_success flips back to True regardless of what
    last_exception still holds, and this event resumes working normally.

    Called from _on_cloud_refresh_complete in __init__.py, which fires after
    every coordinator update regardless of success, so this check runs both
    when updates succeed (to re-arm) and when they fail (to fire).

    Distinct from WIFI-CLOUD-HEALTH (robot-side cloud disconnect) — this
    represents HA failing to fetch data, regardless of whether the robot
    itself can still reach iRobot servers.
    """
    from homeassistant.exceptions import ConfigEntryAuthFailed

    from .const import CLOUD_STALE_MINUTES, EVENT_CLOUD_STALE

    entry_id = config_entry.entry_id

    if (
        not getattr(cloud_coordinator, "last_update_success", True)
        and isinstance(getattr(cloud_coordinator, "last_exception", None), ConfigEntryAuthFailed)
    ):
        # HA's own native reauth Repair already covers this root cause —
        # and only while it's the coordinator's CURRENT failure state, not
        # merely somewhere in its history (see bug-hunt note above).
        _disarm(entry_id, "cloud_stale")
        return

    last_success = getattr(cloud_coordinator, "last_success_time", None)

    if last_success is None:
        # No successful fetch yet in this HA session — not an error (startup).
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


# v2.9.0 MAP-RETRAIN-WF — wall-clock timestamp of when notReady reached 67 ("Smart
# Map updating") was FIRST observed continuously set for this entry. Not
# persisted — matches _health_low_since's in-memory pattern; a fresh HA
# restart simply restarts the duration timer.
_map_updating_since: dict[str, float] = {}


def async_check_map_retrain_workflow(
    hass: HomeAssistant,
    config_entry: "RoombaConfigEntry",
    map_updating: bool,
) -> None:
    """MAP-RETRAIN-WF (v2.9.0) — escalating map-retrain-in-progress signal
    while the robot's Smart Map is updating (cleanMissionStatus.notReady == 67).

    Three stages:
      1. map_updating just turned True — no signal yet. Brief map updates
         (e.g. after a single piece of furniture moved) are normal and not
         actionable; raising anything immediately would just be noise.
      2. Still set after MAP_RETRAIN_WARN_MINUTES — map_retrain_in_progress
         event (v3.5.0 Repairs redesign: demoted from Repair Issue to
         event — longer than a typical retrain is worth a Logbook entry,
         but isn't yet a must-act problem).
      3. Still set after MAP_RETRAIN_STUCK_MINUTES — escalated to a
         map_retrain_stuck Repair Issue. Genuinely stuck, not just slow —
         this stage remains a Repair since it's Gate-C actionable (check
         the robot, consider a manual restart).

    Called from make_map_updating_callback() (callbacks.py) on every MQTT
    message — no separate timer needed, since the robot keeps sending
    regular state messages for as long as map_updating stays true.

    Stage 2's event is distinct from roomba_plus_map_retrain_started/
    completed (a new user version of the map in the cloud, see
    make_map_changed_callback, and what TRIGGER+'s device triggers listen
    to) — those fire once when the map was changed; this tracks a DIFFERENT signal (the live
    notReady bit taking unusually long), so firing it isn't duplicating the
    same automation-facing signal under a different mechanism.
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
    # else: stage 1 (just started) — no signal yet, by design.


def async_remove_maintenance_due_issue(
    hass: HomeAssistant, config_entry: "RoombaConfigEntry",
) -> None:
    """The collective "Maintenance is overdue" issue is gone (4.5.0, E3).

    It could not be fixed from the issue and sent people to an
    attribute; the maintenance list, the status sensor and its event say
    the same thing where it can be acted on, and a repair issue per
    overdue part comes back only for whoever switches it on (Configure →
    Maintenance). An issue left from an earlier version is removed at
    setup.
    """
    ir.async_delete_issue(hass, DOMAIN, f"maintenance_due_{config_entry.entry_id}")


# ── Maintenance repair issues (4.5.0, D1 and D2) ─────────────────────────────
#
# Both off by default; the maintenance list says the same. D1, option
# "Repair issue for a part a week overdue": one issue per part to
# replace once it is overdue. D2, "Guide when an error points to a care
# task" set to Repairs: one issue while the robot reports such an error.
# The tracker (maintenance_model.py) decides which should exist after
# every recompute and calls `async_sync_maintenance_issues`; the issues
# it does not name for this robot go.

MAINTENANCE_OVERDUE_PREFIX = "maintenance_overdue_"
ERROR_CARE_PREFIX = "maintenance_error_care_"
#: What a fix flow can answer, by issue kind.
OVERDUE_CHOICES: tuple[str, ...] = ("replaced", "cleaned", "snooze", "never")
ERROR_CARE_CHOICES: tuple[str, ...] = ("cleaned", "close")


def _guide_markdown(hass: HomeAssistant, entry_id: str, guide: str | None, fallback: str) -> tuple[str, str]:
    """The guide's title and a Markdown link to it (just the title
    without a guide)."""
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
    """Make this robot's maintenance issues the ones named here:
    `overdue` entries (D1), the care task of the current error (D2)."""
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
        # "LEARN MORE" IS iRobot's ARTICLE for the error on this model
        # (4.5.0): our guide says how to clean the part, theirs what the
        # error means. Only for a code; a refusal reason has none.
        runtime = getattr(config_entry, "runtime_data", None)
        learn_more = (
            help_url_for(
                runtime, cause, prime=getattr(runtime, "prime_robot", None) is not None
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


class MaintenanceRepairFlow(RepairsFlow):
    """Fix flow for both maintenance issues: one choice, then done.

    Overdue part: replaced, only cleaned (and asked again in a week),
    asked again in a week, or never again for this part. Error: cleaned,
    or closed until the robot reports another error. Finishing the flow
    removes the issue; the tracker brings it back only if it still
    applies.
    """

    def __init__(self, hass: HomeAssistant, issue_id: str, data: dict[str, Any]) -> None:
        self.hass = hass
        self._issue_id = issue_id
        self._overdue = issue_id.startswith(MAINTENANCE_OVERDUE_PREFIX)
        self._data = data

    def _tracker(self) -> Any:
        entry = self.hass.config_entries.async_get_entry(str(self._data.get("entry_id", "")))
        return getattr(getattr(entry, "runtime_data", None), "maintenance", None)

    async def _placeholders(self, tracker: Any) -> dict[str, str]:
        """The issue's own placeholders, and the whole guide -- drawing,
        why, how, what not to do -- where the issue shows only its link;
        an overdue part's interval and its source, an error's cause."""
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
            guide = getattr(item, "guide_id", None)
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
            ctx = context_for(getattr(entry, "runtime_data", None))
            lang = language_for(self.hass.config.language)
            placeholders["guide"] = guides.markdown(
                guide, lang, guides.pictures_markdown(entry_id, guide, ctx, lang), ctx,
            )
        return placeholders

    def _choices(self, tracker: Any) -> list[str]:
        if not self._overdue:
            return list(ERROR_CARE_CHOICES)
        item = tracker.item(str(self._data.get("item_id", "")))
        can_clean = item is not None and tracker.can_mark_cleaned(item)
        return [c for c in OVERDUE_CHOICES if c != "cleaned" or can_clean]

    async def async_step_init(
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

    async def _apply(self, tracker: Any, choice: str) -> None:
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


# ── FAVORITE-FIX — multi-commanddef Favorites ─────────────────────────────────


async def async_check_favorite_multi_command(
    hass: HomeAssistant,
    fav_id: str,
    fav_name: str,
    command_def_count: int,
) -> None:
    """Fire a Repair Issue when a Favorite has more than one commanddefs entry.

    v3.5.0 FAVORITE-FIX (ia74/roomba_rest980 issue #9 follow-up). Real APK
    sample data (favorites_json_data.json, 6 examples incl. multi-region
    favorites) confirms the official app expresses multi-region cleaning via
    a single commanddefs entry's nested `regions` array -- not via multiple
    commanddefs entries. FavoriteButton.async_press() already forwards the
    full commanddefs[0] payload (including `regions`) verbatim, so ordinary
    multi-region favorites are unaffected by this check.

    This issue exists only as a safety net for the case the sample data
    didn't cover: a Favorite with 2+ commanddefs entries. Neither app's
    native execution path was confirmed to iterate over such entries (see
    the docstring in button.py), so if this ever fires, only the first
    entry is actually sent -- the rest are silently ignored otherwise.
    Non-fixable: there is no confirmed correct multi-entry behavior to
    automate towards.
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


# v3.5.0 Repairs redesign — bug-hunt finding (not caught by unit tests, which
# mock issue_registry and never simulate a pre-existing registry state from a
# prior version): HA's issue_registry has no automatic expiry. Any user who
# had one of these Repair Issues ACTIVE at the moment they upgraded from a
# pre-v3.5.0 install would otherwise be left with a permanently stuck,
# never-cleared entry in Settings -> Repairs forever, since nothing in the
# code creates OR deletes that issue_id anymore after this version.
#
# Filtered by translation_key rather than reconstructed issue_id on purpose:
# several of these (stuck_hotspot_{cell}, room_accessibility_{room_id}) used
# a dynamic, per-cluster/per-room issue_id that can't be reconstructed
# without the exact historical cell/room identifiers — translation_key is
# stable and was never per-instance, so it reliably matches every variant.
_REMOVED_REPAIR_TRANSLATION_KEYS = frozenset({
    # Stufe 1 — redundant with an existing sensor, or no concrete action
    "performance_degradation", "health_trend_declining", "stuck_hotspot_detected",
    "coverage_frequency_overdue", "room_accessibility_low", "battery_recharge_high",
    "consecutive_skips", "integration_health", "dirt_correlation",
    # Stufe 2 — demoted to events (roomba_plus_event bus, see logbook.py)
    "error_recurrence", "cancellation_recurrence", "stuck_pattern",
    "mission_anomaly", "mixed_schedule", "schedule_suboptimal",
    "map_drift_detected", "map_retrain_in_progress",
    # Stufe 3 — replaced by the relocalisation_rate sensor's percentile_rank
    "reloc_rate_elevated",
    # Stufe 4 — split (auth -> ConfigEntryAuthFailed, unreachable -> event)
    "cloud_stale",
    # Stufe 5 — merged into battery_contact_suspect / dock_contact_health
    "smberr_high",
    # 4.5.0 — never raised: nothing called the check, and it read field
    # names the stored missions do not have. The dirt_spike anomaly of the
    # mission history covers the case.
    "accident_detected",
})


async def async_cleanup_removed_repairs(hass: HomeAssistant) -> int:
    """One-time cleanup of stale Repair Issues from v3.5.0's Repairs
    redesign, and of the ones later versions dropped.

    Safe to call on every startup — it's a no-op once the affected issues
    are gone, and matching by translation_key means it can never touch an
    issue this version still creates (none of the surviving translation_keys
    appear in _REMOVED_REPAIR_TRANSLATION_KEYS). Returns the count removed,
    for a one-line debug log at the call site.

    Domain-wide by design, not scoped to one config entry: in a multi-robot
    household, whichever robot's setup runs this first cleans up stale
    issues for ALL robots, not just itself — harmless to call redundantly
    from every robot's setup (deleting an already-deleted issue_id is a
    no-op), and means cleanup happens promptly regardless of setup order.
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


#: The Home Assistant release whose built-in Roomba integration uses
#: `roombapy` 2.0.2, the version Roomba+ requires (checked on 2026.11.0).
#: From here on the two share one library and both can load.
CORE_ROOMBA_SHARES_ROOMBAPY_FROM = (2026, 11)


def core_roomba_shares_our_library() -> bool:
    """True on a Home Assistant whose built-in Roomba integration uses
    the same `roombapy` as Roomba+ (2026.11 and later, betas included)."""
    from homeassistant.const import MAJOR_VERSION, MINOR_VERSION  # noqa: PLC0415

    return (MAJOR_VERSION, MINOR_VERSION) >= CORE_ROOMBA_SHARES_ROOMBAPY_FROM


async def async_check_core_roomba_conflict(hass: HomeAssistant) -> None:
    """Warns when the built-in `roomba` integration is also configured.

    HOME ASSISTANT INSTALLS INTEGRATION DEPENDENCIES INTO ONE SHARED
    ENVIRONMENT. Roomba+ requires `roombapy` 2.x; the built-in `roomba`
    integration expects the 1.x API. Only one of them can be installed,
    so whichever loses stops working -- and it fails as an `ImportError`
    buried in the log, with nothing anywhere connecting it to having two
    integrations for the same robots.

        ImportError: cannot import name 'Roomba' from 'roombapy'

    @Thonno hit exactly that and mentioned it almost as an aside,
    unsure whether it mattered.

    WE CANNOT FIX THE CONFLICT. It is a property of the platform, not of
    either integration, and resolving it means the built-in one moving
    to 2.x -- which is not ours to do. What we can do is say so, rather
    than let somebody find a stack trace and guess.

    Not fixable in place: the choice is the user's, and both answers are
    legitimate. Someone running only Classic robots may well prefer the
    built-in one.
    """
    # ONLY ENTRIES THAT ACTUALLY LOAD.
    #
    # `async_entries()` returns ignored and disabled entries too. An
    # ignored discovery -- the user clicking "Ignore" on the built-in
    # integration's auto-discovery -- leaves a `roomba` config entry
    # behind that never loads and never appears in the integrations
    # list.
    #
    # So this told two people they had two integrations installed while
    # the page showed one, and no amount of restarting changed it
    # (@boelle, @mermr1). A warning that cannot be acted on is worse
    # than none: they went looking for something that was not there.
    #
    # A CONFLICT MEANS BOTH ARE SET UP, not both are listed.
    #
    # The library clash is real and this warning stays: core ships
    # roombapy 1.8.x, we need 2.x, and Home Assistant installs one copy,
    # so one integration fails to load. But that only happens when the
    # built-in one actually LOADS.
    #
    # `async_entries()` also returns entries that never load:
    #
    #   - ignored discoveries (source "ignore"), created by clicking
    #     "Ignore" on a discovered robot
    #   - disabled entries
    #
    # Neither installs roombapy, so neither can collide -- and neither
    # appears in the integrations list. The notice therefore named a
    # second integration the user could not find and could not remove.
    #
    # Two users reported exactly that, one after a full restart and
    # shutdown (@boelle, @mermr1).
    # THE LIBRARY IS THE EVIDENCE; THE CONFIG ENTRY IS A GUESS.
    #
    # Counting entries asks "is the other integration set up", which is
    # a proxy for "is the shared library wrong". The library itself
    # answers directly, and it catches the case the proxy misses:
    # Home Assistant discovering a robot and loading the built-in
    # integration's config flow, with no entry ever created.
    #
    # @bandit254 hit that. Roomba+ would not load at all, so the check
    # below could not even run for him -- which is why this is now
    # also called from `async_setup`, before any entry is set up.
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
        # FROM HOME ASSISTANT 2026.11 THE LIBRARY CONFLICT IS GONE: the
        # built-in integration asks for the same roombapy 2.0.2, and both
        # load. A wrong library is still reported, by the setup error and
        # the setup dialog, which no longer blame the built-in one.
        #
        # WHAT IS LEFT IS THE SAME ROBOT IN BOTH. An entry the built-in
        # integration could not load before now loads, and connects to
        # the robot. A robot takes one local connection at a time, so
        # the two take it from each other. Both identify a robot by its
        # BLID (the entry's unique id); a different robot in each
        # integration is fine.
        ir.async_delete_issue(hass, DOMAIN, "core_roomba_conflict")
        # A DISABLED ENTRY CONNECTS TO NOTHING (#258, @cburrell16), on
        # either side: `_conflicting` already leaves out a disabled
        # built-in entry, and a disabled Roomba+ entry is left out here.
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
    """Say that this Classic robot runs over the cloud, and how to move it.

    Up to 4.6.5 the Vac and Combo Essential were set up as Prime robots,
    over the cloud only; roombapy-prime 0.9.3 moved them to Classic, and
    4.6.6 and 4.6.7 then refused such an entry outright -- which cost a
    user an Essential that had worked. It runs as before now, and this
    says the local connection is the better one.

    `refused`: the cloud turned down the robot's status subscription, as
    for @gloopy-purple-liquid's three Combo Essentials (#265). Commands
    still arrive but the state stays where it was, so the same issue
    turns from advice into the reason Home Assistant looks frozen.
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
    """Drop the issue once the entry is no longer a Classic robot on the cloud."""
    ir.async_delete_issue(hass, DOMAIN, classic_on_cloud_issue_id(entry_id))
