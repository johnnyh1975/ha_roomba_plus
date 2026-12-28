"""Calendar platform for Roomba+.

v3.4.0 CAL — `calendar.roomba_*_schedule`: the robot's iRobot-app
cleaning schedule (cleanSchedule2 for i/s/j-series, legacy
cleanSchedule for 900/600-series) rendered as recurring HA Calendar
events. Read-only (reduced scope, Nutzersicht-Review Juli 2026) — no
create/update/delete support, and no separate mission-history calendar
(that would be a third rendering of data Logbook and the Card's
History tab already cover).

Always created, regardless of robot tier (CAL plan §3 decision):
scheduling is a software feature virtually every iRobot model supports,
unlike map-dependent platforms (image.py) that need real hardware
capability. An empty calendar (no schedule set yet) is normal,
well-supported HA behaviour, not an error state.

All parsing lives in schedule_parser.py, shared with sensor_core.py's
sensor.*_next_clean — see that module's docstring for why it's kept
separate from both platforms rather than one importing the other.

REAL UX GAP FOUND AND FIXED (later session): every event previously
showed a bare "Cleaning" summary regardless of tier, even though
SMART-tier (i/s/j-series) cleanSchedule2 entries carry a region
reference (cmd.regions) the SAME way SmartZoneSelect/zone_naming.py
already use to discover known zones — this data was always present,
just discarded here since this module originally only extracted time
occurrences. EPHEMERAL-tier (legacy cleanSchedule, 900/600-series)
genuinely has no region concept at all (no persistent map), so those
robots keep the plain "Cleaning" summary — not a remaining gap, a
correct reflection of what that tier can express. SMART-tier entries
that don't happen to reference a region (e.g. an explicit "whole
house" entry) also keep the plain summary, for the same reason.
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
import datetime as dt_stdlib

from .prime_coordinator import prime_region_names_from_command
from .calendar_modes import match_mode
from .care_guides import context_for
from .const import (
    CONF_ENABLE_SCHEDULE_CALENDAR,
    CONF_MAINTENANCE_CALENDAR,
    DEFAULT_ENABLE_SCHEDULE_CALENDAR,
    DEFAULT_MAINTENANCE_CALENDAR,
    DOMAIN,
)
from .structural_failures import record_failure, record_success
from .classic_schedule_actions import write_schedule
from .classic_schedule_write import (
    MODERN_KEY,
    ScheduleFormatError,
    legacy_with_entry,
    legacy_without_day,
    reject_unsupported,
    schedule2_with_entry,
    schedule_lock,
    schedule2_without_day,
    schedule_key,
)
from .entity import IRobotEntity
from .todo import MaintenanceWording
from .models import ConnectionType, RoombaConfigEntry, prime_names_by_map
from .schedule_ownership import this_robots
from .schedules import classic_room_name
from .schedule_parser import (
    DEFAULT_EVENT_DURATION,
    parse_schedule_occurrences_with_regions,
    parse_prime_schedule_occurrences,
)

_LOGGER = logging.getLogger(__name__)

#: How often HA asks the calendar entities to update.
#:
#: Home Assistant's default is 30 seconds, and PrimeScheduleCalendar
#: makes TWO cloud calls per update -- schedules and room names. That is
#: about 5,760 requests a day for data that changes when somebody edits
#: a schedule in the iRobot app.
#:
#: Fifteen minutes instead. A schedule edited in the app appears within
#: a quarter of an hour rather than within thirty seconds, which nobody
#: is watching for, and the daily figure drops to 192.
#:
#: Found by the request-budget check, not by anything failing -- the
#: entity worked correctly the whole time.
#: Applies to the CLASSIC calendar only. Prime's is driven by
#: PrimeScheduleCoordinator, which runs on its own fifteen-minute cycle;
#: a module-level SCAN_INTERVAL has no effect on a non-polling entity,
#: and this one looked for two releases as though it did.
SCAN_INTERVAL = dt_stdlib.timedelta(minutes=15)
PARALLEL_UPDATES = 0

# How far ahead RoombaScheduleCalendar.event looks for "the next upcoming
# occurrence". A weekly-recurring schedule always has at least one hit
# within any 7-day window if any day is enabled, so 2 weeks is a
# comfortable margin without being an unbounded search.
_NEXT_EVENT_LOOKAHEAD = dt_stdlib.timedelta(weeks=2)

# v3.4.0 CAL plan §2.3 — no planned mission duration exists in either
# schedule format (only a start time). A fixed summary/description
# rather than an estimated one avoids implying a precision the data
# doesn't support (same reasoning as the ENERGY feature being cut for
# false precision).
_EVENT_SUMMARY = "Cleaning"
#: RFC 5545 weekday abbreviations, indexed by Python's `weekday()`
#: (Mon=0..Sun=6). THE EXACT MIRROR of the `order` table in
#: `_weekdays_from_rrule`, which reads these back on an edit -- the
#: two must agree or a day written here returns as a different day.
#:
#: Deliberately NOT the robot's own table: the wire format counts from
#: Sunday, and conflating the two bases has gone wrong three times in
#: this project. This one is calendar-side only; the conversion to the
#: robot's numbering happens at the single call site that sends it.
_RRULE_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

_EVENT_DESCRIPTION = (
    "Estimated start time from the robot's cleaning schedule. Duration "
    "is a placeholder — actual cleaning time varies by mission."
)


#: `regions[].params.operatingMode`, as the app itself labels it.
#:
#: A bitmask in name only here: every value observed in a schedule
#: command is a single mode, and the app shows one phrase per mission
#: rather than a combination. So this maps the values that actually
#: appear rather than decomposing bits -- an unknown value is left out
#: entirely, which reads as "we did not recognise this" instead of as a
#: wrong claim about what the robot will do.
_OPERATING_MODE_LABELS: dict[int, str] = {
    2: "vacuum",
    4: "mop",
    32: "vacuum and mop together",
    512: "vacuum, then mop",
}


def _mode_label(mode: Any) -> str | None:
    """What a scheduled mission will actually do, if we recognise it."""
    try:
        return _OPERATING_MODE_LABELS.get(int(mode))
    except (TypeError, ValueError):
        return None


def _event_summary(zone_labels: list[str], mode: str | None = None) -> str:
    """Bare "Cleaning" for whole-house (no zone_labels at all, whether
    because this tier has no region concept or this specific entry
    doesn't reference one) or "Cleaning: {label}" for one/more
    specific zones."""
    # THE MODE MATTERS AS MUCH AS THE ROOMS. The iRobot app shows both
    # -- "En profondeur, Aspiration + lavage" above the room list -- and
    # a schedule that mops is a different thing from one that vacuums,
    # even over the same rooms.
    head = _EVENT_SUMMARY if not mode else f"{_EVENT_SUMMARY} ({mode})"
    if not zone_labels:
        return head
    return f"{head}: {', '.join(zone_labels)}"


def _to_calendar_event(
    start: dt_stdlib.datetime,
    end: dt_stdlib.datetime,
    zone_labels: list[str],
    uid: str | None = None,
    mode: str | None = None,
) -> CalendarEvent:
    """One occurrence, with the identity Home Assistant needs to act on it.

    WITHOUT A UID, DELETE AND EDIT CANNOT BE CALLED AT ALL. Home
    Assistant passes the uid back when a user acts on an event, and an
    event without one has nothing to pass -- so the handlers looked
    complete and were unreachable.

    That went unnoticed because creating needs no uid, and it was the
    only direction anyone exercised: the delete tests ran through the
    services rather than the calendar. A path nobody walked looked like
    a path that worked.

    Prime uses the schedule id. Classic uses the weekday, because in a
    format with one entry per day there is nothing else to identify.

    THE RRULE IS WHAT MAKES THE WEEKDAY EDITABLE.

    @chairstacker could not change a schedule's weekday from the Home
    Assistant calendar across three releases. The handling code was
    right the whole time -- `_days_for_update` moves a single-day
    schedule correctly, and BYDAY is read on an edit. The problem was
    one layer up: these events carried no `rrule`, so Home Assistant
    saw an ordinary one-off entry, showed no recurrence fields, and
    never sent a BYDAY back. There was nothing wrong with how we
    processed the weekday; there was no way for the user to state one.

    That is why two fixes to the day logic changed nothing he could
    see. Each was a real correction to a path his edits never took.

    Occurrences are still expanded per week (the schedule is the unit
    the robot stores, and the view wants dates), so every occurrence
    of one schedule carries the same rule -- weekly, on the weekday it
    falls on. Editing any of them states a weekday, which is exactly
    what `_weekdays_from_rrule` already knows how to read.
    """
    return CalendarEvent(
        start=start, end=end,
        summary=_event_summary(zone_labels, mode), description=_EVENT_DESCRIPTION,
        uid=uid,
        rrule=_weekly_rrule(start),
    )


def _weekly_rrule(start: dt_stdlib.datetime) -> str:
    """`FREQ=WEEKLY;BYDAY=xx` for the weekday `start` falls on.

    BYDAY is not redundant beside dtstart here: it is the field Home
    Assistant's edit dialog exposes as "repeat on", and the one it
    sends back when a user changes the day. Without it the dialog has
    no day to offer.
    """
    # RFC 5545 abbreviations, indexed by Python's Mon=0..Sun=6.
    return f"FREQ=WEEKLY;BYDAY={_RRULE_DAYS[start.weekday()]}"


def _mode_of(occurrence: tuple[Any, ...]) -> str | None:
    """The operating-mode label an occurrence carries, if any.

    By position, like `_uid_of`: Classic occurrences are shorter and
    must not break when the Prime tuple grows.
    """
    return _mode_label(occurrence[5]) if len(occurrence) > 5 else None


def _uid_of(occurrence: tuple[Any, ...]) -> str | None:
    """The schedule id an occurrence carries, if it carries one.

    Read by position rather than unpacked, because the Classic path
    produces four-element occurrences and the Prime path five. Widening
    one tuple should not break the other -- and a missing id means no
    uid, which is exactly the old behaviour rather than an error.
    """
    return occurrence[4] if len(occurrence) > 4 else None


def _classic_uid(weekday: int) -> str:
    """A Classic occurrence's identity: its weekday, Sunday first."""
    return f"weekday-{weekday}"


def _weekday_from_uid(uid: str | None) -> int | None:
    """The weekday back out of a Classic uid, or None if it is not one."""
    if not uid or not str(uid).startswith("weekday-"):
        return None
    try:
        weekday = int(str(uid).split("-", 1)[1])
    except (ValueError, IndexError):
        return None
    return weekday if 0 <= weekday < 7 else None


def _frequency_word(rrule: str | None) -> str | None:
    """The FREQ of an RRULE, for the formats that only do weekly."""
    if not rrule:
        return None
    for chunk in str(rrule).replace("RRULE:", "").split(";"):
        key, _, value = chunk.partition("=")
        if key.strip().upper() == "FREQ":
            return value.strip().upper()
    return None


class RoombaScheduleCalendar(IRobotEntity, CalendarEntity):
    """The robot's own cleaning schedule, readable and writable.

    WRITING IS FIELD-CONFIRMED on a 900-series: the schedule was read,
    written back unchanged, read again identical, and the iRobot app
    still showed it afterwards. That last step is the one that counts --
    this project has a setting which accepts a write, reads back
    changed, and is ignored entirely.

    LESS THAN THE PRIME CALENDAR CAN DO, and deliberately so. The legacy
    format holds one entry per weekday and nothing else: no frequency,
    no rooms, no name, no second cleaning on the same day. What it
    cannot express is refused rather than approximated, because
    approximating would put a robot on the floor at a time nobody chose.
    """

    _attr_translation_key = "schedule"
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_schedule"

    def _schedule_state(self) -> tuple[str | None, dict[str, Any] | list[Any]]:
        """The robot's schedule and the key it lives under.

        THE TYPE FOLLOWS THE KEY, and getting that wrong made this
        calendar silently unwritable on every i/s/j robot. `cleanSchedule`
        is an object; `cleanSchedule2` is an ARRAY. This used to coerce
        anything that was not a dict to `{}`, so a modern robot's entries
        were discarded on read and a legacy-shaped object was written back
        under the modern key.

        Nothing reported it because both outcomes look the same to a
        user: the robot rejects the type outright (`'cleanSchedule2' is
        NOT of type: ARRAY`), or it accepts it and our own reader then
        finds no entries. Either way the schedule does not change and
        there is no error.

        Provable without a robot, which is how it was found: feed a real
        `cleanSchedule2` through the writer and back through the parser
        and the entry count goes from one to zero.
        """
        reported = self.vacuum_state or {}
        key = schedule_key(reported)
        current = reported.get(key) if key else None
        if key == MODERN_KEY:
            return key, current if isinstance(current, list) else []
        return key, current if isinstance(current, dict) else {}

    def _weekday_of(self, event: dict[str, Any]) -> tuple[int, int, int]:
        """A calendar event as (robot weekday, hour, minute).

        Python counts from Monday, the robot from Sunday.
        """
        start = event.get("dtstart")
        if start is None:
            raise ServiceValidationError("A start time is required.", translation_domain=DOMAIN, translation_key="start_time_required")
        if not isinstance(start, dt_stdlib.datetime):
            raise ServiceValidationError(
                "All-day events cannot become schedules -- a robot needs a "
                "time of day to start at.", translation_domain=DOMAIN, translation_key="all_day_not_schedulable"
            )
        local = dt_util.as_local(start)
        return (local.weekday() + 1) % 7, local.hour, local.minute

    async def _async_write(self, schedule: dict[str, Any], key: str) -> None:
        """Sends the schedule and lets a refusal surface.

        `set_preference()` publishes to the robot over local MQTT with
        nothing in between to validate it, so the shape has to be right
        before it is sent rather than corrected afterwards.
        """
        # AND WAITS FOR THE ROBOT TO REPORT IT (4.9.0, review K2), under
        # the schedule lock: a write that follows reads the stored schedule,
        # not the one before this write.
        if not await write_schedule(self._config_entry, key, schedule):
            # Sent, not reported back in time (review V9): the calendar
            # shows what the robot reports, so say why it may lag.
            _LOGGER.info(
                "roomba_plus: the robot has not reported the schedule the "
                "calendar sent yet; the calendar shows it once it does"
            )

    def _with_entry(
        self, key: str, current: Any, *, weekday: int, hour: int, minute: int
    ) -> Any:
        """The schedule with one weekday set, in this robot's own format.

        ONE BRANCH, USED BY ALL THREE WRITE PATHS. Creating, moving and
        re-enabling a cleaning are the same operation on the stored
        schedule, and letting each pick a format independently is how
        one of them came to pick the wrong one for years.
        """
        if key == MODERN_KEY:
            return schedule2_with_entry(
                current if isinstance(current, list) else [],
                weekday=weekday, hour=hour, minute=minute,
            )
        return legacy_with_entry(
            current if isinstance(current, dict) else {},
            weekday=weekday, hour=hour, minute=minute,
        )

    def _without_day(self, key: str, current: Any, weekday: int) -> Any:
        """The schedule with one weekday removed, in this robot's format."""
        if key == MODERN_KEY:
            return schedule2_without_day(
                current if isinstance(current, list) else [], weekday
            )
        return legacy_without_day(
            current if isinstance(current, dict) else {}, weekday
        )


    async def async_create_event(self, **kwargs: Any) -> None:
        """Adds a weekly cleaning on one weekday.

        REPLACES THAT DAY IF IT ALREADY HAS ONE. The format holds a
        single entry per weekday and has nowhere to put a second, so
        this is the only thing "create" can mean here. Refusing instead
        would leave no way to change a day's time at all.
        """
        async with schedule_lock(self._config_entry.entry_id):
            key, current = self._schedule_state()
            if key is None:
                raise ServiceValidationError(
                    "This robot does not report a schedule, so there is nothing "
                    "to write to.", translation_domain=DOMAIN, translation_key="no_robot_schedule"
                )
            try:
                reject_unsupported(
                    frequency=_frequency_word(kwargs.get("rrule")),
                    rooms=None,
                    name=kwargs.get("summary"),
                )
                weekday, hour, minute = self._weekday_of(kwargs)
                schedule = self._with_entry(
                    key, current, weekday=weekday, hour=hour, minute=minute
                )
            except ScheduleFormatError as err:
                raise ServiceValidationError(str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected", translation_placeholders={"reason": str(err)}) from err
            await self._async_write(schedule, key)

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Moves a weekly cleaning.

        MOVING ACROSS WEEKDAYS CLEARS THE OLD ONE. The uid carries the
        weekday the occurrence came from, so an edit that lands on a
        different day switches the original off rather than leaving two
        cleanings where the user asked for one.
        """
        async with schedule_lock(self._config_entry.entry_id):
            if recurrence_range == "THISEVENT":
                raise ServiceValidationError(
                    "A robot schedule has no single occurrence to change -- every "
                    "run comes from the same weekly entry.", translation_domain=DOMAIN, translation_key="schedule_occurrence_not_editable"
                )
            key, current = self._schedule_state()
            if key is None:
                raise ServiceValidationError(
                    "This robot does not report a schedule, so there is nothing "
                    "to write to.", translation_domain=DOMAIN, translation_key="no_robot_schedule"
                )
            try:
                reject_unsupported(
                    frequency=_frequency_word(event.get("rrule")),
                    rooms=None,
                    name=event.get("summary"),
                )
                weekday, hour, minute = self._weekday_of(event)

                # BYDAY OVERRIDES dtstart, THE SAME WAY IT DOES FOR PRIME.
                #
                # Events now carry `FREQ=WEEKLY;BYDAY=xx`, so Home Assistant
                # offers a "repeat on" control. Changing it sends a new
                # BYDAY while `dtstart` stays where it was -- and this path
                # read only `dtstart`, so a day changed through that control
                # would have been silently ignored on Classic while working
                # on Prime.
                #
                # Only when BYDAY names exactly one day. The Classic format
                # holds one entry per weekday, so a multi-day rule is a
                # real thing to support, but not one anybody has asked for
                # or that this call site can express -- `legacy_with_entry`
                # sets a single day. Several days fall through to `dtstart`
                # rather than picking one of them arbitrarily.
                explicit = _weekdays_from_rrule(event.get("rrule"))
                if explicit and len(explicit) == 1:
                    # `_weekdays_from_rrule` returns Python weekdays
                    # (Mon=0..Sun=6); the robot counts from Sunday. Same
                    # conversion `_weekday_of` applies to `dtstart`.
                    weekday = (explicit[0] + 1) % 7

                previous = _weekday_from_uid(uid)
                if previous is not None and previous != weekday:
                    current = self._without_day(key, current, previous)
                schedule = self._with_entry(
                    key, current, weekday=weekday, hour=hour, minute=minute
                )
            except ScheduleFormatError as err:
                raise ServiceValidationError(str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected", translation_placeholders={"reason": str(err)}) from err
            await self._async_write(schedule, key)

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Switches a weekday off, keeping its time for later."""
        async with schedule_lock(self._config_entry.entry_id):
            key, current = self._schedule_state()
            weekday = _weekday_from_uid(uid)
            if key is None or weekday is None:
                raise ServiceValidationError(
                    "That schedule entry cannot be identified on the robot.", translation_domain=DOMAIN, translation_key="schedule_entry_unknown"
                )
            try:
                schedule = self._without_day(key, current, weekday)
            except ScheduleFormatError as err:
                raise ServiceValidationError(str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected", translation_placeholders={"reason": str(err)}) from err
            await self._async_write(schedule, key)

    def _zone_labels(self, region_ids: list[str]) -> list[str]:
        """The rooms of a schedule entry, named as GET /schedules names
        them: alias, then the account's name, then the local one.

        The account's name was missing (#296, @springernetha): this
        passed None for it, so a robot whose rooms were named only in
        the iRobot account showed "Zone 3" instead of "Kitchen".
        """
        name = classic_room_name(self._config_entry)
        return [name(rid) or f"Zone {rid}" for rid in region_ids]

    @property
    def event(self) -> CalendarEvent | None:
        """The occurrence happening right now, or else the next one.

        THE SAME BUG THE PRIME CALENDAR HAD, fixed here a release later
        (issue #23, @chairstacker). Home Assistant derives a calendar
        entity's on/off state from whether `event` returns something
        covering `now`, so a version that only ever looked at
        `start > now` reported "Off" for the ENTIRE duration of an
        active, schedule-triggered mission -- while the same schedule
        was plainly visible in the calendar view.

        It was fixed on PrimeScheduleCalendar and not here. The reporter
        has a Prime robot, so his symptom went away; every Classic user
        kept it. Third time in this project that a repair reached one
        of two sibling classes -- see the config_entry fix and the
        dict-versus-attribute reads.

        TWO CHANGES, not one. Checking for an ongoing occurrence is
        useless while the search window still starts at `now`: an
        occurrence that began ten minutes ago is simply not in the
        list. The window now reaches back by DEFAULT_EVENT_DURATION,
        exactly as the Prime version does.
        """
        now = dt_util.now()
        occurrences = parse_schedule_occurrences_with_regions(
            self.vacuum_state, now - DEFAULT_EVENT_DURATION,
            now + _NEXT_EVENT_LOOKAHEAD,
        )
        ongoing = [(s, e, r) for s, e, r in occurrences if s <= now < e]
        if ongoing:
            start, end, region_ids = min(ongoing, key=lambda o: o[0])
            return _to_calendar_event(
                start, end, self._zone_labels(region_ids),
                uid=_classic_uid((start.weekday() + 1) % 7),
            )
        future = [(s, e, r) for s, e, r in occurrences if s > now]
        if not future:
            return None
        start, end, region_ids = min(future, key=lambda o: o[0])
        return _to_calendar_event(
            start, end, self._zone_labels(region_ids),
            uid=_classic_uid((start.weekday() + 1) % 7),
        )

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: dt_stdlib.datetime,
        end_date: dt_stdlib.datetime,
    ) -> list[CalendarEvent]:
        """Return every scheduled occurrence within [start_date, end_date)."""
        occurrences = parse_schedule_occurrences_with_regions(
            self.vacuum_state, start_date, end_date
        )
        return [
            _to_calendar_event(
                s, e, self._zone_labels(region_ids),
                # THE WEEKDAY IS THE IDENTITY. In a format with one entry
                # per day there is nothing else to identify, and Home
                # Assistant needs something to pass back when the user
                # deletes or edits.
                uid=_classic_uid((s.weekday() + 1) % 7),
            )
            for s, e, region_ids in occurrences
        ]

    # ── Push update wiring ────────────────────────────────────────────────────

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Only refresh on messages that actually touch the schedule —
        same gate as the existing sensor.*_next_clean sensor."""
        return "cleanSchedule2" in new_state or "cleanSchedule" in new_state


#: Home Assistant recurrence rules this robot can actually express.
#:
#: The dialog allows far more than a Roomba does -- "every third Tuesday
#: until October" is a perfectly good RRULE and there is no schedule
#: frequency for it. Those are REFUSED rather than rounded down to
#: weekly: a rule quietly turned into something else is the failure this
#: project has spent the week chasing in other forms, and it would be
#: worse here because the robot would then run on days nobody chose.
_RRULE_TO_FREQUENCY: dict[str, str] = {
    "FREQ=WEEKLY": "WEEKLY",
    "FREQ=WEEKLY;INTERVAL=2": "BI_WEEKLY",
    "FREQ=MONTHLY": "MONTHLY",
}


def _weekdays_from_rrule(rrule: Any) -> list[int] | None:
    """Python weekday numbers from an rrule's BYDAY, or None.

    None means the rule said nothing about days, which
    `_days_for_update` treats as "keep what the schedule has".
    """
    if not rrule:
        return None
    text = str(rrule).upper()
    for part in text.split(";"):
        if not part.startswith("BYDAY="):
            continue
        order = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
        days = [
            order[token.strip()[-2:]]
            for token in part[len("BYDAY="):].split(",")
            if token.strip()[-2:] in order
        ]
        return days or None
    return None


class PrimeScheduleCalendar(IRobotEntity, CalendarEntity):
    """V4/Prime's own equivalent of RoombaScheduleCalendar, reading
    get_schedules() (REST) instead of a local vacuum_state dict.

    DELIBERATELY NOT reading the "rw-schedule" named shadow
    PrimeStatusCoordinator already watches -- that shadow's own
    content (ScheduleShadow, roombapy-prime's models/robot_info.py) is
    a DIFFERENT, more awkward representation (a raw cleanSchedule2
    array with each entry's own cmd as a STRING-serialized blob) than
    the already-confirmed, cleanly-typed HouseholdSchedule/
    ScheduleOptions from get_schedules() -- the same model this
    project's own verify-schedule-write already uses successfully.
    Simpler to fetch on demand here than to add string-blob parsing
    for a shadow that isn't otherwise needed for this feature.

    DRIVEN BY PrimeScheduleCoordinator, and that is a correction of a
    bug that made this entity permanently useless.

    It used to rely on "HA's own periodic polling (async_update(),
    default interval)". HA never called it. IRobotEntity sets
    `_attr_should_poll = False` -- correct for Classic, whose entities
    are driven by roombapy's MQTT push -- and this class inherits it.
    async_update() is the ONLY thing that fills _cached_occurrences, so
    the list stayed empty for the entity's whole life, `event` always
    returned None, and Home Assistant reported `off` forever.

    WHY IT SURVIVED SO LONG: the calendar VIEW was never broken.
    async_get_events() fetches directly with no cache, so the schedules
    were plainly visible while the entity state said off. That is
    exactly how it was reported (issue #23, @chairstacker), and the fix
    made at the time -- checking for an ongoing occurrence, widening the
    fetch window -- was correct and could not possibly take effect,
    because it reads a cache nobody fills.

    The module-level SCAN_INTERVAL is dead for the same reason: it
    applies to polling entities only. It looks like it does something.

    So this now subscribes to the coordinator that already fetches
    schedules every fifteen minutes for the schedule switches. One
    fetch for the account, and the lesson from the "Returning to dock"
    bug applied again: an entity has to subscribe to every coordinator
    that supplies its data.
    """

    _attr_translation_key = "schedule"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_schedule"
        #: (start, end, region_ids, name, schedule_id). The last field
        #: is what gives each event a uid, and without a uid Home
        #: Assistant cannot call delete or edit at all.
        # SIX FIELDS, matching `parse_prime_schedule_occurrences`. The
        # tuple grew twice -- schedule_id for the calendar uid, then
        # operating_mode -- and this stayed at five, as the parser's own
        # local declaration stayed at four.
        self._cached_occurrences: list[
            tuple[Any, Any, list[str], str | None, str | None, int | None]
        ] = []
        self._cached_room_names: dict[str, str] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        if coordinator is None:
            # No coordinator means no schedules to show. Refreshing once
            # would put a snapshot on screen that then never moves,
            # which is worse than an empty calendar.
            return

        self.async_on_remove(
            coordinator.async_add_listener(self._handle_coordinator_update)
        )

        # AND THE STATUS COORDINATOR, because this entity's on/off
        # depends on what the robot is DOING, not only on which
        # schedules exist.
        #
        # The schedule coordinator runs every fifteen minutes, which is
        # fine for something that changes when somebody edits it. The
        # phase check added in a25 reads the status coordinator -- and
        # nobody was listening to it, so the state could only move on
        # the fifteen-minute tick.
        #
        # @chairstacker's capture shows exactly that: a mission ran
        # 18:20 to 18:28, and the entity switched on at 18:28:23 and off
        # at 18:43:23. Fifteen minutes apart to the second, both edges
        # late. The logic was right and hung off a source that could not
        # reach it.
        status = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        if status is not None:
            self.async_on_remove(
                status.async_add_listener(self._handle_coordinator_update)
            )

        # A FAILED FIRST READ MUST COST THE CONTENT, NOT THE ENTITY.
        #
        # An exception raised here propagates out of async_added_to_hass
        # and Home Assistant does not add the entity at all -- so a
        # single malformed schedule would leave the user with no
        # calendar rather than an empty one, and no obvious way to tell
        # which happened.
        #
        # Not hypothetical: parse_prime_schedule_occurrences reads
        # values straight off the wire, and a null inside `commands`
        # crashed the schedule parser earlier in this same release.
        # The next refresh fills it in.
        try:
            await self.async_update()
            record_success("calendar first schedule read")
        except Exception:  # noqa: BLE001
            record_failure("calendar first schedule read")
            _LOGGER.debug(
                "roomba_plus: first schedule read failed for %s's calendar -- "
                "starting empty, the next refresh will fill it", self._blid,
                exc_info=True,
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """The coordinator refreshed; recompute from what it holds.

        Scheduled rather than awaited: a coordinator listener is
        synchronous, and the occurrence window has to be recomputed
        against the CURRENT time, not the time of the last refresh.
        """
        self._config_entry.async_create_task(self.hass, self._async_recompute())

    async def _async_recompute(self) -> None:
        """Same reasoning as the first read: a refresh that raises must
        not take the entity down, and it runs in a background task where
        an exception would only surface as a stray traceback."""
        try:
            await self.async_update()
        except Exception:  # noqa: BLE001
            record_failure("calendar recompute")
            _LOGGER.debug(
                "roomba_plus: schedule recompute failed for %s -- keeping the "
                "previous occurrences", self._blid, exc_info=True,
            )
            return
        self.async_write_ha_state()

    async def _fetch_room_names(self) -> dict[str, str]:
        """Room names from the shared coordinator, not a call of our own.

        This used to fetch get_active_map_versions() itself on every
        update, so the account made two cloud calls where one would do
        -- the schedule coordinator was already fetching the same map
        for the schedule switches, which need the names synchronously
        and cannot await anything.

        Still best-effort: an empty result means region ids show up
        unresolved rather than named, which is not an error. The
        schedule data this entity exists for does not depend on it.
        """
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        names = dict(getattr(coordinator, "room_names", None) or {})

        # THE MAP BUNDLE KNOWS NAMES THE COORDINATOR DOES NOT.
        #
        # @utkjmitch's four-map account labels its rooms correctly on the
        # rooms map -- his own `room1`-`room4` -- while the same rooms
        # appear as `Zone 10`-`Zone 14` in these summaries. Two name
        # sources, and only one of them was being read here.
        #
        # The bundle's names are filled in BEHIND the coordinator's, not
        # over them: the coordinator reads the schedule, which is where
        # a name the user set for scheduling would live. The bundle
        # fills the gaps rather than winning them.
        stored = getattr(
            self._config_entry.runtime_data, "prime_room_names", None
        )
        if isinstance(stored, dict):
            for rid, name in stored.items():
                if name and str(rid) not in names:
                    names[str(rid)] = name

        # EVERY MAP, NOT JUST THE ONE BEING DRAWN.
        #
        # `prime_room_names` is filled when a floor plan is BUILT, and
        # only the map image builds one -- for the map it is showing. On
        # a four-map account (@utkjmitch) that names rooms on more than
        # one map, a schedule referencing another map's rooms still got
        # `Zone 13`, `Zone 14`.
        #
        # So the a31 fix healed exactly half: rooms on the displayed map
        # got their names, rooms anywhere else did not. Asking the room
        # cleaning backend covers the rest, and it already knows every
        # map on the account.
        # Filled behind both of the above, so a name the schedule or the
        # displayed map already supplied always wins.
        for rid, name in (await self._names_from_all_maps()).items():
            names.setdefault(rid, name)
        return {**names, **self._names_with_map()}

    def _names_with_map(self) -> dict[str, str]:
        """{`<map>/<region>`: name} on a robot with several maps (#321): a
        region id repeats across them, and a schedule says which map it
        cleans. The schedule coordinator's names win, as they do above."""
        data = self._config_entry.runtime_data
        coordinator = getattr(data, "prime_schedule_coordinator", None)
        by_schedule = getattr(coordinator, "room_names_by_map", None)
        found = {
            f"{map_id}/{rid}": name
            for source in (prime_names_by_map(data), by_schedule)
            if isinstance(source, dict)
            for map_id, names in source.items()
            for rid, name in names.items()
        }
        return found if len({key.rsplit("/", 1)[0] for key in found}) > 1 else {}

    def _zones_with_map(self) -> set[str]:
        """`<map>/<region>` of the regions known to be zones: by the
        commands of the stored schedules, else as the maps were read."""
        from .prime_schedule_services import _regions_of, command_map  # noqa: PLC0415

        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        stored: dict[tuple[str | None, str], Any] = {}
        for _cid, schedules in getattr(coordinator, "data", None) or []:
            for schedule in schedules:
                for command in getattr(schedule.options, "commands", None) or []:
                    for region in _regions_of(command):
                        key = (command_map(command), str(region.get("region_id")))
                        stored.setdefault(key, region.get("type"))
        rooms = getattr(coordinator, "room_names_by_map", None) or {}
        zone_ids = {
            str(z) for z in self._config_entry.options.get("discovered_zone_ids") or ()
        }

        def is_zone(map_id: str, rid: str) -> bool:
            for key in ((map_id, rid), (None, rid)):  # some commands name no map
                if key in stored:
                    return bool(stored[key] == "zid")
            return rid in zone_ids and rid not in (rooms.get(map_id) or {})

        return {
            key for key in self._names_with_map() if is_zone(*key.rsplit("/", 1))
        }

    def _labels(
        self, names: dict[str, str], region_ids: list[str], schedule_id: str | None
    ) -> list[str]:
        """The names of a schedule's regions, on the map it cleans."""
        from .prime_schedule_services import command_map  # noqa: PLC0415

        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        on_map = next(
            (
                found
                for _cid, schedules in getattr(coordinator, "data", None) or []
                for schedule in schedules
                if schedule_id and schedule.schedule_id == schedule_id
                for command in getattr(schedule.options, "commands", None) or []
                if (found := command_map(command))
            ),
            None,
        )
        return [
            names.get(f"{on_map}/{rid}") or names.get(rid) or f"Zone {rid}"
            for rid in region_ids
        ]

    async def _names_from_all_maps(self) -> dict[str, str]:
        """Room names from every map on the account.

        Best-effort and quiet: a map that will not load leaves its rooms
        as zone numbers, which is what they already were. Runs on the
        same refresh as the rest of this cache, not per event.
        """
        from .prime_room_map import (  # noqa: PLC0415
            async_build_prime_room_polygons,
        )
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend,
        )

        # The whole lookup is best-effort: a caller that cannot even
        # resolve a backend gets zone numbers, which is what it had.
        try:
            backend = async_get_room_cleaning_backend(
                self._config_entry, getattr(self, "hass", None)
            )
        except Exception:  # noqa: BLE001
            return {}
        if backend is None:
            return {}
        try:
            map_ids = await backend._all_map_ids()  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return {}
        found: dict[str, str] = {}
        for map_id in map_ids or []:
            try:
                _polys, names, _prefs = await async_build_prime_room_polygons(
                    self._config_entry, map_id
                )
            except Exception:  # noqa: BLE001
                continue
            for rid, name in (names or {}).items():
                if name:
                    found.setdefault(str(rid), name)
        return found

    async def _fetch_occurrences(
        self, start: dt_stdlib.datetime, end: dt_stdlib.datetime,
    ) -> list[
        tuple[
            dt_stdlib.datetime, dt_stdlib.datetime, list[str],
            str | None, str | None, int | None,
        ]
    ]:
        """REAL BUG FOUND AND FIXED (caught before any real device
        test): get_schedules()'s real response shape is
        SchedulesResponse.household_schedules -> list[SchedulesList],
        each with its OWN .schedules -> list[dict] (raw dicts, NOT
        HouseholdSchedule instances -- SchedulesList's own docstring
        confirms this). An earlier version of this method read a
        "response.schedules" attribute that doesn't exist at all, and
        would have needed to parse each raw dict via
        HouseholdSchedule.from_json() regardless -- this would have
        silently returned zero occurrences for every real account,
        never raising, so nothing would have surfaced this without a
        real test.

        NOW READS THE SHARED COORDINATOR rather than calling
        get_schedules() itself. This calendar and the schedule switches
        want the same account-wide answer on the same fifteen-minute
        rhythm; two timers against one endpoint is one timer too many,
        and the switches needed a refresh source anyway (see
        PrimeScheduleCoordinator's docstring for the field report that
        forced that).

        The parsing note above still holds and is why the coordinator
        returns parsed HouseholdSchedule objects: SchedulesList.schedules
        is list[dict], and reading attributes off those raw dicts is a
        mistake this project has now made in four separate places.
        """
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        if coordinator is None or not coordinator.data:
            return []
        # Without another robot's schedules (decided 8.12.): they are
        # that robot's cleans, not this one's.
        schedules = this_robots(
            [
                schedule
                for _container_id, container in coordinator.data
                for schedule in container
            ],
            getattr(self._config_entry.runtime_data, "blid", None),
        )
        return parse_prime_schedule_occurrences(schedules, start, end)

    def _zone_labels(
        self, region_ids: list[str], schedule_id: str | None = None
    ) -> list[str]:
        return self._labels(self._cached_room_names, region_ids, schedule_id)

    async def async_update(self) -> None:
        """HA's own periodic polling refreshes the cache `event` reads
        from -- see this class's own docstring for why polling (not
        push) is the right fit here.

        REAL BUG FOUND AND FIXED (this session, chairstacker: a
        schedule-triggered mission was actively running, but this
        calendar showed "Off" throughout): fetching from exactly `now`
        meant an occurrence that had ALREADY started today was pushed
        a full week ahead by _weekly_occurrences()'s own "if first <
        start: first += 7 days" logic (schedule_parser.py) -- it was
        never even in the returned occurrence list at all, not just
        filtered out afterwards. Fetching from `now - DEFAULT_EVENT_DURATION`
        instead means an occurrence that started up to one placeholder-
        duration ago is still included, so `event` (below) has a chance
        to recognize it as ongoing. Doesn't fully solve missions that
        run longer than DEFAULT_EVENT_DURATION (60 min) -- there's no
        real mission-duration data to fall back on here, only the
        existing fixed placeholder; see schedule_parser.py's own notes
        on that limitation."""
        now = dt_util.now()
        self._cached_room_names = await self._fetch_room_names()
        self._cached_occurrences = await self._fetch_occurrences(
            now - DEFAULT_EVENT_DURATION, now + _NEXT_EVENT_LOOKAHEAD
        )
        # AFTER the fetch, not before -- recording success ahead of the
        # call that can fail would make the detection useless.
        record_success("calendar recompute")

    def _estimated_end(self, occurrence: tuple[Any, ...]) -> Any:
        """When this occurrence is expected to finish.

        The parser gives every occurrence a flat hour, because a schedule
        says when it starts and never how long it takes. The robot does
        know: `/v1/time-estimates` returns a prediction per room and one
        for a whole mission, from its own cleaning history.

        So a schedule naming rooms gets the sum of those rooms, and one
        cleaning everywhere gets the whole-mission figure. Neither is
        exact -- they are predictions -- which is why the phase check
        below still overrides them: an estimate is about the future, a
        robot on its dock is about the present.

        The flat hour remains the fallback, for a robot that offers no
        estimates and for rooms it has not learned yet. It is a poor
        estimate rather than a wrong one, and it is what this did
        before.
        """
        start, end = occurrence[0], occurrence[1]
        region_ids = occurrence[2] if len(occurrence) > 2 else None
        estimates = getattr(
            self._config_entry.runtime_data, "prime_time_estimates", None
        )
        # Checked by SHAPE, not for None. runtime_data is a MagicMock
        # under test and something unexpected in the field, and either
        # sails past `is None` and then fails on arithmetic. What this
        # needs is a mapping of regions; anything else is no estimate.
        if not isinstance(getattr(estimates, "by_region", None), dict):
            return end

        from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

        seconds = 0.0
        if region_ids:
            # THE MODE THE SCHEDULE ACTUALLY USES. Every region carries
            # dozens of estimates, one per parameter combination, and
            # taking the first would quote the duration of a mode this
            # schedule does not run -- @DaRealGuGu's first entry is
            # `operatingMode 512` while his robot last ran `4`.
            mode = occurrence[5] if len(occurrence) > 5 else None
            params = {"operatingMode": mode} if mode is not None else {}
            for rid in region_ids:
                best = TimeEstimates.best(
                    (estimates.by_region.get(str(rid)) if estimates else None)
                    or [],
                    **params,
                )
                # ONE UNKNOWN ROOM DISCARDS THE WHOLE SUM. A partial
                # total would be confidently short, and an event that
                # ends too early is worse than one that ends too late:
                # it reports "no mission running" while the robot is
                # still working.
                if best is None or best.seconds is None:
                    return end
                seconds += best.seconds
        else:
            # NO WHOLE-MISSION FIGURE EXISTS. The app's simulator response
            # had one and the real response does not -- a schedule that
            # names no rooms cleans everywhere, and summing every region
            # would be a different number from what the robot does
            # (rooms are not the whole floor).
            #
            # So the flat hour stands for whole-house schedules. A poor
            # estimate rather than a wrong one.
            return end

        if seconds <= 0:
            return end
        return start + dt_util.dt.timedelta(seconds=seconds)

    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    async def async_create_event(self, **kwargs: Any) -> None:
        """Creates a schedule from Home Assistant's own calendar dialog.

        WHY THIS EXISTS ALONGSIDE THE SERVICE. Nobody finds Developer
        Tools -> Actions; everybody finds a calendar with a plus button.
        The service is for people who already know what they want. This
        is how somebody learns the feature exists at all -- and the
        calendar already SHOWS schedules, so a user seeing one there
        reasonably expects to be able to add one.

        WHAT THE DIALOG CANNOT EXPRESS, and how each is handled:

          - THE END TIME. A schedule says when it starts and never how
            long it takes. Home Assistant insists on an end; it is
            ignored. Harmless, and the alternative is refusing every
            creation over a field the robot has no concept of.
          - ROOMS. No field for them, so the summary is read against the
            robot's own room list -- see calendar_rooms. Nothing
            recognised means the whole home, which is the common case
            and the one a plain title gives you.
          - WETNESS. Left out. Pulling a number out of prose is a
            different proposition from matching a name against a closed
            list, and it is the rarer setting.
          - RECURRENCE beyond what the robot has. Refused, not rounded.

        WHAT WAS UNDERSTOOD BECOMES THE EVENT, by a route worth being
        precise about: events are not stored, they are regenerated from
        the schedule on every read. So the summary a user sees afterwards
        is built from the room labels the robot itself uses, and their
        own wording is gone entirely.

        Someone typing "kuche und flur" gets back "Küche, Flur" -- a
        mis-read shows up at the place they typed it, without anything
        having to remember what they wrote.
        """
        from .calendar_rooms import (  # noqa: PLC0415
            AmbiguousRoomError,
            describe_match,
            match_rooms,
        )
        from .prime_schedule_services import async_create_schedule_from_calendar  # noqa: PLC0415

        start = kwargs.get("dtstart")
        if start is None:
            raise ServiceValidationError("A start time is required.", translation_domain=DOMAIN, translation_key="start_time_required")
        if not isinstance(start, dt_stdlib.datetime):
            raise ServiceValidationError(
                "All-day events cannot become schedules -- a robot needs a "
                "time of day to start at.", translation_domain=DOMAIN, translation_key="all_day_not_schedulable"
            )

        frequency = self._frequency_from_rrule(kwargs.get("rrule"))
        local_start = dt_util.as_local(start)
        summary = kwargs.get("summary") or ""

        try:
            # BOTH FIELDS, as the edit path already does: a user types
            # where it suits them, and neither is labelled for rooms or
            # for a mode.
            # ALL THREE FIELDS, INCLUDING LOCATION.
            #
            # @chairstacker (#71) typed the zone into Location and got
            # the room matched from somewhere else entirely. Location is
            # the field a calendar UI labels for "where", so it is the
            # obvious place to name a room -- and it was the one field
            # this never read.
            text = " ".join(
                str(kwargs.get(k) or "")
                for k in ("summary", "description", "location")
            )
            room_ids = match_rooms(text, self._room_names())

            # NO MATCH IS NOT "WHATEVER THE TEMPLATE HAD".
            #
            # @chairstacker (#71): every calendar event he created came
            # back as "Cleaning: Kitchen", whatever he typed. Creating a
            # schedule with no rooms copies an arbitrary existing one as
            # a template, and `_reshaped_options` only replaces its
            # regions when `rooms` is in the call -- so an unmatched
            # name silently inherited another schedule's target.
            #
            # A schedule that cleans the wrong room is worse than one
            # that is refused. He typed a zone name into Location; the
            # robot got Kitchen.
            #
            # Whole-house is still available by naming no room at all.
            if text.strip() and not room_ids:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="calendar_room_not_found",
                    translation_placeholders={
                        "text": text.strip()[:80],
                        "known": ", ".join(
                            sorted(self._room_names().values())
                        )[:200] or "none",
                    },
                )
        except AmbiguousRoomError as err:
            raise ServiceValidationError(str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected", translation_placeholders={"reason": str(err)}) from err

        await async_create_schedule_from_calendar(
            self.hass,
            self._config_entry,
            name=summary or None,
            # THE ROBOT COUNTS FROM SUNDAY, PYTHON FROM MONDAY.
            #
            # @chairstacker (#71): a Monday entry created in the HA
            # calendar landed on Sunday, in both HA and the iRobot app.
            # `datetime.weekday()` is Mon=0..Sun=6; the wire table in
            # prime_schedule_services is `sun: 0, mon: 1, ...`. Passing
            # the raw value shifted every day back by one.
            #
            # Third time this conversion has gone wrong in this project
            # -- @DaRealGuGu's edit shifted forward by one on a30, from
            # a second table that counted from Monday. That table was
            # fixed; this call site was still handing it the wrong
            # basis.
            weekday=(local_start.weekday() + 1) % 7,
            hour=local_start.hour,
            minute=local_start.minute,
            frequency=frequency,
            room_ids=room_ids,
            note=describe_match(room_ids, self._room_names()),
            # None leaves the derived schedule's mode alone. Guessing
            # one would change what the robot does to the floor on the
            # strength of a word that may not have been meant that way.
            operating_mode=match_mode(text),
        )

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Rewrites a schedule from an edited calendar event.

        WITHOUT THIS, EDITING IS DELETE-AND-RECREATE. Home Assistant only
        offers a save button when the entity advertises UPDATE_EVENT, so
        a user opening a schedule to shift it by an hour previously had
        no way to do it -- which works, and which nobody expects.

        The edit replaces rather than patches, because that is what the
        dialog hands back: the whole event, including the title and
        description the user is looking at. Those are not their own
        words: events are regenerated from the schedule, so what the
        dialog opens with is already the canonical room labels.

        Which is what makes editing safe. "Küche, Flur" parses back to
        the same two rooms, so changing only the time does not silently
        drop the room selection -- the failure mode this would otherwise
        have.

        RECURRENCE EDITS OF A SINGLE OCCURRENCE ARE REFUSED. A robot
        schedule has no notion of "this one only": every occurrence comes
        from the same rule. Accepting the edit and applying it to all of
        them would change days the user did not choose.
        """
        from .calendar_rooms import (  # noqa: PLC0415
            AmbiguousRoomError,
            describe_match,
            match_rooms,
        )
        from .prime_schedule_services import (  # noqa: PLC0415
            async_update_schedule_from_calendar,
        )

        if recurrence_range == "THISEVENT":
            raise ServiceValidationError(
                "A robot schedule has no single occurrence to change -- every "
                "run comes from the same rule. Choose to edit all events, or "
                "delete this schedule and create another.", translation_domain=DOMAIN, translation_key="schedule_occurrence_not_editable"
            )

        start = event.get("dtstart")
        if start is None:
            raise ServiceValidationError("A start time is required.", translation_domain=DOMAIN, translation_key="start_time_required")
        if not isinstance(start, dt_stdlib.datetime):
            raise ServiceValidationError(
                "All-day events cannot become schedules -- a robot needs a "
                "time of day to start at.", translation_domain=DOMAIN, translation_key="all_day_not_schedulable"
            )

        # AN EDIT THAT SAYS NOTHING ABOUT RECURRENCE MUST NOT CHANGE IT.
        #
        # Home Assistant's edit dialog sends only what the user touched.
        # Move a weekly schedule by an hour and no `rrule` comes with it
        # -- and `_frequency_from_rrule(None)` answers ONCE, which is
        # right for a NEW event and destroys an existing one.
        #
        # @DaRealGuGu shifted a Mon/Tue/Wed schedule to 21:00 and watched
        # every occurrence but one disappear, in Home Assistant and in
        # the iRobot app. The write succeeded; it wrote the wrong thing.
        #
        # So: no rrule on an edit means keep what the schedule has.
        # BYDAY MATTERS ON AN EDIT, unlike on a create.
        #
        # @chairstacker (#71): editing a calendar entry changed the time
        # and nothing else -- he could not move it to another weekday.
        #
        # `_days_for_update` keeps the schedule's existing days unless
        # an explicit recurrence names others, which is right: editing
        # one occurrence of a repeating schedule must not drop the rest.
        # But nothing ever passed those explicit days, so the
        # preservation path was the only path.
        #
        # On create, BYDAY is redundant -- the weekday comes from the
        # start time. On an edit it is the only way to say "these days,
        # not the ones stored".
        explicit_days = _weekdays_from_rrule(event.get("rrule"))
        if event.get("rrule"):
            frequency = self._frequency_from_rrule(event.get("rrule"))
        else:
            frequency = self._existing_frequency(uid) or ""
        local_start = dt_util.as_local(start)
        summary = event.get("summary") or ""
        # Both fields, same as create: a user types the rooms wherever it
        # suits them, and neither field is labelled for it.
        # Location too, matching the create path above.
        text = " ".join(
            str(event.get(k) or "")
            for k in ("summary", "description", "location")
        )
        try:
            room_ids = match_rooms(text, self._room_names())
        except AmbiguousRoomError as err:
            raise ServiceValidationError(str(err), translation_domain=DOMAIN, translation_key="schedule_change_rejected", translation_placeholders={"reason": str(err)}) from err

        await async_update_schedule_from_calendar(
            self.hass,
            self._config_entry,
            uid,
            name=summary or None,
            explicit_days=explicit_days,
            # THE ROBOT COUNTS FROM SUNDAY, PYTHON FROM MONDAY.
            #
            # @chairstacker (#71): a Monday entry created in the HA
            # calendar landed on Sunday, in both HA and the iRobot app.
            # `datetime.weekday()` is Mon=0..Sun=6; the wire table in
            # prime_schedule_services is `sun: 0, mon: 1, ...`. Passing
            # the raw value shifted every day back by one.
            #
            # Third time this conversion has gone wrong in this project
            # -- @DaRealGuGu's edit shifted forward by one on a30, from
            # a second table that counted from Monday. That table was
            # fixed; this call site was still handing it the wrong
            # basis.
            weekday=(local_start.weekday() + 1) % 7,
            hour=local_start.hour,
            minute=local_start.minute,
            frequency=frequency,
            room_ids=room_ids,
            note=describe_match(room_ids, self._room_names()),
            # None leaves the derived schedule's mode alone. Guessing
            # one would change what the robot does to the floor on the
            # strength of a word that may not have been meant that way.
            operating_mode=match_mode(text),
        )

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        """Deletes the schedule behind an event.

        The half that translates without loss: click, delete, gone. No
        fields, no assumptions, and it closes a real gap -- removing a
        schedule otherwise means finding its switch and calling a
        service.

        `recurrence_id` and `recurrence_range` are accepted and ignored:
        a robot schedule has no individual occurrences to delete, so
        deleting "this one" and "all of them" are the same act. Saying
        so is better than pretending to support a distinction that does
        not exist.
        """
        from .prime_schedule_services import async_delete_schedule_by_id  # noqa: PLC0415

        await async_delete_schedule_by_id(self.hass, self._config_entry, uid)

    def _existing_frequency(self, uid: str | None) -> str | None:
        """The frequency the schedule already has, or None if unknown.

        None tells the service to leave the field alone, which is what an
        edit that never mentioned recurrence should do.
        """
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        for _container_id, container in getattr(coordinator, "data", None) or []:
            for schedule in container or []:
                if getattr(schedule, "schedule_id", None) != uid:
                    continue
                freq = getattr(getattr(schedule, "options", None), "frequency", None)
                return getattr(freq, "value", freq)
        return None

    @staticmethod
    def _frequency_from_rrule(rrule: str | None) -> str:
        """The robot frequency for a Home Assistant recurrence rule.

        A missing rule means ONCE -- a single-occurrence event is exactly
        what a one-off schedule is, and the server deletes a fired one by
        itself within minutes (confirmed in the field), so nothing is
        left behind.

        Anything the robot cannot express is refused. Rounding "every
        third Tuesday" down to weekly would run the robot on days nobody
        chose, and the user would have no way to tell from the calendar
        that it had happened.
        """
        if not rrule:
            return "ONCE"
        normalised = ";".join(
            part.strip().upper() for part in str(rrule).split(";") if part.strip()
        )
        # BYDAY is redundant here: the weekday comes from the start time,
        # and a rule naming the same day adds nothing to refuse over.
        normalised = ";".join(
            p for p in normalised.split(";") if not p.startswith("BYDAY=")
        )
        frequency = _RRULE_TO_FREQUENCY.get(normalised)
        if frequency is None:
            raise ServiceValidationError(
                f"This robot cannot express '{rrule}'. It supports weekly, "
                "every two weeks, monthly, and one-off schedules. For anything "
                "else, use the roomba_plus.create_schedule action.", translation_domain=DOMAIN, translation_key="rrule_not_supported", translation_placeholders={"rrule": str(rrule)}
            )
        return frequency

    def _room_names(self) -> dict[str, str]:
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_schedule_coordinator", None
        )
        names = getattr(coordinator, "room_names", None)
        merged: dict[str, str] = dict(names) if isinstance(names, dict) else {}

        # ZONES TOO, NOT JUST ROOMS.
        #
        # @chairstacker (#71) typed a zone name -- "office" -- into a
        # calendar event and got a schedule for Kitchen. The schedule
        # coordinator's `room_names` is built from active map versions,
        # which carry ROOMS. His zone was never in the list, so it could
        # not match, and an unmatched name used to inherit another
        # schedule's target silently.
        #
        # `prime_room_names` on the runtime data holds both: rooms from
        # the map versions and zones from the bundle's `cleanZones`
        # layer. Rooms win a name collision, because a room is what a
        # schedule targets natively.
        both = getattr(
            self._config_entry.runtime_data, "prime_room_names", None
        )
        if isinstance(both, dict):
            merged = {**both, **merged}

        # AND THE COMMAND NAMES DIRECTLY, not only via the map image.
        #
        # @chairstacker (#71, a40): zone schedules still could not be
        # created. `prime_room_names` is filled when a floor plan is
        # BUILT -- so a user who has not opened the map view has an
        # empty store, and the zone names that live in the last
        # command never reach the calendar at all.
        #
        # Reading them here as well makes the calendar independent of
        # whether anything drew a map this session.
        with contextlib.suppress(Exception):
            merged = {
                **prime_region_names_from_command(
                    self._config_entry.runtime_data
                ),
                **merged,
            }

        # A NUMBER THAT IS TWO ROOMS (#321) goes by its map, which the
        # schedule actions take too. The others keep their bare id.
        # A ZONE AS A ZONE: `<map>/<id>` means a room there, and moving a
        # zone's schedule made it the room of its number (review of b8).
        with_map = self._names_with_map()
        zones = self._zones_with_map()
        for rid in list(merged):
            here = {
                f"{k[:-len(rid)]}zid_{rid}" if k in zones else k: n
                for k, n in with_map.items() if k.rsplit("/", 1)[1] == rid
            }
            if len(set(here.values())) > 1:
                del merged[rid]
                merged.update(here)
        return merged

    def _robot_has_stopped(self) -> bool:
        """Whether the robot is demonstrably not cleaning right now.

        Deliberately narrow: True only when the phase is one of the
        settled resting states. Anything else -- unknown, missing, a
        phase nobody has catalogued -- returns False and leaves the
        estimated window standing, because ending an event on a phase we
        do not understand would be worse than ending it late.
        """
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        raw = (coordinator.data or {}).get("ro-currentstate") if coordinator else None
        if raw is None:
            return False
        status = raw.get("cleanMissionStatus") or {}
        phase = status.get("phase")
        # THE CYCLE DECIDES, NOT THE PHASE ALONE.
        #
        # A robot docks DURING a mission -- to wash its pad, to recharge
        # and resume -- and phase alone cannot tell that apart from
        # finishing. @chairstacker foresaw it before it was built, and
        # his own capture from two days earlier proves it:
        #
        #     phase=padWash  cycle=clean    mid-mission
        #     phase=charge   cycle=none     finished
        #
        # So a running cycle keeps the event open whatever the phase
        # says. Anything other than an explicitly idle cycle counts as
        # running: an unknown value should not end an event, for the
        # same reason an unknown phase does not.
        cycle = status.get("cycle")
        if cycle is not None and str(cycle) not in ("none", ""):
            return False
        mission = None
        del mission
        return phase in ("charge", "stop", "hmPostMsn", "hmUsrDock")

    @property
    def event(self) -> CalendarEvent | None:
        """REAL BUG FOUND AND FIXED (this session, chairstacker, see
        async_update()'s own docstring for the fetch-side half of this
        fix): this used to only ever consider occurrences with
        start > now, so a currently-ongoing occurrence (start in the
        past, end still ahead) could never be returned -- HA's own
        calendar "on/off" state comes directly from whether `event`
        returns something covering `now`, so this meant the entity
        showed "Off" for the ENTIRE duration of an active,
        schedule-triggered mission. Now checks for an ongoing occurrence
        (start <= now < end) first, falling back to the next upcoming
        one only if nothing is currently ongoing."""
        now = dt_util.now()
        # A SCHEDULED EVENT ENDS WHEN THE ROBOT STOPS, not when an
        # invented window runs out.
        #
        # A schedule says when it starts and never how long it takes, so
        # occurrences are given a flat hour. The robot is not obliged to
        # take one: @chairstacker ran a scheduled mission that finished
        # in minutes and watched this entity stay "On" long after the
        # robot had docked.
        #
        # An estimate is a guess about the future; a robot sitting on its
        # dock is an observation about the present, and the observation
        # wins. Only ONGOING occurrences are cut short this way -- an
        # upcoming one has not started, so a parked robot says nothing
        # about it.
        if self._robot_has_stopped():
            ongoing = []
        else:
            ongoing = [
                o for o in self._cached_occurrences
                if o[0] <= now < self._estimated_end(o)
            ]
        if ongoing:
            chosen = min(ongoing, key=lambda o: o[0])
            start, end, region_ids = chosen[0], chosen[1], chosen[2]
            return _to_calendar_event(
                start, end, self._zone_labels(region_ids),
                uid=_uid_of(chosen), mode=_mode_of(chosen),
            )
        future = [o for o in self._cached_occurrences if o[0] > now]
        if not future:
            return None
        chosen = min(future, key=lambda o: o[0])
        start, end, region_ids = chosen[0], chosen[1], chosen[2]
        return _to_calendar_event(
            start, end, self._zone_labels(region_ids, _uid_of(chosen)),
            uid=_uid_of(chosen), mode=_mode_of(chosen),
        )

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: dt_stdlib.datetime,
        end_date: dt_stdlib.datetime,
    ) -> list[CalendarEvent]:
        room_names = await self._fetch_room_names()
        occurrences = await self._fetch_occurrences(start_date, end_date)
        # BY POSITION, NOT BY UNPACKING. The occurrence tuple has grown
        # twice -- a schedule id in a28 so events could carry a uid, and
        # an operating mode alongside it -- and a fixed four-way unpack
        # here raised ValueError on every call.
        #
        # `async_get_events` is what fills the calendar VIEW, and an
        # exception in it produces an EMPTY calendar rather than an
        # error the user can see: @chairstacker's entity was present,
        # enabled and listed, with nothing in it.
        #
        # The `event` property was widened at the time and this was not,
        # which is why the state moved and the view did not.
        return [
            _to_calendar_event(
                occurrence[0], occurrence[1],
                self._labels(room_names, occurrence[2], _uid_of(occurrence)),
                uid=_uid_of(occurrence),
                mode=_mode_of(occurrence),
            )
            for occurrence in occurrences
        ]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the schedule calendar for this Roomba.

    The schedule calendar has no capability gate (CAL plan §3): every
    robot tier can have a schedule, and an empty calendar for one that
    doesn't yet is normal HA behaviour, not an error state. Each
    calendar has its option; the platform loads when either is on.
    """
    data = config_entry.runtime_data
    prime = data.connection_type is ConnectionType.CLOUD_ONLY
    entities: list[CalendarEntity] = []
    # TWO CALENDARS, EACH ON ITS OWN OPTION (4.5.0): the platform is
    # loaded when either is on.
    if config_entry.options.get(
        CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
    ):
        entities.append(
            PrimeScheduleCalendar(data.blid, config_entry)
            if prime else RoombaScheduleCalendar(data.roomba, data.blid, config_entry)
        )
    if getattr(data, "maintenance", None) is not None and config_entry.options.get(
        CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR
    ):
        entities.append(RoombaMaintenanceCalendar(
            None if prime else data.roomba, data.blid, config_entry,
        ))
    async_add_entities(entities)


class RoombaMaintenanceCalendar(MaintenanceWording, IRobotEntity, CalendarEntity):
    """When maintenance is due, as all-day events (4.5.0, E13, K).

    READ-ONLY AND SEPARATE from the schedule calendar, which writes to
    the robot: maintenance does not belong among cleaning times. Off by
    default -- a calendar entity puts the calendar in the sidebar, and the
    dates are in the list and the sensors already.

    A part's date is an estimate from its wear rate and moves with every
    run; the description says so. A care task's date stands.
    """

    _attr_translation_key = "maintenance"
    _shows_maintenance = True

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_maintenance"

    @property
    def suggested_object_id(self) -> str:
        return "maintenance"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._async_load_wording()

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        return False

    def _events(self) -> list[CalendarEvent]:
        tracker = getattr(self._config_entry.runtime_data, "maintenance", None)
        events: list[CalendarEvent] = []
        for item in tracker.items if tracker is not None else []:
            due = dt_util.parse_datetime(item.due) if item.due else None
            if due is None:
                continue
            day = dt_util.as_local(due).date()
            lines = [self._description(
                item, self._config_entry.entry_id, context_for(self._config_entry.runtime_data),
            ) or ""]
            if item.action == "replace":
                lines.append(self._text("estimate_note"))
            events.append(CalendarEvent(
                start=day,
                end=day + dt_stdlib.timedelta(days=1),
                summary=self._summary(item),
                description="\n\n".join(line for line in lines if line),
                uid=item.id,
            ))
        events.sort(key=lambda e: (e.start, e.summary))
        return events

    @property
    def event(self) -> CalendarEvent | None:
        """The next maintenance date, or one today."""
        today = dt_util.now().date()
        return next((e for e in self._events() if e.end > today), None)

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: dt_stdlib.datetime,
        end_date: dt_stdlib.datetime,
    ) -> list[CalendarEvent]:
        first = dt_util.as_local(start_date).date()
        last = dt_util.as_local(end_date).date()
        return [e for e in self._events() if e.end > first and e.start <= last]
