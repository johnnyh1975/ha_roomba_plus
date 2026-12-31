"""Lifts an entry of an older version, one step after the other. A published step stays.

Why: docs/development/migrations.md
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_FLOOR, DOMAIN
from .models import RoombaConfigEntry
from .robot_log import robot_logger

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> bool:
    """Lift the entry to the current version. Never raises for one a step fits.

    Why: docs/development/migrations.md#every-version-finds-a-step
    """
    current = config_entry.version
    _LOGGER.info(
        "Roomba+: migrating config entry %s from version %d",
        config_entry.entry_id, current,
    )

    if current == 1:
        # 1 to 2: missions of the cloud are stored whole.
        new_options = dict(config_entry.options)
        new_options.setdefault("cloud_raw_records_version", 1)
        hass.config_entries.async_update_entry(
            config_entry,
            options=new_options,
            version=2,
        )
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 2 (raw cloud records enabled)",
            config_entry.entry_id,
        )
        current = 2

    if current == 2:
        # 2 to 3: two new fields in the maintenance store.
        from homeassistant.helpers.storage import Store as _Store
        _store: _Store[dict[str, Any]] = _Store(
            hass, 1,
            f"roomba_plus_maintenance_{config_entry.entry_id}"
        )
        _data = await _store.async_load() or {}
        _data.setdefault("baseline_estcap", None)
        _data.setdefault("consecutive_skips", 0)
        await _store.async_save(_data)
        hass.config_entries.async_update_entry(
            config_entry,
            version=3,
        )
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 3 "
            "(baseline_estcap + consecutive_skips added to MaintenanceStore)",
            config_entry.entry_id,
        )
        current = 3

    # Not `== 3`: 4 to 9 have to get here as well.
    # Why: docs/development/migrations.md#every-version-finds-a-step
    if 3 <= current < 10:
        _LOGGER.info(
            "Roomba+ migration: entry %s is at version %s, from a release "
            "series whose entity_id fixes applied to a single installation. "
            "Skipping to version 10; all later migrations still run.",
            config_entry.entry_id, current,
        )
        current = 10

    # A branch of its own: not every entry came from the jump.
    if current == 10:
        # 10 to 11: `_lifetime_area` and `_lifetime_time` are `_recent_..._30d`, since they cover some 30
        # missions only.
        from homeassistant.helpers import entity_registry as er

        entity_reg = er.async_get(hass)
        renamed = 0

        for entry in list(entity_reg.entities.values()):
            if entry.platform != DOMAIN:
                continue
            if entry.entity_id.endswith("_lifetime_area"):
                new_eid = entry.entity_id[:-len("_lifetime_area")] + "_recent_area_30d"
                if entity_reg.async_get(new_eid) is None:
                    entity_reg.async_update_entity(entry.entity_id, new_entity_id=new_eid)
                    renamed += 1
                    _LOGGER.debug("Roomba+: renamed %s → %s", entry.entity_id, new_eid)
                else:
                    entity_reg.async_remove(entry.entity_id)
                    renamed += 1
                    _LOGGER.debug("Roomba+: removed duplicate %s", entry.entity_id)
            elif entry.entity_id.endswith("_lifetime_time"):
                new_eid = entry.entity_id[:-len("_lifetime_time")] + "_recent_time_30d"
                if entity_reg.async_get(new_eid) is None:
                    entity_reg.async_update_entity(entry.entity_id, new_entity_id=new_eid)
                    renamed += 1
                    _LOGGER.debug("Roomba+: renamed %s → %s", entry.entity_id, new_eid)
                else:
                    entity_reg.async_remove(entry.entity_id)
                    renamed += 1
                    _LOGGER.debug("Roomba+: removed duplicate %s", entry.entity_id)

        hass.config_entries.async_update_entry(config_entry, version=11)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 11 (%d entity_ids renamed/removed)",
            config_entry.entry_id, renamed,
        )
        current = 11

    if current == 11:
        # 11 to 12: the floor, empty; and the English ids of the two sensors from the step before.
        # Why: docs/development/migrations.md#entity-ids-do-not-depend-on-the-language
        from homeassistant.helpers import entity_registry as er

        entity_reg = er.async_get(hass)
        slug_renamed = 0

        # End of the unique id: end of the entity id.
        _UID_SUFFIX_TO_EID_SUFFIX: dict[str, str] = {
            "_cloud_recent_area_30d": "_recent_area_30d",
            "_cloud_recent_time_30d": "_recent_time_30d",
        }

        blid_entities: dict[str, list[Any]] = {}
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            for uid_suffix in _UID_SUFFIX_TO_EID_SUFFIX:
                if uid.endswith(uid_suffix):
                    blid_key = uid[: -len(uid_suffix)]
                    blid_entities.setdefault(blid_key, []).append(entry_er)
                    break
            else:
                for uid_suffix in _UID_SUFFIX_TO_EID_SUFFIX:
                    pass  # just to have blid_entities populated with all entities below
                pass

        # All entities by the robot in their unique id.
        all_by_blid: dict[str, list[Any]] = {}
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            if "_cloud_" in uid:
                blid_key = uid.split("_cloud_")[0]
            else:
                continue
            all_by_blid.setdefault(blid_key, []).append(entry_er)

        for blid_key, wrong_entries in blid_entities.items():
            siblings = all_by_blid.get(blid_key, [])

            for wrong_entry in wrong_entries:
                uid = wrong_entry.unique_id or ""
                uid_suffix = next(s for s in _UID_SUFFIX_TO_EID_SUFFIX if uid.endswith(s))
                correct_eid_suffix = _UID_SUFFIX_TO_EID_SUFFIX[uid_suffix]

                if wrong_entry.entity_id.endswith(correct_eid_suffix):
                    continue  # already correct

                # The start of the id, from another entity of the robot.
                device_prefix: str | None = None
                for sibling in siblings:
                    s_uid = sibling.unique_id or ""
                    if "_cloud_" not in s_uid:
                        continue
                    cloud_key = s_uid.split("_cloud_", 1)[1]  # e.g. "lifetime_missions"
                    if sibling.entity_id.endswith("_" + cloud_key):
                        device_prefix = sibling.entity_id[: -(len(cloud_key) + 1)]
                        break

                if device_prefix is None:
                    for any_entry in entity_reg.entities.values():
                        if (any_entry.platform != DOMAIN
                                or not (any_entry.unique_id or "").startswith(blid_key + "_cloud_")):
                            continue
                        cloud_key = (any_entry.unique_id or "").split("_cloud_", 1)[1]
                        if any_entry.entity_id.endswith("_" + cloud_key):
                            device_prefix = any_entry.entity_id[: -(len(cloud_key) + 1)]
                            break

                if device_prefix is None:
                    robot_logger(_LOGGER, config_entry).warning(
                        "Roomba+: could not compute correct entity_id for %s "
                        "(unique_id=%s) — skipping slug fix",
                        wrong_entry.entity_id, uid,
                    )
                    continue

                correct_eid = f"{device_prefix}{correct_eid_suffix}"

                if entity_reg.async_get(correct_eid) is None:
                    entity_reg.async_update_entity(
                        wrong_entry.entity_id, new_entity_id=correct_eid
                    )
                    slug_renamed += 1
                    _LOGGER.info(
                        "Roomba+: renamed language-slug entity %s → %s",
                        wrong_entry.entity_id, correct_eid,
                    )
                else:
                    entity_reg.async_remove(wrong_entry.entity_id)
                    slug_renamed += 1
                    _LOGGER.info(
                        "Roomba+: removed duplicate language-slug entity %s",
                        wrong_entry.entity_id,
                    )

        new_options = dict(config_entry.options)
        new_options.setdefault(CONF_FLOOR, "")
        hass.config_entries.async_update_entry(
            config_entry,
            options=new_options,
            version=12,
        )
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 12 "
            "(floor_label added, %d language-slug entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed,
        )
        current = 12

    if current == 12:
        # 12 to 13: English ids for pictures, buttons and a select. The map is always renamed: its unique
        # id ends in `_map`, its entity id in `_cleaning_map`.
        # Why: docs/development/migrations.md#entity-ids-do-not-depend-on-the-language

        from homeassistant.helpers import entity_registry as er
        entity_reg = er.async_get(hass)
        slug_renamed_13 = 0

        # Longest first: `_coverage_map` before `_map`.
        _V13_RENAMES: dict[str, tuple[str, str]] = {
            "_map":                 ("_cleaning_map",        "image"),
            "_coverage_map":        ("_coverage_map",        "image"),
            "_carpet_boost_select": ("_carpet_boost_select", "select"),
            "_raw_state":           ("_raw_state",           "sensor"),
            "_reset_filter":        ("_reset_filter",        "button"),
            "_reset_brush":         ("_reset_brush",         "button"),
            "_reset_battery":       ("_reset_battery",       "button"),
            "_clean_zone":          ("_clean_zone",          "button"),
            "_repeat_mission":      ("_repeat_mission",      "button"),
            "_clean_smart_zone":    ("_clean_smart_zone",    "button"),
        }
        _V13_RENAMES_SORTED = sorted(
            _V13_RENAMES.items(), key=lambda kv: len(kv[0]), reverse=True
        )

        targets: list[tuple[Any, str, str]] = []
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            for uid_suffix, (correct_eid_suffix, _platform) in _V13_RENAMES_SORTED:
                if uid.endswith(uid_suffix) and not uid.endswith("_cloud" + uid_suffix):
                    targets.append((entry_er, uid_suffix, correct_eid_suffix))
                    break

        all_blid_entities: dict[str, list[Any]] = {}
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            for uid_suffix, _ in _V13_RENAMES_SORTED:
                if uid.endswith(uid_suffix):
                    blid_key = uid[: -len(uid_suffix)]
                    all_blid_entities.setdefault(blid_key, []).append(entry_er)
                    break

        for entry_er, uid_suffix, correct_eid_suffix in targets:
            uid = entry_er.unique_id or ""
            blid_key = uid[: -len(uid_suffix)]

            if entry_er.entity_id.endswith(correct_eid_suffix):
                continue  # already correct (English install or already migrated)

            # The start of the id, without domain, from another entity of the robot.
            device_prefix = None
            for sibling in all_blid_entities.get(blid_key, []):
                s_uid = sibling.unique_id or ""
                s_name = sibling.entity_id.split(".", 1)[-1]   # strip domain
                for s_suffix, (s_correct, _) in _V13_RENAMES_SORTED:
                    if s_uid.endswith(s_suffix) and not s_uid.endswith("_cloud" + s_suffix):
                        if s_name.endswith(s_correct):
                            device_prefix = s_name[: -len(s_correct)]
                            break
                if device_prefix is not None:
                    break

            # Else from one whose id ends as its unique id does.
            if device_prefix is None:
                for any_e in list(entity_reg.entities.values()):
                    if any_e.platform != DOMAIN:
                        continue
                    s_uid = any_e.unique_id or ""
                    if not s_uid.startswith(blid_key):
                        continue
                    tail = s_uid[len(blid_key):]   # e.g. "_lifetime_missions"
                    s_name = any_e.entity_id.split(".", 1)[-1]
                    if tail and s_name.endswith(tail):
                        device_prefix = s_name[: -len(tail)]
                        break

            if not device_prefix:
                robot_logger(_LOGGER, config_entry).warning(
                    "Roomba+: v13 migration — could not compute prefix for %s "
                    "(uid=%s) — skipping",
                    entry_er.entity_id, uid,
                )
                continue

            correct_eid = f"{entry_er.domain}.{device_prefix}{correct_eid_suffix}"

            if entity_reg.async_get(correct_eid) is None:
                entity_reg.async_update_entity(
                    entry_er.entity_id, new_entity_id=correct_eid
                )
                slug_renamed_13 += 1
                _LOGGER.info(
                    "Roomba+: v13 renamed language-slug entity %s → %s",
                    entry_er.entity_id, correct_eid,
                )
            else:
                entity_reg.async_remove(entry_er.entity_id)
                slug_renamed_13 += 1
                _LOGGER.info(
                    "Roomba+: v13 removed duplicate language-slug entity %s",
                    entry_er.entity_id,
                )

        hass.config_entries.async_update_entry(config_entry, version=13)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 13 "
            "(%d language-slug entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed_13,
        )
        current = 13

    if current == 13:
        # 13 to 14: English ids for three more sensors.
        # Why: docs/development/migrations.md#entity-ids-do-not-depend-on-the-language

        from homeassistant.helpers import entity_registry as er

        entity_reg = er.async_get(hass)
        slug_renamed_14 = 0

        _V14_RENAMES: dict[str, str] = {
            "_signal_noise":          "_signal_noise",
            "_mission_recharge_time": "_recharge_time",
            "_mission_expire_time":   "_mission_expire_time",
        }
        _V14_SORTED = sorted(_V14_RENAMES.items(), key=lambda kv: len(kv[0]), reverse=True)

        targets_14: list[tuple[Any, str, str]] = []
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            for uid_suffix, correct_eid_suffix in _V14_SORTED:
                if uid.endswith(uid_suffix):
                    targets_14.append((entry_er, uid_suffix, correct_eid_suffix))
                    break

        all_blid_entities_14: dict[str, list[Any]] = {}
        for entry_er in list(entity_reg.entities.values()):
            if entry_er.platform != DOMAIN:
                continue
            uid = entry_er.unique_id or ""
            tail = uid  # any tail we can strip to find the device prefix
            for uid_suffix, _ in _V14_SORTED:
                if uid.endswith(uid_suffix):
                    blid_key = uid[: -len(uid_suffix)]
                    all_blid_entities_14.setdefault(blid_key, []).append(entry_er)
                    break

        for entry_er, uid_suffix, correct_eid_suffix in targets_14:
            uid = entry_er.unique_id or ""
            blid_key = uid[: -len(uid_suffix)]

            if entry_er.entity_id.endswith(correct_eid_suffix):
                continue  # already has the correct English suffix

            device_prefix = None
            for sibling in all_blid_entities_14.get(blid_key, []):
                s_uid = sibling.unique_id or ""
                s_name = sibling.entity_id.split(".", 1)[-1]
                tail = s_uid[len(blid_key):]  # e.g. "_lifetime_missions"
                if tail and s_name.endswith(tail):
                    device_prefix = s_name[: -len(tail)]
                    break

            if device_prefix is None:
                for any_e in list(entity_reg.entities.values()):
                    if any_e.platform != DOMAIN:
                        continue
                    s_uid = any_e.unique_id or ""
                    if not s_uid.startswith(blid_key):
                        continue
                    tail = s_uid[len(blid_key):]
                    s_name = any_e.entity_id.split(".", 1)[-1]
                    if tail and s_name.endswith(tail):
                        device_prefix = s_name[: -len(tail)]
                        break

            if not device_prefix:
                robot_logger(_LOGGER, config_entry).warning(
                    "Roomba+: v14 migration — could not compute prefix for %s "
                    "(uid=%s) — skipping",
                    entry_er.entity_id, uid,
                )
                continue

            correct_eid = f"{entry_er.domain}.{device_prefix}{correct_eid_suffix}"

            if entity_reg.async_get(correct_eid) is None:
                entity_reg.async_update_entity(
                    entry_er.entity_id, new_entity_id=correct_eid
                )
                slug_renamed_14 += 1
                _LOGGER.info(
                    "Roomba+: v14 renamed locale-slug entity %s → %s",
                    entry_er.entity_id, correct_eid,
                )
            else:
                entity_reg.async_remove(entry_er.entity_id)
                slug_renamed_14 += 1
                _LOGGER.info(
                    "Roomba+: v14 removed duplicate locale-slug entity %s "
                    "(target %s already existed)",
                    entry_er.entity_id, correct_eid,
                )

        hass.config_entries.async_update_entry(config_entry, version=14)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 14 "
            "(%d locale-slug entity_id(s) processed — see v15 for corrected fix)",
            config_entry.entry_id, slug_renamed_14,
        )
        current = 14

    if current == 14:
        # 14 to 15: the same three, now by the name of the device. In a German installation no other entity
        # gave the start of the id away.

        from homeassistant.helpers import (
            entity_registry as er_helper,
            device_registry as dr_helper,
        )
        from homeassistant.util import slugify as _slugify

        entity_reg = er_helper.async_get(hass)
        device_reg  = dr_helper.async_get(hass)
        slug_renamed_15 = 0

        _V15_TARGETS: list[tuple[str, str]] = [
            ("_signal_noise",          "signal_noise"),
            ("_mission_recharge_time", "recharge_time"),
            ("_mission_expire_time",   "mission_expire_time"),
        ]

        # By the whole unique id: a filter by platform found nothing on some versions of Home Assistant.
        blid = config_entry.data.get("blid", "")
        if not blid:
            _LOGGER.warning(
                "Roomba+: v15 migration — blid not in config entry data, "
                "cannot locate locale-slug entities"
            )
        else:
            uid_index: dict[str, Any] = {
                e.unique_id: e
                for e in entity_reg.entities.values()
                if e.unique_id
            }
            _LOGGER.debug(
                "Roomba+: v15 migration — registry has %d entries, blid=%s…",
                len(uid_index), blid[:8],
            )

            for uid_suffix, en_slug in _V15_TARGETS:
                target_uid = f"{blid}{uid_suffix}"
                target_er = uid_index.get(target_uid)

                if target_er is None:
                    _LOGGER.debug(
                        "Roomba+: v15 — entity not in registry (uid=%s) — skip", target_uid
                    )
                    continue

                eid = target_er.entity_id
                expected_suffix = f"_{en_slug}"
                if eid.endswith(expected_suffix):
                    _LOGGER.debug(
                        "Roomba+: v15 — %s already correct — skip", eid
                    )
                    continue

                device = device_reg.async_get(target_er.device_id) if target_er.device_id else None
                if device is None:
                    robot_logger(_LOGGER, config_entry).warning(
                        "Roomba+: v15 — no device for %s (uid=%s) — skip", eid, target_uid
                    )
                    continue

                device_name = device.name_by_user or device.name or ""
                device_slug = _slugify(device_name)
                if not device_slug:
                    robot_logger(_LOGGER, config_entry).warning(
                        "Roomba+: v15 — empty device slug for %s — skip", eid
                    )
                    continue

                correct_eid = f"sensor.{device_slug}{expected_suffix}"
                existing = entity_reg.async_get(correct_eid)

                if existing is not None and existing.entity_id != eid:
                    entity_reg.async_remove(eid)
                    slug_renamed_15 += 1
                    _LOGGER.info(
                        "Roomba+: v15 removed locale-slug duplicate %s "
                        "(target %s already exists)", eid, correct_eid,
                    )
                else:
                    entity_reg.async_update_entity(eid, new_entity_id=correct_eid)
                    slug_renamed_15 += 1
                    _LOGGER.info(
                        "Roomba+: v15 renamed locale-slug %s → %s", eid, correct_eid,
                    )

        hass.config_entries.async_update_entry(config_entry, version=15)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 15 "
            "(%d locale-slug entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed_15,
        )
        current = 15

    if current == 15:
        # 15 to 16: the same for the capacity of the battery.

        from homeassistant.helpers import (
            entity_registry as er_helper_16,
            device_registry as dr_helper_16,
        )
        from homeassistant.util import slugify as _slugify_16

        entity_reg_16 = er_helper_16.async_get(hass)
        device_reg_16  = dr_helper_16.async_get(hass)
        slug_renamed_16 = 0

        _V16_TARGETS: list[tuple[str, str]] = [
            ("_signal_noise",           "signal_noise"),
            ("_mission_recharge_time",  "recharge_time"),
            ("_mission_expire_time",    "mission_expire_time"),
            ("_battery_capacity_retention", "battery_capacity_retention"),
        ]

        blid_16 = config_entry.data.get("blid", "")
        if not blid_16:
            _LOGGER.warning(
                "Roomba+: v16 migration — blid not in config entry data"
            )
        else:
            uid_index_16: dict[str, Any] = {
                e.unique_id: e
                for e in entity_reg_16.entities.values()
                if e.unique_id
            }
            _LOGGER.debug(
                "Roomba+: v16 migration — registry %d entries, blid=%s…",
                len(uid_index_16), blid_16[:8],
            )

            for uid_suffix, en_slug in _V16_TARGETS:
                target_uid = f"{blid_16}{uid_suffix}"
                target_er = uid_index_16.get(target_uid)

                if target_er is None:
                    _LOGGER.debug(
                        "Roomba+: v16 — uid=%s not in registry — skip", target_uid
                    )
                    continue

                eid = target_er.entity_id
                expected_suffix = f"_{en_slug}"
                if eid.endswith(expected_suffix):
                    _LOGGER.debug("Roomba+: v16 — %s already correct — skip", eid)
                    continue

                device = device_reg_16.async_get(target_er.device_id) if target_er.device_id else None
                if device is None:
                    robot_logger(_LOGGER, config_entry).warning("Roomba+: v16 — no device for %s — skip", eid)
                    continue

                device_name = device.name_by_user or device.name or ""
                device_slug = _slugify_16(device_name)
                if not device_slug:
                    robot_logger(_LOGGER, config_entry).warning("Roomba+: v16 — empty device slug for %s — skip", eid)
                    continue

                correct_eid = f"sensor.{device_slug}{expected_suffix}"
                existing = entity_reg_16.async_get(correct_eid)

                if existing is not None and existing.entity_id != eid:
                    entity_reg_16.async_remove(eid)
                    slug_renamed_16 += 1
                    _LOGGER.info(
                        "Roomba+: v16 removed duplicate %s (target %s exists)",
                        eid, correct_eid,
                    )
                else:
                    entity_reg_16.async_update_entity(eid, new_entity_id=correct_eid)
                    slug_renamed_16 += 1
                    _LOGGER.info(
                        "Roomba+: v16 renamed %s → %s", eid, correct_eid,
                    )

        hass.config_entries.async_update_entry(config_entry, version=16)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 16 "
            "(%d locale-slug entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed_16,
        )
        current = 16

    if current == 16:
        # 16 to 17: entities whose unique id is of an older form too. Found by the German end of the entity
        # id; the unique id is corrected as well, or they would come a second time.

        from homeassistant.helpers import (
            entity_registry as er_helper_17,
            device_registry as dr_helper_17,
        )
        from homeassistant.util import slugify as _slugify_17

        entity_reg_17 = er_helper_17.async_get(hass)
        device_reg_17  = dr_helper_17.async_get(hass)
        blid_17 = config_entry.data.get("blid", "")
        slug_renamed_17 = 0

        # The German names of that time.
        _V17_DE_EN: dict[str, tuple[str, str]] = {
            "_wartung_akkukapazitat":                  ("battery_capacity_retention", "sensor"),
            "_wartung_ladezyklen":                     ("battery_cycles",              "sensor"),
            "_wartung_akku_zuletzt_gewechselt":        ("battery_last_replaced",       "sensor"),
            "_wartung_bursten_tage_bis_fallig":        ("brush_days_until_due",        "sensor"),
            "_wartung_bursten_zuletzt_gewechselt":     ("brush_last_replaced",         "sensor"),
            "_wartung_bursten":                        ("brush_remaining_hours",       "sensor"),
            "_wartung_bursten_verschleissrate":        ("brush_wear_rate",             "sensor"),
            "_wartung_gesch_akkuende":                 ("estimated_battery_eol",       "sensor"),
            "_wartung_filter_tage_bis_fallig":         ("filter_days_until_due",       "sensor"),
            "_wartung_filter_zuletzt_gewechselt":      ("filter_last_replaced",        "sensor"),
            "_wartung_filter":                         ("filter_remaining_hours",      "sensor"),
            "_wartung_filter_verschleissrate":         ("filter_wear_rate",            "sensor"),
            "_ladezeit":                               ("mission_recharge_time",       "sensor"),
            "_missionsablauf":                         ("mission_expire_time",         "sensor"),
            "_signalrauschen":                         ("signal_noise",                "sensor"),
            "_mission_aktiv":                          ("mission_active",              "binary_sensor"),
        }

        # Longest first: `_wartung_bursten` starts another one.
        _V17_SORTED = sorted(_V17_DE_EN.items(), key=lambda kv: len(kv[0]), reverse=True)

        for entry_er in list(entity_reg_17.entities.values()):
            if entry_er.config_entry_id != config_entry.entry_id:
                continue

            eid = entry_er.entity_id

            for de_suffix, (en_key, domain) in _V17_SORTED:
                if not eid.endswith(de_suffix):
                    continue

                device = device_reg_17.async_get(entry_er.device_id) if entry_er.device_id else None
                if device is None:
                    robot_logger(_LOGGER, config_entry).warning(
                        "Roomba+: v17 — no device for %s — skip", eid
                    )
                    break

                device_name = device.name_by_user or device.name or ""
                device_slug = _slugify_17(device_name)
                if not device_slug:
                    robot_logger(_LOGGER, config_entry).warning(
                        "Roomba+: v17 — empty device slug for %s — skip", eid
                    )
                    break

                correct_eid = f"{domain}.{device_slug}_{en_key}"
                correct_uid = f"{blid_17}_{en_key}" if blid_17 else None

                existing = entity_reg_17.async_get(correct_eid)
                if existing is not None and existing.entity_id != eid:
                    entity_reg_17.async_remove(eid)
                    slug_renamed_17 += 1
                    _LOGGER.info(
                        "Roomba+: v17 removed stale locale-slug %s "
                        "(target %s already exists)", eid, correct_eid,
                    )
                else:
                    kwargs: dict[str, Any] = {"new_entity_id": correct_eid}
                    if correct_uid and entry_er.unique_id != correct_uid:
                        kwargs["new_unique_id"] = correct_uid
                    entity_reg_17.async_update_entity(eid, **kwargs)
                    slug_renamed_17 += 1
                    _LOGGER.info(
                        "Roomba+: v17 renamed locale-slug %s → %s (uid→%s)",
                        eid, correct_eid, correct_uid,
                    )
                break  # matched — move to next entity

        # Then ids that carry an older name of the device. Only where the unique id says which entity it is.

        for entry_er in list(entity_reg_17.entities.values()):
            if entry_er.config_entry_id != config_entry.entry_id:
                continue
            if not entry_er.device_id:
                continue
            if not entry_er.unique_id:
                continue
            uid = entry_er.unique_id
            if not (blid_17 and uid.startswith(f"{blid_17}_")):
                continue  # unique_id in old format — can't derive key safely

            entity_name = uid[len(blid_17) + 1:]  # e.g. "total_energy_consumed"
            domain = entry_er.entity_id.split(".", 1)[0]
            device = device_reg_17.async_get(entry_er.device_id)
            if device is None:
                continue

            device_name = device.name_by_user or device.name or ""
            device_slug = _slugify_17(device_name)
            if not device_slug:
                continue

            expected_eid = f"{domain}.{device_slug}_{entity_name}"
            if entry_er.entity_id == expected_eid:
                continue  # already correct

            existing = entity_reg_17.async_get(expected_eid)
            if existing is not None and existing.entity_id != entry_er.entity_id:
                _LOGGER.debug(
                    "Roomba+: v17 ph2 — target %s already exists, skipping %s",
                    expected_eid, entry_er.entity_id,
                )
                continue

            entity_reg_17.async_update_entity(
                entry_er.entity_id, new_entity_id=expected_eid
            )
            slug_renamed_17 += 1
            _LOGGER.info(
                "Roomba+: v17 renamed old-device-prefix %s → %s",
                entry_er.entity_id, expected_eid,
            )

        hass.config_entries.async_update_entry(config_entry, version=17)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 17 "
            "(%d locale-slug entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed_17,
        )
        current = 17

    if current == 17:
        # 17 to 18: what the step before missed. German endings, then an older name in front of the
        # device's, found in the entity id itself.

        from homeassistant.helpers import (
            entity_registry as er_helper_18,
            device_registry as dr_helper_18,
        )
        from homeassistant.util import slugify as _slugify_18

        entity_reg_18 = er_helper_18.async_get(hass)
        device_reg_18  = dr_helper_18.async_get(hass)
        slug_renamed_18 = 0

        _V18_DE_EN: dict[str, tuple[str, str]] = {
            "_wartung_akkukapazitat":               ("battery_capacity_retention", "sensor"),
            "_wartung_ladezyklen":                  ("battery_cycles",             "sensor"),
            "_wartung_akku_zuletzt_gewechselt":     ("battery_last_replaced",      "sensor"),
            "_wartung_bursten_tage_bis_fallig":     ("brush_days_until_due",       "sensor"),
            "_wartung_bursten_zuletzt_gewechselt":  ("brush_last_replaced",        "sensor"),
            "_wartung_bursten":                     ("brush_remaining_hours",      "sensor"),
            "_wartung_bursten_verschleissrate":     ("brush_wear_rate",            "sensor"),
            "_wartung_gesch_akkuende":              ("estimated_battery_eol",      "sensor"),
            "_wartung_filter_tage_bis_fallig":      ("filter_days_until_due",      "sensor"),
            "_wartung_filter_zuletzt_gewechselt":   ("filter_last_replaced",       "sensor"),
            "_wartung_filter":                      ("filter_remaining_hours",     "sensor"),
            "_wartung_filter_verschleissrate":      ("filter_wear_rate",           "sensor"),
            "_ladezeit":                            ("mission_recharge_time",      "sensor"),
            "_missionsablauf":                      ("mission_expire_time",        "sensor"),
            "_signalrauschen":                      ("signal_noise",               "sensor"),
            "_mission_aktiv":                       ("mission_active",             "binary_sensor"),
        }
        _V18_DE_SORTED = sorted(_V18_DE_EN.items(), key=lambda kv: len(kv[0]), reverse=True)

        def _v18_rename_or_remove(old_eid: str, correct_eid: str) -> bool:
            """Rename, or remove the old one where the new id is taken. True when something was done.

            Renamed and not made anew, which would lose the history.
            Why: docs/development/migrations.md#entity-ids-do-not-depend-on-the-language
            """
            if old_eid == correct_eid:
                return False
            existing = entity_reg_18.async_get(correct_eid)
            if existing is not None:
                entity_reg_18.async_remove(old_eid)
                _LOGGER.info(
                    "Roomba+: v18 removed stale %s (target %s already exists)",
                    old_eid, correct_eid,
                )
            else:
                entity_reg_18.async_update_entity(old_eid, new_entity_id=correct_eid)
                _LOGGER.info("Roomba+: v18 renamed %s → %s", old_eid, correct_eid)
            return True

        for entry_er in list(entity_reg_18.entities.values()):
            if entry_er.config_entry_id != config_entry.entry_id:
                continue

            eid = entry_er.entity_id
            domain, _, eid_body = eid.partition(".")

            device = device_reg_18.async_get(entry_er.device_id) if entry_er.device_id else None
            if device is None:
                continue
            device_name = device.name_by_user or device.name or ""
            device_slug = _slugify_18(device_name)
            if not device_slug:
                continue

            if eid_body.startswith(f"{device_slug}_"):
                continue

            handled = False
            for de_suffix, (en_key, en_domain) in _V18_DE_SORTED:
                if eid.endswith(de_suffix):
                    correct_eid = f"{en_domain}.{device_slug}_{en_key}"
                    if _v18_rename_or_remove(eid, correct_eid):
                        slug_renamed_18 += 1
                    handled = True
                    break

            if handled:
                continue

            marker = f"{device_slug}_"
            idx = eid_body.find(marker)
            if idx < 0:
                continue  # device_slug not found in entity_id body — can't determine name

            entity_name = eid_body[idx + len(marker):]
            if not entity_name:
                continue

            correct_eid = f"{domain}.{device_slug}_{entity_name}"
            if _v18_rename_or_remove(eid, correct_eid):
                slug_renamed_18 += 1

        hass.config_entries.async_update_entry(config_entry, version=18)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 18 "
            "(%d entity_id(s) fixed)",
            config_entry.entry_id, slug_renamed_18,
        )
        current = 18

    if current == 18:
        # 18 to 19: entities without unique id go, and what still has a German ending. They come back with
        # the right id. A step of its own: Home Assistant gives a deleted id back until it restarts.

        from homeassistant.helpers import entity_registry as er_helper_19

        entity_reg_19 = er_helper_19.async_get(hass)
        removed_19 = 0

        _V19_DE_SUFFIXES = tuple(
            "_" + k for k in [
                "wartung_akkukapazitat", "wartung_ladezyklen",
                "wartung_akku_zuletzt_gewechselt", "wartung_bursten",
                "wartung_bursten_tage_bis_fallig",
                "wartung_bursten_zuletzt_gewechselt",
                "wartung_bursten_verschleissrate", "wartung_gesch_akkuende",
                "wartung_filter", "wartung_filter_tage_bis_fallig",
                "wartung_filter_zuletzt_gewechselt",
                "wartung_filter_verschleissrate",
                "ladezeit", "missionsablauf", "signalrauschen",
            ]
        )

        for entry_er in list(entity_reg_19.entities.values()):
            if entry_er.config_entry_id != config_entry.entry_id:
                continue

            remove = False

            if entry_er.unique_id is None:
                remove = True

            elif entry_er.entity_id.endswith(_V19_DE_SUFFIXES):
                remove = True

            if remove:
                entity_reg_19.async_remove(entry_er.entity_id)
                removed_19 += 1
                _LOGGER.info(
                    "Roomba+: v19 removed orphaned/stale entity %s (uid=%s)",
                    entry_er.entity_id, entry_er.unique_id,
                )

        hass.config_entries.async_update_entry(config_entry, version=19)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 19 "
            "(%d orphaned entity_id(s) removed)",
            config_entry.entry_id, removed_19,
        )
        current = 19

    if current == 19:
        # 19 to 20: nothing. Its first version renamed right ids to wrong ones; the next step repairs that.
        hass.config_entries.async_update_entry(config_entry, version=20)
        _LOGGER.info("Roomba+: migrated entry %s to version 20 (no-op)",
                     config_entry.entry_id)
        current = 20

    if current == 20:
        # 20 to 21: ids an earlier step or start spoiled. By their ending, which can only go one way.

        from homeassistant.helpers import entity_registry as er_helper_21

        entity_reg_21 = er_helper_21.async_get(hass)
        renamed_21 = 0

        # Wrong: right. Longest first.
        _FIXES_21 = sorted({
            "_cloud_recent_recharge_fraction": "_recent_recharge_fraction",
            "_cloud_recent_completion_rate":   "_recent_completion_rate",
            "_cloud_recent_cleaning_speed":    "_recent_cleaning_speed",
            "_cloud_cleaning_speed_trend":     "_cleaning_speed_trend",
            "_cloud_recent_coverage_pct":      "_recent_coverage_pct",
            "_cloud_recent_dirt_density":      "_recent_dirt_density",
            "_cloud_recent_dirt_events":       "_recent_dirt_events",
            "_cloud_recent_error_code":        "_recent_error_code",
            "_cloud_recent_error_time":        "_recent_error_time",
            "_cloud_recent_recharges":         "_recent_recharges",
            "_cloud_lifetime_missions":        "_lifetime_missions",
            "_cloud_recent_area_30d":          "_recent_area_30d",
            "_cloud_recent_time_30d":          "_recent_time_30d",
            "_cloud_recent_wifi_floor":        "_recent_wifi_floor",
            "_cloud_recent_wifi_stability":    "_recent_wifi_stability",
        }.items(), key=lambda kv: len(kv[0]), reverse=True)

        for entry_er in list(entity_reg_21.entities.values()):
            if entry_er.config_entry_id != config_entry.entry_id:
                continue
            eid = entry_er.entity_id
            domain = eid.split(".", 1)[0]
            # None and not "": Home Assistant refuses an empty id, and the migration would end here.
            fixed_eid_21: str | None = None

            for wrong, correct in _FIXES_21:
                if eid.endswith(wrong):
                    fixed_eid_21 = eid[: -len(wrong)] + correct
                    break

            if fixed_eid_21 is None and domain == "sensor" and eid.endswith("_battery"):
                fixed_eid_21 = eid + "_level"

            if fixed_eid_21 is None and domain == "image":
                if (eid.endswith("_map")
                        and not eid.endswith("_cleaning_map")
                        and not eid.endswith("_coverage_map")):
                    fixed_eid_21 = eid[:-4] + "_cleaning_map"

            if fixed_eid_21 is None or fixed_eid_21 == eid:
                continue

            existing = entity_reg_21.async_get(fixed_eid_21)
            if existing is not None and existing.entity_id != eid:
                entity_reg_21.async_remove(fixed_eid_21)
                _LOGGER.info("Roomba+: v21 removed zombie %s", fixed_eid_21)

            entity_reg_21.async_update_entity(eid, new_entity_id=fixed_eid_21)
            renamed_21 += 1
            _LOGGER.info("Roomba+: v21 renamed %s → %s", eid, fixed_eid_21)

        hass.config_entries.async_update_entry(config_entry, version=21)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 21 (%d entity_id(s) corrected)",
            config_entry.entry_id, renamed_21,
        )
        current = 21

    if current == 21:
        # 21 to 22: the limit for much dirt, for those who use it without having set one.
        from .dirt_threshold_manager import TRIGGER_MULTIPLIER_DEFAULT
        new_options = dict(config_entry.options)
        new_options.setdefault("demand_clean_multiplier", TRIGGER_MULTIPLIER_DEFAULT)
        hass.config_entries.async_update_entry(
            config_entry, options=new_options, version=22
        )
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 22 "
            "(demand_clean_multiplier default set)",
            config_entry.entry_id,
        )
        current = 22

    if current == 22:
        # 22 to 23: the buttons of favorites get `_fav_<id>`, not the name from the app. The card looks
        # for that.
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers import device_registry as dr
        from homeassistant.util import slugify as ha_slugify

        entity_reg = er.async_get(hass)
        device_reg = dr.async_get(hass)

        # The whole start: an id can contain `_fav_` itself.
        blid = config_entry.data.get("blid", "")
        fav_uid_prefix = f"roomba_plus_{blid}_fav_"

        renamed = 0
        if not blid:
            _LOGGER.warning(
                "Roomba+: v22→v23 migration — blid not in config entry data, "
                "skipping FavoriteButton rename pass"
            )
            fav_entries: list[Any] = []
        else:
            fav_entries = list(entity_reg.entities.values())

        for entry in fav_entries:
            if entry.platform != DOMAIN:
                continue
            uid = entry.unique_id or ""

            if not uid.startswith(fav_uid_prefix):
                continue
            fav_id = uid[len(fav_uid_prefix):]
            if not fav_id:
                continue  # empty fav_id — skip

            eid = entry.entity_id
            if "_fav_" in eid:
                continue

            device = device_reg.async_get(entry.device_id) if entry.device_id else None
            # As Home Assistant does: the user's name of the device first.
            device_name = (device.name_by_user or device.name or "") if device else ""
            if not device_name:
                robot_logger(_LOGGER, config_entry).warning(
                    "Roomba+: cannot rename FavoriteButton %s — device name unknown",
                    eid,
                )
                continue

            fav_slug = ha_slugify(fav_id)
            device_slug = ha_slugify(device_name)
            new_eid = f"button.{device_slug}_fav_{fav_slug}"

            if entity_reg.async_get(new_eid) is not None:
                robot_logger(_LOGGER, config_entry).warning(
                    "Roomba+: target entity_id %s already exists — skipping rename of %s",
                    new_eid, eid,
                )
                continue

            entity_reg.async_update_entity(eid, new_entity_id=new_eid)
            renamed += 1
            _LOGGER.debug(
                "Roomba+: FavoriteButton renamed %s → %s", eid, new_eid
            )

        hass.config_entries.async_update_entry(config_entry, version=23)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 23 "
            "(%d FavoriteButton entity_id(s) stabilised)",
            config_entry.entry_id, renamed,
        )
        current = 23

    if current == 23:
        # 23 to 24: five sensors that most robots can never fill are switched off. The user can switch them
        # on again.
        # Why: docs/development/migrations.md#a-default-is-only-for-new-entities
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers.entity_registry import RegistryEntryDisabler

        entity_reg = er.async_get(hass)

        _DISABLE_SUFFIXES = frozenset({
            "battery_age_days",
            "battery_cycle_count_bms",
            "bin_last_cleaned",
            "contact_last_cleaned",
            "wheel_last_cleaned",
        })

        blid = config_entry.data.get("blid", "")
        disabled_count = 0
        if not blid:
            _LOGGER.warning(
                "Roomba+: v23→v24 migration — blid not in config entry data, "
                "skipping sensor disable pass"
            )
        else:
            prefix = f"roomba_plus_{blid}_"
            for entry in list(entity_reg.entities.values()):
                if entry.platform != DOMAIN:
                    continue
                uid = entry.unique_id or ""
                if not uid.startswith(prefix):
                    continue
                suffix = uid[len(prefix):]
                if suffix not in _DISABLE_SUFFIXES:
                    continue
                if entry.disabled_by is not None:
                    continue  # already disabled — leave as-is
                entity_reg.async_update_entity(
                    entry.entity_id,
                    disabled_by=RegistryEntryDisabler.INTEGRATION,
                )
                disabled_count += 1
                _LOGGER.debug(
                    "Roomba+: disabled permanently-unavailable sensor %s",
                    entry.entity_id,
                )

        hass.config_entries.async_update_entry(config_entry, version=24)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 24 "
            "(%d permanently-unavailable sensor(s) disabled)",
            config_entry.entry_id, disabled_count,
        )
        current = 24

    if current == 24:
        # 24 to 25: the tracker is switched on, unless the user has switched it off.
        # Why: docs/development/migrations.md#a-default-is-only-for-new-entities
        from homeassistant.helpers import entity_registry as er
        from homeassistant.helpers.entity_registry import RegistryEntryDisabler

        entity_reg = er.async_get(hass)
        blid = config_entry.data.get("blid", "")
        reenabled_count = 0
        if not blid:
            _LOGGER.warning(
                "Roomba+: v24→v25 migration — blid not in config entry data, "
                "skipping device_tracker re-enable pass"
            )
        else:
            expected_uid = f"roomba_plus_{blid}_position"
            for entry in list(entity_reg.entities.values()):
                if entry.platform != DOMAIN:
                    continue
                if entry.domain != "device_tracker":
                    continue
                if entry.unique_id != expected_uid:
                    continue
                if entry.disabled_by != RegistryEntryDisabler.INTEGRATION:
                    continue  # not disabled, or disabled by the user — leave as-is
                entity_reg.async_update_entity(
                    entry.entity_id,
                    disabled_by=None,
                )
                reenabled_count += 1
                _LOGGER.debug(
                    "Roomba+: re-enabled current-room device_tracker %s",
                    entry.entity_id,
                )

        hass.config_entries.async_update_entry(config_entry, version=25)
        _LOGGER.info(
            "Roomba+: migrated entry %s to version 25 "
            "(%d current-room device_tracker entit(y/ies) re-enabled)",
            config_entry.entry_id, reenabled_count,
        )
        current = 25

    if current == config_entry.version:
        _LOGGER.debug(
            "Roomba+: config entry %s already at version %d — no migration needed",
            config_entry.entry_id, current,
        )

    return True
