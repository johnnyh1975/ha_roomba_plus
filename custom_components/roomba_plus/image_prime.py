"""The map images of Prime robots: the live map, the rooms map and the floor plan of
each map. image.py sets them up; image_common.py has what Classic shares.

Why: docs/development/map-pictures.md
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import datetime
import io
import logging
import math
import sys
import time as _time_mod
from datetime import datetime as dt_datetime
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_MAP_CLEAN_ZONES,
    CONF_MAP_KEEPOUT_ZONES,
    CONF_MAP_NOMOP_ZONES,
    CONF_MAP_ROOM_LABELS,
    CONF_MAP_ROTATION,
    DEFAULT_MAP_ROOM_LABELS,
    DEFAULT_MAP_ROTATION,
    DEFAULT_MAP_ZONES,
    DOMAIN,
    prime_room_outlines_signal,
)
from .entity import IRobotEntity
from .geometry_utils import room_of_zone
from .image_common import (
    _MAP_STORAGE_VERSION,
    MAP_ATTRIBUTES_NOT_RECORDED,
    ROOM_FILL_PALETTE,
    ROOMS_MAP_CANVAS,
    ROOMS_MAP_LABEL_STROKE,
    ROOMS_MAP_WALL,
    _draw_polygon_walls,
    _wall_and_door_mm,
    async_remove_deleted_floor_plans,
    render_floor_plan_png,
)
from .map_renderer import (
    LABEL_FONT,
    MapRenderer,
    RendererConfig,
    label_font,
)
from .models import RoombaConfigEntry, prime_names_on_map
from .prime_coordinator import note_stream
from .prime_room_map import (
    METRES_TO_MM,
    SIGNAL_PRIME_MAP_CHOSEN,
    SIGNAL_PRIME_ROOM_NAMES,
    PrimeFloorPlan,
    async_build_prime_floor_plan,
    async_build_prime_room_polygons,
    async_read_prime_map_names,
    prime_calibration_points,
)
from .room_layout import (
    polygon_walls,
)
from .structural_failures import record_failure, record_success
from .prime_rest import prime_rest

_LOGGER = logging.getLogger(__name__)


#: Enough for several missions (one had 904), for a robot that runs all day.
_MAX_PRIME_POSITIONS = 5000

#: How long to wait before a version that gave no picture is read again.
UNDRAWN_RETRY_S = 60.0


#: From the image that listens to the live map to those that draw.
#: Why: docs/development/map-pictures.md#the-live-map-has-two-streams
_SIGNAL_PRIME_LIVE_BUNDLE = "roomba_plus_prime_live_bundle_{}"


_SIGNAL_PRIME_LIVE_POSITION = "roomba_plus_prime_live_position_{}"


_LIVE_MAP_STATE_UPDATE_INTERVAL = 2.0


_LIVE_BUNDLE_STORAGE_VERSION = 1


_LIVE_BUNDLE_SAVE_DELAY_SECONDS = 5


_LIVE_BUNDLE_LAYERS = ("coverage", "trajectories", "hazard")


# In the order they are drawn: the more exact one on top.
_PRIME_COVERAGE_COLORS = {
    "unknown": (120, 190, 145),
    "vacuuming": (183, 225, 205),
    "mopping": (207, 227, 252),
    "combo": (212, 239, 246),
}


_PRIME_TRAJECTORY_COLORS = {
    "unknown": (80, 150, 235),
    "traveling": (130, 139, 142),
    "vacuuming": (54, 151, 100),
    "mopping": (22, 128, 228),
    "combo": (41, 139, 168),
}


def _prime_map_features(layer: Any) -> list[dict[str, Any]]:
    """The features of a collection, or a single one."""
    if not isinstance(layer, dict):
        return []
    if layer.get("type") == "Feature":
        return [layer]
    features = layer.get("features")
    if not isinstance(features, list):
        return []
    return [feature for feature in features if isinstance(feature, dict)]


def _prime_map_mode(feature: dict[str, Any]) -> str:
    """The cleaning mode a shape names, not that of the command."""
    properties = feature.get("properties")
    modes = properties.get("operatingModes") if isinstance(properties, dict) else None
    if not isinstance(modes, list):
        return "unknown"
    if "vacuuming" in modes:
        return "combo" if "mopping" in modes else "vacuuming"
    if "mopping" in modes:
        return "mopping"
    return "traveling" if modes == ["traveling"] else "unknown"


def _prime_map_points(
    coordinates: Any, minimum: int, metres_to_mm: float,
) -> list[tuple[float, float]]:
    try:
        points = [(float(x) * metres_to_mm, float(y) * metres_to_mm) for x, y in coordinates]
    except (TypeError, ValueError, OverflowError):
        return []
    if len(points) < minimum or not all(math.isfinite(x) and math.isfinite(y) for x, y in points):
        return []
    return points


#: Writes once for many pictures, and well before anyone restarts.
_MAP_SAVE_DELAY_SECONDS = 60


def _prime_bundle_paths(layer: Any) -> list[tuple[str, list[tuple[float, float]]]]:
    """The ways of a layer in mm, each with its mode."""
    bundle_paths: list[tuple[str, list[tuple[float, float]]]] = []
    for feature in _prime_map_features(layer):
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            continue
        kind = geometry.get("type")
        coordinates = geometry.get("coordinates")
        if kind == "LineString" or kind is None:
            paths = [coordinates]
        elif kind == "MultiLineString" and isinstance(coordinates, list):
            paths = coordinates
        else:
            continue
        mode = _prime_map_mode(feature)
        for path in paths:
            points = _prime_map_points(path, 2, METRES_TO_MM)
            if points:
                bundle_paths.append((mode, points))
    return bundle_paths


@dataclasses.dataclass(frozen=True, slots=True)
class _RoomsCanvas:
    """The picture being drawn, and the transform from map to picture."""

    img: Any
    draw: Any
    #: mm to pixels.
    to_px: Any
    mm_per_px: float


def _prime_map_storage_key(entry_id: str) -> str:
    """Holds a picture, unlike the Classic one."""
    return f"{DOMAIN}_prime_map_{entry_id}"


class PrimeMapImage(IRobotEntity, ImageEntity):
    """iRobot's own picture of the running mission, and the listener to the live map: it
    passes positions and bundles on to the maps that draw.

    Why: docs/development/map-pictures.md#the-live-map-has-two-streams
    """

    _attr_translation_key = "raw_map"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # The other maps depend on it, so it is enabled from the start.
    _attr_entity_registry_enabled_default = True
    _attr_content_type = "image/png"

    def __init__(self, prime_robot: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)
        self._prime_robot = prime_robot
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_map"
        self._png_bytes: bytes | None = None
        self._map_stored_at: str | None = None
        self._map_store: Store[dict[str, Any]] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        # For the diagnostics. Start anew with each reload.
        # Why: docs/development/map-pictures.md#the-live-map-has-two-streams
        config_entry.runtime_data.live_map_stats = {
            "updates_received": 0,
            "position_messages": 0,
            "position_points": 0,
            #: What was taken, and what was not.
            "trail_points_added": 0,
            "trail_skipped_no_point": 0,
            "trail_skipped_no_xy": 0,
            #: When nothing arrived at all, unlike decode_failed.
            "watch_failures": 0,
            "last_watch_error": None,
            "watch_retry_backoff_s": None,
            "decode_ok": 0,
            "decode_failed": 0,
            "last_error": None,
            "last_payload_prefix_hex": None,
        }
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        await self._async_restore_png()
        self.async_update_token()
        # Bound to the entry, so it also ends with it.
        self._watch_task = self._config_entry.async_create_background_task(
            self.hass,
            self._async_watch_live_map(),
            name=f"roomba_plus_prime_live_map_{self._blid}",
        )

    def _live_map_stats(self) -> dict[str, Any]:
        """The counters, made when first needed."""
        data = self._config_entry.runtime_data
        if data.live_map_stats is None:
            data.live_map_stats = {}
        return data.live_map_stats

    def _feed_trail(self, message: Any) -> None:
        """Collect the positions, which come in metres and radians, for the maps that draw.
        Counts what is really taken.

        Why: docs/development/map-pictures.md#the-live-map-has-two-streams
        """

        data = self._config_entry.runtime_data
        stats = self._live_map_stats()
        try:
            for sample in getattr(message, "updates", None) or []:
                # `point` is a tuple (x, y).
                point = getattr(sample, "point", None)
                if point is None:
                    # Said once: some robots never send a position, and their map does not move.
                    _skipped = stats.get("trail_skipped_no_point", 0)
                    if _skipped == 0:
                        _LOGGER.debug(
                            "Live map: this robot published no position "
                            "with its status — the map image cannot "
                            "advance. Robots reporting cap.pose=2 do "
                            "not publish one at all",
                        )
                    stats["trail_skipped_no_point"] = (
                        _skipped + 1
                    )
                    continue
                try:
                    x_m, y_m = point
                except (TypeError, ValueError):
                    stats["trail_skipped_no_xy"] = (
                        stats.get("trail_skipped_no_xy", 0) + 1
                    )
                    continue
                if x_m is None or y_m is None:
                    stats["trail_skipped_no_xy"] = (
                        stats.get("trail_skipped_no_xy", 0) + 1
                    )
                    continue
                orientation_rad = getattr(sample, "orientation", None) or 0.0
                stats["trail_points_added"] = stats.get("trail_points_added", 0) + 1
                record_success("live trail points")
                data.prime_positions.append((
                    float(x_m) * METRES_TO_MM,
                    float(y_m) * METRES_TO_MM,
                    math.degrees(float(orientation_rad)),
                ))
                if len(data.prime_positions) == 1:
                    data.prime_trail_started_at = _time_mod.monotonic()
            # The oldest go first.
            if len(data.prime_positions) > _MAX_PRIME_POSITIONS:
                del data.prime_positions[:-_MAX_PRIME_POSITIONS]
        except Exception:  # noqa: BLE001
            record_failure("live trail points", "appending a position")
            _LOGGER.debug("Prime map: could not add live positions", exc_info=True)

    async def async_will_remove_from_hass(self) -> None:
        # Why: docs/development/map-pictures.md#a-listener-is-closed-not-just-cancelled
        if self._watch_task is not None:
            self._watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watch_task

        # Write now, so nothing is written over what the next instance loads.
        if self._map_store is not None and self._png_bytes:
            try:
                await self._map_store.async_save(self._map_save_payload())
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Prime map: flush on removal failed", exc_info=True)

    async def _async_watch_live_map(self) -> None:
        """Listen as long as the entity exists. The library reconnects itself; if it fails or
        ends all the same, it is started again after a growing pause.
        """
        from roombapy_prime import RestError, RestHTTPError
        from roombapy_prime.models.livemap import (
            MapUpdateMessage,
            PositionUpdateMessage,
            decode_rawmap_to_png,
        )

        backoff = 5.0
        while True:
            # Why: docs/development/map-pictures.md#a-listener-is-closed-not-just-cancelled
            stream = self._prime_robot.watch_live_map()
            try:
                async for message in stream:
                    note_stream(self._config_entry.runtime_data, "live_map")
                    if isinstance(message, MapUpdateMessage) and message.livemap_url:
                        # The bundle with all layers, for the maps that draw. `livemap_url_raw` is the
                        # picture shown here.
                        try:
                            from roombapy_prime.models.map_bundle import (  # noqa: PLC0415
                                parse_map_bundle,
                            )

                            raw = await prime_rest(self._config_entry.runtime_data).download_map_bundle(
                                message.livemap_url
                            )
                            record_success("live bundle fetch")
                            bundle = await self.hass.async_add_executor_job(
                                parse_map_bundle, raw
                            )
                            async_dispatcher_send(
                                self.hass,
                                _SIGNAL_PRIME_LIVE_BUNDLE.format(
                                    self._config_entry.entry_id
                                ),
                                bundle,
                            )
                        except Exception:  # noqa: BLE001
                            record_failure("live bundle fetch", "downloading the live map")
                            _LOGGER.debug(
                                "Prime map: live bundle fetch failed", exc_info=True
                            )

                    if isinstance(message, PositionUpdateMessage):
                        stats = self._live_map_stats()
                        stats["position_messages"] = stats.get("position_messages", 0) + 1
                        stats["position_points"] = (
                            stats.get("position_points", 0) + len(message.updates)
                        )
                        self._feed_trail(message)
                        # The rooms map reads the positions from the runtime data.
                        async_dispatcher_send(
                            self.hass,
                            _SIGNAL_PRIME_LIVE_POSITION.format(
                                self._config_entry.entry_id
                            )
                        )
                        continue

                    if not isinstance(message, MapUpdateMessage) or not message.livemap_url_raw:
                        continue
                    # For the message below, if this one fails.
                    raw_bytes: bytes = b""
                    http_status: int | str = "?"
                    content_type = "?"
                    try:
                        try:
                            raw_bytes = await prime_rest(self._config_entry.runtime_data).download_map_bundle(
                                message.livemap_url_raw
                            )
                            http_status, content_type = 200, "-"
                        except RestHTTPError as http_err:
                            raw_bytes = (http_err.raw_response or "").encode()
                            http_status, content_type = http_err.status, "error body"
                        except RestError as transport_err:
                            # A failed download, not an unreadable picture.
                            stats = self._live_map_stats()
                            stats["updates_received"] += 1
                            stats["download_failed"] = stats.get("download_failed", 0) + 1
                            _LOGGER.warning(
                                "roomba_plus: live map download for %s failed (%s) "
                                "-- skipping this frame",
                                self._blid, type(transport_err).__name__,
                            )
                            continue
                        # An error page must not be read as a picture.
                        stats = self._live_map_stats()
                        stats["updates_received"] += 1
                        if http_status != 200:
                            _LOGGER.warning(
                                "roomba_plus: live map download for %s returned HTTP %s "
                                "(%s, %d bytes) -- skipping this frame",
                                self._blid, http_status, content_type, len(raw_bytes),
                            )
                            continue
                        png_bytes = await self.hass.async_add_executor_job(decode_rawmap_to_png, raw_bytes)
                        stats["decode_ok"] += 1
                    except Exception:  # noqa: BLE001
                        # The first bytes tell an unknown format from an error page.
                        stats = self._live_map_stats()
                        stats["decode_failed"] += 1
                        stats["last_error"] = repr(sys.exc_info()[1])
                        stats["last_payload_prefix_hex"] = (
                            locals().get("raw_bytes", b"")[:32].hex() or None
                        )
                        # 78 xx is compressed data (zlib).
                        head = locals().get("raw_bytes", b"")[:2]
                        hint = (
                            " -- looks zlib-compressed (78 xx); this should be handled, so "
                            "please report it"
                            if head[:1] == b"\x78"
                            else ""
                        )
                        _LOGGER.exception(
                            "roomba_plus: failed to decode live map update for %s "
                            "(HTTP %s, %s, %d bytes, first 32 bytes: %s)" + hint,
                            self._blid,
                            locals().get("http_status", "?"),
                            locals().get("content_type", "?"),
                            len(locals().get("raw_bytes", b"")),
                            locals().get("raw_bytes", b"")[:32].hex(),
                        )
                        continue
                    self._png_bytes = png_bytes
                    self._map_stored_at = None
                    self._async_save_png()
                    self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
                    self.async_write_ha_state()
                    backoff = 5.0  # a live update means things are healthy again
                _LOGGER.warning(
                    "roomba_plus: watch_live_map() for %s ended without an exception "
                    "(unexpected -- it's meant to run forever) -- retrying in %.0fs",
                    self._blid, backoff,
                )
                self._record_watch_failure(
                    "the stream ended on its own", backoff
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception(
                    "roomba_plus: watch_live_map() for %s ended unexpectedly -- retrying "
                    "in %.0fs (this is this entity's own outer safety net; the library "
                    "itself already retries connection drops internally, so reaching "
                    "this suggests something else went wrong)", self._blid, backoff,
                )
                self._record_watch_failure(repr(exc), backoff)
            finally:
                # Also when cancelled.
                with contextlib.suppress(Exception):
                    await stream.aclose()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)

    def _record_watch_failure(self, detail: str, backoff: float) -> None:
        """Note for the diagnostics that listening failed, and how often: else "nothing came" and
        "fails again and again" look alike.
        """
        stats = self._config_entry.runtime_data.live_map_stats
        if stats is None:
            return
        stats["watch_failures"] = stats.get("watch_failures", 0) + 1
        stats["last_watch_error"] = detail
        stats["watch_retry_backoff_s"] = backoff

    @property
    def available(self) -> bool:
        """Not before the first picture: an empty one looks like a fault, or like an empty
        map.
        """
        return super().available and self._png_bytes is not None

    async def async_image(self) -> bytes | None:
        return self._png_bytes or self._blank_image()

    async def _async_restore_png(self) -> None:
        """The last picture from the storage: iRobot sends one only during a mission."""
        import base64  # noqa: PLC0415

        store: Store[dict[str, Any]] = Store(
            self.hass,
            _MAP_STORAGE_VERSION,
            _prime_map_storage_key(self._config_entry.entry_id),
        )
        try:
            stored = await store.async_load()
        except Exception:  # noqa: BLE001
            # Normal on a new installation.
            _LOGGER.debug("Prime map: could not read stored map", exc_info=True)
            return
        if not stored or not stored.get("png_b64"):
            return
        try:
            self._png_bytes = base64.b64decode(stored["png_b64"])
        except Exception:  # noqa: BLE001
            # Start without a picture.
            _LOGGER.debug("Prime map: stored map unreadable", exc_info=True)
            return
        self._map_stored_at = stored.get("saved_at")
        _LOGGER.debug("Prime map: restored %d bytes", len(self._png_bytes))

    def _async_save_png(self) -> None:
        """Write the picture, once for many: the store waits and then writes the newest. It is kept
        on the entity, since a new one would start waiting again.
        """
        if not self._png_bytes:
            return
        if self._map_store is None:
            self._map_store = Store(
                self.hass,
                _MAP_STORAGE_VERSION,
                _prime_map_storage_key(self._config_entry.entry_id),
            )
        self._map_store.async_delay_save(self._map_save_payload, _MAP_SAVE_DELAY_SECONDS)

    def _map_save_payload(self) -> dict[str, Any]:
        """The picture at the time of writing."""
        import base64  # noqa: PLC0415

        from homeassistant.util import dt as dt_util  # noqa: PLC0415

        return {
            "png_b64": base64.b64encode(self._png_bytes or b"").decode("ascii"),
            "saved_at": dt_util.utcnow().isoformat(),
        }

    @staticmethod
    def _blank_image() -> bytes:
        from PIL import Image
        img = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


#: How long setup waits for the list of maps; without it there are no floor plans.
_PRIME_MAP_LIST_TIMEOUT_S = 10.0


async def _async_prime_floor_plans(
    hass: HomeAssistant, config_entry: RoombaConfigEntry
) -> list[Any]:
    """A floor plan for each map. Without the list there are none this time, and none are
    removed.
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    if rest is None:
        return []
    try:
        async with asyncio.timeout(_PRIME_MAP_LIST_TIMEOUT_S):
            versions = await rest.get_active_map_versions()
        record_success("map list read (floor plans)")
    except Exception:  # noqa: BLE001 -- an unreachable cloud costs only the floor plans
        record_failure("map list read (floor plans)", "listing maps for the floor plans")
        _LOGGER.debug("roomba_plus: no map list for the Prime floor plans", exc_info=True)
        return []
    maps: list[tuple[str, str, str]] = []
    for entry in versions or []:
        if isinstance(entry, dict) and entry.get("p2map_id"):
            map_id = str(entry["p2map_id"])
            maps.append((
                map_id, str(entry.get("name") or map_id),
                str(entry.get("active_p2mapv_id") or ""),
            ))
    if not maps:
        return []
    with contextlib.suppress(Exception):
        data.prime_map_versions = {
            **(data.prime_map_versions or {}),
            **{map_id: version for map_id, _name, version in maps if version},
        }
    async_remove_deleted_floor_plans(
        hass, config_entry, data.blid, {map_id for map_id, _n, _v in maps}
    )
    return [
        PrimeFloorPlanImage(
            data.blid, config_entry, p2map_id=map_id, map_name=name, version=version,
        )
        for map_id, name, version in maps
    ]


class PrimeFloorPlanImage(IRobotEntity, ImageEntity):
    """The floor plan of one map: rooms and names, no robot. Disabled at first, so that nobody's
    cloud is asked for a picture nobody shows.
    """

    _attr_content_type = "image/png"
    _attr_translation_key = "floor_plan"
    _attr_entity_category = None
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        *,
        p2map_id: str,
        map_name: str,
        version: str,
    ) -> None:
        IRobotEntity.__init__(self, None, blid, config_entry)
        self._cache = None
        self.access_tokens: collections.deque[str] = collections.deque([], 2)
        self._config_entry = config_entry
        self._p2map_id = p2map_id
        self._map_name = map_name
        self._listed_version = version
        self._attr_unique_id = f"{self.robot_unique_id}_floor_plan_{p2map_id}"
        self._attr_translation_placeholders = {"map": map_name}
        self._attr_image_last_updated: dt_datetime = dt_util.now(datetime.timezone.utc)
        self._shown_version: str | None = None
        self._room_count: int | None = None
        #: (version, outlines, names) as last read.
        self._rooms: tuple[str, dict[str, list[tuple[float, float]]], dict[str, str]] | None = None
        self._render_key: tuple[Any, ...] | None = None
        self._render_png: bytes | None = None

    def _version(self) -> str | None:
        versions = self._config_entry.runtime_data.prime_map_versions
        current = versions.get(self._p2map_id) if isinstance(versions, dict) else None
        return current or self._listed_version or None

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        self.async_update_token()
        self._shown_version = self._version()
        # A new version of this map is a new picture.
        self.async_on_remove(async_dispatcher_connect(
            self.hass,
            SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
            self._on_map_refresh,
        ))

        async def _on_options_updated(_hass: HomeAssistant, _entry: Any) -> None:
            self._picture_changed()

        self.async_on_remove(self._config_entry.add_update_listener(_on_options_updated))

    @callback
    def _picture_changed(self) -> None:
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self._cache = None
        self.async_write_ha_state()

    @callback
    def _on_map_refresh(self) -> None:
        version = self._version()
        if version != self._shown_version:
            self._shown_version = version
            self._picture_changed()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False  # Cloud entity -- no MQTT updates

    @property
    def available(self) -> bool:
        return self._version() is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "map_name": self._map_name,
            "map_version": self._shown_version,
            "room_count": self._room_count,
        }

    async def _async_rooms(
        self, version: str
    ) -> tuple[dict[str, list[tuple[float, float]]], dict[str, str]]:
        """The rooms of `version`, read once."""
        if self._rooms is not None and self._rooms[0] == version:
            return self._rooms[1], self._rooms[2]

        polygons, names, _preferences = await async_build_prime_room_polygons(
            self._config_entry, self._p2map_id
        )
        plan = await async_build_prime_floor_plan(self._config_entry, self._p2map_id, version)
        # Why: docs/development/map-pictures.md#no-file-of-the-map-is-certain
        for room_id, name in (plan.room_names or {}).items():
            if room_id in names:
                names[room_id] = name
        for room_id, ring in (plan.room_polygons or {}).items():
            polygons.setdefault(room_id, ring)
            names.setdefault(room_id, (plan.room_names or {}).get(room_id) or room_id)
        self._rooms = (version, polygons, names)
        return polygons, names

    async def async_image(self) -> bytes | None:
        version = self._version()
        if not version:
            return None
        polygons, names = await self._async_rooms(version)
        return await self.hass.async_add_executor_job(self._render, version, polygons, names)

    def _render(
        self,
        version: str,
        polygons: dict[str, list[tuple[float, float]]],
        names: dict[str, str],
    ) -> bytes | None:
        """Run it in the executor."""
        drawable = {rid: ring for rid, ring in polygons.items() if len(ring) >= 3}
        self._room_count = len(drawable)
        if not drawable:
            return None
        options = self._config_entry.options
        labels = {rid: names.get(rid) or rid for rid in drawable}
        key = (
            version, tuple(sorted(labels.items())),
            options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION), _wall_and_door_mm(options),
        )
        if key == self._render_key and self._render_png is not None:
            return self._render_png
        png = render_floor_plan_png(drawable, labels, options)
        self._render_key = key
        self._render_png = png
        return png


class PrimeRoomsImage(IRobotEntity, ImageEntity):
    """The rooms map, or with `include_live` the cleaning map.

    Colours, zoom and attributes are those of the Classic rooms map. Nothing has to be
    matched, so it is there from the start.
    Why: docs/development/map-pictures.md
    """

    _unrecorded_attributes = MAP_ATTRIBUTES_NOT_RECORDED

    _attr_has_entity_name  = True
    _attr_content_type     = "image/png"
    _attr_translation_key  = "rooms_map"
    _attr_entity_category  = None

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        hass: Any,
        *,
        include_live: bool = False,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        # A config entry has no hass.
        ImageEntity.__init__(self, hass)
        self._config_entry = config_entry
        self._include_live = include_live
        # A map card takes one picture only, so this one shows the live layers too.
        self._show_live_overlay = True
        if include_live:
            self._attr_translation_key = "cleaning_map"
            self._attr_unique_id = f"{self.robot_unique_id}_prime_cleaning_map"
        else:
            self._attr_unique_id = f"{self.robot_unique_id}_rooms_map"
        self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        self._polygons: dict[str, list[tuple[float, float]]] = {}
        self._zone_polygons: dict[str, list[tuple[float, float]]] = {}
        self._names: dict[str, str] = {}
        self._floor_plan: Any = None
        self._live_bundle: Any = None
        self._live_bundle_received_at: float | None = None
        self._prefer_closed_bundle = False
        self._last_settings: dict[str, Any] = {}
        self._renderer: Any = None
        self._png: bytes | None = None
        self._live_dirty = False
        self._last_live_state_write = 0.0
        self._live_bundle_store: Store[dict[str, Any]] | None = None
        self._stored_live_bundle: dict[str, Any] | None = None
        self._current_map_id: str | None = None
        self._rendered_for_map_version: str | None = None
        #: One refresh at a time: a dashboard asks for several pictures at once.
        self._refresh_lock = asyncio.Lock()
        #: A version that gave no picture, and when to try it again.
        self._undrawn: tuple[str | None, str | None] = (None, None)
        self._retry_undrawn_at = 0.0
        self._refresh_generation = 0
        self._rendered_map_id: str | None = None

    @property
    def suggested_object_id(self) -> str:
        """The same id in every language."""
        return "prime_cleaning_map" if self._include_live else "rooms_map"

    @property
    def available(self) -> bool:
        """Not before there are rooms."""
        return super().available and bool(
            self._polygons or getattr(self._floor_plan, "floor_plan", None)
        )

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        if self._show_live_overlay:
            self._live_bundle_store = Store(
                self.hass,
                _LIVE_BUNDLE_STORAGE_VERSION,
                f"roomba_plus_prime_live_bundle_{self._config_entry.entry_id}",
            )
            stored = await self._live_bundle_store.async_load()
            if isinstance(stored, dict):
                self._stored_live_bundle = stored
        # First, since the map select restores its choice meanwhile.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_MAP_CHOSEN.format(self._config_entry.entry_id),
                self._async_show_chosen_map,
            )
        )
        async with self._refresh_lock:
            await self._async_refresh_rooms()

        # Draw anew with what is there: no cloud call and no reload.
        async def _on_options_updated(_hass: HomeAssistant, _entry: Any) -> None:
            if self._polygons:
                self._png = await self.hass.async_add_executor_job(self._render_png)
            self._attr_image_last_updated = dt_util.utcnow()
            self.async_write_ha_state()

        self.async_on_remove(self._config_entry.add_update_listener(_on_options_updated))

        # Why: docs/development/map-pictures.md#the-live-map-has-two-streams
        if self._show_live_overlay:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    _SIGNAL_PRIME_LIVE_BUNDLE.format(self._config_entry.entry_id),
                    self._on_live_bundle,
                )
            )
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    _SIGNAL_PRIME_LIVE_POSITION.format(self._config_entry.entry_id),
                    self._on_live_position,
                )
            )

            coordinator = self._config_entry.runtime_data.prime_status_coordinator
            if coordinator is not None:
                self.async_on_remove(coordinator.async_add_listener(self._on_live_status))

        # Why: docs/development/map-pictures.md#the-maps-version-decides-not-the-robots-messages

    def _note_zone_rooms(
        self,
        p2map_id: str,
        rooms: dict[str, list[tuple[float, float]]],
        room_names: dict[str, str],
        floor_plan: Any,
    ) -> None:
        """Which room each zone lies in, for the zone select. Told only when it changed."""
        data = self._config_entry.runtime_data
        zone_names = {
            **prime_names_on_map(data, p2map_id),
            **(getattr(floor_plan, "room_names", None) or {}),
        }
        found: dict[str, str] = {}
        for zone_id, ring in self._zone_polygons.items():
            room_id = room_of_zone(ring, rooms)
            zone_name = zone_names.get(zone_id)
            room_name = room_names.get(room_id) if room_id is not None else None
            if zone_name and room_name:
                found[zone_name] = room_name
        if data.prime_zone_rooms.get(p2map_id) == found:
            return
        data.prime_zone_rooms[p2map_id] = found
        if self.hass is not None:
            async_dispatcher_send(
                self.hass, SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id)
            )

    async def _async_refresh_rooms(self) -> bool:
        """Read the rooms of the current map and draw them. Whether a picture came of it."""
        from .room_cleaning import async_get_room_cleaning_backend

        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            return False
        map_ids = await backend._all_map_ids()  # noqa: SLF001
        if not map_ids:
            return False

        # The chosen map, as long as it exists; then the one the robot is on; then the
        # first.
        chosen = self._config_entry.runtime_data.prime_selected_map_id
        if chosen in map_ids:
            p2map_id = chosen
        else:
            current = await backend._current_map_id()  # noqa: SLF001
            p2map_id = current if current in map_ids else map_ids[0]
        self._current_map_id = p2map_id

        # Tests build this entity without adding it to Home Assistant.
        saved_bundle = self._stored_live_bundle
        if (
            self._show_live_overlay
            and
            self._live_bundle is None
            and isinstance(saved_bundle, dict)
            and saved_bundle.get("map_id") == p2map_id
            and isinstance(saved_bundle.get("bundle"), dict)
        ):
            self._live_bundle = saved_bundle["bundle"]
            self._live_bundle_received_at = None

        if not p2map_id:
            return False
        polygons, names, preferences = await async_build_prime_room_polygons(
            self._config_entry, p2map_id
        )


        # If this fails, only walls and carpets are missing.

        # The link to the bundle needs the version.
        version = ""
        try:
            rest = prime_rest(self._config_entry.runtime_data)
            versions = await rest.get_active_map_versions() if rest else []
            record_success("map version read")
            # For the diagnostics.
            with contextlib.suppress(Exception):
                self._config_entry.runtime_data.prime_map_versions = {
                    str(v.get("p2map_id")): str(v.get("active_p2mapv_id") or "")
                    for v in (versions or [])
                    if isinstance(v, dict) and v.get("p2map_id")
                }
            for entry in versions:
                if entry.get("p2map_id") == p2map_id:
                    version = entry.get("active_p2mapv_id") or ""
                    break
            await async_read_prime_map_names(self._config_entry, versions)
        except Exception:  # noqa: BLE001
            record_failure("map version read", "listing active map versions")
            _LOGGER.debug("Prime map: could not read map versions", exc_info=True)

        floor_plan = (
            await async_build_prime_floor_plan(self._config_entry, p2map_id, version)
            if version
            else PrimeFloorPlan(
                room_names={}, room_polygons={}, floor_plan=[], borders=[],
                carpet=[], furniture=[], dock=None,
            )
        )

        for room_id, name in (floor_plan.room_names or {}).items():
            if room_id in names:
                names[room_id] = name

        # Why: docs/development/map-pictures.md#no-file-of-the-map-is-certain
        for room_id, ring in (floor_plan.room_polygons or {}).items():
            polygons.setdefault(room_id, ring)
            names.setdefault(
                room_id,
                (floor_plan.room_names or {}).get(room_id) or f"Room {room_id}",
            )
        if not polygons and not floor_plan.floor_plan:
            # A version announced before its map is ready: keep the picture.
            _LOGGER.debug(
                "Prime map: refresh returned no geometry; keeping cached map"
            )
            return False

        self._polygons = polygons
        self._zone_polygons = dict(
            floor_plan.zone_polygons or {}
        )
        self._note_zone_rooms(p2map_id, polygons, names, floor_plan)
        self._names = names
        self._publish_room_outlines(polygons, names, p2map_id)
        self._last_settings = preferences
        self._floor_plan = floor_plan
        if self._polygons:
            self._png = await self.hass.async_add_executor_job(self._render_png)
            self._attr_image_last_updated = dt_util.now(datetime.timezone.utc)
        return True

    def _publish_room_outlines(
        self, polygons: dict[str, list[tuple[float, float]]], names: dict[str, str],
        p2map_id: str | None = None,
    ) -> None:
        """For the sensors of the room areas."""
        outlines = {rid: (names.get(rid) or rid, ring) for rid, ring in polygons.items()}
        data = self._config_entry.runtime_data
        if (
            outlines == data.prime_room_outlines
            and p2map_id == data.prime_room_outlines_map
        ):
            return
        data.prime_room_outlines = outlines
        data.prime_room_outlines_map = p2map_id
        async_dispatcher_send(self.hass, prime_room_outlines_signal(self._blid))

    @staticmethod
    def _draw_zone_layer(draw: Any, to_px: Any, layer: Any, *, outline: Any, scale: float = 1000.0) -> None:
        """The outlines of one kind of zone."""
        for feature in (layer or {}).get("features") or []:
            coords = (feature.get("geometry") or {}).get("coordinates")
            for ring in coords or []:
                try:
                    points = [
                        to_px(float(x) * scale, float(y) * scale)
                        for x, y in ring
                    ]
                except (TypeError, ValueError):
                    continue
                if len(points) >= 3:
                    draw.polygon(points, outline=outline)

    def _dock_position(self) -> tuple[float, float] | None:
        """Where the robot was seen charging, else where the bundle has the dock: that is from
        when the map was made, and the dock may have moved.
        """
        observed = self._config_entry.runtime_data.prime_observed_dock
        if isinstance(observed, (tuple, list)) and len(observed) >= 2:
            return (float(observed[0]), float(observed[1]))
        if self._floor_plan.dock is not None:
            dx, dy, _orientation = self._floor_plan.dock
            return (dx, dy)
        return None

    def _render_png(self) -> bytes:
        """Draw everything. Run it in the executor."""
        canvas = self._rooms_canvas()
        show_live = self._show_live_overlay
        show_room_fills = self._include_live
        live_bundle = self._live_bundle or {} if show_live else {}
        # Why: docs/development/map-pictures.md#the-robot-is-drawn-only-on-its-own-map
        mission_layers = live_bundle if self._live_position_belongs_here() else {}

        # From bottom to top. Carpets over their rooms, walls over both, names last.
        # Why: docs/development/map-pictures.md#outlines-lie-over-the-floor-not-on-it
        if show_room_fills:
            self._draw_room_fills(canvas)
        self._draw_carpet(canvas)
        self._draw_coverage(canvas, mission_layers.get("coverage"))
        if not show_room_fills:
            self._draw_rooms_without_floor_plan(canvas)
        self._draw_zone_outlines(canvas)
        self._draw_walls(canvas)
        self._draw_furniture_and_borders(canvas)

        # During a mission the positions are newer than the bundle. After it a new
        # bundle takes over.
        positions = (
            self._config_entry.runtime_data.prime_positions or []
            if show_live and self._live_position_belongs_here()
            else []
        )
        bundle_paths = _prime_bundle_paths(mission_layers.get("trajectories"))
        draw_live_trail = bool(positions)
        if draw_live_trail and self._closed_with_fresh_bundle():
            draw_live_trail = not any(
                mode in ("vacuuming", "mopping", "combo") for mode, _ in bundle_paths
            )
        if not draw_live_trail:
            for mode, points in bundle_paths:
                canvas.draw.line([canvas.to_px(x, y) for x, y in points],
                                 fill=_PRIME_TRAJECTORY_COLORS[mode], width=2)

        if show_live:
            self._draw_optional_zones(canvas, live_bundle)
        self._draw_hazards(canvas, live_bundle)
        if draw_live_trail and len(positions) >= 2:
            self._draw_live_trail(canvas, positions)
        if show_live:
            self._draw_dock(canvas)
        if positions:
            self._draw_robot(canvas, positions[-1])
        self._draw_labels(canvas)

        buf = io.BytesIO()
        canvas.img.save(buf, format="PNG")
        return buf.getvalue()

    def _rooms_canvas(self) -> _RoomsCanvas:
        """An empty picture, zoomed to the rooms."""
        from PIL import Image, ImageDraw  # noqa: PLC0415

        if self._renderer is None:
            self._renderer = MapRenderer(RendererConfig(), None, None)

        rings = [
            *self._polygons.values(),
            *self._zone_polygons.values(),
            *getattr(self._floor_plan, "floor_plan", ()),
            *self._floor_plan.carpet,
            *self._floor_plan.borders,
            *getattr(self._floor_plan, "furniture", ()),
        ]
        self._renderer._points = [  # noqa: SLF001
            self._renderer._mm_to_px(x, y)  # noqa: SLF001
            for ring in rings
            for x, y in ring
        ]
        _, _, _, fit_scale, fit_cx, fit_cy = self._renderer._compute_fit()  # noqa: SLF001
        self._renderer._fit_scale = fit_scale  # noqa: SLF001
        self._renderer._fit_cx = fit_cx  # noqa: SLF001
        self._renderer._fit_cy = fit_cy  # noqa: SLF001

        size = self._renderer._cfg.size_px  # noqa: SLF001
        img = Image.new("RGBA", (size, size), ROOMS_MAP_CANVAS)
        return _RoomsCanvas(
            img=img,
            draw=ImageDraw.Draw(img),
            to_px=self._renderer._mm_to_px_fit,  # noqa: SLF001
            mm_per_px=1.0 / max(self._renderer._fit_scale, 1e-6),  # noqa: SLF001
        )

    def _draw_room_fills(self, canvas: _RoomsCanvas) -> None:
        """Each room in its colour."""
        draw = canvas.draw
        to_px = canvas.to_px

        room_outline = (
            None
            if getattr(self._floor_plan, "floor_plan", ())
            else (100, 149, 237)
        )
        for idx, ring in enumerate(self._polygons.values()):
            draw.polygon(
                [to_px(x, y) for x, y in ring],
                outline=room_outline,
                fill=ROOM_FILL_PALETTE[idx % len(ROOM_FILL_PALETTE)],
            )

    def _draw_carpet(self, canvas: _RoomsCanvas) -> None:
        """The edges of the carpets."""
        draw = canvas.draw
        to_px = canvas.to_px

        for ring in self._floor_plan.carpet:
            draw.polygon([to_px(x, y) for x, y in ring], outline=(150, 120, 80))

    def _draw_coverage(self, canvas: _RoomsCanvas, layer: Any) -> None:
        """What was cleaned, in a colour per mode."""
        from PIL import Image, ImageDraw  # noqa: PLC0415

        img = canvas.img
        draw = canvas.draw
        to_px = canvas.to_px

        # Same coordinates as the rooms; does not change the zoom.
        coverage_by_mode: dict[str, list[dict[str, Any]]] = {}
        for feature in _prime_map_features(layer):
            coverage_by_mode.setdefault(_prime_map_mode(feature), []).append(feature)
        for mode, color in _PRIME_COVERAGE_COLORS.items():
            for feature in coverage_by_mode.get(mode, []):
                geometry = feature.get("geometry")
                if not isinstance(geometry, dict):
                    continue
                coordinates = geometry.get("coordinates")
                if not isinstance(coordinates, list):
                    continue
                kind = geometry.get("type")
                if kind not in ("Polygon", "MultiPolygon"):
                    continue
                polygons = coordinates if kind == "MultiPolygon" else [coordinates]
                for polygon in polygons:
                    if not isinstance(polygon, list) or not polygon:
                        continue
                    exterior = _prime_map_points(polygon[0], 3, METRES_TO_MM)
                    if not exterior:
                        continue
                    outline = [to_px(x, y) for x, y in exterior]
                    if len(polygon) == 1:
                        draw.polygon(outline, fill=color)
                        continue
                    # One by one, so that a hole cuts only its own area.
                    mask = Image.new("1", img.size)
                    mask_draw = ImageDraw.Draw(mask)
                    mask_draw.polygon(outline, fill=1)
                    for interior in polygon[1:]:
                        hole = _prime_map_points(interior, 3, METRES_TO_MM)
                        if hole:
                            mask_draw.polygon([to_px(x, y) for x, y in hole], fill=0)
                    img.paste(color, mask=mask)

    def _draw_rooms_without_floor_plan(self, canvas: _RoomsCanvas) -> None:
        """The rooms' outlines if there is no floor plan."""
        draw = canvas.draw
        to_px = canvas.to_px

        if not getattr(self._floor_plan, "floor_plan", ()):
            for ring in self._polygons.values():
                draw.polygon(
                    [to_px(x, y) for x, y in ring], outline=ROOMS_MAP_WALL, width=2
                )

    def _draw_zone_outlines(self, canvas: _RoomsCanvas) -> None:
        """The outlines of the saved zones, over the rooms."""
        draw = canvas.draw
        to_px = canvas.to_px

        for ring in self._zone_polygons.values():
            points = [to_px(x, y) for x, y in ring]
            if len(points) >= 2:
                draw.line(points + [points[0]], fill=(120, 190, 255), width=2)

    def _draw_walls(self, canvas: _RoomsCanvas) -> None:
        """Walls and doors."""
        draw = canvas.draw
        to_px = canvas.to_px

        # iRobot's own walls, in the same coordinates as the rooms.
        for ring in getattr(self._floor_plan, "floor_plan", ()):
            points = [to_px(x, y) for x, y in ring]
            draw.line(points, fill=ROOMS_MAP_WALL, width=2)

        # Doors are where two rooms meet. Without a floor plan the walls come from there
        # too.
        if self._polygons:
            wall_mm, door_mm = _wall_and_door_mm(
                getattr(self._config_entry, "options", None)
            )
            found = polygon_walls(self._polygons, wall_mm, door_mm)
            if getattr(self._floor_plan, "floor_plan", ()):
                found = dataclasses.replace(found, walls=())
            _draw_polygon_walls(
                draw, found, to_px,
                canvas.mm_per_px,
            )

    def _draw_furniture_and_borders(self, canvas: _RoomsCanvas) -> None:
        """The outlines of furniture and borders."""
        draw = canvas.draw
        to_px = canvas.to_px

        for ring in getattr(self._floor_plan, "furniture", ()):
            draw.polygon(
                [to_px(x, y) for x, y in ring], outline=(90, 90, 90), width=1
            )

        for ring in self._floor_plan.borders:
            # Borders are areas; filled, they would hide the rooms.
            draw.polygon([to_px(x, y) for x, y in ring], outline=(90, 90, 90))

    def _draw_optional_zones(
        self, canvas: _RoomsCanvas, live_bundle: dict[str, Any]
    ) -> None:
        """The zones the user ticked in the options."""
        draw = canvas.draw
        to_px = canvas.to_px

        options = self._config_entry.options
        if options.get(CONF_MAP_CLEAN_ZONES, DEFAULT_MAP_ZONES):
            self._draw_zone_layer(
                draw, to_px, self._zone_layer(live_bundle, "cleanZones"),
                outline=(120, 200, 120),
            )
            # Zones drawn for one mission look like saved ones.
            self._draw_zone_layer(
                draw, to_px, self._zone_layer(live_bundle, "adHocCleanZones"),
                outline=(120, 200, 120),
            )

        keepout = options.get(CONF_MAP_KEEPOUT_ZONES, DEFAULT_MAP_ZONES)
        nomop = options.get(CONF_MAP_NOMOP_ZONES, DEFAULT_MAP_ZONES)
        if keepout or nomop:
            # KeepOutZone or NoMopZone; a virtual wall is a thin KeepOutZone.
            for feature in (self._zone_layer(live_bundle, "policyZones") or {}).get("features") or []:
                zone_type = str(
                    (feature.get("properties") or {}).get("type") or ""
                )
                if zone_type == "KeepOutZone" and not keepout:
                    continue
                if zone_type == "NoMopZone" and not nomop:
                    continue
                if zone_type not in ("KeepOutZone", "NoMopZone"):
                    # An unknown kind only if both are ticked.
                    if not (keepout and nomop):
                        continue
                self._draw_zone_layer(
                    draw, to_px, {"features": [feature]},
                    outline=(220, 120, 120) if zone_type == "KeepOutZone"
                    else (200, 160, 220),
                )

    def _live_bundle_matches_plan(self, live_bundle: dict[str, Any]) -> bool:
        """Whether the live bundle is of the map being drawn; yes if that is not known. A stored
        bundle has no manifest, but no zones either.

        Why: docs/development/map-pictures.md#the-robot-is-drawn-only-on-its-own-map
        """
        plan_id = getattr(self._floor_plan, "p2map_id", None)
        if not plan_id:
            return True
        manifest = live_bundle.get("manifest")
        if not isinstance(manifest, dict):
            return True
        live_id = manifest.get("pmap_id") or manifest.get("p2map_id")
        if not live_id:
            return True
        return str(live_id) == str(plan_id)

    def _zone_layer(self, live_bundle: dict[str, Any], name: str) -> Any:
        """The zones of one kind: live ones only if they are of this map."""
        if self._live_bundle_matches_plan(live_bundle):
            layer = live_bundle.get(name)
            if layer:
                return layer
        return (getattr(self._floor_plan, "zone_layers", None) or {}).get(name)

    def _draw_hazards(
        self, canvas: _RoomsCanvas, live_bundle: dict[str, Any]
    ) -> None:
        """A triangle for each obstacle."""
        draw = canvas.draw
        to_px = canvas.to_px

        for feature in (live_bundle.get("hazard") or {}).get("features") or []:
            coords = (feature.get("geometry") or {}).get("coordinates") or []
            try:
                px, py = to_px(
                    float(coords[0]) * METRES_TO_MM,
                    float(coords[1]) * METRES_TO_MM,
                )
            except (TypeError, ValueError, IndexError):
                continue
            draw.regular_polygon((px, py, 8), 3, fill=(240, 150, 60))

    def _draw_live_trail(
        self, canvas: _RoomsCanvas, positions: list[Any]
    ) -> None:
        """The path of the running mission."""
        draw = canvas.draw
        to_px = canvas.to_px

        trail: list[tuple[float, float]] = []
        previous: tuple[float, float] | None = None
        for x_mm, y_mm, _deg in positions:
            # A jump leaves a gap in the line.
            if previous is not None:
                dx, dy = x_mm - previous[0], y_mm - previous[1]
                if (dx * dx + dy * dy) ** 0.5 > 500.0:
                    if len(trail) >= 2:
                        draw.line(trail, fill=(120, 200, 255), width=2)
                    trail = []
                    previous = (x_mm, y_mm)
                    continue
            trail.append(to_px(x_mm, y_mm))
            previous = (x_mm, y_mm)
        if len(trail) >= 2:
            draw.line(trail, fill=(120, 200, 255), width=2)

    def _draw_dock(self, canvas: _RoomsCanvas) -> None:
        """A square at the dock."""
        draw = canvas.draw
        to_px = canvas.to_px

        dock_xy = self._dock_position()
        if dock_xy is not None:
            # Why: docs/development/map-pictures.md#outlines-lie-over-the-floor-not-on-it
            px, py = to_px(*dock_xy)
            draw.rectangle(
                (px - 8, py - 8, px + 8, py + 8),
                fill=(200, 200, 90), outline=(255, 255, 255), width=2,
            )

    def _draw_robot(self, canvas: _RoomsCanvas, position: Any) -> None:
        """A circle at the robot, with a line to where it looks. Drawn after the dock."""
        draw = canvas.draw
        to_px = canvas.to_px

        x_mm, y_mm, heading = position
        px, py = to_px(x_mm, y_mm)
        # About 9 pixels on a card 250 wide.
        draw.ellipse(
            (px - 11, py - 11, px + 11, py + 11),
            fill=(20, 110, 220), outline=(255, 255, 255), width=3,
        )
        radians = math.radians(heading)
        draw.line(
            (px, py, px + math.cos(radians) * 20, py - math.sin(radians) * 20),
            fill=(255, 255, 255), width=4,
        )

    def _draw_labels(self, canvas: _RoomsCanvas) -> None:
        """The names of rooms and zones, if the option asks for them.

        Why: docs/development/map-pictures.md#names-are-off-until-asked-for
        """
        draw = canvas.draw
        to_px = canvas.to_px

        if not self._config_entry.options.get(
            CONF_MAP_ROOM_LABELS, DEFAULT_MAP_ROOM_LABELS
        ):
            return

        # Dimmer than rooms: they lie over their names.
        _labelled = [
            (self._polygons, (230, 230, 230)),
            (self._zone_polygons or {}, (150, 195, 230)),
        ]
        for _rings, _colour in _labelled:
            for room_id, ring in _rings.items():
                name = self._names.get(room_id)
                if not ring:
                    continue
                if not name:
                    # The number the notice about names uses.
                    name = str(room_id).rsplit("/", 1)[-1]
                    if name.startswith("zid_"):
                        name = name[4:]
                cx = sum(x for x, _ in ring) / len(ring)
                cy = sum(y for _, y in ring) / len(ring)
                draw.text(
                    to_px(cx, cy), name, fill=_colour,
                    anchor="mm", font=label_font(name, LABEL_FONT),
                    stroke_width=2, stroke_fill=ROOMS_MAP_LABEL_STROKE,
                )

    async def async_image(self) -> bytes | None:
        """Read the rooms again only if the version changed."""
        await self._async_refresh_if_map_changed()
        if self._show_live_overlay and self._live_dirty and self._polygons:
            # Before drawing, so that what comes meanwhile is not lost.
            self._live_dirty = False
            try:
                self._png = await self.hass.async_add_executor_job(self._render_png)
            except (Exception, asyncio.CancelledError):
                self._live_dirty = True
                raise
        return self._png

    async def _async_refresh_if_map_changed(self) -> None:
        # Whoever waited takes the refresh that ran meanwhile.
        seen = self._refresh_generation
        async with self._refresh_lock:
            if self._refresh_generation != seen:
                return
            await self._async_refresh_if_map_changed_locked()

    async def _async_show_chosen_map(self) -> None:
        """Draw the map just chosen. Always read: a refresh may be running for the old choice."""
        before = self._attr_image_last_updated
        async with self._refresh_lock:
            self._rendered_for_map_version = None
            self._undrawn = (None, None)
            await self._async_refresh_if_map_changed_locked()
        if self._attr_image_last_updated != before:
            self.async_write_ha_state()

    async def _async_refresh_if_map_changed_locked(self) -> None:
        """Read the rooms if the map on the screen, or its version, has changed.

        Why: docs/development/map-pictures.md#the-maps-version-decides-not-the-robots-messages
        """
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        version: str | None = None
        map_id: str | None = None
        if coordinator is not None and coordinator.data:
            current = coordinator.data.get("ro-currentstate") or {}
            mission = current.get("cleanMissionStatus") or {}
            reported = mission.get("p2mapId") or mission.get("p2map_id")
            p2maps = current.get("p2maps") or []
            if isinstance(p2maps, list) and p2maps:
                entries = [e for e in p2maps if isinstance(e, dict)]
                # The same order as in _async_refresh_rooms().
                selected = self._config_entry.runtime_data.prime_selected_map_id
                chosen = next(
                    (e for e in entries if e.get("p2map_id") == selected),
                    None,
                ) or next(
                    (e for e in entries if e.get("p2map_id") == reported),
                    entries[0] if entries else None,
                )
                if chosen is not None:
                    map_id = chosen.get("p2map_id")
                    # `p2mapv_id` in what the robot sends, `active_p2mapv_id` in the cloud's list.
                    version = (
                        chosen.get("p2mapv_id")
                        or chosen.get("active_p2mapv_id")
                        or chosen.get("last_p2mapv_ts")
                    )

        unchanged = (
            version is not None
            and version == self._rendered_for_map_version
            and map_id == self._rendered_map_id
        )
        if unchanged:
            return
        if (
            (version, map_id) == self._undrawn
            and _time_mod.monotonic() < self._retry_undrawn_at
        ):
            return
        published = self.extra_state_attributes
        drawn = await self._async_refresh_rooms()
        # After the refresh, so that whoever waited sees it.
        self._refresh_generation += 1
        if not drawn:
            # Does not count as seen; tried again after a minute.
            self._undrawn = (version, map_id)
            self._retry_undrawn_at = _time_mod.monotonic() + UNDRAWN_RETRY_S
            return
        self._undrawn = (None, None)
        self._rendered_for_map_version = version
        self._rendered_map_id = map_id
        # A card needs the outlines with the picture. Only after a change: each write makes
        # the browser load the picture again.
        if self.hass is not None and self.extra_state_attributes != published:
            self.async_write_ha_state()

    def _live_position_belongs_here(self) -> bool:
        """Whether the robot drives on the map being drawn; yes if that is not known.

        Why: docs/development/map-pictures.md#the-robot-is-drawn-only-on-its-own-map
        """
        plan_id = getattr(self._floor_plan, "p2map_id", None)
        if not plan_id:
            return True
        live = self._live_bundle or {}
        manifest = live.get("manifest") if isinstance(live, dict) else None
        if not isinstance(manifest, dict):
            return True
        live_id = manifest.get("pmap_id") or manifest.get("p2map_id")
        if not live_id:
            return True
        return str(live_id) == str(plan_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Points and rooms for a map card. Not on the cleaning map, which is not for
        choosing.
        """

        if self._include_live or not self._polygons or self._renderer is None:
            return {}

        cal = prime_calibration_points(
            self._polygons,
            self._renderer._mm_to_px_fit,  # noqa: SLF001
        )
        rooms: dict[str, dict[str, Any]] = {}
        for room_id, ring in self._polygons.items():
            name = self._names.get(room_id) or f"Room {room_id}"
            # The card takes the key as the id of the room.
            rooms[room_id] = {
                "outline": [[x, y] for x, y in ring],
                "name": name,
                "room_id": room_id,
            }

        attrs: dict[str, Any] = {"rooms": rooms}
        # Only rooms the map has: iRobot keeps those merged away.
        settings = {
            room_id: values for room_id, values in self._last_settings.items()
            if room_id in rooms
        }
        if settings:
            attrs["room_last_settings"] = settings
        if cal:
            attrs["calibration_points"] = cal
        return attrs

    def _closed_with_fresh_bundle(self) -> bool:
        """Whether the mission is over and a new bundle has come, not a stored one."""
        data = self._config_entry.runtime_data
        received = self._live_bundle_received_at
        started = data.prime_trail_started_at
        if (
            received is None or started is None or received <= started
            or not data.prime_positions
        ):
            return False
        coordinator = data.prime_status_coordinator
        current = ((coordinator.data if coordinator is not None else None) or {}).get("ro-currentstate") or {}
        return (current.get("cleanMissionStatus") or {}).get("cycle") == "none"

    def _bundle_just_became_preferred(self) -> bool:
        preferred = self._closed_with_fresh_bundle()
        changed = preferred and not self._prefer_closed_bundle
        self._prefer_closed_bundle = preferred
        return changed

    @callback
    def _on_live_status(self) -> None:
        """Draw the end of the path: docking sends no further bundle."""
        if self._bundle_just_became_preferred():
            self._mark_live_dirty(force=True)

    @callback
    def _on_live_bundle(self, bundle: Any) -> None:
        """A new bundle has come. Drawn when a dashboard asks for it."""
        self._live_bundle = bundle
        self._live_bundle_received_at = _time_mod.monotonic()
        live_bundle_store = self._live_bundle_store
        current_map_id = self._current_map_id
        if live_bundle_store is not None and current_map_id is not None:
            live_bundle_store.async_delay_save(
                self._live_bundle_save_payload,
                _LIVE_BUNDLE_SAVE_DELAY_SECONDS,
            )
        self._mark_live_dirty(force=self._bundle_just_became_preferred())

    async def async_will_remove_from_hass(self) -> None:
        """Write now, so nothing is written over what the next instance loads.

        The same reload race the map store has: the old entity's pending
        write could land after the new one loaded. `Store.async_save`
        writes and cancels the pending timer.
        """
        await super().async_will_remove_from_hass()
        store = self._live_bundle_store
        if store is not None and self._current_map_id is not None:
            try:
                await store.async_save(self._live_bundle_save_payload())
            except Exception:  # noqa: BLE001 -- removal must never fail on this
                _LOGGER.debug("Prime rooms map: live bundle flush failed", exc_info=True)

    def _live_bundle_save_payload(self) -> dict[str, Any]:
        """Only the layers that are drawn, for the current map."""
        bundle = self._live_bundle if isinstance(self._live_bundle, dict) else {}
        return {
            "map_id": self._current_map_id,
            "bundle": {
                layer: bundle[layer]
                for layer in _LIVE_BUNDLE_LAYERS
                if isinstance(bundle.get(layer), (dict, list))
            },
        }

    @callback
    def _on_live_position(self) -> None:
        """A new position has come."""
        if self._prefer_closed_bundle:
            self._prefer_closed_bundle = self._closed_with_fresh_bundle()
        self._mark_live_dirty()

    @callback
    def _mark_live_dirty(self, *, force: bool = False) -> None:
        """Say that there is something new, not more often than a browser should ask."""
        self._live_dirty = True
        now = _time_mod.monotonic()
        if (
            force or now - self._last_live_state_write
            >= _LIVE_MAP_STATE_UPDATE_INTERVAL
        ):
            self._last_live_state_write = now
            self._attr_image_last_updated = dt_util.utcnow()
            self.async_write_ha_state()
