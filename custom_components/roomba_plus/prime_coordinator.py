"""The coordinators of a Prime robot: its timeline, its state, its parts, its
schedules. The first two wait for messages, the others ask.

Why: docs/development/prime-robots.md#four-readers
"""
from __future__ import annotations

from datetime import timedelta

import time as _time

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import cloud_errors
from . import mission_battery, mission_recorder
from .mission_estimate import overhead_sec
from .area_resolver import async_room_area_fields
from .command_watch import note_prime_shadows
from .correlation import capture_snapshot
from .mission_started import fire_mission_started, prime_start_details
from .const import DOMAIN, EVENT_ROOM_COMPLETED, EVENT_STUCK

from roombapy_prime import (
    CloudError,
    PrimeRobot,
    ShadowConnectionError,
    ShadowError,
    ShadowSSLError,
)
from roombapy_prime.models import MissionTimelineReport, SoftwareStatusShadow
from roombapy_prime.mqtt_client import SubscriptionRejectedError

from .repairs import async_note_classic_on_cloud
from .structural_failures import record_failure, record_success
from .prime_favorites import async_favorites_attribute
from .prime_finished_rooms import FinishedRoom, FinishedRooms
from .models import RoombaConfigEntry, prime_names_here
from .prime_rest import prime_rest
from .reported_state import loaded_data

if TYPE_CHECKING:
    from .mission_timer_store import MissionTimerStore
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)


class PrimeCoordinator(DataUpdateCoordinator[MissionTimelineReport]):
    """The robot's timeline: where it is in its mission. Battery and dock are not in it."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoombaConfigEntry,
        blid: str,
        prime_robot: PrimeRobot,
    ) -> None:
        # The base class allows None here; an entry is always given.
        self.entry: RoombaConfigEntry = config_entry
        #: The region the robot is in or on its way to, by the timeline.
        self._last_room_id: str | None = None
        #: When the entry that said so began, and its mission.
        self._last_place_ts: float | None = None
        self._last_place_mission: str | None = None
        self._finished_rooms = FinishedRooms(_time.time())
        super().__init__(
            hass,
            _LOGGER,
            name=f"iRobot Prime ({blid})",
            config_entry=config_entry,
            update_interval=None,  # push, not polled -- see module docstring
        )
        self.blid = blid
        self.prime_robot = prime_robot
        #: The mission of the positions collected so far.
        self._trail_mission_id: str | None = None
        #: Since when the timeline watch runs without an error (monotonic).
        self._watching_since: float | None = None

    #: A refused or failed watch ends within this time.
    WATCH_SETTLED_SEC = 30.0

    @callback
    def note_connection_works(self) -> None:
        """The robot's shadows were just read: end a past error of the timeline.

        Why: docs/development/prime-robots.md#after-an-outage-the-state-is-read-again
        """
        since = self._watching_since
        if self.last_update_success or since is None:
            return
        if _time.monotonic() - since < self.WATCH_SETTLED_SEC:
            return
        self.last_update_success = True
        self.last_exception = None
        self.async_update_listeners()

    async def async_start(self) -> None:
        """Open the connection and start the watches. Once, during setup.

        The login happened before, so what fails here is the connection, never the
        password.
        """
        try:
            await self.prime_robot.connect()
        except (ShadowSSLError, ShadowConnectionError, ShadowError) as exc:
            raise ConfigEntryNotReady(
                f"Could not connect to V4/Prime robot {self.blid}: {exc}",
                translation_domain=DOMAIN,
                translation_key=cloud_errors.translation_key(exc),
                translation_placeholders=cloud_errors.translation_placeholders(exc),
            ) from exc

        self.entry.async_create_background_task(
            self.hass,
            self._async_watch_mission_timeline(),
            name=f"roomba_plus_prime_watch_{self.blid}",
        )
        self.entry.async_create_background_task(
            self.hass,
            self._async_watch_rejected_commands(),
            name=f"roomba_plus_prime_rejected_{self.blid}",
        )

    async def _async_watch_rejected_commands(self) -> None:
        """Log the commands the robot refuses, once a minute at most.

        Why: docs/development/prime-robots.md#a-silent-stream-raises-no-error
        """
        backoff = 5.0
        last_logged = 0.0
        while True:
            try:
                async for message in self.prime_robot.watch_rejected_commands():
                    note_stream(self.entry.runtime_data, "rejections")
                    now = _time.time()
                    if now - last_logged >= 60.0:
                        last_logged = now
                        _LOGGER.warning(
                            "Roomba+ (V4/Prime): the robot REFUSED a command "
                            "(%s). Payload: %s",
                            self.blid,
                            getattr(message, "payload", message),
                        )
                    backoff = 5.0
            except ValueError:
                # The prefix comes with the login or not at all, so there is no second try.
                _LOGGER.debug(
                    "roomba_plus: no irbt topic prefix, not watching rejections"
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "roomba_plus: rejection watch failed, retrying",
                    exc_info=True,
                )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)

    async def _async_watch_mission_timeline(self) -> None:
        """Follow the timeline until the entry is unloaded.

        Why: docs/development/prime-robots.md#a-stream-that-ends-is-started-again
        """
        backoff = 5.0
        while True:
            try:
                self._watching_since = _time.monotonic()
                async for delta in self.prime_robot.watch_mission_timeline():
                    self.entry.runtime_data.last_mqtt_message_ts = _time.time()
                    note_stream(self.entry.runtime_data, "timeline")
                    if not isinstance(delta.payload, dict):
                        _LOGGER.debug(
                            "Prime timeline: non-dict payload (%s) -- skipping",
                            type(delta.payload).__name__,
                        )
                        continue
                    mission_recorder.note(
                        self.hass, self.entry.entry_id, "timeline", delta.payload,
                    )
                    report = MissionTimelineReport.from_json(delta.payload)
                    self._note_timeline(report)
                    self.async_set_updated_data(report)
                    self._request_parts_refresh_on_mission_end(report)
                    backoff = 5.0  # a live update means things are healthy again
                self._watching_since = None
                _LOGGER.warning(
                "roomba_plus: V4/Prime watch_mission_timeline() for %s ended without "
                    "an exception (unexpected -- it's meant to run forever) -- retrying in %.0fs",
                    self.blid, backoff,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._watching_since = None
                _LOGGER.exception(
                "roomba_plus: V4/Prime watch_mission_timeline() for %s ended "
                    "unexpectedly -- retrying in %.0fs (this is the coordinator's own "
                    "outer safety net; the library itself already retries connection "
                    "drops internally, so reaching this suggests something else went wrong)",
                    self.blid, backoff,
                )
                self.async_set_update_error(exc)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)

    def _note_timeline(self, report: Any) -> None:
        """One report: where the robot is, and what it finished."""
        self._follow_robot(report)
        for room in self._finished_rooms.update(report, self._last_room_id):
            self._fire_room_completed(room)

    def _follow_robot(self, report: Any) -> None:
        """Move the room display to where the timeline says the robot is.

        Why: docs/development/rooms.md#the-timeline-says-where-the-robot-is
        """
        newest = next(iter(getattr(report, "event", None) or []), None)
        if newest is not None and not _event_places_robot(newest):
            return
        ts = getattr(newest, "start_time", None)
        started = (
            float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
        )
        mission_id = getattr(report, "mission_id", None)
        if (
            started is not None and self._last_place_ts is not None
            and started < self._last_place_ts
            and mission_id == self._last_place_mission
        ):
            # The last room, sent once more before it is closed.
            return
        if started is not None:
            self._last_place_ts, self._last_place_mission = started, mission_id
        room = getattr(newest, "room", None)
        region_id = getattr(room or getattr(newest, "travel", None), "region_id", None)
        current_id = str(region_id) if region_id is not None else None
        self._last_room_id = current_id
        if current_id is not None:
            self._show_room(current_id, entered=room is not None)

    def _fire_room_completed(self, room: FinishedRoom) -> None:
        """`roomba_plus_room_completed` for a room the robot finished."""
        name = self._room_name(room.region_id)
        self.hass.bus.async_fire(
            EVENT_ROOM_COMPLETED,
            {
                "entry_id": self.entry.entry_id,
                "name": self.entry.title,
                # The name changes when the room is renamed, the id cannot be read by people.
                "room_id": room.region_id,
                "room_name": name,
                "mission_id": room.mission_id,
                "duration_sec": room.duration_sec,
                **async_room_area_fields(self.hass, self.entry, name, room.region_id),
            },
        )

    def _show_room(self, region_id: str, *, entered: bool) -> None:
        """Show the room the timeline names. `entered`: in it, not on the way there.

        Why: docs/development/rooms.md#the-timeline-says-where-the-robot-is
        """
        try:
            store = self.entry.runtime_data.mission_timer_store
            if store is None or store.mission_id is None:
                return
            name = self._room_name(region_id)
            if name is None and region_id in store.planned_rooms:
                # The plan holds the id of a region the cloud has no name for.
                name = region_id
            if name is None or not (entered or name in store.planned_rooms):
                return
            store.enter_room(name, self.hass, self.entry.entry_id)
        except Exception:  # noqa: BLE001 -- room progress must not stop the stream
            _LOGGER.debug("Prime timeline: could not note the room", exc_info=True)

    def _room_name(self, region_id: str) -> str | None:
        """The name of a region on the map the robot is on, if the cloud knows one."""
        name = prime_names_here(loaded_data(self.entry)).get(str(region_id))
        return str(name) if name else None

    def _request_parts_refresh_on_mission_end(self, report: Any) -> None:
        """Read the parts again when a mission has ended: they move only then. Not
        awaited, as this runs inside the stream.
        """
        try:
            # The end can stand in either list.
            if getattr(report, "fin_events", None):
                pass
            elif any(
                str(getattr(entry, "event_type", "") or "").lower() == "fin"
                for entry in (getattr(report, "event", None) or [])
            ):
                pass
            else:
                return
            parts = self.entry.runtime_data.prime_parts_coordinator
            if parts is None:
                return
            self.entry.async_create_task(
                self.hass,
                parts.async_request_refresh(),
                name=f"roomba_plus_parts_after_mission_{self.blid}",
            )
            record_success("parts refresh after mission")
        except Exception:  # noqa: BLE001
            record_failure("parts refresh after mission", "refreshing consumables")
            _LOGGER.debug(
                "roomba_plus: parts refresh after mission end failed", exc_info=True
            )


#: Entries after which the robot is in no room.
_MISSION_END_EVENT_TYPES: Final = frozenset({"fin"})
#: `reason` of a drive to the dock to wash the pads in the middle of a mission.
_DOCK_PAD_WASH: Final = 11


def _event_places_robot(event: Any) -> bool:
    """Whether a timeline entry says where the robot is.

    Why: docs/development/rooms.md#the-timeline-says-where-the-robot-is
    """
    travel = getattr(event, "travel", None)
    if travel is not None and travel.reason == _DOCK_PAD_WASH:
        return False
    return (
        getattr(event, "room", None) is not None
        or travel is not None
        or getattr(event, "event_type", None) in _MISSION_END_EVENT_TYPES
    )


#: The setting whose value is written out; the others only by name.
_TRACED_SETTING: Final = "suctionLevel"


def describe_settings_update(payload: object) -> str:
    """One `rw-settings` update as a log line: which keys each side carries, the
    suction level with its time, and whether the writer set a client token. It shows
    who changed a setting back.
    """
    if not isinstance(payload, dict):
        return "rw-settings update without a document"
    state = payload.get("state")
    state = state if isinstance(state, dict) else {}
    metadata = payload.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}

    def side(name: str) -> str:
        values = state.get(name)
        if not isinstance(values, dict) or not values:
            return f"{name} none"
        keys = sorted(str(k) for k in values)
        text = f"{name} {len(keys)} key(s) [{', '.join(keys)}]"
        if _TRACED_SETTING in values:
            stamps = metadata.get(name)
            stamp = (
                stamps.get(_TRACED_SETTING) if isinstance(stamps, dict) else None
            )
            at = stamp.get("timestamp") if isinstance(stamp, dict) else None
            text += f", {_TRACED_SETTING}={values[_TRACED_SETTING]!r} (set {at})"
        return text

    return (
        f"rw-settings update v{payload.get('version')} at {payload.get('timestamp')}: "
        f"{side('reported')}; {side('desired')}; "
        f"client token {'yes' if payload.get('clientToken') else 'no'}"
    )


def _deep_merge_reported(existing: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Merge a message into the known state, at every depth.

    Why: docs/development/prime-robots.md#a-message-adds-to-the-state-it-does-not-replace-it
    """
    result = dict(existing)
    for key, new_value in new.items():
        existing_value = result.get(key)
        if new_value is None and existing_value is not None:
            continue  # explicit null must not clobber a real, already-known value
        if isinstance(existing_value, dict) and isinstance(new_value, dict):
            result[key] = _deep_merge_reported(existing_value, new_value)
        else:
            result[key] = new_value
    return result


class PrimeStatusCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """The robot's state: `data` is each shadow's reported state, by its name.

    Why: docs/development/prime-robots.md#the-state-is-read-once-then-followed
    """

    NAMED_SHADOWS: Final[tuple[str, ...]] = (
        "rw-settings", "rw-constatus", "rw-schedule", "rw-software",
        "ro-currentstate", "ro-stats", "ro-services", "ro-configinfo",
    )

    # The unnamed shadow: what the robot can do. "classic" is its format, not the kind
    # of robot; diagnostics show it under this name.
    CLASSIC_SHADOW_KEY: Final[str] = "classic"

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoombaConfigEntry,
        blid: str,
        prime_robot: PrimeRobot,
        *,
        classic_on_cloud: bool = False,
    ) -> None:
        # The base class allows None here; an entry is always given.
        self.entry: RoombaConfigEntry = config_entry
        #: A Classic robot set up over the cloud: see `_note_refused`.
        self.classic_on_cloud = classic_on_cloud
        super().__init__(
            hass,
            _LOGGER,
            name=f"iRobot Prime status ({blid})",
            config_entry=config_entry,
            update_interval=None,  # push, not polled -- see class docstring
        )
        self.blid = blid
        self.prime_robot = prime_robot
        #: One import of the mission history at a time.
        self._history_sync_running = False
        #: Whether this coordinator saw a mission run since the last import.
        self._watched_a_mission = False
        #: The mission number of the last status update.
        self._last_seen_nmssn: int | None = None
        #: The mission of the positions collected so far.
        self._trail_mission_id: str | None = None
        #: None until the first update.
        self._previous_phase: str | None = None
        self._previous_cycle: str | None = None
        #: Whether the robot drives home on its own, without a mission.
        self.driving_home_only = False
        #: The running mission's estimate.
        self._mission_estimate_sec: float | None = None

    async def async_start(self) -> None:
        """Read all shadows once, then follow them. Uses the connection that
        `PrimeCoordinator` has opened.

        Why: docs/development/prime-robots.md#the-state-is-read-once-then-followed
        """
        seeded: dict[str, dict[str, Any]] = {}
        last_exc: Exception | None = None
        for name in self.NAMED_SHADOWS:
            try:
                response = await self.prime_robot.get_named_shadow(name)
            except (
                ShadowSSLError, ShadowConnectionError, ShadowError,
                SubscriptionRejectedError,
            ) as exc:
                _LOGGER.warning(
                    "roomba_plus: could not seed named shadow %r for %s: %s", name, self.blid, exc
                )
                self._note_refused(exc)
                last_exc = exc
                continue
            _payload = response.payload if isinstance(response.payload, dict) else {}
            seeded[name] = _payload.get("state", {}).get("reported", {})

        if not seeded and last_exc is not None:
            raise ConfigEntryNotReady(
                f"Could not fetch any named shadow for V4/Prime robot {self.blid}: {last_exc}",
                translation_domain=DOMAIN,
                translation_key=cloud_errors.translation_key(last_exc),
                translation_placeholders=cloud_errors.translation_placeholders(last_exc),
            )

        # Without the unnamed shadow setup still goes on.
        try:
            state_response = await self.prime_robot.get_state()
            seeded[self.CLASSIC_SHADOW_KEY] = (state_response.payload if isinstance(state_response.payload, dict) else {}).get("state", {}).get("reported", {})
        except (
            ShadowSSLError, ShadowConnectionError, ShadowError,
            SubscriptionRejectedError,
        ) as exc:
            _LOGGER.warning(
                "roomba_plus: could not seed classic/unnamed shadow for %s: %s", self.blid, exc
            )
            self._note_refused(exc)

        self.async_set_updated_data(seeded)

        self.entry.async_create_background_task(
            self.hass,
            self._async_watch_status_updates(),
            name=f"roomba_plus_prime_status_watch_{self.blid}",
        )

    def _note_refused(self, exc: BaseException) -> None:
        """A Classic robot on the cloud whose state the cloud refuses gets a repair notice.
        A Prime robot only lacks that one shadow.
        """
        if self.classic_on_cloud and isinstance(exc, SubscriptionRejectedError):
            async_note_classic_on_cloud(self.hass, self.entry, refused=True)

    async def _async_watch_status_updates(self) -> None:
        """Follow the shadows until the entry is unloaded. The topic names the shadow.

        Why: docs/development/prime-robots.md#a-stream-that-ends-is-started-again
        """
        backoff = 5.0
        while True:
            try:
                async for response in self.prime_robot.watch_named_shadows_updates():
                    shadow_name = None
                    for name in self.NAMED_SHADOWS:
                        if response.topic.endswith(f"/shadow/name/{name}/update/accepted"):
                            shadow_name = name
                            break
                    if shadow_name is None:
                        continue
                    if shadow_name == "rw-settings" and _LOGGER.isEnabledFor(logging.DEBUG):
                        _LOGGER.debug(
                            "roomba_plus: %s: %s", self.blid,
                            describe_settings_update(response.payload),
                        )
                    reported = (response.payload if isinstance(response.payload, dict) else {}).get("state", {}).get("reported", {})
                    if not reported:
                        continue
                    self.entry.runtime_data.last_mqtt_message_ts = _time.time()
                    note_stream(self.entry.runtime_data, "shadows")
                    self._take_shadow(shadow_name, reported)
                    backoff = 5.0  # a live update means things are healthy again
                _LOGGER.warning(
                "roomba_plus: V4/Prime watch_named_shadows_updates() for %s ended without "
                    "an exception (unexpected -- it's meant to run forever) -- retrying in %.0fs",
                    self.blid, backoff,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._note_refused(exc)
                _LOGGER.exception(
                "roomba_plus: V4/Prime watch_named_shadows_updates() for %s ended "
                    "unexpectedly -- retrying in %.0fs (this is the coordinator's own outer "
                    "safety net; the library itself already retries connection drops "
                    "internally, so reaching this suggests something else went wrong)",
                    self.blid, backoff,
                )
                self.async_set_update_error(exc)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)

    def _take_shadow(self, shadow_name: str, reported: dict[str, Any]) -> None:
        """What one shadow says, pushed or read, into the data."""
        mission_recorder.note(
            self.hass, self.entry.entry_id, "shadow", reported, shadow=shadow_name,
        )
        updated = dict(self.data or {})
        updated[shadow_name] = _deep_merge_reported(updated.get(shadow_name) or {}, reported)
        self._note_phase_for_timer(updated)
        self._note_stuck(updated)
        self._note_mission_start(updated)
        with contextlib.suppress(Exception):
            note_prime_shadows(self.hass, self.entry, updated)
        self.async_set_updated_data(updated)

    async def _async_read_shadow(self, name: str) -> dict[str, Any] | None:
        """One named shadow as the cloud has it now, None if it cannot be read."""
        try:
            response = await self.prime_robot.get_named_shadow(name)
        except CloudError as exc:
            _LOGGER.debug("roomba_plus: could not re-read %r for %s: %s", name, self.blid, exc)
            return None
        payload = response.payload if isinstance(response.payload, dict) else {}
        return (payload.get("state") or {}).get("reported") or {}

    async def async_reread(self) -> bool:
        """Read the shadows again; whether the robot answers as connected.

        Why: docs/development/prime-robots.md#after-an-outage-the-state-is-read-again
        """
        known = (self.data or {}).get("rw-constatus")
        constatus = await self._async_read_shadow("rw-constatus")
        if constatus is None and known is not None:
            return False
        if constatus and constatus.get("connected") is False:
            return False
        answered = constatus is not None
        for name in self.NAMED_SHADOWS:
            if name == "rw-constatus":
                continue
            reported = await self._async_read_shadow(name)
            if reported is None:
                continue
            answered = True
            if reported:
                self._take_shadow(name, reported)
        # A message that came meanwhile is newer than what was read.
        if constatus and (self.data or {}).get("rw-constatus") is known:
            self._take_shadow("rw-constatus", constatus)
        return answered

    def _schedule_mission_history_sync(self) -> None:
        """Read the mission history, now that a mission has ended. Not awaited, and only
        one at a time: `charge` can come more than once.
        """
        if self._history_sync_running:
            return
        if self.config_entry is None:
            return
        if loaded_data(self.config_entry) is None:
            return

        entry = self.config_entry

        async def _run() -> None:
            self._history_sync_running = True
            try:
                from .prime_mission_sync import (  # noqa: PLC0415
                    async_sync_prime_missions,
                )

                added = await async_sync_prime_missions(entry)
                _LOGGER.debug(
                    "roomba_plus: mission-end history sync added %s record(s)",
                    added,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "roomba_plus: mission-end history sync failed",
                    exc_info=True,
                )
                added = 0
            finally:
                self._history_sync_running = False
            # Only after a mission seen here: missions from before a restart arrive now too
            # and must not start a room.
            dtm = entry.runtime_data.dirt_threshold_manager
            watched = self._watched_a_mission
            if added and watched and dtm is not None:
                self._watched_a_mission = False
                try:
                    await dtm.async_evaluate_prime(entry.entry_id)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning(
                        "roomba_plus: demand cleaning after the mission failed",
                        exc_info=True,
                    )

        # Cancelled on unload: it may still start a room.
        entry.async_create_background_task(
            self.hass, _run(), "roomba_plus_prime_mission_end_sync"
        )

    def _note_dock_position(self) -> None:
        """The last position while charging is the dock. The first one of a mission is not:
        the robot has moved before the stream begins.
        """
        data = self.entry.runtime_data
        positions = data.prime_positions
        if not positions:
            return
        last = positions[-1]
        if not isinstance(last, (tuple, list)) or len(last) < 2:
            return
        try:
            data.prime_observed_dock = (float(last[0]), float(last[1]))
        except (TypeError, ValueError):
            return

    def _note_mission_start(self, shadows: dict[str, Any]) -> None:
        """A mission began or ended: tell the battery, the event and the presence manager.

        Why: docs/development/missions.md#start-and-end-are-read-from-the-robots-state
        """
        status = (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}
        cycle = status.get("cycle")
        if not isinstance(cycle, str):
            return
        self.driving_home_only = cycle == "dock" and self._previous_cycle == "none"
        if self.driving_home_only:
            return
        previous, self._previous_cycle = self._previous_cycle, cycle
        data = self.entry.runtime_data
        level = (shadows.get("ro-currentstate") or {}).get("batPct")
        if previous not in (None, "none") and cycle != "none":
            mission_battery.note_level(data, level)
            # The timer store forgets the estimate when the mission ends.
            estimate = data.mission_timer_store.total_estimated_sec if data.mission_timer_store is not None else None
            if isinstance(estimate, (int, float)) and not isinstance(estimate, bool) and estimate > 0:
                self._mission_estimate_sec = float(estimate)
        elif previous not in (None, "none") and cycle == "none":
            running = data.mission_battery
            number = (
                running.get("number") if isinstance(running, dict) else None
            ) or status.get("nMssn")
            fields = mission_battery.finish(data, level)
            if self._mission_estimate_sec:
                fields["estimated_duration_min"] = round(
                    (self._mission_estimate_sec + overhead_sec(data)) / 60, 1
                )
            self._mission_estimate_sec = None
            if fields["battery_start_pct"] is not None or "estimated_duration_min" in fields:
                mission_battery.keep_prime(data, number, fields)
        if cycle == "none":
            self._forget_the_finished_mission()
        if previous != "none" or cycle in ("none", "evac", ""):
            return
        mission_battery.note_start(data, level, status.get("nMssn"))
        initiator, scope, rooms = prime_start_details(self.entry.runtime_data)
        fire_mission_started(
            self.hass, self.entry,
            initiator=initiator, scope=scope, rooms=rooms,
            mission_number=status.get("nMssn"),
        )
        capture_snapshot(self.hass, self.entry)
        manager = self.entry.runtime_data.presence_manager
        if manager is None:
            return
        try:
            manager.record_clean_event(dt_util.utcnow())
        except Exception:  # noqa: BLE001 -- a history entry must not stop the stream
            _LOGGER.debug("Prime: could not record the clean for presence", exc_info=True)

    def _forget_the_finished_mission(self) -> None:
        """Clear the timer once no mission runs, else its minutes go on with the clock. A
        plan just sent from here stays: its mission has not begun.
        """
        store = self.entry.runtime_data.mission_timer_store
        if store is None or store.mission_id is None or _plan_is_pending(store):
            return
        store.clear(self.hass, self.entry.entry_id)

    def _note_stuck(self, shadows: dict[str, Any]) -> None:
        """Fire `roomba_plus_stuck` when the phase becomes `stuck`. Not for the first message
        after setup: nobody saw that robot get stuck. What Prime does not send is None.
        """
        status = (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}
        phase = status.get("phase")
        if not isinstance(phase, str):
            return
        previous, self._previous_phase = self._previous_phase, phase
        if phase != "stuck" or previous in (None, "stuck"):
            return
        timer = self.entry.runtime_data.mission_timer_store
        self.hass.bus.async_fire(EVENT_STUCK, {
            "entry_id": self.entry.entry_id,
            "name": self.entry.title,
            "last_room": (timer.current_room if timer is not None else None),
            "phase": phase,
            "error": status.get("error") or None,
            "stuck_count": None,
            "minutes_stuck": None,
            "last_known_position": None,
        })

    def _plan_new_mission(
        self, store: MissionTimerStore, mission_id: str, status: dict[str, Any], *, keep: bool
    ) -> None:
        """The plan of a mission that has just started. `keep`: Home Assistant has just
        written one, which stays unless the command says otherwise.

        Why: docs/development/rooms.md#the-plan-comes-from-the-command-that-started-the-mission
        """
        try:
            last = prime_last_command(self.entry.runtime_data)
            region_ids = _regions_of_start(last, status)
            if region_ids is None and keep:
                return
            from .prime_mission_sync import prime_mission_plan  # noqa: PLC0415

            names, total, per_room = prime_mission_plan(
                self.entry.runtime_data, region_ids or [],
                last.get("p2map_id") or last.get("pmap_id"),
            )
            store.set_mission_plan(
                mission_id, names, total, self.hass, self.entry.entry_id,
                room_estimates_sec=per_room if names else None,
            )
        except Exception:  # noqa: BLE001 -- the plan must not stop the stream
            _LOGGER.debug("Prime: could not plan the new mission", exc_info=True)

    def _note_phase_for_timer(self, shadows: dict[str, Any]) -> None:
        """Tell the mission timer whether the robot is cleaning, and act on a new or ended
        mission.

        Why: docs/development/missions.md#start-and-end-are-read-from-the-robots-state
        """
        try:
            data = self.entry.runtime_data
            store = data.mission_timer_store
            if store is None:
                return
            status = (
                (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}
            )
            phase = status.get("phase")
            if phase is None:
                return
            if phase == "run" and status.get("cycle") not in (None, "", "none", "evac"):
                self._watched_a_mission = True
            # Before the path is cleared below. Newer than the dock in the map, which stays
            # where it stood when the map was made.
            if phase == "charge":
                self._note_dock_position()

                self._schedule_mission_history_sync()

            # A new number too: the message with `charge` can get lost.
            mission_number = status.get("nMssn")
            if isinstance(mission_number, int):
                last_number = self._last_seen_nmssn
                if last_number is not None and mission_number != last_number:
                    self._schedule_mission_history_sync()
                self._last_seen_nmssn = mission_number

            # "prime" never changes: without a number the path is never cleared.
            mission_id = str(status.get("nMssn") or status.get("mssnM") or "prime")
            if mission_id != self._trail_mission_id:
                previous = self._trail_mission_id
                self._trail_mission_id = mission_id
                if mission_id == "prime" and previous is None:
                    return
                positions = self.entry.runtime_data.prime_positions
                if positions is not None:
                    positions.clear()

            if phase == "run":
                new_mission = (
                    mission_id != "prime"
                    and store.mission_id != mission_id
                )
                sent_from_here = new_mission and _plan_is_pending(store)
                store.on_phase_run(mission_id, self.hass, self.entry.entry_id)
                if new_mission:
                    self._plan_new_mission(
                        store, mission_id, status, keep=sent_from_here
                    )
            else:
                store.on_phase_other(self.hass, self.entry.entry_id)
        except Exception:  # noqa: BLE001
            record_failure("mission phase update", "reading the shadow phase")
            _LOGGER.debug("roomba_plus: mission timer phase update failed", exc_info=True)
        else:
            record_success("mission phase update")


@callback
def add_prime_entities_when_available(
    config_entry: RoombaConfigEntry,
    async_add_entities: Any,
    build: Callable[[], list[Any]],
) -> None:
    """Add the entities `build()` asks for, now and with every later message.

    Why: docs/development/prime-robots.md#a-docks-controls-are-added-never-removed
    """
    known: set[str] = set()

    @callback
    def _sync() -> None:
        new = [e for e in build() if str(e.unique_id) not in known]
        if new:
            known.update(str(e.unique_id) for e in new)
            async_add_entities(new)

    _sync()

    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is not None:
        config_entry.async_on_unload(coordinator.async_add_listener(_sync))


def _dock_reports_itself(config_entry: RoombaConfigEntry) -> bool:
    """Whether the robot has recognised its dock at this moment. True when it says
    nothing about it.

    Why: docs/development/prime-robots.md#a-docks-controls-are-added-never-removed
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    state = ((coordinator.data if coordinator is not None else None) or {}).get("ro-currentstate") or {}
    dock = state.get("dock")
    if not isinstance(dock, dict) or "known" not in dock:
        return True
    return bool(dock["known"])


def get_prime_capability_flags(config_entry: RoombaConfigEntry) -> tuple[Any | None, Any | None]:
    """(what the robot can do, what its dock can do). None means unknown, not absent.

    Why: docs/development/prime-robots.md#unknown-is-not-absent
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None, None

    from roombapy_prime.models import ClassicShadowState, CurrentStateShadow

    classic_raw = coordinator.data.get(PrimeStatusCoordinator.CLASSIC_SHADOW_KEY)
    cap = ClassicShadowState.from_json(classic_raw).cap if classic_raw else None

    dock_cap = None
    current_state_raw = coordinator.data.get("ro-currentstate")
    if current_state_raw:
        current_state = CurrentStateShadow.from_json(current_state_raw)
        if current_state.dock is not None:
            dock_cap = current_state.dock.cap

    return cap, dock_cap


class PrimePartsCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """The consumable parts, and the mission history beside them. The cloud counts the
    wear; nothing is calculated here.

    Why: docs/development/prime-robots.md#what-the-cloud-is-asked-for
    """

    UPDATE_INTERVAL = timedelta(hours=6)

    def __init__(
        self,
        hass: HomeAssistant,
        rest: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
    ) -> None:
        self.rest = rest
        self.blid = blid
        super().__init__(
            hass,
            _LOGGER,
            name=f"roomba_plus_prime_parts_{blid}",
            update_interval=self.UPDATE_INTERVAL,
            config_entry=config_entry,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """The parts by id: which ones there are differs by model. The mission history is
        read along with them and cannot fail them.
        """
        try:
            info = await self.rest.get_robot_parts()
        except Exception as exc:  # noqa: BLE001
            raise UpdateFailed(f"could not fetch consumable parts: {exc}", translation_domain=DOMAIN, translation_key="parts_unreadable", translation_placeholders={"error": str(exc)}) from exc

        parts = {
            p.part_id: p for p in (getattr(info, "parts", None) or []) if p.part_id
        }

        # Setup asks before the runtime data exists, and reads the history itself.
        # Why: docs/development/prime-robots.md#the-first-reading-comes-before-the-entry-is-ready
        if self.config_entry is not None and loaded_data(self.config_entry) is not None:
            try:
                from .prime_mission_sync import (  # noqa: PLC0415
                    async_sync_prime_missions,
                )

                await async_sync_prime_missions(self.config_entry)
                record_success("mission history sync (coordinator)")
            except Exception:  # noqa: BLE001
                record_failure(
                    "mission history sync (coordinator)", "the 6-hourly reconcile"
                )
                _LOGGER.debug(
                    "roomba_plus: mission history sync failed", exc_info=True
                )

        return parts


def room_names_by_map(versions: list[Any], blid: str | None) -> dict[str, dict[str, str]]:
    """{map id: {room id: name}}, from the newest version of each map. Room numbers
    repeat across maps.
    """
    newest: dict[str, Any] = {}
    for version in versions:
        if blid is not None and getattr(version, "robot_id", None) != blid:
            continue
        map_id = getattr(version, "p2map_id", None)
        if not map_id:
            continue
        held = newest.get(map_id)
        if held is None or (getattr(version, "last_p2mapv_ts", 0) or 0) >= (
            getattr(held, "last_p2mapv_ts", 0) or 0
        ):
            newest[map_id] = version
    return {
        map_id: {
            str(room.room_id): room.name
            for room in getattr(version, "rooms_metadata", None) or []
            if getattr(room, "name", None)
        }
        for map_id, version in newest.items()
    }


class PrimeScheduleCoordinator(DataUpdateCoordinator[list[tuple[str, list[Any]]]]):
    """Schedules, quiet hours, favorites and room names, for the calendar and the
    switches.

    Why: docs/development/prime-robots.md#one-question-for-all-entities
    """

    #: How long an automation may act on an old schedule.
    UPDATE_INTERVAL = timedelta(minutes=15)

    def __init__(
        self,
        hass: HomeAssistant,
        rest: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
    ) -> None:
        # The base class allows None here; an entry is always given.
        self.entry: RoombaConfigEntry = config_entry
        self.rest = rest
        self.blid = blid

        #: {region id: name}. Kept here since the switches are built where nothing can be
        #: awaited. One name per number, the newest map's.
        self.room_names: dict[str, str] = {}
        #: The same per map. A schedule takes the names of its own map.
        self.room_names_by_map: dict[str, dict[str, str]] = {}
        #: None until read, or without any.
        self.quiet_hours: Any = None

        #: {0..6: abbreviation}, 0 = Sunday as at iRobot. In Home Assistant's language, which
        #: `calendar.day_abbr` does not follow.
        self.weekday_names: dict[int, str] = {}

        super().__init__(
            hass,
            _LOGGER,
            name=f"roomba_plus_prime_schedules_{blid}",
            update_interval=self.UPDATE_INTERVAL,
            config_entry=config_entry,
        )

    async def _async_load_weekday_names(self) -> None:
        """Once; see `weekday_names`."""
        if self.weekday_names:
            return
        from homeassistant.helpers.translation import (  # noqa: PLC0415
            async_get_translations,
        )

        try:
            table = await async_get_translations(
                self.hass, self.hass.config.language, "common", {DOMAIN}
            )
            record_success("weekday names")
        except Exception:  # noqa: BLE001
            record_failure("weekday names")
            _LOGGER.debug(
                "roomba_plus: could not load weekday names -- schedule labels "
                "will fall back to rooms and time", exc_info=True,
            )
            return
        resolved = {
            index: table[key]
            for index in range(7)
            if (key := f"component.{DOMAIN}.common.weekday_{index}") in table
        }
        if len(resolved) == 7:
            self.weekday_names = resolved

    async def _async_refresh_room_names(self) -> None:
        """Without an answer the old names stay."""
        try:
            from roombapy_prime.models import (  # noqa: PLC0415
                build_room_name_map,
                parse_active_map_versions,
            )

            raw = await self.rest.get_active_map_versions()
            versions = parse_active_map_versions(raw)
            names = build_room_name_map(versions, blid=self.blid)
            by_map = room_names_by_map(versions, self.blid)
            record_success("prime room name refresh")
        except Exception:  # noqa: BLE001
            record_failure("prime room name refresh")
            _LOGGER.debug(
                "roomba_plus: could not refresh room names for %s -- keeping the "
                "previous set", self.blid, exc_info=True,
            )
            return
        if names:
            self.room_names = names
        if by_map:
            self.room_names_by_map = by_map

    async def _async_refresh_favourites(self) -> None:
        """Read the list of favorites again. Without an answer the old one stays.

        Why: docs/development/prime-robots.md#one-question-for-all-entities
        """
        data = self.entry.runtime_data
        if data.prime_robot is None:
            return
        try:
            favourites = await async_favorites_attribute(self.entry)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("roomba_plus: could not refresh favourites", exc_info=True)
            return
        current = data.prime_favorites
        # In place: the buttons hold this very list.
        current.clear()
        current.extend(favourites)

    async def _async_read_quiet_hours(self) -> Any:
        """The quiet hours as roombapy-prime parses them, or None. Unopened: nobody knows
        yet what its `status` means.
        """
        data = self.entry.runtime_data
        rest = prime_rest(data)
        household = data.prime_household_id
        if rest is None or household is None:
            return None
        try:
            return await rest.get_dnd_settings(household)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("roomba_plus: could not read quiet hours", exc_info=True)
            return None

    async def _async_update_data(self) -> list[tuple[str, list[Any]]]:
        """(container id, schedules) per container. Kept that way because a change sends the
        whole container back.
        """
        from .prime_schedule_switch import (  # noqa: PLC0415
            async_read_schedule_containers,
        )

        await self._async_load_weekday_names()
        await self._async_refresh_room_names()

        # Read where they are written, not from the containers.
        self.quiet_hours = await self._async_read_quiet_hours()
        await self._async_refresh_favourites()

        containers = await async_read_schedule_containers(self.entry)
        if containers is None:
            # None is a failed reading, [] a robot without schedules.
            raise UpdateFailed("could not read schedules", translation_domain=DOMAIN, translation_key="schedules_unreadable")
        return containers


PRIME_STREAMS: tuple[str, ...] = ("shadows", "timeline", "live_map", "rejections")


def note_stream(data: RoombaData, stream: str) -> None:
    """A message came on this stream.

    Why: docs/development/prime-robots.md#a-silent-stream-raises-no-error
    """
    data.prime_stream_seen[stream] = _time.time()


def prime_reported_state(data: RoombaData) -> dict[str, Any]:
    """The state in the shape a Classic robot sends, from four shadows. Empty without
    any.

    Why: docs/development/prime-robots.md#shared-entities-read-one-translated-state
    """
    coordinator = data.prime_status_coordinator
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        return {}

    merged: dict[str, Any] = {}
    for name in ("classic", "ro-configinfo", "ro-stats", "ro-currentstate"):
        document = shadows.get(name)
        if isinstance(document, dict):
            merged.update(document)
    # `ro-configinfo` holds a password hash. By part of the name, so a new field is
    # caught too.
    for key in list(merged):
        low = key.lower()
        if any(
            mark in low
            for mark in ("password", "passwd", "secret", "token", "svcendpoints")
        ):
            merged.pop(key, None)
    # A drive home on its own is no mission.
    status = merged.get("cleanMissionStatus")
    if isinstance(status, dict) and (coordinator.driving_home_only if coordinator is not None else False) is True:
        merged["cleanMissionStatus"] = {**status, "cycle": "none"}
    return merged


def prime_current_state(data: RoombaData) -> Any | None:
    """The parsed `ro-currentstate`, or None.

    Why: docs/development/prime-robots.md#shared-entities-read-one-translated-state
    """
    coordinator = data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None
    raw = coordinator.data.get("ro-currentstate")
    if raw is None:
        return None
    from roombapy_prime.models import CurrentStateShadow  # noqa: PLC0415

    return CurrentStateShadow.from_json(raw)


def prime_mission_cycle(data: RoombaData) -> str:
    """The mission cycle of either kind of robot."""
    state = data.roomba_reported_state()
    cycle = (state.get("cleanMissionStatus") or {}).get("cycle", "")
    if cycle:
        return str(cycle)
    status = getattr(prime_current_state(data), "clean_mission_status", None)
    return str(getattr(status, "cycle", None) or "")


def prime_region_names_from_command(data: RoombaData) -> dict[str, str]:
    """{region id: name} from the last command: the map has no names for zones. Without
    regions the map has lost, since the command may be older.
    """
    last = prime_last_command(data)
    former = data.prime_former_room_names
    names: dict[str, str] = {}
    for region in (last or {}).get("regions") or []:
        if not isinstance(region, dict):
            continue
        region_id = region.get("region_id") or region.get("id")
        label = region.get("region_name")
        if region_id and label and str(region_id) not in former:
            names[str(region_id)] = str(label)
    return names


def _plan_is_pending(store: MissionTimerStore) -> bool:
    """Whether the timer holds a plan for a start just sent from here. Its key has a
    colon, a mission number has none.
    """
    mission_id = store.mission_id
    return isinstance(mission_id, str) and ":" in mission_id and bool(
        store.planned_rooms
    )


#: How far the command may lie from the start: two clocks.
_COMMAND_START_SLACK_SECONDS = 600


def _regions_of_start(
    last: dict[str, Any], status: dict[str, Any]
) -> list[str] | None:
    """The regions of the command that started this mission. [] for the whole home, None
    when the last command did not start it.
    """
    if not isinstance(last, dict) or last.get("command") not in ("start", "clean"):
        return None
    sent = last.get("time")
    started = status.get("mssnStrtTm") if isinstance(status, dict) else None
    if (
        isinstance(sent, (int, float)) and not isinstance(sent, bool)
        and isinstance(started, (int, float)) and not isinstance(started, bool)
        and started > 0
        and abs(float(sent) - float(started)) > _COMMAND_START_SLACK_SECONDS
    ):
        return None
    ids: list[str] = []
    for region in last.get("regions") or []:
        if not isinstance(region, dict):
            continue
        region_id = region.get("region_id") or region.get("id")
        if region_id is not None and str(region_id):
            ids.append(str(region_id))
    return ids


def prime_last_command(data: RoombaData) -> dict[str, Any]:
    """The robot's last command, on Prime from `rw-software`."""
    state = data.roomba_reported_state()
    last = state.get("lastCommand")
    if isinstance(last, dict) and last:
        return last
    coordinator = data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return {}
    raw = coordinator.data.get("rw-software")
    if not isinstance(raw, dict):
        return {}
    reported = raw.get("state", {}).get("reported") if "state" in raw else raw
    if not isinstance(reported, dict):
        return {}
    last = reported.get("lastCommand")
    return last if isinstance(last, dict) else {}


def note_prime_firmware(data: RoombaData) -> None:
    """Note the firmware version, and the time when it changes. Also called at setup:
    the first message can already be the update.
    """
    coordinator = data.prime_status_coordinator
    shadows = coordinator.data if coordinator is not None else None
    if not isinstance(shadows, dict):
        return
    raw = shadows.get("rw-software")
    if not isinstance(raw, dict):
        return
    version = SoftwareStatusShadow.from_json(raw).software_version
    if not version:
        return
    version = str(version)
    previous = data.last_firmware_version
    if previous is not None and version != previous:
        data.firmware_updated_at = _time.time()
        _LOGGER.info("Roomba+: firmware updated %s → %s", previous, version)
    data.last_firmware_version = version
