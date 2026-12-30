"""Ask the iRobot cloud for its report of a mission that just ended.

A Classic robot tells Home Assistant that a mission is over; what it
cleaned, room by room, is only in the cloud's report, and that arrives
minutes later. `CloudCatchUp` asks at set times after the end until the
report is in, and then fires `roomba_plus_mission_reported`.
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

# v2.9.1 CLOUD-CATCHUP — see make_mission_complete_callback(). Fixed
# checkpoints rather than an open-ended backoff series: the first covers
# the common case (cloud ingestion lag of a few seconds to a few minutes)
# without spending an API call at the moment mission-end fires, which is
# always too early; the second and, since C12, three later ones are asked
# only while the report is missing. If none catches up, the 24h idle poll
# remains the backstop.
CLOUD_CATCHUP_FIRST_DELAY_SEC = 90
CLOUD_CATCHUP_SECOND_DELAY_SEC = 600
# C12 (4.9.0): AND THEN LATER, WHILE THE REPORT IS MISSING. After the two
# checkpoints above the catch-up gave up, and the next one to ask was the
# catch-up of the NEXT mission: a report the cloud took longer than ten
# minutes to file reached the room sensors, `last_cleaned_rooms` and
# `room_coverage` one mission late. Cleaning room by room, that is most
# missions (@msva17: "Dining Room updated when Living Room finished"; a
# 45-minute run still unreported after 8 minutes). Seconds after the
# mission's end; each is asked only while the report is still missing.
CLOUD_CATCHUP_LATER_SEC: tuple[int, ...] = (1200, 1800, 2700)
# How close a local record's end time must be to the start of a checkpoint
# sequence for that record to BE the mission that just ended. Same window
# as MissionStore.backfill_from_cloud()'s matching tolerance, deliberately:
# a record this accepts is one backfill would pair with the same cloud
# record.
CLOUD_CATCHUP_MISSION_MATCH_SEC = 120


class CloudCatchUp:
    """Asks for the report of each mission of one robot.

    F4b — fires async_request_refresh() when a mission-end phase transition
    is detected, eliminating the up-to-24h staleness in cloud sensors after
    a mission completes.  Parallel pattern to make_map_retrain_callback().

    v2.9.1 CLOUD-CATCHUP — F4b originally fired async_request_refresh()
    immediately on the mission-end phase transition, exactly when iRobot's
    own cloud has had the LEAST possible time to ingest the mission. When
    that one attempt missed, nothing retried until the next 24h idle poll —
    confirmed root cause of Thonno's "last_cleaned_rooms stuck on unknown"
    report (latest_cleaned_rooms() depends entirely on timeline.finEvents
    having been merged into the newest local record).

    Now fixed checkpoints instead of one immediate attempt or an
    open-ended backoff series: delay the first attempt to
    CLOUD_CATCHUP_FIRST_DELAY_SEC after mission end (covers the common
    case without spending an API call at a moment already known to be too
    early), and while the newest local record still has no `timeline`,
    one more at CLOUD_CATCHUP_SECOND_DELAY_SEC and, since C12, at the
    times of CLOUD_CATCHUP_LATER_SEC (20, 30, 45 min after the end). If
    none catches up, give up — logged, not silent — and fall back to the
    existing 24h idle rhythm. When the report is in,
    `roomba_plus_mission_reported` says so (C12).
    """

    def __init__(
        self, hass: Any, cloud_coordinator: IrobotCloudCoordinator, config_entry: RoombaConfigEntry
    ) -> None:
        self._hass = hass
        self._cloud = cloud_coordinator
        self._entry = config_entry
        self._cancel_checkpoint: Any = None
        # v2.10.1 CLOUD-CATCHUP fix — see _latest_has_timeline()'s docstring.
        self._baseline_latest_record: MissionRecord | None = None
        self._baseline_had_timeline: bool = False
        # Wall clock at the moment the checkpoint sequence started, i.e. mission
        # end. Used to tell "the baseline record IS the mission that just ended"
        # apart from "the baseline record is an older mission" — see
        # _baseline_is_this_mission().
        self._baseline_captured_ts: float = 0.0
        # C12, REVIEW B1: the sequence a running attempt belongs to. A mission
        # that ends while an attempt awaits its refresh starts a new sequence;
        # the old attempt must then leave it alone (it rescheduled with its own
        # spacing and cancelled the new mission's 90 s ask). Unloading ends all.
        self._sequence: int = 0
        self._unloaded: bool = False
        # C12, REVIEW S1: the sequence still asking, and missions whose own
        # sequence the next mission's end cut short before their report was
        # in, with the time each ended. Their report usually arrives through
        # the next mission's asks; it is said for them then.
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
        """True when there's nothing to wait for, or a genuinely NEW
        mission record — appended since this checkpoint sequence started,
        confirmed by object identity rather than ms.latest() merely having
        SOME timeline — already has cloud timeline data merged in.

        v2.10.1 fix — the previous check ("does ms.latest() have a
        timeline dict, whatever record that happens to be") could be
        satisfied by an unrelated, independently-running backfill pass
        enriching the PREVIOUS mission's record while THIS mission's own
        local recording was still pending (confirmed root cause of
        Thonno's "last_cleaned_rooms ends up null" report, v2.9.1 retest:
        a stuck-and-abandoned attempt's record got backfilled at almost
        exactly the same moment checkpoint 1 ran its done-check, against
        the genuinely-completed mission that hadn't been locally recorded
        yet — checkpoint 1 wrongly concluded "done" and checkpoint 2,
        which would have caught the real mission once it WAS recorded,
        never got scheduled).

        Comparing by object identity (`is`), not by an id string: backfill_
        from_cloud() mutates matched records in place (same dict object,
        fields updated) — only async_append() creating and appending a
        genuinely new dict changes what `latest is self._baseline_latest_record`
        evaluates to.

        If `latest` is still the SAME object as the baseline, its timeline
        is judged against `_baseline_had_timeline` — its state FROZEN at
        capture time, not re-read live. Re-reading it live would reopen
        exactly the bug above: an unrelated backfill pass enriching that
        same old baseline object in place, after capture, would otherwise
        look identical to "our own mission's record was already correct
        from the start" (the legitimate fast path this same frozen check
        also has to allow for, when the relevant record already existed
        with valid data before this checkpoint sequence even began).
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
        # SAME OBJECT AS THE BASELINE — two opposite situations look
        # identical here, and the frozen answer is right for only one.
        #
        # (a) The baseline is an OLDER mission's record, because this
        #     mission had not been locally recorded yet when the sequence
        #     started. Re-reading it live is the Thonno bug above: an
        #     unrelated backfill enriching that old record in place would
        #     read as "our mission is done". Frozen answer is correct.
        #
        # (b) The baseline IS this mission's record, appended before the
        #     sequence started. Since 4.9-1 the sequence starts inside
        #     MissionFlow's end, before the record is written, so (a) is
        #     the ordinary case; (b) remains for a record already there.
        #     Here the frozen answer is WRONG and can never become right: backfill_from_cloud()
        #     merges the cloud timeline into that same dict IN PLACE, so
        #     the object never changes identity and the frozen False
        #     outlives the data actually arriving. That produced a
        #     "giving up for this mission" warning on a mission whose
        #     timeline had in fact been merged (@mdarocha).
        #
        # The record's own end time separates them: this mission ended
        # when the sequence started, an older one ended before that.
        if self._baseline_is_this_mission(record):
            return self._caught_up(record)
        return self._baseline_had_timeline

    def _keeps_timeline(self) -> bool:
        """Whether the cloud ever sends this robot a mission timeline.

        Only Smart Map robots get one. A 900-series without Smart Map has
        an empty timeline on every mission in iRobot's history (the
        maintainer's 980: 74 of 74), so waiting for one ended in "giving
        up for this mission" after every run.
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

        Compared against the capture time rather than any id: at capture
        the record may be seconds old and its `ended_at` is the only field
        tying it to this mission that is set locally, before any cloud
        data arrives. The window matches backfill_from_cloud()'s own
        ±120 s matching tolerance, so a record this considers "this
        mission" is one backfill would also pair with this mission's
        cloud record.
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
            # Unloaded, or another mission ended during the refresh and
            # has its own sequence now (review of C12, B1, C1).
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
        """C12: tell scripts the cloud's report of this mission is in.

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
        """C12, review S1: a mission whose sequence the next mission's end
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
        # The vacuum's own fallback for a robot without Smart Map names
        # (review of C12, S2): the aligned UMF map.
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
            # A NEW MISSION ENDED WHILE THE LAST ONE WAS STILL ASKED FOR
            # (C12, review S1). The newest record now is that mission's;
            # if its report is not in, it is said when it comes.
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
            # Captured only when a NEW checkpoint sequence starts
            # (checkpoint 1, called once per mission end from
            # _on_mission_event below) — checkpoint 2's own self._schedule()
            # call (from within self._attempt(1) above) must NOT recapture, or
            # it would baseline against whatever is latest() at THAT
            # point, which could by then already be the very record this
            # whole mechanism exists to wait for.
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
        # THE END AS MISSIONFLOW DECIDES IT (4.9-1, S2). This callback
        # used to read the phases itself, with a weaker rule: the first
        # end-looking message, no debounce, no wait for planned rooms, and
        # no 30 s recheck, so a mission the recheck closed never got its
        # catch-up. Its own guards (a Clean Base's evacuation after the end
        # is no new mission, 4.5.2; lewis's charge between rooms is no end,
        # v2.8.0) are MissionFlow's rules too.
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
