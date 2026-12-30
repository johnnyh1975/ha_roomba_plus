"""The review of the obstacle photos of a Classic robot's last mission, which the
iRobot app offers for seven days. Behind the option `obstacle_review`, off at first.

Fetched 2, 15 and 60 minutes after a mission's end, since nobody knows when the
robot has uploaded its photos; a review with photos ends the tries. The sensor
shows its state and counts, never an id, a position, a time or a phone.

The photos are encrypted for each phone. They are not read, and nothing is approved,
sorted or discarded: approving a photo sends iRobot its key.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import datetime as dt
import functools
import logging
import re
from typing import TYPE_CHECKING, Any, Final

import aiohttp
from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_point_in_utc_time
from homeassistant.util import dt as dt_util
from roombapy_prime import CloudError
from roombapy_prime.models import MissionImageReview, ReviewStatus

from .const import CONF_OBSTACLE_REVIEW, DEFAULT_OBSTACLE_REVIEW, EVENT_MISSION_COMPLETED
from .entity import IRobotEntity
from .reported_state import roomba_reported_state

if TYPE_CHECKING:
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: The SKUs the Classic app offers the review for (`SkuUtils::isSkuOfType`, the
#: whole SKU must match).
_CAMERA_SKUS: Final = (
    re.compile(r"[QqJj][5678].*"),
    re.compile(r"(([Xx][Ss][Tt]0)|([Yy]1(15|55|10)))020|[Cc][79].*|[Xx]0.*"),
    re.compile(r"[Jj]9.*"),
)

#: Seconds after a mission end at which the review is fetched.
CHECK_DELAYS_S: Final = (120.0, 900.0, 3600.0)

#: In the app's words.
STATES: Final = [status.value for status in ReviewStatus]


def offers_obstacle_review(sku: Any) -> bool:
    """Whether the robot's SKU is one the app offers the review for."""
    return isinstance(sku, str) and any(p.fullmatch(sku) for p in _CAMERA_SKUS)


def enabled(entry: Any) -> bool:
    """Whether the option is on for this entry."""
    return bool(entry.options.get(CONF_OBSTACLE_REVIEW, DEFAULT_OBSTACLE_REVIEW))


def summarize(
    review: MissionImageReview, mission_number: int, now: dt.datetime
) -> dict[str, Any]:
    """The review as counts. The category is the photo's `class_label`, else its
    `taxonomy_name`, else `unknown`.
    """
    expires = review.expires_at()
    categories = Counter(
        image.class_label or image.taxonomy_name or "unknown" for image in review.images
    )
    return {
        "mission_number": mission_number,
        "status": review.status(now).value,
        "image_count": len(review.images),
        "categories": dict(sorted(categories.items())),
        "expires_at": expires.isoformat() if expires is not None else None,
        "checked_at": now.isoformat(timespec="seconds"),
    }


def shown_status(summary: dict[str, Any] | None, now: dt.datetime) -> str | None:
    """The state to show: an open review past its time reads expired."""
    if not summary:
        return None
    status = summary.get("status")
    if status == ReviewStatus.READY_FOR_REVIEW.value:
        expires = dt_util.parse_datetime(str(summary.get("expires_at") or ""))
        if expires is not None and now >= expires:
            return ReviewStatus.TIME_EXPIRED.value
    return status if status in STATES else None


def _as_mission_number(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class ObstacleReviewChecker:
    """Fetches the review after each mission end of one Classic entry."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
        self._hass = hass
        self._entry = config_entry
        self.latest: dict[str, Any] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsub_event: CALLBACK_TYPE | None = None
        self._timers: list[CALLBACK_TYPE] = []
        #: The mission being checked, and whether its photos came.
        self._mission: int | None = None
        self._settled = False
        #: For the diagnostics. Of an error only its class: a message may carry a URL.
        self.requests = 0
        self.last_error: str | None = None

    def start(self) -> None:
        if self._unsub_event is None:
            self._unsub_event = self._hass.bus.async_listen(
                EVENT_MISSION_COMPLETED, self._on_mission_completed
            )

    def stop(self) -> None:
        if self._unsub_event is not None:
            self._unsub_event()
            self._unsub_event = None
        self._cancel_timers()

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def diagnostics(self) -> dict[str, Any]:
        """Counts only, as the sensor shows them."""
        return {
            "enabled": enabled(self._entry),
            "mission_number": self._mission,
            "checks_pending": len(self._timers),
            "requests": self.requests,
            "last_error": self.last_error,
            "latest": self.latest,
        }

    def _cancel_timers(self) -> None:
        for cancel in self._timers:
            cancel()
        self._timers = []

    @callback
    def _on_mission_completed(self, event: Event[Any]) -> None:
        if (event.data or {}).get("entry_id") != self._entry.entry_id:
            return
        number = self._mission_number(event.data.get("mission_id"))
        if number is None:
            _LOGGER.debug("Roomba+ obstacle review: the mission has no number")
            return
        self._cancel_timers()
        self._mission, self._settled = number, False
        for delay in CHECK_DELAYS_S:
            self._timers.append(
                async_call_later(
                    self._hass, delay, callback(functools.partial(self._check_later, number))
                )
            )

    def _mission_number(self, mission_id: Any) -> int | None:
        """The number of the mission that has just ended. Its record gets one only with the cloud
        history, later; until the next mission the robot's own `nMssn` is it.
        """
        runtime = self._entry.runtime_data
        store: MissionStore | None = runtime.mission_store
        record = store.find_by_id(mission_id) if store is not None and mission_id else None
        number = _as_mission_number(record.number if record is not None else None)
        if number is not None:
            return number
        reported = roomba_reported_state(runtime.roomba)
        status = reported.get("cleanMissionStatus") if isinstance(reported, dict) else None
        return _as_mission_number(status.get("nMssn") if isinstance(status, dict) else None)

    @callback
    def _check_later(self, number: int, _now: Any) -> None:
        self._entry.async_create_task(
            self._hass, self.async_check(number), name="roomba_plus_obstacle_review"
        )

    async def async_check(self, number: int) -> None:
        """Fetch the review of mission `number`, unless its photos came. When the cloud fails,
        the last result stays.
        """
        if number != self._mission or self._settled:
            return
        cloud = self._entry.runtime_data.cloud_coordinator
        blid = self._entry.runtime_data.blid
        try:
            api = cloud.api if cloud is not None else None
            if api is None or not blid:
                return
            self.requests += 1
            review = await api.get_mission_image_review(blid, number)
        except (CloudError, aiohttp.ClientError, TimeoutError, RuntimeError) as exc:
            self.last_error = type(exc).__name__
            _LOGGER.debug(
                "Roomba+ obstacle review of mission %s not fetched: %s",
                number, type(exc).__name__,
            )
            return
        self.last_error = None
        if number != self._mission:
            return
        self.latest = summarize(review, number, dt_util.utcnow())
        if review.images:
            self._settled = True
            self._cancel_timers()
        for listener in list(self._listeners):
            listener()


class RoombaObstacleReviewSensor(IRobotEntity, RestoreSensor):
    """The last mission's obstacle review: its state, with counts."""

    _attr_translation_key = "obstacle_review"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES

    def __init__(
        self, roomba: Any, blid: str, config_entry: RoombaConfigEntry, checker: ObstacleReviewChecker
    ) -> None:
        super().__init__(roomba, blid, config_entry)
        self._checker = checker
        self._attr_unique_id = f"{self.robot_unique_id}_obstacle_review"
        #: Kept from before a restart until the next mission's review.
        self._restored: dict[str, Any] | None = None
        self._unsub_expiry: CALLBACK_TYPE | None = None

    @property
    def _summary(self) -> dict[str, Any] | None:
        return self._checker.latest or self._restored

    @property
    def native_value(self) -> str | None:
        return shown_status(self._summary, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        summary = self._summary or {}
        return {
            key: summary.get(key)
            for key in ("mission_number", "image_count", "categories", "expires_at", "checked_at")
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in STATES:
            attributes = dict(last.attributes)
            self._restored = {
                "status": last.state,
                **{
                    key: attributes.get(key)
                    for key in ("mission_number", "image_count", "categories", "expires_at", "checked_at")
                },
            }
        self.async_on_remove(self._checker.add_listener(self._on_review))
        self.async_on_remove(self._cancel_expiry)
        self._watch_expiry()

    @callback
    def _on_review(self) -> None:
        self._watch_expiry()
        self.async_write_ha_state()

    @callback
    def _cancel_expiry(self) -> None:
        if self._unsub_expiry is not None:
            self._unsub_expiry()
            self._unsub_expiry = None

    @callback
    def _watch_expiry(self) -> None:
        """Show `time_expired` when an open review's time is up."""
        self._cancel_expiry()
        summary = self._summary or {}
        if summary.get("status") != ReviewStatus.READY_FOR_REVIEW.value:
            return
        expires = dt_util.parse_datetime(str(summary.get("expires_at") or ""))
        if expires is None or expires <= dt_util.utcnow():
            return

        @callback
        def _expired(_now: Any) -> None:
            self._unsub_expiry = None
            self.async_write_ha_state()

        self._unsub_expiry = async_track_point_in_utc_time(self.hass, _expired, expires)
