"""The calendars: a robot's schedule, which can be edited, and its maintenance dates.

Why: docs/development/schedules.md#the-calendar
"""
from __future__ import annotations

import logging
from dataclasses import replace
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

from .expected_errors import log_unexpected
from .mission_status import MissionStatus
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
from . import schedule_actions
from .entity import IRobotEntity
from .todo import MaintenanceWording
from .models import ConnectionType, RoombaConfigEntry, prime_names_by_map
from .schedule_ownership import this_robots
from .single_cleanings import SingleCleaning
from .schedule_rooms import async_named_in
from .schedules import MODE_KEYS, classic_room_name, command_map
from .schedule_parser import (
    DEFAULT_EVENT_DURATION,
    parse_schedule_occurrences_with_regions,
    parse_prime_schedule_occurrences,
)

_LOGGER = logging.getLogger(__name__)

#: Classic only. The Prime calendar follows its coordinators and is not polled.
SCAN_INTERVAL = dt_stdlib.timedelta(minutes=15)
PARALLEL_UPDATES = 0

# How far ahead the next cleaning is looked for. A weekly one comes within seven days.
_NEXT_EVENT_LOOKAHEAD = dt_stdlib.timedelta(weeks=2)

_EVENT_SUMMARY = "Cleaning"
#: RFC 5545 weekdays by Python's `weekday()`, the mirror of `order` in
#: `_weekdays_from_rrule`. Not the robot's numbering, which starts on Sunday.
_RRULE_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

#: Of a cleaning that the robot cannot keep.
_SINGLE_DESCRIPTION = (
    "Home Assistant starts the robot at this time. The robot itself does not know about it."
)
_EVENT_DESCRIPTION = (
    "Estimated start time from the robot's cleaning schedule. Duration "
    "is a placeholder — actual cleaning time varies by mission."
)


#: `regions[].params.operatingMode` in the words of the app. Another value gets no word.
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
    """"Cleaning", with the mode if known, and the rooms or zones if the schedule names any."""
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
    once: bool = False,
) -> CalendarEvent:
    """One cleaning as an event, with the id and the rule Home Assistant needs to edit it.

    Why: docs/development/schedules.md#an-event-needs-an-id-and-a-rule
    """
    return CalendarEvent(
        start=start, end=end,
        summary=_event_summary(zone_labels, mode), description=_EVENT_DESCRIPTION,
        uid=uid,
        rrule=None if once else _weekly_rrule(start),
    )


def _weekly_rrule(start: dt_stdlib.datetime) -> str:
    """`FREQ=WEEKLY;BYDAY=xx` for the weekday of `start`. BYDAY is the field the edit dialog
    offers.
    """
    return f"FREQ=WEEKLY;BYDAY={_RRULE_DAYS[start.weekday()]}"


def _mode_of(occurrence: tuple[Any, ...]) -> str | None:
    """The mode an occurrence carries. By position, since Classic occurrences are shorter."""
    return _mode_label(occurrence[5]) if len(occurrence) > 5 else None


def _uid_of(occurrence: tuple[Any, ...]) -> str | None:
    """The schedule id an occurrence carries. By position, since Classic occurrences are shorter."""
    return occurrence[4] if len(occurrence) > 4 else None


def _is_once(occurrence: tuple[Any, ...]) -> bool:
    """Whether a Prime occurrence comes from a one-time schedule."""
    return len(occurrence) > 6 and bool(occurrence[6])


def _classic_uid(start: dt_stdlib.datetime, region_ids: list[str]) -> str:
    """A Classic occurrence's identity, see `schedule_actions.event_uid`."""
    local = dt_util.as_local(start)
    return schedule_actions.event_uid(local.weekday(), local.time(), region_ids)


#: The rules a robot can store. All others are refused.
#: Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
_RRULE_TO_FREQUENCY: dict[str, str] = {
    "FREQ=WEEKLY": "WEEKLY",
    "FREQ=WEEKLY;INTERVAL=2": "BI_WEEKLY",
    "FREQ=MONTHLY": "MONTHLY",
}


def _frequency_of(rrule: Any) -> str | None:
    """The robot's frequency for a rule, None without one. What no robot can store is refused."""
    if not rrule:
        return None
    parts = [part.strip() for part in str(rrule).upper().removeprefix("RRULE:").split(";")]
    # The weekday comes from the start time.
    rule = ";".join(
        part for part in parts if part and part != "INTERVAL=1" and not part.startswith("BYDAY="))
    if (frequency := _RRULE_TO_FREQUENCY.get(rule)) is None:
        raise ServiceValidationError(
            f"A robot cannot express '{rrule}'.", translation_domain=DOMAIN,
            translation_key="rrule_not_supported", translation_placeholders={"rrule": str(rrule)},
        )
    return frequency


def _weekdays_from_rrule(rrule: Any) -> list[int] | None:
    """Python weekdays from a rule's BYDAY, or None when it names none."""
    parts = str(rrule or "").upper().removeprefix("RRULE:").split(";")
    named = next((part[len("BYDAY="):] for part in parts if part.startswith("BYDAY=")), "")
    days = {token.strip()[-2:] for token in named.split(",")}
    return [day for day, name in enumerate(_RRULE_DAYS) if name in days] or None


def _event_of(event: dict[str, Any]) -> schedule_actions.Event:
    """When an event of Home Assistant's dialog cleans. Its text is read in `_cleaning_in`."""
    start = event.get("dtstart")
    if start is None:
        raise ServiceValidationError(
            "A start time is required.", translation_domain=DOMAIN, translation_key="start_time_required")
    if not isinstance(start, dt_stdlib.datetime):
        raise ServiceValidationError(
            "All-day events cannot become schedules -- a robot needs a "
            "time of day to start at.", translation_domain=DOMAIN, translation_key="all_day_not_schedulable"
        )
    local = dt_util.as_local(start)
    rule = event.get("rrule")
    return schedule_actions.Event(
        on=local.date(), start=local.time().replace(second=0, microsecond=0),
        days=_weekdays_from_rrule(rule), frequency=_frequency_of(rule))


class _ScheduleCalendar(IRobotEntity, CalendarEntity):
    """A robot's schedule, readable and writable. What the robot cannot store is refused.

    Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
    """

    _attr_translation_key = "schedule"
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    #: Whether an event is a whole schedule, and not one day of it.
    _whole_schedule: bool

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba=roomba, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry

    async def _title_of(self, uid: str) -> str:
        """The title that the event has now, by its id. Empty when it is not known."""
        raise NotImplementedError

    def _map_of(self, uid: str | None) -> str | None:
        """The map that the schedule behind an event cleans."""
        return None

    async def _cleaning_in(
        self, event: schedule_actions.Event, given: dict[str, Any], uid: str | None = None
    ) -> schedule_actions.Event:
        """With the rooms, the mode and the name that the text of the event says.

        No field is labelled for rooms, and "Location" looks like it. An edited event comes back
        whole: what we wrote ourselves says nothing new.
        """
        title = str(given.get("summary") or "").strip()
        rest = [str(given.get(key) or "") for key in ("description", "location")]
        rest = ["" if text.strip() in (_EVENT_DESCRIPTION, _SINGLE_DESCRIPTION) else text for text in rest]
        now = "" if uid is None else await self._title_of(uid)
        if uid is not None and not any(rest) and title in ("", now):
            return event
        if uid is not None and title == _EVENT_SUMMARY and not any(rest):
            return replace(event, rooms=[])
        text = " ".join([title, *rest])
        return replace(
            event, name=title if title not in ("", now) else None,
            mode=MODE_KEYS.get(match_mode(text) or 0),
            rooms=await async_named_in(
                self.hass, self._config_entry, title, text, self._map_of(uid)))

    def _say_if_unconfirmed(self, confirmed: bool) -> None:
        if not confirmed:
            _LOGGER.info(
                "roomba_plus: the robot has not reported the schedule the "
                "calendar sent yet; the calendar shows it once it does"
            )

    async def async_create_event(self, **kwargs: Any) -> None:
        """A cleaning from Home Assistant's own dialog: once, or as its rule says.

        Why: docs/development/schedules.md#an-event-is-made-from-the-schedule-every-time
        """
        event = await self._cleaning_in(_event_of(kwargs), kwargs)
        self._say_if_unconfirmed(
            await schedule_actions.async_create_event(self.hass, self._config_entry, event))

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """The days, time, rooms or name of an event changed. BYDAY wins over the start date:
        "repeat on" can be changed without it.

        Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
        """
        if recurrence_range == "THISEVENT":
            raise ServiceValidationError(
                "A robot schedule has no single occurrence to change -- every "
                "run comes from the same rule.", translation_domain=DOMAIN,
                translation_key="schedule_occurrence_not_editable",
            )
        change = (
            schedule_actions.async_change_event if self._whole_schedule
            else schedule_actions.async_move_day
        )
        self._say_if_unconfirmed(await change(
            self.hass, self._config_entry, uid,
            await self._cleaning_in(_event_of(event), event, uid)))

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Deletes what the event stands for. "This one" and "all" are the same: a robot knows no
        single occurrence."""
        self._say_if_unconfirmed(await schedule_actions.async_remove_event(
            self.hass, self._config_entry, uid, whole=self._whole_schedule))


class RoombaScheduleCalendar(_ScheduleCalendar):
    """A Classic robot's schedule. An event is one day of one schedule.

    Why: docs/development/schedules.md#an-event-is-one-day-of-one-entry
    """

    _whole_schedule = False

    def __init__(self, roomba: Any, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(roomba, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_schedule"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (single := self._config_entry.runtime_data.single_cleanings) is not None:
            self.async_on_remove(single.async_add_listener(self.async_write_ha_state))

    def _single(self, uid: str) -> SingleCleaning | None:
        """The cleaning behind an event, when Home Assistant starts it and not the robot."""
        held = self._config_entry.runtime_data.single_cleanings
        return held.get(uid) if held is not None else None

    async def _title_of(self, uid: str) -> str:
        if (single := self._single(uid)) is not None:
            return _event_summary(single.rooms)
        rooms = uid.split("-", 3)[-1]
        return _event_summary(self._zone_labels([rid for rid in rooms.split(",") if rid]))

    def _zone_labels(self, region_ids: list[str]) -> list[str]:
        """The rooms of an entry, named as GET /schedules names them: alias, then the account's
        name, then the local one.
        """
        name = classic_room_name(self._config_entry)
        return [name(rid) or f"Zone {rid}" for rid in region_ids]

    @property
    def event(self) -> CalendarEvent | None:
        """The cleaning that is running, else the next one. The calendar is on while it runs.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        now = dt_util.now()
        events = self._events(now - DEFAULT_EVENT_DURATION, now + _NEXT_EVENT_LOOKAHEAD)
        ongoing = [one for one in events if one.start <= now < one.end]
        future = [one for one in events if one.start > now]
        return min(ongoing or future, key=lambda one: one.start, default=None)

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: dt_stdlib.datetime,
        end_date: dt_stdlib.datetime,
    ) -> list[CalendarEvent]:
        """Return every scheduled occurrence within [start_date, end_date)."""
        return self._events(start_date, end_date)

    def _events(self, start: dt_stdlib.datetime, end: dt_stdlib.datetime) -> list[CalendarEvent]:
        """What the robot keeps, and what Home Assistant starts."""
        single = self._config_entry.runtime_data.single_cleanings or ()
        return [
            *(_to_calendar_event(
                at, until, self._zone_labels(region_ids), uid=_classic_uid(at, region_ids), once=once)
              for at, until, region_ids, once in parse_schedule_occurrences_with_regions(
                  self.vacuum_state, start, end, dt_util.now())),
            *(CalendarEvent(
                start=one.at, end=one.end, summary=_event_summary(one.rooms),
                description=_SINGLE_DESCRIPTION, uid=one.uid)
              for one in single if one.at < end and one.end > start),
        ]

    async def async_update_event(
        self, uid: str, event: dict[str, Any], recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        if self._single(uid) is None:
            await super().async_update_event(uid, event, recurrence_id, recurrence_range)
            return
        self._say_if_unconfirmed(await schedule_actions.async_change_single(
            self.hass, self._config_entry, uid,
            await self._cleaning_in(_event_of(event), event, uid)))

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None,
    ) -> None:
        held = self._config_entry.runtime_data.single_cleanings
        if held is None or held.get(uid) is None:
            await super().async_delete_event(uid, recurrence_id, recurrence_range)
            return
        await held.async_remove(uid)

    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Only messages about the schedule, as for "Next clean"."""
        return "cleanSchedule2" in new_state or "cleanSchedule" in new_state


class PrimeScheduleCalendar(_ScheduleCalendar):
    """A Prime robot's schedules, from what the schedule coordinator has read.

    Why: docs/development/schedules.md#the-prime-calendar-follows-two-coordinators
    """

    _whole_schedule = True

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        super().__init__(None, blid, config_entry)
        self._attr_unique_id = f"{self.robot_unique_id}_prime_schedule"
        #: What `parse_prime_schedule_occurrences` returned last.
        self._cached_occurrences: list[
            tuple[Any, Any, list[str], str | None, str | None, int | None, bool]
        ] = []
        self._cached_room_names: dict[str, str] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is None:
            return

        self.async_on_remove(
            coordinator.async_add_listener(self._handle_coordinator_update)
        )

        # The end of an event depends on what the robot does.
        # Why: docs/development/schedules.md#the-prime-calendar-follows-two-coordinators
        status = self._config_entry.runtime_data.prime_status_coordinator
        if status is not None:
            self.async_on_remove(
                status.async_add_listener(self._handle_coordinator_update)
            )

        # An error here would keep Home Assistant from adding the entity at all.
        try:
            await self.async_update()
            record_success("calendar first schedule read")
        except Exception:  # noqa: BLE001
            record_failure("calendar first schedule read")
            log_unexpected(
                _LOGGER,
                "roomba_plus: first schedule read failed for %s's calendar -- starting empty, the next refresh will fill it",
                self._blid,
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Compute the cleanings anew, as of now. As a task, since a listener is synchronous."""
        self._config_entry.async_create_task(self.hass, self._async_recompute())

    async def _async_recompute(self) -> None:
        """A refresh that fails must not take the entity with it."""
        try:
            await self.async_update()
        except Exception:  # noqa: BLE001
            record_failure("calendar recompute")
            log_unexpected(
                _LOGGER,
                "roomba_plus: schedule recompute failed for %s -- keeping the previous occurrences",
                self._blid,
            )
            return
        self.async_write_ha_state()

    def _fetch_room_names(self) -> dict[str, str]:
        """Room names from every source: the schedule coordinator, then the drawn map.

        The earlier one wins. A region without a name shows its number.
        """
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        names = dict((coordinator.room_names if coordinator is not None else None) or {})

        for rid, name in self._config_entry.runtime_data.prime_room_names.items():
            if name and str(rid) not in names:
                names[str(rid)] = name

        return {**names, **self._names_with_map()}

    def _names_with_map(self) -> dict[str, str]:
        """{`<map>/<region>`: name} on a robot with several maps, where region ids repeat. The
        schedule coordinator's names win.
        """
        data = self._config_entry.runtime_data
        coordinator = data.prime_schedule_coordinator
        by_schedule = coordinator.room_names_by_map if coordinator is not None else None
        found = {
            f"{map_id}/{rid}": name
            for source in (prime_names_by_map(data), by_schedule)
            if isinstance(source, dict)
            for map_id, names in source.items()
            for rid, name in names.items()
        }
        return found if len({key.rsplit("/", 1)[0] for key in found}) > 1 else {}

    def _map_of(self, uid: str | None) -> str | None:
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        commands = (
            command
            for _cid, schedules in (coordinator.data if coordinator is not None else None) or []
            for schedule in schedules
            if uid and schedule.schedule_id == uid
            for command in schedule.options.commands
        )
        return next((found for command in commands if (found := command_map(command))), None)

    def _labels(
        self, names: dict[str, str], region_ids: list[str], schedule_id: str | None
    ) -> list[str]:
        """The names of a schedule's regions, on the map it cleans."""
        on_map = self._map_of(schedule_id)
        return [
            names.get(f"{on_map}/{rid}") or names.get(rid) or f"Zone {rid}"
            for rid in region_ids
        ]

    async def _title_of(self, uid: str) -> str:
        now = dt_util.now()
        # A monthly one may have gone by this month.
        found = await self._fetch_occurrences(
            now - DEFAULT_EVENT_DURATION, now + dt_stdlib.timedelta(days=366))
        one = next((one for one in found if _uid_of(one) == uid), None)
        if one is None:
            return ""
        return _event_summary(self._labels(self._fetch_room_names(), one[2], uid), _mode_of(one))

    async def _fetch_occurrences(
        self, start: dt_stdlib.datetime, end: dt_stdlib.datetime,
    ) -> list[
        tuple[
            dt_stdlib.datetime, dt_stdlib.datetime, list[str],
            str | None, str | None, int | None, bool,
        ]
    ]:
        """The cleanings between two times, from the shared coordinator."""
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is None or not coordinator.data:
            return []
        # Why: docs/development/schedules.md#whose-a-schedule-is
        schedules = this_robots(
            [
                schedule
                for _container_id, container in coordinator.data
                for schedule in container
            ],
            self._config_entry.runtime_data.blid,
        )
        return parse_prime_schedule_occurrences(schedules, start, end)

    def _zone_labels(
        self, region_ids: list[str], schedule_id: str | None = None
    ) -> list[str]:
        return self._labels(self._cached_room_names, region_ids, schedule_id)

    async def async_update(self) -> None:
        """Compute the cleanings from an hour ago on: one that has started must stay in.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        now = dt_util.now()
        self._cached_room_names = self._fetch_room_names()
        self._cached_occurrences = await self._fetch_occurrences(
            now - DEFAULT_EVENT_DURATION, now + _NEXT_EVENT_LOOKAHEAD
        )
        # After the call that can fail.
        record_success("calendar recompute")

    def _estimated_end(self, occurrence: tuple[Any, ...]) -> Any:
        """When this cleaning should end: the sum of iRobot's estimates for its rooms, else an hour.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        start, end = occurrence[0], occurrence[1]
        region_ids = occurrence[2] if len(occurrence) > 2 else None
        estimates = self._config_entry.runtime_data.prime_time_estimates
        if estimates is None:
            return end

        from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

        seconds = 0.0
        if region_ids:
            # A region has an estimate for each mode.
            mode = occurrence[5] if len(occurrence) > 5 else None
            params = {"operatingMode": mode} if mode is not None else {}
            for rid in region_ids:
                best = TimeEstimates.best(
                    estimates.by_region.get(str(rid)) or [],
                    **params,
                )
                # A sum without one room would be too short.
                if best is None or best.seconds is None:
                    return end
                seconds += best.seconds
        else:
            # There is no estimate for the whole home, and it is more than its rooms.
            return end

        if seconds <= 0:
            return end
        return start + dt_util.dt.timedelta(seconds=seconds)

    def _robot_has_stopped(self) -> bool:
        """Whether the robot is seen to be done: a resting phase and no cycle. Unknown is no.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        raw = (coordinator.data or {}).get("ro-currentstate") if coordinator else None
        if raw is None:
            return False
        status = MissionStatus.of(raw)
        # It also docks during a mission, to wash the pad or to charge.
        return not status.is_open and status.phase in ("charge", "stop", "hmPostMsn", "hmUsrDock")

    @property
    def event(self) -> CalendarEvent | None:
        """The cleaning that is running, else the next one. The calendar is on while it runs.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        now = dt_util.now()
        # What the robot does counts more than an estimate.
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
                start, end, self._zone_labels(region_ids, _uid_of(chosen)),
                uid=_uid_of(chosen), mode=_mode_of(chosen), once=_is_once(chosen),
            )
        future = [o for o in self._cached_occurrences if o[0] > now]
        if not future:
            return None
        chosen = min(future, key=lambda o: o[0])
        start, end, region_ids = chosen[0], chosen[1], chosen[2]
        return _to_calendar_event(
            start, end, self._zone_labels(region_ids, _uid_of(chosen)),
            uid=_uid_of(chosen), mode=_mode_of(chosen), once=_is_once(chosen),
        )

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: dt_stdlib.datetime,
        end_date: dt_stdlib.datetime,
    ) -> list[CalendarEvent]:
        room_names = self._fetch_room_names()
        occurrences = await self._fetch_occurrences(start_date, end_date)
        return [
            _to_calendar_event(
                occurrence[0], occurrence[1],
                self._labels(room_names, occurrence[2], _uid_of(occurrence)),
                uid=_uid_of(occurrence),
                mode=_mode_of(occurrence),
                once=_is_once(occurrence),
            )
            for occurrence in occurrences
        ]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoombaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """The calendars that are switched on. An empty one is normal: no schedule is set."""
    data = config_entry.runtime_data
    prime = data.connection_type is ConnectionType.CLOUD_ONLY
    entities: list[CalendarEntity] = []
    if config_entry.options.get(
        CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
    ):
        entities.append(
            PrimeScheduleCalendar(data.blid, config_entry)
            if prime else RoombaScheduleCalendar(data.roomba, data.blid, config_entry)
        )
    if data.maintenance is not None and config_entry.options.get(
        CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR
    ):
        entities.append(RoombaMaintenanceCalendar(
            None if prime else data.roomba, data.blid, config_entry,
        ))
    async_add_entities(entities)


class RoombaMaintenanceCalendar(MaintenanceWording, IRobotEntity, CalendarEntity):
    """When maintenance is due, as all-day events. Read-only.

    Apart from the schedule, and off by default. The date of a part is an estimate and moves with every
    run, that of a care task stands.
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
        tracker = self._config_entry.runtime_data.maintenance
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
