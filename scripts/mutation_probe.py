"""Put fixed defects back, one at a time, and see whether a test notices.

WHY (plan 4.7-3). The independent review of 28.11. built eight defects
into a copy of the integration -- shapes the release notes had already
seen once -- and two survived the whole suite. A suite that passes says
the code agrees with the tests; this says whether the tests would catch
the mistakes this project has actually made.

HOW. The repository is copied to a temporary directory (never changed in
place). For each mutation: one exact piece of source is replaced, the
test files closest to it run, and the mutation counts as KILLED when a
test fails. The source is put back before the next one. Run it before
each minor version:

    python scripts/mutation_probe.py                 every mutation
    python scripts/mutation_probe.py M2 R3           some of them
    PYTHON=/path/to/python python scripts/mutation_probe.py

Not part of CI or `check_all.sh`: it takes minutes, and a survivor is a
question for a person -- which test is missing -- not a red build. What
CI does check is that every mutation still applies
(tests/test_guards_can_fail.py): a refactor that removes a pattern has
to bring the mutation along.

ADDING ONE. Every fix in a release adds the defect it fixed, with the
version, the smallest piece of source that brings it back, and the test
files that should notice. Leave out a mutation that changes nothing a
robot could notice: the Prime path-turn flush of 4.6.13 is one -- Prime
never loads that learner, so the flush has nothing to write, and its
survival says nothing about the tests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path("custom_components") / "roomba_plus"


@dataclass(frozen=True)
class Mutation:
    key: str
    why: str
    module: str
    old: str
    new: str
    tests: tuple[str, ...]


MUTATIONS: tuple[Mutation, ...] = (
    # ── The independent review of 28.11. (M8 replaced: its code is gone) ──
    Mutation(
        "M1", "vacuum class chosen by the pad instead of being a Braava (Combo, 4.4)",
        "vacuum.py",
        "    if capabilities.of_state(state).is_braava:\n        constructor = BraavaJet",
        "    if capabilities.of_state(state).has_pad:\n        constructor = BraavaJet",
        ("tests/test_vacuum.py",),
    ),
    Mutation(
        "M2", "battery contact repair id shared by every robot (sibling of 4.6.12)",
        "repairs.py",
        'issue_id = f"battery_contact_suspect_{config_entry.entry_id}"',
        'issue_id = "battery_contact_suspect"',
        ("tests/test_repairs.py",),
    ),
    Mutation(
        "M3", "Prime unload no longer flushes the mission timer (4.6.13)",
        "__init__.py",
        "        mts = config_entry.runtime_data.mission_timer_store\n"
        "        if mts is not None:\n            try:\n"
        "                await mts.async_save(hass, config_entry.entry_id)\n"
        "            except Exception:  # noqa: BLE001\n                _LOGGER.debug(\n"
        "                    # NOT INSTRUMENTED",
        "        mts = None\n"
        "        if mts is not None:\n            try:\n"
        "                await mts.async_save(hass, config_entry.entry_id)\n"
        "            except Exception:  # noqa: BLE001\n                _LOGGER.debug(\n"
        "                    # NOT INSTRUMENTED",
        ("tests/test_init.py", "tests/test_prime_setup.py"),
    ),
    Mutation(
        "M4", "Prime whole-home start sends a mode for the first room only (4.5.4)",
        "vacuum.py",
        "operating_mode=[mode] * len(rooms)",
        "operating_mode=[mode]",
        ("tests/test_vacuum.py",),
    ),
    Mutation(
        "M5", "diagnostics no longer redact the host (AGENTS rule 6)",
        "const.py",
        '    "host",\n    "password",',
        '    "password",',
        ("tests/test_diagnostics.py",),
    ),
    Mutation(
        "M6", "one cloud login shared across different credentials (4.3)",
        "cloud_account.py",
        'raw = "\\0".join((username.strip().casefold(), password, country.upper()))',
        'raw = "shared"',
        ("tests/test_cloud_account.py",),
    ),
    Mutation(
        "M7", "room cleaning offered to a Braava (one rule, since 4.7-4 one copy)",
        "capabilities.py",
        '    if caps.kind == "mop":\n        return Offer(False, "braava")',
        '    if False:\n        return Offer(False, "braava")',
        ("tests/test_withheld_features.py", "tests/test_vacuum.py"),
    ),
    Mutation(
        "M8", "presence events without the robot again (4.6.13)",
        "presence_manager.py",
        '        return {"entry_id": self._entry.entry_id, "name": getattr(self._entry, "title", None)}',
        "        return {}",
        ("tests/test_presence_manager.py",),
    ),
    # ── 4.6.13 ──
    Mutation(
        "R1", "diagnostics carry the robot's position again (4.6.13)",
        "diagnostics.py",
        '"position": _withheld_unless_debug(state.get("pose")),',
        '"position": state.get("pose"),',
        ("tests/test_diagnostics.py",),
    ),
    # ── 4.7.0b1 / b2 ──
    Mutation(
        "R3", "a mission recording keeps room names again (4.7.0b2)",
        "mission_recorder.py",
        "if _is_secret_key(name) or _is_name_key(name) or name in _DROPPED_KEYS:",
        "if _is_secret_key(name):",
        ("tests/test_mission_recorder.py",),
    ),
    Mutation(
        "R4", "a reload leaves the mission recording running (4.7.0b1)",
        "__init__.py",
        "    mission_recorder.async_stop_for_entry(hass, config_entry.entry_id)\n",
        "",
        ("tests/test_mission_recorder.py",),
    ),
    Mutation(
        "R5", "Prime timeline deltas are not recorded (4.7.0b2)",
        "prime_coordinator.py",
        '                    mission_recorder.note(\n'
        '                        self.hass, self.entry.entry_id, "timeline", delta.payload,\n'
        "                    )\n",
        "",
        ("tests/test_mission_recorder.py",),
    ),
    Mutation(
        "R6", "a failing start-condition listener is silent again (4.7-10)",
        "blocking_manager.py",
        '                robot_logger(_LOGGER, self._entry).debug(\n'
        '                    "BlockingManager: a state listener failed", exc_info=True,\n'
        "                )",
        "                pass",
        ("tests/test_blocking_manager.py",),
    ),
    Mutation(
        "C1", "a zone id goes to a Prime robot as a room (4.7-5)",
        "commands.py",
        "            region_type=RegionType.ZID if is_zone else RegionType.RID,",
        "            region_type=RegionType.RID,",
        ("tests/test_commands.py",),
    ),
    Mutation(
        "C2", "a pure zone command carries a map version again (4.7-5)",
        "commands.py",
        "    if send_version and version and not zones_only:",
        "    if send_version and version:",
        ("tests/test_commands.py",),
    ),
    Mutation(
        "C3", "the select wins over the caller's mode for a room (4.7-5)",
        "commands.py",
        "        modes.append(mode if mode is not None else selected)",
        "        modes.append(selected if selected is not None else mode)",
        ("tests/test_commands.py",),
    ),
    Mutation(
        "B1", "an excluded mission stays in the learned room time (B10)",
        "room_times.py",
        "            if not forget(cache, room, seconds, mode):",
        "            if True:",
        ("tests/test_room_times.py",),
    ),
    Mutation(
        "L1", "a disabled cleaning path learns nothing again (4.7-9)",
        "image.py",
        "    if _is_disabled(hass, cleaning_path.unique_id):",
        "    if False:",
        ("tests/test_image.py",),
    ),
    Mutation(
        "G1", "a restart forgets the ended mission and resets the path (@cburrell16)",
        "image.py",
        "        self._take_ended_mission(data)\n",
        "",
        ("tests/test_image.py",),
    ),
    Mutation(
        "E1", "a restart re-fires an event already fired (@liblit)",
        "repairs.py",
        "            _event_armed[prefix + key] = fingerprint\n",
        "            pass\n",
        ("tests/test_repairs.py",),
    ),
    Mutation(
        "P1", "the cleaned area is filled across a jump (@jamd-pt)",
        "map_renderer.py",
        "self._interpolated(fitted[start:end], max_gap_px=r)",
        "self._interpolated(fitted, max_gap_px=r)",
        ("tests/test_map_renderer.py",),
    ),
    Mutation(
        "P2", "a restored path is drawn through its jumps (@jamd-pt)",
        "map_renderer.py",
        "            self._breaks = self._restored_breaks(state.get(\"breaks\"))\n",
        "",
        ("tests/test_map_renderer.py",),
    ),
    Mutation(
        "W1", "a settings report is not logged (#279)",
        "prime_coordinator.py",
        "                    if shadow_name == \"rw-settings\" and _LOGGER.isEnabledFor(logging.DEBUG):\n",
        "                    if False:\n",
        ("tests/test_prime_coordinator.py",),
    ),
    Mutation(
        "K1", "a Prime room's estimate ignores the mission's settings (#280)",
        "sensor_rooms.py",
        "    if params:\n        known = {\n",
        "    if False:\n        known = {\n",
        ("tests/test_sensor_rooms.py",),
    ),
    Mutation(
        "R2", "the tracker swaps a requested position like the robot's own pose (card #38)",
        "device_tracker.py",
        "        x, y = requested_position_mm(live.latest, turn)\n",
        "        y, x = requested_position_mm(live.latest, turn)\n",
        ("tests/test_device_tracker.py",),
    ),
    Mutation(
        "O2", "the obstacle review waits for a mission number the cloud brings later (#271)",
        "obstacle_review.py",
        "        if number is not None:\n            return number\n        reported",
        "        if True:\n            return number\n        reported",
        ("tests/test_obstacle_review.py",),
    ),
    Mutation(
        "I1", "the device info is renamed by unpacking it, which a dataclass refuses (HA 2026.12)",
        "entity.py",
        "        self._attr_device_info = _device_info(self._device_info_fields)",
        "        self._attr_device_info = DeviceInfo(**{**self._attr_device_info, 'name': name})",
        ("tests/test_entity.py",),
    ),
    Mutation(
        "S2", "a stuck pattern counts stucks of any age, so it never goes (#276)",
        "grid_store.py",
        "                if day is None or day >= oldest:",
        "                if True:",
        ("tests/test_grid_store.py",),
    ),
    Mutation(
        "O1", "the obstacle review is fetched again after its images came (#271)",
        "obstacle_review.py",
        "        if review.images:\n            self._settled = True\n",
        "        if False:\n            self._settled = True\n",
        ("tests/test_obstacle_review.py",),
    ),
    Mutation(
        "H1", "answers from the robot's own frame are drawn (#271)",
        "live_position.py",
        "        if math.hypot(position.x, position.y) >= ORIGIN_M:\n",
        "        if True:\n",
        ("tests/test_live_position.py",),
    ),
    Mutation(
        "D1", "a drive through a region moves the Prime room on (#280)",
        "prime_coordinator.py",
        "        if events and not _event_places_robot(events[0]):\n",
        "        if False:\n",
        ("tests/test_prime_coordinator.py",),
    ),
    Mutation(
        "S1", "a Prime mission has no room list (#280)",
        "sensor_rooms.py",
        "        return [str(n) for n in planned] if isinstance(planned, list) else []\n",
        "        return []\n",
        ("tests/test_sensor_rooms.py",),
    ),
    Mutation(
        "F1", "an answer without a map is not counted (#271)",
        "live_position.py",
        "            self.positions_without_map_id += 1\n",
        "            pass\n",
        ("tests/test_live_position.py",),
    ),
    Mutation(
        "Q1", "rooms merged away are offered again (#278)",
        "room_cleaning.py",
        "            if _is_zone_entry(e) or str(getattr(e, \"room_id\", \"\")) in current\n",
        "            if True\n",
        ("tests/test_room_cleaning.py",),
    ),
    Mutation(
        "T1", "a travel signal that does not match the cloud still moves the room (#257)",
        "callbacks.py",
        "    if isinstance(checks, list) and not travel_rooms.trusted(checks):\n",
        "    if False:\n",
        ("tests/test_callbacks.py",),
    ),
    Mutation(
        "N1", "a capability sent as null ends the setup again (@hdrelon)",
        "capabilities.py",
        "    return value if isinstance(value, int) and not isinstance(value, bool) else 0\n",
        "    return value  # type: ignore[no-any-return]\n",
        ("tests/test_init.py", "tests/test_capabilities.py"),
    ),
    Mutation(
        "T2", "the robot's device as an action's target fails its schema (review 4.8, C4)",
        "service_guard.py",
        "        indirect = any(key in value for key in _INDIRECT_KEYS)\n",
        "        indirect = False\n",
        ("tests/test_service_guard.py",),
    ),
    Mutation(
        "M9", "a room the map version holds without a name is taken for merged away (#235, 4.8.0b4)",
        "room_cleaning.py",
        "            current = await self._version_region_ids(p2map_id, version)\n",
        "            current = {str(rid) for rid in await self._version_regions(p2map_id, version)}\n",
        ("tests/test_room_cleaning.py",),
    ),
    Mutation(
        "O3", "the cleaning passes select offers English texts as its options again (Card I26)",
        "select.py",
        'OPT_ONE = "one_pass"\n',
        'OPT_ONE = "One pass"\n',
        ("tests/test_select.py",),
    ),
    Mutation(
        "X1", "an error whose app text points to its guide shows that text again (Card I25)",
        "const.py",
        "    if not app or ours is None or not any(m in content for m in _GUIDE_MARKERS):\n",
        "    if True:\n",
        ("tests/test_const.py",),
    ),
    Mutation(
        "X2", "a Prime map version is read again for every view and listing (review 4.8.0b4, F2)",
        "prime_rest.py",
        "        if key not in self._versions:\n",
        "        if True:\n",
        ("tests/test_prime_rest.py", "tests/test_room_cleaning.py"),
    ),
    Mutation(
        "X3", "on Prime a Classic-only code keeps the Classic app's guide pointer (review 4.8.0b4, F4)",
        "const.py",
        '            or _guide_entry(other, "classic", number, lang, classic_vendor_error(number, "en"))\n',
        "",
        ("tests/test_const.py",),
    ),
    Mutation(
        "X4", "the Prime zone list is read from the cloud on every status message (review 4.8.0b4, F3)",
        "select_prime.py",
        "        if signature != self._map_signature or due:\n",
        "        if True:\n",
        ("tests/test_select_prime.py",),
    ),
    Mutation(
        "X5", "the Classic last error code has no label in the UI's language (Card G1)",
        "sensor_core.py",
        '                    attrs_error["label"] = catalogue["label"]\n',
        "                    pass\n",
        ("tests/test_sensor_core.py",),
    ),
    Mutation(
        "X6", "the Prime error sensor leaves out what to do (Card G2)",
        "sensor_prime.py",
        '                attrs["error_action"] = entry["action"]\n',
        "                pass\n",
        ("tests/test_sensor_prime.py",),
    ),
    Mutation(
        "X7", "a Prime region start leaves out the suction level picked (4.8-13, #279)",
        "room_cleaning.py",
        "        suction_level = region_suction(len(room_ids), suction_level, modes, pick)\n",
        "        suction_level = region_suction(len(room_ids), suction_level, modes, None)\n",
        ("tests/test_room_cleaning.py",),
    ),
    Mutation(
        "X8", "a suction pick outlives the robot's next start (4.8-13)",
        "prime_start_choice.py",
        "    if marker is not None and pick[1] != marker:\n",
        "    if False:\n",
        ("tests/test_prime_start_choice.py", "tests/test_select_prime.py"),
    ),
    Mutation(
        "X9", "a vacuum-only Prime robot starts bare and drops its suction level (4.8-13)",
        "vacuum.py",
        '                return CLEANING_MODES_PRIME["vacuum"]\n',
        "                return None\n",
        ("tests/test_vacuum.py",),
    ),
    Mutation(
        "X10", "the last error code of a Prime robot is read in the Classic table (review before 4.8.0, F6)",
        "sensor_core.py",
        '                ) == "CLOUD_ONLY"\n',
        '                ) == "NONE"\n',
        ("tests/test_sensor_core.py",),
    ),
    Mutation(
        "X11", "a failed zone list read counts as read and waits 15 minutes (review before 4.8.0, F4)",
        "select_prime.py",
        "        if read:\n",
        "        if True:\n",
        ("tests/test_select_prime.py",),
    ),
    Mutation(
        "X12", "a suction pick is dropped when the last command is no start (review before 4.8.0, F3)",
        "prime_start_choice.py",
        "    if marker is not None and pick[1] != marker:\n",
        "    if pick[1] != marker:\n",
        ("tests/test_vacuum.py", "tests/test_prime_start_choice.py"),
    ),
    Mutation(
        "X13", "a recharge in a mission no longer gives the live position a new budget (#283)",
        "live_position.py",
        "        if stopped_s < NEW_LEG_AFTER_S or not self._has_answered:\n            return\n",
        "        return\n",
        ("tests/test_live_position.py",),
    ),
    Mutation(
        "X14", "a room no longer followed by position is still reported as `position` (#283)",
        "sensor_rooms.py",
        '            "last_position" if _last_position\n',
        '            "last_position" if False\n',
        ("tests/test_sensor_rooms.py",),
    ),
    Mutation(
        "X15", "a Classic schedule replaces a day another schedule holds without replace_day (Card I28)",
        "classic_schedule_actions.py",
        '            taken = _legacy_days(current) & set(days)\n            if taken and not call.get("replace_day"):\n',
        '            taken = _legacy_days(current) & set(days)\n            if False:\n',
        ("tests/test_classic_schedule_actions.py",),
    ),
    Mutation(
        "X16", "the Classic schedule actions answer with what was sent, not what the robot stored (Card I29)",
        "classic_schedule_actions.py",
        "    source = _reported(config_entry).get(key) if confirmed else sent\n",
        "    source = sent\n",
        ("tests/test_classic_schedule_actions.py",),
    ),
    Mutation(
        "X17", "a schedule named by schedule_id is looked up by its switch instead (Card I28)",
        "prime_schedule_services.py",
        "    if given:\n        return str(given)\n",
        "",
        ("tests/test_prime_schedule_services.py",),
    ),
    Mutation(
        "X18", "a calendar edit of a Prime schedule takes a lock of its own (4.8.2)",
        "prime_schedule_services.py",
        "    async with _container_lock(config_entry.entry_id, container_id):\n        # RE-READ INSIDE THE LOCK. update_schedules() replaces the whole\n",
        "    async with _container_lock(config_entry, container_id):\n        # RE-READ INSIDE THE LOCK. update_schedules() replaces the whole\n",
        ("tests/test_prime_schedule_services.py",),
    ),
    Mutation(
        "X19", "the 900-series rooms map works its layout out on the event loop again (review 4.8, C9)",
        "image.py",
        '        local = getattr(self, "_local_attrs", None)\n        if local is not None and not self._cloud_aligned():\n',
        '        self._refresh_local_attributes()\n        local = getattr(self, "_local_attrs", None)\n        if local is not None and not self._cloud_aligned():\n',
        ("tests/test_image.py",),
    ),
    Mutation(
        "X20", "a Prime zone takes the room of a same-named zone on another map (review 4.8, C10)",
        "select_prime.py",
        "            room = (by_map.get(map_id) or {}).get(name) if map_id else anywhere.get(name)\n",
        "            room = anywhere.get(name)\n",
        ("tests/test_select_prime.py",),
    ),
    Mutation(
        "X21", "Prime accessibility adds up rooms of another map (review 4.8, C10)",
        "sensor_rooms.py",
        "            if outlines_map and on_map and str(on_map) != outlines_map:\n",
        "            if False:\n",
        ("tests/test_sensor_rooms.py",),
    ),
    Mutation(
        "X22", "a stuck from the cloud is dated by the UTC day (review 4.8, C11)",
        "callbacks.py",
        "    return epoch_day(dt_util.as_local(parsed).date()) if parsed is not None else None\n",
        "    return int(parsed.timestamp() // 86400) if parsed is not None else None\n",
        ("tests/test_callbacks.py",),
    ),
    Mutation(
        "X23", "the picked suction level is left out of the start's own params (F12)",
        "room_cleaning.py",
        "            top_suction_level=top_suction(modes, pick),\n",
        "            top_suction_level=None,\n",
        ("tests/test_room_cleaning.py",),
    ),
    Mutation(
        "X24", "a Prime suction level outside the three has no fan speed (F9)",
        "vacuum.py",
        "        return str(level)\n",
        "        return None\n",
        ("tests/test_vacuum.py",),
    ),
    Mutation(
        "X25", "the Smart Scrub capability is never reported (Card I23)",
        "capabilities.py",
        "    return None if not isinstance(level, int) else level >= 1\n",
        "    return None\n",
        ("tests/test_capabilities.py",),
    ),
    Mutation(
        'X26', 'a Prime room name with a slash is taken for an id again (review 4.9.0b1, K1)',
        'prime_schedule_services.py',
        '        if named is not None:\n            rid = named\n        elif zone_named is not None:\n',
        '        if matched is not None and "/" in text:\n            rid, map_id = matched["rid"], matched["map"]\n        elif named is not None:\n            rid = named\n        elif zone_named is not None:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X27', 'two Classic schedule writes run at once (review 4.9.0b1, K2)',
        'classic_schedule_actions.py',
        '    async with schedule_lock(config_entry.entry_id):\n        return await _create(hass, config_entry, call)\n',
        '    return await _create(hass, config_entry, call)\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X28', 'a stored room of another map lends its settings to a room id (review 4.9.0b1, K3/K4)',
        'prime_schedule_services.py',
        '        return on_maps.get((look, kind, rid)) or on_maps.get((None, kind, rid))\n',
        '        return anywhere.get(("rid", rid))\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X29', "Prime rooms of another map go out on the schedule's map (review 4.9.0b1, K4/U2)",
        'prime_schedule_services.py',
        '        _check_room_commands(commands, map_id)\n',
        '',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X30', "an offline Classic robot raises the library's error (review 4.9.0b1, K6)",
        'classic_schedule_actions.py',
        '    except RoombaConnectionError as err:\n',
        '    except ValueError as err:\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X31', 'legacy Classic schedules are grouped by time again (review 4.9.0b1, K7)',
        'schedules.py',
        '        result.append(_classic_entry(DAY_KEYS[day], [day], clock, True, [], h, m))\n',
        '        result.append(_classic_entry("-".join(DAY_KEYS[d] for d in _MONDAY_FIRST if d < len(cycle) and cycle[d] == "start" and _time(hours[d], minutes[d]) == clock), [d for d in _MONDAY_FIRST if d < len(cycle) and cycle[d] == "start" and _time(hours[d], minutes[d]) == clock], clock, True, [], h, m)) if not any(r["time"] == clock for r in result) else None\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X32', 'clean_room refuses the ids GET /schedules lists (review 4.9.0b1, U1)',
        'room_cleaning.py',
        '            or _by_qualified(wanted)\n',
        '',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X33', 'Prime schedule rooms are listed without their map (p2map_id)',
        'schedules.py',
        '        on_map = inner.get("p2map_id") or inner.get("pmap_id")\n',
        '        on_map = inner.get("pmap_id")\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X34', "Prime shows the robot's ignored schedHold as the hold (review 4.9.0b1, U8)",
        'schedules.py',
        '    if prime:\n',
        '    if False:\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X35', 'the 900-series rooms map is not worked out when it is added (review 4.9.0b1, K10/B2)',
        'image.py',
        '        if getattr(data, "map_capability", None) == MapCapability.EPHEMERAL:\n            await self._async_refresh_local_attributes()\n',
        '',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X36', 'a whole-home Prime schedule drops the rooms it is given (review 4.9.0b1, K8)',
        'prime_schedule_services.py',
        '    if not with_rooms:\n',
        '    if False:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X37', 'a Prime zone given by number or name goes out as a room (review 4.9.0b1, W1)',
        'prime_schedule_services.py',
        '            if len(kinds) == 1:\n                return next(iter(kinds))\n',
        '            if len(kinds) == 1:\n                return "rid"\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X38', "a Prime schedule's own zone loses to a room of the same number elsewhere (review 4.9.0b1, W1)",
        'prime_schedule_services.py',
        '        for known in (in_own, anywhere):\n',
        '        for known in (anywhere,):\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X39', 'an empty Prime room list empties a room schedule (review 4.9.0b1, W2)',
        'prime_schedule_services.py',
        '        if _with_rooms(commands):\n            raise ServiceValidationError(\n',
        '        if False:\n            raise ServiceValidationError(\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X40', 'Prime create with no rooms skips past a whole-home template (review 4.9.0b1, W2)',
        'prime_schedule_services.py',
        '                "schedule_whole_home_unsupported",\n            ):\n',
        '            ):\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X41', 'a Prime answer has no ids (review 4.9.0b1, W3)',
        'prime_schedule_services.py',
        '    return {**shown, "confirmed": confirmed, "ids": [shown["id"]]}\n',
        '    return {**shown, "confirmed": confirmed}\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X42', 'a Classic robot that has reported nothing reads as one without a schedule (review 4.9.0b1, W4)',
        'schedules.py',
        '        if not reported:\n            raise SchedulesNotLoaded\n',
        '        if False:\n            raise SchedulesNotLoaded\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X43', "a Classic GET id on the active map is refused beside another map's room (review 4.9.0b1, W5)",
        'room_cleaning.py',
        '            return local if on_map == bare_map and local in bare_ids else None\n',
        '            return None\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X44', 'a robot without schedule switches is asked to pick one of none (review 4.9.0b1, W8)',
        'service_guard.py',
        '            and _matching(hass, service, data, "vacuum", None)\n',
        '            and False\n',
        ('tests/test_service_guard.py',),
    ),
    Mutation(
        'X45', 'a Classic answer has no room names (review 4.9.0b1, W9)',
        'classic_schedule_actions.py',
        '    shown = _shown(key, source, config_entry)\n',
        '    shown = _shown(key, source)\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X46', 'taken days are named Sunday first (review 4.9.0b1, W10)',
        'classic_schedule_actions.py',
        '    names = ", ".join(DAY_KEYS[d] for d in day_numbers(list(days)))\n',
        '    names = ", ".join(DAY_KEYS[d] for d in sorted(days))\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X47', 'clean_room does not hear which map the bare Classic ids are on (review 4.9.0b1, W5)',
        'services.py',
        '    bare_map = bare_map if isinstance(bare_map, str) else None\n',
        '    bare_map = None\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X48', 'a Prime zone id without a map is an unknown room (review 4.9.0b1, W17)',
        'prime_schedule_services.py',
        '_ROOM_ID = re.compile(r"^(?:(?P<map>[^/]+)/)?(?P<zone>zid_)?(?P<rid>\\d+)$")\n',
        '_ROOM_ID = re.compile(r"^(?P<map>[^/]+)/(?P<zone>zid_)?(?P<rid>\\d+)$")\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X49', 'the Classic backend does not say which map its bare ids are on (review 4.9.0b1, W5)',
        'room_cleaning.py',
        '        self.bare_map = str(active) if active else None\n',
        '        self.bare_map = None\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X50', 'Prime templates include another robot beside its own (review 4.9.0b1, V3)',
        'schedules.py',
        '    found = [o for o in found if owner(o) != SCHEDULE_OWNER_OTHER]\n',
        '    pass\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X51', 'a deleted Prime schedule serves as a template (review 4.9.0b1, V10)',
        'schedules.py',
        '            if getattr(options, "deleted", False):\n                continue\n',
        '            if False:\n                continue\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X52', 'the calendar writes beside the schedule actions (review 4.9.0b1, V4)',
        'calendar.py',
        '        """\n        async with schedule_lock(self._config_entry.entry_id):\n            key, current = self._schedule_state()\n            if key is None:\n',
        '        """\n        if True:\n            key, current = self._schedule_state()\n            if key is None:\n',
        ('tests/test_calendar.py',),
    ),
    Mutation(
        'X53', 'a Classic update writes beside a create (review 4.9.0b1, V4)',
        'classic_schedule_actions.py',
        '    async with schedule_lock(config_entry.entry_id):\n        return await _update(',
        '    if True:\n        return await _update(',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X54', 'a Classic delete writes beside a create (review 4.9.0b1, V4)',
        'classic_schedule_actions.py',
        '    async with schedule_lock(config_entry.entry_id):\n        return await _delete(',
        '    if True:\n        return await _delete(',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X55', 'one schedule lock serves every event loop (review 4.9.0b1, round 2)',
        'classic_schedule_write.py',
        '        locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})\n',
        '        locks = _NO_LOOP\n',
        ('tests/test_classic_schedule_write.py',),
    ),
    Mutation(
        'X56', 'a calendar delete writes beside the schedule actions (review 4.9.0b1, V4)',
        'calendar.py',
        '        """Switches a weekday off, keeping its time for later."""\n        async with schedule_lock(self._config_entry.entry_id):\n',
        '        """Switches a weekday off, keeping its time for later."""\n        if True:\n',
        ('tests/test_calendar.py',),
    ),
    Mutation(
        'X57', "a Prime room takes another schedule's settings over its own (review 4.9.0b1, S1)",
        'prime_schedule_services.py',
        '        if map_id in (None, own_map) and (kind, rid) in own_regions:\n',
        '        if False:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X58', 'a Prime room by name takes a shape from any map (review 4.9.0b1, S1)',
        'prime_schedule_services.py',
        '        look = map_id or own_map\n',
        '        look = map_id\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X59', 'the schedule actions reach quiet hours by their id (review 4.9.0b1, S2)',
        'prime_schedule_services.py',
        '            if any(s.schedule_id == schedule_id and is_listed(s) for s in schedules)\n        ),\n        None,\n    )\n    if target is None:\n',
        '            if any(s.schedule_id == schedule_id for s in schedules)\n        ),\n        None,\n    )\n    if target is None:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X72', 'update_schedule reaches quiet hours by their id (review 4.9.0b1, S2)',
        'prime_schedule_services.py',
        '            if any(s.schedule_id == schedule_id and is_listed(s) for s in schedules)\n        ),\n        None,\n    )\n    if container_id is None:\n',
        '            if any(s.schedule_id == schedule_id for s in schedules)\n        ),\n        None,\n    )\n    if container_id is None:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X60', 'Prime zones are named like the room of their number (review 4.9.0b1, S3)',
        'schedules.py',
        '                if kind == "zone" else room_names.get(rid)\n',
        '                if False else room_names.get(rid)\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X61', 'a calendar edit of a whole-home Prime schedule is refused for a room in its title (review 4.9.0b1, S5)',
        'prime_schedule_services.py',
        '            del call_data["rooms"]\n',
        '            pass\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X62', 'an entry GET does not show takes a day (review 4.9.0b1, S6)',
        'classic_schedule_actions.py',
        '    if not schedule2_schedules([entry]):\n        return set()\n    days = entry["start"]["day"]\n',
        '    if not isinstance(entry, dict):\n        return set()\n    days = (entry.get("start") or {}).get("day") or []\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X63', 'a Classic update checks the days it already has (review 4.9.0b1, S7)',
        'classic_schedule_actions.py',
        '            gained = set(days) - old_days\n',
        '            gained = set(days)\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X64', 'a failing layout fails adding the rooms map (review 4.9.0b1, S9)',
        'image.py',
        '            await self._async_refresh_local_attributes()\n',
        '            await self.hass.async_add_executor_job(self._refresh_local_attributes)\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X65', 'days over two schedules answer with Sunday (review 4.9.0b1, S15)',
        'classic_schedule_actions.py',
        '        or next((s for s in shown if DAY_KEYS[day_numbers(days)[0]] in s["days"]), None)\n',
        '        or next((s for s in shown if DAY_KEYS[days[0]] in s["days"]), None)\n',
        ('tests/test_classic_schedule_actions.py',),
    ),
    Mutation(
        'X66', 'a Prime room without a mode leaves one mode standing for all (review 4.9.0b1 round 2, C2)',
        'schedules.py',
        ' and len(present) == len(values) else None\n',
        ' else None\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X67', 'an empty quiet-hours id reaches the card as an empty string (review 4.9.0b1 round 2, C9)',
        'schedules.py',
        '                "schedule_id": w.get("schedule_id") or None,\n',
        '                "schedule_id": w.get("schedule_id"),\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X68', "an id of an unknown map names another map's room (review 4.9.0b1 round 2, E1)",
        'room_cleaning.py',
        '        return found if found is not None and "/" not in found else None\n',
        '        return found\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X69', 'stale layout attributes outlive an aligned cloud map (review 4.9.0b1 round 2, F1)',
        'image.py',
        '        if local is not None and not self._cloud_aligned():\n',
        '        if local is not None:\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X70', 'the same outlines on another map are not published (review 4.9.0b1 round 2, F2)',
        'image_prime.py',
        '            and p2map_id == getattr(data, "prime_room_outlines_map", None)\n',
        '',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X71', 'a cloud-path stuck is dated by the UTC day (review 4.9.0b1 round 2, F6)',
        'image.py',
        '                            _stuck_day = epoch_day(_local.date())\n',
        '                            _stuck_day = int(_parsed.timestamp() // 86400)\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X73', "presence-aware scheduling sets `enabled` on the library's frozen Prime schedule (review 4.9.0b1 round 2)",
        'presence_manager.py',
        '                written.append(replace(schedule, options=replace(options, enabled=False)))\n',
        '                options.enabled = False\n                written.append(schedule)\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X74', 'presence-aware scheduling writes Prime containers without their lock (review 4.9.0b1, S13)',
        'presence_manager.py',
        '                    _container_lock(self._entry.entry_id, container_id)\n',
        '                    contextlib.nullcontext()\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X75', 'the Prime rooms map reads the version under the map list key and refetches on every request (#284)',
        'image_prime.py',
        '                        chosen.get("p2mapv_id")\n                        or chosen.get("active_p2mapv_id")\n',
        '                        chosen.get("active_p2mapv_id")\n',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X76', 'image requests at once each run the whole Prime rooms refresh (#284)',
        'image_prime.py',
        '        async with self._refresh_lock:\n            if self._refresh_generation != seen:\n                return\n            await self._async_refresh_if_map_changed_locked()\n',
        '        if True:\n            await self._async_refresh_if_map_changed_locked()\n',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X77', 'the Prime presence manager is built and never started (4.8.2)',
        '__init__.py',
        '        config_entry.runtime_data.presence_manager = presence\n        presence.start()\n',
        '        config_entry.runtime_data.presence_manager = presence\n',
        ('tests/test_prime_setup.py',),
    ),
    Mutation(
        'X78', 'a Prime entry switched off during a pause leaves the schedules off (4.8.2)',
        '__init__.py',
        '    if presence.holds_paused_schedules and not presence.will_resume:\n',
        '    if False:\n',
        ('tests/test_prime_setup.py',),
    ),
    Mutation(
        'X79', 'what presence scheduling paused is forgotten on a restart (4.8.2)',
        'presence_manager.py',
        '        self._paused_schedule_ids -= resumed\n        await self._async_save()\n',
        '        self._paused_schedule_ids -= resumed\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X80', 'the presence flags are not restored after a restart (4.8.2)',
        'presence_manager.py',
        '        self._managed_hold = stored.get("managed_hold") is True\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X81', 'a release forgets the paused schedules before they are back on (4.8.2)',
        'presence_manager.py',
        '                "PresenceManager: schedules it paused not switched back on yet: %s", err\n            )\n            return\n',
        '                "PresenceManager: schedules it paused not switched back on yet: %s", err\n            )\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X82', 'a Classic presence manager does not keep its pause state (4.8.2)',
        '__init__.py',
        '        presence_manager = PresenceManager(hass, config_entry)\n        await presence_manager.async_load()\n',
        '        presence_manager = PresenceManager(hass, config_entry)\n',
        ('tests/test_init.py',),
    ),
    Mutation(
        'X83', 'the Prime presence manager outlives its entry (4.8.3, P1)',
        '__init__.py',
        '        config_entry.async_on_unload(presence.cancel)\n',
        '',
        ('tests/test_prime_setup.py',),
    ),
    Mutation(
        'X84', 'a presence pause switches quiet hours off (4.8.3, P2)',
        'presence_manager.py',
        '                or getattr(options, "end", None) is not None\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X85', "a presence pause switches another robot's schedules (4.8.3, P3)",
        'presence_manager.py',
        '                or (owner is not None and owner(schedule) == SCHEDULE_OWNER_OTHER)\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X86', 'two robots lock one container apart (4.8.3, P3)',
        'prime_schedule_switch.py',
        '    return _CONTAINER_LOCKS.setdefault(container_id, asyncio.Lock())\n',
        '    return _CONTAINER_LOCKS.setdefault(entry_id + container_id, asyncio.Lock())\n',
        ('tests/test_prime_schedule_switch.py',),
    ),
    Mutation(
        'X87', 'a Prime map version that drew nothing counts as drawn (4.8.3, P4)',
        'image_prime.py',
        '            self._retry_undrawn_at = _time_mod.monotonic() + UNDRAWN_RETRY_S\n            return\n',
        '            self._retry_undrawn_at = _time_mod.monotonic() + UNDRAWN_RETRY_S\n',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X88', 'an undrawn Prime map is refetched on every request (4.8.3, P4)',
        'image_prime.py',
        '            and _time_mod.monotonic() < self._retry_undrawn_at\n',
        '            and False\n',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X89', 'a schedule deleted during the pause stays paused (4.8.3, P5)',
        'presence_manager.py',
        '                    self._paused_schedule_ids &= present\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X90', 'a pause nobody will end is kept (4.8.3, P6)',
        'presence_manager.py',
        '            and options.get(CONF_PRESENCE_MODE, DEFAULT_PRESENCE_MODE) == "away_only"\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X91', 'an arrival during the resume write leaves the schedules on (4.8.3, P7)',
        'presence_manager.py',
        '            await asyncio.shield(self._resume())\n',
        '            await self._resume()\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X92', 'image requests that waited refresh again (4.8.3, P8)',
        'image_prime.py',
        '            if self._refresh_generation != seen:\n                return\n            await',
        '            await',
        ('tests/test_image_prime.py',),
    ),
    Mutation(
        'X93', 'a container made between the reads is written without its lock (4.8.3, P11)',
        'presence_manager.py',
        '            if not {cid for cid, _ in containers} <= set(locked):\n',
        '            if False:\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X94', 'the presence pause writes from the read before the lock (4.8.3, R1)',
        'presence_manager.py',
        '                    _container_lock(self._entry.entry_id, container_id)\n                )\n            containers = await async_read_schedule_containers(self._entry)\n',
        '                    _container_lock(self._entry.entry_id, container_id)\n                )\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X95', 'did_unfreeze is not restored after a restart (4.8.3, R4)',
        'presence_manager.py',
        '        self._did_unfreeze = stored.get("did_unfreeze") is True\n',
        '',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X96', 'a release keeps the pause flags (4.8.3, R5)',
        'presence_manager.py',
        '        self._managed_hold = False\n        self._did_unfreeze = False\n        await self._async_save()\n',
        '        await self._async_save()\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X97', 'an unreadable pause file stops the setup (4.8.3, R6)',
        'presence_manager.py',
        '        except (HomeAssistantError, OSError, ValueError):\n',
        '        except ZeroDivisionError:\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X98', 'deleted schedules are dropped from the written container (4.8.3, R9)',
        'presence_manager.py',
        '            if (\n                options is None or getattr(options, "deleted", None)\n',
        '            if getattr(options, "deleted", None):\n                continue\n            if (\n                options is None or getattr(options, "deleted", None)\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X99', "a robot with no schedule of its own pauses other robots' schedules (4.8.3, P3)",
        'schedule_ownership.py',
        '    comparable = (own is not None and own in assets) or len(assets) > 1\n',
        '    comparable = own is not None and own in assets\n',
        ('tests/test_presence_manager.py',),
    ),
    Mutation(
        'X100', 'a room name takes a zone type from the schedule (review 4.9.0b1 round 3, R1)',
        'prime_schedule_services.py',
        '        if named is not None:\n            rid = named\n        elif zone_named is not None:\n',
        '        if named is not None:\n            rid = named\n            kind = untyped(rid)\n        elif zone_named is not None:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X101', 'a zone name GET shows is unknown to the actions (review 4.9.0b1 round 3, R8)',
        'prime_schedule_services.py',
        '        elif zone_named is not None:\n            rid, kind = zone_named, "zid"\n',
        '',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X102', 'a new schedule takes its types from the template (review 4.9.0b1 round 3, R2)',
        'prime_schedule_services.py',
        '    in_own = set(own_regions) if typed_by_own else set()\n',
        '    in_own = set(own_regions)\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X103', "a robot without schedules creates from another robot's (review 4.9.0b1 round 3, R3)",
        'schedule_ownership.py',
        '    comparable = (own is not None and own in assets) or len(assets) > 1\n',
        '    comparable = own is not None and own in assets\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X104', 'a Classic zone is named like the room of its number (review 4.9.0b1 round 3, R4)',
        'schedules.py',
        '            "name": room_name(rid, kind, pmap) if callable(room_name) else None,\n',
        '            "name": room_name(rid) if callable(room_name) else None,\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X105', 'an empty fwVer key counts as a Clean Base (#285)',
        'const.py',
        '    return bool(dock.get("fwVer") or dock.get("pn"))\n',
        '    return "fwVer" in dock\n',
        ('tests/test_const.py',),
    ),
    Mutation(
        'X106', 'a plain dock gets the dock firmware sensor for an empty fwVer (#285)',
        'sensor_core.py',
        '        filter_fn=lambda s: bool((s.get("dock") or {}).get("fwVer")),\n',
        '        filter_fn=lambda s: "fwVer" in (s.get("dock") or {}),\n',
        ('tests/test_sensor.py',),
    ),
    Mutation(
        'X107', "the cloud's bag part gives a plain dock a bag button (#285)",
        'button.py',
        '    if dock == "clean_base" or (dock == "unknown" and _has(IROBOT_PART_ROLE_CLEAN_BASE_BAG, False)):\n',
        '    if dock == "clean_base" or _has(IROBOT_PART_ROLE_CLEAN_BASE_BAG, False):\n',
        ('tests/test_button.py',),
    ),
    Mutation(
        'X108', 'a deleted schedule decides whose the others are (Card I30)',
        'schedule_ownership.py',
        '        if getattr(getattr(item, "options", item), "deleted", None) is not True\n        and (a := _asset(item))\n',
        '        if (a := _asset(item))\n',
        ('tests/test_schedule_ownership.py',),
    ),
    Mutation(
        'X109', 'GET /schedules does not say whose a Prime schedule is (Card I30)',
        'schedules.py',
        '                    robot = owner(item)\n',
        '                    robot = None\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X110', "another robot's schedule does not name that robot's vacuum (Card I30)",
        'schedules.py',
        '                        _robot_entity(hass, _asset(item)) if robot == SCHEDULE_OWNER_OTHER else None\n',
        '                        None\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X111', "a Classic robot's schedules are nobody's (Card I30)",
        'schedules.py',
        '            built["robot"], built["robot_entity"] = SCHEDULE_OWNER_OWN, None\n',
        '            built["robot"], built["robot_entity"] = None, None\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X112', "the schedule actions change another robot's schedule (Card I30)",
        'prime_schedule_services.py',
        '    if schedule is not None and other(schedule):\n',
        '    if False:\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X113', "the calendar edits another robot's schedule (Card I30)",
        'prime_schedule_services.py',
        '    _refuse_another_robots(containers, schedule_id, getattr(config_entry.runtime_data, "blid", None))\n',
        '',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X114', "delete_schedule removes another robot's schedule (Card I30)",
        'prime_schedule_services.py',
        '    container_id, _schedules = target\n    _refuse_another_robots(containers, schedule_id, getattr(data, "blid", None))\n',
        '    container_id, _schedules = target\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X115', "the owner's vacuum is found only with the id's exact case (Card I30)",
        'schedules.py',
        '        if blid and blid.casefold() == asset:\n',
        '        if blid and blid == asset:\n',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X116', 'a silent Clean Base that answered before is no Clean Base (#285 follow-up)',
        'const.py',
        '        state.get(CLEAN_BASE_SEEN_KEY) is True and dock_is_silent(state)\n',
        '        False\n',
        ('tests/test_const.py',),
    ),
    Mutation(
        'X117', 'a remembered Clean Base outvotes a plain dock that speaks (#285 follow-up)',
        'const.py',
        '    return all(empty(v) for k, v in dock.items() if k != "known")\n',
        '    return True\n',
        ('tests/test_const.py',),
    ),
    Mutation(
        'X118', 'setup decides the dock before recalling the Clean Base (#285 follow-up)',
        '__init__.py',
        '    await capabilities.async_recall_clean_base(hass, config_entry.entry_id, ctx.state)\n',
        '',
        ('tests/test_init.py',),
    ),
    Mutation(
        'X119', 'setup forgets a Clean Base that answered before (#285 follow-up)',
        'capabilities.py',
        '        elif await store.async_clean_base_seen():\n            reported[CLEAN_BASE_SEEN_KEY] = True\n',
        '',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X120', 'a Clean Base that answers after setup is not remembered (#285 follow-up)',
        'capabilities.py',
        '            _remember(reported)\n',
        '            pass\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X121', 'an entry set up with its Clean Base reloads when it answers (#285 follow-up)',
        'capabilities.py',
        '        if at_setup is not None and not at_setup.has_clean_base:\n',
        '        if at_setup is not None:\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X122', "a mission recording keeps the dock's id",
        'mission_recorder.py',
        '                if key == "dock" and name == "id":\n',
        '                if False:\n',
        ('tests/test_mission_recorder.py',),
    ),
    Mutation(
        'X123', 'a held Classic schedule still shows its next clean (4.9, Card)',
        'sensor_core.py',
        '        if self.vacuum_state.get("schedHold"):\n            return None\n',
        '',
        ('tests/test_sensor_core.py',),
    ),
    Mutation(
        'X124', 'next_clean does not say its schedule is held (4.9, Card)',
        'sensor_core.py',
        '        extra_attributes_fn=lambda e: {"held": bool(e.vacuum_state.get("schedHold"))},\n',
        '',
        ('tests/test_sensor_core.py',),
    ),
    Mutation(
        'X125', 'next_clean is not updated when a hold starts or ends (4.9, Card)',
        'sensor_core.py',
        '            return any(k in new_state for k in ("cleanSchedule2", "cleanSchedule", "schedHold"))\n',
        '            return any(k in new_state for k in ("cleanSchedule2", "cleanSchedule"))\n',
        ('tests/test_sensor_core.py',),
    ),
    Mutation(
        'X126', "two foreign ids hide this robot's schedules (8.12.)",
        'schedule_ownership.py',
        '    proven = own is not None and own in _evidence(schedules)\n',
        '    proven = len(_evidence(schedules)) > 1\n',
        ('tests/test_schedule_ownership.py',),
    ),
    Mutation(
        'X127', "robot A gets a switch for robot B's schedule (8.12.)",
        'prime_schedule_switch.py',
        '            if not schedule.schedule_id or other(schedule):\n',
        '            if not schedule.schedule_id:\n',
        ('tests/test_prime_schedule_switch.py',),
    ),
    Mutation(
        'X128', "robot A's calendar shows robot B's cleans (8.12.)",
        'calendar.py',
        '            getattr(self._config_entry.runtime_data, "blid", None),\n',
        '            None,\n',
        ('tests/test_calendar.py',),
    ),
    Mutation(
        'X129', "robot B's start is robot A's next clean (8.12.)",
        'sensor_prime.py',
        '            getattr(self._config_entry.runtime_data, "blid", None),\n',
        '            None,\n',
        ('tests/test_sensor_prime.py',),
    ),
    Mutation(
        'X130', 'a Prime pad plate gets the reusable key (Card I32)',
        'capabilities.py',
        '    return "padPlate" if _prime_pp_wet_lvl(entry) == 3 else "reusable"\n',
        '    return "reusable"\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X131', 'ppWetLvl 1 offers one wetness level (Card I32)',
        'capabilities.py',
        '    return 0 if level <= 1 else min(level, 3)\n',
        '    return 0 if level < 1 else min(level, 3)\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X132', 'a Prime start drops the pad wetness again (Card I32)',
        'room_cleaning.py',
        '            pad_wetness=pad_wetness,\n            wetness_key=wetness_key,\n',
        '            pad_wetness=None,\n            wetness_key=wetness_key,\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X133', 'a region that only vacuums gets a pad wetness (Card I32)',
        'commands.py',
        '    wetness = per_region(pad_wetness, index) if mode != VACUUM_ONLY_MODE else None\n',
        '    wetness = per_region(pad_wetness, index)\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X134', 'a Prime start leaves the wetness out of its top params (Card I32)',
        'commands.py',
        '    if top_wetness is not None:\n        top["pad_wetness"] = top_wetness\n',
        '',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X135', "a wetness above the robot's levels is sent (Card I32)",
        'room_cleaning.py',
        '            if not 1 <= level <= levels:\n',
        '            if level < 1:\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X136', 'a wetness for a vacuum-only room is dropped silently (Card I32)',
        'room_cleaning.py',
        '        if all(per_region(modes, index) == VACUUM_ONLY_MODE for index, _level in given):\n',
        '        if False:\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X137', 'a robot without a wetness choice takes the start and ignores it (Card I32)',
        'room_cleaning.py',
        '        if not levels:\n            raise ServiceValidationError(\n                "This robot offers no pad wetness choice",\n',
        '        if False:\n            raise ServiceValidationError(\n                "This robot offers no pad wetness choice",\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X138', 'the vacuum does not say how many wetness levels a run takes (Card I32)',
        'vacuum.py',
        '                attrs["pad_wetness_levels"] = capabilities.pad_wetness_levels(self._config_entry)\n',
        '                pass\n',
        ('tests/test_vacuum.py',),
    ),
    Mutation(
        'X139', 'a Prime robot is offered suction levels it does not have (4.9)',
        'prime_start_choice.py',
        '    return {level: name for level, name in PRIME_SUCTION_LEVELS.items() if level <= count}\n',
        '    return dict(PRIME_SUCTION_LEVELS)\n',
        ('tests/test_select.py',),
    ),
    Mutation(
        'X140', 'one suction level is offered as a choice (4.9)',
        'prime_start_choice.py',
        '    if count <= 1:\n        return {}\n    return {level',
        '    return {level',
        ('tests/test_select.py',),
    ),
    Mutation(
        'X141', "the pad wetness select ignores the robot's count (4.9)",
        'select_prime.py',
        '    count = 3 if levels is None else levels\n',
        '    count = 3\n',
        ('tests/test_select_prime.py',),
    ),
    Mutation(
        'X142', 'the suction select offers every level whatever the robot has (4.9)',
        'select.py',
        '                values = suction_levels_of(cap)\n',
        '                values = None\n',
        ('tests/test_select.py',),
    ),
    Mutation(
        'X143', 'suction level 1 is no option (4.9)',
        'prime_start_choice.py',
        'PRIME_SUCTION_LEVELS: dict[int, str] = {1: "low", 2: "light", 3: "normal", 4: "deep"}\n',
        'PRIME_SUCTION_LEVELS: dict[int, str] = {2: "light", 3: "normal", 4: "deep"}\n',
        ('tests/test_vacuum.py',),
    ),
    Mutation(
        'X144', "two robots' ids without this one's refuse a write (independent review 8.12., 1)",
        'prime_schedule_services.py',
        '    if schedule is not None and other(schedule):\n',
        '    if schedule is not None and (other(schedule) or (getattr(getattr(schedule, "options", schedule), "asset_id", None) or "").casefold() not in ("", str(blid).casefold())):\n',
        ('tests/test_prime_schedule_services.py',),
    ),
    Mutation(
        'X145', "GET /schedules calls unproven ids another robot's (independent review 8.12., 1)",
        'schedules.py',
        '                    if robot == SCHEDULE_OWNER_OTHER and not proven_other(item):\n                        robot = None\n',
        '',
        ('tests/test_schedules.py',),
    ),
    Mutation(
        'X146', 'a robot with one suction level is offered four fan speeds (independent review 8.12., 2)',
        'vacuum.py',
        '        return {name: level for level, name in levels.items()}\n',
        '        return {name: level for level, name in (levels or PRIME_SUCTION_LEVELS).items()}\n',
        ('tests/test_vacuum.py',),
    ),
    Mutation(
        'X147', 'a robot with one suction level carries a pick (independent review 8.12., 2)',
        'prime_start_choice.py',
        '    return bool(suction_levels(config_entry))\n',
        '    return True\n',
        ('tests/test_prime_start_choice.py',),
    ),
    Mutation(
        'X148', 'unknown wetness levels are refused as no choice (independent review 8.12., 3)',
        'room_cleaning.py',
        '        if levels is None:\n            # NOT YET SAID',
        '        if False:\n            # NOT YET SAID',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X149', 'a mopping room without a level gets the top wetness (independent review 8.12.)',
        'commands.py',
        '        if mode != VACUUM_ONLY_MODE\n    }\n    return wet.pop()',
        '        if mode != VACUUM_ONLY_MODE\n    } - {None}\n    return wet.pop()',
        ('tests/test_commands.py',),
    ),
    Mutation(
        'X150', 'a schedHold of 1 still shows a next clean (independent review 8.12.)',
        'sensor_core.py',
        '        if self.vacuum_state.get("schedHold"):\n',
        '        if self.vacuum_state.get("schedHold") is True:\n',
        ('tests/test_sensor_core.py',),
    ),
    Mutation(
        'X151', 'the pad wetness select is still a setting (4.9.0b3)',
        'select.py',
        '            if description.key == "prime_pad_wetness":\n                # Sent with each start',
        '            if False:\n                # Sent with each start',
        ('tests/test_select.py',),
    ),
    Mutation(
        'X152', 'the pad wetness select is missing once the settings arrived (4.9.0b3)',
        'select.py',
        '                and description.key != "prime_pad_wetness"\n',
        '',
        ('tests/test_select.py',),
    ),
    Mutation(
        'X153', 'the wetness pick is not sent (4.9.0b3)',
        'commands.py',
        '            else (None if per_region(modes, index) == VACUUM_ONLY_MODE else chosen)\n',
        '            else None\n',
        ('tests/test_commands.py',),
    ),
    Mutation(
        'X154', 'a room that only vacuums gets the wetness pick (4.9.0b3)',
        'commands.py',
        '            else (None if per_region(modes, index) == VACUUM_ONLY_MODE else chosen)\n',
        '            else chosen\n',
        ('tests/test_commands.py',),
    ),
    Mutation(
        'X155', "a wetness pick goes out whatever the robot's levels (4.9.0b3)",
        'prime_start_choice.py',
        '    if not levels or not 1 <= level <= levels:\n        return None\n    return level\n',
        '    return level\n',
        ('tests/test_prime_start_choice.py',),
    ),
    Mutation(
        'X156', 'a wetness pick goes out without its key (4.9.0b3)',
        'room_cleaning.py',
        '        if pad_wetness is not None and wetness_key is None:\n',
        '        if False:\n',
        ('tests/test_room_cleaning.py',),
    ),
    Mutation(
        'X157', 'the wetness select takes a level the robot does not have (4.9.0b3)',
        'select_prime.py',
        "        if level is None:\n            # The last start's level",
        "        if False:\n            # The last start's level",
        ('tests/test_select_prime.py',),
    ),
    Mutation(
        'X158', 'a pick outlives the next start (4.9.0b3)',
        'prime_start_choice.py',
        '    if marker is not None and pick[1] != marker:\n        return None\n    return int(pick[0])\n',
        '    return int(pick[0])\n',
        ('tests/test_prime_start_choice.py',),
    ),
    Mutation(
        'X159', 'a dock state in the 300s counts as a Clean Base again (#286)',
        'const.py',
        '    return bool(dock.get("fwVer") or dock.get("pn"))\n',
        '    return bool(dock.get("fwVer") or dock.get("pn")) or dock.get("state") in range(300, 400)\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X160', "4.8.5's mark of a Clean Base still counts (#286)",
        'capabilities.py',
        '_CLEAN_BASE_SEEN = "clean_base_answered"\n',
        '_CLEAN_BASE_SEEN = "clean_base_seen"\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X161', 'a mission does not hold back the Clean Base reload (#286)',
        'capabilities.py',
        '    return status.get("cycle") in (None, "", "none") and status.get("phase") in DOCKED_PHASES\n',
        '    return True\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X163', 'the Clean Base reload cuts off the mission end and catch-up (review of 4.8.7)',
        'capabilities.py',
        'CLEAN_BASE_RELOAD_QUIET_SEC = 900\n',
        'CLEAN_BASE_RELOAD_QUIET_SEC = 10\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X164', 'the Clean Base reload can start again after it fired (review of 4.8.7)',
        'capabilities.py',
        '        cancel_reload = None\n        reload_waiting = False\n',
        '        cancel_reload = None\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X165', 'the Clean Base reload waits off the dock too (review of 4.8.7)',
        'capabilities.py',
        '    return status.get("cycle") in (None, "", "none") and status.get("phase") in DOCKED_PHASES\n',
        '    return status.get("cycle") in (None, "", "none")\n',
        ('tests/test_capabilities.py',),
    ),
    Mutation(
        'X162', 'the statistics backfill runs without a recorder (#286 replay)',
        'mission_store.py',
        '        if "recorder" not in hass.config.components:\n',
        '        if False:\n',
        ('tests/test_mission_store.py',),
    ),
    Mutation(
        'X166', 'MissionFlow does not hear of a mission start (4.9-1 S1)',
        'callbacks.py',
        '        _announce(entry, MissionStarted(\n',
        '        (lambda *_a: None)(entry, MissionStarted(\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X167', 'MissionFlow does not hear of a mission end (4.9-1 S1)',
        'callbacks.py',
        '        _announce(entry, MissionEnded(\n',
        '        (lambda *_a: None)(entry, MissionEnded(\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X168', 'the cloud catch-up does not hear MissionFlow (4.9-1 S2)',
        'callbacks.py',
        '        entry.async_on_unload(flow.add_listener(_on_mission_event))\n',
        '        pass\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X169', 'the cloud catch-up runs on a mission start too (4.9-1 S2)',
        'callbacks.py',
        '        if not isinstance(event, MissionEnded):\n            return\n        _LOGGER.debug(\n            "Roomba+ cloud: mission ended',
        '        if False:\n            return\n        _LOGGER.debug(\n            "Roomba+ cloud: mission ended',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X170', 'the map does not hear MissionFlow (4.9-1 S2)',
        'image.py',
        '            on_remove(flow.add_listener(self._on_mission_event))\n',
        '            pass\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X171', 'the map learns before the dock contact the end confirms (4.9-1 S2)',
        'image.py',
        '        self._settle_dock_contact_at_end(phase)\n        self._had_cleaning_phase = False\n',
        '        self._had_cleaning_phase = False\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X172', 'a resumed mission MissionFlow never opened stays open on the map (review of 4.9-1, B1)',
        'image.py',
        '        if not getattr(self, "_resumed_outside_flow", False):\n            return\n',
        '        if True:\n            return\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X173', 'the next mission is drawn onto a mission the map still holds (review of 4.9-1, B1)',
        'image.py',
        '            if not (held and event.start_ts and held != event.start_ts):\n',
        '            if True:\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X174', 'a start MissionFlow decided before the map subscribed is lost (review of 4.9-1, S1)',
        'image.py',
        '        if isinstance(flow, MissionFlow) and flow.in_mission and not self._had_cleaning_phase:\n',
        '        if False:\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X175', 'an evacuation without a start time resets the map (review of 4.9-1, S2)',
        'image.py',
        '            event.phase == "evac" and self._ended_moments_ago()\n',
        '            False\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X176', 'a held mission closed by the next start waits for a dock position and is discarded (review of 4.9-1, F1)',
        'image.py',
        '            self._dock_contact_streak = -1\n            self._end_mission(self._last_phase or "stop")\n',
        '            self._end_mission(self._last_phase or "stop")\n',
        ('tests/test_image.py',),
    ),
    Mutation(
        'X177', 'a stop in charge without rechrgTm counts as a recharge (4.9-1, S3)',
        'callbacks.py',
        '            if mission.get("rechrgTm"):\n                ms.charge_stretch_recharging = True\n',
        '            ms.charge_stretch_recharging = True\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X178', 'the charge stretch counts a recharge the robot already gave minutes for (4.9-1, S3)',
        'callbacks.py',
        '            if ms.charge_stretch_recharging and not ms.recharge_counted_by_robot:\n',
        '            if ms.charge_stretch_recharging:\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X179', 'the room a mission ends in gets no room_completed (4.9-1, S3)',
        'callbacks.py',
        '                _complete_the_last_room(hass, entry, ms)\n',
        '                pass\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X180', 'a skipped last room is reported completed (4.9-1, S3)',
        'callbacks.py',
        '    if isinstance(skipped, list) and room in skipped:\n        return None\n',
        '',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X181', 'a last room the robot only reached is reported completed (4.9-1, S3)',
        'callbacks.py',
        'not planned or not ms.ran_in_room:\n',
        'not planned:\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X182', 'the record takes the initiator from the end message (@tankdeer, #286)',
        'callbacks.py',
        '        if ms.start_initiator:\n            # WHO STARTED IT',
        '        if False:\n            # WHO STARTED IT',
        ('tests/test_recorded_missions.py', 'tests/test_callbacks.py'),
    ),
    Mutation(
        'X183', 'the start does not remember who started the mission (@tankdeer, #286)',
        'callbacks.py',
        '        ms.start_initiator = mission.get("initiator") or None\n',
        '',
        ('tests/test_recorded_missions.py', 'tests/test_callbacks.py'),
    ),
    Mutation(
        'X184', 'the last room is reported done when the robot was stopped in it (review of S3, S1)',
        'callbacks.py',
        '        _last_room_finished = (\n            ms.finished_by_robot\n',
        '        _last_room_finished = (\n            True\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X185', 'a robot that gave its own minutes once is never timed again (review of S3, C2)',
        'callbacks.py',
        '            # it is its own question (review of S3, C2).\n            ms.recharge_counted_by_robot = False\n',
        '            # it is its own question (review of S3, C2).\n            pass\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X186', 'mission progress shows a recharge only once the robot sets off again (review of S3, C1)',
        'callbacks.py',
        '            _live_recharge_min += round(\n',
        '            _live_recharge_min += 0 * round(\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X187', 'the recharge is truncated, not rounded, to minutes (review of S3, C3)',
        'callbacks.py',
        '                ms.recharge_min_accumulator += round(\n',
        '                ms.recharge_min_accumulator += int(\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X188', 'a quick clean does not time its recharge (review of S3, C3)',
        'callbacks.py',
        '_cycle_open = mission.get("cycle") in ("clean", "quick")',
        '_cycle_open = mission.get("cycle") in ("clean",)',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X189', 'a restart in a mission opens it again as a new one (4.9-1)',
        'callbacks.py',
        '        _resume_kept_mission(\n            ms, entry,\n',
        '        (lambda *a, **k: None)(\n            ms, entry,\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X190', 'a mission is not kept while it runs (4.9-1)',
        'callbacks.py',
        '                _flow_to_keep.keep(getattr(entry.runtime_data, "mission_battery", None))\n',
        '                pass\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X191', 'the battery at the start is not carried over a restart (4.9-1)',
        'callbacks.py',
        '    entry.runtime_data.mission_battery = flow.restore(kept)\n',
        '    flow.restore(kept)\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X192', 'a recharge under way is not carried over a restart (4.9-1)',
        'mission_flow.py',
        '"recharge_counted_by_robot", "charge_stretch_started",',
        '"recharge_counted_by_robot",',
        ('tests/test_recorded_missions.py', 'tests/test_mission_flow.py'),
    ),
    Mutation(
        'X193', 'a mission that ended while Home Assistant was away is carried on (4.9-1)',
        'callbacks.py',
        '        candidate_cycle in (None, "", "none")\n        or candidate_cycle in _NON_MISSION_CYCLES\n',
        '        candidate_cycle in ()\n        or candidate_cycle in _NON_MISSION_CYCLES\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X194', 'a mission a day old is carried on (4.9-1)',
        'mission_flow.py',
        'time.time() - saved > RESUME_MAX_AGE_SEC',
        'time.time() - saved > 10 * RESUME_MAX_AGE_SEC',
        ('tests/test_mission_flow.py',),
    ),
    Mutation(
        'X195', 'the last room\'s time is not learned without an account (review of S3)',
        'callbacks.py',
        '    _remember_measured_room_time(\n        entry, room, seconds,\n',
        '    (lambda *a, **k: None)(\n        entry, room, seconds,\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X196', 'a restart finds a mission only by its first start time (review of 0800efd, S2)',
        'mission_flow.py',
        '            kept.get("mission_start_ts"), kept.get("robot_start_ts"),\n',
        '            kept.get("mission_start_ts"),\n',
        ('tests/test_recorded_missions.py', 'tests/test_mission_flow.py'),
    ),
    Mutation(
        'X197', 'when the robot got stuck is lost across a restart (review of 0800efd, S3)',
        'mission_flow.py',
        '"charge_stretch_recharging", "had_stuck_event", "stuck_at",',
        '"charge_stretch_recharging", "had_stuck_event",',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X198', 'that the robot came back after a stuck is lost across a restart (review of 0800efd, S3)',
        'mission_flow.py',
        '        cleared_at = kept.get("stuck_cleared_at") or 0.0\n',
        '        cleared_at = 0.0\n',
        ('tests/test_callbacks.py', 'tests/test_mission_flow.py'),
    ),
    Mutation(
        'X199', 'whether the robot cleaned its last room is lost across a restart (review of 0800efd, C2)',
        'mission_flow.py',
        '"finished_by_robot", "ran_in_room", "operating_mode",',
        '"finished_by_robot", "operating_mode",',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X200', 'the last room\'s time is learned after the record is written (review of 0800efd, C1)',
        'callbacks.py',
        '                _learn_the_last_room(entry, ms, mission)\n',
        '                pass\n',
        ('tests/test_recorded_missions.py',),
    ),
    Mutation(
        'X201', 'the last room\'s time is learned in the end message\'s mode (review of 0800efd, C5)',
        'callbacks.py',
        'cleaning_mode(ms.operating_mode or (mission or {}).get("operatingMode"))',
        'cleaning_mode((mission or {}).get("operatingMode"))',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        'X202', 'a robot without a dock never finishes its last room (review of 0800efd, C5)',
        'callbacks.py',
        '            phase == "stop" and _cycle_open\n',
        '            phase == "stop"\n',
        ('tests/test_callbacks.py',),
    ),
    Mutation(
        "T3", "an action on several robots refuses a device as its target (review of 1706010, F1)",
        "service_guard.py",
        "        if taken is ONE_ROBOT or taken is cv.entity_ids:\n",
        "        if taken is ONE_ROBOT:\n",
        ("tests/test_service_guard.py",),
    ),
    Mutation(
        "T4", "a schedule action counts the robot's other switches (review of 1706010, F5)",
        "service_guard.py",
        "        and (translation_key is None or entry.translation_key == translation_key)\n",
        "",
        ("tests/test_service_guard.py",),
    ),
    Mutation(
        "E3", "a Prime main brush reset is announced as main_brush (review of 1706010, F2)",
        "maintenance_model.py",
        "            self.hass, self.config_entry, _CLASSIC_RESET.get(item.part, item.part),\n",
        "            self.hass, self.config_entry, item.part,\n",
        ("tests/test_maintenance_store.py",),
    ),
    Mutation(
        "A3", "reset_brush with two Prime brushes resets only the store (review of 1706010, F4)",
        "services.py",
        "            if len(same) > 1:\n",
        "            if False:\n",
        ("tests/test_services.py",),
    ),
    Mutation(
        "P9", "a part missing from one answer loses its done button (review of 1706010, F3)",
        "button_prime.py",
        "        if not new:\n            return\n",
        "",
        ("tests/test_button_prime.py",),
    ),
    Mutation(
        "Z1", "a new zone room on Prime is not written to the zone select (review 4.8, C5)",
        "select_prime.py",
        "        if self._segments != before or zone_rooms != self._written_zone_rooms:\n",
        "        if self._segments != before:\n",
        ("tests/test_select_prime.py",),
    ),
    Mutation(
        "R11", "Repeat last mission sends an old record's zones as rooms (review 4.8, C6)",
        "button_prime.py",
        "        if not map_id:\n",
        "        if False:\n",
        ("tests/test_button_prime.py",),
    ),
    Mutation(
        "P8", "a done button for a part the dock cannot have (review 4.8, C8)",
        "button_prime.py",
        "        live = [pid for pid in sorted(parts) if str(pid) not in absent]\n",
        "        live = sorted(parts)\n",
        ("tests/test_button_prime.py",),
    ),
    Mutation(
        "A2", "a reset action fails for an entry the maintenance list does not show (review 4.8, C2)",
        "services.py",
        "        if item is not None:\n            await tracker.async_done",
        "        if True:\n            await tracker.async_done",
        ("tests/test_services.py",),
    ),
    Mutation(
        "E2", "a reset in the iRobot cloud fires no Logbook event (review 4.8, C7)",
        "maintenance_model.py",
        "        _fire_maintenance_reset_event(\n            self.hass, self.config_entry, _CLASSIC_RESET.get(item.part, item.part),\n            reset_hours(self._data),\n        )\n        coordinator",
        "        coordinator",
        ("tests/test_maintenance_store.py",),
    ),
    Mutation(
        "S3", "dating undated stucks saves the grid before the rest of it is loaded (review 4.8, C1)",
        "grid_store.py",
        "                date_undated = not isinstance(stored_day, int)\n",
        "                if not isinstance(stored_day, int):\n"
        "                    await self.async_save(hass, entry_id)\n",
        ("tests/test_grid_store.py",),
    ),
    Mutation(
        "K2", "a snoozed check entry stays in the list and the warning (card 3.3)",
        "maintenance_model.py",
        "        snoozed_until=snoozed,\n    ))\n    return out\n",
        "    ))\n    return out\n",
        ("tests/test_maintenance_store.py",),
    ),
    Mutation(
        "N5", "a new Prime setup gets the prime_ id of an entity Classic has too (4.8-5)",
        "const.py",
        '    return key.removeprefix("prime_") if key in NEUTRAL_PRIME_KEYS else key\n',
        "    return key\n",
        ("tests/test_entity.py",),
    ),
    Mutation(
        "P7", "a Prime robot gets no cloud-history analytics from its mission store (4.8-7)",
        "sensor_prime_analytics.py",
        "    return [raw_record(r) for r in reversed(store.query(days))]\n",
        "    return []\n",
        ("tests/test_sensor_prime_analytics.py",),
    ),
    Mutation(
        "R10", "Repeat last mission on Prime cleans a zone as the room of its number (4.8-10)",
        "button_prime.py",
        "(f\"zid_{rid}\" if rid in zones else rid)",
        "rid",
        ("tests/test_button_prime.py",),
    ),
    Mutation(
        "U3", "the Prime error sensor is diagnostic while Classic's is not (4.8-3)",
        "sensor_prime.py",
        "    # 4.8-3: no category, like the Classic error sensor.\n",
        "    _attr_entity_category = EntityCategory.DIAGNOSTIC\n",
        ("tests/test_sensor_prime.py",),
    ),
)


def applies(mutation: Mutation, root: Path = ROOT) -> int:
    """How often the mutation's piece of source occurs: it must be once."""
    return (root / PACKAGE / mutation.module).read_text(encoding="utf-8").count(mutation.old)


def _copy(dest: Path) -> Path:
    def _skip(_dir: str, names: list[str]) -> set[str]:
        return {n for n in names if n in {".git", "__pycache__", ".pytest_cache", ".mypy_cache",
                                          ".ruff_cache", "htmlcov", "node_modules"}}
    target = dest / "repo"
    shutil.copytree(ROOT, target, ignore=_skip)
    return target


def run(selected: list[str], python: str) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="roomba_plus_mutation_") as tmp:
        repo = _copy(Path(tmp))
        for mutation in MUTATIONS:
            if selected and mutation.key not in selected:
                continue
            path = repo / PACKAGE / mutation.module
            source = path.read_text(encoding="utf-8")
            count = source.count(mutation.old)
            if count != 1:
                results.append({"key": mutation.key, "status": f"does not apply ({count}x)"})
                print(f"{mutation.key}  DOES NOT APPLY ({count}x)  {mutation.why}", flush=True)
                continue
            path.write_text(source.replace(mutation.old, mutation.new), encoding="utf-8")
            started = time.time()
            try:
                done = subprocess.run(
                    [python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                     "--no-header", *mutation.tests],
                    cwd=repo, capture_output=True, text=True, timeout=900,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                )
            finally:
                path.write_text(source, encoding="utf-8")
            killed = done.returncode != 0
            first = next((line for line in done.stdout.splitlines() if line.startswith("FAILED")), "")
            results.append({"key": mutation.key, "status": "killed" if killed else "SURVIVED",
                            "first_failure": first, "seconds": round(time.time() - started, 1)})
            print(f"{mutation.key}  {'killed  ' if killed else 'SURVIVED'}  {mutation.why}"
                  + (f"\n      {first}" if first else ""), flush=True)
    return results


def main(argv: list[str]) -> int:
    python = os.environ.get("PYTHON", sys.executable)
    results = run([a for a in argv if not a.startswith("-")], python)
    bad = [r for r in results if r["status"] != "killed"]
    print(f"\n{len(results) - len(bad)} of {len(results)} killed.")
    if bad:
        print("A survivor means no test notices that defect: add the test that would.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
