"""Dirt against outside sensors on Prime (4.8-10)."""
from __future__ import annotations

from tests.config_entries import make_entry
from unittest.mock import MagicMock

import pytest

from custom_components.roomba_plus.correlation import capture_snapshot, pair_with_record
from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
from tests.mission_records import record_of


def _entry(entity_ids):
    entry = make_entry()
    entry.options = {"correlation_entities": entity_ids}
    entry.runtime_data.robot_profile_store = RobotProfileStore()
    entry.saves = []
    entry.async_create_task = lambda _hass, coro, name=None: entry.saves.append(coro.close())
    return entry


@pytest.mark.asyncio
async def test_a_start_and_its_record_make_a_sample(hass):
    hass.states.async_set("sensor.outside_humidity", "71.5")
    hass.states.async_set("sensor.broken", "unavailable")
    entry = _entry(["sensor.outside_humidity", "sensor.broken", "sensor.missing"])
    capture_snapshot(hass, entry)
    store = entry.runtime_data.robot_profile_store
    assert store.correlation_pending["values"] == {"sensor.outside_humidity": 71.5}
    assert len(entry.saves) == 1
    import datetime

    started = datetime.datetime.now(datetime.UTC).isoformat()
    assert pair_with_record(entry, record_of({"started_at": started, "dirt": 14}))
    assert store.correlation_samples == {"sensor.outside_humidity": [[71.5, 14.0]]}


@pytest.mark.asyncio
async def test_nothing_chosen_nothing_kept(hass):
    entry = _entry([])
    capture_snapshot(hass, entry)
    assert entry.runtime_data.robot_profile_store.correlation_pending is None


def test_a_record_without_dirt_pairs_nothing():
    entry = _entry(["sensor.x"])
    assert not pair_with_record(entry, record_of({"started_at": "2026-12-01T08:00:00+00:00"}))
    assert not pair_with_record(entry, record_of({"started_at": "2026-12-01T08:00:00+00:00", "dirt": True}))


@pytest.mark.asyncio
async def test_no_number_among_the_sensors_keeps_nothing(hass):
    hass.states.async_set("sensor.text", "dry")
    entry = _entry(["sensor.text"])
    capture_snapshot(hass, entry)
    assert entry.runtime_data.robot_profile_store.correlation_pending is None
    assert entry.saves == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_the_snapshot_is_saved_and_a_failed_save_is_no_error(hass, fails):
    from unittest.mock import AsyncMock

    from custom_components.roomba_plus.correlation import _async_save

    store = MagicMock(async_save=AsyncMock(side_effect=OSError if fails else None))
    entry = make_entry(entry_id="e1")
    await _async_save(hass, entry, store)
    store.async_save.assert_awaited_once_with(hass, "e1")
