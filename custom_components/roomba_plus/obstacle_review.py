"""The obstacle image review of a Classic robot's last mission (#271).

A Classic robot with a camera uploads what it photographed during a
mission, and the iRobot app offers to review it for seven days: shoes,
cables, socks and the like, to keep the robot away from them or not.
@Jamd-PT asked whether Roomba+ can read that review; his Combo j9+
confirmed the read path (roombapy-prime 1.0,
`ClassicRestClient.get_mission_image_review()`).

What this module offers, behind the option `obstacle_review` (off):

- After each mission end the review of that mission is fetched, 2, 15
  and 60 minutes later, because when the robot finishes its upload is
  not known. A review with images ends the attempts.
- `sensor.<robot>_obstacle_review` shows its state as the app reads it,
  and from the answer only counts: how many images, which categories.
  No image ids, positions, boxes, times or the ids of the phones that
  hold a key. A review left open turns `time_expired` after seven days
  without another request.

The photos themselves are encrypted for each phone the app registered
and are not read here, nor is anything approved, sorted or discarded:
approving a photo sends iRobot its key.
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

_LOGGER = logging.getLogger(__name__)

#: The SKU types for which the Classic app 7.18.0 offers the review
#: (`SkuUtils::isSkuOfType`, matched whole): Sapphire, Stingray, Ruby.
#: @Jamd-PT's Combo j9+ reports a `c9…` SKU, which is Stingray.
_CAMERA_SKUS: Final = (
    re.compile(r"[QqJj][5678].*"),
    re.compile(r"(([Xx][Ss][Tt]0)|([Yy]1(15|55|10)))020|[Cc][79].*|[Xx]0.*"),
    re.compile(r"[Jj]9.*"),
)

#: Seconds after a mission end at which the review is fetched.
CHECK_DELAYS_S: Final = (120.0, 900.0, 3600.0)

#: The sensor's states, in the app's words (ReviewStatus).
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
    """The review as counts: state, images, categories, when it expires.

    A category is the image's `class_label`, else its `taxonomy_name`,
    else `unknown`. Nothing that identifies an image, a place or a phone.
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

    def __init__(self, hass: HomeAssistant, config_entry: Any) -> None:
        self._hass = hass
        self._entry = config_entry
        self.latest: dict[str, Any] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsub_event: CALLBACK_TYPE | None = None
        self._timers: list[CALLBACK_TYPE] = []
        #: The mission being checked, and whether its images arrived.
        self._mission: int | None = None
        self._settled = False
        #: For the diagnostics: requests made and the last failure (its
        #: class name only: a message may carry a URL).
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
        """The finished mission's number: the record's, else the robot's.

        THE LOCAL RECORD HAS NONE YET. `nMssn` reaches the record only with
        the cloud history, merged after the mission (`_CLOUD_MERGE_SCALAR`),
        and the review was then never asked for (@Jamd-PT, #271, b15:
        `requests: 0` after mission 693). Until the next mission starts,
        the robot's own `cleanMissionStatus.nMssn` is the finished
        mission's number -- the one the start event names too.
        """
        runtime = self._entry.runtime_data
        store: MissionStore | None = getattr(runtime, "mission_store", None)
        record = store.find_by_id(mission_id) if store is not None and mission_id else None
        number = _as_mission_number(record.number if record is not None else None)
        if number is not None:
            return number
        reported = roomba_reported_state(getattr(runtime, "roomba", None))
        status = reported.get("cleanMissionStatus") if isinstance(reported, dict) else None
        return _as_mission_number(status.get("nMssn") if isinstance(status, dict) else None)

    @callback
    def _check_later(self, number: int, _now: Any) -> None:
        self._entry.async_create_task(
            self._hass, self.async_check(number), name="roomba_plus_obstacle_review"
        )

    async def async_check(self, number: int) -> None:
        """Fetch the review of mission `number`, unless its images came.

        A failure the cloud can be expected to produce (unreachable, a
        refusal, no account) leaves the last result in place, so it never
        surfaces as "Task exception was never retrieved"."""
        if number != self._mission or self._settled:
            return
        cloud = getattr(self._entry.runtime_data, "cloud_coordinator", None)
        blid = getattr(self._entry.runtime_data, "blid", None)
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
        self, roomba: Any, blid: str, config_entry: Any, checker: ObstacleReviewChecker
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
