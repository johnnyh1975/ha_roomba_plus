"""cloud_map_store.py: the account's rooms and maps kept locally (L1, 4.9.2)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers.storage import Store
from hypothesis import given, strategies as st

from custom_components.roomba_plus import cloud_map_store as cms
from tests.mission_records import cloud_missions

BLID = "0123456789ABCDEF"
WHEN = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)
DATA = {
    "pmaps": [{"pmap_id": "m1"}],
    "favorites": [{"favorite_id": "f1"}],
    "umf": {"points2d": [{"id": "1"}], "pmap_id": "m1"},
    "missions": cloud_missions([{"nMssn": 1}]),
    "parts": {"parts": []},
}


@pytest.mark.asyncio
async def test_what_was_saved_comes_back_without_the_history(hass, hass_storage):
    await cms.async_save(hass, "e1", BLID, DATA, WHEN)
    assert await cms.async_load(hass, "e1", BLID) == cms.StoredMaps(
        read_at=WHEN, pmaps=DATA["pmaps"], favorites=DATA["favorites"], umf=DATA["umf"])
    kept = hass_storage["roomba_plus_cloud_maps_e1"]["data"]
    assert set(kept) == {"version", "blid", "read_at", "pmaps", "favorites", "umf"}

    await cms.async_remove(hass, "e1")
    assert await cms.async_load(hass, "e1", BLID) is None


@pytest.mark.parametrize("change", [
    {"version": 2}, {"blid": "FEDCBA9876543210"}, {"read_at": "yesterday"},
    {"read_at": "2026-12-28T06:00:00"}, {"pmaps": []}, {"pmaps": None},
])
def test_a_payload_that_does_not_fit_is_none(change):
    good: dict[str, Any] = {"version": 1, "blid": BLID, "read_at": WHEN.isoformat(), **DATA}
    assert cms.parse(good, BLID) is not None
    assert cms.parse({**good, **change}, BLID) is None


_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3),
    max_leaves=8,
)


@given(st.fixed_dictionaries({
    "version": st.just(1), "blid": st.just(BLID),
    "read_at": st.just(WHEN.isoformat()) | _json,
    "pmaps": _json, "favorites": _json, "umf": _json,
}))
def test_a_damaged_file_gives_none_or_whole_records(raw):
    stored = cms.parse(raw, BLID)
    if stored is not None:
        assert stored.pmaps
        assert all(isinstance(r, dict) for r in stored.pmaps + stored.favorites)
        assert isinstance(stored.umf, dict)


@pytest.mark.asyncio
async def test_a_failing_disk_is_logged_and_nothing_more(hass, caplog):
    with (
        patch.object(Store, "async_load", AsyncMock(side_effect=OSError("disk"))),
        patch.object(Store, "async_save", AsyncMock(side_effect=OSError("disk"))),
        patch.object(Store, "async_remove", AsyncMock(side_effect=OSError("disk"))),
    ):
        assert await cms.async_load(hass, "e1", BLID) is None
        await cms.async_save(hass, "e1", BLID, DATA, WHEN)
        await cms.async_remove(hass, "e1")
    assert caplog.text.count("OSError: disk") == 3
