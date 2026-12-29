"""Tests for image_prime.py: the Prime cleaning map, the Prime rooms map
and the floor plan of each Prime map."""




from __future__ import annotations



import pytest

from tests.conftest import hass_mock, entry_mock
from unittest.mock import MagicMock
from custom_components.roomba_plus.entity import IRobotEntity
from unittest.mock import AsyncMock
from unittest.mock import patch
import asyncio
from types import SimpleNamespace
from roombapy_prime.models.livemap import MapUpdateMessage
from roombapy_prime.models.livemap import PositionUpdateMessage
import io
from PIL import Image
from custom_components.roomba_plus.prime_room_map import PrimeFloorPlan
from custom_components.roomba_plus import prime_room_map
from custom_components.roomba_plus import room_cleaning
import json
from xml.etree import ElementTree as ET


from tests.image_helpers import (
    _real_entry,
)

from custom_components.roomba_plus import image_common
from custom_components.roomba_plus import image_prime as img


def _square(x0, y0, size=2000.0):
    return [(x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size)]


def _rooms_image(*, live=None, positions=(), floor=True, include_live=True):
    r = img.PrimeRoomsImage.__new__(img.PrimeRoomsImage)
    r._renderer = None
    r._polygons = {"3": _square(0, 0), "5": _square(2500, 0)}
    r._names = {"3": "Kitchen", "5": "Hall"}
    r._zone_polygons = {"z1": _square(500, 500, 400)}
    r._floor_plan = PrimeFloorPlan(
        room_names={}, room_polygons={},
        floor_plan=[_square(-100, -100, 4700)] if floor else [],
        borders=[_square(0, 0, 4500)], carpet=[_square(200, 200, 600)],
        furniture=[_square(3000, 300, 300)], dock=(100.0, 100.0), zone_layers={},
        zone_polygons={}, p2map_id="m1")
    r._live_bundle = live
    r._show_live_overlay = True
    r._include_live = include_live
    r._dock_position = lambda: (100.0, 100.0)   # a method on the real class
    r._live_position_belongs_here = lambda: True
    r._config_entry = MagicMock()
    r._config_entry.runtime_data.prime_positions = list(positions)
    return r


def _prime_rooms(hass, monkeypatch, *, map_ids, current=None, chosen=None, versions=None,
                 polygons=None, floor=None):
    entry = _real_entry(hass)
    entry.runtime_data.prime_selected_map_id = chosen
    robot = MagicMock(get_active_map_versions=AsyncMock(return_value=versions or []))
    entry.runtime_data.prime_robot = robot
    entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
    backend = MagicMock()
    backend._all_map_ids = AsyncMock(return_value=map_ids)
    backend._current_map_id = AsyncMock(return_value=current)
    monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
    built = []

    async def _polys(_e, map_id):
        built.append(map_id)
        return dict(polygons or {}), {k: f"R{k}" for k in (polygons or {})}, {}

    monkeypatch.setattr(img, "async_build_prime_room_polygons", _polys)
    fp = floor or PrimeFloorPlan(room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[],
                                 furniture=[], dock=None, zone_layers={}, zone_polygons={}, p2map_id="")
    monkeypatch.setattr(img, "async_build_prime_floor_plan", AsyncMock(return_value=fp))
    r = img.PrimeRoomsImage("PB", entry, hass)
    r.hass = hass
    r._render_image = MagicMock(return_value=b"PNG")
    return r, built


class TestPrimeMapImage:
    """NEW (V4/Prime live map) -- minimal coverage of the core
    behavior, not an exhaustive suite: async_image() returns the
    cached PNG once a live map update has been processed, and falls
    back to a valid blank image before the first one arrives."""

    def _entity(self):
        from custom_components.roomba_plus.image_prime import PrimeMapImage
        entity = object.__new__(PrimeMapImage)
        entity._png_bytes = None
        return entity

    @pytest.mark.asyncio
    async def test_async_image_returns_blank_before_first_update(self):
        entity = self._entity()
        result = await entity.async_image()
        assert result is not None
        assert result.startswith(b"\x89PNG")

    @pytest.mark.asyncio
    async def test_async_image_returns_cached_png_after_update(self):
        entity = self._entity()
        entity._png_bytes = b"fake-png-bytes"
        result = await entity.async_image()
        assert result == b"fake-png-bytes"


class TestPrimeMapImageWatchRetry:
    """_async_watch_live_map()'s own outer retry loop -- REAL BUG FOUND
    AND FIXED (architecture review, not a field report): this had the
    exact same missing-retry gap already found and fixed twice before
    in PrimeCoordinator/PrimeStatusCoordinator, but this entity had
    NEVER actually run before this session (Platform.IMAGE was missing
    from PRIME_PLATFORMS the whole time), so the bug never had a
    chance to surface via real usage the way the other two did."""

    def _entity(self, prime_robot=None, prime_rest=None, config_entry=None):
        from custom_components.roomba_plus.image_prime import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity._png_bytes = None
        entity._blid = "TESTBLID"
        entity.hass = hass_mock()
        entity._prime_robot = prime_robot or MagicMock()
        entity._config_entry = config_entry or MagicMock()
        return entity

    @pytest.mark.asyncio
    async def test_retries_after_unexpected_exception_instead_of_dying_permanently(self):
        entity = self._entity()
        call_count = 0

        def fake_watch_live_map():
            nonlocal call_count
            call_count += 1

            async def _gen():
                if call_count == 1:
                    raise RuntimeError("simulated unexpected failure")
                    yield  # pragma: no cover -- unreachable, makes this an async generator
                raise asyncio.CancelledError

            return _gen()

        entity._prime_robot.watch_live_map = fake_watch_live_map

        with patch("asyncio.sleep", new=AsyncMock()):
            with pytest.raises(asyncio.CancelledError):
                await entity._async_watch_live_map()

        assert call_count == 2

    @pytest.mark.asyncio
    async def test_normal_generator_completion_also_retries_not_tight_loops(self):
        """The SAME lesson already learned twice before: a generator
        ending WITHOUT an exception is also anomalous (it's meant to
        run forever) and must get the same backoff, not an immediate,
        undelayed re-call that would busy-loop."""
        entity = self._entity()
        call_count = 0

        def fake_watch_live_map():
            nonlocal call_count
            call_count += 1

            async def _gen():
                if call_count >= 2:
                    raise asyncio.CancelledError
                return
                yield  # pragma: no cover -- unreachable, makes this an async generator

            return _gen()

        entity._prime_robot.watch_live_map = fake_watch_live_map
        sleep_calls = []

        async def _fake_sleep(seconds):
            sleep_calls.append(seconds)

        with patch("asyncio.sleep", new=_fake_sleep):
            with pytest.raises(asyncio.CancelledError):
                await entity._async_watch_live_map()

        assert call_count == 2
        assert sleep_calls == [5.0]  # backoff was actually applied, not skipped


class TestPrimeMapImageBackgroundTask:
    """CONSISTENCY FIX (this session): async_added_to_hass() previously
    used a bare asyncio.create_task() -- every other background task
    in this project uses config_entry.async_create_background_task()
    instead, which ties the task's lifetime to the config entry itself
    (auto-cancelled on unload/reload by HA's own framework)."""

    @pytest.mark.asyncio
    async def test_uses_config_entry_background_task_not_bare_asyncio_create_task(self):
        from custom_components.roomba_plus.image_prime import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity._blid = "TESTBLID"
        entity._prime_robot = MagicMock()
        entity._config_entry = entry_mock()
        # async_create_background_task() receives the coroutine as an argument
        # but (being a MagicMock) never awaits/schedules it -- close it
        # explicitly so this test doesn't leak a "coroutine was never
        # awaited" warning, same pattern already used elsewhere in this suite.
        entity._config_entry.async_create_background_task.side_effect = (
            lambda hass, coro, name, **kw: coro.close()
        )
        entity.hass = hass_mock()
        entity.access_tokens = None

        with patch.object(IRobotEntity, "async_added_to_hass", new=AsyncMock()), patch.object(
            PrimeMapImage, "async_update_token",
        ):
            await entity.async_added_to_hass()

        entity._config_entry.async_create_background_task.assert_called_once()
        call_kwargs = entity._config_entry.async_create_background_task.call_args
        assert call_kwargs.kwargs.get("name") == "roomba_plus_prime_live_map_TESTBLID"


class TestPrimeMapSurvivesRestart:
    """The last map is stored and restored.

    Prime shows a PNG that iRobot renders, and that arrives only during
    and after a mission -- so a restart, reload or update leaves the
    entity with nothing until the robot next runs. Two testers hit this
    within minutes of updating to a11.

    The a11 change to report `unavailable` rather than a blank white
    square did not cause it; it made it visible. Both states mean "no
    map", but one of them looks like a broken image and the other says
    so."""

    def _entity(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.image_prime import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity.hass = hass_mock()
        entity._png_bytes = None
        entity._map_stored_at = None
        entity._map_store = None
        entity._config_entry = MagicMock(entry_id="entry1")
        return entity

    @pytest.mark.asyncio
    async def test_a_stored_map_is_restored(self):
        import base64
        from unittest.mock import AsyncMock, patch

        entity = self._entity()
        payload = {
            "png_b64": base64.b64encode(b"PNGDATA").decode("ascii"),
            "saved_at": "2026-07-28T10:00:00+00:00",
        }

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value.async_load = AsyncMock(return_value=payload)
            await entity._async_restore_png()

        assert entity._png_bytes == b"PNGDATA"
        assert entity._map_stored_at == "2026-07-28T10:00:00+00:00"

    @pytest.mark.asyncio
    async def test_no_stored_map_leaves_the_entity_blank(self):
        """First run on a new install. Unavailable is the honest state."""
        from unittest.mock import AsyncMock, patch

        entity = self._entity()

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value.async_load = AsyncMock(return_value=None)
            await entity._async_restore_png()

        assert entity._png_bytes is None

    @pytest.mark.asyncio
    async def test_a_corrupt_stored_map_does_not_raise(self):
        """Truncated storage should cost the map, not the whole image
        platform. Everything else on that entity keeps working."""
        from unittest.mock import AsyncMock, patch

        entity = self._entity()

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value.async_load = AsyncMock(
                return_value={"png_b64": "not valid base64!!!"}
            )
            await entity._async_restore_png()

        assert entity._png_bytes is None

    @pytest.mark.asyncio
    async def test_a_storage_failure_does_not_raise(self):
        """Disk problems are not this entity's to solve, and a map is
        not worth failing setup over."""
        from unittest.mock import AsyncMock, patch

        entity = self._entity()

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value.async_load = AsyncMock(side_effect=OSError("disk"))
            await entity._async_restore_png()

        assert entity._png_bytes is None

    def test_saving_records_when_it_was_saved(self):
        """So a restored map can be shown as what it is -- the most
        recent one, not necessarily a current one."""
        from unittest.mock import patch

        entity = self._entity()
        entity._map_store = None
        entity._png_bytes = b"PNGDATA"

        with patch("custom_components.roomba_plus.image_prime.Store"):
            entity._async_save_png()

        payload = entity._map_save_payload()
        assert payload["saved_at"]
        assert payload["png_b64"]

    def test_writes_are_delayed_rather_than_immediate(self):
        """A mission produces ~26 frames and only the last is ever read
        back. Writing each one meant roughly 17 MB per mission of pure
        flash wear, on hardware that is commonly an SD card."""
        from unittest.mock import MagicMock, patch

        entity = self._entity()
        entity._map_store = None
        entity._png_bytes = b"PNGDATA"

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store = MagicMock()
            store_cls.return_value = store
            entity._async_save_png()

        store.async_delay_save.assert_called_once()
        store.async_save.assert_not_called()

    def test_the_store_is_cached_across_frames(self):
        """A fresh Store each call would restart the delay timer every
        frame and defeat the coalescing entirely."""
        from unittest.mock import MagicMock, patch

        entity = self._entity()
        entity._map_store = None
        entity._png_bytes = b"PNGDATA"

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value = MagicMock()
            entity._async_save_png()
            entity._async_save_png()
            entity._async_save_png()

        assert store_cls.call_count == 1

    def test_the_payload_is_taken_when_the_delay_fires(self):
        """The callback reads the CURRENT frame, so a burst of frames
        persists the newest rather than the one that scheduled it."""
        entity = self._entity()
        entity._png_bytes = b"FIRST"

        callback_payload_later = entity._map_save_payload
        entity._png_bytes = b"NEWEST"

        import base64
        assert base64.b64decode(callback_payload_later()["png_b64"]) == b"NEWEST"

    def test_nothing_is_scheduled_when_there_is_no_map(self):
        """Avoids replacing a good stored map with an empty one."""
        from unittest.mock import MagicMock, patch

        entity = self._entity()
        entity._map_store = None

        with patch("custom_components.roomba_plus.image_prime.Store") as store_cls:
            store_cls.return_value = MagicMock()
            entity._async_save_png()

        store_cls.assert_not_called()

    def test_the_prime_storage_key_differs_from_the_classic_one(self):
        """Different contents entirely -- a PNG against renderer state.
        A shared key would make one silently unreadable as the other."""
        from custom_components.roomba_plus.image import _map_storage_key
        from custom_components.roomba_plus.image_prime import _prime_map_storage_key

        assert _prime_map_storage_key("e1") != _map_storage_key("e1")


class TestPrimeMapFlushOnRemoval:
    """The delayed map write is flushed when the entity goes away.

    async_delay_save means a reload can leave the OLD entity's pending
    write to land after the NEW one has already loaded -- overwriting a
    current map with a stale one, which is worse than losing an update.
    Store.async_save cancels the pending timer as well as writing, so it
    is both flush and guard.

    Classic solved exactly this for MissionTimerStore in v3.3.0, in its
    own bug hunt. This entity was written today with the delayed saving
    copied from that store, and the flush was not copied with it."""

    def _entity(self, *, has_store=True, has_png=True):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.image_prime import PrimeMapImage

        entity = object.__new__(PrimeMapImage)
        entity._watch_task = None
        entity._png_bytes = b"PNGDATA" if has_png else None
        entity._map_stored_at = None
        entity._map_store = MagicMock(async_save=AsyncMock()) if has_store else None
        entity._config_entry = MagicMock(entry_id="e1")
        entity.hass = hass_mock()
        return entity

    @pytest.mark.asyncio
    async def test_a_pending_write_is_flushed(self):
        entity = self._entity()

        await entity.async_will_remove_from_hass()

        entity._map_store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_nothing_is_written_without_a_map(self):
        """Would replace a good stored map with an empty one."""
        entity = self._entity(has_png=False)

        await entity.async_will_remove_from_hass()

        entity._map_store.async_save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_store_yet_does_not_raise(self):
        """Removal can happen before any frame arrived, so before the
        store was ever created."""
        entity = self._entity(has_store=False)

        await entity.async_will_remove_from_hass()

    @pytest.mark.asyncio
    async def test_a_failing_flush_does_not_block_removal(self):
        """Unload must complete. A stale map is recoverable; a config
        entry stuck mid-unload is not."""
        entity = self._entity()
        entity._map_store.async_save.side_effect = OSError("disk full")

        await entity.async_will_remove_from_hass()

    @pytest.mark.asyncio
    async def test_the_watch_task_is_cancelled_and_waited_for(self):
        """The flush was inserted ahead of existing cleanup -- which must
        still happen, or a reload leaks a background task per cycle.

        AND THE TASK IS AWAITED. `cancel()` only requests a stop; it
        returns before the task has unwound, so the livemap unsubscribe
        in watch_live_map()'s finally could still be pending when
        async_unload_entry disconnects the robot on the next line.

        This asserted only the cancel, which is why the missing await
        went unnoticed.
        """
        import asyncio

        entity = self._entity()

        async def _forever():
            await asyncio.sleep(3600)

        task = asyncio.ensure_future(_forever())
        entity._watch_task = task

        await entity.async_will_remove_from_hass()

        assert task.cancelled(), "the task was cancelled but never awaited"

    @pytest.mark.asyncio
    async def test_a_cancelled_task_does_not_raise_out_of_removal(self):
        """Cancellation is the expected outcome here, not an error --
        letting CancelledError escape would abort the rest of the unload
        and leave the robot connected."""
        import asyncio

        entity = self._entity()
        task = asyncio.ensure_future(asyncio.sleep(3600))
        entity._watch_task = task

        await entity.async_will_remove_from_hass()


def test_prime_cleaning_map_does_not_advertise_card_rooms():
    """Only the static Rooms Map is a xiaomi-vacuum-map-card source."""
    from custom_components.roomba_plus.image_prime import PrimeRoomsImage

    entity = PrimeRoomsImage.__new__(PrimeRoomsImage)
    entity._include_live = True

    assert entity.extra_state_attributes == {}


def test_the_last_settings_name_only_rooms_the_map_has():
    """@tmendo, 4.9.1b5: iRobot keeps the settings of rooms merged away,
    and they were listed beside the rooms of the map."""
    from custom_components.roomba_plus.image_prime import PrimeRoomsImage

    entity = PrimeRoomsImage("0123456789ABCDEF", MagicMock(), MagicMock(), include_live=False)
    entity._renderer = MagicMock()
    entity._renderer._mm_to_px_fit.side_effect = lambda x, y: (x, y)
    entity._polygons = {"10": [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0)]}
    entity._last_settings = {"10": {"suction_level": 1}, "5": {"suction_level": 2}}
    assert entity.extra_state_attributes["room_last_settings"] == {"10": {"suction_level": 1}}
    entity._last_settings = {"5": {"suction_level": 2}}
    assert "room_last_settings" not in entity.extra_state_attributes


def test_prime_rooms_map_uses_stable_ids_for_generated_room_config():
    """The card generator uses the rooms mapping key as its selection ID."""
    from custom_components.roomba_plus.image_prime import PrimeRoomsImage

    entity = PrimeRoomsImage.__new__(PrimeRoomsImage)
    entity._include_live = False
    entity._polygons = {"10": [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0)]}
    entity._names = {"10": "Kitchen"}
    entity._last_settings = {}
    entity._renderer = MagicMock()
    entity._renderer._mm_to_px_fit.side_effect = lambda x, y: (x, y)

    rooms = entity.extra_state_attributes["rooms"]
    assert list(rooms) == ["10"]
    assert rooms["10"]["name"] == "Kitchen"
    assert rooms["10"]["room_id"] == "10"


class TestRoomLabelsAreNotGatedOnTheMapSplit:
    """Splitting the two Prime maps gave the rooms map plain outlines,
    on the reasoning that xiaomi-vacuum-map-card draws its own overlay.
    Defensible for the FILLS.

    Carrying it to the labels disabled an explicit user option on
    exactly the entity the code's own comment says the option exists
    for: "a plain picture-entity shows an image and nothing else, so for
    them the names have to be in the picture or they do not exist".

    @chairstacker: "no room shading colors and no names at all (even
    room names are gone)". The shading is deliberate; the names were
    not.
    """

    def test_the_label_branch_does_not_consult_show_room_fills(self):
        import inspect

        from custom_components.roomba_plus import image_prime as image

        source = inspect.getsource(image)
        idx = source.find("CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS")
        assert idx > 0
        guard = source[max(0, idx - 200):idx]

        assert "show_room_fills and" not in guard, (
            "room labels are gated on the map split again -- the option "
            "belongs to the user, not to which of the two maps this is"
        )

    def test_fills_are_still_split(self):
        """The other half stays: the card draws its own room overlay,
        and both at once doubles them up."""
        import inspect

        from custom_components.roomba_plus import image_prime as image

        source = inspect.getsource(image)

        assert 'show_room_fills = getattr(self, "_include_live", True)' in source
        assert "if show_room_fills:" in source


class TestZonesAreDrawnAndNamed:
    """`_zone_polygons` was initialised to an empty dict and never
    filled, while three separate passes read it -- the bounding box, the
    outline pass, and the label pass. All three had been working on
    nothing since they were written.

    So zones were not drawn at all, which is the stronger version of
    "zone names are not visible on the map" (@chairstacker). The data
    was there the whole time: the floor-plan build parses `cleanZones`
    into `zone_polygons` and nothing collected it.

    SAME SHAPE AS TWO OTHER FAULTS THIS WEEK: a value declared, read,
    and never assigned. It is worth checking that a write exists before
    trusting a read.
    """

    def test_the_zone_polygons_are_collected(self) -> None:
        import ast
        import inspect

        from custom_components.roomba_plus import image_prime as image

        tree = ast.parse(inspect.getsource(image))
        assigned = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Attribute)
            and target.attr == "_zone_polygons"
        ]

        assert assigned, (
            "_zone_polygons is read but never assigned -- every pass "
            "that uses it works on an empty dict"
        )

    def test_it_comes_from_the_floor_plan(self) -> None:
        import inspect

        from custom_components.roomba_plus import image_prime as image

        assert 'getattr(floor_plan, "zone_polygons", None)' in (
            inspect.getsource(image)
        )

    def test_zones_get_labels_as_well_as_outlines(self) -> None:
        import inspect

        from custom_components.roomba_plus import image_prime as image

        source = inspect.getsource(image)

        # The label pass walks both collections, not just rooms.
        assert "_labelled = [" in source
        assert "self._polygons, (230, 230, 230)" in source


class TestUnnamedZonesShowTheirNumber:
    """The repair notice asks you to name zones by number, and the map
    skipped them for having no name — so the only place that could show
    you where zone 23 is was the one place refusing to draw it.

    A tester, twice: "Nothing shows me where these new zones might be
    relative to existing landmarks that I would recognize on a map."

    Drawing the bare id closes the loop: the notice names a number, the
    map shows that number in a room you recognise.
    """

    @staticmethod
    def _label(region_id, names):
        """The derivation the renderer now uses."""
        name = names.get(region_id)
        if not name:
            name = str(region_id).rsplit("/", 1)[-1]
            if name.startswith("zid_"):
                name = name[4:]
        return name

    def test_an_unnamed_zone_shows_its_number(self) -> None:
        assert self._label("MAP-A/zid_23", {}) == "23"

    def test_the_type_marker_is_not_shown(self) -> None:
        """`zid_23` is an internal id shape; the notice says 23."""
        assert "zid" not in self._label("MAP-A/zid_23", {})

    def test_a_named_zone_keeps_its_name(self) -> None:
        assert self._label(
            "MAP-A/zid_23", {"MAP-A/zid_23": "Foyer Zone"}
        ) == "Foyer Zone"

    def test_a_bare_id_works_too(self) -> None:
        assert self._label("23", {}) == "23"

    def test_the_renderer_no_longer_skips_unnamed(self) -> None:
        import inspect

        from custom_components.roomba_plus import image_prime as image

        source = inspect.getsource(image)

        assert "if not name or not ring:" not in source
        assert "if not ring:" in source


def _prime_map(hass, monkeypatch, streams, *, status=200, decode=b"PNG"):
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.runtime_data.prime_positions = []
    robot = MagicMock()
    it = iter(streams)

    def _watch():
        s = next(it)
        if isinstance(s, asyncio.CancelledError):
            raise s          # ends the test's loop

        async def _gen():
            # Like the real library: an async generator that fails while
            # being iterated, not when it is created.
            if isinstance(s, BaseException):
                raise s
            for m in s:
                yield m
        return _gen()

    robot.watch_live_map = _watch
    entry.runtime_data.prime_rest = robot
    m = img.PrimeMapImage(robot, "PB", entry)
    m.hass = hass
    m.async_write_ha_state = MagicMock()
    m._async_save_png = MagicMock()

    # The download goes through the library since 4.5.0.
    async def _download(url):
        if status != 200:
            from roombapy_prime import RestHTTPError

            raise RestHTTPError(f"HTTP {status}", status, "<error/>")
        return b"RAW"

    robot.download_map_bundle = AsyncMock(side_effect=_download)
    from roombapy_prime.models import livemap

    monkeypatch.setattr(livemap, "decode_rawmap_to_png", lambda raw: decode)
    monkeypatch.setattr(img.asyncio, "sleep", AsyncMock())
    return m, entry


def _position(*points):
    return PositionUpdateMessage(sequence_number=1, last_update_timestamp=0, expires_at=0,
                                 updates=[SimpleNamespace(point=p, orientation=0.5) for p in points])


def _decode(png):
    """The picture as a dark dashboard shows it.

    The rooms map has no background of its own since 4.7.0: what is not
    drawn is transparent. Laid on the dark canvas it used to have, every
    colour the tests below expect is what it was.
    """
    im = Image.open(io.BytesIO(png))
    im.load()
    if im.mode != "RGBA":
        return im
    dark = Image.new("RGBA", im.size, (30, 30, 30, 255))
    shown = Image.alpha_composite(dark, im)
    shown.format = im.format
    return shown


class TestPrimeLiveMap:

    @pytest.mark.asyncio
    async def test_positions_feed_the_trail_in_millimetres_and_bad_samples_are_counted(self, hass, monkeypatch):
        msg = _position((1.0, 2.0), None, ("x",), (None, 3.0))
        m, entry = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()])
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        assert entry.runtime_data.prime_positions[0][:2] == (1000.0, 2000.0)
        stats = m._live_map_stats()
        assert stats["trail_points_added"] == 1
        assert stats["trail_skipped_no_point"] == 1 and stats["trail_skipped_no_xy"] == 2

    def test_trail_receipt_time_survives_trimming_and_restarts_on_clear(self, hass, monkeypatch):
        stream, entry = _prime_map(hass, monkeypatch, [])
        data = entry.runtime_data
        data.prime_trail_started_at = None
        clock = SimpleNamespace(monotonic=MagicMock(return_value=10.0))
        monkeypatch.setattr(img, "_time_mod", clock)
        monkeypatch.setattr(img, "_MAX_PRIME_POSITIONS", 2)

        stream._feed_trail(_position(None, (None, 2), ("invalid", 2)))
        assert data.prime_trail_started_at is None
        stream._feed_trail(_position((1, 1), (2, 2)))
        assert data.prime_trail_started_at == 10.0

        clock.monotonic.return_value = 20.0
        stream._feed_trail(_position((3, 3), (4, 4)))
        assert len(data.prime_positions) == 2
        assert data.prime_trail_started_at == 10.0

        data.prime_positions.clear()
        stream._feed_trail(_position((5, 5)))
        assert data.prime_trail_started_at == 20.0

    @pytest.mark.asyncio
    async def test_a_raw_map_becomes_the_image(self, hass, monkeypatch):
        msg = MapUpdateMessage(livemap_url=None, livemap_url_raw="https://x/raw", timestamp=0)
        m, _e = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()])
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        assert m._png_bytes == b"PNG"
        m._async_save_png.assert_called_once()
        assert m._live_map_stats()["decode_ok"] == 1
        # Through the library since 4.5.0, not a GET of our own.
        m._prime_robot.download_map_bundle.assert_awaited_once_with("https://x/raw")

    @pytest.mark.asyncio
    async def test_a_timeout_is_a_failed_download_not_a_decode_error(self, hass, monkeypatch, caplog):
        """Review, 4.5.0: a timeout fell into the decode handler and was
        logged as a decode failure with the previous frame's status."""
        from roombapy_prime import RestTimeoutError

        msg = MapUpdateMessage(livemap_url=None, livemap_url_raw="https://x/raw", timestamp=0)
        m, _e = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()])
        m._prime_robot.download_map_bundle = AsyncMock(side_effect=RestTimeoutError("slow"))
        m._png_bytes = b"OLD"
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        stats = m._live_map_stats()
        assert stats["download_failed"] == 1 and stats["decode_failed"] == 0
        assert m._png_bytes == b"OLD"
        assert "failed to decode" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_failed_download_keeps_the_previous_image(self, hass, monkeypatch):
        msg = MapUpdateMessage(livemap_url=None, livemap_url_raw="https://x/raw", timestamp=0)
        m, _e = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()], status=503)
        m._png_bytes = b"OLD"
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        assert m._png_bytes == b"OLD"

    @pytest.mark.asyncio
    async def test_an_undecodable_map_is_counted_and_keeps_the_image(self, hass, monkeypatch):
        from roombapy_prime.models import livemap

        msg = MapUpdateMessage(livemap_url=None, livemap_url_raw="https://x/raw", timestamp=0)
        m, _e = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()])
        monkeypatch.setattr(livemap, "decode_rawmap_to_png", MagicMock(side_effect=ValueError("bad")))
        m._png_bytes = b"OLD"
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        assert m._png_bytes == b"OLD" and m._live_map_stats()["decode_failed"] == 1

    @pytest.mark.asyncio
    async def test_a_dropped_stream_reconnects_with_growing_backoff(self, hass, monkeypatch):
        m, _e = _prime_map(hass, monkeypatch, [RuntimeError("down"), [], asyncio.CancelledError()])
        m._record_watch_failure = MagicMock()
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        waits = [c.args[0] for c in img.asyncio.sleep.await_args_list]
        assert waits[:2] == [5.0, 10.0]
        assert m._record_watch_failure.call_count == 2


class TestPrimeRoomsRender:

    def test_svg_cleaning_map_keeps_a_png_rooms_map_for_notifications(self, hass):
        entry = _real_entry(hass)
        rooms_map = img.PrimeRoomsImage("0123456789ABCDEF", entry, hass)
        cleaning_map = img.PrimeRoomsImage(
            "0123456789ABCDEF", entry, hass, include_live=True
        )

        assert rooms_map.content_type == "image/png"
        assert cleaning_map.content_type == "image/svg+xml"

    def test_png_rooms_map_keeps_the_outlined_robot_marker(self):
        entity = _rooms_image(
            live={"manifest": {}},
            positions=[(100.0, 100.0, 0.0)],
            include_live=False,
        )
        png = Image.open(io.BytesIO(entity._render_image())).convert("RGB")
        px, py = entity._renderer._mm_to_px_fit(100.0, 100.0)
        body = (round(px - 7), round(py))
        ring = (round(px), round(py - 10))

        assert png.getpixel(body) == (20, 110, 220)
        assert png.getpixel(ring) == (255, 255, 255)

    async def test_cleaning_map_serves_svg_without_allocating_a_raster(self, hass, monkeypatch):
        entry = _real_entry(hass)
        entry.options = {"map_vacuum_trail_fade": True, img.CONF_MAP_ROOM_LABELS: True}
        entity = img.PrimeRoomsImage("0123456789ABCDEF", entry, hass, include_live=True)
        entity.hass = hass
        entity._polygons = {"3": _square(0, 0, 12000)}
        entity._names = {"3": "Kitchen & <hall>"}
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons=entity._polygons, floor_plan=[],
            borders=[], carpet=[], furniture=[], dock=(1000, 1000, 0),
        )
        entity._live_bundle = {
            "coverage": self._mode_feature("Polygon", [_square(1, 1, 8), _square(3, 3, 2)], ["vacuuming"]),
            "trajectories": {"features": [
                self._mode_feature("LineString", [[2, 2], [8, 2]], ["vacuuming"]),
                self._mode_feature("LineString", [[2, 6], [8, 6]], ["traveling"]),
            ]},
            "hazard": {"features": [self._mode_feature("Point", [6, 6], [])]},
        }
        entity._async_refresh_if_map_changed = AsyncMock()
        entity._live_dirty = True

        def unexpected_raster(*args, **kwargs):
            pytest.fail("Rendering the SVG allocated a raster image")

        assert entity.content_type == "image/svg+xml"
        monkeypatch.setattr(Image, "new", unexpected_raster)
        body = await entity.async_image()
        assert await entity.async_image() is body
        root = ET.fromstring(body)
        ns = {"svg": "http://www.w3.org/2000/svg"}
        assert root.tag == "{http://www.w3.org/2000/svg}svg"
        assert root.attrib["viewBox"] == "0 0 600 600"
        assert root.find("svg:text", ns).text == "Kitchen & <hall>"
        assert root.find("svg:polygon[@fill='#f0963c']", ns) is not None
        coverage = root.find("svg:path[@fill-rule='evenodd']", ns)
        assert coverage.attrib["d"].count("M") == 2
        for color in ("#369764", "#828b8e"):
            assert root.find(f"svg:polyline[@stroke='{color}']", ns) is not None

    @pytest.mark.parametrize("inferred", [False, True])
    def test_vector_walls_round_corners_and_keep_open_paths(self, hass, inferred):
        entity = img.PrimeRoomsImage("0123456789ABCDEF", _real_entry(hass), hass, include_live=True)
        wall = _square(0, 0)
        entity._polygons = {"3": wall} if inferred else {}
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons=entity._polygons,
            floor_plan=[] if inferred else [wall, [(2500, 0), (3000, 2000)]],
            borders=[], carpet=[], furniture=[], dock=None,
        )
        root = ET.fromstring(entity._render_image())
        assert root.attrib["stroke-linecap"] == root.attrib["stroke-linejoin"] == "round"
        paths = root.findall("{*}path")
        to_view = entity._renderer._mm_to_view_fit
        first = paths[0].attrib["d"]
        assert ("Q" in first) is not inferred
        assert first.endswith("Z") is inferred
        if not inferred:
            straight = root.find("{*}polyline")
            for point, end in zip(straight.attrib["points"].split(), [(2500, 0), (3000, 2000)], strict=True):
                assert tuple(map(float, point.split(","))) == pytest.approx(to_view(*end), abs=0.01)

    def test_inferred_thick_wall_keeps_short_edges_in_one_closed_path(self, hass):
        entity = img.PrimeRoomsImage("0123456789ABCDEF", _real_entry(hass), hass, include_live=True)
        outline = [(0, 0), (1500, 0), (1500, 600), (1450, 650), (1400, 700),
                   (1350, 750), (1300, 800), (1250, 850), (1200, 900),
                   (1200, 1500), (0, 1500)]
        entity._polygons = {"3": outline}
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons=entity._polygons, floor_plan=[],
            borders=[], carpet=[], furniture=[], dock=None,
        )
        root = ET.fromstring(entity._render_image())
        walls = root.findall("{*}path[@stroke='#969696']")
        assert len(walls) == 1
        path = walls[0].attrib["d"]
        assert path.count("M") == 1
        assert path.endswith("Z")
        assert "Q" not in path
        x, y = entity._renderer._mm_to_view_fit(1400, 700)
        assert f"{x:.2f},{y:.2f}" in path

    def test_vector_floor_plan_stitches_small_wall_breaks_and_leaves_passages(self, hass):
        entity = img.PrimeRoomsImage("0123456789ABCDEF", _real_entry(hass), hass, include_live=True)
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons={},
            floor_plan=[[(0, 0), (1000, 0)], [(1075, 0), (2000, 0), (2000, 1000)],
                        [(2000, 1800), (2000, 2400)]],
            borders=[], carpet=[], furniture=[], dock=None,
        )
        root = ET.fromstring(entity._render_image())
        assert len(root.findall("{*}path")) == 1
        assert len(root.findall("{*}polyline")) == 1

    def test_a_full_floor_renders_room_fills_and_furniture_as_vectors(self):
        r = _rooms_image()
        root = ET.fromstring(r._render_image())
        polygons = root.findall("{*}polygon")
        assert polygons[0].attrib["fill"] == "#%02x%02x%02x" % img.ROOM_FILL_PALETTE[0]
        assert any(p.attrib.get("stroke") == "#5a5a5a" for p in polygons)

    def test_what_is_not_drawn_is_transparent(self):
        """4.7.0 (Gabriel): no dark square on a light dashboard theme."""
        r = _rooms_image()
        r._include_live = False
        raw = Image.open(io.BytesIO(r._render_image()))
        assert raw.mode == "RGBA"
        assert raw.getpixel((0, 0))[3] == 0
        assert raw.getpixel((raw.width - 1, raw.height - 1))[3] == 0

    def test_live_robot_and_trail_are_drawn_as_vectors(self):
        r = _rooms_image(
            live={"manifest": {}},
            positions=[(100.0, 100.0, 0.0), (450.0, 150.0, 0.0), (800.0, 250.0, 0.0)],
        )
        root = ET.fromstring(r._render_image())
        assert root.find("{*}polyline[@stroke='#78c8ff']") is not None
        assert root.find("{*}ellipse[@fill='#146edc']") is not None
        assert root.find("{*}rect[@fill='#c8c85a']") is not None

    @staticmethod
    def _mode_map(hass, bundle, *, positions=(), cycle=None, show_live=True):
        entry = _real_entry(hass)
        entry.runtime_data.prime_positions = list(positions)
        entry.runtime_data.prime_status_coordinator = SimpleNamespace(data={
            "ro-currentstate": {"cleanMissionStatus": {"cycle": cycle}},
        })
        entity = img.PrimeRoomsImage("synthetic", entry, hass)
        entity._polygons = {"3": _square(0, 0, 12000)}
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons=entity._polygons, floor_plan=[],
            borders=[], carpet=[], furniture=[], dock=None, p2map_id="synthetic-map",
        )
        entity._live_bundle = bundle
        entity._show_live_overlay = show_live
        return TestPrimeRoomsRender._mode_pixels(entity)

    @staticmethod
    def _mode_pixels(entity):
        image = _decode(entity._render_image()).convert("RGB")

        def pixel(x, y):
            position = entity._renderer._mm_to_px_fit(x * 1000, y * 1000)
            return image.getpixel(tuple(map(round, position)))

        return pixel

    @staticmethod
    def _mode_feature(kind, coordinates, modes):
        return {
            "type": "Feature",
            "properties": {"operatingModes": modes},
            "geometry": {"type": kind, "coordinates": coordinates},
        }

    @pytest.mark.parametrize(
        ("modes", "area_color", "path_color"),
        [
            (["vacuuming"], (183, 225, 205), (54, 151, 100)),
            (["mopping"], (207, 227, 252), (22, 128, 228)),
            (["mopping", "vacuuming", "vacuuming"], (212, 239, 246), (41, 139, 168)),
            (["traveling"], (30, 30, 30), (130, 139, 142)),
            (None, (120, 190, 145), (80, 150, 235)),
            ([], (120, 190, 145), (80, 150, 235)),
            (["unrecognised"], (120, 190, 145), (80, 150, 235)),
            ("mopping", (120, 190, 145), (80, 150, 235)),
        ],
    )
    def test_map_colors_each_reported_mode(self, hass, modes, area_color, path_color):
        pixel = self._mode_map(hass, {
            "coverage": self._mode_feature("Polygon", [_square(1, 1, 2)], modes),
            "trajectories": self._mode_feature("LineString", [[1, 4], [3, 4]], modes),
        })
        assert pixel(2, 2) == area_color
        assert pixel(2, 4) == path_color

    def test_mixed_coverage_preserves_holes_and_islands(self, hass):
        combo = self._mode_feature(
            "MultiPolygon", [[_square(4, 4, 1)], [_square(1, 1, 8), _square(3, 3, 4)]],
            ["vacuuming", "mopping"],
        )
        vacuum = self._mode_feature("Polygon", [_square(1, 1, 5)], ["vacuuming"])
        travel = self._mode_feature("Polygon", [_square(7, 7, 3)], ["traveling"])
        pixel = self._mode_map(hass, {
            "coverage": {"type": "FeatureCollection", "features": [combo, vacuum, travel]},
        })
        assert pixel(2, 2) == (212, 239, 246)  # Combo wins in overlap, irrespective of order.
        assert pixel(3.5, 3.5) == (183, 225, 205)  # Hole reveals the vacuum layer.
        assert pixel(4.5, 4.5) == (212, 239, 246)  # Island survives the surrounding hole.
        assert pixel(6.5, 6.5) == (30, 30, 30)
        assert pixel(9.5, 9.5) == (30, 30, 30)  # Travel never paints coverage.

    def test_invalid_geometries_do_not_hide_valid_features(self, hass):
        invalid_ring = [(1, 1), (2, float("nan")), (3, 3)]
        pixel = self._mode_map(hass, {
            "coverage": {"features": [
                None, {"geometry": "invalid"},
                self._mode_feature("MultiPolygon", [None, []], ["mopping"]),
                self._mode_feature("Polygon", [invalid_ring, _square(1, 1, 3)], ["mopping"]),
                self._mode_feature("Point", [1, 1], ["mopping"]),
                self._mode_feature("Polygon", [_square(4, 4, 2), invalid_ring], ["vacuuming"]),
            ]},
            "trajectories": {"features": [
                None, {"geometry": "invalid"},
                self._mode_feature("LineString", [[1, 3], [float("inf"), 3]], ["mopping"]),
                self._mode_feature("LineString", [[1, 3]], ["mopping"]),
                self._mode_feature("Point", [1, 3], ["mopping"]),
                self._mode_feature("MultiLineString", [None, [[1, 3], [4, 3]]], ["vacuuming"]),
            ]},
        })
        assert pixel(2, 2) == (30, 30, 30)
        assert pixel(5, 5) == (183, 225, 205)
        assert pixel(2, 3) == (54, 151, 100)

    @pytest.mark.parametrize(("show_live", "map_id"), [(False, "synthetic-map"), (True, "other-map")])
    def test_map_ignores_layers_when_disabled_or_for_another_map(self, hass, show_live, map_id):
        pixel = self._mode_map(hass, {
            "manifest": {"pmap_id": map_id},
            "coverage": self._mode_feature("Polygon", [_square(1, 1, 2)], ["mopping"]),
            "trajectories": self._mode_feature("LineString", [[1, 4], [3, 4]], ["mopping"]),
        }, show_live=show_live, positions=[(1000, 6000, 0), (1400, 6000, 0), (1800, 6000, 0)])
        assert pixel(2, 2) == pixel(2, 4) == (30, 30, 30)
        assert pixel(1.2, 6) == pixel(1.8, 6) == (30, 30, 30)

    @pytest.mark.parametrize(
        ("cycle", "modes", "show_bundle"),
        [("clean", ["vacuuming"], False), (None, ["vacuuming"], False),
         ("none", ["vacuuming"], True), ("none", None, False)],
    )
    def test_fresh_bundle_only_replaces_positions_after_close(
        self, hass, monkeypatch, cycle, modes, show_bundle,
    ):
        entry = _real_entry(hass)
        mission = {"cycle": cycle}
        entry.runtime_data.prime_status_coordinator = SimpleNamespace(data={
            "ro-currentstate": {"cleanMissionStatus": mission},
        })
        entity = img.PrimeRoomsImage("PB", entry, hass)
        entity.async_write_ha_state = MagicMock()
        entity._polygons = {"3": _square(0, 0, 12000)}
        entity._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons=entity._polygons, floor_plan=[],
            borders=[], carpet=[], furniture=[], dock=None,
        )
        clock = SimpleNamespace(monotonic=MagicMock(return_value=0.0))
        monkeypatch.setattr(img, "_time_mod", clock)
        stream = img.PrimeMapImage(MagicMock(), "PB", entry)
        stream._feed_trail(_position((1, 1), (1.4, 1), (1.8, 1)))
        clock.monotonic.return_value = 1.0
        entity._on_live_bundle({
            "trajectories": self._mode_feature("LineString", [[1, 2], [3, 2]], modes),
        })
        pixel = self._mode_pixels(entity)
        assert pixel(2, 2) == ((54, 151, 100) if show_bundle else (30, 30, 30))
        assert pixel(1.2, 1) == ((30, 30, 30) if show_bundle else (120, 200, 255))

        if cycle == "clean":
            # Closing the cycle can be the last push. Publish even if
            # the last ordinary image update was within the throttle window.
            entity._last_live_state_write = clock.monotonic()
            entity._live_dirty = False
            entity._async_refresh_rooms = AsyncMock()
            entity.async_write_ha_state.reset_mock()
            mission["cycle"] = "none"
            entity._on_live_status()
            entity._on_live_status()
            assert entity._live_dirty
            entity.async_write_ha_state.assert_called_once_with()
            entity._async_refresh_rooms.assert_not_called()
            assert self._mode_pixels(entity)(2, 2) == (54, 151, 100)

            # The trail buffer is cleared on the next mission number.
            # The old bundle cannot take over a second time.
            entry.runtime_data.prime_positions.clear()
            clock.monotonic.return_value = 2.0
            stream._feed_trail(_position((1, 1), (1.4, 1), (1.8, 1)))
            entity._on_live_position()
            assert self._mode_pixels(entity)(1.2, 1) == (120, 200, 255)
            assert not entity._prefer_closed_bundle

    @pytest.mark.parametrize("restored", [True, False], ids=["restored", "previous-run"])
    async def test_short_run_keeps_its_trail_when_no_new_bundle_arrives(
        self, hass, monkeypatch, restored,
    ):
        entity, _ = _prime_rooms(
            hass, monkeypatch, map_ids=["m1"], current="m1",
            polygons={"3": _square(0, 0, 12000)},
        )
        del entity._render_image
        entity.async_write_ha_state = MagicMock()
        entry = entity._config_entry
        mission = {"cycle": "clean"}
        entry.runtime_data.prime_status_coordinator = SimpleNamespace(data={
            "ro-currentstate": {"cleanMissionStatus": mission},
        })
        clock = SimpleNamespace(monotonic=MagicMock(return_value=10.0))
        monkeypatch.setattr(img, "_time_mod", clock)
        bundle = {
            "trajectories": self._mode_feature("LineString", [[1, 2], [3, 2]], ["vacuuming"]),
        }
        if restored:
            entity._stored_live_bundle = {"map_id": "m1", "bundle": bundle}
        else:
            entity._on_live_bundle(bundle)
        await entity._async_refresh_rooms()
        assert entity._live_bundle is bundle

        clock.monotonic.return_value = 20.0
        stream = img.PrimeMapImage(MagicMock(), "PB", entry)
        stream._feed_trail(_position((1, 1), (1.4, 1), (1.8, 1)))
        mission["cycle"] = "none"
        pixel = self._mode_pixels(entity)
        assert pixel(2, 2) == (30, 30, 30)
        assert pixel(1.2, 1) == (120, 200, 255)

    def test_without_a_floor_plan_the_rooms_still_render(self):
        root = ET.fromstring(_rooms_image(floor=False)._render_image())
        assert root.find("{*}polygon") is not None


class TestPrimeRoomsRefresh:

    @pytest.mark.asyncio
    async def test_the_users_chosen_map_wins(self, hass, monkeypatch):
        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1", "m2"], current="m1", chosen="m2")
        await r._async_refresh_rooms()
        assert built == ["m2"]

    @pytest.mark.asyncio
    async def test_then_the_map_the_robot_is_on(self, hass, monkeypatch):
        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1", "m2"], current="m2")
        await r._async_refresh_rooms()
        assert built == ["m2"]

    @pytest.mark.asyncio
    async def test_then_the_first_map(self, hass, monkeypatch):
        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1", "m2"], current="gone")
        await r._async_refresh_rooms()
        assert built == ["m1"]

    @pytest.mark.asyncio
    async def test_rooms_are_rendered_and_the_map_versions_remembered(self, hass, monkeypatch):
        r, _b = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1",
                             versions=[{"p2map_id": "m1", "active_p2mapv_id": "v3"}],
                             polygons={"3": _square(0, 0)})
        await r._async_refresh_rooms()
        assert r._image_bytes == b"PNG"
        assert r._config_entry.runtime_data.prime_map_versions == {"m1": "v3"}

    @pytest.mark.asyncio
    async def test_no_maps_or_nothing_to_draw_changes_nothing(self, hass, monkeypatch):
        r, built = _prime_rooms(hass, monkeypatch, map_ids=[])
        await r._async_refresh_rooms()
        assert built == []
        assert getattr(r, "_image_bytes", None) is None
        r2, _b = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1", polygons={})
        await r2._async_refresh_rooms()
        r2._render_image.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failing_version_read_still_draws_the_rooms(self, hass, monkeypatch):
        r, _b = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1", polygons={"3": _square(0, 0)})
        r._config_entry.runtime_data.prime_rest.get_active_map_versions = AsyncMock(side_effect=RuntimeError())
        await r._async_refresh_rooms()
        assert r._image_bytes == b"PNG"


class TestZoneLayer:

    def test_zones_are_outlined_never_filled(self):
        draw = MagicMock()
        layer = {"features": [
            {"geometry": {"coordinates": [[(0, 0), (1, 0), (1, 1)]]}},
            {"geometry": {"coordinates": [[("x", 0), (1, 0), (1, 1)]]}},   # unreadable ring: skipped
            {"geometry": {"coordinates": [[(0, 0), (1, 1)]]}},             # two points: not a polygon
            {"geometry": None}]}
        img.PrimeRoomsImage._draw_zone_layer(draw, lambda x, y: (int(x), int(y)), layer, outline=(1, 2, 3))
        assert draw.polygon.call_count == 1
        _args, kwargs = draw.polygon.call_args
        assert kwargs == {"outline": (1, 2, 3), "width": 1}, "outline only, no fill"


class TestPrimeRoomsStart:

    @pytest.mark.asyncio
    async def test_a_stored_live_bundle_is_loaded_and_signals_are_followed(self, hass, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        store = MagicMock(async_load=AsyncMock(return_value={"bundle": {"coverage": None}, "plan": "x"}))
        monkeypatch.setattr(img, "Store", lambda *a, **k: store)
        entry = _real_entry(hass)
        r = img.PrimeRoomsImage("PB", entry, hass, include_live=True)
        r.hass = hass
        r._async_refresh_rooms = AsyncMock()
        r.async_on_remove = MagicMock()
        await r.async_added_to_hass()
        assert r._stored_live_bundle == {"bundle": {"coverage": None}, "plan": "x"}
        r._async_refresh_rooms.assert_awaited_once()
        assert r.async_on_remove.call_count >= 2


class TestPrimeRoomsFlushOnRemove:
    """4.6.13: the live bundle is saved five seconds delayed and the
    entity never wrote it on removal -- a reload could land the old
    bundle last (independent review, 28.11.)."""

    @pytest.mark.asyncio
    async def test_the_pending_bundle_is_written_when_the_entity_goes(self, hass):
        entry = _real_entry(hass)
        r = img.PrimeRoomsImage("PB", entry, hass, include_live=True)
        r.hass = hass
        r._live_bundle_store = MagicMock(async_save=AsyncMock())
        r._current_map_id = "m1"
        r._live_bundle = {}
        await r.async_will_remove_from_hass()
        r._live_bundle_store.async_save.assert_awaited_once()
        assert r._live_bundle_store.async_save.call_args.args[0]["map_id"] == "m1"

    @pytest.mark.asyncio
    async def test_nothing_is_written_without_a_map(self, hass):
        entry = _real_entry(hass)
        r = img.PrimeRoomsImage("PB", entry, hass, include_live=True)
        r.hass = hass
        r._live_bundle_store = MagicMock(async_save=AsyncMock())
        r._current_map_id = None
        await r.async_will_remove_from_hass()
        r._live_bundle_store.async_save.assert_not_awaited()


class TestLiveZonesBelongToTheirMap:
    """Zone layers come from the live bundle only when it belongs to the
    map being drawn; a bundle from the other floor would draw its zones
    here."""

    def _render(self, bundle_map):
        from custom_components.roomba_plus.const import CONF_MAP_CLEAN_ZONES

        live_layer = {"features": ["live"]}
        stored_layer = {"features": ["stored"]}
        r = _rooms_image(live={"manifest": {"pmap_id": bundle_map} if bundle_map else "odd",
                               "cleanZones": live_layer})
        r._floor_plan = PrimeFloorPlan(
            room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[], furniture=[],
            dock=None, zone_layers={"cleanZones": stored_layer}, zone_polygons={}, p2map_id="m1")
        r._config_entry.options = {CONF_MAP_CLEAN_ZONES: True}
        r._draw_zone_layer = MagicMock()
        r._render_image()
        layers = [c.args[2] for c in r._draw_zone_layer.call_args_list]
        return live_layer in layers, stored_layer in layers

    def test_a_bundle_from_this_map_supplies_the_zones(self):
        assert self._render("m1") == (True, False)

    def test_a_bundle_from_another_map_does_not(self):
        assert self._render("m2") == (False, True)

    def test_a_bundle_that_names_no_map_is_trusted(self):
        assert self._render(None) == (True, False)


class TestLiveBundleFetch:

    @pytest.mark.asyncio
    async def test_a_bundle_is_parsed_off_the_loop_and_dispatched(self, hass, monkeypatch):
        from roombapy_prime.models import map_bundle

        parsed = {"manifest": {"pmap_id": "m1"}}
        monkeypatch.setattr(map_bundle, "parse_map_bundle", lambda raw: parsed)
        sent = []
        monkeypatch.setattr(img, "async_dispatcher_send", lambda _h, signal, *a: sent.append((signal, a)))
        msg = MapUpdateMessage(livemap_url="https://x/bundle", livemap_url_raw=None, timestamp=0)
        m, _e = _prime_map(hass, monkeypatch, [[msg], asyncio.CancelledError()])
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        bundle_signals = [a for s, a in sent if "bundle" in s]
        assert bundle_signals and bundle_signals[0][0] == parsed

    @pytest.mark.asyncio
    async def test_a_failing_bundle_download_is_recorded_and_the_stream_goes_on(self, hass, monkeypatch):
        from roombapy_prime.models import map_bundle

        monkeypatch.setattr(map_bundle, "parse_map_bundle", MagicMock(side_effect=ValueError("corrupt")))
        failures = []
        monkeypatch.setattr(img, "record_failure", lambda what, *a: failures.append(what))
        sent = []
        monkeypatch.setattr(img, "async_dispatcher_send", lambda _h, signal, *a: sent.append(signal))
        bad = MapUpdateMessage(livemap_url="https://x/bundle", livemap_url_raw=None, timestamp=0)
        pos = _position((1.0, 1.0))
        m, entry = _prime_map(hass, monkeypatch, [[bad, pos], asyncio.CancelledError()])
        with pytest.raises(asyncio.CancelledError):
            await m._async_watch_live_map()
        assert "live bundle fetch" in failures
        assert entry.runtime_data.prime_positions, "the position after the bad bundle still arrived"


class TestPolicyZonesFollowTheOptions:

    def _drawn(self, keepout, nomop):
        from custom_components.roomba_plus.const import CONF_MAP_KEEPOUT_ZONES, CONF_MAP_NOMOP_ZONES

        feats = [{"properties": {"type": t}, "geometry": {"coordinates": []}}
                 for t in ("KeepOutZone", "NoMopZone", "SomethingNew")]
        r = _rooms_image(live={"manifest": {}, "policyZones": {"features": feats}})
        r._floor_plan = PrimeFloorPlan(room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[],
                                       furniture=[], dock=None, zone_layers={}, zone_polygons={}, p2map_id="")
        r._config_entry.options = {CONF_MAP_KEEPOUT_ZONES: keepout, CONF_MAP_NOMOP_ZONES: nomop}
        r._draw_zone_layer = MagicMock()
        r._render_image()
        return sorted(c.args[2]["features"][0]["properties"]["type"]
                      for c in r._draw_zone_layer.call_args_list
                      if isinstance(c.args[2], dict) and c.args[2].get("features")
                      and isinstance(c.args[2]["features"][0], dict))

    @pytest.mark.parametrize("keepout,nomop,shown", [
        (True, True, ["KeepOutZone", "NoMopZone", "SomethingNew"]),
        (True, False, ["KeepOutZone"]),
        (False, True, ["NoMopZone"]),
        (False, False, []),
    ])
    def test_each_type_follows_its_switch_and_unknown_types_need_both(self, keepout, nomop, shown):
        assert self._drawn(keepout, nomop) == shown


class TestPrimeBorderInteriorRendering:
    """Bundle border interior rings reach the existing outline renderer."""

    @staticmethod
    async def _render(hass, *, include_hole=True, floor_plan=False, include_live=False,
                      second_component=False):
        import tarfile
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        def ring(x, y, size):
            return [[x, y], [x + size, y], [x + size, y + size],
                    [x, y + size], [x, y]]
        outer, hole = ring(0, 0, 12), ring(3, 3, 2)
        components = [[outer, hole] if include_hole else [outer]]
        if second_component:
            other = [ring(14, 0, 4)]
            if include_hole:
                other.append(ring(15, 1, 2))
            components.append(other)
        parsed = {
            "rooms": {"features": [{"id": "synthetic-room",
                "geometry": {"type": "Polygon", "coordinates": [outer]},
                "properties": {"name": "Synthetic room"}}]},
            "borders": {"type": "Feature", "geometry": {
                "type": "MultiPolygon", "coordinates": components}},
        }
        if floor_plan:
            parsed["floorPlan"] = {"features": [{"geometry": {
                "type": "MultiLineString", "coordinates": [
                    [[8, 0], [8, 4]], [[8, 6], [8, 12]]]} }]}
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name, content in parsed.items():
                raw = json.dumps(content).encode()
                member = tarfile.TarInfo(name + ".geojson")
                member.size = len(raw)
                tar.addfile(member, io.BytesIO(raw))
        robot = SimpleNamespace(
            get_map_geojson_link=AsyncMock(return_value={"map_url": "https://example.invalid/map"}),
            download_map_bundle=AsyncMock(return_value=archive.getvalue()),
        )
        entry = MockConfigEntry(domain="roomba_plus", title="Synthetic robot", data={})
        entry.runtime_data = SimpleNamespace(prime_robot=robot, prime_rest=robot, prime_positions=[],
            prime_serial_info=None, prime_status_coordinator=None)
        plan = await prime_room_map.async_build_prime_floor_plan(entry, "synthetic-map", "v1")
        entity = img.PrimeRoomsImage("0123456789ABCDEF", entry, hass, include_live=include_live)
        entity._show_live_overlay = False
        entity._floor_plan = plan
        entity._polygons = plan.room_polygons
        entity._names = plan.room_names
        picture = entity._render_image()
        robot.download_map_bundle.assert_awaited_once()
        return entity, picture

    @staticmethod
    def _pixel(entity, png, x, y):
        point = entity._renderer._mm_to_px_fit(x * 1000, y * 1000)
        return _decode(png).convert("RGB").getpixel(tuple(round(v) for v in point))

    @pytest.mark.parametrize("include_live", [False, True])
    @pytest.mark.parametrize("floor_plan", [False, True])
    async def test_interior_boundary_is_visible_and_room_fill_is_not_erased(self, hass, include_live, floor_plan):
        entity, picture = await self._render(hass, include_live=include_live, floor_plan=floor_plan)
        baseline, old_picture = await self._render(
            hass, include_hole=False, include_live=include_live, floor_plan=floor_plan,
        )
        if include_live:
            svg, old_svg = ET.fromstring(picture), ET.fromstring(old_picture)
            borders = svg.findall("{*}polygon[@stroke='#5a5a5a']")
            old_borders = old_svg.findall("{*}polygon[@stroke='#5a5a5a']")
            assert len(borders) == len(old_borders) + 1
            assert all(border.attrib["fill"] == "none" for border in borders)
            assert svg.find("{*}polygon").attrib == old_svg.find("{*}polygon").attrib
        else:
            assert self._pixel(entity, picture, 3, 4) == (90, 90, 90)
            assert self._pixel(baseline, old_picture, 3, 4) != (90, 90, 90)
            assert self._pixel(entity, picture, 4, 4) == self._pixel(baseline, old_picture, 4, 4)
            if floor_plan:
                assert self._pixel(entity, picture, 8, 2) == image_common.ROOMS_MAP_WALL
                assert self._pixel(entity, picture, 8, 5) == self._pixel(baseline, old_picture, 8, 5)
        assert entity.extra_state_attributes == baseline.extra_state_attributes
        assert entity._polygons == baseline._polygons
        assert entity._floor_plan.floor_plan == baseline._floor_plan.floor_plan

    async def test_all_border_components_are_outlined_without_joining_them(self, hass):
        entity, png = await self._render(hass, second_component=True)
        assert self._pixel(entity, png, 3, 4) == (90, 90, 90)
        assert self._pixel(entity, png, 15, 2) == (90, 90, 90)
        assert self._pixel(entity, png, 13, 2) == (30, 30, 30)


class TestTheFloorPlanOfEachPrimeMap:
    """4.6.0, A7 (d): a floor plan per stored map on Prime as well."""

    SQUARE = [(0.0, 0.0), (4000.0, 0.0), (4000.0, 3000.0), (0.0, 3000.0)]

    @staticmethod
    def _entry(versions):
        from types import SimpleNamespace

        from custom_components.roomba_plus.models import ConnectionType

        entry = entry_mock()
        entry.entry_id = "E1"
        entry.options = {}
        data = entry.runtime_data
        data.connection_type = ConnectionType.CLOUD_ONLY
        data.blid = "0123456789ABCDEF"
        data.prime_map_versions = {}
        data.prime_robot = SimpleNamespace(
            get_active_map_versions=AsyncMock(side_effect=versions)
            if isinstance(versions, Exception)
            else AsyncMock(return_value=versions),
        )
        data.prime_rest = data.prime_robot
        return entry

    async def _setup(self, entry, hass=None):
        created: list = []
        with patch.object(img, "async_remove_deleted_floor_plans") as removed:
            plans = await img._async_prime_floor_plans(hass or MagicMock(), entry)
        created.extend(plans)
        return created, removed

    @pytest.mark.asyncio
    async def test_one_per_map_disabled(self):
        entry = self._entry([
            {"p2map_id": "MAP-1", "name": "Ground floor", "active_p2mapv_id": "V1"},
            {"p2map_id": "MAP-2", "active_p2mapv_id": "V7"},
        ])
        created, removed = await self._setup(entry)
        assert [type(e).__name__ for e in created] == ["PrimeFloorPlanImage"] * 2
        first, second = created
        assert first.unique_id == "roomba_plus_0123456789ABCDEF_floor_plan_MAP-1"
        assert first.entity_registry_enabled_default is False
        assert first.translation_placeholders == {"map": "Ground floor"}
        assert second.translation_placeholders == {"map": "MAP-2"}
        assert removed.call_args.args[3] == {"MAP-1", "MAP-2"}
        assert entry.runtime_data.prime_map_versions == {"MAP-1": "V1", "MAP-2": "V7"}

    @pytest.mark.asyncio
    async def test_no_list_no_plans_and_nothing_removed(self):
        for versions in (RuntimeError("cloud down"), []):
            created, removed = await self._setup(self._entry(versions))
            assert created == []
            removed.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_draws_the_rooms_once_per_version(self):
        import io

        from PIL import Image

        from custom_components.roomba_plus import prime_room_map
        from custom_components.roomba_plus.prime_room_map import PrimeFloorPlan

        entry = self._entry([{"p2map_id": "MAP-1", "name": "Ground floor", "active_p2mapv_id": "V1"}])
        (entity,), _ = await self._setup(entry)
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))
        entity.hass = hass
        rooms = AsyncMock(return_value=({"10": list(self.SQUARE)}, {"10": "Kitchen"}, {}))
        bundle = AsyncMock(return_value=PrimeFloorPlan(
            room_names={"10": "Küche", "11": "Hall"},
            room_polygons={"11": [(4000.0, 0.0), (6000.0, 0.0), (6000.0, 3000.0)]},
            floor_plan=[], borders=[], carpet=[], furniture=[], dock=None,
        ))
        with patch.object(img, "async_build_prime_room_polygons", rooms), \
                patch.object(img, "async_build_prime_floor_plan", bundle):
            png = await entity.async_image()
            again = await entity.async_image()
            entry.runtime_data.prime_map_versions = {"MAP-1": "V2"}
            await entity.async_image()
        picture = Image.open(io.BytesIO(png)).convert("RGB")
        assert picture.size == (600, 600)
        assert again == png
        assert rooms.await_count == 2
        assert bundle.await_args_list[0].args[2] == "V1"
        assert bundle.await_args_list[1].args[2] == "V2"
        assert entity.extra_state_attributes["room_count"] == 2
        # Bundle names win, bundle outlines fill in.
        assert entity._rooms[2] == {"10": "Küche", "11": "Hall"}

    @pytest.mark.asyncio
    async def test_a_new_version_is_a_new_picture(self):
        entry = self._entry([{"p2map_id": "MAP-1", "active_p2mapv_id": "V1"}])
        (entity,), _ = await self._setup(entry)
        entity._shown_version = "V1"
        entity.async_write_ha_state = MagicMock()
        before = entity._attr_image_last_updated
        entity._on_map_refresh()
        entity.async_write_ha_state.assert_not_called()
        entry.runtime_data.prime_map_versions = {"MAP-1": "V2"}
        entity._on_map_refresh()
        entity.async_write_ha_state.assert_called_once()
        assert entity._shown_version == "V2"
        assert entity._attr_image_last_updated >= before
        assert entity.available is True

    @pytest.mark.asyncio
    async def test_built_by_the_prime_image_platform(self):
        from custom_components.roomba_plus.image_prime import PrimeFloorPlanImage

        entry = self._entry([{"p2map_id": "MAP-1", "active_p2mapv_id": "V1"}])
        created: list = []
        from custom_components.roomba_plus import image

        with patch.object(img, "async_remove_deleted_floor_plans"):
            await image.async_setup_entry(MagicMock(), entry, created.extend)
        assert any(isinstance(e, PrimeFloorPlanImage) for e in created)


class TestPrimeRoomsMapVersion:
    """#284 (@NHastings2): the shadow names the version `p2mapv_id`. Read
    as `active_p2mapv_id` it was always None, and every image request
    rebuilt the rooms and the floor plan from the cloud."""

    @staticmethod
    def _shadow(r, version="261206T163253.630"):
        coordinator = MagicMock()
        coordinator.data = {"ro-currentstate": {"p2maps": [{"p2map_id": "m1", "p2mapv_id": version}]}}
        r._config_entry.runtime_data.prime_status_coordinator = coordinator
        r._config_entry.runtime_data.prime_selected_map_id = None

    @pytest.mark.asyncio
    async def test_an_unchanged_map_is_built_once(self, hass, monkeypatch):
        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1")
        self._shadow(r)
        await r._async_refresh_if_map_changed()
        await r._async_refresh_if_map_changed()
        assert built == ["m1"]
        self._shadow(r, "261207T080000.000")
        await r._async_refresh_if_map_changed()
        assert built == ["m1", "m1"], "a new version is fetched"

    @pytest.mark.asyncio
    async def test_requests_at_once_wait_for_one_refresh(self, hass, monkeypatch):
        """Four images of one dashboard load ran four refreshes."""
        import asyncio

        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1")
        self._shadow(r)
        build = img.async_build_prime_room_polygons

        async def slow_cloud(entry, map_id):
            await asyncio.sleep(0.01)   # the cloud answers while others ask
            return await build(entry, map_id)

        monkeypatch.setattr(img, "async_build_prime_room_polygons", slow_cloud)
        await asyncio.gather(*(r._async_refresh_if_map_changed() for _ in range(4)))
        assert built == ["m1"]


class TestPrimeRoomsMapVersionReview483:
    """Review of 4.8.2 (P4, P8)."""

    @pytest.mark.asyncio
    async def test_an_undrawn_version_is_tried_again_after_a_minute(self, hass, monkeypatch):
        """P4: a refresh that drew nothing counted as drawn, and the old
        picture stayed until the next version; tried on every request it
        would bring #284 back."""
        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1")
        TestPrimeRoomsMapVersion._shadow(r)
        now = [1000.0]
        monkeypatch.setattr(img._time_mod, "monotonic", lambda: now[0])
        await r._async_refresh_if_map_changed()      # empty map: not drawn
        await r._async_refresh_if_map_changed()      # within the minute: no call
        assert built == ["m1"]
        now[0] += img.UNDRAWN_RETRY_S + 1
        await r._async_refresh_if_map_changed()
        assert built == ["m1", "m1"]

    @pytest.mark.asyncio
    async def test_without_a_version_waiters_take_the_refresh_that_ran(self, hass, monkeypatch):
        """P8: with no version every waiter refreshed again, in turn."""
        import asyncio

        r, built = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1",
                                polygons={"3": _square(0, 0)})
        build = img.async_build_prime_room_polygons

        async def slow_cloud(entry, map_id):
            await asyncio.sleep(0.01)
            return await build(entry, map_id)

        monkeypatch.setattr(img, "async_build_prime_room_polygons", slow_cloud)
        await asyncio.gather(*(r._async_refresh_if_map_changed() for _ in range(4)))
        assert built == ["m1"]


class TestPrimeRoomsDelivery:
    @pytest.mark.asyncio
    async def test_prime_rooms_redraw_only_when_live_data_changed(self, hass):
        r = _rooms_image()
        r.hass = hass
        r._async_refresh_if_map_changed = AsyncMock()
        r._image_bytes = b"cached"
        r._live_dirty = False
        assert await r.async_image() == b"cached"
        r._live_dirty = True
        r._render_image = MagicMock(return_value=b"fresh")
        assert await r.async_image() == b"fresh"
        assert r._live_dirty is False

    @pytest.mark.parametrize("fails", [False, True])
    async def test_prime_rooms_keep_pending_redraws(self, hass, monkeypatch, fails):
        entity, _ = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1")
        entity._polygons = {"3": _square(0, 0)}
        entity._async_refresh_if_map_changed = AsyncMock()
        entity._live_dirty = True

        async def render(_render_image):
            if fails:
                raise OSError("renderer unavailable")
            entity._live_dirty = True
            return b"image"

        monkeypatch.setattr(hass, "async_add_executor_job", render)
        if fails:
            with pytest.raises(OSError, match="renderer unavailable"):
                await entity.async_image()
        else:
            assert await entity.async_image() == b"image"
        assert entity._live_dirty



@pytest.mark.asyncio
async def test_each_zone_is_noted_under_the_room_it_lies_in(hass, monkeypatch):
    """Card I20: the zone select lists a zone under its room, as on
    Classic. A zone in no room is left out."""
    floor = PrimeFloorPlan(
        room_names={"200": "Rug", "201": "Porch"}, room_polygons={}, floor_plan=[],
        borders=[], carpet=[], furniture=[], dock=None, zone_layers={},
        zone_polygons={"200": _square(100, 100), "201": _square(9000, 9000)}, p2map_id="m1",
    )
    r, _b = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1",
                         versions=[{"p2map_id": "m1", "active_p2mapv_id": "v3"}],
                         polygons={"3": _square(0, 0, 4000)}, floor=floor)
    r._config_entry.runtime_data.prime_room_names = {}
    r._config_entry.runtime_data.prime_zone_rooms = {}

    await r._async_refresh_rooms()

    assert r._config_entry.runtime_data.prime_zone_rooms == {"m1": {"Rug": "R3"}}


class TestTheRoomsMapHandsItsOutlinesOn:
    """4.8-9: the room area sensors read what the rooms map read."""

    @pytest.mark.asyncio
    async def test_outlines_and_a_signal_once_per_change(self, hass, monkeypatch):
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        from custom_components.roomba_plus.const import prime_room_outlines_signal

        square = [(0, 0), (1000, 0), (1000, 1000), (0, 1000)]
        r, _ = _prime_rooms(hass, monkeypatch, map_ids=["m1"], current="m1",
                            polygons={"7": square})
        heard = []
        async_dispatcher_connect(hass, prime_room_outlines_signal("PB"), lambda: heard.append(1))
        await r._async_refresh_rooms()
        await r._async_refresh_rooms()
        await hass.async_block_till_done()
        assert r._config_entry.runtime_data.prime_room_outlines == {"7": ("R7", square)}
        assert heard == [1]
        # And the map they are of (review 4.8, C10).
        assert r._config_entry.runtime_data.prime_room_outlines_map == "m1"
        # The same outlines on another map are a change (review round 2, F2).
        r._publish_room_outlines({"7": square}, {"7": "R7"}, "m2")
        await hass.async_block_till_done()
        assert heard == [1, 1]
        assert r._config_entry.runtime_data.prime_room_outlines_map == "m2"


class TestTheChosenMapIsShownAtOnce:
    """#321 (@arielgr on 4.9.1b8): after the map select changed, the rooms
    map stayed on the old floor until something asked for its picture."""

    ROOMS = {"MAP-1": {"10": "Kitchen"}, "MAP-2": {"10": "Bedroom", "14": "Office"}}

    async def _setup(self, hass, monkeypatch, *, listed=("MAP-1", "MAP-2")):
        from custom_components.roomba_plus import image_prime as ip
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.select_prime import PrimeMapSelect

        rest = SimpleNamespace(
            get_active_map_versions=AsyncMock(return_value=[
                {"p2map_id": m, "name": f"Floor {m[-1]}", "active_p2mapv_id": "V1"}
                for m in self.ROOMS]),
            get_map_region_names=AsyncMock(side_effect=lambda m, _v: self.ROOMS[m]),
            get_map_region_ids=AsyncMock(side_effect=lambda m, _v: list(self.ROOMS[m])),
        )
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=MagicMock(), prime_rest=rest,
            connection_type=ConnectionType.CLOUD_ONLY)
        data.prime_status_coordinator = SimpleNamespace(
            async_add_listener=lambda _cb: lambda: None,
            data={"ro-currentstate": {
                "cleanMissionStatus": {"p2mapId": "MAP-1"},
                "p2maps": [{"p2map_id": m, "p2mapv_id": "V1"} for m in listed]}})
        entry = SimpleNamespace(
            entry_id="E", title="P", runtime_data=data, options={}, data={},
            add_update_listener=lambda _cb: lambda: None)
        self.drawn = []
        self.gate = asyncio.Event()
        self.gate.set()
        ring = [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0)]

        async def polygons(_entry, map_id):
            self.drawn.append(map_id)
            await self.gate.wait()
            return dict.fromkeys(self.ROOMS[map_id], ring), dict(self.ROOMS[map_id]), {}

        async def plan(_entry, map_id, _version):
            return PrimeFloorPlan(
                room_names={}, room_polygons={}, floor_plan=[], borders=[], carpet=[],
                furniture=[], dock=None, p2map_id=map_id)

        monkeypatch.setattr(ip, "async_build_prime_room_polygons", polygons)
        monkeypatch.setattr(ip, "async_build_prime_floor_plan", plan)
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        image = ip.PrimeRoomsImage(data.blid, entry, hass)
        select = PrimeMapSelect(data.blid, entry)
        written = []
        for entity in (image, select):
            entity.hass = hass
        monkeypatch.setattr(select, "async_write_ha_state", lambda: None)
        monkeypatch.setattr(image, "async_write_ha_state", lambda: written.append(
            (sorted(image.extra_state_attributes["rooms"]), image.image_last_updated)))
        return image, select, written

    # The robot's own list may not name the map that was chosen.
    @pytest.mark.parametrize("listed", [("MAP-1", "MAP-2"), ("MAP-1",)])
    async def test_nobody_has_to_ask_for_the_picture(self, hass, monkeypatch, listed):
        image, select, written = await self._setup(hass, monkeypatch, listed=listed)
        await image.async_added_to_hass()
        await select._async_load_names()
        before = image.image_last_updated

        await select.async_select_option("Floor 2")
        await hass.async_block_till_done()
        rooms, updated = written[-1]
        assert rooms == ["10", "14"]
        assert updated > before
        # The dashboard fetches the picture now: nothing is read again.
        reads = list(self.drawn)
        await image.async_image()
        assert self.drawn == reads == ["MAP-1", "MAP-2"]

        await select.async_select_option(select.FOLLOW_ROBOT)
        await hass.async_block_till_done()
        assert written[-1][0] == ["10"]

    async def test_a_choice_during_a_refresh_is_drawn_after_it(self, hass, monkeypatch):
        image, select, written = await self._setup(hass, monkeypatch)
        await image.async_added_to_hass()
        await select._async_load_names()
        self.gate.clear()
        asked = hass.async_create_task(image.async_image())
        await asyncio.sleep(0)
        await select.async_select_option("Floor 2")
        self.gate.set()
        await asked
        await hass.async_block_till_done()
        assert self.drawn[-1] == "MAP-2"
        assert written[-1][0] == ["10", "14"]

    async def test_the_choice_restored_at_start_is_drawn(self, hass, monkeypatch):
        """The select may load after the picture was drawn."""
        image, select, written = await self._setup(hass, monkeypatch)
        await image.async_added_to_hass()
        select._restore = "Floor 2"
        await select._async_load_names()
        await hass.async_block_till_done()
        assert written[-1][0] == ["10", "14"]
