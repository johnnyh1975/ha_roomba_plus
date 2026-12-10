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
        "            len(room_ids), suction_level, modes, prime_suction_pick_level(self._config_entry),\n",
        "            len(room_ids), suction_level, modes, None,\n",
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
        "X18", "a calendar edit of a Prime schedule takes a lock of its own (4.8.2)",
        "prime_schedule_services.py",
        "    async with _container_lock(config_entry.entry_id, container_id):\n        # RE-READ INSIDE THE LOCK. update_schedules() replaces the whole\n",
        "    async with _container_lock(config_entry, container_id):\n        # RE-READ INSIDE THE LOCK. update_schedules() replaces the whole\n",
        ("tests/test_prime_schedule_services.py",),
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
        '                or (mine is not None and id(schedule) not in mine)\n',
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
        'presence_manager.py',
        '    if len(assets) > 1:\n',
        '    if False:\n',
        ('tests/test_presence_manager.py',),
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
        'X210', 'a robot reporting its position every few seconds loses its straight lanes (#290)',
        'room_layout.py',
        'MIN_STEP_MM, MAX_STEP_MM = 40.0, 1500.0',
        'MIN_STEP_MM, MAX_STEP_MM = 40.0, 450.0',
        ('tests/test_room_layout.py',),
    ),
    Mutation(
        'X211', 'a docked robot is drawn where its odometry drifted to (#291)',
        'vacuum.py',
        '                if phase in DOCKED_PHASES:\n                    pos_x = pos_y = 0.0\n',
        '',
        ('tests/test_vacuum.py',),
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
