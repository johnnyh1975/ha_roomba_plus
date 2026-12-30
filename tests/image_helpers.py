"""Helpers shared by the image tests (tests/test_image.py and
tests/test_image_prime.py)."""


from __future__ import annotations


from tests.config_entries import make_entry
from unittest.mock import MagicMock
from unittest.mock import AsyncMock
from custom_components.roomba_plus.models import MapCapability


def _drive(coro):
    """Run a coroutine that never really suspends (its awaits are mocks)."""
    for _ in range(1000):
        try:
            coro.send(None)
        except StopIteration as stop:
            return stop.value
    raise AssertionError("the coroutine kept suspending")


def _wire_async_recompute(seg):
    """The off-loop recompute (4.5.0) answers as the mock's maybe_recompute."""
    if isinstance(seg, MagicMock) and "async_maybe_recompute" not in vars(seg) \
            and "async_maybe_recompute" not in seg._mock_children:
        seg.async_maybe_recompute = AsyncMock(
            side_effect=lambda _hass, cells, **kw: seg.maybe_recompute(cells, **kw)
        )


def _entry(drive=True, **runtime):
    """`drive`: run the room segmentation the mission end schedules (4.5.0),
    as the event loop would; other scheduled coroutines are closed."""
    entry = make_entry()
    entry.options = {}
    scheduled = []

    def _task(_hass, coro, *a, **k):
        name = getattr(coro, "__qualname__", repr(coro))
        scheduled.append(name)
        if drive and name.endswith("_async_segment_rooms_after_mission"):
            _drive(coro)
        elif hasattr(coro, "close"):
            coro.close()

    entry.async_create_task = _task
    _wire_async_recompute(runtime.get("room_seg_store"))
    for k in ("geometry_store", "grid_store", "outline_store", "room_seg_store",
              "freeze_snapshot_store", "mission_store"):
        setattr(entry.runtime_data, k, runtime.get(k))
    return entry, scheduled


def _renderer(has_data=True):
    r = MagicMock(has_data=has_data, _fit_scale=10.0, _breaks=[])
    r.render.return_value = b"base"
    r._mm_to_px.return_value = (1, 1)
    r._mm_to_px_fit.return_value = (1, 1)
    r.render_keepout_zones.return_value = b"keepout"
    r.render_observed_zones.return_value = b"observed"
    r.render_room_outline.return_value = b"outline"
    return r


def _real_entry(hass, **runtime):
    entry, _s = _entry(**runtime)
    entry.entry_id = "e1"
    d = entry.runtime_data
    d.cloud_coordinator = None
    d.umf_aligner = None
    d.room_seg_store = None
    d.prime_positions = []
    d.prime_trail_started_at = None
    d.map_capability = MapCapability.EPHEMERAL
    return entry


