"""V4/Prime cloud coordinator for Roomba+.

Native async push coordinator for V4/Prime (cloud-only, ConnectionType.
CLOUD_ONLY) robots -- see ROOMBA_PLUS_VERSION_PLAN_v4_onwards.md for the
full architecture context and the reasoning behind this design (in
particular, why this is NOT the same shape as IrobotCloudCoordinator's
polling model, and why an earlier "make PrimeRobot look like a classic
Roomba object" design was considered and rejected).

Unlike IrobotCloudCoordinator (cloud_coordinator.py), this is NOT a
polling coordinator: there is no update_interval, no
_async_update_data(). Data arrives via roombapy-prime's
PrimeRobot.watch_mission_timeline() -- an AsyncIterator that yields on
every real mission-timeline event, reconnecting transparently across
connection drops with its own exponential backoff (roombapy-prime
v0.1.11a3+). This coordinator only needs to consume it and forward each
report via async_set_updated_data() -- it does not need its own
reconnect/retry logic layered on top.

UPDATE (roombapy-prime v0.1.11a5): this coordinator used to consume
watch_state() (the classic shadow delta channel) instead -- switched
after a live capture (chairstacker) proved the shadow's reported state
is byte-identical whether the robot is idle or actively cleaning. Live
mission status genuinely does not flow through that channel at all;
mission/timeline/report is the confirmed source instead. coordinator.data
is now a parsed MissionTimelineReport (roombapy_prime.models), not a raw
dict -- the event schema is confirmed live (see MissionTimelineReport's
own docstring), so there's no reason to keep it untranslated the way
the old shadow-delta placeholder was.

STILL NOT A COMPLETE STATE FACADE ON ITS OWN: mission/timeline/report
gives room/mission progress (which room, area, timestamps), not
battery level or docking boolean state -- see vacuum.py's activity
property for how the confirmed event types are used to approximate a
VacuumActivity, and its own caveats about which mappings are
live-confirmed vs. only historically-confirmed. Battery/dock/bin/tank
status IS confirmed and modeled now, from a DIFFERENT named-shadow
source -- see PrimeStatusCoordinator below, a separate coordinator for
exactly that data, not folded into this one.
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
    """Push coordinator for a single V4/Prime robot.

    coordinator.data: the most recently received MissionTimelineReport
    (roombapy_prime.models) -- room/mission progress, confirmed live
    (see that class's own docstring for the full evidence trail). NOT
    battery level or docking state -- see module docstring.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoombaConfigEntry,
        blid: str,
        prime_robot: PrimeRobot,
    ) -> None:
        #: NARROWED ONCE PER CLASS, not asserted at fifteen call sites.
        #:
        #: `DataUpdateCoordinator.config_entry` is `ConfigEntry | None`
        #: because the base class allows construction without one. All
        #: three coordinators in this file take a non-optional entry, so
        #: it is never None here -- mypy just cannot see that through
        #: the base class.
        #:
        #: A first attempt set the attribute on ONE of the three classes
        #: and rewrote the reads in all of them. A test caught it
        #: immediately. Three classes, three declarations.
        self.entry: RoombaConfigEntry = config_entry
        #: The region the robot is in or on its way to, by the timeline.
        self._last_room_id: str | None = None
        #: The start of the entry that said so, and its mission (4.9.1):
        #: an entry that began earlier is news about the past.
        self._last_place_ts: float | None = None
        self._last_place_mission: str | None = None
        #: What the robot lists as finished (prime_finished_rooms.py).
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
        #: Which mission the collected trail positions belong to. A new
        #: id clears them; the same id surviving a pause does not.
        self._trail_mission_id: str | None = None
        #: Since when the timeline watch runs without an error (monotonic).
        self._watching_since: float | None = None

    #: How long a restarted timeline watch must have run before it counts
    #: as working: a refused or failed subscribe ends it well within this.
    WATCH_SETTLED_SEC = 30.0

    @callback
    def note_connection_works(self) -> None:
        """The robot's shadows were just read: end a past watch error.

        Up to 4.9.1 only a timeline report did that, and the robot sends
        none before its next mission: one failed watch kept the robot
        unavailable until then on a working connection. A watch that has
        not restarted, or only just did, keeps its error."""
        since = self._watching_since
        if self.last_update_success or since is None:
            return
        if _time.monotonic() - since < self.WATCH_SETTLED_SEC:
            return
        self.last_update_success = True
        self.last_exception = None
        self.async_update_listeners()

    async def async_start(self) -> None:
        """Connects and starts the background watch_mission_timeline() consumer.

        Call once during entry setup, before the entry is considered
        ready. Mirrors async_config_entry_first_refresh()'s role for a
        poll-based coordinator, but there is no "first refresh" in the
        polling sense for a push source -- this only confirms the MQTT
        connection itself succeeds.

        IMPORTANT: login (where credential failures would surface, e.g.
        AuthCredentialsError) already happened earlier, via
        PrimeFactory.create_prime_robot() -- that's a separate phase
        (not yet built; see the version plan's Implementierungs-
        Checkliste, "_phase_connect_prime()") that constructs the
        PrimeRobot this coordinator receives already logged in.
        connect() here only opens the MQTT connection with an
        already-valid token, so the only failures possible at this
        point are connection-level (ShadowSSLError, ShadowConnectionError,
        or plain ShadowError for "connect failed"/"connect timed out") --
        never a credentials problem. All of them map to
        ConfigEntryNotReady, HA's standard "try again later" signal;
        there is no ConfigEntryAuthFailed case at this specific step.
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
        """Logs commands the robot refuses.

        THE LIBRARY HAS OFFERED THIS FOR MONTHS AND NOTHING CALLED IT.
        `watch_rejected_commands()` subscribes to
        `{irbt_prefix}/things/{blid}/rejected/report`, and it answers a
        question this project has asked repeatedly in the field: a
        command call returns without an exception and the robot does
        nothing -- was it refused, or did it go nowhere?

        Every occurrence so far has been diagnosed by elimination.
        `schedHold` is accepted and ignored. A vacuum command against a
        fitted pad plate is refused. Two very different failures that
        look identical from here.

        AT MOST ONE LOG LINE PER MINUTE, and that ceiling is the point.
        A rejection stream nobody asked for must not fill a journal;
        this is instrumentation, not a feature, and it should cost
        nothing when everything works.

        NO ENTITY, DELIBERATELY. Nothing is known about what the robot
        puts in this payload -- whether it names the command, carries a
        reason code, or arrives at all. Building a sensor on an
        unobserved shape would be inventing a contract; a log line
        reports what came without claiming to understand it.

        EXPECTED TO YIELD NOTHING, WHICH IS ALSO A RESULT. This rides
        the irbt namespace, and @utkjmitch has just shown that timeline
        reports do NOT arrive on the shadow topic this integration
        subscribes to. The same namespace once went silent for three
        alpha releases while shadow traffic continued. If this watcher
        never fires, that is evidence about the namespace rather than
        about the robot.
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
                # No irbt topic prefix on this account -- the topic
                # cannot be built. Not an error and not worth retrying:
                # the prefix arrives with the login or not at all.
                #
                # AND IT SILENCES MORE THAN THIS WATCHER. The same
                # `deployment["irbtTopics"]` value builds the live map
                # and the mission timeline, which back off to five
                # minutes rather than failing visibly -- @chairstacker
                # saw every live-map counter at zero mid-mission with no
                # error anywhere. So a `debug` line here is the third
                # quiet symptom of one missing field, not a local
                # detail.
                #
                # NOT ESCALATED TO A REPAIR ISSUE, yet, because the
                # value is legitimately optional: it is
                # deployment-dependent (v028/v029/v030 all seen) and the
                # vendor's own app carries `kEmptyIRBTTopicPrefix` as an
                # expected cause. Telling an owner their setup is broken
                # when iRobot's own client treats absence as normal
                # would be worse than the current silence.
                #
                # WHAT WOULD SETTLE IT: the app reads this from a
                # second, robot-scoped source that this integration does
                # not call -- `GET /v1/robot/discover/{blid}`, which
                # returns both prefixes directly. roombapy-prime only
                # calls `/v1/discover/endpoints?country_code=`. If an
                # account missing the login-side value has it there,
                # this stops being optional and becomes a fallback worth
                # building. Nobody has checked, because it needs an
                # account where the prefix is actually absent.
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
        """Runs for the lifetime of the config entry -- cancelled
        automatically by HA's own config-entry unload machinery
        (ConfigEntry._async_process_on_unload cancels every task
        started via async_create_background_task), not by anything in
        this class itself.

        watch_mission_timeline() itself reconnects transparently across
        connection drops, with its own exponential backoff (see
        roombapy-prime v0.1.11a3+) -- this loop only forwards whatever
        it yields; it does not itself need reconnect/retry logic for a
        plain connection drop.

        DEFENSIVE OUTER RETRY LOOP (added alongside the same fix in
        PrimeStatusCoordinator._async_watch_status_updates() -- a real
        field report, chairstacker, showed the vacuum entity's own
        activity stuck on "Cleaning" long after the robot had actually
        finished and returned to dock, at the same time and likely the
        same underlying cause as that other coordinator's own sensors
        going stale/Unknown. This method previously had the exact same
        gap: a single unexpected exception (even though
        watch_mission_timeline() is "designed to retry forever
        internally" per its own docstring) would end this task
        PERMANENTLY for the rest of the session, silently freezing
        activity/extra_state_attributes at whatever the last-received
        event happened to be -- exactly matching what was reported.
        Now degrades to "retry after a short delay" instead -- for
        BOTH an exception AND the generator simply ending on its own
        (also anomalous: watch_mission_timeline() is meant to run
        forever, so either case gets the same backoff-and-retry
        treatment, never an immediate, undelayed re-call)."""
        backoff = 5.0
        while True:
            try:
                self._watching_since = _time.monotonic()
                async for delta in self.prime_robot.watch_mission_timeline():
                    # Feeds the same freshness signal Classic robots use.
                    #
                    # GAP FOUND IN THE FIELD (DaRealGuGu): Prime never
                    # touched last_mqtt_message_ts at all -- it is written
                    # only from callbacks.py, which is a Classic-only code
                    # path. Every staleness check built on it therefore
                    # sat permanently silent for Prime robots.
                    #
                    # His symptom is exactly what that allows: the mission
                    # event sensor froze on "fin" and the dock status
                    # stopped moving, both at once, while the integration
                    # reported itself perfectly healthy. Two independent
                    # sensors stopping together points at the stream, not
                    # at either sensor -- and nothing was watching the
                    # stream.
                    #
                    # A watch that stops DELIVERING without ever RAISING
                    # is invisible to the error path above: the generator
                    # simply never yields again. A timestamp is the only
                    # thing that distinguishes "quiet because nothing is
                    # happening" from "quiet because the stream died".
                    self.entry.runtime_data.last_mqtt_message_ts = _time.time()
                    note_stream(self.entry.runtime_data, "timeline")
                    # `payload` IS `dict | str` ON THE WIRE TYPE. A
                    # string arrives when the broker delivers something
                    # unparsed, and `from_json` wants the dict.
                    #
                    # Only visible against an installed roombapy-prime:
                    # an editable install let mypy read the working tree
                    # and resolve it differently, so this passed locally
                    # and failed in CI.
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
                    # NOT INSTRUMENTED: a watcher ending is the normal
                # shape of a disconnect, and the reconnect
                # machinery already reports what matters.
                "roomba_plus: V4/Prime watch_mission_timeline() for %s ended without "
                    "an exception (unexpected -- it's meant to run forever) -- retrying in %.0fs",
                    self.blid, backoff,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._watching_since = None
                _LOGGER.exception(
                    # NOT INSTRUMENTED: a watcher ending is the normal
                # shape of a disconnect, and the reconnect
                # machinery already reports what matters.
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
        """One timeline report: where the robot is, and what it finished."""
        self._follow_robot(report)
        for room in self._finished_rooms.update(report, self._last_room_id):
            self._fire_room_completed(room)

    def _follow_robot(self, report: Any) -> None:
        """Move the room display to where the timeline says the robot is.

        WHERE THE ROBOT IS, NOT WHAT IT FINISHED. The two were one until
        4.9.1: `room_completed` fired for the room before whenever this
        one changed, so also for a room skipped or stopped in, and not at
        all when Home Assistant restarted in the middle of it (@tmendo).
        """
        newest = next(iter(getattr(report, "event", None) or []), None)
        if newest is not None and not _event_places_robot(newest):
            # A DRIVE THROUGH ANOTHER REGION IS NOT A ROOM CHANGE (#280,
            # @LasseBSJ). On the way to its first room his robot crossed
            # regions 10 and 11, and the timeline's newest entry became
            # a `traversal`. Read as "no room", that made room 14 the
            # room just left: the display moved to the second room 50
            # seconds into the mission, while the robot had not reached
            # the first. Only an entry that says where the robot is (a
            # room, a drive, the end) moves the room; any other leaves
            # it as it was.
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
            # NEWS ABOUT THE ROOM BEFORE. A Roomba Mini drives to the next
            # room, sends the entry of the last one once more, and closes
            # it then. Read as being back in that room, the display moved
            # on a second time, one room ahead of the robot.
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
                # Both, because an automation keyed on the name breaks
                # when somebody renames a room in the iRobot app, and
                # one keyed on the id is unreadable in a trace.
                "room_id": room.region_id,
                "room_name": name,
                "mission_id": room.mission_id,
                "duration_sec": room.duration_sec,
                # B4 (4.6.0): the Home Assistant area of the room.
                **async_room_area_fields(self.hass, self.entry, name, room.region_id),
            },
        )

    def _show_room(self, region_id: str, *, entered: bool) -> None:
        """Show the room the timeline names, in it or on the way there.

        THE ROBOT SAYS WHICH ROOM, so the clock does not guess it (4.9.1,
        @tmendo). Until then a mission with a plan moved on only once the
        robot had left the room shown, and the room estimates ran ahead of
        that: his Mini was still in the hallway while the display, and the
        automation that skips by it, had gone on to the bedroom.
        `enter_room` is what a Classic robot's position calls: the display
        follows the robot in its own order, and a room that is not in the
        plan changes nothing.

        A MISSION WITHOUT A PLAN (4.6.0, C78) -- a whole-home clean, one
        started on the robot -- gets its list this way, room by room as
        the robot enters them. Only then: a drive may still end elsewhere.
        The drive to the dock names no room, and the last one stays.

        A region without a name is left out rather than shown as a number.
        """
        try:
            store = self.entry.runtime_data.mission_timer_store
            if store is None or store.mission_id is None:
                return
            name = self._room_name(region_id)
            if name is None and region_id in store.planned_rooms:
                # A plan keeps the id of a region the cloud has no name for.
                name = region_id
            if name is None or not (entered or name in store.planned_rooms):
                return
            store.enter_room(name, self.hass, self.entry.entry_id)
        except Exception:  # noqa: BLE001 -- room progress must not stop the stream
            _LOGGER.debug("Prime timeline: could not note the room", exc_info=True)

    def _room_name(self, region_id: str) -> str | None:
        """The display name for a region id, if the cloud knows one."""
        # `prime_room_names`, NOT the Classic cloud coordinator.
        #
        # A Prime entry has no `cloud_coordinator` at all, so this
        # returned None for every region -- and it feeds the `room_name`
        # field of the event a caller automates on. "Kitchen finished"
        # arrived without the kitchen.
        #
        # `prime_room_names` is flat and holds rooms and zones together,
        # which also makes this work for a zone clean.
        # The names of the map the robot is on (#321).
        name = prime_names_here(loaded_data(self.entry)).get(str(region_id))
        return str(name) if name else None

    def _request_parts_refresh_on_mission_end(self, report: Any) -> None:
        """Refreshes the consumable parts once a mission finishes.

        WHY THIS IS NEEDED. Consumable counters only move when the robot
        cleans, and the parts coordinator polls every six hours. So a
        mission that ended at 06:08 showed unchanged filter and brush
        hours until the next poll -- @chairstacker saw his four
        maintenance sensors update at 12:14, when he restarted Home
        Assistant, and nothing at all at six o'clock.
        
        Six hours of stale data on values that changed once, at a moment
        we are told about. Polling faster would be the wrong fix: it
        would be a cloud request every few minutes for data that moves
        twice a day.

        The mission-end event is the exact trigger. Requested rather than
        awaited, because this runs inside the shadow stream and a cloud
        round trip must not stall it.
        """
        try:
            # THE FIELD NAMES ARE `event` AND `fin_events`, checked
            # against the model rather than assumed. A first draft used
            # `events`, which does not exist -- getattr would have
            # returned None silently and this would never have fired,
            # producing exactly the symptom it was written to fix.
            #
            # `fin_events` is checked first: the library separates final
            # events out, so its presence is the most direct signal.
            # `event` is the general list and may carry the "fin" entry
            # instead, depending on how the delta arrived.
            #
            # "fin" specifically, not "evac": a self-emptying base can
            # empty mid-mission and the robot carries on afterwards.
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



#: Timeline entries that end a mission: the robot is in no room after.
_MISSION_END_EVENT_TYPES: Final = frozenset({"fin"})
#: `reason` of a drive to the dock to wash the pads in the middle of a
#: mission (@tar-gezed's Combo 416).
_DOCK_PAD_WASH: Final = 11


def _event_places_robot(event: Any) -> bool:
    """Whether a timeline entry says which room the robot is in (#280).

    A room, a drive (to a room or to the dock) or the mission's end do.
    A drive through a region on the way (`traversal`), relocalising,
    the start, a pad wash or an error do not: the robot is where the
    last entry that did say so put it. Nor does the drive to the dock for
    a pad wash (4.9.1): the robot comes back to the room it left.
    """
    travel = getattr(event, "travel", None)
    if travel is not None and travel.reason == _DOCK_PAD_WASH:
        return False
    return (
        getattr(event, "room", None) is not None
        or travel is not None
        or getattr(event, "event_type", None) in _MISSION_END_EVENT_TYPES
    )


#: The setting whose value a settings line shows (#279). Every other
#: setting is named, never valued.
_TRACED_SETTING: Final = "suctionLevel"


def describe_settings_update(payload: object) -> str:
    """One `rw-settings` update/accepted as a log line (#279).

    @rafgirao's Max 600 reported a new suction level and, a fraction of a
    second later, the one before. Whether that second report carries the
    whole settings document (a stale snapshot) or the level alone (a
    deliberate step back), and whether a desired value from another
    client came in between, is what this line shows: the shadow's
    version and time, which keys each side carries, the suction level on
    each side with the time the cloud recorded it, and whether the writer
    set a client token (Roomba+ does not). Names and the one level only,
    no other values.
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
    """CONFIRMED NECESSARY (real field report, chairstacker, with
    screenshots showing the exact failure): AWS IoT Device Shadow's
    own "update/accepted" messages echo back ONLY the fields that
    were actually part of that specific update -- NOT the shadow's
    full current reported state (well-documented AWS behavior, and
    directly confirmed by this exact bug: starting a mission caused
    "ro-currentstate" to receive a small update, presumably just its
    own mission-status sub-fields, and every OTHER already-known
    ro-currentstate field -- detected_pad, dock, runtime_stats, and
    more -- simultaneously went to Unknown; meanwhile rw-settings,
    which received no update at all during that window, correctly
    kept showing its real, seeded value throughout, proving the
    connection/push mechanism itself was fine the whole time).

    A plain dict replacement (this function's own predecessor) treats
    each update as if it were the complete state, discarding every
    previously-known field the new update doesn't happen to mention.
    This merges recursively instead -- new keys/values are added or
    overwritten at whatever depth they appear at, but any existing
    key NOT present in the new update is preserved untouched, at
    every level of nesting (not just the shadow's own top level).

    SECOND REAL BUG FOUND AND FIXED IN THIS SAME FUNCTION (chairstacker,
    a later report): battery specifically still went to "Unknown"
    immediately on mission start, even with the fix above in place --
    the exact same "explicit null vs missing key" class of bug this
    project has hit 12+ times elsewhere (dict.get(key, default) only
    guards a MISSING key, not a PRESENT key whose value is explicitly
    null). A mission-start update apparently includes "batPct": null
    explicitly, rather than omitting the key -- likely the shadow's own
    way of saying "no fresh reading yet for this field in THIS
    particular update", not "this value is now genuinely unknown". The
    loop below now treats an explicit null the same as a missing key
    when a real existing value is already present -- new information
    always wins, but null is never treated as new information capable
    of clobbering a real one.

    CONSIDERED, NOT ACTED ON (no confirmed field evidence either way,
    unlike the null case above): the same "no new info in this update"
    signal COULD in principle also show up as an empty list rather
    than an explicit null for a list-typed field (this project's own
    models confirm exactly one such field, CurrentStateShadow.p2maps)
    -- an empty list overwriting a previously non-empty one would lose
    data the same way null did for batPct. Deliberately NOT guarded
    against here: unlike null, an empty list is also a genuinely
    plausible REAL value (e.g. "no pending maps right now"), so
    guarding it without confirmed evidence risks the opposite mistake
    -- refusing to accept a real, legitimate emptying. If p2maps (or
    any other list field) is ever observed reverting to a stale,
    non-empty value the way battery did, this is the first place to
    look."""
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
    """Push coordinator for ALL eight named shadows at once -- battery/
    dock/bin/tank/pad status (ro-currentstate), connection status
    (rw-constatus), schedule (rw-schedule), software (rw-software),
    stats (ro-stats), services (ro-services), config info
    (ro-configinfo), and settings (rw-settings). Separate from
    PrimeCoordinator above deliberately: that one is built specifically
    around watch_mission_timeline()'s own confirmed event schema, and
    mixing a second, differently-shaped data source into it would mean
    every listener has to know which kind of update just arrived.

    coordinator.data: dict[str, dict[str, Any]] -- shadow name (e.g.
    "ro-currentstate") -> that shadow's raw reported-state dict.
    Deliberately raw, not pre-parsed into roombapy_prime's own typed
    models here -- individual sensor entities call e.g.
    CurrentStateShadow.from_json(coordinator.data.get("ro-currentstate", {}))
    themselves when reading their own value, the same way
    PrimeMissionEventSensor already reads PrimeCoordinator's own
    MissionTimelineReport. Kept generic and shadow-agnostic here so
    adding a sensor for a DIFFERENT shadow later (e.g. ro-stats'
    lifetime battery-cycle counters) never needs this coordinator
    itself touched again -- only the seed-fetch list below, if a new
    shadow is added to it.

    Seeded via ALL EIGHT NAMED shadows fetched once at startup (not just
    ro-currentstate) specifically BECAUSE watch_named_shadows_updates()
    is a single "+" wildcard covering every named shadow already --
    the push side receives updates for all of them regardless, so
    seeding only one and discarding the rest of what the SAME
    subscription delivers would be wasteful and would need redoing
    the moment a second shadow's data becomes a sensor.

    NOT a polling coordinator (update_interval=None), but unlike
    PrimeCoordinator, this data source needs an explicit seed:
    watch_named_shadows_updates() only delivers updates going forward
    (nothing arrives until a shadow's reported state next changes), so
    async_start() does the seed-fetch first -- this coordinator would
    otherwise report no data at all until the first live change on
    each shadow, which could be a long wait for a slowly-changing
    value like battery percentage.

    watch_named_shadows_updates() itself is a genuinely new,
    NOT-YET-LIVE-TESTED mechanism as of this writing (see its own
    docstring in roombapy-prime) -- reasoned and safety-checked (a
    single-level "+" wildcard on update/accepted, confirmed distinct
    from the multi-level "#" wildcard already ruled out elsewhere),
    but the FIRST real confirmation that named shadows push updates
    via this specific channel is still pending. If it turns out they
    don't push updates this way in practice, this coordinator would
    silently stay at its seed values forever, with no error -- worth
    watching for in practice, not yet confirmed either way.
    """

    # The eight named shadows this project has confirmed exist and
    # modeled the content of (see roombapy-prime's own
    # verify_named_shadows.py KNOWN_SHADOWS/CANDIDATE_SHADOWS for the
    # same list) -- NOT the classic/unnamed shadow (see
    # CLASSIC_SHADOW_KEY below for that one).
    NAMED_SHADOWS: Final[tuple[str, ...]] = (
        "rw-settings", "rw-constatus", "rw-schedule", "rw-software",
        "ro-currentstate", "ro-stats", "ro-services", "ro-configinfo",
    )

    # THE UNNAMED SHADOW. Read with get_state() rather than
    # get_named_shadow(), which is the whole difference: a Prime robot
    # has nine shadows, eight named and one without a name.
    #
    # THE KEY IS CALLED "classic" AND THAT NAME IS MISLEADING. It
    # describes the shadow's FORMAT -- the same shape a Classic robot's
    # state object has -- not the robot. This is a V4/Prime shadow on a
    # V4/Prime robot, and nothing here touches Classic hardware.
    #
    # Kept as-is because the string appears in every diagnostics
    # download testers have sent, and renaming it would make older
    # reports harder to compare against newer ones. The confusion is
    # real: it prompted "why classic shadows? we are on prime robots".
    #
    # It carries CapabilityFlags (cap) and
    # DockCapabilities (nested under ro-currentstate.dock.cap instead),
    # the only per-device hardware-capability data found anywhere in
    # this project so far (see ClassicShadowState's own docstring,
    # roombapy-prime's models/robot_info.py). SEED-ONLY, deliberately
    # NOT added to _async_watch_status_updates()'s push loop below:
    # hardware capabilities don't change at runtime, so a single fetch
    # is sufficient forever, and this shadow's own push behavior is
    # separately unconfirmed (see this class's own docstring above) --
    # no reason to depend on an unconfirmed mechanism for data that
    # doesn't need live updates anyway.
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
        #: NARROWED ONCE PER CLASS, not asserted at fifteen call sites.
        #:
        #: `DataUpdateCoordinator.config_entry` is `ConfigEntry | None`
        #: because the base class allows construction without one. All
        #: three coordinators in this file take a non-optional entry, so
        #: it is never None here -- mypy just cannot see that through
        #: the base class.
        #:
        #: A first attempt set the attribute on ONE of the three classes
        #: and rewrote the reads in all of them. A test caught it
        #: immediately. Three classes, three declarations.
        self.entry: RoombaConfigEntry = config_entry
        #: A Classic robot set up over the cloud (#265): a refused status
        #: subscription is then worth a repair issue, see `_note_refused`.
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
        #: THE CLASS THAT READS THIS IS NOT THE CLASS THAT SET IT.
        #
        #: `_note_phase_for_timer` lives here and touches
        #: `self._trail_mission_id`, which was only ever initialised in
        #: PrimeCoordinator -- a different class that this one does not
        #: inherit from. So the whole phase-update block raised
        #: AttributeError on its first line, every time, and a
        #: best-effort `except` filed it at DEBUG.
        #
        #: Everything downstream of that line therefore never ran: the
        #: status-side trail clearing, the observed dock position, and
        #: the mission timer store's on_phase_run. Found by @utkjmitch
        #: from overnight debug logs, hourly, on every install.
        self._trail_mission_id: str | None = None
        #: The phase of the previous shadow update, for the stuck event
        #: (4.6.0). None until the first one.
        self._previous_phase: str | None = None
        #: The cycle of the previous update, for the presence history.
        self._previous_cycle: str | None = None
        #: Whether the robot drives home with no mission: sent to the
        #: dock after its mission had ended (4.9.1, _note_mission_start).
        self.driving_home_only = False
        #: The running mission's estimate, seconds (B11, 4.6.0).
        self._mission_estimate_sec: float | None = None

    async def async_start(self) -> None:
        """Seeds initial data by fetching ALL eight named shadows once,
        then starts the background watch_named_shadows_updates()
        consumer.

        Call once during entry setup, after PrimeCoordinator.async_start()
        (which already opened the shared MQTT connection) -- this does
        NOT call prime_robot.connect() itself, reusing the existing
        connection rather than opening a second one.

        Each shadow is fetched independently -- one timing out (e.g. a
        genuinely tier-dependent shadow this specific device doesn't
        support) does not prevent the others from seeding successfully,
        logged as a warning rather than aborting setup entirely. Only
        raises ConfigEntryNotReady if EVERY shadow fails, since that
        specifically suggests a real connectivity problem rather than
        per-shadow tier differences.
        """
        seeded: dict[str, dict[str, Any]] = {}
        last_exc: Exception | None = None
        for name in self.NAMED_SHADOWS:
            try:
                response = await self.prime_robot.get_named_shadow(name)
            # A REFUSED SUBSCRIPTION IS ONE SHADOW TOO. @takacstiborap's
            # Roomba 205: the cloud's policy refuses `rw-schedule` for that
            # model, and the refusal -- not a ShadowError -- failed the
            # whole entry, on every reload. What reads the shadow stays
            # empty instead.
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
            # Same `dict | str`: a string payload carries no shadow.
            _payload = response.payload if isinstance(response.payload, dict) else {}
            seeded[name] = _payload.get("state", {}).get("reported", {})

        if not seeded and last_exc is not None:
            raise ConfigEntryNotReady(
                f"Could not fetch any named shadow for V4/Prime robot {self.blid}: {last_exc}",
                translation_domain=DOMAIN,
                translation_key=cloud_errors.translation_key(last_exc),
                translation_placeholders=cloud_errors.translation_placeholders(last_exc),
            )

        # NEW (this session): one-time seed of the classic/unnamed shadow
        # (see CLASSIC_SHADOW_KEY's own docstring above) -- deliberately
        # NOT counted towards the "every shadow failed" check above,
        # since the eight named shadows are the ones this coordinator's
        # own ConfigEntryNotReady guard was built around; this one
        # failing shouldn't block setup on its own.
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
        """A Classic robot on the cloud whose status the cloud refuses.

        @gloopy-purple-liquid's Combo Essentials (#265): every status
        subscription refused, commands still delivered, the state frozen
        at its first reading. Only for a Classic robot: on a Prime robot a
        refusal is one shadow its model lacks (@takacstiborap's 205), and
        it carries on without it.
        """
        if self.classic_on_cloud and isinstance(exc, SubscriptionRejectedError):
            async_note_classic_on_cloud(self.hass, self.entry, refused=True)

    async def _async_watch_status_updates(self) -> None:
        """Runs for the lifetime of the config entry. Parses each
        incoming response's own .topic to determine which named shadow
        it belongs to (the wildcard resolves to the real shadow name
        in the actual message), and RECURSIVELY merges just the fields
        present in that update into the shadow's own already-known
        data (see _deep_merge_reported()'s own docstring for why a
        plain replace was a real, confirmed bug) -- every other
        shadow, and every field within THIS shadow not mentioned in
        the update, is left untouched.

        DEFENSIVE OUTER RETRY LOOP (added after a real field report --
        chairstacker: sensors got stuck reporting stale/Unknown values
        after some activity, and only a full HA restart -- not just
        reloading the integration -- fixed it): roombapy-prime's own
        watch_named_shadows_updates() already reconnects transparently
        across connection drops with unbounded retries (see its own
        docstring) -- a plain connection drop should never reach here
        at all. This outer loop exists as a second, coordinator-level
        safety net for anything ELSE that could end the inner
        generator unexpectedly (a bug in this method's own parsing
        below, an edge case the library's reconnect logic doesn't
        cover, etc.) -- so a single unexpected error degrades to
        "retry after a short delay" rather than "this coordinator is
        now permanently dead until Home Assistant itself restarts".
        Exact root cause of the original field report not confirmed
        from this fix alone -- this is a resilience improvement
        regardless of what specifically caused it."""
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
                    # NOT INSTRUMENTED: a watcher ending is the normal
                # shape of a disconnect, and the reconnect
                # machinery already reports what matters.
                "roomba_plus: V4/Prime watch_named_shadows_updates() for %s ended without "
                    "an exception (unexpected -- it's meant to run forever) -- retrying in %.0fs",
                    self.blid, backoff,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._note_refused(exc)
                _LOGGER.exception(
                    # NOT INSTRUMENTED: a watcher ending is the normal
                # shape of a disconnect, and the reconnect
                # machinery already reports what matters.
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
        # "Running" while the battery charges (4.6.0).
        with contextlib.suppress(Exception):
            note_prime_shadows(self.hass, self.entry, updated)
        self.async_set_updated_data(updated)

    async def _async_read_shadow(self, name: str) -> dict[str, Any] | None:
        """One named shadow as the cloud has it now, None if it can't be
        read."""
        try:
            response = await self.prime_robot.get_named_shadow(name)
        except CloudError as exc:
            _LOGGER.debug("roomba_plus: could not re-read %r for %s: %s", name, self.blid, exc)
            return None
        payload = response.payload if isinstance(response.payload, dict) else {}
        return (payload.get("state") or {}).get("reported") or {}

    async def async_reread(self) -> bool:
        """Read the shadows again; whether the robot answers as connected.

        A SHADOW ONLY SAYS WHAT CHANGES WHILE WE LISTEN. Up to
        4.9.1 the shadows were read once, at setup. When the cloud lost
        the robot and our own connection was down as it came back, that
        update was gone for good: the robot stayed unavailable until the
        entry was reloaded.

        `rw-constatus` is read first, so a robot that is still away costs
        one request, and applied last, so the entities come back with the
        current state rather than the one from before the outage.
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
        # A push that came meanwhile is newer than what was read.
        if constatus and (self.data or {}).get("rw-constatus") is known:
            self._take_shadow("rw-constatus", constatus)
        return answered

    def _schedule_mission_history_sync(self) -> None:
        """Fetch the mission history now that a mission has ended.

        Fire-and-forget: this runs inside shadow processing, and a slow
        or failing REST call must not hold up the state update that
        every entity is waiting on.

        Guarded against overlap -- `charge` can arrive more than once
        for one mission (a robot that settles, or a shadow resend), and
        two syncs racing would double-count nothing but would waste a
        round trip each time.
        """
        if self._history_sync_running:
            return
        if self.config_entry is None:
            return
        if loaded_data(self.config_entry) is None:
            return

        # Bound outside the closure: mypy cannot carry the None checks
        # above into a nested function, and neither can a reader.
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
                # Not fatal: the six-hourly sync and the next mission end
                # both try again. Logged rather than raised so a cloud
                # blip does not surface as a broken mission.
                _LOGGER.debug(
                    "roomba_plus: mission-end history sync failed",
                    exc_info=True,
                )
                added = 0
            finally:
                self._history_sync_running = False
            # DEMAND CLEANING AFTER THE MISSION (4.5.0), as Classic does
            # after its cloud records arrive. Only here, at a mission
            # end the cloud has recorded -- not after setup's import of
            # the history or the six-hourly reconcile -- and only for a
            # mission this coordinator watched run, so a backlog synced
            # after a restart does not start a room.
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

        # A background task (4.5.0): cancelled on unload rather than
        # awaited. It waits on the mission-store lock and the cloud, and
        # may start a room -- none of which should outlive the entry.
        entry.async_create_background_task(
            self.hass, _run(), "roomba_plus_prime_mission_end_sync"
        )

    def _note_dock_position(self) -> None:
        """Records where the robot is while charging, as the dock.

        The FIRST point of a mission is also at the dock, and it is
        tempting to use -- but the stream only starts once it is asked
        for, by which time the robot has begun to move. The last point
        while charging is the one that is unambiguously on the dock.

        Where the first point earns its keep is as a cross-check: if the
        two ends of a mission agree, the dock did not move during it.
        Not done here, because a disagreement has no better answer than
        the docked reading anyway.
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
        """A mission began: tell the presence manager when (4.6.0).

        The presence manager learns its best cleaning window from when
        cleans start; Classic tells it from the MQTT mission start
        (callbacks.py), and on Prime nothing did, so the optimal clean
        window had no history. A start is the cycle leaving `none` for
        anything but an emptying at the dock. Not for the first update
        after setup, which is no start that Home Assistant saw.

        NOR FOR A DRIVE HOME ON ITS OWN (4.9.1, @tmendo's Mini). The
        cycle of every drive home he sent or his robot made is `dock`:
        at the end of a mission `clean`, `dock`, `none`, and for a robot
        sent home three minutes after its mission had ended `none`,
        `dock`, `none`, with the finished mission's number and id. The
        second is no mission: it stays `none` here, so a clean that
        starts out of it is still a start.
        """
        status = (shadows.get("ro-currentstate") or {}).get("cleanMissionStatus") or {}
        cycle = status.get("cycle")
        if not isinstance(cycle, str):
            return
        self.driving_home_only = cycle == "dock" and self._previous_cycle == "none"
        if self.driving_home_only:
            return
        previous, self._previous_cycle = self._previous_cycle, cycle
        # B12 (4.6.0): the battery the mission uses (mission_battery.py).
        data = self.entry.runtime_data
        level = (shadows.get("ro-currentstate") or {}).get("batPct")
        if previous not in (None, "none") and cycle != "none":
            mission_battery.note_level(data, level)
            # B11 (4.6.0): the estimate the run was given, while there is
            # one -- the timer store forgets it when the mission ends.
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
                # With the fixed time per mission (4.9.0), as on Classic.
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
        # B2 (4.6.0): the start as an event. Who and where come from the
        # last command, and only from a recent one (mission_started.py).
        initiator, scope, rooms = prime_start_details(self.entry.runtime_data)
        fire_mission_started(
            self.hass, self.entry,
            initiator=initiator, scope=scope, rooms=rooms,
            mission_number=status.get("nMssn"),
        )
        # 4.8-10: the outside sensors at the start, for the dirt correlation.
        capture_snapshot(self.hass, self.entry)
        manager = self.entry.runtime_data.presence_manager
        if manager is None:
            return
        try:
            manager.record_clean_event(dt_util.utcnow())
        except Exception:  # noqa: BLE001 -- a history entry must not stop the stream
            _LOGGER.debug("Prime: could not record the clean for presence", exc_info=True)

    def _forget_the_finished_mission(self) -> None:
        """Clear the mission timer once no mission runs, as on Classic.

        Left as it was, the attributes of the progress sensor stayed and
        their minutes ran on with the clock. A plan for a clean just sent
        from here stays: its mission has not begun."""
        store = self.entry.runtime_data.mission_timer_store
        if store is None or store.mission_id is None or _plan_is_pending(store):
            return
        store.clear(self.hass, self.entry.entry_id)

    def _note_stuck(self, shadows: dict[str, Any]) -> None:
        """Fire `roomba_plus_stuck` when the robot reports `phase: stuck` (4.6.0).

        A Prime robot says so: `stuck` is one of its phases (seen live on
        a Y351020). So does a Classic robot, which may also just go quiet
        (stuck.py); the event and its fields are the same, with nothing
        filled in that Prime does not report -- no stuck counter, no
        position, no silence.

        Once per transition into `stuck`, and not for the first update
        after setup: a robot already stuck then was stuck before Home
        Assistant could tell anyone.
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
        """The plan of a mission that has just started (#259).

        FROM THE ROBOT'S LAST COMMAND, as Classic does: a room clean
        started in the app, by a schedule or by Home Assistant carries
        its regions there. @woopstar's three rooms from the app had no
        plan here, so progress and the end time followed nothing.

        AND THE LAST MISSION'S PLAN GOES. A new mission number reset the
        room index but kept the planned rooms, so his app run showed the
        `12` of an earlier mission as its current room for hours. With no
        usable command the plan is the whole home, which the timeline
        fills room by room (`_show_room`).

        `keep`: Home Assistant wrote a plan for this start moments ago,
        and the command it sent may not have reached the shadow yet.
        That plan stays unless the command says otherwise.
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
        """Feeds phase transitions to MissionTimerStore.

        The store tracks a RUNNING mission -- elapsed time, time in the
        current room, remaining estimate -- and it only works if
        something tells it when running starts and stops. Classic does
        that from its MQTT phase handler; this is the Prime equivalent.
        
        Creating the store without this would have been the same mistake
        as filling MissionStore while no sensor read it: a store that
        exists, is persisted, and stays empty forever.

        Best-effort throughout: a progress estimate is not worth taking
        down the shadow stream for.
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
            # A MISSION THIS RUN OF HOME ASSISTANT SAW (4.5.0), for the
            # demand cleaning after it: missions that ran while Home
            # Assistant was down arrive with the first sync after a
            # restart and must not start a room.
            if phase == "run" and status.get("cycle") not in (None, "", "none", "evac"):
                self._watched_a_mission = True
            # A DOCKED ROBOT IS STANDING ON THE DOCK, which makes the
            # last position in the stream a fresher dock location than
            # the map bundle's -- the bundle remembers where the dock
            # stood when the map was built, and a moved dock is never
            # corrected there.
            #
            # OBSERVED BEFORE THE TRAIL IS CLEARED, a few lines below.
            # A new mission number empties the list, and a reading
            # taken afterwards would find nothing. In practice the
            # number changes when the next mission STARTS rather
            # than while charging, so the two rarely meet -- but the
            # order is the difference between rarely and never.
            #
            # Read at `charge` rather than at the end of the mission:
            # the trail is cleared when the NEXT mission starts, so it
            # is still intact here, and `charge` is the one phase where
            # the robot is unambiguously on the dock rather than on its
            # way to it.
            if phase == "charge":
                self._note_dock_position()

                # SYNC THE HISTORY WHEN A MISSION ENDS.
                #
                # @chairstacker: `area_cleaned_today` read 0.0 after a
                # successful mission, and `clean_streak` was right only
                # after a reload.
                #
                # Mission records for Prime robots come from ONE place:
                # the cloud history sync. Everything that writes a
                # record from MQTT hangs off the Classic `roomba`
                # object's callback chain, which a Prime robot never
                # feeds.
                #
                # And that sync ran at setup and then on this
                # coordinator's own interval -- SIX HOURS. So a mission
                # finishing at 07:00 was invisible to every mission
                # sensor until the next six-hourly tick or the next
                # reload, whichever came first. That is exactly the
                # "correct after yet another reload" he described, and
                # why it looked non-deterministic.
                #
                # `charge` is the right trigger: the mission is over,
                # the robot is on the dock, and the cloud has had the
                # travel-home time to record it.
                self._schedule_mission_history_sync()

            # A SECOND WAY IN, because the first depends on catching one
            # moment live.
            #
            # The sync above fires only when a `charge` transition is
            # actually observed. Miss that message -- a quiet push
            # stream, a reconnect, a short run -- and the mission never
            # syncs at all: no sensor update, no activity entry, nothing,
            # until a reload or the six-hour interval.
            #
            # @chairstacker (#64) hit exactly that. His second zone
            # mission of the day was ignored completely while the
            # connection sensor read Connected; reloading the
            # integration brought it in.
            #
            # `nMssn` counts missions and only ever goes up. Seeing it
            # change means one ended, whatever we did or did not observe
            # in between -- so this catches what the phase watch drops,
            # without firing twice for the same run.
            mission_number = status.get("nMssn")
            if isinstance(mission_number, int):
                last_number = self._last_seen_nmssn
                if last_number is not None and mission_number != last_number:
                    self._schedule_mission_history_sync()
                self._last_seen_nmssn = mission_number

            # THE TRAIL IS CLEARED ON A NEW MISSION NUMBER, WHATEVER
            # THE PHASE. It used to sit inside the `phase == "run"`
            # branch below, which requires catching a shadow update
            # while the robot is actually cleaning -- and a Prime robot
            # may push `ro-currentstate` only around the edges of a run.
            # Every capture from the field shows `phase: charge`.
            #
            # @chairstacker ended up with four missions' trails on one
            # map and could only clear it by reloading the integration.
            # The mission number had moved each time; we were not
            # looking when it did.
            #
            # `nMssn` increments when a mission STARTS, so acting on a
            # change is not premature -- it cannot wipe a run the user
            # has not seen the end of, because by then the next one has
            # begun.
            #
            # The "prime" fallback is deliberate and inert: with no
            # number at all the value never changes and the trail is
            # never cleared, which is the old behaviour rather than a
            # trail that clears at random.
            mission_id = str(status.get("nMssn") or status.get("mssnM") or "prime")
            # THE FIRST OBSERVATION DOES CLEAR, and that is deliberate:
            # `prime_positions` lives on runtime_data and is rebuilt on
            # every reload, so anything in it at that point came from
            # before and belongs to no mission this coordinator knows.
            #
            # An earlier attempt here skipped the first clear to protect
            # a restored trail. There is no restored trail -- it was a
            # guard against an imagined problem, and the existing test
            # said so.
            #
            # The one exception is the inert fallback: a robot reporting
            # no number at all gets "prime", which never changes again,
            # so clearing on the way to it would be a single arbitrary
            # wipe for no benefit.
            if mission_id != self._trail_mission_id:
                previous = self._trail_mission_id
                self._trail_mission_id = mission_id
                if mission_id == "prime" and previous is None:
                    return
                positions = self.entry.runtime_data.prime_positions
                if positions is not None:
                    positions.clear()

            if phase == "run":
                # A NEW MISSION CLEARS THE TRAIL.
                #
                # Positions only ever accumulated before: the path from
                # last night's clean stayed on the map underneath
                # tonight's, and after a week the map was a solid block.
                # Bounded by count, which is not the same as bounded by
                # mission.
                #
                # Keyed on the mission id changing rather than on the
                # phase, because a robot that pauses and resumes re-enters
                # "run" with the same mission and should keep its trail.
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
                # Anything that is not "run" ends the running segment --
                # including charge, evac and stuck. The store flushes the
                # elapsed delta rather than discarding it.
                store.on_phase_other(self.hass, self.entry.entry_id)
        except Exception:  # noqa: BLE001
            # THE SITE THAT HID THE WORST OF THE SIX. An attribute
            # initialised on a different class made this raise on its
            # first line, hourly, on every install -- taking the trail
            # clearing, the observed dock position and the mission
            # timer with it. Two releases of work that never ran a line.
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
    """Add the entities `build()` asks for, now and on every later shadow.

    THE BUG THIS FIXES IS THE TIMING, NOT THE TEST. Dock-derived entities
    were created once, in `async_setup_entry`, from whatever the shadow
    happened to say at that instant. `get_prime_capability_flags` says as
    much in its own docstring -- the vendor app rebuilds `cap`, `digiCap`
    and `dockCap` on EVERY shadow change, while this integration read
    them at connect and never again.

    So a restart landing in the wrong moment cost a robot its pad-wash
    and pad-dry entities until the next reload happened to fall
    elsewhere. Swapping a plain charge dock for an AutoWash dock did the
    same, in the other direction.

    ADD-ONLY, DELIBERATELY. Nothing here removes an entity, and that is
    what makes a flickering source harmless: a `dock.cap` that arrives
    late adds late, a `known` that dips to false removes nothing,
    a `pwState` that only appears after the first wash heals itself.
    Removal needs an authoritative list saying a thing is GONE, which
    the dock object does not provide -- an empty dock block and a failed
    fetch look identical. button.py's favourite sync does remove, and
    can, because the cloud returns the full favourites list.

    The `known` set holds unique_ids rather than entities so a rebuilt
    entity object for the same id is not added twice.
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
    """Whether the robot has IDENTIFIED a dock.

    Not "whether a dock exists", and not "where it is" -- both of which
    this docstring used to imply by calling `known` "a statement, not a
    gap".

    WHAT THE FIELD TRAVELS WITH. @Thonno's i7+ reports `known: true`
    alongside `pn`, `id`, `fwVer`, `hwRev` and `varID`: part number,
    firmware, hardware revision. Identity, with no position anywhere
    near it. The seven platform shadows agree -- where `known` is true
    the object carries some of that set, and where it is false the
    object is bare.

    @utkjmitch's robot reports `{"known": false, "error": 0,
    "fwVer": ""}`: an identity slot that exists and is empty. His dock
    is real -- an auto-empty dock with a bag -- and the robot simply has
    not identified it. Reading that as "capability unknown" produced pad
    wash and pad dry entities on a dock that can do neither (a19), which
    is why this gate exists at all.

    AND IT MOVES. @AlakazipLabs logged 15 true-to-false flips across
    24,900 messages: 11 within seconds of a user `dock` command, median
    4 s, returning on their own after 95 s, 18 min and 34 min with no
    dock contact, and 0 of 35 self-docks flipping it. So this answers a
    question about the present moment, not a property of the hardware.

    USED AS A GATE ANYWAY, because nothing better exists. `dock.cap` is
    the right source and is usually absent. The dock part number looked
    like a third option and is not: of the seven platform shadows
    exactly one carries a real `pn`, three report the literal string
    "unknown", and three omit the field.

    What makes an unstable gate survivable is that callers only ever ADD
    entities and never remove them -- see
    `add_prime_entities_when_available`. A dip to false costs nothing; a
    return needs no reload.

    Absent entirely -- no dock key, or the shadow has not arrived --
    stays True: that IS a gap, and failing open is right for it. Only an
    explicit `known: false` suppresses.
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    state = ((coordinator.data if coordinator is not None else None) or {}).get("ro-currentstate") or {}
    dock = state.get("dock")
    if not isinstance(dock, dict) or "known" not in dock:
        return True
    return bool(dock["known"])


def get_prime_capability_flags(config_entry: RoombaConfigEntry) -> tuple[Any | None, Any | None]:
    """Returns (CapabilityFlags, DockCapabilities) for a CLOUD_ONLY
    config entry -- (None, None) if genuinely unavailable (coordinator
    not yet seeded, classic shadow fetch failed at startup, etc.).

    NEW (this session) -- used to gate entities on real, per-device
    hardware capability (see const.py's own existing precedent for
    Classic: cap.get("carpetBoost")/cap.get("pose")/cap.get("maps")),
    previously entirely absent for Prime entities.

    IMPORTANT CONTRACT: None means "unknown", NOT "absent". Callers
    should default to CREATING an entity when either return value is
    None -- only an explicit 0 (confirmed negative pattern this
    session: binFullDetect/matter both read 0 in a real capture from a
    device that otherwise has almost every other capability, proving 0
    genuinely means "not present" for this cap object) should suppress
    an entity. Failing open on a transient fetch hiccup is the safer
    default -- a missing entity reads as "this integration is broken"
    to a user, while an entity that doesn't quite apply is a much
    smaller problem.

    CAPABILITIES CHANGE AT RUNTIME, and every caller here reads them
    exactly once.

    This function itself is fine -- it reads from the coordinator's
    current data on every call. The limitation is WHEN it is called:
    at platform setup, to decide which entities to create. The app does
    the opposite, rebuilding `cap`, `digiCap` and `dockCap` on EVERY
    shadow change (`_DevicePatchCaches._initCap`/`_initDigiCap`/
    `_initDockCap`, app 3.0.0) rather than once at connect.

    WHEN THAT MATTERS: a firmware update that adds a capability, or --
    more likely in the field -- a robot moved onto a different dock. A
    plain charge dock swapped for an AutoWash dock changes `dock.cap`
    while the config entry is loaded, and the pad-drying switch that
    should now appear will not until the entry is reloaded.

    THE DOCK SIDE IS HANDLED: `add_prime_entities_when_available`
    adds the dock's controls when its capabilities appear, without a
    reload. The robot's own `cap` (scrub, suction levels) is still read
    once at setup; a firmware update that adds one needs a reload."""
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
    """V4/Prime consumable parts -- filter, brushes, pads, dirt bag.

    THE ONE POLLING COORDINATOR HERE, and deliberately so. The other
    two are push-only because their data arrives over MQTT. Parts come
    from a REST endpoint that nothing pushes, so this has to ask.

    It asks rarely. Consumables move on a scale of hours of runtime; a
    filter does not change between one minute and the next, and polling
    a cloud API hard for a number that shifts a few times a day would
    be rude to a service this project does not own.

    WHY THIS EXISTS AT ALL (chairstacker): he asked for the app's
    consumables view in Home Assistant and attached a screenshot. The
    data turned out to be already reachable -- the library has
    supported this endpoint for a while and the integration simply
    never called it. That is a gap on our side rather than a protocol
    limitation.

    NOTE ON WHAT THIS IS NOT: Classic robots compute consumable wear
    themselves, in maintenance_store.py, because the robot reports
    nothing about it -- including learning your real replacement
    interval after a couple of resets. None of that applies here. Prime
    robots are simply told the answer by the cloud, so this coordinator
    stores what it is given and does no arithmetic of its own.
    """

    #: Parts change on the scale of cleaning hours. Six hours is
    #: frequent enough that a user never sees a badly stale number and
    #: infrequent enough to be a good citizen against someone else's API.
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
            # Matches how the other two coordinators in this file name
            # themselves -- no import of DOMAIN, which this module has
            # deliberately stayed free of.
            name=f"roomba_plus_prime_parts_{blid}",
            update_interval=self.UPDATE_INTERVAL,
            config_entry=config_entry,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Returns {part_id: RobotPart}, and syncs mission history.

        MISSION HISTORY RIDES ALONG HERE rather than getting its own
        coordinator. Both are REST reads on the same six-hour rhythm,
        both describe things that change once or twice a day, and a
        second timer for the same cadence is a second thing to reason
        about for no gain.

        The sync is best-effort and never affects this coordinator's
        result: parts sensors must not go unavailable because the
        mission endpoint had a bad day.

        Keyed by part_id because that is what the sensors are built
        from, and because the set of parts differs by model -- a
        vacuum-only robot has no mop pads, a robot without a
        self-emptying base has no dirt bag. Discovering them rather
        than hard-coding a list is the only thing that works across
        hardware nobody here owns.
        """
        try:
            info = await self.rest.get_robot_parts()
        except Exception as exc:  # noqa: BLE001
            raise UpdateFailed(f"could not fetch consumable parts: {exc}", translation_domain=DOMAIN, translation_key="parts_unreadable", translation_placeholders={"error": str(exc)}) from exc

        parts = {
            p.part_id: p for p in (getattr(info, "parts", None) or []) if p.part_id
        }

        # Best-effort, and deliberately after `parts` is computed: a
        # failure here must not cost the parts sensors their data.
        # THE FIRST RUN OF THIS FIRES BEFORE runtime_data EXISTS, and it
        # cannot be made to work by trying harder.
        #
        # Setup awaits this coordinator's async_config_entry_first_refresh()
        # BEFORE assigning config_entry.runtime_data further down the same
        # function. So the first attempt reaches for runtime data that is
        # not there yet, raises AttributeError, and the best-effort except
        # below files it at DEBUG.
        #
        # The next attempt is this coordinator's own interval -- SIX
        # HOURS. Net effect: after every restart or reload, clean streak,
        # last mission, last duration and area cleaned today read
        # "unknown" for six hours. Which is also why they were reported
        # as permanently unknown: nobody watches a sensor for six hours
        # (@utkjmitch, who found it in a debug log and named the
        # ordering as the cause).
        #
        # Skipping that first run costs nothing -- it could never have
        # succeeded -- and setup schedules the real first sync once
        # runtime_data is in place. The except stays: it protects the
        # PARTS data, which is what this coordinator is for.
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
    """{p2map_id: {room_id: name}} for this robot's maps (Card I33).

    As roombapy-prime's build_room_name_map, but per map: the newest
    version of each map names its rooms, and a number on one map does
    not take the name of the same number on another.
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
    """V4/Prime cleaning schedules, shared by the calendar and the switches.

    ALSO CARRIES QUIET HOURS, on `self.quiet_hours`, refreshed on the
    same cycle. They are a household setting read from a REST endpoint
    on the same cadence and with the same staleness problem, so a second
    coordinator would be two of everything for one question.

    WHY THIS EXISTS (chairstacker, v4.0.0a18 field test). The schedule
    switches read their state exactly twice: when the entity is created,
    and after this integration writes it. Nothing else. Schedules come
    from a REST call rather than the robot's live stream, so a schedule
    toggled in the iRobot app did not reach Home Assistant until the
    integration was reloaded -- not on a mission start, not ever.

    The trade written into the switch said "a setting nobody watches
    change". He gave the case that breaks it, and it is worse than a
    stale display:

        Switch off the automations in the app before going on holiday.
        A Home Assistant automation using that switch as a CONDITION now
        acts on a value that has been false since the last restart, and
        nothing anywhere reports a problem.

    A switch entity is machine-readable state, not decoration. Stale
    here is not a cosmetic issue, it is a correctness one -- and quiet,
    which is the shape of most of what this project has had to dig out.

    WHY A COORDINATOR RATHER THAN POLLING THE SWITCHES. Six schedules
    means six entities. Polling each would be six cloud calls per cycle
    for one account-wide answer, and scripts/check_request_budget.py
    forbids exactly that -- correctly. One fetch, many readers.

    The calendar already fetches this data on its own fifteen-minute
    cycle. It moves onto this coordinator rather than keeping a second
    timer against the same endpoint for the same account.
    """

    #: Matches the calendar's existing SCAN_INTERVAL, deliberately.
    #: Schedules are edited by hand a few times a year; the interval is
    #: set by how long a wrong answer may persist, not by how fast the
    #: data moves. Fifteen minutes bounds the window in which an
    #: automation can act on a stale flag.
    UPDATE_INTERVAL = timedelta(minutes=15)

    def __init__(
        self,
        hass: HomeAssistant,
        rest: Any,
        blid: str,
        config_entry: RoombaConfigEntry,
    ) -> None:
        #: NARROWED ONCE PER CLASS, not asserted at fifteen call sites.
        #:
        #: `DataUpdateCoordinator.config_entry` is `ConfigEntry | None`
        #: because the base class allows construction without one. All
        #: three coordinators in this file take a non-optional entry, so
        #: it is never None here -- mypy just cannot see that through
        #: the base class.
        #:
        #: A first attempt set the attribute on ONE of the three classes
        #: and rewrote the reads in all of them. A test caught it
        #: immediately. Three classes, three declarations.
        self.entry: RoombaConfigEntry = config_entry
        self.rest = rest
        self.blid = blid

        #: {region_id: room name}, refreshed alongside the schedules.
        #:
        #: LIVES HERE BECAUSE ITS CONSUMERS ARE SYNCHRONOUS. The switch
        #: platform builds its entities inside a coordinator listener,
        #: which cannot await a cloud call -- so a schedule's region ids
        #: could only ever have been shown as bare numbers.
        #:
        #: The calendar used to fetch this itself on every update. It
        #: reads this instead now, so the account makes one call where
        #: it previously made two.
        #:
        #: Best-effort, deliberately: a failed name lookup leaves the
        #: previous names in place and does not fail the refresh.
        #: Schedules are the payload; names are decoration, and losing
        #: the switches because a map lookup timed out would be a bad
        #: trade.
        self.room_names: dict[str, str] = {}
        #: The same per map, {p2map_id: {room_id: name}} (Card I33): room
        #: numbers repeat across maps, and `room_names` keeps one name per
        #: number, the newest map's. A schedule's rooms are named from its
        #: own map's table.
        self.room_names_by_map: dict[str, dict[str, str]] = {}
        #: The household's quiet hours; None until read, or without any.
        self.quiet_hours: Any = None

        #: {0..6: abbreviation}, in iRobot's numbering (0 = Sunday).
        #:
        #: Resolved from our own strings.json rather than formatted in
        #: code: hard-coded English abbreviations would be wrong in
        #: seven of the eight languages this integration ships, and
        #: calendar.day_abbr follows the process locale, not the one
        #: configured in Home Assistant.
        #:
        #: Filled once, on first refresh -- the user's language does not
        #: change between refreshes, and async_get_translations is a
        #: cached lookup but not free.
        self.weekday_names: dict[int, str] = {}

        super().__init__(
            hass,
            _LOGGER,
            name=f"roomba_plus_prime_schedules_{blid}",
            update_interval=self.UPDATE_INTERVAL,
            config_entry=config_entry,
        )

    async def _async_load_weekday_names(self) -> None:
        """Once per coordinator; see weekday_names' own comment."""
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
        """Best-effort; see room_names' own comment for why."""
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
        """Re-reads the favourite list onto `runtime_data`.

        FAVOURITES HAVE NO PUSH CHANNEL. All nine named shadows were
        checked and none carries them: they are a cloud REST resource,
        and the robot never learns that one changed -- executing a
        favourite sends it the regions, not the favourite.

        So this rides the schedule cycle rather than getting a timer of
        its own. Favourites and household schedules are the same kind of
        resource with the same staleness problem, and a second
        coordinator would be two of everything for one question.

        SIX HOURS IS TOO LONG FOR A FAVOURITE SOMEONE JUST CREATED, and
        pretending otherwise would repeat the mistake this fixes.
        Reloading the entry re-reads immediately; that is documented
        rather than left for a tester to work out.

        WHY IT MATTERED. The list was read exactly once, at setup, and
        nothing refreshed it. @chairstacker's test -- check, delete both
        in the app, create one, check again -- could not have found
        anything either way, because nothing re-read. Two instruments in
        a row on the same question that could not reach it.

        Failure is deliberately quiet: the schedule containers are what
        this coordinator exists for, and a favourite read that fails
        should leave the previous list standing rather than take the
        schedules down with it.
        """
        data = self.entry.runtime_data
        if data.prime_robot is None:
            return
        try:
            # From prime_favorites (4.5.0): no cycle through button_prime.
            favourites = await async_favorites_attribute(self.entry)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("roomba_plus: could not refresh favourites", exc_info=True)
            return
        current = data.prime_favorites
        if current is None:
            return
        # IN PLACE, not reassigned. Entities were handed this exact list
        # object at setup; rebinding the attribute would leave every
        # button reading the old one.
        current.clear()
        current.extend(favourites)

    async def _async_read_quiet_hours(self) -> Any:
        """The DND settings, or None when they cannot be read.

        Returns the parsed response rather than a window list, because
        it carries `status` -- a field the schedule container has no
        equivalent for and whose structure nobody has examined. Handing
        it through unopened is honest; inventing an interpretation of it
        here would not be.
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
        """Containers as (household_schedule_id, [HouseholdSchedule]).

        The outer structure is kept because the write endpoint addresses
        the container, and because a switch has to send the whole list
        back to change one flag.

        Reuses async_read_schedule_containers() rather than calling the
        robot directly: that function is where the schedules get PARSED,
        and reading them as attributes off the raw dicts the library
        returns is the bug that left this feature with zero entities for
        its entire life. One parser, one place.
        """
        from .prime_schedule_switch import (  # noqa: PLC0415
            async_read_schedule_containers,
        )

        await self._async_load_weekday_names()
        await self._async_refresh_room_names()

        # QUIET HOURS COME FROM THEIR OWN ENDPOINT, alongside the
        # containers rather than out of them.
        #
        # They appear in the schedule container too, and reading them
        # there was the first implementation -- chosen because the
        # container was already parsed, which is convenience rather than
        # an argument. The problem it creates is real: `set_quiet_hours`
        # WRITES to `/settings/dnd`, and a sensor reading a different
        # source can show a window that a successful write never
        # changed.
        #
        # @jouwdan's validation run confirms the endpoint answers on a
        # real account, which removed the only reason to keep guessing.
        # Failure is not fatal here: the containers are what the
        # schedule switches need, and quiet hours degrade to whatever
        # the container carries.
        self.quiet_hours = await self._async_read_quiet_hours()
        await self._async_refresh_favourites()

        containers = await async_read_schedule_containers(self.entry)
        if containers is None:
            # None means the read FAILED, [] means it succeeded and found
            # nothing -- a distinction async_read_schedule_containers()
            # exists to preserve. Raising keeps the last good data and
            # marks the coordinator unavailable, instead of telling every
            # switch its schedule vanished.
            raise UpdateFailed("could not read schedules", translation_domain=DOMAIN, translation_key="schedules_unreadable")
        return containers


#: The Prime cloud streams Roomba+ listens to (4.6.0, B16).
PRIME_STREAMS: tuple[str, ...] = ("shadows", "timeline", "live_map", "rejections")


def note_stream(data: RoombaData, stream: str) -> None:
    """A message arrived on this Prime stream (4.6.0, B16).

    `last_mqtt_message_ts` says that SOME stream is alive; the shadows and
    the timeline both write it, so a timeline that died under a live
    shadow stream went unseen -- and the rejections, on the irbt
    namespace, write nothing at all. Per stream, a quiet one shows.
    """
    seen = data.prime_stream_seen
    if isinstance(seen, dict):
        seen[stream] = _time.time()


def prime_reported_state(data: RoombaData) -> dict[str, Any]:
    """A reported-state-shaped dict, assembled from the named shadows.

    THE CLOUD-ONLY DUMP WAS NOT MISSING DATA, IT WAS MISSING A
    TRANSLATION. Every field the local sections read lives in the
    shadows this robot already publishes, just split across documents:

        ro-currentstate  batPct, bin, dock, tankPresent, runtimeStats,
                         cleanMissionStatus, p2maps
        ro-stats         bbchg, bbchg3, bbmssn, bbsys
        ro-configinfo    hwPartsRev
        classic          cap, sku

    Merged, that is the same shape a locally connected robot reports --
    so the sections written against `state` work unchanged.

    WHY THIS EXISTS AT ALL: the previous attempt to close the gap used
    "does the helper need only runtime data" as the test. That is a
    question about function signatures, not about what the robot can
    tell us, and it left every state-derived section local-only while
    the state sat in the dump three keys away.

    Later documents win on a key collision, and nothing here is
    invented: absent stays absent.

    MOVED HERE FROM diagnostics.py IN 4.6.0: the shared sensors read
    the same translation on Prime (sensor.PrimeSharedSensor), not only
    the diagnostics.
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
    # CREDENTIALS OUT, BY NAME AND BY SHAPE.
    #
    # `ro-configinfo` carries `passwordHash`, and merging documents is
    # exactly how something like that reaches a place nobody reviewed.
    # The existing redaction covers the dump's own top level; this dict
    # is built here and would not pass through it.
    #
    # A password in a debug line already cost this project a release
    # (@ScenicSystemsLLC found it), so the sweep is by substring rather
    # than an exact list: a field added upstream tomorrow is caught too.
    for key in list(merged):
        low = key.lower()
        if any(
            mark in low
            for mark in ("password", "passwd", "secret", "token", "svcendpoints")
        ):
            merged.pop(key, None)
    # A drive home with no mission reads as none, so Mission active and
    # the start and elapsed time sensors say so (4.9.1).
    status = merged.get("cleanMissionStatus")
    if isinstance(status, dict) and (coordinator.driving_home_only if coordinator is not None else False) is True:
        merged["cleanMissionStatus"] = {**status, "cycle": "none"}
    return merged


def prime_current_state(data: RoombaData) -> Any | None:
    """The parsed `ro-currentstate` shadow, or None if there is none.

    THE SHARED HALF OF A BUG THAT APPEARED IN FOUR PLACES.

    `roomba_reported_state()` returns `{}` on a CLOUD_ONLY entry BY
    DESIGN -- there is no master_state-shaped translation for Prime. So
    every caller reading the Classic shape gets an empty dict for the
    life of the entry, and any gate built on it is decided forever
    before the robot says anything.

    @utkjmitch found the first one: `mission_progress` stayed `unknown`
    through a whole mission while its own attributes rendered the
    elapsed time, the estimate and the rolling mean. The gate read a
    phase that was `""`; the attributes read the same dead phase and
    simply did not gate on it.

    THE OTHERS FAIL IN BOTH DIRECTIONS, which is why one helper is worth
    more than three fixes:

      - `advance_room`'s "don't advance while cleaning" guard compares
        against `"run"` and never matches -- it fails OPEN, on exactly
        the tier it was written for.
      - `dirt_threshold`'s "robot must be docked" gate compares `cycle`
        against `"none"` and always passes -- also open.
      - the room time estimates read `lastCommand.regions` for per-room
        pass counts and find nothing, so a two-pass mission is estimated
        as one-pass. That is the same bug a comment two lines above it
        records as already fixed once, from the other direction.

    Returning the parsed model rather than the raw dict is deliberate:
    the library owns the field names, and every caller reading them by
    hand is a place they can drift apart.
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
    """The mission cycle, from whichever tier reports one.

    Classic first and returned when non-empty, so a LOCAL entry never
    reaches the fallback. Same contract as `_mission_phase()` in
    sensor_rooms.py, which reads the phase from the same document.
    """
    state = data.roomba_reported_state()
    cycle = (state.get("cleanMissionStatus") or {}).get("cycle", "")
    if cycle:
        return str(cycle)
    status = getattr(prime_current_state(data), "clean_mission_status", None)
    return str(getattr(status, "cycle", None) or "")


def prime_region_names_from_command(data: RoombaData) -> dict[str, str]:
    """{region_id: name} from the last command's own region labels.

    ZONE NAMES LIVE IN THE COMMAND, NOT THE MAP. APK 3.0.0's
    `IrobotTimelineRegionNameResolver` reads
    `cmd.regions[].region_name`; the timeline events carry no name of
    their own.

    @chairstacker: `--list-rooms` reports `name=None` for every one of
    his eight zones, while his app timeline reads "Guest Access Zone"
    and "Living Room @Wall". Both are true. The map has no names and
    the command does.

    Which is why Home Assistant showed `Zone {id}` however hard anyone
    looked at the map bundle: the reader was correct and the data was
    somewhere else.

    Only names the command actually carries. A region cleaned without
    a label stays unnamed rather than getting an invented one.

    NOT A REGION THE MAP HAS LOST (#300): the last command may be from
    before the rooms were merged, and would bring the old one back.
    """
    last = prime_last_command(data)
    former = data.prime_former_room_names
    if not isinstance(former, dict):
        former = {}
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
    """Whether the timer holds a plan Home Assistant wrote for a start it
    sent, not yet tied to a mission number: room_cleaning keys it
    `<map>:<regions>`, a mission number has no colon."""
    mission_id = store.mission_id
    return isinstance(mission_id, str) and ":" in mission_id and bool(
        store.planned_rooms
    )


#: How far a command may lie from the mission's start and still be the
#: one that started it. The app's command and the robot's start time come
#: from two clocks, the robot's and the phone's.
_COMMAND_START_SLACK_SECONDS = 600


def _regions_of_start(
    last: dict[str, Any], status: dict[str, Any]
) -> list[str] | None:
    """The region ids of the command that started this mission.

    [] for a start without regions (the whole home). None when the last
    command is not a start, or is from a different time than the
    mission's start -- a scheduled run leaves the last room clean in
    place, and its rooms are not this run's.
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
    """The robot's last command, from whichever tier reports one.

    Prime carries it on `rw-software`, not `ro-currentstate` -- confirmed
    from a real dump (chairstacker): `{"command": "stoppaddry",
    "initiator": "rmtApp", "time": ...}`.

    WHAT THIS DOES NOT RECOVER: the Classic `lastCommand` carries
    `regions` with per-room `params`, and the Prime one carries three
    scalar fields. So a caller wanting per-room pass counts gets an
    empty answer here rather than a wrong one -- which is the honest
    outcome, and better than the current silent fallback to a global
    default.
    """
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
    """The firmware version from `rw-software`, for `firmware_updated` (4.6.0).

    The same bookkeeping the Classic message callback does with
    `softwareVer`: the first version seen is the baseline, a different
    one later stamps the time of the update. Called on every update of
    the status coordinator and once at setup, so the baseline comes from
    the first read and not from the first push, which on Prime may be
    the update itself.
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
