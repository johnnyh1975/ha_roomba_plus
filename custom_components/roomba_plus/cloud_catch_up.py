"""Ask the iRobot cloud for its report of a mission that just ended.

A Classic robot tells Home Assistant that a mission is over; what it
cleaned, room by room, is only in the cloud's report, and that arrives
minutes later. `CloudCatchUp` asks at set times after the end until the
report is in, and then fires `roomba_plus_mission_reported`.

Why the rules are as they are: docs/development/missions.md#what-the-cloud-adds
"""
from __future__ import annotations

import datetime
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.event import async_call_later

from .const import EVENT_MISSION_REPORTED
from .mission_flow import MissionEnded
from .room_cleaning import region_names_across_maps

if TYPE_CHECKING:
    from .cloud_coordinator import IrobotCloudCoordinator
    from .mission_record import MissionRecord
    from .mission_store import MissionStore
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

# When it asks: the first two are waits, one after the other, the later ones
# seconds after the mission's end. All but the first only while the report is
# missing. Why: docs/development/missions.md#the-cloud-is-asked-at-fixed-times
CLOUD_CATCHUP_FIRST_DELAY_SEC = 90
CLOUD_CATCHUP_SECOND_DELAY_SEC = 600
CLOUD_CATCHUP_LATER_SEC: tuple[int, ...] = (1200, 1800, 2700)
# How close a record's end must be to the start of the asking to be the mission
# that just ended: the window `backfill_from_cloud` matches with.
CLOUD_CATCHUP_MISSION_MATCH_SEC = 120


class CloudCatchUp:
    """Asks for the report of each mission of one robot.

    If the report has not come at the last checkpoint, it gives up, says so in
    the log and leaves it to the daily refresh.
    """

    def __init__(
        self, hass: Any, cloud_coordinator: IrobotCloudCoordinator, config_entry: RoombaConfigEntry
    ) -> None:
        self._hass = hass
        self._cloud = cloud_coordinator
        self._entry = config_entry
        self._cancel_checkpoint: Any = None
        # The newest record when the asking started, and its state then.
        self._baseline_latest_record: MissionRecord | None = None
        self._baseline_had_timeline: bool = False
        # Wall clock when the asking started, i.e. the mission's end.
        self._baseline_captured_ts: float = 0.0
        # The asking a running attempt belongs to. A mission that ends while an
        # attempt awaits its refresh starts a new one; the old must leave it
        # alone. Unloading ends all.
        self._sequence: int = 0
        self._unloaded: bool = False
        # Whether it still asks, and the missions whose asking the next end cut
        # short, with the time each ended: their report is said when it comes.
        self._asking: bool = False
        self._cut_short: list[tuple[MissionRecord, float]] = []
        #: Seconds after the mission's end, checkpoint by checkpoint.
        self._at = (
            CLOUD_CATCHUP_FIRST_DELAY_SEC,
            CLOUD_CATCHUP_FIRST_DELAY_SEC + CLOUD_CATCHUP_SECOND_DELAY_SEC,
            *CLOUD_CATCHUP_LATER_SEC,
        )

    def unload(self, *_args: Any) -> None:
        self._unloaded = True
        self._cancel_pending()

    def _cancel_pending(self, *_args: Any) -> None:
        if self._cancel_checkpoint is not None:
            self._cancel_checkpoint()
            self._cancel_checkpoint = None

    def _latest_has_timeline(self) -> bool:
        """Whether the report of the mission that just ended is in.

        A record newer than the one noted at the start is that mission's.
        Compared by identity: the cloud's data is merged into the same object,
        so only a new record is another one.

        Why: docs/development/missions.md#the-report-must-belong-to-the-mission-that-ended
        """
        ms: MissionStore | None = self._entry.runtime_data.mission_store
        if ms is None:
            return True
        latest = ms.latest()
        if latest is None:
            return False
        record: MissionRecord = latest
        if record is not self._baseline_latest_record:
            return self._caught_up(record)
        # Still the noted record. If it is this mission's, its present state
        # counts; if it is an older one's, its state when noted, since data
        # arriving for that one says nothing about this one.
        if self._baseline_is_this_mission(record):
            return self._caught_up(record)
        return self._baseline_had_timeline

    def _keeps_timeline(self) -> bool:
        """Whether the cloud ever sends this robot a mission timeline.

        Only Smart Map robots get one; waiting for it on a 900-series ended in
        "giving up" after every run.
        """
        from .models import MapCapability

        return (
            self._entry.runtime_data.map_capability
            == MapCapability.SMART
        )

    def _caught_up(self, record: MissionRecord) -> bool:
        """The cloud's record of the mission is in `record`.

        The timeline on a Smart Map robot; on any other robot the mission's
        `durationM`, which only the cloud's history supplies.
        """
        if isinstance(record.timeline, dict):
            return True
        return not self._keeps_timeline() and record.cloud_duration_min is not None

    def _baseline_is_this_mission(self, record: MissionRecord) -> bool:
        """True when `record` is the mission whose end started this sequence.

        Compared by time, not by an id: `ended_at` is the only field tying it
        to this mission before any cloud data arrives.
        """
        if not self._baseline_captured_ts:
            return False
        ended_str = record.ended_at or ""
        if not ended_str:
            return False
        try:
            ended_dt = datetime.datetime.fromisoformat(ended_str)
        except (TypeError, ValueError):
            return False
        if ended_dt.tzinfo is None:
            ended_dt = ended_dt.replace(tzinfo=datetime.timezone.utc)
        return abs(ended_dt.timestamp() - self._baseline_captured_ts) <= CLOUD_CATCHUP_MISSION_MATCH_SEC

    async def _attempt(self, checkpoint: int) -> None:
        self._cancel_checkpoint = None
        sequence = self._sequence
        await self._cloud.async_request_refresh()
        if self._unloaded or sequence != self._sequence:
            # Unloaded, or another mission ended during the refresh and has
            # its own asking now.
            return
        self._say_cut_short()
        if self._latest_has_timeline():
            self._asking = False
            self._say_reported(self._at[checkpoint - 1])
            return
        if checkpoint < len(self._at):
            self._schedule(checkpoint + 1, self._at[checkpoint] - self._at[checkpoint - 1])
            return
        self._asking = False
        self._cut_short.clear()
        if self._keeps_timeline():
            _LOGGER.warning(
                "Roomba+ cloud: newest mission still missing cloud timeline "
                "data %ds after mission end (last_cleaned_rooms and similar "
                "attributes will stay unavailable until the next scheduled "
                "refresh) — giving up for this mission",
                self._at[-1],
            )
        else:
            _LOGGER.info(
                "Roomba+ cloud: iRobot's record of the newest mission has not "
                "arrived %ds after mission end; it is read at the next "
                "scheduled refresh",
                self._at[-1],
            )

    def _say_reported(self, after_sec: int) -> None:
        """Tell scripts the cloud's report of this mission is in.

        Not for a record that is an older mission's, already reported when
        this sequence started, nor for a robot without a mission store.
        """
        ms: MissionStore | None = self._entry.runtime_data.mission_store
        if ms is None:
            return
        latest: MissionRecord | None = ms.latest()
        if latest is None:
            return
        record: MissionRecord = latest
        if record is self._baseline_latest_record and not self._baseline_is_this_mission(record):
            return
        self._fire_reported(record, after_sec)

    def _say_cut_short(self) -> None:
        """A mission whose sequence the next mission's end
        cut short gets its event once its report is in."""
        for item in list(self._cut_short):
            record, ended_ts = item
            if self._caught_up(record):
                self._cut_short.remove(item)
                self._fire_reported(record, max(0, int(time.time() - ended_ts)))

    def _fire_reported(self, record: MissionRecord, after_sec: int) -> None:
        ms: MissionStore | None = self._entry.runtime_data.mission_store
        names: dict[str, str] = {}
        umf: dict[str, str] | None = None
        if self._cloud is not None:
            names = region_names_across_maps(self._cloud) or {}
        # As the vacuum does for a robot without Smart Map names: the aligned
        # UMF map.
        aligner = self._entry.runtime_data.umf_aligner
        if not names and aligner is not None and aligner.aligned:
            umf = aligner.rid_to_name()
        rooms = coverage = source = None
        # The rooms and coverage of the NEWEST record only: the store
        # answers for that one. A mission said late (cut short) carries
        # its id and end, not another mission's rooms.
        if ms is not None and (names or umf) and record is ms.latest():
            rooms = ms.latest_cleaned_rooms(names, umf)
            coverage = ms.latest_room_coverage(names, umf)
            source = ms.latest_rooms_source() if rooms is not None else None
        self._hass.bus.async_fire(EVENT_MISSION_REPORTED, {
            "entry_id": self._entry.entry_id,
            "name": self._entry.title,
            "mission_id": record.id,
            "ended_at": record.ended_at,
            "rooms": rooms,
            "room_coverage": coverage,
            "rooms_source": source,
            "after_sec": after_sec,
        })

    def _schedule(self, checkpoint: int, delay: int) -> None:
        self._cancel_pending()
        if checkpoint == 1:
            # The last mission may still be asked for. The newest record is its
            # own then; without a report, that is said when it comes.
            ms_now: MissionStore | None = self._entry.runtime_data.mission_store
            previous = ms_now.latest() if ms_now is not None else None
            if (
                self._asking and previous is not None
                and previous is not self._baseline_latest_record
                and not self._caught_up(previous)
                and all(previous is not r for r, _ts in self._cut_short)
            ):
                self._cut_short.append((previous, self._baseline_captured_ts))
                del self._cut_short[:-5]
            self._sequence += 1
            self._asking = True
            # Noted only when a new asking starts: at a later checkpoint the
            # newest record may already be the one this waits for.
            ms: MissionStore | None = self._entry.runtime_data.mission_store
            self._baseline_latest_record = ms.latest() if ms is not None else None
            self._baseline_had_timeline = bool(
                self._baseline_latest_record
                and self._caught_up(self._baseline_latest_record)
            )
            self._baseline_captured_ts = time.time()

        async def _action(_now: Any) -> None:
            await self._attempt(checkpoint)

        self._cancel_checkpoint = async_call_later(self._hass, delay, _action)

    def on_mission_event(self, event: Any) -> None:
        if not isinstance(event, MissionEnded):
            return
        _LOGGER.debug(
            "Roomba+ cloud: mission ended (phase %s) — scheduling delayed "
            "refresh in %ds",
            event.phase, CLOUD_CATCHUP_FIRST_DELAY_SEC,
        )
        self._schedule(1, CLOUD_CATCHUP_FIRST_DELAY_SEC)


def make_mission_complete_callback(
    hass: Any,
    cloud_coordinator: IrobotCloudCoordinator,
    entry: RoombaConfigEntry,
) -> Any:
    """Subscribe the cloud catch-up to the entry's MissionFlow.

    Returns the listener (tests call it with a MissionEnded).
    """
    catch_up = CloudCatchUp(hass, cloud_coordinator, entry)
    entry.async_on_unload(catch_up.unload)
    flow = entry.runtime_data.mission_flow
    if flow is not None:
        entry.async_on_unload(flow.add_listener(catch_up.on_mission_event))
    return catch_up.on_mission_event
