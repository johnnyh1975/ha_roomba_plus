"""The calendars: a robot's schedule, which can be edited, and its maintenance dates.

Why: docs/development/schedules.md#the-calendar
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

#: Classic only. The Prime calendar follows its coordinators and is not polled.
SCAN_INTERVAL = dt_stdlib.timedelta(minutes=15)
PARALLEL_UPDATES = 0

# How far ahead the next cleaning is looked for. A weekly one comes within seven days.
_NEXT_EVENT_LOOKAHEAD = dt_stdlib.timedelta(weeks=2)

_EVENT_SUMMARY = "Cleaning"
#: RFC 5545 weekdays by Python's `weekday()`, the mirror of `order` in
#: `_weekdays_from_rrule`. Not the robot's numbering, which starts on Sunday.
_RRULE_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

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
) -> CalendarEvent:
    """One cleaning as an event, with the id and the rule Home Assistant needs to edit it.

    Why: docs/development/schedules.md#an-event-needs-an-id-and-a-rule
    """
    return CalendarEvent(
        start=start, end=end,
        summary=_event_summary(zone_labels, mode), description=_EVENT_DESCRIPTION,
        uid=uid,
        rrule=_weekly_rrule(start),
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
    """A Classic robot's schedule, readable and writable.

    What the robot cannot store is refused.
    Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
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
        """The robot's schedule and its key: an object for `cleanSchedule`, a list for
        `cleanSchedule2`.

        Why: docs/development/schedules.md#the-robot-picks-the-format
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
        """Send the schedule and wait for the robot to report it. A refusal reaches the user."""
        # Under the lock, so that the next write reads this one.
        # Why: docs/development/schedules.md#a-write-replaces-everything
        if not await write_schedule(self._config_entry, key, schedule):
            _LOGGER.info(
                "roomba_plus: the robot has not reported the schedule the "
                "calendar sent yet; the calendar shows it once it does"
            )

    def _with_entry(
        self, key: str, current: Any, *, weekday: int, hour: int, minute: int
    ) -> Any:
        """The schedule with one weekday set, in this robot's format. The one way for all writes."""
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
        """Add a weekly cleaning. On a taken day it replaces the old one: the dialog cannot ask.

        Why: docs/development/schedules.md#no-day-is-taken-silently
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
        """Move a weekly cleaning. On another weekday, the old one is cleared."""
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

                # The dialog's "repeat on" arrives as BYDAY, while `dtstart` stays. With several days there is
                # no single one to set, and `dtstart` counts.
                explicit = _weekdays_from_rrule(event.get("rrule"))
                if explicit and len(explicit) == 1:
                    # From Monday = 0 to the robot's Sunday = 0.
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
                # Why: docs/development/schedules.md#an-event-needs-an-id-and-a-rule
                uid=_classic_uid((s.weekday() + 1) % 7),
            )
            for s, e, region_ids in occurrences
        ]


    def new_state_filter(self, new_state: dict[str, Any]) -> bool:
        """Only messages about the schedule, as for "Next clean"."""
        return "cleanSchedule2" in new_state or "cleanSchedule" in new_state


#: The rules a robot can store. All others are refused.
#: Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
_RRULE_TO_FREQUENCY: dict[str, str] = {
    "FREQ=WEEKLY": "WEEKLY",
    "FREQ=WEEKLY;INTERVAL=2": "BI_WEEKLY",
    "FREQ=MONTHLY": "MONTHLY",
}


def _weekdays_from_rrule(rrule: Any) -> list[int] | None:
    """Python weekdays from a rule's BYDAY, or None when it names none."""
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
    """A Prime robot's schedules, from what the schedule coordinator has read.

    Why: docs/development/schedules.md#the-prime-calendar-follows-two-coordinators
    """

    _attr_translation_key = "schedule"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(self, roomba=None, blid=blid, config_entry=config_entry)
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_schedule"
        #: What `parse_prime_schedule_occurrences` returned last.
        self._cached_occurrences: list[
            tuple[Any, Any, list[str], str | None, str | None, int | None]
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
            _LOGGER.debug(
                "roomba_plus: first schedule read failed for %s's calendar -- "
                "starting empty, the next refresh will fill it", self._blid,
                exc_info=True,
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
            _LOGGER.debug(
                "roomba_plus: schedule recompute failed for %s -- keeping the "
                "previous occurrences", self._blid, exc_info=True,
            )
            return
        self.async_write_ha_state()

    async def _fetch_room_names(self) -> dict[str, str]:
        """Room names from every source: the schedule coordinator, the drawn map, then all maps.

        The earlier one wins. A region without a name shows its number.
        """
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        names = dict((coordinator.room_names if coordinator is not None else None) or {})

        for rid, name in self._config_entry.runtime_data.prime_room_names.items():
            if name and str(rid) not in names:
                names[str(rid)] = name

        # The drawn map knows only its own rooms.
        for rid, name in (await self._names_from_all_maps()).items():
            names.setdefault(rid, name)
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

    def _zones_with_map(self) -> set[str]:
        """`<map>/<region>` of the regions known to be zones: by the
        commands of the stored schedules, else as the maps were read."""
        from .prime_schedule_services import _regions_of, command_map  # noqa: PLC0415

        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        stored: dict[tuple[str | None, str], Any] = {}
        for _cid, schedules in (coordinator.data if coordinator is not None else None) or []:
            for schedule in schedules:
                for command in getattr(schedule.options, "commands", None) or []:
                    for region in _regions_of(command):
                        key = (command_map(command), str(region.get("region_id")))
                        stored.setdefault(key, region.get("type"))
        rooms = (coordinator.room_names_by_map if coordinator is not None else None) or {}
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

        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        on_map = next(
            (
                found
                for _cid, schedules in (coordinator.data if coordinator is not None else None) or []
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
        """Room names from every map. One that does not load leaves its rooms as numbers."""
        from .prime_room_map import (  # noqa: PLC0415
            async_build_prime_room_polygons,
        )
        from .room_cleaning import (  # noqa: PLC0415
            async_get_room_cleaning_backend,
        )

        try:
            backend = async_get_room_cleaning_backend(
                self._config_entry, self.hass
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
        self._cached_room_names = await self._fetch_room_names()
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
        # By shape: anything without a mapping of regions is no estimate.
        if not isinstance(getattr(estimates, "by_region", None), dict):
            return end

        from roombapy_prime.models import TimeEstimates  # noqa: PLC0415

        seconds = 0.0
        if region_ids:
            # A region has an estimate for each mode.
            mode = occurrence[5] if len(occurrence) > 5 else None
            params = {"operatingMode": mode} if mode is not None else {}
            for rid in region_ids:
                best = TimeEstimates.best(
                    (estimates.by_region.get(str(rid)) if estimates else None)
                    or [],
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

    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    async def async_create_event(self, **kwargs: Any) -> None:
        """A schedule from Home Assistant's own dialog. Rooms and mode come from the text.

        Why: docs/development/schedules.md#an-event-is-made-from-the-schedule-every-time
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
            # No field is labelled for rooms, and "Location" looks like it.
            text = " ".join(
                str(kwargs.get(k) or "")
                for k in ("summary", "description", "location")
            )
            room_ids = match_rooms(text, self._room_names())

            # Else it would get the rooms of the schedule it is made from.
            # Why: docs/development/schedules.md#an-event-is-made-from-the-schedule-every-time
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
            # The robot counts from Sunday, Python from Monday.
            weekday=(local_start.weekday() + 1) % 7,
            hour=local_start.hour,
            minute=local_start.minute,
            frequency=frequency,
            room_ids=room_ids,
            note=describe_match(room_ids, self._room_names()),
            # None keeps the mode of the schedule it is made from.
            operating_mode=match_mode(text),
        )

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """The schedule rewritten from an edited event. A single occurrence cannot be edited.

        Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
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

        # No rule in an edit means: keep what the schedule has.
        # Why: docs/development/schedules.md#an-edit-is-about-the-whole-schedule
        explicit_days = _weekdays_from_rrule(event.get("rrule"))
        if event.get("rrule"):
            frequency = self._frequency_from_rrule(event.get("rrule"))
        else:
            frequency = self._existing_frequency(uid) or ""
        local_start = dt_util.as_local(start)
        summary = event.get("summary") or ""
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
            # The robot counts from Sunday, Python from Monday.
            weekday=(local_start.weekday() + 1) % 7,
            hour=local_start.hour,
            minute=local_start.minute,
            frequency=frequency,
            room_ids=room_ids,
            note=describe_match(room_ids, self._room_names()),
            # None keeps the mode it has.
            operating_mode=match_mode(text),
        )

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        """Delete the schedule behind an event. "This one" and "all" are the same: a robot knows
        no single occurrence.
        """
        from .prime_schedule_services import async_delete_schedule_by_id  # noqa: PLC0415

        await async_delete_schedule_by_id(self.hass, self._config_entry, uid)

    def _existing_frequency(self, uid: str | None) -> str | None:
        """The frequency the schedule has. None tells the action to leave it alone."""
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        for _container_id, container in (coordinator.data if coordinator is not None else None) or []:
            for schedule in container or []:
                if getattr(schedule, "schedule_id", None) != uid:
                    continue
                freq = getattr(getattr(schedule, "options", None), "frequency", None)
                return getattr(freq, "value", freq)
        return None

    @staticmethod
    def _frequency_from_rrule(rrule: str | None) -> str:
        """The robot's frequency for a rule. No rule means once; what it cannot store is refused.

        Why: docs/development/schedules.md#what-a-robot-cannot-store-is-refused
        """
        if not rrule:
            return "ONCE"
        normalised = ";".join(
            part.strip().upper() for part in str(rrule).split(";") if part.strip()
        )
        # The weekday comes from the start time.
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
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        names = coordinator.room_names if coordinator is not None else None
        merged: dict[str, str] = dict(names) if isinstance(names, dict) else {}

        # Zones too. On the same name a room wins.
        both = self._config_entry.runtime_data.prime_room_names
        if isinstance(both, dict):
            merged = {**both, **merged}

        # The names above come with a drawn map. These are there without one.
        with contextlib.suppress(Exception):
            merged = {
                **prime_region_names_from_command(
                    self._config_entry.runtime_data
                ),
                **merged,
            }

        # A number that is two rooms goes by its map, and a zone as a zone.
        # Why: docs/development/schedules.md#what-a-room-in-a-schedule-can-be-called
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
        """Whether the robot is seen to be done: a resting phase and no cycle. Unknown is no.

        Why: docs/development/schedules.md#an-event-ends-when-the-robot-does
        """
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        raw = (coordinator.data or {}).get("ro-currentstate") if coordinator else None
        if raw is None:
            return False
        status = raw.get("cleanMissionStatus") or {}
        phase = status.get("phase")
        # It also docks during a mission, to wash the pad or to charge.
        cycle = status.get("cycle")
        if cycle is not None and str(cycle) not in ("none", ""):
            return False
        mission = None
        del mission
        return phase in ("charge", "stop", "hmPostMsn", "hmUsrDock")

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
